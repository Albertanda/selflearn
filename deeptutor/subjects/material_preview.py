"""Read-only and editable material/item text projections for SUB-MAT1/TEXT1.

Every projection goes through :mod:`deeptutor.subjects.material_text`, the same
resolver used by retrieval indexing, learning extraction and source anchors.  A
GET never starts a parser/OCR/model job, never creates a cache/lock/state file
and never writes a text revision.  Pagination cursors bind the complete ordered
member set and each member's effective text signature, so a mid-read edit,
replacement or reorder is a 409 rather than a mixed-version concatenation.
"""

from __future__ import annotations

import hashlib
import json
from typing import Any, Mapping

from deeptutor.subjects import (
    material_catalog,
    material_presentation,
    material_reader,
    material_text,
)
from deeptutor.subjects.workbench_contracts import (
    decode_bound_cursor,
    encode_bound_cursor,
    require_page,
)
from deeptutor.subjects.workbench_errors import WorkbenchCode, WorkbenchError

_UNAVAILABLE_TEXT = "unavailable"


def _digest(payload: Any) -> str:
    blob = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()


def _block(row: Mapping[str, Any]) -> dict:
    return material_text.public_block(row)


def _projection_for(
    subject_id: str,
    record: Mapping[str, Any],
    *,
    detail: Mapping[str, Any] | None = None,
) -> dict:
    """One member's effective text projection from the shared resolver."""
    effective = material_text.resolve_material_text(
        subject_id, str(record["material_id"]), record=record, detail=detail
    )
    return {
        **effective,
        "blocks": [_block(row) for row in effective.get("blocks") or []],
    }


def _formula_revision(subject_id: str, record: Mapping[str, Any]) -> str | None:
    from deeptutor.subjects import formula_review

    return formula_review.revision_for_material(subject_id, record)


def _public_member(projection: Mapping[str, Any]) -> dict:
    return {
        "material_id": projection["material_id"],
        "material_revision": projection["material_revision"],
        "filename": projection["filename"],
        "display_name": projection.get("display_name"),
        "kind": projection["kind"],
        "text_revision": projection["text_revision"],
        "effective_text_signature": projection["effective_text_signature"],
        "status": projection["status"],
        "quality": projection["quality"],
        "quality_reasons": list(projection["quality_reasons"]),
        "origin": projection["origin"],
        "user_edited": bool(projection.get("user_edited")),
        "edit_available": bool(projection.get("edit_available")),
        "stale_user_revision": bool(projection.get("stale_user_revision")),
        "via_material_id": projection.get("via_material_id"),
        "read_only_reason": projection.get("read_only_reason"),
    }


def _material_detail(subject_id: str, material_id: str) -> tuple[dict, dict]:
    detail, record, _revision = material_reader.get_material(subject_id, material_id)
    if record.get("deleted"):
        raise WorkbenchError(WorkbenchCode.SOURCE_UNAVAILABLE)
    return detail, record


def material_text_preview(
    subject_id: str,
    material_id: str,
    *,
    limit: int | None = None,
    cursor: str | None = None,
    block_id: str | None = None,
    text_revision: str | None = None,
    material_revision: str | None = None,
) -> dict:
    """Paginated material preview, independent of index/learning success."""
    detail, record = _material_detail(subject_id, material_id)
    projection = _projection_for(subject_id, record, detail=detail)
    recognition = projection.get("document_recognition") or {}
    page_size = require_page(limit)
    version = str(projection["effective_text_signature"])
    scope = f"material-text:{material_id}"
    offset = decode_bound_cursor(cursor, scope, version)
    blocks = projection["blocks"]
    if any(value is not None for value in (block_id, text_revision, material_revision)):
        if cursor or not all((block_id, text_revision, material_revision)):
            raise WorkbenchError(WorkbenchCode.INVALID_INPUT)
        if text_revision != projection["text_revision"] or material_revision != projection["material_revision"]:
            raise WorkbenchError(WorkbenchCode.REVISION_CONFLICT)
        offset = next((i for i, block in enumerate(blocks) if block["id"] == block_id), -1)
        if offset < 0:
            raise WorkbenchError(WorkbenchCode.REVISION_CONFLICT)
    page = blocks[offset : offset + page_size]
    next_offset = offset + len(page)
    # At a quoted derivation, allow the reader to follow the preceding condition
    # and the next step, including across a physical page boundary.
    neighbors = None
    if block_id and material_text.is_pdf_textbook(record):
        neighbors = {}
        for key, index in (("previous", offset - 1), ("next", offset + 1)):
            if 0 <= index < len(blocks):
                row = blocks[index]
                neighbors[key] = {"block_id": row["id"], "page": row.get("page"),
                                  "text_revision": projection["text_revision"],
                                  "material_revision": projection["material_revision"]}
    return {
        "material_id": material_id,
        "filename": projection["filename"],
        "display_name": projection.get("display_name"),
        "kind": projection["kind"],
        "text_revision": projection["text_revision"],
        "effective_text_signature": version,
        "material_revision": projection["material_revision"],
        "formal_published": bool(projection.get("formal_published")),
        "draft_visible": bool(projection.get("draft_visible")),
        "formula_review_revision": (projection.get("formula_review_revision") if projection.get("formal_published")
                                    else _formula_revision(subject_id, record)),
        "textbook_confirmation": material_text.textbook_confirmation(subject_id, record, projection) if not cursor and not block_id else None,
        "neighbor_blocks": neighbors,
        "current_parse_revision": recognition.get("parse_revision") if recognition.get("parse_selection") == "pinned" else None,
        "origin": projection["origin"],
        "user_edited": bool(projection.get("user_edited")),
        "edit_available": bool(projection.get("edit_available")),
        "stale_user_revision": bool(projection.get("stale_user_revision")),
        "stale_text_revision": projection.get("stale_text_revision"),
        "quality": projection["quality"],
        "quality_reasons": list(projection["quality_reasons"]),
        "quality_pages": projection["quality_pages"],
        "quality_summary": projection["quality_summary"],
        "read_only_reason": projection.get("read_only_reason"),
        "blocks": page,
        "next_cursor": encode_bound_cursor(scope, next_offset, version)
        if next_offset < len(blocks)
        else None,
        "total_blocks": len(blocks),
        "total_chars": sum(len(block["text"]) for block in blocks),
        "status": projection["status"],
    }


