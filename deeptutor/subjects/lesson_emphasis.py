"""DL-02 bounded multi-recording extraction; reads never dispatch work.

Each recording keeps an independent source namespace. One lesson task owns one
cumulative ledger, including successful empty windows and uncertain sends.
"""
from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import re

from deeptutor.subjects import (
    exam_detection, json_store, lecture_cleaning, lecture_emphasis,
    lectures, lessons, store, workbench_jobs, subject_operations,
)
from deeptutor.subjects.learning import budget_ledger
from deeptutor.subjects.workbench_contracts import coverage_view, require_revision, require_uuid4
from deeptutor.subjects.workbench_errors import WorkbenchCode, WorkbenchError

KIND = "lesson_emphasis"
VERSION = "lesson-emphasis-v1-block-v6"
_hash = lecture_emphasis._hash
_authorize = lecture_emphasis._authorize
_output_failure = lecture_emphasis._output_failure


def _invalid(message):
    return WorkbenchError(WorkbenchCode.INVALID_INPUT, detail=message)


def scoped_block_id(lecture_id, raw_revision, clean_revision, block_id):
    key = json.dumps([lecture_id, raw_revision, clean_revision or None, block_id], separators=(",", ":"))
    return "lb_" + base64.urlsafe_b64encode(key.encode()).decode().rstrip("=")


def unscoped_block_id(value):
    try:
        if not isinstance(value, str) or not value.startswith("lb_"):
            raise ValueError()
        body = value[3:]
        result = json.loads(base64.urlsafe_b64decode(body + "=" * (-len(body) % 4)))
        if not isinstance(result, list) or len(result) != 4 or any(not isinstance(result[i], str) for i in (0, 1, 3)):
            raise ValueError()
        if result[2] is not None and not isinstance(result[2], str):
            raise ValueError()
        return tuple(result)
    except (ValueError, TypeError, UnicodeError):
        raise _invalid("录音证据编号无效，请重新提取。") from None


def _selection_map(members, selections):
    if selections is None:
        return {}
    allowed = {m["lecture_id"] for m in members}
    if not isinstance(selections, list):
        raise _invalid("请选择各段录音使用原文或整理稿。")
    result = {}
    for value in selections:
        if not isinstance(value, dict) or set(value) - {"lecture_id", "source_kind", "selected_block_ids"}:
            raise _invalid("录音来源选项无效，请刷新后重试。")
        lid = value.get("lecture_id")
        if lid not in allowed or lid in result or value.get("source_kind") not in ("raw", "clean"):
            raise _invalid("录音不属于当前课时、重复选择或来源类型无效，请刷新后重试。")
        selected = value.get("selected_block_ids")
        if selected is not None and (
            not isinstance(selected, list) or not selected
            or any(not isinstance(v, str) for v in selected) or len(set(selected)) != len(selected)
        ):
            raise _invalid("请选择有效且不重复的录音文本块。")
        result[lid] = dict(value)
    return result


