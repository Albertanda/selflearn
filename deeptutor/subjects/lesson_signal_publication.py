"""Prepare managed lesson-highlight materials, with durable publication recovery.

No parser, model, embedder or index worker is invoked here. Immutable body and
provenance versions preserve history. A small redo/undo journal couples both
current text copies, manifest, catalog and the active publication pointer.
An unfinished transaction is unavailable to indexing and is recovered only by
an explicit write/retry; GET never repairs files.
"""
from __future__ import annotations

from copy import deepcopy
import hashlib
import json
from pathlib import Path

from deeptutor.services.file_io import atomic_write_text
from deeptutor.subjects import json_store, lesson_signals as signals, lessons, material_catalog, material_manifest, store, subject_operations, uploads
from deeptutor.subjects.workbench_contracts import new_revision, require_revision, require_uuid4, utc_now
from deeptutor.subjects.workbench_errors import WorkbenchCode, WorkbenchError
from deeptutor.subjects.errors import ErrorCode, SubjectOperationError

JOURNAL = "lesson_signal_publication_transaction.json"
VERSION = "lesson-signals-prepared-v1"
LABELS = {"emphasis": "课堂强调", "explicit_exam": "明确考试提醒", "possible_exam": "可能涉及考试",
          "past_exam_recollection": "往年考试回顾", "excluded_exam": "明确不考"}


def _json(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, indent=2) + "\n"


def _sha(text):
    return hashlib.sha256(text.encode()).hexdigest()


def _journal_path(sid):
    return store.subject_data_path(sid, JOURNAL)


def _read_journal(sid):
    path = _journal_path(sid)
    text = json_store._read_text(path)
    if text is None:
        return None
    value = json_store._strict_loads(text, source=path)
    if not isinstance(value, dict) or value.get("subject_id") != sid or value.get("schema_version") != 1 or not isinstance(value.get("files"), list):
        raise json_store.corrupt_error(JOURNAL, "课堂重点发布事务损坏。")
    return value


def pending_transaction(sid):
    return _read_journal(sid) is not None


def committed_state_text(sid):
    """Project the last committed pointer during a partially installed write."""
    journal = _read_journal(sid)
    if journal is None:
        return False, None
    key = "after" if journal.get("committed") else "before"
    for row in journal["files"]:
        if row["path"] == signals.NAME:
            return True, row[key]
    return False, None


def _target(sid, relative):
    if not isinstance(relative, str) or Path(relative).is_absolute() or ".." in Path(relative).parts:
        raise WorkbenchError(WorkbenchCode.INVALID_INPUT)
    root = store.subject_dir(sid)
    return json_store.confined(root, root / relative)


def _install(sid, relative, text):
    path = _target(sid, relative)
    # Read first to enforce the strict regular-file/no-symlink boundary.
    json_store._read_text(path)
    if text is None:
        path.unlink(missing_ok=True)
    else:
        json_store.make_directory(path.parent)
        atomic_write_text(path, text)


def recover_transaction(sid):
    """Caller holds the subject lock. Reject intervening writes, never clobber."""
    journal = _read_journal(sid)
    if journal is None:
        return False
    use = "after" if journal.get("committed") else "before"
    for row in journal["files"]:
        current = json_store._read_text(_target(sid, row["path"]))
        if current not in (row["before"], row["after"]):
            raise WorkbenchError(WorkbenchCode.REVISION_CONFLICT,
                detail="课堂重点保存中断后相关资料又被修改，已停止恢复以保留修改；请核对资料后重试。")
    for row in journal["files"]:
        _install(sid, row["path"], row[use])
    _journal_path(sid).unlink()
    return True


def _commit_files(sid, files):
    root = store.subject_dir(sid)
    journal = {"schema_version": 1, "subject_id": sid, "committed": False, "files": []}
    for path, after in files:
        relative = str(Path(path).relative_to(root))
        before = json_store._read_text(_target(sid, relative))
        if before != after:
            journal["files"].append({"path": relative, "before": before, "after": after})
    json_store.atomic_write_object(_journal_path(sid), journal)
    try:
        for row in journal["files"]:
            _install(sid, row["path"], row["after"])
        journal["committed"] = True
        json_store.atomic_write_object(_journal_path(sid), journal)
        _journal_path(sid).unlink()
    except BaseException:
        # SIGKILL cannot execute this branch; its durable journal is consumed
        # by the next explicit write. Ordinary exceptions restore immediately.
        recover_transaction(sid)
        raise


