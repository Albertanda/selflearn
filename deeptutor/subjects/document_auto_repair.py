"""Durable, single-round coordination after an authorized first recognition.

Plans are committed before child creation. Parent workers await children before
publishing indexes/completion; GETs never reconcile or dispatch work.
"""
from __future__ import annotations

import asyncio
from collections.abc import Mapping
import hashlib
from pathlib import Path
import uuid
import zipfile

from deeptutor.subjects import (
    document_state,
    document_visual,
    json_store,
    material_catalog,
    material_reader,
    page_reprocess_state,
    repair_plan,
    source_ocr,
    visual_regions,
    workbench_jobs,
)
from deeptutor.subjects.learning import study_batches
from deeptutor.subjects.workbench_errors import WorkbenchCode, WorkbenchError

AUTO_VERSION = 1
_RENDERABLE = {".pdf", ".png", ".jpg", ".jpeg", ".webp"}
_FAILURES = {"unreadable", "failed", "unprocessed", "missing", "page_render_failed", "no_text"}
_CODES = {"replacement_character", "replacement_characters", "isolated_surrogate", "control_character", "private_use_character", "private_use_characters", "symbol_font_suspected", "missing_page", "unprocessed_visual", "no_text", "empty_content", "unreadable"}


def _target_reason(row, document):
    status, reason = str(row.get("status") or ""), str(row.get("reason") or "")
    if reason in {"artifact_needs_review", "pdf_page_ocr_reprocessed", "legacy_coverage_unknown"}:
        return ""
    if status in _FAILURES:
        # Preserve the persisted F04 reason for a generic no-text failure.
        if reason == "no_text" and status in {"failed", "unreadable"}:
            return "unreadable"
        return reason or ("unreadable" if status in {"failed", "unreadable"} else status)
    if status not in {"needs_review", "warning", "empty", "partial"}:
        return ""
    if "\ufffd" in str(row.get("text") or "") or (row.get("replacement_count") or 0) > 0:
        return "replacement_character"
    for code in [reason, *(row.get("reasons") or [])]:
        if code in _CODES:
            return code
    return next((str(issue.get("code")) for issue in document.get("issues") or []
                 if isinstance(issue, Mapping) and issue.get("page") == row.get("page") and issue.get("slide") == row.get("slide") and issue.get("code") in _CODES), "")


def _call_auto_targets(document, *, source_suffix, quality_targets):
    import inspect
    function = automatic_repair_targets
    if "quality_targets" in inspect.signature(function).parameters:
        return function(document, source_suffix=source_suffix, quality_targets=quality_targets)
    return function(document, source_suffix=source_suffix)


def _quality_targets(subject_id, material_id, projection, record, source_suffix):
    try:
        from deeptutor.subjects import document_quality_routing
        targets, _unresolved = document_quality_routing.single_file_repair_targets(
            subject_id, material_id, projection, record, source_suffix=source_suffix,
        )
        if source_suffix.lower() == ".pdf":
            from deeptutor.subjects import material_pages
            covered = {b.get("page") or (b.get("locator") or {}).get("page")
                       for b in projection.get("blocks", []) if str(b.get("text") or "").strip()}
            found = {t["page"] for t in targets}
            for row in material_pages._source_facts(subject_id, record):
                page = row.get("page")
                if (page and page not in covered and page not in found and row.get("facts_known")
                    and row.get("has_visible_content") and not row.get("has_text")):
                    targets.append({"page":page,"asset_id":None,"bbox":None,"reason":"image_only"})
        return targets
    except (WorkbenchError, OSError, ValueError):
        return []


def automatic_repair_targets(document, *, source_suffix, quality_targets=None):
    if source_suffix.lower() not in _RENDERABLE:
        if source_suffix.lower() != ".pptx" or not quality_targets:
            return []
        return [dict(row) for row in quality_targets if isinstance(row, Mapping)
                and type(row.get("page")) is int and row["page"] >= 1]
    rows = document.get("quality_pages")
    if not isinstance(rows, list):
        rows = document_state.quality_pages(document)
    found = {}
    for row in rows:
        if not isinstance(row, Mapping) or type(row.get("page")) is not int or row["page"] < 1:
            continue
        reason = _target_reason(row, document)
        if reason:
            page = row["page"]
            found[page] = {"page": page, "asset_id": None, "bbox": None,
                           "target_id": repair_plan.target_id(page, None, None), "reason": reason}
    for row in quality_targets or []:
        if not isinstance(row, Mapping) or type(row.get("page")) is not int or row["page"] < 1:
            continue
        page = row["page"]
        if page not in found:
            found[page] = {"page": page, "asset_id": None, "bbox": None,
                           "target_id": repair_plan.target_id(page, None, None),
                           "reason": str(row.get("reason") or "quality_gap")}
    return [found[p] for p in sorted(found)]


