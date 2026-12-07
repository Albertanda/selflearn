"""Explicit source preparation before a study plan is fixed (SUB-FIX1-C).

The historical study worker planned windows from whatever parse cache happened
to exist. With no artifact it produced zero windows and reported a generic LLM
failure even though no model was ever called. This module is the write-side
seam the explicit build POST runs first:

1. verify the exact current material revision and SHA;
2. parse documents through the shared :class:`ParseService` cache, or build a
   derived OCR artifact for a standalone assignment image;
3. verify the bytes did not change while preparing;
4. return per-material coverage, including named ``unsupported``/``failed``
   reasons and ``needs_review`` quality.

It never runs during a GET. The parent job owns cancellation and persistence;
this module only performs one bounded material at a time.
"""

from __future__ import annotations

from . import exam_rows

import asyncio
import logging
from pathlib import Path
import tempfile
import threading
from typing import Any, Callable, Mapping, Sequence
import zipfile

from deeptutor.services.parsing.service import ParseService
from deeptutor.services.parsing.types import ParserError
from deeptutor.subjects import (
    material_catalog,
    material_reader,
    page_reprocess_state,
    repair_plan,
    source_ocr,
    study_extract,
    subject_operations,
    workbench_jobs,
)
from deeptutor.subjects.learning import budget_ledger, parse_plan
from deeptutor.subjects.workbench_contracts import (
    coverage_view,
    job_view,
    require_revision,
    require_uuid4,
    utc_now,
)
from deeptutor.subjects.workbench_errors import WorkbenchCode, WorkbenchError

MAX_PREPARE_MATERIALS = 100
PREPARE_TIMEOUT_SECONDS = 300.0
MAX_OCR_OUTPUT_BUDGET = 65_536
MAX_REPROCESS_PAGES = source_ocr.MAX_REPROCESS_PAGES
IMAGE_EXTENSIONS = frozenset({".png", ".jpg", ".jpeg", ".webp", ".gif", ".bmp"})


logger = logging.getLogger(__name__)


def _sha(path: Path) -> str:
    import hashlib

    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _unsupported_reason(record: Mapping[str, Any]) -> str:
    representation = str(record.get("representation") or "document")
    if representation == "recording":
        return "recording_without_text"
    if representation == "raw_transcript" and record.get("kind") == "lecture":
        return "raw_lecture_requires_cleaned_transcript"
    return ""


def _is_image(record: Mapping[str, Any]) -> bool:
    return Path(str(record.get("filename") or "")).suffix.lower() in IMAGE_EXTENSIONS


def needs_preparation(subject_id: str, record: Mapping[str, Any]) -> bool:
    """Read-only: whether this material lacks an unambiguous source artifact.

    A settings mismatch is *not* a missing artifact: the selected text remains
    readable and this stays false. Ambiguous legacy caches and invalid pinned
    revisions are also not "prepare automatically": a new parse must be an
    explicit recognition/adoption action, never a side effect of indexing.
    No parser, OCR model, directory or cache is touched here.
    """
    if record.get("deleted") or _unsupported_reason(record):
        return False
    if _is_image(record):
        try:
            path = material_reader.resolve_material_file(subject_id, record)
        except Exception:
            return True
        artifact = source_ocr.load_ocr_artifact_for_path(path)
        return artifact is None or artifact.get("status") == "partial"
    try:
        projection = material_reader.source_blocks(subject_id, str(record.get("material_id") or ""))
    except Exception:
        return True
    if projection.get("status") in {"ambiguous", "error"}:
        return False
    return projection.get("status") != "available" or not projection.get("blocks")


def _row(
    record: Mapping[str, Any],
    *,
    state: str,
    reason: str = "",
    quality: str = "unavailable",
    blocks: int = 0,
    derived: bool = False,
) -> dict[str, Any]:
    return {
        "material_id": str(record.get("material_id") or ""),
        "filename": str(record.get("filename") or ""),
        "material_revision": str(record.get("revision") or ""),
        "sha256": str(record.get("sha256") or ""),
        "state": state,
        "reason": reason,
        "quality": quality,
        "blocks": int(blocks),
        "derived": bool(derived),
    }


def _verify_unchanged(subject_id: str, record: Mapping[str, Any]) -> Path:
    from deeptutor.subjects import material_catalog

    current, _, _ = material_catalog.find_material(subject_id, str(record["material_id"]))
    if (
        current.get("deleted")
        or current.get("revision") != record.get("revision")
        or current.get("sha256") != record.get("sha256")
    ):
        raise WorkbenchError(WorkbenchCode.SOURCE_CHANGED)
    path = material_reader.resolve_material_file(subject_id, record)
    actual = _sha(path)
    expected = str(record.get("sha256") or "")
    if expected and actual != expected:
        raise WorkbenchError(WorkbenchCode.SOURCE_CHANGED)
    return path


def plan_material(subject_id: str, record: Mapping[str, Any]) -> dict[str, Any]:
    """Build the C04 plan for one current material using the upload hash.

    The hash captured by the upload transaction is reused, so planning does not
    read the file a second time just to hash it.  The material revision and
    bytes are still checked before the plan is returned.  This is read-only:
    no parser, OCR/VLM, settings migration or cache write is started.
    """

    unsupported = _unsupported_reason(record)
    if unsupported:
        return {
            "status": "unsupported_source",
            "reason": unsupported,
            "message": "This material is not a directly parseable document source.",
            "plan": None,
            "engine_request": None,
            "candidates": [],
            "probe": None,
            "material_id": str(record.get("material_id") or ""),
            "material_revision": str(record.get("revision") or ""),
        }
    try:
        path = _verify_unchanged(subject_id, record)
    except WorkbenchError as exc:
        return {
            "status": "invalid_source",
            "reason": "source_changed",
            "message": "The material bytes/revision changed before planning.",
            "plan": None,
            "engine_request": None,
            "candidates": [],
            "probe": None,
            "material_id": str(record.get("material_id") or ""),
            "material_revision": str(record.get("revision") or ""),
            "error_code": str(getattr(exc, "code", "")),
        }
    supplied = record.get("sha256")
    source_sha = supplied if isinstance(supplied, str) and len(supplied) == 64 else None
    try:
        capabilities = parse_plan.configured_capabilities()
    except Exception:
        return {
            "status": "blocked_configuration",
            "reason": "capability_probe_failed",
            "message": "Configured parsing capabilities could not be read safely.",
            "plan": None,
            "engine_request": None,
            "candidates": [],
            "probe": None,
            "material_id": str(record.get("material_id") or ""),
            "material_revision": str(record.get("revision") or ""),
        }
    decision = parse_plan.build_parse_plan(
        path,
        capabilities=capabilities,
        source_sha256=source_sha,
    )
    decision["material_id"] = str(record.get("material_id") or "")
    decision["material_revision"] = str(record.get("revision") or "")
    return decision


