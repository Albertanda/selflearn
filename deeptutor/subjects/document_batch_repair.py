"""Explicit subject-wide page-repair summary and durable batch parent."""

from __future__ import annotations

import asyncio
from collections import defaultdict
import hashlib
import json
import logging
from pathlib import Path
from typing import Any

from deeptutor.subjects import (
    document_repair_marks,
    json_store,
    material_catalog,
    material_pages,
    material_reader,
    material_text,
    repair_plan,
    source_ocr,
    source_preparation,
    workbench_jobs,
)
from deeptutor.subjects.learning import budget_ledger, study_batches
from deeptutor.subjects.workbench_contracts import coverage_view, require_uuid4, utc_now
from deeptutor.subjects.workbench_errors import WorkbenchCode, WorkbenchError

logger = logging.getLogger(__name__)

_KIND = "document_batch_repair"
_REVIEW_ONLY = {"artifact_needs_review", "pdf_page_ocr_reprocessed", "legacy_coverage_unknown"}
_REPAIR_REASONS = {
    "replacement_character",
    "replacement_characters",
    "isolated_surrogate",
    "control_character",
    "private_use_character",
    "private_use_characters",
    "symbol_font_suspected",
    "missing_page",
    "unprocessed_visual",
    "no_text",
    "empty_content",
    "unreadable",
    "page_ocr_failed",
    "page_render_failed",
}