def _filename(lid):
    return "lesson_" + signals.digest(lid)[:32] + ".md"


def _body(sid, lid, generation, items, status):
    from deeptutor.subjects import lesson_emphasis

    source_blocks = {lesson_emphasis.unscoped_block_id(block["id"]): block
        for member in generation["snapshot"].get("members", []) for block in member.get("blocks", [])}
    lesson = lessons.get_lesson_detail(sid, lid)["lesson"]
    title = lesson["title"] + " · 课堂重点与考试提醒"
    prefix = f"# {title}\n\n覆盖状态：{'部分内容' if status == 'partial' else '全部所选内容'}。\n\n内容来自课堂转写；说话人身份未经核验，考试提醒须自行核对。"
    chunks = [prefix]
    blocks = [{"id": "lsh_" + signals.digest(lid)[:20], "text": prefix, "section": title,
               "signal_id": None, "evidence": [], "char_start": 0, "char_end": len(prefix)}]
    position = len(prefix)
    for item in items:
        if item["review_state"] == "rejected":
            continue
        review = "已确认" if item["review_state"] == "confirmed" else "待核对"
        lines = [f"## {LABELS[item['signal_kind']]} · {item['topic']}",
                 f"审核：{review}", f"概括（非逐字原话）：{item['description']}"]
        if item.get("term") is not None:
            lines.append(f"适用学期：{item['term']}")
        if item.get("exam_year") is not None:
            lines.append(f"提及考试年份：{item['exam_year']}")
        for ref in item["evidence"]:
            name = ref.get("recording_name_at_extraction") or ref["lecture_id"]
            timing = ref.get("time_range")
            stamp = (f"{timing['start_ms'] / 1000:g}–{timing['end_ms'] / 1000:g} 秒（{timing.get('accuracy', 'chunk')}）"
                     if timing else "无可靠时间定位")
            # Preserve the exact codepoint sequence, including multiline math,
            # so material-block anchors can map back without guessed offsets.
            lines += [f"出处：{lesson['title']} / {name} / {stamp}", "原话：\n\n" + ref["quote"]]
            source = source_blocks.get((ref["lecture_id"], ref["raw_revision"], ref.get("clean_revision") or None, ref["block_id"]))
            if source and ref["quote"] in source["text"]:
                lo = source["text"].index(ref["quote"])
                context = source["text"][max(0, lo - 240):min(len(source["text"]), lo + len(ref["quote"]) + 240)]
                if context != ref["quote"]:
                    lines.append("邻近上下文（辅助理解，不代表新增考试结论）：\n\n" + context)
        text = "\n\n".join(lines)
        position += 2
        blocks.append({"id": "lsb_" + signals.digest(item["signal_id"])[:24], "text": text,
                       "section": item["topic"], "signal_id": item["signal_id"],
                       "evidence": deepcopy(item["evidence"]), "char_start": position, "char_end": position + len(text)})
        chunks.append(text)
        position += len(text)
    return "\n\n".join(chunks), blocks, title


def _safe_publication(sid, lid, publication, state=None, *, check_material=True):
    if publication is None:
        return None
    state = state or signals._read_state(sid)
    entry = signals._entry(state, lid)
    generation = entry["generations"].get(publication["generation_id"])
    items = signals.project_signals(sid, generation, state) if generation else []
    current = bool(generation and signals.snapshot_current(sid, generation["snapshot"])
        and signals.review_set_digest(items) == publication["review_set_digest"] and not pending_transaction(sid))
    latest_id = entry["current_generation_id"]
    if latest_id and latest_id != publication["generation_id"] and latest_id != publication.get("current_generation_id_at_publish"):
        latest = entry["generations"].get(latest_id)
        if latest and not any(row["review_state"] != "rejected" for row in signals.project_signals(sid, latest, state)):
            # An authoritative empty extraction withdraws prior highlights even
            # if saving its material update failed and needs an explicit retry.
            current = False
    if check_material and publication.get("material_id") and entry["active_publication_id"] == publication["publication_id"]:
        rows, _, _ = material_catalog.effective_materials(sid, include_deleted=True)
        row = next((r for r in rows if r["material_id"] == publication["material_id"]), None)
        current = current and bool(row and not row.get("deleted") and row.get("publication_id") == publication["publication_id"])
    result = {key: deepcopy(value) for key, value in publication.items() if key not in {"body_path", "provenance_path"}}
    return {**result, "current": current, "validity": "current" if current else "stale"}