def _dto(meta):
    if isinstance(meta.get("auto_repair"), Mapping):
        return dict(meta["auto_repair"])
    return {"version": 1, "enabled": False, "policy_revision": "", "status": "disabled", "reason": "legacy_task",
            "primary_parse_revision": None, "primary_artifact_sha256": None, "repair_job_id": None,
            "repaired_candidate_parse_revision": None, "target_count": 0, "succeeded": 0, "failed": 0,
            "unsupported": 0, "unprocessed": 0, "budget_ref": None}


def _write_parent(subject_id, job_id, dto):
    workbench_jobs.update_job(subject_id, job_id, mutate=lambda row: {
        **row, "metadata": {**row.get("metadata", {}), "auto_repair": dict(dto)}})


def _root(subject_id, parent_id):
    root = workbench_jobs.jobs_root(subject_id)
    return json_store.confined(root, root / parent_id / "auto-repair")


def _read_plan(subject_id, parent_id):
    path = _root(subject_id, parent_id) / "round.json"
    text = json_store._read_text(path)
    if text is None:
        return None
    value = json_store._strict_loads(text, source=path)
    if not isinstance(value, dict) or value.get("version") != 1 or not isinstance(value.get("entries"), list):
        raise WorkbenchError(WorkbenchCode.STORAGE_ERROR, detail="自动修复计划损坏")
    return value


def _save_plan(subject_id, parent_id, plan):
    root = _root(subject_id, parent_id)
    json_store.make_directory(root)
    json_store.atomic_write_object(root / "round.json", plan)


def _model_ref():
    try:
        service = document_visual._load_catalog().get("services", {}).get("vision", {})
        profile_id, model_id = service.get("active_profile_id"), service.get("active_model_id")
        rows = document_visual.visual_models().get("models") or []
        row = next((r for r in rows if r["profile_id"] == profile_id and r["model_id"] == model_id and r["availability"]["available"]), None)
        return {k: str(row[k]) for k in ("profile_id", "model_id", "fingerprint")} if row else None
    except Exception:
        return None


def _request_id(parent_id, parse_revision, policy_revision, targets):
    digest = repair_plan.target_signature(targets)
    raw = bytearray(hashlib.sha256(f"auto-repair-v2:{parent_id}:{parse_revision}:{policy_revision}:{digest}".encode()).digest()[:16])
    raw[6], raw[8] = (raw[6] & 15) | 64, (raw[8] & 63) | 128
    return str(uuid.UUID(bytes=bytes(raw)))


def _legacy_parent_dto(subject_id, parent_id):
    meta = workbench_jobs.read_job(subject_id, parent_id).get("metadata") or {}
    return _dto(meta), meta  # Never backfill a snapshot onto an existing task.


def _budget(meta, targets, output_limit):
    parent = meta.get("authorized_budget")
    if isinstance(parent, Mapping):
        return {**parent, "max_single_output": min(output_limit, parent["max_single_output"])}, True
    explicit = (meta.get("auto_repair") or {}).get("authorized_budget")
    budget = repair_plan.default_budget(len(targets), model_output_limit=output_limit, explicit=explicit)
    return {**budget, "max_single_output": min(output_limit, budget["max_single_output"])}, False


def _entry(subject_id, parent_id, meta, record, targets, *, kind, parse_revision=None, model_ref=None):
    target_rows = [{"page": t["page"], "asset_id": t.get("asset_id"),
                    "bbox": None if t.get("occurrence_id") else t.get("bbox"),
                    **({"occurrence_id": t["occurrence_id"]} if t.get("occurrence_id") else {}),
                    **({"reason": t["reason"]} if t.get("reason") else {})} for t in targets]
    limit = source_ocr.PDF_PAGE_MAX_TOKENS
    if model_ref:
        cap = document_visual.resolve_model_ref(model_ref).get("output_limit")
        if type(cap) is int and cap > 0:
            limit = min(limit, cap)
    budget, shared = _budget(meta, target_rows, limit)
    mid = record["material_id"]
    descriptor = study_batches.write_rows(_root(subject_id, parent_id) / mid, target_rows)
    request_id = _request_id(parent_id, f"{mid}:{parse_revision or record['sha256']}", str((meta.get("auto_repair") or {}).get("policy_revision") or ""), target_rows)
    return {"material_id": mid, "filename": record.get("filename"), "kind": kind, "parse_revision": parse_revision,
            "material_revision": record["revision"], "source_sha256": record["sha256"],
            "effective_text_signature": meta.get("expected_effective_text_signature") or (
                document_visual.document_recognition._current_identity(subject_id, mid, record)["effective_text_signature"]
                if kind == "document_visual" else None), "model_ref": model_ref,
            "targets": descriptor, "request_id": request_id, "budget": budget,
            "budget_ledger_id": parent_id if shared else None, "child_id": None,
            "ocr_identity": source_ocr.current_ocr_identity() if kind == "page_reprocess" else None}


