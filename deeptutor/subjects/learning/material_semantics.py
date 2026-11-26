"""C09 material learning semantics: role, inheritance and range bindings.

The presentation layer owns file names/notes and project membership.  This
module owns only semantic values in ``learning/material_learning_meta.json``:
explicit file roles, project roles, and course-node bindings.  Effective roles
are always projected from current presentation membership, so moving a file
out of a project cannot leave a stale inherited role.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any, Mapping, Sequence

from deeptutor.subjects import (
    json_store,
    material_catalog,
    material_presentation,
    material_text,
    store,
)
from deeptutor.subjects.learning import contracts, course_tree
from deeptutor.subjects.learning.repository import (
    RepositoryIdempotencyConflict,
    RepositoryRevisionConflict,
)
from deeptutor.subjects.workbench_contracts import require_uuid4
from deeptutor.subjects.workbench_errors import WorkbenchCode, WorkbenchError

SCHEMA_VERSION = 1
EMPTY_REVISION = "mlm_empty"
META_FILE = "learning/material_learning_meta.json"
MAX_BINDINGS = 100
REQUESTS_LIMIT = 200


def _invalid(detail: str) -> WorkbenchError:
    return WorkbenchError(WorkbenchCode.INVALID_INPUT, detail=detail)


def _path(subject_id: str) -> Path:
    root = store.subject_dir(subject_id)
    return json_store.confined(root, root / META_FILE)


def _canonical(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)


def _digest(value: Any) -> str:
    return hashlib.sha256(_canonical(value).encode("utf-8")).hexdigest()


def _revision(value: Any, previous: str = "") -> str:
    return "mlmrev_" + hashlib.sha256(
        _canonical({"value": value, "previous": previous}).encode("utf-8")
    ).hexdigest()[:32]


def _empty() -> dict[str, Any]:
    return {
        "schema_version": SCHEMA_VERSION,
        "revision": EMPTY_REVISION,
        "files": {},
        "projects": {},
        "requests": {},
    }


def _load(subject_id: str) -> dict[str, Any]:
    course_tree._assert_no_pending(subject_id)
    path = _path(subject_id)
    text = json_store._read_text(path)
    course_tree._assert_no_pending(subject_id)
    if text is None:
        return _empty()
    try:
        payload = json.loads(text)
    except Exception as exc:
        raise WorkbenchError(WorkbenchCode.STORAGE_ERROR, cause=exc) from exc
    if (
        not isinstance(payload, dict)
        or set(payload) != {"schema_version", "revision", "files", "projects", "requests"}
        or payload.get("schema_version") != SCHEMA_VERSION
        or not isinstance(payload.get("files"), dict)
        or not isinstance(payload.get("projects"), dict)
        or not isinstance(payload.get("requests"), dict)
    ):
        raise WorkbenchError(WorkbenchCode.STORAGE_ERROR)
    try:
        for material_id, row in payload["files"].items():
            if not isinstance(material_id, str) or not isinstance(row, dict) or set(row) - {"role", "bindings"}:
                raise ValueError("invalid file semantics")
            if row.get("role") is not None and row["role"] not in contracts.MATERIAL_ROLES:
                raise ValueError("invalid role")
            if not isinstance(row.get("bindings", []), list) or len(row.get("bindings", [])) > MAX_BINDINGS:
                raise ValueError("invalid bindings")
            for binding in row.get("bindings", []):
                validated = contracts.validate_material_binding(binding)
                if validated["material_id"] != material_id:
                    raise ValueError("binding material mismatch")
        for row in payload["projects"].values():
            if not isinstance(row, dict) or set(row) - {"role"} or (row.get("role") is not None and row["role"] not in contracts.MATERIAL_ROLES):
                raise ValueError("invalid project semantics")
        if not isinstance(payload.get("revision"), str) or not payload["revision"]:
            raise ValueError("invalid revision")
        for request_id, row in payload["requests"].items():
            if not isinstance(request_id, str) or not isinstance(row, dict) or not isinstance(row.get("digest"), str) or not isinstance(row.get("result"), dict):
                raise ValueError("invalid request")
    except Exception as exc:
        raise WorkbenchError(WorkbenchCode.STORAGE_ERROR, cause=exc) from exc
    return payload


def _save(subject_id: str, payload: Mapping[str, Any]) -> None:
    path = _path(subject_id)
    json_store.make_directory(path.parent)
    json_store.atomic_write_object(path, dict(payload))


def _request_lookup(payload: Mapping[str, Any], request_id: str, digest: str) -> dict[str, Any] | None:
    row = (payload.get("requests") or {}).get(request_id)
    if row is None:
        return None
    if not isinstance(row, Mapping) or row.get("digest") != digest:
        raise RepositoryIdempotencyConflict()
    result = row.get("result")
    return dict(result) if isinstance(result, Mapping) else None


def _remember(payload: dict[str, Any], request_id: str, digest: str, result: Mapping[str, Any]) -> None:
    requests = payload.setdefault("requests", {})
    requests[request_id] = {"digest": digest, "result": dict(result)}
    if len(requests) > REQUESTS_LIMIT:
        for key, _value in sorted(requests.items())[: len(requests) - REQUESTS_LIMIT]:
            requests.pop(key, None)


def _role(value: Any, *, nullable: bool = True) -> str | None:
    if value is None:
        if nullable:
            return None
        raise _invalid("role 不能为空")
    if not isinstance(value, str) or value not in contracts.MATERIAL_ROLES:
        raise _invalid("材料 role 非法")
    return value


def _scope(value: Any) -> dict[str, Any]:
    if not isinstance(value, Mapping):
        raise _invalid("绑定范围必须是对象")
    kind = value.get("kind")
    if kind == "whole":
        if set(value) != {"kind"}:
            raise _invalid("whole 范围不能带其他字段")
        return {"kind": "whole"}
    if kind != "range":
        raise _invalid("source_scope.kind 必须是 whole 或 range")
    if set(value) != {"kind", "locator"}:
        raise _invalid("range 范围字段非法")
    try:
        locator = contracts.validate_locator(value["locator"], "binding.locator")
    except Exception as exc:
        raise _invalid("绑定 locator 非法") from exc
    if locator["kind"] == "unlocated":
        raise _invalid("范围绑定必须可定位")
    return {"kind": "range", "locator": locator}


def _presentation(subject_id: str) -> dict[str, Any]:
    return material_presentation.read_meta(subject_id)


def _current_text(record: Mapping[str, Any]) -> dict[str, Any]:
    return material_text.current_text_identity(str(record["subject_id"]), str(record["material_id"]), record=record)


def _source_revision(record: Mapping[str, Any], scope: Mapping[str, Any]) -> str:
    if scope["kind"] == "whole":
        return str(record.get("revision") or "")
    text = _current_text(record)
    return f"{record.get('revision') or ''}@{text['text_revision']}@{text['effective_text_signature']}"


def _validate_range(record: Mapping[str, Any], scope: Mapping[str, Any]) -> None:
    if scope["kind"] == "whole":
        return
    effective = material_text.resolve_material_text(str(record["subject_id"]), str(record["material_id"]), record=record)
    blocks = effective.get("blocks") or []
    if effective.get("status") != "available" or not blocks:
        raise _invalid("当前来源不可定位")
    loc = scope["locator"]
    kind = loc["kind"]
    if kind in ("page", "slide"):
        valid = any(block.get(kind) == loc[kind] for block in blocks)
    elif kind == "text_range":
        # C02 text offsets are block-relative; without a block id the only
        # unambiguous source is a single current block.
        valid = len(blocks) == 1 and loc["end"] <= len(str(blocks[0].get("text") or ""))
    elif kind == "time_range":
        ranges = [block.get("time_range") for block in blocks if isinstance(block.get("time_range"), Mapping)]
        valid = any(r.get("start_ms", -1) <= loc["start_ms"] and r.get("end_ms", -1) >= loc["end_ms"] for r in ranges)
    elif kind == "image_region":
        # SourceAnchor does not carry a region, so no reference can verify it.
        valid = False
    else:
        valid = False
    if not valid:
        raise _invalid("范围不属于当前可定位来源")


def _binding_id(material_id: str, node_id: str, scope: Mapping[str, Any]) -> str:
    raw = f"{material_id}\0{node_id}\0{_canonical(scope)}"
    return "bnd_" + hashlib.sha256(raw.encode("utf-8")).hexdigest()[:24]


def _binding(
    material_id: str,
    node_id: str,
    scope: Mapping[str, Any],
    record: Mapping[str, Any],
) -> dict[str, Any]:
    return {
        "id": _binding_id(material_id, node_id, scope),
        "material_id": material_id,
        "course_node_id": node_id,
        "source_scope": dict(scope),
        "source_revision": _source_revision(record, scope),
        "validity": "current",
    }


def _validate_material(subject_id: str, material_id: str) -> dict[str, Any]:
    try:
        record, _revision, _legacy = material_catalog.find_material(subject_id, material_id)
    except WorkbenchError as exc:
        raise _invalid("材料不存在") from exc
    if record.get("deleted"):
        raise _invalid("材料已删除")
    return record


def _validate_node(subject_id: str, node_id: str) -> None:
    if not isinstance(node_id, str) or node_id not in course_tree.tree_node_ids(subject_id):
        raise _invalid("课程节点不存在")


def _presentation_items(subject_id: str) -> dict[str, dict[str, Any]]:
    return {
        str(item["item_id"]): dict(item)
        for item in _presentation(subject_id).get("items") or []
        if isinstance(item, Mapping) and item.get("item_id")
    }


def _project_for_material(subject_id: str, material_id: str, meta: Mapping[str, Any] | None = None) -> str | None:
    meta = dict(meta or _presentation(subject_id))
    for item in meta.get("items") or []:
        if not isinstance(item, Mapping):
            continue
        if any(str(row.get("material_id")) == material_id for row in item.get("members") or []):
            return str(item.get("item_id") or "") or None
    return None


def _binding_valid(
    subject_id: str,
    binding: Mapping[str, Any],
    *,
    record: Mapping[str, Any] | None,
    node_ids: set[str],
) -> str:
    if record is None or record.get("deleted"):
        return "deleted"
    node_id = str(binding.get("course_node_id") or "")
    if node_id not in node_ids:
        return "stale"
    scope = binding.get("source_scope")
    if not isinstance(scope, Mapping):
        return "stale"
    if scope.get("kind") == "range" and (scope.get("locator") or {}).get("kind") == "image_region":
        return "stale"
    return "current" if str(binding.get("source_revision") or "") == _source_revision(record, scope) else "stale"


def _public_meta(
    subject_id: str,
    material_id: str,
    record: Mapping[str, Any] | None,
    *,
    file_row: Mapping[str, Any] | None,
    project_role: str | None,
    project_id: str | None,
    item_note: str,
    node_ids: set[str],
) -> dict[str, Any]:
    explicit = file_row.get("role") if isinstance(file_row, Mapping) else None
    if explicit is not None:
        role = str(explicit)
        source = "explicit"
    elif project_role is not None:
        role = str(project_role)
        source = "inherited"
    else:
        role = "unspecified"
        source = "default"
    bindings = []
    for raw in (file_row or {}).get("bindings") or []:
        if not isinstance(raw, Mapping):
            continue
        normalized = {
            "id": str(raw.get("id") or ""),
            "material_id": material_id,
            "course_node_id": str(raw.get("course_node_id") or ""),
            "source_scope": dict(raw.get("source_scope") or {}),
            "source_revision": str(raw.get("source_revision") or ""),
            "validity": _binding_valid(subject_id, raw, record=record, node_ids=node_ids),
        }
        try:
            bindings.append(contracts.validate_material_binding(normalized))
        except Exception as exc:
            raise WorkbenchError(WorkbenchCode.STORAGE_ERROR, cause=exc) from exc
    value = {
        "material_id": material_id,
        "role": role,
        "role_source": source,
        "note": str(item_note or ""),
        "bindings": bindings,
        "revision": _revision(
            {
                "role": role,
                "role_source": source,
                "note": str(item_note or ""),
                "bindings": bindings,
                "project_id": project_id,
            }
        ),
    }
    try:
        return contracts.validate_material_learning_meta(value)
    except Exception as exc:
        raise WorkbenchError(WorkbenchCode.STORAGE_ERROR, cause=exc) from exc



def read_revision(subject_id: str) -> str:
    """Cheap current semantics revision; read-only and creation-free."""
    return str(_load(subject_id).get("revision") or EMPTY_REVISION)


def effective_material(
    subject_id: str,
    material_id: str,
    *,
    record: Mapping[str, Any] | None = None,
    presentation_meta: Mapping[str, Any] | None = None,
    semantic_payload: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    record = dict(record) if record is not None else _validate_material(subject_id, material_id)
    meta = dict(presentation_meta or _presentation(subject_id))
    payload = dict(semantic_payload or _load(subject_id))
    project_id = _project_for_material(subject_id, material_id, meta)
    project_role = None
    if project_id is not None:
        project = (payload.get("projects") or {}).get(project_id)
        if isinstance(project, Mapping):
            project_role = project.get("role")
    note = ""
    files = meta.get("files") if isinstance(meta.get("files"), Mapping) else {}
    row = files.get(material_id) if isinstance(files, Mapping) else None
    if isinstance(row, Mapping):
        note = str(row.get("note") or "")
    return _public_meta(
        subject_id,
        material_id,
        record,
        file_row=(payload.get("files") or {}).get(material_id),
        project_role=project_role,
        project_id=project_id,
        item_note=note,
        node_ids=course_tree.tree_node_ids(subject_id),
    )


def effective_material_map(
    subject_id: str,
    *,
    materials: Mapping[str, Mapping[str, Any]] | None = None,
    presentation_meta: Mapping[str, Any] | None = None,
    semantic_payload: Mapping[str, Any] | None = None,
    include_deleted: bool = False,
) -> dict[str, dict[str, Any]]:
    meta = dict(presentation_meta or _presentation(subject_id))
    payload = dict(semantic_payload or _load(subject_id))
    node_ids = course_tree.tree_node_ids(subject_id)
    if materials is None:
        rows, _revision, _legacy = material_catalog.effective_materials(subject_id)
        materials = {str(row["material_id"]): row for row in rows}
    out = {}
    for material_id, record in materials.items():
        if record.get("deleted") and not include_deleted:
            continue
        project_id = _project_for_material(subject_id, material_id, meta)
        project_role = None
        if project_id is not None:
            project = (payload.get("projects") or {}).get(project_id)
            if isinstance(project, Mapping):
                project_role = project.get("role")
        files = meta.get("files") if isinstance(meta.get("files"), Mapping) else {}
        file_row = files.get(material_id) if isinstance(files, Mapping) else None
        note = str(file_row.get("note") or "") if isinstance(file_row, Mapping) else ""
        out[material_id] = _public_meta(
            subject_id,
            material_id,
            record,
            file_row=(payload.get("files") or {}).get(material_id),
            project_role=project_role,
            project_id=project_id,
            item_note=note,
            node_ids=node_ids,
        )
    return out


def _binding_locator_projection(record: Mapping[str, Any], binding: Mapping[str, Any]) -> dict[str, str] | None:
    """Expose only a verified block identity; never extend the frozen binding."""
    scope = binding.get("source_scope") or {}
    locator = scope.get("locator") or {}
    if binding.get("validity") != "current" or scope.get("kind") != "range" or locator.get("kind") != "text_range":
        return None
    effective = material_text.resolve_material_text(str(record["subject_id"]), str(record["material_id"]), record=record)
    blocks = effective.get("blocks") or []
    if effective.get("status") != "available" or len(blocks) != 1:
        return None
    block = blocks[0]
    if not isinstance(block.get("id"), str) or not block["id"] or locator["end"] > len(str(block.get("text") or "")):
        return None
    # Check the same revision that was validated for this binding.
    revision = f"{record.get('revision') or ''}@{effective.get('text_revision')}@{effective.get('effective_text_signature')}"
    if binding.get("source_revision") != revision:
        return None
    return {"block_id": block["id"]}


def overview(subject_id: str) -> dict[str, Any]:
    payload = _load(subject_id)
    meta = _presentation(subject_id)
    rows, _revision, _legacy = material_catalog.effective_materials(
        subject_id, include_deleted=True
    )
    materials = effective_material_map(
        subject_id,
        materials={str(row["material_id"]): row for row in rows},
        presentation_meta=meta,
        semantic_payload=payload,
        include_deleted=True,
    )
    records = {str(row["material_id"]): row for row in rows}
    binding_locations = {}
    for material_id, meta in materials.items():
        for binding in meta.get("bindings") or []:
            location = _binding_locator_projection(records[material_id], binding)
            if location is not None:
                binding_locations[binding["id"]] = location
    items = _presentation_items(subject_id)
    projects = {}
    for item_id, item in items.items():
        project = (payload.get("projects") or {}).get(item_id)
        projects[item_id] = {
            "item_id": item_id,
            "title": str(item.get("title") or ""),
            "role": project.get("role") if isinstance(project, Mapping) else None,
            "member_ids": [str(row.get("material_id")) for row in item.get("members") or []],
        }
    return {
        "revision": str(payload.get("revision") or EMPTY_REVISION),
        "materials": materials,
        "binding_locations": binding_locations,
        "deleted_material_ids": sorted(
            str(row["material_id"]) for row in rows if row.get("deleted")
        ),
        "projects": projects,
        "bindings": [
            binding
            for material in materials.values()
            for binding in material.get("bindings") or []
        ],
    }


def binding_count(subject_id: str, node_id: str) -> int:
    payload = _load(subject_id)
    return sum(
        1
        for row in (payload.get("files") or {}).values()
        if isinstance(row, Mapping)
        for binding in row.get("bindings") or []
        if isinstance(binding, Mapping) and str(binding.get("course_node_id") or "") == node_id
    )


def bindings_for_node(subject_id: str, node_id: str) -> list[dict[str, Any]]:
    overview_data = overview(subject_id)
    return [row for row in overview_data["bindings"] if row["course_node_id"] == node_id]


def material_ids_for_node(subject_id: str, node_id: str) -> list[str]:
    return sorted({row["material_id"] for row in bindings_for_node(subject_id, node_id) if row.get("validity") == "current"})


def rebind_after_node_delete(
    subject_id: str,
    node_id: str,
    *,
    action: str,
    target_node_id: str | None,
) -> None:
    """Internal hook used inside the course-tree transaction."""
    if action not in ("unbind", "reparent"):
        raise _invalid("绑定删除动作非法")
    if action == "reparent":
        if not target_node_id or target_node_id == node_id:
            raise _invalid("绑定重挂目标非法")
        _validate_node(subject_id, target_node_id)
    payload = _load(subject_id)
    if prepare_rebind_after_node_delete(payload, node_id, action=action, target_node_id=target_node_id):
        _save(subject_id, payload)


def prepare_rebind_after_node_delete(
    payload: dict[str, Any], node_id: str, *, action: str, target_node_id: str | None
) -> bool:
    """Apply a validated tree deletion to a staged semantic payload."""
    if action not in ("unbind", "reparent") or (action == "reparent" and not target_node_id):
        raise _invalid("绑定删除动作非法")
    changed = False
    for material_id, row in (payload.get("files") or {}).items():
        if not isinstance(row, dict):
            continue
        kept = []
        for binding in row.get("bindings") or []:
            if not isinstance(binding, dict) or binding.get("course_node_id") != node_id:
                kept.append(binding)
                continue
            changed = True
            if action == "reparent":
                binding = {**binding, "course_node_id": target_node_id}
                binding["id"] = _binding_id(material_id, str(target_node_id), binding["source_scope"])
                if not any(item.get("id") == binding["id"] for item in kept if isinstance(item, dict)):
                    kept.append(binding)
        row["bindings"] = kept
    if changed:
        payload["revision"] = _revision(
            {"files": payload.get("files"), "projects": payload.get("projects")},
            str(payload.get("revision") or ""),
        )
    return changed


def _validate_commands(subject_id: str, commands: Sequence[Mapping[str, Any]], payload: Mapping[str, Any]) -> list[dict[str, Any]]:
    if not isinstance(commands, Sequence) or isinstance(commands, (str, bytes)) or not commands:
        raise _invalid("语义命令不能为空")
    if len(commands) > 200:
        raise _invalid("语义命令过多")
    course_tree.tree_node_ids(subject_id)
    items = _presentation_items(subject_id)
    out = []
    for raw in commands:
        if not isinstance(raw, Mapping):
            raise _invalid("语义命令必须是对象")
        action = str(raw.get("action") or "")
        if action == "set_role":
            if set(raw) - {"action", "material_id", "role"}:
                raise _invalid("set_role 字段非法")
            material_id = str(raw.get("material_id") or "")
            _validate_material(subject_id, material_id)
            out.append({"action": action, "material_id": material_id, "role": _role(raw.get("role"))})
        elif action == "set_project_role":
            if set(raw) - {"action", "item_id", "role"}:
                raise _invalid("set_project_role 字段非法")
            item_id = str(raw.get("item_id") or "")
            if item_id not in items:
                raise _invalid("项目不存在")
            out.append({"action": action, "item_id": item_id, "role": _role(raw.get("role"))})
        elif action == "set_bindings":
            if set(raw) - {"action", "material_id", "bindings", "preserve_existing_ranges", "preserve_range_ids"}:
                raise _invalid("set_bindings 字段非法")
            preserve_ranges = bool(raw.get("preserve_existing_ranges"))
            preserve_ids = raw.get("preserve_range_ids", [])
            if not isinstance(preserve_ids, list) or any(not isinstance(x, str) for x in preserve_ids) or len(set(preserve_ids)) != len(preserve_ids):
                raise _invalid("preserve_range_ids 非法")
            material_id = str(raw.get("material_id") or "")
            record = _validate_material(subject_id, material_id)
            bindings = raw.get("bindings")
            if not isinstance(bindings, list) or len(bindings) > MAX_BINDINGS:
                raise _invalid("bindings 必须是有限数组")
            normalized = []
            seen: set[str] = set()
            for binding in bindings:
                if not isinstance(binding, Mapping):
                    raise _invalid("binding 必须是对象")
                node_id = str(binding.get("course_node_id") or "")
                _validate_node(subject_id, node_id)
                scope = _scope(binding.get("source_scope"))
                _validate_range(record, scope)
                row = _binding(material_id, node_id, scope, record)
                if row["id"] in seen:
                    raise _invalid("重复绑定")
                seen.add(row["id"])
                normalized.append(row)
            if preserve_ranges or preserve_ids:
                existing = (payload.get("files") or {}).get(material_id)
                for row in (existing or {}).get("bindings") or []:
                    if not isinstance(row, Mapping):
                        continue
                    scope = row.get("source_scope")
                    if not isinstance(scope, Mapping) or scope.get("kind") != "range":
                        continue
                    if not preserve_ranges and row.get("id") not in preserve_ids:
                        continue
                    if str(row.get("id") or "") in seen:
                        continue
                    normalized.append(dict(row))
                    seen.add(str(row.get("id") or ""))
            if len(normalized) > MAX_BINDINGS or not set(preserve_ids).issubset(seen):
                raise _invalid("保留的范围绑定非法")
            out.append({"action": action, "material_id": material_id, "bindings": normalized})
        else:
            raise _invalid("未知语义命令")
    return out


def apply_commands(
    subject_id: str,
    *,
    request_id: str,
    expected_revision: str,
    commands: Sequence[Mapping[str, Any]],
) -> dict[str, Any]:
    request_id = require_uuid4(request_id)
    if not isinstance(expected_revision, str) or not expected_revision:
        raise _invalid("expected_revision 非法")
    if not isinstance(commands, Sequence) or isinstance(commands, (str, bytes)) or not commands or len(commands) > 200 or any(not isinstance(row, Mapping) for row in commands):
        raise _invalid("语义命令必须是有限对象数组")
    digest = _digest(
        {
            "expected_revision": expected_revision,
            "commands": [dict(row) for row in commands],
        }
    )
    root = store.subject_dir(subject_id)
    with json_store.json_transaction(root):
        course_tree._recover_pending(subject_id)
        payload = _load(subject_id)
        prior = _request_lookup(payload, request_id, digest)
        if prior is not None:
            return {**prior, "duplicate": True}
        current = str(payload.get("revision") or EMPTY_REVISION)
        expected = EMPTY_REVISION if expected_revision == "new" else expected_revision
        if current != expected:
            raise RepositoryRevisionConflict(current)
        normalized = _validate_commands(subject_id, commands, payload)
        for command in normalized:
            if command["action"] == "set_role":
                row = payload["files"].setdefault(command["material_id"], {"bindings": []})
                row["role"] = command["role"]
            elif command["action"] == "set_project_role":
                row = payload["projects"].setdefault(command["item_id"], {})
                row["role"] = command["role"]
            elif command["action"] == "set_bindings":
                row = payload["files"].setdefault(command["material_id"], {"bindings": []})
                row["bindings"] = command["bindings"]
        revision = _revision(
            {"files": payload["files"], "projects": payload["projects"]},
            current,
        )
        payload["revision"] = revision
        presentation = _presentation(subject_id)
        result = {
            "revision": revision,
            "materials": effective_material_map(
                subject_id,
                presentation_meta=presentation,
                semantic_payload=payload,
            ),
            "projects": {
                item_id: {
                    "item_id": item_id,
                    "role": (payload.get("projects") or {}).get(item_id, {}).get("role")
                    if isinstance((payload.get("projects") or {}).get(item_id), Mapping)
                    else None,
                }
                for item_id in {
                    str(item["item_id"])
                    for item in presentation.get("items") or []
                    if isinstance(item, Mapping) and item.get("item_id")
                }
            },
        }
        result["duplicate"] = False
        _remember(payload, request_id, digest, result)
        _save(subject_id, payload)
        return result


__all__ = [
    "EMPTY_REVISION",
    "META_FILE",
    "apply_commands",
    "binding_count",
    "bindings_for_node",
    "effective_material",
    "effective_material_map",
    "material_ids_for_node",
    "overview",
    "rebind_after_node_delete",
]
