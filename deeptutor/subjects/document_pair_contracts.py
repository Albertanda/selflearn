"""Contracts and canonical identities for the DL-03 document pair.

This module intentionally has no persistence and no I/O.  It defines the
immutable shapes that both the stored document collection and the read-only
source views agree on, so a client cannot smuggle a fabricated bbox or a
stale source identity through an alignment write.

The first implementation supports exactly one PDF and one PPTX per logical
document.  The stored field is still a list; the constraint lives in the
command layer, not in this schema.
"""

from __future__ import annotations

import hashlib
import json
import math
import re
from typing import Any, Iterable, Mapping, Sequence

from deeptutor.subjects.workbench_errors import WorkbenchCode, WorkbenchError

SCHEMA_VERSION = 1
COLLECTION_NAME = "document_pairs.json"
ALGORITHM_VERSION = "dl03-content-alignment-v2"
MAX_VARIANTS = 2
MAX_TITLE = 200
MAX_NOTE = 1000
MAX_UNITS = 5000
MAX_REGION_BBOX = 4096

DOCUMENT_ID_RE = re.compile(r"^doc_[0-9a-f-]{36}$")
VARIANT_ID_RE = re.compile(r"^dvar_[0-9a-f-]{36}$")
ALIGNMENT_ID_RE = re.compile(r"^aln_[0-9a-f-]{36}$")
REVISION_RE = re.compile(r"^[A-Za-z0-9_.:-]{1,120}$")
UNIT_ID_RE = re.compile(r"^[A-Za-z0-9_.:|/-]{1,300}$")

FORMATS = ("pdf", "pptx")
RELATIONSHIPS = ("same_content", "different_revision")
RELATIONS = ("one_to_one", "one_to_many", "many_to_one", "unmatched")
STATUSES = ("proposed", "confirmed", "ambiguous", "stale")
DOCUMENT_STATES = (
    "paired",
    "needs_alignment",
    "aligned",
    "needs_review",
    "ready",
    "stale",
    "unavailable",
    "dissolved",
)
SOURCE_STATUSES = (
    "recognized",
    "not_recognized",
    "unprocessed",
    "empty",
    "failed",
    "unknown",
    "missing",
    "excluded",
)

FORMAT_SUFFIXES = {"pdf": ".pdf", "pptx": ".pptx"}


def canonical_json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), default=str)


def digest(scope: str, value: Any) -> str:
    return hashlib.sha256(f"{scope}\0{canonical_json(value)}".encode("utf-8")).hexdigest()


def text_signature(text: Any) -> str:
    value = str(text or "").strip()
    if not value:
        return "empty"
    normalized = re.sub(r"\s+", " ", value)
    return hashlib.sha256(normalized.encode("utf-8")).hexdigest()[:32]


def format_for_filename(filename: Any) -> str | None:
    lower = str(filename or "").lower()
    if lower.endswith(".pdf"):
        return "pdf"
    if lower.endswith(".pptx"):
        return "pptx"
    return None


def require_format(value: Any) -> str:
    if value not in FORMATS:
        raise WorkbenchError(
            WorkbenchCode.INVALID_INPUT,
            detail="第一版只支持 PDF 与 PPTX 两种格式。",
        )
    return str(value)


def require_relationship(value: Any) -> str:
    if value not in RELATIONSHIPS:
        raise WorkbenchError(WorkbenchCode.INVALID_INPUT, detail="版本关系必须明确为同内容或不同修订版。")
    return str(value)


def require_document_state(value: Any) -> str:
    if value not in DOCUMENT_STATES:
        raise WorkbenchError(WorkbenchCode.STORAGE_ERROR, detail="document pair state is invalid")
    return str(value)


def require_status(value: Any) -> str:
    if value not in STATUSES:
        raise WorkbenchError(WorkbenchCode.INVALID_INPUT, detail="对齐状态无效。")
    return str(value)


def require_relation(value: Any) -> str:
    if value not in RELATIONS:
        raise WorkbenchError(WorkbenchCode.INVALID_INPUT, detail="对齐关系必须是 1:1、1:N、N:1 或未匹配。")
    return str(value)


