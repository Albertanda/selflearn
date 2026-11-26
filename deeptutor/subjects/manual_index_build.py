"""Durable explicit authorization of selected retrieval and learning work."""

from __future__ import annotations

import asyncio
from collections import defaultdict
import hashlib
import logging
import uuid

from deeptutor.subjects import index_publications as publications
from deeptutor.subjects import (
    json_store,
    material_catalog,
    material_mutations,
    material_text,
    store,
    workbench_indexing,
    workbench_jobs,
)
from deeptutor.subjects.learning import budget_ledger, budget_settings
from deeptutor.subjects.workbench_contracts import coverage_view, require_revision, require_uuid4
from deeptutor.subjects.workbench_errors import WorkbenchCode, WorkbenchError

KIND = "manual_index_build"
TYPES = ("retrieval", "study")
logger = logging.getLogger(__name__)
_manifest_row = publications.manifest_row


def _executable(meta):
    return meta.get("intent_version") == 1 and all(
        key in meta for key in ("budgets", "models", "manifest", "index_types")
    )


class _Deferred:
    def add_task(self, *args, **kwargs):
        pass


def _request(build_id, key):
    value = bytearray(hashlib.sha256(f"{build_id}:{key}".encode()).digest()[:16])
    value[6] = (value[6] & 15) | 64
    value[8] = (value[8] & 63) | 128
    return str(uuid.UUID(bytes=bytes(value)))


def _schedule(sid, bid, tasks):
    if tasks is not None:
        tasks.add_task(run_build, sid, bid)
    else:
        try:
            asyncio.get_running_loop().create_task(run_build(sid, bid))
        except RuntimeError:
            pass


def _models():
    from deeptutor.subjects.lecture_cleaning import model_identity

    return {
        "retrieval": workbench_indexing._embedding_hash(),
        "study": model_identity().get("fingerprint"),
    }


def _budget(sid, kind, value):
    if value is None:
        return (
            budget_settings.resolve_retrieval_budget
            if kind == "retrieval"
            else budget_settings.resolve_learning_budget
        )(sid)
    try:
        return budget_ledger.normalize_budget(value)
    except budget_ledger.BudgetError as exc:
        raise WorkbenchError(WorkbenchCode.INVALID_INPUT, detail=exc.message) from exc


