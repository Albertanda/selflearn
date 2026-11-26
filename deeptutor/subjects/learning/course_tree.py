"""C09 course structure: one scoped, atomic tree per subject.

The tree is deliberately independent of material presentation projects and of
file order.  A subject with no tree is a valid empty tree; reads never create
``course_structure.json``.  Every mutation is a small command list validated as
a whole before the file is atomically replaced.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import re
from pathlib import Path
from typing import Any, Mapping, Sequence
import uuid

from deeptutor.subjects import json_store, store
from deeptutor.subjects.learning import contracts
from deeptutor.subjects.learning.repository import (
    RepositoryIdempotencyConflict,
    RepositoryRevisionConflict,
)
from deeptutor.subjects.workbench_contracts import require_uuid4
from deeptutor.subjects.workbench_errors import WorkbenchCode, WorkbenchError

SCHEMA_VERSION = 1
EMPTY_REVISION = "tree_empty"
MAX_NODES = 2000
MAX_DEPTH = 8
TREE_FILE = "learning/course_structure.json"
REQUESTS_LIMIT = 200
logger = logging.getLogger(__name__)
JOURNAL_FILE = "learning/course_tree_transaction.json"


def _invalid(detail: str) -> WorkbenchError:
    return WorkbenchError(WorkbenchCode.INVALID_INPUT, detail=detail)


def _path(subject_id: str) -> Path:
    root = store.subject_dir(subject_id)
    return json_store.confined(root, root / TREE_FILE)


def _canonical(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)


def _digest(value: Any) -> str:
    return hashlib.sha256(_canonical(value).encode("utf-8")).hexdigest()


def _tree_revision(nodes: Sequence[Mapping[str, Any]], previous: str) -> str:
    payload = {"nodes": list(nodes), "previous": previous}
    return "trev_" + hashlib.sha256(_canonical(payload).encode("utf-8")).hexdigest()[:32]


def _node_revision(node: Mapping[str, Any]) -> str:
    content = {key: node.get(key) for key in ("id", "parent_id", "title", "order", "node_kind")}
    return "cnrev_" + hashlib.sha256(_canonical(content).encode("utf-8")).hexdigest()[:28]


def _empty() -> dict[str, Any]:
    return {
        "schema_version": SCHEMA_VERSION,
        "revision": EMPTY_REVISION,
        "nodes": [],
        "requests": {},
    }


def _load(subject_id: str) -> dict[str, Any]:
    _assert_no_pending(subject_id)
    payload = _load_unlocked(subject_id)
    _assert_no_pending(subject_id)
    return payload


def _load_unlocked(subject_id: str) -> dict[str, Any]:
    path = _path(subject_id)
    text = json_store._read_text(path)
    if text is None:
        return _empty()
    try:
        payload = json.loads(text)
    except Exception as exc:
        raise WorkbenchError(WorkbenchCode.STORAGE_ERROR, cause=exc) from exc
    if not isinstance(payload, dict) or set(payload) != {"schema_version", "revision", "nodes", "requests"}:
        raise WorkbenchError(WorkbenchCode.STORAGE_ERROR)
    if payload.get("schema_version") != SCHEMA_VERSION:
        raise WorkbenchError(WorkbenchCode.STORAGE_ERROR)
    if not isinstance(payload.get("nodes"), list) or not isinstance(payload.get("requests"), dict):
        raise WorkbenchError(WorkbenchCode.STORAGE_ERROR)
    try:
        nodes = contracts.validate_course_tree(payload["nodes"])
    except Exception as exc:
        raise WorkbenchError(WorkbenchCode.STORAGE_ERROR, cause=exc) from exc
    return {
        "schema_version": SCHEMA_VERSION,
        "revision": str(payload.get("revision") or EMPTY_REVISION),
        "nodes": nodes,
        "requests": payload["requests"],
    }


def _save(subject_id: str, payload: Mapping[str, Any]) -> None:
    path = _path(subject_id)
    json_store.make_directory(path.parent)
    json_store.atomic_write_object(path, dict(payload))


def _assert_no_pending(subject_id: str) -> None:
    root = store.subject_dir(subject_id)
    journal = json_store.confined(root, root / JOURNAL_FILE)
    if json_store._read_text(journal) is not None:
        raise WorkbenchError(WorkbenchCode.STORAGE_ERROR, detail="课程事务等待恢复")


def _validate_intent(intent: Any) -> tuple[dict[str, Any], dict[str, Any]]:
    if not isinstance(intent, dict) or set(intent) != {"tree", "semantics", "digest"}:
        raise ValueError("invalid tree transaction")
    tree, semantics = intent["tree"], intent["semantics"]
    if not isinstance(tree, dict) or not isinstance(semantics, dict):
        raise ValueError("invalid transaction payload")
    if not isinstance(intent["digest"], str) or intent["digest"] != _digest({"tree": tree, "semantics": semantics}):
        raise ValueError("transaction checksum mismatch")
    if set(tree) != {"schema_version", "revision", "nodes", "requests"} or tree["schema_version"] != SCHEMA_VERSION:
        raise ValueError("invalid tree payload")
    if not isinstance(tree["revision"], str) or not tree["revision"] or not isinstance(tree["nodes"], list):
        raise ValueError("invalid tree revision or nodes")
    nodes = _validate_nodes(tree["nodes"])
    node_ids = {node["id"] for node in nodes}
    if set(semantics) != {"schema_version", "revision", "files", "projects", "requests"} or semantics["schema_version"] != SCHEMA_VERSION:
        raise ValueError("invalid semantic payload")
    if not isinstance(semantics["revision"], str) or not semantics["revision"]:
        raise ValueError("invalid semantic revision")
    for payload in (tree, semantics):
        requests = payload["requests"]
        if not isinstance(requests, dict):
            raise ValueError("invalid request receipts")
        for key, receipt in requests.items():
            if not isinstance(key, str) or not isinstance(receipt, dict) or set(receipt) != {"digest", "result"} or not isinstance(receipt["digest"], str) or re.fullmatch(r"[0-9a-f]{64}", receipt["digest"]) is None or not isinstance(receipt["result"], dict):
                raise ValueError("invalid request receipt")
            require_uuid4(key)
            result = receipt["result"]
            if payload is tree:
                if set(result) != {"schema_version", "revision", "nodes", "roots", "count", "duplicate"} or result["schema_version"] != SCHEMA_VERSION or not isinstance(result["revision"], str) or not isinstance(result["nodes"], list) or result["duplicate"] is not False:
                    raise ValueError("invalid tree receipt")
                historical_nodes = _validate_nodes(result["nodes"])
                if result["count"] != len(historical_nodes) or result["roots"] != _nested(historical_nodes):
                    raise ValueError("invalid tree receipt projection")
            elif set(result) != {"revision", "materials", "projects", "duplicate"} or not isinstance(result["revision"], str) or not isinstance(result["materials"], dict) or not isinstance(result["projects"], dict) or result["duplicate"] is not False:
                raise ValueError("invalid semantic receipt")
    if not isinstance(semantics["files"], dict) or not isinstance(semantics["projects"], dict):
        raise ValueError("invalid semantic collections")
    for material_id, row in semantics["files"].items():
        if not isinstance(material_id, str) or not isinstance(row, dict) or set(row) - {"role", "bindings"} or not isinstance(row.get("bindings"), list):
            raise ValueError("invalid material semantics")
        if row.get("role") is not None and row["role"] not in contracts.MATERIAL_ROLES:
            raise ValueError("invalid material role")
        seen = set()
        for binding in row["bindings"]:
            binding = contracts.validate_material_binding(binding)
            if binding["material_id"] != material_id or binding["course_node_id"] not in node_ids or binding["id"] in seen:
                raise ValueError("invalid binding reference")
            seen.add(binding["id"])
    for project_id, row in semantics["projects"].items():
        if not isinstance(project_id, str) or not isinstance(row, dict) or set(row) - {"role"} or (row.get("role") is not None and row["role"] not in contracts.MATERIAL_ROLES):
            raise ValueError("invalid project semantics")
    return tree, semantics


def _recover_pending(subject_id: str) -> None:
    """Finish a durable tree/semantic commit while holding the subject lock."""
    from deeptutor.subjects.learning import material_semantics

    root = store.subject_dir(subject_id)
    journal = json_store.confined(root, root / JOURNAL_FILE)
    text = json_store._read_text(journal)
    if text is None:
        return
    try:
        tree, semantics = _validate_intent(json.loads(text))
    except Exception as exc:
        raise WorkbenchError(WorkbenchCode.STORAGE_ERROR, cause=exc) from exc
    material_semantics._save(subject_id, semantics)
    _save(subject_id, tree)
    journal.unlink()
    directory_fd = os.open(journal.parent, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
    try:
        os.fsync(directory_fd)
    finally:
        os.close(directory_fd)


def recover_pending(subject_id: str) -> None:
    """Finish an interrupted commit from a write/startup recovery context."""
    with json_store.json_transaction(store.subject_dir(subject_id)):
        _recover_pending(subject_id)


def recover_all_visible_workspaces() -> int:
    """Recover pending transactions for registered, visible subjects only."""
    total = 0
    try:
        root = store.subjects_root()
        if not root.is_dir():
            return 0
        children = sorted(root.iterdir())
    except Exception:
        logger.warning("Could not enumerate course transaction recovery", exc_info=True)
        return 0
    for child in children:
        try:
            if child.is_symlink() or not child.is_dir() or not store.is_valid_subject_id(child.name):
                continue
            journal = child / JOURNAL_FILE
            if journal.is_symlink() or not journal.is_file() or store.get_subject(child.name) is None:
                continue
            recover_pending(child.name)
            total += 1
        except Exception:
            logger.warning("Could not recover course transaction for subject %s", child.name, exc_info=True)
    return total


def _commit_pair(subject_id: str, tree: Mapping[str, Any], semantics: Mapping[str, Any]) -> None:
    root = store.subject_dir(subject_id)
    journal = json_store.confined(root, root / JOURNAL_FILE)
    json_store.make_directory(journal.parent)
    payload = {"tree": dict(tree), "semantics": dict(semantics)}
    intent = {**payload, "digest": _digest(payload)}
    _validate_intent(intent)
    json_store.atomic_write_object(journal, intent)
    _recover_pending(subject_id)


def _validate_nodes(nodes: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    if len(nodes) > MAX_NODES:
        raise WorkbenchError(WorkbenchCode.INVALID_INPUT, detail="课程目录超过 2000 个节点")
    try:
        normalized = contracts.validate_course_tree(nodes)
    except Exception as exc:
        raise _invalid("课程目录结构不合法，请检查父子关系、深度和环") from exc
    # validate_course_tree already enforces depth; keep the explicit cap for
    # future contract changes.
    by_id = {node["id"]: node for node in normalized}
    for node in normalized:
        depth = 1
        current = node
        while current["parent_id"] is not None:
            depth += 1
            if depth > MAX_DEPTH:
                raise _invalid("课程目录深度不能超过 8")
            current = by_id[current["parent_id"]]
    return normalized


def _normalize_orders(nodes: list[dict[str, Any]]) -> None:
    groups: dict[str | None, list[dict[str, Any]]] = {}
    for node in nodes:
        groups.setdefault(node["parent_id"], []).append(node)
    for rows in groups.values():
        rows.sort(key=lambda row: (int(row.get("order") or 0), str(row["id"])))
        for index, row in enumerate(rows):
            if row.get("order") != index:
                row["order"] = index
            row["revision"] = _node_revision(row)


def _node_by_id(nodes: Sequence[Mapping[str, Any]], node_id: str) -> dict[str, Any]:
    for node in nodes:
        if node["id"] == node_id:
            return dict(node)
    raise _invalid("课程节点不存在")


def _new_node_id(subject_id: str, title: str) -> str:
    raw = uuid.uuid4().hex[:20]
    return f"cnd_{hashlib.sha256((subject_id + ':' + title + ':' + raw).encode()).hexdigest()[:16]}"


def _nested(nodes: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    by_parent: dict[str | None, list[dict[str, Any]]] = {}
    for node in nodes:
        by_parent.setdefault(node["parent_id"], []).append(dict(node))
    for rows in by_parent.values():
        rows.sort(key=lambda row: (int(row.get("order") or 0), str(row["id"])))
    def build(parent_id: str | None) -> list[dict[str, Any]]:
        out = []
        for node in by_parent.get(parent_id, []):
            out.append({**node, "children": build(node["id"])})
        return out
    return build(None)


def _public(payload: Mapping[str, Any]) -> dict[str, Any]:
    nodes = [dict(node) for node in payload.get("nodes") or []]
    return {
        "schema_version": SCHEMA_VERSION,
        "revision": str(payload.get("revision") or EMPTY_REVISION),
        "nodes": nodes,
        "roots": _nested(nodes),
        "count": len(nodes),
    }


def read_tree(subject_id: str) -> dict[str, Any]:
    """Read-only tree projection; no file is created for an empty subject."""
    return _public(_load(subject_id))


def tree_node_ids(subject_id: str) -> set[str]:
    return {str(node["id"]) for node in _load(subject_id)["nodes"]}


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
        for key, _value in sorted(
            requests.items(), key=lambda item: str(item[1].get("at") or "")
        )[: len(requests) - REQUESTS_LIMIT]:
            requests.pop(key, None)


def _command_fields(command: Mapping[str, Any], allowed: set[str], *, action: str) -> dict[str, Any]:
    if not isinstance(command, Mapping) or command.get("action") != action:
        raise _invalid("课程命令 action 不匹配")
    if set(command) - allowed:
        raise _invalid("课程命令包含未知字段")
    return dict(command)


def _apply_commands(
    subject_id: str,
    nodes: list[dict[str, Any]],
    commands: Sequence[Mapping[str, Any]],
    semantic_payload: dict[str, Any],
) -> list[dict[str, Any]]:
    from deeptutor.subjects.learning import material_semantics

    for raw in commands:
        if not isinstance(raw, Mapping):
            raise _invalid("课程命令必须是对象")
        action = str(raw.get("action") or "")
        if action == "create":
            command = _command_fields(
                raw, {"action", "parent_id", "title", "node_kind", "order"}, action=action
            )
            if len(nodes) >= MAX_NODES:
                raise _invalid("课程目录超过 2000 个节点")
            parent_id = command.get("parent_id")
            if parent_id is not None:
                _node_by_id(nodes, str(parent_id))
            title = contracts.validate_course_node(
                {
                    "id": "cnd_placeholder",
                    "parent_id": parent_id,
                    "title": command.get("title"),
                    "order": 0,
                    "node_kind": command.get("node_kind"),
                    "revision": "cnrev_placeholder",
                }
            )["title"]
            node_id = _new_node_id(subject_id, title)
            siblings = sorted(
                [node for node in nodes if node["parent_id"] == parent_id],
                key=lambda row: (int(row.get("order") or 0), str(row["id"])),
            )
            requested_order = command.get("order")
            if requested_order is None:
                order = len(siblings)
            elif type(requested_order) is not int or requested_order < 0:
                raise _invalid("课程节点 order 必须是非负整数")
            else:
                order = min(int(requested_order), len(siblings))
            node = {
                "id": node_id,
                "parent_id": parent_id,
                "title": title,
                "order": order,
                "node_kind": command.get("node_kind"),
                "revision": "cnrev_pending",
            }
            node = contracts.validate_course_node(node)
            node["revision"] = _node_revision(node)
            nodes.append(node)
            siblings.insert(order, node)
            for position, row in enumerate(siblings):
                row["order"] = position
                row["revision"] = _node_revision(row)
            _normalize_orders(nodes)
        elif action == "update":
            command = _command_fields(raw, {"action", "node_id", "title", "node_kind"}, action=action)
            node = _node_by_id(nodes, str(command.get("node_id") or ""))
            if "title" in command:
                node["title"] = command["title"]
            if "node_kind" in command:
                node["node_kind"] = command["node_kind"]
            node = contracts.validate_course_node(node)
            node["revision"] = _node_revision(node)
            for index, current in enumerate(nodes):
                if current["id"] == node["id"]:
                    nodes[index] = node
                    break
        elif action == "move":
            command = _command_fields(raw, {"action", "node_id", "parent_id", "order"}, action=action)
            node = _node_by_id(nodes, str(command.get("node_id") or ""))
            parent_id = command.get("parent_id")
            if parent_id == node["id"]:
                raise _invalid("节点不能移动到自身下面")
            if parent_id is not None:
                _node_by_id(nodes, str(parent_id))
                current_parent = parent_id
                while current_parent is not None:
                    if current_parent == node["id"]:
                        raise _invalid("节点不能移动到自己的后代下面")
                    parent = _node_by_id(nodes, str(current_parent))
                    current_parent = parent["parent_id"]
            siblings = sorted(
                [
                    row for row in nodes
                    if row["parent_id"] == parent_id and row["id"] != node["id"]
                ],
                key=lambda row: (int(row.get("order") or 0), str(row["id"])),
            )
            requested_order = command.get("order")
            if requested_order is None:
                order = len(siblings)
            elif type(requested_order) is not int or requested_order < 0:
                raise _invalid("课程节点 order 必须是非负整数")
            else:
                order = min(int(requested_order), len(siblings))
            node["parent_id"] = parent_id
            node["order"] = order
            node["revision"] = _node_revision(node)
            for index, current in enumerate(nodes):
                if current["id"] == node["id"]:
                    nodes[index] = node
                    break
            siblings.insert(order, node)
            for position, row in enumerate(siblings):
                row["order"] = position
                row["revision"] = _node_revision(row)
            _normalize_orders(nodes)
        elif action == "delete":
            command = _command_fields(
                raw,
                {
                    "action", "node_id", "child_action", "reparent_to",
                    "binding_action", "binding_reparent_to",
                },
                action=action,
            )
            node = _node_by_id(nodes, str(command.get("node_id") or ""))
            children = [row for row in nodes if row["parent_id"] == node["id"]]
            child_action = str(command.get("child_action") or "reject")
            if child_action not in ("reject", "reparent"):
                raise _invalid("child_action 非法")
            binding_action = str(command.get("binding_action") or "reject")
            if binding_action not in ("reject", "unbind", "reparent"):
                raise _invalid("binding_action 非法")
            if children and child_action == "reject":
                raise WorkbenchError(WorkbenchCode.COURSE_CONFLICT)
            binding_count = sum(1 for row in semantic_payload["files"].values() if isinstance(row, Mapping) for binding in row.get("bindings") or [] if isinstance(binding, Mapping) and binding.get("course_node_id") == node["id"])
            if binding_count and binding_action == "reject":
                raise WorkbenchError(WorkbenchCode.COURSE_CONFLICT)
            descendants: set[str] = set()
            pending = [node["id"]]
            while pending:
                current = pending.pop()
                for row in nodes:
                    if row["parent_id"] == current and row["id"] not in descendants:
                        descendants.add(row["id"])
                        pending.append(row["id"])
            if child_action == "reparent":
                target = command.get("reparent_to")
                if target is not None:
                    _node_by_id(nodes, str(target))
                    if str(target) == node["id"] or str(target) in descendants:
                        raise _invalid("子节点重挂目标不能是自身或其后代")
            if binding_action == "reparent":
                target = command.get("binding_reparent_to")
                if target is None or str(target) == node["id"]:
                    raise _invalid("绑定重挂目标不能为空或自身")
                _node_by_id(nodes, str(target))
            if binding_count or binding_action != "reject":
                material_semantics.prepare_rebind_after_node_delete(
                    semantic_payload, node["id"], action=binding_action,
                    target_node_id=command.get("binding_reparent_to"),
                )
            if children:
                target = command.get("reparent_to")
                children.sort(key=lambda row: (row["order"], row["id"]))
                siblings = sorted(
                    (row for row in nodes if row["parent_id"] == target and row["id"] != node["id"]),
                    key=lambda row: (row["order"], row["id"]),
                )
                position = min(node["order"], len(siblings)) if target == node["parent_id"] else len(siblings)
                for child in children:
                    child["parent_id"] = target
                siblings[position:position] = children
                for index, row in enumerate(siblings):
                    row["order"] = index
            nodes[:] = [row for row in nodes if row["id"] != node["id"]]
            _normalize_orders(nodes)
        else:
            raise _invalid("未知课程命令")
    return nodes


def apply_commands(
    subject_id: str,
    *,
    request_id: str,
    expected_revision: str,
    commands: Sequence[Mapping[str, Any]],
) -> dict[str, Any]:
    """Validate all commands first, then commit one atomic tree replacement."""
    request_id = require_uuid4(request_id)
    if not isinstance(expected_revision, str) or not expected_revision:
        raise _invalid("expected_revision 非法")
    if not isinstance(commands, Sequence) or isinstance(commands, (str, bytes)) or not commands:
        raise _invalid("课程命令不能为空")
    if len(commands) > MAX_NODES:
        raise _invalid("课程命令过多")
    if any(not isinstance(row, Mapping) for row in commands):
        raise _invalid("课程命令必须是对象")
    digest = _digest(
        {
            "expected_revision": expected_revision,
            "commands": [dict(row) for row in commands if isinstance(row, Mapping)],
        }
    )
    root = store.subject_dir(subject_id)
    with json_store.json_transaction(root):
        _recover_pending(subject_id)
        payload = _load(subject_id)
        prior = _request_lookup(payload, request_id, digest)
        if prior is not None:
            return {**prior, "duplicate": True}
        current = str(payload["revision"])
        expected = "tree_empty" if expected_revision == "new" else expected_revision
        if current != expected:
            raise RepositoryRevisionConflict(current)
        from deeptutor.subjects.learning import material_semantics

        semantic_payload = material_semantics._load(subject_id)
        original_semantics = _canonical(semantic_payload)
        nodes = [dict(row) for row in payload["nodes"]]
        nodes = _apply_commands(subject_id, nodes, commands, semantic_payload)
        nodes = _validate_nodes(nodes)
        _normalize_orders(nodes)
        revision = _tree_revision(nodes, current)
        result = _public(
            {
                "revision": revision,
                "nodes": nodes,
            }
        )
        result["duplicate"] = False
        payload["revision"] = revision
        payload["nodes"] = nodes
        _remember(payload, request_id, digest, result)
        if _canonical(semantic_payload) != original_semantics:
            _commit_pair(subject_id, payload, semantic_payload)
        else:
            _save(subject_id, payload)
        return result


__all__ = [
    "EMPTY_REVISION",
    "MAX_DEPTH",
    "MAX_NODES",
    "TREE_FILE",
    "apply_commands",
    "read_tree",
    "recover_pending",
    "recover_all_visible_workspaces",
    "tree_node_ids",
]
