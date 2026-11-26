"""Persistent retrieval-index jobs for SUB-R1.

One JSON file per job under ``<subject>/workbench_jobs/`` plus a small request
log.  The store is deliberately small and synchronous: locks are held only for
short read-modify-write transactions, never across parsing, embedding or a
provider call.  Every observable transition increments the job's opaque
revision; a worker that loses its attempt can therefore never overwrite a newer
record by accident.
"""

from __future__ import annotations

from contextlib import contextmanager
import json
import logging
from pathlib import Path
from typing import Any, Iterator, Mapping, Sequence

from deeptutor.subjects import json_store, store
from deeptutor.subjects.workbench_contracts import (
    JOB_ID_RE,
    JOB_KINDS,
    JOB_STATUSES,
    job_view,
    new_id,
    new_revision,
    require_revision,
    require_uuid4,
    utc_now,
)
from deeptutor.subjects.workbench_errors import WorkbenchCode, WorkbenchError

logger = logging.getLogger(__name__)

JOBS_DIR = "workbench_jobs"
REQUESTS_FILE = "requests.json"
SCHEMA_VERSION = 1


def _process_birth() -> dict:
    from deeptutor.services.asr.job_store import process_birth
    return process_birth()


def owner_is_alive(record: Mapping[str, Any]) -> bool:
    from deeptutor.services.asr.job_store import worker_is_alive
    return worker_is_alive({"worker": record.get("worker")})


def _relative_materials_dir(subject_id: str, value: str) -> str:
    if not value:
        return ""
    root = store.subject_dir(subject_id)
    path = Path(value)
    path = json_store.confined(root, path if path.is_absolute() else root / path)
    return path.relative_to(root).as_posix()


def active_for_kb(subject_id: str, kb_name: str, *, ignore_task_id: str | None = None) -> bool:
    return any(record.get("kb_name") == kb_name
               and record.get("status") in ("queued", "running")
               and record.get("task_id") != ignore_task_id
               and owner_is_alive(record)
               for record in list_job_records(subject_id))


def active_for_exclusive_key(subject_id: str, key: str) -> bool:
    """One live LLM-derived writer per subject, across processes.

    ``create_job`` evaluates this inside the jobs-root short transaction, whose
    lock is the cross-process serialization point.  A dead worker's queued job is
    not treated as busy; startup recovery or explicit retry will surface it.
    """
    return any(record.get("exclusive_key") == key
               and record.get("status") in ("queued", "running")
               and owner_is_alive(record)
               for record in list_job_records(subject_id))


def active_llm_job(subject_id: str) -> dict | None:
    """Return one live LLM-derived job, if any (read-only)."""
    for record in list_job_records(subject_id):
        if (
            (record.get("kind") in ("lecture_clean", "study_index") or record.get("exclusive_key") == "llm_derived")
            and record.get("status") in ("queued", "running")
            and owner_is_alive(record)
        ):
            return record
    return None


def reserve_llm_for_job(subject_id: str, job_id: str) -> dict:
    """Promote a retrieval job before it can generate faithful OCR sources."""
    def reserve(record):
        if record.get("status") != "running" or record.get("cancel_requested"):
            raise WorkbenchError(WorkbenchCode.JOB_BUSY)
        if any(row.get("job_id") != job_id and row.get("exclusive_key") == "llm_derived" and row.get("status") in ("queued", "running") and owner_is_alive(row) for row in list_job_records(subject_id)):
            raise WorkbenchError(WorkbenchCode.JOB_BUSY)
        record["exclusive_key"] = "llm_derived"
        return record
    return update_job(subject_id, job_id, mutate=reserve)


def jobs_root(subject_id: str, *, create: bool = False) -> Path:
    directory = store.subject_dir(subject_id)
    root = json_store.confined(directory, directory / JOBS_DIR)
    if create:
        json_store.make_directory(root)
    return root


def job_path(subject_id: str, job_id: str) -> Path:
    if not isinstance(job_id, str) or JOB_ID_RE.fullmatch(job_id) is None:
        raise WorkbenchError(WorkbenchCode.JOB_NOT_FOUND)
    root = jobs_root(subject_id)
    return json_store.confined(root, root / f"{job_id}.json")


