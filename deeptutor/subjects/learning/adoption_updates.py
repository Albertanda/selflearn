"""SL-03 durable “adopt/save then update” intents.

The text adoption/save transaction is the authority.  A durable intent is
staged before the text pointer is published; the downstream retrieval job is
dispatched afterwards.  If dispatch fails, the saved text remains current and
only the update intent is retryable.  Startup recovery retries intents that
were persisted but never queued.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
from pathlib import Path
from typing import Any, Mapping
import uuid

from deeptutor.subjects import (
    json_store,
    material_catalog,
    material_text,
    store,
    workbench_jobs,
)
from deeptutor.subjects.workbench_contracts import utc_now
from deeptutor.subjects.workbench_errors import WorkbenchCode, WorkbenchError

logger = logging.getLogger(__name__)

SCHEMA_VERSION = 1
INTENTS_FILE = "learning/update_intents.json"
INTENT_ID_RE = "upd_"
MAX_INTENTS = 500
MAX_ATTEMPTS = 3


class _Collector:
    """Minimal BackgroundTasks-compatible collector for recovery paths."""

    def __init__(self) -> None:
        self.tasks: list[tuple[Any, tuple[Any, ...]]] = []

    def add_task(self, func: Any, *args: Any, **kwargs: Any) -> None:
        self.tasks.append((func, args))


def _now() -> str:
    return utc_now()


def _intents_path(subject_id: str) -> Path:
    root = store.subject_dir(subject_id)
    return json_store.confined(root, root / INTENTS_FILE)


def _request_digest(payload: Mapping[str, Any]) -> str:
    return hashlib.sha256(
        json.dumps(payload, ensure_ascii=False, separators=(",", ":"), sort_keys=True).encode("utf-8")
    ).hexdigest()


def _uuid4_from_text(value: str) -> str:
    raw = bytearray(hashlib.sha256(value.encode("utf-8")).digest()[:16])
    raw[6] = (raw[6] & 0x0F) | 0x40
    raw[8] = (raw[8] & 0x3F) | 0x80
    return str(uuid.UUID(bytes=bytes(raw)))


def _empty() -> dict[str, Any]:
    return {"schema_version": SCHEMA_VERSION, "intents": {}}


def _load(subject_id: str) -> dict[str, Any]:
    path = _intents_path(subject_id)
    text = json_store._read_text(path)
    if text is None:
        return _empty()
    try:
        payload = json.loads(text)
    except Exception as exc:
        raise WorkbenchError(WorkbenchCode.STORAGE_ERROR, cause=exc) from exc
    if (
        not isinstance(payload, dict)
        or payload.get("schema_version") != SCHEMA_VERSION
        or not isinstance(payload.get("intents"), dict)
    ):
        raise WorkbenchError(WorkbenchCode.STORAGE_ERROR)
    return payload


def _save(subject_id: str, payload: dict[str, Any]) -> None:
    path = _intents_path(subject_id)
    json_store.make_directory(path.parent)
    json_store.atomic_write_object(path, payload)


def _intent_id(material_id: str, text_revision: str, kind: str) -> str:
    digest = hashlib.sha256(
        f"sl03-update\0{material_id}\0{text_revision}\0{kind}".encode("utf-8")
    ).hexdigest()
    return INTENT_ID_RE + digest[:32]


def _revision(row: Mapping[str, Any]) -> str:
    payload = {
        key: row.get(key)
        for key in (
            "intent_id",
            "material_id",
            "text_revision",
            "effective_text_signature",
            "kind",
            "status",
            "job_id",
            "attempts",
            "error_code",
            "updated_at",
        )
    }
    return "urev_" + hashlib.sha256(
        json.dumps(payload, ensure_ascii=False, separators=(",", ":"), sort_keys=True).encode("utf-8")
    ).hexdigest()[:32]


def public_intent(row: Mapping[str, Any], *, duplicate: bool = False) -> dict[str, Any]:
    return {
        "intent_id": str(row.get("intent_id") or ""),
        "material_id": str(row.get("material_id") or ""),
        "text_revision": str(row.get("text_revision") or ""),
        "kind": str(row.get("kind") or "retrieval_index"),
        "status": str(row.get("status") or "pending"),
        "job_id": row.get("job_id"),
        "job_status": row.get("job_status"),
        "error_code": row.get("error_code"),
        "retryable": bool(row.get("retryable", True)),
        "attempts": int(row.get("attempts") or 0),
        "revision": str(row.get("revision") or ""),
        "updated_at": row.get("updated_at"),
        "duplicate": bool(duplicate),
    }


def _refresh_row(row: dict[str, Any]) -> dict[str, Any]:
    job_id = str(row.get("job_id") or "")
    if not job_id:
        return row
    try:
        job = workbench_jobs.read_job(str(row.get("subject_id") or ""), job_id)
    except Exception:
        return row
    status = str(job.get("status") or "")
    row["job_status"] = status
    if status == "completed":
        row["status"] = "succeeded"
        row["error_code"] = None
        row["retryable"] = False
    elif status in ("failed", "interrupted"):
        row["status"] = "failed"
        row["error_code"] = str((job.get("error") or {}).get("code") or "update_failed")
        row["retryable"] = bool(job.get("retryable", True))
    elif status == "cancelled":
        row["status"] = "failed"
        row["error_code"] = "update_cancelled"
        row["retryable"] = True
    else:
        row["status"] = "queued"
    row["revision"] = _revision(row)
    return row


def _find(payload: Mapping[str, Any], intent_id: str) -> dict[str, Any] | None:
    row = (payload.get("intents") or {}).get(intent_id)
    return dict(row) if isinstance(row, dict) else None


def _store_intent(subject_id: str, row: dict[str, Any]) -> dict[str, Any]:
    payload = _load(subject_id)
    row["updated_at"] = _now()
    row["revision"] = _revision(row)
    payload["intents"][str(row["intent_id"])] = row
    if len(payload["intents"]) > MAX_INTENTS:
        for key, _value in sorted(
            payload["intents"].items(),
            key=lambda item: str(item[1].get("updated_at") or ""),
        )[: len(payload["intents"]) - MAX_INTENTS]:
            payload["intents"].pop(key, None)
    _save(subject_id, payload)
    return dict(row)


def stage_text_update(
    subject_id: str,
    *,
    material_id: str,
    text_revision: str,
    effective_text_signature: str,
    material_revision: str,
    kind: str = "retrieval_index",
    source_request_id: str | None = None,
) -> dict[str, Any]:
    """Persist, but do not dispatch, one update intent.

    Called inside the text/adoption transaction.  Re-staging the same current
    text is idempotent. Older intents remain recoverable until the new text
    pointer commits; dispatch verifies the current revision before queueing.
    """
    payload = _load(subject_id)
    intent_id = _intent_id(material_id, text_revision, kind)
    existing = _find(payload, intent_id)
    if existing is not None:
        return public_intent(existing)
    record, _material_revision, _legacy = material_catalog.find_material(subject_id, material_id)
    if record.get("deleted"):
        raise WorkbenchError(WorkbenchCode.MATERIAL_NOT_FOUND)
    kb_name = str(record.get("kb_name") or "")
    row = {
        "intent_id": intent_id,
        "subject_id": subject_id,
        "material_id": material_id,
        "text_revision": str(text_revision),
        "effective_text_signature": str(effective_text_signature),
        "material_revision": str(material_revision),
        "kb_name": kb_name,
        "kind": kind,
        "status": "pending" if kb_name else "skipped",
        "job_id": None,
        "job_status": None,
        "attempts": 0,
        "error_code": None if kb_name else "no_index",
        "retryable": bool(kb_name),
        "source_request_id": source_request_id,
        "created_at": _now(),
        "updated_at": _now(),
        "revision": "",
    }
    row["revision"] = _revision(row)
    payload["intents"][intent_id] = row
    _save(subject_id, payload)
    return public_intent(row)


def read_intent(subject_id: str, intent_id: str) -> dict[str, Any] | None:
    payload = _load(subject_id)
    row = _find(payload, intent_id)
    if row is None:
        return None
    row = _refresh_row(row)
    return public_intent(row)


def list_intents(subject_id: str) -> list[dict[str, Any]]:
    payload = _load(subject_id)
    rows = []
    for intent_id in sorted(payload["intents"]):
        row = read_intent(subject_id, intent_id)
        if row is not None:
            rows.append(row)
    return rows


def _verify_current(subject_id: str, row: Mapping[str, Any]) -> dict[str, Any] | None:
    try:
        record, material_revision, _legacy = material_catalog.find_material(
            subject_id, str(row["material_id"])
        )
    except WorkbenchError:
        return {"status": "stale", "error_code": "source_missing", "retryable": False}
    if record.get("deleted"):
        return {"status": "stale", "error_code": "source_deleted", "retryable": False}
    if str(record.get("revision") or "") != str(row.get("material_revision") or ""):
        return {"status": "stale", "error_code": "source_changed", "retryable": False}
    projection = material_text.resolve_material_text(
        subject_id, str(row["material_id"]), record=record
    )
    if str(projection.get("text_revision")) != str(row.get("text_revision") or ""):
        return {"status": "stale", "error_code": "source_text_changed", "retryable": False}
    if str(projection.get("effective_text_signature")) != str(row.get("effective_text_signature") or ""):
        return {"status": "stale", "error_code": "source_signature_changed", "retryable": False}
    return None


async def dispatch(
    subject_id: str,
    intent_id: str,
    *,
    background_tasks: Any = None,
) -> dict[str, Any]:
    """Queue the remaining retrieval update; never repeat text adoption."""
    payload = _load(subject_id)
    row = _find(payload, intent_id)
    if row is None:
        raise WorkbenchError(WorkbenchCode.INVALID_INPUT, detail="更新意图不存在")
    row = _refresh_row(row)
    if row.get("status") in ("succeeded", "queued") and row.get("job_id"):
        return public_intent(row)
    if row.get("status") in ("stale", "superseded", "skipped") and not row.get("retryable"):
        return public_intent(row)
    if int(row.get("attempts") or 0) >= MAX_ATTEMPTS:
        row["retryable"] = False
        row["revision"] = _revision(row)
        payload["intents"][intent_id] = row
        _save(subject_id, payload)
        return public_intent(row)
    stale = _verify_current(subject_id, row)
    if stale is not None:
        row.update(stale)
        row["revision"] = _revision(row)
        payload["intents"][intent_id] = row
        _save(subject_id, payload)
        return public_intent(row)
    if not str(row.get("kb_name") or ""):
        row.update({"status": "skipped", "error_code": "no_index", "retryable": False})
        row["revision"] = _revision(row)
        payload["intents"][intent_id] = row
        _save(subject_id, payload)
        return public_intent(row)
    attempt = int(row.get("attempts") or 0) + 1
    request_id = _uuid4_from_text(f"update-intent:{intent_id}:{attempt}")
    digest = _request_digest(
        {
            "intent_id": intent_id,
            "material_id": row["material_id"],
            "text_revision": row["text_revision"],
            "attempt": attempt,
        }
    )
    scheduler = background_tasks if background_tasks is not None else _Collector()
    try:
        from deeptutor.subjects import material_mutations

        result = await material_mutations.rebuild_index(
            subject_id,
            kb_name=str(row["kb_name"]),
            request_id=request_id,
            request_digest=digest,
            background_tasks=scheduler,
            mode="rebuild",
            failed_job_id=None,
        )
        job = result.get("job")
        if not isinstance(job, Mapping):
            row.update({"status": "skipped", "error_code": "index_reusable", "retryable": False})
            row["revision"] = _revision(row)
            payload["intents"][intent_id] = row
            _save(subject_id, payload)
            return public_intent(row)
        row.update(
            {
                "status": "queued",
                "job_id": str(job.get("job_id") or ""),
                "job_status": str(job.get("status") or "queued"),
                "attempts": attempt,
                "error_code": None,
                "retryable": True,
            }
        )
        row["revision"] = _revision(row)
        payload["intents"][intent_id] = row
        _save(subject_id, payload)
        return public_intent(row)
    except Exception as exc:
        logger.warning("Could not dispatch durable update intent", exc_info=True)
        row.update(
            {
                "status": "failed",
                "attempts": attempt,
                "error_code": "update_dispatch_failed",
                "retryable": attempt < MAX_ATTEMPTS,
            }
        )
        row["revision"] = _revision(row)
        payload["intents"][intent_id] = row
        _save(subject_id, payload)
        if isinstance(exc, WorkbenchError):
            return public_intent(row)
        return public_intent(row)


async def retry(
    subject_id: str,
    intent_id: str,
    *,
    request_id: str,
    expected_revision: str,
    background_tasks: Any = None,
) -> dict[str, Any]:
    payload = _load(subject_id)
    row = _find(payload, intent_id)
    if row is None:
        raise WorkbenchError(WorkbenchCode.INVALID_INPUT, detail="更新意图不存在")
    row = _refresh_row(row)
    requests = row.get("retry_requests") or {}
    previous = requests.get(request_id)
    if isinstance(previous, Mapping):
        if previous.get("expected_revision") != expected_revision:
            raise WorkbenchError(WorkbenchCode.IDEMPOTENCY_CONFLICT)
        if isinstance(previous.get("result"), Mapping):
            return {**dict(previous["result"]), "duplicate": True}
        # Interrupted after accepting this request but before recording its
        # response: finish dispatching the same durable attempt.
        result = await dispatch(subject_id, intent_id, background_tasks=background_tasks)
        payload = _load(subject_id)
        current = _find(payload, intent_id)
        current["retry_requests"][request_id]["result"] = dict(result)
        payload["intents"][intent_id] = current
        _save(subject_id, payload)
        return {**result, "duplicate": True}
    if row.get("last_retry_request_id") == request_id:
        if str(row.get("last_retry_expected_revision") or "") != str(expected_revision):
            raise WorkbenchError(WorkbenchCode.IDEMPOTENCY_CONFLICT)
        return {**public_intent(row), "duplicate": True}
    if str(row.get("revision") or "") != str(expected_revision):
        raise WorkbenchError(WorkbenchCode.REVISION_CONFLICT)
    if row.get("status") == "succeeded":
        return {**public_intent(row), "duplicate": True}
    if int(row.get("attempts") or 0) >= MAX_ATTEMPTS:
        raise WorkbenchError(WorkbenchCode.INVALID_INPUT, detail="更新重试次数已用尽")
    stale = _verify_current(subject_id, row)
    if stale is not None:
        row.update(stale)
        row["revision"] = _revision(row)
        payload["intents"][intent_id] = row
        _save(subject_id, payload)
        raise WorkbenchError(WorkbenchCode.SOURCE_CHANGED)
    row.update(
        {
            "status": "pending",
            "error_code": None,
            "retryable": True,
            "last_retry_request_id": request_id,
            "last_retry_expected_revision": expected_revision,
        }
    )
    row["retry_requests"] = {
        **requests,
        request_id: {"expected_revision": expected_revision},
    }
    payload["intents"][intent_id] = row
    _save(subject_id, payload)
    result = await dispatch(subject_id, intent_id, background_tasks=background_tasks)
    payload = _load(subject_id)
    current = _find(payload, intent_id)
    current["retry_requests"][request_id]["result"] = dict(result)
    payload["intents"][intent_id] = current
    _save(subject_id, payload)
    return result


def recover_pending(subject_id: str) -> list[tuple[str, str]]:
    """Queue persisted-but-unsent intents; return (intent_id, job_id)."""
    payload = _load(subject_id)
    out: list[tuple[str, str]] = []
    for intent_id, row in list(payload.get("intents", {}).items()):
        if not isinstance(row, dict):
            continue
        if row.get("status") not in ("pending", "failed"):
            continue
        if row.get("job_id") and row.get("status") == "failed":
            # A failed downstream job is a user-visible update failure; only
            # an intent with no queued job is automatically replayed.
            continue
        if int(row.get("attempts") or 0) >= MAX_ATTEMPTS:
            continue
        try:
            public = asyncio.run(dispatch(subject_id, intent_id, background_tasks=None))
            if public.get("job_id"):
                out.append((intent_id, str(public["job_id"])))
        except Exception:
            continue
    return out


def recover_all() -> list[tuple[str, str]]:
    """Return ``(subject_id, retrieval_job_id)`` for queued recovery work."""
    out: list[tuple[str, str]] = []
    try:
        root = store.subjects_root()
        if not root.is_dir():
            return out
        for child in sorted(root.iterdir()):
            if not child.is_dir() or child.is_symlink() or not store.is_valid_subject_id(child.name):
                continue
            if store.get_subject(child.name) is None:
                continue
            for _intent_id, job_id in recover_pending(child.name):
                out.append((child.name, job_id))
    except Exception:
        return out
    return out


__all__ = [
    "INTENTS_FILE",
    "dispatch",
    "intents_path",
    "list_intents",
    "public_intent",
    "read_intent",
    "recover_all",
    "recover_pending",
    "retry",
    "stage_text_update",
]


def intents_path(subject_id: str) -> Path:
    return _intents_path(subject_id)
