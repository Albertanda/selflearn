"""Immutable lesson extraction generations with separate, digest-bound reviews.

All public reads are projections: no migration, publication or model invocation.
The shared state is replaced atomically; publication uses its own durable journal
to couple this pointer to prepared material bytes and the material catalog.
"""
from __future__ import annotations

from copy import deepcopy
import hashlib
import json
from typing import Any

from deeptutor.subjects import json_store, lessons, store, subject_operations
from deeptutor.subjects.workbench_contracts import new_revision, require_revision, require_uuid4, utc_now
from deeptutor.subjects.workbench_errors import WorkbenchCode, WorkbenchError

NAME = "lesson_signals.json"
KINDS = frozenset({"emphasis", "explicit_exam", "possible_exam", "past_exam_recollection", "excluded_exam"})
STATES = frozenset({"working", "partial", "complete", "empty", "failed", "stale"})
REVIEWS = frozenset({"proposed", "confirmed", "rejected"})


def digest(value: Any) -> str:
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode()).hexdigest()


def state_path(sid):
    return store.subject_data_path(sid, NAME)


def _empty(sid):
    return {"schema_version": 1, "subject_id": sid, "revision": "lsig0_" + digest(sid)[:24],
            "lessons": {}, "reviews": {}, "requests": {}}


def _read_state(sid):
    path = state_path(sid)
    from deeptutor.subjects import lesson_signal_publication
    pending, committed = lesson_signal_publication.committed_state_text(sid)
    text = committed if pending else json_store._read_text(path)
    if text is None:
        return _empty(sid)
    state = json_store._strict_loads(text, source=path)
    if (not isinstance(state, dict) or state.get("schema_version") != 1 or state.get("subject_id") != sid
            or not isinstance(state.get("revision"), str)
            or any(not isinstance(state.get(k), dict) for k in ("lessons", "reviews", "requests"))):
        raise json_store.corrupt_error(NAME, "课时重点状态损坏，请检查备份后重试。")
    return state


def _entry(state, lid):
    return state["lessons"].setdefault(lid, {"generations": {}, "working_generation_id": None,
        "current_generation_id": None, "publications": {}, "active_publication_id": None,
        "publication_error": None})


def _write(sid, state):
    state["revision"] = new_revision("lsig_", state)
    json_store.atomic_write_object(state_path(sid), state)


def _recover(sid):
    from deeptutor.subjects import lesson_signal_publication
    lesson_signal_publication.recover_transaction(sid)


def snapshot_current(sid, snapshot):
    from deeptutor.subjects import lesson_emphasis
    return lesson_emphasis.current(sid, snapshot)


def _normalize_signal(lid, signal, member_order=None):
    kind = signal.get("signal_kind")
    if kind not in KINDS:
        raise WorkbenchError(WorkbenchCode.INVALID_INPUT, detail="课堂重点类别无效，请重新提取。")
    topic, description = signal.get("topic"), signal.get("description")
    if not isinstance(topic, str) or not topic.strip() or not isinstance(description, str) or not description.strip():
        raise WorkbenchError(WorkbenchCode.INVALID_INPUT, detail="课堂重点缺少主题或概括。")
    term, year = signal.get("term"), signal.get("exam_year")
    if term is not None and not isinstance(term, str):
        raise WorkbenchError(WorkbenchCode.INVALID_INPUT)
    if year is not None and (type(year) is not int or not 1000 <= year <= 9999):
        raise WorkbenchError(WorkbenchCode.INVALID_INPUT)
    refs = signal.get("evidence")
    if not isinstance(refs, list) or not refs:
        raise WorkbenchError(WorkbenchCode.INVALID_INPUT, detail="课堂重点没有可核对的原文出处。")
    evidence = []
    fields = {"lesson_id", "lecture_id", "source_kind", "raw_revision", "clean_revision", "source_revision",
              "block_id", "quote", "char_range", "time_range", "recording_name_at_extraction", "speaker_verified"}
    for source in refs:
        if (not isinstance(source, dict) or source.get("lesson_id") != lid
                or not source.get("lecture_id") or not source.get("block_id")
                or not isinstance(source.get("quote"), str) or not source["quote"].strip()
                or source.get("source_kind") not in {"raw", "clean"}):
            raise WorkbenchError(WorkbenchCode.INVALID_INPUT, detail="课堂重点出处无效，请重新提取。")
        row = {k: deepcopy(source.get(k)) for k in fields}
        row["speaker_verified"] = False
        evidence.append(row)
    order = member_order or {}
    evidence = sorted({digest(row): row for row in evidence}.values(), key=lambda row: (
        order.get(row["lecture_id"], 0), (row.get("char_range") or {}).get("start", 0), row["block_id"], row["quote"]))
    statement = {"topic": topic.strip(), "description": description.strip(), "signal_kind": kind,
                 "term": term, "exam_year": year}
    sd, ed = digest(statement), digest(evidence)
    return {**statement, "signal_id": "lsigitem_" + digest([lid, sd, ed])[:32], "lesson_id": lid,
            "statement_digest": sd, "evidence_digest": ed, "evidence": evidence}