def _validate_job(payload: Any, *, subject_id: str) -> dict:
    if not isinstance(payload, dict):
        raise json_store.corrupt_error("workbench_jobs", "任务记录不是对象")
    job_id = payload.get("job_id")
    if not isinstance(job_id, str) or JOB_ID_RE.fullmatch(job_id) is None:
        raise json_store.corrupt_error("workbench_jobs", "任务 id 非法")
    if payload.get("subject_id") != subject_id:
        raise json_store.corrupt_error("workbench_jobs", "任务不属于当前科目")
    if payload.get("kind") not in JOB_KINDS:
        raise json_store.corrupt_error("workbench_jobs", "任务类别非法")
    if payload.get("status") not in JOB_STATUSES:
        raise json_store.corrupt_error("workbench_jobs", "任务状态非法")
    if not isinstance(payload.get("revision"), str) or not payload["revision"]:
        raise json_store.corrupt_error("workbench_jobs", "任务 revision 非法")
    return payload


def read_job(subject_id: str, job_id: str) -> dict:
    path = job_path(subject_id, job_id)
    text = json_store._read_text(path)
    if text is None:
        raise WorkbenchError(WorkbenchCode.JOB_NOT_FOUND)
    payload = json_store._strict_loads(text, source=path)
    return _validate_job(payload, subject_id=subject_id)


def list_job_records(
    subject_id: str,
    *,
    kind: str | None = None,
) -> list[dict]:
    root = jobs_root(subject_id)
    if not root.is_dir():
        return []
    out: list[dict] = []
    for path in sorted(root.glob("swj_*.json")):
        if path.is_symlink() or not path.is_file():
            continue
        try:
            payload = _validate_job(
                json_store._strict_loads(json_store._read_text(path) or "null", source=path),
                subject_id=subject_id,
            )
        except WorkbenchError:
            raise
        if kind is not None and payload.get("kind") != kind:
            continue
        out.append(payload)
    out.sort(key=job_sort_key, reverse=True)
    return out


def job_sort_key(record: Mapping[str, Any]) -> tuple:
    # New jobs use a lock-allocated monotonic sequence; legacy jobs remain
    # ordered by their original date. UUID lexical order is not chronology.
    return (int(record.get("created_order") or 0), str(record.get("created_at") or ""), int(record.get("attempt") or 1), str(record.get("job_id") or ""))


def _request_log_path(subject_id: str) -> Path:
    root = jobs_root(subject_id, create=True)
    return json_store.confined(root, root / REQUESTS_FILE)


def _read_request_log(subject_id: str) -> dict:
    path = _request_log_path(subject_id)
    text = json_store._read_text(path)
    if text is None:
        return {"schema_version": SCHEMA_VERSION, "requests": {}}
    payload = json_store._strict_loads(text, source=path)
    if not isinstance(payload, dict) or not isinstance(payload.get("requests"), dict):
        raise json_store.corrupt_error(REQUESTS_FILE, "任务请求记录不是对象")
    return payload


def _lookup_request(subject_id: str, request_id: str, digest: str) -> dict | None:
    row = _read_request_log(subject_id)["requests"].get(request_id)
    if row is None:
        return None
    if row.get("digest") != digest:
        raise WorkbenchError(WorkbenchCode.IDEMPOTENCY_CONFLICT)
    result = row.get("result")
    return dict(result) if isinstance(result, dict) else None


def _remember_request(subject_id: str, request_id: str, digest: str, result: dict) -> None:
    path = _request_log_path(subject_id)
    payload = _read_request_log(subject_id)
    payload["requests"][request_id] = {"digest": digest, "result": result, "at": utc_now()}
    rows = payload["requests"]
    if len(rows) > 500:
        for key, _value in sorted(rows.items(), key=lambda item: str(item[1].get("at") or ""))[: len(rows) - 500]:
            rows.pop(key, None)
    json_store.atomic_write_object(path, payload)


def lookup_result(subject_id: str, request_id: str, digest: str) -> dict | None:
    return _lookup_request(subject_id, require_uuid4(request_id), digest)


def remember_result(subject_id: str, request_id: str, digest: str, result: dict) -> None:
    with _job_transaction(subject_id):
        _remember_request(subject_id, require_uuid4(request_id), digest, result)


