"""Retrieval-index worker plus completion verification for SUB-R1.

The worker wraps the existing C07/KB indexing code; it does not replace the
LlamaIndex pipeline.  A job is marked ``completed`` only after all of these
independent facts are true:

* the reserved source fingerprint still equals the published manifest;
* the index worker's terminal task status is ``completed``;
* ``subject_index_state.json`` is ``ready`` for the same fingerprint;
* the KB's published status is ``ready``.

A background function merely returning is never enough.
"""

from __future__ import annotations

import asyncio
import logging
from pathlib import Path
import threading
from typing import Any, Awaitable, Callable, Mapping, Sequence

from deeptutor.subjects import (
    json_store,
    material_catalog,
    material_manifest,
    material_text,
    source_preparation,
    store,
    subject_operations,
    uploads,
    workbench_jobs,
)
from deeptutor.subjects.learning import initial_publication, pipeline_runs
from deeptutor.subjects.workbench_contracts import coverage_view
from deeptutor.subjects.workbench_errors import WorkbenchCode, WorkbenchError

logger = logging.getLogger(__name__)


def _pipeline(action, *args, **kwargs) -> None:
    """Best-effort observability; the durable job remains the authority."""

    try:
        action(*args, **kwargs)
    except Exception:
        logger.warning("Could not update durable pipeline run", exc_info=True)

#: Test seam and the one call into the existing pipeline.
IndexRunner = Callable[[str, str, str], Awaitable[None]]


async def _default_index_runner(subject_id: str, kb_name: str, task_id: str) -> None:
    from deeptutor.api.routers.knowledge import run_reindex_task

    base_dir = uploads.kb_base_path(subject_id)
    await run_reindex_task(
        kb_name=kb_name,
        base_dir=str(base_dir),
        task_id=task_id,
        signature_hash="",
    )


_run_index: IndexRunner = _default_index_runner

#: Cancels are observed by the worker but never interrupt a provider call in a
#: way that lets a late write publish as if it were the current version.
_CANCELS: dict[str, threading.Event] = {}
_CANCELS_LOCK = threading.Lock()
_TASKS: set[asyncio.Task] = set()


def _event(subject_id: str, job_id: str) -> threading.Event:
    key = f"{subject_id}:{job_id}"
    with _CANCELS_LOCK:
        event = _CANCELS.get(key)
        if event is None:
            event = threading.Event()
            _CANCELS[key] = event
        return event


def cancel_event_for_tests(subject_id: str, job_id: str) -> threading.Event:
    return _event(subject_id, job_id)


def _cleanup_event(subject_id: str, job_id: str) -> None:
    with _CANCELS_LOCK:
        _CANCELS.pop(f"{subject_id}:{job_id}", None)


def _expected_fingerprint(files: Sequence[Mapping[str, Any]]) -> str:
    records = [
        {"path": str(item["filename"]), "size": int(item["size"]), "sha256": str(item["sha256"])}
        for item in files
    ]
    return material_manifest.fingerprint(records)


def queue_fingerprint(files: Sequence[Mapping[str, Any]]) -> str:
    return _expected_fingerprint(files)


def _task_status(task_id: str) -> str:
    try:
        from deeptutor.api.utils.task_id_manager import TaskIDManager

        metadata = TaskIDManager.get_instance().get_task_metadata(task_id) or {}
        return str(metadata.get("status") or "")
    except Exception:
        return ""


def _trusted_task_error_code(task_id: str) -> str:
    """Read only the internal stable code, never the task's raw error text."""
    try:
        from deeptutor.api.utils.task_id_manager import TaskIDManager

        metadata = TaskIDManager.get_instance().get_task_metadata(task_id) or {}
        value = metadata.get("error_code")
        return value if isinstance(value, str) else ""
    except Exception:
        return ""


def _trusted_kb_error_code(subject_id: str, kb_name: str) -> str:
    try:
        status = uploads.read_kb_status(uploads.kb_base_path(subject_id), kb_name) or {}
        progress = status.get("progress") if isinstance(status.get("progress"), dict) else {}
        value = progress.get("error_code")
        return value if isinstance(value, str) else ""
    except Exception:
        return ""


def _failure_code(
    subject_id: str | None = None,
    kb_name: str | None = None,
    task_id: str | None = None,
    *,
    verified: bool = True,
    exc: BaseException | None = None,
) -> tuple[str, str]:
    """Resolve an actionable, fixed public category.

    A runner can log an exception and merely return; in that case the trusted
    task/KB status carries a stable ``error_code``. If none exists and the
    artifacts failed verification, the truthful category is artifact validation,
    not "check your embedding model". Exception text, URLs and headers are never
    consulted.
    """
    from deeptutor.subjects.learning.budget_ledger import BudgetError
    if isinstance(exc, BudgetError):
        return "workbench_budget_exhausted", "检索处理预算已用尽，请检查处理详情后重试。"
    from deeptutor.subjects.workbench_errors import failure_message

    trusted = ""
    if task_id:
        trusted = _trusted_task_error_code(task_id)
    if not trusted and subject_id and kb_name:
        trusted = _trusted_kb_error_code(subject_id, kb_name)
    if not trusted and exc is None and not verified:
        trusted = "artifact_invalid"
    code, message, _retryable = failure_message(exc, task_error_code=trusted)
    return code, message