class _Deferred:
    def add_task(self, *args, **kwargs):
        pass


def _parent_cancelled(subject_id, parent_id):
    p = workbench_jobs.read_job(subject_id, parent_id)
    return bool(p.get("cancel_requested")) or p.get("status") in {"cancelled", "interrupted", "failed"}


def _target_rows(subject_id, entry, targets):
    """Quarantine invalid physical targets without discarding their siblings."""
    from deeptutor.subjects import source_preparation
    record, _, _ = material_catalog.find_material(subject_id, entry["material_id"])
    source = document_visual.document_recognition._verify_source(
        subject_id, record, expected_revision=entry["material_revision"], expected_sha=entry["source_sha256"])
    valid, issues = [], []
    if source.suffix.lower() == ".pptx":
        projection = material_reader.source_blocks(subject_id, entry["material_id"])
        inventory = pptx_targets(subject_id, record, projection, entry.get("parse_revision"))
        visual_regions.add_requested_slides(inventory, source, record["sha256"], targets)
        pages = {t["page"] for t in inventory}
        objects = {(t["page"], t.get("occurrence_id")) for t in inventory}
    else:
        maximum = source_preparation._pdf_page_count(source) if source.suffix.lower() == ".pdf" else 1
    for raw in targets:
        page = raw.get("page")
        error = ""
        if type(page) is not int or page < 1:
            error = "invalid_page"
        elif source.suffix.lower() == ".pptx":
            if raw.get("bbox") or raw.get("asset_id") or page not in pages or (raw.get("occurrence_id") and (page, raw["occurrence_id"]) not in objects):
                error = "no_trusted_pixels"
        elif entry["kind"] == "page_reprocess" and (raw.get("bbox") or raw.get("asset_id") or raw.get("occurrence_id")):
            error = "invalid_region"
        elif page > maximum:
            error = "page_out_of_range"
        if error:
            issues.append({"page": page, "reason": error, "occurrence_id": raw.get("occurrence_id")})
        else:
            valid.append({k: v for k, v in raw.items() if k in ("page", "asset_id", "bbox", "occurrence_id")})
    return valid, issues


def _dispatch_child(subject_id, parent_id, entry, targets):
    from deeptutor.subjects import source_preparation
    common = dict(request_id=entry["request_id"], expected_material_revision=entry["material_revision"],
                  budget=entry["budget"], budget_ledger_id=entry["budget_ledger_id"],
                  auto_repair_parent_job_id=parent_id, background_tasks=_Deferred())
    if entry["kind"] == "document_visual":
        result = document_visual.create_visual_job(subject_id, entry["material_id"],
            expected_effective_text_signature=entry["effective_text_signature"], base_parse_revision=entry["parse_revision"],
            model_ref=entry["model_ref"], selection=({"mode": "failed", "prior_job_id": entry["previous_child"]}
                if entry.get("previous_child") else {"mode": "selected", "targets": targets}), force=False, **common)
    else:
        if source_ocr.current_ocr_identity() != entry["ocr_identity"]:
            raise WorkbenchError(WorkbenchCode.DOC_REVISION_CONFLICT, detail="OCR 配置已变化")
        selection = {"selection": {"mode": "failed", "prior_job_id": entry["previous_child"]}} if entry.get("previous_child") else {"selection": {"mode": "selected", "targets": [{"page": t["page"]} for t in targets]}}
        result = source_preparation.create_page_reprocess_job(subject_id, material_id=entry["material_id"], **selection, **common)
    return result["job"]["job_id"]


def _dispatch(subject_id, parent_id, plan):
    from deeptutor.subjects import source_preparation
    if _parent_cancelled(subject_id, parent_id):
        dto = _dto(workbench_jobs.read_job(subject_id, parent_id).get("metadata") or {})
        dto.update(status="cancelled", reason="parent_cancelled")
        _write_parent(subject_id, parent_id, dto)
        return dto
    if any(e["kind"] == "page_reprocess" for e in plan["entries"]):
        workbench_jobs.reserve_llm_for_job(subject_id, parent_id)
    for entry in plan["entries"]:
        if entry.get("child_id") or entry.get("dispatch_error"):
            continue
        targets = list(study_batches.read_rows(_root(subject_id, parent_id) / entry["material_id"], entry.get("recovery_rows") or entry["targets"]))
        try:
            targets, issues = _target_rows(subject_id, entry, targets)
        except (WorkbenchError, OSError, ValueError, RuntimeError, zipfile.BadZipFile) as exc:
            entry["dispatch_error"] = {"reason": "source_unavailable", "detail": "无法核实这份材料的原页，请检查文件后重试。"}
            _save_plan(subject_id, parent_id, plan)
            continue
        try:
            entry["target_issues"] = issues
            if targets:
                entry["child_id"] = _dispatch_child(subject_id, parent_id, entry, targets)
        except WorkbenchError as exc:
            if exc.code in {WorkbenchCode.STORAGE_ERROR, WorkbenchCode.JOB_BUSY, WorkbenchCode.DOC_BUSY}:
                raise
            entry["dispatch_error"] = {"reason": exc.code.value, "detail": str(exc.detail or exc)}
        except (OSError, ValueError, zipfile.BadZipFile) as exc:
            entry["dispatch_error"] = {"reason": "source_unavailable", "detail": type(exc).__name__}
        _save_plan(subject_id, parent_id, plan)
    return _aggregate(subject_id, parent_id, plan)