def create_build(
    subject_id,
    *,
    request_id,
    expected_catalog_revision,
    material_ids,
    index_types,
    retrieval_budget=None,
    study_budget=None,
    allow_partial_material_ids=None,
    background_tasks=None,
):
    request_id = require_uuid4(request_id)
    expected_catalog_revision = require_revision(expected_catalog_revision, what="catalog_revision")
    if (
        not isinstance(material_ids, (list, tuple))
        or not material_ids
        or any(not isinstance(mid, str) or not mid for mid in material_ids)
    ):
        raise WorkbenchError(WorkbenchCode.INVALID_INPUT, detail="请选择至少一份资料")
    if (
        not isinstance(index_types, (list, tuple))
        or not index_types
        or any(k not in TYPES for k in index_types)
    ):
        raise WorkbenchError(WorkbenchCode.INVALID_INPUT, detail="请选择检索索引、学习索引或两者")
    ids = sorted(set(material_ids))
    types = sorted(set(index_types))
    if allow_partial_material_ids is None:
        allow_partial_material_ids = []
    if (not isinstance(allow_partial_material_ids, (list, tuple))
            or any(not isinstance(mid, str) or mid not in ids for mid in allow_partial_material_ids)):
        raise WorkbenchError(WorkbenchCode.INVALID_INPUT, detail="部分资料确认必须属于本次勾选的资料。")
    partial_ids = sorted(set(allow_partial_material_ids))
    digest = material_text._digest(
        "manual_index_build",
        {
            "catalog": expected_catalog_revision,
            "ids": ids,
            "types": types,
            "retrieval_budget": retrieval_budget,
            "study_budget": study_budget,
            **({"allow_partial_material_ids": partial_ids} if partial_ids else {}),
        },
    )
    with json_store.json_transaction(store.subject_dir(subject_id)):
        prior = workbench_jobs.lookup_result(subject_id, request_id, digest)
        if prior:
            if prior["status"] == "queued":
                _schedule(subject_id, prior["job_id"], background_tasks)
            return {**read_build(subject_id, prior["job_id"]), "duplicate": True}
        records, revision, _ = material_catalog.effective_materials(
            subject_id, include_deleted=False
        )
        if revision != expected_catalog_revision:
            raise WorkbenchError(WorkbenchCode.REVISION_CONFLICT)
        from deeptutor.subjects import document_pairs
        ids = document_pairs.resolve_selection_ids(subject_id, ids, records=records)
        by_id = {r["material_id"]: r for r in records}
        if any(mid not in by_id for mid in ids):
            raise WorkbenchError(WorkbenchCode.MATERIAL_NOT_FOUND)
        from deeptutor.subjects import lecture_projection
        ids = lecture_projection.resolve_selection(subject_id, ids, records,
                                                     allow_partial_material_ids=partial_ids)
        manifest = [_manifest_row(subject_id, by_id[mid]) for mid in ids]
        budgets = {
            kind: _budget(
                subject_id, kind, retrieval_budget if kind == "retrieval" else study_budget
            )
            for kind in types
        }
        made = workbench_jobs.create_job(
            subject_id,
            kind=KIND,
            kb_name="",
            source_revision="none",
            source_set=[
                {
                    "material_id": r["material_id"],
                    "material_revision": r["material_revision"],
                    "sha256": r["source_sha256"],
                }
                for r in manifest
            ],
            task_id="",
            materials_dir="",
            expected_source_fingerprint=material_text._digest("manual_manifest", manifest),
            request_id=request_id,
            request_digest=digest,
            phase="queued",
            progress_total=len(ids),
            progress_unit="files",
            coverage=coverage_view(total=len(ids), state="not_started"),
            exclusive_key=f"{KIND}:{subject_id}",
            metadata={
                "intent": KIND,
                "intent_version": 1,
                "index_types": types,
                "material_ids": ids,
                "allow_partial_material_ids": partial_ids,
                "manifest": manifest,
                "budgets": budgets,
                "models": _models(),
                "children": {},
                "errors": {},
                "omissions": [],
                "ledger_ids": {},
            },
        )
        bid = made["job"]["job_id"]
        _initialize(subject_id, bid)
    _schedule(subject_id, bid, background_tasks)
    return {**read_build(subject_id, bid), "duplicate": False}


def _initialize(sid, bid):
    job = workbench_jobs.read_job(sid, bid)
    meta = job["metadata"]
    ids = meta.get("ledger_ids") or {kind: bid + "-" + kind for kind in meta["index_types"]}
    for kind, lid in ids.items():
        ledger = budget_ledger.open_for_job(sid, lid, budget=meta["budgets"][kind])
        if meta.get("retry_of"):
            ledger.reauthorize(meta["budgets"][kind], request_id=bid)
    workbench_jobs.update_job(
        sid, bid, mutate=lambda j: {**j, "metadata": {**j["metadata"], "ledger_ids": ids}}
    )


def _cancel(sid, bid):
    row = workbench_jobs.read_job(sid, bid)
    return row.get("cancel_requested") or row["status"] == "cancelled"


def _update(sid, bid, **fields):
    workbench_jobs.update_job(
        sid, bid, mutate=lambda j: {**j, "metadata": {**j["metadata"], **fields}}
    )