def record_generation(sid, lesson_id, *, snapshot, job_id, signals, coverage, state):
    if state not in STATES or not isinstance(signals, list):
        raise WorkbenchError(WorkbenchCode.INVALID_INPUT)
    if snapshot.get("lesson_id") != lesson_id:
        raise WorkbenchError(WorkbenchCode.INVALID_INPUT)
    # Never merge merely by topic. Exact statements and complete evidence are
    # deduplicated; different years, denials and sources remain independent.
    member_order = {member["lecture_id"]: member["order"] for member in snapshot.get("members", [])}
    items = [_normalize_signal(lesson_id, item, member_order) for item in signals]
    # Persistence rechecks the frozen evidence boundary instead of trusting a
    # caller to have retained the correct recording namespace after parsing.
    from deeptutor.subjects import lesson_emphasis
    sources = {}
    for member in snapshot.get("members", []):
        for block in member.get("blocks", []):
            key = lesson_emphasis.unscoped_block_id(block["id"])
            sources[key] = (member, block)
    for item in items:
        for ref in item["evidence"]:
            key = (ref["lecture_id"], ref["raw_revision"], ref.get("clean_revision") or None, ref["block_id"])
            source = sources.get(key)
            if source is None or ref["quote"] not in source[1]["text"] or ref["source_kind"] != source[0]["source_kind"] or ref["source_revision"] != source[0]["source_revision"]:
                raise WorkbenchError(WorkbenchCode.INVALID_MODEL_OUTPUT, detail="课堂重点引用了本次范围以外的内容，未保存该结果。")
            block = source[1]
            position, base = ref.get("char_range"), block.get("char_range")
            if position is not None:
                valid = bool(base and position.get("unit") == "codepoint" and position.get("scope") == "source_text"
                    and type(position.get("start")) is int and type(position.get("end")) is int
                    and base["start"] <= position["start"] <= position["end"] <= base["end"]
                    and block["text"][position["start"] - base["start"]:position["end"] - base["start"]] == ref["quote"])
                if not valid:
                    raise WorkbenchError(WorkbenchCode.INVALID_MODEL_OUTPUT, detail="课堂重点的原文位置与引用不一致，未保存该结果。")
            if ref.get("time_range") != block.get("time_range"):
                raise WorkbenchError(WorkbenchCode.INVALID_MODEL_OUTPUT, detail="课堂重点的录音时间缺少原始证据，未保存该结果。")
    items = list({item["signal_id"]: item for item in items}.values())
    frozen = deepcopy(snapshot)
    snapshot_hash = frozen.get("snapshot_hash") or frozen.get("signature") or digest(frozen)
    gid = "lgen_" + digest([lesson_id, job_id, snapshot_hash, items, coverage, state])[:32]
    generation = {"generation_id": gid, "lesson_id": lesson_id, "snapshot_hash": snapshot_hash,
                  "snapshot": frozen, "job_id": job_id, "coverage": deepcopy(coverage), "state": state,
                  "signals": [{**item, "generation_id": gid} for item in items], "created_at": utc_now()}
    with subject_operations.acquire_activity(sid, kind="lesson-generation"):
        with json_store.json_transaction(store.subject_dir(sid)):
            _recover(sid)
            current_state = _read_state(sid)
            entry = _entry(current_state, lesson_id)
            if gid in entry["generations"]:
                return deepcopy(entry["generations"][gid])
            entry["generations"][gid] = generation
            entry["working_generation_id"] = gid
            if state in {"complete", "empty"} and snapshot_current(sid, frozen):
                entry["current_generation_id"] = gid
            _write(sid, current_state)
    return deepcopy(generation)


def get_generation(sid, lesson_id, generation_id=None):
    state = _read_state(sid)
    entry = _entry(state, lesson_id)
    gid = generation_id or entry["current_generation_id"] or entry["working_generation_id"]
    if gid is None:
        return None
    generation = entry["generations"].get(gid)
    if generation is None:
        raise WorkbenchError(WorkbenchCode.INVALID_INPUT, detail="这次提取记录已不可用，请刷新课时。")
    return deepcopy(generation)


def project_signals(sid, generation, state=None):
    state = state or _read_state(sid)
    current = snapshot_current(sid, generation["snapshot"])
    validity = "current" if current else "stale"
    if not current:
        from deeptutor.subjects import lectures
        live_ids = {row["lecture_id"] for row in (lectures._read_state(sid) or {}).get("lectures", [])}
        if any(member["lecture_id"] not in live_ids for member in generation["snapshot"].get("members", [])):
            validity = "source_deleted"
    out = []
    for signal in generation["signals"]:
        review = state["reviews"].get(signal["signal_id"])
        matched = review and review["statement_digest"] == signal["statement_digest"] and review["evidence_digest"] == signal["evidence_digest"]
        out.append({**deepcopy(signal), "review_state": review["state"] if matched else "proposed",
                    "review_revision": review["review_revision"] if matched else None,
                    "review_digest": digest(review) if matched else None,
                    "validity": validity})
    return out


def review_set_digest(items):
    return digest(sorted([[row["signal_id"], row["statement_digest"], row["evidence_digest"],
                          row["review_state"], row.get("review_revision")] for row in items]))