def _embedding_hash() -> str | None:
    from deeptutor.services.rag.embedding_signature import signature_from_embedding_config
    signature = signature_from_embedding_config()
    return signature.hash() if signature is not None else None


def _kb_file(subject_id: str, kb_name: str) -> Path:
    return uploads.kb_paths(subject_id, kb_name, create=False)[0]


def invalidate_current_index(
    subject_id: str,
    kb_name: str,
    *,
    reason: str,
    empty: bool = False,
    task_id: str | None = None,
    strict: bool = False,
) -> bool:
    """Invalidate the KB-wide proof; retain verified unaffected sources.

    The KB status leaves ``ready`` and the subject index state is rewritten as
    ``error`` for the *current* raw fingerprint. Source publication receipts
    continue to qualify unchanged material; changed or deleted sources are
    filtered at retrieval boundaries until an explicit rebuild. Index bytes
    remain available for historical references and rollback diagnostics.
    """
    try:
        kb_dir = _kb_file(subject_id, kb_name)
    except Exception:
        return False
    if not kb_dir.is_dir():
        return False
    with json_store.json_transaction(kb_dir):
        try:
            raw = kb_dir / "raw"
            files = material_manifest.source_files(raw)
        except Exception:
            files = []
        previous = material_manifest.load_index_state(kb_dir, subject_id=subject_id, kb_name=kb_name)
        last_ready = previous if previous and previous.get('status') == 'ready' else (previous or {}).get('last_ready')
        state = {
            **({'last_ready': last_ready} if last_ready else {}),
            "schema_version": material_manifest.INDEX_STATE_SCHEMA_VERSION,
            "subject_id": subject_id,
            "kb_name": kb_name,
            "status": "error",
            "fingerprint": material_manifest.fingerprint(files),
            "shape": material_manifest.shape(files),
            "documents": len(files),
            "task_id": task_id,
            "reason": str(reason)[:100],
            "updated_at": material_manifest.utc_now(),
        }
        current_text_digest = material_text.text_set_digest_for_kb(subject_id, kb_name)
        if current_text_digest:
            state["text_set_digest"] = current_text_digest
        try:
            material_manifest.save_index_state(kb_dir, state)
        except Exception as exc:
            logger.warning("Could not invalidate subject index state", exc_info=True)
            if strict:
                raise WorkbenchError(
                    WorkbenchCode.STORAGE_ERROR,
                    detail="could not publish index invalidation",
                    cause=exc,
                ) from exc
        try:
            from deeptutor.knowledge.manager import KnowledgeBaseManager

            manager = KnowledgeBaseManager(base_dir=str(uploads.kb_base_path(subject_id)))
            manager.update_kb_status(
                name=kb_name,
                status="empty" if empty else "error",
                progress={
                    "stage": "empty" if empty else "error",
                    "message": ("资料解析内容已更新，请重建检索索引。" if reason == "source_text_changed"
                                else ("资料已删除，旧索引不可检索。" if not empty else "知识库已无材料。")),
                    "percent": 0,
                    "reason": str(reason)[:100],
                    "task_id": task_id,
                },
            )
        except Exception:
            # The strict index-state marker already blocks retrieval even if the
            # KB banner write fails.
            logger.warning("Could not mark KB non-ready after invalidation", exc_info=True)
    return True


def active_parser_signature() -> str | None:
    """The active parser's signature, without parsing a document."""
    try:
        from deeptutor.services.parsing.engines.factory import get_parser
        from deeptutor.services.parsing.service import ParseService

        service = ParseService()
        parser = get_parser(service.active_engine())
        return str(parser.signature(parser.resolve_config()).hash())
    except Exception:
        return None


def _stamp_parser_signature(kb_dir: Path, subject_id: str, kb_name: str) -> None:
    signature = active_parser_signature()
    if not signature:
        return
    try:
        state = material_manifest.load_index_state(kb_dir, subject_id=subject_id, kb_name=kb_name)
        if state is None or state.get("status") != "ready":
            return
        state["parser_signature"] = signature
        from deeptutor.subjects.material_reader import _current_storage
        storage = _current_storage(kb_dir)
        if storage is not None:
            state["storage_version"] = storage.relative_to(kb_dir).as_posix()
        material_manifest.save_index_state(kb_dir, state)
    except Exception:
        logger.warning("Could not stamp parser signature on index state", exc_info=True)


def validate_index_artifacts(kb_dir: Path) -> bool:
    """Require real, readable node/index/vector artifacts, not just ready flags."""
    import json

    from deeptutor.services.rag.pipelines.llamaindex import storage as index_storage
    from deeptutor.subjects.material_reader import _current_storage
    storage = _current_storage(kb_dir)
    if storage is None:
        return False
    try:
        for filename, field in (("docstore.json", "docstore/data"), ("index_store.json", "index_store/data")):
            path = json_store.confined(kb_dir, storage / filename)
            data = json.loads(path.read_text(encoding="utf-8"))
            if not isinstance(data, dict) or not isinstance(data.get(field), dict) or not data[field]:
                return False
        vector_path = json_store.confined(kb_dir, storage / "default__vector_store.json")
        if not vector_path.is_file() or vector_path.stat().st_size == 0:
            return False
        with vector_path.open("rb") as handle:
            is_json = handle.read(1) == b"{"
        if is_json:
            data = json.loads(vector_path.read_text(encoding="utf-8"))
            vectors = data.get("embedding_dict") or (data.get("data") or {}).get("embedding_dict")
            if not isinstance(vectors, dict) or not vectors:
                return False
        else:
            from deeptutor.services.rag.pipelines.llamaindex.vector_store import faiss_read_index
            index = faiss_read_index(vector_path)
            if index.ntotal <= 0:
                return False
        index_storage.validate_storage_embeddings(storage)
        return True
    except Exception:
        return False


