"""Versioned classroom emphasis detection; no index construction or read-time dispatch."""

from __future__ import annotations

import asyncio
import hashlib
import json

from deeptutor.subjects import (
    exam_detection,
    exam_points,
    json_store,
    lecture_cleaning,
    lectures,
    store,
    workbench_jobs,
)
from deeptutor.subjects.learning import budget_ledger, budget_settings
from deeptutor.subjects.workbench_contracts import coverage_view, require_revision, require_uuid4
from deeptutor.subjects.workbench_errors import WorkbenchCode, WorkbenchError

KIND = "lecture_emphasis"
VERSION = "classroom-emphasis-v6"


def _hash(value):
    return hashlib.sha256(
        json.dumps(value, ensure_ascii=False, sort_keys=True).encode()
    ).hexdigest()


def snapshot(sid, lid, selected=None):
    detail = lectures.get_lecture_detail(sid, lid)
    if not detail["raw"]["available"] or not detail["source"]["available"]:
        raise WorkbenchError(
            WorkbenchCode.SOURCE_UNAVAILABLE, detail="课堂原文不可用，请检查来源。"
        )
    row = detail["lecture"]
    raw_revision = row["raw_revision"]
    clean_revision = row.get("clean_revision") or ""
    if clean_revision:
        clean = lectures.get_clean_record(sid, lid, clean_revision)
        blocks = lectures.detection_blocks(clean)
        allowed = (
            {b["id"] for b in blocks}
            if clean.get("user_edited")
            else set(clean.get("selected_block_ids") or [])
        )
        blocks = [b for b in blocks if b["id"] in allowed]
    else:
        internal = lectures._lecture_by_id(lectures._read_state(sid)["lectures"], lid)
        blocks = lecture_cleaning.build_blocks(lectures.read_raw(sid, internal), raw_revision)
    by_id = {b["id"]: b for b in blocks}
    if selected is not None:
        if (
            not isinstance(selected, list)
            or any(not isinstance(i, str) or i not in by_id for i in selected)
            or len(set(selected)) != len(selected)
        ):
            raise WorkbenchError(
                WorkbenchCode.INVALID_INPUT, detail="选择的课堂文本块已变化，请刷新后重试。"
            )
        blocks = [b for b in blocks if b["id"] in selected]
    if not blocks:
        raise WorkbenchError(
            WorkbenchCode.INVALID_INPUT, detail="没有可检测的课堂内容，请先选择或保存文本。"
        )
    if clean_revision:
        _, refs = lectures.validate_source_refs(
            sid,
            lecture_id=lid,
            raw_revision=raw_revision,
            clean_revision=clean_revision,
            selected_block_ids=[b["id"] for b in blocks],
        )
        refs = {r["block_id"]: r for r in refs}
    else:
        refs = {}
    out = []
    for b in blocks:
        ref = refs.get(b["id"]) or {}
        char_range = ref.get("char_range")
        if not clean_revision:
            char_range = {"start": b["char_start"], "end": b["char_end"], "unit": "codepoint"}
            ref = {"time_range": lectures.block_time_range(
                detail["raw"], b["char_start"], b["char_end"]
            )}
        out.append(
            {
                "id": b["id"],
                "text": b["text"],
                "char_range": char_range,
                "time_range": ref.get("time_range"),
            }
        )
    result = {
        "lecture_id": lid,
        "raw_revision": raw_revision,
        "clean_revision": clean_revision,
        "selection": [b["id"] for b in blocks],
        "blocks": out,
    }
    result["signature"] = _hash(result)
    return result


def current(sid, frozen):
    try:
        return (
            snapshot(sid, frozen["lecture_id"], frozen["selection"])["signature"]
            == frozen["signature"]
        )
    except (WorkbenchError, KeyError):
        return False


def _prompt(window):
    return (
        "CLASSROOM_SIGNALS_V5\n上下文只用于消歧；只为 TARGET_BLOCKS 中的原话输出证据。保留相互冲突的时间和否定。\n"
        + json.dumps(
            {
                "CONTEXT_BEFORE": window["context_before"],
                "TARGET_BLOCKS": window["blocks"],
                "CONTEXT_AFTER": window["context_after"],
            },
            ensure_ascii=False,
        )
    )


