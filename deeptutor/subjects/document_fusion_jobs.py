"""Bounded, explicitly started visual re-reading for fusion segments.

The job is a small durable queue rather than a second budget system.  One
parent ledger covers every target from both formats; PDF targets use the
existing original-page renderer, PPTX targets require a trusted production
preview and are otherwise reported as unsupported without a model request.
"""

from __future__ import annotations

import asyncio
import copy
import hashlib
import io
import json
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Awaitable, Callable, Mapping, Sequence
import uuid

from deeptutor.subjects import (
    document_fusion,
    document_fusion_contracts as contracts,
    document_pairs,
    document_visual,
    json_store,
    material_reader,
    store,
    subject_operations,
)
from deeptutor.subjects.learning import budget_ledger
from deeptutor.subjects.workbench_contracts import new_revision, require_uuid4, utc_now
from deeptutor.services.parsing import pptx_page_preview
from deeptutor.subjects.workbench_errors import WorkbenchCode, WorkbenchError

JOBS_NAME = "document_fusion_jobs.json"
VISION_PROMPT_VERSION = "fusion-visual-v1"
MAX_TARGETS = 64
DEFAULT_SINGLE_OUTPUT = 4096


def _error(code: WorkbenchCode, detail: str = "") -> WorkbenchError:
    return WorkbenchError(code, detail=detail)


def jobs_path(subject_id: str):
    return store.subject_data_path(subject_id, JOBS_NAME)


def _empty() -> dict:
    return {"schema_version": 1, "revision": "dfjobs_empty", "jobs": {}}


def read_state(subject_id: str) -> dict:
    path = jobs_path(subject_id)
    text = json_store._read_text(path)
    if text is None:
        return _empty()
    payload = json_store._strict_loads(text, source=path)
    if not isinstance(payload, Mapping) or payload.get("schema_version") != 1 or not isinstance(payload.get("jobs"), Mapping):
        raise _error(WorkbenchCode.STORAGE_ERROR, detail="fusion jobs state is invalid")
    return {"schema_version": 1, "revision": str(payload.get("revision") or "dfjobs_empty"),
            "jobs": {str(k): dict(v) for k, v in payload["jobs"].items() if isinstance(v, Mapping)}}


@contextmanager
def _transaction(subject_id: str):
    with subject_operations.acquire_activity(subject_id, kind="document-fusion-jobs"):
        if store.get_subject(subject_id) is None:
            raise store.SubjectNotFoundError(subject_id)
        with json_store.json_transaction(store.subject_dir(subject_id)):
            yield


def _job_view(job: Mapping[str, Any]) -> dict:
    out = copy.deepcopy(dict(job))
    for target in out.get("targets") or []:
        target.pop("image_bytes", None)
        target["has_image"] = bool(target.get("input_sha256"))
    return out


def _write(state: dict, subject_id: str) -> None:
    state["revision"] = new_revision("dfjobs_", state.get("jobs"))
    json_store.atomic_write_object(jobs_path(subject_id), state)


def _source_targets(subject_id: str, document: Mapping[str, Any], doc: Mapping[str, Any], segment_ids: Sequence[str]) -> list[dict]:
    wanted = set(segment_ids)
    out: list[dict] = []
    for unit in doc.get("units") or []:
        for segment in unit.get("segments") or []:
            if segment.get("segment_id") not in wanted:
                continue
            for source in segment.get("sources") or []:
                variant = next((row for row in document.get("variants") or []
                                if row.get("variant_id") == source.get("variant_id")), None)
                if variant is None:
                    continue
                fmt = str(variant.get("format") or "")
                out.append({
                    "target_id": "ft_" + hashlib.sha256(
                        f"{segment['segment_id']}\0{source['unit_id']}\0{source.get('bbox')}".encode()
                    ).hexdigest()[:24],
                    "segment_id": segment["segment_id"],
                    "logical_unit_id": unit["logical_unit_id"],
                    "variant_id": source["variant_id"],
                    "material_id": source["material_id"],
                    "unit_id": source["unit_id"],
                    "unit_kind": source["unit_kind"],
                    "physical_number": source["physical_number"],
                    "bbox": list(source["bbox"]) if source.get("bbox") else None,
                    "format": fmt,
                    "source_ref": contracts.source_ref(source),
                    "status": "pending",
                    "text": None,
                    "cache_hit": False,
                    "diagnostic_code": None,
                })
    if len(out) > MAX_TARGETS:
        raise _error(WorkbenchCode.DOCUMENT_FUSION_INVALID, detail="本次选择的补读区域过多，请分批选择；没有截断任务。")
    if wanted != {row["segment_id"] for row in out}:
        raise _error(WorkbenchCode.DOCUMENT_FUSION_INVALID, detail="所选片段已变化，请刷新后重选。")
    return out


