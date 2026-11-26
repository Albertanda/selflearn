"""Contracts for DL-04 fusion candidates, conflicts, selections and publication.

The module is deliberately UI- and storage-free.  Every candidate is tied to a
physical source unit and every adopted segment points back to source regions or
to an explicit human edit.  A candidate is never an adopted block merely
because it exists.
"""

from __future__ import annotations

import hashlib
import json
import math
import re
import unicodedata
from typing import Any, Mapping, Sequence

from deeptutor.subjects import document_quality_contracts as quality_contracts
from deeptutor.subjects.workbench_errors import WorkbenchCode, WorkbenchError

SCHEMA_VERSION = 1
FUSION_ALGORITHM_VERSION = "dl04-fusion-conservative-v2"
STATE_NAME = "document_fusion.json"
MAX_TEXT = 200_000
MAX_SEGMENTS = 5000
MAX_CONFLICTS = 100

CANDIDATE_METHODS = (
    "adopted_text",
    "parse_candidate",
    "source_structure",
    "structural_text",
    "vision_candidate",
    "cached_ocr",
    "quality_candidate",
    "user_edit",
)
CONFLICT_CATEGORIES = (
    "formatting",
    "coverage_gap",
    "missing",
    "garbled",
    "math",
    "number",
    "unit",
    "condition",
    "alignment",
    "unreadable",
)
CONFLICT_STATES = ("unresolved", "resolved", "stale")
DECISIONS = ("equivalent", "source_supported", "user_selected", "user_edited")
COVERAGE_STATES = ("complete", "partial", "empty", "failed", "stale")

CONTROL_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")


def canonical(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), default=str)


def digest(scope: str, value: Any) -> str:
    return hashlib.sha256(f"{scope}\0{canonical(value)}".encode("utf-8")).hexdigest()


def clean_text(value: Any, what: str = "text", *, maximum: int = MAX_TEXT, allow_empty: bool = False) -> str:
    if not isinstance(value, str):
        raise WorkbenchError(WorkbenchCode.INVALID_INPUT, detail=f"{what} 必须是文本。")
    text = value.replace("\r\n", "\n").replace("\r", "\n")
    if not allow_empty and not text.strip():
        raise WorkbenchError(WorkbenchCode.INVALID_INPUT, detail=f"{what} 不能为空。")
    if len(text) > maximum:
        raise WorkbenchError(WorkbenchCode.INVALID_INPUT, detail=f"{what} 过长。")
    if CONTROL_RE.search(text):
        raise WorkbenchError(WorkbenchCode.INVALID_INPUT, detail=f"{what} 包含控制字符。")
    return text


def normalized(value: str) -> str:
    # Compatibility normalization destroys scientific meaning (x² -> x2).
    return re.sub(r"\s+", " ", unicodedata.normalize("NFC", value or "")).strip()


def formatting_equivalent(left: str, right: str) -> bool:
    """Only whitespace and transparent LaTeX delimiters are lossless here.

    This whitelist intentionally does not remove ``_``, ``^``, ``π``, signs,
    numbers, units, conditions or table punctuation.  Replacing those would be
    a semantic edit, not formatting.
    """

    def _strip(value: str) -> str:
        text = normalized(value)
        for opening, closing in (("$$", "$$"), ("\\(", "\\)"), ("\\[", "\\]"), ("$", "$")):
            if text.startswith(opening) and text.endswith(closing) and len(text) > len(opening) + len(closing):
                return normalized(text[len(opening):-len(closing)])
        return text

    return bool(_strip(left)) and _strip(left) == _strip(right)


def require_span(value: Any) -> dict:
    if not isinstance(value, Mapping):
        raise WorkbenchError(WorkbenchCode.INVALID_INPUT, detail="输出区间必须是对象。")
    start, end = value.get("start"), value.get("end")
    if type(start) is not int or type(end) is not int or start < 0 or end <= start:
        raise WorkbenchError(WorkbenchCode.INVALID_INPUT, detail="输出区间必须是非负的 Unicode codepoint 半开区间。")
    if value.get("unit") != "codepoint":
        raise WorkbenchError(WorkbenchCode.INVALID_INPUT, detail="输出区间单位必须是 codepoint。")
    return {"start": start, "end": end, "unit": "codepoint"}


