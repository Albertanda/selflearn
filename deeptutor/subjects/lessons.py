"""Read-only legacy lesson projection and atomic, idempotent grouping commands.

All authoritative grouping state, initialization boundaries and command receipts
share one atomically replaced JSON file. The existing subject lock serializes
this file with lecture registration. Readers never take a lock or write files.
"""

from __future__ import annotations

from contextlib import contextmanager
from copy import deepcopy
from functools import lru_cache
from pathlib import Path
from typing import Any, Callable, Iterator, Mapping
import uuid

from deeptutor.services.asr import job_store
from deeptutor.subjects import json_store, lectures, lesson_contracts as contract, store, subject_operations
from deeptutor.subjects.workbench_contracts import (
    decode_bound_cursor, encode_bound_cursor, new_revision, require_page,
    require_revision, require_uuid4, utc_now,
)
from deeptutor.subjects.workbench_errors import WorkbenchCode, WorkbenchError

LESSONS_NAME = "lessons.json"
MIGRATION_VERSION = 1


class LessonMigrationConflict(WorkbenchError):
    """Keep the common error envelope and expose the actionable conflict list."""

    def __init__(self, conflicts: list[str], revision: str) -> None:
        super().__init__(WorkbenchCode.LESSON_MIGRATION_CONFLICT)
        self.conflicts = conflicts
        self.current_revision = revision

    def public(self) -> dict:
        return {**super().public(), "rollback_conflicts": list(self.conflicts),
                "collection_revision": self.current_revision}


def state_path(subject_id: str) -> Path:
    return store.subject_data_path(subject_id, LESSONS_NAME)


def _read_state(subject_id: str) -> dict | None:
    path = state_path(subject_id)
    text = json_store._read_text(path)
    if text is None:
        return None
    return _validate_state(json_store._strict_loads(text, source=path), subject_id)


def _validate_state(payload: Any, subject_id: str) -> dict:
    try:
        if not isinstance(payload, dict) or set(payload) != {
            "schema_version", "revision", "migration_version", "initialized",
            "lessons", "requests", "initialization_receipt",
        }:
            raise ValueError("集合字段无效")
        if type(payload["schema_version"]) is not int or payload["schema_version"] != 1:
            raise ValueError("集合版本不受支持")
        require_revision(payload["revision"])
        if type(payload["initialized"]) is not bool or not isinstance(payload["lessons"], list):
            raise ValueError("集合状态无效")
        if not isinstance(payload["requests"], dict):
            raise ValueError("命令回执无效")
        if payload["migration_version"] not in (None, MIGRATION_VERSION):
            raise ValueError("迁移版本不受支持")
        seen = set()
        assigned = set()
        for lesson in payload["lessons"]:
            contract.validate_public_lesson({**lesson, "projection_only": False})
            if lesson["subject_id"] != subject_id or lesson["lesson_id"] in seen:
                raise ValueError("课时科目或编号不一致")
            seen.add(lesson["lesson_id"])
            if lesson["dissolved_at"] is None:
                for item in lesson["members"]:
                    if item["lecture_id"] in assigned:
                        raise ValueError("录音属于多个活动课时")
                    assigned.add(item["lecture_id"])
        for request_id, receipt in payload["requests"].items():
            require_uuid4(request_id)
            if not isinstance(receipt, dict) or set(receipt) != {"digest", "result"}:
                raise ValueError("命令回执字段无效")
            if not isinstance(receipt["digest"], str) or len(receipt["digest"]) != 64 or not isinstance(receipt["result"], dict):
                raise ValueError("命令回执内容无效")
        receipt = payload["initialization_receipt"]
        if receipt is not None:
            if not isinstance(receipt, dict) or not isinstance(receipt.get("lesson_revisions"), dict):
                raise ValueError("初始化回执无效")
            if not isinstance(receipt.get("migration_id"), str) or not isinstance(receipt.get("after_revision"), str):
                raise ValueError("初始化边界无效")
            if not isinstance(receipt.get("lecture_ids"), list):
                raise ValueError("初始化来源边界无效")
            ids = [contract.lecture_id(value) for value in receipt["lecture_ids"]]
            if len(ids) != len(set(ids)):
                raise ValueError("初始化来源边界重复")
        return payload
    except (ValueError, KeyError, TypeError, WorkbenchError) as exc:
        raise json_store.corrupt_error(LESSONS_NAME, "课时集合损坏，请核对备份后重试") from exc