def require_bbox(value: Any) -> list[float] | None:
    if value is None:
        return None
    if not isinstance(value, (list, tuple)) or len(value) != 4:
        raise WorkbenchError(WorkbenchCode.INVALID_INPUT, detail="区域坐标必须是归一化的四个数字。")
    coords: list[float] = []
    for raw in value:
        if isinstance(raw, bool) or not isinstance(raw, (int, float)):
            raise WorkbenchError(WorkbenchCode.INVALID_INPUT, detail="区域坐标必须是数字。")
        number = float(raw)
        if not math.isfinite(number) or number < 0.0 or number > 1.0:
            raise WorkbenchError(WorkbenchCode.INVALID_INPUT, detail="区域坐标必须位于 [0,1]。")
        coords.append(round(number, 6))
    x0, y0, x1, y1 = coords
    if x1 <= x0 or y1 <= y0:
        raise WorkbenchError(WorkbenchCode.INVALID_INPUT, detail="区域坐标的右下点必须大于左上点。")
    if x1 - x0 < 0.001 or y1 - y0 < 0.001:
        raise WorkbenchError(WorkbenchCode.INVALID_INPUT, detail="区域面积过小，不能作为可靠子区域。")
    return coords


def require_unit_id(value: Any) -> str:
    if not isinstance(value, str) or not UNIT_ID_RE.fullmatch(value):
        raise WorkbenchError(WorkbenchCode.INVALID_INPUT, detail="物理单元身份无效。")
    return value


def _clean_text(value: Any, what: str, *, maximum: int, allow_empty: bool = False) -> str:
    if not isinstance(value, str):
        raise WorkbenchError(WorkbenchCode.INVALID_INPUT, detail=f"{what} 必须是文本。")
    text = value.strip()
    if not allow_empty and not text:
        raise WorkbenchError(WorkbenchCode.INVALID_INPUT, detail=f"{what} 不能为空。")
    if len(text) > maximum:
        raise WorkbenchError(WorkbenchCode.INVALID_INPUT, detail=f"{what} 过长。")
    if re.search(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]", text):
        raise WorkbenchError(WorkbenchCode.INVALID_INPUT, detail=f"{what} 包含控制字符。")
    return text


def clean_title(value: Any, *, fallback: str) -> str:
    if value in (None, ""):
        return fallback[:MAX_TITLE]
    return _clean_text(value, "配对标题", maximum=MAX_TITLE)


def clean_note(value: Any) -> str:
    if value in (None, ""):
        return ""
    if not isinstance(value, str):
        raise WorkbenchError(WorkbenchCode.INVALID_INPUT, detail="备注必须是文本。")
    if len(value) > MAX_NOTE:
        raise WorkbenchError(WorkbenchCode.INVALID_INPUT, detail="备注过长。")
    if re.search(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]", value):
        raise WorkbenchError(WorkbenchCode.INVALID_INPUT, detail="备注包含控制字符。")
    return value


def source_unit_core(unit: Mapping[str, Any]) -> dict:
    """The identity-bearing subset of SourceUnit used by the content digest."""

    return {
        "variant_id": str(unit.get("variant_id") or ""),
        "material_id": str(unit.get("material_id") or ""),
        "material_revision": str(unit.get("material_revision") or ""),
        "source_sha256": str(unit.get("source_sha256") or ""),
        "unit_id": str(unit.get("unit_id") or ""),
        "physical_number": int(unit.get("physical_number") or 0),
        "unit_kind": str(unit.get("unit_kind") or ""),
        "hidden": unit.get("hidden"),
        "parse_signature": str(unit.get("parse_signature") or ""),
        "text_signature": str(unit.get("text_signature") or ""),
        "text_revision": str(unit.get("text_revision") or ""),
    }


def variant_core(variant: Mapping[str, Any]) -> dict:
    return {
        "variant_id": str(variant.get("variant_id") or ""),
        "material_id": str(variant.get("material_id") or ""),
        "format": str(variant.get("format") or ""),
        "material_revision": str(variant.get("material_revision") or ""),
        "source_sha256": str(variant.get("source_sha256") or ""),
        "relationship": str(variant.get("relationship") or "same_content"),
    }