def create_job(
    subject_id: str,
    document_id: str,
    *,
    request_id: str,
    expected_fusion_revision: str,
    expected_document_revision: str,
    segment_ids: Sequence[str],
    budget: Mapping[str, Any] | None = None,
    model_ref: Mapping[str, Any] | None = None,
) -> dict:
    request_id = require_uuid4(request_id)
    if not isinstance(segment_ids, Sequence) or isinstance(segment_ids, (str, bytes)) or not segment_ids:
        raise _error(WorkbenchCode.DOCUMENT_FUSION_INVALID, detail="请选择至少一个待补读片段。")
    command_digest = contracts.digest("fusion-visual-command", {
        "document": document_id, "fusion_revision": expected_fusion_revision,
        "document_revision": expected_document_revision, "segment_ids": list(segment_ids),
        "budget": budget, "model_ref": model_ref})
    for prior in read_state(subject_id)["jobs"].values():
        if prior.get("request_id") == request_id:
            if prior.get("command_digest") != command_digest:
                raise _error(WorkbenchCode.IDEMPOTENCY_CONFLICT)
            return _job_view(prior)
    pair_state = document_pairs.read_state(subject_id)
    document = document_pairs._find_any(pair_state, document_id)
    if document is None or document.get("dissolved_at"):
        raise _error(WorkbenchCode.DOCUMENT_PAIR_NOT_FOUND)
    if str(document.get("revision") or "") != str(expected_document_revision):
        raise _error(WorkbenchCode.REVISION_CONFLICT)
    fusion_state = document_fusion.read_state(subject_id)
    doc = fusion_state.get("documents", {}).get(document_id)
    if not isinstance(doc, Mapping):
        raise _error(WorkbenchCode.DOCUMENT_FUSION_NOT_READY)
    if str(doc.get("revision") or "") != str(expected_fusion_revision):
        raise _error(WorkbenchCode.REVISION_CONFLICT)
    view = document_pairs.document_view(subject_id, document, state=pair_state, include_alignment=False)
    if document_fusion._stale(doc, document, view):
        raise _error(WorkbenchCode.DOCUMENT_FUSION_STALE)
    targets = _source_targets(subject_id, document, doc, [str(value) for value in segment_ids])
    if not targets:
        raise _error(WorkbenchCode.DOCUMENT_FUSION_INVALID, detail="所选片段没有可补读的物理来源。")
    with _transaction(subject_id):
        current_pair = document_pairs.read_state(subject_id)
        current_document = document_pairs._find_any(current_pair, document_id)
        current_doc = document_fusion.read_state(subject_id).get("documents", {}).get(document_id) or {}
        if (not current_document or current_document.get("revision") != expected_document_revision
                or current_doc.get("revision") != expected_fusion_revision
                or document_pairs._stored_source_digest(subject_id, current_document) != doc.get("source_set_digest")):
            raise _error(WorkbenchCode.DOCUMENT_FUSION_STALE)
        state = read_state(subject_id)
        for prior in state["jobs"].values():
            if prior.get("request_id") == request_id:
                if prior.get("command_digest") != command_digest:
                    raise _error(WorkbenchCode.IDEMPOTENCY_CONFLICT)
                return _job_view(prior)
        for existing in state["jobs"].values():
            if existing.get("document_id") == document_id and existing.get("status") in {"queued", "running"}:
                raise _error(WorkbenchCode.DOCUMENT_FUSION_JOB_BUSY)
        if not model_ref:
            try:
                from deeptutor.subjects import document_auto_repair

                model_ref = document_auto_repair._model_ref()
            except Exception:
                model_ref = None
        job_id = "dfj_" + uuid.uuid4().hex[:24]
        normalized_budget = budget_ledger.normalize_budget(
            budget,
            default_calls=len(targets),
            default_input_tokens=4096 * len(targets),
            default_output_tokens=DEFAULT_SINGLE_OUTPUT * len(targets),
            default_single_output=DEFAULT_SINGLE_OUTPUT,
        )
        job = {
            "job_id": job_id,
            "document_id": document_id,
            "revision": new_revision("dfjrev_", [job_id, request_id]),
            "status": "queued",
            "phase": "queued",
            "created_at": utc_now(),
            "updated_at": utc_now(),
            "document_revision": document.get("revision"),
            "fusion_revision": doc.get("revision"),
            "alignment_revision": doc.get("alignment_revision"),
            "candidate_digest": doc.get("candidate_digest"),
            "segment_ids": [str(value) for value in segment_ids],
            "targets": targets,
            "budget": normalized_budget,
            "ledger_id": job_id,
            "model_ref": dict(model_ref or {}),
            "model_public": dict(model_ref or {}),
            "coverage": {"total": len(targets), "succeeded": 0, "failed": 0, "unsupported": 0,
                         "cached": 0, "pending": len(targets), "state": "not_started"},
            "error": None,
            "result": None,
            "request_id": request_id,
            "command_digest": command_digest,
            "source_set_digest": doc.get("source_set_digest"),
            "content_digest": doc.get("content_digest"),
        }
        state["jobs"][job_id] = job
        _write(state, subject_id)
        return _job_view(job)