def can_reuse_current_index(subject_id: str, kb_name: str, *, expected_fingerprint: str) -> bool:
    """True only when source *and* embedding version prove a reusable index."""
    try:
        kb_dir = _kb_file(subject_id, kb_name)
        if not kb_dir.is_dir():
            return False
        status = (uploads.read_kb_status(uploads.kb_base_path(subject_id), kb_name) or {}).get("status")
        if status != "ready":
            return False
        state = material_manifest.load_index_state(kb_dir, subject_id=subject_id, kb_name=kb_name)
        if state is None or state.get("status") != "ready":
            return False
        raw = kb_dir / "raw"
        current = material_manifest.fingerprint(material_manifest.source_files(raw))
        if current != expected_fingerprint or state.get("fingerprint") != current:
            return False
        current_text = material_text.text_set_digest_for_kb(subject_id, kb_name)
        if state.get("text_set_digest"):
            if not current_text or state.get("text_set_digest") != current_text:
                return False
        elif material_text.kb_has_user_edits(subject_id, kb_name):
            # Legacy proof without a text digest is compatible only while the
            # material still has no user revision.
            return False
        from deeptutor.services.rag.embedding_signature import signature_from_embedding_config
        from deeptutor.services.rag.index_versioning import find_matching_version

        signature = signature_from_embedding_config()
        if signature is None:
            return False
        version = find_matching_version(kb_dir, signature)
        if not version or version.get("layout") != "flat":
            return False
        storage = Path(str(version.get("storage_path") or version.get("version_path") or ""))
        if not storage.is_dir() or not (storage / "docstore.json").is_file():
            return False
        parser_signature = active_parser_signature()
        if not parser_signature or state.get("parser_signature") != parser_signature:
            # Old state files (and any state missing the parser identity) are
            # not eligible for NOOP.  "Same embedding version" alone is never
            # proof that the current parser output was the one indexed.
            return False
        return state.get("storage_version") == storage.relative_to(kb_dir).as_posix() and validate_index_artifacts(kb_dir)
    except Exception:
        return False


def _prepare_scope(
    subject_id: str,
    job: Mapping[str, Any],
    automatic: Sequence[Mapping[str, Any]],
) -> tuple[list[Mapping[str, Any]], str]:
    """Only the upload batch is authorized for first recognition.

    ``source_set`` can include older KB materials. Those stay readable and are
    not re-parsed, re-evaluated or repaired merely because another file was
    uploaded. A job without pipeline batch metadata retains the historical
    "missing readable artifact" preparation path.
    """

    job_meta = job.get("metadata") if isinstance(job.get("metadata"), Mapping) else {}
    batch_ids = {
        str(value) for value in (job_meta.get("pipeline_material_ids") or [])
        if isinstance(value, str) and value
    }
    if batch_ids:
        # Already-textual sources are their own public artifact. They need no
        # document_parse stage even in a fresh upload batch.
        textual = {".txt", ".md", ".markdown"}
        return (
            [
                row for row in automatic
                if str(row.get("material_id") or "") in batch_ids
                and Path(str(row.get("filename") or "")).suffix.lower() not in textual
            ],
            "upload",
        )
    return (
        [row for row in automatic if source_preparation.needs_preparation(subject_id, row)],
        "explicit",
    )


def _material_ids(job: Mapping[str, Any]) -> list[str]:
    return [str(item["material_id"]) for item in job.get("source_set") or []]


def _finish(
    subject_id: str,
    job_id: str,
    *,
    status: str,
    phase: str,
    error_code: str | None = None,
    error_message: str | None = None,
) -> None:
    job = workbench_jobs.read_job(subject_id, job_id)
    if job.get("cancel_requested") and status == "completed":
        status = "cancelled"
        phase = "cancelled"
    retryable = status in ("failed", "interrupted", "cancelled")
    if error_code and status == "failed":
        try:
            from deeptutor.subjects.workbench_errors import failure_spec

            _code, spec = failure_spec(None, task_error_code=error_code)
            retryable = spec.retryable
        except Exception:
            pass
    workbench_jobs.complete_job(
        subject_id,
        job_id,
        status=status,
        phase=phase,
        error_code=error_code,
        error_message=error_message,
        retryable=retryable,
    )
    try:
        state = "indexed" if status == "completed" else ("stale" if status == "cancelled" else "failed")
        material_catalog.mark_job_state(
            subject_id,
            job_id=job_id,
            kb_name=str(job.get("kb_name") or ""),
            state=state,
            material_ids=_material_ids(job),
        )
    except Exception:
        logger.warning("Could not project job state into material catalog", exc_info=True)




