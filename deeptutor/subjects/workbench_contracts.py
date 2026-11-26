"""Wire contracts shared by the SUB-R1 catalog, jobs, API and UI.

The immutable JSON Schema under ``plans/subject-workbench/schemas.json`` is the
authority for the new objects.  These helpers validate exactly those shapes for
the parts the server emits, add the opaque revisions/page cursors, and keep all
host paths out of public projections.
"""

from __future__ import annotations

import base64
from dataclasses import dataclass
from datetime import datetime, timezone
import hashlib
import json
import re
from typing import Any, Iterable, Mapping, Sequence

KINDS: tuple[str, ...] = ("textbook", "ppt", "assignment", "past_exam", "board", "lecture", "other")
REPRESENTATIONS: tuple[str, ...] = ("document", "recording", "raw_transcript", "cleaned_transcript", "lecture_signals")
INDEX_STATES: tuple[str, ...] = ("not_indexed", "queued", "indexing", "indexed", "failed", "stale", "empty")
JOB_STATUSES: tuple[str, ...] = ("queued", "running", "completed", "failed", "cancelled", "interrupted")
JOB_KINDS: tuple[str, ...] = (
    "retrieval_index",
    "lecture_clean",
    "lecture_emphasis",
    "lesson_emphasis",
    "study_index",
    "page_reprocess",
    "document_parse",
    "document_visual",
    "document_quality_review",
    "document_batch_repair",
    "document_prepare",
    "manual_index_build",
)

MATERIAL_ID_RE = re.compile(r"^mat_[A-Za-z0-9_-]{1,100}$")
LECTURE_ID_RE = re.compile(r"^lec_[A-Za-z0-9_-]{1,100}$")
JOB_ID_RE = re.compile(r"^swj_[A-Za-z0-9_-]{1,100}$")
HASH_RE = re.compile(r"^[0-9a-f]{64}$")
UUID4_RE = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$")
CONTROL_RE = re.compile(r"[\x00-\x1f\x7f]")

MAX_PAGE = 100
DEFAULT_PAGE = 30


def utc_now() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def new_id(prefix: str) -> str:
    import uuid

    return f"{prefix}{uuid.uuid4()}"


def new_revision(prefix: str, payload: Any = None) -> str:
    seed = json.dumps(payload, ensure_ascii=False, sort_keys=True, default=str) if payload is not None else ""
    return f"{prefix}{hashlib.sha256((seed + utc_now() + new_id('')).encode()).hexdigest()[:20]}"


def require_text(value: Any, what: str, *, maximum: int = 256, allow_empty: bool = False) -> str:
    if not isinstance(value, str):
        from .workbench_errors import WorkbenchCode, WorkbenchError

        raise WorkbenchError(WorkbenchCode.INVALID_INPUT, detail=f"{what} must be text")
    text = value.strip()
    if not allow_empty and not text:
        from .workbench_errors import WorkbenchCode, WorkbenchError

        raise WorkbenchError(WorkbenchCode.INVALID_INPUT, detail=f"{what} is required")
    if len(text) > maximum:
        from .workbench_errors import WorkbenchCode, WorkbenchError

        raise WorkbenchError(WorkbenchCode.INVALID_INPUT, detail=f"{what} is too long")
    if CONTROL_RE.search(text):
        from .workbench_errors import WorkbenchCode, WorkbenchError

        raise WorkbenchError(WorkbenchCode.INVALID_INPUT, detail=f"{what} contains control characters")
    return text


def require_uuid4(value: Any) -> str:
    if not isinstance(value, str) or UUID4_RE.fullmatch(value.strip()) is None:
        from .workbench_errors import WorkbenchCode, WorkbenchError

        raise WorkbenchError(WorkbenchCode.INVALID_INPUT, detail="request_id must be a UUID4")
    return value.strip().lower()


