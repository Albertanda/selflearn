"""Read-only content-region inventory shared by single-file and pair checks.

Only already-parsed blocks and local source structure are read.  No parser,
OCR, renderer, model, cache write or index job is started here.
"""

from __future__ import annotations

import hashlib
import re
from collections import Counter
from pathlib import Path
from typing import Any, Iterable, Mapping, Sequence

from deeptutor.subjects import document_quality_contracts as contracts
from deeptutor.subjects.workbench_errors import WorkbenchCode, WorkbenchError

INVENTORY_VERSION = contracts.INVENTORY_VERSION
_FIGURE_MIN_AREA = 0.15
_HEADER_Y = 0.12
_FOOTER_Y = 0.88
_MATH_RE = re.compile(r"(?:\$|\\frac|\\sqrt|[=^_]|∫|π|≤|≥|≠|±|[²³⁴])")
_INLINE_GROUP = re.compile(r"\([^()\n]*\)|\[[^\[\]\n]*\]|\{[^{}\n]*\}")
_CODE_RE = re.compile(r"(?:^|\n)\s{2,}\S|```")
_CAPTION_RE = re.compile(r"^(?:图|表|figure|table)\s*[.\-:：]?", re.I)


def _sha(value: Any) -> str:
    return contracts.digest("inventory-source", value)


def _norm(value: str) -> str:
    return re.sub(r"[ \t]+", " ", (value or "").replace("\r\n", "\n")).strip()


def _has_table_layout(text: str) -> bool:
    """Infer columns only from separate cells. Native Office tables have their own path."""
    if "\t" in text:
        return True
    if "|" not in text:
        return False
    widths: list[int] = []
    for line in text.splitlines():
        # A pipe inside P(A|B) or a function argument does not separate columns.
        row = _INLINE_GROUP.sub("x", line).strip()
        cells = [cell.strip() for cell in row.strip("|").split("|")]
        if len(cells) < 2 or not all(cells):
            continue
        if (row.startswith("|") and row.endswith("|")) or re.search(r"\s\|\s", row):
            return True
        widths.append(len(cells))
    return len(widths) >= 2 and len(set(widths)) == 1


def _kind_for_text(text: str, bbox: Sequence[float] | None, repeated: bool) -> str:
    value = text.strip()
    if not value:
        return "unknown"
    # A bare number can be a coefficient or exercise answer, even at the foot
    # of a page. Only an explicit pagination label is optional automatically.
    page_marker = bool(re.fullmatch(r"(?:page\s*\d{1,4}|第\s*\d{1,4}\s*页)", value.strip(), re.I))
    if bbox is not None:
        y0, y1 = float(bbox[1]), float(bbox[3])
        if y1 <= _HEADER_Y and len(value) < 200:
            return "header" if page_marker else "title"
        if page_marker and y1 <= 0.25:
            return "header"
        if y0 >= _FOOTER_Y and page_marker:
            return "footer"
        if y1 <= 0.22 and len(value) <= 160 and not re.search(r"[。.!?；;]", value):
            return "title"
    if _has_table_layout(value):
        return "table"
    if _CODE_RE.search(value):
        return "code"
    if _MATH_RE.search(value):
        return "formula"
    if _CAPTION_RE.match(value):
        return "caption"
    if len(value) <= 80 and not re.search(r"[。.!?；;]", value):
        return "title"
    return "body"


def _required(kind: str) -> bool:
    return kind not in {"header", "footer", "decorative"}


_PENDING_REF = {
    "material_id": "material:pending", "source_sha256": "0" * 64,
    "material_revision": "revision:pending", "unit_kind": "page",
    "unit_id": "unit:pending", "physical_number": 1,
}


def _region(ref: Mapping[str, Any], *, kind: str, text: str, bbox: Sequence[float] | None,
            order: int | None, status: str, evidence: str, object_ref: str | None = None) -> tuple[dict, str]:
    source = ref if ref.get("material_id") else _PENDING_REF
    row = contracts.region({
        "source_ref": source, "kind": kind, "required": _required(kind), "order": order,
        "bbox": list(bbox) if bbox is not None else None,
        "coordinate_space": "normalized_page", "object_ref": object_ref,
        "evidence_kind": evidence, "region_status": status,
    }, source_ref_value=source)
    if not ref.get("material_id"):
        row.pop("region_id", None)
    return row, text


def _split_structural(text: str) -> list[str]:
    return [part.strip() for part in re.split(r"\r?\n[ \t]*\r?\n", text or "") if part.strip()]


def _repeated_texts(pages: Sequence[Sequence[str]]) -> set[str]:
    counts = Counter()
    for texts in pages:
        counts.update({_norm(text) for text in texts if 0 < len(_norm(text)) <= 200})
    threshold = max(2, min(3, len(pages)))
    return {text for text, count in counts.items() if count >= threshold}