def _finish_prepare(
    subject_id: str,
    job_id: str,
    *,
    kb_name: str,
    task_id: str,
    prepared_rows: list[Mapping[str, Any]],
) -> None:
    """Complete a prepare-only job without publishing a retrieval generation."""
    from deeptutor.subjects import material_manifest

    kb_dir = _kb_file(subject_id, kb_name)
    old_generation = False
    try:
        state = material_manifest.load_index_state(kb_dir, subject_id=subject_id, kb_name=kb_name)
        old_generation = bool(state and state.get("status") == "ready")
    except Exception:
        old_generation = False
    index_state = "needs_update" if old_generation else "not_built"
    workbench_jobs.update_job(
        subject_id,
        job_id,
        mutate=lambda record: {
            **record,
            "metadata": {
                **record.get("metadata", {}),
                "index_state": index_state,
                "prepare_completed": True,
                "prepare_results": [
                    {"material_id": row.get("material_id"), "state": row.get("state"),
                     "quality": row.get("quality"), "reason": row.get("reason")}
                    for row in prepared_rows if isinstance(row, Mapping)
                ],
            },
        },
    )
    _job_for_coverage = workbench_jobs.read_job(subject_id, job_id)
    _total = len(_material_ids(_job_for_coverage)) or len(prepared_rows)
    _failed = sum(1 for row in prepared_rows if row.get("state") in {"failed", "unsupported"})
    workbench_jobs.complete_job(
        subject_id, job_id, status="completed", phase="prepared",
        coverage=coverage_view(total=_total, successful=max(0, _total - _failed), failed=_failed),
    )
    try:
        material_catalog.mark_job_state(
            subject_id, job_id=job_id, kb_name=kb_name,
            state="stale" if old_generation else "not_indexed",
            material_ids=_material_ids(workbench_jobs.read_job(subject_id, job_id)),
        )
    except Exception:
        logger.warning("Could not project prepare state", exc_info=True)
    try:
        reservation = uploads.reservation_for(kb_dir) or {}
        if str(reservation.get("task_id") or "") == task_id:
            uploads.clear_reservation(kb_dir, task_id=task_id)
        uploads.discard_task_metadata(task_id, reason="资料已识别，等待手动建立索引。")
    except Exception:
        logger.warning("Could not release prepare reservation", exc_info=True)
    _cleanup_event(subject_id, job_id)