def _recordings(subject_id: str) -> tuple[list[dict], str]:
    state = lectures._read_state(subject_id)
    return (state["lectures"], state["revision"]) if state else ([], "no_registered_lectures")


def _projection(subject_id: str, rows: list[dict], source_revision: str,
                 recording_ids: list[str] | None = None) -> dict:
    lessons = []
    allowed = None if recording_ids is None else set(recording_ids)
    for row in rows:
        if allowed is not None and row["lecture_id"] not in allowed:
            continue
        lesson_id = contract.stable_lesson_id(subject_id, row["lecture_id"])
        lessons.append({
            "lesson_id": lesson_id,
            "subject_id": subject_id,
            "revision": "lsnp_" + contract.digest([lesson_id, row["revision"]])[:24],
            "title": row["title"], "date": None, "note": "",
            "members": [contract.member({"lecture_id": row["lecture_id"]}, order=0)],
            "created_at": row.get("created_at", ""), "updated_at": row.get("updated_at", ""),
            "dissolved_at": None,
        })
    return {
        "schema_version": 1,
        "revision": "lsnc0_" + contract.digest([subject_id, source_revision, lessons])[:24],
        "migration_version": None, "initialized": False,
        "lessons": lessons, "requests": {}, "initialization_receipt": None,
    }


def _effective_state(subject_id: str) -> tuple[dict, list[dict]]:
    persisted = _read_state(subject_id)
    rows, source_revision = _recordings(subject_id)
    if persisted is not None and persisted["initialized"]:
        return persisted, rows
    boundary = persisted["initialization_receipt"]["lecture_ids"] if persisted and persisted["initialization_receipt"] else None
    result = _projection(subject_id, rows, source_revision, boundary)
    if persisted is not None:
        result["requests"] = persisted["requests"]
        result["initialization_receipt"] = persisted["initialization_receipt"]
        # A rollback revision is a new CAS boundary, even if old lecture
        # metadata is unchanged. Later lecture registration also changes it.
        result["revision"] = "lsnc0_" + contract.digest([persisted["revision"], result["revision"]])[:24]
    return result, rows


def collection_revision(subject_id: str) -> str:
    return _effective_state(subject_id)[0]["revision"]


def _lesson(state: dict, lesson_id: str, *, active: bool = False) -> dict:
    for row in state["lessons"]:
        if row["lesson_id"] == lesson_id:
            if active and row["dissolved_at"] is not None:
                raise WorkbenchError(WorkbenchCode.LESSON_MEMBERSHIP_CONFLICT)
            return row
    raise WorkbenchError(WorkbenchCode.LESSON_NOT_FOUND)


def _owners(state: dict) -> dict[str, str]:
    return {
        member["lecture_id"]: row["lesson_id"]
        for row in state["lessons"] if row["dissolved_at"] is None
        for member in row["members"]
    }


def _page(items: list[dict], *, cursor: str | None, limit: int, scope: str, revision: str) -> dict:
    size = require_page(limit)
    offset = decode_bound_cursor(cursor, scope, revision)
    selected = items[offset:offset + size]
    next_offset = offset + len(selected)
    return {
        "items": selected, "revision": revision,
        "next_cursor": encode_bound_cursor(scope, next_offset, revision) if next_offset < len(items) else None,
    }


def list_lessons_page(subject_id: str, *, cursor: str | None = None, limit: int = 30,
                      include_dissolved: bool = False) -> dict:
    state, _rows = _effective_state(subject_id)
    projection_only = not state["initialized"]
    items = [contract.lesson_view(row, projection_only=projection_only) for row in state["lessons"]
             if include_dissolved or row["dissolved_at"] is None]
    items.sort(key=lambda row: (row["created_at"], row["lesson_id"]))
    return {**_page(items, cursor=cursor, limit=limit,
                   scope=f"lessons:{subject_id}:{include_dissolved}", revision=state["revision"]),
            "projection_only": projection_only}


def _audio_stat(path: Path) -> tuple[int, int, int, int, int]:
    info = path.stat(follow_symlinks=False)
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns


@lru_cache(maxsize=256)
def _verified_audio_digest(path: str, identity: tuple[int, int, int, int, int]) -> str:
    # Include ctime/inode as well as mtime/size: replacement and ordinary edits
    # invalidate this bounded process-local cache even if mtime is restored.
    return lectures._sha_file(Path(path))


def _audio_path(subject_id: str, row: Mapping[str, Any]) -> tuple[Path | None, str | None]:
    if row.get("origin") == "paste":
        return None, "not_recorded"
    try:
        if row.get("origin") == "asr":
            job_id = str(row.get("asr_job_id") or "")
            manifest = job_store.read_manifest(subject_id, job_id)
            index = row.get("file_index")
            files = manifest.get("files", [])
            if type(index) is not int or index < 0 or index >= len(files):
                return None, "audio_missing"
            filename = files[index].get("name")
            if not isinstance(filename, str) or not filename or Path(filename).name != filename:
                return None, "audio_missing"
            # Completed jobs remove their temporary input directory. Audio is
            # published to materials/lecture, and its digest still belongs to
            # this exact ASR job/file even if another upload reuses its name.
            root = lectures._published_lecture_dir(subject_id)
            path = json_store.confined(root, root / filename)
            if not lectures._is_regular(path):
                return None, "audio_missing"
            identity = _audio_stat(path)
            digest = _verified_audio_digest(str(path), identity)
            if _audio_stat(path) != identity or digest != files[index].get("sha256"):
                return None, "audio_changed"
        else:
            filename = str(row.get("source_file_name") or "")
            if filename.endswith(uploads_suffix := lectures._TRANSCRIPT_SUFFIX):
                filename = filename[:-len(uploads_suffix)]
            if not filename or Path(filename).name != filename:
                return None, "audio_missing"
            root = lectures._published_lecture_dir(subject_id)
            path = json_store.confined(root, root / filename)
        return (path, None) if lectures._is_regular(path) else (None, "audio_missing")
    except Exception:
        # Missing/unsafe ASR metadata is an availability state; do not expose a
        # host path or make an intact transcript snapshot disappear with it.
        return None, "audio_missing"


def _audio_status(subject_id: str, row: Mapping[str, Any]) -> tuple[bool, str | None]:
    path, reason = _audio_path(subject_id, row)
    return path is not None, reason


def _source_view(subject_id: str, row: Mapping[str, Any], owner: str | None,
                 source_statuses: dict[str, tuple[bool, str | None]] | None = None) -> dict:
    public = lectures._public_lecture(subject_id, row)
    if row.get("origin") == "paste":
        source_available, source_reason = True, None
    elif source_statuses is not None:
        source_available, source_reason = source_statuses.get(row["lecture_id"], (False, "source_missing"))
    else:
        source_available, source_reason = _registered_source_status(subject_id, row)
    audio_available, audio_reason = _audio_status(subject_id, row)
    try:
        lectures.read_raw(subject_id, row)
        raw_available = True
    except WorkbenchError:
        raw_available = False
    clean_available = False
    if row.get("clean_revision"):
        try:
            clean = lectures.get_clean_record(subject_id, row["lecture_id"], row["clean_revision"])
            clean_available = clean.get("raw_revision") == row["raw_revision"]
        except WorkbenchError:
            pass
    return {
        **public, "assigned_lesson_id": owner,
        "source_file_name": row.get("source_file_name") or None,
        "source_available": source_available, "source_reason": source_reason,
        "audio_available": audio_available, "audio_reason": audio_reason,
        "raw_available": raw_available, "clean_available": clean_available,
        "record_available": True,
    }