@contextmanager
def _job_transaction(subject_id: str) -> Iterator[None]:
    root = jobs_root(subject_id, create=True)
    with json_store.json_transaction(root):
        yield


def create_job(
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
    phase: str = "queued",
    progress_total: int | None = None,
    progress_unit: str = "files",
    coverage: Mapping[str, Any] | None = None,
    metadata: Mapping[str, Any] | None = None,
    exclusive_key: str | None = None,
) -> dict:
    if kind not in JOB_KINDS:
        raise WorkbenchError(WorkbenchCode.INVALID_INPUT)
    if progress_unit not in ("files", "blocks", "windows"):
        raise WorkbenchError(WorkbenchCode.INVALID_INPUT, detail="invalid progress unit")
    request_id = require_uuid4(request_id)
    _ = require_revision(source_revision, what="source_revision")
    with _job_transaction(subject_id):
        prior = _lookup_request(subject_id, request_id, request_digest)
        if prior is not None:
            return {"job": prior, "duplicate": True}
        if kb_name and active_for_kb(subject_id, kb_name):
            raise WorkbenchError(WorkbenchCode.JOB_BUSY)
        if exclusive_key and active_for_exclusive_key(subject_id, exclusive_key):
            raise WorkbenchError(WorkbenchCode.JOB_BUSY)
        total = len(source_set) if progress_total is None else max(0, int(progress_total))
        now = utc_now()
        created_order = max((int(item.get("created_order") or 0) for item in list_job_records(subject_id)), default=0) + 1
        job_id = new_id("swj_")
        record = {
            "schema_version": SCHEMA_VERSION,
            "job_id": job_id,
            "subject_id": subject_id,
            "revision": new_revision("jrev_", job_id),
            "kind": kind,
            "status": "queued",
            "phase": phase,
            "progress": {"processed": 0, "total": total, "unit": progress_unit},
            "source_revision": source_revision,
            "source_set": [dict(item) for item in source_set],
            "error": None,
            "retryable": True,
            "cancel_requested": False,
            "attempt": max(1, int(attempt)),
            "created_at": now,
            "created_order": created_order,
            "updated_at": now,
            "coverage": dict(coverage) if isinstance(coverage, Mapping) else None,
            # internal only
            "kb_name": kb_name,
            "task_id": task_id,
            "materials_dir": _relative_materials_dir(subject_id, materials_dir),
            "expected_source_fingerprint": expected_source_fingerprint,
            "request_digest": request_digest,
            "retry_of": retry_of,
            "exclusive_key": exclusive_key,
            "metadata": dict(metadata or {}),
            "worker": _process_birth(),
        }
        path = json_store.confined(jobs_root(subject_id), jobs_root(subject_id) / f"{job_id}.json")
        public = job_view(record)
        previous_requests = _read_request_log(subject_id)
        try:
            json_store.atomic_write_object(path, record)
            _remember_request(subject_id, request_id, request_digest, public)
        except BaseException:
            path.unlink(missing_ok=True)
            json_store.atomic_write_object(_request_log_path(subject_id), previous_requests)
            raise
        return {"job": public, "duplicate": False}


def update_job(
    subject_id: str,
    job_id: str,
    *,
    mutate: Any,
    expected_revision: str | None = None,
) -> dict:
    with _job_transaction(subject_id):
        record = read_job(subject_id, job_id)
        if expected_revision is not None and record["revision"] != expected_revision:
            raise WorkbenchError(WorkbenchCode.REVISION_CONFLICT)
        before = json.dumps(record, sort_keys=True, ensure_ascii=False)
        replacement = mutate(record)
        if isinstance(replacement, dict):
            record = replacement
        after = json.dumps(record, sort_keys=True, ensure_ascii=False)
        if before != after:
            record["revision"] = new_revision("jrev_", [record["job_id"], after])
            record["updated_at"] = utc_now()
            _validate_job(record, subject_id=subject_id)
            path = json_store.confined(jobs_root(subject_id), jobs_root(subject_id) / f"{job_id}.json")
            json_store.atomic_write_object(path, record)
        return record


