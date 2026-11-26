"""Subject-level Budget V2 defaults for learning and retrieval jobs.

The settings document stores a *relative* deadline (``deadline_seconds``). A
job creation path materializes that into an absolute ``deadline_at`` exactly
once and freezes it in the job metadata. Missing settings never create a file:
GET and budget resolution return the in-memory defaults.

This module deliberately does not enable automatic extraction. It only owns the
budget defaults; the separate processing-policy switch remains authoritative.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import hashlib
import json
from pathlib import Path
from typing import Any, Mapping

from deeptutor.subjects import json_store, store
from deeptutor.subjects.learning import budget_ledger, contracts
from deeptutor.subjects.workbench_contracts import require_revision, require_uuid4
from deeptutor.subjects.workbench_errors import WorkbenchCode, WorkbenchError
from deeptutor.subjects.workbench_transactions import rollback_files

SCHEMA_VERSION = 1
SETTINGS_FILE = "learning/budget_settings.json"
REQUESTS_FILE = "learning/budget_settings_requests.json"
DEFAULT_REVISION = "bset_default"
REQUESTS_LIMIT = 200


def _now() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def default_learning() -> dict[str, Any]:
    return {
        "version": 2,
        "mode": "limited",
        "max_wire_calls": budget_ledger.DEFAULT_LEARNING_CALLS,
        "max_input_tokens": budget_ledger.DEFAULT_LEARNING_INPUT_TOKENS,
        "max_output_tokens": budget_ledger.DEFAULT_LEARNING_OUTPUT_TOKENS,
        "max_single_output": budget_ledger.DEFAULT_LEARNING_SINGLE_OUTPUT,
        "max_concurrency": budget_ledger.DEFAULT_LEARNING_CONCURRENCY,
        "deadline_seconds": budget_ledger.DEFAULT_LEARNING_DEADLINE_SECONDS,
    }


def default_retrieval() -> dict[str, Any]:
    return {
        "version": 2,
        "mode": "limited",
        "max_wire_calls": budget_ledger.DEFAULT_RETRIEVAL_CALLS,
        "max_input_tokens": budget_ledger.DEFAULT_RETRIEVAL_INPUT_TOKENS,
        "max_output_tokens": budget_ledger.DEFAULT_RETRIEVAL_OUTPUT_TOKENS,
        "max_single_output": budget_ledger.DEFAULT_RETRIEVAL_SINGLE_OUTPUT,
        "max_concurrency": budget_ledger.DEFAULT_RETRIEVAL_CONCURRENCY,
        "deadline_seconds": budget_ledger.DEFAULT_RETRIEVAL_DEADLINE_SECONDS,
    }


def _empty() -> dict[str, Any]:
    learning = default_learning()
    retrieval = default_retrieval()
    return {
        "schema_version": SCHEMA_VERSION,
        "revision": DEFAULT_REVISION,
        "learning_index": learning,
        "retrieval_index": retrieval,
        "updated_at": None,
        "revision_basis": _revision_basis(learning, retrieval),
    }


def _revision_basis(learning: Mapping[str, Any], retrieval: Mapping[str, Any]) -> str:
    return hashlib.sha256(
        json.dumps(
            {"learning_index": dict(learning), "retrieval_index": dict(retrieval)},
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
        ).encode("utf-8")
    ).hexdigest()[:32]


def _revision(learning: Mapping[str, Any], retrieval: Mapping[str, Any]) -> str:
    return "bset_" + _revision_basis(learning, retrieval)


def _path(subject_id: str) -> Path:
    root = store.subject_dir(subject_id)
    return json_store.confined(root, root / SETTINGS_FILE)


def _requests_path(subject_id: str) -> Path:
    root = store.subject_dir(subject_id)
    return json_store.confined(root, root / REQUESTS_FILE)


def _validate_group(value: Any, what: str) -> dict[str, Any]:
    if not isinstance(value, Mapping):
        raise WorkbenchError(WorkbenchCode.INVALID_INPUT, detail=f"{what} 必须是对象")
    group = dict(value)
    group.setdefault("deadline_seconds", None if group.get("mode") == "unlimited" else budget_ledger.DEFAULT_LEARNING_DEADLINE_SECONDS)
    try:
        normalized = contracts.validate_budget_default(group)
        probe = {key: val for key, val in normalized.items() if key != "deadline_seconds"}
        seconds = normalized["deadline_seconds"]
        probe["deadline_at"] = None if seconds is None else (
            datetime.now(timezone.utc).replace(microsecond=0) + timedelta(seconds=seconds)
        ).isoformat().replace("+00:00", "Z")
        budget_ledger.normalize_budget(probe)
    except (ValueError, OverflowError, budget_ledger.BudgetError) as exc:
        raise WorkbenchError(WorkbenchCode.INVALID_INPUT, detail=f"{what} 预算或期限不合法") from exc
    return normalized


def _validate(payload: Any) -> dict[str, Any]:
    if not isinstance(payload, dict):
        raise WorkbenchError(WorkbenchCode.STORAGE_ERROR, detail="预算设置为空")
    if payload.get("schema_version") != SCHEMA_VERSION:
        raise WorkbenchError(WorkbenchCode.STORAGE_ERROR, detail="预算设置版本不支持")
    revision = payload.get("revision")
    if not isinstance(revision, str) or not revision:
        raise WorkbenchError(WorkbenchCode.STORAGE_ERROR, detail="预算设置 revision 非法")
    learning = _validate_group(payload.get("learning_index"), "learning_index")
    retrieval = _validate_group(payload.get("retrieval_index"), "retrieval_index")
    return {
        "schema_version": SCHEMA_VERSION,
        "revision": revision,
        "learning_index": learning,
        "retrieval_index": retrieval,
        "updated_at": payload.get("updated_at"),
        "revision_basis": _revision_basis(learning, retrieval),
    }


def read_settings(subject_id: str) -> dict[str, Any]:
    """Read-only; a missing file yields the in-memory defaults."""
    path = _path(subject_id)
    text = json_store._read_text(path)
    if text is None:
        return _empty()
    try:
        return _validate(json.loads(text))
    except WorkbenchError:
        raise
    except Exception as exc:
        raise WorkbenchError(WorkbenchCode.STORAGE_ERROR, cause=exc) from exc


def _read_requests(subject_id: str) -> dict[str, Any]:
    path = _requests_path(subject_id)
    text = json_store._read_text(path)
    if text is None:
        return {"schema_version": SCHEMA_VERSION, "requests": {}}
    try:
        payload = json.loads(text)
    except Exception as exc:
        raise WorkbenchError(WorkbenchCode.STORAGE_ERROR, cause=exc) from exc
    if not isinstance(payload, dict) or not isinstance(payload.get("requests"), dict):
        raise WorkbenchError(WorkbenchCode.STORAGE_ERROR)
    return payload


def _remember(subject_id: str, request_id: str, digest: str, result: Mapping[str, Any]) -> None:
    payload = _read_requests(subject_id)
    payload["requests"][request_id] = {"digest": digest, "result": dict(result), "at": _now()}
    rows = payload["requests"]
    if len(rows) > REQUESTS_LIMIT:
        for key, _ in sorted(rows.items(), key=lambda item: str(item[1].get("at") or ""))[: len(rows) - REQUESTS_LIMIT]:
            rows.pop(key, None)
    json_store.make_directory(_requests_path(subject_id).parent)
    json_store.atomic_write_object(_requests_path(subject_id), payload)


def _digest(payload: Mapping[str, Any]) -> str:
    return hashlib.sha256(
        json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).hexdigest()


def update_settings(
    subject_id: str,
    *,
    request_id: str,
    expected_revision: str,
    learning_index: Mapping[str, Any] | None = None,
    retrieval_index: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    request_id = require_uuid4(request_id)
    expected_revision = require_revision(expected_revision, what="预算设置 revision")
    if learning_index is None and retrieval_index is None:
        raise WorkbenchError(WorkbenchCode.INVALID_INPUT, detail="至少更新一组预算")
    digest = _digest({
        "expected_revision": expected_revision,
        "learning_index": dict(learning_index) if learning_index is not None else None,
        "retrieval_index": dict(retrieval_index) if retrieval_index is not None else None,
    })
    root = store.subject_dir(subject_id)
    with json_store.json_transaction(root):
        existing = _read_requests(subject_id)["requests"].get(request_id)
        if isinstance(existing, Mapping):
            if existing.get("digest") != digest:
                raise WorkbenchError(WorkbenchCode.IDEMPOTENCY_CONFLICT)
            result = existing.get("result")
            if isinstance(result, Mapping):
                return {**dict(result), "duplicate": True}
        current = read_settings(subject_id)
        if current["revision"] != expected_revision:
            raise WorkbenchError(WorkbenchCode.REVISION_CONFLICT)
        learning = current["learning_index"]
        retrieval = current["retrieval_index"]
        if learning_index is not None:
            incoming = dict(learning_index)
            merged = {**learning, **incoming}
            if incoming.get("mode") == "unlimited":
                for key in ("max_wire_calls", "max_input_tokens", "max_output_tokens"):
                    if key not in incoming:
                        merged[key] = None
                if "deadline_seconds" not in incoming and learning.get("mode") != "unlimited":
                    merged["deadline_seconds"] = None
            elif incoming.get("mode") == "limited" and learning.get("mode") == "unlimited":
                merged = {**default_learning(), **incoming}
            learning = _validate_group(merged, "learning_index")
        if retrieval_index is not None:
            incoming = dict(retrieval_index)
            merged = {**retrieval, **incoming}
            if incoming.get("mode") == "unlimited":
                for key in ("max_wire_calls", "max_input_tokens", "max_output_tokens"):
                    if key not in incoming:
                        merged[key] = None
                if "deadline_seconds" not in incoming and retrieval.get("mode") != "unlimited":
                    merged["deadline_seconds"] = None
            elif incoming.get("mode") == "limited" and retrieval.get("mode") == "unlimited":
                merged = {**default_retrieval(), **incoming}
            retrieval = _validate_group(merged, "retrieval_index")
        revision = _revision(learning, retrieval)
        payload = {
            "schema_version": SCHEMA_VERSION,
            "revision": revision,
            "learning_index": learning,
            "retrieval_index": retrieval,
            "updated_at": _now(),
            "revision_basis": _revision_basis(learning, retrieval),
        }
        with rollback_files([_path(subject_id), _requests_path(subject_id)]):
            json_store.make_directory(_path(subject_id).parent)
            json_store.atomic_write_object(_path(subject_id), payload)
            result = {"settings": payload, "duplicate": False}
            _remember(subject_id, request_id, digest, result)
        return dict(result)


def materialize_budget(
    group: Mapping[str, Any],
    *,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Turn a relative settings group into one frozen V2 job snapshot."""
    deadline_seconds = group.get("deadline_seconds")
    payload = {key: value for key, value in group.items() if key != "deadline_seconds"}
    if deadline_seconds is None and group.get("mode") == "unlimited":
        payload["deadline_at"] = None
    else:
        if deadline_seconds is None:
            deadline_seconds = budget_ledger.DEFAULT_LEARNING_DEADLINE_SECONDS
        payload["deadline_at"] = (
            (now or datetime.now(timezone.utc)) + timedelta(seconds=int(deadline_seconds))
        ).replace(microsecond=0).isoformat().replace("+00:00", "Z")
    try:
        return budget_ledger.normalize_budget(payload, now=now)
    except budget_ledger.BudgetError as exc:
        raise WorkbenchError(WorkbenchCode.INVALID_INPUT, detail=exc.message) from exc


def resolve_learning_budget(subject_id: str, *, now: datetime | None = None) -> dict[str, Any]:
    return materialize_budget(read_settings(subject_id)["learning_index"], now=now)


def resolve_retrieval_budget(subject_id: str, *, now: datetime | None = None) -> dict[str, Any]:
    return materialize_budget(read_settings(subject_id)["retrieval_index"], now=now)


__all__ = [
    "DEFAULT_REVISION",
    "SCHEMA_VERSION",
    "default_learning",
    "default_retrieval",
    "materialize_budget",
    "read_settings",
    "resolve_learning_budget",
    "resolve_retrieval_budget",
    "update_settings",
]