async def run_index_job(subject_id: str, job_id: str) -> None:
    """Claim and execute one queued job; a stale/replayed call is a no-op."""
    try:
        job = workbench_jobs.claim_job(subject_id, job_id)
    except WorkbenchError:
        # A queued job cancelled before its worker got the claim is terminal,
        # but its C07 reservation still needs to be released exactly once.
        try:
            existing = workbench_jobs.read_job(subject_id, job_id)
        except WorkbenchError:
            return
        if existing.get("status") == "cancelled":
            try:
                kb_dir = _kb_file(subject_id, str(existing.get("kb_name") or ""))
                reservation = uploads.reservation_for(kb_dir) or {}
                if str(reservation.get("task_id") or "") == str(existing.get("task_id") or ""):
                    uploads.clear_reservation(kb_dir, task_id=str(existing.get("task_id") or ""))
                uploads.discard_task_metadata(
                    str(existing.get("task_id") or ""), reason="索引任务已取消。"
                )
            except Exception:
                logger.warning("Could not release cancelled reservation", exc_info=True)
        _cleanup_event(subject_id, job_id)
        return
    if job.get("status") == "cancelled":
        # A queued job cancelled before its worker started still owns the C07
        # reservation and subject lease.  Release only our task's reservation;
        # a newer reservation must never be cleared by this late callback.
        try:
            kb_dir = _kb_file(subject_id, str(job.get("kb_name") or ""))
            reservation = uploads.reservation_for(kb_dir) or {}
            if str(reservation.get("task_id") or "") == str(job.get("task_id") or ""):
                uploads.clear_reservation(kb_dir, task_id=str(job.get("task_id") or ""))
            uploads.discard_task_metadata(str(job.get("task_id") or ""), reason="索引任务已取消。")
            invalidate_current_index(
                subject_id,
                str(job.get("kb_name") or ""),
                reason="job_cancelled",
                task_id=str(job.get("task_id") or ""),
            )
            material_catalog.mark_job_state(
                subject_id,
                job_id=job_id,
                kb_name=str(job.get("kb_name") or ""),
                state="stale",
                material_ids=_material_ids(job),
            )
        except Exception:
            logger.warning("Could not release cancelled workbench reservation", exc_info=True)
        _cleanup_event(subject_id, job_id)
        return
    event = _event(subject_id, job_id)
    kb_name = str(job.get("kb_name") or "")
    task_id = str(job.get("task_id") or "")
    expected = str(job.get("expected_source_fingerprint") or "")
    owned = asyncio.current_task()
    if owned is not None:
        _TASKS.add(owned)
    _pipeline(pipeline_runs.job_started, subject_id, job_id)
    reservation_before = uploads.reservation_for(_kb_file(subject_id, kb_name)) or {}
    lease = reservation_before.get("lease") or subject_operations.acquire_activity(subject_id, kind="workbench-worker")
    index_operation = None
    from deeptutor.services.embedding.metering import request_meter_scope
    from deeptutor.subjects.learning.processing_meter import ProcessingMeter
    job_metadata = job.get("metadata") if isinstance(job.get("metadata"), Mapping) else {}
    authorized_budget = job_metadata.get("authorized_budget") if isinstance(job_metadata.get("authorized_budget"), Mapping) else None
    meter = ProcessingMeter(subject_id, job_id, event.is_set, budget=authorized_budget, ledger_id=job_metadata.get("budget_ledger_id"))
    meter_scope = request_meter_scope(meter)
    meter_scope.__enter__()
    try:
        if event.is_set():
            workbench_jobs.complete_job(
                subject_id, job_id, status="cancelled", phase="cancelled", retryable=True
            )
            return
        kb_dir = _kb_file(subject_id, kb_name)
        reservation = uploads.reservation_for(kb_dir) or {}
        if str(reservation.get("task_id") or "") != task_id:
            _finish(
                subject_id,
                job_id,
                status="failed",
                phase="source_unavailable",
                error_code="workbench_source_unavailable",
                error_message="索引源或任务预约已失效，请重新上传或重建索引。",
            )
            return
        workbench_jobs.update_job(
            subject_id,
            job_id,
            mutate=lambda record: {
                **record,
                "phase": "verifying_source",
                "progress": {**record.get("progress", {}), "processed": 0},
            },
        )
        gate = uploads.verify_reserved_sources(kb_dir, reservation)
        if not gate.get("ok"):
            _finish(
                subject_id,
                job_id,
                status="failed",
                phase="source_changed",
                error_code="workbench_source_changed",
                error_message="索引源已变化，未发布新索引。",
            )
            return
        workbench_jobs.update_job(
            subject_id,
            job_id,
            mutate=lambda record: {**record, "phase": "indexing"},
        )
        from deeptutor.subjects import source_preparation
        records = [
            row for row in material_catalog.effective_materials(subject_id, include_deleted=False)[0]
            if str(row.get("kb_name") or "") == kb_name
        ]
        from deeptutor.subjects import document_pairs
        pair_gate_ids = [str(row["material_id"]) for row in records]
        pair_gate = document_pairs.selection_fingerprint(subject_id, pair_gate_ids)
        automatic = [
            row for row in records
            if not material_text.resolve_material_text(subject_id, str(row["material_id"]), record=row)["user_edited"]
        ]
        image_extensions = source_preparation.IMAGE_EXTENSIONS
        if any(Path(str(row.get("filename") or "")).suffix.lower() in image_extensions for row in automatic):
            workbench_jobs.reserve_llm_for_job(subject_id, job_id)
        missing, operation = _prepare_scope(subject_id, job, automatic)
        if job_metadata.get('intent') == 'manual_index_build':
            missing = []
        from deeptutor.subjects import courseware_preparation
        managed_ids = set(job_metadata.get("courseware_material_ids") or []) if job.get("kind") == "document_prepare" else set()
        course_records = [row for row in records if row["material_id"] in managed_ids]
        strategy = job_metadata.get("courseware_strategy", "all_pages")
        if course_records:
            if not authorized_budget:
                from deeptutor.subjects import repair_plan
                count = 0
                for row in course_records:
                    try:
                        _, ref = await asyncio.to_thread(courseware_preparation.reference_pdf, subject_id, row)
                        count += ref["page_count"]
                    except Exception:
                        count += 1
                authorized_budget = repair_plan.default_budget(count, model_output_limit=4096)
                workbench_jobs.update_job(subject_id, job_id, mutate=lambda j: {
                    **j, "metadata": {**j["metadata"], "authorized_budget": authorized_budget}})
                meter.budget = authorized_budget
            if strategy == "all_pages":
                missing = [row for row in missing if row["material_id"] not in managed_ids]
        prepared_rows: list[Mapping[str, Any]] = []
        if missing:
            prepared = await source_preparation.prepare_materials(
                subject_id,
                [str(row["material_id"]) for row in missing],
                cancel=event.is_set,
                operation=operation,
            )
            prepared_rows = list(prepared.get("rows") or [])
            if prepared.get("cancelled") or event.is_set():
                workbench_jobs.complete_job(subject_id, job_id, status="cancelled", phase="cancelled")
                return
            if workbench_jobs.read_job(subject_id, job_id).get("cancel_requested"):
                workbench_jobs.complete_job(subject_id, job_id, status="cancelled", phase="cancelled")
                return
        from deeptutor.subjects import document_auto_repair

        legacy_rows = [r for r in prepared_rows if r["material_id"] not in managed_ids]
        if legacy_rows or document_auto_repair._read_plan(subject_id, job_id) is not None:
            # A built-in parse may make no metered calls before its OCR child.
            # Attach the shared ledger to its owner so finally closes it and
            # publishes usage even if review stops the parent before embedding.
            if (job.get("metadata") or {}).get("authorized_budget"):
                meter._ledger()
            await document_auto_repair.run_legacy_round(subject_id, job_id, legacy_rows)
            if job.get('kind') == 'document_prepare' and document_auto_repair._read_plan(subject_id, job_id):
                meter._ledger()
        else:
            dto = (workbench_jobs.read_job(subject_id, job_id).get("metadata") or {}).get("auto_repair")
            if isinstance(dto, Mapping) and dto.get("status") == "not_started":
                document_auto_repair._write_parent(subject_id, job_id, {**dto, "status": "skipped", "reason": "no_new_recognition"})
        if workbench_jobs.read_job(subject_id, job_id).get("cancel_requested"):
            workbench_jobs.complete_job(subject_id, job_id, status="cancelled", phase="cancelled")
            return
        if course_records:
            prepared_rows = list(legacy_rows)
            summaries = []
            deferred = []
            for record in course_records:
                try:
                    row = await courseware_preparation.run_material(
                        subject_id, record, ledger=meter._ledger(), job_id=job_id, strategy=strategy, deferred=deferred,
                        enabled=(job_metadata.get("auto_repair") or {}).get("enabled", True), cancel=event.is_set,
                        authorized_model_ref=(job_metadata.get("auto_repair") or {}).get("model_ref"),
                        shared_figure_review=record["material_id"] in (job_metadata.get("teaching_figure_material_ids") or []),
                    )
                except Exception as exc:
                    logger.exception("Courseware preparation failed for %s", record["material_id"])
                    row = {"material_id": record["material_id"], "state": "failed", "quality": "unavailable",
                           "reason": getattr(exc, "code", None) or "courseware_preparation_failed"}
                summaries.append(row)
                prepared_rows.append(row)
            await courseware_preparation.finish_deferred(deferred)
            courseware_preparation.record_round(subject_id, job_id, summaries, update_reading_status=not legacy_rows)
            if event.is_set() or workbench_jobs.read_job(subject_id, job_id).get("cancel_requested"):
                workbench_jobs.complete_job(subject_id, job_id, status="cancelled", phase="cancelled")
                return
        _pipeline(
            pipeline_runs.preparation_finished,
            subject_id,
            job_id,
            prepared_rows,
        )
        pipeline_context = pipeline_runs.context_from_job(job)
        if pipeline_context is not None:
            publication = initial_publication.publish_after_preparation(
                subject_id,
                [mid for mid in pipeline_context.material_ids if mid not in managed_ids],
                job_id=job_id,
                auto_publish=pipeline_context.auto_publish,
                cancel=event.is_set,
            )
            _pipeline(
                pipeline_runs.publication_finished,
                subject_id,
                job_id,
                publication,
            )
            if job.get('kind') != 'document_prepare' and not publication.get("text_revisions") and publication.get("status") in {
                "failed",
                "blocked_configuration",
                "awaiting_review",
            }:
                review = publication.get("status") == "awaiting_review"
                code = (
                    "workbench_document_review_required"
                    if review
                    else "workbench_document_blocked"
                    if publication.get("status") == "blocked_configuration"
                    else "workbench_publication_failed"
                )
                message = (
                    "材料尚未达到自动发布条件，请在材料详情中复核后重试。"
                    if review
                    else "材料解析能力不足或发布失败，未建立可检索内容。"
                )
                workbench_jobs.complete_job(
                    subject_id,
                    job_id,
                    status="failed",
                    phase="awaiting_review" if review else "publication_failed",
                    error_code=code,
                    error_message=message,
                )
                return
        if job.get("kind") == "document_prepare":
            from deeptutor.subjects import teaching_figure_review as figure_review
            new_ids = set(job_metadata.get("teaching_figure_material_ids") or ())
            for record in records:
                if record["material_id"] not in new_ids or Path(record["filename"]).suffix.lower() not in figure_review.SUPPORTED:
                    continue
                if event.is_set():
                    break
                policy = job_metadata.get("auto_repair") or {}
                try:
                    figure_review.start(subject_id, record, run_id=job_id, ledger_id=meter.ledger_id,
                                        enabled=bool(policy.get("enabled")), model_ref=policy.get("model_ref"),
                                        models=job_metadata.get("teaching_figure_models"))
                    await figure_review.execute(subject_id, record, ledger=meter._ledger() if policy.get("enabled") else None,
                                                cancelled=event.is_set)
                except Exception:
                    logger.exception("Could not prepare teaching figures for %s", record["material_id"])
            _finish_prepare(subject_id, job_id, kb_name=kb_name, task_id=task_id,
                            prepared_rows=prepared_rows)
            return
        manual_manifest = job_metadata.get('frozen_manifest')
        if manual_manifest:
            from deeptutor.subjects import index_publications
            index_publications.verify_rows(subject_id, manual_manifest)
            document_pairs.verify_manifest(subject_id, manual_manifest)
        elif document_pairs.selection_fingerprint(subject_id, pair_gate_ids) != pair_gate:
            _finish(
                subject_id,
                job_id,
                status="failed",
                phase="source_changed",
                error_code="workbench_source_changed",
                error_message="配对或主来源已变化，未继续发布旧索引，请重新建立。",
            )
            return
        from deeptutor.subjects import lecture_projection
        lecture_projection.require_signal_indexable(subject_id,
            [r for r in material_catalog.effective_materials(subject_id, include_deleted=False)[0]
             if r.get("kb_name") == kb_name],
            material_ids=job_metadata.get("index_material_ids"),
            allow_partial_material_ids=job_metadata.get("allow_partial_material_ids", []))
        text_proof = material_text.prepare_index_source(subject_id, kb_name, material_ids=job_metadata.get('index_material_ids'))
        if not text_proof["file_count"]:
            workbench_jobs.complete_job(
                subject_id, job_id, status="failed", phase="awaiting_review",
                error_code="workbench_document_review_required",
                error_message="没有通过质量检查的当前正文，请先复核材料。",
            )
            return
        if not uploads.set_reservation_text_proof(
            kb_dir,
            task_id=task_id,
            text_set_digest=str(text_proof["text_set_digest"]),
            text_revisions=text_proof.get("text_revisions") or {},
        ):
            _finish(
                subject_id,
                job_id,
                status="failed",
                phase="source_changed",
                error_code="workbench_source_changed",
                error_message="索引正文版本已变化，未发布新索引。",
            )
            return
        frozen_text_digest = str(text_proof["text_set_digest"])
        parser_identity = active_parser_signature()
        embedding_identity = _embedding_hash()
        _pipeline(pipeline_runs.indexing_started, subject_id, job_id)
        from deeptutor.services.embedding.client import (
            index_embedding_cache_stats,
            reset_index_embedding_cache,
            set_index_embedding_cache,
        )

        cache_root = (
            store.subject_dir(subject_id)
            / "learning_work"
            / "embedding_cache"
            / json_store.safe_segment(kb_name, what="kb_name")
        )
        cache_token = set_index_embedding_cache(json_store.confined(store.subject_dir(subject_id), cache_root))
        embedding_cache_stats: dict[str, int] = {}
        index_operation = asyncio.create_task(_run_index(subject_id, kb_name, task_id))
        try:
            await asyncio.shield(index_operation)
        finally:
            # The cache is scoped to this subject/KB task context, never a
            # process-global store that a different subject could read.
            embedding_cache_stats = index_embedding_cache_stats()
            reset_index_embedding_cache(cache_token)
        try:
            workbench_jobs.update_job(
                subject_id,
                job_id,
                mutate=lambda record: {
                    **record,
                    "metadata": {
                        **(record.get("metadata") if isinstance(record.get("metadata"), dict) else {}),
                        "embedding_cache": dict(embedding_cache_stats),
                    },
                },
            )
        except Exception:
            logger.warning("Could not persist embedding cache statistics", exc_info=True)
        if meter.ledger is not None and meter.ledger.summary().get("stop_reason"):
            from deeptutor.subjects.learning.budget_ledger import BudgetError
            raise BudgetError("budget_exhausted", "检索处理预算已用尽，请检查处理详情后重试。")
        if manual_manifest:
            index_publications.verify_rows(subject_id, manual_manifest)
        if document_pairs.selection_fingerprint(subject_id, pair_gate_ids) != pair_gate:
            _finish(
                subject_id,
                job_id,
                status="failed",
                phase="source_changed",
                error_code="workbench_source_changed",
                error_message="配对或主来源在建立索引期间变化，未发布新索引。",
            )
            return
        finalized = uploads.finalize_reserved_task(kb_dir, task_id, keep_lease=True)
        task_status = _task_status(task_id)
        state = None
        kb_status = None
        try:
            state = material_manifest.load_index_state(kb_dir, subject_id=subject_id, kb_name=kb_name)
            kb_status = (uploads.read_kb_status(uploads.kb_base_path(subject_id), kb_name) or {}).get("status")
        except Exception:
            pass
        current_text_digest = material_text.text_set_digest_for_kb(subject_id, kb_name)
        verified = (
            bool(finalized.get("ok"))
            and task_status == "completed"
            and state is not None
            and state.get("status") == "ready"
            and state.get("fingerprint") == expected
            and state.get("text_set_digest") == frozen_text_digest
            and current_text_digest == frozen_text_digest
            and kb_status == "ready"
            and validate_index_artifacts(kb_dir)
            and active_parser_signature() == parser_identity
            and _embedding_hash() == embedding_identity
        )
        if event.is_set() or (workbench_jobs.read_job(subject_id, job_id).get("cancel_requested")):
            invalidate_current_index(subject_id, kb_name, reason="job_cancelled", task_id=task_id)
            workbench_jobs.complete_job(
                subject_id, job_id, status="cancelled", phase="cancelled", retryable=True
            )
            material_catalog.mark_job_state(
                subject_id,
                job_id=job_id,
                kb_name=kb_name,
                state="stale",
                material_ids=_material_ids(job),
            )
            return
        if verified:
            _stamp_parser_signature(kb_dir, subject_id, kb_name)
            from deeptutor.subjects import index_publications
            source_manifest = material_text.read_index_source(kb_dir, subject_id=subject_id, kb_name=kb_name)
            published_ids = {row.get('material_id') for row in source_manifest['files'].values() if not row.get('excluded')}
            index_publications.publish(subject_id, 'retrieval',
                [{**index_publications.manifest_row(subject_id, record), 'model_fingerprint': embedding_identity} for record in records if record['material_id'] in published_ids], generation=job_id)
            _finish(subject_id, job_id, status="completed", phase="completed")
        else:
            invalidate_current_index(subject_id, kb_name, reason="artifact_verification_failed", task_id=task_id)
            code, message = _failure_code(
                subject_id,
                kb_name,
                task_id,
                verified=False,
            )
            _finish(
                subject_id,
                job_id,
                status="failed",
                phase="failed",
                error_code=code,
                error_message=message,
            )
    except asyncio.CancelledError:
        # The process is shutting down: the durable record becomes interrupted,
        # never a fake success.  A later explicit retry gets a new attempt.
        # `to_thread` cannot be cancelled safely. Keep ownership until the
        # entire provider/pipeline coroutine (including its thread) has exited.
        while index_operation is not None and not index_operation.done():
            try:
                await asyncio.shield(index_operation)
            except asyncio.CancelledError:
                continue
            except BaseException:
                break
        if index_operation is not None and not index_operation.cancelled():
            index_operation.exception()  # consume an abandoned worker failure
        try:
            invalidate_current_index(subject_id, kb_name, reason="worker_interrupted", task_id=task_id)
            workbench_jobs.complete_job(
                subject_id, job_id, status="interrupted", phase="interrupted", retryable=True
            )
        except Exception:
            pass
        raise
    except Exception as exc:
        logger.error("Workbench index job failed", exc_info=True)
        reported_exc = exc
        if meter.ledger is not None and meter.ledger.summary().get("stop_reason"):
            from deeptutor.subjects.learning.budget_ledger import BudgetError
            reported_exc = BudgetError("budget_exhausted", "检索处理预算已用尽")
        code, message = _failure_code(
            subject_id,
            kb_name,
            task_id,
            verified=False,
            exc=reported_exc,
        )
        _finish(
            subject_id,
            job_id,
            status="failed",
            phase="failed",
            error_code=code,
            error_message=message,
        )
    finally:
        meter_scope.__exit__(None, None, None)
        try:
            summary = meter.finish(workbench_jobs.read_job(subject_id, job_id).get("status"))
            if summary:
                # Attempt records remain in the durable ledger, keep polling bounded.
                summary.pop("attempts", None)
                workbench_jobs.update_job(subject_id, job_id, mutate=lambda row: {
                    **row, "metadata": {**(row.get("metadata") or {}), "budget_summary": summary}})
        except Exception:
            logger.warning("Could not persist retrieval budget summary", exc_info=True)
        # Early source/provider failures must release the exact reservation as
        # well. A terminal function return is not evidence its source is ready.
        kb_dir = _kb_file(subject_id, kb_name)
        reservation = uploads.reservation_for(kb_dir) or {}
        if reservation.get("task_id") == task_id:
            uploads._abort_reserved_task(kb_dir, task_id, reservation, "worker_not_published", keep_lease=True)
            uploads.clear_reservation(kb_dir, task_id=task_id)
        try:
            terminal = workbench_jobs.read_job(subject_id, job_id)
            if terminal.get("kind") == "retrieval_index" and terminal.get("status") in (
                "completed",
                "failed",
                "cancelled",
                "interrupted",
            ):
                from deeptutor.subjects import study_index as study_index_module

                study_index_module.on_retrieval_terminal(
                    subject_id, job_id, str(terminal.get("status"))
                )
        except Exception:
            logger.warning("Could not continue a dependent study job", exc_info=True)
        lease.release()
        if owned is not None:
            _TASKS.discard(owned)
        _cleanup_event(subject_id, job_id)


