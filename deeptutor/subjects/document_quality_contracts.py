"""DQ-01 quality, inventory and repair-plan contracts.

Pure data contracts only: no parser, model, renderer, store or index access.
The existing adoption ``coverage`` field is intentionally separate from this
four-dimensional quality state.
"""

from __future__ import annotations

import hashlib
import json
import math
from typing import Any, Mapping, Sequence

from deeptutor.subjects.workbench_errors import WorkbenchCode, WorkbenchError

SCHEMA_VERSION = 1
POLICY_VERSION = "dq01-content-coverage-v2"
INVENTORY_VERSION = "dq01-source-inventory-v2"
QUALITY_COVERAGE = ("unchecked", "covered", "definite_gap", "suspected_gap", "unknown")
FIDELITY_STATES = ("unchecked", "disputed", "machine_reviewed", "unknown")
CONFIRMATION_STATES = ("unconfirmed", "user_confirmed")
ASSESSED_BY = ("rule", "model", "user", "legacy_unknown")
REGION_KINDS = ("body", "title", "list", "formula", "table", "figure", "code", "caption",
                "header", "footer", "decorative", "unknown")
REGION_STATUS = ("located", "suggested", "unlocated")
EVIDENCE_KINDS = ("source_structure", "parser_layout", "render_observation", "model_proposal", "user")
MATCH_KINDS = ("direct", "machine_proposed", "user", "unmapped")
SCOPE_STATES = ("complete", "partial", "unknown")
PLAN_ACTIONS = ("reuse", "locate", "transcribe", "verify", "manual_review")
ISSUE_CODES = (
    "missing_required_region", "unlocated_region", "unknown_inventory",
    "missing_candidate", "source_visual_unreviewed", "cross_source_shortfall",
    "unreadable_text", "model_acceptable_ignored", "inventory_partial",
    "low_information_density", "ambiguous_region_order", "unsupported_render",
    "source_text_unreliable", "partial_region", "source_identity_mismatch",
    # DQ-02 independent transcription/verification issue kinds.  These are
    # review annotations, not assertions that the candidate is wrong.
    "critical_symbol_difference", "negation_difference", "date_difference",
    "unit_difference", "table_cell_difference", "code_indentation_difference",
    "text_difference", "missing_text", "extra_text", "missing_content",
    "independent_transcript_empty", "unreadable_glyph", "source_suspected_error",
)
ISSUE_CERTAINTY = ("observed", "uncertain")


def canonical(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), default=str)


def digest(scope: str, value: Any) -> str:
    return hashlib.sha256(f"{scope}\0{canonical(value)}".encode("utf-8")).hexdigest()


def _invalid(detail: str) -> WorkbenchError:
    return WorkbenchError(WorkbenchCode.INVALID_INPUT, detail=detail)


def _schema(value: Mapping[str, Any]) -> None:
    version = value.get("schema_version", SCHEMA_VERSION)
    if type(version) is not int or version != SCHEMA_VERSION:
        raise _invalid("质量数据版本不受支持。")


def _text(value: Any, what: str, *, maximum: int = 100_000) -> str:
    if not isinstance(value, str) or not value:
        raise _invalid(f"{what} 必须是非空文本。")
    if len(value) > maximum:
        raise _invalid(f"{what} 过长。")
    return value


def _bbox(value: Any) -> list[float] | None:
    if value is None:
        return None
    if not isinstance(value, (list, tuple)) or len(value) != 4:
        raise _invalid("区域坐标必须是四个数字或 null。")
    out = []
    for item in value:
        if isinstance(item, bool) or not isinstance(item, (int, float)):
            raise _invalid("区域坐标必须是有限数字。")
        number = float(item)
        if not math.isfinite(number) or not 0 <= number <= 1:
            raise _invalid("区域坐标必须位于 [0,1]。")
        out.append(round(number, 6))
    if out[2] <= out[0] or out[3] <= out[1]:
        raise _invalid("区域坐标必须满足 x0<x1 且 y0<y1。")
    return out