def snapshot(sid, lesson_id, *, default_source_kind="raw", selections=None):
    """Freeze the chosen text; labels/notes are display-only, never teacher evidence."""
    if default_source_kind not in ("raw", "clean"):
        raise _invalid("请选择原始转写或已保存整理稿。")
    detail = lessons.get_lesson_detail(sid, lesson_id)
    lesson = detail["lesson"]
    if lesson.get("dissolved_at") or not lesson["members"]:
        raise _invalid("请先向有效课时加入录音，再提取课堂重点。")
    selected = _selection_map(lesson["members"], selections)
    rows = {r["lecture_id"]: r for r in (lectures._read_state(sid) or {}).get("lectures", [])}
    result = []
    for member in lesson["members"]:
        lid = member["lecture_id"]
        choice = selected.get(lid, {"source_kind": default_source_kind})
        kind = choice["source_kind"]
        row = rows.get(lid) or {}
        raw_revision = row.get("raw_revision")
        clean_revision = row.get("clean_revision") if kind == "clean" else None
        requested = choice.get("selected_block_ids")
        if kind == "clean" and row and not clean_revision:
            raise _invalid("所选录音还没有有效整理稿，请选择原始转写或先整理该录音。")
        text, blocks, available = "", [], bool(row)
        try:
            if not row:
                raise WorkbenchError(WorkbenchCode.SOURCE_UNAVAILABLE)
            if kind == "raw":
                text = lectures.read_raw(sid, row)
                blocks = [{"id": b["id"], "text": b["text"],
                           "char_range": {"start": b["char_start"], "end": b["char_end"], "unit": "codepoint", "scope": "source_text"},
                           "time_range": lectures.block_time_range(row, b["char_start"], b["char_end"])}
                          for b in lecture_cleaning.build_blocks(text, raw_revision)]
            else:
                clean = lectures.get_clean_record(sid, lid, clean_revision)
                if clean.get("raw_revision") != raw_revision:
                    raise WorkbenchError(WorkbenchCode.SOURCE_CHANGED)
                text = clean["text"]
                # display_blocks describe the actual saved clean body, including
                # its own coordinate space; old raw offsets must never be used.
                raw_blocks = {}
                if not clean.get("user_edited"):
                    try:
                        raw_blocks = {b["id"]: b for b in lecture_cleaning.build_blocks(lectures.read_raw(sid, row), raw_revision)}
                    except WorkbenchError:
                        pass  # A saved clean body survives missing raw bytes; timing does not.
                for block in clean.get("display_blocks") or []:
                    time_range = None
                    raw_block = raw_blocks.get(block["id"])
                    if raw_block:
                        time_range = lectures.block_time_range(row, raw_block["char_start"], raw_block["char_end"])
                    char_range = dict(block["char_range"]) if block.get("char_range") else None
                    if char_range:
                        char_range.update(unit="codepoint", scope="source_text")
                    blocks.append({"id": block["id"], "text": block["text"], "char_range": char_range, "time_range": time_range})
        except WorkbenchError:
            available = False
            text, blocks = "", []
        if requested is not None and available:
            known = {b["id"] for b in blocks}
            if any(v not in known for v in requested):
                raise _invalid("所选文本块已变化，请刷新后重新选择。")
            blocks = [b for b in blocks if b["id"] in set(requested)]
        if available and text.strip() and not blocks:
            # A nonempty body with no usable block map is unavailable. A saved
            # empty clean body, however, is genuinely empty and needs no call.
            available = False
        scoped = [{**b, "id": scoped_block_id(lid, raw_revision, clean_revision, b["id"])} for b in blocks]
        result.append({
            "lecture_id": lid, "order": member["order"], "source_kind": kind,
            "raw_revision": raw_revision, "clean_revision": clean_revision,
            "source_revision": clean_revision if kind == "clean" else raw_revision,
            "source_hash": hashlib.sha256(text.encode()).hexdigest() if available else None,
            "selected_block_ids": [b["id"] for b in blocks], "requested_block_ids": requested,
            "source_available": available, "source_error": None if available else "source_unavailable",
            "display_context": {"lesson_title": lesson["title"],
                "recording_label": member.get("label") or row.get("title") or lid,
                "recording_name": row.get("source_file_name") or row.get("title") or lid},
            "blocks": scoped,
        })
    semantic = [{k: m[k] for k in ("lecture_id", "order", "source_kind", "raw_revision", "clean_revision", "source_revision", "source_hash", "selected_block_ids", "source_available")} for m in result]
    digest = _hash(semantic)
    return {"schema_version": 1, "lesson_id": lesson_id, "lesson_revision": lesson["revision"],
            "default_source_kind": default_source_kind, "members": result,
            "selection_digest": digest, "prompt_version": "block-v6", "model_fingerprint": None,
            "extraction_version": VERSION, "snapshot_hash": _hash([VERSION, lesson_id, digest]),
            "signature": _hash([VERSION, lesson_id, digest])}


def _frozen_choices(frozen):
    return [{"lecture_id": m["lecture_id"], "source_kind": m["source_kind"],
             **({"selected_block_ids": m["requested_block_ids"]} if m.get("requested_block_ids") is not None else {})}
            for m in frozen["members"]]


def current(sid, frozen):
    try:
        now = snapshot(sid, frozen["lesson_id"], default_source_kind=frozen["default_source_kind"], selections=_frozen_choices(frozen))
        return now["selection_digest"] == frozen["selection_digest"]
    except (WorkbenchError, KeyError, TypeError):
        return False


def _plan(frozen, model, budget):
    windows, caps = [], []
    for member in frozen["members"]:
        if not member["blocks"]:
            continue
        member_windows, cap = lecture_emphasis._plan(member["blocks"], model, budget)
        caps.append(cap)
        for window in member_windows:
            windows.append({**window, "window_id": f"w{len(windows):05d}", "lecture_id": member["lecture_id"]})
    return windows, min(caps) if caps else min(4096, int(budget["max_single_output"]))


