"""Lossless conversion of parser IR blocks into recognition blocks.

MinerU's ``content_list`` is structurally richer than the legacy reader.  The
old projection copied only ``text``/``content`` and therefore silently dropped
``list_items``, ``table_body``, captions and image-only blocks.  This module
keeps one recognition block per upstream block, preserves order, and produces a
separate text projection for the legacy ``source_blocks`` contract.

The converter never fetches a URL, never invokes a parser/model and never
returns an asset path in public output.  Asset paths are only retained in the
private ``asset_sources`` map for the caller that will copy them into the
revision's controlled ``assets/`` directory.
"""

from __future__ import annotations

from dataclasses import dataclass, field
import hashlib
from html import unescape
from html.parser import HTMLParser
from pathlib import Path
import re
from typing import Any, Mapping, Sequence

from .recognition_contracts import (
    MAX_ASSET_BYTES,
    MAX_BLOCKS,
    MAX_TEXT_CODEPOINTS,
    RecognitionContractError,
    validate_bbox,
)

_TEXT_CAPTION_FIELDS = (
    "table_caption",
    "table_footnote",
    "image_caption",
    "image_footnote",
    "chart_caption",
    "chart_footnote",
)
@dataclass
class NormalizationResult:
    """One normalized block per input block plus private asset materialization."""

    blocks: list[dict[str, Any]] = field(default_factory=list)
    assets: list[dict[str, Any]] = field(default_factory=list)
    asset_sources: dict[str, Path] = field(default_factory=dict)
    issues: list[dict[str, Any]] = field(default_factory=list)

    def public(self) -> dict[str, Any]:
        return {
            "blocks": [dict(block) for block in self.blocks],
            "assets": [dict(asset) for asset in self.assets],
            "issues": [dict(issue) for issue in self.issues],
        }


def _safe_text(value: Any) -> str:
    # Control characters and isolated surrogates are preserved so the quality
    # analyzer can report them. Sanitizing here would hide the very defect the
    # recognition contract requires us to surface.
    return value if isinstance(value, str) else ""


def _string_list(value: Any) -> list[str]:
    if isinstance(value, str):
        return [value] if value.strip() else []
    if not isinstance(value, (list, tuple)):
        return []
    out: list[str] = []
    for item in value:
        if isinstance(item, str) and item.strip():
            out.append(item.strip())
        elif isinstance(item, Mapping):
            text = _safe_text(item.get("text") or item.get("content"))
            if text.strip():
                out.append(text.strip())
    return out


def _captions(block: Mapping[str, Any]) -> list[str]:
    out: list[str] = []
    for key in _TEXT_CAPTION_FIELDS:
        for item in _string_list(block.get(key)):
            if item not in out:
                out.append(item)
    return out


def _list_text(block: Mapping[str, Any]) -> str:
    items = _string_list(block.get("list_items"))
    if not items:
        return _safe_text(block.get("text") or block.get("content")).strip()
    ordered = str(block.get("list_type") or "").lower() in {
        "ordered",
        "number",
        "numbered",
        "ol",
    }
    lines: list[str] = []
    for index, item in enumerate(items, 1):
        clean = " ".join(item.split())
        prefix = f"{index}." if ordered else "-"
        lines.append(f"{prefix} {clean}")
    return "\n".join(lines)