def source_ref(value: Any) -> dict:
    if not isinstance(value, Mapping):
        raise _invalid("来源引用必须是对象。")
    number = value.get("physical_number")
    if type(number) is not int or number < 1:
        raise _invalid("来源物理页码必须是正整数。")
    out = {
        "material_id": _text(value.get("material_id"), "来源材料 id", maximum=256),
        "source_sha256": _text(value.get("source_sha256"), "来源哈希", maximum=128),
        "material_revision": _text(value.get("material_revision"), "来源版本", maximum=256),
        "unit_kind": str(value.get("unit_kind") or ""),
        "unit_id": _text(value.get("unit_id"), "来源单元 id", maximum=512),
        "physical_number": number,
        "slide_id": str(value.get("slide_id") or "") or None,
        "slide_order": int(value["slide_order"]) if type(value.get("slide_order")) is int else None,
    }
    if out["unit_kind"] not in {"page", "slide"} or out["physical_number"] < 1:
        raise _invalid("来源页/幻灯片身份无效。")
    if value.get("bbox") is not None:
        out["bbox"] = _bbox(value["bbox"])
    if value.get("variant_id"):
        out["variant_id"] = _text(value["variant_id"], "格式来源 id", maximum=256)
    return out


def issue(value: Any) -> dict:
    if not isinstance(value, Mapping):
        raise _invalid("质量问题必须是对象。")
    code = str(value.get("code") or "")
    if code not in ISSUE_CODES:
        raise _invalid("质量问题代码无效。")
    certainty = str(value.get("certainty") or "observed")
    if certainty not in ISSUE_CERTAINTY:
        raise _invalid("质量问题确定性无效。")
    span = value.get("candidate_span")
    if span is not None:
        if not isinstance(span, Mapping) or span.get("unit") != "codepoint":
            raise _invalid("候选 span 单位必须是 codepoint。")
        start, end = span.get("start"), span.get("end")
        if type(start) is not int or type(end) is not int or start < 0 or end <= start:
            raise _invalid("候选 span 必须是 Codepoint 半开区间。")
        span = {"start": start, "end": end, "unit": "codepoint"}
    quoted = value.get("quoted_text")
    if quoted is not None and not isinstance(quoted, str):
        raise _invalid("引用文本必须是字符串或 null。")
    evidence = [str(row)[:200] for row in value.get("evidence_refs") or []]
    issue_id = str(value.get("issue_id") or "qi_" + digest("quality-issue", {
        "code": code, "region_id": value.get("region_id"), "span": span,
        "quoted_text": quoted,
    })[:24])
    return {
        "issue_id": issue_id,
        "code": code,
        "region_id": str(value.get("region_id") or "") or None,
        "candidate_span": span,
        "quoted_text": quoted,
        "observed_difference": str(value.get("observed_difference") or "")[:1000],
        "certainty": certainty,
        "evidence_refs": evidence,
        "requires_review": bool(value.get("requires_review", True)),
    }


def region(value: Any, *, source_ref_value: Mapping[str, Any] | None = None) -> dict:
    if not isinstance(value, Mapping):
        raise _invalid("内容区域必须是对象。")
    kind = str(value.get("kind") or "unknown")
    if kind not in REGION_KINDS:
        raise _invalid("内容区域类型无效。")
    required = value.get("required")
    if required is not None and type(required) is not bool:
        raise _invalid("required 只能是 true、false 或 null。")
    status = str(value.get("region_status") or "unlocated")
    if status not in REGION_STATUS:
        raise _invalid("区域定位状态无效。")
    evidence_kind = str(value.get("evidence_kind") or "source_structure")
    if evidence_kind not in EVIDENCE_KINDS:
        raise _invalid("区域证据类型无效。")
    if evidence_kind == "model_proposal" and status == "located":
        raise _invalid("模型提出的区域须保留建议状态，不能直接成为已确认位置。")
    bbox = _bbox(value.get("bbox"))
    if status == "located" and bbox is None and value.get("object_ref") is None:
        raise _invalid("located 区域必须有 bbox 或 stable object_ref。")
    ref = source_ref(source_ref_value or value.get("source_ref") or {})
    region_id = str(value.get("region_id") or "r_" + digest("content-region", {
        "source": ref, "kind": kind, "order": value.get("order"), "bbox": bbox,
        "object_ref": value.get("object_ref"),
    })[:24])
    return {
        "region_id": region_id,
        "source_ref": ref,
        "kind": kind,
        "required": required,
        "order": int(value["order"]) if type(value.get("order")) is int else None,
        "bbox": bbox,
        "coordinate_space": str(value.get("coordinate_space") or "normalized_page"),
        "object_ref": str(value.get("object_ref") or "") or None,
        "evidence_kind": evidence_kind,
        "region_status": status,
        "linked_group_id": str(value.get("linked_group_id") or "") or None,
    }