def _get(subject_id: str, job_id: str) -> tuple[dict, dict]:
    state = read_state(subject_id)
    job = state["jobs"].get(job_id)
    if not isinstance(job, dict):
        raise _error(WorkbenchCode.DOCUMENT_FUSION_JOB_NOT_FOUND)
    return state, job


def get_job(subject_id: str, job_id: str) -> dict:
    _state, job = _get(subject_id, job_id)
    return _job_view(job)


def cancel_job(subject_id: str, job_id: str) -> dict:
    with _transaction(subject_id):
        state, job = _get(subject_id, job_id)
        if job.get("status") in {"completed", "failed", "cancelled"}:
            return _job_view(job)
        job["cancel_requested"] = True
        job["status"] = "cancelled"
        job["phase"] = "cancelled"
        job["updated_at"] = utc_now()
        state["jobs"][job_id] = job
        _write(state, subject_id)
        return _job_view(job)


def _cache_path(subject_id: str, identity: str) -> Path:
    root = store.subject_dir(subject_id) / "learning_work" / "fusion_visual_cache"
    return json_store.confined(root, root / f"{identity}.json")


def _cache_identity(subject_id: str, job: Mapping[str, Any], target: Mapping[str, Any], input_sha: str) -> str:
    payload = {
        "version": "fusion-visual-cache-v1",
        "prompt": VISION_PROMPT_VERSION,
        "document_id": job.get("document_id"),
        "alignment_revision": job.get("alignment_revision"),
        "segment_id": target.get("segment_id"),
        "variant_id": target.get("variant_id"),
        "unit_id": target.get("unit_id"),
        "bbox": target.get("bbox"),
        "source_sha256": (target.get("source_ref") or {}).get("source_sha256"),
        "input_sha256": input_sha,
        "model": job.get("model_ref"),
        "sources": job.get("source_set_digest"),
        "content": job.get("content_digest"),
        "single_output": (job.get("budget") or {}).get("max_single_output"),
    }
    return contracts.digest("fusion-visual-cache", payload)


