"""Presentation-only metadata for subject materials.

Display names, notes and flat material items are deliberately independent from
the material catalog.  A content replacement (same ``material_id``, new bytes)
therefore does not change any presentation revision, and a project reorder does
not invalidate a retrieval vector.  Reads never create this file or take a
write lock; the first explicit mutation persists it atomically.
"""

from __future__ import annotations

from contextlib import contextmanager
import copy
import hashlib
import json
from pathlib import Path
from typing import Any, Iterable, Mapping, Sequence
import uuid

from deeptutor.subjects import json_store, store, subject_operations
from deeptutor.subjects.workbench_contracts import (
    CONTROL_RE,
    KINDS,
    MATERIAL_ID_RE,
    utc_now,
)
from deeptutor.subjects.workbench_errors import WorkbenchCode, WorkbenchError

META_NAME = "subject_materials_meta.json"
REQUESTS_NAME = "subject_materials_meta_requests.json"
SCHEMA_VERSION = 1
META_EMPTY_REVISION = "meta_empty"

MAX_ITEMS = 1000
MAX_MEMBERS = 200
MAX_TITLE = 200
MAX_NOTE = 4000
MAX_REQUEST_AGE = 500

ITEM_ID_RE = __import__("re").compile(r"^itm_[A-Za-z0-9_-]{1,100}$")
_META_KEYS = {"schema_version", "revision", "files", "items"}
_FILE_KEYS = {"display_name", "note", "meta_revision"}
_ITEM_KEYS = {
    "item_id",
    "kind",
    "title",
    "note",
    "revision",
    "members",
    "created_at",
    "updated_at",
}


def _empty() -> dict:
    return {
        "schema_version": SCHEMA_VERSION,
        "revision": META_EMPTY_REVISION,
        "files": {},
        "items": [],
    }


def meta_path(subject_id: str) -> Path:
    return store.subject_data_path(subject_id, META_NAME)


def requests_path(subject_id: str) -> Path:
    return store.subject_data_path(subject_id, REQUESTS_NAME)


def _clean_name(value: Any, what: str, *, maximum: int, allow_empty: bool) -> str:
    if not isinstance(value, str):
        raise WorkbenchError(WorkbenchCode.INVALID_INPUT, detail=f"{what} must be text")
    text = value.strip()
    if not allow_empty and not text:
        raise WorkbenchError(WorkbenchCode.INVALID_INPUT, detail=f"{what} is required")
    if len(text) > maximum:
        raise WorkbenchError(WorkbenchCode.INVALID_INPUT, detail=f"{what} is too long")
    if CONTROL_RE.search(text):
        raise WorkbenchError(WorkbenchCode.INVALID_INPUT, detail=f"{what} contains control characters")
    return text


def _clean_note(value: Any) -> str:
    if not isinstance(value, str):
        raise WorkbenchError(WorkbenchCode.INVALID_INPUT, detail="note must be text")
    if len(value) > MAX_NOTE:
        raise WorkbenchError(WorkbenchCode.INVALID_INPUT, detail="note is too long")
    # Newlines and tabs are meaningful user text in a note.  Other control
    # characters are never needed and would survive into UI/export copy/paste.
    for char in value:
        if (ord(char) < 32 and char not in "\n\t") or ord(char) == 127:
            raise WorkbenchError(
                WorkbenchCode.INVALID_INPUT, detail="note contains control characters"
            )
    return value


def _revision(prefix: str, payload: Any) -> str:
    blob = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return f"{prefix}{hashlib.sha256(blob.encode('utf-8')).hexdigest()[:24]}"


def _item_core(item: Mapping[str, Any]) -> dict:
    return {
        "item_id": str(item.get("item_id") or ""),
        "kind": str(item.get("kind") or ""),
        "title": str(item.get("title") or ""),
        "note": str(item.get("note") or ""),
        "members": [{"material_id": str(row.get("material_id") or "")} for row in item.get("members") or []],
        "created_at": str(item.get("created_at") or ""),
        "updated_at": str(item.get("updated_at") or ""),
    }


def _item_revision(item: Mapping[str, Any]) -> str:
    return _revision("itmrev_", _item_core(item))


def _file_revision(record: Mapping[str, Any]) -> str:
    return _revision(
        "filerev_",
        {"display_name": record.get("display_name"), "note": record.get("note") or ""},
    )