def _registered_source_status(subject_id: str, row: Mapping[str, Any]) -> tuple[bool, str | None]:
    """Resolve this recording, independently from the capped candidate list."""
    if row.get("origin") == "paste":
        return True, None
    try:
        if row.get("origin") == "asr":
            job_id = str(row.get("asr_job_id") or "")
            manifest = job_store.read_manifest(subject_id, job_id)
            result = job_store.read_result(subject_id, job_id)
            index = row.get("file_index")
            files, transcripts = manifest.get("files", []), result.get("transcripts", [])
            if (manifest.get("status") != "completed" or type(index) is not int or index < 0
                    or index >= len(files) or index >= len(transcripts)):
                return False, "source_missing"
            filename = str(files[index].get("name") or "")
            original = str(transcripts[index].get("text") or "")
            if not original.strip() or not filename or Path(filename).name != filename:
                return False, "source_missing"
            root = lectures._published_lecture_dir(subject_id)
            path = json_store.confined(root, root / f"{filename}{lectures._TRANSCRIPT_SUFFIX}")
            published = lectures._read_text_file(path)
            if published != original:
                return False, "source_changed"
        else:
            filename = str(row.get("source_file_name") or "")
            if (not filename or Path(filename).name != filename
                    or not filename.endswith(lectures._TRANSCRIPT_SUFFIX)):
                return False, "source_missing"
            root = lectures._published_lecture_dir(subject_id)
            path = json_store.confined(root, root / filename)
            published = lectures._read_text_file(path)
        if not row.get("raw_user_edited") and lectures._sha_text(published) != row.get("raw_sha256"):
            return False, "source_changed"
        return True, None
    except Exception:
        return False, "source_missing"


def _source_statuses(subject_id: str, rows: list[dict]) -> dict[str, tuple[bool, str | None]]:
    return {row["lecture_id"]: _registered_source_status(subject_id, row) for row in rows}


def _missing_source(subject_id: str, lecture_id: str, owner: str | None) -> dict:
    return {
        "lecture_id": lecture_id, "subject_id": subject_id,
        "title": "录音记录已缺失", "revision": None, "origin": None,
        "asr_job_id": None, "file_index": None, "raw_revision": None,
        "raw_sha256": None, "clean_revision": None, "import_state": "not_imported",
        "imported_material_id": None, "created_at": None, "updated_at": None,
        "legacy_source_id": None, "assigned_lesson_id": owner,
        "source_file_name": None, "source_available": False,
        "source_reason": "lecture_missing", "audio_available": False,
        "audio_reason": "audio_missing", "raw_available": False,
        "clean_available": False, "record_available": False,
    }


def get_lesson_detail(subject_id: str, lesson_id: str) -> dict:
    state, rows = _effective_state(subject_id)
    row = _lesson(state, lesson_id)
    sources = {item["lecture_id"]: item for item in rows}
    owners = _owners(state)
    statuses = _source_statuses(subject_id, [sources[item["lecture_id"]] for item in row["members"]
                                           if item["lecture_id"] in sources])
    return {
        "lesson": contract.lesson_view(row, projection_only=not state["initialized"]),
        "collection_revision": state["revision"],
        "sources": [
            _source_view(subject_id, sources[item["lecture_id"]], owners.get(item["lecture_id"]), statuses)
            if item["lecture_id"] in sources else _missing_source(subject_id, item["lecture_id"], owners.get(item["lecture_id"]))
            for item in row["members"]
        ],
    }


def list_lesson_sources_page(subject_id: str, *, assigned: bool | None = False,
                             cursor: str | None = None, limit: int = 30) -> dict:
    if assigned is not None and type(assigned) is not bool:
        raise contract.invalid("分组筛选无效，请刷新来源列表后重试。")
    state, rows = _effective_state(subject_id)
    owners = _owners(state)
    selected = [row for row in rows if assigned is None or (row["lecture_id"] in owners) == assigned]
    selected.sort(key=lambda row: (row.get("created_at", ""), row["lecture_id"]))
    revision = "lsns_" + contract.digest([state["revision"], [
        [row["lecture_id"], row["revision"]] for row in selected
    ]])[:24]
    page = _page(selected, cursor=cursor, limit=limit,
                 scope=f"lesson-sources:{subject_id}:{assigned}", revision=revision)
    statuses = _source_statuses(subject_id, page["items"])
    page["items"] = [_source_view(subject_id, row, owners.get(row["lecture_id"]), statuses)
                     for row in page["items"]]
    return {**page, "collection_revision": state["revision"]}


@contextmanager
def _transaction(subject_id: str) -> Iterator[None]:
    with subject_operations.acquire_activity(subject_id, kind="lesson-write"):
        with json_store.json_transaction(store.subject_dir(subject_id)):
            yield


def _cas(actual: str, expected: Any) -> None:
    if actual != require_revision(expected):
        raise WorkbenchError(WorkbenchCode.REVISION_CONFLICT)