def require_revision(value: Any, *, what: str = "expected_revision") -> str:
    if not isinstance(value, str) or not value or len(value) > 256:
        from .workbench_errors import WorkbenchCode, WorkbenchError

        raise WorkbenchError(WorkbenchCode.INVALID_INPUT, detail=f"{what} is required")
    return value


def require_kind(value: Any) -> str:
    if value not in KINDS:
        from .workbench_errors import WorkbenchCode, WorkbenchError

        raise WorkbenchError(WorkbenchCode.INVALID_INPUT, detail="unknown material kind")
    return str(value)


def require_page(limit: Any) -> int:
    if limit is None:
        return DEFAULT_PAGE
    if isinstance(limit, bool):
        from .workbench_errors import WorkbenchCode, WorkbenchError

        raise WorkbenchError(WorkbenchCode.INVALID_INPUT, detail="limit must be an integer")
    try:
        value = int(limit)
    except (TypeError, ValueError):
        from .workbench_errors import WorkbenchCode, WorkbenchError

        raise WorkbenchError(WorkbenchCode.INVALID_INPUT, detail="limit must be an integer") from None
    if value < 1:
        from .workbench_errors import WorkbenchCode, WorkbenchError

        raise WorkbenchError(WorkbenchCode.INVALID_INPUT, detail="limit must be positive")
    return min(value, MAX_PAGE)


def encode_cursor(scope: str, offset: int) -> str:
    raw = json.dumps({"s": scope, "o": int(offset)}, separators=(",", ":")).encode()
    return base64.urlsafe_b64encode(raw).decode().rstrip("=")


def decode_cursor(cursor: str | None, scope: str) -> int:
    if not cursor:
        return 0
    if not isinstance(cursor, str) or len(cursor) > 512:
        from .workbench_errors import WorkbenchCode, WorkbenchError

        raise WorkbenchError(WorkbenchCode.INVALID_INPUT, detail="invalid cursor")
    try:
        padded = cursor + "=" * (-len(cursor) % 4)
        payload = json.loads(base64.urlsafe_b64decode(padded.encode()).decode())
        if not isinstance(payload, dict) or payload.get("s") != scope:
            raise ValueError
        offset = payload.get("o")
        if isinstance(offset, bool) or not isinstance(offset, int) or offset < 0:
            raise ValueError
        return offset
    except Exception:
        from .workbench_errors import WorkbenchCode, WorkbenchError

        raise WorkbenchError(WorkbenchCode.INVALID_INPUT, detail="invalid cursor") from None


def encode_bound_cursor(scope: str, offset: int, version: str) -> str:
    """Cursor explicitly bound to an ordered content/preview revision."""
    raw = json.dumps(
        {"s": scope, "o": int(offset), "v": str(version)[:256]},
        separators=(",", ":"),
    ).encode()
    return base64.urlsafe_b64encode(raw).decode().rstrip("=")


def decode_bound_cursor(cursor: str | None, scope: str, version: str) -> int:
    """Decode a versioned cursor; a version change is a 409, not a new page."""
    if not cursor:
        return 0
    if not isinstance(cursor, str) or len(cursor) > 1024:
        from .workbench_errors import WorkbenchCode, WorkbenchError

        raise WorkbenchError(WorkbenchCode.INVALID_INPUT, detail="invalid cursor")
    try:
        padded = cursor + "=" * (-len(cursor) % 4)
        payload = json.loads(base64.urlsafe_b64decode(padded.encode()).decode())
        if not isinstance(payload, dict) or payload.get("s") != scope:
            raise ValueError
        offset = payload.get("o")
        if isinstance(offset, bool) or not isinstance(offset, int) or offset < 0:
            raise ValueError
    except Exception:
        from .workbench_errors import WorkbenchCode, WorkbenchError

        raise WorkbenchError(WorkbenchCode.INVALID_INPUT, detail="invalid cursor") from None
    if payload.get("v") != str(version)[:256]:
        from .workbench_errors import WorkbenchCode, WorkbenchError

        raise WorkbenchError(WorkbenchCode.REVISION_CONFLICT)
    return offset