def _initialize(subject_id, parent_id, entries, *, primary=None, planning_errors=None):
    plan = {"version": 1, "entries": entries, "planning_errors": planning_errors or []}
    _save_plan(subject_id, parent_id, plan)  # Commit frozen identities/budgets before creating any child.
    dto = _dto(workbench_jobs.read_job(subject_id, parent_id).get("metadata") or {})
    dto.update(status="queued", reason="", target_count=sum(e["targets"]["count"] for e in entries),
               primary_parse_revision=primary or dto.get("primary_parse_revision"))
    shared = any(e.get("budget_ledger_id") for e in entries)
    dto["budget_ref"] = {"kind": "parent" if shared else "derived"}
    _write_parent(subject_id, parent_id, dto)
    return _dispatch(subject_id, parent_id, plan)


def after_primary_parse(subject_id, parent_job_id, material_id, parse_revision):
    parent = workbench_jobs.read_job(subject_id, parent_job_id)
    meta = parent.get("metadata") or {}
    dto = _dto(meta)
    if not dto.get("enabled"):
        return dto
    existing = _read_plan(subject_id, parent_job_id)
    if existing is not None:
        return _dispatch(subject_id, parent_job_id, existing)
    # Terminal decisions are part of the frozen round too, including a missing model.
    if dto.get("status") not in {"not_started", "queued", "running"}:
        return dto
    from deeptutor.subjects import document_recognition
    record = document_recognition._record(subject_id, material_id)
    document = document_state.read_parse_revision(subject_id, material_id, parse_revision)
    dto.update(primary_parse_revision=parse_revision, primary_artifact_sha256=document["artifact_sha256"])
    suffix = Path(record["filename"]).suffix.lower()
    if suffix not in _RENDERABLE and suffix != ".pptx":
        dto.update(status="skipped", reason="original_page_renderer_unavailable")
    else:
        targets = (pptx_targets(subject_id, record, document, parse_revision) if suffix == ".pptx"
                   else _call_auto_targets(
                       document, source_suffix=suffix,
                       quality_targets=_quality_targets(subject_id, material_id, document, record, suffix),
                   ))
        if suffix == ".pptx":
            existing_pages = {int(row["page"]) for row in targets if type(row.get("page")) is int}
            for row in _quality_targets(subject_id, material_id, document, record, suffix):
                if type(row.get("page")) is int and row["page"] not in existing_pages:
                    targets.append(row)
        model = (dto.get("model_ref") if "model_ref" in dto else _model_ref()) if targets else None
        if not targets and suffix == ".pptx" and any(_target_reason(u, document) for u in document_state.quality_pages(document)):
            dto.update(status="skipped", reason="original_page_renderer_unavailable")
        elif not targets:
            dto.update(status="not_needed", reason="no_repairable_problem_pages")
        elif not model:
            dto.update(status="skipped", reason="vision_model_unavailable")
        else:
            _write_parent(subject_id, parent_job_id, dto)
            entries = [_entry(subject_id, parent_job_id, meta, record, targets, kind="document_visual", parse_revision=parse_revision, model_ref=model)]
            return _initialize(subject_id, parent_job_id, entries, primary=parse_revision)
    _write_parent(subject_id, parent_job_id, dto)
    return dto


def pptx_targets(subject_id, record, projection, revision):
    return visual_regions.inventory(subject_id, record, projection,
        material_reader.resolve_material_file(subject_id, record), revision)