def inventory(value: Any, *, allow_internal: bool = False) -> dict:
    if not isinstance(value, Mapping):
        raise _invalid("内容清单必须是对象。")
    _schema(value)
    scope = str(value.get("scope_state") or "unknown")
    if scope not in SCOPE_STATES:
        raise _invalid("内容清单范围状态无效。")
    ref = source_ref(value.get("source_ref") or {})
    raw_regions = [row for row in value.get("regions") or [] if isinstance(row, Mapping)]
    for raw in raw_regions:
        raw_ref = raw.get("source_ref")
        if isinstance(raw_ref, Mapping) and raw_ref.get("material_id") not in (None, ref["material_id"]):
            raise _invalid("内容区域不能跨材料引用。")
    regions = [region(row, source_ref_value=(row.get("source_ref") or ref)) for row in raw_regions]
    for row in regions:
        if (row["source_ref"]["material_id"] != ref["material_id"]
                or row["source_ref"]["source_sha256"] != ref["source_sha256"]
                or row["source_ref"]["material_revision"] != ref["material_revision"]):
            raise _invalid("内容区域不能跨材料或跨源哈希引用。")
    issues = [issue(row) for row in value.get("issues") or []]
    region_texts = value.get("region_texts")
    out = {
        "schema_version": SCHEMA_VERSION,
        "inventory_id": str(value.get("inventory_id") or "inv_" + digest("content-inventory", {
            "source_ref": ref, "parser_revision": value.get("parser_revision"),
            "text_revision": value.get("text_revision"), "regions": regions,
            "scope_state": scope, "issues": issues, "region_texts": region_texts,
            "inventory_version": value.get("inventory_version") or INVENTORY_VERSION,
        })[:24]),
        "source_ref": ref,
        "parser_revision": str(value.get("parser_revision") or ""),
        "text_revision": str(value.get("text_revision") or ""),
        "inventory_version": str(value.get("inventory_version") or INVENTORY_VERSION),
        "scope_state": scope,
        "regions": regions,
        "issues": issues,
    }
    if allow_internal and isinstance(region_texts, Mapping):
        out["region_texts"] = {str(k): str(v) for k, v in region_texts.items() if isinstance(v, str)}
    return out


def public_inventory(value: Mapping[str, Any]) -> dict:
    out = inventory(value, allow_internal=False)
    return out


def assessment(value: Any, *, legacy: bool = False) -> dict:
    if not isinstance(value, Mapping):
        raise _invalid("质量评估必须是对象。")
    _schema(value)
    coverage = str(value.get("coverage_state") or "unchecked")
    if coverage not in QUALITY_COVERAGE:
        raise _invalid("覆盖状态无效。")
    fidelity = str(value.get("fidelity_state") or "unchecked")
    if fidelity not in FIDELITY_STATES:
        raise _invalid("忠实性状态无效。")
    confirmation = str(value.get("confirmation_state") or "unconfirmed")
    if confirmation not in CONFIRMATION_STATES:
        raise _invalid("确认状态无效。")
    assessed_by = str(value.get("assessed_by") or ("legacy_unknown" if legacy else "rule"))
    if assessed_by not in ASSESSED_BY:
        raise _invalid("评估来源无效。")
    issues = [issue(row) for row in value.get("issues") or []]
    scope = [str(row) for row in value.get("reviewed_scope") or []]
    matches = [region_match(row) for row in value.get("region_matches") or []]
    inventory_digest = str(value.get("inventory_digest") or "")
    candidate_digest = str(value.get("candidate_digest") or "")
    if not inventory_digest or not candidate_digest:
        raise _invalid("质量评估缺少清单/候选摘要。")
    assessment_id = str(value.get("assessment_id") or "qa_" + digest("quality-assessment", {
        "policy_version": value.get("policy_version") or POLICY_VERSION,
        "inventory_digest": inventory_digest, "candidate_digest": candidate_digest,
        "coverage_state": coverage, "fidelity_state": fidelity,
        "confirmation_state": confirmation, "assessed_by": assessed_by,
        "issues": issues, "reviewed_scope": scope, "region_matches": matches,
        "stale": bool(value.get("stale")), "candidate_id": value.get("candidate_id"),
    })[:24])
    return {
        "schema_version": SCHEMA_VERSION,
        "assessment_id": assessment_id,
        "policy_version": str(value.get("policy_version") or POLICY_VERSION),
        "inventory_digest": inventory_digest,
        "candidate_digest": candidate_digest,
        "candidate_id": str(value.get("candidate_id") or ""),
        "coverage_state": coverage,
        "fidelity_state": fidelity,
        "confirmation_state": confirmation,
        "reviewed_scope": scope,
        "region_matches": matches,
        "issues": issues,
        "stale": bool(value.get("stale")),
        "assessed_by": assessed_by,
    }