def paginate(items: Sequence[dict], *, limit: int, cursor: str | None, scope: str, revision: str) -> dict:
    offset = decode_cursor(cursor, scope)
    page = list(items[offset : offset + limit])
    next_offset = offset + len(page)
    return {
        "items": page,
        "next_cursor": encode_cursor(scope, next_offset) if next_offset < len(items) else None,
        "revision": revision,
    }


_MATERIAL_FIELDS = {
    "material_id",
    "subject_id",
    "revision",
    "filename",
    "kind",
    "representation",
    "sha256",
    "size_bytes",
    "mime_type",
    "kb_name",
    "lecture_id",
    "origin_material_id",
    "index_state",
    "active_job_id",
    "deleted",
    "exam_year",
    "term",
    "created_at",
    "updated_at",
}

_LESSON_MATERIAL_FIELDS = {
    "lesson_id", "publication_id", "content_revision", "provenance_revision", "snapshot_hash",
    "display_name", "coverage", "publication_status", "managed", "lesson_signal_state",
}


def validate_public_material(payload: Mapping[str, Any]) -> dict:
    """Return a public Material with exactly the schema fields."""
    expected = _MATERIAL_FIELDS | (_LESSON_MATERIAL_FIELDS if payload.get("representation") == "lecture_signals" else set())
    if set(payload) != expected:
        from .workbench_errors import WorkbenchCode, WorkbenchError

        raise WorkbenchError(WorkbenchCode.STORAGE_ERROR, detail="material projection fields differ from schema")
    out = dict(payload)
    if not MATERIAL_ID_RE.fullmatch(str(out["material_id"])) or out["kind"] not in KINDS:
        raise ValueError("invalid material identity")
    if out["representation"] not in REPRESENTATIONS or out["index_state"] not in INDEX_STATES:
        raise ValueError("invalid material state")
    if not isinstance(out["deleted"], bool) or not HASH_RE.fullmatch(str(out["sha256"])):
        raise ValueError("invalid material facts")
    if isinstance(out["size_bytes"], bool) or not isinstance(out["size_bytes"], int) or out["size_bytes"] < 0:
        raise ValueError("invalid material size")
    if out["representation"] == "lecture_signals":
        if (out["managed"] is not True or not all(isinstance(out[k], str) and out[k]
                for k in ("lesson_id", "publication_id", "content_revision", "provenance_revision", "display_name"))
                or out["publication_status"] not in {"complete", "partial", "empty", "stale"}
                or not isinstance(out["coverage"], dict) or not isinstance(out["lesson_signal_state"], dict)):
            raise ValueError("invalid lesson material projection")
    return out


LECTURE_ORIGINS: tuple[str, ...] = ("asr", "paste", "legacy")
IMPORT_STATES: tuple[str, ...] = (
    "not_imported",
    "saved",
    "queued",
    "indexing",
    "indexed",
    "failed",
    "stale",
)

_LECTURE_FIELDS = {
    "lecture_id",
    "subject_id",
    "revision",
    "title",
    "origin",
    "asr_job_id",
    "file_index",
    "raw_revision",
    "raw_sha256",
    "clean_revision",
    "import_state",
    "imported_material_id",
    "created_at",
    "updated_at",
    "legacy_source_id",
}