async def _request(window, *, max_tokens, on_send):
    return await lecture_emphasis._request(window, max_tokens=max_tokens, on_send=on_send)


def _schedule(sid, jid, tasks):
    if tasks is not None:
        tasks.add_task(run_job, sid, jid)
    else:
        try:
            asyncio.get_running_loop().create_task(run_job(sid, jid))
        except RuntimeError:
            pass


def create_job(sid, lesson_id, *, request_id, expected_revision, expected_collection_revision=None,
               default_source_kind="raw", selections=None, budget=None, background_tasks=None, _request_digest=None):
    request_id = require_uuid4(request_id)
    require_revision(expected_revision)
    digest = _request_digest or _hash([KIND, lesson_id, expected_revision, expected_collection_revision, default_source_kind, selections, budget])
    with subject_operations.acquire_activity(sid, kind=KIND), json_store.json_transaction(store.subject_dir(sid)):
        prior = workbench_jobs.lookup_result(sid, request_id, digest)
        if prior:
            return {**get_job(sid, prior["job_id"]), "duplicate": True}
        detail = lessons.get_lesson_detail(sid, lesson_id)
        if detail["lesson"]["revision"] != expected_revision or (
            expected_collection_revision is not None and detail["collection_revision"] != expected_collection_revision
        ):
            raise WorkbenchError(WorkbenchCode.REVISION_CONFLICT)
        frozen = snapshot(sid, lesson_id, default_source_kind=default_source_kind, selections=selections)
        model = lecture_cleaning.model_identity()
        if not model.get("model") or not model.get("fingerprint"):
            raise WorkbenchError(WorkbenchCode.DEPENDENCY_UNAVAILABLE, detail="请先配置默认大语言模型。")
        frozen["model_fingerprint"] = model["fingerprint"]
        frozen["snapshot_hash"] = _hash([VERSION, lesson_id, frozen["selection_digest"], model["fingerprint"]])
        frozen["signature"] = frozen["snapshot_hash"]
        authorized = _authorize(sid, budget)
        windows, cap = _plan(frozen, model, authorized)
        signature = _hash([VERSION, lesson_id, frozen["selection_digest"], model["fingerprint"], windows, cap])
        old = next((j for j in workbench_jobs.list_job_records(sid, kind=KIND)
                    if j["metadata"].get("lesson_id") == lesson_id and j["metadata"].get("signature") == signature), None)
        meta = {"intent_version": 1, "lesson_id": lesson_id, "snapshot": frozen, "model": model,
                "signature": signature, "windows": windows, "extraction_version": VERSION,
                "max_output": cap, "authorized_budget": authorized,
                "ledger_id": old["metadata"]["ledger_id"] if old else None,
                "reused_windows": 0, "stop_reason": None, "window_errors": {},
                "generation_id": None, "publication_error": None}
        made = workbench_jobs.create_job(sid, kind=KIND, kb_name="", source_revision=frozen["snapshot_hash"],
            source_set=[], task_id="", materials_dir="", expected_source_fingerprint=frozen["selection_digest"],
            request_id=request_id, request_digest=digest, phase="queued", progress_total=len(windows),
            progress_unit="windows", exclusive_key=f"{KIND}:{lesson_id}", metadata=meta)
        jid = made["job"]["job_id"]
        root = meta["ledger_id"] or jid
        workbench_jobs.update_job(sid, jid, mutate=lambda j: {**j, "metadata": {**j["metadata"], "ledger_id": root}})
        try:
            ledger = budget_ledger.open_for_job(sid, root, budget=authorized)
            if old:
                ledger.reconcile()
                ledger.reauthorize(authorized, request_id=jid)
        except Exception:
            # Acceptance may have persisted before its ledger disk write fails.
            # Expose a recoverable terminal job, never an unscheduled live lock.
            error = {"code": "ledger_initialization_failed", "message": "预算记录未能准备好，未调用模型；请检查存储后继续。"}
            workbench_jobs.update_job(sid, jid, mutate=lambda j: {**j, "metadata": {**j["metadata"], "stop_reason": error}})
            workbench_jobs.complete_job(sid, jid, status="failed", phase="budget_setup_failed",
                error_code="workbench_storage_error", error_message=error["message"])
            return {**get_job(sid, jid), "duplicate": False}
    _schedule(sid, jid, background_tasks)
    return {**get_job(sid, jid), "duplicate": False}


