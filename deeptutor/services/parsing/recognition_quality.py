"""Deterministic quality and physical-coverage reporting for recognition.

Nothing here edits text.  In particular, U+FFFD is counted (not deleted),
isolated UTF-16 surrogates are reported (not replaced), and a formula
difference is surfaced (not auto-corrected).  ``pass`` only means the checks in
this module found no warning; it is never an accuracy guarantee.

The analyzer reads the physical source only for page/slide counts and for
empty-vs-visual classification.  It never invokes a parser, OCR/VLM model,
embedding model or network client.
"""

from __future__ import annotations

import io
from pathlib import Path
import re
from typing import Any, Mapping, Sequence
import unicodedata
import zipfile

from defusedxml import ElementTree as ET

from deeptutor.services.parsing.office_math import math_formula_status
from deeptutor.subjects.learning import quality_policy

QUALITY_VERSION = "doc-quality-v2"
REPLACEMENT_ERROR_MIN = 3
REPLACEMENT_ERROR_RATIO = 0.01
_MAX_FORMULA_TEXT = 20_000

_ISSUE_CODES = {
    "replacement_character",
    "isolated_surrogate",
    "control_character",
    "private_use_character",
    "symbol_font_suspected",
    "math_syntax_error",
    "formula_text_mixed",
    "formula_symbol_conflict",
    "formula_object_unresolved",
    "formula_object_missing",
    "empty_visual_page",
    "missing_page",
    "unsupported_asset",
    "unprocessed_visual",
    "unknown_block",
    "legacy_coverage_unknown",
    "settings_outdated",
}


def _issue(
    code: str,
    severity: str,
    *,
    page: int | None = None,
    slide: int | None = None,
    block_ids: Sequence[str] = (),
    evidence_kind: str = "deterministic",
) -> dict[str, Any]:
    if code not in _ISSUE_CODES:
        raise ValueError(f"unknown quality issue code: {code}")
    return {
        "code": code,
        "severity": severity,
        "page": page,
        "slide": slide,
        "block_ids": [str(item)[:160] for item in block_ids if item],
        "evidence_kind": evidence_kind,
    }


def _safe_page(value: Any) -> int | None:
    return value if type(value) is int and value >= 1 else None


def _block_ids(block: Mapping[str, Any]) -> list[str]:
    value = block.get("block_id")
    return [value] if isinstance(value, str) and value else []


def _text_metrics(text: str) -> dict[str, int]:
    replacements = text.count("\ufffd")
    surrogates = sum(1 for char in text if unicodedata.category(char) == "Cs")
    controls = sum(
        1
        for char in text
        if unicodedata.category(char) == "Cc" and char not in "\n\r\t"
    )
    private_use = sum(1 for char in text if unicodedata.category(char) == "Co")
    return {
        "chars": len(text),
        "replacement_count": replacements,
        "isolated_surrogate_count": surrogates,
        "control_character_count": controls,
        "private_use_count": private_use,
    }


def _math_balance_issue(text: str) -> bool:
    """Conservative syntax checks; no full LaTeX compiler is attempted."""

    value = str(text or "")
    if not value:
        return False
    if math_formula_status(value):
        return True
    if value.count(r"\left") != value.count(r"\right"):
        return True
    # Count unescaped braces. This catches truncated formulas while allowing
    # ordinary prose braces in text blocks (only formula blocks are passed).
    escaped = value.replace(r"\{", "").replace(r"\}", "")
    if escaped.count("{") != escaped.count("}"):
        return True
    environments = []
    for action, name in re.findall(r"\\(begin|end)\{([^{}]+)\}", value):
        if action == "begin":
            environments.append(name)
        elif not environments or environments.pop() != name:
            return True
    return bool(environments)


def _looks_math_mixed(text: str) -> bool:
    """A deliberately narrow heuristic, never used to alter the text."""

    value = str(text or "")
    if len(value) < 120:
        return False
    commands = re.findall(r"\\[A-Za-z]+", value)
    if len(set(commands)) < 2:
        return False
    math_chars = sum(char in "\\^_{}$" for char in value)
    prose_chars = sum(char.isalpha() or "\u4e00" <= char <= "\u9fff" for char in value)
    return prose_chars >= 40 and math_chars / max(1, len(value)) >= 0.12