def _meta_revision(files: Mapping[str, Any], items: Sequence[Mapping[str, Any]]) -> str:
    payload = {
        "files": {
            key: {
                "display_name": value.get("display_name"),
                "note": value.get("note") or "",
                **(
                    {"meta_revision": value["meta_revision"]}
                    if isinstance(value.get("meta_revision"), str)
                    else {}
                ),
            }
            for key, value in sorted(files.items())
            if isinstance(value, Mapping)
        },
        "items": [_item_core(item) for item in items],
    }
    if not payload["files"] and not payload["items"]:
        return META_EMPTY_REVISION
    return _revision("meta_", payload)


def _validate_members(members: Any, *, index: int) -> list[dict]:
    if not isinstance(members, list):
        raise json_store.corrupt_error(META_NAME, "项目 members 必须是数组", index=index)
    if len(members) > MAX_MEMBERS:
        raise json_store.corrupt_error(META_NAME, "项目成员过多", index=index)
    out: list[dict] = []
    seen: set[str] = set()
    for member in members:
        if not isinstance(member, dict) or set(member) != {"material_id"}:
            raise json_store.corrupt_error(META_NAME, "项目成员字段非法", index=index)
        material_id = member.get("material_id")
        if not isinstance(material_id, str) or MATERIAL_ID_RE.fullmatch(material_id) is None:
            raise json_store.corrupt_error(META_NAME, "项目成员 id 非法", index=index)
        if material_id in seen:
            raise json_store.corrupt_error(META_NAME, "项目成员重复", index=index)
        seen.add(material_id)
        out.append({"material_id": material_id})
    return out


def _validate_meta(payload: Any) -> dict:
    if not isinstance(payload, dict):
        raise json_store.corrupt_error(META_NAME, "顶层不是对象")
    if set(payload) != _META_KEYS:
        raise json_store.corrupt_error(META_NAME, "字段与展示元信息不一致")
    if payload.get("schema_version") != SCHEMA_VERSION:
        raise json_store.corrupt_error(META_NAME, "展示元信息版本不受支持")
    revision = payload.get("revision")
    if not isinstance(revision, str) or not revision or len(revision) > 256:
        raise json_store.corrupt_error(META_NAME, "展示元信息 revision 非法")
    files = payload.get("files")
    if not isinstance(files, dict):
        raise json_store.corrupt_error(META_NAME, "files 必须是对象")
    for material_id, record in files.items():
        if not isinstance(material_id, str) or MATERIAL_ID_RE.fullmatch(material_id) is None:
            raise json_store.corrupt_error(META_NAME, "展示元信息材料 id 非法")
        if not isinstance(record, dict) or set(record) != _FILE_KEYS:
            raise json_store.corrupt_error(META_NAME, "单文件展示字段非法")
        display = record.get("display_name")
        if display is not None and (
            not isinstance(display, str) or len(display.strip()) > MAX_TITLE
        ):
            raise json_store.corrupt_error(META_NAME, "display_name 非法")
        note = record.get("note")
        if not isinstance(note, str) or len(note) > MAX_NOTE:
            raise json_store.corrupt_error(META_NAME, "note 非法")
        if not isinstance(record.get("meta_revision"), str) or not record["meta_revision"]:
            raise json_store.corrupt_error(META_NAME, "单文件展示 revision 非法")
    items = payload.get("items")
    if not isinstance(items, list):
        raise json_store.corrupt_error(META_NAME, "items 必须是数组")
    if len(items) > MAX_ITEMS:
        raise json_store.corrupt_error(META_NAME, "项目数量过多")
    item_ids: set[str] = set()
    used_members: set[str] = set()
    for index, item in enumerate(items):
        if not isinstance(item, dict) or set(item) != _ITEM_KEYS:
            raise json_store.corrupt_error(META_NAME, "项目字段非法", index=index)
        item_id = item.get("item_id")
        if not isinstance(item_id, str) or ITEM_ID_RE.fullmatch(item_id) is None:
            raise json_store.corrupt_error(META_NAME, "项目 id 非法", index=index)
        if item_id in item_ids:
            raise json_store.corrupt_error(META_NAME, "项目 id 重复", index=index)
        item_ids.add(item_id)
        if item.get("kind") not in KINDS:
            raise json_store.corrupt_error(META_NAME, "项目类别非法", index=index)
        title = item.get("title")
        if not isinstance(title, str) or not title.strip() or len(title.strip()) > MAX_TITLE:
            raise json_store.corrupt_error(META_NAME, "项目标题非法", index=index)
        note = item.get("note")
        if not isinstance(note, str) or len(note) > MAX_NOTE:
            raise json_store.corrupt_error(META_NAME, "项目备注非法", index=index)
        if not isinstance(item.get("revision"), str) or not item["revision"]:
            raise json_store.corrupt_error(META_NAME, "项目 revision 非法", index=index)
        members = _validate_members(item.get("members"), index=index)
        for member in members:
            material_id = member["material_id"]
            if material_id in used_members:
                raise json_store.corrupt_error(META_NAME, "同一文件属于多个项目", index=index)
            used_members.add(material_id)
        for key in ("created_at", "updated_at"):
            if not isinstance(item.get(key), str) or not item.get(key):
                raise json_store.corrupt_error(META_NAME, f"项目 {key} 非法", index=index)
    return payload