def _cache_path(sid, root, index):
    base = workbench_jobs.jobs_root(sid)
    return json_store.confined(base, base / root / "lesson_emphasis" / f"w{index:05d}.json")


def _checkpoint(sid, meta, index):
    path = _cache_path(sid, meta["ledger_id"], index)
    text = json_store._read_text(path)
    if text is None:
        return None
    value = json_store._strict_loads(text, source=path)
    if value.get("signature") != meta["signature"]:
        raise WorkbenchError(WorkbenchCode.SOURCE_CHANGED)
    return value["signals"]


def _attempt_bindings(sid, meta, *, index=None, attempt_id=None):
    path = _cache_path(sid, meta["ledger_id"], 0).parent / "attempts.json"
    with json_store.json_transaction(workbench_jobs.jobs_root(sid)):
        text = json_store._read_text(path)
        value = json_store._strict_loads(text, source=path) if text else {"signature": meta["signature"], "windows": {}}
        if value.get("signature") != meta["signature"]:
            raise WorkbenchError(WorkbenchCode.SOURCE_CHANGED)
        if attempt_id is not None:
            value["windows"].setdefault(str(index), []).append(attempt_id)
            json_store.make_directory(path.parent)
            json_store.atomic_write_object(path, value)
        return value["windows"]


def _signals(raw, window, frozen):
    """Validate each candidate separately so the legacy topic merger cannot erase years."""
    from deeptutor.subjects.model_output import parse_model_object, ModelOutputError
    data = parse_model_object(raw)
    if not isinstance(data, dict) or set(data) != {"points"} or not isinstance(data["points"], list) or len(data["points"]) > 100:
        raise ModelOutputError(exam_detection.REASON_POINTS_NOT_A_LIST)
    members = {m["lecture_id"]: m for m in frozen["members"]}
    result = []
    for candidate in data["points"]:
        validated = exam_detection.parse_block_points_v6(json.dumps({"points": [candidate]}, ensure_ascii=False), window["blocks"])
        for point in validated:
            evidence = []
            for ref in point["evidence"]:
                lid, raw_rev, clean_rev, block_id = unscoped_block_id(ref["block_id"])
                member = members[lid]
                evidence.append({"lesson_id": frozen["lesson_id"], "lecture_id": lid,
                    "source_kind": member["source_kind"], "raw_revision": raw_rev, "clean_revision": clean_rev,
                    "source_revision": member["source_revision"], "block_id": block_id,
                    "quote": ref["quote"], "char_range": ({**ref["char_range"], "scope": "source_text"} if ref.get("char_range") else None),
                    "time_range": ref.get("time_range"),
                    "recording_name_at_extraction": member["display_context"]["recording_name"],
                    "speaker_verified": False})
            years = set(re.findall(r"(?<!\d)(?:19|20|21)\d{2}(?!\d)", point.get("year_basis") or ""))
            result.append({"topic": point["topic"], "description": point["content"],
                "signal_kind": point["signal_kind"], "term": None,
                "exam_year": int(next(iter(years))) if len(years) == 1 else None,
                "year_basis": point.get("year_basis"), "evidence": evidence, "speaker_verified": False})
    return result


def _read_results(sid, meta):
    signals, completed = [], {}
    for index in range(len(meta["windows"])):
        saved = _checkpoint(sid, meta, index)
        if saved is not None:
            completed[index] = saved
            signals.extend(saved)
    return signals, completed


