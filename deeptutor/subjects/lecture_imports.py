"""Publish one user-confirmed cleaned lecture into ``lecture-notes-kb`` (SUB-R2).

Only ``materials/lecture_notes`` is published.  The original ``materials/lecture``
directory (recordings and raw transcripts) is never enumerated or copied here.
The C07 twin-copy publication, source manifest, KB reservation, material catalog
and persistent retrieval-index job are reused rather than replaced.
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
from pathlib import Path
import re
from typing import Any, Mapping, Sequence
import uuid

from deeptutor.subjects import (
    json_store,
    lectures,
    material_catalog,
    material_manifest,
    material_mutations,
    store,
    subject_operations,
    uploads,
    workbench_indexing,
    workbench_jobs,
)
from deeptutor.subjects.errors import SubjectOperationError
from deeptutor.subjects.workbench_contracts import (
    job_view,
    new_id,
    new_revision,
    require_revision,
    require_uuid4,
)
from deeptutor.subjects.workbench_errors import WorkbenchCode, WorkbenchError

logger = logging.getLogger(__name__)

KB_NAME = uploads.LECTURE_NOTES_KB
STORAGE_TYPE = uploads.LECTURE_NOTES_TYPE
MAX_FILENAME = 180


def _safe_component(value: str, fallback: str) -> str:
    text = re.sub(r"[\\/:*?\"<>|\x00-\x1f\x7f]", "-", str(value or ""))
    text = re.sub(r"\s+", " ", text).strip(" .")
    text = text or fallback
    # Filesystems limit a single component by UTF-8 bytes, not code points.
    while len(text.encode("utf-8")) > 150 and text:
        text = text[:-1]
    return text.rstrip(" .") or fallback


def cleaned_filename(title: str, lecture_id: str) -> str:
    base = _safe_component(title, "课堂讲义")
    suffix = lecture_id.replace("lec_", "")[:8]
    name = f"课堂讲义-{base}-{suffix}.txt"
    while len(name.encode("utf-8")) > MAX_FILENAME and base:
        base = base[:-1]
        name = f"课堂讲义-{base}-{suffix}.txt"
    return name


def _task_id(kb_name: str) -> str:
    from deeptutor.api.routers.knowledge import _build_unique_task_id, get_task_stream_manager

    value = _build_unique_task_id("lecture_notes_index", kb_name)
    get_task_stream_manager().ensure_task(value)
    return value


def _rows_for_kb(subject_id: str, kb_name: str) -> list[dict]:
    rows, _revision, _legacy = material_catalog.effective_materials(subject_id, include_deleted=False)
    return [dict(row) for row in rows if row.get("kb_name") == kb_name and not row.get("deleted")]


def _source_set(rows: Sequence[Mapping[str, Any]]) -> list[dict]:
    out = [
        {
            "material_id": str(row["material_id"]),
            "material_revision": str(row["revision"]),
            "sha256": str(row["sha256"]),
        }
        for row in rows
        if not row.get("deleted")
    ]
    out.sort(key=lambda row: row["material_id"])
    return out


def _expected_raw_fingerprint(raw_dir: Path, filename: str, sha256: str, size: int) -> str:
    try:
        existing = material_manifest.source_files(raw_dir, digest=True)
    except Exception:
        existing = []
    records = [row for row in existing if str(row.get("path")) != filename]
    records.append({"path": filename, "size": int(size), "sha256": sha256})
    records.sort(key=lambda row: str(row.get("path")))
    return material_manifest.fingerprint(records)


def _public_material(subject_id: str, material_id: str) -> dict | None:
    try:
        row, _revision, _legacy = material_catalog.find_material(subject_id, material_id)
        return material_catalog.public_material(row)
    except WorkbenchError:
        return None


def _import_state_for_material(material: Mapping[str, Any] | None) -> str:
    if material is None:
        return "not_imported"
    if material.get("deleted"):
        return "stale"
    return {
        "indexed": "indexed",
        "queued": "queued",
        "indexing": "indexing",
        "failed": "failed",
        "stale": "stale",
        "empty": "stale",
        "not_indexed": "saved",
    }.get(str(material.get("index_state") or ""), "saved")


def _current_job_for_material(subject_id: str, material_id: str) -> dict | None:
    jobs = [
        row
        for row in workbench_jobs.list_job_records(subject_id, kind="retrieval_index")
        if material_id in [str(item.get("material_id")) for item in row.get("source_set") or []]
    ]
    jobs.sort(key=workbench_jobs.job_sort_key, reverse=True)
    return jobs[0] if jobs else None


def _study_job_for_import(subject_id: str, lecture_id: str, material_id: str, *, material_ids: Sequence[str] | None = None) -> dict | None:
    current = {str(row["material_id"]): row for row in material_catalog.effective_materials(subject_id)[0] if not row.get("deleted")}
    jobs = workbench_jobs.list_job_records(subject_id, kind="study_index")
    for job in jobs:
        metadata = job.get("metadata") if isinstance(job.get("metadata"), dict) else {}
        if (
            str(metadata.get("dependency_lecture_id") or "") == lecture_id
            and str(metadata.get("dependency_material_id") or "") == material_id
        ):
            sources = job.get("source_set") or []
            if material_ids is not None and {str(row.get("material_id")) for row in sources} != set(material_ids):
                continue
            if not any(row.get("material_id") == material_id for row in sources):
                continue
            if any(str((current.get(str(row.get("material_id"))) or {}).get("revision") or "") != str(row.get("material_revision") or "") for row in sources):
                continue
            return job_view(job)
    return None


def _already_imported_response(
    subject_id: str,
    *,
    material: Mapping[str, Any],
    catalog_revision: str,
    duplicate: bool,
    study_job: Mapping[str, Any] | None = None,
) -> dict:
    job = _current_job_for_material(subject_id, str(material["material_id"]))
    view = job_view(job) if job else None
    attached = study_job or _study_job_for_import(
        subject_id,
        str(material.get("lecture_id") or ""),
        str(material["material_id"]),
    )
    return {
        "material": material_catalog.public_material(material),
        "import_state": _import_state_for_material(material),
        "retrieval_job": view,
        "catalog_revision": catalog_revision,
        "study_job": dict(attached) if attached else None,
        "duplicate": duplicate,
    }


def _normalize_study_selection(
    subject_id: str, selection: Mapping[str, Any] | None, *, new_material_id: str | None = None
) -> tuple[bool, list[str]]:
    if selection is None:
        return False, []
    if not isinstance(selection, Mapping) or set(selection) - {"enabled", "association_material_ids"}:
        raise WorkbenchError(WorkbenchCode.INVALID_INPUT, detail="学习构建选项字段非法")
    enabled = selection.get("enabled", False)
    if not isinstance(enabled, bool):
        raise WorkbenchError(WorkbenchCode.INVALID_INPUT, detail="学习构建 enabled 必须是布尔值")
    raw_ids = selection.get("association_material_ids", [])
    if not isinstance(raw_ids, list) or len(raw_ids) > 100:
        raise WorkbenchError(WorkbenchCode.INVALID_INPUT, detail="关联材料范围必须是有界数组")
    ids: list[str] = []
    for raw in raw_ids:
        if not isinstance(raw, str) or not raw:
            raise WorkbenchError(WorkbenchCode.INVALID_INPUT, detail="关联材料 id 非法")
        if raw not in ids:
            ids.append(raw)
    if not enabled:
        return False, []
    # The scope is explicit: only requested materials plus the newly confirmed
    # lecture. An empty list does not silently mean "analyze the whole library".
    if new_material_id:
        existing = {
            str(row.get("material_id"))
            for row in material_catalog.effective_materials(subject_id)[0]
            if not row.get("deleted")
        }
        if any(item not in existing for item in ids):
            raise WorkbenchError(WorkbenchCode.MATERIAL_NOT_FOUND)
        if new_material_id not in ids:
            ids.append(new_material_id)
    elif ids:
        existing = {
            str(row.get("material_id"))
            for row in material_catalog.effective_materials(subject_id)[0]
            if not row.get("deleted")
        }
        if any(item not in existing for item in ids):
            raise WorkbenchError(WorkbenchCode.MATERIAL_NOT_FOUND)
    return True, ids


def _queue_study_for_import(
    subject_id: str,
    *,
    lecture_id: str,
    material_id: str,
    association_material_ids: Sequence[str],
    retrieval_job_id: str,
    background_tasks: Any,
) -> dict:
    from deeptutor.subjects import study_index

    status = study_index.get_status(subject_id)
    return study_index.create_build_job(
        subject_id,
        material_ids=list(association_material_ids),
        expected_revision=str(status["revision"]),
        request_id=str(uuid.uuid4()),
        background_tasks=background_tasks,
        mode="build",
        dependency_job_id=retrieval_job_id,
        dependency_lecture_id=lecture_id,
        dependency_material_id=material_id,
    )


def _ensure_study_job(
    subject_id: str,
    *,
    lecture_id: str,
    material_id: str,
    selection_ids: Sequence[str],
    retrieval_job_id: str,
    background_tasks: Any,
) -> tuple[dict | None, str | None]:
    _enabled, ids = _normalize_study_selection(
        subject_id,
        {"enabled": True, "association_material_ids": list(selection_ids)},
        new_material_id=material_id,
    )
    existing = _study_job_for_import(subject_id, lecture_id, material_id, material_ids=ids)
    if existing is not None:
        return existing, None
    try:
        result = _queue_study_for_import(
            subject_id,
            lecture_id=lecture_id,
            material_id=material_id,
            association_material_ids=ids,
            retrieval_job_id=retrieval_job_id,
            background_tasks=background_tasks,
        )
    except Exception:
        logger.warning("Could not queue classroom study job", exc_info=True)
        return None, "课堂讲义已保存，但学习索引任务未能排队；可稍后在知识库中重试。"
    return result.get("job"), None


def resume_import_study(subject_id: str, parent: Mapping[str, Any]) -> dict | None:
    """Recover the explicit import intent, even if no child was queued yet."""
    meta = parent.get("metadata") or {}
    intent = meta.get("study_request") or {}
    if parent.get('kind') != 'retrieval_index' or meta.get('intent') != 'manual_index_build' or not intent.get('enabled'):
        return None
    material_id = str(intent.get("material_id") or "")
    sources = parent.get("source_set") or []
    expected = next((row for row in sources if row.get("material_id") == material_id), {})
    current, _, _ = material_catalog.find_material(subject_id, material_id)
    if current.get("deleted") or current.get("revision") != expected.get("material_revision"):
        return None
    if current.get("import_clean_revision") != meta.get("clean_revision"):
        return None
    job, _error = _ensure_study_job(
        subject_id, lecture_id=str(meta.get("lecture_id") or ""), material_id=material_id,
        selection_ids=list(intent.get("association_material_ids") or []),
        retrieval_job_id=str(parent["job_id"]), background_tasks=None,
    )
    return job


def import_clean_lecture(
    subject_id: str,
    *,
    lecture_id: str,
    raw_revision: str,
    clean_revision: str,
    confirm_teaching_content: bool,
    expected_revision: str,
    request_id: str,
    background_tasks: Any,
    study_selection: Mapping[str, Any] | None = None,
    index_mode: str | None = None,
    index_block_ids: list[str] | None = None,
) -> dict:
    if confirm_teaching_content is not True:
        raise WorkbenchError(WorkbenchCode.INVALID_INPUT, detail="导入前必须确认本次授课内容")
    request_id = require_uuid4(request_id)
    expected_revision = require_revision(expected_revision)
    requested_study, requested_study_ids = _normalize_study_selection(subject_id, study_selection)
    state = lectures._read_state(subject_id)
    if state is None:
        raise WorkbenchError(WorkbenchCode.LECTURE_NOT_FOUND)
    row = next((item for item in state["lectures"] if item.get("lecture_id") == lecture_id), None)
    if row is None:
        raise WorkbenchError(WorkbenchCode.LECTURE_NOT_FOUND)
    # Read the immutable clean revision before the revision check so a replay of
    # a successfully committed import can return its receipt even though
    # ``mark_import_committed`` advanced the lecture revision.
    # Replay uses the immutable requested version even if a newer draft/raw
    # version has since become current. Only new operations require currency.
    clean_record = lectures.get_clean_record(subject_id, lecture_id, clean_revision)
    clean_text = str(clean_record["text"])
    projection = None
    if index_mode is not None:
        from deeptutor.subjects import lecture_projection
        clean_text, projection = lecture_projection.build(subject_id, lecture_id, clean_revision, mode=index_mode, selected_block_ids=index_block_ids)
    encoded = clean_text.encode("utf-8")
    sha = hashlib.sha256(encoded).hexdigest()
    size = len(encoded)
    digest = material_catalog.request_digest(
        "lecture_import",
        {
            "lecture_id": lecture_id,
            "raw_revision": raw_revision,
            "clean_revision": clean_revision,
            "expected_revision": expected_revision,
            "text_sha256": sha,
            "projection_signature": projection["signature"] if projection else None,
            "study_index": {
                "enabled": requested_study,
                "association_material_ids": requested_study_ids,
            },
        },
    )
    prior = material_catalog.lookup_request(subject_id, request_id, digest)
    if prior is not None:
        return {**prior, "duplicate": True, "job": prior.get("retrieval_job")}
    # Legacy import fields remain readable; indexing now requires the separate
    # explicit build command and cannot be dispatched by an import/replay.
    requested_study = False
    if requested_study and workbench_jobs.active_llm_job(subject_id) is not None:
        raise WorkbenchError(WorkbenchCode.JOB_BUSY)
    _full_text, clean_record, lecture_row = lectures.clean_text_for_import(
        subject_id, lecture_id, clean_revision
    )
    if lecture_row.get("raw_revision") != raw_revision:
        raise WorkbenchError(WorkbenchCode.REVISION_CONFLICT)
    if row.get("revision") != expected_revision:
        raise WorkbenchError(WorkbenchCode.REVISION_CONFLICT)

    existing = lectures.find_import_material(subject_id, lecture_id)
    if (
        existing is not None
        and existing.get("import_clean_revision") == clean_revision
        and existing.get("import_raw_revision") == raw_revision
        and (existing.get("lecture_projection") or {}).get("signature") == (projection or {}).get("signature")
    ):
        catalog = material_catalog.read_catalog(subject_id)
        study_job = None
        study_error = None
        if requested_study:
            retrieval = _current_job_for_material(subject_id, str(existing["material_id"]))
            if retrieval is None:
                study_error = "该讲义尚无检索任务，无法建立学习索引；请先重试检索。"
            else:
                study_job, study_error = _ensure_study_job(
                    subject_id,
                    lecture_id=lecture_id,
                    material_id=str(existing["material_id"]),
                    selection_ids=requested_study_ids,
                    retrieval_job_id=str(retrieval["job_id"]),
                    background_tasks=background_tasks,
                )
        payload = _already_imported_response(
            subject_id,
            material=existing,
            catalog_revision=str((catalog or {}).get("revision") or ""),
            duplicate=True,
            study_job=study_job,
        )
        if study_error:
            payload["study_error"] = study_error
        with subject_operations.acquire_activity(subject_id, kind="lecture-import-receipt"):
            material_catalog.remember_request(subject_id, request_id, digest, payload)
        return payload

    lease = subject_operations.acquire_activity(subject_id, kind="lecture-import")
    job = None
    task_id = ""
    created_catalog = False
    try:
        _, current_revision, legacy = material_catalog.effective_materials(subject_id)
        if material_catalog.read_catalog(subject_id) is None:
            current_revision = material_catalog.initialize_if_missing(
                subject_id, expected_revision=current_revision
            )
            created_catalog = True
        catalog = material_catalog.read_catalog(subject_id)
        if catalog is None:  # pragma: no cover - just initialized
            raise WorkbenchError(WorkbenchCode.STORAGE_ERROR)
        catalog_revision = str(catalog["revision"])
        rows = _rows_for_kb(subject_id, KB_NAME)
        if existing is not None:
            material_id = str(existing["material_id"])
            planned_revision = new_revision("matrev_", [material_id, sha, clean_revision])
            if existing.get("import_clean_revision") == clean_revision and (existing.get("lecture_projection") or {}).get("signature") == (projection or {}).get("signature"):
                # Same source revision but a different request id: reuse the
                # existing material rather than create duplicate bytes.
                study_job = None
                study_error = None
                if requested_study:
                    retrieval = _current_job_for_material(subject_id, material_id)
                    if retrieval is None:
                        study_error = "该讲义尚无检索任务，无法建立学习索引；请先重试检索。"
                    else:
                        study_job, study_error = _ensure_study_job(
                            subject_id,
                            lecture_id=lecture_id,
                            material_id=material_id,
                            selection_ids=requested_study_ids,
                            retrieval_job_id=str(retrieval["job_id"]),
                            background_tasks=background_tasks,
                        )
                payload = _already_imported_response(
                    subject_id,
                    material=existing,
                    catalog_revision=catalog_revision,
                    duplicate=True,
                    study_job=study_job,
                )
                if study_error:
                    payload["study_error"] = study_error
                material_catalog.remember_request(subject_id, request_id, digest, payload)
                return payload
            filename = str(existing.get("filename") or cleaned_filename(str(lecture_row.get("title") or ""), lecture_id))
            expected_material_revision = str(existing["revision"])
        else:
            material_id = new_id("mat_")
            planned_revision = new_revision("matrev_", [material_id, sha, clean_revision])
            filename = cleaned_filename(str(lecture_row.get("title") or ""), lecture_id)
            expected_material_revision = None
        # The planned source set matches the catalog write done inside the
        # publication hook, including the new material revision.
        planned_rows = [dict(row) for row in rows if row.get("material_id") != material_id]
        planned_rows.append(
            {
                "material_id": material_id,
                "revision": planned_revision,
                "sha256": sha,
                "size_bytes": size,
                "kind": "lecture",
                "filename": filename,
                "deleted": False,
            }
        )
        source_set = _source_set(planned_rows)
        kb_dir, raw_dir = uploads.kb_paths(subject_id, KB_NAME)
        uploads.assert_kb_not_busy(kb_dir)
        expected_fp = _expected_raw_fingerprint(raw_dir, filename, sha, size)
        task_id = _task_id(KB_NAME)
        result = workbench_indexing.queue_job(
            subject_id,
            kind="document_prepare",
            kb_name=KB_NAME,
            source_revision=catalog_revision,
            source_set=[row for row in source_set if row['material_id']==material_id],
            task_id=task_id,
            materials_dir=str(uploads.materials_path(subject_id, STORAGE_TYPE, create=False)),
            expected_source_fingerprint=expected_fp,
            request_id=request_id,
            request_digest=digest,
            metadata={"intent": "prepare_only", "intent_version": 1,
                      "lecture_id": lecture_id, "clean_revision": clean_revision, "raw_revision": raw_revision,
                      "index_state": "not_built",
                      "study_request": {"enabled": False, "material_id": material_id, "association_material_ids": requested_study_ids}},
        )
        job = result["job"]
        job_id = str(job["job_id"])

        from deeptutor.api.routers.knowledge import KnowledgeBaseInitializer, ProgressTracker
        from deeptutor.knowledge.manager import KnowledgeBaseManager

        manager = KnowledgeBaseManager(base_dir=str(store.subject_kb_base_dir(subject_id)))
        base_dir = uploads.kb_base_path(subject_id)
        progress_tracker = ProgressTracker(KB_NAME, base_dir)
        progress_tracker.task_id = task_id
        initializer = KnowledgeBaseInitializer(
            kb_name=KB_NAME,
            base_dir=str(base_dir),
            progress_tracker=progress_tracker,
            rag_provider="llamaindex",
        )

        def prepare_kb(new_kb: bool) -> None:
            with json_store.json_transaction(store.subject_dir(subject_id)):
                if new_kb:
                    initializer.create_directory_structure()
                manager.update_kb_status(
                    name=KB_NAME,
                    status="initializing" if new_kb else "rebuilding",
                    progress={
                        "stage": "initializing" if new_kb else "reindexing",
                        "message": "正在准备课堂讲义，索引需手动建立。",
                        "percent": 0,
                        "task_id": task_id,
                    },
                )

        def write_record(documents: int) -> None:
            previous = store.get_knowledge_record(subject_id, KB_NAME)
            record: dict = {
                "kb_name": KB_NAME,
                "type": "lecture",
                "documents": documents,
            }
            if previous is None:
                record["kb_id"] = store.new_kb_id()
                record["created_at"] = (manager.get_kb_entry(KB_NAME) or {}).get("created_at")
            store.upsert_knowledge_record(subject_id, record)

        def register_task(_new_kb: bool) -> None:
            material_mutations._schedule_worker(background_tasks, subject_id, job_id)

        def commit_catalog(_result: uploads.CommitResult) -> None:
            # Serialize the final source check with classroom edits. An edit
            # during staging must roll back publication, not import old text.
            with json_store.json_transaction(store.subject_dir(subject_id)):
                current = lectures._read_state(subject_id)
                current_row = next((item for item in (current or {}).get("lectures", []) if item.get("lecture_id") == lecture_id), {})
                if (
                    current_row.get("revision") != expected_revision
                    or current_row.get("raw_revision") != raw_revision
                    or current_row.get("clean_revision") != clean_revision
                ):
                    raise WorkbenchError(WorkbenchCode.REVISION_CONFLICT)
                current_text, _clean, _row = lectures.clean_text_for_import(subject_id, lecture_id, clean_revision)
                if index_mode is not None:
                    current_text, checked_projection = lecture_projection.build(subject_id, lecture_id, clean_revision, mode=index_mode, selected_block_ids=index_block_ids)
                    if checked_projection["signature"] != projection["signature"]:
                        raise WorkbenchError(WorkbenchCode.SOURCE_CHANGED)
                if hashlib.sha256(current_text.encode("utf-8")).hexdigest() != sha:
                    raise WorkbenchError(WorkbenchCode.SOURCE_CHANGED)
                catalog_before = material_catalog.read_catalog(subject_id)
                request_path = material_catalog.requests_path(subject_id)
                requests_existed = request_path.exists()
                requests_before = material_catalog.read_requests(subject_id)
                try:
                    published = commit_validated_catalog()
                    material_catalog.remember_request(subject_id, request_id, digest, {
                        "material": material_catalog.public_material(published["material"]),
                        "import_state": "saved",
                        "retrieval_job": job_view(workbench_jobs.read_job(subject_id, job_id)),
                        "catalog_revision": published["catalog_revision"],
                        "duplicate": False,
                    })
                except BaseException:
                    if catalog_before is None:
                        material_catalog.catalog_path(subject_id).unlink(missing_ok=True)
                    else:
                        json_store.atomic_write_object(material_catalog.catalog_path(subject_id), catalog_before)
                    if requests_existed:
                        json_store.atomic_write_object(request_path, requests_before)
                    else:
                        request_path.unlink(missing_ok=True)
                    raise

        def commit_validated_catalog() -> dict:
            return material_catalog.commit_cleaned_lecture(
                subject_id,
                expected_revision=catalog_revision,
                filename=filename,
                sha256=sha,
                size_bytes=size,
                lecture_id=lecture_id,
                raw_revision=raw_revision,
                clean_revision=clean_revision,
                job_id=job_id,
                request_id=request_id,
                material_id=material_id,
                expected_material_revision=expected_material_revision,
                material_revision=planned_revision,
                lecture_projection=projection,
                origin_material_id=str(existing.get("origin_material_id")) if existing and existing.get("origin_material_id") else None,
            )

        entry = uploads.BatchFile(
            upload=None,
            original=filename,
            name=filename,
            extension=".txt",
            mime="text/plain",
        )
        plan = uploads.UploadPlan(
            operation="index",
            kb_type=STORAGE_TYPE,
            kb_name=KB_NAME,
            files=(entry,),
        )
        with uploads.staging_root(subject_id) as staging:
            staged_path = Path(staging) / filename
            with staged_path.open("xb") as handle:
                handle.write(encoded)
                handle.flush()
                import os

                os.fsync(handle.fileno())
            staged = [uploads.Staged(entry=entry, path=staged_path, size=size, sha256=sha)]
            committed = uploads.commit_documents(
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
        material_row, _cat_rev, _legacy = material_catalog.find_material(subject_id, material_id)
        try:
            lectures.mark_import_committed(
                subject_id,
                lecture_id,
                material_id=material_id,
                raw_revision=raw_revision,
                clean_revision=clean_revision,
                job_id=job_id,
            )
        except Exception:
            # Catalog/source facts are authoritative and the projection can
            # recover the imported material by lecture_id.
            logger.warning("Could not persist lecture import pointer", exc_info=True)
        final_catalog = material_catalog.read_catalog(subject_id)
        study_job = None
        study_error = None
        if requested_study:
            study_job, study_error = _ensure_study_job(
                subject_id,
                lecture_id=lecture_id,
                material_id=material_id,
                selection_ids=requested_study_ids,
                retrieval_job_id=job_id,
                background_tasks=background_tasks,
            )
        payload = {
            "material": material_catalog.public_material(material_row),
            "import_state": "saved",
            "retrieval_job": job_view(workbench_jobs.read_job(subject_id, job_id)),
            "catalog_revision": str((final_catalog or {}).get("revision") or committed.task_id or ""),
            "job": job_view(workbench_jobs.read_job(subject_id, job_id)),
            "study_job": study_job,
            "duplicate": False,
        }
        if study_error:
            payload["study_error"] = study_error
        # The first replay receipt was committed with the catalog. Enriching it
        # with the durable study job keeps a later replay from silently dropping
        # the explicitly selected learning build.
        try:
            material_catalog.remember_request(subject_id, request_id, digest, payload)
        except Exception:
            logger.warning("Could not record study job on import receipt", exc_info=True)
        # The replay receipt was committed atomically with the catalog in the
        # C07 hook. Failure there rolls back the source publication as well.
        # The retrieval reservation and background worker now own the lease.
        lease.detach()
        return payload
    except BaseException as exc:
        if job is not None:
            try:
                stored = workbench_jobs.read_job(subject_id, str(job["job_id"]))
                if stored.get("status") == "queued":
                    workbench_jobs.complete_job(
                        subject_id,
                        str(job["job_id"]),
                        status="failed",
                        phase="publication_failed",
                        error_code="workbench_storage_error",
                        error_message="课堂讲义未发布，未开始索引。",
                    )
                kb_dir = uploads.kb_paths(subject_id, KB_NAME, create=False)[0]
                reservation = uploads.reservation_for(kb_dir) or {}
                if reservation.get("task_id") == stored.get("task_id"):
                    uploads.clear_reservation(kb_dir, task_id=str(stored.get("task_id") or ""), release_lease=False)
                if task_id:
                    uploads.discard_task_metadata(task_id, reason="课堂讲义未发布。")
            except Exception:
                logger.warning("Import cleanup failed", exc_info=True)
        if isinstance(exc, (WorkbenchError, SubjectOperationError)):
            raise
        raise WorkbenchError(WorkbenchCode.STORAGE_ERROR, cause=exc) from exc
    finally:
        if not lease.detached:
            lease.release()


async def import_lecture_async(subject_id: str, **kwargs) -> dict:
    result = await material_mutations.run_request_operation(
        asyncio.to_thread(import_clean_lecture, subject_id, **kwargs)
    )
    result.pop("job", None)
    return result


__all__ = ["cleaned_filename", "import_clean_lecture", "import_lecture_async"]