def _plan(blocks, model, budget):
    cap = min(4096, int(model.get("output_limit") or 4096), int(budget["max_single_output"]))
    context = model.get("context_window")
    if context:
        cap = min(cap, int(context) // 4)
    if cap < 256:
        raise WorkbenchError(
            WorkbenchCode.INVALID_INPUT, detail="模型单次输出预算不足，请提高上限。"
        )
    width = min(4000, max(128, cap // 2))
    while width >= 64:
        windows = exam_detection.plan_windows(
            blocks, max_chars=width, max_blocks=max(1, min(16, cap // 256))
        )
        if not context or all(
            len((exam_detection.DETECT_PROMPT_V6 + _prompt(w)).encode()) + 256 + cap <= context
            for w in windows
        ):
            return windows, cap
        width //= 2
    raise WorkbenchError(
        WorkbenchCode.INVALID_INPUT, detail="模型上下文不足以检测一个课堂块，请更换模型。"
    )


def _schedule(sid, jid, tasks):
    if tasks is not None:
        tasks.add_task(run_job, sid, jid)
    else:
        try:
            asyncio.get_running_loop().create_task(run_job(sid, jid))
        except RuntimeError:
            pass


def _authorize(sid, budget):
    try:
        return (
            budget_settings.resolve_learning_budget(sid)
            if budget is None
            else budget_ledger.normalize_budget(budget)
        )
    except budget_ledger.BudgetError as exc:
        raise WorkbenchError(WorkbenchCode.INVALID_INPUT, detail=exc.message) from exc


def create_job(
    sid,
    lid,
    *,
    request_id,
    expected_revision,
    selected_block_ids=None,
    budget=None,
    background_tasks=None,
):
    request_id = require_uuid4(request_id)
    require_revision(expected_revision)
    digest = _hash(["emphasis_create", lid, expected_revision, selected_block_ids, budget])
    with json_store.json_transaction(store.subject_dir(sid)):
        prior = workbench_jobs.lookup_result(sid, request_id, digest)
        if prior:
            return {**get_job(sid, prior["job_id"]), "duplicate": True}
        detail = lectures.get_lecture_detail(sid, lid)
        if detail["lecture"]["revision"] != expected_revision:
            raise WorkbenchError(WorkbenchCode.REVISION_CONFLICT)
        frozen = snapshot(sid, lid, selected_block_ids)
        model = lecture_cleaning.model_identity()
        if not model.get("model") or not model.get("fingerprint"):
            raise WorkbenchError(
                WorkbenchCode.DEPENDENCY_UNAVAILABLE, detail="请先配置默认大语言模型。"
            )
        authorized = _authorize(sid, budget)
        windows, cap = _plan(frozen["blocks"], model, authorized)
        signature = _hash([VERSION, frozen["signature"], model["fingerprint"], windows, cap])
        old = next(
            (
                j
                for j in workbench_jobs.list_job_records(sid, kind=KIND)
                if j["metadata"].get("signature") == signature
            ),
            None,
        )
        meta = {
            "intent_version": 1,
            "lecture_id": lid,
            "snapshot": frozen,
            "model": model,
            "signature": signature,
            "windows": windows,
            "extraction_version": VERSION,
            "max_output": cap,
            "authorized_budget": authorized,
            "ledger_id": old["metadata"]["ledger_id"] if old else None,
            "reused_windows": 0,
            "stop_reason": None,
        }
        made = workbench_jobs.create_job(
            sid,
            kind=KIND,
            kb_name="",
            source_revision=frozen["raw_revision"],
            source_set=[],
            task_id="",
            materials_dir="",
            expected_source_fingerprint=frozen["signature"],
            request_id=request_id,
            request_digest=digest,
            phase="queued",
            progress_total=len(windows),
            progress_unit="windows",
            exclusive_key=f"{KIND}:{lid}",
            metadata=meta,
        )
        jid = made["job"]["job_id"]
        root = meta["ledger_id"] or jid
        workbench_jobs.update_job(
            sid, jid, mutate=lambda j: {**j, "metadata": {**j["metadata"], "ledger_id": root}}
        )
        ledger = budget_ledger.open_for_job(sid, root, budget=authorized)
        if old:
            ledger.reconcile()
            ledger.reauthorize(authorized, request_id=jid)
    _schedule(sid, jid, background_tasks)
    return {**get_job(sid, jid), "duplicate": False}


def _cache_path(sid, root, index):
    base = workbench_jobs.jobs_root(sid)
    return json_store.confined(base, base / root / "emphasis" / f"w{index:05d}.json")


def _checkpoint(sid, meta, index):
    path = _cache_path(sid, meta["ledger_id"], index)
    text = json_store._read_text(path)
    if text is None:
        return None
    value = json_store._strict_loads(text, source=path)
    if value.get("signature") != meta["signature"]:
        raise WorkbenchError(WorkbenchCode.SOURCE_CHANGED)
    return value["points"]


def _attempt_bindings(sid, meta, *, index=None, attempt_id=None):
    path = _cache_path(sid, meta["ledger_id"], 0).parent / "attempts.json"
    with json_store.json_transaction(workbench_jobs.jobs_root(sid)):
        raw = json_store._read_text(path)
        value = (
            json_store._strict_loads(raw, source=path)
            if raw
            else {"signature": meta["signature"], "windows": {}}
        )
        if value.get("signature") != meta["signature"]:
            raise WorkbenchError(WorkbenchCode.SOURCE_CHANGED)
        if attempt_id is not None:
            value["windows"].setdefault(str(index), []).append(attempt_id)
            json_store.make_directory(path.parent)
            json_store.atomic_write_object(path, value)
        return value["windows"]


async def _request(window, *, max_tokens, on_send):
    from deeptutor.services.llm.config import get_llm_config
    from deeptutor.services.llm.factory import complete_response

    cfg = get_llm_config()
    return await asyncio.wait_for(
        complete_response(
            prompt=_prompt(window),
            system_prompt=exam_detection.DETECT_PROMPT_V6,
            model=cfg.model,
            api_key=cfg.api_key,
            base_url=cfg.base_url,
            max_tokens=max_tokens,
            max_retries=0,
            on_wire_send=on_send,
            **lecture_cleaning.extraction_call_options(cfg),
        ),
        timeout=120,
    )


def _cancelled(sid, jid):
    job = workbench_jobs.read_job(sid, jid)
    return job.get("cancel_requested") or job["status"] == "cancelled"


def _output_failure(exc):
    from deeptutor.services.llm.exceptions import LLMEmptyResponseError, LLMReasoningBudgetExhausted
    from deeptutor.subjects.errors import SubjectOutputTruncated
    from deeptutor.subjects.model_output import ModelOutputError

    if isinstance(exc, LLMReasoningBudgetExhausted):
        return "reasoning_budget_exhausted", "模型在推理时耗尽单次输出限额，没有返回重点结果。请关闭深度思考或换用其他模型后重新提取。"
    if isinstance(exc, SubjectOutputTruncated):
        return "output_truncated", "模型的重点结果被单次输出限额截断。当前片段未计入完成；请重试，反复失败时可换用其他模型。"
    if isinstance(exc, LLMEmptyResponseError):
        return "empty_model_output", "模型没有返回重点结果，请重试未完成部分。"
    if isinstance(exc, ModelOutputError):
        reason = exc.reason
        if reason == exam_detection.REASON_EVIDENCE_NOT_IN_TRANSCRIPT:
            return "evidence_mismatch", "模型引用的原话与当前录音转写不一致，未采纳该片段的结果。请重试未完成部分。"
        if reason.startswith("unsupported_") or reason == "exam_time_or_negation_context_ambiguous":
            return "unsupported_exam_claim", "模型对考试范围的判断缺少原话支持，或混淆了年份、否定条件，未采纳该片段的结果。请重试未完成部分。"
    return "invalid_model_output", "模型未按要求返回完整的重点列表。已完成片段保留，请重试未完成部分。"


def _publish(sid, frozen, points):
    with store.subject_transaction(sid, directory=store.subject_dir(sid)) as tx:
        if not current(sid, frozen):
            raise WorkbenchError(WorkbenchCode.SOURCE_CHANGED)
        path = tx.path(exam_points.EXAM_POINTS_NAME)
        stored = exam_points._validate(tx.read_list(path), path, sid)
        by_id = {p["id"]: p for p in stored}
        changed = False
        for p in points:
            identity = (
                "ep_"
                + _hash(
                    [
                        frozen["lecture_id"],
                        frozen["raw_revision"],
                        frozen["clean_revision"],
                        p["signal_kind"],
                        exam_detection.normalize_whitespace(p["topic"]),
                    ]
                )[:28]
            )
            refs = [
                {
                    "lecture_id": frozen["lecture_id"],
                    "raw_revision": frozen["raw_revision"],
                    **(
                        {"clean_revision": frozen["clean_revision"]}
                        if frozen["clean_revision"]
                        else {}
                    ),
                    **r,
                    "speaker_verified": False,
                }
                for r in p["evidence"]
            ]
            refs = exam_points._validate_source_refs(refs, maximum=100_000)
            prior = by_id.get(identity)
            row = exam_points._build_point(
                sid,
                {
                    "content": p["content"],
                    "kp": p["topic"],
                    "level": p["level"],
                    "evidence": "\n".join(r["quote"] for r in refs),
                    "source": "classroom_emphasis_v5",
                    "term": str((store.get_subject(sid) or {}).get("term") or ""),
                    "source_status": "verified",
                    "source_refs": refs[:100],
                    "lecture_id": frozen["lecture_id"],
                },
                confirmed=bool((prior or {}).get("confirmed")),
            )
            row.update(
                id=identity,
                signal_kind=p["signal_kind"],
                year_basis=p["year_basis"],
                speaker_verified=False,
                detection_signature=frozen["signature"],
                candidate_id=p["candidate_id"],
                term_basis="subject_setting",
                evidence_schema_version=1,
                source_refs=refs,
            )
            if prior:
                row["created_at"] = prior["created_at"]
            if prior != row:
                changed = True
                if prior:
                    stored[stored.index(prior)] = row
                else:
                    stored.append(row)
                by_id[identity] = row
        if changed:
            tx.write_list(path, stored)


async def run_job(sid, jid):
    try:
        job = workbench_jobs.claim_job(sid, jid)
    except WorkbenchError:
        return
    meta = job["metadata"]
    ledger = budget_ledger.BudgetLedger(sid, meta["ledger_id"])
    processed, reused, points = 0, 0, []
    stop = None
    interrupted = False
    try:
        ledger.reconcile()
        for index, window in enumerate(meta["windows"]):
            if _cancelled(sid, jid):
                break
            if (
                not current(sid, meta["snapshot"])
                or lecture_cleaning.model_identity().get("fingerprint")
                != meta["model"]["fingerprint"]
            ):
                raise WorkbenchError(
                    WorkbenchCode.SOURCE_CHANGED, detail="课堂或模型已变化，请重新检测。"
                )
            saved = _checkpoint(sid, meta, index)
            if saved is not None:
                points.extend(saved)
                processed += 1
                reused += 1
                continue
            attempts = ledger.read()["attempts"]
            bound = set(_attempt_bindings(sid, meta).get(str(index), []))
            previous = [a for a in attempts if a["attempt_id"] in bound]
            if any(a["status"] in ("unknown", "sent", "succeeded") for a in previous):
                stop = {
                    "code": "sent_result_unknown",
                    "message": "有已发送窗口缺少可靠结果；已保留用量，未自动重发。",
                }
                break
            reservation = ledger.reserve(
                input_tokens=len((exam_detection.DETECT_PROMPT_V5 + _prompt(window)).encode())
                + 256,
                output_tokens=meta["max_output"],
                model_id=meta["model"]["model"],
                provider_profile_id=str(meta["model"].get("provider") or ""),
            )
            aid = reservation["attempt_id"]
            _attempt_bindings(sid, meta, index=index, attempt_id=aid)
            sent = False
            response = None

            def on_send():
                nonlocal sent
                if sent:
                    raise budget_ledger.BudgetError(
                        "duplicate_wire_send", "未授权重复发送同一窗口。"
                    )
                if _cancelled(sid, jid):
                    raise asyncio.CancelledError()
                if (
                    not current(sid, meta["snapshot"])
                    or lecture_cleaning.model_identity().get("fingerprint")
                    != meta["model"]["fingerprint"]
                ):
                    raise WorkbenchError(WorkbenchCode.SOURCE_CHANGED)
                ledger.mark_sent(aid)
                sent = True

            task = asyncio.create_task(
                _request(window, max_tokens=meta["max_output"], on_send=on_send)
            )
            try:
                response = await asyncio.shield(task)
            except asyncio.CancelledError:
                interrupted = True
                while not task.done():
                    try:
                        await asyncio.shield(task)
                    except asyncio.CancelledError:
                        continue
                    except Exception:
                        break
                if not task.cancelled() and task.exception() is None:
                    response = task.result()
            except Exception as exc:
                from deeptutor.services.llm.exceptions import (
                    LLMAuthenticationError,
                    LLMModelNotFoundError,
                    LLMRateLimitError,
                )

                if isinstance(
                    exc, (LLMAuthenticationError, LLMRateLimitError, LLMModelNotFoundError)
                ):
                    code = (
                        "provider_auth"
                        if isinstance(exc, LLMAuthenticationError)
                        else "provider_rate_limit"
                        if isinstance(exc, LLMRateLimitError)
                        else "model_not_found"
                    )
                    if sent:
                        ledger.fail(aid, diagnostic_code=code)
                    else:
                        ledger.release(aid, reason="not_sent")
                    stop = {
                        "code": code,
                        "message": "模型认证失败，请检查密钥和地域。"
                        if code == "provider_auth"
                        else "模型服务限流，请稍后继续。"
                        if code == "provider_rate_limit"
                        else "模型不存在，请检查模型配置。",
                    }
                    break
                if sent:
                    ledger.mark_unknown(aid)
                else:
                    ledger.release(aid, reason="not_sent")
                stop = {
                    "code": "sent_result_unknown" if sent else "provider_error",
                    "message": "窗口调用未取得可靠结果，已保留用量。"
                    if sent
                    else "模型调用失败，请检查模型配置后重试。",
                }
                break
            if response is None:
                if sent:
                    ledger.mark_unknown(aid)
                else:
                    ledger.release(aid, reason="not_sent")
                break
            if not sent:
                ledger.release(aid, reason="not_sent")
                raise WorkbenchError(
                    WorkbenchCode.DEPENDENCY_UNAVAILABLE, detail="调用未提供发送凭证。"
                )
            try:
                from deeptutor.subjects.generation import validate_subject_response

                raw = validate_subject_response(response, max_tokens=meta["max_output"])
                output = exam_detection.parse_block_points_v6(raw, window["blocks"])
            except Exception as exc:
                code, message = _output_failure(exc)
                stop = {
                    "code": code,
                    "message": f"第 {index + 1}/{len(meta['windows'])} 个文本片段：{message}",
                }
                # A known failed response may be explicitly retried.
                ledger.settle(
                    aid, usage=budget_ledger.usage_from_response(response), status="failed",
                    diagnostic_code=code,
                )
                break
            ledger.settle(
                aid, usage=budget_ledger.usage_from_response(response), status="succeeded"
            )
            if not current(sid, meta["snapshot"]):
                raise WorkbenchError(WorkbenchCode.SOURCE_CHANGED)
            path = _cache_path(sid, meta["ledger_id"], index)
            json_store.make_directory(path.parent)
            json_store.atomic_write_object(path, {"signature": meta["signature"], "points": output})
            points.extend(output)
            processed += 1
            workbench_jobs.update_job(
                sid,
                jid,
                mutate=lambda j: {
                    **j,
                    "phase": "detecting",
                    "progress": {
                        "processed": processed,
                        "total": len(meta["windows"]),
                        "unit": "windows",
                    },
                },
            )
            if interrupted:
                break
    except budget_ledger.BudgetError as exc:
        stop = {"code": exc.code, "message": exc.message}
    except WorkbenchError as exc:
        stop = {"code": exc.code.value, "message": "课堂或配置已变化，请刷新后重新检测。"}
    except Exception:
        stop = {
            "code": "storage_error",
            "message": "检测记录未能保存；已完成窗口保留，请检查后继续。",
        }
    # Partial results on a bounded-budget stop remain usable, never relabelled complete.
    if (
        not interrupted
        and not _cancelled(sid, jid)
        and current(sid, meta["snapshot"])
        and (points or processed == len(meta["windows"]))
    ):
        try:
            _publish(sid, meta["snapshot"], exam_detection.merge_candidates(points))
        except Exception:
            stop = {
                "code": "storage_error",
                "message": "重点结果未能保存；已检测窗口保留，请检查后继续。",
            }
    cancelled = _cancelled(sid, jid)
    complete = processed == len(meta["windows"]) and not stop
    status = (
        "interrupted"
        if interrupted
        else "cancelled"
        if cancelled
        else "completed"
        if complete or processed
        else "failed"
    )
    phase = (
        status
        if complete or cancelled or interrupted
        else "completed_partial"
        if processed
        else "detection_failed"
    )
    workbench_jobs.update_job(
        sid,
        jid,
        mutate=lambda j: {
            **j,
            "metadata": {**j["metadata"], "stop_reason": stop, "reused_windows": reused},
        },
    )
    workbench_jobs.complete_job(
        sid,
        jid,
        status=status,
        phase=phase,
        processed=processed,
        coverage=coverage_view(
            total=len(meta["windows"]),
            successful=processed,
            unprocessed=len(meta["windows"]) - processed,
            state="complete" if complete else "partial" if processed else "not_started",
        ),
        error_code="workbench_dependency_unavailable",
        error_message=(stop or {}).get("message"),
    )
    if not complete:
        workbench_jobs.update_job(sid, jid, mutate=lambda j: {**j, "retryable": True})
    if complete:
        ledger.complete()
    elif stop:
        ledger.close(code=stop["code"], message=stop["message"])


def get_job(sid, jid):
    job = workbench_jobs.read_job(sid, jid)
    if job["kind"] != KIND:
        raise WorkbenchError(WorkbenchCode.INVALID_INPUT)
    meta = job["metadata"]
    points = []
    successful = 0
    for index in range(len(meta["windows"])):
        value = _checkpoint(sid, meta, index)
        if value is not None:
            successful += 1
            points.extend(value)
    view = workbench_jobs.job_view(job)
    if job["status"] == "completed" and job["phase"] == "completed_partial":
        view["can_retry"] = True
    restart_required = meta.get("extraction_version") != VERSION
    if restart_required:
        view["can_retry"] = False
    try:
        source_display = lectures.source_display(sid, meta["lecture_id"])
    except WorkbenchError:
        source_display = None
    return {
        "job": view,
        "restart_required": restart_required,
        "points": exam_detection.merge_candidates(points),
        "current": current(sid, meta["snapshot"]),
        "lecture_id": meta["lecture_id"],
        "source_display": source_display,
        "raw_revision": meta["snapshot"]["raw_revision"],
        "clean_revision": meta["snapshot"]["clean_revision"],
        "successful_windows": successful,
        "total_windows": len(meta["windows"]),
        "reused_windows": meta.get("reused_windows", 0),
        "budget": budget_ledger.BudgetLedger(sid, meta["ledger_id"]).summary(),
        "stop_reason": meta.get("stop_reason"),
    }


def resume_job(sid, jid, *, request_id, budget=None, background_tasks=None):
    request_id = require_uuid4(request_id)
    old = workbench_jobs.read_job(sid, jid)
    if old["kind"] != KIND or old["status"] in ("queued", "running"):
        raise WorkbenchError(WorkbenchCode.INVALID_INPUT)
    meta = old["metadata"]
    if meta.get("extraction_version") != VERSION:
        raise WorkbenchError(WorkbenchCode.INVALID_INPUT, detail="提取规则已更新，请点击开始提取创建新任务；已有结果仍保留。")
    if (
        not current(sid, meta["snapshot"])
        or lecture_cleaning.model_identity().get("fingerprint") != meta["model"]["fingerprint"]
    ):
        raise WorkbenchError(WorkbenchCode.SOURCE_CHANGED)
    normalized = _authorize(sid, budget or meta["authorized_budget"])
    windows, cap = _plan(meta["snapshot"]["blocks"], meta["model"], normalized)
    if (
        _hash([VERSION, meta["snapshot"]["signature"], meta["model"]["fingerprint"], windows, cap])
        != meta["signature"]
    ):
        raise WorkbenchError(
            WorkbenchCode.INVALID_INPUT,
            detail="续跑不能改变单次输出计划，请保持单次上限或重新创建检测。",
        )
    # create_job reuses the same signature/root checkpoints and cumulative ledger.
    detail = lectures.get_lecture_detail(sid, meta["lecture_id"])
    return create_job(
        sid,
        meta["lecture_id"],
        request_id=request_id,
        expected_revision=detail["lecture"]["revision"],
        selected_block_ids=meta["snapshot"]["selection"],
        budget=budget or meta["authorized_budget"],
        background_tasks=background_tasks,
    )