def _append_event(record: dict, event: str) -> None:
    events = record.get("events")
    if not isinstance(events, list):
        events = []
        record["events"] = events
    events.append({"at": utc_now(), "event": str(event)[:200]})
    del events[:-30]


def claim_job(subject_id: str, job_id: str) -> dict:
    def _mutate(record: dict) -> dict:
        if record["status"] != "queued":
            raise WorkbenchError(WorkbenchCode.JOB_BUSY)
        key = record.get("exclusive_key")
        if key and not record.get("cancel_requested") and any(
            row.get("job_id") != job_id and row.get("exclusive_key") == key
            and row.get("status") in ("queued", "running") and owner_is_alive(row)
            for row in list_job_records(subject_id)
        ):
            raise WorkbenchError(WorkbenchCode.JOB_BUSY)
        if record.get("cancel_requested"):
            record["status"] = "cancelled"
            record["phase"] = "cancelled"
            record["error"] = None
            record["cancel_requested"] = True
        else:
            record["status"] = "running"
            record["phase"] = "starting"
            record["worker"] = _process_birth()
        _append_event(record, record["status"])
        return record

    return update_job(subject_id, job_id, mutate=_mutate)


def complete_job(
    subject_id: str,
    job_id: str,
    *,
    status: str,
    phase: str,
    error_code: str | None = None,
    error_message: str | None = None,
    retryable: bool = True,
    processed: int | None = None,
    coverage: Mapping[str, Any] | None = None,
) -> dict:
    if status not in JOB_STATUSES:
        raise ValueError("invalid terminal status")

    def _mutate(record: dict) -> dict:
        if record["status"] in ("completed", "cancelled", "failed") and record["status"] != status:
            # A late duplicate finalizer must not rewrite a committed outcome.
            return record
        record["status"] = status
        record["phase"] = phase[:256]
        record["cancel_requested"] = bool(record.get("cancel_requested")) or status == "cancelled"
        if coverage is not None:
            record["coverage"] = dict(coverage)
        if status == "completed":
            record["error"] = None
            record["retryable"] = False
            progress = dict(record.get("progress") or {})
            progress["processed"] = progress.get("total", progress.get("processed", 0)) if processed is None else processed
            record["progress"] = progress
        elif status == "cancelled":
            record["error"] = None
            record["retryable"] = True
        else:
            code = error_code or "workbench_storage_error"
            if not str(code).startswith("workbench_"):
                code = f"workbench_{code}"
            record["error"] = {
                "code": code[:80],
                "message": (error_message or "索引任务失败，请重试。")[:512],
                "retryable": bool(retryable),
            }
            record["retryable"] = bool(retryable)
        _append_event(record, status)
        return record

    updated = update_job(subject_id, job_id, mutate=_mutate)
    # A pipeline run is a projection over this durable job, never a second
    # execution authority. Keep it truthful after every terminal transition
    # without turning an observability failure into a lost job result.
    try:
        from deeptutor.subjects.learning import pipeline_runs

        pipeline_runs.sync_job_terminal(
            subject_id,
            job_id,
            status=str(updated.get("status") or status),
            error_code=str((updated.get("error") or {}).get("code") or error_code or ""),
            kind=str(updated.get("kind") or ""),
        )
    except Exception:
        logger.warning("Could not reconcile pipeline run after job completion", exc_info=True)
    return updated


def request_cancel(subject_id: str, job_id: str, *, expected_revision: str) -> dict:
    def _mutate(record: dict) -> dict:
        if record["revision"] != expected_revision:
            raise WorkbenchError(WorkbenchCode.REVISION_CONFLICT)
        if record["status"] in ("completed", "failed", "cancelled", "interrupted"):
            raise WorkbenchError(WorkbenchCode.INVALID_INPUT, detail="job is already terminal")
        record["cancel_requested"] = True
        if record["status"] == "queued":
            record["status"] = "cancelled"
            record["phase"] = "cancelled"
        else:
            record["phase"] = "cancelling"
        _append_event(record, "cancel_requested")
        return record

    return update_job(subject_id, job_id, mutate=_mutate)