def _parser_reason(exc: BaseException) -> str:
    text = str(exc or "").lower()
    if "not ready" in text or "unknown document-parsing engine" in text:
        return "parser_unavailable"
    if "doesn't support" in text or "does not support" in text:
        return "parser_unsupported"
    if "no content" in text or "produced no content" in text:
        return "source_unreadable"
    return "parse_failed"


async def _parse_source(subject_id, record, path, cancel, request=None, replace_cache=False):
    """Drain a cancelled parser thread; expose its cache only after validation."""
    stop = threading.Event()

    def cancelled():
        return stop.is_set() or bool(cancel and cancel())

    cache_root = ParseService()._cache_root()
    cache_root.mkdir(parents=True, exist_ok=True)

    def parse():
        from deeptutor.services.parsing import cache
        from deeptutor.subjects import json_store

        # Serialize only same-source/signature work. Readers use immutable
        # generations and never acquire this lock.
        signature = str((request or {}).get("parser_signature") or "legacy")
        key = cache.source_hash_from_path(path)
        with json_store.json_transaction(cache_root / ".source-locks" / key / signature):
            if cancelled():
                return
            if isinstance(request, Mapping):
                current = material_reader.source_blocks(subject_id, str(record["material_id"]))
                reuse = material_reader.recognition_reuse_decision(subject_id, record, current, operation="upload")
                if (reuse.get("can_reuse") and current.get("actual_parser_signature") == signature):
                    return
            with tempfile.TemporaryDirectory(prefix=".source-prepare-", dir=cache_root) as temporary:
                engine = str(request.get("engine") or "") if isinstance(request, Mapping) else ""
                override = request if engine in {"mineru", "deepseek"} else None
                parsed = ParseService(cache_root=Path(temporary)).parse(
                    path, engine=engine or None, config_override=override,
                )
                if cancelled():
                    return
                _verify_unchanged(subject_id, record)
                target = cache.lookup(cache_root, parsed.source_hash, parsed.parser_signature)
                if target is None or replace_cache or isinstance(request, Mapping):
                    cache.publish_generation(cache_root, parsed)

    task = asyncio.create_task(asyncio.to_thread(parse))
    try:
        await asyncio.shield(task)
    except asyncio.CancelledError:
        stop.set()
        while not task.done():
            try:
                await asyncio.shield(task)
            except asyncio.CancelledError:
                continue
            except Exception:
                break
        # Retrieve the worker error; the cancellation still owns the outcome.
        if not task.cancelled():
            task.exception()
        raise


async def _prepare_one(
    subject_id: str,
    record: Mapping[str, Any],
    *,
    cancel: Callable[[], bool] | None = None,
    operation: str = "explicit",
) -> dict[str, Any]:
    unsupported = _unsupported_reason(record)
    if unsupported:
        return _row(record, state="unsupported", reason=unsupported)
    try:
        path = _verify_unchanged(subject_id, record)
    except WorkbenchError:
        return _row(record, state="failed", reason="source_changed")
    except Exception:
        return _row(record, state="failed", reason="source_missing")

    if _is_image(record):
        decision = plan_material(subject_id, record)
        if decision.get("status") != "ready":
            blocked = decision.get("status") in {"blocked_configuration", "unsupported_source"}
            return _row(
                record,
                state="unsupported" if blocked else "failed",
                reason=str(decision.get("reason") or "parse_plan_unavailable"),
            )

        artifact = source_ocr.load_ocr_artifact_for_path(path)
        if artifact and exam_rows.eligible(record):
            source_ocr.restore_exam_rows(subject_id, record["sha256"], 1, artifact)
        if artifact is None or artifact.get("status") == "partial":
            try:
                artifact = await asyncio.wait_for(
                    source_ocr.ensure_ocr_artifact(
                        path,
                        source_file=str(record.get("filename") or path.name),
                        material_id=str(record.get("material_id") or ""),
                        **({"exam_subject": subject_id} if exam_rows.eligible(record) else {}),
                        cancel=cancel,
                    ),
                    timeout=PREPARE_TIMEOUT_SECONDS,
                )
            except asyncio.CancelledError:
                raise
            except WorkbenchError:
                raise
            except Exception:
                artifact = None
        if cancel is not None and cancel():
            return _row(record, state="unprocessed", reason="cancelled")
        try:
            _verify_unchanged(subject_id, record)
        except WorkbenchError:
            return _row(record, state="failed", reason="source_changed")
        if artifact is None:
            return _row(record, state="unsupported", reason="vision_unavailable")
        if artifact.get("status") == "unsupported" and not artifact.get("blocks"):
            return _row(
                record,
                state="unsupported",
                reason=str(artifact.get("reason") or "vision_unavailable"),
                derived=True,
            )
        return _row(
            record,
            state="partial" if artifact.get("status") != "complete" else "ready",
            reason="ocr_needs_review" if artifact.get("status") != "complete" else "",
            quality=str(artifact.get("quality") or "needs_review"),
            blocks=len(artifact.get("blocks") or []),
            derived=True,
        )

    # Already-textual sources are their own public artifact; no parse is needed.
    if path.suffix.lower() in (".txt", ".md", ".markdown"):
        try:
            projection = material_reader.source_blocks(
                subject_id, str(record.get("material_id") or "")
            )
        except Exception:
            projection = {}
        if projection.get("status") == "available" and projection.get("blocks"):
            return _row(
                record,
                state="ready",
                quality=str(projection.get("quality") or "complete"),
                blocks=len(projection.get("blocks") or []),
            )
        return _row(record, state="failed", reason="source_unreadable")

    try:
        projection = material_reader.source_blocks(
            subject_id, str(record.get("material_id") or "")
        )
    except Exception:
        projection = {}
    reuse = material_reader.recognition_reuse_decision(
        subject_id, record, projection, operation=operation,
    )
    reuse_action = str(reuse.get("action") or "")
    if reuse.get("can_reuse") and reuse_action in {"reuse", "re_evaluate", "pages_repair"}:
        quality = str(projection.get("quality") or "complete")
        return _row(
            record,
            state="ready" if quality == "complete" and reuse_action == "reuse" else "partial",
            reason=str(reuse.get("reason_code") or "") if reuse_action != "reuse" else "",
            quality=quality,
            blocks=len(projection.get("blocks") or []),
        )
    decision = plan_material(subject_id, record)
    if decision.get("status") != "ready":
        blocked = decision.get("status") in {"blocked_configuration", "unsupported_source"}
        return _row(
            record,
            state="unsupported" if blocked else "failed",
            reason=str(decision.get("reason") or "parse_plan_unavailable"),
        )

    replace_cache = bool(
        projection.get("status") == "available"
        and str(reuse.get("action") or "") == "reparse"
        and str(projection.get("actual_parser_signature") or "")
        == str(decision.get("engine_request", {}).get("parser_signature") or "")
    )
    try:
        await asyncio.wait_for(
            _parse_source(
                subject_id,
                record,
                path,
                cancel,
                request=decision.get("engine_request"),
                replace_cache=replace_cache,
            ),
            timeout=PREPARE_TIMEOUT_SECONDS,
        )
    except asyncio.CancelledError:
        raise
    except TimeoutError:
        return _row(record, state="failed", reason="parse_timeout")
    except (ParserError, OSError, ValueError) as exc:
        return _row(record, state="failed", reason=_parser_reason(exc))
    except Exception:
        return _row(record, state="failed", reason="parse_failed")

    if cancel is not None and cancel():
        return _row(record, state="unprocessed", reason="cancelled")
    try:
        _verify_unchanged(subject_id, record)
        projection = material_reader.source_blocks(subject_id, str(record.get("material_id") or ""))
    except WorkbenchError:
        return _row(record, state="failed", reason="source_changed")
    except Exception:
        return _row(record, state="failed", reason="source_read_failed")
    if projection.get("status") == "available" and not projection.get("blocks") and any(
        page.get("slide") and page.get("reason") == "no_text_visual"
        for page in projection.get("quality_pages") or []
    ):
        return _row(record, state="partial", reason="no_text_visual", quality="needs_review")
    if projection.get("status") != "available" or not projection.get("blocks"):
        return _row(record, state="failed", reason="source_unreadable")
    quality = str(projection.get("quality") or "complete")
    return _row(
        record,
        state="ready" if quality == "complete" else "partial",
        reason=str(projection.get("quality_reason") or "formula_needs_review")
        if quality != "complete"
        else "",
        quality=quality,
        blocks=len(projection.get("blocks") or []),
    )


