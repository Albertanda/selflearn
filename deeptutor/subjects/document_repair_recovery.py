"""Resume interrupted recognition rounds on their original ledger and material identities."""

from __future__ import annotations

import asyncio
import logging
import zipfile
from pathlib import Path
import hashlib

from deeptutor.subjects import document_auto_repair as auto
from deeptutor.subjects import (
    document_fusion_readings,
    document_pairs,
    document_policy,
    material_catalog,
    material_reader,
    page_reprocess_state,
    source_ocr,
    store,
    workbench_jobs,
)
from deeptutor.subjects.learning import budget_ledger, study_batches
from deeptutor.subjects.workbench_errors import WorkbenchCode, WorkbenchError

logger = logging.getLogger(__name__)


def _paused(sid, job, reason):
    meta = job["metadata"]
    state = auto._dto(meta)
    if state.get("recovery_reason") == reason:
        return
    state.update(
        recovery_reason=reason,
        unprocessed=max(
            0,
            state["target_count"]
            - sum(state.get(k, 0) for k in ("succeeded", "unsupported", "failed")),
        ),
    )
    auto._write_parent(sid, job["job_id"], state)


def _child_wires(sid, child, billed):
    """Find pages with a wire receipt even if the result write was interrupted."""
    cid, cm = child["job_id"], child["metadata"]
    wires = {}
    if child["kind"] == "document_visual":
        for index, target in enumerate(auto.document_visual._read_visual_targets(sid, cid, cm)):
            prefix = auto.document_visual._attempt_id(cid, index) + "-a"
            ids = {key for key in billed if key.startswith(prefix)}
            if ids:
                wires[target["page"], target.get("occurrence_id")] = ids
    else:
        for page in page_reprocess_state.pages(sid, cid, cm):
            ids = {
                "att_" + hashlib.sha256(f"page-ocr:{cid}:{page}:{n}".encode()).hexdigest()[:24]
                for n in (1, 2)
            }
            if ids & billed:
                wires[page, None] = ids & billed
    return wires


def _safe_remaining(rows, results, wires):
    by_target = {(row["page"], row.get("occurrence_id")): row for row in results}
    todo, holds, successes, unsupported = [], [], 0, 0
    for row in rows:
        key = row["page"], row.get("occurrence_id")
        result = by_target.get(key) or {}
        if result.get("status") == "success":
            successes += 1
        elif result.get("status") == "unsupported":
            unsupported += 1
        elif (
            key in wires
            or (key[1] is None and any(k[0] == key[0] for k in wires))
            or result.get("status") == "unknown"
        ):
            holds.append(
                {
                    "page": key[0],
                    "occurrence_id": key[1],
                    "reason": "delivery_unknown"
                    if result.get("status") != "failed"
                    else "previous_attempt_failed",
                }
            )
        else:
            todo.append(row)
    return todo, holds, successes, unsupported


def _prepare_entries(sid, parent_id, plan, newer, wires):
    for entry in plan["entries"]:
        try:
            _prepare_entry(sid, parent_id, entry, newer, wires)
        except (WorkbenchError, OSError, ValueError, zipfile.BadZipFile):
            entry["dispatch_error"] = {
                "reason": "source_unavailable",
                "detail": "无法读取此材料或核实旧记录，请检查原件后继续。",
            }
            logger.warning("Could not prepare a material for recovery", exc_info=True)