def _coverage(sid, meta, completed, *, source_current=None):
    frozen = meta["snapshot"]
    is_current = current(sid, frozen) if source_current is None else source_current
    rows = []
    # Currentness is per source as well as aggregate: editing one recording must
    # not falsely mark the other recordings' text unavailable.
    current_members = {m["lecture_id"]: m for m in frozen["members"]} if is_current else {}
    if not is_current:
        try:
            detail = lessons.get_lesson_detail(sid, frozen["lesson_id"])
            if not detail["lesson"].get("dissolved_at") and detail["lesson"]["members"]:
                ids = {m["lecture_id"] for m in detail["lesson"]["members"]}
                now = snapshot(sid, frozen["lesson_id"], default_source_kind=frozen["default_source_kind"],
                    selections=[s for s in _frozen_choices(frozen) if s["lecture_id"] in ids])
                current_members = {m["lecture_id"]: m for m in now["members"]}
        except (WorkbenchError, KeyError, TypeError):
            pass
    errors = meta.get("window_errors") or {}
    for member in frozen["members"]:
        now = current_members.get(member["lecture_id"], {})
        source_current = bool(now.get("source_available") and all(now.get(k) == member.get(k) for k in
            ("order", "source_kind", "raw_revision", "clean_revision", "source_hash", "selected_block_ids")))
        indices = [i for i,w in enumerate(meta["windows"]) if w["lecture_id"] == member["lecture_id"]]
        success = sum(i in completed for i in indices)
        failed = sum(str(i) in errors and i not in completed for i in indices)
        rows.append({"lecture_id": member["lecture_id"], "recording_name": member["display_context"]["recording_label"],
                     "total_windows": len(indices), "successful": success,
                     "empty_success": sum(i in completed and not completed[i] for i in indices),
                     "failed": failed, "unprocessed": len(indices)-success-failed,
                     "current": source_current, "source_available": bool(now.get("source_available"))})
    aggregate = {key: sum(r[key] for r in rows) for key in ("total_windows", "successful", "empty_success", "failed", "unprocessed")}
    aggregate["unavailable_members"] = sum(not r["source_available"] for r in rows)
    complete = not aggregate["unavailable_members"] and aggregate["successful"] == aggregate["total_windows"]
    state = "stale" if not is_current else ("empty" if complete and all(not v for v in completed.values()) else "complete" if complete else "partial" if aggregate["successful"] else "failed")
    return {"members": rows, "aggregate": aggregate, "state": state}


def _cancelled(sid, jid):
    job = workbench_jobs.read_job(sid, jid)
    return job.get("cancel_requested") or job["status"] == "cancelled"


async def run_job(sid, jid):
    # The shared lease survives cancellation until the shielded wire call has
    # settled and the final job/generation writes are complete.
    with subject_operations.acquire_activity(sid, kind=KIND):
        await _run_job(sid, jid)


