"""Upload and delete mutations for the SUB-R1 material workbench.

These flows reuse C07's private staging, twin publication (``materials`` +
``raw``), manifest validation and reservation machinery.  The catalog is an
additional participant, not a replacement for the source/index proof.  Delete
is a controlled multi-file transaction: both copies, manifest, catalog, KB
status and job intent either all commit or the files are restored.
"""

from __future__ import annotations

import asyncio
import json
import logging
from pathlib import Path
import shutil
from typing import Any, Mapping, Sequence

from deeptutor.subjects import (
    json_store,
    material_catalog,
    material_manifest,
    material_presentation,
    material_reader,
    store,
    subject_operations,
    uploads,
    workbench_indexing,
    workbench_jobs,
)
from deeptutor.subjects.learning import pipeline_runs
from deeptutor.subjects.workbench_contracts import new_id, new_revision
from deeptutor.subjects.workbench_errors import WorkbenchCode, WorkbenchError

logger = logging.getLogger(__name__)


def _schedule_worker(background_tasks: Any, subject_id: str, job_id: str) -> None:
    """Single scheduling seam (tests replace this, never the worker itself)."""
    background_tasks.add_task(workbench_indexing.run_index_job, subject_id, job_id)


def _task_id(kb_name: str) -> str:
    from deeptutor.api.routers.knowledge import _build_unique_task_id, get_task_stream_manager

    value = _build_unique_task_id("workbench_index", kb_name)
    get_task_stream_manager().ensure_task(value)
    return value


def _planned_sources(subject_id: str, kind: str, staged: Sequence[uploads.Staged]) -> list[dict]:
    rows = material_catalog.effective_materials(subject_id, include_deleted=True)[0]
    out = []
    for item in staged:
        filename = item.entry.name
        digest = item.sha256
        existing = next((row for row in rows if not row.get("deleted") and row.get("kind") == kind and row.get("filename") == filename), None)
        material_id = str(existing["material_id"]) if existing else material_catalog.material_id_for(subject_id, kind, filename)
        if existing is None and any(row["material_id"] == material_id for row in rows):
            # A deleted logical material stays deleted. Re-uploading its name
            # creates a new identity rather than reviving historical references.
            material_id = new_id("mat_")
        out.append(
            {
                "material_id": material_id,
                "revision": new_revision("matrev_", [material_id, digest]),
                "sha256": digest,
                "filename": filename,
                "size": item.size,
            }
        )
    return out


def _current_rows_for_kb(subject_id: str, kb_name: str) -> list[dict]:
    rows, _revision, _legacy = material_catalog.effective_materials(subject_id, include_deleted=False)
    return [dict(row) for row in rows if row.get("kb_name") == kb_name]


def _expected_fingerprint(subject_id: str, kb_name: str, staged: Sequence[uploads.Staged]) -> str:
    """Fingerprint of the raw set as it will look after this commit."""
    kb_dir, raw_dir = uploads.kb_paths(subject_id, kb_name)
    try:
        existing = material_manifest.source_files(raw_dir, digest=True)
    except Exception:
        existing = []
    incoming = {item.entry.name for item in staged}
    records = [row for row in existing if str(row.get("path")) not in incoming]
    records += [
        {"path": item.entry.name, "size": item.size, "sha256": item.sha256} for item in staged
    ]
    return material_manifest.fingerprint(records)


def _source_set_from_rows(rows: Sequence[Mapping[str, Any]]) -> list[dict]:
    out = [
        {
            "material_id": str(row["material_id"]),
            "material_revision": str(row["revision"]),
            "sha256": str(row["sha256"]),
        }
        for row in rows
        if not row.get("deleted")
    ]
    out.sort(key=lambda item: item["material_id"])
    return out


def _parse_replacements(raw: Any) -> dict[int, dict]:
    if raw in (None, "", []):
        return {}
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except Exception:
            raise WorkbenchError(WorkbenchCode.INVALID_INPUT, detail="replacements must be JSON") from None
    if not isinstance(raw, list):
        raise WorkbenchError(WorkbenchCode.INVALID_INPUT, detail="replacements must be an array")
    out: dict[int, dict] = {}
    for entry in raw:
        if not isinstance(entry, dict):
            raise WorkbenchError(WorkbenchCode.INVALID_INPUT)
        index = entry.get("file_index")
        material_id = entry.get("material_id")
        expected = entry.get("expected_material_revision")
        if isinstance(index, bool) or not isinstance(index, int) or index < 0:
            raise WorkbenchError(WorkbenchCode.INVALID_INPUT)
        if not isinstance(material_id, str) or not isinstance(expected, str):
            raise WorkbenchError(WorkbenchCode.INVALID_INPUT)
        if index in out:
            raise WorkbenchError(WorkbenchCode.INVALID_INPUT)
        out[index] = {
            "material_id": material_id,
            "expected_material_revision": expected,
        }
    return out