def _retry_target(sid, entry, state):
    intent = entry.get("publication_retry_intent")
    if not intent:
        return None
    generation = entry["generations"].get(intent["generation_id"])
    current = bool(generation and generation["snapshot_hash"] == intent["snapshot_hash"]
        and entry["active_publication_id"] == intent["expected_active_publication_id"]
        and entry["current_generation_id"] == intent["current_generation_id"]
        and signals.snapshot_current(sid, generation["snapshot"])
        and signals.review_set_digest(signals.project_signals(sid, generation, state)) == intent["review_set_digest"])
    return {"generation_id": intent["generation_id"], "review_set_digest": intent["review_set_digest"], "current": current}


def get_publication(sid, lesson_id):
    lessons.get_lesson_detail(sid, lesson_id)
    state = signals._read_state(sid)
    entry = signals._entry(state, lesson_id)
    active = entry["publications"].get(entry["active_publication_id"])
    working = entry["generations"].get(entry["working_generation_id"])
    chosen = working or entry["generations"].get(entry["current_generation_id"])
    items = signals.project_signals(sid, chosen, state) if chosen else []
    error = deepcopy(entry["publication_error"])
    retry_target = _retry_target(sid, entry, state)
    if pending_transaction(sid):
        error = {"code": "publication_interrupted", "message": "课堂重点保存中断，请重试保存；不会重新调用提取模型。", "retryable": True}
    elif retry_target and error is None:
        error = {"code": "publication_interrupted", "message": "课堂重点尚未保存完成，请重试保存；不会重新调用提取模型。", "retryable": True}
    if error and retry_target:
        error["generation_id"] = retry_target["generation_id"]
    return {"revision": state["revision"], "active_publication": _safe_publication(sid, lesson_id, active, state),
            "working_generation": signals.public_generation(sid, working), "publication_error": error,
            "retry_target": retry_target,
            "review_set_digest": signals.review_set_digest(items),
            "history": [_safe_publication(sid, lesson_id, item, state) for item in entry["publications"].values()]}