def source_set_digest(
    document: Mapping[str, Any],
    source_units: Sequence[Mapping[str, Any]],
    *,
    algorithm_version: str = ALGORITHM_VERSION,
) -> str:
    """Freeze both sources' complete physical identity, independent of order."""

    units = sorted(
        (source_unit_core(row) for row in source_units),
        key=lambda row: (row["variant_id"], row["unit_kind"], row["physical_number"], row["unit_id"]),
    )
    return "dss_" + digest(
        "document-pair-source-set",
        {
            "document_id": str(document.get("document_id") or ""),
            "variants": sorted(
                (variant_core(row) for row in document.get("variants") or []),
                key=lambda row: row["variant_id"],
            ),
            "units": units,
            "algorithm_version": str(algorithm_version),
        },
    )


def pair_selection_digest(
    document: Mapping[str, Any],
    *,
    alignment_revision: str | None,
    alignment_digest: str | None,
) -> str:
    """Fingerprint the current pair selection for index freeze/currentness.

    A content replacement is already covered by the frozen material revision
    and source hash.  Alignment and primary changes alter this digest so a
    publication built against a previous relation is not presented as current.
    """

    return "dpsel_" + digest(
        "document-pair-selection",
        {
            "document_id": str(document.get("document_id") or ""),
            "document_revision": str(document.get("revision") or ""),
            "primary_variant_id": str(document.get("primary_variant_id") or ""),
            "alignment_revision": str(alignment_revision or ""),
            "alignment_source_set_digest": str(alignment_digest or ""),
            "variants": [
                {
                    **variant_core(row),
                    "note": str(row.get("note") or ""),
                }
                for row in document.get("variants") or []
            ],
            "dissolved": bool(document.get("dissolved_at")),
        },
    )


def normalize_units(units: Iterable[Mapping[str, Any]]) -> list[dict]:
    out: list[dict] = []
    for index, raw in enumerate(units):
        if not isinstance(raw, Mapping):
            raise WorkbenchError(WorkbenchCode.STORAGE_ERROR, detail="alignment unit is not an object")
        relation = require_relation(raw.get("relation"))
        status = require_status(raw.get("status"))
        source_rows = raw.get("sources")
        if not isinstance(source_rows, Sequence) or isinstance(source_rows, (str, bytes)):
            raise WorkbenchError(WorkbenchCode.STORAGE_ERROR, detail="alignment sources invalid")
        sources: list[dict] = []
        for source in source_rows:
            if not isinstance(source, Mapping):
                raise WorkbenchError(WorkbenchCode.STORAGE_ERROR, detail="alignment source invalid")
            sources.append(
                {
                    **source_unit_core(source),
                    "bbox": require_bbox(source.get("bbox")),
                    "parser_position": source.get("parser_position"),
                    "media_type": source.get("media_type"),
                    "text_basis": source.get("text_basis"),
                }
            )
        out.append(
            {
                "logical_unit_id": str(raw.get("logical_unit_id") or f"lu_{index:05d}"),
                "unit_order": int(raw.get("unit_order", index)),
                "relation": relation,
                "status": status,
                "sources": sources,
                "region_links": normalize_region_links(raw.get("region_links", [])),
                "evidence": [dict(row) for row in raw.get("evidence") or [] if isinstance(row, Mapping)],
                "reasons": [str(row) for row in raw.get("reasons") or []],
            }
        )
    out.sort(key=lambda row: (int(row.get("unit_order", 0)), row["logical_unit_id"]))
    if len(out) > MAX_UNITS:
        raise WorkbenchError(WorkbenchCode.INVALID_INPUT, detail="对齐单元过多。")
    return out