def _require_bbox(value: Any) -> list[float] | None:
    if value is None:
        return None
    if not isinstance(value, (list, tuple)) or len(value) != 4:
        raise WorkbenchError(WorkbenchCode.INVALID_INPUT, detail="来源区域坐标必须是四个数字。")
    out = []
    for item in value:
        if isinstance(item, bool) or not isinstance(item, (int, float)):
            raise WorkbenchError(WorkbenchCode.INVALID_INPUT, detail="来源区域坐标必须是数字。")
        number = float(item)
        if not math.isfinite(number) or not 0 <= number <= 1:
            raise WorkbenchError(WorkbenchCode.INVALID_INPUT, detail="来源区域坐标必须位于 [0,1]。")
        out.append(round(number, 6))
    if out[2] <= out[0] or out[3] <= out[1]:
        raise WorkbenchError(WorkbenchCode.INVALID_INPUT, detail="来源区域坐标方向无效。")
    return out


def source_ref(value: Any) -> dict:
    if not isinstance(value, Mapping):
        raise WorkbenchError(WorkbenchCode.INVALID_INPUT, detail="来源引用必须是对象。")
    out = {
        "variant_id": str(value.get("variant_id") or ""),
        "material_id": str(value.get("material_id") or ""),
        "material_revision": str(value.get("material_revision") or ""),
        "source_sha256": str(value.get("source_sha256") or ""),
        "unit_id": str(value.get("unit_id") or ""),
        "physical_number": int(value.get("physical_number") or 0),
        "unit_kind": str(value.get("unit_kind") or ""),
        "bbox": _require_bbox(value.get("bbox")),
        "region_order": int(value.get("region_order") or 0),
    }
    if not out["variant_id"] or not out["material_id"] or not out["unit_id"]:
        raise WorkbenchError(WorkbenchCode.INVALID_INPUT, detail="来源引用缺少物理身份。")
    if out["unit_kind"] not in {"page", "slide"}:
        raise WorkbenchError(WorkbenchCode.INVALID_INPUT, detail="来源引用类型无效。")
    if out["physical_number"] < 1:
        raise WorkbenchError(WorkbenchCode.INVALID_INPUT, detail="来源页码/幻灯片号必须从 1 开始。")
    return out