class _TableHTMLParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.rows: list[list[dict[str, Any]]] = []
        self._row: list[dict[str, Any]] | None = None
        self._cell: dict[str, Any] | None = None
        self._parts: list[str] = []
        self.malformed = False
        self.saw_table = False

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        name = tag.lower()
        if name == "table":
            self.saw_table = True
            return
        if name == "tr":
            self._finish_row()
            self._row = []
            return
        if name in {"td", "th"}:
            self._finish_cell()
            if self._row is None:
                self._row = []
            values = {str(key).lower(): str(value or "") for key, value in attrs}
            self._cell = {
                "header": name == "th",
                "rowspan": self._span(values.get("rowspan")),
                "colspan": self._span(values.get("colspan")),
            }
            self._parts = []
            return
        if name == "br" and self._cell is not None:
            self._parts.append(" ")

    def handle_endtag(self, tag: str) -> None:
        name = tag.lower()
        if name in {"td", "th"}:
            self._finish_cell()
        elif name == "tr":
            self._finish_row()
        elif name == "table":
            self._finish_row()

    def handle_data(self, data: str) -> None:
        if self._cell is not None:
            self._parts.append(data)

    def _span(self, raw: str | None) -> int:
        try:
            value = int(str(raw or "1").strip())
        except (TypeError, ValueError):
            self.malformed = True
            return 1
        if value < 1 or value > 100:
            self.malformed = True
            return 1
        return value

    def _finish_cell(self) -> None:
        if self._cell is None:
            return
        if self._row is None:
            self._row = []
        text = " ".join("".join(self._parts).split())
        self._row.append({**self._cell, "text": text})
        self._cell = None
        self._parts = []

    def _finish_row(self) -> None:
        self._finish_cell()
        if self._row is not None:
            if self._row:
                self.rows.append(self._row)
            self._row = None


def _expand_table(rows: Sequence[Sequence[Mapping[str, Any]]]) -> tuple[list[list[str]], list[str]]:
    grid: list[list[str | None]] = []
    spans: list[str] = []

    def ensure(row_index: int, col_index: int) -> None:
        if row_index >= MAX_BLOCKS or col_index >= 200:
            raise RecognitionContractError("table", "exceeds the table grid limit")
        while len(grid) <= row_index:
            grid.append([])
        while len(grid[row_index]) <= col_index:
            grid[row_index].append(None)

    for row_index, row in enumerate(rows):
        col_index = 0
        for cell in row:
            while True:
                ensure(row_index, col_index)
                if grid[row_index][col_index] is None:
                    break
                col_index += 1
            rowspan = max(1, min(100, int(cell.get("rowspan") or 1)))
            colspan = max(1, min(100, int(cell.get("colspan") or 1)))
            text = str(cell.get("text") or "")
            if rowspan > 1 or colspan > 1:
                spans.append(
                    f"r{row_index + 1}c{col_index + 1} rowspan={rowspan} colspan={colspan}"
                )
            for rr in range(row_index, row_index + rowspan):
                for cc in range(col_index, col_index + colspan):
                    ensure(rr, cc)
                    if rr == row_index and cc == col_index:
                        grid[rr][cc] = text
                    elif grid[rr][cc] is None:
                        # Empty continuation keeps the cell shape without
                        # inventing or duplicating content. The span note below
                        # states exactly which coordinates it covers.
                        grid[rr][cc] = ""
            col_index += colspan
    width = max((len(row) for row in grid), default=0)
    normalized: list[list[str]] = []
    for row in grid:
        normalized.append(
            [str((row[index] if index < len(row) else "") or "").replace("|", "\\|").replace("\n", " ") for index in range(width)]
        )
    return normalized, spans


def table_text(table_body: Any) -> tuple[str, bool]:
    """Return ``(readable_text, structurally_complete)`` for lazy HTML.

    The returned value is Markdown/plain text, never the original HTML. A table
    with row/column spans is expanded into its physical grid and followed by a
    deterministic span note so the relationship remains reviewable.
    """

    raw = _safe_text(table_body).strip()
    if not raw:
        return "", True
    parser = _TableHTMLParser()
    try:
        parser.feed(raw)
        parser.close()
    except Exception:
        parser.malformed = True
    if not parser.saw_table and "<" not in raw:
        return raw, True
    if not parser.rows:
        return " ".join(unescape(re.sub(r"<[^>]+>", " ", raw)).split()), False
    grid, spans = _expand_table(parser.rows)
    lines: list[str] = []
    if grid:
        lines.append("| " + " | ".join(grid[0]) + " |")
        lines.append("| " + " | ".join("---" for _ in grid[0]) + " |")
        for row in grid[1:]:
            lines.append("| " + " | ".join(row) + " |")
    if spans:
        lines.append("")
        lines.append("Table spans: " + "; ".join(spans))
    return "\n".join(lines), not parser.malformed


def _mime_from_bytes(data: bytes) -> str | None:
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if data.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if len(data) >= 12 and data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp"
    return None