def _strip_math_wrappers(text: str) -> str:
    value = str(text or "").strip()
    while len(value) >= 2 and value.startswith("$") and value.endswith("$"):
        value = value[1:-1].strip()
    return " ".join(value.split())


def _script_tokens(text: str) -> list[str]:
    compact = "".join(text.split())
    return [
        marker + (braced if braced else single)
        for marker, braced, single in re.findall(
            r"([_^])(?:\{([^{}]*)\}|(\\[A-Za-z]+|[A-Za-z0-9+-]))", compact
        )
    ]


def formula_symbol_conflicts(base: str, candidate: str) -> list[dict[str, str]]:
    """Return conservative, review-only differences between two transcripts.

    Only substitutions with a known high-risk shape are reported. Formatting
    whitespace is ignored; no union-find, "best candidate" vote or automatic
    correction happens here.
    """

    def comparable(text):
        # Only the comparison view is normalized; stored source is untouched.
        result = unicodedata.normalize("NFKC", _strip_math_wrappers(text))
        return result.replace("α", r"\alpha ").replace("ρ", r"\rho ").replace("−", "-")

    left = comparable(base)
    right = comparable(candidate)
    if not left or not right or left == right:
        return []
    # Whitespace-only differences are formatting, not a conflict.
    if "".join(left.split()) == "".join(right.split()):
        return []
    conflicts: list[dict[str, str]] = []
    checks = (
        (r"\\alpha(?![A-Za-z])", r"(?<![\\A-Za-z])a(?![A-Za-z])", "alpha_vs_a"),
        (r"\\rho(?![A-Za-z])", r"(?<![\\A-Za-z])p(?![A-Za-z])", "rho_vs_p"),
    )
    for symbol, plain, name in checks:
        if re.search(symbol, left) and re.search(plain, right):
            conflicts.append({"kind": name})
        elif re.search(symbol, right) and re.search(plain, left):
            conflicts.append({"kind": name})
    compact_left = "".join(left.split())
    compact_right = "".join(right.split())
    if ("-" in compact_left) != ("-" in compact_right):
        conflicts.append({"kind": "minus_presence"})
    if "+" in compact_left and "-" in compact_right and "+" not in compact_right:
        conflicts.append({"kind": "plus_vs_minus"})
    if "-" in compact_left and "+" in compact_right and "-" not in compact_right:
        conflicts.append({"kind": "minus_vs_plus"})
    if re.findall(r"(?<!\\)[+-]", compact_left) != re.findall(r"(?<!\\)[+-]", compact_right):
        conflicts.append({"kind": "sign_sequence"})
    if _script_tokens(left) != _script_tokens(right):
        conflicts.append({"kind": "script_difference"})
    seen: set[str] = set()
    return [row for row in conflicts if not (row["kind"] in seen or seen.add(row["kind"]))]


_PAGE_NUMBER_RE = re.compile(r"^(?:page\s*)?[0-9ivxlcdm]{1,12}$", re.IGNORECASE)


def _page_number_only(text: str) -> bool:
    compact = " ".join(text.split())
    return bool(compact) and bool(_PAGE_NUMBER_RE.fullmatch(compact))


def _pdf_source_fonts(page: Any) -> list[str]:
    try:
        rows = page.get_fonts(full=True) or []
    except Exception:
        return []
    return sorted({str(row[3])[:120] for row in rows if len(row) > 3 and row[3]})[:20]


def _pdf_content_kind(text: str, has_image: bool, has_vector: bool) -> str:
    if not text and not has_image and not has_vector:
        return "empty"
    if _page_number_only(text) and not has_image and not has_vector:
        return "decorative"
    if text and (has_image or has_vector):
        return "mixed"
    if text:
        return "text"
    if has_image:
        return "image"
    return "vector"


