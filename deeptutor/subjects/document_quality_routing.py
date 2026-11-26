"""Pure quality routing: frozen repair plans for single files and pairs.

No parser, renderer, model, cache, job or index is started here.  Plans are
derived only from already-frozen candidates/source facts and are intended to be
revalidated by the future executor before any wire call.
"""

from __future__ import annotations

from typing import Any, Mapping, Sequence

from deeptutor.subjects import (
    document_candidate_quality,
    document_content_inventory,
    document_quality_contracts as contracts,
)
from deeptutor.subjects.workbench_errors import WorkbenchCode, WorkbenchError


def _invalid(detail: str) -> WorkbenchError:
    return WorkbenchError(WorkbenchCode.DOCUMENT_QUALITY_PLAN_INVALID, detail=detail)


def _unit_ref(source: Mapping[str, Any]) -> dict:
    return contracts.source_ref(source)


def _execution_plan(inputs):
    """Report the same step graph as execution while retaining old frozen plan identities."""
    from deeptutor.subjects.repair_plan import DEFAULT_OUTPUT_PER_CALL
    legacy = contracts.repair_plan(inputs)
    cap = min(4096, DEFAULT_OUTPUT_PER_CALL)
    targets = [row for row in (*legacy["targets"], *legacy["unresolved"])
               if row["action"] in {"transcribe", "verify", "locate"}]
    estimates_by_id = {}
    for row in targets:
        crop_possible = row.get("bbox") or row.get("region_id") or row["unit_ref"].get("bbox")
        estimates_by_id[row["target_id"]] = 3 if crop_possible else 2
    calls = sum(estimates_by_id.values())
    inputs = {**inputs, "estimates": {
        "wire_calls_upper": calls, "max_single_output": cap if calls else 0,
        "input_tokens_upper": calls * 4096 + len(targets) * (4 * cap + 2048),
        "output_tokens_upper": calls * cap, "target_count": len(targets),
        "batch_count": (len(targets) + 255) // 256,
    }}
    for group in ("targets", "unresolved"):
        inputs[group] = [{**row, "estimated_wire_calls": estimates_by_id.get(row["target_id"], 0),
                          "max_single_output": cap if row["target_id"] in estimates_by_id else 0}
                         for row in legacy[group]]
    result = contracts.repair_plan(inputs)
    result["legacy_plan_id"] = legacy["plan_id"]
    return result


def _plan(*, owner: str, source_refs: Sequence[Mapping[str, Any]], expected: Mapping[str, Any],
          assessment_ids: Sequence[str], targets: Sequence[Mapping[str, Any]],
          skipped: Sequence[Mapping[str, Any]], unresolved: Sequence[Mapping[str, Any]],
          estimates: Mapping[str, Any]) -> dict:
    # Execution pages the frozen manifest; a chapter is allowed to span batches.
    return _execution_plan({
        "owner": owner,
        "source_refs": [contracts.source_ref(row) for row in source_refs],
        "expected_revisions": dict(expected),
        "assessment_ids": list(assessment_ids),
        "targets": list(targets), "skipped": list(skipped),
        "unresolved": list(unresolved), "estimates": dict(estimates),
    })


def _target(source: Mapping[str, Any], *, action: str, reason_codes: Sequence[str],
            region_id: str | None = None, evidence_refs: Sequence[str] = (),
            calls: int = 1, candidate_id: str | None = None, segment_id: str | None = None) -> dict:
    return contracts.repair_target({
        "unit_ref": _unit_ref(source), "region_id": region_id, "action": action,
        "candidate_id": candidate_id, "segment_id": segment_id,
        "reason_codes": list(reason_codes), "evidence_refs": list(evidence_refs),
        "depends_on": [], "estimated_wire_calls": int(calls),
        "max_single_output": 1024 if calls else 0,
    })


