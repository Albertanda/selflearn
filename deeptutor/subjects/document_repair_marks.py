"""Explicit subject-local page-repair marks; marks never run a model."""

from __future__ import annotations

import copy
import hashlib
import json
from pathlib import Path
from typing import Any, Mapping

from deeptutor.subjects import json_store, material_pages, material_reader, material_text, store
from deeptutor.subjects.workbench_contracts import require_uuid4, utc_now
from deeptutor.subjects.workbench_errors import WorkbenchCode, WorkbenchError

MARKS_NAME = "document_page_marks.json"
SCHEMA = 1


def _path(subject_id: str) -> Path:
    root = store.subject_dir(subject_id)
    return json_store.confined(root, root / MARKS_NAME)


def _empty() -> dict[str, Any]:
    return {"schema_version": SCHEMA, "revision": "marks_empty", "materials": {}}


def read_state(subject_id: str) -> dict[str, Any]:
    from deeptutor.subjects.learning.publication_transactions import assert_readable

    assert_readable(subject_id)
    path = _path(subject_id)
    text = json_store._read_text(path)
    if text is None:
        return _empty()
    value = json_store._strict_loads(text, source=path)
    if not isinstance(value, dict) or value.get("schema_version") != SCHEMA or not isinstance(value.get("materials"), dict):
        raise WorkbenchError(WorkbenchCode.STORAGE_ERROR, detail="页标记状态损坏")
    value.setdefault("revision", "marks_empty")
    return value


def _write(subject_id: str, state: dict[str, Any]) -> dict[str, Any]:
    state = copy.deepcopy(state)
    body = json.dumps(state, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    state["revision"] = "marks_" + hashlib.sha256(body.encode()).hexdigest()[:24]
    json_store.atomic_write_object(_path(subject_id), state)
    return state


def _identity(record, projection) -> dict[str, str]:
    return {
        "source_sha256": str(record.get("sha256") or ""),
        "material_revision": str(record.get("revision") or ""),
        "parse_identity": material_pages._parse_identity(projection),
    }


def active_marks(subject_id: str, record, projection) -> tuple[dict[str, dict], dict[str, dict]]:
    state = read_state(subject_id)
    row = state["materials"].get(str(record["material_id"])) if isinstance(state.get("materials"), dict) else None
    if not isinstance(row, dict):
        return {}, {}
    wanted = _identity(record, projection)
    active: dict[str, dict] = {}
    stale: dict[str, dict] = {}
    for key, value in (row.get("pages") or {}).items():
        if not isinstance(value, Mapping):
            continue
        same = all(str(value.get(k) or "") == wanted[k] for k in wanted)
        target = active if same else stale
        target[key] = dict(value)
    return active, stale


def mark_page(
    subject_id: str,
    material_id: str,
    *,
    request_id: str,
    expected_material_revision: str,
    expected_source_sha256: str,
    expected_parse_revision: str | None,
    locator: Mapping[str, Any],
    action: str,
    reason: str = "user_marked_missed",
    expected_parse_identity: str | None = None,
    expected_effective_text_signature: str | None = None,
) -> dict[str, Any]:
    request_id = require_uuid4(request_id)
    if action not in {"mark", "unmark"}:
        raise WorkbenchError(WorkbenchCode.INVALID_INPUT, detail="未知页标记动作")
    page, slide = locator.get("page"), locator.get("slide")
    if type(page) is not int and type(slide) is not int:
        raise WorkbenchError(WorkbenchCode.INVALID_INPUT, detail="页标记必须指定物理页")
    if (page is not None and (type(page) is not int or page < 1)) or (slide is not None and (type(slide) is not int or slide < 1)) or (page is not None and slide is not None):
        raise WorkbenchError(WorkbenchCode.INVALID_INPUT, detail="请指定一个从 1 开始的物理页码")
    key = material_pages._key(page, slide)
    digest = material_text._digest("page_mark", {
        "material_id": material_id, "revision": expected_material_revision,
        "source_sha256": expected_source_sha256, "parse": expected_parse_revision,
        "locator": dict(locator), "action": action, "reason": reason,
        "parse_identity": expected_parse_identity, "effective_text_signature": expected_effective_text_signature,
    })
    prior = material_text._lookup(subject_id, request_id, digest)
    if prior is not None:
        return {**prior, "duplicate": True}
    with material_pages._transaction(subject_id):
        inside = material_text._lookup(subject_id, request_id, digest)
        if inside is not None:
            return {**inside, "duplicate": True}
        _detail, record, _rev = material_reader.get_material(subject_id, material_id)
        if record.get("deleted"):
            raise WorkbenchError(WorkbenchCode.MATERIAL_NOT_FOUND)
        if str(record.get("revision") or "") != expected_material_revision:
            raise WorkbenchError(WorkbenchCode.REVISION_CONFLICT)
        if str(record.get("sha256") or "") != expected_source_sha256:
            raise WorkbenchError(WorkbenchCode.SOURCE_CHANGED)
        projection = material_reader.source_blocks(subject_id, material_id)
        if projection.get("parse_revision") != expected_parse_revision:
            raise WorkbenchError(WorkbenchCode.REVISION_CONFLICT)
        source = material_reader.resolve_material_file(subject_id, record)
        if material_reader._sha(source) != expected_source_sha256:
            raise WorkbenchError(WorkbenchCode.SOURCE_CHANGED)
        effective = material_text.resolve_material_text(subject_id, material_id, record=record)
        if expected_parse_identity is not None and material_pages._parse_identity(projection) != expected_parse_identity:
            raise WorkbenchError(WorkbenchCode.REVISION_CONFLICT)
        if expected_effective_text_signature is not None and effective["effective_text_signature"] != expected_effective_text_signature:
            raise WorkbenchError(WorkbenchCode.REVISION_CONFLICT)
        units = material_pages._units(subject_id, record, projection=projection, effective=effective)
        unit = next((row for row in units if row["page"] == page and row["slide"] == slide), None)
        if unit is None:
            raise WorkbenchError(WorkbenchCode.INVALID_INPUT, detail="页码不在原件物理页范围")
        state = read_state(subject_id)
        material_row = state["materials"].get(material_id) if isinstance(state["materials"].get(material_id), dict) else {}
        pages = dict(material_row.get("pages") or {})
        if action == "mark":
            pages[key] = {
                **(_identity(record, projection)),
                "locator": {"page": page, "slide": slide},
                "reason": reason[:128],
                "review_revision": "mark_" + hashlib.sha256(f"{material_id}:{key}:{expected_source_sha256}".encode()).hexdigest()[:20],
                "created_at": utc_now(),
            }
        else:
            pages.pop(key, None)
        state["materials"][material_id] = {
            **_identity(record, projection),
            "pages": pages,
        }
        state = _write(subject_id, state)
        result = {
            "material_id": material_id, "material_revision": record.get("revision"),
            "source_sha256": record.get("sha256"), "parse_revision": projection.get("parse_revision"),
            "locator": {"page": page, "slide": slide}, "action": action,
            "mark_revision": str(pages.get(key, {}).get("review_revision") or ""),
            "state_revision": state["revision"], "duplicate": False,
        }
        material_text._remember(subject_id, request_id, digest, result)
    return result