def _parse_file_metadata(raw: Any, *, count: int) -> list[dict]:
    """Parse presentation fields bound to upload file indexes, never names."""
    if raw in (None, "", []):
        return []
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except Exception:
            raise WorkbenchError(
                WorkbenchCode.INVALID_INPUT, detail="file_metadata_json must be JSON"
            ) from None
    if not isinstance(raw, list):
        raise WorkbenchError(WorkbenchCode.INVALID_INPUT, detail="file_metadata_json must be an array")
    out: list[dict] = []
    seen: set[int] = set()
    for row in raw:
        if not isinstance(row, dict):
            raise WorkbenchError(WorkbenchCode.INVALID_INPUT)
        index = row.get("file_index")
        if isinstance(index, bool) or not isinstance(index, int) or index < 0 or index >= count:
            raise WorkbenchError(WorkbenchCode.INVALID_INPUT, detail="file_index is invalid")
        if index in seen:
            raise WorkbenchError(WorkbenchCode.INVALID_INPUT, detail="file_index is duplicated")
        if set(row) - {"file_index", "display_name", "note"}:
            raise WorkbenchError(WorkbenchCode.INVALID_INPUT)
        entry: dict[str, Any] = {"file_index": index}
        if "display_name" in row:
            entry["display_name"] = row.get("display_name")
        if "note" in row:
            entry["note"] = row.get("note")
        seen.add(index)
        out.append(entry)
    return out


def _parse_new_item(raw: Any) -> dict | None:
    if raw in (None, "", {}):
        return None
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except Exception:
            raise WorkbenchError(WorkbenchCode.INVALID_INPUT, detail="new_item must be JSON") from None
    if not isinstance(raw, dict) or set(raw) - {"title", "note"}:
        raise WorkbenchError(WorkbenchCode.INVALID_INPUT, detail="new_item is invalid")
    return {"title": raw.get("title"), "note": raw.get("note") or ""}


def _presentation_updates(planned: Sequence[Mapping[str, Any]], metadata: Sequence[Mapping[str, Any]]) -> list[dict]:
    out: list[dict] = []
    for entry in metadata:
        index = int(entry["file_index"])
        update: dict[str, Any] = {"material_id": str(planned[index]["material_id"])}
        if "display_name" in entry:
            update["display_name"] = entry.get("display_name")
        if "note" in entry:
            update["note"] = entry.get("note")
        if len(update) > 1:
            out.append(update)
    return out


def _replacement_preflight(subject_id: str, kind: str, plan: uploads.UploadPlan, replacements: Mapping[int, Mapping[str, Any]]) -> None:
    rows, _revision, _legacy = material_catalog.effective_materials(subject_id, include_deleted=False)
    by_id = {str(row["material_id"]): row for row in rows if not row.get("deleted")}
    same_name = {
        (str(row.get("kind")), str(row.get("filename"))): row
        for row in rows
        if not row.get("deleted")
    }
    for index, item in enumerate(plan.files):
        existing = same_name.get((kind, item.name))
        replacement = replacements.get(index)
        if existing is not None:
            if replacement is None:
                raise WorkbenchError(WorkbenchCode.SOURCE_CHANGED, detail="same filename already exists")
            if replacement.get("material_id") != existing.get("material_id"):
                raise WorkbenchError(WorkbenchCode.REVISION_CONFLICT)
            if replacement.get("expected_material_revision") != existing.get("revision"):
                raise WorkbenchError(WorkbenchCode.REVISION_CONFLICT)
        elif replacement is not None:
            target = by_id.get(str(replacement.get("material_id")))
            if target is None or target.get("kind") != kind:
                raise WorkbenchError(WorkbenchCode.MATERIAL_NOT_FOUND)


async def run_request_operation(operation):
    """Drain a cancelled request before its thread/staging/leases may exit.

    A disconnected request won't dispatch FastAPI BackgroundTasks. If its
    publication committed, cancel just its own queued reservation after the
    operation has actually stopped; never leave a permanently busy orphan.
    """
    task = asyncio.create_task(operation)
    try:
        return await asyncio.shield(task)
    except asyncio.CancelledError:
        while not task.done():
            try:
                await asyncio.shield(task)
            except asyncio.CancelledError:
                continue
            except BaseException:
                break
        if not task.cancelled() and task.exception() is None:
            result = task.result()
            job = result.get("job") or result.get("rebuild_job") if isinstance(result, dict) else None
            if isinstance(job, dict) and job.get("status") == "queued":
                subject_id = str(job["subject_id"])
                stored = workbench_jobs.read_job(subject_id, job["job_id"])
                if stored["status"] == "queued":
                    workbench_jobs.request_cancel(subject_id, stored["job_id"], expected_revision=stored["revision"])
                    # Lecture-clean jobs have no C07 reservation or KB name.
                    if stored.get("kb_name"):
                        kb_dir = uploads.kb_paths(subject_id, stored["kb_name"], create=False)[0]
                        reservation = uploads.reservation_for(kb_dir) or {}
                        if reservation.get("task_id") == stored.get("task_id"):
                            uploads._abort_reserved_task(kb_dir, stored["task_id"], reservation, "request_cancelled")
                            uploads.clear_reservation(kb_dir, task_id=stored["task_id"])
                        try:
                            material_catalog.mark_job_state(
                                subject_id,
                                job_id=stored["job_id"],
                                kb_name=stored["kb_name"],
                                state="stale",
                            )
                        except Exception:
                            logger.warning("Could not mark cancelled queued job stale", exc_info=True)
        raise


