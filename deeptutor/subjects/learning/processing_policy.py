"""SL-03 explicit processing policy and auto-learning gate.

The default is deliberately conservative and read-only: automatic recognition
and retrieval keep working, but automatic study extraction is off until the
user stores a policy with a finite budget.  GET never creates the policy file.
"""

from __future__ import annotations

from datetime import datetime, timezone
import hashlib
import json
import logging
from pathlib import Path
from typing import Any, Mapping
import uuid

from deeptutor.subjects import json_store, store, workbench_jobs
from deeptutor.subjects.learning import budget_ledger
from deeptutor.subjects.workbench_contracts import require_revision, require_uuid4
from deeptutor.subjects.workbench_errors import WorkbenchCode, WorkbenchError
from deeptutor.subjects.workbench_transactions import rollback_files

logger = logging.getLogger(__name__)

SCHEMA_VERSION = 1
POLICY_FILE = "learning/processing_policy.json"
REQUESTS_FILE = "learning/processing_policy_requests.json"
DEFAULT_REVISION = "pol_default"
DEFAULT_POLICY = {
    "schema_version": SCHEMA_VERSION,
    "revision": DEFAULT_REVISION,
    "auto_extract": False,
    "auto_extract_budget": None,
    "updated_at": None,
}


def _now() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def _path(subject_id: str) -> Path:
    root = store.subject_dir(subject_id)
    return json_store.confined(root, root / POLICY_FILE)


def _requests_path(subject_id: str) -> Path:
    root = store.subject_dir(subject_id)
    return json_store.confined(root, root / REQUESTS_FILE)


def _validate(payload: Any) -> dict[str, Any]:
    if not isinstance(payload, dict):
        raise json_store.corrupt_error(POLICY_FILE, "processing policy is not an object")
    if payload.get("schema_version") != SCHEMA_VERSION:
        raise json_store.corrupt_error(POLICY_FILE, "processing policy schema is unsupported")
    revision = payload.get("revision")
    if not isinstance(revision, str) or not revision:
        raise json_store.corrupt_error(POLICY_FILE, "processing policy revision is invalid")
    auto = payload.get("auto_extract")
    if not isinstance(auto, bool):
        raise json_store.corrupt_error(POLICY_FILE, "processing policy auto_extract is invalid")
    budget = payload.get("auto_extract_budget")
    if auto:
        if not isinstance(budget, dict):
            raise json_store.corrupt_error(POLICY_FILE, "enabled auto policy lacks a budget")
    elif budget is not None:
        raise json_store.corrupt_error(POLICY_FILE, "disabled auto policy has a budget")
    return {
        "schema_version": SCHEMA_VERSION,
        "revision": revision,
        "auto_extract": auto,
        "auto_extract_budget": dict(budget) if isinstance(budget, dict) else None,
        "updated_at": payload.get("updated_at"),
    }


def read_policy(subject_id: str) -> dict[str, Any]:
    """Read-only public policy; missing file means the safe default."""
    path = _path(subject_id)
    text = json_store._read_text(path)
    if text is None:
        return dict(DEFAULT_POLICY)
    try:
        return _validate(json.loads(text))
    except WorkbenchError:
        raise
    except Exception as exc:
        raise WorkbenchError(WorkbenchCode.STORAGE_ERROR, cause=exc) from exc


def _read_requests(subject_id: str) -> dict:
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
    payload["requests"][request_id] = {
        "digest": digest,
        "result": dict(result),
        "at": _now(),
    }
    rows = payload["requests"]
    if len(rows) > 200:
        for key, _value in sorted(rows.items(), key=lambda item: str(item[1].get("at") or ""))[: len(rows) - 200]:
            rows.pop(key, None)
    path = _requests_path(subject_id)
    json_store.make_directory(path.parent)
    json_store.atomic_write_object(path, payload)


def _request_digest(payload: Mapping[str, Any]) -> str:
    return hashlib.sha256(
        json.dumps(payload, ensure_ascii=False, separators=(",", ":"), sort_keys=True).encode("utf-8")
    ).hexdigest()


def _revision(payload: Mapping[str, Any]) -> str:
    raw = json.dumps(
        {
            "auto_extract": bool(payload.get("auto_extract")),
            "auto_extract_budget": payload.get("auto_extract_budget"),
        },
        ensure_ascii=False,
        separators=(",", ":"),
        sort_keys=True,
    ).encode("utf-8")
    return "pol_" + hashlib.sha256(raw).hexdigest()[:32]