def _cache_get(subject_id: str, identity: str) -> dict | None:
    path = _cache_path(subject_id, identity)
    text = json_store._read_text(path)
    if text is None:
        return None
    try:
        row = json_store._strict_loads(text, source=path)
    except Exception:
        return None
    return row if (isinstance(row, dict) and row.get("complete") is True
                   and isinstance(row.get("text"), str) and row["text"].strip()) else None


def _cache_put(subject_id: str, identity: str, target: Mapping[str, Any], text: str, input_sha: str) -> None:
    path = _cache_path(subject_id, identity)
    json_store.make_directory(path.parent)
    json_store.atomic_write_object(path, {
        "schema_version": 1,
        "complete": True,
        "text": text,
        "input_sha256": input_sha,
        "target_id": target.get("target_id"),
        "segment_id": target.get("segment_id"),
        "unit_id": target.get("unit_id"),
        "created_at": utc_now(),
    })


def _render_pdf(subject_id: str, document: Mapping[str, Any], target: Mapping[str, Any]) -> tuple[bytes, str, dict] | None:
    if target.get("format") != "pdf":
        return None
    variant = next((row for row in document.get("variants") or [] if row.get("variant_id") == target.get("variant_id")), None)
    if variant is None:
        return None
    try:
        record = material_reader.get_material(subject_id, str(variant["material_id"]))[1]
        path = material_reader.resolve_material_file(subject_id, record)
        evidence = document_visual.render_region_evidence(
            path, source_ref=target.get("source_ref"), page=int(target["physical_number"]),
            bbox=target.get("bbox"), role="region",
        )
    except Exception:
        return None
    if not evidence.get("image_bytes"):
        return None
    return evidence["image_bytes"], str(document_visual._sha_bytes(evidence["image_bytes"])), document_visual.public_region_evidence(evidence)


def _render_pptx(
    subject_id: str,
    document: Mapping[str, Any],
    target: Mapping[str, Any],
    cache: dict[str, dict],
) -> tuple[bytes, str, dict] | None:
    source_ref = target.get("source_ref") or {}
    source_sha = str(source_ref.get("source_sha256") or "")
    cached = cache.get(source_sha)
    if cached is None:
        variant = next((row for row in document.get("variants") or [] if row.get("variant_id") == target.get("variant_id")), None)
        if variant is None:
            return None
        try:
            record = material_reader.get_material(subject_id, str(variant["material_id"]))[1]
            path = material_reader.resolve_material_file(subject_id, record)
            root = store.subject_dir(subject_id) / "learning_work" / "fusion_visual_render"
            cached = pptx_page_preview.render_slides(
                path, expected_sha256=source_sha, output_root=root,
            )
        except Exception:
            return None
        cache[source_sha] = cached
    slides = cached.get("slides") or []
    slide_ids = cached.get("slide_ids") or []
    index = int(target.get("physical_number") or 0) - 1
    if index < 0 or index >= len(slides) or not slides[index]:
        return None
    full_image = slides[index]
    bbox = target.get("bbox")
    if bbox:
        try:
            image, pixels = document_visual._crop_image(full_image, bbox)
        except Exception:
            return None
    else:
        image, pixels = full_image, None
    from PIL import Image
    from io import BytesIO
    with Image.open(BytesIO(full_image)) as full:
        full_width, full_height = full.size
    if pixels:
        actual = [pixels[0] / full_width, pixels[1] / full_height, pixels[2] / full_width, pixels[3] / full_height]
    else:
        actual = [0.0, 0.0, 1.0, 1.0]
    requested = list(bbox or [0.0, 0.0, 1.0, 1.0])
    evidence = {
        "schema_version": 1,
        "image_id": "img_" + contracts.digest("pptx-job-crop", {
            "source": target.get("source_ref"), "page": index + 1,
            "requested": requested, "actual": actual,
            "full": hashlib.sha256(full_image).hexdigest(),
        })[:24],
        "role": "full_page" if not bbox else "region",
        "source_ref": dict(target.get("source_ref") or {}),
        "source_sha256": str((target.get("source_ref") or {}).get("source_sha256") or ""),
        "render_tool_version": str(cached.get("renderer") or "libreoffice-sandboxed-v2"),
        "original_page": index + 1,
        "slide_id": slide_ids[index] if index < len(slide_ids) else None,
        "full_image_hash": hashlib.sha256(full_image).hexdigest(),
        "requested_bbox": requested,
        "actual_bbox": actual,
        "padding": 0.0,
        "pixel_dimensions": {"width": Image.open(BytesIO(image)).width, "height": Image.open(BytesIO(image)).height},
        "transform": {"kind": "pptx_full_slide_crop", "slide_order": index + 1,
                      "crop_pixels": list(pixels or [0, 0, full_width, full_height]),
                      "full_pixels": [full_width, full_height], "scale": 1.0,
                      "order_verified": bool(cached.get("order_verified"))},
        "crop_hash": hashlib.sha256(image).hexdigest(),
    }
    return image, hashlib.sha256(image).hexdigest(), evidence