async def prepare_materials(
    subject_id: str,
    material_ids: Sequence[str] | None,
    *,
    cancel: Callable[[], bool] | None = None,
    on_progress: Callable[[int, int, Mapping[str, Any]], None] | None = None,
    allow_provider_calls: bool = True,
    operation: str = "explicit",
) -> dict[str, Any]:
    """Prepare the requested current materials, in stable id order."""
    records = study_extract.material_records(subject_id, material_ids)
    if len(records) > MAX_PREPARE_MATERIALS:
        raise WorkbenchError(
            WorkbenchCode.INVALID_INPUT,
            detail="来源准备一次最多处理 100 份资料，请拆分选区",
        )
    rows: list[dict[str, Any]] = []
    ocr_budget = 0
    total = len(records)
    for index, record in enumerate(records, 1):
        if cancel is not None and cancel():
            rows.append(_row(record, state="unprocessed", reason="cancelled"))
            continue
        if not allow_provider_calls:
            # A learning budget authorizes extraction, not an additional OCR
            # or document service. Reuse readable effective text without
            # entering any parser/vision path; recognition remains explicit.
            try:
                _verify_unchanged(subject_id, record)
                projection = material_reader.source_blocks(subject_id, str(record.get("material_id") or ""))
            except Exception:
                projection = {}
            if projection.get("status") == "available" and projection.get("blocks"):
                quality = str(projection.get("quality") or "complete")
                row = _row(record, state="ready" if quality == "complete" else "partial",
                    quality=quality, blocks=len(projection["blocks"]))
            else:
                row = _row(record, state="unsupported", reason="recognition_authorization_required")
            rows.append(row)
            if on_progress is not None:
                on_progress(index, total, row)
            continue
        if _is_image(record) and needs_preparation(subject_id, record):
            if ocr_budget + source_ocr.OCR_MAX_TOKENS > MAX_OCR_OUTPUT_BUDGET:
                rows.append(_row(record, state="unprocessed", reason="ocr_budget_exhausted"))
                if on_progress is not None:
                    on_progress(index, total, rows[-1])
                continue
            ocr_budget += source_ocr.OCR_MAX_TOKENS
        if Path(str(record.get("filename") or "")).suffix.lower() == ".pptx":
            from deeptutor.services.parsing.formula_catalog_upgrade import prepare_material_catalog
            try:
                await asyncio.to_thread(prepare_material_catalog, subject_id, record)
            except (OSError, ValueError, KeyError, zipfile.BadZipFile):
                logger.warning("Could not inventory PPTX formulas for %s", record.get("material_id"))
        row = await _prepare_one(subject_id, record, cancel=cancel, operation=operation)
        rows.append(row)
        if on_progress is not None:
            on_progress(index, total, row)
    ready = [row for row in rows if row["state"] in ("ready", "partial")]
    blocked = [row for row in rows if row["state"] not in ("ready", "partial")]
    return {
        "rows": rows,
        "ready": ready,
        "blocked": blocked,
        "total": total,
        "prepared": len(ready),
        "failed": sum(1 for row in rows if row["state"] == "failed"),
        "unsupported": sum(1 for row in rows if row["state"] == "unsupported"),
        "needs_review": sum(1 for row in rows if row["state"] == "partial"),
        "cancelled": bool(cancel is not None and cancel()),
        "ocr_output_budget": ocr_budget,
    }


# ---------------------------------------------------------------------------
# Explicit bounded PDF problem-page OCR (SUB-FIX2 F2-04)
# ---------------------------------------------------------------------------
_PAGE_CANCELS: dict[str, "threading.Event"] = {}
_PAGE_CANCELS_LOCK = threading.Lock()
_PAGE_TASKS: set[asyncio.Task] = set()