async def _run_job(sid, jid):
    try:
        job = workbench_jobs.claim_job(sid, jid)
    except WorkbenchError:
        return
    meta = job["metadata"]
    ledger = budget_ledger.BudgetLedger(sid, meta["ledger_id"])
    reused, stop, interrupted = 0, None, False
    errors = {}
    try:
        ledger.reconcile()
        for index, window in enumerate(meta["windows"]):
            if _cancelled(sid, jid):
                break
            if not current(sid, meta["snapshot"]) or lecture_cleaning.model_identity().get("fingerprint") != meta["model"]["fingerprint"]:
                raise WorkbenchError(WorkbenchCode.SOURCE_CHANGED)
            if _checkpoint(sid, meta, index) is not None:
                reused += 1
                continue
            bound = set(_attempt_bindings(sid, meta).get(str(index), []))
            previous = [a for a in ledger.read()["attempts"] if a["attempt_id"] in bound]
            if any(a["status"] in ("unknown", "sent", "succeeded") for a in previous):
                stop = {"code": "sent_result_unknown", "message": "有已发送片段缺少可靠结果；已保留用量，未自动重发。"}
                errors[str(index)] = stop
                break
            reservation = ledger.reserve(input_tokens=len((exam_detection.DETECT_PROMPT_V6 + lecture_emphasis._prompt(window)).encode())+256,
                output_tokens=meta["max_output"], model_id=meta["model"]["model"], provider_profile_id=str(meta["model"].get("provider") or ""))
            aid = reservation["attempt_id"]
            _attempt_bindings(sid, meta, index=index, attempt_id=aid)
            sent, response = False, None

            def on_send():
                nonlocal sent
                if sent:
                    raise budget_ledger.BudgetError("duplicate_wire_send", "未授权重复发送同一片段。")
                if _cancelled(sid, jid):
                    raise asyncio.CancelledError()
                if not current(sid, meta["snapshot"]) or lecture_cleaning.model_identity().get("fingerprint") != meta["model"]["fingerprint"]:
                    raise WorkbenchError(WorkbenchCode.SOURCE_CHANGED)
                ledger.mark_sent(aid)
                sent = True

            task = asyncio.create_task(_request(window, max_tokens=meta["max_output"], on_send=on_send))
            failure = None
            try:
                response = await asyncio.shield(task)
            except asyncio.CancelledError:
                # The child can stop at on_send after a user cancel. That is
                # different from cancellation of the background worker itself.
                interrupted = not _cancelled(sid, jid)
                while not task.done():
                    try:
                        await asyncio.shield(task)
                    except asyncio.CancelledError:
                        continue
                    except Exception:
                        break
                if not task.cancelled():
                    failure = task.exception()
                    if failure is None:
                        response = task.result()
            except Exception as exc:
                failure = exc
            if failure is not None:
                from deeptutor.services.llm.exceptions import LLMAuthenticationError, LLMModelNotFoundError, LLMRateLimitError
                known = isinstance(failure, (LLMAuthenticationError, LLMModelNotFoundError, LLMRateLimitError))
                code = ("provider_auth" if isinstance(failure, LLMAuthenticationError) else "provider_rate_limit" if isinstance(failure, LLMRateLimitError) else "model_not_found") if known else "sent_result_unknown" if sent else "provider_error"
                if sent:
                    ledger.fail(aid, diagnostic_code=code) if known else ledger.mark_unknown(aid)
                else:
                    ledger.release(aid, reason="not_sent")
                stop = {"code": code, "message": {"provider_auth": "模型认证失败，请检查密钥和地域。", "provider_rate_limit": "模型服务限流，请稍后继续。", "model_not_found": "模型不存在，请检查模型配置。", "sent_result_unknown": "已发送片段未取得可靠结果，保留用量且不自动重发。"}.get(code, "模型调用失败，请检查模型配置后继续。")}
                errors[str(index)] = stop
                break
            if response is None:
                if sent:
                    ledger.mark_unknown(aid)
                else:
                    ledger.release(aid, reason="not_sent")
                stop = {"code": "sent_result_unknown" if sent else "cancelled_before_send", "message": "调用未取得可靠结果，已保存进度。"}
                break
            if not sent:
                ledger.release(aid, reason="not_sent")
                raise WorkbenchError(WorkbenchCode.DEPENDENCY_UNAVAILABLE, detail="调用未提供发送凭证。")
            try:
                from deeptutor.subjects.generation import validate_subject_response
                raw = validate_subject_response(response, max_tokens=meta["max_output"])
                signals = _signals(raw, window, meta["snapshot"])
            except Exception as exc:
                code, message = _output_failure(exc)
                ledger.settle(aid, usage=budget_ledger.usage_from_response(response), status="failed", diagnostic_code=code)
                stop = {"code": code, "message": f"第 {index+1} 个片段：{message}"}
                errors[str(index)] = stop
                # A known output failure is local to this recording/window.
                # Keep processing other sources within the same total budget.
                if interrupted:
                    break
                continue
            ledger.settle(aid, usage=budget_ledger.usage_from_response(response), status="succeeded")
            path = _cache_path(sid, meta["ledger_id"], index)
            json_store.make_directory(path.parent)
            json_store.atomic_write_object(path, {"signature": meta["signature"], "signals": signals})
            _, done = _read_results(sid, meta)
            workbench_jobs.update_job(sid, jid, mutate=lambda j: {**j, "phase": "detecting", "progress": {"processed": len(done), "total": len(meta["windows"]), "unit": "windows"}})
            if interrupted:
                break
    except budget_ledger.BudgetError as exc:
        stop = {"code": exc.code, "message": exc.message}
    except WorkbenchError as exc:
        stop = {"code": exc.code.value, "message": "课时来源或模型配置已变化，请刷新后重新提取。"}
    except Exception:
        stop = {"code": "storage_error", "message": "提取记录未能保存；已完成片段保留，请检查后继续。"}
    meta["window_errors"] = errors
    checkpoints_readable = True
    try:
        signals, completed = _read_results(sid, meta)
        coverage = _coverage(sid, meta, completed)
    except Exception:
        # A corrupt/unreadable checkpoint must not strand a live job, nor be
        # mistaken for a successful empty extraction. Keep the bytes intact;
        # the ledger still prevents resending an already delivered window.
        checkpoints_readable = False
        signals, completed = [], {}
        coverage = _coverage(sid, meta, completed, source_current=True)
        coverage["state"] = "failed"
        stop = {"code": "checkpoint_read_failed", "message": "已保存的提取结果暂不可读；用量已保留，请检查存储后继续恢复。"}
    cancelled = _cancelled(sid, jid)
    if not stop and coverage["aggregate"]["unavailable_members"]:
        stop = {"code": "source_unavailable", "message": "部分录音的所选文字不可用；已保留其余结果，请恢复来源后重新提取。"}
    complete = checkpoints_readable and coverage["state"] in ("complete", "empty") and not stop and not interrupted and not cancelled
    state = coverage["state"]
    if not complete and state in ("complete", "empty"):
        state = "partial" if completed else "failed"
        coverage["state"] = state
    generation_id, publication_error = None, None
    # Frozen checkpoints are still retained if membership changes or cancellation
    # arrives in flight; only a current, terminal complete generation may publish.
    if checkpoints_readable:
        try:
            from deeptutor.subjects import lesson_signals, lesson_signal_publication
            generation = lesson_signals.record_generation(sid, meta["lesson_id"], snapshot=meta["snapshot"],
                job_id=jid, signals=signals, coverage=coverage, state=state)
            generation_id = generation["generation_id"]
            if complete:
                try:
                    published = lesson_signal_publication.publish_generation(sid, meta["lesson_id"], generation_id)
                    publication_error = published.get("publication_error")
                except Exception:
                    publication_error = {"code": "publication_failed", "message": "重点已提取，但资料保存失败；请重试保存，无需重新提取。"}
        except Exception:
            stop = {"code": "generation_save_failed", "message": "提取结果未能保存；窗口缓存保留，请继续恢复。"}
            complete = False
    # Finish all writes to the shared ledger before exposing a terminal job.
    # A resume is admissible immediately afterwards and may reopen that ledger.
    try:
        if complete:
            ledger.complete()
        else:
            reason = stop or {"code": "cancelled" if cancelled else "interrupted" if interrupted else "partial", "message": "任务已停止，在途调用已结算；可继续未完成片段。"}
            ledger.close(code=reason["code"], message=reason["message"])
    except Exception:
        stop = {"code": "ledger_finalization_failed", "message": "预算记录暂未完成结算；调用记录已保留，请检查存储后继续恢复。"}
        complete = False
    status = "cancelled" if cancelled else "interrupted" if interrupted else "completed" if complete or completed else "failed"
    phase = status if complete or cancelled or interrupted else "completed_partial" if completed else "detection_failed"
    workbench_jobs.update_job(sid, jid, mutate=lambda j: {**j, "metadata": {**j["metadata"],
        "stop_reason": stop, "reused_windows": reused, "window_errors": errors, "generation_id": generation_id,
        "publication_error": publication_error, "lesson_coverage": coverage}})
    workbench_jobs.complete_job(sid, jid, status=status, phase=phase, processed=len(completed),
        coverage=coverage_view(total=len(meta["windows"]), successful=len(completed),
            failed=len([i for i in errors if int(i) not in completed]),
            state="complete" if complete else "partial" if completed else "failed"),
        error_code="workbench_dependency_unavailable", error_message=(stop or {}).get("message"))