def public_generation(sid, generation):
    if generation is None:
        return None
    current = snapshot_current(sid, generation["snapshot"])
    return {k: deepcopy(generation[k]) for k in ("generation_id", "lesson_id", "snapshot_hash", "job_id", "coverage", "state", "created_at")} | {"current": current}


def get_signals(sid, lesson_id, generation_id=None):
    lessons.get_lesson_detail(sid, lesson_id)
    state = _read_state(sid)
    entry = _entry(state, lesson_id)
    generation = get_generation(sid, lesson_id, generation_id)
    items = project_signals(sid, generation, state) if generation else []
    current = snapshot_current(sid, generation["snapshot"]) if generation else True
    visible_state = generation["state"] if generation else "empty"
    if generation and visible_state in {"complete", "empty"} and not any(i["review_state"] != "rejected" for i in items):
        visible_state = "empty"
    return {"items": items, "revision": state["revision"], "review_set_digest": review_set_digest(items),
            "generation_id": generation["generation_id"] if generation else None,
            "working_generation_id": entry["working_generation_id"], "state": visible_state if current else "stale",
            "current": current}


def review_signal(sid, lesson_id, signal_id, *, request_id, expected_revision, state,
                  generation_id=None, expected_statement_digest=None, expected_evidence_digest=None):
    request_id = require_uuid4(request_id)
    require_revision(expected_revision)
    if state not in REVIEWS:
        raise WorkbenchError(WorkbenchCode.INVALID_INPUT, detail="请选择待核对、确认或拒绝。")
    signature = digest(["review", lesson_id, signal_id, expected_revision, state, generation_id,
                        expected_statement_digest, expected_evidence_digest])
    with subject_operations.acquire_activity(sid, kind="lesson-review"):
        with json_store.json_transaction(store.subject_dir(sid)):
            _recover(sid)
            saved = _read_state(sid)
            prior = saved["requests"].get(request_id)
            if prior:
                if prior["digest"] != signature:
                    raise WorkbenchError(WorkbenchCode.IDEMPOTENCY_CONFLICT)
                return deepcopy(prior["result"])
            if saved["revision"] != expected_revision:
                raise WorkbenchError(WorkbenchCode.REVISION_CONFLICT)
            generation = get_generation(sid, lesson_id, generation_id)
            item = next((r for r in (generation or {}).get("signals", []) if r["signal_id"] == signal_id), None)
            if item is None:
                raise WorkbenchError(WorkbenchCode.INVALID_INPUT, detail="重点已变化，请刷新后重新核对。")
            if ((expected_statement_digest and expected_statement_digest != item["statement_digest"])
                    or (expected_evidence_digest and expected_evidence_digest != item["evidence_digest"])):
                raise WorkbenchError(WorkbenchCode.REVISION_CONFLICT)
            saved["reviews"][signal_id] = {"signal_id": signal_id, "statement_digest": item["statement_digest"],
                "evidence_digest": item["evidence_digest"], "review_revision": new_revision("lsrev_", [signal_id, state]),
                "state": state, "reviewed_generation_id": generation["generation_id"], "updated_at": utc_now()}
            # Keep the idempotent review receipt together with the review. The
            # independent publication may fail and is retried without inference.
            saved["revision"] = new_revision("lsig_", saved)
            items = project_signals(sid, generation, saved)
            result = {"items": items, "revision": saved["revision"], "review_set_digest": review_set_digest(items),
                "generation_id": generation["generation_id"], "working_generation_id": _entry(saved, lesson_id)["working_generation_id"],
                "state": "empty" if not any(i["review_state"] != "rejected" for i in items) else generation["state"],
                "current": snapshot_current(sid, generation["snapshot"])}
            saved["requests"][request_id] = {"digest": signature, "result": result}
            json_store.atomic_write_object(state_path(sid), saved)
    from deeptutor.subjects import lesson_signal_publication
    publication = lesson_signal_publication.republish_after_review(sid, lesson_id, generation["generation_id"])
    result = {**get_signals(sid, lesson_id, generation["generation_id"]), "publication": publication}
    with json_store.json_transaction(store.subject_dir(sid)):
        saved = _read_state(sid)
        saved["requests"][request_id]["result"] = result
        # Enriching a receipt changes no source/review/publication version.
        json_store.atomic_write_object(state_path(sid), saved)
    return result


def export_projection(sid):
    state = _read_state(sid)
    result = {"schema_version": 1, "lessons": [], "reviews": deepcopy(list(state["reviews"].values()))}
    for lid, entry in state["lessons"].items():
        result["lessons"].append({"lesson_id": lid, "working_generation_id": entry["working_generation_id"],
            "current_generation_id": entry["current_generation_id"], "active_publication_id": entry["active_publication_id"],
            "generations": [{**public_generation(sid, g), "signals": project_signals(sid, g, state)} for g in entry["generations"].values()],
            "publications": [{k: deepcopy(v) for k, v in pub.items() if k not in {"body_path", "provenance_path"}}
                             for pub in entry["publications"].values()]})
    return result