def _default_vision(runtime: Mapping[str, Any], image_bytes: bytes, page: int, bbox, max_tokens: int) -> Awaitable[dict]:
    return document_visual._call_vision(runtime=runtime, image_bytes=image_bytes, page=page, bbox=bbox, max_tokens=max_tokens)


def _model_runtime(model_ref: Mapping[str, Any]) -> dict:
    if not model_ref:
        raise WorkbenchError(WorkbenchCode.DOC_PARSER_UNAVAILABLE, detail="没有配置可用的视觉模型。")
    try:
        resolved = document_visual.resolve_model_ref(model_ref)
    except WorkbenchError:
        raise
    return resolved["runtime"]


def _current_job_source(subject_id: str, job: Mapping[str, Any]) -> dict:
    pair_state = document_pairs.read_state(subject_id)
    document = document_pairs._find_any(pair_state, str(job["document_id"]))
    doc = document_fusion.read_state(subject_id).get("documents", {}).get(job["document_id"]) or {}
    if (not document or document.get("dissolved_at") or document.get("revision") != job.get("document_revision")
            or doc.get("revision") != job.get("fusion_revision")
            or (document.get("alignment") or {}).get("revision") != job.get("alignment_revision")
            or document_pairs._stored_source_digest(subject_id, document) != job.get("source_set_digest")):
        raise _error(WorkbenchCode.DOCUMENT_FUSION_STALE, detail="来源、对应关系或核对草稿已变化，请重新发起补读。")
    return document


def _persist_target(subject_id: str, job_id: str, target: Mapping[str, Any]) -> None:
    with _transaction(subject_id):
        state, latest = _get(subject_id, job_id)
        for row in latest.get("targets") or []:
            if row.get("target_id") == target.get("target_id"):
                row.update({key: value for key, value in target.items() if key != "image_bytes"})
        latest["updated_at"] = utc_now()
        _write(state, subject_id)


def _append_current(subject_id: str, job_id: str, target: dict) -> bool:
    with _transaction(subject_id):
        state, job = _get(subject_id, job_id)
        if job.get("cancel_requested"):
            return False
        try:
            _current_job_source(subject_id, job)
        except WorkbenchError:
            return False
        result = document_fusion.add_visual_candidate(
            subject_id, str(job["document_id"]), segment_id=target["segment_id"],
            logical_unit_id=target["logical_unit_id"], source_ref=target["source_ref"],
            text=target["text"], job_id=job_id, input_sha=target["input_sha256"])
        job["fusion_revision"] = result["fusion_revision"]
        _write(state, subject_id)
        return True


def _image_path(subject_id: str, job_id: str, target_id: str) -> Path:
    root = store.subject_dir(subject_id) / "learning_work" / "fusion_images"
    return json_store.confined(root, root / job_id / (target_id + ".png"))