def read_meta(subject_id: str) -> dict:
    """Strict read-only projection.  A missing file is an empty default."""
    path = meta_path(subject_id)
    text = json_store._read_text(path)
    if text is None:
        return _empty()
    payload = json_store._strict_loads(text, source=path)
    return _validate_meta(payload)


def public_file(record: Mapping[str, Any] | None) -> dict:
    if not record:
        return {"display_name": None, "note": "", "meta_revision": ""}
    return {
        "display_name": record.get("display_name"),
        "note": str(record.get("note") or ""),
        "meta_revision": str(record.get("meta_revision") or ""),
    }


def _active_materials(subject_id: str) -> tuple[dict[str, dict], dict[str, dict]]:
    from deeptutor.subjects import material_catalog

    all_rows, _revision, _legacy = material_catalog.effective_materials(
        subject_id, include_deleted=True
    )
    by_id = {str(row["material_id"]): dict(row) for row in all_rows}
    active = {key: row for key, row in by_id.items() if not row.get("deleted")}
    return by_id, active


def project(
    subject_id: str,
    *,
    meta: Mapping[str, Any] | None = None,
    materials: Mapping[str, Mapping[str, Any]] | None = None,
) -> dict:
    """Public presentation projection with dead members filtered and counted."""
    meta = dict(meta or read_meta(subject_id))
    if materials is None:
        _all, materials = _active_materials(subject_id)
    active = dict(materials)
    files = {
        material_id: public_file(record)
        for material_id, record in (meta.get("files") or {}).items()
        if material_id in active
    }
    member_to_item: dict[str, dict] = {}
    items: list[dict] = []
    for position, item in enumerate(meta.get("items") or []):
        member_rows: list[dict] = []
        missing: list[str] = []
        for member in item.get("members") or []:
            material_id = str(member["material_id"])
            record = active.get(material_id)
            if record is None:
                missing.append(material_id)
                continue
            display = (meta.get("files") or {}).get(material_id) or {}
            row = {
                "material_id": material_id,
                "kind": str(record.get("kind") or ""),
                "filename": str(record.get("filename") or ""),
                "display_name": display.get("display_name"),
                "revision": str(record.get("revision") or ""),
            }
            member_rows.append(row)
        public_item = {
            "item_id": str(item["item_id"]),
            "kind": str(item["kind"]),
            "title": str(item["title"]),
            "note": str(item.get("note") or ""),
            "revision": str(item["revision"]),
            "position": position,
            "members": member_rows,
            "missing_member_ids": missing,
            "missing_count": len(missing),
            "created_at": str(item["created_at"]),
            "updated_at": str(item["updated_at"]),
        }
        items.append(public_item)
        for row in member_rows:
            member_to_item[row["material_id"]] = {
                "item_id": public_item["item_id"],
                "title": public_item["title"],
                "kind": public_item["kind"],
                "position": position,
            }
    presentations = {}
    for material_id in active:
        record = public_file((meta.get("files") or {}).get(material_id))
        record["item"] = member_to_item.get(material_id)
        presentations[material_id] = record
    return {
        "revision": str(meta["revision"]),
        "files": files,
        "items": items,
        "presentations": presentations,
    }


def file_presentation(
    subject_id: str,
    material_id: str,
    *,
    meta: Mapping[str, Any] | None = None,
) -> dict:
    meta = dict(meta or read_meta(subject_id))
    record = public_file((meta.get("files") or {}).get(material_id))
    item = None
    for row in meta.get("items") or []:
        if any(member.get("material_id") == material_id for member in row.get("members") or []):
            item = {
                "item_id": str(row["item_id"]),
                "title": str(row["title"]),
                "kind": str(row["kind"]),
            }
            break
    record["item"] = item
    return record


