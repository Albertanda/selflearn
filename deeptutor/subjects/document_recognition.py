"""Independent document-recognition candidates and explicit adoption.

This module is deliberately separate from the retrieval index.  A job parses
into a job-private directory, normalizes the complete parser IR, evaluates
deterministic quality, seals an immutable ``ParseRevision`` and registers the
candidate on the job.  Nothing becomes current until :func:`adopt_candidate`
runs under the subject write lease.

The worker never calls ``source_preparation._parse_source``: that helper
publishes a result to the global parser cache, which legacy readers may scan
before the user has reviewed the candidate.  ``ParseService.parse_into`` is the
only parsing entry used for new work.  A ``force=false`` exact cache hit is
copied into the private candidate and is never rewritten.
"""

from __future__ import annotations

import asyncio
from contextlib import suppress
from copy import deepcopy
from dataclasses import replace
import hashlib
import io
import json
import logging
import os
from pathlib import Path
import re
import shutil
import tempfile
import threading
from typing import Any, Mapping, Sequence

from deeptutor.services.parsing import cache, recognition_quality
from deeptutor.services.parsing import recognition_contracts as contracts
from deeptutor.services.parsing.recognition_normalize import normalize_blocks
from deeptutor.services.parsing.service import ParseService
from deeptutor.subjects import (
    document_state,
    json_store,
    material_catalog,
    material_reader,
    material_text,
    store,
    subject_operations,
    workbench_jobs,
)
from deeptutor.subjects.workbench_contracts import (
    coverage_view,
    decode_bound_cursor,
    encode_bound_cursor,
    job_view,
    require_revision,
    require_uuid4,
    utc_now,
)
from deeptutor.subjects.workbench_errors import WorkbenchCode, WorkbenchError

logger = logging.getLogger(__name__)

PARSE_ADAPTER_VERSION = "doc-adapter-v1"
PARSE_NORMALIZER_VERSION = "doc-normalize-v1"
PARSE_QUALITY_VERSION = recognition_quality.QUALITY_VERSION
MAX_PAGES = None  # historical compatibility; max_pages=None means the full physical source
MAX_CANDIDATE_PAGE_ISSUES = 1000
MAX_ADOPTION_RECEIPTS = 1000
WORK_DIR = "document_parse_work"
REQUESTS_NAME = "document_parse_requests.json"
PAGE_MAP_NAME = "page_assets.json"
SCHEMA_VERSION = 1
PARSE_KIND = "document_parse"
VISUAL_KIND = "document_visual"
_IMAGE_SUFFIXES = frozenset({".png", ".jpg", ".jpeg", ".webp"})
_CANCELLED = object()

_CANCELS: dict[str, threading.Event] = {}
_CANCELS_LOCK = threading.Lock()
_TASKS: set[asyncio.Task] = set()


class _CandidateCancelled(RuntimeError):
    pass