def target_image(subject_id: str, job_id: str, target_id: str) -> bytes:
    _state, job = _get(subject_id, job_id)
    target = next((row for row in job.get("targets") or [] if row.get("target_id") == target_id), None)
    if not target or not target.get("input_sha256"):
        raise _error(WorkbenchCode.DOCUMENT_FUSION_NOT_READY, detail="该区域还没有可核对的原图。")
    path = _image_path(subject_id, job_id, target_id)
    if path.is_symlink() or not path.is_file():
        raise _error(WorkbenchCode.DOCUMENT_FUSION_NOT_READY)
    pixels = path.read_bytes()
    if hashlib.sha256(pixels).hexdigest() != target["input_sha256"]:
        raise _error(WorkbenchCode.DOCUMENT_FUSION_STALE)
    return pixels


# In-process ownership distinguishes a live worker from a persisted interrupted
# job. Sent targets are durably marked before dispatch and never sent again.
_RUNNING: set[tuple[str, str]] = set()


async def run_job(subject_id: str, job_id: str, *, vision: Callable[..., Awaitable[dict]] | None = None) -> dict:
    key = (subject_id, job_id)
    with _transaction(subject_id):
        state, job = _get(subject_id, job_id)
        if key in _RUNNING or job.get("status") in {"completed", "failed", "cancelled"}:
            return _job_view(job)
        if job.get("status") == "running":
            budget_ledger.reconcile_job(subject_id, job_id)
            for target in job.get("targets") or []:
                if target.get("status") == "sending":
                    target.update(status="failed", diagnostic_code="delivery_unknown_after_restart")
        _RUNNING.add(key)
        job.update(status="running", phase="rendering", updated_at=utc_now())
        _write(state, subject_id)
    try:
        return await _run_targets(subject_id, job_id, vision=vision)
    finally:
        _RUNNING.discard(key)