def pdf_math_private_chars(page: Any, text: str) -> str:
    if not any(unicodedata.category(char) == "Co" for char in text):
        return ""
    import pymupdf

    data = page.get_text("dict", flags=pymupdf.TEXTFLAGS_DICT & ~pymupdf.TEXT_PRESERVE_IMAGES)
    return "".join(sorted({
        char for block in data["blocks"] for line in block.get("lines", [])
        for span in line["spans"]
        if re.search(r"symbol|mt.?extra|math", span.get("font", ""), re.I)
        for char in span["text"] if unicodedata.category(char) == "Co"
    }))


def pdf_visual_facts(page: Any) -> tuple[bool, bool, bool, bool]:
    """Inspect displayed placements, including inline images and excluding unused resources."""
    import pymupdf

    bounds = page.rect
    area = max(1.0, bounds.get_area())
    images = [pymupdf.Rect(info["bbox"]) * page.rotation_matrix & bounds for info in page.get_image_info()]
    visible = [rect for rect in images if not rect.is_empty]
    # Small marginal images on a text page commonly represent logos or footers.
    # On a page without text their presence still prevents a blank-page verdict.
    instructional = any(
        rect.get_area() / area >= 0.01
        or (rect.y1 > bounds.height * 0.10 and rect.y0 < bounds.height * 0.90)
        for rect in visible
    )
    vectors = []
    for drawing in page.get_drawings():
        rect = drawing["rect"] * page.rotation_matrix & bounds
        items = drawing.get("items") or ()
        # PowerPoint's PDF export paints a page-sized white rectangle even
        # when the original slide is blank. Verify geometry AND paint.
        if (drawing.get("type") == "f" and len(items) == 1 and items[0][0] == "re"
                and drawing.get("fill") in {(1.0,), (1.0, 1.0, 1.0)}
                and rect.get_area() >= area * 0.995):
            continue
        vectors.append(rect)
    vector_area = sum(rect.get_area() for rect in vectors)
    return bool(visible), instructional, bool(vectors), vector_area / area >= 0.01


def _source_pdf_units(path: Path) -> list[dict[str, Any]]:
    try:
        import pymupdf

        rows: list[dict[str, Any]] = []
        with pymupdf.open(path) as document:
            for index in range(document.page_count):
                unknown = {"page": index + 1, "slide": None, "source_kind": "pdf",
                           "has_text": None, "has_visual": None, "has_visible_content": None,
                           "facts_known": False, "content_kind": "unknown"}
                if document.needs_pass:
                    rows.append({**unknown, "reason": "encrypted_pdf"})
                    continue
                try:
                    page = document[index]
                    text = (page.get_text("text") or "").strip()
                    has_image, substantial_image, has_vector, substantial_vector = pdf_visual_facts(page)
                    fonts = _pdf_source_fonts(page)
                    private_use = sum(1 for char in text if unicodedata.category(char) == "Co")
                    content_kind = _pdf_content_kind(text, has_image, has_vector)
                    rows.append(
                        {
                            "page": index + 1,
                            "slide": None,
                            "source_kind": "pdf",
                            "has_text": bool(text),
                            "has_visual": has_image or has_vector,
                            "has_image": has_image,
                            "has_substantial_image": substantial_image,
                            "has_vector": has_vector,
                            "has_substantial_vector": substantial_vector,
                            "has_visible_content": bool(text or has_image or has_vector),
                            "text_chars": len(text),
                            "text_preview": " ".join(text.split())[:120],
                            "private_use_count": private_use,
                            "source_fonts": fonts,
                            "math_private_chars": pdf_math_private_chars(page, text),
                            "content_kind": content_kind,
                            "facts_known": True,
                            "reason": "" if content_kind != "empty" else "blank_page",
                        }
                    )
                except (RuntimeError, ValueError, OSError):
                    rows.append({**unknown, "reason": "page_unreadable"})
        return rows
    except Exception:
        return []