def lecture_view(
    record: Mapping[str, Any],
    *,
    import_state: str | None = None,
    imported_material_id: str | None = None,
) -> dict:
    """Exact public Lecture shape; internal paths and clean caches stay private."""
    state = import_state or str(record.get("import_state") or "not_imported")
    material_id = imported_material_id
    if material_id is None:
        material_id = record.get("imported_material_id")
    out = {
        "lecture_id": str(record.get("lecture_id") or ""),
        "subject_id": str(record.get("subject_id") or ""),
        "revision": str(record.get("revision") or ""),
        "title": str(record.get("title") or "")[:255],
        "origin": str(record.get("origin") or ""),
        "asr_job_id": record.get("asr_job_id"),
        "file_index": record.get("file_index"),
        "raw_revision": str(record.get("raw_revision") or ""),
        "raw_sha256": str(record.get("raw_sha256") or ""),
        "clean_revision": record.get("clean_revision"),
        "import_state": state,
        "imported_material_id": material_id,
        "created_at": str(record.get("created_at") or ""),
        "updated_at": str(record.get("updated_at") or ""),
        "legacy_source_id": record.get("legacy_source_id"),
    }
    if set(out) != _LECTURE_FIELDS:
        raise ValueError("lecture projection fields differ from schema")
    if LECTURE_ID_RE.fullmatch(out["lecture_id"]) is None:
        raise ValueError("invalid lecture id")
    if out["origin"] not in LECTURE_ORIGINS or out["import_state"] not in IMPORT_STATES:
        raise ValueError("invalid lecture state")
    if not HASH_RE.fullmatch(out["raw_sha256"]):
        raise ValueError("invalid lecture source digest")
    if out["file_index"] is not None and (
        isinstance(out["file_index"], bool)
        or not isinstance(out["file_index"], int)
        or out["file_index"] < 0
    ):
        raise ValueError("invalid lecture file index")
    if out["imported_material_id"] is not None and (
        not isinstance(out["imported_material_id"], str)
        or MATERIAL_ID_RE.fullmatch(out["imported_material_id"]) is None
    ):
        raise ValueError("invalid imported material id")
    return out


_LECTURE_SOURCE_FIELDS = {
    "source_id",
    "origin",
    "title",
    "file_name",
    "asr_job_id",
    "file_index",
    "raw_sha256",
    "available",
    "reason",
    "registered_lecture_id",
}


def lecture_source_view(record: Mapping[str, Any]) -> dict:
    out = {key: record.get(key) for key in _LECTURE_SOURCE_FIELDS}
    if set(out) != _LECTURE_SOURCE_FIELDS:
        raise ValueError("lecture source projection fields differ from schema")
    if out["origin"] not in ("asr", "legacy"):
        raise ValueError("invalid lecture source origin")
    if not isinstance(out["source_id"], str) or not out["source_id"]:
        raise ValueError("invalid lecture source id")
    if not HASH_RE.fullmatch(str(out["raw_sha256"])):
        raise ValueError("invalid lecture source digest")
    if not isinstance(out["available"], bool):
        raise ValueError("invalid lecture source availability")
    if out["reason"] not in (None, "source_missing", "source_changed"):
        raise ValueError("invalid lecture source reason")
    out["title"] = str(out.get("title") or "")[:255]
    out["file_name"] = str(out.get("file_name") or "")[:255]
    return out


def coverage_view(
    *,
    total: int,
    successful: int = 0,
    failed: int = 0,
    unprocessed: int | None = None,
    unsupported: int = 0,
    processed: int | None = None,
    state: str | None = None,
    windows_attempted: int | None = None,
    windows_succeeded: int | None = None,
    windows_failed: int | None = None,
    windows_unprocessed: int | None = None,
    windows_planned: int | None = None,
    windows_expanded: int | None = None,
    leaves_attempted: int | None = None,
    leaves_succeeded: int | None = None,
    leaves_failed: int | None = None,
    leaves_unprocessed: int | None = None,
    scope: str | None = None,
) -> dict:
    total = max(0, int(total))
    successful = max(0, int(successful))
    failed = max(0, int(failed))
    unsupported = max(0, int(unsupported))
    processed = successful + failed + unsupported if processed is None else max(0, int(processed))
    unprocessed = max(0, total - processed) if unprocessed is None else max(0, int(unprocessed))
    if state is None:
        if processed == 0:
            state = "not_started"
        elif failed or unprocessed:
            state = "partial" if successful else "failed"
        else:
            state = "complete"
    if state not in ("complete", "partial", "failed", "not_started"):
        raise ValueError("invalid coverage state")
    out = {
        "processed": processed,
        "successful": successful,
        "failed": failed,
        "unprocessed": unprocessed,
        "unsupported": unsupported,
        "total": total,
        "state": state,
    }
    for key, value in (
        ("windows_attempted", windows_attempted),
        ("windows_succeeded", windows_succeeded),
        ("windows_failed", windows_failed),
        ("windows_unprocessed", windows_unprocessed),
        ("windows_planned", windows_planned),
        ("windows_expanded", windows_expanded),
        ("leaves_attempted", leaves_attempted),
        ("leaves_succeeded", leaves_succeeded),
        ("leaves_failed", leaves_failed),
        ("leaves_unprocessed", leaves_unprocessed),
    ):
        if value is not None:
            out[key] = max(0, int(value))
    if scope is not None:
        out["scope"] = str(scope)[:64]
    return out