def _receipt_public(receipt: dict | None) -> dict | None:
    if receipt is None:
        return None
    return {key: deepcopy(receipt[key]) for key in (
        "migration_id", "kind", "before_revision", "after_revision", "lesson_ids", "created_at",
    )}


def _initialize(state: dict, *, kind: str) -> None:
    state["initialized"] = True
    state["migration_version"] = MIGRATION_VERSION
    state["initialization_receipt"] = {
        "migration_id": "lsnm_" + uuid.uuid4().hex, "kind": kind,
        "before_revision": state["revision"], "after_revision": "pending",
        "lesson_ids": [row["lesson_id"] for row in state["lessons"]],
        "lesson_revisions": {row["lesson_id"]: row["revision"] for row in state["lessons"]},
        "lecture_ids": [member["lecture_id"] for row in state["lessons"] for member in row["members"]],
        "created_at": utc_now(),
    }


def _touch(lesson: dict) -> None:
    lesson["revision"] = new_revision("lsnr_")
    lesson["updated_at"] = utc_now()
    for order, member in enumerate(lesson["members"]):
        member["order"] = order


def _write(subject_id: str, state: dict) -> None:
    _validate_state(state, subject_id)
    json_store.atomic_write_object(state_path(subject_id), state)


def _command(subject_id: str, *, request_id: str, operation: str, payload: dict,
             expected_collection_revision: str, mutate: Callable[[dict, list[dict]], dict]) -> dict:
    request_id = require_uuid4(request_id)
    require_revision(expected_collection_revision, what="expected_collection_revision")
    signature = contract.digest({"operation": operation, "payload": payload})
    with _transaction(subject_id):
        state, rows = _effective_state(subject_id)
        prior = state["requests"].get(request_id)
        if prior is not None:
            if prior["digest"] != signature:
                raise WorkbenchError(WorkbenchCode.IDEMPOTENCY_CONFLICT)
            return deepcopy(prior["result"])
        _cas(state["revision"], expected_collection_revision)
        initializing = not state["initialized"]
        if initializing:
            _initialize(state, kind="first_write")
        result = mutate(state, rows)
        state["revision"] = new_revision("lsnc_")
        if initializing:
            state["initialization_receipt"]["after_revision"] = state["revision"]
            # A first-write initialization is already edited and cannot be
            # mistaken for a reversible, untouched migration apply.
        result = {"request_id": request_id, "collection_revision": state["revision"], **result}
        state["requests"][request_id] = {"digest": signature, "result": deepcopy(result)}
        _write(subject_id, state)
        return result


def _check_members(state: dict, rows: list[dict], members: list[dict]) -> None:
    source_ids = {row["lecture_id"] for row in rows}
    owners = _owners(state)
    for item in members:
        if item["lecture_id"] not in source_ids:
            raise WorkbenchError(WorkbenchCode.LECTURE_NOT_FOUND)
        if item["lecture_id"] in owners:
            raise WorkbenchError(WorkbenchCode.LESSON_MEMBERSHIP_CONFLICT)


def create_lesson(subject_id: str, *, request_id: str, expected_revision: str,
                  title: str, date: str | None = None, note: str = "", members: list[dict] | None = None) -> dict:
    payload = {
        "expected_revision": require_revision(expected_revision),
        "title": contract.text(title, "课时标题"), "date": contract.lesson_date(date),
        "note": contract.note(note), "members": contract.members([] if members is None else members),
    }

    def mutate(state, rows):
        _check_members(state, rows, payload["members"])
        now = utc_now()
        row = {
            "lesson_id": "lsn_" + uuid.uuid4().hex, "subject_id": subject_id,
            "revision": new_revision("lsnr_"), "title": payload["title"],
            "date": payload["date"], "note": payload["note"], "members": deepcopy(payload["members"]),
            "created_at": now, "updated_at": now, "dissolved_at": None,
        }
        state["lessons"].append(row)
        return {"lesson": contract.lesson_view(row)}

    return _command(subject_id, request_id=request_id, operation="create", payload=payload,
                    expected_collection_revision=expected_revision, mutate=mutate)