async def upload_batch(subject_id: str, **kwargs) -> dict:
    return await run_request_operation(_upload_batch_inner(subject_id, **kwargs))


async def _upload_batch_inner(
    subject_id: str,
    *,
    files: Sequence[Any],
    kind: str,
    expected_revision: str,
    request_id: str,
    replacements_raw: Any,
    file_metadata_raw: Any = None,
    item_id: str | None = None,
    item_expected_revision: str | None = None,
    new_item_raw: Any = None,
    auto_repair_after_parse: bool | None = None,
    courseware_strategy: str | None = None,
    courseware_budget: str | None = None,
    background_tasks: Any,
) -> dict:
    if store.get_subject(subject_id) is None:
        raise store.SubjectNotFoundError(subject_id)
    plan = uploads.plan_batch(files, type=kind)
    if plan.operation != "index" or plan.kb_type == "lecture":
        raise WorkbenchError(WorkbenchCode.INVALID_INPUT, detail="audio belongs to the lecture workspace")
    from deeptutor.subjects import courseware_preparation
    from deeptutor.subjects.learning import budget_ledger
    if courseware_strategy not in (None, "all_pages", "problem_pages"):
        raise WorkbenchError(WorkbenchCode.INVALID_INPUT, detail="请选择全部页面或仅问题页")
    budget = None
    if courseware_budget is not None:
        try:
            raw_budget = json.loads(courseware_budget)
            budget = budget_ledger.normalize_budget(raw_budget)
        except (ValueError, TypeError, AttributeError, budget_ledger.BudgetError) as exc:
            raise WorkbenchError(WorkbenchCode.INVALID_INPUT, detail="文档识别预算无效") from exc
    replacements = _parse_replacements(replacements_raw)
    for index in replacements:
        if index >= len(plan.files):
            raise WorkbenchError(WorkbenchCode.INVALID_INPUT)
    file_metadata = _parse_file_metadata(file_metadata_raw, count=len(plan.files))
    new_item = _parse_new_item(new_item_raw)
    if new_item is not None and item_id:
        raise WorkbenchError(WorkbenchCode.INVALID_INPUT, detail="new_item and item_id are exclusive")
    if item_id and not item_expected_revision:
        raise WorkbenchError(WorkbenchCode.INVALID_INPUT, detail="item_expected_revision is required")
    if item_expected_revision and not item_id:
        raise WorkbenchError(WorkbenchCode.INVALID_INPUT, detail="item_id is required")
    lease = subject_operations.acquire_activity(subject_id, kind="workbench-upload")
    try:
        with uploads.staging_root(subject_id) as staging:
            staged = await uploads.stage_files(plan, staging)
            digest_payload = {
                "expected_revision": expected_revision,
                "kind": kind,
                "files": [[item.entry.name, item.size, item.sha256] for item in staged],
                "replacements": [[index, replacements[index]] for index in sorted(replacements)],
                "file_metadata": file_metadata,
                "item_id": item_id or "",
                "item_expected_revision": item_expected_revision or "",
                "new_item": new_item,
                "auto_repair_after_parse": auto_repair_after_parse,
            }
            if courseware_strategy is not None:
                digest_payload["courseware_strategy"] = courseware_strategy
            if budget is not None:
                digest_payload["courseware_budget"] = raw_budget
            digest = material_catalog.request_digest("workbench_upload", digest_payload)
            # Idempotent replay is checked before the current revision: a
            # successful first write advanced the catalog, and replay must
            # return that result rather than being rejected as stale.
            prior = material_catalog.lookup_request(subject_id, request_id, digest)
            if prior is not None:
                lease.release()
                return _replay_upload(subject_id, prior)
            # A successful first explicit write initializes the independent
            # catalog.  Doing it before the commit keeps the write path's
            # expected revision unambiguous; a later failed commit leaves a
            # valid catalog rather than a half-created one.
            catalog_revision = material_catalog.initialize_if_missing(
                subject_id, expected_revision=expected_revision
            )
            _replacement_preflight(subject_id, kind, plan, replacements)
            kb_dir, _raw_dir = uploads.kb_paths(subject_id, plan.kb_name)
            uploads.assert_kb_not_busy(kb_dir)
            task_id = _task_id(plan.kb_name)
            planned = _planned_sources(subject_id, kind, staged)
            by_name = {row["filename"]: row for row in planned}
            presentation_intent = {
                "file_updates": _presentation_updates(planned, file_metadata),
                "item_id": item_id,
                "item_expected_revision": item_expected_revision,
                "new_item": new_item,
            }
            final_rows = {str(row["material_id"]): dict(row) for row in _current_rows_for_kb(subject_id, plan.kb_name)}
            for row in list(final_rows.values()):
                if row.get("filename") in by_name:
                    final_rows.pop(str(row["material_id"]), None)
            for row in planned:
                material_id = row["material_id"]
                existing = next(
                    (item for item in final_rows.values() if item.get("material_id") == material_id),
                    None,
                )
                if existing is None:
                    final_rows[material_id] = {
                        "material_id": material_id,
                        "revision": row["revision"],
                        "sha256": row["sha256"],
                    }
            source_set = _source_set_from_rows(list(final_rows.values()))
            expected_fp = _expected_fingerprint(subject_id, plan.kb_name, staged)
            pipeline_ids = sorted({str(row["material_id"]) for row in planned})
            pipeline_run_id = pipeline_runs.run_id_for(request_id, pipeline_ids)
            # The durable pipeline intent is attached to the existing child job
            # before the upload response. A worker racing the response can
            # rebuild the same run from this metadata.
            from deeptutor.subjects import document_policy, teaching_figure_wire

            policy = document_policy.resolve(subject_id, auto_repair_after_parse)
            figure_models = {}
            if policy["enabled"]:
                try:
                    figure_models = teaching_figure_wire.model_refs()
                except (ValueError, OSError, KeyError, TypeError):
                    logger.warning("Teaching figure configuration unavailable; preserving local discovery", exc_info=True)
            pipeline_metadata = {
                "intent": "prepare_only",
                "intent_version": 1,
                "pipeline_run_id": pipeline_run_id,
                "pipeline_request_id": request_id,
                "pipeline_material_ids": pipeline_ids,
                "teaching_figure_material_ids": pipeline_ids,
                "teaching_figure_models": figure_models,
                "pipeline_auto_publish": not bool(replacements),
                "auto_repair": {
                    "version": 1, "enabled": bool(policy["enabled"]),
                    "policy_revision": policy["policy_revision"],
                    "status": "not_started" if policy["enabled"] else "disabled",
                    "reason": "" if policy["enabled"] else "policy_disabled",
                    "primary_parse_revision": None, "primary_artifact_sha256": None,
                    "repair_job_id": None, "repaired_candidate_parse_revision": None,
                    "target_count": 0, "succeeded": 0, "failed": 0,
                    "unsupported": 0, "unprocessed": 0, "budget_ref": None,
                    "model_ref": policy.get("model_ref"), "ocr_identity": policy.get("ocr_identity"),
                },
            }
            managed_ids = [row["material_id"] for row in planned if courseware_preparation.managed(row["filename"], kind)]
            if managed_ids:
                pipeline_metadata.update(courseware_material_ids=managed_ids, courseware_strategy=courseware_strategy or "all_pages")
            if budget:
                pipeline_metadata["authorized_budget"] = budget
            job_result = workbench_indexing.queue_job(
                subject_id,
                kind="document_prepare",
                kb_name=plan.kb_name,
                source_revision=catalog_revision,
                source_set=_source_set_from_rows(planned),
                task_id=task_id,
                materials_dir=str(uploads.materials_path(subject_id, kind, create=False)),
                expected_source_fingerprint=expected_fp,
                request_id=request_id,
                request_digest=digest,
                metadata=pipeline_metadata,
            )
            job = job_result["job"]
            job_id = str(job["job_id"])

            manager = __import__(
                "deeptutor.knowledge.manager", fromlist=["KnowledgeBaseManager"]
            ).KnowledgeBaseManager(base_dir=str(store.subject_kb_base_dir(subject_id)))
            base_dir = uploads.kb_base_path(subject_id)
            from deeptutor.api.routers.knowledge import (
                KnowledgeBaseInitializer,
                ProgressTracker,
            )

            progress_tracker = ProgressTracker(plan.kb_name, base_dir)
            progress_tracker.task_id = task_id
            initializer = KnowledgeBaseInitializer(
                kb_name=plan.kb_name,
                base_dir=str(base_dir),
                progress_tracker=progress_tracker,
                rag_provider="llamaindex",
            )

            def prepare_kb(new_kb: bool) -> None:
                with json_store.json_transaction(store.subject_dir(subject_id)):
                    if new_kb:
                        initializer.create_directory_structure()
                    manager.update_kb_status(
                        name=plan.kb_name,
                        status="initializing" if new_kb else "rebuilding",
                        progress={
                            "stage": "initializing" if new_kb else "reindexing",
                            "message": "正在建立材料索引…",
                            "percent": 0,
                            "task_id": task_id,
                        },
                    )

            def write_record(documents: int) -> None:
                record: dict = {
                    "kb_name": plan.kb_name,
                    "type": kind,
                    "documents": documents,
                }
                previous = store.get_knowledge_record(subject_id, plan.kb_name)
                if previous is None:
                    record["kb_id"] = store.new_kb_id()
                    record["created_at"] = (manager.get_kb_entry(plan.kb_name) or {}).get("created_at")
                store.upsert_knowledge_record(subject_id, record)

            def register_task(_new_kb: bool) -> None:
                _schedule_worker(background_tasks, subject_id, job_id)

            def commit_catalog(result: uploads.CommitResult) -> None:
                material_catalog.commit_upload(
                    subject_id,
                    expected_revision=catalog_revision,
                    kind=kind,
                    files=[
                        {
                            "material_id": by_name[item.entry.name]["material_id"],
                            "revision": by_name[item.entry.name]["revision"],
                            "filename": item.entry.name,
                            "sha256": item.sha256,
                            "size": item.size,
                            "mime_type": item.entry.mime or "",
                        }
                        for item in staged
                    ],
                    job_id=job_id,
                    request_id=request_id,
                    digest=digest,
                    replacements=replacements,
                    presentation_intent=presentation_intent,
                )
                from deeptutor.subjects import courseware_drafts
                for mid in managed_ids:
                    current = material_catalog.find_material(subject_id, mid)[0]
                    courseware_drafts.begin(subject_id, current, strategy=courseware_strategy or "all_pages")


            try:
                committed = await asyncio.to_thread(
                    uploads.commit_documents,
                    subject_id=subject_id,
                    plan=plan,
                    staged=staged,
                    staging_dir=staging,
                    task_id=task_id,
                    hooks=uploads.CommitHooks(
                        prepare_kb=prepare_kb,
                        write_record=write_record,
                        register_task=register_task,
                        commit_catalog=commit_catalog,
                    ),
                    lease=lease,
                )
            except BaseException as exc:
                try:
                    workbench_jobs.complete_job(
                        subject_id,
                        job_id,
                        status="failed",
                        phase="publication_failed",
                        error_code="workbench_storage_error",
                        error_message="材料未发布，未开始索引。",
                    )
                except Exception:
                    pass
                uploads.discard_task_metadata(task_id)
                if isinstance(exc, WorkbenchError):
                    raise
                raise
        # The reservation and background worker now own the lease.
        lease.detach()
        receipt = material_catalog.lookup_request(subject_id, request_id, digest) or {}
        ids = list(receipt.get("material_ids") or [])
        run = pipeline_runs.create_for_upload(
            subject_id,
            request_id=request_id,
            material_ids=pipeline_ids,
            job_id=job_id,
            auto_publish=bool(pipeline_metadata["pipeline_auto_publish"]),
        )
        return _upload_response(
            subject_id,
            ids,
            job_id,
            committed,
            metadata=receipt.get("metadata") or {},
            pipeline=pipeline_runs.public_run(run),
        )
    except BaseException:
        # After commit_documents has returned, the upload is durable. A failure
        # to project the pipeline run must not kill the already-committed child
        # job; the idempotent replay path recreates the projection instead.
        if "job_id" in locals() and "committed" not in locals():
            stored = workbench_jobs.read_job(subject_id, job_id)
            if stored["status"] == "queued":
                workbench_jobs.complete_job(subject_id, job_id, status="failed", phase="publication_failed")
                uploads.clear_reservation(uploads.kb_paths(subject_id, plan.kb_name, create=False)[0], task_id=task_id)
                uploads.discard_task_metadata(task_id)
        raise
    finally:
        if not lease.detached:
            lease.release()