def _sha_file(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _sha_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _atomic_bytes(path: Path, data: bytes) -> None:
    json_store.make_directory(path.parent)
    fd, name = tempfile.mkstemp(prefix=".doc-recognition-", dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
            os.fchmod(handle.fileno(), 0o600)
        os.replace(name, path)
    finally:
        with suppress(FileNotFoundError):
            Path(name).unlink()


def _record(subject_id: str, material_id: str) -> dict:
    try:
        record, _revision, _legacy = material_catalog.find_material(
            subject_id, material_id
        )
    except WorkbenchError as exc:
        if exc.code in {
            WorkbenchCode.MATERIAL_NOT_FOUND,
            WorkbenchCode.JOB_NOT_FOUND,
        }:
            raise WorkbenchError(WorkbenchCode.DOC_NOT_FOUND, cause=exc) from exc
        raise
    if record.get("deleted"):
        raise WorkbenchError(WorkbenchCode.DOC_NOT_FOUND)
    return dict(record)


def _source_path(subject_id: str, record: Mapping[str, Any]) -> Path:
    try:
        return material_reader.resolve_material_file(subject_id, record)
    except Exception as exc:
        raise WorkbenchError(
            WorkbenchCode.DOC_SOURCE_CHANGED, cause=exc
        ) from exc


def _verify_source(
    subject_id: str,
    record: Mapping[str, Any],
    *,
    expected_revision: str | None = None,
    expected_sha: str | None = None,
) -> Path:
    current, _catalog, _legacy = material_catalog.find_material(
        subject_id, str(record["material_id"])
    )
    if (
        current.get("deleted")
        or str(current.get("revision") or "")
        != str(expected_revision if expected_revision is not None else record.get("revision") or "")
        or str(current.get("sha256") or "")
        != str(expected_sha if expected_sha is not None else record.get("sha256") or "")
    ):
        raise WorkbenchError(WorkbenchCode.DOC_SOURCE_CHANGED)
    path = _source_path(subject_id, current)
    actual = _sha_file(path)
    if actual != str(current.get("sha256") or ""):
        raise WorkbenchError(WorkbenchCode.DOC_SOURCE_CHANGED)
    if expected_sha is not None and actual != expected_sha:
        raise WorkbenchError(WorkbenchCode.DOC_SOURCE_CHANGED)
    return path


def _event_key(subject_id: str, job_id: str) -> str:
    return f"{subject_id}:{job_id}"


def cancel_event_for_tests(subject_id: str, job_id: str) -> threading.Event:
    key = _event_key(subject_id, job_id)
    with _CANCELS_LOCK:
        event = _CANCELS.get(key)
        if event is None:
            event = threading.Event()
            _CANCELS[key] = event
        return event


def _cleanup_event(subject_id: str, job_id: str) -> None:
    with _CANCELS_LOCK:
        _CANCELS.pop(_event_key(subject_id, job_id), None)


def _job_cancel_requested(subject_id: str, job_id: str) -> bool:
    event = cancel_event_for_tests(subject_id, job_id)
    if event.is_set():
        return True
    try:
        return bool(workbench_jobs.read_job(subject_id, job_id).get("cancel_requested"))
    except WorkbenchError:
        return True


def _request_digest(scope: str, payload: Any) -> str:
    return material_catalog.request_digest(scope, payload)


def _current_identity(
    subject_id: str, material_id: str, record: Mapping[str, Any]
) -> dict:
    try:
        return material_text.current_text_identity(
            subject_id, material_id, record=record
        )
    except WorkbenchError as exc:
        if exc.code == WorkbenchCode.SOURCE_CHANGED:
            raise WorkbenchError(
                WorkbenchCode.DOC_SOURCE_CHANGED, cause=exc
            ) from exc
        raise


def _settings_readonly() -> dict:
    return material_reader._read_document_parsing_readonly()


def _text_engine_request() -> dict:
    from deeptutor.services.parsing.engines.factory import get_parser

    parser = get_parser("text_only")
    return {
        "engine": "text_only",
        "backend_mode": "builtin",
        "model_version": None,
        "language": "auto",
        "is_ocr": False,
        "enable_formula": False,
        "enable_table": False,
        "parser_signature": parser.signature({}).hash(),
        "adapter_version": PARSE_ADAPTER_VERSION,
        "normalizer_version": PARSE_NORMALIZER_VERSION,
        "quality_version": PARSE_QUALITY_VERSION,
    }


def _mineru_request(
    *,
    backend_mode: str,
    model_version: str,
    language: str,
    is_ocr: bool,
    enable_formula: bool,
    enable_table: bool,
) -> dict:
    from deeptutor.services.parsing.engines.factory import get_parser
    from deeptutor.services.parsing.engines.mineru.config import resolve_mineru_config_readonly

    base = resolve_mineru_config_readonly()
    config = replace(
        base,
        mode=backend_mode,
        model_version=model_version,
        language=language,
        is_ocr=is_ocr,
        enable_formula=enable_formula,
        enable_table=enable_table,
    )
    parser = get_parser("mineru")
    return {
        "engine": "mineru",
        "backend_mode": backend_mode,
        "model_version": model_version,
        "language": language,
        "is_ocr": is_ocr,
        "enable_formula": enable_formula,
        "enable_table": enable_table,
        "parser_signature": parser.signature(config).hash(),
        "adapter_version": PARSE_ADAPTER_VERSION,
        "normalizer_version": PARSE_NORMALIZER_VERSION,
        "quality_version": PARSE_QUALITY_VERSION,
    }


def _deepseek_request(purpose: str | None = None) -> dict:
    from deeptutor.services.parsing.engines.deepseek.engine import DeepSeekParser
    parser = DeepSeekParser()
    config = parser.resolve_config_readonly()
    if purpose is not None:
        config = replace(config, purpose=purpose)
    return {**_text_engine_request(), "engine": "deepseek", "backend_mode": "cloud",
            "model_version": config.purpose, "is_ocr": config.purpose == "rich_layout_recognition",
            "enable_formula": True, "enable_table": True,
            "parser_signature": parser.signature(config).hash()}


def _request_for_current_settings() -> dict | None:
    settings = _settings_readonly()
    engine = str(settings.get("engine") or "text_only")
    if engine == "text_only":
        return _text_engine_request()
    if engine == "deepseek":
        return _deepseek_request()
    if engine != "mineru":
        return None
    slice_ = dict((settings.get("engines") or {}).get("mineru") or {})
    return _mineru_request(
        backend_mode=str(slice_.get("mode") or "local"),
        model_version=str(slice_.get("model_version") or "pipeline"),
        language=str(slice_.get("language") or "auto"),
        is_ocr=bool(slice_.get("is_ocr", False)),
        enable_formula=bool(slice_.get("enable_formula", True)),
        enable_table=bool(slice_.get("enable_table", True)),
    )


def _engine_ready(request: Mapping[str, Any]) -> tuple[bool, str]:
    try:
        parser, config = _validate_frozen_request(request)
        report = parser.is_ready(config)
        return bool(report.ready), "" if report.ready else str(report.reason or "unavailable")
    except Exception:
        return False, "unavailable"


def _formats_for(request: Mapping[str, Any]) -> tuple[list[str], bool, str]:
    try:
        parser, config = _validate_frozen_request(request)
        formats = sorted(ParseService._supported_formats(parser, config))
        ready, reason = _engine_ready(request)
        return formats, ready, reason
    except Exception:
        return [], False, "unavailable"


def capabilities() -> dict:
    """Read-only engine/format/scope capabilities; never contacts a provider."""

    options: list[dict] = []
    text_request = _text_engine_request()
    formats, ready, reason = _formats_for(text_request)
    options.append(
        {
            "option_id": "text_only",
            "label": "内置文本解析",
            "request": text_request,
            "formats": formats,
            "available": ready,
            "reason": reason,
            "scope": "all_or_pages",
        }
    )
    settings = _settings_readonly()
    slice_ = dict((settings.get("engines") or {}).get("mineru") or {})
    for mode, mode_label in (("cloud", "MinerU 云端"), ("local", "MinerU 本地")):
        for model in ("pipeline", "vlm"):
            request = _mineru_request(
                backend_mode=mode,
                model_version=model,
                language=str(slice_.get("language") or "auto"),
                is_ocr=bool(model == "vlm"),
                enable_formula=bool(slice_.get("enable_formula", True)),
                enable_table=bool(slice_.get("enable_table", True)),
            )
            formats, ready, reason = _formats_for(request)
            options.append(
                {
                    "option_id": f"mineru_{mode}_{model}",
                    "label": f"{mode_label} · {model}" + (" · OCR" if model == "vlm" else ""),
                    "request": request,
                    "formats": formats,
                    "available": ready,
                    "reason": reason,
                    # PDF page scope is supported even when this same backend
                    # also accepts whole PPTX files (see page_ranges by format).
                    "scope": "all_or_pages",
                }
            )
    for purpose, label in (("text_recognition", "文字提取 / 识别"), ("rich_layout_recognition", "版面识别")):
        request = _deepseek_request(purpose)
        formats, ready, reason = _formats_for(request)
        options.append({"option_id": f"deepseek_{purpose}", "label": f"DeepSeek · {label}",
                        "request": request, "formats": formats, "available": ready,
                        "reason": reason, "scope": "all_or_pages"})
    desired = _request_for_current_settings()
    from deeptutor.subjects import document_visual

    visual = document_visual.visual_models()
    return {
        "schema_version": SCHEMA_VERSION,
        "options": options,
        "desired_engine_request": desired,
        "max_pages": None,
        "max_pages_enforced": False,
        "max_blocks": contracts.MAX_BLOCKS,
        "max_text_codepoints": contracts.MAX_TEXT_CODEPOINTS,
        "max_asset_bytes": contracts.MAX_ASSET_BYTES,
        "max_asset_total_bytes": 200 * 1024 * 1024,
        "page_ranges": {
            "pdf": "all_or_pages",
            "pptx": "all_only",
            "image": "single_unit",
        },
        "visual_remediation": {
            "available": bool(visual["available"]),
            "reason": str(visual.get("reason") or ""),
            "models": visual["models"],
            "limits": visual["limits"],
        },
    }


def _validate_frozen_request(value: Any) -> tuple[Any, Any]:
    try:
        request = contracts.validate_engine_request(value)
    except contracts.RecognitionContractError as exc:
        raise WorkbenchError(
            WorkbenchCode.DOC_ARTIFACT_INVALID, detail=str(exc)
        ) from exc
    expected = {
        "adapter_version": PARSE_ADAPTER_VERSION,
        "normalizer_version": PARSE_NORMALIZER_VERSION,
        "quality_version": PARSE_QUALITY_VERSION,
    }
    if any(request[key] != number for key, number in expected.items()):
        raise WorkbenchError(
            WorkbenchCode.DOC_ARTIFACT_INVALID,
            detail="frozen strategy version is not supported",
        )
    from deeptutor.services.parsing.engines.factory import get_parser
    from deeptutor.services.parsing.types import ParserError

    try:
        parser = get_parser(str(request["engine"]))
        config = ParseService._config_for(parser, request)
        actual = parser.signature(config).hash()
    except ParserError as exc:
        raise WorkbenchError(
            WorkbenchCode.DOC_REVISION_CONFLICT,
            detail="frozen parser configuration changed",
            cause=exc,
        ) from exc
    except Exception as exc:
        raise WorkbenchError(
            WorkbenchCode.DOC_PARSER_UNAVAILABLE,
            detail="frozen parser is unavailable",
            cause=exc,
        ) from exc
    if actual != str(request["parser_signature"]):
        raise WorkbenchError(
            WorkbenchCode.DOC_REVISION_CONFLICT,
            detail="frozen parser signature changed",
        )
    return parser, config


def _validate_request_for_source(
    request: Mapping[str, Any], source: Path
) -> tuple[Any, Any]:
    parser, config = _validate_frozen_request(request)
    formats = ParseService._supported_formats(parser, config)
    suffix = source.suffix.lower()
    if formats and suffix not in formats:
        raise WorkbenchError(
            WorkbenchCode.DOC_UNSUPPORTED,
            detail=f"{suffix or 'this file'} is not supported by the selected backend",
        )
    return parser, config


def _source_units(path: Path) -> list[dict]:
    try:
        return recognition_quality.source_units(path)
    except Exception:
        return []


def _page_numbers(pages: Sequence[Any]) -> list[int]:
    out: list[int] = []
    for raw in pages:
        if type(raw) is not int or raw < 1:
            raise WorkbenchError(
                WorkbenchCode.DOC_LIMIT_EXCEEDED,
                detail="pages must be positive one-based integers",
            )
        if raw in out:
            raise WorkbenchError(WorkbenchCode.DOC_LIMIT_EXCEEDED, detail="duplicate page")
        out.append(raw)
    return sorted(out)


def _catalog_revision(subject_id: str) -> str:
    _rows, revision, _legacy = material_catalog.effective_materials(
        subject_id, include_deleted=True
    )
    return str(revision or "none")


def create_parse_job(
    subject_id: str,
    material_id: str,
    *,
    request_id: str,
    expected_material_revision: str,
    expected_effective_text_signature: str,
    engine_request: Mapping[str, Any],
    scope: str,
    pages: Sequence[int],
    force: bool,
    allow_fallback: bool,
    max_pages: int | None = None,
    auto_repair_after_parse: bool | None = None,
    auto_repair_budget: Mapping[str, Any] | None = None,
    auto_repair_snapshot: Mapping[str, Any] | None = None,
    auto_repair_resume_of: str | None = None,
    request_digest_override: str | None = None,
    background_tasks: Any = None,
    retry_of: str | None = None,
    attempt: int = 1,
) -> dict:
    """Create one candidate job. It changes neither current text nor cache."""

    request_id = require_uuid4(request_id)
    expected_material_revision = require_revision(
        expected_material_revision, what="expected_material_revision"
    )
    expected_effective_text_signature = require_revision(
        expected_effective_text_signature, what="expected_effective_text_signature"
    )
    if scope not in {"all", "pages"}:
        raise WorkbenchError(WorkbenchCode.INVALID_INPUT, detail="invalid scope")
    if max_pages is not None and (
        isinstance(max_pages, bool) or not isinstance(max_pages, int) or max_pages < 1
    ):
        raise WorkbenchError(WorkbenchCode.DOC_LIMIT_EXCEEDED)
    from deeptutor.subjects import document_policy

    clean_pages = _page_numbers(pages)
    if scope == "all" and clean_pages:
        raise WorkbenchError(WorkbenchCode.INVALID_INPUT, detail="all scope cannot list pages")
    if scope == "pages" and not clean_pages:
        raise WorkbenchError(WorkbenchCode.INVALID_INPUT, detail="pages scope needs pages")
    if max_pages is not None and len(clean_pages) > max_pages:
        raise WorkbenchError(WorkbenchCode.DOC_BUDGET_EXHAUSTED)

    request = contracts.validate_engine_request(dict(engine_request))
    digest = _request_digest(
        "document_parse_request_v2",
        {
            "material_id": material_id,
            "material_revision": expected_material_revision,
            "expected_effective_text_signature": expected_effective_text_signature,
            "engine_request": request,
            "scope": scope,
            "pages": clean_pages,
            "force": bool(force),
            "allow_fallback": bool(allow_fallback),
            "max_pages": max_pages,
            "auto_repair_after_parse": auto_repair_after_parse,
            "auto_repair_budget": auto_repair_budget,
            "retry_of": retry_of,
        },
    )
    digest = request_digest_override or digest
    prior = workbench_jobs.lookup_result(subject_id, request_id, digest)
    if prior is not None:
        return {"job": prior, "duplicate": True}

    record = _record(subject_id, material_id)
    if str(record.get("revision") or "") != expected_material_revision:
        raise WorkbenchError(WorkbenchCode.DOC_REVISION_CONFLICT)
    auto_policy = dict(auto_repair_snapshot) if auto_repair_snapshot is not None else document_policy.resolve(subject_id, auto_repair_after_parse)
    if auto_repair_budget is not None:
        from deeptutor.subjects.learning import budget_ledger

        try:
            auto_policy["authorized_budget"] = budget_ledger.normalize_budget(auto_repair_budget)
        except budget_ledger.BudgetError as exc:
            raise WorkbenchError(WorkbenchCode.INVALID_INPUT, detail=exc.message) from exc

    source = _verify_source(subject_id, record)
    from deeptutor.utils.document_validator import DocumentValidator

    if source.stat().st_size > DocumentValidator.MAX_FILE_SIZE:
        raise WorkbenchError(WorkbenchCode.DOC_LIMIT_EXCEEDED)
    suffix = source.suffix.lower()
    if scope == "pages" and suffix != ".pdf":
        raise WorkbenchError(
            WorkbenchCode.DOC_UNSUPPORTED,
            detail="selected-page scope is available for PDF only",
        )
    parser, config = _validate_request_for_source(request, source)
    if not force:
        cached = cache.lookup(
            _cache_root(),
            cache.source_hash_from_path(source),
            str(request["parser_signature"]),
        )
    else:
        cached = None
    if cached is None:
        readiness = parser.is_ready(config)
        if not readiness.ready:
            raise WorkbenchError(
                WorkbenchCode.DOC_PARSER_UNAVAILABLE,
                detail="selected parser is not ready",
            )
    units = _source_units(source)
    total_units = len(units) if units else None
    if scope == "all" and max_pages is not None and total_units is not None and total_units > max_pages:
        raise WorkbenchError(
            WorkbenchCode.DOC_BUDGET_EXHAUSTED,
            detail="physical unit count exceeds the explicit max_pages limit",
        )
    if clean_pages and total_units is not None and clean_pages[-1] > total_units:
        raise WorkbenchError(WorkbenchCode.DOC_LIMIT_EXCEEDED, detail="page out of range")

    identity = _current_identity(subject_id, material_id, record)
    if str(identity["effective_text_signature"]) != expected_effective_text_signature:
        raise WorkbenchError(WorkbenchCode.DOC_REVISION_CONFLICT)


    metadata = {
        "material_id": material_id,
        "expected_material_revision": expected_material_revision,
        "expected_source_sha256": str(record.get("sha256") or ""),
        "expected_effective_text_signature": expected_effective_text_signature,
        "engine_request": request,
        "scope": scope,
        "pages": clean_pages,
        "force": bool(force),
        "allow_fallback": bool(allow_fallback),
        "max_pages": max_pages,
        "auto_repair": {
            "version": 1,
            "enabled": bool(auto_policy["enabled"]),
            "policy_revision": auto_policy["policy_revision"],
            "status": "not_started" if auto_policy["enabled"] else "disabled",
            "reason": "" if auto_policy["enabled"] else "policy_disabled",
            "primary_parse_revision": None,
            "primary_artifact_sha256": None,
            "repair_job_id": None,
            "repaired_candidate_parse_revision": None,
            "target_count": 0,
            "succeeded": 0,
            "failed": 0,
            "unsupported": 0,
            "unprocessed": 0,
            "budget_ref": None,
            "model_ref": auto_policy.get("model_ref"),
            "ocr_identity": auto_policy.get("ocr_identity"),
            **({"authorized_budget": auto_policy["authorized_budget"]} if auto_policy.get("authorized_budget") else {}),
        },
        "auto_repair_resume_of": auto_repair_resume_of,
        "candidate_parse_revision": None,
        "candidate_artifact_sha256": None,
        "candidate_quality": None,
        "candidate_coverage": None,
        "cache_hit": False,
        "fallback_used": False,
        "usage": {
            "parse_calls": 0,
            "cache_hits": 0,
            "fallback_calls": 0,
        },
    }
    total = len(clean_pages) or total_units or 1
    created = workbench_jobs.create_job(
        subject_id,
        kind=PARSE_KIND,
        kb_name="",
        source_revision=_catalog_revision(subject_id),
        source_set=[
            {
                "material_id": material_id,
                "material_revision": expected_material_revision,
                "sha256": str(record.get("sha256") or ""),
            }
        ],
        task_id="",
        materials_dir="",
        expected_source_fingerprint=str(record.get("sha256") or ""),
        request_id=request_id,
        request_digest=digest,
        attempt=attempt,
        retry_of=retry_of,
        phase="queued",
        progress_total=total,
        progress_unit="files",
        coverage=coverage_view(total=total, state="not_started", scope=scope),
        metadata=metadata,
        exclusive_key=f"document_parse:{material_id}",
    )
    if created.get("duplicate"):
        return {"job": created["job"], "duplicate": True}
    job_id = str(created["job"]["job_id"])
    try:
        if background_tasks is not None and hasattr(background_tasks, "add_task"):
            background_tasks.add_task(run_document_parse_job, subject_id, job_id)
        else:
            _start_worker(subject_id, job_id)
    except BaseException as exc:
        workbench_jobs.complete_job(
            subject_id,
            job_id,
            status="failed",
            phase="scheduler_failed",
            error_code="workbench_doc_parser_unavailable",
            error_message="文档识别任务未能启动，请重试。",
        )
        raise WorkbenchError(WorkbenchCode.STORAGE_ERROR, cause=exc) from exc
    return {
        "job": public_document_job(workbench_jobs.read_job(subject_id, job_id)),
        "duplicate": False,
    }


def retry_parse_job(
    subject_id: str,
    job_id: str,
    *,
    request_id: str,
    expected_revision: str,
    budget: Mapping[str, Any] | None = None,
    background_tasks: Any = None,
) -> dict:
    digest = _request_digest("document_retry_v2", {"job_id": job_id, "expected_revision": expected_revision, "budget": budget})
    prior = workbench_jobs.lookup_result(subject_id, request_id, digest)
    if prior is not None:
        return {"job": prior, "duplicate": True}
    old = workbench_jobs.read_job(subject_id, job_id)
    if old.get("kind") not in {PARSE_KIND, VISUAL_KIND}:
        raise WorkbenchError(WorkbenchCode.INVALID_INPUT)
    if old.get("revision") != require_revision(expected_revision):
        raise WorkbenchError(WorkbenchCode.DOC_REVISION_CONFLICT)
    if old.get("status") not in {"failed", "interrupted", "cancelled"} and not (
        old.get("status") == "completed"
        and str(old.get("phase") or "") == "completed_partial"
    ):
        raise WorkbenchError(WorkbenchCode.INVALID_INPUT, detail="job is not retryable")
    metadata = old.get("metadata") if isinstance(old.get("metadata"), dict) else {}
    if old.get("kind") == VISUAL_KIND:
        return create_visual_job(
            subject_id,
            str(metadata.get("material_id") or ""),
            request_id=request_id,
            expected_material_revision=str(metadata.get("expected_material_revision") or ""),
            expected_effective_text_signature=str(
                metadata.get("expected_effective_text_signature") or ""
            ),
            base_parse_revision=str(metadata.get("base_parse_revision") or ""),
            model_ref=metadata.get("model_ref") or {},
            selection={"mode": "failed", "prior_job_id": job_id, "targets": []},
            force=bool(metadata.get("force")),
            budget=budget,
            request_digest_override=digest,
            background_tasks=background_tasks,
            retry_of=job_id,
            attempt=int(old.get("attempt") or 1) + 1,
        )
    return create_parse_job(
        subject_id,
        str(metadata.get("material_id") or ""),
        request_id=request_id,
        expected_material_revision=str(metadata.get("expected_material_revision") or ""),
        expected_effective_text_signature=str(
            metadata.get("expected_effective_text_signature") or ""
        ),
        engine_request=metadata.get("engine_request") or {},
        scope=str(metadata.get("scope") or "all"),
        pages=metadata.get("pages") or [],
        force=bool(metadata.get("force")),
        allow_fallback=bool(metadata.get("allow_fallback")),
        max_pages=metadata.get("max_pages"),
        auto_repair_snapshot=metadata.get("auto_repair") or {"enabled": False, "policy_revision": "legacy_task"},
        auto_repair_resume_of=job_id if metadata.get("candidate_parse_revision") else None,
        auto_repair_budget=budget,
        request_digest_override=digest,
        background_tasks=background_tasks,
        retry_of=job_id,
        attempt=int(old.get("attempt") or 1) + 1,
    )


def create_visual_job(*args: Any, **kwargs: Any) -> dict:
    """Route to the DOC-R3 visual worker without importing it at module load."""

    from deeptutor.subjects import document_visual

    return document_visual.create_visual_job(*args, **kwargs)


def _start_worker(subject_id: str, job_id: str) -> None:
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        return
    task = loop.create_task(run_document_parse_job(subject_id, job_id))
    _TASKS.add(task)

    def _done(done: asyncio.Task) -> None:
        _TASKS.discard(done)
        with suppress(asyncio.CancelledError, Exception):
            done.result()

    task.add_done_callback(_done)


async def _drain(operation: asyncio.Task) -> None:
    while not operation.done():
        try:
            await asyncio.shield(operation)
        except asyncio.CancelledError:
            continue
        except BaseException:
            break
    if not operation.cancelled():
        with suppress(BaseException):
            operation.exception()


def _cancel_check(subject_id: str, job_id: str) -> None:
    if _job_cancel_requested(subject_id, job_id):
        raise _CandidateCancelled()


def _finish_job(
    subject_id: str,
    job_id: str,
    *,
    status: str,
    phase: str,
    error_code: str | None = None,
    error_message: str | None = None,
    coverage: Mapping[str, Any] | None = None,
    processed: int | None = None,
) -> None:
    with suppress(Exception):
        workbench_jobs.complete_job(
            subject_id,
            job_id,
            status=status,
            phase=phase,
            error_code=error_code,
            error_message=error_message,
            coverage=coverage,
            processed=processed,
        )


def _metadata(record: Mapping[str, Any]) -> dict:
    return dict(record.get("metadata") or {})


async def run_document_parse_job(subject_id: str, job_id: str) -> None:
    event = cancel_event_for_tests(subject_id, job_id)
    owned = asyncio.current_task()
    if owned is not None:
        _TASKS.add(owned)
    lease = None
    try:
        try:
            job = workbench_jobs.claim_job(subject_id, job_id)
        except WorkbenchError:
            return
        if job.get("status") == "cancelled":
            return
        meta = _metadata(job)
        if not meta.get("material_id"):
            raise WorkbenchError(WorkbenchCode.DOC_ARTIFACT_INVALID)
        record = _record(subject_id, str(meta["material_id"]))
        _verify_source(
            subject_id,
            record,
            expected_revision=str(meta.get("expected_material_revision") or ""),
            expected_sha=str(meta.get("expected_source_sha256") or ""),
        )
        lease = subject_operations.acquire_activity(subject_id, kind="document-parse")
        _cancel_check(subject_id, job_id)
        # A queued request must not silently take a newer manual/adopted base.
        identity = _current_identity(subject_id, str(meta["material_id"]), record)
        if identity["effective_text_signature"] != meta.get("expected_effective_text_signature"):
            raise WorkbenchError(WorkbenchCode.DOC_REVISION_CONFLICT)
        from deeptutor.subjects import document_auto_repair

        async def generate_or_resume():
            if meta.get("auto_repair_resume_of"):
                result = document_auto_repair.resumed_primary(subject_id, meta)
                if result is not None:
                    document_auto_repair.adopt_retry_plan(subject_id, job_id, meta["auto_repair_resume_of"])
                    return result
            return await asyncio.to_thread(_generate_candidate, subject_id, job_id, meta, record)

        operation = asyncio.create_task(generate_or_resume())
        try:
            result = await asyncio.shield(operation)
        except asyncio.CancelledError:
            event.set()
            await _drain(operation)
            _finish_job(
                subject_id,
                job_id,
                status="interrupted",
                phase="interrupted",
                error_code="workbench_dependency_unavailable",
                error_message="服务关闭，文档识别任务已中断，请重试。",
            )
            raise
        if result is _CANCELLED or _job_cancel_requested(subject_id, job_id):
            _finish_job(
                subject_id,
                job_id,
                status="cancelled",
                phase="cancelled",
                coverage=coverage_view(
                    total=int((job.get("progress") or {}).get("total") or 1),
                    state="not_started",
                    scope=str(meta.get("scope") or "all"),
                ),
            )
            return
        candidate = dict(result)
        _verify_source(
            subject_id,
            record,
            expected_revision=str(meta.get("expected_material_revision") or ""),
            expected_sha=str(meta.get("expected_source_sha256") or ""),
        )
        if _job_cancel_requested(subject_id, job_id):
            _finish_job(
                subject_id,
                job_id,
                status="cancelled",
                phase="cancelled",
            )
            return
        updated = workbench_jobs.update_job(
            subject_id,
            job_id,
            mutate=lambda row: {
                **row,
                "phase": "candidate_ready",
                "progress": {
                    **(row.get("progress") or {}),
                    "processed": int((row.get("progress") or {}).get("total") or 1),
                },
                "metadata": {
                    **(_metadata(row)),
                    **candidate["metadata"],
                    "finished_at": utc_now(),
                },
            },
        )
        candidate_status = (
            "failed" if candidate["coverage_state"] == "failed" else "completed"
        )
        if candidate_status == "completed":
            from deeptutor.subjects import document_auto_repair

            auto_state = await document_auto_repair.run_primary_round(
                subject_id, job_id, str(meta.get("material_id") or ""),
                str((updated.get("metadata") or {}).get("candidate_parse_revision") or ""),
            )
            if auto_state.get("status") in {"failed", "completed_partial", "interrupted"}:
                candidate["coverage_state"] = "partial"
        if _job_cancel_requested(subject_id, job_id):
            _finish_job(subject_id, job_id, status="cancelled", phase="cancelled")
            return
        _finish_job(
            subject_id,
            job_id,
            status=candidate_status,
            phase=(
                "candidate_failed"
                if candidate_status == "failed"
                else "completed_partial"
                if candidate["coverage_state"] == "partial"
                else "completed"
            ),
            coverage=coverage_view(
                total=candidate["total_units"],
                successful=candidate["recognized_units"],
                failed=candidate["failed_units"],
                unsupported=candidate["unsupported_units"],
                state=candidate["coverage_state"],
                scope=str(meta.get("scope") or "all"),
            ),
            error_code=(
                "workbench_doc_artifact_invalid"
                if candidate_status == "failed"
                else None
            ),
            error_message=(
                "识别没有产生可采用正文，当前正文保持不变。"
                if candidate_status == "failed"
                else None
            ),
            processed=candidate["total_units"],
        )
    except _CandidateCancelled:
        _finish_job(
            subject_id,
            job_id,
            status="cancelled",
            phase="cancelled",
        )
    except asyncio.CancelledError:
        event.set()
        _finish_job(
            subject_id,
            job_id,
            status="interrupted",
            phase="interrupted",
            error_code="workbench_dependency_unavailable",
            error_message="服务关闭，文档识别任务已中断，请重试。",
        )
        raise
    except WorkbenchError as exc:
        logger.warning(
            "Document recognition job failed: %s",
            exc.code.value,
            exc_info=exc.cause,
        )
        spec = exc.spec
        _finish_job(
            subject_id,
            job_id,
            status="failed",
            phase="failed",
            error_code=f"workbench_{exc.code.value}",
            error_message=spec.message,
        )
    except BaseException as exc:
        logger.warning(
            "Document recognition job crashed: %s", type(exc).__name__, exc_info=True
        )
        _finish_job(
            subject_id,
            job_id,
            status="failed",
            phase="failed",
            error_code="workbench_doc_parser_unavailable",
            error_message="文档识别未完成，当前正文保持不变。",
        )
    finally:
        if lease is not None:
            with suppress(Exception):
                lease.release()
        if owned is not None:
            _TASKS.discard(owned)
        _cleanup_event(subject_id, job_id)


async def shutdown_document_workers() -> int:
    tasks = [
        task
        for task in list(_TASKS)
        if not task.done() and task is not asyncio.current_task()
    ]
    for task in tasks:
        task.cancel()
    if tasks:
        await asyncio.gather(*tasks, return_exceptions=True)
    return len(tasks)


# ---------------------------------------------------------------------------
# Candidate generation (worker thread; never publishes to the legacy cache)


def _cache_root() -> Path:
    return ParseService()._cache_root()


def _cached_ir(request: Mapping[str, Any], source: Path) -> dict | None:
    source_hash = cache.source_hash_from_path(source)
    hit = cache.lookup(
        _cache_root(), source_hash, str(request["parser_signature"])
    )
    if hit is None:
        return None
    try:
        markdown, blocks, asset_dir = cache.load_ir(hit)
    except (OSError, UnicodeError, ValueError):
        return None
    normalized = normalize_blocks(blocks, seed="cache-validation", default_unit="slide" if source.suffix.lower() == ".pptx" else "page")
    measured = recognition_quality.analyze_document(source, normalized.blocks)
    if source.suffix.lower() in {".pdf", ".pptx"} and not measured["coverage"]["complete"]:
        return None
    return {
        "markdown": markdown,
        "blocks": blocks,
        "asset_dir": asset_dir,
        "workdir": hit,
        "cache_hit": True,
    }


def _subpdf(source: Path, pages: Sequence[int], target: Path) -> None:
    import pymupdf

    document = pymupdf.open(source)
    try:
        if not pages or pages[-1] > document.page_count:
            raise WorkbenchError(WorkbenchCode.DOC_LIMIT_EXCEEDED)
        output = pymupdf.open()
        try:
            for page in pages:
                output.insert_pdf(document, from_page=page - 1, to_page=page - 1)
            output.save(target)
        finally:
            output.close()
    finally:
        document.close()


def _parse_once(
    subject_id: str,
    job_id: str,
    meta: Mapping[str, Any],
    record: Mapping[str, Any],
    source: Path,
    work_dir: Path,
    *,
    request: Mapping[str, Any] | None = None,
    force: bool | None = None,
    phase: str = "primary",
) -> dict:
    frozen = dict(request or meta["engine_request"])
    _validate_request_for_source(frozen, source)
    effective_force = bool(meta.get("force")) if force is None else bool(force)
    pages = [int(item) for item in meta.get("pages") or []]
    scope = str(meta.get("scope") or "all")
    _cancel_check(subject_id, job_id)
    if not effective_force and scope == "all":
        cached = _cached_ir(frozen, source)
        if cached is not None:
            return {
                **cached,
                "local_to_original": None,
                "usage": {"parse_calls": 0, "cache_hits": 1, "fallback_calls": 0},
            }
    parse_source = source
    local_to_original: dict[int, int] | None = None
    if scope == "pages" and pages:
        sub_path = work_dir / f"{phase}-pages.pdf"
        _subpdf(source, pages, sub_path)
        parse_source = sub_path
        local_to_original = {index + 1: page for index, page in enumerate(pages)}
    target = work_dir / f"{phase}-parse"
    _cancel_check(subject_id, job_id)
    parsed = ParseService().parse_into(
        parse_source,
        target,
        engine=str(frozen["engine"]),
        config_override=frozen,
    )
    _cancel_check(subject_id, job_id)
    return {
        "markdown": parsed.markdown,
        "blocks": parsed.blocks,
        "asset_dir": parsed.asset_dir,
        "workdir": parsed.workdir,
        "cache_hit": False,
        "local_to_original": local_to_original,
        "usage": {
            "parse_calls": 1,
            "cache_hits": 0,
            "fallback_calls": 1 if phase == "fallback" else 0,
        },
    }


def _fallback_request(primary: Mapping[str, Any]) -> dict | None:
    if primary.get("engine") != "mineru" or primary.get("model_version") != "pipeline":
        return None
    return _mineru_request(
        backend_mode=str(primary["backend_mode"]),
        model_version="vlm",
        language=str(primary["language"]),
        is_ocr=True,
        enable_formula=bool(primary["enable_formula"]),
        enable_table=bool(primary["enable_table"]),
    )


def _should_fallback(report: Mapping[str, Any]) -> bool:
    if report.get("quality") == "unreadable":
        return True
    for issue in report.get("issues") or []:
        if not isinstance(issue, Mapping):
            continue
        if issue.get("code") in {
            "replacement_character",
            "isolated_surrogate",
            "control_character",
        } and issue.get("severity") == "error":
            return True
    return False


def _legacy_engine_request(projection: Mapping[str, Any]) -> dict:
    engine = str(projection.get("actual_engine") or "")
    signature = str(projection.get("actual_parser_signature") or "")
    mode = str(projection.get("actual_backend_mode") or "")
    model = projection.get("actual_model_version")
    if engine == "text_only" and signature:
        request = _text_engine_request()
        request["parser_signature"] = signature
        return request
    if engine == "deepseek" and signature:
        request = _deepseek_request(str(model or "text_recognition"))
        request["parser_signature"] = signature
        return request
    if engine == "mineru" and signature and mode in {"cloud", "local"}:
        request = _mineru_request(
            backend_mode=mode,
            model_version=str(model or "pipeline"),
            language="auto",
            is_ocr=False,
            enable_formula=True,
            enable_table=True,
        )
        request["parser_signature"] = signature
        return request
    raise WorkbenchError(
        WorkbenchCode.DOC_UNSUPPORTED,
        detail="legacy baseline cannot be represented without inventing a parser identity",
    )


def _legacy_baseline_document(
    subject_id: str,
    record: Mapping[str, Any],
    projection: Mapping[str, Any],
    work_dir: Path,
    *,
    allow_local_pptx: bool = False,
) -> dict:
    effective = projection
    source_sha = str(record.get("sha256") or "")
    identity = str(
        effective.get("effective_text_signature")
        or effective.get("artifact_sha256")
        or source_sha
    )
    pptx = Path(str(record.get("filename") or "")).suffix.lower() == ".pptx"
    # Managed presentations may have a page draft and an OOXML inventory, but no
    # adopted parser IR. An explicitly requested region job can still use the
    # original file. Seal a local parser result distinct from any official revision.
    local_native = (
        allow_local_pptx and pptx and effective.get("parse_selection") == "unavailable"
        and not effective.get("selection_error") and not effective.get("actual_engine")
        and not effective.get("blocks") and not effective.get("parse_revision")
    )
    if local_native:
        identity = "original-pptx-local:" + _text_engine_request()["parser_signature"]
    parse_revision = "dprev_" + hashlib.sha256(
        f"legacy-baseline\0{record['material_id']}\0{source_sha}\0{identity}".encode()
    ).hexdigest()[:32]
    catalog = None
    if pptx:
        from deeptutor.services.parsing import pptx_formula_objects
        catalog = pptx_formula_objects.objects_for_material(subject_id, record)
        if catalog:
            parse_revision = "dprev_" + hashlib.sha256(
                f"{parse_revision}:{pptx_formula_objects.catalog_digest(catalog)}".encode()
            ).hexdigest()[:32]
    path = document_state.document_path(
        subject_id, str(record["material_id"]), parse_revision
    )
    if path.is_file():
        try:
            return document_state.read_parse_revision(
                subject_id, str(record["material_id"]), parse_revision
            )
        except document_state.DocumentStateError:
            pass
    if local_native:
        from deeptutor.services.parsing import get_parse_service
        from deeptutor.services.parsing.types import ParserError

        source = _verify_source(subject_id, record)
        try:
            native = get_parse_service().parse_into(
                source, work_dir / "original-native", engine="text_only", config_override={},
            )
        except (ParserError, ValueError, OSError) as exc:
            raise WorkbenchError(WorkbenchCode.DOC_UNSUPPORTED,
                                 detail="无法读取原始幻灯片中的文字和公式，请提供版式参考 PDF。", cause=exc) from exc
        _verify_source(subject_id, record)
        effective = {
            "actual_engine": native.engine, "actual_parser_signature": native.parser_signature,
            "blocks": material_reader._blocks_from_ir(native.markdown, native.blocks, default_unit="slide"),
            "quality": "unknown",
        }
    request = _legacy_engine_request(effective)
    blocks: list[dict] = []
    raw_blocks = [row for row in effective.get("blocks") or [] if isinstance(row, Mapping)]
    for index, row in enumerate(raw_blocks):
        text = str(row.get("text") or "")
        if not text:
            continue
        page = row.get("page") if type(row.get("page")) is int else None
        slide = row.get("slide") if type(row.get("slide")) is int else None
        source_id = str(row.get("id") or f"legacy_{index}")[:160]
        blocks.append(
            {
                "block_id": f"doc_base_{hashlib.sha256(f'{parse_revision}:{index}'.encode()).hexdigest()[:24]}",
                "order": len(blocks),
                "kind": "text",
                "text": text,
                "page": page,
                "slide": slide,
                "bbox": None,
                "source_block_ids": [source_id],
                "asset_ids": [],
                "formula_source": "none",
                "issues": [],
                "review": "unreviewed",
            }
        )
    pages = [
        dict(row)
        for row in effective.get("quality_pages") or []
        if isinstance(row, Mapping) and (type(row.get("page")) is int or type(row.get("slide")) is int)
    ]
    units = []
    for row in pages:
        state = {
            "complete": "recognized",
            "warning": "needs_review",
            "needs_review": "needs_review",
            "unreadable": "unprocessed",
            "empty": "empty_confirmed",
        }.get(str(row.get("status") or ""), "unprocessed")
        units.append({"page": row.get("page"), "slide": row.get("slide"), "state": state})
    quality_state = (
        "pass"
        if str(effective.get("quality") or "") == "complete" and units
        else "unknown"
        if not units
        else "needs_review"
    )
    issues: list[dict] = []
    for raw in effective.get("document_issues") or []:
        if not isinstance(raw, Mapping) or raw.get("code") not in contracts.QUALITY_CODES:
            continue
        issues.append(dict(raw))
    document = {
        "schema_version": contracts.SCHEMA_VERSION,
        "parse_revision": parse_revision,
        "material_id": str(record["material_id"]),
        "material_revision": str(record.get("revision") or ""),
        "source_sha256": source_sha,
        "engine_request": request,
        "base_parse_revision": None,
        "original_pages": [],
        "blocks": blocks,
        "coverage": {
            "total": len(units) if units else None,
            "units": units,
            "complete": bool(units and not any(row["state"] in {"unprocessed", "failed"} for row in units)),
        },
        "quality": quality_state,
        "issues": issues,
        "review": "unreviewed",
        "assets": [],
        "created_at": utc_now(),
        "artifact_sha256": "0" * 64,
    }
    if catalog:
        catalog = pptx_formula_objects.with_block_alignment(catalog, blocks)
        document["formula_objects_sha256"] = pptx_formula_objects.catalog_digest(catalog)
    document["artifact_sha256"] = contracts.artifact_digest(document)
    document = contracts.validate_parse_revision(document)
    stage = work_dir / f"baseline-{parse_revision}"
    if stage.exists():
        shutil.rmtree(stage, ignore_errors=True)
    assets = stage / document_state.ASSETS_DIR
    json_store.make_directory(assets)
    if catalog:
        json_store.atomic_write_object(stage / "formula_objects.json", catalog)
    json_store.atomic_write_object(stage / document_state.DOCUMENT_NAME, document)
    json_store.atomic_write_object(
        stage / document_state.MANIFEST_NAME,
        document_state.seal_manifest(document),
    )
    revision = document_state.revision_dir(
        subject_id, str(record["material_id"]), parse_revision
    )
    json_store.make_directory(revision.parent)
    if revision.exists():
        shutil.rmtree(stage, ignore_errors=True)
    else:
        try:
            os.replace(stage, revision)
        except OSError:
            # Another request can freeze this same deterministic baseline first.
            if not revision.is_dir():
                raise
    return document_state.read_parse_revision(
        subject_id, str(record["material_id"]), parse_revision
    )


def _baseline(
    subject_id: str,
    record: Mapping[str, Any],
    work_dir: Path,
) -> dict | None:
    material_id = str(record["material_id"])
    try:
        pinned = document_state.pinned_revision(subject_id, record)
    except document_state.DocumentStateError as exc:
        if exc.code == document_state.SOURCE_CHANGED:
            raise WorkbenchError(
                WorkbenchCode.DOC_SOURCE_CHANGED, cause=exc
            ) from exc
        raise WorkbenchError(
            WorkbenchCode.DOC_ARTIFACT_INVALID, cause=exc
        ) from exc
    if pinned is not None:
        return pinned
    for loader in (
        lambda: material_reader.source_blocks(subject_id, material_id),
        lambda: material_text.resolve_material_text(subject_id, material_id),
    ):
        try:
            projection = loader()
        except WorkbenchError as exc:
            if exc.code == WorkbenchCode.SOURCE_CHANGED:
                raise WorkbenchError(
                    WorkbenchCode.DOC_SOURCE_CHANGED, cause=exc
                ) from exc
            continue
        except Exception:
            continue
        if projection.get("status") == "available" and (projection.get("blocks") or any(
            row.get("slide") and row.get("reason") == "no_text_visual"
            for row in projection.get("quality_pages") or []
        )):
            return _legacy_baseline_document(
                subject_id, record, projection, work_dir
            )
    # No old body is not a reason to fabricate one. A pages-scoped candidate is
    # still useful, with all out-of-range physical units marked unprocessed.
    return None


def _mime_from_bytes(data: bytes) -> str | None:
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if data.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if len(data) >= 12 and data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp"
    return None


def _verify_image_bytes(data: bytes, mime: str) -> None:
    from PIL import Image

    if _mime_from_bytes(data) != mime:
        raise WorkbenchError(WorkbenchCode.DOC_ARTIFACT_INVALID, detail="asset mime mismatch")
    try:
        with Image.open(io.BytesIO(data)) as image:
            image.verify()
        with Image.open(io.BytesIO(data)) as image:
            image.load()
    except Exception as exc:
        raise WorkbenchError(
            WorkbenchCode.DOC_ARTIFACT_INVALID, detail="asset image cannot be decoded", cause=exc
        ) from exc


def _read_asset_file(path: Path, *, mime: str, expected_sha: str) -> bytes:
    if path.is_symlink() or not path.is_file():
        raise WorkbenchError(WorkbenchCode.DOC_ARTIFACT_INVALID)
    try:
        size = path.stat().st_size
    except OSError as exc:
        raise WorkbenchError(WorkbenchCode.DOC_ARTIFACT_INVALID, cause=exc) from exc
    if not 1 <= size <= contracts.MAX_ASSET_BYTES:
        raise WorkbenchError(WorkbenchCode.DOC_LIMIT_EXCEEDED)
    data = path.read_bytes()
    if len(data) != size:
        raise WorkbenchError(WorkbenchCode.DOC_ARTIFACT_INVALID)
    if _sha_bytes(data) != expected_sha:
        raise WorkbenchError(WorkbenchCode.DOC_ARTIFACT_INVALID)
    _verify_image_bytes(data, mime)
    return data


def _write_asset(directory: Path, asset_id: str, data: bytes) -> None:
    path = json_store.confined(directory, directory / asset_id)
    if path.exists():
        existing = path.read_bytes()
        if existing != data:
            raise WorkbenchError(WorkbenchCode.DOC_ARTIFACT_INVALID)
        return
    _atomic_bytes(path, data)


def _add_asset(
    assets: list[dict],
    seen: set[str],
    *,
    asset_id: str,
    data: bytes,
    mime: str,
) -> None:
    sha = _sha_bytes(data)
    if asset_id != f"asset_{sha}" or len(data) > contracts.MAX_ASSET_BYTES:
        raise WorkbenchError(WorkbenchCode.DOC_LIMIT_EXCEEDED)
    _verify_image_bytes(data, mime)
    if asset_id in seen:
        return
    seen.add(asset_id)
    assets.append(
        {
            "asset_id": asset_id,
            "sha256": sha,
            "mime_type": mime,
            "bytes": len(data),
        }
    )


def _render_pdf_pages(
    source: Path,
    pages: Sequence[int],
    candidate_dir: Path,
    assets: list[dict],
    seen: set[str],
) -> tuple[dict[int, str], int]:
    import pymupdf

    directory = candidate_dir / document_state.ASSETS_DIR
    mapped: dict[int, str] = {}
    total = 0
    document = pymupdf.open(source)
    try:
        for page_number in pages:
            if page_number < 1 or page_number > document.page_count:
                continue
            page = document.load_page(page_number - 1)
            pix = page.get_pixmap(matrix=pymupdf.Matrix(1.4, 1.4), alpha=False)
            data = pix.tobytes("png")
            if total + len(data) > 200 * 1024 * 1024:
                break
            if len(data) > contracts.MAX_ASSET_BYTES:
                continue
            asset_id = f"asset_{_sha_bytes(data)}"
            _add_asset(assets, seen, asset_id=asset_id, data=data, mime="image/png")
            _write_asset(directory, asset_id, data)
            mapped[page_number] = asset_id
            total += len(data)
    finally:
        document.close()
    return mapped, total


def _map_local_pages(
    blocks: Sequence[Mapping[str, Any]], local_to_original: Mapping[int, int] | None
) -> list[dict]:
    out: list[dict] = []
    for raw in blocks:
        block = dict(raw)
        if local_to_original:
            local = block.get("page")
            if type(local) is not int or local not in local_to_original:
                raise WorkbenchError(
                    WorkbenchCode.DOC_ARTIFACT_INVALID,
                    detail="partial parser block has no valid local page",
                )
            block["page"] = int(local_to_original[local])
        out.append(block)
    return out


def _filter_selected(
    blocks: Sequence[Mapping[str, Any]],
    *,
    scope: str,
    pages: Sequence[int],
    unit: str,
) -> list[dict]:
    if scope != "pages":
        return [dict(row) for row in blocks]
    wanted = set(int(item) for item in pages)
    out: list[dict] = []
    for raw in blocks:
        block = dict(raw)
        value = block.get(unit)
        if type(value) is int and value in wanted:
            out.append(block)
    return out


def _unit_key(block: Mapping[str, Any]) -> tuple[int, int] | None:
    if type(block.get("page")) is int:
        return (0, int(block["page"]))
    if type(block.get("slide")) is int:
        return (1, int(block["slide"]))
    return None


def _merge_blocks(
    baseline: Mapping[str, Any] | None,
    new_blocks: Sequence[Mapping[str, Any]],
    *,
    scope: str,
    pages: Sequence[int],
    unit: str,
) -> list[dict]:
    if scope != "pages" or baseline is None:
        return [dict(row) for row in new_blocks]
    wanted = set(int(item) for item in pages)
    kept: list[dict] = []
    for raw in baseline.get("blocks") or []:
        if not isinstance(raw, Mapping):
            continue
        block = dict(raw)
        value = block.get(unit)
        if type(value) is int and value in wanted:
            continue
        kept.append(block)
    combined = kept + [dict(row) for row in new_blocks]
    combined.sort(
        key=lambda row: (
            _unit_key(row) is None,
            _unit_key(row) or (2, 0),
            int(row.get("order") or 0),
        )
    )
    for order, block in enumerate(combined):
        block["order"] = order
    return combined


def _baseline_asset_needs(
    baseline: Mapping[str, Any] | None,
    *,
    kept_blocks: Sequence[Mapping[str, Any]],
) -> dict[str, dict]:
    if baseline is None:
        return {}
    declared = {
        str(row.get("asset_id")): dict(row)
        for row in baseline.get("assets") or []
        if isinstance(row, Mapping) and row.get("asset_id")
    }
    needed: set[str] = set()
    for block in kept_blocks:
        for asset_id in block.get("asset_ids") or []:
            needed.add(str(asset_id))
    return {key: declared[key] for key in needed if key in declared}


def _read_page_map(
    subject_id: str,
    material_id: str,
    parse_revision: str,
    document: Mapping[str, Any],
    *,
    unit: str,
) -> tuple[str, dict[int, str]]:
    path = document_state.revision_dir(subject_id, material_id, parse_revision) / PAGE_MAP_NAME
    text = json_store._read_text(path)
    if text is None:
        return "missing", {}
    try:
        payload = json_store._strict_loads(text, source=path)
    except Exception:
        return "invalid", {}
    if (
        not isinstance(payload, dict)
        or payload.get("schema_version") != SCHEMA_VERSION
        or payload.get("material_id") != material_id
        or payload.get("parse_revision") != parse_revision
        or payload.get("source_sha256") != document.get("source_sha256")
        or not isinstance(payload.get("pages"), list)
    ):
        return "invalid", {}
    declared = {
        str(row.get("asset_id"))
        for row in document.get("assets") or []
        if isinstance(row, Mapping)
    }
    mapped: dict[int, str] = {}
    for row in payload["pages"]:
        if not isinstance(row, Mapping):
            return "invalid", {}
        number = row.get(unit)
        asset_id = row.get("asset_id")
        if type(number) is not int or number < 1 or not isinstance(asset_id, str):
            return "invalid", {}
        if asset_id not in declared or number in mapped:
            return "invalid", {}
        mapped[number] = asset_id
    return str(payload.get("renderer") or "unavailable"), mapped


def _candidate_document(
    *,
    subject_id: str,
    job_id: str,
    record: Mapping[str, Any],
    source: Path,
    parsed: Mapping[str, Any],
    baseline: Mapping[str, Any] | None,
    candidate_dir: Path,
    meta: Mapping[str, Any],
    parse_revision: str,
) -> tuple[dict, str, dict[int, str], str, dict[str, Any]]:
    scope = str(meta.get("scope") or "all")
    pages = [int(item) for item in meta.get("pages") or []]
    unit = "slide" if source.suffix.lower() == ".pptx" else "page"
    raw_blocks = parsed.get("blocks")
    if not raw_blocks and str(parsed.get("markdown") or "").strip():
        raw_blocks = [{"type": "text", "text": str(parsed["markdown"])}]
    asset_dir = parsed.get("asset_dir")
    asset_root = Path(asset_dir) if asset_dir else None
    try:
        normalized = normalize_blocks(
            raw_blocks,
            seed=f"{record['material_id']}:{parse_revision}",
            default_unit=unit,
            asset_root=asset_root,
        )
    except contracts.RecognitionContractError as exc:
        code = (
            WorkbenchCode.DOC_LIMIT_EXCEEDED
            if "limit" in exc.message
            else WorkbenchCode.DOC_ARTIFACT_INVALID
        )
        raise WorkbenchError(code, detail=str(exc)) from exc
    mapped = _map_local_pages(
        normalized.blocks, parsed.get("local_to_original")
    )
    selected = _filter_selected(mapped, scope=scope, pages=pages, unit=unit)
    merged = _merge_blocks(
        baseline, selected, scope=scope, pages=pages, unit=unit
    )
    selected_set = set(pages) if scope == "pages" else set()
    kept_baseline = [
        row
        for row in (baseline or {}).get("blocks") or []
        if isinstance(row, Mapping)
        and not (
            type(row.get(unit)) is int and int(row[unit]) in selected_set
        )
    ]
    baseline_asset_meta = _baseline_asset_needs(
        baseline,
        kept_blocks=kept_baseline,
    )
    baseline_declared = {
        str(row.get("asset_id")): dict(row)
        for row in (baseline or {}).get("assets") or []
        if isinstance(row, Mapping) and row.get("asset_id")
    }
    baseline_pages: dict[int, str] = {}
    if baseline is not None:
        _baseline_renderer, old_pages = _read_page_map(
            subject_id,
            str(record["material_id"]),
            str(baseline["parse_revision"]),
            baseline,
            unit=unit,
        )
        baseline_pages = {
            number: asset
            for number, asset in old_pages.items()
            if number not in selected_set
        }
        for asset_id in baseline_pages.values():
            if asset_id in baseline_declared:
                baseline_asset_meta[asset_id] = baseline_declared[asset_id]
    assets: list[dict] = []
    seen: set[str] = set()
    directory = candidate_dir / document_state.ASSETS_DIR
    json_store.make_directory(directory)
    for declared in normalized.assets:
        asset_id = str(declared["asset_id"])
        source_asset = normalized.asset_sources[asset_id]
        data = _read_asset_file(
            source_asset,
            mime=str(declared["mime_type"]),
            expected_sha=str(declared["sha256"]),
        )
        _add_asset(
            assets,
            seen,
            asset_id=asset_id,
            data=data,
            mime=str(declared["mime_type"]),
        )
        _write_asset(directory, asset_id, data)
    old_assets_dir = None
    if baseline is not None:
        old_assets_dir = document_state.assets_dir(
            subject_id,
            str(record["material_id"]),
            str(baseline["parse_revision"]),
        )
    for asset_id, declared in baseline_asset_meta.items():
        if old_assets_dir is None:
            raise WorkbenchError(WorkbenchCode.DOC_ARTIFACT_INVALID)
        path = json_store.confined(old_assets_dir, old_assets_dir / asset_id)
        data = _read_asset_file(
            path,
            mime=str(declared["mime_type"]),
            expected_sha=str(declared["sha256"]),
        )
        _add_asset(
            assets,
            seen,
            asset_id=asset_id,
            data=data,
            mime=str(declared["mime_type"]),
        )
        _write_asset(directory, asset_id, data)

    page_map: dict[int, str] = dict(baseline_pages)
    renderer = "unavailable"
    if scope == "pages":
        render_pages = list(pages)
    else:
        render_pages = [
            int(row[unit])
            for row in _source_units(source)
            if type(row.get(unit)) is int
        ]
    if source.suffix.lower() == ".pdf":
        rendered, _bytes = _render_pdf_pages(
            source, render_pages, candidate_dir, assets, seen
        )
        page_map.update(rendered)
        renderer = "pdf" if rendered or not render_pages else "pdf_partial"
    elif source.suffix.lower() in _IMAGE_SUFFIXES:
        data = source.read_bytes()
        mime = _mime_from_bytes(data)
        if mime is None:
            raise WorkbenchError(WorkbenchCode.DOC_UNSUPPORTED)
        asset_id = f"asset_{_sha_bytes(data)}"
        _add_asset(assets, seen, asset_id=asset_id, data=data, mime=mime)
        _write_asset(directory, asset_id, data)
        page_map[1] = asset_id
        renderer = "image"
    elif source.suffix.lower() == ".pptx":
        renderer = "unavailable"

    if sum(int(row["bytes"]) for row in assets) > 200 * 1024 * 1024:
        raise WorkbenchError(WorkbenchCode.DOC_LIMIT_EXCEEDED)
    assets.sort(key=lambda row: str(row["asset_id"]))

    comparisons: list[dict] = []
    if baseline is not None and scope == "pages":
        old_formula: dict[tuple[str, int], list[str]] = {}
        new_formula: dict[tuple[str, int], list[str]] = {}
        for block in baseline.get("blocks") or []:
            if isinstance(block, Mapping) and block.get("kind") == "formula":
                key = _unit_key(block)
                if key:
                    old_formula.setdefault(key, []).append(str(block.get("text") or ""))
        for block in selected:
            if block.get("kind") == "formula":
                key = _unit_key(block)
                if key:
                    new_formula.setdefault(key, []).append(str(block.get("text") or ""))
        for key in sorted(set(old_formula) & set(new_formula)):
            field = "page" if key[0] == 0 else "slide"
            comparisons.append(
                {
                    field: key[1],
                    "base": "\n".join(old_formula[key]),
                    "candidate": "\n".join(new_formula[key]),
                }
            )
    report = recognition_quality.analyze_document(
        source, merged, comparisons=comparisons
    )
    if scope == "pages" and report["coverage"]["units"]:
        selected_units = set(pages)
        for row in report["coverage"]["units"]:
            number = row.get("page") if unit == "page" else row.get("slide")
            if type(number) is int and number not in selected_units:
                if row["state"] == "failed":
                    row["state"] = "unprocessed"
        report["issues"] = [
            issue
            for issue in report["issues"]
            if not (
                issue.get("code") == "missing_page"
                and (
                    (unit == "page" and issue.get("page") not in selected_units)
                    or (unit == "slide" and issue.get("slide") not in selected_units)
                )
            )
        ]
        report["coverage"]["complete"] = False
        if report["quality"] == "pass":
            report["quality"] = "needs_review"
    document = {
        "schema_version": contracts.SCHEMA_VERSION,
        "parse_revision": parse_revision,
        "material_id": str(record["material_id"]),
        "material_revision": str(record.get("revision") or ""),
        "source_sha256": str(record.get("sha256") or ""),
        "engine_request": dict(meta["engine_request"]),
        "base_parse_revision": (
            str(baseline["parse_revision"])
            if baseline is not None and scope == "pages"
            else None
        ),
        "original_pages": list(pages) if scope == "pages" else [],
        "blocks": merged,
        "coverage": report["coverage"],
        "quality": report["quality"],
        "issues": report["issues"],
        "review": "unreviewed",
        "assets": assets,
        "created_at": utc_now(),
        "artifact_sha256": "0" * 64,
    }
    document["artifact_sha256"] = contracts.artifact_digest(document)
    try:
        document = contracts.validate_parse_revision(document)
    except contracts.RecognitionContractError as exc:
        raise WorkbenchError(
            WorkbenchCode.DOC_ARTIFACT_INVALID, detail=str(exc)
        ) from exc
    page_sidecar = {
        "schema_version": SCHEMA_VERSION,
        "material_id": str(record["material_id"]),
        "parse_revision": parse_revision,
        "source_sha256": str(record.get("sha256") or ""),
        "renderer": renderer,
        "pages": [
            {unit: number, "asset_id": asset_id}
            for number, asset_id in sorted(page_map.items())
        ],
    }
    return document, renderer, page_map, report["quality"], _page_sidecar_safe(page_sidecar)


def _page_sidecar_safe(value: Mapping[str, Any]) -> dict:
    return {
        "schema_version": int(value["schema_version"]),
        "material_id": str(value["material_id"]),
        "parse_revision": str(value["parse_revision"]),
        "source_sha256": str(value["source_sha256"]),
        "renderer": str(value["renderer"]),
        "pages": [
            {
                **({"page": int(row["page"])} if "page" in row else {"slide": int(row["slide"])}),
                "asset_id": str(row["asset_id"]),
            }
            for row in value["pages"]
        ],
    }


def _publish_candidate(
    subject_id: str,
    material_id: str,
    parse_revision: str,
    candidate_dir: Path,
    document: Mapping[str, Any],
    page_sidecar: Mapping[str, Any],
    *,
    extra_files: Mapping[str, Mapping[str, Any]] | None = None,
) -> Path:
    target = document_state.revision_dir(subject_id, material_id, parse_revision)
    json_store.make_directory(target.parent)
    if target.exists():
        try:
            existing = document_state.read_parse_revision(
                subject_id, material_id, parse_revision
            )
        except document_state.DocumentStateError as exc:
            raise WorkbenchError(
                WorkbenchCode.DOC_ARTIFACT_INVALID,
                detail="candidate revision directory is incomplete",
                cause=exc,
            ) from exc
        if (
            existing.get("artifact_sha256") != document.get("artifact_sha256")
            or existing.get("source_sha256") != document.get("source_sha256")
        ):
            raise WorkbenchError(
                WorkbenchCode.DOC_REVISION_CONFLICT,
                detail="candidate revision collision",
            )
        for name, payload in (extra_files or {}).items():
            extra_path = json_store.confined(target, target / name)
            text = json_store._read_text(extra_path)
            if text is None:
                # Historical revisions predate optional sidecars. Their
                # existing text/quality remains readable; never rewrite them.
                continue
            if json_store._strict_loads(text, source=extra_path) != dict(payload):
                raise WorkbenchError(
                    WorkbenchCode.DOC_REVISION_CONFLICT,
                    detail="candidate revision provenance collision",
                )
        shutil.rmtree(candidate_dir, ignore_errors=True)
        return target
    json_store.atomic_write_object(
        candidate_dir / document_state.DOCUMENT_NAME, dict(document)
    )
    _atomic_bytes(
        candidate_dir / PAGE_MAP_NAME,
        json.dumps(page_sidecar, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8"),
    )
    for name, payload in (extra_files or {}).items():
        if not isinstance(name, str) or name.startswith(".") or "/" in name or "\\" in name:
            raise WorkbenchError(WorkbenchCode.DOC_ARTIFACT_INVALID, detail="invalid extra file")
        json_store.atomic_write_object(candidate_dir / name, dict(payload))
    json_store.atomic_write_object(
        candidate_dir / document_state.MANIFEST_NAME,
        document_state.seal_manifest(document),
    )
    try:
        os.replace(candidate_dir, target)
    except OSError as exc:
        raise WorkbenchError(
            WorkbenchCode.STORAGE_ERROR, detail="candidate publish failed", cause=exc
        ) from exc
    return target



PARSE_BATCH_PAGES = 32


def _parse_text_batches(
    subject_id: str,
    job_id: str,
    meta: Mapping[str, Any],
    record: Mapping[str, Any],
    source: Path,
    work_dir: Path,
    *,
    request: Mapping[str, Any],
    force: bool | None = None,
    phase: str = "primary",
) -> dict:
    """Parse a PDF scope in resumable physical batches for any parser."""
    import sys

    from deeptutor.subjects import document_batches

    return document_batches.parse_pdf(sys.modules[__name__], subject_id, job_id, meta, record,
                                      source, work_dir, request=request, batch_size=PARSE_BATCH_PAGES)


def _generate_candidate(
    subject_id: str,
    job_id: str,
    meta: Mapping[str, Any],
    record: Mapping[str, Any],
) -> dict:
    material_id = str(record["material_id"])
    source = _verify_source(
        subject_id,
        record,
        expected_revision=str(meta.get("expected_material_revision") or ""),
        expected_sha=str(meta.get("expected_source_sha256") or ""),
    )
    _cancel_check(subject_id, job_id)
    work_root = store.subject_dir(subject_id) / WORK_DIR
    json_store.make_directory(work_root)
    work_dir = Path(
        tempfile.mkdtemp(prefix=f"{job_id}-", dir=work_root)
    )
    try:
        baseline = None
        if str(meta.get("scope") or "all") == "pages":
            baseline = _baseline(subject_id, record, work_dir)
        parse_revision = "dprev_" + hashlib.sha256(
            (
                f"document-candidate-v1\0{material_id}\0{job_id}\0"
                f"{meta.get('expected_source_sha256')}\0{meta.get('scope')}\0"
                f"{','.join(str(item) for item in meta.get('pages') or [])}\0"
                f"{meta.get('engine_request')}"
            ).encode("utf-8")
        ).hexdigest()[:32]
        usage = {"parse_calls": 0, "cache_hits": 0, "fallback_calls": 0}
        fallback_used = False
        primary = dict(meta["engine_request"])
        try:
            if (
                source.suffix.lower() == ".pdf"
                and (meta.get("max_pages") is None or len(meta.get("pages") or []) > PARSE_BATCH_PAGES or meta.get("max_pages", 0) > 200)
                and (bool(meta.get("force")) or _cached_ir(primary, source) is None)
            ):
                parsed = _parse_text_batches(
                    subject_id, job_id, meta, record, source, work_dir, request=primary
                )
            else:
                parsed = _parse_once(
                    subject_id, job_id, meta, record, source, work_dir, request=primary
                )
        except WorkbenchError:
            raise
        except Exception as exc:
            raise WorkbenchError(
                WorkbenchCode.DOC_PARSER_UNAVAILABLE, cause=exc
            ) from exc
        _verify_source(
            subject_id,
            record,
            expected_revision=str(meta.get("expected_material_revision") or ""),
            expected_sha=str(meta.get("expected_source_sha256") or ""),
        )
        for key, value in parsed["usage"].items():
            usage[key] += int(value)
        candidate_dir = work_dir / "candidate-1"
        json_store.make_directory(candidate_dir)
        document, renderer, page_map, quality, sidecar = _candidate_document(
            subject_id=subject_id,
            job_id=job_id,
            record=record,
            source=source,
            parsed=parsed,
            baseline=baseline,
            candidate_dir=candidate_dir,
            meta=meta,
            parse_revision=parse_revision,
        )
        if (
            bool(meta.get("allow_fallback"))
            and not parsed.get("cache_hit")
            and source.suffix.lower() == ".pdf"
        ):
            fallback = _fallback_request(primary)
            if fallback is not None and _should_fallback(
                {
                    "quality": quality,
                    "issues": document.get("issues") or [],
                }
            ):
                _cancel_check(subject_id, job_id)
                fallback_used = True
                fallback_parsed = (_parse_text_batches if source.suffix.lower() == ".pdf" and meta.get("max_pages") is None else _parse_once)(
                    subject_id,
                    job_id,
                    meta,
                    record,
                    source,
                    work_dir,
                    request=fallback,
                    force=True,
                    phase="fallback",
                )
                _verify_source(
                    subject_id,
                    record,
                    expected_revision=str(meta.get("expected_material_revision") or ""),
                    expected_sha=str(meta.get("expected_source_sha256") or ""),
                )
                for key, value in fallback_parsed["usage"].items():
                    usage[key] += int(value)
                candidate_dir = work_dir / "candidate-2"
                json_store.make_directory(candidate_dir)
                document, renderer, page_map, quality, sidecar = _candidate_document(
                    subject_id=subject_id,
                    job_id=job_id,
                    record=record,
                    source=source,
                    parsed=fallback_parsed,
                    baseline=baseline,
                    candidate_dir=candidate_dir,
                    meta={**dict(meta), "engine_request": fallback},
                    parse_revision=parse_revision,
                )
        if not any(
            str(block.get("text") or "").strip()
            for block in document.get("blocks") or []
        ):
            raise WorkbenchError(
                WorkbenchCode.DOC_ARTIFACT_INVALID,
                detail="recognition produced no readable text",
            )
        _cancel_check(subject_id, job_id)
        _verify_source(
            subject_id,
            record,
            expected_revision=str(meta.get("expected_material_revision") or ""),
            expected_sha=str(meta.get("expected_source_sha256") or ""),
        )
        _cancel_check(subject_id, job_id)
        extra_files: dict[str, dict] = {}
        if source.suffix.lower() == ".pptx":
            from deeptutor.services.parsing import pptx_formula_objects
            try:
                catalog = pptx_formula_objects.with_block_alignment(
                    pptx_formula_objects.collect_pptx_objects(source), document["blocks"]
                )
                extra_files["formula_objects.json"] = catalog
                document["formula_objects_sha256"] = pptx_formula_objects.catalog_digest(catalog)
                document["artifact_sha256"] = contracts.artifact_digest(document)
            except Exception:
                # A malformed optional sidecar must not make readable text
                # unpublishable; the object panel reports unavailability.
                extra_files = {}
        _publish_candidate(
            subject_id,
            material_id,
            parse_revision,
            candidate_dir,
            document,
            sidecar,
            extra_files=extra_files,
        )
        _cancel_check(subject_id, job_id)
        coverage = document["coverage"]
        recognized = sum(
            1
            for row in coverage["units"]
            if row["state"] in {"recognized", "needs_review", "empty_confirmed"}
        )
        unprocessed = sum(
            1 for row in coverage["units"] if row["state"] == "unprocessed"
        )
        failed = sum(1 for row in coverage["units"] if row["state"] == "failed")
        unsupported = sum(
            1 for row in coverage["units"] if row["state"] == "unsupported"
        )
        total_units = int(coverage["total"] or len(coverage["units"]) or 1)
        if not coverage["units"]:
            recognized = min(
                1, int(any(str(row.get("text") or "").strip() for row in document["blocks"]))
            )
            state = "partial" if recognized else "failed"
        elif failed or unprocessed or unsupported:
            state = "partial" if recognized else "failed"
        else:
            state = "complete"
        metadata = {
            "candidate_parse_revision": parse_revision,
            "candidate_artifact_sha256": document["artifact_sha256"],
            "candidate_quality": document["quality"],
            "candidate_coverage": {
                "total": coverage["total"],
                "complete": coverage["complete"],
                "recognized": recognized,
                "unprocessed": unprocessed,
                "failed": failed,
                "unsupported": unsupported,
            },
            "cache_hit": bool(parsed.get("cache_hit")) and not fallback_used,
            "fallback_used": fallback_used,
            "usage": usage,
            "renderer": renderer,
            "page_count": len(page_map),
        }
        return {
            "metadata": metadata,
            "coverage_state": state,
            "total_units": total_units,
            "recognized_units": recognized,
            "failed_units": failed,
            "unsupported_units": unsupported,
        }
    finally:
        shutil.rmtree(work_dir, ignore_errors=True)


# ---------------------------------------------------------------------------
# Public views


def public_document_job(record: Mapping[str, Any]) -> dict:
    from deeptutor.subjects.document_auto_repair import public_state

    view = job_view(record)
    if record.get("kind") not in {PARSE_KIND, VISUAL_KIND}:
        return view
    meta = _metadata(record)
    if record.get("kind") == VISUAL_KIND:
        from deeptutor.subjects import document_visual

        try:
            material = _record(str(record.get("subject_id") or ""), str(meta.get("material_id") or ""))
        except WorkbenchError:
            material = {}
        targets = []
        results = []
        try:
            targets = document_visual._read_visual_targets(
                str(record.get("subject_id") or ""), str(record.get("job_id") or ""), meta
            )
            results = document_visual._read_visual_results(
                str(record.get("subject_id") or ""), str(record.get("job_id") or ""), meta
            )
        except WorkbenchError:
            pass
        view["document"] = document_visual.public_visual_job(
            meta, material, targets=targets, results=results
        )
        return view
    request = meta.get("engine_request") if isinstance(meta.get("engine_request"), dict) else {}
    view["document"] = {
        "material_id": str(meta.get("material_id") or ""),
        "scope": str(meta.get("scope") or "all"),
        "pages": [int(item) for item in meta.get("pages") or []],
        "engine": str(request.get("engine") or ""),
        "backend_mode": str(request.get("backend_mode") or ""),
        "model_version": request.get("model_version"),
        "force": bool(meta.get("force")),
        "allow_fallback": bool(meta.get("allow_fallback")),
        "candidate_parse_revision": meta.get("candidate_parse_revision"),
        "candidate_artifact_sha256": meta.get("candidate_artifact_sha256"),
        "candidate_quality": meta.get("candidate_quality"),
        "candidate_coverage": meta.get("candidate_coverage"),
        "cache_hit": bool(meta.get("cache_hit")),
        "fallback_used": bool(meta.get("fallback_used")),
        "usage": meta.get("usage") if isinstance(meta.get("usage"), dict) else {},
        "renderer": meta.get("renderer"),
        "page_count": int(meta.get("page_count") or 0),
        "auto_repair": public_state(meta.get("auto_repair")),
    }
    return view


def status(subject_id: str, material_id: str) -> dict:
    base = material_reader.document_status(subject_id, material_id)
    record = _record(subject_id, material_id)
    try:
        identity = _current_identity(subject_id, material_id, record)
    except WorkbenchError as exc:
        if exc.code != WorkbenchCode.DOC_SOURCE_CHANGED:
            raise
        identity = {
            "text_revision": str(base.get("manual_text_revision") or "unavailable"),
            "effective_text_signature": "",
            "origin": "user_edit" if base.get("has_manual_text") else "unavailable",
            "user_edited": bool(base.get("has_manual_text")),
        }
    state = document_state.read_state(subject_id)
    pointer = state["materials"].get(material_id)
    if isinstance(pointer, Mapping):
        try:
            pinned = document_state.read_parse_revision(
                subject_id, material_id, str(pointer.get("parse_revision") or "")
            )
            visual = document_state.read_visual_provenance(
                subject_id, material_id, str(pinned["parse_revision"]), pinned
            )
            if isinstance(visual, Mapping):
                base["actual_model_version"] = str(
                    (visual.get("model") or {}).get("model") or ""
                ) or None
        except document_state.DocumentStateError:
            pass
    try:
        source_suffix = _source_path(subject_id, record).suffix.lower()
    except WorkbenchError:
        source_suffix = Path(str(record.get("filename") or "")).suffix.lower()
    candidates = recent_candidates(subject_id, material_id)
    actions = ["start_parse"]
    if candidates:
        actions.extend(["adopt", "visual_transcribe"])
    if base.get("has_manual_text"):
        actions.extend(["preserve_manual", "replace_manual"])
    from deeptutor.subjects import document_visual

    visual = document_visual.visual_models()
    if not visual.get("available") and "visual_transcribe" in actions:
        actions.remove("visual_transcribe")
    return {
        **base,
        "document_state_revision": state["revision"],
        "effective_text_revision": identity["text_revision"],
        "effective_text_signature": identity["effective_text_signature"],
        "effective_text_origin": identity["origin"],
        "source_sha256": str(record.get("sha256") or ""),
        "source_suffix": source_suffix,
        "recent_candidates": candidates,
        "allowed_actions": actions,
    }


def recent_candidates(
    subject_id: str, material_id: str, *, limit: int = 20
) -> list[dict]:
    state = document_state.read_state(subject_id)
    pointer = state["materials"].get(material_id)
    current = str(pointer.get("parse_revision") or "") if pointer else ""
    out: list[dict] = []
    seen: set[str] = set()
    records = [
        *workbench_jobs.list_job_records(subject_id, kind=PARSE_KIND),
        *workbench_jobs.list_job_records(subject_id, kind=VISUAL_KIND),
    ]
    records.sort(key=lambda row: str(row.get("created_at") or ""), reverse=True)
    for job in records:
        if job.get("status") != "completed":
            continue
        meta = _metadata(job)
        kind = str(job.get("kind") or "")
        if str(meta.get("material_id") or "") != material_id:
            continue
        parse_revision = str(meta.get("candidate_parse_revision") or "")
        if not re.fullmatch(r"dprev_[0-9a-f]{32}", parse_revision) or parse_revision in seen:
            continue
        try:
            document = document_state.read_parse_revision(
                subject_id, material_id, parse_revision
            )
        except document_state.DocumentStateError:
            continue
        seen.add(parse_revision)
        request = document["engine_request"]
        visual = None
        if kind == VISUAL_KIND or request.get("engine") == "vision":
            try:
                visual = document_state.read_visual_provenance(
                    subject_id, material_id, parse_revision, document
                )
            except document_state.DocumentStateError:
                continue
        model = visual.get("model") if isinstance(visual, Mapping) else {}
        out.append(
            {
                "parse_revision": parse_revision,
                "artifact_sha256": document["artifact_sha256"],
                "quality": document["quality"],
                "coverage": {
                    "total": document["coverage"]["total"],
                    "complete": document["coverage"]["complete"],
                },
                "created_at": str(job.get("created_at") or ""),
                "job_id": str(job.get("job_id") or ""),
                "engine": str(request.get("engine") or ""),
                "backend_mode": str(request.get("backend_mode") or ""),
                "model_version": (
                    str(model.get("model") or "") or None
                    if isinstance(model, Mapping) and model
                    else request.get("model_version")
                ),
                "model_name": (
                    str(model.get("model_name") or "") or None
                    if isinstance(model, Mapping) and model
                    else None
                ),
                "scope": (
                    "visual"
                    if kind == VISUAL_KIND
                    else str(meta.get("scope") or "all")
                ),
                "pages": (
                    [int(row.get("page")) for row in visual.get("targets") or []]
                    if isinstance(visual, Mapping)
                    else [int(item) for item in meta.get("pages") or []]
                ),
                "cache_hit": bool(meta.get("cache_hit")),
                "fallback_used": bool(meta.get("fallback_used")),
                "adopted": parse_revision == current,
                "visual": isinstance(visual, Mapping),
                "visual_artifact_sha256": (
                    str(visual.get("visual_artifact_sha256") or "")
                    if isinstance(visual, Mapping)
                    else None
                ),
                "visual_partial": bool(
                    visual.get("visual_partial")
                ) if isinstance(visual, Mapping) else False,
                "edited": bool(visual.get("edited_pages")) if isinstance(visual, Mapping) else False,
            }
        )
        if len(out) >= limit:
            break
    return out

def _review_required(document: Mapping[str, Any]) -> list[str]:
    codes: set[str] = set()
    for issue in document.get("issues") or []:
        if not isinstance(issue, Mapping):
            continue
        code = str(issue.get("code") or "")
        if issue.get("severity") == "error" or code in {
            "formula_symbol_conflict",
            "formula_text_mixed",
        }:
            codes.add(code)
    return sorted(codes)


def _warnings_retained(document: Mapping[str, Any]) -> list[str]:
    return sorted(
        {
            str(issue.get("code") or "")
            for issue in document.get("issues") or []
            if isinstance(issue, Mapping)
            and issue.get("severity") in {"warning", "error"}
        }
    )


def candidate_view(
    subject_id: str,
    material_id: str,
    parse_revision: str,
    *,
    cursor: str | None,
    limit: int,
) -> dict:
    record = _record(subject_id, material_id)
    try:
        document = document_state.read_parse_revision(
            subject_id, material_id, parse_revision
        )
    except document_state.DocumentStateError as exc:
        code = (
            WorkbenchCode.DOC_NOT_FOUND
            if exc.code == document_state.NOT_FOUND
            else WorkbenchCode.DOC_ARTIFACT_INVALID
        )
        raise WorkbenchError(code, cause=exc) from exc
    if document["material_id"] != material_id:
        raise WorkbenchError(WorkbenchCode.DOC_NOT_FOUND)
    try:
        visual_provenance = document_state.read_visual_provenance(
            subject_id, material_id, parse_revision, document
        )
    except document_state.DocumentStateError as exc:
        raise WorkbenchError(WorkbenchCode.DOC_ARTIFACT_INVALID, cause=exc) from exc
    if document["engine_request"]["engine"] == "vision" and visual_provenance is None:
        raise WorkbenchError(
            WorkbenchCode.DOC_ARTIFACT_INVALID,
            detail="vision candidate is missing its provenance sidecar",
        )
    identity = material_text.current_text_identity(
        subject_id, material_id, record=record
    )
    state = document_state.read_state(subject_id)
    requested_limit = max(1, min(int(limit), 100))
    version = "|".join(
        [
            document["artifact_sha256"],
            state["revision"],
            identity["effective_text_signature"],
        ]
    )
    offset = decode_bound_cursor(
        cursor, f"document-candidate:{material_id}:{parse_revision}", version
    )
    blocks = [dict(row) for row in document["blocks"]][offset : offset + requested_limit]
    next_offset = offset + len(blocks)
    next_cursor = (
        encode_bound_cursor(
            f"document-candidate:{material_id}:{parse_revision}", next_offset, version
        )
        if next_offset < len(document["blocks"])
        else None
    )
    unit = "slide" if any(row.get("slide") for row in document["blocks"]) else "page"
    renderer, page_map = _read_page_map(
        subject_id, material_id, parse_revision, document, unit=unit
    )
    units = []
    for coverage_unit in document["coverage"].get("units") or []:
        number = coverage_unit.get(unit)
        if type(number) is not int:
            continue
        asset_id = page_map.get(number)
        units.append(
            {
                unit: number,
                "state": coverage_unit["state"],
                "asset_id": asset_id,
                "renderer": renderer,
            }
        )
    if not units and page_map:
        for number, asset_id in sorted(page_map.items()):
            units.append(
                {
                    unit: number,
                    "state": "recognized",
                    "asset_id": asset_id,
                    "renderer": renderer,
                }
            )
    required = _review_required(document)
    issues = [dict(row) for row in document["issues"]][:MAX_CANDIDATE_PAGE_ISSUES]
    pointer = state["materials"].get(material_id)
    current = str(pointer.get("parse_revision") or "") if pointer else ""
    from deeptutor.subjects import document_visual

    visual_public = document_visual.public_visual_metadata(visual_provenance, document=document)
    visual_model = (
        str((visual_public or {}).get("model") or "")
        if visual_public is not None
        else None
    )
    return {
        "schema_version": SCHEMA_VERSION,
        "parse_revision": parse_revision,
        "material_id": material_id,
        "material_revision": document["material_revision"],
        "source_sha256": document["source_sha256"],
        "artifact_sha256": document["artifact_sha256"],
        "base_parse_revision": document["base_parse_revision"],
        "original_pages": list(document["original_pages"]),
        "engine": document["engine_request"]["engine"],
        "backend_mode": document["engine_request"]["backend_mode"],
        "model_version": visual_model or document["engine_request"]["model_version"],
        "visual": visual_public,
        "visual_suggestions": document_visual.visual_suggestions(document),
        "quality": document["quality"],
        "coverage": dict(document["coverage"]),
        "issues": issues,
        "issues_overflow": max(0, len(document["issues"]) - len(issues)),
        "review_required_codes": required,
        "warnings_retained": _warnings_retained(document),
        "blocks": blocks,
        "total_blocks": len(document["blocks"]),
        "next_cursor": next_cursor,
        "assets": [dict(row) for row in document["assets"]],
        "source_units": units,
        "renderer": renderer,
        "adopted": current == parse_revision,
        "current_parse_revision": current or None,
        "document_state_revision": state["revision"],
        "effective_text_revision": identity["text_revision"],
        "effective_text_signature": identity["effective_text_signature"],
        "user_edited": bool(identity["user_edited"]),
    }


def asset_response(
    subject_id: str,
    material_id: str,
    parse_revision: str,
    asset_id: str,
) -> tuple[Path, str, str]:
    record = _record(subject_id, material_id)
    try:
        document = document_state.read_parse_revision(
            subject_id, material_id, parse_revision
        )
    except document_state.DocumentStateError as exc:
        raise WorkbenchError(WorkbenchCode.DOC_NOT_FOUND, cause=exc) from exc
    declared = next(
        (
            dict(row)
            for row in document["assets"]
            if isinstance(row, Mapping) and row.get("asset_id") == asset_id
        ),
        None,
    )
    if declared is None:
        raise WorkbenchError(WorkbenchCode.DOC_NOT_FOUND)
    try:
        path = document_state.asset_path(
            subject_id, material_id, parse_revision, asset_id
        )
    except document_state.DocumentStateError as exc:
        raise WorkbenchError(WorkbenchCode.DOC_NOT_FOUND, cause=exc) from exc
    data = _read_asset_file(
        path,
        mime=str(declared["mime_type"]),
        expected_sha=str(declared["sha256"]),
    )
    if len(data) != int(declared["bytes"]):
        raise WorkbenchError(WorkbenchCode.DOC_ARTIFACT_INVALID)
    _ = record
    return path, str(declared["mime_type"]), str(declared["sha256"])


# ---------------------------------------------------------------------------
# Explicit adoption


def _requests_path(subject_id: str) -> Path:
    root = store.subject_dir(subject_id)
    return json_store.confined(root, root / REQUESTS_NAME)


def read_adoption_requests(subject_id: str) -> dict:
    path = _requests_path(subject_id)
    text = json_store._read_text(path)
    if text is None:
        return {"schema_version": SCHEMA_VERSION, "requests": {}}
    payload = json_store._strict_loads(text, source=path)
    if (
        not isinstance(payload, dict)
        or payload.get("schema_version") != SCHEMA_VERSION
        or not isinstance(payload.get("requests"), dict)
    ):
        raise json_store.corrupt_error(REQUESTS_NAME, "adoption requests are invalid")
    return payload


def _lookup_adoption(subject_id: str, request_id: str, digest: str) -> dict | None:
    row = read_adoption_requests(subject_id)["requests"].get(request_id)
    if row is None:
        return None
    if row.get("digest") != digest:
        raise WorkbenchError(WorkbenchCode.IDEMPOTENCY_CONFLICT)
    result = row.get("result")
    return deepcopy(result) if isinstance(result, dict) else None


def _remember_adoption(
    subject_id: str, request_id: str, digest: str, result: Mapping[str, Any],
    review_ack: Mapping[str, Any] | None = None,
) -> None:
    from deeptutor.multi_user.context import get_current_user

    payload = read_adoption_requests(subject_id)
    rows = payload["requests"]
    now = utc_now()
    rows[request_id] = {
        "request_id": request_id, "payload_digest": digest,
        "digest": digest, "result": dict(result), "at": now, "created_at": now,
        "actor_id": get_current_user().id,
        "review_ack": deepcopy(dict(review_ack)) if review_ack is not None else None,
    }
    if len(rows) > MAX_ADOPTION_RECEIPTS:
        protected: set[str] = set()
        for pointer in document_state.read_state(subject_id)["materials"].values():
            if isinstance(pointer, Mapping) and pointer.get("adoption_request_id"):
                protected.add(str(pointer["adoption_request_id"]))
        for key, _row in sorted(rows.items(), key=lambda item: str(item[1].get("at") or "")):
            if len(rows) <= MAX_ADOPTION_RECEIPTS:
                break
            if key in protected:
                continue
            rows.pop(key, None)
    json_store.atomic_write_object(_requests_path(subject_id), payload)


def _assert_no_active_writer(
    subject_id: str, *, material_id: str, kb_name: str
) -> None:
    material_text._assert_no_active_jobs(
        subject_id, material_ids=[material_id], kb_names=[kb_name] if kb_name else []
    )
    for job in workbench_jobs.list_job_records(subject_id):
        if job.get("status") not in {"queued", "running"}:
            continue
        if job.get("kind") not in {PARSE_KIND, VISUAL_KIND}:
            continue
        meta = _metadata(job)
        if (
            str(meta.get("material_id") or "") == material_id
            and owner_alive(job)
        ):
            raise WorkbenchError(WorkbenchCode.DOC_BUSY)


def owner_alive(job: Mapping[str, Any]) -> bool:
    try:
        return bool(workbench_jobs.owner_is_alive(job))
    except Exception:
        return True


def _review_ack_ok(
    document: Mapping[str, Any],
    review_ack: Mapping[str, Any] | None,
    *,
    visual_artifact_sha256: str | None = None,
) -> None:
    if isinstance(review_ack, Mapping) and review_ack.get("artifact_sha256") != document["artifact_sha256"]:
        raise WorkbenchError(WorkbenchCode.DOC_REVIEW_REQUIRED)
    required = _review_required(document)
    if not required:
        if (
            isinstance(review_ack, Mapping)
            and review_ack.get("visual_artifact_sha256") is not None
            and review_ack.get("visual_artifact_sha256") != visual_artifact_sha256
        ):
            raise WorkbenchError(WorkbenchCode.DOC_REVIEW_REQUIRED)
        return
    if not isinstance(review_ack, Mapping):
        raise WorkbenchError(WorkbenchCode.DOC_REVIEW_REQUIRED)
    if review_ack.get("artifact_sha256") != document["artifact_sha256"]:
        raise WorkbenchError(WorkbenchCode.DOC_REVIEW_REQUIRED)
    if (
        review_ack.get("visual_artifact_sha256") is not None
        and review_ack.get("visual_artifact_sha256") != visual_artifact_sha256
    ):
        raise WorkbenchError(WorkbenchCode.DOC_REVIEW_REQUIRED)
    codes = review_ack.get("issue_codes") or review_ack.get("accepted_issue_codes")
    if not isinstance(codes, list) or not set(required) <= {
        str(item) for item in codes
    }:
        raise WorkbenchError(WorkbenchCode.DOC_REVIEW_REQUIRED)


def _adoption_result(
    *,
    document: Mapping[str, Any],
    effective: Mapping[str, Any],
    adopted: bool,
    reason: str | None,
    duplicate: bool,
    state_revision: str,
    warnings: Sequence[str],
    user_edited: bool,
    visual_artifact_sha256: str | None = None,
) -> dict:
    return {
        "adopted": bool(adopted),
        "reason": reason,
        "material_id": str(document["material_id"]),
        "parse_revision": str(document["parse_revision"]),
        "candidate_artifact_sha256": str(document["artifact_sha256"]),
        "visual_artifact_sha256": visual_artifact_sha256,
        "effective_text_revision": str(effective["text_revision"]),
        "effective_text_signature": str(effective["effective_text_signature"]),
        "warnings_retained": list(warnings),
        "reindex_required": bool(adopted),
        "study_rebuild_required": bool(adopted),
        "document_state_revision": state_revision,
        "user_edited": bool(user_edited),
        "duplicate": bool(duplicate),
    }


def adopt_candidate(
    subject_id: str,
    material_id: str,
    parse_revision: str,
    *,
    request_id: str,
    expected_material_revision: str,
    expected_document_state_revision: str,
    expected_text_revision: str,
    expected_effective_text_signature: str,
    preserve_manual: bool,
    replace_manual: bool,
    confirm_replace_manual: bool,
    review_ack: Mapping[str, Any] | None = None,
    update_after: bool = False,
) -> dict:
    request_id = require_uuid4(request_id)
    expected_material_revision = require_revision(
        expected_material_revision, what="expected_material_revision"
    )
    expected_document_state_revision = require_revision(
        expected_document_state_revision, what="expected_document_state_revision"
    )
    expected_text_revision = require_revision(
        expected_text_revision, what="expected_text_revision"
    )
    expected_effective_text_signature = require_revision(
        expected_effective_text_signature, what="expected_effective_text_signature"
    )
    if preserve_manual and replace_manual:
        raise WorkbenchError(
            WorkbenchCode.INVALID_INPUT, detail="preserve and replace are exclusive"
        )
    if replace_manual and not confirm_replace_manual:
        raise WorkbenchError(
            WorkbenchCode.INVALID_INPUT, detail="replace_manual needs explicit confirmation"
        )
    digest = _request_digest(
        "document_adopt",
        {
            "material_id": material_id,
            "parse_revision": parse_revision,
            "expected_material_revision": expected_material_revision,
            "expected_document_state_revision": expected_document_state_revision,
            "expected_text_revision": expected_text_revision,
            "expected_effective_text_signature": expected_effective_text_signature,
            "preserve_manual": bool(preserve_manual),
            "replace_manual": bool(replace_manual),
            "confirm_replace_manual": bool(confirm_replace_manual),
            "review_ack": dict(review_ack or {}),
            "update_after": bool(update_after),
        },
    )
    prior = _lookup_adoption(subject_id, request_id, digest)
    if prior is not None:
        return {**prior, "duplicate": True}

    record = _record(subject_id, material_id)
    if str(record.get("revision") or "") != expected_material_revision:
        raise WorkbenchError(WorkbenchCode.DOC_REVISION_CONFLICT)
    _verify_source(
        subject_id,
        record,
        expected_revision=expected_material_revision,
    )
    try:
        document = document_state.read_parse_revision(
            subject_id, material_id, parse_revision
        )
    except document_state.DocumentStateError as exc:
        raise WorkbenchError(WorkbenchCode.DOC_NOT_FOUND, cause=exc) from exc
    if (
        document["material_id"] != material_id
        or document["material_revision"] != expected_material_revision
        or document["source_sha256"] != str(record.get("sha256") or "")
    ):
        raise WorkbenchError(WorkbenchCode.DOC_SOURCE_CHANGED)
    try:
        visual_provenance = document_state.read_visual_provenance(
            subject_id, material_id, parse_revision, document
        )
    except document_state.DocumentStateError as exc:
        raise WorkbenchError(WorkbenchCode.DOC_ARTIFACT_INVALID, cause=exc) from exc
    if document["engine_request"]["engine"] == "vision" and visual_provenance is None:
        raise WorkbenchError(
            WorkbenchCode.DOC_ARTIFACT_INVALID,
            detail="vision candidate is missing its provenance sidecar",
        )
    visual_sha = (
        str(visual_provenance.get("visual_artifact_sha256") or "")
        if isinstance(visual_provenance, Mapping)
        else None
    )
    if (
        isinstance(review_ack, Mapping)
        and review_ack.get("visual_artifact_sha256") is not None
        and review_ack.get("visual_artifact_sha256") != visual_sha
    ):
        raise WorkbenchError(WorkbenchCode.DOC_REVIEW_REQUIRED)
    identity = _current_identity(subject_id, material_id, record)
    if (
        str(identity["text_revision"]) != expected_text_revision
        or str(identity["effective_text_signature"])
        != expected_effective_text_signature
    ):
        raise WorkbenchError(WorkbenchCode.DOC_REVISION_CONFLICT)
    if document_state.read_state(subject_id)["revision"] != expected_document_state_revision:
        raise WorkbenchError(WorkbenchCode.DOC_REVISION_CONFLICT)
    if identity["user_edited"] and preserve_manual:
        with subject_operations.acquire_activity(
            subject_id, mode=subject_operations.EXCLUSIVE, kind="document-adopt"
        ):
            with json_store.json_transaction(store.subject_dir(subject_id)):
                from deeptutor.subjects.workbench_transactions import rollback_files

                with rollback_files([_requests_path(subject_id)]):
                    state = document_state.read_state(subject_id)
                    if state["revision"] != expected_document_state_revision:
                        raise WorkbenchError(WorkbenchCode.DOC_REVISION_CONFLICT)
                    _verify_source(subject_id, record)
                    now_identity = _current_identity(subject_id, material_id, record)
                    if (
                        now_identity["text_revision"] != expected_text_revision
                        or now_identity["effective_text_signature"]
                        != expected_effective_text_signature
                        or not now_identity["user_edited"]
                    ):
                        raise WorkbenchError(WorkbenchCode.DOC_REVISION_CONFLICT)
                    result = _adoption_result(
                        document=document,
                        effective=now_identity,
                        adopted=False,
                        reason="manual_preserved",
                        duplicate=False,
                        state_revision=state["revision"],
                        warnings=_warnings_retained(document),
                        user_edited=True,
                        visual_artifact_sha256=visual_sha,
                    )
                    result["update_status"] = "not_requested"
                    _remember_adoption(subject_id, request_id, digest, result, review_ack)
        return result
    if identity["user_edited"] and not replace_manual:
        raise WorkbenchError(
            WorkbenchCode.INVALID_INPUT,
            detail="manual text requires preserve_manual or replace_manual",
        )
    if replace_manual and not identity["user_edited"]:
        raise WorkbenchError(
            WorkbenchCode.INVALID_INPUT,
            detail="replace_manual is only valid when manual text exists",
        )
    if not any(str(block.get("text") or "").strip() for block in document["blocks"]):
        raise WorkbenchError(
            WorkbenchCode.DOC_ARTIFACT_INVALID, detail="candidate has no readable text"
        )
    if document["quality"] == "unreadable":
        raise WorkbenchError(
            WorkbenchCode.DOC_ARTIFACT_INVALID, detail="candidate quality is unreadable"
        )
    _review_ack_ok(
        document, review_ack, visual_artifact_sha256=visual_sha
    )
    _verify_source(
        subject_id,
        record,
        expected_revision=expected_material_revision,
        expected_sha=str(document["source_sha256"]),
    )
    _assert_no_active_writer(
        subject_id,
        material_id=material_id,
        kb_name=str(record.get("kb_name") or ""),
    )
    warnings = _warnings_retained(document)
    subject_root = store.subject_dir(subject_id)
    text_state_path = material_text.state_path(subject_id)
    with subject_operations.acquire_activity(
        subject_id, mode=subject_operations.EXCLUSIVE, kind="document-adopt"
    ):
        from deeptutor.subjects.learning import adoption_updates

        with json_store.json_transaction(subject_root):
            from deeptutor.subjects.workbench_transactions import rollback_files

            with rollback_files(
                [
                    document_state.state_path(subject_id),
                    text_state_path,
                    _requests_path(subject_id),
                    adoption_updates.intents_path(subject_id),
                ]
            ):
                state = document_state.read_state(subject_id)
                if state["revision"] != expected_document_state_revision:
                    raise WorkbenchError(WorkbenchCode.DOC_REVISION_CONFLICT)
                _verify_source(
                    subject_id,
                    record,
                    expected_revision=expected_material_revision,
                    expected_sha=str(document["source_sha256"]),
                )
                inside_document = document_state.read_parse_revision(
                    subject_id, material_id, parse_revision
                )
                if (
                    inside_document["artifact_sha256"]
                    != document["artifact_sha256"]
                    or inside_document["source_sha256"]
                    != document["source_sha256"]
                ):
                    raise WorkbenchError(WorkbenchCode.DOC_ARTIFACT_INVALID)
                current_identity = _current_identity(subject_id, material_id, record)
                if (
                    current_identity["text_revision"] != expected_text_revision
                    or current_identity["effective_text_signature"]
                    != expected_effective_text_signature
                ):
                    raise WorkbenchError(WorkbenchCode.DOC_REVISION_CONFLICT)
                text_state = material_text.read_state(subject_id)
                effective_blocks: list[dict] | None = None
                if current_identity["user_edited"] and replace_manual:
                    projected = document_state.text_blocks(document)
                    total_chars = sum(len(str(row.get("text") or "")) for row in projected)
                    encoded = json.dumps(
                        projected, ensure_ascii=False, separators=(",", ":")
                    ).encode("utf-8")
                    if (
                        total_chars > material_text.MAX_CODEPOINTS
                        or len(encoded) > material_text.MAX_BYTES
                        or len(projected) > material_text.MAX_BLOCKS
                    ):
                        raise WorkbenchError(WorkbenchCode.DOC_LIMIT_EXCEEDED)
                    pointer = text_state["materials"].get(material_id)
                    if pointer is None or not material_text._pointer_matches(pointer, record):
                        raise WorkbenchError(WorkbenchCode.DOC_REVISION_CONFLICT)
                    base_revision = material_text.read_revision(
                        subject_id, material_id, str(pointer["text_revision"])
                    )
                    blocks = [
                        material_text._auto_block(row) for row in projected
                    ]
                    new_revision = material_text._new_user_revision(
                        subject_id=subject_id,
                        record=record,
                        auto={
                            "parser_signature": document["engine_request"][
                                "parser_signature"
                            ]
                        },
                        base=base_revision,
                        blocks=blocks,
                    )
                    material_text._write_revision(subject_id, new_revision)
                    signature = material_text._signature(
                        identity_id=material_id,
                        material_revision=str(record.get("revision") or ""),
                        source_sha256=str(record.get("sha256") or ""),
                        source_material_id=material_id,
                        source_material_revision=str(record.get("revision") or ""),
                        text_revision=str(new_revision["text_revision"]),
                        origin="user_edit",
                        parser_signature=new_revision.get("parser_signature"),
                        quality_signature=document_state.quality_signature(document),
                        blocks=blocks,
                        via_material_id=None,
                    )
                    materials = dict(text_state["materials"])
                    materials[material_id] = material_text._pointer(
                        text_revision=str(new_revision["text_revision"]),
                        signature=signature,
                        material_revision=str(record.get("revision") or ""),
                        source_sha256=str(record.get("sha256") or ""),
                    )
                    material_text._write_state(subject_id, materials)
                    effective_blocks = blocks
                elif not current_identity["user_edited"]:
                    # An automatic text pointer, if any, must not hide the new
                    # parse pin. Only a genuine user_edit pointer is preserved.
                    pointer = text_state["materials"].get(material_id)
                    if pointer is not None and material_text._pointer_matches(
                        pointer, record
                    ):
                        revision = material_text.read_revision(
                            subject_id, material_id, str(pointer["text_revision"])
                        )
                        if revision.get("origin") != "user_edit":
                            materials = dict(text_state["materials"])
                            materials.pop(material_id, None)
                            material_text._write_state(subject_id, materials)
                document_materials = dict(state["materials"])
                document_materials[material_id] = {
                    "material_revision": str(record.get("revision") or ""),
                    "source_sha256": str(record.get("sha256") or ""),
                    "parse_revision": str(document["parse_revision"]),
                    "artifact_sha256": str(document["artifact_sha256"]),
                    "adoption_request_id": request_id,
                }
                new_document_state = document_state.write_state(
                    subject_id, document_materials
                )
                with material_text.read_scope():
                    after = _current_identity(subject_id, material_id, record)
                expected_effective = {
                    "text_revision": after["text_revision"],
                    "effective_text_signature": after["effective_text_signature"],
                }
                result = _adoption_result(
                    document=document,
                    effective=expected_effective,
                    adopted=True,
                    reason=None,
                    duplicate=False,
                    state_revision=new_document_state["revision"],
                    warnings=warnings,
                    user_edited=bool(effective_blocks is not None or after["user_edited"]),
                    visual_artifact_sha256=visual_sha,
                )
                result["update_status"] = "not_requested"
                if update_after:
                    intent = adoption_updates.stage_text_update(
                        subject_id,
                        material_id=material_id,
                        text_revision=str(expected_effective["text_revision"]),
                        effective_text_signature=str(
                            expected_effective["effective_text_signature"]
                        ),
                        material_revision=str(record.get("revision") or ""),
                        source_request_id=request_id,
                    )
                    result["update_intent_id"] = intent["intent_id"]
                    result["update_status"] = intent["status"]
                _remember_adoption(subject_id, request_id, digest, result, review_ack)
    if result["adopted"]:
        try:
            material_text._invalidate_indexes(subject_id, [record])
        except Exception:
            logger.warning("Could not invalidate indexes after document adoption")
    return result


__all__ = [
    "MAX_PAGES",
    "PARSE_ADAPTER_VERSION",
    "PARSE_KIND",
    "PARSE_NORMALIZER_VERSION",
    "PARSE_QUALITY_VERSION",
    "VISUAL_KIND",
    "adopt_candidate",
    "asset_response",
    "candidate_view",
    "cancel_event_for_tests",
    "capabilities",
    "create_parse_job",
    "create_visual_job",
    "public_document_job",
    "read_adoption_requests",
    "recent_candidates",
    "retry_parse_job",
    "run_document_parse_job",
    "shutdown_document_workers",
    "status",
]