def candidate_routes(segment: Mapping[str, Any]) -> tuple[list[dict], list[dict], list[dict]]:
    """Pure product/replay router; every decision stays with its own source."""
    targets, skipped, unresolved = [], [], []
    sources = [row for row in segment.get("sources") or [] if isinstance(row, Mapping)]
    represented = set()
    for candidate in segment.get("candidates") or []:
        refs = candidate.get("source_unit_refs") or []
        assessment = candidate.get("quality_assessment") or contracts.legacy_assessment()
        cid, sid = candidate.get("candidate_id"), segment.get("segment_id")
        represented.update((r.get("material_id"), r.get("unit_id")) for r in refs)
        coverage = assessment.get("coverage_state")
        if contracts.is_clear(assessment):
            for ref in refs:
                skipped.append(_target(ref, action="reuse", reason_codes=["coverage_covered"],
                    candidate_id=cid, segment_id=sid, calls=0))
            continue
        issues = assessment.get("issues") or []
        for ref in refs:
            relevant = [i for i in issues if not i.get("region_id") or ref.get("unit_id") in (i.get("evidence_refs") or [])]
            if not relevant:
                relevant = issues
            gaps = [i for i in relevant if i.get("code") == "missing_required_region"]
            if coverage == "definite_gap" and gaps:
                for issue in gaps:
                    targets.append(_target(ref, action="transcribe", reason_codes=[issue["code"]],
                        region_id=issue.get("region_id"), evidence_refs=issue.get("evidence_refs") or [],
                        candidate_id=cid, segment_id=sid))
            elif coverage == "suspected_gap" or assessment.get("fidelity_state") == "disputed":
                targets.append(_target(ref, action="verify",
                    reason_codes=[i["code"] for i in relevant] or ["cross_source_shortfall"],
                    evidence_refs=[str(sid or ""), str(cid or "")], candidate_id=cid, segment_id=sid))
            else:
                unresolved.append(_target(ref, action="locate",
                    reason_codes=[i["code"] for i in relevant] or ["unknown_inventory"],
                    evidence_refs=[str(sid or ""), str(cid or "")], candidate_id=cid, segment_id=sid, calls=0))
    for ref in sources:
        if (ref.get("material_id"), ref.get("unit_id")) not in represented:
            unresolved.append(_target(ref, action="locate", reason_codes=["missing_candidate"],
                segment_id=segment.get("segment_id"), calls=0))
    return targets, skipped, unresolved


def fusion_review_plan(
    subject_id: str,
    document_id: str,
    *,
    expected_fusion_revision: str,
    expected_document_revision: str,
    expected_alignment_revision: str,
    mode: str,
    segment_ids: Sequence[str] | None = None,
    regions: Sequence[Mapping[str, Any]] | None = None,
) -> dict:
    if mode not in {"all_problems", "selected"}:
        raise _invalid("规划模式必须是 all_problems 或 selected。")
    if mode == "selected" and (not segment_ids or any(not isinstance(row, str) or not row for row in segment_ids)):
        raise _invalid("selected 模式需要非空片段 id。")
    if mode == "all_problems" and segment_ids is not None:
        raise _invalid("all_problems 模式不接受片段 id。")
    from deeptutor.subjects import document_fusion, document_pairs

    pair_state = document_pairs.read_state(subject_id)
    document = document_pairs._find_any(pair_state, document_id)
    if document is None or document.get("dissolved_at"):
        raise _invalid("配对不存在或已解除。")
    if str(document.get("revision") or "") != str(expected_document_revision):
        raise WorkbenchError(WorkbenchCode.REVISION_CONFLICT)
    alignment = document.get("alignment") or {}
    if str(alignment.get("revision") or "") != str(expected_alignment_revision):
        raise WorkbenchError(WorkbenchCode.DOCUMENT_ALIGNMENT_STALE)
    state = document_fusion.read_state(subject_id)
    doc = (state.get("documents") or {}).get(document_id)
    if not isinstance(doc, dict) or not doc.get("candidate_digest"):
        raise _invalid("融合候选尚未生成，无法规划补读。")
    if str(doc.get("revision") or "") != str(expected_fusion_revision):
        raise WorkbenchError(WorkbenchCode.REVISION_CONFLICT)
    view = document_pairs.document_view(subject_id, document, state=pair_state, include_alignment=False)
    if document_fusion._stale(doc, document, view):
        raise WorkbenchError(WorkbenchCode.DOCUMENT_FUSION_STALE)
    wanted = set(segment_ids or [])
    segments = [segment for unit in doc.get("units") or [] for segment in unit.get("segments") or []]
    present = {segment.get("segment_id") for segment in segments}
    if wanted - present:
        raise _invalid("部分所选片段不存在或已变化，请刷新后重新选择。")
    targets, skipped, unresolved, source_refs, assessment_ids = [], [], [], [], []
    for segment in segments:
        if mode == "selected" and segment.get("segment_id") not in wanted:
            continue
        source_refs.extend(segment.get("sources") or [])
        assessment_ids.extend(str(c["quality_assessment"]["assessment_id"])
            for c in segment.get("candidates") or [] if c.get("quality_assessment"))
        chosen, reused, pending = candidate_routes(segment)
        targets.extend(chosen)
        skipped.extend(reused)
        unresolved.extend(pending)
    for index, region in enumerate(regions or []):
        if not isinstance(region, Mapping) or set(region) - {"source_unit_id", "segment_id", "bbox", "order", "atomic_group_id", "reason"}:
            raise _invalid("用户框选区域字段非法。")
        unit_id = str(region.get("source_unit_id") or "")
        matches = [(seg, src) for seg in segments if (mode != "selected" or seg["segment_id"] in wanted)
                   and (not region.get("segment_id") or seg["segment_id"] == region["segment_id"])
                   for src in seg["sources"] if src["unit_id"] == unit_id]
        if len(matches) != 1:
            raise _invalid("请选择该区域所属的具体片段和来源页。")
        segment, source = matches[0]
        bbox = region.get("bbox")
        if not isinstance(bbox, (list, tuple)) or len(bbox) != 4:
            raise _invalid("用户框选区域需要 bbox。")
        if any(type(n) not in (float, int) for n in bbox):
            raise _invalid("框选坐标必须是数字。")
        x0, y0, x1, y1 = bbox
        if not (0 <= x0 < x1 <= 1 and 0 <= y0 < y1 <= 1):
            raise _invalid("用户框选区域坐标非法。")
        bounds = source.get("bbox") or [0, 0, 1, 1]
        if not (bounds[0] <= x0 < x1 <= bounds[2] and bounds[1] <= y0 < y1 <= bounds[3]):
            raise _invalid("框选范围超出了该片段对应的原件区域。")
        ref = {**source, "bbox": [x0, y0, x1, y1]}
        source_refs.append(ref)
        targets.append(contracts.repair_target({
            "unit_ref": contracts.source_ref(ref), "region_id": f"user_region_{index}",
            "action": "transcribe", "reason_codes": ["user_region"],
            "evidence_refs": [str(region.get("reason") or "user_selected_region")],
            "depends_on": [], "bbox": [x0, y0, x1, y1], "region_ids": [f"user_region_{index}"],
            "segment_id": segment["segment_id"], "user_region": True, "estimated_wire_calls": 1, "max_single_output": 1024,
        }))
    # Stable dedupe of refs by physical identity.
    unique_refs = {contracts.canonical(row): row for row in source_refs}
    plan = _plan(
        owner="pair", source_refs=list(unique_refs.values()),
        expected={"fusion_revision": doc.get("revision"), "document_revision": document.get("revision"),
                  "alignment_revision": alignment.get("revision"),
                  "source_set_digest": doc.get("source_set_digest")},
        assessment_ids=sorted(set(assessment_ids)), targets=targets, skipped=skipped,
        unresolved=unresolved,
        estimates={"wire_calls_upper": len(targets),
                   "max_single_output": 1024 if targets else 0,
                   "note": "estimate only; no model call is made by this planner"},
    )
    return plan