def _upload_response(
    subject_id: str,
    material_ids: Sequence[str],
    job_id: str,
    committed: uploads.CommitResult,
    *,
    metadata: Mapping[str, Any] | None = None,
    pipeline: Mapping[str, Any] | None = None,
) -> dict:
    materials = []
    for material_id in material_ids:
        try:
            detail, _record, _revision = material_reader.get_material(subject_id, material_id)
            materials.append({
                key: value for key, value in detail.items()
                if key not in {"available_views", "legacy_projection"}
            })
        except WorkbenchError:
            continue
    job = workbench_jobs.read_job(subject_id, job_id)
    meta = material_presentation.read_meta(subject_id)
    return {
        "materials": materials,
        "job": __import__(
            "deeptutor.subjects.workbench_contracts", fromlist=["job_view"]
        ).job_view(job),
        "catalog_revision": material_catalog.read_catalog(subject_id)["revision"],
        "meta_revision": meta["revision"],
        "items": material_presentation.project(subject_id, meta=meta)["items"],
        "metadata": dict(metadata or {}),
        "pipeline": dict(pipeline) if isinstance(pipeline, Mapping) else None,
    }


def _replay_upload(subject_id: str, result: Mapping[str, Any]) -> dict:
    ids = list(result.get("material_ids") or [])
    materials = []
    for material_id in ids:
        try:
            detail, _record, _revision = material_reader.get_material(subject_id, str(material_id))
            materials.append({
                key: value for key, value in detail.items()
                if key not in {"available_views", "legacy_projection"}
            })
        except WorkbenchError:
            continue
    job_id = result.get("job_id")
    job = None
    raw_job = None
    pipeline = None
    if isinstance(job_id, str):
        try:
            raw_job = workbench_jobs.read_job(subject_id, job_id)
            job = __import__(
                "deeptutor.subjects.workbench_contracts", fromlist=["job_view"]
            ).job_view(raw_job)
            run = pipeline_runs.ensure_from_job(subject_id, raw_job)
            if run is not None:
                pipeline = pipeline_runs.public_run(run)
        except WorkbenchError:
            job = None
    catalog = material_catalog.read_catalog(subject_id)
    meta = material_presentation.read_meta(subject_id)
    return {
        "materials": materials,
        "job": job,
        "catalog_revision": str((catalog or {}).get("revision") or result.get("catalog_revision") or ""),
        "meta_revision": meta["revision"],
        "items": material_presentation.project(subject_id, meta=meta)["items"],
        "metadata": result.get("metadata") or {},
        "pipeline": pipeline,
        "duplicate": True,
    }