def _version(payload) -> str:
    return hashlib.sha256(
        json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()


def _file_capability(record) -> tuple[str, list[str]]:
    suffix = Path(str(record.get("filename") or "")).suffix.lower()
    if suffix not in {".pdf", *source_preparation.IMAGE_EXTENSIONS}:
        return "unsupported", [
            "no_original_page_renderer" if suffix in {".ppt", ".pptx"} else "unsupported_format"
        ]
    return "available", []


def _identity(record, projection, effective):
    return {
        "material_revision": record["revision"],
        "source_sha256": record["sha256"],
        "parse_revision": projection.get("parse_revision"),
        "parse_identity": material_pages._parse_identity(projection),
        "effective_text_signature": effective["effective_text_signature"],
        "review_revision": None,
    }


def summary(subject_id: str) -> dict[str, Any]:
    from deeptutor.subjects import document_auto_repair

    files, targets = [], []
    counts = defaultdict(int)
    ocr_identity = source_ocr.current_ocr_identity()
    model_ref = document_auto_repair._model_ref()
    records = material_catalog.effective_materials(subject_id, include_deleted=False)[0]
    for record in records:
        mid = str(record["material_id"])
        capability, blockers = _file_capability(record)
        projection = material_reader.source_blocks(subject_id, mid)
        effective = material_text.resolve_material_text(subject_id, mid, record=record)
        units = material_pages._units(
            subject_id, record, projection=projection, effective=effective
        )
        active_marks, stale_marks = document_repair_marks.active_marks(
            subject_id, record, projection
        )
        identity = _identity(record, projection, effective)
        identity["review_revision"] = material_pages.material_reviews(
            subject_id, mid, record=record, projection=projection
        ).get("revision")
        pptx = Path(record["filename"]).suffix.lower() == ".pptx"
        objects = defaultdict(list)
        if pptx:
            for target in document_auto_repair.pptx_targets(subject_id, record, projection, projection.get("parse_revision")):
                objects[target["page"]].append(target)
            if objects:
                capability, blockers = "available", []
        quality_rows = material_pages._quality_map(projection)
        categories = defaultdict(int)
        row = {
            "material_id": mid,
            "filename": record.get("filename"),
            **identity,
            "capability": capability,
            "blockers": blockers,
            "units": [],
            "unit_count": len(units),
            "target_count": 0,
            "marked_count": len(active_marks),
            "stale_marked_count": len(stale_marks),
        }
        for unit in units:
            page, slide = unit.get("page"), unit.get("slide")
            key = material_pages._key(page, slide)
            quality = quality_rows.get(("page", page) if page else ("slide", slide), {})
            reasons = list(quality.get("reasons") or [])
            if quality.get("reason"):
                reasons.append(quality["reason"])
            status = str(unit.get("status") or "")
            review = str(unit.get("review_state") or "unreviewed")
            facts = unit.get("source_facts") or {}
            if pptx and objects.get(slide) and review not in {"confirmed", "excluded"}:
                category = "repairable"
                reasons.append("formula_object_unresolved")
            elif pptx and not objects.get(slide) and key in active_marks:
                category = "unsupported"
                reasons.append("no_original_page_renderer")
            elif capability != "available":
                category = "unsupported"
                reasons.extend(blockers)
            elif facts.get("source_known") is not True:
                category = "unknown"
                reasons.append("source_facts_unknown")
            elif key in active_marks:
                category = "repairable"
                reasons.insert(0, "user_marked_missed")
            elif review in {"confirmed", "excluded"}:
                category = review
            elif status == "empty":
                category = "empty"
            elif reasons and all(reason in _REVIEW_ONLY for reason in reasons):
                category = "awaiting_review"
            elif status in {"missing", "unprocessed", "failed", "unreadable"} or any(
                reason in _REPAIR_REASONS for reason in reasons
            ):
                category = "repairable"
                reasons.append(status)
            else:
                category = "awaiting_review" if status == "needs_review" else "healthy"
            if category == "repairable" and (
                (not model_ref if pptx else not ocr_identity or (projection.get("parse_revision") and not model_ref))
            ):
                category = "blocked_configuration"
                reasons.append("vision_model_unavailable")
            categories[category] += 1
            counts[category] += 1
            descriptor = {
                "target_id": f"{mid}|{key}",
                "material_id": mid,
                **identity,
                "locator": {"page": page, "slide": slide},
                "page": page,
                "slide": slide,
                "filename": record.get("filename"),
                "reasons": list(dict.fromkeys(reasons)),
                "category": category,
                "review_state": review,
                "marked": key in active_marks,
            }
            row["units"].append(descriptor)
            if category == "repairable":
                if pptx:
                    for obj in objects.get(slide, []):
                        targets.append({**descriptor, "occurrence_id": obj["occurrence_id"],
                                        "visual_target_id": obj["target_id"], "target_id": mid + "|" + obj["target_id"]})
                        row["target_count"] += 1
                else:
                    targets.append(descriptor)
                    row["target_count"] += 1
        row["counts"] = dict(categories)
        files.append(row)
    budget = repair_plan.default_budget(
        len(targets), model_output_limit=source_ocr.PDF_PAGE_MAX_TOKENS
    )
    budget["deadline_at"] = None
    return {
        "version": _version({"files": files, "ocr_identity": ocr_identity, "model_ref": model_ref}),
        "subject_id": subject_id,
        "files": files,
        "targets": targets,
        "counts": dict(counts),
        "target_count": len(targets),
        "budget_estimate": budget,
        "total_pages": sum(row["unit_count"] for row in files),
        "read_only": True,
    }


def _job_root(subject_id: str, job_id: str) -> Path:
    root = workbench_jobs.jobs_root(subject_id) / job_id / "batch-repair"
    return json_store.confined(workbench_jobs.jobs_root(subject_id), root)


class _Deferred:
    def add_task(self, *args, **kwargs):
        pass


def _schedule(subject_id, job_id, background_tasks):
    if background_tasks is not None:
        background_tasks.add_task(run_batch, subject_id, job_id)
    else:
        try:
            asyncio.get_running_loop().create_task(run_batch(subject_id, job_id))
        except RuntimeError:
            pass


def _initialize(subject_id, job_id):
    job = workbench_jobs.read_job(subject_id, job_id)
    meta = job["metadata"]
    if not meta.get("plan"):
        descriptor = study_batches.write_rows(_job_root(subject_id, job_id), meta["targets"])
        workbench_jobs.update_job(
            subject_id,
            job_id,
            mutate=lambda row: {**row, "metadata": {**row["metadata"], "plan": descriptor}},
        )
    ledger_id = meta.get("budget_ledger_id") or job_id
    ledger = budget_ledger.open_for_job(subject_id, ledger_id, budget=meta["authorized_budget"])
    if meta.get("retry_of"):
        ledger.reauthorize(meta["authorized_budget"], request_id=job_id)
    workbench_jobs.update_job(
        subject_id,
        job_id,
        mutate=lambda row: {
            **row,
            "metadata": {
                **row["metadata"],
                "budget_ledger_id": ledger_id,
                "budget_summary": ledger.summary(),
            },
        },
    )


def create_batch(
    subject_id,
    *,
    request_id,
    expected_summary_version,
    budget,
    material_ids=None,
    background_tasks=None,
):
    from deeptutor.subjects import document_auto_repair, store

    request_id = require_uuid4(request_id)
    if material_ids is not None and (
        not isinstance(material_ids, list)
        or not material_ids
        or any(not isinstance(value, str) for value in material_ids)
    ):
        raise WorkbenchError(
            WorkbenchCode.INVALID_INPUT, detail="请选择至少一份材料，或不指定材料以处理全部问题页"
        )
    digest = material_text._digest(
        "batch_repair",
        {
            "summary": expected_summary_version,
            "material_ids": sorted(material_ids or []),
            "budget": budget,
        },
    )
    with json_store.json_transaction(store.subject_dir(subject_id)):
        prior = workbench_jobs.lookup_result(subject_id, request_id, digest)
        if prior is not None:
            _initialize(subject_id, prior["job_id"])
            if prior["status"] == "queued":
                _schedule(subject_id, prior["job_id"], background_tasks)
            return {
                "job": workbench_jobs.job_view(
                    workbench_jobs.read_job(subject_id, prior["job_id"])
                ),
                "duplicate": True,
            }
        current = summary(subject_id)
        if current["version"] != expected_summary_version:
            raise WorkbenchError(
                WorkbenchCode.REVISION_CONFLICT, detail="问题页汇总已变化，请刷新后重新开始"
            )
        selected = set(material_ids or [])
        if selected.difference(row["material_id"] for row in current["files"]):
            raise WorkbenchError(WorkbenchCode.INVALID_INPUT, detail="所选材料不属于当前科目")
        targets = [
            row for row in current["targets"] if not selected or row["material_id"] in selected
        ]
        if not targets:
            raise WorkbenchError(WorkbenchCode.DOC_NO_PROBLEM_PAGES)
        normalized = repair_plan.default_budget(
            len(targets), model_output_limit=source_ocr.PDF_PAGE_MAX_TOKENS, explicit=budget
        )
        sources = [
            {
                "material_id": mid,
                "material_revision": next(
                    row["material_revision"] for row in targets if row["material_id"] == mid
                ),
                "sha256": next(
                    row["source_sha256"] for row in targets if row["material_id"] == mid
                ),
            }
            for mid in sorted({row["material_id"] for row in targets})
        ]
        created = workbench_jobs.create_job(
            subject_id,
            kind=_KIND,
            kb_name="",
            source_revision="none",
            source_set=sources,
            task_id="",
            materials_dir="",
            expected_source_fingerprint=current["version"],
            request_id=request_id,
            request_digest=digest,
            phase="queued",
            progress_total=len(targets),
            progress_unit="files",
            coverage=coverage_view(total=len(targets), state="not_started"),
            metadata={
                "batch_version": 2,
                "summary_version": current["version"],
                "targets": targets,
                "target_count": len(targets),
                "authorized_budget": normalized,
                "budget_explicit": budget is not None,
                "budget_ledger_id": "",
                "children": {},
                "results": [],
                "ocr_identity": source_ocr.current_ocr_identity(),
                "model_ref": document_auto_repair._model_ref(),
            },
            exclusive_key=f"document_batch_repair:{subject_id}",
        )
        job_id = created["job"]["job_id"]
        _initialize(subject_id, job_id)
    _schedule(subject_id, job_id, background_tasks)
    return {
        "job": workbench_jobs.job_view(workbench_jobs.read_job(subject_id, job_id)),
        "duplicate": False,
    }


def _target_result(row, status, reason="", **extra):
    return {
        **{
            key: row.get(key)
            for key in (
                "target_id",
                "material_id",
                "filename",
                "page",
                "slide",
                "locator",
                "reasons",
            )
        },
        "status": status,
        "reason": reason,
        **extra,
    }


def _rows(subject_id, job):
    meta = job["metadata"]
    return list(study_batches.read_rows(_job_root(subject_id, job["job_id"]), meta["plan"]))


def _collect(subject_id, job):
    from deeptutor.subjects import document_visual, page_reprocess_state

    meta = job["metadata"]
    rows = _rows(subject_id, job)
    results = {row["target_id"]: dict(row) for row in meta.get("prior_results") or []}
    results.update({row["target_id"]: dict(row) for row in meta.get("results") or []})
    children = dict(meta.get("children") or {})
    for child in workbench_jobs.list_job_records(subject_id):
        child_meta = child.get("metadata") or {}
        if child_meta.get("auto_repair_parent_job_id") == job["job_id"]:
            children[child_meta.get("material_id")] = child["job_id"]
    ledger = budget_ledger.BudgetLedger(subject_id, meta.get("budget_ledger_id") or job["job_id"])
    attempts = {row["attempt_id"]: row for row in ledger.read()["attempts"]}
    for mid, child_id in children.items():
        child = workbench_jobs.read_job(subject_id, child_id)
        cm = child["metadata"]
        outputs = (
            document_visual._read_visual_results(subject_id, child_id, cm)
            if child["kind"] == "document_visual"
            else page_reprocess_state.results(subject_id, child_id, cm)
        )
        by_page = {row.get("page"): row for row in outputs}
        by_id = {r.get("target_id"):r for r in outputs}
        visual_attempts = {}
        if child["kind"] == "document_visual":
            child_targets = document_visual._read_visual_targets(subject_id, child_id, cm)
            child_pages = {target["page"] for target in child_targets}
            for index, target in enumerate(child_targets):
                prefix = document_visual._attempt_id(child_id, index) + "-a"
                visual_attempts[target.get("target_id") if cm.get("regional_review") else target.get("page")] = any(
                    key.startswith(prefix)
                    and attempt.get("status") in {"sent", "succeeded", "failed", "unknown"}
                    for key, attempt in attempts.items()
                )
        else:
            child_pages = set(page_reprocess_state.pages(subject_id, child_id, cm))
        for target in rows:
            if (
                target["material_id"] != mid
                or (target.get("slide") or target["page"]) not in child_pages
                or results.get(target["target_id"], {}).get("status") == "succeeded"
            ):
                continue
            region_id = target.get("visual_target_id")
            output = by_id.get(region_id) if region_id else by_page.get(target["page"])
            if output:
                status = {
                    "success": "succeeded",
                    "cancelled": "cancelled",
                    "pending": "unprocessed",
                }.get(output.get("status"), output.get("status"))
                if status not in {
                    "succeeded",
                    "failed",
                    "unprocessed",
                    "unsupported",
                    "unknown",
                    "cancelled",
                }:
                    status = "failed"
                results[target["target_id"]] = _target_result(
                    target,
                    status,
                    str(output.get("reason") or output.get("diagnostic_code") or ""),
                    child_job_id=child_id,
                    candidate_parse_revision=cm.get("candidate_parse_revision"),
                    artifact_sha256=output.get("artifact_sha256"),
                )
            else:
                attempt_id = (
                    "att_"
                    + hashlib.sha256(
                        f"page-ocr:{child_id}:{target['page']}:1".encode()
                    ).hexdigest()[:24]
                )
                sent = attempts.get(attempt_id, {}).get("status") in {
                    "sent",
                    "succeeded",
                    "failed",
                    "unknown",
                }
                sent = sent or visual_attempts.get(region_id or target["page"], False)
                sent = sent or any(
                    row.get("target_id") == (region_id or repair_plan.target_id(target["page"], None, None))
                    and row.get("request_started")
                    for row in cm.get("attempts") or []
                )
                status = "unknown" if sent else "unprocessed"
                reason = "sent_result_unknown" if sent else "not_processed"
                if child["status"] in {"failed", "cancelled"} and not sent:
                    status = "failed" if child["status"] == "failed" else "cancelled"
                    reason = str((child.get("error") or {}).get("code") or child["status"])
                results[target["target_id"]] = _target_result(
                    target, status, reason, child_job_id=child_id
                )
    return [
        results.get(row["target_id"], _target_result(row, "unprocessed", "not_started"))
        for row in rows
    ]


def _current_identity(subject_id, record):
    projection = material_reader.source_blocks(subject_id, record["material_id"])
    effective = material_text.resolve_material_text(
        subject_id, record["material_id"], record=record
    )
    identity = _identity(record, projection, effective)
    identity["review_revision"] = material_pages.material_reviews(
        subject_id, record["material_id"], record=record, projection=projection
    ).get("revision")
    return identity


def _checkpoint(subject_id, job_id, results, **extra):
    workbench_jobs.update_job(
        subject_id,
        job_id,
        mutate=lambda current: {
            **current,
            "metadata": {**current["metadata"], "results": results, **extra},
        },
    )


async def run_batch(subject_id, job_id):
    from deeptutor.subjects import document_auto_repair, document_visual

    try:
        _initialize(subject_id, job_id)
        job = workbench_jobs.claim_job(subject_id, job_id)
    except WorkbenchError:
        return
    if job["status"] == "cancelled":
        return
    try:
        meta = job["metadata"]
        rows = _rows(subject_id, job)
        results = {row["target_id"]: row for row in _collect(subject_id, job)}
        grouped = defaultdict(list)
        for row in rows:
            if results[row["target_id"]]["status"] not in {"succeeded", "unknown"}:
                grouped[row["material_id"]].append(row)
        paused = False
        for mid, targets in grouped.items():
            parent = workbench_jobs.read_job(subject_id, job_id)
            if parent.get("cancel_requested") or parent["status"] == "cancelled" or paused:
                break
            try:
                record = material_catalog.find_material(subject_id, mid)[0]
                identity = _current_identity(subject_id, record)
                expected = targets[0]
                if record.get("deleted") or any(
                    identity.get(key) != expected.get(key) for key in identity
                ):
                    raise WorkbenchError(WorkbenchCode.SOURCE_CHANGED)
                if meta.get("ocr_identity") != source_ocr.current_ocr_identity():
                    raise WorkbenchError(
                        WorkbenchCode.DOC_REVISION_CONFLICT,
                        detail="识别模型配置已变化，请重新检查汇总",
                    )
                child_id = (parent["metadata"].get("children") or {}).get(mid)
                if child_id is None:
                    child_request = document_auto_repair._request_id(job_id, mid, "batch", targets)
                    child_budget = dict(meta["authorized_budget"])
                    if meta.get("model_ref"):
                        cap = document_visual.resolve_model_ref(meta["model_ref"]).get(
                            "output_limit"
                        )
                        if type(cap) is int and cap > 0:
                            child_budget["max_single_output"] = min(
                                child_budget["max_single_output"], cap
                            )
                    common = dict(
                        request_id=child_request,
                        expected_material_revision=record["revision"],
                        budget=child_budget,
                        budget_ledger_id=meta["budget_ledger_id"],
                        auto_repair_parent_job_id=job_id,
                        background_tasks=_Deferred(),
                        force=not expected.get("occurrence_id"),
                    )
                    if identity.get("parse_revision") or expected.get("occurrence_id"):
                        made = document_visual.create_visual_job(
                            subject_id,
                            mid,
                            expected_effective_text_signature=identity["effective_text_signature"],
                            base_parse_revision=identity["parse_revision"] or "material",
                            model_ref=meta["model_ref"],
                            selection={
                                "mode": "selected",
                                "targets": [
                                    {"page": row.get("slide") or row["page"], "asset_id": None, "bbox": None,
                                     **({"occurrence_id": row["occurrence_id"]} if row.get("occurrence_id") else {})}
                                    for row in targets
                                ],
                            },
                            **common,
                        )
                    else:
                        made = source_preparation.create_page_reprocess_job(
                            subject_id,
                            material_id=mid,
                            selection={
                                "mode": "selected",
                                "targets": [
                                    {"page": row["page"], "asset_id": None, "bbox": None}
                                    for row in targets
                                ],
                            },
                            **common,
                        )
                    child_id = made["job"]["job_id"]
                    workbench_jobs.update_job(
                        subject_id,
                        job_id,
                        mutate=lambda current: {
                            **current,
                            "metadata": {
                                **current["metadata"],
                                "children": {
                                    **current["metadata"].get("children", {}),
                                    mid: child_id,
                                },
                            },
                        },
                    )
                child = workbench_jobs.read_job(subject_id, child_id)
                while child["status"] == "running":
                    if document_auto_repair._parent_cancelled(subject_id, job_id) and not child.get(
                        "cancel_requested"
                    ):
                        workbench_jobs.request_cancel(
                            subject_id, child_id, expected_revision=child["revision"]
                        )
                    if not workbench_jobs.owner_is_alive(child):
                        workbench_jobs.recover_interrupted_jobs(subject_id)
                        child = workbench_jobs.read_job(subject_id, child_id)
                        break
                    await asyncio.sleep(0.1)
                    child = workbench_jobs.read_job(subject_id, child_id)
                if child["status"] == "queued":
                    if child["kind"] == "document_visual":
                        await document_visual.run_document_visual_job(subject_id, child_id)
                    else:
                        await source_preparation.run_page_reprocess_job(subject_id, child_id)
                fresh = workbench_jobs.read_job(subject_id, job_id)
                results = {row["target_id"]: row for row in _collect(subject_id, fresh)}
                child = workbench_jobs.read_job(subject_id, child_id)
                cm = child["metadata"]
                stopped = cm.get("stop_reason") or {}
                paused = (
                    bool(stopped and "budget" in str(stopped))
                    or child.get("phase") == "paused_budget"
                )
                paused = (
                    paused
                    or (child.get("error") or {}).get("code") == "workbench_doc_budget_exhausted"
                )
                file_identities = dict(fresh["metadata"].get("file_identities") or {})
                file_identities[mid] = _current_identity(subject_id, record)
                _checkpoint(
                    subject_id, job_id, list(results.values()), file_identities=file_identities
                )
            except Exception as exc:
                logger.warning("Batch child failed", exc_info=True)
                for target in targets:
                    results[target["target_id"]] = _target_result(
                        target,
                        "failed",
                        exc.code.value if isinstance(exc, WorkbenchError) else "file_failed",
                    )
                _checkpoint(subject_id, job_id, list(results.values()))
        current = workbench_jobs.read_job(subject_id, job_id)
        cancelled = bool(current.get("cancel_requested")) or current["status"] == "cancelled"
        final = [results[row["target_id"]] for row in rows]
        if cancelled:
            for result in final:
                if result["status"] == "unprocessed":
                    result.update(status="cancelled", reason="cancelled")
        counts = dict(defaultdict(int))
        for result in final:
            counts[result["status"]] = counts.get(result["status"], 0) + 1
        partial = counts.get("succeeded", 0) != len(rows)
        status = "cancelled" if cancelled else "interrupted" if paused else "completed"
        ledger = budget_ledger.BudgetLedger(subject_id, meta["budget_ledger_id"])
        if not partial:
            ledger.complete()
        workbench_jobs.update_job(
            subject_id,
            job_id,
            mutate=lambda current: {
                **current,
                "status": status,
                "phase": "cancelled"
                if cancelled
                else "paused_budget"
                if paused
                else "completed_partial"
                if partial
                else "completed",
                "metadata": {
                    **current["metadata"],
                    "results": final,
                    "counts": counts,
                    "budget_summary": ledger.summary(),
                },
                "coverage": coverage_view(
                    total=len(rows),
                    successful=counts.get("succeeded", 0),
                    failed=counts.get("failed", 0) + counts.get("unknown", 0),
                    unsupported=counts.get("unsupported", 0),
                    unprocessed=counts.get("unprocessed", 0) + counts.get("cancelled", 0),
                    state="partial" if partial else "complete",
                ),
                "progress": {
                    **current["progress"],
                    "processed": len(rows) - counts.get("unprocessed", 0),
                },
                "retryable": bool(counts.get("failed") or counts.get("unprocessed") or cancelled),
                "finished_at": utc_now(),
            },
        )
    except asyncio.CancelledError:
        # The child unwinds first and preserves its completed pages. Expose a
        # resumable parent even if the process stays alive after task shutdown.
        workbench_jobs.complete_job(
            subject_id,
            job_id,
            status="interrupted",
            phase="interrupted",
            error_code="workbench_dependency_unavailable",
            error_message="服务关闭，批量识别已中断；已完成结果保留，可核查后继续。",
        )
        raise
    except Exception:
        logger.warning("Batch repair failed", exc_info=True)
        workbench_jobs.complete_job(
            subject_id,
            job_id,
            status="failed",
            phase="batch_failed",
            error_code="workbench_batch_failed",
            error_message="批量识别中断，请查看已完成结果后继续。",
        )


def resume_batch(subject_id, job_id, *, request_id, budget=None, background_tasks=None):
    request_id = require_uuid4(request_id)
    digest = material_text._digest("batch_resume", {"job": job_id, "budget": budget})
    prior = workbench_jobs.lookup_result(subject_id, request_id, digest)
    if prior is not None:
        _initialize(subject_id, prior["job_id"])
        if prior["status"] == "queued":
            _schedule(subject_id, prior["job_id"], background_tasks)
        return {"job": workbench_jobs.job_view(prior), "duplicate": True}
    old = workbench_jobs.read_job(subject_id, job_id)
    if old["kind"] != _KIND or old["status"] not in {
        "interrupted",
        "failed",
        "cancelled",
        "completed",
    }:
        raise WorkbenchError(WorkbenchCode.INVALID_INPUT, detail="任务当前不可继续")
    for child in workbench_jobs.list_job_records(subject_id):
        if (child.get("metadata") or {}).get("auto_repair_parent_job_id") != job_id:
            continue
        if child["status"] == "running" and workbench_jobs.owner_is_alive(child):
            raise WorkbenchError(WorkbenchCode.JOB_BUSY, detail="上一轮识别仍在结束，请稍后继续")
        if child["status"] == "queued":
            workbench_jobs.request_cancel(
                subject_id, child["job_id"], expected_revision=child["revision"]
            )
    _initialize(subject_id, job_id)
    old = workbench_jobs.read_job(subject_id, job_id)
    budget_ledger.BudgetLedger(subject_id, old["metadata"]["budget_ledger_id"]).reconcile()
    results = _collect(subject_id, old)
    if not any(row["status"] in {"failed", "unprocessed", "cancelled"} for row in results):
        raise WorkbenchError(
            WorkbenchCode.INVALID_INPUT, detail="没有可自动重试的页；已发送但结果未知的页需先核查"
        )
    meta = old["metadata"]
    rows = _rows(subject_id, old)
    identities = dict(meta.get("file_identities") or {})
    for child_id in meta.get("children", {}).values():
        child_meta = workbench_jobs.read_job(subject_id, child_id)["metadata"]
        if child_meta.get("batch_post_identity"):
            identities[child_meta["material_id"]] = child_meta["batch_post_identity"]
    for row in rows:
        if row["material_id"] in identities:
            row.update(identities[row["material_id"]])
    normalized = repair_plan.default_budget(
        len(rows),
        model_output_limit=source_ocr.PDF_PAGE_MAX_TOKENS,
        explicit=budget if budget is not None else meta["authorized_budget"],
    )
    made = workbench_jobs.create_job(
        subject_id,
        kind=_KIND,
        kb_name="",
        source_revision="none",
        source_set=old["source_set"],
        task_id="",
        materials_dir="",
        expected_source_fingerprint=meta["summary_version"],
        request_id=request_id,
        request_digest=digest,
        phase="queued",
        progress_total=len(rows),
        progress_unit="files",
        coverage=coverage_view(total=len(rows), state="not_started"),
        retry_of=job_id,
        exclusive_key=f"document_batch_repair:{subject_id}",
        metadata={
            **meta,
            "retry_of": job_id,
            "targets": rows,
            "plan": None,
            "children": {},
            "results": [],
            "prior_results": results,
            "authorized_budget": normalized,
        },
    )
    new_id = made["job"]["job_id"]
    _initialize(subject_id, new_id)
    _schedule(subject_id, new_id, background_tasks)
    return {
        "job": workbench_jobs.job_view(workbench_jobs.read_job(subject_id, new_id)),
        "duplicate": False,
    }


def batch_view(subject_id, job_id):
    job = workbench_jobs.read_job(subject_id, job_id)
    if job["kind"] != _KIND:
        raise WorkbenchError(WorkbenchCode.INVALID_INPUT)
    results = (job.get("metadata") or {}).get("results") or []
    budget = (job.get("metadata") or {}).get("budget_summary") or {}
    if job["metadata"].get("plan") and job["metadata"].get("budget_ledger_id"):
        results = _collect(subject_id, job)
        for result in results:
            child_id = result.get("child_job_id")
            if result["status"] == "unknown" and child_id:
                child = workbench_jobs.read_job(subject_id, child_id)
                if child["status"] == "running" and workbench_jobs.owner_is_alive(child):
                    result.update(status="running", reason="")
        budget = budget_ledger.BudgetLedger(
            subject_id, job["metadata"]["budget_ledger_id"]
        ).summary()
    return {"job": workbench_jobs.job_view(job), "results": results, "budget": budget}