def pdf_regions(page_blocks: Sequence[Mapping[str, Any]], *, page_text: str = "",
                repeated: set[str] | None = None) -> list[tuple[dict, str]]:
    ref = {"material_id": "", "source_sha256": "", "material_revision": "",
           "unit_kind": "page", "unit_id": "", "physical_number": 1}
    out = []
    for index, block in enumerate(page_blocks or []):
        text = str(block.get("text") or "").strip()
        if not text:
            continue
        bbox = block.get("bbox") if isinstance(block.get("bbox"), list) else None
        kind = _kind_for_text(text, bbox, bool(repeated and _norm(text) in repeated))
        out.append(_region(ref, kind=kind, text=text, bbox=bbox, order=index,
                           status="located" if bbox else "suggested",
                           evidence="parser_layout"))
    if not out and page_text.strip():
        for index, part in enumerate(_split_structural(page_text)):
            kind = _kind_for_text(part, None, bool(repeated and _norm(part) in repeated))
            out.append(_region(ref, kind=kind, text=part, bbox=None, order=index,
                               status="suggested", evidence="source_structure"))
    return out


def pptx_shape_regions(path: Path) -> dict[int, list[tuple[dict, str]]]:
    """Read visible shape positions; group/unknown geometry stays suggested."""
    try:
        from pptx import Presentation

        presentation = Presentation(str(path))
        canvas_w = float(presentation.slide_width or 1)
        canvas_h = float(presentation.slide_height or 1)
        out: dict[int, list[tuple[dict, str]]] = {}
        for slide_index, slide in enumerate(presentation.slides, start=1):
            rows: list[tuple[dict, str]] = []
            def walk(shapes, parent_known=True):
                for shape in shapes:
                    children = getattr(shape, "shapes", None)
                    if children is not None:
                        walk(children, parent_known=False)
                        continue
                    text = getattr(shape, "text", "")
                    text = str(text or "").strip("\n\r")
                    has_table = bool(getattr(shape, "has_table", False))
                    shape_type = str(getattr(getattr(shape, "shape_type", None), "name", ""))
                    is_picture = shape_type in {"PICTURE", "CHART", "EMBEDDED_OLE_OBJECT", "LINKED_OLE_OBJECT"} or bool(getattr(shape, "has_chart", False))
                    bbox = None
                    try:
                        if parent_known and shape.left is not None and shape.top is not None and shape.width and shape.height:
                            bbox = [
                                max(0.0, min(1.0, float(shape.left) / canvas_w)),
                                max(0.0, min(1.0, float(shape.top) / canvas_h)),
                                max(0.0, min(1.0, float(shape.left + shape.width) / canvas_w)),
                                max(0.0, min(1.0, float(shape.top + shape.height) / canvas_h)),
                            ]
                            if bbox[2] <= bbox[0] or bbox[3] <= bbox[1]:
                                bbox = None
                    except (TypeError, ValueError):
                        bbox = None
                    if has_table:
                        text = "\n".join("\t".join(cell.text for cell in row.cells)
                                         for row in shape.table.rows)
                        rows.append(_region({}, kind="table", text=text,
                                            bbox=bbox, order=len(rows),
                                            status="located" if bbox else "suggested",
                                            evidence="source_structure"))
                    elif is_picture:
                        area = (bbox[2] - bbox[0]) * (bbox[3] - bbox[1]) if bbox else 0.0
                        kind = "figure" if area >= _FIGURE_MIN_AREA or not text else "unknown"
                        rows.append(_region({}, kind=kind, text="",
                                            bbox=bbox, order=len(rows),
                                            status="located" if bbox else "unlocated",
                                            evidence="source_structure"))
                    elif text:
                        kind = _kind_for_text(text, bbox, False)
                        rows.append(_region({}, kind=kind, text=text, bbox=bbox,
                                            order=len(rows),
                                            status="located" if bbox else "suggested",
                                            evidence="source_structure"))
                    # Native Office equations and vector-only shapes are not
                    # necessarily exposed by python-pptx's .text property.
                    math_nodes = [n for n in shape._element.iter()
                                  if n.tag.endswith("}oMath")]
                    if math_nodes or (not text and not has_table and not is_picture):
                        rows.append(_region({}, kind="formula" if math_nodes else "figure",
                            text="", bbox=bbox, order=len(rows),
                            status="located" if bbox else "unlocated",
                            evidence="source_structure", object_ref=f"shape:{shape.shape_id}"))
            walk(slide.shapes)
            out[slide_index] = rows
        return out
    except Exception:
        return {}