def _copy_backup(source: Path, target: Path) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(source, target)


def _remove_file(path: Path) -> None:
    try:
        path.unlink()
    except FileNotFoundError:
        return


def _queue_rebuild(subject_id: str, *, lease: subject_operations.ActivityLease | None = None, **kwargs) -> dict:
    held = lease or subject_operations.acquire_activity(subject_id, kind="workbench-rebuild")
    try:
        kb_dir = uploads.kb_paths(subject_id, kwargs["kb_name"], create=False)[0]
        with json_store.json_transaction(kb_dir):
            return _queue_rebuild_locked(subject_id, lease=held, **kwargs)
    finally:
        if lease is None and not held.detached:
            held.release()


def _queue_rebuild_locked(
    subject_id: str,
    *,
    kb_name: str,
    request_id: str,
    request_digest: str,
    background_tasks: Any,
    lease: subject_operations.ActivityLease | None = None,
    attempt: int = 1,
    retry_of: str | None = None,
    metadata: Mapping[str, Any] | None = None,
    kind: str = 'retrieval_index',
) -> dict:
    rows = _current_rows_for_kb(subject_id, kb_name)
    if kind == 'document_prepare' and metadata:
        scope = set(metadata.get('pipeline_material_ids') or [])
        rows = [row for row in rows if row['material_id'] in scope]
    if retry_of:
        previous = workbench_jobs.read_job(subject_id, retry_of)
        if _source_set_from_rows(rows) != sorted(previous.get("source_set") or [], key=lambda row: row["material_id"]):
            raise WorkbenchError(WorkbenchCode.SOURCE_CHANGED)
    if not rows:
        return {}
    kb_dir, raw_dir = uploads.kb_paths(subject_id, kb_name)
    uploads.assert_kb_not_busy(kb_dir)
    raw_files = material_manifest.source_files(raw_dir)
    if not raw_files:
        return {}
    # A retry is often the very first write on an old subject. Do not require
    # the user to upload an unrelated file merely to get a catalog revision.
    _, current_revision, _ = material_catalog.effective_materials(subject_id)
    revision = material_catalog.initialize_if_missing(subject_id, expected_revision=current_revision)
    from deeptutor.subjects import index_publications
    receipts = index_publications.read_state(subject_id)['retrieval']
    legacy = [row for mid, row in index_publications.entries(subject_id, kb_name=kb_name).items() if mid not in receipts]
    if legacy:
        index_publications.publish(subject_id, 'retrieval', legacy, generation='verified_legacy_index')
    task_id = _task_id(kb_name)
    source_set = _source_set_from_rows(rows)
    result = workbench_indexing.queue_job(
        subject_id,
        kind=kind,
        kb_name=kb_name,
        source_revision=revision,
        source_set=source_set,
        task_id=task_id,
        materials_dir=str(material_catalog.materials_dir_for_record(subject_id, rows[0])),
        expected_source_fingerprint=material_manifest.fingerprint(raw_files),
        request_id=request_id,
        request_digest=request_digest,
        attempt=attempt,
        retry_of=retry_of,
        metadata=metadata,
    )
    job_id = str(result["job"]["job_id"])
    held = lease
    owns = held is None
    if held is None:
        held = subject_operations.acquire_activity(subject_id, kind="workbench-rebuild")
    if result.get("duplicate"):
        if owns and held is not None and not held.detached:
            held.release()
        return result["job"]
    try:
        uploads.reserve_index_task(
            kb_dir,
            task_id=task_id,
            subject_id=subject_id,
            kb_name=kb_name,
            fingerprint=material_manifest.fingerprint(raw_files),
            shape=material_manifest.shape(raw_files),
            documents=len(raw_files),
            action="rebuild",
            materials_dir=str(material_catalog.materials_dir_for_record(subject_id, rows[0])),
            lease=held,
        )
        from deeptutor.knowledge.manager import KnowledgeBaseManager

        KnowledgeBaseManager(base_dir=str(uploads.kb_base_path(subject_id))).update_kb_status(
            name=kb_name,
            status="rebuilding",
            progress={"stage": "reindexing", "message": "正在重建剩余材料索引…", "percent": 0, "task_id": task_id},
        )
        material_catalog.mark_job_state(
            subject_id, job_id=job_id, kb_name=kb_name, state="queued"
        )
        _schedule_worker(background_tasks, subject_id, job_id)
        held.detach()
        return result["job"]
    except BaseException:
        # The caller still owns this activity lease while it records the
        # failed intent (and, for deletion, commits its replay receipt).
        uploads.clear_reservation(kb_dir, task_id=task_id, release_lease=False)
        uploads.discard_task_metadata(task_id)
        workbench_jobs.complete_job(subject_id, job_id, status="failed", phase="queue_failed",
                                    error_code="workbench_storage_error", error_message="任务未能入队，请重试。")
        raise
    finally:
        if owns and held is not None and not held.detached:
            held.release()