async def _run_child(sid, bid, child):
    from deeptutor.subjects import study_index

    operation = (
        study_index.run_study_job
        if child["kind"] == "study_index"
        else workbench_indexing.run_index_job
    )
    task = asyncio.create_task(operation(sid, child["job_id"]))
    try:
        while not task.done():
            if _cancel(sid, bid):
                fresh = workbench_jobs.read_job(sid, child["job_id"])
                if fresh["status"] in ("queued", "running"):
                    workbench_jobs.request_cancel(
                        sid, fresh["job_id"], expected_revision=fresh["revision"]
                    )
                    (
                        study_index.cancel_event_for_tests
                        if child["kind"] == "study_index"
                        else workbench_indexing.cancel_event_for_tests
                    )(sid, child["job_id"]).set()
            await asyncio.wait({task}, timeout=0.1)
        await task
    except BaseException:
        if not task.done():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        raise


async def run_build(sid, bid):
    from deeptutor.subjects import study_index

    if not _executable(workbench_jobs.read_job(sid, bid)["metadata"]):
        workbench_jobs.complete_job(
            sid,
            bid,
            status="failed",
            phase="legacy_incomplete",
            error_code="workbench_invalid_input",
            error_message="此旧任务缺少执行记录，请重新选择资料并建立索引。",
        )
        return
    try:
        _initialize(sid, bid)
        job = workbench_jobs.claim_job(sid, bid)
    except WorkbenchError:
        return
    if job["status"] == "cancelled":
        return
    meta = job["metadata"]
    children = dict(meta.get("children") or {})
    errors = {}
    try:
        publications.verify_rows(sid, meta["manifest"])
        from deeptutor.subjects import document_pairs
        document_pairs.verify_manifest(sid, meta["manifest"])
        models = _models()
        groups = defaultdict(list)
        for row in meta["manifest"]:
            if row["eligible_blocks"]:
                groups[row["kb_name"]].append(row)
        keys = (
            [("retrieval:" + kb, "retrieval", rows) for kb, rows in sorted(groups.items())]
            if "retrieval" in meta["index_types"]
            else []
        )
        if "study" in meta["index_types"] and groups:
            keys.append(("study", "study", [r for rows in groups.values() for r in rows]))
        for key, kind, rows in keys:
            if _cancel(sid, bid):
                break
            try:
                publications.verify_rows(sid, meta["manifest"])
                if models.get(kind) != meta["models"].get(kind) or _models().get(kind) != meta[
                    "models"
                ].get(kind):
                    raise WorkbenchError(
                        WorkbenchCode.SOURCE_CHANGED, detail="模型配置已变化，请重新建立"
                    )
                old_id = (meta.get("prior_children") or {}).get(key)
                if old_id:
                    old = workbench_jobs.read_job(sid, old_id)
                    if (
                        old["status"] == "completed"
                        and (old.get("coverage") or {}).get("state") != "partial"
                    ):
                        children[key] = old_id
                        _update(sid, bid, children=children)
                        continue
                existing = publications.entries(sid, kind)
                if not old_id and all(
                    r["material_id"] in existing
                    and not existing[r["material_id"]].get("publication_partial")
                    and existing[r["material_id"]].get("model_fingerprint")
                    == meta["models"].get(kind)
                    and (
                        kind != "study"
                        or (existing[r["material_id"]].get("study_coverage") or {}).get("state")
                        == "complete"
                    )
                    for r in rows
                ):
                    # The same approved generation needs no new model request.
                    continue
                ledger = budget_ledger.BudgetLedger(sid, meta["ledger_ids"][kind])
                if any(a["status"] == "unknown" for a in ledger.read()["attempts"]):
                    errors[key] = "sent_result_unknown"
                    continue
                current_id = children.get(key)
                if current_id:
                    child = workbench_jobs.read_job(sid, current_id)
                elif kind == "retrieval":
                    kb = rows[0]["kb_name"]
                    keep = publications.entries(sid, "retrieval", kb_name=kb)
                    scope = sorted(set(keep) | {r["material_id"] for r in rows})
                    payload = {
                        "intent": KIND,
                        "manual_index_build_id": bid,
                        "index_material_ids": scope,
                        "allow_partial_material_ids": sorted(set(meta.get("allow_partial_material_ids", [])) | set(keep)),
                        "frozen_manifest": rows,
                        "authorized_budget": meta["budgets"][kind],
                        "budget_ledger_id": meta["ledger_ids"][kind],
                        "auto_repair": {"status": "disabled", "enabled": False},
                    }
                    child_view = material_mutations._queue_rebuild(
                        sid,
                        kb_name=kb,
                        request_id=_request(bid, key),
                        request_digest=material_text._digest(
                            "manual_child", {"build": bid, "key": key}
                        ),
                        background_tasks=_Deferred(),
                        metadata=payload,
                        retry_of=old_id,
                    )
                    current_id = child_view["job_id"]
                    child = workbench_jobs.read_job(sid, current_id)
                else:
                    args = dict(
                        request_id=_request(bid, key),
                        background_tasks=_Deferred(),
                        authorized_budget=meta["budgets"][kind],
                        allow_partial_material_ids=meta.get("allow_partial_material_ids", []),
                    )
                    if old_id:
                        old = workbench_jobs.read_job(sid, old_id)
                        made = study_index.retry_build_job(
                            sid, old_id, expected_revision=old["revision"], **args
                        )
                    else:
                        made = study_index.create_build_job(
                            sid,
                            material_ids=[r["material_id"] for r in rows],
                            expected_revision=study_index.get_status(sid)["revision"],
                            skip_preparation=True,
                            **args,
                        )
                    current_id = made["job"]["job_id"]
                    workbench_jobs.update_job(
                        sid,
                        current_id,
                        mutate=lambda j: {
                            **j,
                            "metadata": {
                                **j["metadata"],
                                "budget_ledger_id": meta["ledger_ids"][kind],
                                "manual_index_build_id": bid,
                                "allow_partial_material_ids": meta.get("allow_partial_material_ids", []),
                            },
                        },
                    )
                    child = workbench_jobs.read_job(sid, current_id)
                children[key] = current_id
                _update(sid, bid, children=children)
                if child["status"] == "queued":
                    await _run_child(sid, bid, child)
                fresh = workbench_jobs.read_job(sid, current_id)
                if fresh["status"] in ("failed", "interrupted", "cancelled"):
                    errors[key] = (fresh.get("error") or {}).get("code") or "build_failed"
                if kind == "study" and fresh["status"] == "completed":
                    published_index = study_index.read_index(sid) or {}
                    coverage_rows = (published_index.get("coverage") or {}).get("materials") or []
                    complete_ids = {
                        r["material_id"]
                        for r in coverage_rows
                        if r.get("state") in ("complete", "partial")
                    }
                    publications.publish(
                        sid,
                        "study",
                        [
                            {
                                **r,
                                "model_fingerprint": meta["models"][kind],
                                "study_coverage": next(
                                    c for c in coverage_rows if c["material_id"] == r["material_id"]
                                ),
                                "indexed_block_ids": sorted(
                                    {
                                        a["block_id"]
                                        for a in published_index.get("anchors") or []
                                        if a.get("material_id") == r["material_id"]
                                    }
                                ),
                            }
                            for r in rows
                            if r["material_id"] in complete_ids
                        ],
                        generation=current_id,
                    )
            except Exception as exc:
                logger.warning("Explicit index child failed", exc_info=True)
                errors[key] = exc.code.value if isinstance(exc, WorkbenchError) else "build_failed"
                _update(sid, bid, errors=errors)
        _update(sid, bid, children=children, errors=errors)
        view = read_build(sid, bid)
        coverage = view["coverage"]
        cancelled = _cancel(sid, bid)
        partial = any(c["complete"] != c["total"] for c in coverage.values())
        failed = not any(c["complete"] or c["partial"] for c in coverage.values()) and bool(
            errors or children
        )
        status = "cancelled" if cancelled else "failed" if failed else "completed"
        phase = "cancelled" if cancelled else "completed_partial" if partial else "completed"
        workbench_jobs.complete_job(
            sid,
            bid,
            status=status,
            phase=phase,
            error_code="workbench_index_build_failed" if failed else None,
            error_message="索引未完整建立，请查看逐份结果并重试未完成部分。" if failed else None,
            coverage=coverage_view(
                total=len(meta["manifest"]),
                successful=min((c["complete"] for c in coverage.values()), default=0),
                state="partial" if partial else "complete",
            ),
        )
        if partial:
            workbench_jobs.update_job(sid, bid, mutate=lambda j: {**j, "retryable": True})
    except asyncio.CancelledError:
        workbench_jobs.complete_job(
            sid,
            bid,
            status="interrupted",
            phase="interrupted",
            error_code="workbench_dependency_unavailable",
            error_message="服务关闭，已完成索引保留，请核查后继续。",
        )
        raise
    except Exception as exc:
        logger.warning("Explicit index build stopped", exc_info=True)
        workbench_jobs.complete_job(
            sid,
            bid,
            status="failed",
            phase="source_changed" if isinstance(exc, WorkbenchError) else "build_failed",
            error_code="workbench_source_changed"
            if isinstance(exc, WorkbenchError)
            else "workbench_storage_error",
            error_message="资料或配置已变化，未继续发布索引，请刷新后重新建立。",
        )