def after_legacy_preparation(subject_id, parent_job_id, rows):
    dto, meta = _legacy_parent_dto(subject_id, parent_job_id)
    if not dto.get("enabled"):
        return dto
    existing = _read_plan(subject_id, parent_job_id)
    if existing is not None:
        return _dispatch(subject_id, parent_job_id, existing)
    if dto.get("status") != "not_started":
        return dto
    permitted = {s["material_id"] for s in workbench_jobs.read_job(subject_id, parent_job_id).get("source_set") or []}
    entries, unsupported, missing_model = [], False, False
    planning_errors = []
    for row in rows:
        mid = str(row.get("material_id") or "")
        if mid not in permitted or row.get("state") not in {"ready", "partial"}:
            continue
        try:
            record, _, _ = material_catalog.find_material(subject_id, mid)
            suffix = Path(record["filename"]).suffix.lower()
            if suffix == ".pptx":
                projection = material_reader.source_blocks(subject_id, mid)
                targets = pptx_targets(subject_id, record, projection, projection.get("parse_revision"))
                existing_pages = {int(item["page"]) for item in targets if type(item.get("page")) is int}
                for quality_row in _quality_targets(subject_id, mid, projection, record, ".pptx"):
                    if type(quality_row.get("page")) is int and quality_row["page"] not in existing_pages:
                        targets.append(quality_row)
                if targets:
                    model = dto.get("model_ref") if "model_ref" in dto else _model_ref()
                    if not model:
                        missing_model = True
                        continue
                    entries.append(_entry(subject_id, parent_job_id, meta, record, targets, kind="document_visual",
                                          parse_revision=projection.get("parse_revision") or "material", model_ref=model))
                elif any(_target_reason(u, projection) for u in projection.get("quality_pages") or []):
                    unsupported = True
                continue
            if suffix != ".pdf":
                unsupported |= row.get("state") == "partial"
                continue
            projection = material_reader.source_blocks(subject_id, mid)
            targets = _call_auto_targets(
                projection, source_suffix=".pdf",
                quality_targets=_quality_targets(subject_id, mid, projection, record, ".pdf"),
            )
            if targets:
                current_identity = source_ocr.current_ocr_identity()
                frozen_identity = dto.get("ocr_identity", current_identity)
                if not frozen_identity:
                    dto.update(status="skipped", reason="vision_model_unavailable")
                    planning_errors.append({"material_id":mid,"reason":dto["reason"],"targets":[]})
                    continue
                if frozen_identity != current_identity:
                    dto.update(status="failed", reason="vision_configuration_changed")
                    planning_errors.append({"material_id":mid,"reason":dto["reason"],"targets":[]})
                    continue
                entries.append(_entry(subject_id, parent_job_id, meta, record, targets,
                                      kind="page_reprocess", model_ref=dto.get("model_ref")))
        except (WorkbenchError, OSError, ValueError, RuntimeError, zipfile.BadZipFile) as exc:
            planning_errors.append({"material_id":mid, "reason":"material_unavailable", "targets":[],
                                    "detail":str(getattr(exc, "detail", "") or "无法读取材料，请检查原件。")})
    if entries:
        parent = workbench_jobs.read_job(subject_id, parent_job_id)
        if parent.get('kind') == 'document_prepare' and not meta.get('authorized_budget'):
            from deeptutor.subjects.learning import budget_ledger
            total = sum(entry['targets']['count'] for entry in entries)
            limit = min(entry['budget']['max_single_output'] for entry in entries)
            derived = repair_plan.default_budget(total, model_output_limit=limit)
            ledger = budget_ledger.open_for_job(subject_id, parent_job_id, budget=derived)
            actual = ledger.summary()['budget']
            for entry in entries:
                entry['budget_ledger_id'] = parent_job_id
                entry['budget'] = {**actual, 'max_single_output': min(actual['max_single_output'], entry['budget']['max_single_output'])}
            workbench_jobs.update_job(subject_id, parent_job_id, mutate=lambda job: {
                **job, 'metadata': {**job['metadata'], 'authorized_budget': actual}})
        return _initialize(subject_id, parent_job_id, entries, planning_errors=planning_errors)
    if planning_errors:
        dto.update(status="failed", reason=planning_errors[0]["reason"], diagnostics=planning_errors)
        _write_parent(subject_id, parent_job_id, dto)
        return dto
    dto.update(status="skipped" if unsupported or missing_model else "not_needed", reason="vision_model_unavailable" if missing_model else "original_page_renderer_unavailable" if unsupported else "no_repairable_problem_pages")
    _write_parent(subject_id, parent_job_id, dto)
    return dto


def _legacy_summary(subject_id, child_id, meta):
    results = page_reprocess_state.results(subject_id, child_id, meta)
    total = int(meta.get("target_count") or len(page_reprocess_state.pages(subject_id, child_id, meta)))
    success = sum(r.get("status") == "success" for r in results)
    failed = sum(r.get("status") == "failed" for r in results)
    unsupported = sum(r.get("status") == "unsupported" for r in results)
    return {"total": total, "succeeded": success, "failed": failed, "unsupported": unsupported,
            "unprocessed": max(0, total - success - failed - unsupported)}