def _pptx_shape_facts(shapes, *, text_parts: list[str]) -> tuple[bool, bool, bool, bool]:
    has_text = False
    has_image = False
    has_vector = False
    has_table = False
    for shape in shapes:
        children = getattr(shape, "shapes", None)
        if children is not None:
            child = _pptx_shape_facts(children, text_parts=text_parts)
            has_text, has_image, has_vector, has_table = (
                has_text or child[0], has_image or child[1],
                has_vector or child[2], has_table or child[3],
            )
            continue
        shape_type = getattr(shape, "shape_type", None)
        type_name = str(getattr(shape_type, "name", shape_type or "")).upper()
        if getattr(shape, "has_table", False):
            has_table = True
            has_text = has_text or any(
                cell.text.strip() for row in shape.table.rows for cell in row.cells
            )
        if type_name in {
            "PICTURE", "CHART", "EMBEDDED_OLE_OBJECT", "LINKED_OLE_OBJECT",
        } or getattr(shape, "has_chart", False):
            has_image = True
        elif type_name in {"AUTO_SHAPE", "FREEFORM", "LINE", "GROUP"}:
            has_vector = True
        text = getattr(shape, "text", "")
        if isinstance(text, str) and text.strip():
            has_text = True
            text_parts.append(text)
    return has_text, has_image, has_vector, has_table


def _pptx_row(*, slide: int, has_text: bool | None, has_image: bool | None,
               has_vector: bool | None, text_parts: list[str], hidden: bool | None,
               facts_known: bool, reason: str = "") -> dict[str, Any]:
    visible = None if has_text is None and has_image is None and has_vector is None else bool(
        has_text or has_image or has_vector
    )
    text = "\n".join(text_parts)
    private_use = sum(1 for char in text if unicodedata.category(char) == "Co")
    if not facts_known:
        content_kind = "unknown"
    elif not visible:
        content_kind = "empty"
    elif has_text and (has_image or has_vector):
        content_kind = "mixed"
    elif has_text:
        content_kind = "text"
    elif has_image:
        content_kind = "image"
    else:
        content_kind = "vector"
    return {
        "page": None, "slide": slide, "source_kind": "pptx", "has_text": has_text,
        "has_visual": None if has_image is None and has_vector is None else bool(has_image or has_vector),
        "has_image": has_image, "has_vector": has_vector,
        "has_visible_content": visible, "text_chars": len(text),
        "text_preview": " ".join(text.split())[:120],
        "private_use_count": private_use, "source_fonts": [],
        "content_kind": content_kind, "facts_known": facts_known,
        "hidden": hidden, "reason": reason,
    }


def _source_pptx_units(path: Path) -> list[dict[str, Any]]:
    try:
        from pptx import Presentation

        presentation = Presentation(io.BytesIO(path.read_bytes()))
        rows: list[dict[str, Any]] = []
        for index, slide in enumerate(presentation.slides):
            text_parts: list[str] = []
            has_text, has_image, has_vector, _has_table = _pptx_shape_facts(
                slide.shapes, text_parts=text_parts
            )
            hidden = str(slide._element.get("show") or "1").lower() in {"0", "false"}
            rows.append(_pptx_row(
                slide=index + 1, has_text=has_text, has_image=has_image,
                has_vector=has_vector, text_parts=text_parts, hidden=hidden,
                facts_known=True,
            ))
        return rows
    except Exception:
        pass
    try:
        with zipfile.ZipFile(path) as archive:
            from deeptutor.utils.document_images import pptx_ordered_slide_names

            names = pptx_ordered_slide_names(archive)
            rows: list[dict[str, Any]] = []
            for index, name in enumerate(names):
                try:
                    root = ET.fromstring(archive.read(name))
                    texts = [str(value) for value in root.itertext() if str(value).strip()]
                    text = "\n".join(texts)
                    # DrawingML blips are images; shape trees are vectors.
                    has_image = any(node.tag.endswith("}blip") for node in root.iter())
                    has_vector = any(
                        node.tag.endswith("}sp") or node.tag.endswith("}cxnSp")
                        for node in root.iter()
                    )
                    rows.append(_pptx_row(
                        slide=index + 1, has_text=bool(text.strip()), has_image=has_image,
                        has_vector=has_vector, text_parts=texts,
                        hidden=str(root.get("show") or "1").lower() in {"0", "false"}, facts_known=True,
                    ))
                except Exception:
                    rows.append(_pptx_row(
                        slide=index + 1, has_text=None, has_image=None,
                        has_vector=None, text_parts=[], hidden=None, facts_known=False,
                        reason="slide_xml_unreadable",
                    ))
            return rows
    except Exception:
        return []


