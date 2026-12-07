"""Material-scoped teaching figures. Reading never discovers, sends, or publishes."""

from __future__ import annotations

import asyncio
from hashlib import sha256
import json
from pathlib import Path
import time
import uuid

from deeptutor.subjects import json_store, material_catalog, store
from deeptutor.subjects.learning import publication_transactions
from deeptutor.subjects.workbench_errors import WorkbenchCode, WorkbenchError

DECISIONS_FILE = "learning_work/teaching_figure_decisions.json"
SUPPORTED = {
    ".pdf",
    ".pptx",
    ".ppt",
    ".docx",
    ".png",
    ".jpg",
    ".jpeg",
    ".webp",
    ".bmp",
    ".gif",
    ".tiff",
    ".tif",
}


def digest(value):
    return sha256(
        json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()


def current(sid, mid):
    row, _, _ = material_catalog.find_material(sid, mid)
    if row.get("deleted"):
        raise WorkbenchError(WorkbenchCode.MATERIAL_NOT_FOUND)
    return row


def _root(sid, record):
    root = store.subject_dir(sid)
    key = digest([record["material_id"], record["sha256"]])
    return json_store.confined(root, root / "learning_work" / "teaching_figures" / key)


def _read(sid, record):
    return json_store.read_object(
        _root(sid, record) / "review.json",
        default={
            "state": "not_started",
            "figures": [],
            "results": {},
            "warnings": [],
            "run_id": None,
        },
    )


def _decisions_path(sid):
    root = store.subject_dir(sid)
    return json_store.confined(root, root / DECISIONS_FILE)


def _decision_store(sid):
    return json_store.read_object(_decisions_path(sid), default={"materials": {}, "requests": {}})


def _key(record):
    return digest([record["material_id"], record["sha256"]])


def accepted_claims(sid, record):
    publication_transactions.assert_readable(sid)
    rows = _decision_store(sid)["materials"].get(_key(record), {})
    return [rows[k] for k in sorted(rows)]


def _attempt_completed(result):
    if "attempt_completed" in result:
        return result["attempt_completed"]
    # Earlier versions only stored semantic coverage. Reuse a delivered,
    # terminal review even when the model answered only part of the question.
    return bool(
        result.get("finished")
        or result.get("stop_reason") in {"evidence_selected", "insufficient_evidence", "step_limit"}
        and any(r.get("status") == "complete" for r in result.get("receipts") or [])
    )


def _view(sid, record, state, choices):
    from deeptutor.subjects import material_text

    pointer = material_text.read_state(sid)["materials"].get(record["material_id"]) or {}
    return {
        **state,
        "accepted": choices,
        "material_id": record["material_id"],
        "source_sha256": record["sha256"],
        "revision": digest([record["revision"], pointer.get("text_revision"), state, choices]),
    }


def details(sid, mid):
    with json_store.json_transaction(store.subject_dir(sid)):
        record = current(sid, mid)
        state = _read(sid, record)
        result = _view(sid, record, state, accepted_claims(sid, record))
        if state["state"] == "running" or (
            state["state"] == "queued" and time.time() - state.get("queued_at", 0) > 30
        ):
            if not _worker_active(_root(sid, record)):
                result.update(state="interrupted", stop_reason="worker_interrupted")

        result["manual_budget"] = (
            not state.get("ledger_id")
            or str(state["ledger_id"]).startswith("tf_")
            or not state.get("models")
            and not state.get("model_ref")
        )
        if state.get("ledger_id"):
            from deeptutor.subjects.learning.budget_ledger import BudgetLedger

            ledger = BudgetLedger(sid, state["ledger_id"])
            if ledger.path.is_file():
                summary = ledger.summary()
                result["budget"] = {
                    field: summary.get(field)
                    for field in (
                        "remaining",
                        "wire_calls",
                        "actual_input_tokens",
                        "actual_output_tokens",
                        "unknown_usage_attempts",
                    )
                }
                from datetime import datetime, timezone

                end = summary["budget"].get("deadline_at")
                expired = end and datetime.fromisoformat(end) <= datetime.now(timezone.utc)
                if expired or summary.get("status") not in {"completed", "active"}:
                    result["budget"]["closed"] = True
        result["billing_history"] = []
        for old_id in dict.fromkeys(a["previous_ledger_id"] for a in state.get("supplements", [])):
            if old_id and old_id != state.get("ledger_id"):
                owner = BudgetLedger(sid, old_id)
                if owner.path.is_file():
                    totals = owner.summary()
                    result["billing_history"].append(
                        {
                            "ledger_id": old_id,
                            **{
                                k: totals.get(k)
                                for k in (
                                    "wire_calls",
                                    "actual_input_tokens",
                                    "actual_output_tokens",
                                    "unknown_usage_attempts",
                                )
                            },
                        }
                    )
        result["unknown_figures"] = sum(
            bool(v.get("unknown_delivery")) for v in state["results"].values()
        )
        if (
            state["state"] not in {"running", "queued"}
            and state.get("models")
            and state.get("ledger_id")
        ):
            _add_supplement_offer(result, state)
        return result


def _add_supplement_offer(view, state):
    from deeptutor.subjects import teaching_figure_wire as wire

    if not any(
        not state["results"].get(f["figure_id"], {}).get("finished")
        and not state["results"].get(f["figure_id"], {}).get("unknown_delivery")
        for f in state["figures"]
    ):
        return
    refs = wire.model_refs()
    if not refs.get("planner"):
        return
    reason = str(state.get("stop_reason") or "")
    changed = state.get("models") != refs
    remaining = (view.get("budget") or {}).get("remaining") or {}
    depleted = (view.get("budget") or {}).get("closed") or any(
        remaining.get(k) == 0 for k in ("wire_calls", "input_tokens", "output_tokens")
    )
    if not (
        changed
        or depleted
        or any(k in reason for k in ("budget", "deadline", "exhausted", "model_changed"))
    ):
        return
    try:
        recipients = wire.recipients(refs)
    except (ValueError, WorkbenchError):
        return
    view["supplement_offer"] = {
        "model_stamp": digest(refs),
        "recipients": recipients,
        "reason": "model_changed" if changed else "budget_exhausted",
    }


def _worker_active(root):
    # The OS releases this lock even if a worker is killed between receipts.
    import fcntl

    path = json_store.confined(root, root / "worker.lock")
    try:
        with path.open("rb") as lock:
            fcntl.flock(lock, fcntl.LOCK_SH | fcntl.LOCK_NB)
        return False
    except FileNotFoundError:
        return False
    except BlockingIOError:
        return True


def _save(sid, record, state):
    path = _root(sid, record) / "review.json"
    json_store.make_directory(path.parent)
    json_store.atomic_write_object(path, state)


def start(
    sid, record, *, run_id, ledger_id, model_ref=None, enabled=True, models=None, resume=False
):
    if Path(record["filename"]).suffix.lower() not in SUPPORTED:
        raise WorkbenchError(WorkbenchCode.INVALID_INPUT, detail="此格式暂不支持图解。")
    with json_store.json_transaction(store.subject_dir(sid)):
        live = current(sid, record["material_id"])
        if live["sha256"] != record["sha256"]:
            raise WorkbenchError(WorkbenchCode.SOURCE_CHANGED)
        state = _read(sid, record)
        if state.get("cancel_requested") and not resume:
            # A repeated upload-worker recovery cannot undo a user's pause.
            return state
        if not state.get("run_id"):
            state.update(run_id=run_id, ledger_id=ledger_id, model_ref=model_ref, models=models)
        state.update(cancel_requested=False, state="queued", queued_at=time.time(), enabled=enabled)
        _save(sid, record, state)
        return state


def cancel(sid, mid):
    with json_store.json_transaction(store.subject_dir(sid)):
        record = current(sid, mid)
        state = _read(sid, record)
        if state.get("run_id"):
            state.update(cancel_requested=True, state="paused")
            _save(sid, record, state)
    return details(sid, mid)


def _merge(sid, record, **values):
    with json_store.json_transaction(store.subject_dir(sid)):
        state = _read(sid, record)
        if state.get("cancel_requested"):
            values["state"] = "paused"
        state.update(values)
        _save(sid, record, state)
        return state


async def execute(sid, record, *, ledger=None, cancelled=lambda: False, cache_only=False):
    """One worker per source. An interrupted worker resumes on the same ledger."""
    import fcntl

    from deeptutor.subjects import teaching_figure_agent as agent
    from deeptutor.subjects import teaching_figure_inventory as inventory
    from deeptutor.subjects.learning.budget_ledger import BudgetLedger

    root = _root(sid, record)
    json_store.make_directory(root)
    with json_store.confined(root, root / "worker.lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return
        state = _read(sid, record)
        if not state.get("run_id"):
            return
        try:

            def stopped():
                return cancelled() or _read(sid, record).get("cancel_requested", False)

            if stopped():
                return
            if not state.get("inventory_complete"):
                listing = await asyncio.to_thread(inventory.build_inventory, sid, record)
                if listing.get("source_sha256") != record["sha256"]:
                    raise WorkbenchError(WorkbenchCode.SOURCE_CHANGED)
                state = _merge(
                    sid,
                    record,
                    figures=listing["figures"],
                    warnings=listing.get("warnings", []),
                    inventory_complete=True,
                    state="ready",
                )
            if not state["enabled"] or stopped():
                _merge(sid, record, state="paused")
                return
            if ledger is None:
                ledger = BudgetLedger(sid, state["ledger_id"])
                ledger.read()  # A missing owner never creates a fresh allowance.
            if ledger.ledger_id != state["ledger_id"]:
                # A retried upload can have a different workbench job id. The
                # teaching figures remain bound to their original allowance.
                ledger = BudgetLedger(sid, state["ledger_id"])
                ledger.read()
            results = dict(state.get("results", {}))
            _merge(sid, record, state="running")
            for fig in state["figures"]:
                if stopped():
                    _merge(sid, record, state="paused")
                    return
                if current(sid, record["material_id"])["sha256"] != record["sha256"]:
                    raise WorkbenchError(WorkbenchCode.SOURCE_CHANGED)
                fid = fig["figure_id"]
                prior = results.get(fid) or {}
                requested = (state.get("figure_questions") or {}).get(fid) or agent.DEFAULT_QUESTION
                if state.get("scope_figure") and state["scope_figure"] != fid:
                    continue
                same_question = (prior.get("question") or agent.DEFAULT_QUESTION) == requested
                if prior.get("unknown_delivery") or (same_question and _attempt_completed(prior)):
                    continue
                allow = not cache_only
                if allow and state.get("model_ref"):
                    from deeptutor.subjects import document_auto_repair

                    if document_auto_repair._model_ref() != state["model_ref"]:
                        _merge(sid, record, state="paused", stop_reason="model_changed")
                        return
                try:
                    outcome = await agent.review_figure(
                        sid,
                        record,
                        fig,
                        question=requested,
                        ledger=ledger,
                        cache_dir=root / "agent_cache",
                        cancelled=stopped,
                        allow_send=allow,
                        expected_models=state.get("models"),
                    )
                except (OSError, ValueError) as error:
                    results[fid] = {
                        **prior,
                        "status": "pending",
                        "stop_reason": getattr(error, "code", type(error).__name__),
                        "finished": False,
                    }
                    _merge(sid, record, results=results)
                    continue
                reason = str(outcome.get("stop_reason") or "")
                status = str(outcome.get("status") or "")
                paused = any(
                    x in (reason + " " + status).lower()
                    for x in (
                        "budget",
                        "deadline",
                        "cancel",
                        "disabled",
                        "unknown",
                        "unavailable",
                        "paused",
                        "exhausted",
                        "unconfirmed",
                        "changed",
                        "dispatch_blocked",
                    )
                )
                live_ids = {row["claim_id"] for row in outcome.get("claims", [])}
                previous = {
                    row["claim_id"]: row
                    for row in (*prior.get("history", []), *prior.get("claims", []))
                }
                results[fid] = {
                    **outcome,
                    "question": requested,
                    "history": [row for key, row in previous.items() if key not in live_ids],
                    # Completing this attempt and completely answering the question are distinct.
                    # Resuming an upload must not spend again on a delivered partial answer.
                    "attempt_completed": not paused
                    and allow
                    and status in ("reviewable", "pending"),
                    "finished": not paused and outcome.get("coverage", "partial") == "answered",
                    "unknown_delivery": "unknown_delivery" in (reason + status)
                    or "delivery_unknown" in (reason + status)
                    or "delivery_unconfirmed" in reason,
                }
                _merge(sid, record, results=results)
                if paused and not cache_only:
                    _merge(sid, record, state="paused", stop_reason=reason or status)
                    return
            unknown = any(v.get("unknown_delivery") for v in results.values())
            _merge(
                sid,
                record,
                state="paused" if unknown else "ready",
                stop_reason="delivery_unconfirmed" if unknown else "",
            )
        except Exception as error:
            import logging

            logging.getLogger(__name__).exception(
                "Figure review interrupted for %s", record["material_id"]
            )
            _merge(
                sid,
                record,
                state="interrupted",
                stop_reason=str(getattr(error, "code", type(error).__name__)),
            )


def original(sid, mid, fid, view):
    from deeptutor.subjects import teaching_figure_inventory as inventory

    record = current(sid, mid)
    for fig in _read(sid, record)["figures"]:
        if fig["figure_id"] == fid:
            try:
                return inventory.render_view(sid, record, fig, view=view)
            except (FileNotFoundError, ValueError) as error:
                raise WorkbenchError(
                    WorkbenchCode.SOURCE_CHANGED, detail="无法核实当前原图，请刷新资料。"
                ) from error
    raise WorkbenchError(WorkbenchCode.INVALID_INPUT, detail="图解来源已变化，请刷新。")


def _row_for(claim, figure, record, action, request_id):
    text = action.get("text") if action["action"] == "edit" else claim["text"]
    if not isinstance(text, str) or not text.strip() or len(text) > 16000:
        raise WorkbenchError(WorkbenchCode.INVALID_INPUT, detail="请填写本条图解的正文。")
    evidence = claim.get("evidence", [])
    if not evidence or not all(
        isinstance(e, dict)
        and e.get("source_sha256") == record["sha256"]
        and e.get("figure_id") == figure["figure_id"]
        for e in evidence
    ):
        raise WorkbenchError(WorkbenchCode.SOURCE_CHANGED, detail="结论的来源与当前原图不符。")
    if not action.get("source_reviewed"):
        raise WorkbenchError(
            WorkbenchCode.INVALID_INPUT, detail="请查看这条结论对应的原图，再确认采用。"
        )
    return {
        "text": text.strip(),
        "figure_id": figure["figure_id"],
        "claim_id": claim["claim_id"],
        "source_sha256": record["sha256"],
        "page": figure.get("page"),
        "anchor": figure.get("anchor"),
        "bbox": figure.get("bbox"),
        "evidence": evidence,
        "status": claim.get("status"),
        "uncertainty": claim.get("uncertainty"),
        "decision_id": request_id,
    }


def _block_content(row):
    location = f"第 {row['page']} 页" if row.get("page") else "文内图"
    warning = row.get("uncertainty")
    if isinstance(warning, list):
        warning = "；".join(str(note) for note in warning)
    if row.get("status") not in ("verified", "supported", "confirmed") and not warning:
        warning = "图中读法仍需对照原件。"
    message = (
        row["text"]
        + (f"\n待核对：{warning}" if warning else "")
        + f"\n来源：{location}（{row['figure_id']}）"
    )
    return location, warning, message


def _publish_ordinary(sid, mid, before, after, request_id):
    from deeptutor.subjects import material_text

    _, record, effective = material_text._context_for_material(sid, mid)

    def block_id(key):
        return "teaching-figure:" + key

    changed = {key for key in set(before) | set(after) if before.get(key) != after.get(key)}
    to_replace = {block_id(key) for key in changed}
    current_blocks = {b["id"]: b for b in effective["blocks"]}
    for key in changed & before.keys():
        existing = current_blocks.get(block_id(key))
        if existing is None or existing["text"] != _block_content(before[key])[2]:
            raise WorkbenchError(
                WorkbenchCode.REVISION_CONFLICT, detail="图解正文已被人工修改，请先核对当前正文。"
            )
    if any(block_id(key) in current_blocks for key in changed - before.keys()):
        raise WorkbenchError(
            WorkbenchCode.REVISION_CONFLICT, detail="同一图解位置已有其他正文，请先核对。"
        )
    additions = []
    for key in sorted(changed & after.keys()):
        row = after[key]
        location, warning, message = _block_content(row)
        additions.append(
            {
                "id": block_id(key),
                "text": message,
                "source_block_id": row["figure_id"],
                "page": row.get("page"),
                "slide": None,
                "source_range": None,
                "char_range": None,
                "parser_position": None,
                "section": location,
                "mapping": "quality_region",
                "quality_status": "pending" if warning else "confirmed",
                "quality_reason": "courseware_semantic_pending" if warning else "",
            }
        )
    if not additions and not (current_blocks.keys() - to_replace):
        # A scan can have only figure blocks. Removing the last one restores
        # the ordinary projection even when the parser has no readable text.
        material_text._assert_no_active_jobs(
            sid, material_ids=[mid], kb_names=[record.get("kb_name")]
        )
        cleared = material_text.prepare_clear_user_override(
            sid,
            mid,
            expected_text_revision=effective["text_revision"],
            expected_material_revision=record["revision"],
        )
        if cleared:
            json_store.atomic_write_object(material_text.state_path(sid), json.loads(cleared[0]))
            material_text._invalidate_indexes(sid, [record])
        return
    material_text.save_material_text(
        sid,
        mid,
        request_id=request_id,
        expected_text_revision=effective["text_revision"],
        expected_material_revision=record["revision"],
        base_signature=effective["effective_text_signature"],
        blocks=additions,
        _figure_patch=(record["sha256"], frozenset(to_replace)),
    )


def decide(sid, mid, *, expected_revision, request_id, actions):
    from deeptutor.subjects import courseware_preparation

    request_hash = digest([mid, expected_revision, actions])
    with json_store.json_transaction(store.subject_dir(sid)):
        publication_transactions.recover_pending(sid)
        record = current(sid, mid)
        data = _decision_store(sid)
        old = data["requests"].get(request_id)
        if old:
            if old["digest"] != request_hash:
                raise WorkbenchError(WorkbenchCode.IDEMPOTENCY_CONFLICT)
            return old["receipt"]
        from deeptutor.subjects.teaching_figure_inventory import verified_source_path

        try:
            verified_source_path(sid, record, record["sha256"])
        except (FileNotFoundError, ValueError) as error:
            raise WorkbenchError(
                WorkbenchCode.SOURCE_CHANGED, detail="原件已变化，请重新核对图解。"
            ) from error
        state = _read(sid, record)
        before = data["materials"].get(_key(record), {})
        if _view(sid, record, state, accepted_claims(sid, record))["revision"] != expected_revision:
            raise WorkbenchError(WorkbenchCode.REVISION_CONFLICT)
        figures = {f["figure_id"]: f for f in state["figures"]}
        after = dict(before)
        seen = set()
        for action in actions:
            fid, cid = action["figure_id"], action["claim_id"]
            key = digest([fid, cid])
            if key in seen:
                raise WorkbenchError(WorkbenchCode.INVALID_INPUT, detail="同一结论重复出现。")
            seen.add(key)
            if action["action"] == "revoke" and key in before:
                after.pop(key)
                continue
            claim = next(
                (
                    c
                    for c in [
                        *state["results"].get(fid, {}).get("claims", []),
                        *state["results"].get(fid, {}).get("history", []),
                    ]
                    if c["claim_id"] == cid
                ),
                None,
            )
            if fid not in figures or not claim or action["action"] not in ("accept", "edit"):
                raise WorkbenchError(WorkbenchCode.REVISION_CONFLICT)
            after[key] = _row_for(claim, figures[fid], record, action, request_id)
        with publication_transactions.transaction(sid, teaching_figures=True):
            if before != after and not courseware_preparation.managed(
                record["filename"], record["kind"]
            ):
                _publish_ordinary(
                    sid,
                    mid,
                    before,
                    after,
                    str(uuid.uuid5(uuid.NAMESPACE_URL, request_id + ":figures")),
                )
            data["materials"][_key(record)] = after
            receipt = {"request_id": request_id, "changed": len(seen)}
            data["requests"][request_id] = {"digest": request_hash, "receipt": receipt}
            json_store.make_directory(_decisions_path(sid).parent)
            json_store.atomic_write_object(_decisions_path(sid), data)
        return receipt


def begin_explicit(
    sid, mid, *, expected_revision, recognize, supplement=None, question=None, figure_id=None
):
    from deeptutor.subjects import teaching_figure_wire
    from deeptutor.subjects.learning.budget_ledger import BudgetError, BudgetLedger

    with json_store.json_transaction(store.subject_dir(sid)):
        view = details(sid, mid)
        record = current(sid, mid)
        if question is not None or figure_id is not None:
            if not (
                recognize
                and isinstance(question, str)
                and 1 <= len(question.strip()) <= 1600
                and isinstance(figure_id, str)
                and figure_id in {f["figure_id"] for f in view["figures"]}
                and not supplement
            ):
                raise WorkbenchError(
                    WorkbenchCode.INVALID_INPUT,
                    detail="请选择这份材料中的一幅图，并填写需要核对的问题。",
                )
            question = question.strip()
            target = view["results"].get(figure_id, {})
            if target.get("unknown_delivery"):
                raise WorkbenchError(
                    WorkbenchCode.INVALID_INPUT,
                    detail="上一次请求的送达情况待核对，暂不能重新发送。",
                )
            from deeptutor.subjects.teaching_figure_agent import DEFAULT_QUESTION

            if (target.get("question") or DEFAULT_QUESTION) == question and _attempt_completed(
                target
            ):
                raise WorkbenchError(
                    WorkbenchCode.INVALID_INPUT,
                    detail="这个问题已有核对结果，请查看原读法或提出不同的问题。",
                )
        if supplement:
            if not recognize:
                raise WorkbenchError(WorkbenchCode.INVALID_INPUT)
            return _authorize_supplement(sid, record, view, expected_revision, supplement)
        if view["revision"] != expected_revision:
            raise WorkbenchError(WorkbenchCode.REVISION_CONFLICT)
        if _worker_active(_root(sid, record)):
            raise WorkbenchError(
                WorkbenchCode.JOB_BUSY, detail="上一轮图解仍在停止或执行，请等待本次请求结束。"
            )
        if recognize and view.get("supplement_offer"):
            raise WorkbenchError(
                WorkbenchCode.INVALID_INPUT,
                detail="原预算已用尽或模型配置已变化。请先核对并确认本材料的追加额度。",
            )
        if (
            recognize
            and not question
            and view.get("figures")
            and all(
                _attempt_completed(view["results"].get(f["figure_id"], {}))
                or view["results"].get(f["figure_id"], {}).get("unknown_delivery")
                for f in view["figures"]
            )
        ):
            raise WorkbenchError(
                WorkbenchCode.INVALID_INPUT,
                detail="本轮图区都已有结果或送达情况待确认。可查看已有读法，或给单幅图提出新问题。",
            )
        # Figure discovery on an old document has no model owner until the user starts recognition.
        key = view.get("ledger_id") or "tf_" + digest([sid, mid, record["sha256"]])[:32]
        state = start(
            sid,
            record,
            run_id=view.get("run_id") or key,
            ledger_id=key,
            enabled=recognize,
            models=view.get("models"),
            resume=True,
        )
        if recognize:
            refs = teaching_figure_wire.model_refs()
            if not state.get("models") and not key.startswith("tf_") and not state.get("model_ref"):
                key = "tf_" + digest([sid, mid, record["sha256"]])[:32]
                state = _merge(sid, record, ledger_id=key)
            if state.get("models") and state["models"] != refs:
                _merge(sid, record, state="paused", stop_reason="model_changed")
                raise WorkbenchError(
                    WorkbenchCode.SOURCE_CHANGED, detail="图解模型配置已变化，请核对原授权。"
                )
            owner = BudgetLedger(sid, key)
            try:
                if key.startswith("tf_"):
                    owner = BudgetLedger.open(
                        sid,
                        key,
                        default_calls=16,
                        default_input_tokens=131072,
                        default_output_tokens=16384,
                        default_single_output=1024,
                        default_concurrency=1,
                    )
                row = owner.read()
                if row["status"] != "active":
                    owner.resume_remaining(row["budget"])
            except BudgetError as err:
                _merge(sid, record, state="paused", stop_reason=err.code)
                raise WorkbenchError(WorkbenchCode.INVALID_INPUT, detail=err.message) from err
            questions = dict(state.get("figure_questions") or {})
            if figure_id:
                questions[figure_id] = question
            _merge(sid, record, models=refs, figure_questions=questions, scope_figure=figure_id)
    return record


def _bind_unsettled_receipts(sid, record, state):
    from deeptutor.subjects import teaching_figure_wire as wire

    figures = {f["figure_id"] for f in state["figures"]}
    for file in (_root(sid, record) / "agent_cache").glob("*.json"):
        receipt = json_store.read_object(file, default={})
        if receipt.get("status") != "unknown_delivery":
            continue
        if receipt.get("integrity") != wire.digest(
            {k: v for k, v in receipt.items() if k != "integrity"}
        ):
            raise WorkbenchError(
                WorkbenchCode.STORAGE_ERROR, detail="图解请求回执损坏，请先核对已有账单。"
            )
        fid = (receipt.get("request") or {}).get("figure_id")
        if fid not in figures:
            raise WorkbenchError(
                WorkbenchCode.STORAGE_ERROR, detail="无法确定未结算请求所属图区，请先核对已有账单。"
            )
        state["results"].setdefault(fid, {}).update(
            unknown_delivery=True, finished=False, stop_reason="delivery_unconfirmed"
        )


def _authorize_supplement(sid, record, view, revision, request):
    from deeptutor.subjects import teaching_figure_wire as wire
    from deeptutor.subjects.learning.budget_ledger import BudgetLedger
    from deeptutor.subjects.workbench_contracts import require_uuid4

    rid = require_uuid4(request["request_id"])
    calls = request["calls"]
    if type(calls) is not int or calls not in (4, 8, 16):
        raise WorkbenchError(WorkbenchCode.INVALID_INPUT)
    proof = digest([revision, request["model_stamp"], calls])
    state = _read(sid, record)
    old = next((a for a in state.get("supplements", []) if a["request_id"] == rid), None)
    if old:
        if old["proof"] != proof:
            raise WorkbenchError(WorkbenchCode.IDEMPOTENCY_CONFLICT)
        return None  # HTTP replay must not schedule another background task.
    if revision != view["revision"] or not view.get("supplement_offer"):
        raise WorkbenchError(WorkbenchCode.REVISION_CONFLICT)
    refs = wire.model_refs()
    if request["model_stamp"] != digest(refs) or view["supplement_offer"]["model_stamp"] != digest(
        refs
    ):
        raise WorkbenchError(
            WorkbenchCode.REVISION_CONFLICT, detail="模型配置已变化，请重新核对接收方。"
        )
    if _worker_active(_root(sid, record)):
        raise WorkbenchError(WorkbenchCode.JOB_BUSY)
    _bind_unsettled_receipts(sid, record, state)
    if all(
        state["results"].get(f["figure_id"], {}).get("unknown_delivery")
        or state["results"].get(f["figure_id"], {}).get("finished")
        for f in state["figures"]
    ):
        state.update(state="paused", stop_reason="delivery_unconfirmed")
        _save(sid, record, state)
        raise WorkbenchError(
            WorkbenchCode.INVALID_INPUT, detail="剩余图区的送达情况均待核实，本次不会追加额度。"
        )
    # A fresh, strictly capped owner cannot change a shared upload's allowance.
    # The same material/request ID always identifies the same ledger after a crash.
    key = "tf_" + digest([sid, record["material_id"], record["sha256"], rid])[:32]
    owner = BudgetLedger.open(
        sid,
        key,
        metadata={"teaching_figure_authorization": proof},
        default_calls=calls,
        default_input_tokens=8192 * calls,
        default_output_tokens=1024 * calls,
        default_single_output=1024,
        default_concurrency=1,
    )
    grant = owner.read()
    if (
        grant["metadata"].get("teaching_figure_authorization") != proof
        or grant["budget"]["max_wire_calls"] != calls
    ):
        raise WorkbenchError(WorkbenchCode.IDEMPOTENCY_CONFLICT)
    previous = state["ledger_id"]
    log = state.setdefault("supplements", [])
    log.append(
        {
            "request_id": rid,
            "proof": proof,
            "previous_ledger_id": previous,
            "ledger_id": key,
            "recipients": view["supplement_offer"]["recipients"],
            "budget": grant["budget"],
            "model_stamp": request["model_stamp"],
        }
    )
    state.update(
        state="queued",
        queued_at=time.time(),
        cancel_requested=False,
        enabled=True,
        ledger_id=key,
        models=refs,
        model_ref=refs.get("vision"),
        stop_reason="",
    )
    _save(sid, record, state)
    return record