def _item_meta(subject_id: str, item_id: str) -> tuple[dict, dict]:
    meta = material_presentation.read_meta(subject_id)
    item = next(
        (row for row in meta.get("items") or [] if row.get("item_id") == item_id), None
    )
    if item is None:
        raise WorkbenchError(WorkbenchCode.MATERIAL_NOT_FOUND)
    return meta, dict(item)


def _missing_projection(
    subject_id: str, material_id: str, record: Mapping[str, Any] | None, item: Mapping[str, Any]
) -> dict:
    filename = str((record or {}).get("filename") or "")
    return {
        "material_id": material_id,
        "material_revision": str((record or {}).get("revision") or ""),
        "source_sha256": "",
        "filename": filename,
        "kind": str((record or {}).get("kind") or item.get("kind") or ""),
        "display_name": None,
        "via_material_id": None,
        "via_filename": None,
        "status": "missing",
        "text_revision": _UNAVAILABLE_TEXT,
        "effective_text_signature": _digest(
            {"material_id": material_id, "status": "missing"}
        ),
        "origin": "unavailable",
        "user_edited": False,
        "stale_user_revision": False,
        "stale_text_revision": None,
        "edit_available": False,
        "read_only_reason": "material_deleted",
        "quality": "unavailable",
        "quality_reasons": ["material_deleted"],
        "quality_pages": [],
        "quality_summary": {},
        "blocks": [],
        "total_blocks": 0,
        "total_chars": 0,
    }