@dataclass(frozen=True)
class SourceVersion:
    material_id: str
    material_revision: str
    sha256: str

    def public(self) -> dict:
        return {
            "material_id": self.material_id,
            "material_revision": self.material_revision,
            "sha256": self.sha256,
        }


@dataclass
class JobView:
    job_id: str
    subject_id: str
    revision: str
    kind: str
    status: str
    phase: str
    progress: dict
    source_revision: str
    source_set: list[dict]
    error: dict | None
    retryable: bool
    can_retry: bool
    can_cancel: bool
    cancel_requested: bool
    attempt: int
    created_at: str
    updated_at: str
    coverage: dict | None = None
    diagnostics: list[dict] | None = None
    diagnostics_overflow: int = 0
    stop_reason: dict | None = None
    budget: dict | None = None

    def public(self) -> dict:
        return {
            "job_id": self.job_id,
            "subject_id": self.subject_id,
            "revision": self.revision,
            "kind": self.kind,
            "status": self.status,
            "phase": self.phase,
            "progress": self.progress,
            "source_revision": self.source_revision,
            "source_set": self.source_set,
            "error": self.error,
            "retryable": self.retryable,
            "can_retry": self.can_retry,
            "can_cancel": self.can_cancel,
            "cancel_requested": self.cancel_requested,
            "attempt": self.attempt,
            "created_at": self.created_at,
            "updated_at": self.updated_at,
            "coverage": self.coverage,
            "diagnostics": list(self.diagnostics or []),
            "diagnostics_overflow": int(self.diagnostics_overflow),
            "stop_reason": self.stop_reason,
            "budget": self.budget,
        }