def _aggregate(subject_id, parent_id, plan):
    parent = workbench_jobs.read_job(subject_id, parent_id)
    dto = _dto(parent.get("metadata") or {})
    counts = {k: 0 for k in ("target_count", "succeeded", "failed", "unsupported", "unprocessed")}
    refs, statuses, candidate, reasons = [], [], None, []
    diagnostics = list(plan.get("planning_errors") or [])
    if diagnostics:
        statuses.append("failed")
    for entry in plan["entries"]:
        inherited = int(entry.get("inherited_succeeded") or 0)
        inherited_unsupported = int(entry.get("inherited_unsupported") or 0)
        held = entry.get("held_targets") or []
        total = (entry["recovery_rows"]["count"] + inherited + inherited_unsupported + len(held)
                 if entry.get("recovery_rows") else entry["targets"]["count"])
        rejected = len(entry.get("target_issues") or [])
        counts["failed"] += rejected
        failed_entry = entry.get("dispatch_error")
        if held:
            statuses.append("completed_partial")
            diagnostics.append({"material_id": entry["material_id"], "filename": entry.get("filename"), "targets": held})
        if rejected or failed_entry:
            diagnostics.append({"material_id": entry["material_id"], "filename": entry.get("filename"), "targets": entry.get("target_issues", []),
                                **(failed_entry or {})})
            statuses.append("failed")
        child_id = None if failed_entry else entry.get("child_id")
        held_count = len(held)
        if not child_id and (failed_entry or rejected + held_count + inherited + inherited_unsupported == total):
            counts["target_count"] += total
            counts["failed"] += total - rejected - inherited - inherited_unsupported - held_count
            counts["unprocessed"] += held_count
            counts["succeeded"] += inherited
            counts["unsupported"] += inherited_unsupported
            continue
        if not child_id:
            counts["target_count"] += total
            counts["unprocessed"] += total - rejected - inherited - inherited_unsupported
            counts["succeeded"] += inherited
            counts["unsupported"] += inherited_unsupported
            statuses.append("queued")
            continue
        child = workbench_jobs.read_job(subject_id, child_id)
        meta = child.get("metadata") or {}
        summary = meta.get("target_summary") if entry["kind"] == "document_visual" else _legacy_summary(subject_id, child_id, meta)
        summary = summary or {}
        if int(summary.get("failed") or 0) or int(summary.get("unsupported") or 0) or child.get("phase") == "completed_partial":
            outputs = (document_visual._read_visual_results(subject_id, child_id, meta)
                       if entry["kind"] == "document_visual" else page_reprocess_state.results(subject_id, child_id, meta))
            issues = [{"page": r.get("page"), "occurrence_id": r.get("occurrence_id"),
                       "reason": r.get("reason") or r.get("diagnostic_code") or r.get("status")}
                      for r in outputs if r.get("status") in {"failed", "unprocessed", "unsupported", "unknown"}]
            if issues:
                diagnostics.append({"material_id": entry["material_id"], "filename": entry.get("filename"), "targets": issues})
        counts["target_count"] += total
        inherited = int(entry.get("inherited_succeeded") or 0)
        counts["succeeded"] += inherited
        counts["unsupported"] += inherited_unsupported
        for k in ("succeeded", "failed", "unsupported"):
            counts[k] += int(summary.get(k) or 0)
        counts["unprocessed"] += max(0, total - rejected - inherited - inherited_unsupported - sum(int(summary.get(k) or 0) for k in ("succeeded", "failed", "unsupported")))
        status = str(child["status"])
        if status == "completed" and child.get("phase") == "completed_partial":
            status = "completed_partial"
        statuses.append(status)
        refs.append({"material_id": entry["material_id"], "job_id": child_id, "status": status})
        candidate = meta.get("candidate_parse_revision") or candidate
        reasons.append(str((meta.get("stop_reason") or {}).get("code") or (child.get("error") or {}).get("code") or ""))
    if parent.get("cancel_requested") or parent.get("status") == "cancelled":
        status = "cancelled"
    elif any(s in {"queued", "running"} for s in statuses):
        status = "running"
    elif any(s == "interrupted" for s in statuses):
        status = "interrupted"
    elif any(s == "cancelled" for s in statuses):
        status = "cancelled"
    elif any(s in {"failed", "completed_partial"} for s in statuses):
        status = "completed_partial" if counts["succeeded"] else "failed"
    else:
        status = "completed"
    dto.pop("recovery_reason", None)
    dto.update(**counts, status=status, reason=next((r for r in reasons if r), ""),
               repair_job_id=refs[0]["job_id"] if refs else None, child_jobs=refs,
               repaired_candidate_parse_revision=candidate, diagnostics=diagnostics)
    _write_parent(subject_id, parent_id, dto)
    return dto