def material_inventory_for_routing(subject_id: str, material_id: str,
                                   projection: Mapping[str, Any], record: Mapping[str, Any]) -> dict:
    return document_content_inventory.material_inventory(
        subject_id, material_id, record, projection,
    )


def single_file_page_risks(
    subject_id: str,
    material_id: str,
    projection: Mapping[str, Any],
    record: Mapping[str, Any],
) -> list[dict]:
    inventory = material_inventory_for_routing(subject_id, material_id, projection, record)
    pages: dict[int, list[str]] = {}
    for block in projection.get("blocks") or []:
        if isinstance(block, Mapping):
            number = block.get("slide") if type(block.get("slide")) is int else block.get("page")
            if type(number) is int:
                pages.setdefault(number, []).append(str(block.get("text") or ""))
    page_text = {page: "\n".join(values) for page, values in pages.items()}
    return document_candidate_quality.page_risks(inventory, page_text=page_text)


def single_file_repair_targets(
    subject_id: str,
    material_id: str,
    projection: Mapping[str, Any],
    record: Mapping[str, Any],
    *,
    source_suffix: str,
) -> tuple[list[dict], list[dict]]:
    """Return (locatable page targets, unresolved inventory rows)."""

    if source_suffix.lower() not in {".pdf", ".pptx", ".png", ".jpg", ".jpeg", ".webp"}:
        return [], []
    risks = single_file_page_risks(subject_id, material_id, projection, record)
    targets, unresolved = [], []
    for risk in risks:
        page = risk.get("page")
        if type(page) is not int or page < 1:
            if source_suffix.lower() == ".pptx" and type(risk.get("slide")) is int and risk["slide"] >= 1:
                page = risk["slide"]
            else:
                unresolved.append({"page": None, "slide": risk.get("slide"),
                                   "reason": "unknown_inventory", "assessment": risk.get("assessment")})
                continue
        if risk.get("coverage_state") == "definite_gap":
            targets.append({"page": page, "asset_id": None, "bbox": None,
                            "reason": "missing_required_region",
                            "region_id": next((issue.get("region_id") for issue in risk.get("issues") or []
                                               if issue.get("region_id")), None)})
        elif risk.get("coverage_state") == "suspected_gap":
            targets.append({"page": page, "asset_id": None, "bbox": None,
                            "reason": "cross_source_shortfall"})
        else:
            unresolved.append({"page": page, "slide": None, "reason": "unknown_inventory",
                               "assessment": risk.get("assessment")})
    return targets, unresolved