def read_build(sid, bid):
    job = workbench_jobs.read_job(sid, bid)
    if job["kind"] != KIND:
        raise WorkbenchError(WorkbenchCode.INVALID_INPUT)
    meta = job["metadata"]
    if not _executable(meta):
        view = workbench_jobs.job_view(job)
        view.update(
            status="interrupted" if job["status"] in ("queued", "running") else job["status"],
            phase="legacy_incomplete",
            can_retry=False,
            can_cancel=False,
            error={
                "code": "workbench_invalid_input",
                "message": "此旧任务未完成，请重新选择资料并建立索引。",
            },
        )
        return {
            "build_id": bid,
            "job": view,
            "manifest": [],
            "children": {},
            "omissions": [],
            "coverage": {},
            "budget": {},
            "errors": {"build": "legacy_incomplete"},
        }
    children = {
        key: workbench_jobs.job_view(workbench_jobs.read_job(sid, value))
        for key, value in (meta.get("children") or {}).items()
    }
    coverage = {}
    for kind in meta["index_types"]:
        available = publications.entries(sid, kind)
        rows = []
        counters = {
            k: 0
            for k in (
                "complete",
                "partial",
                "awaiting_review",
                "failed",
                "not_started",
                "unsupported",
                "excluded",
            )
        }
        for row in meta["manifest"]:
            entry = available.get(row["material_id"])
            key = "study" if kind == "study" else "retrieval:" + row["kb_name"]
            child = children.get(key)
            if not row["eligible_blocks"]:
                state = "awaiting_review" if row.get("awaiting_review") else "excluded"
            elif entry:
                state = (
                    (
                        "partial"
                        if (entry.get("study_coverage") or {}).get("state") == "partial"
                        else "complete"
                    )
                    if kind == "study"
                    else ("partial" if row.get("omitted_pages") else "complete")
                )
            elif (
                child
                and child["status"] in ("failed", "interrupted", "cancelled")
                or key in meta.get("errors", {})
            ):
                state = "failed"
            else:
                state = "not_started"
            if entry and (entry.get("publication_partial") or row.get("source_partial")):
                state = "partial"
            counters[state] += 1
            included = entry["blocks"] if entry else []
            if entry and kind == "study":
                block_ids = set(entry.get("indexed_block_ids") or [])
                included = [block for block in included if block["id"] in block_ids]
            rows.append(
                {
                    **{k: v for k, v in row.items() if k != "blocks"},
                    "state": state,
                    "indexed_pages": len(
                        {
                            (b.get("page"), b.get("slide"))
                            for b in included
                            if b.get("page") or b.get("slide")
                        }
                    ),
                    "indexed_blocks": len(included),
                    "reason": meta.get("errors", {}).get(key)
                    or (child.get("error") or {}).get("code")
                    if child
                    else meta.get("errors", {}).get(key),
                }
            )
        coverage[kind] = {"total": len(rows), **counters, "materials": rows}
    budget = {
        kind: budget_ledger.BudgetLedger(sid, lid).summary()
        for kind, lid in (meta.get("ledger_ids") or {}).items()
    }
    view = workbench_jobs.job_view(job)
    if job["status"] == "completed" and job.get("phase") == "completed_partial":
        view["can_retry"] = True
    return {
        "build_id": bid,
        "job": view,
        "manifest": [{k: v for k, v in row.items() if k != "blocks"} for row in meta["manifest"]],
        "children": children,
        "omissions": meta.get("omissions", []),
        "coverage": coverage,
        "budget": budget,
        "errors": meta.get("errors", {}),
    }


