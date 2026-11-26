"""DQ-03 explicit import, selection, revocation and quality confirmation.

Quality-review job products are immutable evidence.  Import copies selected
candidates into the current fusion draft without selecting them; selection and
user confirmation remain separate commands.  Nothing here publishes or starts
an index.
"""

from __future__ import annotations

from contextlib import nullcontext
from copy import deepcopy
from functools import wraps
import hashlib
from typing import Any, Mapping, Sequence

from deeptutor.subjects import (
    document_fusion,
    document_fusion_contracts as contracts,
    document_quality_contracts as quality,
    document_quality_jobs,
    json_store,
    material_catalog,
    material_text,
    store,
    workbench_jobs,
)
from deeptutor.subjects.learning import publication_transactions
from deeptutor.subjects.workbench_contracts import require_uuid4, utc_now
from deeptutor.subjects.workbench_errors import WorkbenchCode, WorkbenchError


def _err(code: WorkbenchCode, detail: str = "") -> WorkbenchError:
    return WorkbenchError(code, detail=detail)


def _sha(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _job(subject_id: str, job_id: str) -> tuple[dict, dict, dict]:
    internal = workbench_jobs.read_job(subject_id, job_id)
    if internal.get("kind") != document_quality_jobs.JOB_KIND:
        raise _err(WorkbenchCode.DOCUMENT_QUALITY_JOB_NOT_FOUND)
    if internal.get("status") in {"queued", "running"}:
        raise _err(WorkbenchCode.REVISION_CONFLICT, "请等待补读任务结束后再导入候选")
    public = document_quality_jobs._job_public(internal)
    meta = internal.get("metadata") or {}
    return internal, public, meta


def _candidate_snapshot(job: Mapping[str, Any], candidate_id: str) -> dict:
    source = job.get("quality_review") or {}
    for row in source.get("candidates") or []:
        if row.get("candidate_id") == candidate_id:
            candidate = deepcopy(dict(row))
            for review in source.get("reviews") or []:
                if (
                    review.get("status") == "reviewed"
                    and review.get("candidate_id") == candidate_id
                    and review.get("candidate_text_sha256") == candidate.get("raw_text_sha256")
                ):
                    raw = dict(candidate["quality_assessment"])
                    raw.pop("assessment_id", None)
                    raw["issues"] = list(raw.get("issues") or []) + list(review.get("issues") or [])
                    if (
                        review.get("coverage_result") == "partial"
                        and raw.get("coverage_state") != "definite_gap"
                    ):
                        raw["coverage_state"] = "suspected_gap"
                    if review.get("fidelity_result") == "mismatch":
                        raw["fidelity_state"] = "disputed"
                    candidate["quality_assessment"] = quality.assessment(raw)
            return candidate
    for step in source.get("steps") or []:
        if step.get("result_ref") == candidate_id and isinstance(step.get("candidate"), Mapping):
            return deepcopy(dict(step["candidate"]))
    raise _err(WorkbenchCode.DOCUMENT_QUALITY_PLAN_INVALID, "质量任务中找不到该候选")


def _source_ref_for(candidate: Mapping[str, Any], document: Mapping[str, Any]) -> dict:
    source_ref = candidate.get("source_ref") or {}
    variants = {str(row.get("variant_id")): row for row in document.get("variants") or []}
    material_id = str(source_ref.get("material_id") or "")
    variant = next(
        (row for row in variants.values() if str(row.get("material_id") or "") == material_id), None
    )
    if variant is None:
        raise _err(WorkbenchCode.DOCUMENT_FUSION_STALE, "候选来源不属于当前配对")
    if str(source_ref.get("material_revision") or "") != str(
        variant.get("material_revision") or ""
    ):
        raise _err(WorkbenchCode.DOCUMENT_FUSION_STALE, "候选来源版本已变化")
    if str(source_ref.get("source_sha256") or "") != str(variant.get("source_sha256") or ""):
        raise _err(WorkbenchCode.DOCUMENT_FUSION_STALE, "候选来源字节已变化")
    out = {
        **dict(source_ref),
        "variant_id": str(variant.get("variant_id") or ""),
        "material_revision": str(variant.get("material_revision") or ""),
        "source_sha256": str(variant.get("source_sha256") or ""),
    }
    return out


def import_pair_candidates(
    subject_id: str,
    document_id: str,
    *,
    request_id: str,
    expected_fusion_revision: str,
    expected_document_revision: str,
    expected_alignment_revision: str,
    quality_job_id: str,
    expected_job_revision: str,
    candidate_ids: Sequence[str],
) -> dict:
    request_id = require_uuid4(request_id)
    if (
        not isinstance(candidate_ids, Sequence)
        or isinstance(candidate_ids, (str, bytes))
        or not candidate_ids
    ):
        raise _err(WorkbenchCode.INVALID_INPUT, "candidate_ids 必须是非空数组")
    ids = []
    for row in candidate_ids:
        if not isinstance(row, str) or not row or row in ids:
            raise _err(WorkbenchCode.INVALID_INPUT, "candidate_ids 必须不重复")
        ids.append(row)
    digest = contracts.digest(
        "quality-import",
        {
            "document_id": document_id,
            "fusion_revision": expected_fusion_revision,
            "document_revision": expected_document_revision,
            "alignment_revision": expected_alignment_revision,
            "quality_job_id": quality_job_id,
            "job_revision": expected_job_revision,
            "candidate_ids": ids,
        },
    )
    early_state = document_fusion.read_state(subject_id)
    prior = document_fusion._prior(early_state, document_id, request_id, digest)
    if prior is not None:
        return prior
    pair_state, document, doc = document_fusion._current_fusion(subject_id, document_id)
    if str(document.get("revision") or "") != str(expected_document_revision):
        raise _err(WorkbenchCode.REVISION_CONFLICT)
    if str((document.get("alignment") or {}).get("revision") or "") != str(
        expected_alignment_revision
    ):
        raise _err(WorkbenchCode.DOCUMENT_ALIGNMENT_STALE)
    if str(doc.get("revision") or "") != str(expected_fusion_revision):
        raise _err(WorkbenchCode.REVISION_CONFLICT)
    internal, public, meta = _job(subject_id, quality_job_id)
    if internal.get("revision") != expected_job_revision:
        raise _err(WorkbenchCode.REVISION_CONFLICT)
    if meta.get("owner") != "pair" or str(meta.get("owner_id")) != document_id:
        raise _err(WorkbenchCode.INVALID_INPUT, "质量任务不属于该配对")
    selected = [_candidate_snapshot(public, cid) for cid in ids]
    for row in selected:
        if row.get("adopted") is True:
            raise _err(WorkbenchCode.DOCUMENT_FUSION_INVALID, "质量任务候选不是未采用的正文")
        if str(row.get("raw_text_sha256") or "") != _sha(str(row.get("text") or "")):
            raise _err(WorkbenchCode.DOCUMENT_QUALITY_PLAN_INVALID, "候选正文 hash 不一致")
        if row.get("quality_assessment") is None:
            raise _err(WorkbenchCode.DOCUMENT_QUALITY_PLAN_INVALID, "候选缺少质量评估")
        if row.get("target_id") is None or row.get("segment_id") is None:
            raise _err(WorkbenchCode.DOCUMENT_QUALITY_PLAN_INVALID, "候选缺少目标片段身份")
        source_ref = _source_ref_for(row, document)
        # The job source snapshot must still match the current pair.
        if str(source_ref.get("material_revision") or "") != str(
            next(
                (
                    v.get("material_revision")
                    for v in document.get("variants") or []
                    if v.get("material_id") == source_ref.get("material_id")
                ),
                "",
            )
        ):
            raise _err(WorkbenchCode.DOCUMENT_FUSION_STALE)
    with document_fusion._transaction(subject_id):
        state = document_fusion.read_state(subject_id)
        current = document_fusion._document(state, document_id)
        prior = document_fusion._prior(state, document_id, request_id, digest)
        if prior is not None:
            return prior
        if str(current.get("revision") or "") != str(expected_fusion_revision):
            raise _err(WorkbenchCode.REVISION_CONFLICT)
        pair_state, document2, _doc2 = document_fusion._current_fusion(subject_id, document_id)
        if str(document2.get("revision") or "") != str(expected_document_revision):
            raise _err(WorkbenchCode.REVISION_CONFLICT)
        if str((document2.get("alignment") or {}).get("revision") or "") != str(
            expected_alignment_revision
        ):
            raise _err(WorkbenchCode.DOCUMENT_ALIGNMENT_STALE)
        document_quality_jobs._assert_current(subject_id, meta)
        imports = current.setdefault("quality_imports", {})
        existing_ids = {
            c["candidate_id"] for record in imports.values() for c in record["candidates"]
        }
        for candidate in selected:
            if candidate["candidate_id"] in existing_ids:
                continue
            segment = None
            unit = None
            for u in current["units"]:
                for s in u["segments"]:
                    if s.get("segment_id") == candidate.get("segment_id"):
                        unit, segment = u, s
                        break
                if segment is not None:
                    break
            if segment is None:
                raise _err(WorkbenchCode.DOCUMENT_FUSION_STALE, "目标片段已变化")
            ref = _source_ref_for(candidate, document2)
            matching = [
                r
                for r in segment["sources"]
                if r.get("material_id") == ref.get("material_id")
                and r.get("physical_number") == ref.get("physical_number")
            ]
            if not matching:
                raise _err(WorkbenchCode.DOCUMENT_FUSION_STALE, "候选原页不属于该片段")
            if candidate.get("scope") == "full_page" and all(
                r.get("bbox") and list(r["bbox"]) != [0, 0, 1, 1] for r in matching
            ):
                raise _err(WorkbenchCode.DOCUMENT_FUSION_INVALID, "整页扩读候选不能冒充原局部片段")
            _verify_image(subject_id, quality_job_id, candidate)
            if candidate.get("scope") == "region" and not any(
                r.get("bbox") == ref.get("bbox") for r in matching
            ):
                raw = dict(candidate["quality_assessment"])
                raw.pop("assessment_id", None)
                raw["issues"] = [
                    *raw.get("issues", []),
                    quality.issue(
                        {
                            "code": "partial_region",
                            "region_id": candidate.get("region_id"),
                            "observed_difference": "所选裁图仅包含该片段的一部分。 ",
                        }
                    ),
                ]
                if raw.get("coverage_state") != "definite_gap":
                    raw["coverage_state"] = "suspected_gap"
                candidate["quality_assessment"] = quality.assessment(raw)
            imported = contracts.candidate(
                {
                    "candidate_id": candidate["candidate_id"],
                    "variant_id": ref["variant_id"],
                    "method": "quality_candidate",
                    "source_unit_refs": [ref],
                    "text": candidate["text"],
                    "quality_assessment": candidate["quality_assessment"],
                    "quality_job_id": quality_job_id,
                    "quality_review_id": candidate.get("review_id"),
                    "quality_scope": candidate.get("scope") or "region",
                    "quality_evidence": {
                        "image_ref": candidate.get("image_ref"),
                        "crop_hash": candidate.get("image_crop_hash"),
                        "full_image_hash": candidate.get("image_full_hash"),
                    },
                    "region_id": candidate.get("region_id"),
                    "regions": candidate.get("regions") or [],
                    "raw_text_sha256": candidate.get("raw_text_sha256"),
                    "image_crop_hash": candidate.get("image_crop_hash"),
                    "image_full_hash": candidate.get("image_full_hash"),
                    "machine_reviewed": candidate.get("machine_reviewed") is True,
                    "review_id": candidate.get("review_id"),
                    "source_signature": contracts.digest("quality-candidate-source", ref),
                },
                segment_id=segment["segment_id"],
                logical_unit_id=unit["logical_unit_id"],
            )
            existing = next(
                (
                    row
                    for row in segment.get("candidates") or []
                    if row.get("candidate_id") == imported["candidate_id"]
                ),
                None,
            )
            if existing is None:
                segment.setdefault("candidates", []).append(imported)
            imports.setdefault(
                quality_job_id,
                {
                    "quality_job_id": quality_job_id,
                    "job_revision": expected_job_revision,
                    "document_id": document_id,
                    "imported_at": utc_now(),
                    "candidates": [],
                },
            )["candidates"].append(
                {
                    "candidate_id": candidate["candidate_id"],
                    "target_id": candidate.get("target_id"),
                    "segment_id": candidate.get("segment_id"),
                    "quality_job_id": quality_job_id,
                    "raw_text_sha256": candidate.get("raw_text_sha256"),
                    "quality_assessment": candidate.get("quality_assessment"),
                }
            )
        current["summary"] = contracts.public_projection(current["units"])
        result = {
            "document_id": document_id,
            "imported_candidate_ids": [row["candidate_id"] for row in selected],
            "quality_job_id": quality_job_id,
            "duplicate": False,
        }
        return document_fusion._write(
            subject_id, state, current, request_id=request_id, digest=digest, result=result
        )


def _inventory_correction(correction, reason, regions, evidence_ref):
    """A local human annotation retains the machine finding and its original geometry."""
    if correction is None:
        return None
    if (
        not isinstance(correction, Mapping)
        or set(correction) - {"region_id", "required", "bbox"}
        or correction.get("region_id") not in regions
        or not str(reason).strip()
        or len(str(reason)) > 500
        or type(correction.get("required")) is not bool
    ):
        raise _err(WorkbenchCode.INVALID_INPUT, "请指定已核对的区域，并说明修正依据")
    box = correction.get("bbox")
    outer = evidence_ref.get("bbox") or [0, 0, 1, 1]
    if box is not None and (
        not isinstance(box, list)
        or len(box) != 4
        or any(type(n) not in (int, float) for n in box)
        or not (outer[0] <= box[0] < box[2] <= outer[2] and outer[1] <= box[1] < box[3] <= outer[3])
    ):
        raise _err(WorkbenchCode.INVALID_INPUT, "修正后的范围必须位于本次核对的原图内")
    return {
        "region_id": correction["region_id"],
        "required": correction["required"],
        "bbox": box,
        "original_bbox": evidence_ref.get("bbox"),
        "reason": reason.strip(),
        "actor": "user",
    }


def confirm_pair_quality(
    subject_id: str,
    document_id: str,
    *,
    request_id: str,
    expected_fusion_revision: str,
    expected_document_revision: str,
    expected_alignment_revision: str,
    candidate_id: str,
    text_hash: str,
    assessment_id: str,
    image_hash: str,
    region_ids: Sequence[str],
    reason: str = "",
    correction: Mapping | None = None,
) -> dict:
    request_id = require_uuid4(request_id)
    digest = contracts.digest(
        "quality-confirmation",
        {
            "document_id": document_id,
            "fusion_revision": expected_fusion_revision,
            "document_revision": expected_document_revision,
            "alignment_revision": expected_alignment_revision,
            "candidate_id": candidate_id,
            "text_hash": text_hash,
            "assessment_id": assessment_id,
            "image_hash": image_hash,
            "region_ids": list(region_ids),
            "reason": reason,
            **({"correction": correction} if correction is not None else {}),
        },
    )
    early_prior = document_fusion._prior(
        document_fusion.read_state(subject_id), document_id, request_id, digest
    )
    if early_prior is not None:
        return early_prior
    pair_state, document, doc = document_fusion._current_fusion(subject_id, document_id)
    if str(document.get("revision") or "") != str(expected_document_revision):
        raise _err(WorkbenchCode.REVISION_CONFLICT)
    if str((document.get("alignment") or {}).get("revision") or "") != str(
        expected_alignment_revision
    ):
        raise _err(WorkbenchCode.DOCUMENT_ALIGNMENT_STALE)
    if str(doc.get("revision") or "") != str(expected_fusion_revision):
        raise _err(WorkbenchCode.REVISION_CONFLICT)
    with document_fusion._transaction(subject_id):
        state = document_fusion.read_state(subject_id)
        current = document_fusion._document(state, document_id)
        prior = document_fusion._prior(state, document_id, request_id, digest)
        if prior is not None:
            return prior
        if str(current.get("revision") or "") != str(expected_fusion_revision):
            raise _err(WorkbenchCode.REVISION_CONFLICT)
        _, locked_document, _ = document_fusion._current_fusion(subject_id, document_id)
        if (
            locked_document["revision"] != expected_document_revision
            or locked_document["alignment"]["revision"] != expected_alignment_revision
        ):
            raise _err(WorkbenchCode.REVISION_CONFLICT)
        found = None
        for unit in current["units"]:
            for segment in unit["segments"]:
                for candidate in segment.get("candidates") or []:
                    if candidate.get("candidate_id") == candidate_id:
                        found = (unit, segment, candidate)
                        break
                if found:
                    break
            if found:
                break
        if found is None:
            raise _err(WorkbenchCode.DOCUMENT_FUSION_INVALID, "候选不存在或已变化")
        unit, segment, candidate = found
        current_assessment = candidate.get("quality_assessment") or {}
        if str(candidate.get("text") or "") and _sha(candidate["text"]) != text_hash:
            raise _err(WorkbenchCode.REVISION_CONFLICT, "候选正文已变化")
        if str(current_assessment.get("assessment_id") or "") != assessment_id:
            raise _err(WorkbenchCode.REVISION_CONFLICT, "候选质量评估已变化")
        evidence = candidate.get("quality_evidence") or {}
        if not image_hash or image_hash not in {
            str(evidence.get("crop_hash") or ""),
            str(evidence.get("full_image_hash") or ""),
        }:
            raise _err(WorkbenchCode.DOCUMENT_FUSION_STALE, "原图证据已变化")
        if candidate.get("quality_job_id"):
            document_quality_jobs._record_source(subject_id, candidate["source_unit_refs"][0])
            _verify_image(subject_id, candidate["quality_job_id"], candidate)
        allowed_regions = {
            str(r["region_id"]) for r in candidate.get("regions") or [] if r.get("region_id")
        }
        if candidate.get("region_id"):
            allowed_regions.add(str(candidate["region_id"]))
        requested_regions = [str(row) for row in region_ids]
        if not requested_regions or any(row not in allowed_regions for row in requested_regions):
            raise _err(WorkbenchCode.DOCUMENT_FUSION_INVALID, "确认范围不属于该候选")
        if current_assessment.get("stale"):
            raise _err(WorkbenchCode.DOCUMENT_FUSION_STALE, "候选质量评估已过期")
        # User confirmation changes confirmation evidence only. It never erases
        # unresolved coverage/fidelity issues.
        confirmed = quality.assessment(
            {
                **{
                    key: value
                    for key, value in current_assessment.items()
                    if key != "assessment_id"
                },
                "assessed_by": "user",
                "confirmation_state": "user_confirmed",
                "reviewed_scope": sorted(
                    set(str(row) for row in current_assessment.get("reviewed_scope") or [])
                    | set(requested_regions)
                ),
            }
        )
        annotation = _inventory_correction(
            correction, reason, requested_regions, candidate["source_unit_refs"][0]
        )
        candidate["quality_assessment"] = confirmed
        candidate["user_confirmed"] = True
        candidate["quality_confirmation_id"] = "qcf_" + digest[:24]
        current.setdefault("quality_confirmations", {})[candidate["quality_confirmation_id"]] = {
            "candidate_id": candidate_id,
            "assessment_id": confirmed["assessment_id"],
            "image_hash": image_hash,
            "region_ids": requested_regions,
            "prior_assessment_id": assessment_id,
            "correction": annotation,
            "reason": str(reason or "")[:500],
            "actor": "user",
            "created_at": utc_now(),
        }
        current.setdefault("selection_events", []).append(
            {
                "event": "quality_confirmed",
                "candidate_id": candidate_id,
                "assessment_id": confirmed["assessment_id"],
                "request_id": request_id,
                "actor": "user",
                "at": utc_now(),
            }
        )
        current["summary"] = contracts.public_projection(current["units"])
        result = {
            "document_id": document_id,
            "candidate_id": candidate_id,
            "quality_assessment": confirmed,
            "quality_confirmation_id": candidate["quality_confirmation_id"],
        }
        return document_fusion._write(
            subject_id, state, current, request_id=request_id, digest=digest, result=result
        )


__all__ = ["import_pair_candidates", "confirm_pair_quality"]


# ---------------------------------------------------------------------------
# Single-material thin adaptation
# ---------------------------------------------------------------------------


def _material_state_path(subject_id: str) -> Any:
    root = store.subject_dir(subject_id) / "learning_work"
    return json_store.confined(root, root / "material_quality_candidates.json")


def _read_material_state(subject_id: str) -> dict:
    publication_transactions.assert_readable(subject_id)
    path = _material_state_path(subject_id)
    text = json_store._read_text(path)
    if text is None:
        return {"schema_version": 1, "revision": "mqrev_empty", "materials": {}}
    row = json_store._strict_loads(text, source=path)
    if not isinstance(row, dict) or not isinstance(row.get("materials"), dict):
        raise _err(WorkbenchCode.STORAGE_ERROR, "material quality state is invalid")
    return row


def _write_material_state(subject_id: str, state: dict) -> None:
    state["revision"] = (
        "mqrev_" + contracts.digest("material-quality-state", state).replace("sha", "")[:20]
    )
    json_store.atomic_write_object(_material_state_path(subject_id), state)


def _view(material_id, row):
    return {
        "schema_version": 1,
        "material_id": material_id,
        "revision": row.get("revision", ""),
        "candidates": deepcopy(row.get("candidates", [])),
        "confirmations": deepcopy(row.get("confirmations", {})),
        "pending": row.get("pending", []),
        "selected_candidate_id": (row.get("selection") or {}).get("candidate_id"),
    }


def material_quality_view(subject_id: str, material_id: str) -> dict:
    row = _read_material_state(subject_id)["materials"].get(material_id, {})
    return _view(material_id, row)


def _material_command(action):
    """Serialize receipt lookup, text CAS and sidecar update under the text writer's lock."""

    @wraps(action)
    def execute(
        subject_id,
        material_id,
        *,
        request_id,
        expected_material_revision,
        expected_text_revision,
        **args,
    ):
        request_id = require_uuid4(request_id)
        digest = contracts.digest(
            action.__name__, [material_id, expected_material_revision, expected_text_revision, args]
        )
        with material_text._transaction(subject_id):
            state = _read_material_state(subject_id)
            receipts = state.setdefault("requests", {})
            prior = receipts.get(request_id)
            if prior:
                if prior["digest"] != digest:
                    raise _err(WorkbenchCode.IDEMPOTENCY_CONFLICT)
                return deepcopy(prior["result"])
            record = material_catalog.find_material(subject_id, material_id)[0]
            effective = material_text.resolve_material_text(subject_id, material_id, record=record)
            if (
                record["revision"] != expected_material_revision
                or effective["text_revision"] != expected_text_revision
            ):
                raise _err(WorkbenchCode.REVISION_CONFLICT)
            row = state["materials"].setdefault(
                material_id, {"candidates": [], "confirmations": {}}
            )
            boundary = (
                publication_transactions.transaction(subject_id, material_quality=True)
                if action.__name__ == "select_material_candidate"
                else nullcontext()
            )
            with boundary:
                result = action(subject_id, material_id, request_id, record, effective, row, **args)
                row["revision"] = "mqr_" + digest[:24]
                result.update(
                    material_id=material_id,
                    material_quality_revision=row["revision"],
                    quality_review=_view(material_id, row),
                )
                receipts[request_id] = {"digest": digest, "result": result}
                _write_material_state(subject_id, state)
                return result

    return execute


def _verify_image(subject_id, job_id, candidate):
    image_id = candidate.get("image_ref") or (candidate.get("quality_evidence") or {}).get(
        "image_ref"
    )
    pixels = document_quality_jobs.image_bytes(subject_id, job_id, image_id)
    if hashlib.sha256(pixels).hexdigest() != candidate.get("image_crop_hash"):
        raise _err(WorkbenchCode.DOCUMENT_FUSION_STALE, "原图证据已变化")


@_material_command
def import_material_candidates(
    subject_id,
    material_id,
    request_id,
    record,
    effective,
    row,
    *,
    expected_job_revision,
    quality_job_id,
    candidate_ids,
):
    internal, public, meta = _job(subject_id, quality_job_id)
    if internal["revision"] != expected_job_revision:
        raise _err(WorkbenchCode.REVISION_CONFLICT)
    if meta.get("owner") != "material" or meta.get("owner_id") != material_id:
        raise _err(WorkbenchCode.INVALID_INPUT, "质量任务不属于该材料")
    if (
        not isinstance(candidate_ids, (list, tuple))
        or not candidate_ids
        or any(not isinstance(cid, str) or not cid for cid in candidate_ids)
        or len(set(candidate_ids)) != len(candidate_ids)
    ):
        raise _err(WorkbenchCode.INVALID_INPUT, "候选列表无效")
    document_quality_jobs._assert_current(subject_id, meta)
    existing = {c["candidate_id"] for c in row["candidates"]}
    for cid in candidate_ids:
        candidate = _candidate_snapshot(public, cid)
        if candidate["source_ref"].get("material_id") != material_id or candidate[
            "raw_text_sha256"
        ] != _sha(candidate["text"]):
            raise _err(WorkbenchCode.DOCUMENT_QUALITY_PLAN_INVALID, "候选来源或内容已变化")
        _verify_image(subject_id, quality_job_id, candidate)
        if cid not in existing:
            row["candidates"].append(
                {
                    **candidate,
                    "quality_job_id": quality_job_id,
                    "job_revision": expected_job_revision,
                    "material_revision": record["revision"],
                    "base_text_revision": effective["text_revision"],
                    "parse_revision": meta["plan_request"]["expected_parse_revision"],
                }
            )
    return {"imported_candidate_ids": list(candidate_ids)}


def _bound_candidate(subject_id, material_id, record, effective, row, cid):
    candidate = next((c for c in row["candidates"] if c["candidate_id"] == cid), None)
    if candidate is None:
        raise _err(WorkbenchCode.DOCUMENT_FUSION_INVALID, "材料质量候选不存在")
    current = effective["text_revision"]
    bases = {current}
    if row.get("last_text_revision") == current:
        bases.update(row.get("text_lineage", []))
    bound = candidate.get("base_text_revision")
    if (
        candidate.get("material_revision") != record["revision"]
        or bound not in bases
        or candidate["raw_text_sha256"] != _sha(candidate["text"])
    ):
        raise _err(WorkbenchCode.REVISION_CONFLICT, "候选形成后正文已变化，请重新核对")
    from deeptutor.subjects.document_quality_routing import review_parse_snapshot

    review_parse_snapshot(subject_id, record, candidate["parse_revision"])
    document_quality_jobs._record_source(subject_id, candidate["source_ref"])
    _verify_image(subject_id, candidate["quality_job_id"], candidate)
    return candidate


def _adopt_blocks(blocks, chosen, text):
    """Whole-page choices replace that page in place; crops preserve surrounding text."""
    ref = chosen["source_ref"]
    page = ref["physical_number"]
    field = "slide" if ref["unit_kind"] == "slide" else "page"
    block_id = (
        "quality_"
        + contracts.digest(
            "region", [ref["material_id"], field, page, chosen.get("region_id"), ref.get("bbox")]
        )[:24]
    )
    result = material_text._edited_block({"id": block_id, "text": text})
    result[field] = page
    result["mapping"] = "quality_region"
    replace = [
        i
        for i, block in enumerate(blocks)
        if block["id"] == block_id
        or (chosen.get("scope") == "full_page" and block.get(field) == page)
    ]
    if replace:
        first = replace[0]
    else:
        first = next(
            (i for i, block in enumerate(blocks) if (block.get(field) or 0) > page), len(blocks)
        )
    omitted = set(replace)
    return (
        list(blocks[:first])
        + [result]
        + [block for i, block in enumerate(blocks[first:], first) if i not in omitted]
    )


@_material_command
def select_material_candidate(
    subject_id,
    material_id,
    request_id,
    record,
    effective,
    row,
    *,
    candidate_id=None,
    text=None,
    action="select",
    replace_manual=False,
):
    previous = row.get("selection") or {}
    current = effective["text_revision"]
    if action == "revoke":
        if (
            not previous
            or previous.get("text_revision") != current
            or (candidate_id and previous.get("candidate_id") != candidate_id)
        ):
            raise _err(WorkbenchCode.REVISION_CONFLICT, "该采用记录不再是当前正文，无法撤销")
        if "previous_pointer" not in previous:
            raise _err(WorkbenchCode.REVISION_CONFLICT, "缺少采用前的正文版本")
        chosen = None
    elif action in {"select", "edit"}:
        if (
            effective["user_edited"]
            and row.get("last_text_revision") != current
            and replace_manual is not True
        ):
            raise _err(
                WorkbenchCode.REVISION_CONFLICT, "当前正文含有人工修改。请先核对并确认采用新片段。"
            )
        if action == "edit" and (not isinstance(text, str) or not text.strip()):
            raise _err(WorkbenchCode.INVALID_INPUT, "人工正文不能为空")
        chosen = _bound_candidate(subject_id, material_id, record, effective, row, candidate_id)
        blocks = _adopt_blocks(
            effective["blocks"], chosen, text if action == "edit" else chosen["text"]
        )
    else:
        raise _err(WorkbenchCode.INVALID_INPUT)
    params = dict(
        request_id=request_id,
        expected_text_revision=current,
        expected_material_revision=record["revision"],
        base_signature=effective["effective_text_signature"],
    )
    pointers = material_text.read_state(subject_id)["materials"]
    original_pointer = deepcopy(pointers.get(material_id))
    if action != "revoke":
        saved = material_text.save_material_text(
            subject_id, material_id, **params, blocks=blocks, _quality_blocks=True
        )
    else:
        material_text._assert_no_active_jobs(
            subject_id, material_ids=[material_id], kb_names=[record["kb_name"]]
        )
        if previous["previous_pointer"] is None:
            pointers.pop(material_id, None)
        else:
            pointers[material_id] = previous["previous_pointer"]
        material_text._write_state(subject_id, pointers)
        saved = material_text.current_text_identity(subject_id, material_id, record=record)
        if saved["effective_text_signature"] != previous["previous_signature"]:
            raise _err(WorkbenchCode.REVISION_CONFLICT, "采用前的正文版本已变化")
        material_text._invalidate_indexes(subject_id, [record])
    if row.get("last_text_revision") != current:
        row["text_lineage"] = []
    if current not in row.setdefault("text_lineage", []):
        row["text_lineage"].append(current)
    row["last_text_revision"] = saved["text_revision"]
    events = row.setdefault("events", {})
    if chosen:
        event = {
            "candidate_id": candidate_id,
            "text_revision": saved["text_revision"],
            "action": action,
            "previous_pointer": original_pointer,
            "previous_signature": effective["effective_text_signature"],
            "previous_event": previous.get("request_id")
            if previous.get("text_revision") == current
            else None,
            "prior_adoptions": [c["candidate_id"] for c in row["candidates"] if c.get("adopted")],
            "request_id": request_id,
        }
        row["selection"] = events[request_id] = event
        for c in row["candidates"]:
            if c.get("source_ref") == chosen.get("source_ref") or (
                chosen.get("scope") == "full_page"
                and c.get("source_ref", {}).get("physical_number")
                == chosen["source_ref"]["physical_number"]
            ):
                c["adopted"] = c["candidate_id"] == candidate_id and action == "select"
    else:
        row["selection"] = events.get(previous.get("previous_event"))
        for c in row["candidates"]:
            c["adopted"] = c["candidate_id"] in previous.get("prior_adoptions", [])
    return {"action": action, "text_revision": saved["text_revision"]}


@_material_command
def confirm_material_quality(
    subject_id,
    material_id,
    request_id,
    record,
    effective,
    row,
    *,
    candidate_id,
    text_hash,
    assessment_id,
    image_hash,
    region_ids,
    reason="",
    correction=None,
):
    candidate = _bound_candidate(subject_id, material_id, record, effective, row, candidate_id)
    assessment = candidate["quality_assessment"]
    if (
        candidate["raw_text_sha256"] != text_hash
        or assessment["assessment_id"] != assessment_id
        or assessment.get("stale")
        or not image_hash
        or image_hash not in {candidate.get("image_crop_hash"), candidate.get("image_full_hash")}
    ):
        raise _err(WorkbenchCode.REVISION_CONFLICT, "候选、评估或原图已变化")
    allowed = {candidate.get("region_id")} | {
        r.get("region_id") for r in candidate.get("regions", [])
    }
    if not region_ids or any(not rid or rid not in allowed for rid in region_ids):
        raise _err(WorkbenchCode.DOCUMENT_FUSION_INVALID, "确认范围不属于该候选")
    confirmed = quality.assessment(
        {
            **{k: v for k, v in assessment.items() if k != "assessment_id"},
            "assessed_by": "user",
            "confirmation_state": "user_confirmed",
            "reviewed_scope": sorted(set(assessment.get("reviewed_scope") or []) | set(region_ids)),
        }
    )
    annotation = _inventory_correction(correction, reason, region_ids, candidate["source_ref"])
    candidate.update(quality_assessment=confirmed, user_confirmed=True)
    row["confirmations"][candidate_id] = {
        "candidate_id": candidate_id,
        "assessment_id": confirmed["assessment_id"],
        "text_revision": effective["text_revision"],
        "image_hash": image_hash,
        "region_ids": list(region_ids),
        "reason": str(reason)[:500],
        "actor": "user",
        "at": utc_now(),
        "prior_assessment_id": assessment_id,
        "correction": annotation,
    }
    return {"candidate_id": candidate_id, "quality_assessment": confirmed}
