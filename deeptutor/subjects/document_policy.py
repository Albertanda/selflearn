"""Subject-scoped document processing policy.

This is intentionally separate from ``learning/processing_policy.py`` (whose
``auto_extract`` switch authorizes study extraction).  A document policy only
authorizes one automatic repair round after a *new, already-authorized* parse.
"""
from __future__ import annotations

from collections.abc import Mapping
import hashlib
import json
from pathlib import Path
import re
from typing import Any

from deeptutor.subjects import json_store, store
from deeptutor.subjects.workbench_contracts import require_uuid4, utc_now
from deeptutor.subjects.workbench_errors import WorkbenchCode, WorkbenchError

SCHEMA_VERSION = 1
DEFAULT_AUTO_REPAIR = True
DEFAULT_REVISION = "dpol_default"
_REVISION = re.compile(r"^dpol_[0-9a-f]{32}$")


def _path(subject_id: str) -> Path:
    return store.subject_dir(subject_id) / "document_policy.json"


def _requests_path(subject_id: str) -> Path:
    return store.subject_dir(subject_id) / "document_policy_requests.json"


def _digest(value: Any) -> str:
    return hashlib.sha256(
        json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).hexdigest()


def _revision(enabled: bool) -> str:
    return "dpol_" + hashlib.sha256(
        f"document-policy-v1\0{bool(enabled)}".encode("utf-8")
    ).hexdigest()[:32]


def _view(enabled: bool, *, updated_at: str | None = None) -> dict[str, Any]:
    return {
        "schema_version": SCHEMA_VERSION,
        "revision": _revision(enabled),
        "auto_repair_after_parse": bool(enabled),
        "updated_at": updated_at,
    }


def _read(subject_id: str) -> dict[str, Any]:
    text = json_store._read_text(_path(subject_id))
    if text is None:
        return {
            "schema_version": SCHEMA_VERSION,
            "revision": DEFAULT_REVISION,
            "auto_repair_after_parse": DEFAULT_AUTO_REPAIR,
            "updated_at": None,
        }
    try:
        value = json_store._strict_loads(text, source=_path(subject_id))
        if (
            not isinstance(value, Mapping)
            or value.get("schema_version") != SCHEMA_VERSION
            or type(value.get("auto_repair_after_parse")) is not bool
            or value.get("revision") != _revision(bool(value["auto_repair_after_parse"]))
        ):
            raise ValueError("invalid document policy")
        return {
            "schema_version": SCHEMA_VERSION,
            "revision": str(value["revision"]),
            "auto_repair_after_parse": bool(value["auto_repair_after_parse"]),
            "updated_at": value.get("updated_at"),
        }
    except Exception as exc:
        raise WorkbenchError(WorkbenchCode.STORAGE_ERROR, detail="文档处理策略文件损坏", cause=exc) from exc


def read_policy(subject_id: str) -> dict[str, Any]:
    """GET is read-only: a missing file returns defaults without creating it."""
    return _read(subject_id)


def snapshot(subject_id: str) -> dict[str, Any]:
    value = _read(subject_id)
    return {
        "version": 1,
        "enabled": bool(value["auto_repair_after_parse"]),
        "policy_revision": str(value["revision"]),
        "source": "subject" if _path(subject_id).exists() else "default",
    }


def resolve(subject_id: str, explicit: bool | None) -> dict[str, Any]:
    if explicit is not None and type(explicit) is not bool:
        raise WorkbenchError(WorkbenchCode.INVALID_INPUT, detail="auto_repair_after_parse 必须是严格布尔值")
    policy = snapshot(subject_id)
    enabled = bool(policy["enabled"] if explicit is None else explicit)
    result = {
        "version": 1,
        "enabled": enabled,
        "policy_revision": policy["policy_revision"],
        "source": "request" if explicit is not None else policy["source"],
    }
    if enabled:
        from deeptutor.subjects import document_auto_repair, source_ocr

        result["model_ref"] = document_auto_repair._model_ref()
        result["ocr_identity"] = source_ocr.current_ocr_identity()
    return result


def _requests(subject_id: str) -> dict[str, Any]:
    text = json_store._read_text(_requests_path(subject_id))
    if text is None:
        return {}
    try:
        value = json_store._strict_loads(text, source=_requests_path(subject_id))
        if not isinstance(value, dict):
            raise ValueError("invalid request history")
        return value
    except Exception as exc:
        raise WorkbenchError(WorkbenchCode.STORAGE_ERROR, detail="文档策略请求历史损坏", cause=exc) from exc


def update_policy(
    subject_id: str,
    *,
    request_id: str,
    expected_revision: str,
    auto_repair_after_parse: bool,
) -> dict[str, Any]:
    request_id = require_uuid4(request_id)
    if type(auto_repair_after_parse) is not bool:
        raise WorkbenchError(WorkbenchCode.INVALID_INPUT, detail="auto_repair_after_parse 必须是严格布尔值")
    if not isinstance(expected_revision, str) or not expected_revision:
        raise WorkbenchError(WorkbenchCode.INVALID_INPUT, detail="expected_revision 非法")
    digest = _digest({"request_id": request_id, "expected_revision": expected_revision,
                      "auto_repair_after_parse": auto_repair_after_parse})
    requests = _requests(subject_id)
    prior = requests.get(request_id)
    if isinstance(prior, Mapping):
        if prior.get("digest") != digest:
            raise WorkbenchError(WorkbenchCode.IDEMPOTENCY_CONFLICT)
        return dict(prior["result"])
    with json_store.json_transaction(store.subject_dir(subject_id)):
        requests = _requests(subject_id)
        prior = requests.get(request_id)
        if isinstance(prior, Mapping):
            if prior.get("digest") != digest:
                raise WorkbenchError(WorkbenchCode.IDEMPOTENCY_CONFLICT)
            return dict(prior["result"])
        current = _read(subject_id)
        if expected_revision != current["revision"]:
            raise WorkbenchError(WorkbenchCode.REVISION_CONFLICT)
        result = _view(auto_repair_after_parse, updated_at=utc_now())
        from deeptutor.subjects.workbench_transactions import rollback_files

        with rollback_files([_path(subject_id), _requests_path(subject_id)]):
            json_store.atomic_write_object(_path(subject_id), {
                "schema_version": SCHEMA_VERSION,
                "revision": result["revision"],
                "auto_repair_after_parse": auto_repair_after_parse,
                "updated_at": result["updated_at"],
            })
            requests[request_id] = {"digest": digest, "result": result}
            json_store.atomic_write_object(_requests_path(subject_id), requests)
    return result


__all__ = [
    "DEFAULT_AUTO_REPAIR", "DEFAULT_REVISION", "SCHEMA_VERSION",
    "read_policy", "snapshot", "resolve", "update_policy",
]