def _asset_issue(block_id: str, *, page: int | None, slide: int | None, severity: str = "warning") -> dict:
    return {
        "code": "unsupported_asset",
        "severity": severity,
        "page": page,
        "slide": slide,
        "block_ids": [block_id],
        "evidence_kind": "deterministic",
    }


def _visual_issue(block_id: str, *, page: int | None, slide: int | None) -> dict:
    return {
        "code": "unprocessed_visual",
        "severity": "info",
        "page": page,
        "slide": slide,
        "block_ids": [block_id],
        "evidence_kind": "deterministic",
    }


def _unknown_issue(block_id: str, *, page: int | None, slide: int | None) -> dict:
    return {
        "code": "unknown_block",
        "severity": "warning",
        "page": page,
        "slide": slide,
        "block_ids": [block_id],
        "evidence_kind": "deterministic",
    }


def _page_fields(
    block: Mapping[str, Any],
    *,
    default_unit: str,
) -> tuple[int | None, int | None]:
    raw_page_idx = block.get("page_idx")
    raw_slide_idx = block.get("slide_idx")
    if raw_page_idx is not None:
        if type(raw_page_idx) is not int or raw_page_idx < 0:
            raise RecognitionContractError("block.page_idx", "must be a non-negative integer")
        page, slide = (None, raw_page_idx + 1) if default_unit == "slide" else (raw_page_idx + 1, None)
    elif raw_slide_idx is not None:
        if type(raw_slide_idx) is not int or raw_slide_idx < 0:
            raise RecognitionContractError("block.slide_idx", "must be a non-negative integer")
        page, slide = None, raw_slide_idx + 1
    elif default_unit == "slide" and type(block.get("slide")) is int:
        page, slide = None, block["slide"]
    elif default_unit == "page" and type(block.get("page")) is int:
        page, slide = block["page"], None
    else:
        page, slide = None, None
    if page is not None and page < 1:
        raise RecognitionContractError("block.page", "must be one-based")
    if slide is not None and slide < 1:
        raise RecognitionContractError("block.slide", "must be one-based")
    return page, slide


def _normalized_bbox(raw: Any) -> list[float] | None:
    if raw is None:
        return None
    try:
        return validate_bbox(raw)
    except RecognitionContractError:
        # MinerU may emit absolute page coordinates. The normalized contract
        # only accepts 0..1; an unknown basis must remain null, never guessed.
        return None


def _block_id(seed: str, order: int, source_id: str, kind: str) -> str:
    digest = hashlib.sha256(
        f"{seed}\0{order}\0{source_id}\0{kind}".encode("utf-8")
    ).hexdigest()[:24]
    return f"doc_{digest}"


def _text_for_block(block: Mapping[str, Any]) -> tuple[str, str, bool]:
    """Return ``(kind, text, structurally_complete)`` without duplicating raw HTML."""

    raw_type = str(block.get("type") or "").strip().lower()
    captions = _captions(block)
    if raw_type == "code":
        # Keep the unknown-kind risk until the recognition schema supports
        # code, but never trim indentation or newlines from its source.
        return "unknown", _safe_text(block.get("text") or block.get("content")), True
    if raw_type in {"text", "paragraph"}:
        return "text", _safe_text(block.get("text") or block.get("content")).strip(), True
    if raw_type in {"heading", "title"}:
        return "heading", _safe_text(block.get("text") or block.get("content")).strip(), True
    if raw_type in {"list", "list_item", "bulleted_list"}:
        body = _list_text(block)
        parts = [*captions, body] if body else captions
        return "list", "\n".join(part for part in parts if part), True
    if raw_type in {"table", "table_body"}:
        # Engines differ: MinerU uses ``table_body``/``content`` while plain
        # text fixtures and some adapters put the table in ``text``.  Dropping
        # that third spelling would silently delete a header and its units.
        body, complete = table_text(
            block.get("table_body")
            or block.get("content")
            or block.get("text")
        )
        parts = [*captions, body] if body else captions
        return "table", "\n\n".join(part for part in parts if part), complete
    if raw_type in {"equation", "formula", "interline_equation"}:
        text = block.get("text")
        if not isinstance(text, str):
            text = block.get("latex") or block.get("content")
        text = _safe_text(text).strip()
        return "formula", text, True
    if raw_type in {"image", "figure"}:
        return "image", "\n".join(captions), True
    if raw_type in {"chart", "diagram"}:
        content = _safe_text(block.get("content")).strip()
        body = "\n\n".join(part for part in [*captions, content] if part)
        return "chart", body, True
    if raw_type == "empty_slide":
        return "unknown", "", True
    if raw_type == "page_quality":
        return "unknown", "", True
    # Unknown upstream types still carry readable text when present. The
    # unknown_block issue keeps the loss explicit instead of pretending the
    # type was understood.
    text = block.get("text")
    if not isinstance(text, str):
        text = block.get("content")
    return "unknown", _safe_text(text).strip(), True