def _publish(sid, lid, gid, *, request_id, expected_revision, expected_review_set_digest,
             accept_partial, expected_active_publication_id, confirm_replace_active, review_republish=False, retry=False):
    signature = signals.digest(["publish", lid, gid, expected_revision, expected_review_set_digest,
                                accept_partial, expected_active_publication_id, confirm_replace_active, review_republish])
    if retry:
        signature = signals.digest(["retry", lid, gid, expected_revision, expected_review_set_digest])
    if request_id is not None:
        request_id = require_uuid4(request_id)
    state = signals._read_state(sid)
    entry = signals._entry(state, lid)
    if request_id and request_id in state["requests"]:
        receipt = state["requests"][request_id]
        if receipt["digest"] != signature:
            raise WorkbenchError(WorkbenchCode.IDEMPOTENCY_CONFLICT)
        return deepcopy(receipt["result"])
    if expected_revision is not None and state["revision"] != require_revision(expected_revision):
        raise WorkbenchError(WorkbenchCode.REVISION_CONFLICT)
    if retry:
        target = _retry_target(sid, entry, state)
        intent = entry.get("publication_retry_intent")
        if target is None:
            # A completed request may be repeated safely, but this path grants
            # no partial acceptance and may never switch the active material.
            active = entry["publications"].get(entry["active_publication_id"])
            if active and active["generation_id"] == gid and active["review_set_digest"] == expected_review_set_digest:
                response = get_publication(sid, lid)
                state["requests"][request_id] = {"digest": signature, "result": response}
                json_store.atomic_write_object(signals.state_path(sid), state)
                return response
            raise WorkbenchError(WorkbenchCode.INVALID_INPUT, detail="没有待重试的保存操作，请刷新课时后重试。")
        if gid != target["generation_id"] or expected_review_set_digest != target["review_set_digest"] or not target["current"]:
            raise WorkbenchError(WorkbenchCode.REVISION_CONFLICT, detail="待保存的重点、审核或当前资料已变化，请刷新课时后重新操作。")
        accept_partial = intent["accept_partial"]
        expected_active_publication_id = intent["expected_active_publication_id"]
        confirm_replace_active = intent["confirm_replace_active"]
        review_republish = intent["review_republish"]
    generation = entry["generations"].get(gid)
    if generation is None:
        raise WorkbenchError(WorkbenchCode.INVALID_INPUT, detail="找不到本次提取结果，请刷新课时。")
    if not signals.snapshot_current(sid, generation["snapshot"]):
        raise WorkbenchError(WorkbenchCode.SOURCE_CHANGED, detail="录音内容或课时成员已变化，请重新提取后保存。")
    items = signals.project_signals(sid, generation, state)
    review_digest = signals.review_set_digest(items)
    if expected_review_set_digest is not None and expected_review_set_digest != review_digest:
        raise WorkbenchError(WorkbenchCode.REVISION_CONFLICT)
    if generation["state"] == "partial":
        if not accept_partial:
            return get_publication(sid, lid)
        if expected_review_set_digest is None or expected_active_publication_id != entry["active_publication_id"]:
            raise WorkbenchError(WorkbenchCode.REVISION_CONFLICT)
        if entry["active_publication_id"] is not None and confirm_replace_active is not True:
            raise WorkbenchError(WorkbenchCode.INVALID_INPUT, detail="当前已有已发布资料；请明确确认切换为部分结果，原版本会保留。")
    elif generation["state"] not in {"complete", "empty"}:
        raise WorkbenchError(WorkbenchCode.INVALID_INPUT, detail="本次提取尚无可保存的有效结果。")
    elif gid != entry["current_generation_id"] and not (review_republish and
            entry["publications"].get(entry["active_publication_id"], {}).get("generation_id") == gid):
        raise WorkbenchError(WorkbenchCode.SOURCE_CHANGED, detail="已有更新的完整提取结果，请刷新后保存。")
    visible = [row for row in items if row["review_state"] != "rejected"]
    status = "empty" if not visible else ("partial" if generation["state"] == "partial" else "complete")
    pid = "lpub_" + signals.digest([gid, generation["snapshot_hash"], review_digest, status])[:32]
    if entry["active_publication_id"] == pid:
        if entry.get("publication_retry_intent") or entry["publication_error"]:
            entry["publication_retry_intent"] = None
            entry["publication_error"] = None
            signals._write(sid, state)
        response = get_publication(sid, lid)
        if request_id:
            state["requests"][request_id] = {"digest": signature, "result": response}
            json_store.atomic_write_object(signals.state_path(sid), state)
        return response
    # Persist the already validated intent BEFORE storage/KB checks and the
    # multi-file journal. A crash or rollback must retain the original target
    # and its exact partial-replacement permission, never infer them on retry.
    entry["publication_retry_intent"] = {"generation_id": gid, "snapshot_hash": generation["snapshot_hash"],
        "review_set_digest": review_digest, "expected_active_publication_id": entry["active_publication_id"],
        "current_generation_id": entry["current_generation_id"], "accept_partial": bool(accept_partial),
        "confirm_replace_active": bool(confirm_replace_active), "review_republish": bool(review_republish)}
    entry["publication_error"] = None
    signals._write(sid, state)
    filename = _filename(lid)
    mid = material_catalog.material_id_for(sid, "lecture", filename)
    body, blocks, display = _body(sid, lid, generation, visible, status) if visible else ("", [], lessons.get_lesson_detail(sid, lid)["lesson"]["title"] + " · 课堂重点与考试提醒")
    provenance = {"schema_version": 1, "representation": "lecture_signals", "lesson_id": lid,
        "publication_id": pid, "generation_id": gid, "snapshot_hash": generation["snapshot_hash"],
        "review_set_digest": review_digest, "coverage": deepcopy(generation["coverage"]),
        "signals": visible, "blocks": blocks, "text_sha256": _sha(body)}
    provenance_revision = "lsprov_" + signals.digest(provenance)[:24]
    content_revision = "lstext_" + signals.digest([_sha(body), pid])[:24]
    version_dir = store.subject_dir(sid) / "lesson_signal_versions" / pid
    body_path, provenance_path = version_dir / "body.md", version_dir / "provenance.json"
    rows, _, _ = material_catalog.effective_materials(sid, include_deleted=True)
    rows = deepcopy(rows)
    existing = next((r for r in rows if r["material_id"] == mid), None)
    if existing is not None and (existing.get("representation") != "lecture_signals" or existing.get("lesson_id") != lid):
        raise WorkbenchError(WorkbenchCode.REVISION_CONFLICT)
    now = utc_now()
    publication = {"publication_id": pid, "generation_id": gid, "snapshot_hash": generation["snapshot_hash"],
        "review_set_digest": review_digest, "lesson_id": lid, "material_id": mid if visible or existing else None,
        "content_revision": content_revision, "provenance_revision": provenance_revision,
        "coverage": deepcopy(generation["coverage"]), "status": status, "publication_error": None,
        "display_name": display, "created_at": now,
        "current_generation_id_at_publish": entry["current_generation_id"],
        "body_path": str(body_path.relative_to(store.subject_dir(sid))),
        "provenance_path": str(provenance_path.relative_to(store.subject_dir(sid)))}
    files = [(body_path, body), (provenance_path, _json(provenance))]
    if visible or existing:
        kb_dir, raw_dir = uploads.kb_paths(sid, uploads.LECTURE_NOTES_KB)
        uploads.assert_kb_not_busy(kb_dir)
        storage = uploads.materials_path(sid, uploads.LECTURE_NOTES_TYPE) / filename
        raw = raw_dir / filename
        row = {**(existing or {}), "material_id": mid, "subject_id": sid,
            "revision": "matrev_" + signals.digest([pid, content_revision, provenance_revision])[:24],
            "filename": filename, "display_name": display, "kind": "lecture", "representation": "lecture_signals",
            "sha256": _sha(body), "size_bytes": len(body.encode()), "mime_type": "text/markdown",
            "kb_name": uploads.LECTURE_NOTES_KB, "lesson_id": lid, "lecture_id": None, "origin_material_id": None,
            "publication_id": pid, "content_revision": content_revision, "provenance_revision": provenance_revision,
            "snapshot_hash": generation["snapshot_hash"], "coverage": deepcopy(generation["coverage"]),
            "publication_status": status, "managed": True,
            "index_state": "empty" if not visible else ("stale" if existing and existing.get("index_state") in {"indexed", "stale", "indexing", "queued"} else "not_indexed"),
            "active_job_id": None, "deleted": False, "exam_year": None, "term": None,
            "created_at": (existing or {}).get("created_at") or now, "updated_at": now,
            "storage_path": str(storage.relative_to(store.subject_dir(sid))),
            "raw_path": str(raw.relative_to(store.subject_dir(sid))), "request_id": request_id or "",
            "lesson_signal_projection": {"publication_id": pid, "content_revision": content_revision, "provenance_revision": provenance_revision}}
        rows = [r for r in rows if r["material_id"] != mid] + [row]
        catalog = {"schema_version": 1, "revision": new_revision("cat_", rows), "materials": rows}
        material_catalog._validate_catalog(catalog, subject_id=sid)
        raw_files = material_manifest.source_files(raw_dir) if raw_dir.exists() else []
        raw_files = [r for r in raw_files if r["path"] != filename]
        if visible:
            raw_files.append({"path": filename, "size": len(body.encode()), "sha256": _sha(body)})
        manifest = material_manifest.build_manifest(subject_id=sid, kb_name=uploads.LECTURE_NOTES_KB, files=sorted(raw_files, key=lambda r: r["path"]))
        knowledge = store.load_knowledge_records(sid)
        record = next((r for r in knowledge if r["kb_name"] == uploads.LECTURE_NOTES_KB), None)
        if record is None:
            knowledge.append({"kb_name": uploads.LECTURE_NOTES_KB, "type": "lecture", "documents": len(raw_files), "kb_id": store.new_kb_id(), "created_at": now})
        else:
            record["documents"] = len(raw_files)
        files += [(storage, body if visible else None), (raw, body if visible else None),
                  (material_manifest.manifest_path(kb_dir), _json(manifest)),
                  (store.subject_data_path(sid, "knowledge.json"), _json(knowledge)),
                  (material_catalog.catalog_path(sid), _json(catalog))]
    entry["publications"][pid] = publication
    entry["active_publication_id"] = pid
    entry["publication_error"] = None
    entry["publication_retry_intent"] = None
    state["revision"] = new_revision("lsig_", state)
    response = {"revision": state["revision"], "active_publication": _safe_publication(sid, lid, publication, state, check_material=False),
        "working_generation": signals.public_generation(sid, entry["generations"].get(entry["working_generation_id"])),
        "publication_error": None, "retry_target": None, "review_set_digest": review_digest,
        "history": [_safe_publication(sid, lid, item, state, check_material=False) for item in entry["publications"].values()]}
    if request_id:
        state["requests"][request_id] = {"digest": signature, "result": response}
    files.append((signals.state_path(sid), _json(state)))
    _commit_files(sid, files)
    return response