_IMAGE_SUFFIXES = {".png", ".jpg", ".jpeg", ".webp", ".gif", ".bmp"}


def _source_image_units(path: Path) -> list[dict[str, Any]]:
    """One image is one physical unit; invalid image evidence is unknown."""

    try:
        from PIL import Image

        with Image.open(path) as image:
            image.verify()
        with Image.open(path) as image:
            width, height = image.size
            mode = image.mode
        return [{
            "page": 1, "slide": None, "source_kind": "image", "has_text": False, "has_visual": True,
            "has_image": True, "has_vector": False, "has_visible_content": True,
            "text_chars": 0, "private_use_count": 0, "source_fonts": [],
            "content_kind": "image", "facts_known": True, "reason": "",
            "width": int(width), "height": int(height), "image_mode": str(mode)[:20],
        }]
    except Exception:
        return [{
            "page": 1, "slide": None, "source_kind": "image", "has_text": None, "has_visual": None,
            "has_image": None, "has_vector": None, "has_visible_content": None,
            "text_chars": None, "private_use_count": None, "source_fonts": [],
            "content_kind": "unknown", "facts_known": False,
            "reason": "image_unreadable",
        }]


def source_units(path: Path | None) -> list[dict[str, Any]]:
    """Read-only physical page/slide facts; empty means coverage unknown."""

    if path is None:
        return []
    source = Path(path)
    suffix = source.suffix.lower()
    if suffix == ".pdf":
        return _source_pdf_units(source)
    if suffix == ".pptx":
        return _source_pptx_units(source)
    if suffix in _IMAGE_SUFFIXES:
        return _source_image_units(source)
    return []


def _unit_key(block: Mapping[str, Any]) -> tuple[str, int] | None:
    page = block.get("page")
    slide = block.get("slide")
    if type(page) is int and page >= 1 and slide is None:
        return ("page", page)
    if type(slide) is int and slide >= 1 and page is None:
        return ("slide", slide)
    return None