def request_retry(
    subject_id: str,
    job_id: str,
    *,
    expected_revision: str,
    request_id: str,
    request_digest: str,
) -> dict:
    record = read_job(subject_id, job_id)
    if record["revision"] != expected_revision:
        raise WorkbenchError(WorkbenchCode.REVISION_CONFLICT)
    if record["status"] not in ("failed", "interrupted", "cancelled"):
        raise WorkbenchError(WorkbenchCode.INVALID_INPUT, detail="job is not retryable")
    return create_job(
        subject_id,
        kind=record["kind"],
        kb_name=str(record.get("kb_name") or ""),
        source_revision=str(record.get("source_revision") or ""),
        source_set=list(record.get("source_set") or []),
        task_id="",
        materials_dir=str(record.get("materials_dir") or ""),
        expected_source_fingerprint=str(record.get("expected_source_fingerprint") or ""),
        request_id=request_id,
        request_digest=request_digest,
        attempt=int(record.get("attempt") or 1) + 1,
        retry_of=job_id,
    )


def mark_job_cancel_requested_worker(subject_id: str, job_id: str) -> None:
    """Best-effort marker used by the worker when its own cancel flag is set."""
    try:
        update_job(
            subject_id,
            job_id,
            mutate=lambda record: {**record, "cancel_requested": True, "phase": "cancelling"},
        )
    except WorkbenchError:
        return


def recover_interrupted_jobs(subject_id: str) -> list[str]:
    """Startup recovery: only mark jobs whose worker is gone; never rerun."""
    recovered: list[str] = []
    for record in list_job_records(subject_id):
        if record.get("status") not in ("queued", "running"):
            continue
        if owner_is_alive(record):
            continue
        if record.get("status") == "queued" and not record.get("task_id"):
            # A job created before a failed upload never got a worker ownership
            # token; it is still safe to expose as interrupted rather than
            # pretending it can complete.
            pass
        if record.get("kind") == "study_index" and record.get("status") == "queued":
            metadata = record.get("metadata") if isinstance(record.get("metadata"), dict) else {}
            dependency = str(metadata.get("dependency_job_id") or "")
            if dependency:
                try:
                    parent = read_job(subject_id, dependency)
                except WorkbenchError:
                    parent = {}
                if parent and not record.get("cancel_requested"):
                    # A durable dependency was satisfied before the crash.
                    # Leave it queued for the explicit startup resume hook.
                    continue
        job_id = str(record["job_id"])

        def _mark(row: dict, *, _job=job_id) -> dict:
            if row["status"] in ("queued", "running") and not owner_is_alive(row):
                row["status"] = "interrupted"
                row["phase"] = "interrupted"
                row["retryable"] = True
                row["error"] = {
                    "code": "workbench_dependency_unavailable",
                    "message": "服务重启后任务已中断，请手动重试。",
                    "retryable": True,
                }
                _append_event(row, "interrupted")
            return row

        update_job(subject_id, job_id, mutate=_mark)
        recovered.append(job_id)
    return recovered


def recover_all_visible_workspaces() -> int:
    """Mark abandoned jobs in the current user's subjects at application start."""
    total = 0
    try:
        root = store.subjects_root()
        if not root.is_dir():
            return 0
        for child in sorted(root.iterdir()):
            if not child.is_dir() or child.is_symlink():
                continue
            if not store.is_valid_subject_id(child.name):
                continue
            if not (child / JOBS_DIR).is_dir():
                continue
            if store.get_subject(child.name) is None:
                continue
            total += len(recover_interrupted_jobs(child.name))
            try:
                from deeptutor.subjects.learning import pipeline_runs

                pipeline_runs.recover_for_subject(child.name)
            except Exception:
                logger.warning("Could not reconcile pipeline runs during startup", exc_info=True)
    except Exception:
        # Recovery is an explicit best-effort startup hook, never a reason to
        # refuse serving; individual job pages still show their stored state.
        return total
    return total


__all__ = [
    "JOBS_DIR",
    "active_for_exclusive_key",
    "active_llm_job",
    "claim_job",
    "complete_job",
    "create_job",
    "job_path",
    "jobs_root",
    "list_job_records",
    "lookup_result",
    "mark_job_cancel_requested_worker",
    "read_job",
    "remember_result",
    "recover_all_visible_workspaces",
    "recover_interrupted_jobs",
    "request_cancel",
    "request_retry",
    "update_job",
]