def publish_generation(sid, lesson_id, generation_id, *, request_id=None, expected_revision=None,
                       expected_review_set_digest=None, accept_partial=False,
                       expected_active_publication_id=None, confirm_replace_active=False, _review_republish=False, _retry=False):
    with subject_operations.acquire_activity(sid, kind="lesson-signals-prepare-only"):
        with json_store.json_transaction(store.subject_dir(sid)):
            recover_transaction(sid)
            try:
                return _publish(sid, lesson_id, generation_id, request_id=request_id,
                    expected_revision=expected_revision, expected_review_set_digest=expected_review_set_digest,
                    accept_partial=accept_partial, expected_active_publication_id=expected_active_publication_id,
                    confirm_replace_active=confirm_replace_active, review_republish=_review_republish, retry=_retry)
            except Exception as exc:
                if isinstance(exc, WorkbenchError) and exc.code not in {WorkbenchCode.STORAGE_ERROR, WorkbenchCode.JOB_BUSY}:
                    raise
                if isinstance(exc, SubjectOperationError) and exc.code not in {ErrorCode.KB_BUSY, ErrorCode.STORAGE_IO}:
                    raise
                if pending_transaction(sid):
                    # Recovery itself failed or found a conflicting newer
                    # write. Do not modify files covered by its journal.
                    return get_publication(sid, lesson_id)
                state = signals._read_state(sid)
                entry = signals._entry(state, lesson_id)
                if not entry.get("publication_retry_intent"):
                    raise
                busy = getattr(exc, "code", None) in {ErrorCode.KB_BUSY, WorkbenchCode.JOB_BUSY}
                entry["publication_error"] = {"code": "publication_busy" if busy else "publication_failed", "message":
                    "重点已提取，但资料库正在处理其它任务，请稍后重试保存；不会再次调用模型。" if busy else
                    "重点已提取，但保存至资料失败。重试只保存，不会再次调用模型。", "retryable": True,
                    "generation_id": entry["publication_retry_intent"]["generation_id"]}
                signals._write(sid, state)
                return get_publication(sid, lesson_id)