__all__ = ["fusion_review_plan", "material_inventory_for_routing", "single_file_page_risks",
           "single_file_repair_targets"]


def review_parse_snapshot(subject_id, record, revision):
    """Bind legacy adopted caches to the same immutable identity used by page preview."""
    from deeptutor.subjects import document_state, material_pages, material_reader
    mid = record["material_id"]
    pinned = document_state.pinned_revision(subject_id, record)
    if pinned is not None:
        if pinned["parse_revision"] != revision:
            raise _invalid("解析版本已变化，请刷新后重新规划。")
        return pinned
    if revision.startswith("legacy:"):
        projection = material_reader.source_blocks(subject_id, mid)
        if revision != "legacy:" + material_pages._parse_identity(projection):
            raise _invalid("资料的解析缓存已变化，请刷新后重新规划。")
        return {**projection, "parse_revision": revision, "source_sha256": record["sha256"]}
    return document_state.read_parse_revision(subject_id, mid, revision)


def material_review_plan(
    subject_id: str,
    material_id: str,
    *,
    expected_material_revision: str,
    expected_parse_revision: str,
    expected_text_revision: str,
) -> dict:
    """Plan from the current material parse/text without parsing/rendering.

    The caller must supply all three frozen revisions; no global fallback is
    allowed. Existing risks and inventory are reused; this function never sends
    a model request or writes a cache.
    """

    from pathlib import Path
    from deeptutor.subjects import material_catalog, material_text, document_state

    record, _, _ = material_catalog.find_material(subject_id, material_id)
    if str(record.get("revision") or "") != str(expected_material_revision):
        raise WorkbenchError(WorkbenchCode.REVISION_CONFLICT)
    try:
        document = review_parse_snapshot(subject_id, record, str(expected_parse_revision))
    except Exception as exc:
        raise _invalid("当前解析版本不存在或不可读。") from exc
    identity = material_text.current_text_identity(subject_id, material_id, record=record)
    if str(identity.get("text_revision") or "") != str(expected_text_revision):
        raise WorkbenchError(WorkbenchCode.REVISION_CONFLICT)
    suffix = Path(str(record.get("filename") or "")).suffix.lower()
    risks = single_file_page_risks(subject_id, material_id, document, record)
    source_refs: dict[str, dict] = {}
    targets, unresolved, assessment_ids = [], [], []
    for risk in risks:
        number = risk.get("page") if type(risk.get("page")) is int else risk.get("slide")
        if type(number) is not int or number < 1:
            continue
        kind = "slide" if suffix == ".pptx" else "page"
        source = {
            "material_id": material_id,
            "source_sha256": str(document.get("source_sha256") or record.get("sha256") or ""),
            "material_revision": str(record.get("revision") or ""),
            "unit_kind": kind,
            "unit_id": f"{kind}:{number}",
            "physical_number": number,
        }
        if kind == "slide":
            source["slide_order"] = number
            source["slide_id"] = str((document.get("slide_map") or {}).get(str(number)) or "") or None
        source_refs[contracts.canonical(source)] = source
        assessment = risk.get("assessment") or {}
        aid = assessment.get("assessment_id")
        if aid:
            assessment_ids.append(str(aid))
        action = ("transcribe" if risk.get("coverage_state") == "definite_gap"
                  else "verify" if risk.get("coverage_state") == "suspected_gap" else "locate")
        region_id = next((issue.get("region_id") for issue in risk.get("issues") or []
                          if issue.get("region_id")), None)
        row = contracts.repair_target({
            "unit_ref": contracts.source_ref(source), "region_id": region_id,
            "action": action, "reason_codes": [str(row.get("code")) for row in risk.get("issues") or []]
                               or [str(risk.get("coverage_state") or "unknown_inventory")],
            "evidence_refs": [str(aid or "")], "depends_on": [],
            "estimated_wire_calls": 1 if action in {"transcribe", "verify"} else 0,
            "max_single_output": 1024 if action in {"transcribe", "verify"} else 0,
        })
        (unresolved if action == "locate" else targets).append(row)
    plan = _execution_plan({
        "owner": "material", "source_refs": list(source_refs.values()),
        "expected_revisions": {"material_revision": str(record.get("revision") or ""),
                               "parse_revision": str(document.get("parse_revision") or expected_parse_revision),
                               "text_revision": str(identity.get("text_revision") or "")},
        "assessment_ids": sorted(set(assessment_ids)),
        "targets": targets, "skipped": [], "unresolved": unresolved,
        "estimates": {"wire_calls_upper": sum(row["estimated_wire_calls"] for row in targets),
                      "max_single_output": 1024 if targets else 0,
                      "note": "estimate only; no model call is made by this planner"},
    })
    return plan


__all__.append("material_review_plan")