def delete_material(
    subject_id: str,
    material_id: str,
    *,
    expected_revision: str,
    expected_material_revision: str,
    request_id: str,
    background_tasks: Any,
) -> dict:
    digest = material_catalog.request_digest(
        "workbench_delete",
        {
            "material_id": material_id,
            "expected_revision": expected_revision,
            "expected_material_revision": expected_material_revision,
        },
    )
    prior = material_catalog.lookup_request(subject_id, request_id, digest)
    if prior is not None:
        return dict(prior)
    record, current_revision, _legacy = material_catalog.find_material(subject_id, material_id)
    if current_revision != expected_revision:
        raise WorkbenchError(WorkbenchCode.REVISION_CONFLICT)
    if record.get("revision") != expected_material_revision:
        raise WorkbenchError(WorkbenchCode.REVISION_CONFLICT)
    if record.get("deleted"):
        raise WorkbenchError(WorkbenchCode.MATERIAL_NOT_FOUND)
    kb_name = str(record.get("kb_name") or "")
    if not kb_name:
        raise WorkbenchError(WorkbenchCode.SOURCE_UNAVAILABLE)
    lease = subject_operations.acquire_activity(
        subject_id, mode=subject_operations.EXCLUSIVE, kind="workbench-delete"
    )
    try:
        kb_dir, raw_dir = uploads.kb_paths(subject_id, kb_name)
        with json_store.json_transaction(kb_dir):
            uploads.assert_kb_not_busy(kb_dir)
            current, rev, _legacy = material_catalog.find_material(subject_id, material_id)
            if rev != expected_revision or current.get("revision") != expected_material_revision:
                raise WorkbenchError(WorkbenchCode.REVISION_CONFLICT)
            material_catalog.initialize_if_missing(subject_id, expected_revision=expected_revision)
            original = __import__(
                "deeptutor.subjects.material_reader", fromlist=["resolve_material_file"]
            ).resolve_material_file(subject_id, current)
            raw_path = uploads.kb_paths(subject_id, kb_name)[0] / "raw" / str(current["filename"])
            # Raw may be missing while the original survives: deletion still
            # succeeds, and no phantom copy is resurrected.
            backup_root = Path(__import__("tempfile").mkdtemp(prefix="wb-delete-", dir=str(store.subject_dir(subject_id))))
            backups: list[tuple[Path, Path | None]] = []
            manifest_file = material_manifest.manifest_path(kb_dir)
            manifest_before = manifest_file.read_bytes() if manifest_file.is_file() else None
            catalog_file = material_catalog.catalog_path(subject_id)
            catalog_before = catalog_file.read_bytes() if catalog_file.is_file() else None
            knowledge_before = store.get_knowledge_record(subject_id, kb_name)
            try:
                for backup_index, path in enumerate((original, raw_path)):
                    if path.exists():
                        backup = backup_root / f"{backup_index}-{path.name}"
                        _copy_backup(path, backup)
                        backups.append((path, backup))
                        _remove_file(path)
                    else:
                        backups.append((path, None))
                remaining = material_manifest.source_files(raw_dir)
                new_manifest = material_manifest.build_manifest(
                    subject_id=subject_id, kb_name=kb_name, files=remaining
                )
                material_manifest.save_manifest(kb_dir, new_manifest)
                # This operation already owns an exclusive activity lease.
                # store.upsert_knowledge_record acquires another shared lease,
                # which would conflict with our own exclusive OS descriptor.
                subject_operations.require_activity(lease, subject_id, mode=subject_operations.EXCLUSIVE)
                with json_store.json_transaction(store.subject_dir(subject_id)):
                    records = store.load_knowledge_records(subject_id)
                    for record in records:
                        if record.get("kb_name") == kb_name:
                            record["documents"] = len(remaining)
                    json_store.atomic_write_list(store.subject_data_path(subject_id, "knowledge.json"), records)
                deleted = material_catalog.mark_replaced_and_deleted(
                    subject_id,
                    material_id=material_id,
                    expected_material_revision=expected_material_revision,
                    request_id=request_id,
                )
                last = not remaining
                workbench_indexing.invalidate_current_index(
                    subject_id,
                    kb_name,
                    reason="material_deleted",
                    empty=last,
                    strict=True,
                )
                # Deletion invalidates the old generation immediately. It must
                # never enqueue a new index on the user's behalf; the remaining
                # materials stay previewable and a later explicit build decides
                # what is retrieved again.
                rebuild_job: dict | None = None
                result = {
                    "material_id": material_id,
                    "deleted": True,
                    "catalog_revision": material_catalog.read_catalog(subject_id)["revision"],
                    "rebuild_job": None,
                    "knowledge_state": "empty" if last else "needs_update",
                    "rebuild_error": None,
                    "index_state": "not_built" if last else "needs_update",
                }
                try:
                    material_catalog.remember_request(subject_id, request_id, digest, result)
                except Exception:
                    logger.warning("Could not store delete replay receipt", exc_info=True)
                return result
            except BaseException as exc:
                logger.error("Material deletion failed before commit", exc_info=True)
                for path, backup in reversed(backups):
                    try:
                        if backup is None:
                            _remove_file(path)
                        else:
                            path.parent.mkdir(parents=True, exist_ok=True)
                            _copy_backup(backup, path)
                    except OSError:
                        logger.error("Material delete rollback failed for %s", path.name, exc_info=True)
                try:
                    if manifest_before is None:
                        manifest_file.unlink(missing_ok=True)
                    else:
                        json_store.atomic_write_object(manifest_file, json.loads(manifest_before.decode("utf-8")))
                    if catalog_before is None:
                        catalog_file.unlink(missing_ok=True)
                    else:
                        catalog_file.write_bytes(catalog_before)
                    uploads.revert_knowledge_record(subject_id, kb_name, knowledge_before)
                except Exception:
                    logger.error("Manifest/catalog rollback failed", exc_info=True)
                if isinstance(exc, WorkbenchError):
                    raise
                raise WorkbenchError(WorkbenchCode.STORAGE_ERROR, cause=exc) from exc
            finally:
                shutil.rmtree(backup_root, ignore_errors=True)
    finally:
        if not lease.detached:
            lease.release()