def _prepare_entry(sid, parent_id, e, newer, wires):
    mid = e["material_id"]
    if (mid, e["source_sha256"]) in newer:
        e["dispatch_error"] = {"reason": "superseded", "detail": "已有更新的任务处理此版本。"}
        return
    root = auto._root(sid, parent_id) / mid
    rows = list(study_batches.read_rows(root, e["targets"]))
    try:
        rec = material_catalog.find_material(sid, mid)[0]
    except WorkbenchError as exc:
        e["dispatch_error"] = {"reason": exc.code.value, "detail": "原材料已不可用。"}
        return
    if (
        rec.get("deleted")
        or rec["revision"] != e["material_revision"]
        or rec["sha256"] != e["source_sha256"]
    ):
        e["dispatch_error"] = {
            "reason": "source_changed",
            "detail": "材料已变化，请重新核对范围。",
        }
        return
    if e["kind"] == "page_reprocess" and e.get("ocr_identity") != source_ocr.current_ocr_identity():
        e["dispatch_error"] = {
            "reason": "configuration_changed",
            "detail": "OCR 配置已变化，请确认新的补读范围。",
        }
        return
    if e.get("model_ref") and e["model_ref"] != auto._model_ref():
        e["dispatch_error"] = {
            "reason": "configuration_changed",
            "detail": "视觉模型配置已变化，请确认后继续。",
        }
        return
    if e["kind"] == "document_visual" and e.get("parse_revision") == "material":
        identity = auto.document_visual.document_recognition._current_identity(sid, mid, rec)
        if identity["effective_text_signature"] != e.get("effective_text_signature"):
            if identity.get("user_edited"):
                e["dispatch_error"] = {
                    "reason": "source_changed",
                    "detail": "已有人工正文，请核对后继续。",
                }
                return
            # Use the active parser text as the CAS baseline for a new, unadopted reading.
            e["previous_text_signature"] = e.get("effective_text_signature")
            e["effective_text_signature"] = identity["effective_text_signature"]
    child_id = e.get("child_id")
    if not child_id:
        prior = workbench_jobs._read_request_log(sid)["requests"].get(e["request_id"]) or {}
        child_id = (prior.get("result") or {}).get("job_id")
        if not child_id:
            matches = [
                c
                for c in workbench_jobs.list_job_records(sid, kind=e["kind"])
                if c["metadata"].get("auto_repair_parent_job_id") == parent_id
                and c["metadata"].get("material_id") == mid
                and c["job_id"] != e.get("prior_child_id")
            ]
            if matches:
                if any(c["job_id"] in wires for c in matches[1:]):
                    e["dispatch_error"] = {
                        "reason": "delivery_unknown",
                        "detail": "此材料有多份发送回执，请先核对。",
                    }
                    return
                child_id = matches[0]["job_id"]
    if e.get("recovery_rows"):
        rows = list(study_batches.read_rows(root, e["recovery_rows"]))
    if child_id:
        child = workbench_jobs.read_job(sid, child_id)
        cm = child["metadata"]
        if cm.get("material_id") != mid or cm.get("auto_repair_parent_job_id") != parent_id:
            raise WorkbenchError(WorkbenchCode.STORAGE_ERROR, detail="补读子任务来源不一致")
        if child["phase"] == "completed":
            e["child_id"] = child_id
            return
        if e["kind"] == "page_reprocess":
            results = page_reprocess_state.results(sid, child_id, cm)
        else:
            results = auto.document_visual._read_visual_results(sid, child_id, cm)
        todo, held, succeeded, unsupported = _safe_remaining(rows, results, wires.get(child_id, {}))
        if len(todo) == len(rows) and child["status"] == "queued":
            workbench_jobs.update_job(
                sid,
                child_id,
                mutate=lambda row: {
                    **row,
                    "metadata": {**row["metadata"], "candidate_only": True},
                },
            )
            e["child_id"] = child_id
            return
        e["prior_child_id"] = child_id
        e.setdefault("held_targets", []).extend(held)
        e["inherited_succeeded"] = e.get("inherited_succeeded", 0) + succeeded
        e["inherited_unsupported"] = e.get("inherited_unsupported", 0) + unsupported
        rows = todo
    # The failed legacy planner omitted image-only slides. Limit additions to
    # this exact original and the original automatic whole-material request.
    if (
        e["kind"] == "document_visual"
        and not child_id
        and rec["filename"].lower().endswith(".pptx")
    ):
        projection = material_reader.source_blocks(sid, mid)
        present = {(r["page"], r.get("occurrence_id")) for r in rows}
        for t in auto.pptx_targets(sid, rec, projection, e["parse_revision"]):
            if (
                t.get("reason") == "image_only"
                and (t["page"], t.get("occurrence_id")) not in present
            ):
                rows.append(
                    {
                        "page": t["page"],
                        "occurrence_id": t["occurrence_id"],
                        "reason": "image_only",
                    }
                )
    e.pop("dispatch_error", None)
    e.pop("target_issues", None)
    e["recovery_rows"] = study_batches.write_rows(root, rows)
    e["request_id"] = auto._request_id(parent_id, e["source_sha256"], "resume-recognition-v1", rows)
    e["child_id"] = None