def candidate(value: Any, *, segment_id: str, logical_unit_id: str) -> dict:
    if not isinstance(value, Mapping):
        raise WorkbenchError(WorkbenchCode.INVALID_INPUT, detail="候选必须是对象。")
    text = clean_text(value.get("text"), "候选正文")
    method = str(value.get("method") or "adopted_text")
    variant_id = str(value.get("variant_id") or "")
    if not variant_id and method != "quality_candidate":
        raise WorkbenchError(WorkbenchCode.INVALID_INPUT, detail="候选缺少格式来源。")
    if method not in CANDIDATE_METHODS:
        raise WorkbenchError(WorkbenchCode.INVALID_INPUT, detail="候选提取方法无效。")
    refs = [source_ref(row) for row in value.get("source_unit_refs") or []]
    if not refs:
        raise WorkbenchError(WorkbenchCode.INVALID_INPUT, detail="候选必须绑定至少一个物理来源区域。")
    quality_flags = sorted({str(row)[:80] for row in value.get("quality_flags") or []})
    raw_quality = value.get("quality_assessment")
    quality = (quality_contracts.assessment(raw_quality)
               if isinstance(raw_quality, Mapping)
               else quality_contracts.legacy_assessment())
    candidate_id = str(value.get("candidate_id") or ("fc_" + digest("fusion-candidate", {
        "logical_unit_id": logical_unit_id,
        "segment_id": segment_id,
        "variant_id": variant_id,
        "text": text,
        "refs": refs,
        "method": method,
        "source_signature": value.get("source_signature"),
        "baseline_revision": value.get("baseline_revision"),
    })[:24]))
    if isinstance(raw_quality, Mapping):
        stale = (quality.get("stale")
                 or quality["candidate_digest"] != quality_contracts.digest("candidate-text", text)
                 or quality.get("candidate_id") not in (None, "", candidate_id)
                 or quality.get("policy_version") != quality_contracts.POLICY_VERSION)
        for match in quality.get("region_matches") or []:
            span = match.get("candidate_span")
            if span and span["end"] > len(text):
                stale = True
        quality = quality_contracts.assessment({
            **{k: v for k, v in quality.items() if k != "assessment_id"},
            "candidate_id": candidate_id, "stale": bool(stale),
        })
    return {
        "candidate_id": candidate_id,
        "segment_id": segment_id,
        "logical_unit_id": logical_unit_id,
        "variant_id": variant_id,
        "method": method,
        **({"reading_origin": {key: value["reading_origin"].get(key) for key in ("model", "configuration", "artifact_sha256", "engine")}} if isinstance(value.get("reading_origin"), Mapping) else {}),
        **({"parser_origin": {key: value["parser_origin"].get(key) for key in ("engine", "model_version", "parser_signature", "artifact_sha256")}} if isinstance(value.get("parser_origin"), Mapping) else {}),
        "source_unit_refs": refs,
        "source_signature": str(value.get("source_signature") or digest("fusion-source", refs)),
        "quality_job_id": str(value.get("quality_job_id") or "") or None,
        "quality_review_id": str(value.get("quality_review_id") or "") or None,
        "quality_scope": str(value.get("quality_scope") or "") or None,
        "quality_evidence": dict(value.get("quality_evidence") or {}) if isinstance(value.get("quality_evidence"), Mapping) else None,
        "region_id": str(value.get("region_id") or "") or None,
        "regions": [dict(row) for row in value.get("regions") or [] if isinstance(row, Mapping)],
        "raw_text_sha256": str(value.get("raw_text_sha256") or "") or None,
        "image_crop_hash": str(value.get("image_crop_hash") or "") or None,
        "image_full_hash": str(value.get("image_full_hash") or "") or None,
        "machine_reviewed": bool(value.get("machine_reviewed")),
        "review_id": str(value.get("review_id") or "") or None,
        "text": text,
        "math_structure": value.get("math_structure") if isinstance(value.get("math_structure"), Mapping) else None,
        "quality_flags": quality_flags,
        "quality_assessment": quality,
        "baseline_revision": str(value.get("baseline_revision") or ""),
    }


def conflict(value: Any) -> dict:
    if not isinstance(value, Mapping):
        raise WorkbenchError(WorkbenchCode.INVALID_INPUT, detail="冲突必须是对象。")
    category = str(value.get("category") or "formatting")
    if category not in CONFLICT_CATEGORIES:
        raise WorkbenchError(WorkbenchCode.INVALID_INPUT, detail="冲突类别无效。")
    state = str(value.get("state") or "unresolved")
    if state not in CONFLICT_STATES:
        raise WorkbenchError(WorkbenchCode.INVALID_INPUT, detail="冲突状态无效。")
    conflict_id = "fcon_" + digest("fusion-conflict", {
        "logical_unit_id": str(value.get("logical_unit_id") or ""),
        "category": category,
        "candidate_ids": [str(row) for row in value.get("candidate_ids") or []],
        "reason": str(value.get("reason") or ""),
    })[:24]
    return {
        "conflict_id": conflict_id,
        "logical_unit_id": str(value.get("logical_unit_id") or ""),
        "segment_id": str(value.get("segment_id") or ""),
        "candidate_ids": [str(row) for row in value.get("candidate_ids") or []],
        "category": category,
        "critical": bool(value.get("critical")),
        "reason": str(value.get("reason") or "")[:500],
        "state": state,
        "selected_candidate_ids": [str(row) for row in value.get("selected_candidate_ids") or []],
    }