def list_items(subject_id: str) -> dict:
    meta = read_meta(subject_id)
    _all, active = _active_materials(subject_id)
    projection = project(subject_id, meta=meta, materials=active)
    return {"revision": projection["revision"], "items": projection["items"]}


def get_item(subject_id: str, item_id: str) -> dict:
    if not isinstance(item_id, str) or ITEM_ID_RE.fullmatch(item_id) is None:
        raise WorkbenchError(WorkbenchCode.MATERIAL_NOT_FOUND)
    for item in list_items(subject_id)["items"]:
        if item["item_id"] == item_id:
            return item
    raise WorkbenchError(WorkbenchCode.MATERIAL_NOT_FOUND)


def _digest(scope: str, payload: Any) -> str:
    blob = json.dumps([scope, payload], ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()


def read_requests(subject_id: str) -> dict:
    path = requests_path(subject_id)
    text = json_store._read_text(path)
    if text is None:
        return {"schema_version": 1, "requests": {}}
    payload = json_store._strict_loads(text, source=path)
    if not isinstance(payload, dict) or not isinstance(payload.get("requests"), dict):
        raise json_store.corrupt_error(REQUESTS_NAME, "请求记录不是对象")
    return payload


def _lookup(subject_id: str, request_id: str, digest: str) -> dict | None:
    row = read_requests(subject_id)["requests"].get(request_id)
    if row is None:
        return None
    if row.get("digest") != digest:
        raise WorkbenchError(WorkbenchCode.IDEMPOTENCY_CONFLICT)
    result = row.get("result")
    return copy.deepcopy(result) if isinstance(result, dict) else None


def _remember(subject_id: str, request_id: str, digest: str, result: dict) -> None:
    payload = read_requests(subject_id)
    rows = payload["requests"]
    rows[request_id] = {"digest": digest, "result": result, "at": utc_now()}
    if len(rows) > MAX_REQUEST_AGE:
        ordered = sorted(rows.items(), key=lambda item: str(item[1].get("at") or ""))
        for key, _value in ordered[: len(rows) - MAX_REQUEST_AGE]:
            rows.pop(key, None)
    json_store.atomic_write_object(requests_path(subject_id), payload)


@contextmanager
def _transaction(subject_id: str):
    with subject_operations.acquire_activity(subject_id, kind="material-presentation"):
        if store.get_subject(subject_id) is None:
            raise store.SubjectNotFoundError(subject_id)
        directory = store.subject_dir(subject_id)
        with json_store.json_transaction(directory):
            yield


def _write(subject_id: str, meta: dict, *, request_id: str, digest: str, result: dict) -> dict:
    """Write metadata and its short replay receipt as one recoverable pair."""
    meta["revision"] = _meta_revision(meta["files"], meta["items"])
    payload = _validate_meta(meta)
    meta_file = meta_path(subject_id)
    receipt_file = requests_path(subject_id)
    meta_before = meta_file.read_bytes() if meta_file.is_file() else None
    receipt_before = receipt_file.read_bytes() if receipt_file.is_file() else None
    try:
        json_store.atomic_write_object(meta_file, payload)
        _remember(subject_id, request_id, digest, result)
    except BaseException:
        if meta_before is None:
            meta_file.unlink(missing_ok=True)
        else:
            json_store.atomic_write_object(meta_file, json.loads(meta_before.decode("utf-8")))
        if receipt_before is None:
            receipt_file.unlink(missing_ok=True)
        else:
            json_store.atomic_write_object(
                receipt_file, json.loads(receipt_before.decode("utf-8"))
            )
        raise
    return result


def _member_rows(meta: Mapping[str, Any]) -> dict[str, str]:
    out: dict[str, str] = {}
    for item in meta.get("items") or []:
        for member in item.get("members") or []:
            out[str(member["material_id"])] = str(item["item_id"])
    return out


def _validate_active_members(
    material_ids: Sequence[str],
    *,
    kind: str,
    active: Mapping[str, Mapping[str, Any]],
) -> list[str]:
    if len(material_ids) > MAX_MEMBERS:
        raise WorkbenchError(WorkbenchCode.INVALID_INPUT, detail="too many project members")
    seen: set[str] = set()
    out: list[str] = []
    for material_id in material_ids:
        if not isinstance(material_id, str) or MATERIAL_ID_RE.fullmatch(material_id) is None:
            raise WorkbenchError(WorkbenchCode.INVALID_INPUT, detail="invalid material id")
        if material_id in seen:
            continue
        record = active.get(material_id)
        if record is None:
            raise WorkbenchError(WorkbenchCode.MATERIAL_NOT_FOUND)
        if record.get("kind") != kind:
            raise WorkbenchError(
                WorkbenchCode.INVALID_INPUT,
                detail="project members must share the project category",
            )
        seen.add(material_id)
        out.append(material_id)
    return out


def _remove_members_from_other_items(
    meta: dict, material_ids: Iterable[str], *, target_item_id: str | None, now: str
) -> list[str]:
    removed_from: list[str] = []
    wanted = set(material_ids)
    for item in meta.get("items") or []:
        if target_item_id is not None and item.get("item_id") == target_item_id:
            continue
        old = [row["material_id"] for row in item.get("members") or []]
        new = [material_id for material_id in old if material_id not in wanted]
        if new != old:
            item["members"] = [{"material_id": material_id} for material_id in new]
            item["updated_at"] = now
            item["revision"] = _item_revision(item)
            removed_from.append(str(item["item_id"]))
    return removed_from


def _file_updates(meta: dict, updates: Sequence[Mapping[str, Any]], *, now: str) -> int:
    changed = 0
    files = meta.setdefault("files", {})
    for update in updates:
        material_id = str(update.get("material_id") or "")
        if MATERIAL_ID_RE.fullmatch(material_id) is None:
            raise WorkbenchError(WorkbenchCode.INVALID_INPUT, detail="invalid material id")
        record = dict(files.get(material_id) or {"display_name": None, "note": ""})
        if "display_name" in update:
            raw = update.get("display_name")
            record["display_name"] = (
                None if raw is None else _clean_name(raw, "display_name", maximum=MAX_TITLE, allow_empty=True)
            )
            if record["display_name"] == "":
                record["display_name"] = None
        if "note" in update:
            record["note"] = _clean_note(update.get("note"))
        if record.get("display_name") is None and not record.get("note"):
            if material_id in files:
                files.pop(material_id, None)
                changed += 1
            continue
        old = files.get(material_id)
        if old is None or old.get("display_name") != record.get("display_name") or old.get("note") != record.get("note"):
            record["meta_revision"] = _file_revision(record)
            files[material_id] = record
            changed += 1
    return changed


def apply_upload_metadata(
    meta: Mapping[str, Any],
    *,
    kind: str,
    material_ids: Sequence[str],
    active: Mapping[str, Mapping[str, Any]],
    file_updates: Sequence[Mapping[str, Any]] = (),
    item_id: str | None = None,
    item_expected_revision: str | None = None,
    new_item: Mapping[str, Any] | None = None,
) -> tuple[dict, dict]:
    """Pure metadata part of an upload commit.

    The caller writes the returned document inside the same catalog transaction
    and restores both files if any later write fails.
    """
    if kind not in KINDS:
        raise WorkbenchError(WorkbenchCode.INVALID_INPUT)
    if new_item is not None and item_id:
        raise WorkbenchError(WorkbenchCode.INVALID_INPUT, detail="new_item and item_id are exclusive")
    payload = copy.deepcopy(dict(meta))
    now = utc_now()
    _file_updates(payload, file_updates, now=now)
    ordered_ids = _validate_active_members(material_ids, kind=kind, active=active)
    result_item = None
    removed_from: list[str] = []
    if new_item is not None:
        title = _clean_name(new_item.get("title"), "title", maximum=MAX_TITLE, allow_empty=False)
        note = _clean_note(new_item.get("note") or "")
        if len(payload.get("items") or []) >= MAX_ITEMS:
            raise WorkbenchError(WorkbenchCode.INVALID_INPUT, detail="too many projects")
        if any(
            member.get("material_id") in ordered_ids
            for item in payload.get("items") or []
            for member in item.get("members") or []
        ):
            raise WorkbenchError(WorkbenchCode.INVALID_INPUT, detail="material already belongs to a project")
        removed_from = _remove_members_from_other_items(
            payload, ordered_ids, target_item_id=None, now=now
        )
        item = {
            "item_id": f"itm_{uuid.uuid4()}",
            "kind": kind,
            "title": title,
            "note": note,
            "members": [{"material_id": material_id} for material_id in ordered_ids],
            "created_at": now,
            "updated_at": now,
        }
        item["revision"] = _item_revision(item)
        payload.setdefault("items", []).append(item)
        result_item = item
    elif item_id:
        if ITEM_ID_RE.fullmatch(item_id) is None:
            raise WorkbenchError(WorkbenchCode.MATERIAL_NOT_FOUND)
        item = next(
            (row for row in payload.get("items") or [] if row.get("item_id") == item_id), None
        )
        if item is None:
            raise WorkbenchError(WorkbenchCode.MATERIAL_NOT_FOUND)
        if item.get("kind") != kind:
            raise WorkbenchError(
                WorkbenchCode.INVALID_INPUT,
                detail="upload category does not match the project category",
            )
        if not item_expected_revision:
            raise WorkbenchError(WorkbenchCode.INVALID_INPUT, detail="item_expected_revision is required")
        if item.get("revision") != item_expected_revision:
            raise WorkbenchError(WorkbenchCode.REVISION_CONFLICT)
        existing = [member["material_id"] for member in item.get("members") or []]
        to_add = [material_id for material_id in ordered_ids if material_id not in existing]
        if len(existing) + len(to_add) > MAX_MEMBERS:
            raise WorkbenchError(WorkbenchCode.INVALID_INPUT, detail="too many project members")
        if to_add:
            removed_from = _remove_members_from_other_items(
                payload, to_add, target_item_id=item_id, now=now
            )
            item["members"] = [{"material_id": material_id} for material_id in existing + to_add]
            item["updated_at"] = now
            item["revision"] = _item_revision(item)
        result_item = item
    payload["revision"] = _meta_revision(payload.get("files") or {}, payload.get("items") or [])
    payload = _validate_meta(payload)
    return payload, {
        "item": copy.deepcopy(result_item) if result_item is not None else None,
        "removed_from_item_ids": removed_from,
    }


def _item_public(subject_id: str, meta: Mapping[str, Any], item_id: str) -> dict:
    _all, active = _active_materials(subject_id)
    projection = project(subject_id, meta=meta, materials=active)
    found = next((row for row in projection["items"] if row["item_id"] == item_id), None)
    if found is None:
        raise WorkbenchError(WorkbenchCode.MATERIAL_NOT_FOUND)
    return found


def create_item(
    subject_id: str,
    *,
    kind: str,
    title: str,
    note: str,
    material_ids: Sequence[str],
    expected_meta_revision: str,
    request_id: str,
) -> dict:
    if kind not in KINDS:
        raise WorkbenchError(WorkbenchCode.INVALID_INPUT)
    clean_title = _clean_name(title, "title", maximum=MAX_TITLE, allow_empty=False)
    clean_note = _clean_note(note)
    digest = _digest(
        "meta_item_create",
        {
            "kind": kind,
            "title": clean_title,
            "note": clean_note,
            "material_ids": list(material_ids),
            "expected_meta_revision": expected_meta_revision,
        },
    )
    prior = _lookup(subject_id, request_id, digest)
    if prior is not None:
        return {**prior, "duplicate": True}
    with _transaction(subject_id):
        inside = _lookup(subject_id, request_id, digest)
        if inside is not None:
            return {**inside, "duplicate": True}
        meta = read_meta(subject_id)
        if meta["revision"] != expected_meta_revision:
            raise WorkbenchError(WorkbenchCode.REVISION_CONFLICT)
        _all, active = _active_materials(subject_id)
        ordered = _validate_active_members(material_ids, kind=kind, active=active)
        if len(meta.get("items") or []) >= MAX_ITEMS:
            raise WorkbenchError(WorkbenchCode.INVALID_INPUT, detail="too many projects")
        if any(
            member.get("material_id") in ordered
            for item in meta.get("items") or []
            for member in item.get("members") or []
        ):
            raise WorkbenchError(WorkbenchCode.INVALID_INPUT, detail="material already belongs to a project")
        now = utc_now()
        item = {
            "item_id": f"itm_{uuid.uuid4()}",
            "kind": kind,
            "title": clean_title,
            "note": clean_note,
            "members": [{"material_id": material_id} for material_id in ordered],
            "created_at": now,
            "updated_at": now,
        }
        item["revision"] = _item_revision(item)
        meta["items"].append(item)
        projection = project(subject_id, meta=meta, materials=active)
        public_item = next(row for row in projection["items"] if row["item_id"] == item["item_id"])
        result = {
            "item": public_item,
            "meta_revision": "",
            "duplicate": False,
        }
        # ``_write`` computes the final revision; store the same value in the
        # replay receipt so a duplicate request has a stable response.
        meta["revision"] = _meta_revision(meta["files"], meta["items"])
        result["meta_revision"] = meta["revision"]
        _write(subject_id, meta, request_id=request_id, digest=digest, result=result)
        return result


def update_item(
    subject_id: str,
    item_id: str,
    *,
    expected_meta_revision: str,
    request_id: str,
    title: Any = ...,
    note: Any = ...,
    kind: Any = ...,
    material_ids: Any = ...,
    position: Any = ...,
) -> dict:
    if ITEM_ID_RE.fullmatch(item_id) is None:
        raise WorkbenchError(WorkbenchCode.MATERIAL_NOT_FOUND)
    changes: dict[str, Any] = {}
    if title is not ...:
        changes["title"] = _clean_name(title, "title", maximum=MAX_TITLE, allow_empty=False)
    if note is not ...:
        changes["note"] = _clean_note(note)
    if kind is not ...:
        if kind not in KINDS:
            raise WorkbenchError(WorkbenchCode.INVALID_INPUT)
        changes["kind"] = str(kind)
    if material_ids is not ...:
        if not isinstance(material_ids, list):
            raise WorkbenchError(WorkbenchCode.INVALID_INPUT, detail="material_ids must be an array")
        changes["material_ids"] = list(material_ids)
    if position is not ...:
        if isinstance(position, bool) or not isinstance(position, int) or position < 0:
            raise WorkbenchError(WorkbenchCode.INVALID_INPUT, detail="position must be non-negative")
        changes["position"] = position
    if not changes:
        raise WorkbenchError(WorkbenchCode.INVALID_INPUT, detail="no presentation field changed")
    digest = _digest(
        "meta_item_update",
        {"item_id": item_id, "changes": changes, "expected_meta_revision": expected_meta_revision},
    )
    prior = _lookup(subject_id, request_id, digest)
    if prior is not None:
        return {**prior, "duplicate": True}
    with _transaction(subject_id):
        inside = _lookup(subject_id, request_id, digest)
        if inside is not None:
            return {**inside, "duplicate": True}
        meta = read_meta(subject_id)
        if meta["revision"] != expected_meta_revision:
            raise WorkbenchError(WorkbenchCode.REVISION_CONFLICT)
        _all, active = _active_materials(subject_id)
        index = next((i for i, row in enumerate(meta["items"]) if row["item_id"] == item_id), None)
        if index is None:
            raise WorkbenchError(WorkbenchCode.MATERIAL_NOT_FOUND)
        item = meta["items"][index]
        old_core = _item_core(item)
        now = utc_now()
        removed_from: list[str] = []
        if "kind" in changes:
            item["kind"] = changes["kind"]
        if "title" in changes:
            item["title"] = changes["title"]
        if "note" in changes:
            item["note"] = changes["note"]
        if "material_ids" in changes:
            ordered = _validate_active_members(
                changes["material_ids"], kind=str(item["kind"]), active=active
            )
            removed_from = _remove_members_from_other_items(
                meta, ordered, target_item_id=item_id, now=now
            )
            item["members"] = [{"material_id": material_id} for material_id in ordered]
        else:
            # A kind change still has to be compatible with every live member.
            live = [
                member["material_id"]
                for member in item.get("members") or []
                if member["material_id"] in active
            ]
            _validate_active_members(live, kind=str(item["kind"]), active=active)
        if changes.get("title") is not None or changes.get("note") is not None or changes.get("kind") is not None or changes.get("material_ids") is not None:
            if _item_core(item) != old_core:
                item["updated_at"] = now
                item["revision"] = _item_revision(item)
        if "position" in changes:
            meta["items"].pop(index)
            target = min(changes["position"], len(meta["items"]))
            meta["items"].insert(target, item)
        projection = project(subject_id, meta=meta, materials=active)
        public_item = next(row for row in projection["items"] if row["item_id"] == item_id)
        meta["revision"] = _meta_revision(meta["files"], meta["items"])
        result = {
            "item": public_item,
            "meta_revision": meta["revision"],
            "removed_from_item_ids": removed_from,
            "duplicate": False,
        }
        _write(subject_id, meta, request_id=request_id, digest=digest, result=result)
        return result


def delete_item(
    subject_id: str,
    item_id: str,
    *,
    expected_meta_revision: str,
    request_id: str,
) -> dict:
    if ITEM_ID_RE.fullmatch(item_id) is None:
        raise WorkbenchError(WorkbenchCode.MATERIAL_NOT_FOUND)
    digest = _digest(
        "meta_item_delete", {"item_id": item_id, "expected_meta_revision": expected_meta_revision}
    )
    prior = _lookup(subject_id, request_id, digest)
    if prior is not None:
        return {**prior, "duplicate": True}
    with _transaction(subject_id):
        inside = _lookup(subject_id, request_id, digest)
        if inside is not None:
            return {**inside, "duplicate": True}
        meta = read_meta(subject_id)
        if meta["revision"] != expected_meta_revision:
            raise WorkbenchError(WorkbenchCode.REVISION_CONFLICT)
        item = next((row for row in meta["items"] if row["item_id"] == item_id), None)
        if item is None:
            raise WorkbenchError(WorkbenchCode.MATERIAL_NOT_FOUND)
        kept = [member["material_id"] for member in item.get("members") or []]
        meta["items"] = [row for row in meta["items"] if row["item_id"] != item_id]
        meta["revision"] = _meta_revision(meta["files"], meta["items"])
        result = {
            "deleted_item_id": item_id,
            "meta_revision": meta["revision"],
            "kept_material_ids": kept,
            "duplicate": False,
        }
        _write(subject_id, meta, request_id=request_id, digest=digest, result=result)
        return result


def update_file_presentation(
    subject_id: str,
    material_id: str,
    *,
    expected_meta_revision: str,
    request_id: str,
    updates: Mapping[str, Any],
) -> dict:
    if MATERIAL_ID_RE.fullmatch(material_id) is None:
        raise WorkbenchError(WorkbenchCode.MATERIAL_NOT_FOUND)
    allowed = {"display_name", "note"}
    if not updates or any(key not in allowed for key in updates):
        raise WorkbenchError(WorkbenchCode.INVALID_INPUT, detail="no presentation field changed")
    normalized: dict[str, Any] = {}
    if "display_name" in updates:
        raw = updates["display_name"]
        normalized["display_name"] = (
            None if raw is None else _clean_name(raw, "display_name", maximum=MAX_TITLE, allow_empty=True)
        )
        if normalized["display_name"] == "":
            normalized["display_name"] = None
    if "note" in updates:
        normalized["note"] = _clean_note(updates["note"])
    digest = _digest(
        "meta_file_update",
        {"material_id": material_id, "updates": normalized, "expected_meta_revision": expected_meta_revision},
    )
    prior = _lookup(subject_id, request_id, digest)
    if prior is not None:
        return {**prior, "duplicate": True}
    with _transaction(subject_id):
        inside = _lookup(subject_id, request_id, digest)
        if inside is not None:
            return {**inside, "duplicate": True}
        meta = read_meta(subject_id)
        if meta["revision"] != expected_meta_revision:
            raise WorkbenchError(WorkbenchCode.REVISION_CONFLICT)
        _all, active = _active_materials(subject_id)
        if material_id not in active:
            raise WorkbenchError(WorkbenchCode.MATERIAL_NOT_FOUND)
        _file_updates(meta, [{"material_id": material_id, **normalized}], now=utc_now())
        meta["revision"] = _meta_revision(meta["files"], meta["items"])
        projection = project(subject_id, meta=meta, materials=active)
        result = {
            "material_id": material_id,
            "presentation": projection["presentations"].get(material_id) or public_file(None),
            "meta_revision": meta["revision"],
            "duplicate": False,
        }
        _write(subject_id, meta, request_id=request_id, digest=digest, result=result)
        return result


def export_projection(subject_id: str) -> dict:
    """Metadata as stored for the ZIP, without any host path or request cache."""
    return read_meta(subject_id)


__all__ = [
    "ITEM_ID_RE",
    "MAX_ITEMS",
    "MAX_MEMBERS",
    "MAX_NOTE",
    "MAX_TITLE",
    "META_EMPTY_REVISION",
    "META_NAME",
    "REQUESTS_NAME",
    "apply_upload_metadata",
    "create_item",
    "delete_item",
    "export_projection",
    "file_presentation",
    "get_item",
    "list_items",
    "meta_path",
    "project",
    "public_file",
    "read_meta",
    "update_file_presentation",
    "update_item",
]