async def rebuild_index(
    subject_id: str,
    *,
    kb_name: str,
    request_id: str,
    request_digest: str,
    background_tasks: Any,
    mode: str,
    failed_job_id: str | None,
    budget: Mapping[str, Any] | None = None,
) -> dict:
    if mode not in ("retry", "rebuild"):
        raise WorkbenchError(WorkbenchCode.INVALID_INPUT)
    if failed_job_id:
        failed = workbench_jobs.read_job(subject_id, failed_job_id)
        if failed.get("kb_name") != kb_name:
            raise WorkbenchError(WorkbenchCode.JOB_NOT_FOUND)
        if failed.get("status") not in ("failed", "interrupted", "cancelled"):
            raise WorkbenchError(WorkbenchCode.INVALID_INPUT, detail="job is not failed")
        if mode == "retry":
            result = await retry_job(
                subject_id,
                failed_job_id,
                request_id=request_id,
                request_digest=request_digest,
                background_tasks=background_tasks,
                budget=budget,
            )
            return {**result, "noop": False}
    rows = _current_rows_for_kb(subject_id, kb_name)
    if not rows:
        raise WorkbenchError(WorkbenchCode.SOURCE_UNAVAILABLE)
    kb_dir, raw_dir = uploads.kb_paths(subject_id, kb_name)
    uploads.assert_kb_not_busy(kb_dir)
    files = material_manifest.source_files(raw_dir)
    if not files:
        raise WorkbenchError(WorkbenchCode.SOURCE_UNAVAILABLE)
    fp = material_manifest.fingerprint(files)
    if mode == "rebuild" and workbench_indexing.can_reuse_current_index(
        subject_id, kb_name, expected_fingerprint=fp
    ):
        # A forced rebuild can still be a truthful no-op; return the published
        # state without spending an embedding call.
        return {"job": None, "noop": True}
    job = _queue_rebuild(
        subject_id,
        kb_name=kb_name,
        request_id=request_id,
        request_digest=request_digest,
        background_tasks=background_tasks,
        metadata={"authorized_budget": dict(budget)} if budget is not None else None,
    )
    if not job:
        raise WorkbenchError(WorkbenchCode.SOURCE_UNAVAILABLE)
    return {"job": job, "noop": False}