def item_text_preview(
    subject_id: str,
    item_id: str,
    *,
    limit: int | None = None,
    cursor: str | None = None,
) -> dict:
    """All members in authoritative order, paginated by block units.

    Missing text is represented by one explicit placeholder unit, never by a
    silent omission or by invoking a paid parser in the read path.
    """
    meta, item = _item_meta(subject_id, item_id)
    all_rows, _revision, _legacy = material_catalog.effective_materials(
        subject_id, include_deleted=True
    )
    by_id = {str(row["material_id"]): dict(row) for row in all_rows}
    member_ids = [str(member["material_id"]) for member in item.get("members") or []]
    projections: list[dict] = []
    missing: list[str] = []
    for material_id in member_ids:
        record = by_id.get(material_id)
        if record is None or record.get("deleted"):
            missing.append(material_id)
            projections.append(_missing_projection(subject_id, material_id, record, item))
            continue
        detail, current, _current_revision = material_reader.get_material(
            subject_id, material_id
        )
        projections.append(_projection_for(subject_id, current, detail=detail))
    version = _digest(
        {
            "item_id": item_id,
            "item_revision": str(item.get("revision") or ""),
            "members": [
                {
                    "material_id": row["material_id"],
                    "material_revision": row["material_revision"],
                    "text_signature": row["effective_text_signature"],
                    "status": row["status"],
                }
                for row in projections
            ],
            "missing_member_ids": missing,
        }
    )
    scope = f"item-text:{item_id}"
    offset = decode_bound_cursor(cursor, scope, version)
    units: list[tuple[int, dict | None]] = []
    for index, row in enumerate(projections):
        if row["status"] == "available" and row["blocks"]:
            units.extend((index, block) for block in row["blocks"])
        else:
            units.append((index, None))
    page_size = require_page(limit)
    selected = units[offset : offset + page_size]
    next_offset = offset + len(selected)
    grouped: dict[int, list[dict]] = {}
    for index, block in selected:
        grouped.setdefault(index, [])
        if block is not None:
            grouped[index].append(block)
    sections: list[dict] = []
    for index in sorted(grouped):
        source = projections[index]
        blocks = grouped[index]
        sections.append(
            {
                "material_id": source["material_id"],
                "display_name": source.get("display_name"),
                "filename": source["filename"],
                "kind": source["kind"],
                "text_revision": source["text_revision"],
                "effective_text_signature": source["effective_text_signature"],
                "origin": source["origin"],
                "user_edited": bool(source.get("user_edited")),
                "edit_available": bool(source.get("edit_available")),
                "stale_user_revision": bool(source.get("stale_user_revision")),
                "quality": source["quality"],
                "quality_reasons": list(source["quality_reasons"]),
                "read_only_reason": source.get("read_only_reason"),
                "status": source["status"],
                "blocks": blocks,
                "placeholder": not blocks,
                "placeholder_reason": None
                if blocks
                else (
                    "material_deleted"
                    if source["status"] == "missing"
                    else (
                        "recording_transcript_not_ready"
                        if source["kind"] == "lecture"
                        and not source.get("via_material_id")
                        else "text_unavailable"
                    )
                ),
            }
        )
    public_members = [_public_member(row) for row in projections]
    if material_presentation.read_meta(subject_id)["revision"] != meta["revision"]:
        raise WorkbenchError(WorkbenchCode.REVISION_CONFLICT)
    if material_catalog.effective_materials(subject_id, include_deleted=True)[1] != _revision:
        raise WorkbenchError(WorkbenchCode.SOURCE_CHANGED)
    return {
        "item_id": item_id,
        "item_revision": str(item.get("revision") or ""),
        "title": str(item.get("title") or ""),
        "note": str(item.get("note") or ""),
        "kind": str(item.get("kind") or ""),
        "preview_revision": version,
        "members": public_members,
        "missing_member_ids": missing,
        "sections": sections,
        "next_cursor": encode_bound_cursor(scope, next_offset, version)
        if next_offset < len(units)
        else None,
        "total_blocks": sum(len(row["blocks"]) for row in projections),
        "total_chars": sum(
            len(block["text"]) for row in projections for block in row["blocks"]
        ),
        "total_units": len(units),
        "edit_available": bool(projections)
        and all(
            row["status"] == "available" and row.get("edit_available")
            for row in projections
        ),
        "read_only_reason": None
        if projections
        and all(
            row["status"] == "available" and row.get("edit_available")
            for row in projections
        )
        else next(
            (
                str(row.get("read_only_reason"))
                for row in projections
                if row.get("read_only_reason")
            ),
            "text_unavailable",
        ),
    }


def full_material_preview(subject_id: str, material_id: str) -> dict:
    """Read every material page; fail closed if the version moves mid-read."""
    first: dict | None = None
    blocks: list[dict] = []
    cursor = None
    seen: set[str] = set()
    for _index in range(1000):
        page = material_text_preview(subject_id, material_id, limit=100, cursor=cursor)
        if first is None:
            first = page
        elif page["effective_text_signature"] != first["effective_text_signature"]:
            raise WorkbenchError(WorkbenchCode.REVISION_CONFLICT)
        blocks.extend(page["blocks"])
        cursor = page["next_cursor"]
        if not cursor:
            assert first is not None
            return {**first, "blocks": blocks, "next_cursor": None}
        if cursor in seen:
            raise WorkbenchError(WorkbenchCode.INVALID_INPUT, detail="invalid preview cursor")
        seen.add(cursor)
    raise WorkbenchError(WorkbenchCode.INVALID_INPUT, detail="preview too large")


def full_item_preview(subject_id: str, item_id: str) -> dict:
    """Read every project page and merge sections by material id."""
    first: dict | None = None
    sections: dict[str, dict] = {}
    cursor = None
    seen: set[str] = set()
    for _index in range(1000):
        page = item_text_preview(subject_id, item_id, limit=100, cursor=cursor)
        if first is None:
            first = page
        elif page["preview_revision"] != first["preview_revision"]:
            raise WorkbenchError(WorkbenchCode.REVISION_CONFLICT)
        for section in page["sections"]:
            material_id = str(section["material_id"])
            if material_id not in sections:
                sections[material_id] = {**section, "blocks": list(section["blocks"])}
            else:
                sections[material_id]["blocks"].extend(section["blocks"])
        cursor = page["next_cursor"]
        if not cursor:
            assert first is not None
            order = [str(row["material_id"]) for row in first["members"]]
            return {
                **first,
                "sections": [sections[key] for key in order if key in sections],
                "next_cursor": None,
            }
        if cursor in seen:
            raise WorkbenchError(WorkbenchCode.INVALID_INPUT, detail="invalid preview cursor")
        seen.add(cursor)
    raise WorkbenchError(WorkbenchCode.INVALID_INPUT, detail="preview too large")


__all__ = [
    "full_item_preview",
    "full_material_preview",
    "item_text_preview",
    "material_text_preview",
]