def cancel_page_event_for_tests(subject_id: str, job_id: str) -> threading.Event:
    key = f"{subject_id}:{job_id}"
    with _PAGE_CANCELS_LOCK:
        event = _PAGE_CANCELS.get(key)
        if event is None:
            event = threading.Event()
            _PAGE_CANCELS[key] = event
        return event


def _cleanup_page_event(subject_id: str, job_id: str) -> None:
    with _PAGE_CANCELS_LOCK:
        _PAGE_CANCELS.pop(f"{subject_id}:{job_id}", None)


def _pdf_page_count(path: Path) -> int:
    import pymupdf

    with pymupdf.open(path) as document:
        if document.needs_pass:
            raise ValueError("encrypted PDF")
        return int(document.page_count)


def _page_quality_pages(subject_id: str, material_id: str) -> list[dict]:
    projection = material_reader.source_blocks(subject_id, material_id)
    if projection.get("status") != "available":
        raise WorkbenchError(WorkbenchCode.SOURCE_MISSING)
    return [dict(row) for row in projection.get("quality_pages") or [] if isinstance(row, Mapping)]


def _problem_pages(quality_pages: Mapping[int, Mapping[str, Any]]) -> list[int]:
    return sorted(
        page
        for page, row in quality_pages.items()
        if str(row.get("status") or "") in repair_plan.PROBLEM_STATUSES
    )


def _legacy_failed_pages(subject_id: str, prior_job_id: str, *, material_id: str) -> list[int]:
    prior = workbench_jobs.read_job(subject_id, prior_job_id)
    meta = prior.get("metadata") if isinstance(prior.get("metadata"), dict) else {}
    if prior.get("kind") != "page_reprocess" or str(meta.get("material_id") or "") != material_id:
        raise WorkbenchError(WorkbenchCode.INVALID_INPUT, detail="请选择这份材料上一次重新识别页面的任务。")
    results = page_reprocess_state.results(subject_id, prior_job_id, meta)
    successful = {row["page"] for row in results if type(row.get("page")) is int and row.get("status") == "success"}
    return sorted(int(page) for page in page_reprocess_state.pages(subject_id, prior_job_id, meta) if page not in successful)