def _source_id(index: int, raw_type: str) -> str:
    safe = re.sub(r"[^A-Za-z0-9_-]+", "_", raw_type)[:48] or "block"
    return f"src_{index:05d}_{safe}"


def normalize_blocks(
    blocks: Sequence[Mapping[str, Any]] | None,
    *,
    seed: str,
    default_unit: str = "page",
    asset_root: Path | None = None,
    asset_limit: int = MAX_ASSET_BYTES,
) -> NormalizationResult:
    """Convert every upstream block once, preserving order and page/slide.

    ``seed`` should be the material id plus the immutable parse revision (or a
    content hash before a revision exists). It never derives an id from the
    filename alone.
    """

    if blocks is None:
        return NormalizationResult()
    if not isinstance(blocks, (list, tuple)):
        raise RecognitionContractError("blocks", "must be an array")
    if default_unit not in {"page", "slide", "auto"}:
        raise RecognitionContractError("default_unit", "is not supported")
    if len(blocks) > MAX_BLOCKS:
        raise RecognitionContractError("blocks", "exceeds the block limit")
    seed = str(seed)[:160]
    root: Path | None = None
    if asset_root is not None:
        root = Path(asset_root).resolve(strict=False)

    result = NormalizationResult()
    asset_ids: set[str] = set()
    total_chars = 0
    total_asset_bytes = 0
    for index, raw in enumerate(blocks):
        if not isinstance(raw, Mapping):
            raise RecognitionContractError(
                f"blocks[{index}]", "must be an object"
            )
        block = dict(raw)
        raw_type = str(block.get("type") or "unknown").strip().lower() or "unknown"
        page, slide = _page_fields(block, default_unit=default_unit)
        kind, text, structurally_complete = _text_for_block(block)
        total_chars += len(text)
        if total_chars > MAX_TEXT_CODEPOINTS:
            raise RecognitionContractError("blocks", "exceeds the total text limit")
        if kind == "unknown" and raw_type not in {"empty_slide", "page_quality"}:
            kind = "unknown"
        source_id = _source_id(index, raw_type)
        block_id = _block_id(seed, index, source_id, kind)
        issues: list[dict] = []
        if kind == "unknown" and raw_type not in {"empty_slide", "page_quality"}:
            issues.append(_unknown_issue(block_id, page=page, slide=slide))
        if kind == "table" and not structurally_complete:
            issue = _asset_issue(block_id, page=page, slide=slide)
            issue["code"] = "unsupported_asset"
            issues.append(issue)
        normalized_assets: list[str] = []
        visual = kind in {"image", "chart"}
        if visual:
            issues.append(_visual_issue(block_id, page=page, slide=slide))
        raw_path = block.get("img_path")
        if visual or (isinstance(raw_path, str) and raw_path.strip()):
            try:
                if root is None or not isinstance(raw_path, str) or not raw_path.strip():
                    raise ValueError("missing asset")
                source = Path(raw_path)
                resolved = (source if source.is_absolute() else root / source).resolve(strict=True)
                if root not in resolved.parents and resolved != root:
                    raise ValueError("outside asset root")
                if not resolved.is_file():
                    raise ValueError("not a file")
                size = resolved.stat().st_size
                if not 1 <= size <= min(asset_limit, MAX_ASSET_BYTES):
                    raise ValueError("asset size")
                with resolved.open("rb") as handle:
                    mime = _mime_from_bytes(handle.read(16))
                if mime is None:
                    raise ValueError("unsupported image")
                sha = hashlib.sha256(resolved.read_bytes()).hexdigest()
                asset_id = f"asset_{sha}"
            except (OSError, ValueError):
                issues.append(_asset_issue(block_id, page=page, slide=slide))
            else:
                if asset_id not in asset_ids:
                    total_asset_bytes += size
                    if total_asset_bytes > 200 * 1024 * 1024:
                        raise RecognitionContractError("assets", "exceeds the total asset limit")
                    asset_ids.add(asset_id)
                    result.assets.append({
                        "asset_id": asset_id, "sha256": sha,
                        "mime_type": mime, "bytes": size,
                    })
                    result.asset_sources[asset_id] = resolved
                normalized_assets.append(asset_id)
        result.blocks.append(
            {
                "block_id": block_id,
                "order": index,
                "kind": kind,
                # Structured mode intentionally does not append the document
                # Markdown again; this is the only copy of the block's text.
                "text": text,
                "page": page,
                "slide": slide,
                "bbox": _normalized_bbox(block.get("bbox")),
                "source_block_ids": [source_id],
                "asset_ids": normalized_assets,
                "formula_source": (
                    "native_omml"
                    if kind == "formula" and str(block.get("text_format") or "") == "omml"
                    else ("parser" if kind == "formula" else "none")
                ),
                "issues": issues,
                "review": "unreviewed",
            }
        )
        result.issues.extend(issues)
    return result