def _lesson_command(subject_id: str, lesson_id: str, *, request_id: str, expected_revision: str,
                    expected_collection_revision: str, operation: str, fields: dict,
                    mutate: Callable[[dict, dict, list[dict]], None]) -> dict:
    payload = {"lesson_id": lesson_id, "expected_revision": require_revision(expected_revision),
               "expected_collection_revision": expected_collection_revision, **fields}

    def apply(state, rows):
        row = _lesson(state, lesson_id, active=True)
        _cas(row["revision"], expected_revision)
        mutate(row, state, rows)
        _touch(row)
        return {"lesson": contract.lesson_view(row)}

    return _command(subject_id, request_id=request_id, operation=operation, payload=payload,
                    expected_collection_revision=expected_collection_revision, mutate=apply)


def update_lesson(subject_id: str, lesson_id: str, *, request_id: str, expected_revision: str,
                  expected_collection_revision: str, changes: dict) -> dict:
    changes = contract.lesson_changes(changes)
    return _lesson_command(subject_id, lesson_id, request_id=request_id, expected_revision=expected_revision,
                           expected_collection_revision=expected_collection_revision, operation="update",
                           fields={"changes": changes}, mutate=lambda row, _state, _rows: row.update(changes))


def add_members(subject_id: str, lesson_id: str, *, request_id: str, expected_revision: str,
                 expected_collection_revision: str, members: list[dict]) -> dict:
    members = contract.members(members)
    if not members:
        raise contract.invalid("请至少选择一份录音。")

    def mutate(row, state, rows):
        _check_members(state, rows, members)
        row["members"].extend(deepcopy(members))

    return _lesson_command(subject_id, lesson_id, request_id=request_id, expected_revision=expected_revision,
                           expected_collection_revision=expected_collection_revision, operation="add_members",
                           fields={"members": members}, mutate=mutate)


def update_member(subject_id: str, lesson_id: str, lecture_id: str, *, request_id: str,
                  expected_revision: str, expected_collection_revision: str, changes: dict) -> dict:
    lecture_id = contract.lecture_id(lecture_id)
    if not isinstance(changes, Mapping) or not changes or set(changes) - {"label", "note", "activity"}:
        raise contract.invalid("请提交要修改的录音标签、备注或活动类型。")
    normalized = contract.member({"lecture_id": lecture_id, **changes}, order=0)
    changes = {key: normalized[key] for key in changes}

    def mutate(row, _state, _rows):
        for item in row["members"]:
            if item["lecture_id"] == lecture_id:
                item.update(changes)
                return
        raise WorkbenchError(WorkbenchCode.LESSON_MEMBERSHIP_CONFLICT)

    return _lesson_command(subject_id, lesson_id, request_id=request_id, expected_revision=expected_revision,
                           expected_collection_revision=expected_collection_revision, operation="update_member",
                           fields={"lecture_id": lecture_id, "changes": changes}, mutate=mutate)


def reorder_members(subject_id: str, lesson_id: str, *, request_id: str, expected_revision: str,
                     expected_collection_revision: str, lecture_ids: list[str]) -> dict:
    ids = [] if lecture_ids == [] else contract.lecture_ids(lecture_ids)

    def mutate(row, _state, _rows):
        by_id = {item["lecture_id"]: item for item in row["members"]}
        if set(ids) != set(by_id):
            raise contract.invalid("排序必须包含课时内全部录音且每份只出现一次，请刷新后重试。")
        row["members"] = [by_id[lecture_id] for lecture_id in ids]

    return _lesson_command(subject_id, lesson_id, request_id=request_id, expected_revision=expected_revision,
                           expected_collection_revision=expected_collection_revision, operation="reorder",
                           fields={"lecture_ids": ids}, mutate=mutate)


def remove_members(subject_id: str, lesson_id: str, *, request_id: str, expected_revision: str,
                    expected_collection_revision: str, lecture_ids: list[str]) -> dict:
    ids = contract.lecture_ids(lecture_ids)

    def mutate(row, _state, _rows):
        current = {item["lecture_id"] for item in row["members"]}
        if not set(ids).issubset(current):
            raise WorkbenchError(WorkbenchCode.LESSON_MEMBERSHIP_CONFLICT)
        row["members"] = [item for item in row["members"] if item["lecture_id"] not in ids]

    return _lesson_command(subject_id, lesson_id, request_id=request_id, expected_revision=expected_revision,
                           expected_collection_revision=expected_collection_revision, operation="remove",
                           fields={"lecture_ids": ids}, mutate=mutate)