def create_page_reprocess_job(
    subject_id: str,
    *,
    material_id: str,
    pages: Sequence[int] | None = None,
    expected_material_revision: str,
    request_id: str,
    background_tasks: Any,
    mode: str = "ocr",
    retry_of: str | None = None,
    selection: Mapping[str, Any] | None = None,
    force: bool = False,
    budget: Mapping[str, Any] | None = None,
    auto_repair_parent_job_id: str | None = None,
    budget_ledger_id: str | None = None,
) -> dict:
    """Queue every selected problematic PDF page, without an eight-page cap."""

    if mode != "ocr":
        raise WorkbenchError(WorkbenchCode.INVALID_INPUT, detail="仅支持按问题页 OCR")
    expected_material_revision = require_revision(
        expected_material_revision, what="expected_material_revision"
    )
    request_id = require_uuid4(request_id)
    clean_force = repair_plan.force_value(force)
    explicit_selection = selection is not None
    if pages is not None and any(type(page) is not int for page in pages):
        raise WorkbenchError(WorkbenchCode.INVALID_INPUT, detail="页码必须是整数")
    clean_selection = repair_plan.normalize_selection(
        selection,
        legacy_targets=[{"page": page} for page in (pages or [])],
    )
    digest = material_catalog.request_digest("page_reprocess_request_v3", {
        "material_id": material_id, "material_revision": expected_material_revision,
        "mode": mode, "retry_of": retry_of, "selection": clean_selection,
        "force": clean_force, "budget": budget,
    })
    prior = workbench_jobs.lookup_result(subject_id, request_id, digest)
    if prior is not None:
        return {"job": prior, "duplicate": True}
    record, _revision, _legacy = material_catalog.find_material(subject_id, material_id)
    if record.get("deleted") or str(record.get("revision") or "") != expected_material_revision:
        raise WorkbenchError(WorkbenchCode.SOURCE_CHANGED)
    if Path(str(record.get("filename") or "")).suffix.lower() not in {".pdf", *IMAGE_EXTENSIONS}:
        raise WorkbenchError(WorkbenchCode.INVALID_INPUT, detail="此格式暂不支持原页 OCR")
    from deeptutor.subjects import document_state

    try:
        pinned = document_state.pointer_for(subject_id, material_id)
    except document_state.DocumentStateError as exc:
        raise WorkbenchError(
            WorkbenchCode.DOC_MIGRATION_REQUIRED,
            detail="该材料已有权威识别版本，请使用视觉候选核对，不写入旧页 OCR overlay。",
            cause=exc,
        ) from exc
    if pinned is not None:
        raise WorkbenchError(
            WorkbenchCode.DOC_MIGRATION_REQUIRED,
            detail="该材料已采用结构化识别版本，请从文档核对面板创建视觉候选；旧页 OCR overlay 不再写入。",
        )
    projection = material_reader.source_blocks(subject_id, material_id)
    quality_pages = {
        int(row["page"]): dict(row)
        for row in projection.get("quality_pages") or []
        if isinstance(row, Mapping) and type(row.get("page")) is int
    }
    source_path = _verify_unchanged(subject_id, record)
    try:
        total_pages = 1 if _is_image(record) else _pdf_page_count(source_path)
    except (RuntimeError, OSError, ValueError) as exc:
        raise WorkbenchError(
            WorkbenchCode.INVALID_INPUT,
            detail="无法读取 PDF 原件的页数，请检查文件是否损坏或加密，再重新上传。",
            cause=exc,
        ) from exc
    # A scanned/image-only PDF can have an available base projection with no
    # text blocks. The explicit source page is still renderable and must remain
    # OCR-able; only an unavailable base parse needs first recognition.
    base_available = projection.get("status") == "available" or _is_image(record)
    if not base_available:
        raise WorkbenchError(
            WorkbenchCode.SOURCE_MISSING,
            detail="这份 PDF 还没有可用的基础解析，请先完成首次识别，再指定原页。",
        )
    if not quality_pages and clean_selection["mode"] == "all_problems":
        raise WorkbenchError(
            WorkbenchCode.SOURCE_MISSING,
            detail="这份 PDF 还没有页级质量表；如确认要重识某页，请直接指定原页。",
        )
    if clean_selection["mode"] == "all_problems":
        clean_pages = _problem_pages(quality_pages)
        if not clean_pages:
            raise WorkbenchError(WorkbenchCode.DOC_NO_PROBLEM_PAGES)
    elif clean_selection["mode"] == "failed":
        old = workbench_jobs.read_job(subject_id, str(clean_selection["prior_job_id"]))
        old_meta = old.get("metadata") or {}
        if old.get("status") in {"queued", "running"}:
            raise WorkbenchError(WorkbenchCode.INVALID_INPUT, detail="原任务仍在处理")
        if old_meta.get("expected_material_revision") != expected_material_revision or old_meta.get("expected_source_sha") != record.get("sha256"):
            raise WorkbenchError(WorkbenchCode.SOURCE_CHANGED)
        clean_pages = _legacy_failed_pages(
            subject_id, str(clean_selection["prior_job_id"]), material_id=material_id
        )
        if not clean_pages:
            raise WorkbenchError(WorkbenchCode.DOC_NO_PROBLEM_PAGES, detail="原任务没有失败或未处理页。")
    else:
        clean_pages = []
        for raw in clean_selection["targets"]:
            page = raw.get("page")
            if type(page) is not int or page < 1:
                raise WorkbenchError(WorkbenchCode.INVALID_INPUT, detail="请输入从 1 开始的整数页码。")
            if page in clean_pages:
                raise WorkbenchError(WorkbenchCode.INVALID_INPUT, detail="页码重复")
            if not explicit_selection:
                page_row = quality_pages.get(page)
                if page_row is None:
                    raise WorkbenchError(WorkbenchCode.INVALID_INPUT, detail="页码超出 PDF 页数")
                if page_row.get("status") not in ("needs_review", "unreadable", "warning", "partial", "failed", "unprocessed"):
                    raise WorkbenchError(WorkbenchCode.INVALID_INPUT, detail="所选页没有质量问题")
            # New selection may name a healthy page or a page missing from an
            # older quality table; the user explicitly chose the physical page.
            clean_pages.append(page)
        if not clean_pages:
            raise WorkbenchError(WorkbenchCode.INVALID_INPUT, detail="至少选择一个页")
    for page in clean_pages:
        if page < 1 or page > total_pages:
            raise WorkbenchError(
                WorkbenchCode.INVALID_INPUT,
                detail=f"第 {page} 页超出范围，这份 PDF 共 {total_pages} 页。",
            )
    clean_budget = repair_plan.default_budget(
        len(clean_pages),
        model_output_limit=source_ocr.PDF_PAGE_MAX_TOKENS,
        explicit=budget,
    )
    if clean_budget["max_single_output"] > source_ocr.PDF_PAGE_MAX_TOKENS:
        raise WorkbenchError(WorkbenchCode.INVALID_INPUT, detail="单次输出超过 OCR 支持上限")
    selection_descriptor = repair_plan.selection_descriptor(
        selection=clean_selection,
        force=clean_force,
        targets=[{"page": page, "asset_id": None, "bbox": None} for page in clean_pages],
        quality_sig=repair_plan.quality_signature(
            [quality_pages[page] for page in sorted(quality_pages)] if quality_pages else []
        ),
    )
    _rows, catalog_revision, _legacy = material_catalog.effective_materials(
        subject_id, include_deleted=True
    )
    metadata = {
        "material_id": material_id,
        "pages": sorted(clean_pages) if len(clean_pages) <= 128 else [],
        "target_count": len(clean_pages),
        "mode": mode,
        "selection": selection_descriptor,
        "force": clean_force,
        "budget": clean_budget,
        "budget_ledger_id": str(budget_ledger_id or ""),
        "auto_repair_parent_job_id": str(auto_repair_parent_job_id or ""),
        "auto_repair_round": 1 if auto_repair_parent_job_id else 0,
        "candidate_only": bool(auto_repair_parent_job_id and workbench_jobs.read_job(
            subject_id, auto_repair_parent_job_id)["metadata"].get("reading_recovery") == "running"),
        "budget_explicit": budget is not None,
        "ocr_identity": source_ocr.current_ocr_identity(),
        "expected_material_revision": expected_material_revision,
        "expected_source_sha": str(record.get("sha256") or ""),
        "quality_signature": str(projection.get("quality_signature") or ""),
        "remaining_output_budget": int(clean_budget.get("max_output_tokens") or 0),
        "results": [],
    }
    created = workbench_jobs.create_job(
        subject_id,
        kind="page_reprocess",
        kb_name="",
        source_revision=catalog_revision or "none",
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
        retry_of=retry_of,
        attempt=int(workbench_jobs.read_job(subject_id, retry_of).get("attempt") or 1) + 1 if retry_of else 1,
        phase="queued",
        progress_total=len(clean_pages),
        progress_unit="files",
        coverage=coverage_view(total=len(clean_pages), state="not_started"),
        metadata=metadata,
        exclusive_key=f"page_reprocess:{material_id}" if auto_repair_parent_job_id else "llm_derived",
    )
    if created.get("duplicate"):
        return {"job": created["job"], "duplicate": True}
    job_id = str(created["job"]["job_id"])
    try:
        if len(clean_pages) > 128:
            descriptor = page_reprocess_state.freeze_pages(subject_id, job_id, sorted(clean_pages))
            workbench_jobs.update_job(subject_id, job_id, mutate=lambda row: {
                **row, "metadata": {**row["metadata"], "page_batches": descriptor},
            })
        if background_tasks is not None and hasattr(background_tasks, "add_task"):
            background_tasks.add_task(run_page_reprocess_job, subject_id, job_id)
        else:
            _start_page_worker(subject_id, job_id)
    except BaseException as exc:
        workbench_jobs.complete_job(
            subject_id,
            job_id,
            status="failed",
            phase="scheduler_failed",
            error_code="workbench_storage_error",
            error_message="问题页 OCR 任务未能启动，请重试。",
        )
        raise WorkbenchError(WorkbenchCode.STORAGE_ERROR, cause=exc) from exc
    return {"job": job_view(workbench_jobs.read_job(subject_id, job_id)), "duplicate": False}