async def _run_targets(subject_id: str, job_id: str, *, vision=None) -> dict:
    _state, job = _get(subject_id, job_id)
    ledger = budget_ledger.open_for_job(subject_id, job_id, budget=job["budget"],
        metadata={"kind": "document_fusion_visual", "document_id": job["document_id"]})
    call = vision or _default_vision
    try:
        runtime = _model_runtime(job.get("model_ref") or {})
    except WorkbenchError:
        runtime = None
    pptx_cache = {}
    stop_reason = None
    for original_target in job.get("targets") or []:
        _state, current = _get(subject_id, job_id)
        if current.get("cancel_requested"):
            break
        target = next(row for row in current["targets"] if row["target_id"] == original_target["target_id"])
        if target.get("status") != "pending":
            continue
        attempt_id = None
        try:
            document = _current_job_source(subject_id, current)
            if runtime is None:
                target.update(status="unsupported", diagnostic_code="no_visual_model")
                continue
            # Run bounded CPU/subprocess work off the event loop, so cancellation
            # and normal API requests can be processed while rendering.
            rendered = await asyncio.to_thread(_render_pdf, subject_id, document, target) if target["format"] == "pdf" else await asyncio.to_thread(_render_pptx, subject_id, document, target, pptx_cache)
            with _transaction(subject_id):
                _state, current = _get(subject_id, job_id)
                if current.get("cancel_requested"):
                    target.update(status="cancelled", diagnostic_code="cancelled_before_send")
                    break
                _current_job_source(subject_id, current)
            if rendered is None:
                target.update(status="unsupported", diagnostic_code="no_trusted_original_pixels")
                continue
            if len(rendered) == 3:
                image_bytes, input_sha, image_evidence = rendered
                target["image_evidence"] = image_evidence
            else:
                image_bytes, input_sha = rendered
            target["input_sha256"] = input_sha
            image_path = _image_path(subject_id, job_id, target["target_id"])
            json_store.make_directory(image_path.parent)
            image_path.write_bytes(image_bytes)
            cache_identity = _cache_identity(subject_id, current, target, input_sha)
            cached = _cache_get(subject_id, cache_identity)
            if cached:
                target.update(status="succeeded", text=cached["text"], cache_hit=True)
                target["candidate_added"] = _append_current(subject_id, job_id, target)
                continue
            with _transaction(subject_id):
                _state, current = _get(subject_id, job_id)
                if current.get("cancel_requested"):
                    target.update(status="cancelled", diagnostic_code="cancelled_before_send")
                    break
                _current_job_source(subject_id, current)
                cap = min(int(current["budget"]["max_single_output"]), 4096)
                attempt = ledger.reserve(input_tokens=4096, output_tokens=cap,
                    model_id=str(current["model_ref"].get("model_id") or "visual"),
                    provider_profile_id=str(current["model_ref"].get("profile_id") or ""), units=1)
                attempt_id = attempt["attempt_id"]
                target.update(status="sending", attempt_id=attempt_id)
                _persist_target(subject_id, job_id, target)
                ledger.mark_sent(attempt_id)
            try:
                result = await asyncio.wait_for(call(runtime, image_bytes, int(target["physical_number"]), target.get("bbox"), cap), timeout=document_visual.VISUAL_TIMEOUT_SECONDS)
                text = contracts.clean_text(str(result.get("text") or ""), "视觉补读结果")
                ledger.settle(attempt_id, usage=result, status="succeeded")
                if result.get("truncated") or result.get("finish_reason") in {"length", "max_tokens"}:
                    target.update(status="failed", text=text, diagnostic_code="output_truncated")
                    continue
                _cache_put(subject_id, cache_identity, target, text, input_sha)
                target.update(status="succeeded", text=text, cache_hit=False)
                target["candidate_added"] = _append_current(subject_id, job_id, target)
                if not target["candidate_added"]:
                    target.update(status="failed", diagnostic_code="source_or_draft_changed")
            except asyncio.CancelledError:
                ledger.mark_unknown(attempt_id, reason="worker_interrupted")
                target.update(status="failed", diagnostic_code="delivery_unknown_after_restart")
                raise
            except Exception:
                ledger.mark_unknown(attempt_id, reason="visual_unknown")
                target.update(status="failed", diagnostic_code="visual_unknown")
        except budget_ledger.BudgetError as exc:
            target.update(status="failed", diagnostic_code=str(exc.code))
            stop_reason = "budget_exhausted"
            break
        except WorkbenchError:
            target.update(status="failed", diagnostic_code="source_or_draft_changed")
            break
        finally:
            _persist_target(subject_id, job_id, target)
    with _transaction(subject_id):
        state, job = _get(subject_id, job_id)
        targets = job["targets"]
        coverage = {"total": len(targets), **{name: sum(row.get("status") == name for row in targets)
                    for name in ("succeeded", "failed", "unsupported", "pending")},
                    "cached": sum(bool(row.get("cache_hit")) for row in targets)}
        coverage["state"] = "complete" if coverage["succeeded"] == coverage["total"] else ("partial" if coverage["succeeded"] else "failed")
        job.update(coverage=coverage, status="cancelled" if job.get("cancel_requested") else ("completed" if coverage["state"] in {"complete", "partial"} else "failed"), updated_at=utc_now())
        job["phase"] = stop_reason or job["status"]
        if stop_reason == "budget_exhausted":
            job["error"] = "本次补读预算已用尽，剩余来源未处理。请调整文档识别预算，再补读未完成的片段；已生成的候选仍然保留。"
        elif coverage["state"] != "complete" and not job.get("cancel_requested"):
            job["error"] = "部分来源补读未完成，请展开原图与处理详情查看原因；成功结果已保留为候选。"
        if coverage["state"] == "complete":
            ledger.complete()
        else:
            ledger.close(code=stop_reason or "fusion_visual_incomplete", message=job.get("error") or "补读已取消", action="inspect")
        job["budget_summary"] = ledger.summary()
        job["result"] = {"candidates_added": sum(bool(row.get("candidate_added")) for row in targets), "coverage": coverage}
        _write(state, subject_id)
        return _job_view(job)