def _source_ref(unit: Mapping[str, Any]) -> dict:
    return {
        "material_id": unit.get("material_id"),
        "source_sha256": unit.get("source_sha256"),
        "material_revision": unit.get("material_revision"),
        "unit_kind": unit.get("unit_kind"),
        "unit_id": unit.get("unit_id"),
        "physical_number": unit.get("physical_number"),
        "slide_id": unit.get("slide_id"),
        "slide_order": unit.get("slide_order"),
    }


def unit_inventory(
    unit: Mapping[str, Any],
    *,
    source_regions: Sequence[tuple[dict, str]] | None = None,
    structural_text: str = "",
    repeated: set[str] | None = None,
    facts: Mapping[str, Any] | None = None,
) -> dict:
    """Build one physical unit inventory.  ``region_texts`` is internal only."""

    ref = _source_ref(unit)
    rows = list(source_regions or [])
    if not rows and structural_text.strip():
        for index, text in enumerate(_split_structural(structural_text)):
            kind = _kind_for_text(text, None, bool(repeated and _norm(text) in repeated))
            rows.append(_region(ref, kind=kind, text=text, bbox=None, order=index,
                                status="suggested", evidence="source_structure"))
    # Normalize source refs after the fact; region construction above used a
    # placeholder for source-agnostic callers.
    normalized: list[dict] = []
    texts: dict[str, str] = {}
    for row, text in rows:
        if not row["source_ref"].get("material_id") or row["source_ref"].get("material_id") == "material:pending":
            row = contracts.region({**{k: v for k, v in row.items() if k != "region_id"},
                                    "source_ref": ref}, source_ref_value=ref)
        normalized.append(row)
        texts[row["region_id"]] = text
    fact = facts or unit.get("source_facts") or {}
    known = fact.get("facts_known")
    content_kind = str(fact.get("content_kind") or "unknown")
    if fact.get("has_visible_content") is True and not normalized:
        normalized.append(contracts.region({
            "source_ref": ref, "kind": "unknown", "required": True, "order": 0,
            "bbox": None, "object_ref": None, "evidence_kind": "source_structure",
            "region_status": "unlocated",
        }, source_ref_value=ref))
    if (fact.get("has_visual") is True or fact.get("has_substantial_image") is True
            or fact.get("has_substantial_vector") is True) and not any(
                row["kind"] in {"figure", "formula"} and not texts.get(row["region_id"])
                for row in normalized):
        normalized.append(contracts.region({
            "source_ref": ref, "kind": "figure", "required": True, "order": len(normalized),
            "bbox": None, "object_ref": "source_image", "evidence_kind": "source_structure",
            "region_status": "unlocated",
        }, source_ref_value=ref))
    incomplete = any(row["region_status"] != "located" for row in normalized if row["required"])
    scope = "unknown"
    if known is True:
        scope = "complete" if not incomplete or (normalized and all(not row["required"] for row in normalized)) else "partial"
        if fact.get("has_visible_content") is False and not normalized:
            scope = "complete"
    issues = []
    if scope == "unknown":
        issues.append(contracts.issue({"code": "unknown_inventory", "certainty": "uncertain",
            "observed_difference": "原件物理事实或分区位置未知。", "requires_review": True}))
    elif scope == "partial":
        issues.append(contracts.issue({"code": "inventory_partial", "certainty": "observed",
            "observed_difference": "部分必需区域没有可信几何位置。", "requires_review": True}))
    inv = contracts.inventory({
        "source_ref": ref, "parser_revision": unit.get("parse_revision"),
        "text_revision": unit.get("text_revision"), "inventory_version": INVENTORY_VERSION,
        "scope_state": scope, "regions": normalized, "issues": issues,
        "region_texts": texts,
    }, allow_internal=True)
    return inv


def inventory_for_unit(unit: Mapping[str, Any], *, source_regions=None, structural_text: str = "",
                       repeated: set[str] | None = None) -> dict:
    return unit_inventory(unit, source_regions=source_regions,
                          structural_text=structural_text, repeated=repeated)