def dissolve_lesson(subject_id: str, lesson_id: str, *, request_id: str, expected_revision: str,
                     expected_collection_revision: str) -> dict:
    return _lesson_command(subject_id, lesson_id, request_id=request_id, expected_revision=expected_revision,
                           expected_collection_revision=expected_collection_revision, operation="dissolve",
                           fields={}, mutate=lambda row, _state, _rows: row.update(dissolved_at=utc_now()))


def move_member(subject_id: str, *, request_id: str, expected_collection_revision: str,
                 from_lesson_id: str, to_lesson_id: str, expected_from_revision: str,
                 expected_to_revision: str, lecture_id: str, position: int) -> dict:
    if from_lesson_id == to_lesson_id:
        raise contract.invalid("移动目标须为另一课时；调整当前课时顺序请使用排序。")
    if type(position) is not int or position < 0:
        raise contract.invalid("目标位置须为从 0 开始的整数，请刷新课时后重试。")
    payload = {
        "expected_collection_revision": expected_collection_revision,
        "from_lesson_id": from_lesson_id, "to_lesson_id": to_lesson_id,
        "expected_from_revision": require_revision(expected_from_revision),
        "expected_to_revision": require_revision(expected_to_revision),
        "lecture_id": contract.lecture_id(lecture_id), "position": position,
    }

    def mutate(state, rows):
        source = _lesson(state, from_lesson_id, active=True)
        target = _lesson(state, to_lesson_id, active=True)
        _cas(source["revision"], expected_from_revision)
        _cas(target["revision"], expected_to_revision)
        if lecture_id not in {row["lecture_id"] for row in rows}:
            raise WorkbenchError(WorkbenchCode.LECTURE_NOT_FOUND)
        if _owners(state).get(lecture_id) != from_lesson_id:
            raise WorkbenchError(WorkbenchCode.LESSON_MEMBERSHIP_CONFLICT)
        if position > len(target["members"]):
            raise contract.invalid("目标位置超过录音数量，请刷新课时后重试。")
        member = next(item for item in source["members"] if item["lecture_id"] == lecture_id)
        source["members"] = [item for item in source["members"] if item["lecture_id"] != lecture_id]
        target["members"].insert(position, member)
        _touch(source)
        _touch(target)
        return {"from_lesson": contract.lesson_view(source), "to_lesson": contract.lesson_view(target)}

    return _command(subject_id, request_id=request_id, operation="move", payload=payload,
                    expected_collection_revision=expected_collection_revision, mutate=mutate)


def _rollback_conflicts(state: dict) -> list[str]:
    receipt = state["initialization_receipt"]
    if receipt is None or not state["initialized"]:
        return []
    baseline = receipt["lesson_revisions"]
    current = {row["lesson_id"]: row["revision"] for row in state["lessons"]}
    conflicts = sorted(key for key in set(baseline) | set(current) if baseline.get(key) != current.get(key))
    if receipt["kind"] != "migration" and not conflicts:
        conflicts = sorted(current)
    return conflicts


def migration_preview(subject_id: str) -> dict:
    state, rows = _effective_state(subject_id)
    owners = _owners(state)
    statuses = _source_statuses(subject_id, rows)
    sources = [_source_view(subject_id, row, owners.get(row["lecture_id"]), statuses) for row in rows]
    missing = [row for row in sources if not row["source_available"] or not row["raw_available"]
               or (row["origin"] != "paste" and not row["audio_available"])]
    known = {row["lecture_id"] for row in rows}
    for recording_id, owner in owners.items():
        if recording_id not in known:
            missing.append(_missing_source(subject_id, recording_id, owner))
    conflicts = _rollback_conflicts(state)
    receipt = state["initialization_receipt"]
    can_rollback = bool(state["initialized"] and receipt and receipt["kind"] == "migration"
                        and receipt["after_revision"] == state["revision"] and not conflicts)
    return {
        "revision": state["revision"], "projection_only": not state["initialized"],
        "already_initialized": state["initialized"], "source_count": len(rows),
        "lesson_count": len(state["lessons"]), "missing_sources": missing,
        "lessons": [contract.lesson_view(row, projection_only=not state["initialized"]) for row in state["lessons"]],
        "initialization_receipt": _receipt_public(receipt),
        "can_rollback": can_rollback, "rollback_conflicts": conflicts,
    }