def _budget_view(sid, root):
    # BudgetLedger.summary acquires a write-style directory lock. Public GETs
    # instead consume its immutable head/pending-segment projection read-only.
    try:
        state = budget_ledger._load(budget_ledger._path(sid, root), subject_id=sid, ledger_id=root)
        if state is None:
            raise budget_ledger.BudgetError("missing_ledger", "预算记录暂不可读，请重试恢复。")
        return budget_ledger._summarize(state), None
    except budget_ledger.BudgetError as exc:
        return None, {"code": exc.code, "message": "预算记录暂不可读，请检查存储后重试恢复；用量未按零计算。"}


def get_job(sid, jid):
    job = workbench_jobs.read_job(sid, jid)
    if job["kind"] != KIND:
        raise _invalid("这不是课时重点提取任务，请刷新后重试。")
    meta = job["metadata"]
    checkpoint_error = None
    try:
        signals, completed = _read_results(sid, meta)
    except Exception:
        signals, completed = [], {}
        checkpoint_error = {"code": "checkpoint_read_failed", "message": "已保存的提取结果暂不可读；用量已保留，请检查存储后继续恢复。"}
    view = workbench_jobs.job_view(job)
    if job["status"] == "completed" and job["phase"] == "completed_partial":
        view["can_retry"] = True
    restart = (meta.get("extraction_version") != VERSION or
               lecture_cleaning.model_identity().get("fingerprint") != meta["model"]["fingerprint"])
    is_current = current(sid, meta["snapshot"])
    if restart or not is_current:
        view["can_retry"] = False
    if checkpoint_error:
        # Preserve the durable progress receipt without treating unavailable
        # result bytes as a successful empty response. This is a read-only
        # projection; the original job, damaged bytes and charged ledger remain.
        coverage = dict(meta.get("lesson_coverage") or _coverage(sid, meta, {}, source_current=True))
        coverage["state"] = "failed"
        if job["status"] not in ("queued", "running"):
            view.update(status="failed", phase="checkpoint_unavailable", can_retry=not restart and is_current,
                error={"code": "workbench_storage_error", "message": checkpoint_error["message"], "retryable": True})
    else:
        coverage = _coverage(sid, meta, completed, source_current=is_current)
    if job["status"] in ("cancelled", "interrupted", "failed") and coverage["state"] in ("complete", "empty"):
        coverage["state"] = "partial" if completed else "failed"
    members = [{k: v for k,v in m.items() if k != "blocks"} for m in meta["snapshot"]["members"]]
    budget, budget_error = _budget_view(sid, meta["ledger_id"])
    publication_error = meta.get("publication_error")
    if publication_error and meta.get("generation_id"):
        from deeptutor.subjects import lesson_signal_publication
        published = lesson_signal_publication.get_publication(sid, meta["lesson_id"])
        active = published.get("active_publication") or {}
        if active.get("generation_id") == meta["generation_id"] and not published.get("publication_error"):
            publication_error = None
    return {"job": view, "lesson_id": meta["lesson_id"], "snapshot_hash": meta["snapshot"]["snapshot_hash"],
            "restart_required": restart, "current": is_current, "signals": signals, "members": members,
            "successful_windows": coverage["aggregate"]["successful"], "total_windows": len(meta["windows"]),
            "reused_windows": meta.get("reused_windows", 0), "coverage": coverage,
            "budget": budget, "budget_error": budget_error,
            "stop_reason": checkpoint_error or meta.get("stop_reason"), "generation_id": meta.get("generation_id"),
            "publication_error": publication_error}