def legacy_assessment(*, inventory_digest: str = "", candidate_digest: str = "") -> dict:
    return assessment({
        "coverage_state": "unknown", "fidelity_state": "unknown",
        "confirmation_state": "unconfirmed", "assessed_by": "legacy_unknown",
        "inventory_digest": inventory_digest or "legacy_inventory",
        "candidate_digest": candidate_digest or "legacy_candidate",
        "issues": [issue({"code": "unknown_inventory", "certainty": "uncertain",
                          "observed_difference": "旧数据没有质量清单。"} )],
    }, legacy=True)


def is_clear(value: Mapping[str, Any] | None) -> bool:
    if not isinstance(value, Mapping):
        return False
    if (value.get("coverage_state") != "covered" or value.get("stale")
            or value.get("fidelity_state") == "disputed"):
        return False
    if value.get("assessed_by") == "user" and value.get("confirmation_state") != "user_confirmed":
        return False
    if value.get("assessed_by") not in {"rule", "user"}:
        return False
    return not any(bool(issue.get("requires_review")) for issue in value.get("issues") or []
                   if isinstance(issue, Mapping))


def is_gap(value: Mapping[str, Any] | None) -> bool:
    return isinstance(value, Mapping) and value.get("coverage_state") in {"definite_gap", "suspected_gap"}


def quality_summary(assessments: Sequence[Mapping[str, Any] | None]) -> dict:
    rows = [row for row in assessments if isinstance(row, Mapping)]
    return {
        "total": len(assessments),
        "covered": sum(row.get("coverage_state") == "covered" for row in rows),
        "definite_gap": sum(row.get("coverage_state") == "definite_gap" for row in rows),
        "suspected_gap": sum(row.get("coverage_state") == "suspected_gap" for row in rows),
        "unknown": sum(row.get("coverage_state") in {"unknown", "unchecked"} for row in rows)
        + max(0, len(assessments) - len(rows)),
        "disputed": sum(row.get("fidelity_state") == "disputed" for row in rows),
        "user_confirmed": sum(row.get("confirmation_state") == "user_confirmed" for row in rows),
        "legacy_unknown": sum(row.get("assessed_by") == "legacy_unknown" for row in rows),
        "issues": [issue(row) for item in rows for row in item.get("issues") or []],
        "quality_complete": bool(rows) and all(is_clear(row) for row in rows)
        and len(rows) == len(assessments),
        "quality_pending": not assessments or any(not is_clear(row) for row in assessments),
    }


def repair_target(value: Any) -> dict:
    if not isinstance(value, Mapping):
        raise _invalid("补读目标必须是对象。")
    action = str(value.get("action") or "")
    if action not in PLAN_ACTIONS:
        raise _invalid("补读动作无效。")
    target_id = str(value.get("target_id") or "rt_" + digest("repair-target", {
        "unit_ref": value.get("unit_ref"), "region_id": value.get("region_id"),
        "action": action, "reason_codes": value.get("reason_codes"),
        "candidate_id": value.get("candidate_id"), "segment_id": value.get("segment_id"),
    })[:24])
    return {
        "target_id": target_id,
        "candidate_id": str(value.get("candidate_id") or "") or None,
        "segment_id": str(value.get("segment_id") or "") or None,
        "unit_ref": dict(value.get("unit_ref") or {}),
        "region_id": str(value.get("region_id") or "") or None,
        "action": action,
        "reason_codes": [str(row) for row in value.get("reason_codes") or []],
        "evidence_refs": [str(row) for row in value.get("evidence_refs") or []],
        "depends_on": [str(row) for row in value.get("depends_on") or []],
        "bbox": _bbox(value["bbox"]) if value.get("bbox") is not None else None,
        "region_ids": [str(row) for row in value.get("region_ids") or []],
        "user_region": bool(value.get("user_region")),
        "estimated_wire_calls": int(value.get("estimated_wire_calls") or 0),
        "max_single_output": int(value.get("max_single_output") or 0),
    }