async def shutdown_workbench() -> int:
    tasks = [task for task in _TASKS if task is not asyncio.current_task() and not task.done()]
    for task in tasks:
        task.cancel()
    if tasks:
        await asyncio.gather(*tasks, return_exceptions=True)
    return len(tasks)


def start_job_worker(subject_id: str, job_id: str) -> None:
    """Schedule a worker on the running loop; the job is already durable."""
    task = asyncio.create_task(run_index_job(subject_id, job_id))
    _TASKS.add(task)

    def _done(done: asyncio.Task) -> None:
        _TASKS.discard(done)
        try:
            done.result()
        except asyncio.CancelledError:
            pass
        except BaseException:
            logger.warning("Workbench worker crashed", exc_info=True)

    task.add_done_callback(_done)


def queue_job(
    subject_id: str,
    *,
    kind: str,
    kb_name: str,
    source_revision: str,
    source_set: Sequence[Mapping[str, Any]],
    task_id: str,
    materials_dir: str,
    expected_source_fingerprint: str,
    request_id: str,
    request_digest: str,
    attempt: int = 1,
    retry_of: str | None = None,
    metadata: Mapping[str, Any] | None = None,
) -> dict:
    payload = dict(metadata or {})
    if kind == "retrieval_index":
        from deeptutor.subjects.learning import budget_ledger, budget_settings

        if isinstance(payload.get("authorized_budget"), Mapping):
            try:
                payload["authorized_budget"] = budget_ledger.normalize_budget(payload["authorized_budget"])
            except budget_ledger.BudgetError as exc:
                raise WorkbenchError(WorkbenchCode.INVALID_INPUT, detail=exc.message) from exc
        else:
            payload["authorized_budget"] = budget_settings.resolve_retrieval_budget(subject_id)
        if "auto_repair" not in payload:
            from deeptutor.subjects import document_auto_repair, document_policy

            policy = document_policy.resolve(subject_id, None)
            payload["auto_repair"] = {**document_auto_repair._dto({}), **policy,
                                       "status": "not_started" if policy["enabled"] else "disabled",
                                       "reason": "" if policy["enabled"] else "policy_disabled"}
    result = workbench_jobs.create_job(
        subject_id,
        kind=kind,
        kb_name=kb_name,
        source_revision=source_revision,
        source_set=source_set,
        task_id=task_id,
        materials_dir=materials_dir,
        expected_source_fingerprint=expected_source_fingerprint,
        request_id=request_id,
        request_digest=request_digest,
        attempt=attempt,
        retry_of=retry_of,
        metadata=payload,
    )
    if retry_of and not result.get("duplicate") and payload.get("auto_repair"):
        from deeptutor.subjects import document_auto_repair

        document_auto_repair.adopt_retry_plan(subject_id, result["job"]["job_id"], retry_of)
    return result


__all__ = [
    "_prepare_scope",
    "can_reuse_current_index",
    "cancel_event_for_tests",
    "invalidate_current_index",
    "queue_fingerprint",
    "queue_job",
    "run_index_job",
    "start_job_worker",
]