def job_view(record: Mapping[str, Any]) -> dict:
    """Project a stored job record onto JobView (never leaks internals)."""
    status = str(record.get("status") or "queued")
    coverage = dict(record["coverage"]) if isinstance(record.get("coverage"), dict) else None
    completed_partial = (
        status == "completed"
        and str(record.get("kind") or "") in (
            "study_index",
            "page_reprocess",
            "document_parse",
            "document_visual",
            "document_quality_review",
            "document_batch_repair",
        )
        and bool(coverage and coverage.get("state") == "partial")
        and (record.get("kind") != "document_batch_repair" or bool(record.get("retryable")))
    )
    diagnostics = [
        dict(row)
        for row in (record.get("diagnostics") or [])[:256]
        if isinstance(row, dict)
    ]
    stop_reason = record.get("stop_reason") if isinstance(record.get("stop_reason"), dict) else None
    metadata = record.get("metadata")
    budget = (
        dict(metadata.get("budget_summary"))
        if isinstance(metadata, Mapping) and isinstance(metadata.get("budget_summary"), Mapping)
        else None
    )
    result = JobView(
        job_id=str(record["job_id"]),
        subject_id=str(record["subject_id"]),
        revision=str(record["revision"]),
        kind=str(record.get("kind") or "retrieval_index"),
        status=status,
        phase=str(record.get("phase") or "queued")[:256],
        progress={
            "processed": int((record.get("progress") or {}).get("processed") or 0),
            "total": int((record.get("progress") or {}).get("total") or 0),
            "unit": str((record.get("progress") or {}).get("unit") or "files"),
        },
        source_revision=str(record.get("source_revision") or ""),
        source_set=[dict(item) for item in (record.get("source_set") or [])],
        error=dict(record["error"]) if isinstance(record.get("error"), dict) else None,
        retryable=bool(record.get("retryable")),
        can_retry=status in ("failed", "interrupted", "cancelled") or completed_partial,
        can_cancel=status in ("queued", "running"),
        cancel_requested=bool(record.get("cancel_requested")),
        attempt=int(record.get("attempt") or 1),
        created_at=str(record.get("created_at") or utc_now()),
        updated_at=str(record.get("updated_at") or utc_now()),
        coverage=coverage,
        diagnostics=diagnostics,
        diagnostics_overflow=int(record.get("diagnostics_overflow") or 0),
        stop_reason=stop_reason,
        budget=budget,
    ).public()
    # An upload worker verifies the entire KB source set, but its preparation
    # result describes only the materials selected in this upload.
    metadata = record.get("metadata")
    targets = metadata.get("pipeline_material_ids") if isinstance(metadata, Mapping) else None
    if isinstance(targets, list):
        source_ids = {row["material_id"] for row in result["source_set"]}
        result["target_material_ids"] = [mid for mid in targets if isinstance(mid, str) and mid in source_ids]
    if record.get("kind") == "document_prepare" and isinstance(metadata, Mapping):
        prepared = metadata.get("prepare_results") or []
        states = {key: 0 for key in ("ready", "partial", "failed", "unsupported", "unprocessed")}
        for row in prepared:
            if isinstance(row, Mapping):
                state = row.get("state")
                states[state if state in states else "unprocessed"] += 1
        result["base_parse_summary"] = {"finished": bool(metadata.get("prepare_completed")), **states}
    if isinstance(metadata, Mapping) and isinstance(metadata.get("auto_repair"), Mapping):
        from deeptutor.subjects.document_auto_repair import public_state

        result["auto_repair"] = public_state(metadata["auto_repair"])
    if isinstance(metadata, Mapping) and isinstance(metadata.get("index_state"), str):
        result["index_state"] = metadata["index_state"]
    return result


def source_set(materials: Iterable[Mapping[str, Any]]) -> list[dict]:
    out = [
        SourceVersion(
            material_id=str(item["material_id"]),
            material_revision=str(item["revision"]),
            sha256=str(item["sha256"]),
        ).public()
        for item in materials
        if str(item.get("sha256") or "") and not item.get("deleted")
    ]
    out.sort(key=lambda item: item["material_id"])
    return out


def fingerprint_sources(items: Sequence[Mapping[str, Any]]) -> str:
    payload = [[str(i["material_id"]), str(i["material_revision"]), str(i["sha256"])] for i in items]
    return hashlib.sha256(json.dumps(payload, separators=(",", ":")).encode()).hexdigest()


__all__ = [
    "CONTROL_RE",
    "DEFAULT_PAGE",
    "HASH_RE",
    "INDEX_STATES",
    "JOB_ID_RE",
    "JOB_KINDS",
    "JOB_STATUSES",
    "KINDS",
    "LECTURE_ID_RE",
    "LECTURE_ORIGINS",
    "IMPORT_STATES",
    "MATERIAL_ID_RE",
    "MAX_PAGE",
    "REPRESENTATIONS",
    "JobView",
    "SourceVersion",
    "UUID4_RE",
    "coverage_view",
    "decode_bound_cursor",
    "decode_cursor",
    "encode_bound_cursor",
    "encode_cursor",
    "fingerprint_sources",
    "job_view",
    "lecture_source_view",
    "lecture_view",
    "new_id",
    "new_revision",
    "paginate",
    "require_kind",
    "require_page",
    "require_revision",
    "require_text",
    "require_uuid4",
    "source_set",
    "utc_now",
    "validate_public_material",
]