def validate_alignment_units(raw: Any) -> list[dict]:
    if not isinstance(raw, Sequence) or isinstance(raw, (str, bytes)):
        raise WorkbenchError(WorkbenchCode.INVALID_INPUT, detail="对齐映射必须是数组。")
    if len(raw) > MAX_UNITS:
        raise WorkbenchError(WorkbenchCode.INVALID_INPUT, detail="对齐单元过多。")
    out: list[dict] = []
    seen_logical: set[str] = set()
    for index, row in enumerate(raw):
        if not isinstance(row, Mapping):
            raise WorkbenchError(WorkbenchCode.INVALID_INPUT, detail="对齐映射项必须是对象。")
        relation = require_relation(row.get("relation"))
        status = require_status(row.get("status"))
        sources = row.get("sources")
        if not isinstance(sources, Sequence) or isinstance(sources, (str, bytes)) or not sources:
            raise WorkbenchError(WorkbenchCode.INVALID_INPUT, detail="每个对齐项必须至少包含一个物理单元。")
        if relation == "one_to_one" and len(sources) != 2:
            raise WorkbenchError(WorkbenchCode.INVALID_INPUT, detail="1:1 对齐必须恰好包含两个来源。")
        if relation == "one_to_many" and len(sources) < 2:
            raise WorkbenchError(WorkbenchCode.INVALID_INPUT, detail="1:N 对齐必须包含多个物理单元。")
        if relation == "many_to_one" and len(sources) < 2:
            raise WorkbenchError(WorkbenchCode.INVALID_INPUT, detail="N:1 对齐必须包含多个物理单元。")
        if relation == "unmatched" and len(sources) != 1:
            raise WorkbenchError(WorkbenchCode.INVALID_INPUT, detail="未匹配项必须恰好包含一个物理单元。")
        logical_id = str(row.get("logical_unit_id") or f"lu_user_{index:05d}")
        if logical_id in seen_logical:
            raise WorkbenchError(WorkbenchCode.INVALID_INPUT, detail="对齐项身份重复。")
        seen_logical.add(logical_id)
        clean_sources = []
        for source in sources:
            if not isinstance(source, Mapping):
                raise WorkbenchError(WorkbenchCode.INVALID_INPUT, detail="对齐来源必须是对象。")
            clean_sources.append(
                {
                    "variant_id": str(source.get("variant_id") or ""),
                    "unit_id": require_unit_id(source.get("unit_id")),
                    "bbox": require_bbox(source.get("bbox")),
                }
            )
        out.append(
            {
                "logical_unit_id": logical_id,
                "unit_order": index,
                "relation": relation,
                "status": status,
                "sources": clean_sources,
                "region_links": normalize_region_links(row.get("region_links", [])),
            }
        )
    return out


def normalize_region_links(raw: Any) -> list[dict]:
    """Ordered, explicit counterpart links; physical inventory stays unique."""
    if not isinstance(raw, list) or len(raw) > MAX_UNITS:
        raise WorkbenchError(WorkbenchCode.INVALID_INPUT, detail="子区域对应关系必须是有序列表。")
    out = []
    for order, row in enumerate(raw):
        if not isinstance(row, Mapping):
            raise WorkbenchError(WorkbenchCode.INVALID_INPUT, detail="子区域对应关系格式无效。")
        bbox = require_bbox(row.get("pdf_bbox"))
        if bbox is None:
            raise WorkbenchError(WorkbenchCode.INVALID_INPUT, detail="请填写每个 PDF 子区域的坐标；无法定位的页请保留为未匹配。")
        out.append({"order": order, "pdf_unit_id": require_unit_id(row.get("pdf_unit_id")),
                    "pptx_unit_id": require_unit_id(row.get("pptx_unit_id")), "pdf_bbox": bbox})
    return out


def is_region_relation(relation: str) -> bool:
    return relation in {"one_to_many", "many_to_one"}


def ensure_supported_variants(variants: Sequence[Mapping[str, Any]]) -> None:
    if len(variants) > MAX_VARIANTS:
        raise WorkbenchError(WorkbenchCode.INVALID_INPUT, detail="第一版最多配对一个 PDF 和一个 PPTX。")
    formats = [str(row.get("format") or "") for row in variants]
    if len(formats) != len(set(formats)):
        raise WorkbenchError(WorkbenchCode.INVALID_INPUT, detail="每种格式最多只能有一个来源。")
    if any(fmt not in FORMATS for fmt in formats):
        raise WorkbenchError(WorkbenchCode.INVALID_INPUT, detail="第一版只支持 PDF 与 PPTX。")