def repair_plan(value: Any) -> dict:
    if not isinstance(value, Mapping):
        raise _invalid("补读计划必须是对象。")
    targets = [repair_target(row) for row in value.get("targets") or []]
    skipped = [repair_target(row) for row in value.get("skipped") or []]
    unresolved = [repair_target(row) for row in value.get("unresolved") or []]
    body = {
        "schema_version": SCHEMA_VERSION,
        "owner": str(value.get("owner") or ""),
        "source_refs": [source_ref(row) for row in value.get("source_refs") or []],
        "expected_revisions": dict(value.get("expected_revisions") or {}),
        "assessment_ids": [str(row) for row in value.get("assessment_ids") or []],
        "policy_version": str(value.get("policy_version") or POLICY_VERSION),
        "targets": targets,
        "skipped": skipped,
        "unresolved": unresolved,
        "estimates": dict(value.get("estimates") or {}),
    }
    body["plan_id"] = "plan_" + digest("repair-plan", body)[:24]
    return body


__all__ = [
    "SCHEMA_VERSION", "POLICY_VERSION", "INVENTORY_VERSION",
    "QUALITY_COVERAGE", "FIDELITY_STATES", "CONFIRMATION_STATES", "ASSESSED_BY",
    "REGION_KINDS", "REGION_STATUS", "EVIDENCE_KINDS", "SCOPE_STATES", "PLAN_ACTIONS",
    "ISSUE_CODES", "ISSUE_CERTAINTY", "canonical", "digest", "source_ref", "issue",
    "region", "inventory", "public_inventory", "assessment", "legacy_assessment",
    "is_clear", "is_gap", "quality_summary", "repair_target", "repair_plan",
]


def region_match(value: Any) -> dict:
    if not isinstance(value, Mapping):
        raise _invalid("区域映射必须是对象。")
    match_kind = str(value.get("match_kind") or "")
    if match_kind not in MATCH_KINDS:
        raise _invalid("区域映射类型无效。")
    span = value.get("candidate_span")
    if span is not None:
        if not isinstance(span, Mapping) or span.get("unit") != "codepoint":
            raise _invalid("候选区域映射 span 单位必须是 codepoint。")
        start, end = span.get("start"), span.get("end")
        if type(start) is not int or type(end) is not int or start < 0 or end <= start:
            raise _invalid("候选区域映射 span 必须是 codepoint 半开区间。")
        span = {"start": start, "end": end, "unit": "codepoint"}
    if match_kind != "unmapped" and span is None:
        raise _invalid("已映射区域必须提供候选 span。")
    return {
        "region_id": _text(value.get("region_id"), "区域 id", maximum=256),
        "candidate_span": span,
        "match_kind": match_kind,
        "mapping_evidence": [str(row)[:500] for row in value.get("mapping_evidence") or []],
    }


def candidate_quality(value: Any, *, raw_text: str | None = None) -> dict:
    candidate_id = _text(value.get("candidate_id"), "候选 id", maximum=256)
    digest_value = _text(value.get("candidate_text_sha256"), "候选正文摘要", maximum=128)
    matches = [region_match(row) for row in value.get("region_matches") or []]
    if raw_text is not None:
        if not isinstance(raw_text, str):
            raise _invalid("raw_text 必须是文本。")
        for row in matches:
            span = row.get("candidate_span")
            if span is not None and span["end"] > len(raw_text):
                raise _invalid("候选 span 超出 raw_text 的 Unicode codepoint 范围。")
    return {
        "schema_version": SCHEMA_VERSION,
        "candidate_id": candidate_id,
        "candidate_text_sha256": digest_value,
        "region_matches": matches,
    }


__all__.extend(["region_match", "candidate_quality"])