def selection(value: Any, *, segment_id: str) -> dict | None:
    if value is None:
        return None
    if not isinstance(value, Mapping):
        raise WorkbenchError(WorkbenchCode.INVALID_INPUT, detail="采用结果必须是对象。")
    text = clean_text(value.get("text"), "采用正文")
    decision = str(value.get("decision") or "user_selected")
    if decision not in DECISIONS:
        raise WorkbenchError(WorkbenchCode.INVALID_INPUT, detail="采用决定无效。")
    refs = [source_ref(row) for row in value.get("source_regions") or []]
    if not refs and decision != "user_edited":
        raise WorkbenchError(WorkbenchCode.INVALID_INPUT, detail="采用片段必须有原件区域或人工编辑标记。")
    if decision == "user_edited" and not refs and not value.get("user_confirmed"):
        raise WorkbenchError(WorkbenchCode.INVALID_INPUT, detail="人工编辑必须由用户明确确认。")
    return {
        "segment_id": segment_id,
        "text": text,
        "decision": decision,
        "decision_basis": str(value.get("decision_basis") or "")[:500],
        "source_candidate_ids": [str(row) for row in value.get("source_candidate_ids") or []],
        "source_regions": refs,
        "user_confirmed": bool(value.get("user_confirmed")),
        "baseline_revision": str(value.get("baseline_revision") or ""),
    }


def segment(value: Any, *, logical_unit_id: str, order: int) -> dict:
    if not isinstance(value, Mapping):
        raise WorkbenchError(WorkbenchCode.INVALID_INPUT, detail="融合片段必须是对象。")
    relation = str(value.get("relation") or "one_to_one")
    status = str(value.get("status") or value.get("alignment_status") or "pending")
    segment_id = str(value.get("segment_id") or "fs_" + digest("fusion-segment", {
        "logical_unit_id": logical_unit_id, "order": order,
        "sources": value.get("sources") or [],
    })[:24])
    sources = [source_ref(row) for row in value.get("sources") or []]
    if not sources:
        raise WorkbenchError(WorkbenchCode.INVALID_INPUT, detail="融合片段必须保留至少一个物理来源。")
    candidates = [candidate(row, segment_id=segment_id, logical_unit_id=logical_unit_id)
                  for row in value.get("candidates") or []]
    conflicts = [conflict(row) for row in value.get("conflicts") or []]
    return {
        "segment_id": segment_id,
        "logical_unit_id": logical_unit_id,
        "segment_order": order,
        "relation": relation,
        "alignment_status": status,
        "sources": sources,
        "region_links": [dict(row) for row in value.get("region_links") or [] if isinstance(row, Mapping)],
        "candidates": candidates,
        "conflicts": conflicts,
        "selection": selection(value.get("selection"), segment_id=segment_id),
        "pending_reason": str(value.get("pending_reason") or "")[:200],
    }


def unit(value: Any, *, order: int) -> dict:
    if not isinstance(value, Mapping):
        raise WorkbenchError(WorkbenchCode.INVALID_INPUT, detail="融合逻辑单元必须是对象。")
    logical_unit_id = str(value.get("logical_unit_id") or "")
    if not logical_unit_id:
        raise WorkbenchError(WorkbenchCode.INVALID_INPUT, detail="融合逻辑单元缺少身份。")
    segments = [segment(row, logical_unit_id=logical_unit_id, order=index)
                for index, row in enumerate(value.get("segments") or [])]
    if not segments:
        raise WorkbenchError(WorkbenchCode.INVALID_INPUT, detail="融合逻辑单元没有片段。")
    return {
        "logical_unit_id": logical_unit_id,
        "unit_order": int(value.get("unit_order", order)),
        "relation": str(value.get("relation") or "unmatched"),
        "alignment_status": str(value.get("alignment_status") or "proposed"),
        "eligible": bool(value.get("eligible")),
        "coverage": str(value.get("coverage") or "pending"),
        "segments": segments,
        "reasons": [str(row)[:200] for row in value.get("reasons") or []],
        "region_links": [dict(row) for row in value.get("region_links") or [] if isinstance(row, Mapping)],
    }


def selected_quality(segment: Mapping[str, Any]) -> dict:
    selection = segment.get("selection") or {}
    text = str(selection.get("text") or "")
    quality = None
    candidate_ids = set(selection.get("source_candidate_ids") or [])
    for candidate in segment.get("candidates") or []:
        if candidate.get("candidate_id") in candidate_ids:
            quality = candidate.get("quality_assessment")
            break
    if quality is None:
        quality = quality_contracts.legacy_assessment()
        # Editing/pasting a known fragment is not proof that missing
        # regions were repaired. Keep the existing warning until an
        # explicit assessment of the edited text replaces it.
        gaps = [c.get("quality_assessment") for c in segment.get("candidates") or []
                if quality_contracts.is_gap(c.get("quality_assessment"))]
        if gaps:
            prior = max(gaps, key=lambda q: q["coverage_state"] == "definite_gap")
            quality = quality_contracts.assessment({
                **{k: v for k, v in prior.items() if k != "assessment_id"},
                "candidate_id": "", "candidate_digest": quality_contracts.digest("candidate-text", text),
                "reviewed_scope": [], "region_matches": [], "fidelity_state": "unchecked",
                "confirmation_state": "unconfirmed", "assessed_by": "rule",
            })
    return quality


