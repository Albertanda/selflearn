"""Text-only parser adapter implementing the ``Parser`` protocol."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Callable, Optional, Sequence
import unicodedata

from deeptutor.services.parsing.office_math import math_formula_status
from deeptutor.services.parsing.recognition_quality import (
    QUALITY_VERSION,
    pdf_math_private_chars,
    pdf_visual_facts,
    private_use_is_suspicious,
)
from deeptutor.utils.document_extractor import (
    SUPPORTED_DOC_EXTENSIONS,
    DocumentExtractionError,
    extract_text_from_path,
)
from deeptutor.utils.document_images import extract_pptx_rich
from deeptutor.utils.document_validator import DocumentValidator

from ...base import ReadinessReport
from ...signature import ParserSignature
from ...types import ParserError


def _pptx_text_and_blocks(source_path: Path) -> tuple[str, list[dict[str, Any]]]:
    """Build slide-positioned IR blocks without flattening Office Math.

    The rich walk already renders OMML into structured notation. Here every
    paragraph becomes one stable block carrying its true zero-based
    ``slide_idx``; empty slides stay represented in the IR so their physical
    position is not silently renumbered away.
    """
    data = source_path.read_bytes()
    if len(data) > DocumentValidator.MAX_FILE_SIZE:
        raise DocumentExtractionError("file exceeds the configured size limit")
    rich = extract_pptx_rich(data)
    blocks: list[dict[str, Any]] = []
    lines: list[str] = []
    for slide_index, paragraph_lines in enumerate(rich.slide_blocks):
        if not paragraph_lines:
            blocks.append(
                {
                    "type": "empty_slide",
                    "text": "",
                    "slide_idx": slide_index,
                    "empty_slide": True,
                }
            )
            continue
        lines.append(f"--- Slide {slide_index + 1} ---")
        for line in paragraph_lines:
            status = math_formula_status(line)
            block: dict[str, Any] = {
                "type": "text",
                "text": line,
                "slide_idx": slide_index,
            }
            if status:
                block["formula_status"] = status
            blocks.append(block)
            lines.append(line)
    text = "\n\n".join(lines)
    note = rich.collection.summary_note()
    if note:
        text += f"\n\n{note}"
    if rich.collection.images or note:
        for block in blocks:
            block["image_status"] = "needs_review"
    return text, blocks



PDF_PAGE_QUALITY_STRATEGY = "pdf-page-quality-v1"
REPLACEMENT_CHAR = "\ufffd"


def _pdf_page_quality(
    text: str,
    *,
    page_index: int,
    has_visual_content: bool,
    parser_signature: str,
    source_fonts: Sequence[str] = (),
    has_image_content: bool | None = None,
    has_substantial_vector: bool = False,
    math_private_chars: str = "",
) -> dict[str, Any]:
    chars = len(text)
    replacements = text.count(REPLACEMENT_CHAR)
    ratio = (replacements / chars) if chars else 0.0
    surrogates = sum(1 for char in text if unicodedata.category(char) == "Cs")
    controls = sum(
        1
        for char in text
        if unicodedata.category(char) == "Cc" and char not in "\n\r\t"
    )
    private_use = sum(1 for char in text if unicodedata.category(char) == "Co")
    formula_unresolved = bool(math_formula_status(text))
    reasons: list[str] = []
    if chars == 0:
        status = "unreadable" if has_visual_content else "empty"
        reason = "no_text_visual" if has_visual_content else "blank_page"
    else:
        if surrogates:
            reasons.append("isolated_surrogate")
        if controls:
            reasons.append("control_character")
        if private_use and private_use_is_suspicious(text):
            reasons.append("private_use_characters")
        if any(char in text for char in math_private_chars):
            reasons.append("symbol_font_suspected")
        if formula_unresolved:
            reasons.append("math_syntax_error")
        if replacements >= 3 and ratio >= 0.01:
            reasons.append("replacement_characters")
        elif replacements:
            reasons.append("replacement_characters_minor")
        if has_image_content or has_substantial_vector:
            reasons.append("unprocessed_visual")
        if reasons:
            hard = any(
                code in {
                    "isolated_surrogate",
                    "control_character",
                    "private_use_characters",
                    "symbol_font_suspected",
                    "math_syntax_error",
                    "replacement_characters",
                }
                for code in reasons
            )
            status = "needs_review" if hard else "warning"
            reason = reasons[0]
        else:
            status = "complete"
            reason = ""
    return {
        "page": page_index + 1,
        "page_idx": page_index,
        "chars": chars,
        "replacement_count": replacements,
        "replacement_ratio": round(ratio, 6),
        "isolated_surrogate_count": surrogates,
        "control_character_count": controls,
        "private_use_count": private_use,
        "source_fonts": list(source_fonts)[:20],
        "formula_syntax_error": formula_unresolved,
        "reasons": reasons,
        "empty": chars == 0,
        "has_visual_content": bool(has_visual_content),
        "has_image_content": bool(has_visual_content if has_image_content is None else has_image_content),
        "has_substantial_vector": bool(has_substantial_vector),
        "parser_signature": str(parser_signature)[:200],
        "strategy": PDF_PAGE_QUALITY_STRATEGY,
        "quality_version": QUALITY_VERSION,
        "status": status,
        "reason": reason,
    }


def _pdf_text_and_blocks(
    source_path: Path, *, parser_signature: str = ""
) -> tuple[str, list[dict[str, Any]], dict[str, Any]] | None:
    """Real per-page text plus a page-level replacement-character quality map.

    The plain-text projection keeps its historical page headers for readability;
    the public IR gets one block per non-empty page with the parser's true
    zero-based ``page_idx``. Blank pages remain gaps in the sequence, not
    renumbered content.  A blank page with visible content is marked
    ``unreadable``; a genuinely blank page remains ``empty`` and no text is
    invented.
    """
    try:
        import pymupdf
    except Exception:
        return None
    try:
        with pymupdf.open(source_path) as document:
            blocks: list[dict[str, Any]] = []
            lines: list[str] = []
            pages: list[dict[str, Any]] = []
            for page_index, page in enumerate(document):
                # Preserve unknown Unicode as U+FFFD instead of plausible
                # glyph-CID characters, so quality checks can detect damage.
                flags = pymupdf.TEXTFLAGS_TEXT & ~getattr(pymupdf, "TEXT_CID_FOR_UNKNOWN_UNICODE", 128)
                text = (page.get_text("text", flags=flags) or "").strip()
                has_images, substantial_image, has_drawings, substantial_vector = pdf_visual_facts(page)
                has_visual = has_images or has_drawings
                try:
                    fonts = sorted({str(row[3])[:120] for row in page.get_fonts(full=True) if len(row) > 3 and row[3]})[:20]
                except Exception:
                    fonts = []
                quality = _pdf_page_quality(
                    text,
                    page_index=page_index,
                    has_visual_content=has_visual,
                    parser_signature=parser_signature,
                    source_fonts=fonts,
                    math_private_chars=pdf_math_private_chars(page, text),
                    has_image_content=substantial_image,
                    has_substantial_vector=substantial_vector,
                )
                pages.append(quality)
                if not text:
                    continue
                blocks.append(
                    {
                        "type": "text",
                        "text": text,
                        "page_idx": page_index,
                        "quality_status": quality["status"],
                        "quality_reason": quality["reason"],
                    }
                )
                lines.append(f"--- Page {page_index + 1} ---\n{text}")
            if not blocks:
                blocks = [{"type": "page_quality", "text": "", "page_idx": row["page_idx"]} for row in pages]
            summary = {
                "schema_version": 1,
                "strategy": PDF_PAGE_QUALITY_STRATEGY,
                "quality_version": QUALITY_VERSION,
                "parser_signature": str(parser_signature)[:200],
                "page_count": len(pages),
                "pages": pages,
                "needs_review_pages": [row["page"] for row in pages if row["status"] in ("needs_review", "unreadable")],
                "warning_pages": [row["page"] for row in pages if row["status"] == "warning"],
                "empty_pages": [row["page"] for row in pages if row["status"] == "empty"],
            }
            return "\n\n".join(lines), blocks, summary
    except Exception:
        return None


class TextOnlyParser:
    """Built-in PDF/Office/EPUB/text-file extraction with no external engine."""

    name = "text_only"
    needs_local_models = False
    #: v2 adds OMML-preserving PPT extraction, v3 fixes Office compatibility
    #: branches, v4 adds the PDF page-level replacement-character gate, and v5
    #: adds surrogate/control/formula checks. Every version bump keeps older
    #: caches from being presented as complete.
    ENGINE_VERSION = "builtin-v7"

    @classmethod
    def is_available(cls) -> bool:
        return True

    def resolve_config(self) -> dict[str, Any]:
        return {}

    def supported_formats(self) -> frozenset[str]:
        return SUPPORTED_DOC_EXTENSIONS

    def signature(self, _config: dict[str, Any]) -> ParserSignature:
        return ParserSignature.build("text_only", self.ENGINE_VERSION, {})

    def is_ready(self, _config: dict[str, Any]) -> ReadinessReport:
        return ReadinessReport(ready=True)

    def parse(
        self,
        source_path: Path,
        workdir: Path,
        *,
        config: dict[str, Any],
        on_output: Optional[Callable[[str], None]] = None,
    ) -> None:
        del config
        source_path = Path(source_path)
        if on_output:
            on_output(f"Extracting plain text from {source_path.name}...")

        blocks: list[dict[str, Any]] | None = None
        page_quality: dict[str, Any] | None = None
        signature_hash = self.signature({}).hash()
        try:
            if source_path.suffix.lower() == ".pptx":
                text, blocks = _pptx_text_and_blocks(source_path)
            elif source_path.suffix.lower() == ".pdf":
                pdf_result = _pdf_text_and_blocks(
                    source_path, parser_signature=signature_hash
                )
                if pdf_result is not None:
                    text, blocks, page_quality = pdf_result
                else:
                    text = extract_text_from_path(
                        source_path, max_bytes=DocumentValidator.MAX_FILE_SIZE, max_chars=None
                    )
            else:
                text = extract_text_from_path(
                    source_path, max_bytes=DocumentValidator.MAX_FILE_SIZE, max_chars=None
                )
        except (DocumentExtractionError, OSError, ValueError) as exc:
            raise ParserError(
                f"text-only extraction failed for {source_path.name}: {exc}"
            ) from exc

        stem = source_path.stem
        # A PDF can contain an isolated UTF-16 surrogate in its text layer. It
        # cannot be encoded as plain UTF-8 markdown; keeping the structured
        # JSON authoritative (with a backslash-escaped surrogate in markdown)
        # lets the quality analyzer report the defect instead of crashing the
        # parse or silently deleting the character.
        has_surrogate = any(
            unicodedata.category(char) == "Cs" for char in text
        )
        (workdir / f"{stem}.md").write_text(
            text,
            encoding="utf-8",
            errors="backslashreplace" if has_surrogate else "strict",
        )
        if blocks is not None:
            (workdir / f"{stem}_content_list.json").write_text(
                json.dumps(
                    blocks,
                    ensure_ascii=any(
                        unicodedata.category(char) == "Cs"
                        for char in json.dumps(blocks, ensure_ascii=False)
                    ),
                    indent=2,
                ),
                encoding="utf-8",
            )
        if page_quality is not None:
            (workdir / f"{stem}_page_quality.json").write_text(
                json.dumps(page_quality, ensure_ascii=False, indent=2),
                encoding="utf-8",
            )


__all__ = ["TextOnlyParser"]