async def _finish_disk_step(function, *args):
    task = asyncio.create_task(asyncio.to_thread(function, *args))
    try:
        return await asyncio.shield(task)
    except asyncio.CancelledError:
        # Do not mark the parent interrupted while a child id is still being committed.
        await task
        raise


async def recover_job(sid, job, newer=frozenset()):
    jid, meta = job["job_id"], job["metadata"]
    if job["kind"] == "document_prepare" and meta.get("courseware_material_ids"):
        from deeptutor.subjects import courseware_preparation
        await courseware_preparation.recover_upload(sid,job,newer)
        if not auto._read_plan(sid,jid):
            return
        job = workbench_jobs.read_job(sid,jid)
        meta = job["metadata"]
    dto = auto._dto(meta)
    if (
        job["kind"] not in {"document_parse", "document_prepare"}
        or job.get("cancel_requested")
        or job["status"] not in {"completed", "interrupted", "failed"}
        or not dto.get("enabled")
        or dto["status"] not in {"failed", "interrupted", "completed_partial", "running", "queued"}
        or meta.get("reading_recovery") == "finished"
        or not document_policy.snapshot(sid)["enabled"]
    ):
        return
    plan = auto._read_plan(sid, jid)
    if not plan:
        _paused(sid, job, "budget_unavailable")
        return
    ledger = budget_ledger.BudgetLedger(sid, jid)
    if not ledger.path.is_file():
        _paused(sid, job, "budget_unavailable")
        return
    summary = ledger.summary()
    reason = budget_ledger.recovery_block(summary, meta.get("authorized_budget"))
    billed = {a["attempt_id"] for a in summary["attempts"] if a["sent_at"] and not a["released"]}
    wires = {}
    if not reason and billed:
        children = [
            c
            for c in workbench_jobs.list_job_records(sid)
            if c["metadata"].get("auto_repair_parent_job_id") == jid
            and c["kind"] in {"document_visual", "page_reprocess"}
        ]
        wires = {c["job_id"]: _child_wires(sid, c, billed) for c in children}
        accounted = {key for targets in wires.values() for ids in targets.values() for key in ids}
        # Legacy attempts without a provable owner must never be repeated on new ids.
        if billed - accounted:
            reason = "delivery_unknown"
    if any(e.get("budget_ledger_id") != jid for e in plan["entries"]):
        reason = "budget_unavailable"
    if reason:
        _paused(sid, job, reason)
        return

    def claim(current):
        if (
            current["revision"] != job["revision"]
            or current.get("cancel_requested")
            or workbench_jobs.active_for_exclusive_key(sid, "llm_derived")
        ):
            raise WorkbenchError(WorkbenchCode.JOB_BUSY)
        return {
            **current,
            "status": "running",
            "phase": "repairing",
            "worker": workbench_jobs._process_birth(),
            "exclusive_key": "llm_derived",
            "metadata": {**current["metadata"], "reading_recovery": "running"},
        }

    workbench_jobs.update_job(sid, jid, mutate=claim)
    interrupted = False
    try:
        await _finish_disk_step(_prepare_entries, sid, jid, plan, newer, wires)
        auto._save_plan(sid, jid, plan)
        ledger.resume_remaining(meta["authorized_budget"])
        await _finish_disk_step(auto._dispatch, sid, jid, plan)
        await auto._run_round(sid, jid)
    except asyncio.CancelledError:
        interrupted = True
        raise
    except budget_ledger.BudgetError:
        _paused(sid, workbench_jobs.read_job(sid, jid), "budget_unavailable")
    except (WorkbenchError, OSError) as error:
        auto._failed_round(sid, jid, error)
    finally:
        current = workbench_jobs.read_job(sid, jid)
        cancelled = current.get("cancel_requested")
        if not cancelled and not interrupted and ledger.summary()["status"] == "active":
            ledger.complete()

        def finish(row):
            return {
                **row,
                "status": "cancelled"
                if cancelled
                else "interrupted"
                if interrupted
                else "completed",
                "phase": "cancelled"
                if cancelled
                else "interrupted"
                if interrupted
                else job["phase"],
                "worker": None,
                "metadata": {
                    **row["metadata"],
                    "reading_recovery": "interrupted" if interrupted else "finished",
                    "budget_summary": ledger.summary(),
                },
            }

        workbench_jobs.update_job(sid, jid, mutate=finish)