def blocks_full_publication(quality: Mapping[str, Any]) -> bool:
    if quality.get("coverage_state") in {"definite_gap", "suspected_gap"} or quality.get("fidelity_state") == "disputed":
        return True
    blocking = {"unreadable_text", "critical_symbol_difference", "negation_difference", "date_difference",
                "unit_difference", "table_cell_difference", "code_indentation_difference", "text_difference",
                "missing_text", "extra_text", "missing_content", "unreadable_glyph", "source_suspected_error"}
    return any(i.get("requires_review") and i.get("code") in blocking for i in quality.get("issues") or [])


def public_projection(unit_rows: Sequence[Mapping[str, Any]]) -> dict:
    all_segments = [seg for unit in unit_rows for seg in unit.get("segments") or []]
    selected = [seg for seg in all_segments if seg.get("selection")]
    unresolved = [conf for seg in all_segments for conf in seg.get("conflicts") or []
                  if conf.get("critical") and conf.get("state") == "unresolved"]
    quality_rows = [row.get("quality_assessment") for seg in all_segments
                    for row in seg.get("candidates") or []]
    quality = quality_contracts.quality_summary(quality_rows)
    barriers = []
    for seg in selected:
        if blocks_full_publication(selected_quality(seg)):
            barriers.append({"segment_id": seg["segment_id"], "pages": [
                {"format": "PPTX" if ref.get("unit_kind") == "slide" else "PDF", "page": ref.get("physical_number")}
                for ref in seg["selection"].get("source_regions") or seg.get("sources") or []]})
    return {
        "publication_blockers": barriers,
        "logical_units": len(unit_rows),
        "segments": len(all_segments),
        "selected_segments": len(selected),
        "pending_segments": len(all_segments) - len(selected),
        "unresolved_critical_conflicts": len(unresolved),
        "unresolved_conflicts": sum(1 for seg in all_segments for conf in seg.get("conflicts") or []
                                    if conf.get("state") == "unresolved"),
        "coverage": "complete"
        if all_segments and len(selected) == len(all_segments) and not unresolved
        else "partial"
        if selected
        else "empty",
        "quality_summary": quality,
        "quality_complete": bool(quality.get("quality_complete")) and not unresolved,
        "quality_pending": bool(quality.get("quality_pending")),
        "definite_gap": int(quality.get("definite_gap") or 0),
        "suspected_gap": int(quality.get("suspected_gap") or 0),
        "unknown_quality": int(quality.get("unknown") or 0),
    }


def publication_public(value: Mapping[str, Any]) -> dict:
    return {
        "publication_id": str(value.get("publication_id") or ""),
        "document_id": str(value.get("document_id") or ""),
        "effective_material_id": str(value.get("effective_material_id") or ""),
        "text_revision": str(value.get("text_revision") or ""),
        "provenance_revision": str(value.get("provenance_revision") or ""),
        "alignment_revision": str(value.get("alignment_revision") or ""),
        "fusion_revision": str(value.get("fusion_revision") or ""),
        "source_set_digest": str(value.get("source_set_digest") or ""),
        "content_digest": str(value.get("content_digest") or ""),
        "coverage": dict(value.get("coverage") or {}),
        "conflicts": [dict(row) for row in value.get("conflicts") or [] if isinstance(row, Mapping)],
        "status": str(value.get("status") or "partial"),
        "body_sha256": str(value.get("body_sha256") or ""),
        "display_name": str(value.get("display_name") or ""),
        "created_at": str(value.get("created_at") or ""),
        "derivation_kind": "paired_fusion",
        "quality_summary": dict(value.get("quality_summary") or {}),
        "quality_pending": [dict(row) for row in value.get("quality_pending") or []
                            if isinstance(row, Mapping)],
    }