def retry_page_reprocess_job(
    subject_id: str,
    job_id: str,
    *,
    request_id: str,
    background_tasks: Any,
) -> dict:
    old = workbench_jobs.read_job(subject_id, job_id)
    if old.get("kind") != "page_reprocess":
        raise WorkbenchError(WorkbenchCode.INVALID_INPUT)
    if old.get("status") not in ("failed", "interrupted", "cancelled", "completed"):
        raise WorkbenchError(WorkbenchCode.INVALID_INPUT, detail="任务当前不可重试")
    metadata = old.get("metadata") if isinstance(old.get("metadata"), dict) else {}
    return create_page_reprocess_job(
        subject_id,
        material_id=str(metadata.get("material_id") or ""),
        selection={"mode": "failed", "prior_job_id": job_id},
        force=bool(metadata.get("force")),
        budget=metadata.get("budget") if metadata.get("budget_explicit") else None,
        expected_material_revision=str(metadata.get("expected_material_revision") or ""),
        request_id=request_id,
        background_tasks=background_tasks,
        mode="ocr",
        retry_of=job_id,
    )


async def run_page_reprocess_job(subject_id: str, job_id: str) -> None:
    event = cancel_page_event_for_tests(subject_id, job_id)
    owned = asyncio.current_task()
    if owned is not None:
        _PAGE_TASKS.add(owned)
    lease = None
    results: list[dict] = []
    before_artifact = None
    candidate_only = False
    record = None
    ledger = None
    try:
        try:
            job = workbench_jobs.claim_job(subject_id, job_id)
        except WorkbenchError:
            return
        if job.get("status") == "cancelled":
            return
        metadata = job.get("metadata") if isinstance(job.get("metadata"), dict) else {}
        material_id = str(metadata.get("material_id") or "")
        pages = page_reprocess_state.pages(subject_id, job_id, metadata)
        if not material_id or not pages:
            raise WorkbenchError(WorkbenchCode.INVALID_INPUT)
        record, _revision, _legacy = material_catalog.find_material(subject_id, material_id)
        if (
            record.get("deleted")
            or str(record.get("revision") or "") != str(metadata.get("expected_material_revision") or "")
            or str(record.get("sha256") or "") != str(metadata.get("expected_source_sha") or "")
        ):
            raise WorkbenchError(WorkbenchCode.SOURCE_CHANGED)
        from deeptutor.subjects import document_state

        if document_state.pointer_for(subject_id, material_id) is not None:
            raise WorkbenchError(
                WorkbenchCode.DOC_MIGRATION_REQUIRED,
                detail="该材料在排队后已采用结构化识别版本，旧页 OCR 不得覆盖权威版本。",
            )
        lease = subject_operations.acquire_activity(subject_id, kind="page-ocr")
        path = _verify_unchanged(subject_id, record)
        projection = material_reader.source_blocks(subject_id, material_id)
        before_artifact = projection.get("artifact_sha256")
        if (not _is_image(record) and projection.get("status") != "available") or str(projection.get("quality_signature") or "") != str(metadata.get("quality_signature") or ""):
            raise WorkbenchError(WorkbenchCode.SOURCE_CHANGED)

        def _cancel() -> bool:
            if event.is_set():
                return True
            try:
                parent_id = metadata.get("auto_repair_parent_job_id")
                if parent_id:
                    from deeptutor.subjects.document_auto_repair import _parent_cancelled

                    if _parent_cancelled(subject_id, parent_id):
                        return True
                _verify_unchanged(subject_id, record)
                return bool(workbench_jobs.read_job(subject_id, job_id).get("cancel_requested"))
            except (WorkbenchError, OSError):
                return True

        try:
            ledger = budget_ledger.open_for_job(
                subject_id, str(metadata.get("budget_ledger_id") or job_id),
                budget=metadata.get("budget") if isinstance(metadata.get("budget"), Mapping) else None,
                metadata={"kind": "page_reprocess", "material_id": material_id},
            )
        except budget_ledger.BudgetError as exc:
            raise WorkbenchError(WorkbenchCode.DOC_BUDGET_EXHAUSTED, detail=exc.message) from exc
        ocr_identity = source_ocr.current_ocr_identity()
        if "ocr_identity" in metadata and metadata["ocr_identity"] != ocr_identity:
            raise WorkbenchError(WorkbenchCode.DOC_REVISION_CONFLICT, detail="OCR 模型配置已变化")
        stop_reason = None
        parent_id = metadata.get("auto_repair_parent_job_id")
        parent = workbench_jobs.read_job(subject_id, parent_id) if parent_id else {}
        candidate_only = metadata.get("candidate_only") or parent.get("metadata", {}).get("reading_recovery") == "running"
        batch_parent = bool(parent_id)
        for page in pages:
            if source_ocr.current_ocr_identity() != ocr_identity:
                raise WorkbenchError(WorkbenchCode.DOC_REVISION_CONFLICT, detail="识别模型配置已变化，请重新检查后再开始")
            if stop_reason is not None:
                results.append({"page": page, "status": "unprocessed", "reason": "budget_exhausted"})
                continue
            if _cancel():
                results.append({"page": page, "status": "unprocessed", "reason": "cancelled"})
                continue
            exam = exam_rows.eligible(record)
            identity = f"{ocr_identity}:{exam_rows.VERSION}" if exam else ocr_identity
            cache_identity = source_ocr.page_cache_identity(identity, metadata["expected_source_sha"], page)
            cached = None
            if not metadata.get("force") and not _is_image(record):
                cached = next(
                    (
                        row for row in source_ocr.load_pdf_page_artifact_versions(
                            path, full_sha=metadata["expected_source_sha"], page_index=page - 1)
                        if int(row.get("page_idx", -1)) == page - 1
                        and row.get("status") in {"complete", "needs_review"}
                        and str(row.get("cache_identity") or "") == cache_identity
                    ),
                    None,
                )
            if cached is not None:
                if exam:
                    source_ocr.restore_exam_rows(subject_id, record["sha256"], page, cached)
                result = {
                    "page": page, "status": "success", "quality": "needs_review",
                    "artifact_sha256": str(cached.get("artifact_sha256") or ""),
                    "blocks_sha256": cached.get("blocks_sha256"),
                    "cache_reused": True,
                }
                results.append(result)
                _update_page_job(subject_id, job_id, results, len(pages))
                continue
            artifact = None
            for target_attempt in range(1, 2 if batch_parent else 3):
                if source_ocr.current_ocr_identity() != ocr_identity:
                    raise WorkbenchError(WorkbenchCode.DOC_REVISION_CONFLICT, detail="识别模型配置已变化，请重新检查后再开始")
                attempt_id = "att_" + source_ocr.hashlib.sha256(
                    f"page-ocr:{job_id}:{page}:{target_attempt}".encode()
                ).hexdigest()[:24]
                try:
                    ledger.reserve(
                        input_tokens=2048, output_tokens=int(metadata["budget"]["max_single_output"]),
                        model_id="pdf-page-ocr", units=1, attempt_id=attempt_id,
                    )
                    ledger.mark_sent(attempt_id)
                except budget_ledger.BudgetError:
                    stop_reason = ledger.summary().get("stop_reason") or {
                        "code": "budget_exhausted",
                        "message": "本次问题页预算已耗尽，可追加预算后继续。",
                        "action": "extend_budget",
                    }
                    break
                try:
                    _verify_unchanged(subject_id, record)
                    if _is_image(record):
                        operation = asyncio.create_task(source_ocr.ensure_ocr_artifact(
                            path, source_file=str(record.get("filename") or path.name),
                            material_id=material_id, cancel=_cancel, force=bool(metadata.get("force")),
                            **({"exam_subject": subject_id} if exam else {}),
                            max_tokens=int(metadata["budget"]["max_single_output"])))
                    else:
                        operation = asyncio.create_task(source_ocr.ensure_pdf_page_ocr(
                            path, page - 1, source_file=str(record.get("filename") or path.name),
                            material_id=None if candidate_only else material_id, cancel=_cancel, force=bool(metadata.get("force")),
                            cache_identity=cache_identity, max_tokens=int(metadata["budget"]["max_single_output"]),
                            **({"exam_subject": subject_id} if exam else {})))
                    try:
                        artifact = await asyncio.shield(operation)
                    except asyncio.CancelledError:
                        event.set()
                        while not operation.done():
                            try:
                                await asyncio.shield(operation)
                            except asyncio.CancelledError:
                                continue
                            except BaseException:
                                break
                        if not operation.cancelled():
                            operation.exception()
                        raise
                    _verify_unchanged(subject_id, record)
                except asyncio.CancelledError:
                    raise
                except Exception:
                    artifact = None
                try:
                    if artifact is None and batch_parent:
                        ledger.mark_unknown(attempt_id, reason="page_ocr_delivery_unknown")
                    else:
                        ledger.settle(
                            attempt_id,
                        usage=(artifact or {}).get("usage") or {"usage_source": "unavailable"},
                        status="succeeded" if artifact is not None and artifact.get("status") in {"complete", "needs_review"} else "failed",
                        diagnostic_code=None if artifact is not None and artifact.get("status") in {"complete", "needs_review"} else "page_ocr_failed",
                    )
                except budget_ledger.BudgetError:
                    pass
                if artifact is not None and artifact.get("status") in {"complete", "needs_review"}:
                    break
            if stop_reason is not None:
                results.append({"page": page, "status": "unprocessed", "reason": "budget_exhausted"})
                continue
            if artifact is None:
                result = {"page": page, "status": "unknown" if batch_parent else "failed", "reason": "page_ocr_failed"}
            elif artifact.get("status") == "unsupported":
                result = {"page": page, "status": "failed", "reason": str(artifact.get("reason") or "page_ocr_failed")}
            elif artifact.get("status") == "partial":
                result = {"page": page, "status": "failed", "quality": "needs_review", "reason": "output_truncated",
                          "artifact_sha256": str(artifact.get("artifact_sha256") or "")}
            else:
                result = {
                    "page": page,
                    "status": "success",
                    "quality": "needs_review",
                    "artifact_sha256": str(artifact.get("artifact_sha256") or ""),
                    "cache_reused": bool(artifact.get("cache_reused")),
                    "blocks_sha256": artifact.get("blocks_sha256"),
                }
            if result["status"] == "success" and not candidate_only:
                from deeptutor.subjects.workbench_indexing import invalidate_current_index
                invalidate_current_index(subject_id, str(record.get("kb_name") or ""),
                    reason="source_text_changed", strict=True)
            results.append(result)
            _update_page_job(subject_id, job_id, results, len(pages))
        if stop_reason is not None:
            workbench_jobs.update_job(
                subject_id, job_id,
                mutate=lambda row: {
                    **row,
                    "metadata": {**(row.get("metadata") or {}), "stop_reason": dict(stop_reason)},
                },
            )
            _finish_page_job(
                subject_id, job_id, results,
                status="completed", phase="completed_partial",
                coverage=coverage_view(
                    total=len(pages),
                    successful=sum(1 for row in results if row.get("status") == "success"),
                    failed=sum(1 for row in results if row.get("status") in {"failed", "unprocessed"}),
                    state="partial",
                ),
            )
            return
        if _cancel():
            _finish_page_job(subject_id, job_id, results, status="cancelled", phase="cancelled")
            return
        successes = sum(1 for row in results if row.get("status") == "success")
        failures = sum(1 for row in results if row.get("status") == "failed")
        coverage = coverage_view(
            total=len(pages), successful=successes, failed=failures,
            state="complete" if successes == len(pages) else ("partial" if successes else "failed"),
        )
        if successes == 0:
            reason = next((str(row.get("reason")) for row in results if row.get("status") == "failed"), "page_ocr_failed")
            _finish_page_job(
                subject_id, job_id, results,
                status="failed", phase="page_ocr_failed", coverage=coverage,
                error_code="workbench_source_missing" if reason == "source_changed" else "workbench_vision_unavailable",
                error_message="所选问题页均未得到可发布 OCR，原文与质量状态未伪装完成。",
            )
            return
        _finish_page_job(
            subject_id, job_id, results, status="completed",
            phase="completed" if successes == len(pages) else "completed_partial",
            coverage=coverage,
        )
    except asyncio.CancelledError:
        _finish_page_job(
            subject_id, job_id, results, status="interrupted", phase="interrupted",
            error_code="workbench_dependency_unavailable",
            error_message="服务关闭，问题页 OCR 任务已中断，请重试。",
        )
        raise
    except BaseException as exc:
        logging.getLogger(__name__).warning("Page OCR job failed: %s", type(exc).__name__)
        if isinstance(exc, WorkbenchError) and exc.code == WorkbenchCode.DOC_REVISION_CONFLICT:
            error_code = "workbench_doc_revision_conflict"
            error_message = "识别模型配置已变化，本轮已停止；请核对配置并重新开始。"
        elif isinstance(exc, WorkbenchError) and exc.code == WorkbenchCode.SOURCE_CHANGED:
            error_code = "workbench_source_changed"
            error_message = "原件已变化，未发布问题页 OCR。"
        else:
            error_code = "workbench_vision_unavailable"
            error_message = "问题页 OCR 未完成，原文和质量状态保持不变。"
        _finish_page_job(
            subject_id, job_id, results, status="failed", phase="failed",
            error_code=error_code, error_message=error_message,
        )
    finally:
        if ledger is not None and not metadata.get("budget_ledger_id"):
            terminal = workbench_jobs.read_job(subject_id, job_id)
            if terminal.get("status") in {"cancelled", "interrupted", "failed"}:
                ledger.cancel_active()
            elif terminal.get("phase") == "completed_partial":
                ledger.close(code="processing_stopped", message="本轮部分完成，历史用量已保留。")
            else:
                ledger.complete()
        if lease is not None:
            try:
                after = material_reader.source_blocks(subject_id, str(record["material_id"]))
                if not candidate_only and before_artifact is not None and after.get("artifact_sha256") != before_artifact:
                    from deeptutor.subjects.workbench_indexing import invalidate_current_index
                    invalidate_current_index(subject_id, str(record.get("kb_name") or ""),
                        reason="source_text_changed", strict=True)
            except (WorkbenchError, OSError):
                logging.getLogger(__name__).warning("Could not finalize page OCR index invalidation")
            finally:
                lease.release()
        if owned is not None:
            _PAGE_TASKS.discard(owned)
        _cleanup_page_event(subject_id, job_id)