def material_inventory(subject_id: str, material_id: str, record: Mapping[str, Any],
                       projection: Mapping[str, Any], *, path: Path | None = None) -> dict:
    """Read-only per-unit inventory for one material (and aggregate digest)."""

    from deeptutor.subjects import document_pair_sources

    if path is None:
        try:
            from deeptutor.subjects import material_reader
            path = material_reader.resolve_material_file(subject_id, record)
        except Exception:
            path = None
    facts: list[dict] = []
    if path is not None:
        try:
            from deeptutor.services.parsing.recognition_quality import source_units
            facts = [dict(row) for row in source_units(path) if isinstance(row, Mapping)]
        except Exception:
            facts = []
    fact_by_key = {}
    for row in facts:
        if type(row.get("page")) is int:
            fact_by_key[("page", row["page"])] = row
        elif type(row.get("slide")) is int:
            fact_by_key[("slide", row["slide"])] = row
    blocks_by_key = {}
    for block in projection.get("blocks") or []:
        if type(block.get("page")) is int:
            blocks_by_key.setdefault(("page", block["page"]), []).append(dict(block))
        elif type(block.get("slide")) is int:
            blocks_by_key.setdefault(("slide", block["slide"]), []).append(dict(block))
    fmt = str(record.get("format") or "")
    if fmt not in {"pdf", "pptx"}:
        fmt = "pdf" if str(record.get("filename") or "").lower().endswith(".pdf") else "pptx" if str(record.get("filename") or "").lower().endswith(".pptx") else ""
    pdf_blocks: dict[int, list[dict]] = {}
    if path is not None and fmt == "pdf":
        try:
            pdf_blocks = document_pair_sources.pdf_page_blocks(path)
        except Exception:
            pdf_blocks = {}
    pptx_regions = pptx_shape_regions(path) if path is not None and fmt == "pptx" else {}
    slide_structure = (document_pair_sources.pptx_slide_structure(path)
                       if path is not None and fmt == "pptx" else [])
    slides_by_number = {row["order"]: row for row in slide_structure}
    physical_numbers = sorted({key[1] for key in list(fact_by_key) + list(blocks_by_key)})
    if fmt == "pdf" and pdf_blocks:
        physical_numbers = sorted(set(physical_numbers) | set(pdf_blocks))
    if fmt == "pptx" and pptx_regions:
        physical_numbers = sorted(set(physical_numbers) | set(pptx_regions))
    unit_rows = []
    region_texts_all: dict[str, str] = {}
    repeated = _repeated_texts([
        [str(block.get("text") or "") for block in (pdf_blocks.get(number) or blocks_by_key.get((fmt == "pdf" and "page" or "slide", number), []))]
        for number in physical_numbers
    ])
    for number in physical_numbers:
        key = ("slide" if fmt == "pptx" else "page", number)
        unit = {
            "material_id": material_id, "source_sha256": record.get("sha256"),
            "material_revision": record.get("revision"), "unit_kind": key[0],
            "unit_id": f"{material_id}|{key[0]}:{number}", "physical_number": number,
            "slide_id": (slides_by_number.get(number) or {}).get("slide_id"),
            "slide_order": number if key[0] == "slide" else None,
            "parse_revision": projection.get("parse_revision"),
            "text_revision": projection.get("text_revision"),
        }
        if key[0] == "page":
            rows = pdf_regions(pdf_blocks.get(number) or blocks_by_key.get(key, []),
                               page_text="", repeated=repeated)
        else:
            rows = pptx_regions.get(number) or [
                (contracts.region({"source_ref": _source_ref(unit),
                                   "kind": _kind_for_text(str(b.get("text") or ""), b.get("bbox"), False),
                                   "required": True, "order": i, "bbox": b.get("bbox"),
                                   "evidence_kind": "parser_layout",
                                   "region_status": "located" if b.get("bbox") else "suggested"}),
                 str(b.get("text") or ""))
                for i, b in enumerate(blocks_by_key.get(key, [])) if str(b.get("text") or "").strip()
            ]
        inv = unit_inventory(unit, source_regions=rows, structural_text="",
                             repeated=repeated, facts=fact_by_key.get(key))
        unit_rows.append(inv)
        region_texts_all.update(inv.get("region_texts") or {})
    scope = "complete" if unit_rows and all(row["scope_state"] == "complete" for row in unit_rows) else "partial" if unit_rows else "unknown"
    aggregate = contracts.inventory({
        "source_ref": {
            "material_id": material_id, "source_sha256": record.get("sha256"),
            "material_revision": record.get("revision"), "unit_kind": "slide" if fmt == "pptx" else "page",
            "unit_id": f"{material_id}|all", "physical_number": 1,
        },
        "parser_revision": projection.get("parse_revision"),
        "text_revision": projection.get("text_revision"),
        "inventory_version": INVENTORY_VERSION, "scope_state": scope,
        "regions": [row for unit in unit_rows for row in unit["regions"]],
        "issues": [row for unit in unit_rows for row in unit["issues"]],
        "region_texts": region_texts_all,
    }, allow_internal=True)
    aggregate["units"] = unit_rows
    aggregate["inventory_digest"] = contracts.digest("material-inventory", aggregate)
    return aggregate


__all__ = ["INVENTORY_VERSION", "pdf_regions", "pptx_shape_regions", "unit_inventory",
           "inventory_for_unit", "material_inventory"]


def repeated_texts(pages: Sequence[Sequence[str]]) -> set[str]:
    return _repeated_texts(pages)