def text_projection(
    blocks: Sequence[Mapping[str, Any]],
    *,
    legacy_ids: bool = True,
    id_prefix: str = "blk_",
) -> list[dict[str, Any]]:
    """Project normalized blocks onto the legacy text-only block contract.

    Visual blocks with no readable text are omitted here (their assets and
    coverage stay in the recognition artifact). Captions/formulas/lists/tables
    do produce text because they are real source text.
    """

    out: list[dict[str, Any]] = []
    for block in blocks:
        text = str(block.get("text") or "")
        if not text:
            continue
        page = block.get("page") if type(block.get("page")) is int else None
        slide = block.get("slide") if type(block.get("slide")) is int else None
        order = int(block.get("order") or 0)
        issues = [row for row in block.get("issues") or [] if isinstance(row, Mapping)]
        hard = [
            row
            for row in issues
            if row.get("severity") in {"warning", "error"}
        ]
        for part, offset in enumerate(range(0, len(text), 4000)):
            chunk = text[offset : offset + 4000]
            if legacy_ids:
                block_id = f"{id_prefix}{order + 1:05d}_{part:04d}"
            else:
                block_id = f"{id_prefix}{str(block.get('block_id') or order)}{'' if part == 0 else f'_{part:04d}'}"
            item: dict[str, Any] = {
                "id": block_id,
                "text": chunk,
                "page": page,
                "slide": slide,
                "section": None,
                "parser_position": None,
                "char_range": None,
            }
            if block.get("kind") in {"formula"}:
                item["kind"] = "formula"
                item["formula_status"] = (
                    "needs_review"
                    if any(
                        str(row.get("code") or "").startswith(("math_", "formula_"))
                        for row in hard
                    )
                    else ""
                )
            if block.get("kind") in {"image", "chart"}:
                item["image_status"] = "needs_review"
            if hard:
                item["quality_status"] = "needs_review"
                item["quality_reason"] = str(hard[0].get("code") or "")
            out.append(item)
    return out


def legacy_text_for_block(block: Mapping[str, Any]) -> tuple[str, bool]:
    """Text for the old reader while retaining its original block index.

    This is deliberately smaller than :func:`normalize_blocks`: the legacy
    reader already owns page/position/quality handling, but it must no longer
    drop lists, tables or formulas.
    """

    kind, text, complete = _text_for_block(block)
    if kind in {"image", "chart", "unknown"} and not text:
        return "", complete
    return text, complete


__all__ = [
    "NormalizationResult",
    "legacy_text_for_block",
    "normalize_blocks",
    "table_text",
    "text_projection",
]