def on_child_finished(subject_id, child_job_id):
    child = workbench_jobs.read_job(subject_id, child_job_id)
    parent_id = (child.get("metadata") or {}).get("auto_repair_parent_job_id")
    if parent_id:
        plan = _read_plan(subject_id, parent_id)
        if plan is not None:
            _aggregate(subject_id, parent_id, plan)
    elif child.get("status") == "completed" and child["metadata"].get("material_id"):
        from deeptutor.subjects import document_fusion_readings
        document_fusion_readings.refresh_materials(subject_id, {child["metadata"]["material_id"]})


async def _run_round(subject_id, parent_id):
    from deeptutor.services.embedding.metering import request_meter_scope
    from deeptutor.subjects import source_preparation
    plan = _read_plan(subject_id, parent_id)
    if plan is None:
        return _dto(workbench_jobs.read_job(subject_id, parent_id).get("metadata") or {})
    for entry in plan["entries"]:
        child_id = entry.get("child_id")
        if not child_id or entry.get("dispatch_error"):
            continue
        child = workbench_jobs.read_job(subject_id, child_id)
        while child["status"] == "running":
            if _parent_cancelled(subject_id, parent_id) and not child.get("cancel_requested"):
                workbench_jobs.request_cancel(subject_id, child_id, expected_revision=child["revision"])
            if not workbench_jobs.owner_is_alive(child):
                workbench_jobs.recover_interrupted_jobs(subject_id)
                break
            await asyncio.sleep(0.1)
            child = workbench_jobs.read_job(subject_id, child_id)
        if child["status"] != "queued":
            continue
        with request_meter_scope(None):
            if entry["kind"] == "document_visual":
                await document_visual.run_document_visual_job(subject_id, child_id)
            else:
                await source_preparation.run_page_reprocess_job(subject_id, child_id)
    state = _aggregate(subject_id, parent_id, plan)
    if state.get("succeeded"):
        from deeptutor.subjects import document_fusion_readings
        await asyncio.to_thread(document_fusion_readings.refresh_materials, subject_id,
                                {entry["material_id"] for entry in plan["entries"]})
    return state


async def run_primary_round(subject_id, parent_id, material_id, parse_revision):
    try:
        after_primary_parse(subject_id, parent_id, material_id, parse_revision)
        return await _run_round(subject_id, parent_id)
    except (WorkbenchError, OSError) as exc:
        return _failed_round(subject_id, parent_id, exc)


async def run_legacy_round(subject_id, parent_id, rows):
    try:
        after_legacy_preparation(subject_id, parent_id, rows)
        return await _run_round(subject_id, parent_id)
    except (WorkbenchError, OSError) as exc:
        return _failed_round(subject_id, parent_id, exc)


def _failed_round(subject_id, parent_id, error):
    dto = _dto(workbench_jobs.read_job(subject_id, parent_id).get("metadata") or {})
    dto["unprocessed"] = max(0, dto["target_count"] - sum(dto.get(k, 0) for k in ("succeeded", "failed", "unsupported")))
    dto.update(status="failed", reason=error.code.value if isinstance(error, WorkbenchError) else "repair_storage_error")
    _write_parent(subject_id, parent_id, dto)
    return dto