def retry_publication(sid, lesson_id, *, request_id, expected_revision, generation_id=None, expected_review_set_digest=None):
    generation = signals.get_generation(sid, lesson_id, generation_id)
    if generation is None:
        raise WorkbenchError(WorkbenchCode.INVALID_INPUT, detail="尚无可保存的提取结果。")
    return publish_generation(sid, lesson_id, generation["generation_id"], request_id=request_id,
        expected_revision=expected_revision, expected_review_set_digest=expected_review_set_digest, _retry=True)


def republish_after_review(sid, lid, reviewed_generation_id):
    state = signals._read_state(sid)
    entry = signals._entry(state, lid)
    active = entry["publications"].get(entry["active_publication_id"])
    gid = reviewed_generation_id
    if gid is None or gid not in entry["generations"]:
        return get_publication(sid, lid)
    if active and active["generation_id"] != gid and (
            entry["current_generation_id"] != gid or active.get("current_generation_id_at_publish") == gid):
        # Reviewing a historical/working partial candidate is not permission to
        # replace the current document with that older or partial generation.
        return get_publication(sid, lid)
    generation = entry["generations"][gid]
    if not active and generation["state"] == "partial":
        return get_publication(sid, lid)
    if not signals.snapshot_current(sid, generation["snapshot"]):
        return get_publication(sid, lid)
    items = signals.project_signals(sid, generation, state)
    return publish_generation(sid, lid, gid, expected_review_set_digest=signals.review_set_digest(items),
        accept_partial=generation["state"] == "partial", expected_active_publication_id=entry["active_publication_id"],
        confirm_replace_active=True, _review_republish=True)