def update_policy(
    subject_id: str,
    *,
    request_id: str,
    expected_revision: str,
    auto_extract: bool,
    auto_extract_budget: Mapping[str, Any] | None,
) -> dict[str, Any]:
    request_id = require_uuid4(request_id)
    expected_revision = require_revision(expected_revision, what="policy revision")
    if not isinstance(auto_extract, bool):
        raise WorkbenchError(WorkbenchCode.INVALID_INPUT, detail="auto_extract must be boolean")
    digest = _request_digest(
        {
            "expected_revision": expected_revision,
            "auto_extract": auto_extract,
            "auto_extract_budget": dict(auto_extract_budget) if isinstance(auto_extract_budget, Mapping) else auto_extract_budget,
        }
    )
    root = store.subject_dir(subject_id)
    with json_store.json_transaction(root):
        existing = _read_requests(subject_id)["requests"].get(request_id)
        if isinstance(existing, Mapping):
            if existing.get("digest") != digest:
                raise WorkbenchError(WorkbenchCode.IDEMPOTENCY_CONFLICT)
            result = existing.get("result")
            if isinstance(result, Mapping):
                return {**dict(result), "duplicate": True}
        normalized_budget = None
        if auto_extract:
            if not isinstance(auto_extract_budget, Mapping):
                raise WorkbenchError(WorkbenchCode.INVALID_INPUT, detail="启用自动学习必须设置预算")
            try:
                normalized_budget = budget_ledger.normalize_budget(auto_extract_budget)
            except budget_ledger.BudgetError as exc:
                raise WorkbenchError(WorkbenchCode.INVALID_INPUT, detail=exc.message) from exc
        elif auto_extract_budget is not None:
            raise WorkbenchError(WorkbenchCode.INVALID_INPUT, detail="关闭自动学习时不能设置预算")
        current = read_policy(subject_id)
        if current["revision"] != expected_revision:
            raise WorkbenchError(WorkbenchCode.REVISION_CONFLICT)
        policy = {
            "schema_version": SCHEMA_VERSION,
            "revision": _revision(
                {"auto_extract": auto_extract, "auto_extract_budget": normalized_budget}
            ),
            "auto_extract": auto_extract,
            "auto_extract_budget": normalized_budget,
            "updated_at": _now(),
        }
        with rollback_files([_path(subject_id), _requests_path(subject_id)]):
            json_store.make_directory(_path(subject_id).parent)
            json_store.atomic_write_object(_path(subject_id), policy)
            result = {"policy": policy, "duplicate": False}
            _remember(subject_id, request_id, digest, result)
        return dict(result)


def _uuid4_from_text(value: str) -> str:
    raw = bytearray(hashlib.sha256(value.encode("utf-8")).digest()[:16])
    raw[6] = (raw[6] & 0x0F) | 0x40
    raw[8] = (raw[8] & 0x3F) | 0x80
    return str(uuid.UUID(bytes=bytes(raw)))


def maybe_auto_study(subject_id: str, retrieval_job: Mapping[str, Any]) -> dict[str, Any] | None:
    """Start one explicitly enabled, finite-budget study job after retrieval.

    The default policy is off.  A repeated terminal callback, an existing
    queued/running study job, a missing policy budget or a disabled policy all
    return ``None`` without creating work.  The deterministic request id makes
    a crash between job creation and metadata persistence replay-safe.
    """
    policy = read_policy(subject_id)
    if not policy.get("auto_extract") or not isinstance(policy.get("auto_extract_budget"), Mapping):
        return None
    job_id = str(retrieval_job.get("job_id") or "")
    metadata = retrieval_job.get("metadata") if isinstance(retrieval_job.get("metadata"), Mapping) else {}
    if metadata.get("auto_study_job_id"):
        return None
    material_ids = [
        str(row.get("material_id") or "")
        for row in retrieval_job.get("source_set") or []
        if isinstance(row, Mapping) and row.get("material_id")
    ]
    if "pipeline_material_ids" in metadata:
        selected = metadata.get("pipeline_material_ids")
        if not isinstance(selected, list):
            return None
        scope = {str(item) for item in selected}
        material_ids = [material_id for material_id in material_ids if material_id in scope]
    if not material_ids:
        return None
    active = [
        row
        for row in workbench_jobs.list_job_records(subject_id, kind="study_index")
        if row.get("status") in ("queued", "running")
        and {str(item.get("material_id")) for item in row.get("source_set") or []} & set(material_ids)
    ]
    if active:
        return None
    try:
        from deeptutor.subjects import study_index

        status = study_index.get_status(subject_id)
        result = study_index.create_build_job(
            subject_id,
            material_ids=material_ids,
            expected_revision=str(status["revision"]),
            request_id=_uuid4_from_text(f"auto-study:{job_id}:{policy['revision']}"),
            background_tasks=None,
            authorized_budget=dict(policy["auto_extract_budget"]),
        )
        created = result.get("job") if isinstance(result, Mapping) else None
        if isinstance(created, Mapping):
            try:
                workbench_jobs.update_job(
                    subject_id,
                    job_id,
                    mutate=lambda record: {
                        **record,
                        "metadata": {
                            **(record.get("metadata") if isinstance(record.get("metadata"), dict) else {}),
                            "auto_study_job_id": str(created.get("job_id") or ""),
                        },
                    },
                )
            except Exception:
                pass
            return dict(created)
    except Exception:
        logger.warning("Automatic study task was not created", exc_info=True)
        return None
    return None


__all__ = [
    "DEFAULT_POLICY",
    "DEFAULT_REVISION",
    "POLICY_FILE",
    "maybe_auto_study",
    "read_policy",
    "update_policy",
]