def latest(sid, lesson_id):
    lessons.get_lesson_detail(sid, lesson_id)
    job = next((j for j in workbench_jobs.list_job_records(sid, kind=KIND) if j["metadata"].get("lesson_id") == lesson_id), None)
    return get_job(sid, job["job_id"]) if job else None


def resume_job(sid, jid, *, request_id, expected_revision=None, budget=None, background_tasks=None):
    request_id = require_uuid4(request_id)
    digest = _hash(["lesson_resume", jid, expected_revision, budget])
    prior = workbench_jobs.lookup_result(sid, request_id, digest)
    if prior:
        return {**get_job(sid, prior["job_id"]), "duplicate": True}
    old = workbench_jobs.read_job(sid, jid)
    if old["kind"] != KIND or old["status"] in ("queued", "running"):
        raise _invalid("当前任务仍在运行，或不是课时提取任务。")
    if expected_revision is not None and old["revision"] != expected_revision:
        raise WorkbenchError(WorkbenchCode.REVISION_CONFLICT)
    meta = old["metadata"]
    if meta.get("extraction_version") != VERSION:
        raise _invalid("提取规则已更新，请开始新的课时提取；历史结果保留。")
    if not current(sid, meta["snapshot"]) or lecture_cleaning.model_identity().get("fingerprint") != meta["model"]["fingerprint"]:
        raise WorkbenchError(WorkbenchCode.SOURCE_CHANGED)
    authorized = _authorize(sid, budget if budget is not None else meta["authorized_budget"])
    windows, cap = _plan(meta["snapshot"], meta["model"], authorized)
    if _hash([VERSION, meta["lesson_id"], meta["snapshot"]["selection_digest"], meta["model"]["fingerprint"], windows, cap]) != meta["signature"]:
        raise _invalid("续跑不能改变单次输出计划；请保持单次上限或重新提取。")
    detail = lessons.get_lesson_detail(sid, meta["lesson_id"])
    return create_job(sid, meta["lesson_id"], request_id=request_id, expected_revision=detail["lesson"]["revision"],
        expected_collection_revision=detail["collection_revision"], default_source_kind=meta["snapshot"]["default_source_kind"],
        selections=_frozen_choices(meta["snapshot"]), budget=authorized, background_tasks=background_tasks, _request_digest=digest)