def material_view(sid, record):
    state = signals._read_state(sid)
    lid = record.get("lesson_id")
    entry = signals._entry(state, lid)
    pub = entry["publications"].get(record.get("publication_id"))
    view = _safe_publication(sid, lid, pub, state)
    current = bool(view and view["current"] and entry["active_publication_id"] == record.get("publication_id") and not record.get("deleted"))
    return {"status": (view or {}).get("status", "unavailable"), "current": current,
        "partial": bool(view and view["status"] == "partial"), "empty": bool(view and view["status"] == "empty"),
        "coverage": (view or {}).get("coverage"), "publication": view,
        "reason": None if current else "lesson_signals_changed"}


def is_current(sid, record):
    if record.get("representation") != "lecture_signals":
        return True
    try:
        view = material_view(sid, record)
        if not view["current"] or view["empty"] or record.get("content_revision") != (view["publication"] or {}).get("content_revision"):
            return False
        material_text(sid, record)
        for key in ("storage_path", "raw_path"):
            text = json_store._read_text(_target(sid, record[key]))
            if text is None or _sha(text) != record["sha256"]:
                return False
        return True
    except (WorkbenchError, KeyError, OSError):
        return False


def material_text(sid, record):
    state = signals._read_state(sid)
    entry = signals._entry(state, record.get("lesson_id"))
    pub = entry["publications"].get(record.get("publication_id"))
    if pub is None:
        raise WorkbenchError(WorkbenchCode.SOURCE_UNAVAILABLE)
    body = json_store._read_text(_target(sid, pub["body_path"]))
    raw = json_store._read_text(_target(sid, pub["provenance_path"]))
    if body is None or raw is None:
        raise WorkbenchError(WorkbenchCode.SOURCE_UNAVAILABLE)
    provenance = json_store._strict_loads(raw, source=pub["provenance_path"])
    if (provenance.get("publication_id") != pub["publication_id"] or provenance.get("text_sha256") != _sha(body)
            or record.get("sha256") != _sha(body)
            or "lsprov_" + signals.digest(provenance)[:24] != pub["provenance_revision"]
            or record.get("provenance_revision") != pub["provenance_revision"]):
        raise WorkbenchError(WorkbenchCode.SOURCE_CHANGED)
    return body, provenance


def index_projection(sid, record):
    body, provenance = material_text(sid, record)
    view = material_view(sid, record)
    current = is_current(sid, record)
    blocks = [{**deepcopy(row), "block_id": row["id"], "page": None, "slide": None, "type": "text"}
              for row in provenance["blocks"]]
    quality = "complete" if current and not view["partial"] else "needs_review"
    signature = signals.digest([record.get("publication_id"), record.get("content_revision"), record.get("provenance_revision"), current])
    return {"status": "available" if body else "unavailable", "blocks": blocks,
        "parser_signature": VERSION, "artifact_sha256": _sha(body), "source_file_sha256": record["sha256"],
        "quality": quality, "quality_reason": "" if quality == "complete" else "lesson_signals_partial_or_stale",
        "quality_pages": [], "quality_summary": {}, "quality_signature": signature,
        "quality_version": VERSION, "quality_version_current": True, "quality_basis": "managed-lesson-evidence",
        "coverage": {"total": len(blocks), "units": [], "complete": current and not view["partial"]},
        "lesson_coverage": deepcopy(provenance["coverage"]), "page_ocr_pages": [], "legacy_parser": False,
        "derived": True, "parse_selection": "managed_lesson_signals", "parse_revision": record.get("content_revision"),
        "legacy_state": "managed_lesson_signals", "actual_engine": VERSION, "actual_backend_mode": "builtin",
        "actual_model_version": None, "actual_parser_signature": VERSION, "desired_engine": VERSION,
        "desired_backend_mode": "builtin", "desired_model_version": None, "desired_parser_signature": VERSION,
        "settings_match": True, "needs_reparse": False, "parse_required": False, "selection_error": None,
        "document_issues": [], "recognition_block_count": 0, "documents_asset_count": 0,
        "publication": view["publication"], "current": current,
        "publication_status": view["status"], "managed_signal_publication": True}


def export_artifacts(sid):
    result = []
    state = signals._read_state(sid)
    for entry in state["lessons"].values():
        for pub in entry["publications"].values():
            for key in ("body_path", "provenance_path"):
                path = _target(sid, pub[key])
                if json_store._read_text(path) is not None:
                    result.append((path, "learning/" + pub[key]))
    return result