def resume_build(
    sid, bid, *, request_id, retrieval_budget=None, study_budget=None, background_tasks=None
):
    request_id = require_uuid4(request_id)
    digest = material_text._digest(
        "manual_resume",
        {"build": bid, "retrieval_budget": retrieval_budget, "study_budget": study_budget},
    )
    with json_store.json_transaction(store.subject_dir(sid)):
        prior = workbench_jobs.lookup_result(sid, request_id, digest)
        if prior:
            if prior["status"] == "queued":
                _schedule(sid, prior["job_id"], background_tasks)
            return {**read_build(sid, prior["job_id"]), "duplicate": True}
        old = workbench_jobs.read_job(sid, bid)
        if old["kind"] != KIND or old["status"] not in (
            "completed",
            "failed",
            "interrupted",
            "cancelled",
        ):
            raise WorkbenchError(WorkbenchCode.INVALID_INPUT)
        meta = old["metadata"]
        if not _executable(meta):
            raise WorkbenchError(
                WorkbenchCode.INVALID_INPUT,
                detail="此旧任务缺少执行记录，请重新选择资料并建立索引。",
            )
        publications.verify_rows(sid, meta["manifest"])
        for child_id in (meta.get("children") or {}).values():
            child = workbench_jobs.read_job(sid, child_id)
            if child["status"] == "running" and workbench_jobs.owner_is_alive(child):
                raise WorkbenchError(WorkbenchCode.JOB_BUSY)
        for child_id in (meta.get("children") or {}).values():
            child = workbench_jobs.read_job(sid, child_id)
            if child["status"] == "queued":
                workbench_jobs.request_cancel(sid, child_id, expected_revision=child["revision"])
        if any(_models().get(kind) != meta["models"].get(kind) for kind in meta["index_types"]):
            raise WorkbenchError(WorkbenchCode.SOURCE_CHANGED)
        budgets = {
            kind: _budget(
                sid,
                kind,
                (retrieval_budget if kind == "retrieval" else study_budget)
                or meta["budgets"][kind],
            )
            for kind in meta["index_types"]
        }
        for lid in meta["ledger_ids"].values():
            budget_ledger.BudgetLedger(sid, lid).reconcile()
        made = workbench_jobs.create_job(
            sid,
            kind=KIND,
            kb_name="",
            source_revision="none",
            source_set=old["source_set"],
            task_id="",
            materials_dir="",
            expected_source_fingerprint=old["expected_source_fingerprint"],
            request_id=request_id,
            request_digest=digest,
            retry_of=bid,
            phase="queued",
            progress_total=len(meta["manifest"]),
            progress_unit="files",
            exclusive_key=f"{KIND}:{sid}",
            metadata={
                **meta,
                "retry_of": bid,
                "prior_children": {**meta.get("prior_children", {}), **meta.get("children", {})},
                "children": {},
                "errors": {},
                "budgets": budgets,
            },
        )
        next_id = made["job"]["job_id"]
        _initialize(sid, next_id)
    _schedule(sid, next_id, background_tasks)
    return {**read_build(sid, next_id), "duplicate": False}