async def retry_job(
    subject_id: str,
    failed_job_id: str,
    *,
    request_id: str,
    request_digest: str,
    background_tasks: Any,
    budget: Mapping[str, Any] | None = None,
) -> dict:
    failed = workbench_jobs.read_job(subject_id, failed_job_id)
    if failed.get("status") not in ("failed", "interrupted", "cancelled"):
        raise WorkbenchError(WorkbenchCode.INVALID_INPUT, detail="job is not retryable")
    kb_name = str(failed.get("kb_name") or "")
    if not kb_name:
        raise WorkbenchError(WorkbenchCode.JOB_NOT_FOUND)
    current_set = _source_set_from_rows(_current_rows_for_kb(subject_id, kb_name))
    if failed.get('kind') == 'document_prepare':
        wanted = {row['material_id'] for row in failed['source_set']}
        current_set = [row for row in current_set if row['material_id'] in wanted]
    if current_set != sorted(failed.get("source_set") or [], key=lambda row: row["material_id"]):
        raise WorkbenchError(WorkbenchCode.SOURCE_CHANGED, detail="retry input changed; rebuild instead")
    metadata = dict(failed.get("metadata") or {}) if isinstance(failed.get("metadata"), Mapping) else {}
    if failed.get('kind') == 'document_prepare':
        metadata.setdefault('pipeline_material_ids', [row['material_id'] for row in failed['source_set']])
    if budget is not None:
        metadata["authorized_budget"] = dict(budget)
    job = _queue_rebuild(
        subject_id,
        kb_name=kb_name,
        request_id=request_id,
        request_digest=request_digest,
        background_tasks=background_tasks,
        attempt=int(failed.get("attempt") or 1) + 1,
        retry_of=failed_job_id,
        kind=failed['kind'],
        metadata=metadata or None,
    )
    if not job:
        raise WorkbenchError(WorkbenchCode.SOURCE_UNAVAILABLE)
    return {"job": job, "duplicate": False}


__all__ = ["delete_material", "rebuild_index", "retry_job", "upload_batch"]