def apply_migration(subject_id: str, *, request_id: str, expected_revision: str) -> dict:
    request_id = require_uuid4(request_id)
    expected_revision = require_revision(expected_revision)
    signature = contract.digest({"operation": "migration_apply", "expected_revision": expected_revision})
    with _transaction(subject_id):
        state, _rows = _effective_state(subject_id)
        prior = state["requests"].get(request_id)
        if prior is not None:
            if prior["digest"] != signature:
                raise WorkbenchError(WorkbenchCode.IDEMPOTENCY_CONFLICT)
            return deepcopy(prior["result"])
        _cas(state["revision"], expected_revision)
        if not state["initialized"]:
            _initialize(state, kind="migration")
            state["revision"] = new_revision("lsnc_")
            state["initialization_receipt"]["after_revision"] = state["revision"]
        result = {
            "request_id": request_id, "collection_revision": state["revision"],
            "migration_receipt": _receipt_public(state["initialization_receipt"]),
            "lessons": [contract.lesson_view(row) for row in state["lessons"]],
        }
        state["requests"][request_id] = {"digest": signature, "result": deepcopy(result)}
        _write(subject_id, state)
        return result


def rollback_migration(subject_id: str, *, request_id: str, expected_revision: str, migration_id: str) -> dict:
    request_id = require_uuid4(request_id)
    expected_revision = require_revision(expected_revision)
    if not isinstance(migration_id, str) or not migration_id.startswith("lsnm_"):
        raise contract.invalid("迁移回执编号无效，请先重新预览迁移状态。")
    signature = contract.digest({"operation": "migration_rollback", "expected_revision": expected_revision,
                                 "migration_id": migration_id})
    with _transaction(subject_id):
        state, rows = _effective_state(subject_id)
        prior = state["requests"].get(request_id)
        if prior is not None:
            if prior["digest"] != signature:
                raise WorkbenchError(WorkbenchCode.IDEMPOTENCY_CONFLICT)
            return deepcopy(prior["result"])
        _cas(state["revision"], expected_revision)
        receipt = state["initialization_receipt"]
        if (not state["initialized"] or receipt is None or receipt["migration_id"] != migration_id
                or receipt["kind"] != "migration" or receipt["after_revision"] != state["revision"]
                or _rollback_conflicts(state)):
            raise LessonMigrationConflict(_rollback_conflicts(state), state["revision"])
        # Keep receipts in the same file so retrying a rollback after a lost
        # response cannot repeat it or recreate the previous grouping.
        state["initialized"] = False
        state["migration_version"] = None
        state["lessons"] = []
        state["revision"] = new_revision("lsnrollback_")
        _rows, source_revision = _recordings(subject_id)
        projected = _projection(subject_id, rows, source_revision, receipt["lecture_ids"])
        revision = "lsnc0_" + contract.digest([state["revision"], projected["revision"]])[:24]
        result = {"request_id": request_id, "collection_revision": revision,
                  "migration_id": migration_id, "rolled_back": True}
        state["requests"][request_id] = {"digest": signature, "result": deepcopy(result)}
        _write(subject_id, state)
        return result


def export_projection(subject_id: str) -> dict:
    state, rows = _effective_state(subject_id)
    owners = _owners(state)
    sources = []
    statuses = _source_statuses(subject_id, rows)
    for row in rows:
        public = _source_view(subject_id, row, owners.get(row["lecture_id"]), statuses)
        path, _reason = _audio_path(subject_id, row)
        public["audio_archive_path"] = f"learning/materials/lecture/{path.name}" if path is not None else None
        public["audio_included"] = path is not None
        sources.append(public)
    known = {row["lecture_id"] for row in rows}
    referenced = {member["lecture_id"] for lesson in state["lessons"] for member in lesson["members"]}
    for recording_id in sorted(referenced - known):
        sources.append({**_missing_source(subject_id, recording_id, owners.get(recording_id)),
                        "audio_archive_path": None, "audio_included": False})
    return {
        "schema_version": 1, "revision": state["revision"],
        "migration_version": state["migration_version"], "projection_only": not state["initialized"],
        "lessons": [contract.lesson_view(row, projection_only=not state["initialized"]) for row in state["lessons"]],
        "sources": sources,
        "initialization_receipt": _receipt_public(state["initialization_receipt"]),
    }