def _update_page_job(
    subject_id: str,
    job_id: str,
    results: Sequence[Mapping[str, Any]],
    total: int,
) -> None:
    successes = sum(1 for row in results if row.get("status") == "success")
    failures = sum(1 for row in results if row.get("status") == "failed")
    coverage = coverage_view(
        total=total,
        successful=successes,
        failed=failures,
        state="partial" if successes or failures else "not_started",
    )
    checkpoint = page_reprocess_state.checkpoint(subject_id, job_id, results)
    workbench_jobs.update_job(
            subject_id,
            job_id,
            mutate=lambda record: {
                **record,
                "phase": "page_ocr",
                "progress": {
                    **record.get("progress", {}),
                    "processed": successes + failures,
                    "total": total,
                },
                "coverage": coverage,
                "metadata": {
                    **(record.get("metadata") if isinstance(record.get("metadata"), dict) else {}),
                    **checkpoint,
                },
            },
        )
    page_reprocess_state.published(subject_id, job_id)


def _finish_page_job(
    subject_id: str,
    job_id: str,
    results: Sequence[Mapping[str, Any]],
    *,
    status: str,
    phase: str,
    coverage: Mapping[str, Any] | None = None,
    error_code: str | None = None,
    error_message: str | None = None,
) -> None:
    if coverage is None:
        successes = sum(1 for row in results if row.get("status") == "success")
        failures = sum(1 for row in results if row.get("status") == "failed")
        record = workbench_jobs.read_job(subject_id, job_id)
        total = len(page_reprocess_state.pages(subject_id, job_id, record.get("metadata") or {}))
        coverage = coverage_view(
            total=max(total, len(results)),
            successful=successes,
            failed=failures,
            state="complete" if successes and not failures else ("failed" if failures else "not_started"),
        )
    try:
        checkpoint = page_reprocess_state.checkpoint(subject_id, job_id, results)
        workbench_jobs.update_job(
            subject_id,
            job_id,
            mutate=lambda record: {
                **record,
                "metadata": {
                    **(record.get("metadata") if isinstance(record.get("metadata"), dict) else {}),
                    **checkpoint,
                    "finished_at": utc_now(),
                },
            },
        )
        workbench_jobs.complete_job(
            subject_id,
            job_id,
            status=status,
            phase=phase,
            coverage=coverage,
            error_code=error_code,
            error_message=error_message,
            processed=sum(1 for row in results if row.get("status") in ("success", "failed")),
        )
        page_reprocess_state.published(subject_id, job_id)
        child = workbench_jobs.read_job(subject_id, job_id)
        parent_id = child["metadata"].get("auto_repair_parent_job_id")
        if parent_id and workbench_jobs.read_job(subject_id, parent_id)["kind"] == "document_batch_repair":
            from deeptutor.subjects.document_batch_repair import _current_identity
            record = material_catalog.find_material(subject_id, child["metadata"]["material_id"])[0]
            identity = _current_identity(subject_id, record)
            workbench_jobs.update_job(subject_id, job_id, mutate=lambda row: {
                **row, "metadata": {**row["metadata"], "batch_post_identity": identity}})
        try:
            from deeptutor.subjects import document_auto_repair

            document_auto_repair.on_child_finished(subject_id, job_id)
        except Exception:
            logging.getLogger(__name__).warning("Could not update automatic repair parent", exc_info=True)
    except Exception:
        logging.getLogger(__name__).warning("Could not finish page OCR job", exc_info=True)


def _start_page_worker(subject_id: str, job_id: str) -> None:
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        return
    task = loop.create_task(run_page_reprocess_job(subject_id, job_id))

    def _done(done: asyncio.Task) -> None:
        try:
            done.result()
        except asyncio.CancelledError:
            pass
        except BaseException:
            logging.getLogger(__name__).warning("Page OCR worker crashed", exc_info=True)

    task.add_done_callback(_done)



__all__ = [
    "MAX_PREPARE_MATERIALS",
    "PREPARE_TIMEOUT_SECONDS",
    "MAX_REPROCESS_PAGES",
    "cancel_page_event_for_tests",
    "create_page_reprocess_job",
    "needs_preparation",
    "prepare_materials",
    "retry_page_reprocess_job",
    "run_page_reprocess_job",
]


async def shutdown_page_workers() -> int:
    tasks = [task for task in _PAGE_TASKS if not task.done() and task is not asyncio.current_task()]
    for task in tasks:
        task.cancel()
    if tasks:
        await asyncio.gather(*tasks, return_exceptions=True)
    return len(tasks)