def _dedupe_issues(issues: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    seen: set[tuple[Any, ...]] = set()
    for raw in issues:
        if not isinstance(raw, Mapping):
            continue
        row = {
            "code": str(raw.get("code") or ""),
            "severity": str(raw.get("severity") or "warning"),
            "page": _safe_page(raw.get("page")),
            "slide": _safe_page(raw.get("slide")),
            "block_ids": list(raw.get("block_ids") or []),
            "evidence_kind": str(raw.get("evidence_kind") or "deterministic"),
        }
        if row["code"] not in _ISSUE_CODES:
            continue
        key = (
            row["code"],
            row["severity"],
            row["page"],
            row["slide"],
            tuple(row["block_ids"]),
            row["evidence_kind"],
        )
        if key in seen:
            continue
        seen.add(key)
        out.append(row)
    return out


def private_use_is_suspicious(text: str, kind: str = "text") -> bool:
    """PUA is recorded, but icon-only glyphs are not automatically corruption.

    A formula or mixed prose/formula context carries a replacement risk. A
    standalone PUA glyph can be a legitimate icon-font codepoint and is left
    for review without claiming a specific lost symbol.
    """

    if kind == "formula":
        return True
    compact = str(text or "").strip()
    if not compact:
        return False
    return any(
        any(unicodedata.category(char) == "Co" for char in line)
        and any(char.isalnum() or char in "=+-*/^_{}" for char in line)
        for line in compact.splitlines()
    )


def has_visible_content(row: Mapping[str, Any]) -> bool:
    value = row.get("has_visible_content")
    if value is None:
        return bool(row.get("has_text") or row.get("has_visual"))
    return bool(value)


def analyze_document(
    source_path: Path | None,
    blocks: Sequence[Mapping[str, Any]],
    *,
    comparisons: Sequence[Mapping[str, Any]] = (),
    legacy_coverage_unknown: bool = False,
    quality_version: str = QUALITY_VERSION,
) -> dict[str, Any]:
    """Return ``quality``, ``coverage``, ``issues``, ``metrics`` and ``review``."""

    if quality_version != QUALITY_VERSION:
        raise ValueError("unsupported quality version")
    normalized_blocks = [dict(block) for block in blocks if isinstance(block, Mapping)]
    issues: list[dict[str, Any]] = []
    metrics = {
        "chars": 0,
        "replacement_count": 0,
        "replacement_ratio": 0.0,
        "isolated_surrogate_count": 0,
        "control_character_count": 0,
        "private_use_count": 0,
        "block_count": len(normalized_blocks),
        "physical_units": None,
        "recognized_units": 0,
        "needs_review_units": 0,
        "empty_units": 0,
        "unprocessed_units": 0,
        "missing_units": 0,
        "formula_symbol_conflicts": 0,
        "quality_version": quality_version,
    }

    by_unit: dict[tuple[str, int], list[dict[str, Any]]] = {}
    for block in normalized_blocks:
        block_issues = [
            dict(row) for row in block.get("issues") or [] if isinstance(row, Mapping)
        ]
        page = _safe_page(block.get("page"))
        slide = _safe_page(block.get("slide"))
        ids = _block_ids(block)
        text = str(block.get("text") or "")
        text_metrics = _text_metrics(text)
        metrics["chars"] += text_metrics["chars"]
        metrics["replacement_count"] += text_metrics["replacement_count"]
        metrics["isolated_surrogate_count"] += text_metrics["isolated_surrogate_count"]
        metrics["control_character_count"] += text_metrics["control_character_count"]
        metrics["private_use_count"] += text_metrics["private_use_count"]

        if text_metrics["replacement_count"]:
            ratio = text_metrics["replacement_count"] / max(1, text_metrics["chars"])
            severity = (
                "error"
                if text_metrics["replacement_count"] >= REPLACEMENT_ERROR_MIN
                and ratio >= REPLACEMENT_ERROR_RATIO
                else "warning"
            )
            block_issues.append(
                _issue(
                    "replacement_character",
                    severity,
                    page=page,
                    slide=slide,
                    block_ids=ids,
                )
            )
        if text_metrics["isolated_surrogate_count"]:
            block_issues.append(
                _issue(
                    "isolated_surrogate",
                    "error",
                    page=page,
                    slide=slide,
                    block_ids=ids,
                )
            )
        if text_metrics["control_character_count"]:
            block_issues.append(
                _issue(
                    "control_character",
                    "warning",
                    page=page,
                    slide=slide,
                    block_ids=ids,
                )
            )
        if text_metrics["private_use_count"] and private_use_is_suspicious(text, str(block.get("kind") or "")):
            block_issues.append(
                _issue(
                    "private_use_character",
                    "warning",
                    page=page,
                    slide=slide,
                    block_ids=ids,
                    evidence_kind="deterministic",
                )
            )
        if block.get("font_symbol_suspected"):
            block_issues.append(
                _issue(
                    "symbol_font_suspected",
                    "warning",
                    page=page,
                    slide=slide,
                    block_ids=ids,
                    evidence_kind="heuristic",
                )
            )
        if block.get("kind") == "formula" and _math_balance_issue(text):
            block_issues.append(
                _issue(
                    "math_syntax_error",
                    "warning",
                    page=page,
                    slide=slide,
                    block_ids=ids,
                )
            )
        if block.get("kind") == "text" and _looks_math_mixed(text):
            block_issues.append(
                _issue(
                    "formula_text_mixed",
                    "warning",
                    page=page,
                    slide=slide,
                    block_ids=ids,
                    evidence_kind="heuristic",
                )
            )
        issues.extend(block_issues)
        key = _unit_key(block)
        if key is not None:
            by_unit.setdefault(key, []).append(block)

    for row in comparisons:
        if not isinstance(row, Mapping):
            continue
        base = str(row.get("base") or row.get("base_text") or "")
        candidate = str(row.get("candidate") or row.get("candidate_text") or "")
        conflicts = formula_symbol_conflicts(base, candidate)
        if not conflicts:
            continue
        metrics["formula_symbol_conflicts"] += len(conflicts)
        page = _safe_page(row.get("page"))
        slide = _safe_page(row.get("slide"))
        block_id = row.get("block_id")
        issues.append(
            _issue(
                "formula_symbol_conflict",
                "warning",
                page=page,
                slide=slide,
                block_ids=[str(block_id)] if block_id else [],
                evidence_kind="comparison",
            )
        )

    formula_objects: dict[int, list[dict[str, Any]]] = {}
    incomplete_slides = set()
    catalog_failed = False
    if source_path is not None and source_path.suffix.lower() == ".pptx":
        from deeptutor.services.parsing import pptx_formula_objects
        try:
            catalog = pptx_formula_objects.collect_pptx_objects(source_path)
            formula_objects = pptx_formula_objects.objects_by_slide(catalog)
            incomplete_slides = {r["slide"] for r in catalog["slides"] if not r["inventory_complete"]}
            metrics["formula_objects_expected"] = catalog.get("counts", {}).get("expected", 0)
            metrics["formula_objects_resolved"] = catalog.get("counts", {}).get("resolved", 0)
        except Exception:
            catalog_failed = True
    physical = source_units(source_path)
    unit_name = "page" if physical and physical[0].get("page") else "slide"
    units: list[dict[str, Any]] = []
    if physical:
        metrics["physical_units"] = len(physical)
        for row in physical:
            key = ("page", int(row["page"])) if row.get("page") else ("slide", int(row["slide"]))
            present = by_unit.get(key, [])
            page = key[1] if key[0] == "page" else None
            slide = key[1] if key[0] == "slide" else None
            has_text = any(str(block.get("text") or "").strip() for block in present)
            has_visual_block = any(
                block.get("kind") in {"image", "chart"} for block in present
            )
            content_kind = str(row.get("content_kind") or "")
            facts_unknown = (
                row.get("facts_known") is False
                or row.get("has_text") is None
                or row.get("has_visual") is None
            )
            # A vector line/footer on a text page is not proof that an
            # instructional figure was skipped. Images are stronger evidence;
            # a page with no text at all is handled below as visual content.
            if ((row.get("has_substantial_image", row.get("has_image")) or row.get("has_substantial_vector"))
                    and row.get("source_kind") != "image"
                    and not has_visual_block and not any(block.get("asset_ids") for block in present)):
                issues.append(_issue("unprocessed_visual", "warning", page=page, slide=slide))
            font_chars = row.get("math_private_chars", "")
            if font_chars and any(any(char in block.get("text", "") for char in font_chars) for block in present):
                issues.append(_issue("symbol_font_suspected", "warning", page=page, slide=slide, evidence_kind="heuristic"))
            if facts_unknown:
                issues.append(_issue("legacy_coverage_unknown", "warning", page=page, slide=slide))
            formula_issues = []
            if slide and (slide in formula_objects or slide in incomplete_slides or catalog_failed):
                aligned = pptx_formula_objects.align_slide(formula_objects.get(slide, []), present)
                formula_issues = pptx_formula_objects.alignment_issues(aligned, catalog_failed or slide in incomplete_slides)
                issues.extend(_issue(code, "warning", slide=slide) for code in formula_issues)
            if present and has_text:
                unit_issues = [
                    issue
                    for issue in issues
                    if (issue.get("page") == page and page is not None)
                    or (issue.get("slide") == slide and slide is not None)
                ]
                has_visual_content = has_visual_block or any(
                    issue.get("code") in {"unprocessed_visual", "unsupported_asset"}
                    for issue in unit_issues
                )
                state = (
                    "needs_review"
                    if has_visual_content
                    or any(
                        issue.get("severity") in {"warning", "error"}
                        for issue in unit_issues
                    )
                    else "recognized"
                )
            elif formula_issues or facts_unknown:
                state = "unprocessed"
            elif present and has_visual_block:
                state = "unprocessed"
            elif content_kind in {"empty", "decorative"} and not has_visible_content(row):
                state = "empty_confirmed"
            elif content_kind in {"empty", "decorative"}:
                state = "empty_confirmed"
            elif row.get("has_visual") or content_kind in {"image", "vector", "mixed"}:
                state = "unprocessed"
                issues.append(_issue("empty_visual_page", "warning", page=page, slide=slide))
            elif row.get("has_text"):
                state = "failed"
                issues.append(_issue("missing_page", "error", page=page, slide=slide))
            elif row.get("has_visible_content") is False:
                state = "empty_confirmed"
            else:
                state = "unprocessed"
            units.append({"page": page, "slide": slide, "state": state})
        for key in sorted(set(by_unit) - {(unit_name, int(row[unit_name])) for row in physical}):
            total = len(physical)
            page = key[1] if key[0] == "page" else None
            slide = key[1] if key[0] == "slide" else None
            if key[0] != unit_name or key[1] > total:
                for block in by_unit[key]:
                    issues.append(
                        _issue(
                            "missing_page",
                            "error",
                            page=page,
                            slide=slide,
                            block_ids=_block_ids(block),
                        )
                    )
    else:
        # No trustworthy physical count: never synthesize total=max(index)+1
        # as if it were complete.
        metrics["physical_units"] = None
        for key in sorted(by_unit):
            page = key[1] if key[0] == "page" else None
            slide = key[1] if key[0] == "slide" else None
            present = by_unit[key]
            has_text = any(str(block.get("text") or "").strip() for block in present)
            units.append(
                {
                    "page": page,
                    "slide": slide,
                    "state": "recognized" if has_text else "unprocessed",
                }
            )
        issues.append(
            _issue("legacy_coverage_unknown", "info" if legacy_coverage_unknown else "warning")
        )
    issues = _dedupe_issues(issues)
    for row in units:
        state = row["state"]
        if state == "recognized":
            metrics["recognized_units"] += 1
        elif state == "needs_review":
            metrics["needs_review_units"] += 1
        elif state == "empty_confirmed":
            metrics["empty_units"] += 1
        elif state == "unprocessed":
            metrics["unprocessed_units"] += 1
        elif state == "failed":
            metrics["missing_units"] += 1
    metrics["replacement_ratio"] = (
        metrics["replacement_count"] / metrics["chars"] if metrics["chars"] else 0.0
    )
    total = metrics["physical_units"]
    complete = bool(
        total is not None
        and len(units) == total
        and all(row.get("facts_known") is not False for row in physical)
        and all(row["state"] not in {"unprocessed", "failed", "unsupported"} for row in units)
    )
    coverage = {"total": total, "units": units, "complete": complete}
    # One C03 interpretation feeds the legacy aggregate.  Keeping the result
    # shape unchanged is deliberate: persisted recognition artifacts have a
    # strict schema, while unit-level dimensions are projected by readers.
    canonical_units = quality_policy.from_coverage(units, issues)
    quality = (
        "unknown"
        if legacy_coverage_unknown
        else quality_policy.aggregate_quality(canonical_units, total)
    )
    return {
        "quality": quality,
        "coverage": coverage,
        "issues": issues,
        "metrics": metrics,
        "review": "unreviewed",
        "quality_version": quality_version,
        "source_units": physical,
    }


__all__ = [
    "QUALITY_VERSION",
    "REPLACEMENT_ERROR_MIN",
    "REPLACEMENT_ERROR_RATIO",
    "analyze_document",
    "formula_symbol_conflicts",
    "source_units",
]