async def _recover_workspace():
    deferred = False
    root = store.subjects_root()
    if not root.is_dir():
        return
    for path in sorted(root.iterdir()):
        sid = path.name
        if (
            path.is_symlink()
            or not path.is_dir()
            or not store.is_valid_subject_id(sid)
            or not store.get_subject(sid)
        ):
            continue
        docs = [
            d["document_id"]
            for d in document_pairs.read_state(sid)["documents"]
            if not d.get("dissolved_at")
        ]

        async def refresh():
            for did in docs:
                try:
                    await asyncio.to_thread(document_fusion_readings.refresh, sid, did)
                except (WorkbenchError, OSError, ValueError):
                    logger.warning("Could not refresh verified page readings", exc_info=True)

        await refresh()
        newer = set()
        for job in await asyncio.to_thread(workbench_jobs.list_job_records, sid):
            if job["kind"] not in {"document_parse", "document_prepare"}:
                continue
            try:
                await recover_job(sid, job, newer)
            except WorkbenchError as exc:
                if exc.code in {WorkbenchCode.JOB_BUSY, WorkbenchCode.DOC_BUSY}:
                    deferred = True
                else:
                    logger.warning("Could not resume recognition round", exc_info=True)
            except (OSError, budget_ledger.BudgetError):
                logger.warning("Could not resume recognition round", exc_info=True)
            if auto._dto(job["metadata"]).get("enabled"):
                newer.update(
                    (s.get("material_id"), s.get("sha256")) for s in job.get("source_set") or []
                )
        await refresh()
    return deferred


def _registered_scopes():
    from deeptutor.multi_user import identity, paths
    from deeptutor.multi_user.models import CurrentUser

    root = paths.USERS_ROOT
    if root.is_symlink() or not root.is_dir():
        return
    for record in identity.list_user_info():
        uid = record["id"]
        if (
            record["role"] != "user"
            or record["disabled"]
            or not uid
            or uid in {".", ".."}
            or Path(uid).name != uid
        ):
            continue
        workspace = root / uid
        if workspace.is_symlink() or not (workspace / "user" / "workspace" / "subjects").is_dir():
            continue
        yield CurrentUser(
            id=uid,
            username=record["username"],
            role="user",
            scope=paths.scope_for_user(uid, is_admin=False),
        )


async def recover_visible():
    from deeptutor.multi_user import context

    while True:
        deferred = await _recover_workspace()
        if context.get_current_user_or_none() is None:
            for owner in _registered_scopes():
                token = context.set_current_user(owner)
                try:
                    deferred = await _recover_workspace() or deferred
                except (WorkbenchError, OSError):
                    logger.warning(
                        "Could not recover document readings in a user workspace", exc_info=True
                    )
                finally:
                    context.reset_current_user(token)
        if not deferred:
            return
        await asyncio.sleep(30)