def adopt_retry_plan(subject_id, parent_id, previous_id):
    """An explicit retry inherits the frozen round, including successful work."""
    import copy

    old = _read_plan(subject_id, previous_id)
    if old is None:
        previous = workbench_jobs.read_job(subject_id, previous_id).get("metadata") or {}
        _write_parent(subject_id, parent_id, _dto(previous))
        return
    plan = copy.deepcopy(old)
    parent_meta = workbench_jobs.read_job(subject_id, parent_id).get("metadata") or {}
    previous_meta = workbench_jobs.read_job(subject_id, previous_id).get("metadata") or {}
    dto = _dto(parent_meta)
    old_dto = _dto(previous_meta)
    dto.update(status="queued", reason="", primary_parse_revision=old_dto.get("primary_parse_revision") or previous_meta.get("candidate_parse_revision"),
               primary_artifact_sha256=old_dto.get("primary_artifact_sha256") or previous_meta.get("candidate_artifact_sha256"),
               budget_ref={"kind": "parent" if any(e.get("budget_ledger_id") for e in plan["entries"]) else "derived"})
    _write_parent(subject_id, parent_id, dto)
    for entry in plan["entries"]:
        rows = list(study_batches.read_rows(_root(subject_id, previous_id) / entry["material_id"], entry["targets"]))
        entry["targets"] = study_batches.write_rows(_root(subject_id, parent_id) / entry["material_id"], rows)
        child_id = entry.get("child_id")
        if not child_id:
            prior = workbench_jobs._read_request_log(subject_id)["requests"].get(entry["request_id"])
            child_id = ((prior or {}).get("result") or {}).get("job_id")
            if child_id:
                linked = workbench_jobs.read_job(subject_id, child_id)
                linked_meta = linked.get("metadata") or {}
                if linked_meta.get("auto_repair_parent_job_id") != previous_id or linked_meta.get("material_id") != entry["material_id"]:
                    raise WorkbenchError(WorkbenchCode.STORAGE_ERROR, detail="自动修复派发记录不一致")
                entry["child_id"] = child_id
        if child_id:
            child = workbench_jobs.read_job(subject_id, child_id)
            meta = child.get("metadata") or {}
            if child["status"] in {"failed", "interrupted", "cancelled"} or child.get("phase") == "completed_partial":
                if meta.get("regional_review"):
                    outputs = document_visual._read_visual_results(subject_id, child_id, meta)
                    successful = {r["target_id"]: r for r in outputs if r.get("status") == "success"}
                    can_retry = any(r.get("status") in {"unprocessed", "failed"} for r in outputs) or len(outputs) < meta["target_count"]
                elif entry["kind"] == "document_visual":
                    _, successful, _ = document_visual._visual_history(subject_id, meta)
                    successful.update({int(r["page"]): r for r in document_visual._read_visual_results(subject_id, child_id, meta) if r.get("status") == "success"})
                else:
                    successful = {r["page"]: r for r in page_reprocess_state.results(subject_id, child_id, meta) if r.get("status") == "success"}
                inherited = int(entry.get("inherited_succeeded") or 0) if meta.get("regional_review") else 0
                if len(successful) + inherited < entry["targets"]["count"] and (not meta.get("regional_review") or can_retry):
                    entry.update(previous_child=child_id, child_id=None, inherited_succeeded=inherited + len(successful))
            else:
                # An unsent child created before the parent-link crash remains
                # the same job. Reparent it to the explicitly resumed task.
                if child["status"] == "queued":
                    workbench_jobs.update_job(subject_id, child_id, mutate=lambda row: {
                        **row, "metadata": {**row.get("metadata", {}), "auto_repair_parent_job_id": parent_id,
                            **({"budget_ledger_id": parent_id, "transferred_from_parent_job_id": previous_id} if entry.get("budget_ledger_id") else {})}})
        entry["request_id"] = _request_id(parent_id, f"{entry['material_id']}:{entry.get('parse_revision') or entry['source_sha256']}", "retry", rows)
        explicit = (parent_meta.get("auto_repair") or {}).get("authorized_budget")
        if explicit and entry.get("child_id") is None:
            entry["budget"] = dict(explicit)
        if entry.get("budget_ledger_id"):
            entry["budget_ledger_id"] = parent_id
    _save_plan(subject_id, parent_id, plan)


def public_state(value):
    if not isinstance(value, Mapping):
        return None
    keys = ("version", "enabled", "policy_revision", "status", "reason", "primary_parse_revision", "primary_artifact_sha256",
            "repair_job_id", "repaired_candidate_parse_revision", "target_count", "succeeded", "failed", "unsupported", "unprocessed", "budget_ref", "child_jobs", "diagnostics", "recovery_reason")
    return {key: value[key] for key in keys if key in value}


def resumed_primary(subject_id, metadata):
    previous = workbench_jobs.read_job(subject_id, metadata["auto_repair_resume_of"])
    old = previous.get("metadata") or {}
    revision = old.get("candidate_parse_revision")
    if not revision:
        return None
    document = document_state.read_parse_revision(subject_id, metadata["material_id"], revision)
    if document["source_sha256"] != metadata["expected_source_sha256"] or document["material_revision"] != metadata["expected_material_revision"]:
        raise WorkbenchError(WorkbenchCode.DOC_SOURCE_CHANGED)
    coverage = document["coverage"]
    recognized = sum(r["state"] in {"recognized", "needs_review", "empty_confirmed"} for r in coverage["units"])
    failed = sum(r["state"] == "failed" for r in coverage["units"])
    unsupported = sum(r["state"] == "unsupported" for r in coverage["units"])
    return {"metadata": {**{k: old.get(k) for k in ("candidate_parse_revision", "candidate_artifact_sha256", "candidate_quality", "candidate_coverage", "renderer", "page_count")},
                         "cache_hit": True, "fallback_used": False, "usage": {"parse_calls": 0, "cache_hits": 1, "fallback_calls": 0}},
            "coverage_state": "complete" if coverage["complete"] else "partial", "total_units": coverage["total"] or len(coverage["units"]),
            "recognized_units": recognized, "failed_units": failed, "unsupported_units": unsupported}
