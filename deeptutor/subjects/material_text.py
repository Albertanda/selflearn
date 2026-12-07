"""Immutable, versioned effective text for subject materials (SUB-TEXT1).

The parse/OCR cache remains an append-only historical artifact.  A user edit is
stored in a new immutable JSON revision under
``material_text_revisions/<material_id>/<text_revision>.json`` and becomes
current only when the single ``subject_text_state.json`` pointer is atomically
replaced.  Reading a material never creates either file.

One resolver (:func:`resolve_material_text`) is shared by preview, retrieval
indexing, learning extraction and source anchors.  It either projects the
existing parse/OCR artifact or applies the current user revision.  A pointer
that no longer matches the material revision/source SHA is never applied to the
replacement file: the old draft is reported stale and the new automatic text is
shown instead.
"""

from __future__ import annotations

from contextlib import contextmanager
from contextvars import ContextVar
import copy
import hashlib
import json
from pathlib import Path
import re
from typing import Any, Callable, Mapping, Sequence
import uuid

from deeptutor.subjects import (
    json_store,
    material_catalog,
    material_reader,
    store,
    subject_operations,
)
from deeptutor.subjects import text_revision_segments
from deeptutor.subjects.workbench_contracts import MATERIAL_ID_RE, require_uuid4, utc_now
from deeptutor.subjects.workbench_errors import WorkbenchCode, WorkbenchError
from deeptutor.subjects.workbench_transactions import rollback_files

STATE_NAME = "subject_text_state.json"
REQUESTS_NAME = "subject_text_requests.json"
REVISIONS_DIR = "material_text_revisions"
INDEX_SOURCE_NAME = ".subject_text_index.json"
SCHEMA_VERSION = 1
STATE_EMPTY_REVISION = "none"
MAX_CODEPOINTS = 200_000
# A server-assembled courseware edition also carries full alternate readings and
# figure evidence. Keep this storage bound independent of the public edit payload.
COURSEWARE_PUBLICATION_SIGNATURE = "courseware-v2"
MAX_COURSEWARE_CODEPOINTS = 2_000_000
MAX_BYTES = 1_048_576
MAX_BLOCKS = 20_000
MAX_REQUESTS = 500
TEXT_REVISION_RE = re.compile(r"^(?:auto|txtrev)_[A-Za-z0-9_-]{1,100}$")
ORIGINS = ("parser", "ocr", "plain_text", "unavailable", "user_edit")
MAPPINGS = ("exact", "user_edited_unlocated", "quality_region")
_READ_ONLY_LECTURE = "lecture_transcript_read_only"
_READ_ONLY_UNAVAILABLE = "text_unavailable"

_STATE_KEYS = {"schema_version", "revision", "materials", "updated_at"}
_POINTER_KEYS = {
    "text_revision",
    "effective_text_signature",
    "material_revision",
    "source_sha256",
    "updated_at",
}
_REVISION_KEYS = {
    "schema_version",
    "material_id",
    "text_revision",
    "source_sha256",
    "material_revision",
    "parser_signature",
    "base_text_revision",
    "origin",
    "blocks",
    "created_at",
    "content_sha256",
    "restored_from_auto",
}
_RESOLVE_CACHE: ContextVar[dict[tuple[str, str, bool], dict] | None] = ContextVar(
    "material_text_resolve_cache", default=None
)
_BLOCK_KEYS = {
    "id",
    "text",
    "source_block_id",
    "source_range",
    "page",
    "slide",
    "section",
    "parser_position",
    "char_range",
    "quality_status",
    "quality_reason",
    "mapping",
}


def state_path(subject_id: str) -> Path:
    return store.subject_data_path(subject_id, STATE_NAME)


def requests_path(subject_id: str) -> Path:
    return store.subject_data_path(subject_id, REQUESTS_NAME)


def revisions_root(subject_id: str) -> Path:
    directory = store.subject_dir(subject_id)
    return json_store.confined(directory, directory / REVISIONS_DIR)


def _revision_path(subject_id: str, material_id: str, text_revision: str) -> Path:
    if MATERIAL_ID_RE.fullmatch(material_id) is None:
        raise WorkbenchError(WorkbenchCode.MATERIAL_NOT_FOUND)
    if TEXT_REVISION_RE.fullmatch(text_revision) is None:
        raise WorkbenchError(WorkbenchCode.INVALID_INPUT, detail="invalid text revision")
    root = revisions_root(subject_id)
    path = root / material_id / f"{text_revision}.json"
    return json_store.confined(store.subject_dir(subject_id), path)


def _canonical(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def _digest(scope: str, payload: Any) -> str:
    return hashlib.sha256(f"{scope}\0{_canonical(payload)}".encode("utf-8")).hexdigest()


def _safe_text(value: Any, what: str, *, maximum: int, allow_empty: bool = False) -> str:
    if not isinstance(value, str):
        raise WorkbenchError(WorkbenchCode.INVALID_INPUT, detail=f"{what} must be text")
    if not allow_empty and not value:
        raise WorkbenchError(WorkbenchCode.INVALID_INPUT, detail=f"{what} is empty")
    if len(value) > maximum:
        raise WorkbenchError(WorkbenchCode.INVALID_INPUT, detail=f"{what} is too long")
    if "\x00" in value:
        raise WorkbenchError(WorkbenchCode.INVALID_INPUT, detail=f"{what} contains NUL")
    return value


def _safe_page(value: Any) -> int | None:
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        return None
    return value


def _safe_range(value: Any) -> dict | None:
    if not isinstance(value, Mapping) or value.get("unit") != "codepoint":
        return None
    start, end = value.get("start"), value.get("end")
    if (
        isinstance(start, bool)
        or isinstance(end, bool)
        or not isinstance(start, int)
        or not isinstance(end, int)
        or start < 0
        or end <= start
    ):
        return None
    return {"start": start, "end": end, "unit": "codepoint"}


def _safe_mapping(value: Any) -> dict | None:
    if not isinstance(value, Mapping):
        return None
    field = value.get("field")
    basis = value.get("basis")
    number = value.get("value")
    if field not in (
        "page_idx",
        "page",
        "page_number",
        "page_no",
        "slide_idx",
        "slide",
    ) or basis not in ("zero_based", "one_based", "unknown"):
        return None
    if isinstance(number, bool) or not isinstance(number, int) or number < 0:
        return None
    return {"field": str(field), "value": int(number), "basis": str(basis)}


def _auto_block(row: Mapping[str, Any]) -> dict:
    """Project one parser/OCR block onto the versioned block shape."""

    block_id = str(row.get("id") or "")
    if not block_id:
        block_id = f"blk_{hashlib.sha256(_canonical(row).encode()).hexdigest()[:16]}"
    char_range = _safe_range(row.get("char_range"))
    mapping = str(row.get("mapping") or "exact")
    if mapping not in MAPPINGS:
        mapping = "exact"
    source_block_id = str(row.get("source_block_id") or "") or block_id
    source_range = _safe_range(row.get("source_range")) or char_range
    return {
        "id": block_id,
        "text": str(row.get("text") or ""),
        "source_block_id": source_block_id,
        "source_range": source_range,
        "page": _safe_page(row.get("page")),
        "slide": _safe_page(row.get("slide")),
        "section": row.get("section") if isinstance(row.get("section"), str) else None,
        "parser_position": _safe_mapping(row.get("parser_position")),
        "char_range": char_range,
        "quality_status": str(row.get("quality_status") or "")[:64],
        "quality_reason": str(row.get("quality_reason") or "")[:256],
        "mapping": mapping,
    }


def _edited_block(block: Mapping[str, Any]) -> dict:
    """Location-free shape for text that cannot be aligned to the source."""

    return {
        "id": str(block.get("id") or ""),
        "text": str(block.get("text") or ""),
        "source_block_id": block.get("source_block_id")
        if isinstance(block.get("source_block_id"), str)
        else None,
        "source_range": None,
        "page": None,
        "slide": None,
        "section": None,
        "parser_position": None,
        "char_range": None,
        "quality_status": "user_edited",
        "quality_reason": "",
        "mapping": "user_edited_unlocated",
    }


def _validate_block(value: Any, *, material_id: str, index: int) -> dict:
    def corrupt(detail: str):
        return json_store.corrupt_error(
            f"{material_id}/{index}", detail, index=index
        )
    if not isinstance(value, dict) or set(value) != _BLOCK_KEYS:
        raise corrupt("正文块字段非法")
    block_id = value.get("id")
    if not isinstance(block_id, str) or not block_id or len(block_id) > 256:
        raise corrupt("正文块 id 非法")
    text = value.get("text")
    if not isinstance(text, str):
        raise corrupt("正文块 text 非法")
    source_id = value.get("source_block_id")
    if source_id is not None and (not isinstance(source_id, str) or len(source_id) > 256):
        raise corrupt("正文块来源 id 非法")
    mapping = value.get("mapping")
    if mapping not in MAPPINGS:
        raise corrupt("正文块映射非法")
    page = value.get("page")
    slide = value.get("slide")
    for field in (page, slide):
        if field is not None and (
            isinstance(field, bool) or not isinstance(field, int) or field < 1
        ):
            raise corrupt("正文块页码非法")
    parser = _safe_mapping(value.get("parser_position"))
    source_range = _safe_range(value.get("source_range"))
    char_range = _safe_range(value.get("char_range"))
    if mapping == "exact":
        if source_id is None:
            raise corrupt("精确正文块缺少来源块")
        if parser is not None and page is not None and parser.get("field") == "page_idx":
            if parser.get("basis") != "zero_based" or int(parser["value"]) + 1 != page:
                raise corrupt("精确正文块页码不一致")
    return {
        "id": block_id,
        "text": text,
        "source_block_id": source_id,
        "source_range": source_range,
        "page": page,
        "slide": slide,
        "section": value.get("section")
        if isinstance(value.get("section"), str)
        else None,
        "parser_position": parser,
        "char_range": char_range,
        "quality_status": str(value.get("quality_status") or "")[:64],
        "quality_reason": str(value.get("quality_reason") or "")[:256],
        "mapping": mapping,
    }


def _revision_content(blocks: Sequence[Mapping[str, Any]]) -> str:
    return _digest(
        "material-text-content-v1",
        [
            [
                str(row.get("id") or ""),
                str(row.get("text") or ""),
                str(row.get("source_block_id") or ""),
                str(row.get("mapping") or ""),
                row.get("page"),
                row.get("slide"),
                row.get("section"),
                row.get("source_range"),
                row.get("parser_position"),
            ]
            for row in blocks
        ],
    )


def _validate_revision(payload: Any, *, material_id: str | None = None) -> dict:
    def corrupt(detail: str) -> Exception:
        return json_store.corrupt_error("material_text_revisions", detail)

    if not isinstance(payload, dict) or set(payload) not in (
        _REVISION_KEYS, _REVISION_KEYS | {"server_assembly"},
        _REVISION_KEYS | {"formula_review_revision"},
        _REVISION_KEYS | {"server_assembly", "formula_review_revision"},
    ):
        raise corrupt("正文版本字段非法")
    if payload.get("schema_version") != SCHEMA_VERSION:
        raise corrupt("正文版本号不受支持")
    identity = payload.get("material_id")
    if not isinstance(identity, str) or MATERIAL_ID_RE.fullmatch(identity) is None:
        raise corrupt("正文版本 material_id 非法")
    if material_id is not None and identity != material_id:
        raise corrupt("正文版本不属于该材料")
    revision = payload.get("text_revision")
    if not isinstance(revision, str) or TEXT_REVISION_RE.fullmatch(revision) is None:
        raise corrupt("正文版本 id 非法")
    for key in ("source_sha256", "material_revision", "created_at"):
        if not isinstance(payload.get(key), str) or not payload.get(key):
            raise corrupt(f"正文版本 {key} 非法")
    parser = payload.get("parser_signature")
    if parser is not None and not isinstance(parser, str):
        raise corrupt("正文版本解析器签名非法")
    base = payload.get("base_text_revision")
    if base is not None and (
        not isinstance(base, str) or TEXT_REVISION_RE.fullmatch(base) is None
    ):
        raise corrupt("正文版本 base 非法")
    if payload.get("origin") not in ORIGINS:
        raise corrupt("正文版本来源非法")
    if not isinstance(payload.get("restored_from_auto"), bool):
        raise corrupt("正文版本恢复标记非法")
    blocks = payload.get("blocks")
    if not isinstance(blocks, list) or len(blocks) > MAX_BLOCKS:
        raise corrupt("正文版本块数量非法")
    seen: set[str] = set()
    out: list[dict] = []
    total = 0
    for index, row in enumerate(blocks):
        block = _validate_block(row, material_id=identity, index=index)
        if block["id"] in seen:
            raise corrupt("正文版本块 id 重复")
        seen.add(block["id"])
        total += len(block["text"])
        out.append(block)
    if "server_assembly" in payload and payload["server_assembly"] not in {"teaching_figure_patch_v1", "textbook_segments_v1"}:
        raise corrupt("正文版本的图解修改来源非法")
    server_assembled = parser == COURSEWARE_PUBLICATION_SIGNATURE or "server_assembly" in payload
    limit = MAX_COURSEWARE_CODEPOINTS if server_assembled else MAX_CODEPOINTS
    if total > limit:
        raise corrupt("正文版本超过字符上限")
    formula_review_revision = payload.get("formula_review_revision")
    if formula_review_revision is not None and (
        not isinstance(formula_review_revision, str) or not formula_review_revision
    ):
        raise corrupt("正文版本公式复核摘要非法")
    content_sha = payload.get("content_sha256")
    if not isinstance(content_sha, str) or content_sha != _revision_content(out):
        raise corrupt("正文版本内容摘要不一致")
    result = dict(payload)
    result["blocks"] = out
    return result


def _empty_state() -> dict:
    return {
        "schema_version": SCHEMA_VERSION,
        "revision": STATE_EMPTY_REVISION,
        "materials": {},
        "updated_at": "",
    }


def _state_revision(materials: Mapping[str, Mapping[str, Any]]) -> str:
    if not materials:
        return STATE_EMPTY_REVISION
    return "txtstate_" + _digest("material-text-state-v1", materials)[:24]


def _validate_state(payload: Any) -> dict:
    def corrupt(detail: str) -> Exception:
        return json_store.corrupt_error(STATE_NAME, detail)

    if not isinstance(payload, dict) or set(payload) != _STATE_KEYS:
        raise corrupt("正文状态字段非法")
    if payload.get("schema_version") != SCHEMA_VERSION:
        raise corrupt("正文状态版本不受支持")
    revision = payload.get("revision")
    if not isinstance(revision, str) or not revision:
        raise corrupt("正文状态 revision 非法")
    materials = payload.get("materials")
    if not isinstance(materials, dict):
        raise corrupt("正文状态 materials 非法")
    out: dict[str, dict] = {}
    for material_id, pointer in materials.items():
        if MATERIAL_ID_RE.fullmatch(str(material_id)) is None:
            raise corrupt("正文状态材料 id 非法")
        if not isinstance(pointer, dict) or set(pointer) != _POINTER_KEYS:
            raise corrupt("正文状态指针字段非法")
        text_revision = pointer.get("text_revision")
        if (
            not isinstance(text_revision, str)
            or TEXT_REVISION_RE.fullmatch(text_revision) is None
        ):
            raise corrupt("正文状态 text_revision 非法")
        for key in ("effective_text_signature", "material_revision", "source_sha256"):
            if not isinstance(pointer.get(key), str) or not pointer.get(key):
                raise corrupt(f"正文状态 {key} 非法")
        if not isinstance(pointer.get("updated_at"), str):
            raise corrupt("正文状态 updated_at 非法")
        out[str(material_id)] = dict(pointer)
    if payload.get("revision") != _state_revision(out):
        raise corrupt("正文状态摘要不一致")
    updated_at = payload.get("updated_at")
    if not isinstance(updated_at, str):
        raise corrupt("正文状态更新时间非法")
    return {
        "schema_version": SCHEMA_VERSION,
        "revision": revision,
        "materials": out,
        "updated_at": updated_at,
    }


def read_state(subject_id: str) -> dict:
    """Strict read-only state projection; a missing file is an empty default."""
    from deeptutor.subjects.learning.publication_transactions import assert_readable

    assert_readable(subject_id)
    path = state_path(subject_id)
    text = json_store._read_text(path)
    if text is None:
        return _empty_state()
    return _validate_state(json_store._strict_loads(text, source=path))


def read_revision(subject_id: str, material_id: str, text_revision: str) -> dict:
    path = _revision_path(subject_id, material_id, text_revision)
    text = json_store._read_text(path)
    if text is None:
        raise WorkbenchError(
            WorkbenchCode.STORAGE_ERROR, detail="text revision missing"
        )
    result = _validate_revision(
        text_revision_segments.expand(path, json_store._strict_loads(text, source=path), max_blocks=MAX_BLOCKS,
            max_characters=MAX_COURSEWARE_CODEPOINTS), material_id=material_id
    )
    if result["text_revision"] != text_revision:
        raise json_store.corrupt_error("material_text_revisions", "正文版本与请求身份不一致")
    return result


def _raw_text(source_record: Mapping[str, Any], blocks: Sequence[Mapping[str, Any]]) -> str:
    return "\n\n".join(str(row.get("text") or "") for row in blocks)


def _origin_from_projection(projection: Mapping[str, Any], *, via: bool) -> str:
    if projection.get("status") != "available":
        return "unavailable"
    if via:
        return "recording_transcript"
    if projection.get("page_ocr_pages") or projection.get("derived"):
        return "ocr"
    if str(projection.get("parser_signature") or "") == "builtin-plain-text-v1":
        return "plain_text"
    return "parser"


def _quality_reasons(projection: Mapping[str, Any]) -> list[str]:
    out: list[str] = []
    reason = str(projection.get("quality_reason") or "")
    if reason:
        out.append(reason)
    for page in projection.get("quality_pages") or []:
        if isinstance(page, Mapping):
            page_reason = str(page.get("reason") or "")
            if page_reason and page_reason not in out:
                out.append(page_reason)
    if projection.get("status") != "available":
        out.append("text_unavailable")
    return out[:20]


def _auto_text(
    subject_id: str,
    source_record: Mapping[str, Any],
    *,
    via: bool,
) -> dict:
    material_id = str(source_record["material_id"])
    try:
        projection = material_reader.source_blocks(subject_id, material_id)
    except WorkbenchError as exc:
        if exc.code != WorkbenchCode.SOURCE_UNAVAILABLE:
            raise
        projection = {"status": "unavailable", "blocks": []}
    except Exception:
        projection = {"status": "unavailable", "blocks": []}
    if (
        projection.get("status") == "available"
        and projection.get("source_file_sha256")
        and str(projection["source_file_sha256"]) != str(source_record.get("sha256") or "")
    ):
        raise WorkbenchError(WorkbenchCode.SOURCE_CHANGED)
    artifact = str(projection.get("artifact_sha256") or "")
    blocks = [_auto_block(row) for row in projection.get("blocks") or []]
    selection = {}
    if projection.get("status") == "available":
        from deeptutor.subjects import document_block_selection
        selection = document_block_selection.select(subject_id, source_record, projection)
    if selection:
        replacement = {
            page: [_auto_block(row) for row in item.get("blocks") or []]
            for page, item in selection.items()
        }
        ordered = []
        emitted = set()
        for row in blocks:
            page = row.get("page")
            if page in replacement:
                if page not in emitted:
                    ordered.extend(replacement[page])
                    emitted.add(page)
                continue
            ordered.append(row)
        for page in sorted(set(replacement) - emitted):
            ordered.extend(replacement[page])
        blocks = ordered
    if projection.get("status") == "available" and selection:
        text_revision = "auto_" + _digest(
            "auto-selected-v1",
            {"artifact": artifact, "blocks": blocks,
             "selection": {page: item.get("revision") for page, item in selection.items()}},
        )[:24]
    elif projection.get("status") == "available" and artifact:
        text_revision = f"auto_{artifact[:24]}"
    elif projection.get("status") == "available":
        text_revision = "auto_" + _digest("auto", projection.get("blocks") or [])[:24]
    else:
        text_revision = "unavailable"
    selection_status = str(projection.get("status") or "unavailable")
    status = (
        "available"
        if selection_status == "available"
        else selection_status
        if selection_status in {"ambiguous", "error"}
        else "unavailable"
    )
    recognition = dict(projection.get("document_recognition") or {})
    return {
        "status": status,
        "text_revision": text_revision,
        "origin": _origin_from_projection(projection, via=via),
        "parser_signature": projection.get("parser_signature"),
        "artifact_sha256": artifact,
        "source_file_sha256": str(
            projection.get("source_file_sha256") or source_record.get("sha256") or ""
        ),
        "document_recognition": recognition,
        "quality": str(
            projection.get("quality")
            or ("complete" if projection.get("status") == "available" else "unavailable")
        ),
        "quality_reason": str(projection.get("quality_reason") or ""),
        "quality_reasons": _quality_reasons(projection),
        "quality_pages": [
            dict(row) for row in projection.get("quality_pages") or [] if isinstance(row, dict)
        ],
        "quality_summary": dict(projection.get("quality_summary") or {}),
        "quality_signature": str(projection.get("quality_signature") or ""),
        "coverage": dict(projection.get("coverage") or {}),
        "blocks": blocks,
        "text": _raw_text(source_record, blocks),
    }


def _transcript_for(
    subject_id: str, record: Mapping[str, Any]
) -> Mapping[str, Any] | None:
    if record.get("representation") != "recording":
        return None
    from deeptutor.subjects import uploads

    filename = str(record.get("filename") or "")
    expected = f"{filename}{uploads.TRANSCRIPT_SUFFIX}"
    rows, _revision, _legacy = material_catalog.effective_materials(
        subject_id, include_deleted=False
    )
    return next(
        (
            row
            for row in rows
            if row.get("kind") == "lecture"
            and row.get("representation") == "raw_transcript"
            and str(row.get("filename") or "") == expected
        ),
        None,
    )


def _pointer_matches(
    pointer: Mapping[str, Any], material_record: Mapping[str, Any]
) -> bool:
    return (
        str(pointer.get("material_revision") or "")
        == str(material_record.get("revision") or "")
        and str(pointer.get("source_sha256") or "")
        == str(material_record.get("sha256") or "")
    )


def _signature(
    *,
    identity_id: str,
    material_revision: str,
    source_sha256: str,
    source_material_id: str,
    source_material_revision: str,
    text_revision: str,
    origin: str,
    parser_signature: Any,
    quality_signature: str,
    blocks: Sequence[Mapping[str, Any]],
    via_material_id: str | None,
    formula_review_revision: str | None = None,
) -> str:
    payload = {
            "material_id": identity_id,
            "material_revision": material_revision,
            "source_sha256": source_sha256,
            "source_material_id": source_material_id,
            "source_material_revision": source_material_revision,
            "text_revision": text_revision,
            "origin": origin,
            "parser_signature": parser_signature,
            "quality_signature": quality_signature,
            "blocks": [
                {
                    "id": row.get("id"),
                    "text": row.get("text"),
                    "page": row.get("page"),
                    "slide": row.get("slide"),
                    "section": row.get("section"),
                    "source_block_id": row.get("source_block_id"),
                    "source_range": row.get("source_range"),
                    "mapping": row.get("mapping"),
                }
                for row in blocks
            ],
            "via_material_id": via_material_id,
        }
    if formula_review_revision:
        payload["formula_review_revision"] = formula_review_revision
    return _digest("effective-material-text-v1", payload)


def _editable(record: Mapping[str, Any]) -> bool:
    if record.get("deleted"):
        return False
    representation = str(record.get("representation") or "document")
    if representation != "document":
        return False
    if str(record.get("kind") or "") == "lecture":
        return False
    return True


@contextmanager
def read_scope():
    """Reuse effective projections within one read operation."""
    if _RESOLVE_CACHE.get() is not None:
        yield
        return
    token = _RESOLVE_CACHE.set({})
    try:
        yield
    finally:
        _RESOLVE_CACHE.reset(token)


def resolve_material_text(
    subject_id: str,
    material_id: str,
    *,
    record: Mapping[str, Any] | None = None,
    detail: Mapping[str, Any] | None = None,
) -> dict:
    """Return the one effective text projection for a material (GET-safe)."""

    cache_key = (subject_id, material_id, bool(detail))
    cache = _RESOLVE_CACHE.get()
    if cache is not None and cache_key in cache:
        return copy.deepcopy(cache[cache_key])
    if record is None:
        detail, record, _revision = material_reader.get_material(subject_id, material_id)
    record = dict(record)
    via = _transcript_for(subject_id, record) if record.get("representation") == "recording" else None
    source_record = dict(via or record)
    source_material_id = str(source_record["material_id"])
    auto = _auto_text(subject_id, source_record, via=bool(via))
    state = read_state(subject_id)
    pointer = state["materials"].get(str(record["material_id"]))
    formal_published = bool(pointer is not None and _pointer_matches(pointer, record))
    stale_user_revision = False
    stale_text_revision = None
    if pointer is not None:
        matches = _pointer_matches(pointer, record)
        if not via and matches:
            try:
                revision = read_revision(
                    subject_id,
                    str(record["material_id"]),
                    str(pointer["text_revision"]),
                )
            except WorkbenchError:
                raise
            except Exception as exc:
                raise WorkbenchError(
                    WorkbenchCode.STORAGE_ERROR,
                    detail="text revision unreadable",
                    cause=exc,
                ) from exc
            blocks = [dict(row) for row in revision["blocks"]]
            text_revision = str(revision["text_revision"])
            origin = str(revision["origin"])
            parser_signature = revision.get("parser_signature")
            user_edited = origin == "user_edit"
            quality = auto["quality"]
            quality_reason = auto["quality_reason"]
            quality_reasons = list(auto["quality_reasons"])
            quality_pages = auto["quality_pages"]
            quality_summary = auto["quality_summary"]
            if auto["status"] != "available":
                quality = "needs_review"
                quality_reason = "source_text_unavailable_using_edited_revision"
                quality_reasons = [quality_reason]
                quality_pages = []
                quality_summary = {}
            status = "available"
        else:
            stale_user_revision = True
            stale_text_revision = str(pointer.get("text_revision") or "")
            blocks = auto["blocks"]
            text_revision = auto["text_revision"]
            origin = auto["origin"]
            parser_signature = auto["parser_signature"]
            user_edited = False
            quality = auto["quality"]
            quality_reason = auto["quality_reason"]
            quality_reasons = list(auto["quality_reasons"])
            quality_pages = auto["quality_pages"]
            quality_summary = auto["quality_summary"]
            status = auto["status"]
    else:
        blocks = auto["blocks"]
        text_revision = auto["text_revision"]
        origin = auto["origin"]
        parser_signature = auto["parser_signature"]
        user_edited = False
        quality = auto["quality"]
        quality_reason = auto["quality_reason"]
        quality_reasons = list(auto["quality_reasons"])
        quality_pages = auto["quality_pages"]
        quality_summary = auto["quality_summary"]
        status = auto["status"]

    signature = _signature(
        identity_id=str(record["material_id"]),
        material_revision=str(record.get("revision") or ""),
        source_sha256=str(source_record.get("sha256") or ""),
        source_material_id=source_material_id,
        source_material_revision=str(source_record.get("revision") or ""),
        text_revision=text_revision,
        origin=origin,
        parser_signature=parser_signature,
        quality_signature=str(auto.get("quality_signature") or ""),
        blocks=blocks,
        via_material_id=str(via.get("material_id") or "") if via else None,
        formula_review_revision=(revision.get("formula_review_revision")
                                 if pointer is not None and matches and not via else None),
    )
    edit_available = bool(status == "available" and _editable(record) and not via)
    if via:
        read_only_reason = _READ_ONLY_LECTURE
    elif status != "available":
        read_only_reason = _READ_ONLY_UNAVAILABLE
    elif not _editable(record):
        read_only_reason = _READ_ONLY_LECTURE
    else:
        read_only_reason = None
    if record.get("representation") == "lecture_signals":
        read_only_reason = "课堂重点由录音证据生成，请修改录音原文或审核重点后更新资料。"
    display_name = None
    if detail and isinstance(detail.get("presentation"), Mapping):
        display_name = detail["presentation"].get("display_name")
    result = {
        "material_id": str(record["material_id"]),
        "material_revision": str(record.get("revision") or ""),
        "source_sha256": str(source_record.get("sha256") or ""),
        "filename": str(record.get("filename") or ""),
        "kind": str(record.get("kind") or ""),
        "display_name": display_name,
        "via_material_id": str(via.get("material_id") or "") if via else None,
        "via_filename": str(via.get("filename") or "") if via else None,
        "status": status,
        "text_revision": text_revision,
        "effective_text_signature": signature,
        "formal_published": formal_published,
        "draft_visible": bool(status == "available" and not formal_published),
        "formula_review_revision": (revision.get("formula_review_revision")
                                    if pointer is not None and matches and not via else None),
        "origin": origin,
        "user_edited": user_edited,
        "stale_user_revision": stale_user_revision,
        "stale_text_revision": stale_text_revision,
        "edit_available": edit_available,
        "read_only_reason": read_only_reason,
        "parser_signature": parser_signature,
        "quality": quality,
        "quality_reason": quality_reason,
        "quality_reasons": quality_reasons,
        "quality_pages": quality_pages,
        "quality_summary": quality_summary,
        "quality_signature": str(auto.get("quality_signature") or ""),
        "document_recognition": {
            **dict(auto.get("document_recognition") or {}),
            "has_manual_text": bool(user_edited),
            "stale_user_revision": bool(stale_user_revision),
            "effective_text_revision": text_revision,
            "quality": {
                "state": quality,
                "reason": quality_reason,
                "coverage": dict(auto.get("coverage") or {}),
            },
        },
        "blocks": blocks,
        "total_blocks": len(blocks),
        "total_chars": sum(len(row["text"]) for row in blocks),
    }
    from deeptutor.subjects import material_pages

    result = material_pages.annotate_effective(subject_id, record, result)
    if cache is not None:
        cache[cache_key] = copy.deepcopy(result)
    return result


def public_block(row: Mapping[str, Any]) -> dict:
    return {
        **({"kind": "formula"} if row.get("kind") == "formula" else {}),
        "id": str(row.get("id") or ""),
        "text": str(row.get("text") or ""),
        "page": _safe_page(row.get("page")),
        "slide": _safe_page(row.get("slide")),
        "section": row.get("section") if isinstance(row.get("section"), str) else None,
        "parser_position": _safe_mapping(row.get("parser_position")),
        "char_range": _safe_range(row.get("char_range")),
        "quality_status": str(row.get("quality_status") or ""),
        "quality_reason": str(row.get("quality_reason") or ""),
        "source_block_id": row.get("source_block_id")
        if isinstance(row.get("source_block_id"), str)
        else None,
        "source_range": _safe_range(row.get("source_range")),
        "mapping": str(row.get("mapping") or "exact"),
    }


def _auto_revision_document(
    *,
    subject_id: str,
    record: Mapping[str, Any],
    auto: Mapping[str, Any],
) -> dict:
    text_revision = "txtrev_" + uuid.uuid4().hex
    blocks = [copy.deepcopy(dict(row)) for row in auto["blocks"]]
    return {
        **({"server_assembly": "textbook_segments_v1"} if needs_textbook_confirmation(record, auto) else {}),
        "schema_version": SCHEMA_VERSION,
        "material_id": str(record["material_id"]),
        "text_revision": text_revision,
        "source_sha256": str(record.get("sha256") or ""),
        "material_revision": str(record.get("revision") or ""),
        "parser_signature": auto.get("parser_signature"),
        "base_text_revision": None,
        "origin": str(auto["origin"])
        if auto["origin"] in ("parser", "ocr", "plain_text")
        else "parser",
        "blocks": blocks,
        "created_at": utc_now(),
        "content_sha256": _revision_content(blocks),
        "restored_from_auto": False,
    }


def _new_user_revision(
    *,
    subject_id: str,
    record: Mapping[str, Any],
    auto: Mapping[str, Any],
    base: Mapping[str, Any],
    blocks: Sequence[Mapping[str, Any]],
    restored_from_auto: bool = False,
) -> dict:
    payload = {
        "schema_version": SCHEMA_VERSION,
        "material_id": str(record["material_id"]),
        "text_revision": "txtrev_" + uuid.uuid4().hex,
        "source_sha256": str(record.get("sha256") or ""),
        "material_revision": str(record.get("revision") or ""),
        "parser_signature": auto.get("parser_signature"),
        "base_text_revision": base["text_revision"],
        "origin": "user_edit",
        "blocks": [copy.deepcopy(dict(row)) for row in blocks],
        "created_at": utc_now(),
        "content_sha256": _revision_content(blocks),
        "restored_from_auto": bool(restored_from_auto),
    }
    return payload


def _write_revision(subject_id: str, payload: Mapping[str, Any]) -> Path:
    validated = _validate_revision(dict(payload))
    directory = revisions_root(subject_id) / str(validated["material_id"])
    json_store.make_directory(directory)
    path = _revision_path(
        subject_id, str(validated["material_id"]), str(validated["text_revision"])
    )
    if path.exists():
        raise WorkbenchError(
            WorkbenchCode.IDEMPOTENCY_CONFLICT, detail="text revision already exists"
        )
    if validated.get("server_assembly") == "textbook_segments_v1" or (
        validated.get("server_assembly") and sum(len(b["text"]) for b in validated["blocks"]) > MAX_CODEPOINTS
    ):
        text_revision_segments.write(path, validated)
    else:
        json_store.atomic_write_object(path, validated)
    return path


def _write_state(subject_id: str, materials: Mapping[str, Mapping[str, Any]]) -> dict:
    payload = {
        "schema_version": SCHEMA_VERSION,
        "revision": _state_revision(materials),
        "materials": {key: dict(value) for key, value in materials.items()},
        "updated_at": utc_now(),
    }
    validated = _validate_state(payload)
    json_store.atomic_write_object(state_path(subject_id), validated)
    return validated


def _pointer(
    *,
    text_revision: str,
    signature: str,
    material_revision: str,
    source_sha256: str,
) -> dict:
    return {
        "text_revision": text_revision,
        "effective_text_signature": signature,
        "material_revision": material_revision,
        "source_sha256": source_sha256,
        "updated_at": utc_now(),
    }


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
    if len(rows) > MAX_REQUESTS:
        ordered = sorted(rows.items(), key=lambda item: str(item[1].get("at") or ""))
        for key, _value in ordered[: len(rows) - MAX_REQUESTS]:
            rows.pop(key, None)
    json_store.atomic_write_object(requests_path(subject_id), payload)


@contextmanager
def _transaction(subject_id: str):
    with subject_operations.acquire_activity(subject_id, kind="material-text-edit"):
        if store.get_subject(subject_id) is None:
            raise store.SubjectNotFoundError(subject_id)
        with json_store.json_transaction(store.subject_dir(subject_id)):
            from deeptutor.subjects.learning.publication_transactions import recover_pending

            recover_pending(subject_id)
            from deeptutor.subjects.learning import adoption_updates

            # Immutable orphan revisions are harmless; current pointers and
            # idempotency receipts must roll back together on a failed save.
            with rollback_files([
                state_path(subject_id), requests_path(subject_id),
                adoption_updates.intents_path(subject_id),
            ]):
                yield


def _assert_no_active_jobs(
    subject_id: str,
    *,
    material_ids: Sequence[str],
    kb_names: Sequence[str],
) -> None:
    from deeptutor.subjects import workbench_jobs

    wanted_ids = set(material_ids)
    wanted_kbs = {name for name in kb_names if name}
    for job in workbench_jobs.list_job_records(subject_id):
        if job.get("status") not in ("queued", "running"):
            continue
        if job.get("kind") == "retrieval_index" and str(job.get("kb_name") or "") in wanted_kbs:
            raise WorkbenchError(WorkbenchCode.JOB_BUSY)
        if job.get("kind") in ("study_index", "page_reprocess"):
            source_ids = {
                str(row.get("material_id"))
                for row in job.get("source_set") or []
                if isinstance(row, Mapping)
            }
            if source_ids & wanted_ids:
                raise WorkbenchError(WorkbenchCode.JOB_BUSY)


def _invalidate_indexes(subject_id: str, records: Sequence[Mapping[str, Any]]) -> None:
    from deeptutor.subjects import workbench_indexing

    for kb_name in sorted(
        {str(record.get("kb_name") or "") for record in records if record.get("kb_name")}
    ):
        try:
            workbench_indexing.invalidate_current_index(
                subject_id, kb_name, reason="source_text_changed"
            )
        except Exception:
            # The query/NOOP proof also compares the live text digest, so a
            # failed banner write cannot make stale vectors current.
            continue


def _validate_edit_blocks(
    raw_blocks: Any,
    *,
    base_blocks: Sequence[Mapping[str, Any]],
) -> list[dict]:
    if not isinstance(raw_blocks, list) or not raw_blocks or len(raw_blocks) > MAX_BLOCKS:
        raise WorkbenchError(WorkbenchCode.INVALID_INPUT, detail="blocks are invalid")
    encoded = json.dumps(raw_blocks, ensure_ascii=False, separators=(",", ":")).encode(
        "utf-8"
    )
    if len(encoded) > MAX_BYTES:
        raise WorkbenchError(WorkbenchCode.INVALID_INPUT, detail="blocks exceed byte limit")
    base = {str(row["id"]): dict(row) for row in base_blocks}
    seen: set[str] = set()
    out: list[dict] = []
    total = 0
    for index, raw in enumerate(raw_blocks):
        if not isinstance(raw, Mapping):
            raise WorkbenchError(WorkbenchCode.INVALID_INPUT, detail="block must be object")
        if set(raw) - {"id", "text", "source_block_id"}:
            raise WorkbenchError(WorkbenchCode.INVALID_INPUT, detail="block fields invalid")
        text = _safe_text(
            raw.get("text"), f"block {index}", maximum=MAX_CODEPOINTS, allow_empty=False
        )
        source_id = raw.get("source_block_id")
        if source_id is None:
            source_id = raw.get("id")
        if source_id is not None and (
            not isinstance(source_id, str) or len(source_id) > 256
        ):
            raise WorkbenchError(WorkbenchCode.INVALID_INPUT, detail="block id invalid")
        original = base.get(str(source_id)) if source_id is not None else None
        block_id = str(original["id"]) if original is not None else f"edit_{uuid.uuid4().hex}"
        if block_id in seen:
            raise WorkbenchError(WorkbenchCode.INVALID_INPUT, detail="duplicate block id")
        seen.add(block_id)
        total += len(text)
        if original is not None and text == str(original.get("text") or ""):
            item = copy.deepcopy(original)
            item["id"] = block_id
            # An unchanged user-edited block stays location-free; an unchanged
            # parser block keeps its exact source mapping.
            if original.get("mapping") == "user_edited_unlocated":
                item = _edited_block(item)
            out.append(item)
        else:
            out.append(
                _edited_block(
                    {
                        "id": block_id,
                        "text": text,
                        "source_block_id": str(original["source_block_id"])
                        if original is not None and original.get("source_block_id")
                        else (str(source_id) if original is not None and source_id else None),
                    }
                )
            )
    if total > MAX_CODEPOINTS:
        raise WorkbenchError(WorkbenchCode.INVALID_INPUT, detail="text exceeds codepoint limit")
    return out


def _blocks_equal(left: Sequence[Mapping[str, Any]], right: Sequence[Mapping[str, Any]]) -> bool:
    return _revision_content(left) == _revision_content(right)


def _context_for_material(subject_id: str, material_id: str) -> tuple[dict, dict, dict]:
    detail, record, _revision = material_reader.get_material(subject_id, material_id)
    if record.get("deleted"):
        raise WorkbenchError(WorkbenchCode.MATERIAL_NOT_FOUND)
    if not _editable(record):
        raise WorkbenchError(
            WorkbenchCode.INVALID_INPUT,
            detail="this material text is managed by the classroom workflow",
        )
    effective = resolve_material_text(subject_id, material_id, record=record, detail=detail)
    return detail, record, effective


def _auto_for_current(
    subject_id: str,
    record: Mapping[str, Any],
    effective: Mapping[str, Any],
) -> dict:
    if effective.get("user_edited"):
        auto = _auto_text(subject_id, record, via=False)
        if auto["status"] != "available":
            # A validated current user revision remains editable even when its
            # disposable parser cache has been removed.
            return dict(effective)
        return auto
    return dict(effective)


def _save_result(
    *,
    subject_id: str,
    record: Mapping[str, Any],
    effective: Mapping[str, Any],
    project: Mapping[str, Any] | None = None,
) -> dict:
    return {
        "material_id": str(record["material_id"]),
        "material_revision": str(record.get("revision") or ""),
        "text_revision": str(effective["text_revision"]),
        "effective_text_signature": str(effective["effective_text_signature"]),
        "origin": str(effective["origin"]),
        "user_edited": bool(effective["user_edited"]),
        "reindex_required": True,
        "study_rebuild_required": True,
        "total_blocks": int(effective["total_blocks"]),
        "total_chars": int(effective["total_chars"]),
        "project": dict(project) if project is not None else None,
    }


def _apply_figure_patch(
    effective_blocks: Sequence[Mapping[str, Any]],
    additions: Sequence[Mapping[str, Any]],
    changed_ids: frozenset[str],
    material_id: str,
) -> list[dict]:
    """Patch only figure blocks; other rows are always read from the version under lock."""
    ids = [row.get("id") for row in additions]
    if (
        not changed_ids
        or any(not re.fullmatch(r"teaching-figure:[a-f0-9]{64}", key) for key in changed_ids)
        or len(set(ids)) != len(ids)
        or not set(ids).issubset(changed_ids)
        or any(row.get("mapping") != "quality_region" or not row.get("source_block_id") for row in additions)
        or sum(len(row["text"]) for row in additions) > MAX_CODEPOINTS
        or len(_canonical(additions).encode()) > MAX_BYTES
    ):
        raise WorkbenchError(WorkbenchCode.INVALID_INPUT, detail="图解修改无效或超出单次修改上限")
    retained = [block for block in effective_blocks if block["id"] not in changed_ids]
    merged = retained + list(additions)
    if not merged or len(merged) > MAX_BLOCKS or sum(len(row["text"]) for row in merged) > MAX_COURSEWARE_CODEPOINTS:
        raise WorkbenchError(WorkbenchCode.INVALID_INPUT, detail="图解与原正文合计超出正式版本上限")
    return [_validate_block(dict(row), material_id=material_id, index=i) for i, row in enumerate(merged)]


def save_material_text(
    subject_id: str,
    material_id: str,
    *,
    request_id: str,
    expected_text_revision: str,
    expected_material_revision: str,
    base_signature: str,
    blocks: Sequence[Mapping[str, Any]],
    followup: str = "none",
    _quality_blocks: bool = False,
    _figure_patch: tuple[str, frozenset[str]] | None = None,
) -> dict:
    """Append one user revision and atomically move the current pointer.

    ``followup="update"`` stages a durable downstream index intent in the same
    text transaction before the pointer is published.  The caller dispatches it
    after commit; a failed dispatch never rolls the user's text back.
    """
    if followup not in ("none", "update"):
        raise WorkbenchError(WorkbenchCode.INVALID_INPUT, detail="invalid followup")

    digest = _digest(
        "material_text_edit",
        {
            "followup": followup,
            **({"figure_patch": [_figure_patch[0], sorted(_figure_patch[1])], "additions": list(blocks)}
               if _figure_patch is not None else {}),
            "material_id": material_id,
            "expected_text_revision": expected_text_revision,
            "expected_material_revision": expected_material_revision,
            "base_signature": base_signature,
            "blocks": [
                {
                    "id": row.get("id"),
                    "text": row.get("text"),
                    "source_block_id": row.get("source_block_id"),
                }
                for row in blocks
                if isinstance(row, Mapping)
            ],
        },
    )
    prior = _lookup(subject_id, request_id, digest)
    if prior is not None:
        return {**prior, "duplicate": True}
    with _transaction(subject_id):
        inside = _lookup(subject_id, request_id, digest)
        if inside is not None:
            return {**inside, "duplicate": True}
        detail, record, effective = _context_for_material(subject_id, material_id)
        if str(record.get("revision") or "") != expected_material_revision:
            raise WorkbenchError(WorkbenchCode.REVISION_CONFLICT)
        if effective["text_revision"] != expected_text_revision:
            raise WorkbenchError(WorkbenchCode.REVISION_CONFLICT)
        if effective["effective_text_signature"] != base_signature:
            raise WorkbenchError(WorkbenchCode.REVISION_CONFLICT)
        from deeptutor.subjects import formula_review
        if formula_review.requires_guard(subject_id, record):
            raise WorkbenchError(
                WorkbenchCode.FORMULA_REVIEW_REQUIRED,
                detail="该教材有公式行草稿，请逐行核对后通过教材确认发布。",
            )
        _assert_no_active_jobs(
            subject_id,
            material_ids=[material_id],
            kb_names=[str(record.get("kb_name") or "")],
        )
        auto = _auto_for_current(subject_id, record, effective)
        if _figure_patch is not None:
            expected_source, changed_ids = _figure_patch
            if record.get("sha256") != expected_source:
                raise WorkbenchError(WorkbenchCode.SOURCE_CHANGED)
            new_blocks = _apply_figure_patch(effective["blocks"], blocks, changed_ids, material_id)
        elif _quality_blocks:
            # Geometry comes only from an immutable job or an earlier server-owned revision.
            if (not blocks or len(blocks) > MAX_BLOCKS or len({b["id"] for b in blocks}) != len(blocks)
                    or sum(len(b["text"]) for b in blocks) > MAX_CODEPOINTS
                    or len(_canonical(blocks).encode()) > MAX_BYTES):
                raise WorkbenchError(WorkbenchCode.INVALID_INPUT, detail="正文超过限制或存在重复块")
            new_blocks = [_validate_block(dict(b), material_id=material_id, index=i) for i,b in enumerate(blocks)]
        else:
            new_blocks = _validate_edit_blocks(blocks, base_blocks=effective["blocks"])
        if _blocks_equal(new_blocks, effective["blocks"]):
            result = {**_save_result(subject_id=subject_id, record=record, effective=effective), "duplicate": False}
            if followup == "update":
                from deeptutor.subjects.learning import adoption_updates

                intent = adoption_updates.stage_text_update(
                    subject_id,
                    material_id=material_id,
                    text_revision=str(effective["text_revision"]),
                    effective_text_signature=str(effective["effective_text_signature"]),
                    material_revision=str(record.get("revision") or ""),
                    source_request_id=request_id,
                )
                result["update_intent_id"] = intent["intent_id"]
                result["update_status"] = intent["status"]
            _remember(subject_id, request_id, digest, result)
            return result
        state = read_state(subject_id)
        pointer = state["materials"].get(material_id)
        base_revision = None
        if pointer is not None and _pointer_matches(pointer, record):
            base_revision = read_revision(subject_id, material_id, str(pointer["text_revision"]))
        elif effective["user_edited"]:
            raise WorkbenchError(WorkbenchCode.SOURCE_CHANGED)
        if base_revision is None:
            base_document = _auto_revision_document(
                subject_id=subject_id, record=record, auto=auto
            )
            if _figure_patch is not None:
                base_document["server_assembly"] = "teaching_figure_patch_v1"
            _write_revision(subject_id, base_document)
            base_revision = base_document
        new_document = _new_user_revision(
            subject_id=subject_id,
            record=record,
            auto=auto,
            base=base_revision,
            blocks=new_blocks,
        )
        if _figure_patch is not None:
            new_document["server_assembly"] = "teaching_figure_patch_v1"
        _write_revision(subject_id, new_document)
        # Read the new revision through the same validator that a later request
        # will use, so the pointer never points at an unvalidated file.
        stored = read_revision(subject_id, material_id, str(new_document["text_revision"]))
        signature = _signature(
            identity_id=material_id,
            material_revision=str(record.get("revision") or ""),
            source_sha256=str(record.get("sha256") or ""),
            source_material_id=material_id,
            source_material_revision=str(record.get("revision") or ""),
            text_revision=str(stored["text_revision"]),
            origin="user_edit",
            parser_signature=stored.get("parser_signature"),
            quality_signature=str(auto.get("quality_signature") or ""),
            blocks=stored["blocks"],
            via_material_id=None,
        )
        update_intent_id = None
        update_status = "not_requested"
        if followup == "update":
            from deeptutor.subjects.learning import adoption_updates

            intent = adoption_updates.stage_text_update(
                subject_id,
                material_id=material_id,
                text_revision=str(stored["text_revision"]),
                effective_text_signature=signature,
                material_revision=str(record.get("revision") or ""),
                source_request_id=request_id,
            )
            update_intent_id = intent["intent_id"]
            update_status = intent["status"]
        materials = dict(state["materials"])
        materials[material_id] = _pointer(
            text_revision=str(stored["text_revision"]),
            signature=signature,
            material_revision=str(record.get("revision") or ""),
            source_sha256=str(record.get("sha256") or ""),
        )
        new_state = _write_state(subject_id, materials)
        result = {
            "material_id": material_id,
            "material_revision": str(record.get("revision") or ""),
            "text_revision": str(stored["text_revision"]),
            "effective_text_signature": signature,
            "origin": "user_edit",
            "user_edited": True,
            "reindex_required": True,
            "study_rebuild_required": True,
            "total_blocks": len(stored["blocks"]),
            "total_chars": sum(len(row["text"]) for row in stored["blocks"]),
            "state_revision": new_state["revision"],
            "duplicate": False,
            "update_intent_id": update_intent_id,
            "update_status": update_status,
        }
        _remember(subject_id, request_id, digest, result)
    _invalidate_indexes(subject_id, [record])
    return result


def restore_material_text(
    subject_id: str,
    material_id: str,
    *,
    request_id: str,
    expected_text_revision: str,
    expected_material_revision: str,
    base_signature: str,
) -> dict:
    """Create a new user revision whose content is the current automatic text."""

    digest = _digest(
        "material_text_restore",
        {
            "material_id": material_id,
            "expected_text_revision": expected_text_revision,
            "expected_material_revision": expected_material_revision,
            "base_signature": base_signature,
        },
    )
    prior = _lookup(subject_id, request_id, digest)
    if prior is not None:
        return {**prior, "duplicate": True}
    with _transaction(subject_id):
        inside = _lookup(subject_id, request_id, digest)
        if inside is not None:
            return {**inside, "duplicate": True}
        _detail, record, effective = _context_for_material(subject_id, material_id)
        if str(record.get("revision") or "") != expected_material_revision:
            raise WorkbenchError(WorkbenchCode.REVISION_CONFLICT)
        if effective["text_revision"] != expected_text_revision:
            raise WorkbenchError(WorkbenchCode.REVISION_CONFLICT)
        if effective["effective_text_signature"] != base_signature:
            raise WorkbenchError(WorkbenchCode.REVISION_CONFLICT)
        if not effective.get("user_edited"):
            raise WorkbenchError(WorkbenchCode.INVALID_INPUT, detail="already automatic")
        _assert_no_active_jobs(
            subject_id,
            material_ids=[material_id],
            kb_names=[str(record.get("kb_name") or "")],
        )
        state = read_state(subject_id)
        pointer = state["materials"].get(material_id)
        if pointer is None or not _pointer_matches(pointer, record):
            raise WorkbenchError(WorkbenchCode.SOURCE_CHANGED)
        base_revision = read_revision(subject_id, material_id, str(pointer["text_revision"]))
        auto = _auto_text(subject_id, record, via=False)
        if auto["status"] != "available":
            raise WorkbenchError(WorkbenchCode.SOURCE_UNAVAILABLE)
        new_document = _new_user_revision(
            subject_id=subject_id,
            record=record,
            auto=auto,
            base=base_revision,
            blocks=auto["blocks"],
            restored_from_auto=True,
        )
        if needs_textbook_confirmation(record, auto):
            new_document["server_assembly"] = "textbook_segments_v1"
        _write_revision(subject_id, new_document)
        signature = _signature(
            identity_id=material_id,
            material_revision=str(record.get("revision") or ""),
            source_sha256=str(record.get("sha256") or ""),
            source_material_id=material_id,
            source_material_revision=str(record.get("revision") or ""),
            text_revision=str(new_document["text_revision"]),
            origin="user_edit",
            parser_signature=new_document.get("parser_signature"),
            quality_signature=str(auto.get("quality_signature") or ""),
            blocks=new_document["blocks"],
            via_material_id=None,
        )
        materials = dict(state["materials"])
        materials[material_id] = _pointer(
            text_revision=str(new_document["text_revision"]),
            signature=signature,
            material_revision=str(record.get("revision") or ""),
            source_sha256=str(record.get("sha256") or ""),
        )
        new_state = _write_state(subject_id, materials)
        result = {
            "material_id": material_id,
            "material_revision": str(record.get("revision") or ""),
            "text_revision": str(new_document["text_revision"]),
            "effective_text_signature": signature,
            "origin": "user_edit",
            "user_edited": True,
            "restored_from_auto": True,
            "reindex_required": True,
            "study_rebuild_required": True,
            "total_blocks": len(new_document["blocks"]),
            "total_chars": sum(len(row["text"]) for row in new_document["blocks"]),
            "state_revision": new_state["revision"],
            "duplicate": False,
        }
        _remember(subject_id, request_id, digest, result)
    _invalidate_indexes(subject_id, [record])
    return result


def save_item_text(
    subject_id: str,
    item_id: str,
    *,
    request_id: str,
    expected_item_revision: str,
    expected_preview_revision: str,
    members: Sequence[Mapping[str, Any]],
) -> dict:
    """Validate every member, then commit all new pointers in one state write."""

    from deeptutor.subjects import material_preview

    normalized = [
        {
            "material_id": row.get("material_id"),
            "expected_text_revision": row.get("expected_text_revision"),
            "expected_material_revision": row.get("expected_material_revision"),
            "base_signature": row.get("base_signature"),
            "blocks": [
                {
                    "id": block.get("id"),
                    "text": block.get("text"),
                    "source_block_id": block.get("source_block_id"),
                }
                for block in row.get("blocks") or []
                if isinstance(block, Mapping)
            ],
        }
        for row in members
        if isinstance(row, Mapping)
    ]
    total_chars = sum(len(str(block.get("text") or "")) for row in normalized for block in row["blocks"])
    if total_chars > MAX_CODEPOINTS or len(_canonical(normalized).encode("utf-8")) > MAX_BYTES:
        raise WorkbenchError(WorkbenchCode.INVALID_INPUT, detail="project text exceeds edit limit")
    digest = _digest(
        "material_item_text_edit",
        {
            "item_id": item_id,
            "expected_item_revision": expected_item_revision,
            "expected_preview_revision": expected_preview_revision,
            "members": normalized,
        },
    )
    prior = _lookup(subject_id, request_id, digest)
    if prior is not None:
        return {**prior, "duplicate": True}
    with _transaction(subject_id):
        inside = _lookup(subject_id, request_id, digest)
        if inside is not None:
            return {**inside, "duplicate": True}
        meta, item = material_preview._item_meta(subject_id, item_id)
        if str(item.get("revision") or "") != expected_item_revision:
            raise WorkbenchError(WorkbenchCode.REVISION_CONFLICT)
        material_preview.item_text_preview(
            subject_id, item_id, limit=100, cursor=None
        )
        # Re-fetch every page to prove the caller's base is the complete current
        # project, not merely its first page.
        current = material_preview.full_item_preview(subject_id, item_id)
        if current["preview_revision"] != expected_preview_revision:
            raise WorkbenchError(WorkbenchCode.REVISION_CONFLICT)
        member_ids = [str(row["material_id"]) for row in item.get("members") or []]
        supplied = {str(row["material_id"]): row for row in normalized}
        if len(supplied) != len(normalized) or set(supplied) != set(member_ids):
            raise WorkbenchError(WorkbenchCode.INVALID_INPUT, detail="members differ from item")
        records: list[dict] = []
        prepared: list[tuple[dict, dict, dict, dict, list[dict]]] = []
        state = read_state(subject_id)
        materials = dict(state["materials"])
        for material_id in member_ids:
            row = supplied[material_id]
            _detail, record, effective = _context_for_material(subject_id, material_id)
            records.append(record)
            if str(record.get("revision") or "") != str(row.get("expected_material_revision") or ""):
                raise WorkbenchError(WorkbenchCode.REVISION_CONFLICT)
            if effective["text_revision"] != str(row.get("expected_text_revision") or ""):
                raise WorkbenchError(WorkbenchCode.REVISION_CONFLICT)
            if effective["effective_text_signature"] != str(row.get("base_signature") or ""):
                raise WorkbenchError(WorkbenchCode.REVISION_CONFLICT)
            from deeptutor.subjects import formula_review
            if formula_review.requires_guard(subject_id, record):
                raise WorkbenchError(
                    WorkbenchCode.FORMULA_REVIEW_REQUIRED,
                    detail="该资料组中有待确认的公式行草稿，请先完成教材逐行核对。",
                )
            auto = _auto_for_current(subject_id, record, effective)
            pointer = state["materials"].get(material_id)
            base_revision = None
            if pointer is not None and _pointer_matches(pointer, record):
                base_revision = read_revision(
                    subject_id, material_id, str(pointer["text_revision"])
                )
            if base_revision is None:
                base_document = _auto_revision_document(
                    subject_id=subject_id, record=record, auto=auto
                )
                base_revision = base_document
            prepared.append((record, effective, auto, base_revision,
                             _validate_edit_blocks(row["blocks"], base_blocks=effective["blocks"])))
        _assert_no_active_jobs(
            subject_id,
            material_ids=member_ids,
            kb_names=[str(record.get("kb_name") or "") for record in records],
        )
        # All checks passed: write baselines/new revisions first, then one state
        # pointer replace. A crash before the state write leaves only unreferenced
        # immutable files, never a half-new project.
        for record, effective, auto, base_revision, new_blocks in prepared:
            material_id = str(record["material_id"])
            if _blocks_equal(new_blocks, effective["blocks"]):
                continue
            if not (state["materials"].get(material_id) and _pointer_matches(state["materials"][material_id], record)):
                _write_revision(subject_id, base_revision)
            new_document = _new_user_revision(
                subject_id=subject_id,
                record=record,
                auto=auto,
                base=base_revision,
                blocks=new_blocks,
            )
            _write_revision(subject_id, new_document)
            stored = read_revision(
                subject_id, material_id, str(new_document["text_revision"])
            )
            signature = _signature(
                identity_id=material_id,
                material_revision=str(record.get("revision") or ""),
                source_sha256=str(record.get("sha256") or ""),
                source_material_id=material_id,
                source_material_revision=str(record.get("revision") or ""),
                text_revision=str(stored["text_revision"]),
                origin="user_edit",
                parser_signature=stored.get("parser_signature"),
                quality_signature=str(auto.get("quality_signature") or ""),
                blocks=stored["blocks"],
                via_material_id=None,
            )
            materials[material_id] = _pointer(
                text_revision=str(stored["text_revision"]),
                signature=signature,
                material_revision=str(record.get("revision") or ""),
                source_sha256=str(record.get("sha256") or ""),
            )
        new_state = _write_state(subject_id, materials)
        refreshed = material_preview.full_item_preview(subject_id, item_id)
        result = {
            "item_id": item_id,
            "item_revision": str(item.get("revision") or ""),
            "preview_revision": refreshed["preview_revision"],
            "members": [
                {
                    "material_id": str(row["material_id"]),
                    "text_revision": next(
                        section["text_revision"]
                        for section in refreshed["sections"]
                        if section["material_id"] == row["material_id"]
                    ),
                    "effective_text_signature": next(
                        section["effective_text_signature"]
                        for section in refreshed["sections"]
                        if section["material_id"] == row["material_id"]
                    ),
                }
                for row in item.get("members") or []
            ],
            "reindex_required": True,
            "study_rebuild_required": True,
            "state_revision": new_state["revision"],
            "duplicate": False,
        }
        _remember(subject_id, request_id, digest, result)
    _invalidate_indexes(subject_id, records)
    return result


def is_pdf_textbook(record):
    return record.get("kind") == "textbook" and Path(str(record.get("filename") or "")).suffix.lower() == ".pdf"


def needs_textbook_confirmation(record, projection):
    """Large textbooks need one explicit decision before their initial publication."""
    return is_pdf_textbook(record) and sum(len(b.get("text") or "") for b in projection.get("blocks", ())) > MAX_CODEPOINTS


def textbook_confirmation(subject_id, record, effective):
    if (not needs_textbook_confirmation(record, effective) or effective.get("status") != "available"
            or effective.get("stale_user_revision") or not effective["text_revision"].startswith("auto_")):
        return None
    from deeptutor.subjects.learning.initial_publication import _eligible

    selected, units, omitted = _eligible(record["material_id"], effective,
                                            subject_id=subject_id, record=record)
    available_pages = sorted({b["page"] for b in effective["blocks"] if b.get("page") and b["text"].strip()})
    from deeptutor.subjects import textbook_evidence
    path = material_reader.resolve_material_file(subject_id, record)
    sections, conflicts = textbook_evidence.inspect_pdf(
        path, effective["blocks"], (effective.get("quality_summary") or {}).get("page_count")
    )
    from deeptutor.subjects import formula_review

    formula_pages = formula_review.summaries(subject_id, record)
    resolved_formula_blocks = {
        block_id
        for page_info in formula_pages
        if not page_info.get("unresolved_count")
        for block_id in page_info.get("block_ids") or []
    }
    conflicts = {
        key: value for key, value in conflicts.items()
        if key not in resolved_formula_blocks
    }
    return {"eligible_blocks": len(selected), "eligible_pages": len(units),
            "available_pages": available_pages, "omitted": omitted, "sections": sections,
            "source_conflicts": conflicts,
            "formula_reviews": formula_pages,
            "formula_review_digest": formula_review.confirmation_digest(subject_id, record)}


def confirm_textbook(subject_id, material_id, *, request_id, expected_text_revision,
                     expected_material_revision, base_signature, accept_partial=False, reviewed_pages=(),
                     expected_formula_digest=None):
    require_uuid4(request_id)
    request_values = [material_id, expected_material_revision, expected_text_revision,
                      base_signature, accept_partial, sorted(set(reviewed_pages))]
    if expected_formula_digest is not None:
        request_values.append(expected_formula_digest)
    digest = _digest("textbook-confirm-v1", request_values)
    with _transaction(subject_id):
        prior = _lookup(subject_id, request_id, digest)
        if prior is not None:
            return prior
        _, record, effective = _context_for_material(subject_id, material_id)
        if (effective["text_revision"] != expected_text_revision or record["revision"] != expected_material_revision
                or effective["effective_text_signature"] != base_signature):
            raise WorkbenchError(WorkbenchCode.REVISION_CONFLICT)
        review = textbook_confirmation(subject_id, record, effective)
        if review is None or not review["available_pages"]:
            raise WorkbenchError(WorkbenchCode.INVALID_INPUT, detail="没有可首次确认的教材正文")
        from deeptutor.subjects import formula_review

        current_formula_digest = review.get("formula_review_digest")
        if expected_formula_digest != current_formula_digest:
            raise WorkbenchError(
                WorkbenchCode.REVISION_CONFLICT,
                detail="公式行草稿已变化，请重新核对后再确认教材。",
            )
        reviewed = set(reviewed_pages)
        if reviewed - set(review["available_pages"]):
            raise WorkbenchError(WorkbenchCode.INVALID_INPUT, detail="核对页缺少可读正文或超出教材范围")
        unresolved = [row for row in review["omitted"] if row.get("page") not in reviewed]
        if (review["omitted"] or review["source_conflicts"]) and not accept_partial:
            raise WorkbenchError(WorkbenchCode.INVALID_INPUT, detail="部分页仍待核对，请先核对或选择部分确认")
        _assert_no_active_jobs(subject_id, material_ids=[material_id], kb_names=[str(record.get("kb_name") or "")])
        path = material_reader.resolve_material_file(subject_id, record)
        with path.open("rb") as handle:
            if hashlib.file_digest(handle, "sha256").hexdigest() != record.get("sha256"):
                raise WorkbenchError(WorkbenchCode.SOURCE_CHANGED)
        from deeptutor.subjects.learning.initial_publication import _eligible

        eligible, _, _ = _eligible(material_id, effective, subject_id=subject_id, record=record)
        accepted_ids = {row["id"] for row in eligible}
        formula_block_ids = {
            block_id
            for page_info in review["formula_reviews"]
            for block_id in page_info["block_ids"]
        }
        blocks = [
            row for row in effective["blocks"]
            if row["id"] in accepted_ids or row["id"] in formula_block_ids or row.get("page") in reviewed
        ]
        if not blocks:
            raise WorkbenchError(WorkbenchCode.INVALID_INPUT, detail="未选中有正文的页")
        try:
            blocks, formula_warnings = formula_review.apply_to_blocks(
                subject_id, record, blocks, accept_partial=bool(accept_partial)
            )
        except ValueError as exc:
            if str(exc) == "formula_unresolved":
                raise WorkbenchError(WorkbenchCode.INVALID_INPUT,
                                     detail="公式行仍有待核对项，请逐行处理或选择部分确认。") from exc
            raise WorkbenchError(WorkbenchCode.REVISION_CONFLICT,
                                 detail="公式行草稿与当前正文不匹配，请重新导入已校验的来源。") from exc
        formula_review_revision = formula_review.revision_for_material(subject_id, record)
        # Mark readable but unresolved pages explicitly. Their source observations
        # remain useful for study without becoming unqualified model answers.
        from deeptutor.subjects import courseware_publication
        uncertain = {row.get("page") for row in review["omitted"]}
        resolved_formula_blocks = {
            block_id for page_info in review["formula_reviews"]
            if not page_info.get("unresolved_count")
            for block_id in page_info.get("block_ids") or []
        }
        blocks = [
            {**b, "text": f"【教材原文待核对 · 第 {b['page']} 页】\n{b['text']}",
             "quality_reason": courseware_publication.PENDING, "quality_status": "needs_review"}
            if b.get("page") in uncertain and b["id"] not in formula_block_ids else b for b in blocks
        ]
        for i, block in enumerate(blocks):
            if block.get("id") in resolved_formula_blocks:
                continue
            conflict = review["source_conflicts"].get(block["id"])
            if conflict:
                note = (
                    f"【条件待核对 · 第 {block['page']} 页】识别为 {conflict['read']}，"
                    f"原件文字层为 {conflict['native']}。本块各行的条件、数值和附注均需对照原页；"
                    "核实前请勿将其中任何一行作为唯一答案。"
                )
                blocks[i] = {**block, "text": note + "\n" + block["text"],
                             "quality_reason": courseware_publication.PENDING, "quality_status": "needs_review"}
        revision = _auto_revision_document(subject_id=subject_id, record=record,
                                           auto={**effective, "blocks": blocks})
        revision["server_assembly"] = "textbook_segments_v1"
        if formula_review_revision:
            revision["formula_review_revision"] = formula_review_revision
        _write_revision(subject_id, revision)
        read_revision(subject_id, material_id, revision["text_revision"])
        signature = _signature(identity_id=material_id, material_revision=record["revision"],
            source_sha256=record["sha256"], source_material_id=material_id, source_material_revision=record["revision"],
            text_revision=revision["text_revision"], origin=revision["origin"], parser_signature=revision["parser_signature"],
            quality_signature=effective.get("quality_signature") or "", blocks=blocks, via_material_id=None,
            formula_review_revision=formula_review_revision)
        state = read_state(subject_id)
        if state["materials"].get(material_id):
            raise WorkbenchError(WorkbenchCode.REVISION_CONFLICT, detail="已有正文版本，请先核对已有版本")
        materials = dict(state["materials"])
        materials[material_id] = _pointer(text_revision=revision["text_revision"], signature=signature,
            material_revision=record["revision"], source_sha256=record["sha256"])
        result = {"material_id": material_id, "text_revision": revision["text_revision"],
                  "effective_text_signature": signature,
                  "formula_review_revision": formula_review_revision,
                  "formula_review_digest": current_formula_digest,
                  "published_blocks": len(blocks),
                  "published_pages": sorted({b["page"] for b in blocks if b.get("page")}),
                  "reviewed_pages": sorted(reviewed), "omitted": unresolved,
                  "included_with_warning": sorted({x for x in reviewed & uncertain if x is not None}
                    | {v["page"] for v in review["source_conflicts"].values()}
                    | {item["page"] for item in review["formula_reviews"] if item["unresolved_count"]}),
                  "source_conflicts": review["source_conflicts"]}
        from deeptutor.subjects.learning import publication_transactions

        with publication_transactions.transaction(subject_id, textbook=True):
            _write_state(subject_id, materials)
            _remember(subject_id, request_id, digest, result)
    _invalidate_indexes(subject_id, [record])
    return result


def publish_initial_text(
    subject_id: str,
    material_id: str,
    *,
    blocks: Sequence[Mapping[str, Any]],
    parser_signature: str | None,
    origin: str,
    quality_signature: str,
    request_id: str,
    expected_material_revision: str,
    expected_source_sha256: str,
    cancel: Callable[[], bool] | None = None,
) -> dict[str, Any]:
    """Atomically publish the first explicit effective text (C04/C05).

    The caller must already hold the material/index coordination lease.  This
    function rechecks the current catalog record and source bytes inside the
    subject transaction, and refuses to overwrite a matching manual pointer.
    It never invalidates an index: the caller is the worker that is about to
    publish a generation for the newly written text.
    """

    require_uuid4(request_id)
    if cancel is not None and cancel():
        return {"adopted": False, "reason": "cancelled", "text_revision": None}
    cleaned = [copy.deepcopy(dict(row)) for row in blocks]
    if not cleaned:
        raise WorkbenchError(
            WorkbenchCode.INVALID_INPUT, detail="initial publication needs readable blocks"
        )
    if origin not in {"parser", "ocr", "plain_text"}:
        raise WorkbenchError(WorkbenchCode.INVALID_INPUT, detail="invalid initial text origin")
    record, _catalog, _legacy = material_catalog.find_material(subject_id, material_id)
    from deeptutor.subjects import courseware_drafts
    if courseware_drafts.eligible(record) and courseware_drafts._state(subject_id, material_id):
        return {"adopted": False, "reason": "courseware_requires_confirmation", "text_revision": None}
    if record.get("deleted"):
        raise WorkbenchError(WorkbenchCode.SOURCE_UNAVAILABLE)
    expected_revision = str(expected_material_revision)
    expected_sha = str(expected_source_sha256)
    if (
        str(record.get("revision") or "") != expected_revision
        or str(record.get("sha256") or "") != expected_sha
    ):
        raise WorkbenchError(WorkbenchCode.SOURCE_CHANGED)
    result: dict[str, Any] = {}
    with _transaction(subject_id):
        current, _catalog2, _legacy2 = material_catalog.find_material(subject_id, material_id)
        if (
            current.get("deleted")
            or str(current.get("revision") or "") != expected_revision
            or str(current.get("sha256") or "") != expected_sha
        ):
            raise WorkbenchError(WorkbenchCode.SOURCE_CHANGED)
        path = material_reader.resolve_material_file(subject_id, current)
        digest = hashlib.sha256()
        with path.open("rb") as handle:
            for chunk in iter(lambda: handle.read(1 << 20), b""):
                digest.update(chunk)
        if digest.hexdigest() != expected_sha:
            raise WorkbenchError(WorkbenchCode.SOURCE_CHANGED)
        state = read_state(subject_id)
        pointer = state["materials"].get(material_id)
        if pointer is not None and _pointer_matches(pointer, current):
            existing = read_revision(
                subject_id, material_id, str(pointer["text_revision"])
            )
            if existing.get("origin") == "user_edit":
                result = {
                    "adopted": False,
                    "reason": "manual_preserved",
                    "text_revision": str(existing["text_revision"]),
                    "material_revision": expected_revision,
                    "source_sha256": expected_sha,
                }
            else:
                result = {
                    "adopted": False,
                    "reason": "already_published",
                    "text_revision": str(existing["text_revision"]),
                    "material_revision": expected_revision,
                    "source_sha256": expected_sha,
                }
        else:
            if cancel is not None and cancel():
                return {"adopted": False, "reason": "cancelled", "text_revision": None}
            auto = {
                "blocks": cleaned,
                "origin": origin,
                "parser_signature": parser_signature,
            }
            revision = _auto_revision_document(
                subject_id=subject_id,
                record=current,
                auto=auto,
            )
            _write_revision(subject_id, revision)
            if cancel is not None and cancel():
                return {"adopted": False, "reason": "cancelled", "text_revision": None}
            signature = _signature(
                identity_id=material_id,
                material_revision=expected_revision,
                source_sha256=expected_sha,
                source_material_id=material_id,
                source_material_revision=expected_revision,
                text_revision=str(revision["text_revision"]),
                origin=str(revision["origin"]),
                parser_signature=parser_signature,
                quality_signature=str(quality_signature or ""),
                blocks=revision["blocks"],
                via_material_id=None,
            )
            materials = dict(state["materials"])
            materials[material_id] = _pointer(
                text_revision=str(revision["text_revision"]),
                signature=signature,
                material_revision=expected_revision,
                source_sha256=expected_sha,
            )
            new_state = _write_state(subject_id, materials)
            result = {
                "adopted": True,
                "reason": None,
                "text_revision": str(revision["text_revision"]),
                "material_revision": expected_revision,
                "source_sha256": expected_sha,
                "state_revision": new_state["revision"],
            }
    identity = current_text_identity(subject_id, material_id, record=record)
    result.update(
        {
            "effective_text_revision": identity["text_revision"],
            "effective_text_signature": identity["effective_text_signature"],
            "user_edited": bool(identity["user_edited"]),
        }
    )
    return result


def current_text_identity(
    subject_id: str, material_id: str, *, record: Mapping[str, Any] | None = None
) -> dict:
    effective = resolve_material_text(subject_id, material_id, record=record)
    return {
        "text_revision": str(effective["text_revision"]),
        "effective_text_signature": str(effective["effective_text_signature"]),
        "origin": str(effective["origin"]),
        "user_edited": bool(effective["user_edited"]),
        "status": str(effective["status"]),
    }


def text_set_digest_from_source_set(source_set: Sequence[Mapping[str, Any]]) -> str:
    identities = {
        str(row.get("material_id")): {
            "text_revision": str(row.get("text_revision") or "unavailable"),
            "effective_text_signature": str(
                row.get("effective_text_signature") or "unavailable"
            ),
        }
        for row in sorted(source_set, key=lambda item: str(item.get("material_id")))
        if row.get("material_id")
    }
    return _digest("material-text-set-v1", identities)


def text_set_proof(
    subject_id: str,
    records: Sequence[Mapping[str, Any]],
) -> dict:
    identities: dict[str, dict] = {}
    for record in sorted(records, key=lambda row: str(row.get("material_id"))):
        if record.get("deleted"):
            continue
        material_id = str(record.get("material_id") or "")
        if not material_id:
            continue
        identities[material_id] = current_text_identity(
            subject_id, material_id, record=record
        )
    return {
        "text_set_digest": _digest("material-text-set-v1", identities),
        "text_revisions": {
            key: str(value["text_revision"]) for key, value in identities.items()
        },
        "text_signatures": {
            key: str(value["effective_text_signature"])
            for key, value in identities.items()
        },
    }


def text_set_digest_for_kb(subject_id: str, kb_name: str) -> str | None:
    rows, _revision, _legacy = material_catalog.effective_materials(
        subject_id, include_deleted=False
    )
    selected = [
        row for row in rows if str(row.get("kb_name") or "") == str(kb_name)
    ]
    if not selected:
        return None
    return text_set_proof(subject_id, selected)["text_set_digest"]


def kb_has_user_edits(subject_id: str, kb_name: str) -> bool:
    rows, _revision, _legacy = material_catalog.effective_materials(
        subject_id, include_deleted=False
    )
    for record in rows:
        if str(record.get("kb_name") or "") != str(kb_name):
            continue
        if current_text_identity(
            subject_id, str(record["material_id"]), record=record
        )["user_edited"]:
            return True
    return False


def prepare_index_source(subject_id: str, kb_name: str, *, material_ids=None) -> dict:
    """Freeze the effective text for one index run into a hidden manifest.

    The manifest is consumed by the existing LlamaIndex reindex task.  It is
    deliberately outside ``raw/`` and hidden from the export snapshot.  Only a
    qualified effective text is admitted. Every raw file has an explicit
    override, including an empty exclusion for unavailable or ineligible
    sources; the loader cannot fall back to unreviewed pixels or parser text.
    """

    from deeptutor.subjects import uploads

    rows, _revision, _legacy = material_catalog.effective_materials(
        subject_id, include_deleted=False
    )
    selected = [dict(row) for row in rows if str(row.get("kb_name") or "") == str(kb_name)]
    selected.sort(key=lambda row: str(row.get("material_id")))
    from deeptutor.subjects import document_pairs

    pair_state = document_pairs.read_state(subject_id)
    non_primary_pairs = document_pairs.non_primary_material_ids(subject_id)
    kb_dir, raw_dir = uploads.kb_paths(subject_id, kb_name)
    try:
        raw_files = material_manifest_source_files(raw_dir)
    except Exception as exc:
        raise WorkbenchError(WorkbenchCode.SOURCE_UNAVAILABLE, cause=exc) from exc
    names = {str(row["path"]) for row in raw_files}
    by_name = {str(row.get("filename") or ""): row for row in selected}
    files: dict[str, dict] = {}
    for name in sorted(names):
        record = by_name.get(name)
        if record is None or (material_ids is not None and record['material_id'] not in material_ids):
            # Files outside the visible current catalog are not authorized
            # input. Keep an explicit exclusion so the loader cannot reparse.
            files[name] = {"file_name": name, "skip_parse": True, "excluded": True, "text": ""}
            continue
        if str(record["material_id"]) in non_primary_pairs:
            # DL-03: the non-primary format is explicitly excluded even when it
            # has no parse cache.  The loader must never fall back to its bytes.
            files[name] = {"file_name": name, "skip_parse": True, "excluded": True, "text": ""}
            continue
        pair_context = document_pairs.active_variant_context(
            subject_id, str(record["material_id"]), state=pair_state
        )
        if pair_context is not None and not pair_context["ready"]:
            files[name] = {"file_name": name, "skip_parse": True, "excluded": True, "text": ""}
            continue
        if record.get("derivation_kind") == "paired_fusion":
            from deeptutor.subjects import document_fusion_publication
            current = document_fusion_publication.active_publication(
                subject_id, str(record.get("document_id") or "")
            )
            if current is None or current.get("effective_material_id") != record["material_id"]:
                files[name] = {"file_name": name, "material_id": str(record["material_id"]),
                               "skip_parse": True, "excluded": True, "text": ""}
                continue
        if record.get("representation") in {"recording", "raw_transcript"}:
            files[name] = {"file_name": name, "skip_parse": True, "excluded": True, "text": ""}
            continue
        if record.get("representation") == "lecture_signals":
            from deeptutor.subjects import lesson_signal_publication
            if not lesson_signal_publication.is_current(subject_id, record):
                files[name] = {"file_name": name, "skip_parse": True, "excluded": True, "text": ""}
                continue
        effective = resolve_material_text(
            subject_id, str(record["material_id"]), record=record
        )
        accepted_blocks = []
        page_blocks = None
        if effective["status"] == "available":
            pointer = read_state(subject_id)["materials"].get(str(record["material_id"]))
            has_pointer = pointer is not None and _pointer_matches(pointer, record)
            from deeptutor.subjects import material_pages

            projection = material_reader.source_blocks(subject_id, str(record["material_id"]))
            page_blocks = material_pages.index_page_blocks(
                subject_id,
                record,
                projection=projection,
                effective=effective,
                has_pointer=has_pointer,
            )
            if page_blocks is not None:
                accepted_blocks = page_blocks
            elif has_pointer:
                accepted_blocks = effective["blocks"]
            else:
                from deeptutor.subjects.learning.initial_publication import _eligible

                accepted_blocks, _units, _omissions = _eligible(
                    str(record["material_id"]), projection, subject_id=subject_id, record=record
                )
        files[name] = {
            "file_name": name,
            "material_id": str(record["material_id"]),
            "material_revision": str(record.get("revision") or ""),
            "source_sha256": str(record.get("sha256") or ""),
            "text_revision": str(effective["text_revision"]),
            "effective_text_signature": str(effective["effective_text_signature"]),
            "origin": str(effective["origin"]),
            "edited": bool(effective["user_edited"]),
            "skip_parse": True,
            "excluded": not bool(accepted_blocks),
            "text": "\n\n".join(str(block["text"]) for block in accepted_blocks),
        }
        from deeptutor.subjects import courseware_publication
        # Preserve the single published document for small, automatically prepared PDFs.
        # Long books and explicit page decisions carry their individual source anchors.
        if (
            needs_textbook_confirmation(record, effective)
            or page_blocks is not None
            or any(courseware_publication.guarded(b) for b in accepted_blocks)
            or any(b.get("mapping") == "quality_region" for b in accepted_blocks)
            or any(str(b.get("quality_reason") or "").startswith("exam_") for b in accepted_blocks)
        ):
            files[name]["source_units"] = [
                {"block_id": b["id"], "text": b["text"], "page": b.get("page"),
                 "slide": b.get("slide"), "semantic_pending": courseware_publication.guarded(b)}
                for b in accepted_blocks
            ]
    proof = text_set_proof(subject_id, selected)
    payload = {
        "schema_version": SCHEMA_VERSION,
        "subject_id": subject_id,
        "kb_name": kb_name,
        "text_set_digest": proof["text_set_digest"],
        "text_revisions": proof["text_revisions"],
        "text_signatures": proof["text_signatures"],
        "files": files,
        "created_at": utc_now(),
    }
    path = json_store.confined(kb_dir, kb_dir / INDEX_SOURCE_NAME)
    json_store.atomic_write_object(path, payload)
    return {
        **proof,
        "manifest": path,
        "file_count": sum(not row["excluded"] for row in files.values()),
    }


def material_manifest_source_files(raw_dir: Path) -> list[dict]:
    from deeptutor.subjects import material_manifest

    return material_manifest.source_files(raw_dir)


def read_index_source(
    kb_dir: Path, *, subject_id: str, kb_name: str
) -> dict | None:
    path = json_store.confined(Path(kb_dir), Path(kb_dir) / INDEX_SOURCE_NAME)
    text = json_store._read_text(path)
    if text is None:
        return None
    payload = json_store._strict_loads(text, source=path)
    if not isinstance(payload, dict):
        raise json_store.corrupt_error(INDEX_SOURCE_NAME, "索引正文清单不是对象")
    if payload.get("schema_version") != SCHEMA_VERSION:
        raise json_store.corrupt_error(INDEX_SOURCE_NAME, "索引正文清单版本非法")
    if payload.get("subject_id") != subject_id or payload.get("kb_name") != kb_name:
        raise json_store.corrupt_error(INDEX_SOURCE_NAME, "索引正文清单不属于该知识库")
    if not isinstance(payload.get("text_set_digest"), str) or not isinstance(
        payload.get("files"), dict
    ):
        raise json_store.corrupt_error(INDEX_SOURCE_NAME, "索引正文清单字段非法")
    return payload


def export_projection(subject_id: str) -> dict:
    """Current state plus only revisions reachable from its pointers."""

    state = read_state(subject_id)
    revisions: list[dict] = []
    seen: set[tuple[str, str]] = set()
    for material_id, pointer in sorted(state["materials"].items()):
        current = str(pointer["text_revision"])
        while current and (material_id, current) not in seen:
            seen.add((material_id, current))
            revision = read_revision(subject_id, material_id, current)
            revisions.append(copy.deepcopy(revision))
            base = revision.get("base_text_revision")
            current = str(base) if isinstance(base, str) else ""
    revisions.sort(
        key=lambda row: (
            str(row.get("material_id")),
            str(row.get("created_at")),
            str(row.get("text_revision")),
        )
    )
    return {
        "schema_version": SCHEMA_VERSION,
        "state": state,
        "revisions": revisions,
    }


__all__ = [
    "INDEX_SOURCE_NAME",
    "MAX_BLOCKS",
    "MAX_BYTES",
    "MAX_CODEPOINTS",
    "ORIGINS",
    "REQUESTS_NAME",
    "REVISIONS_DIR",
    "STATE_NAME",
    "current_text_identity",
    "export_projection",
    "kb_has_user_edits",
    "prepare_index_source",
    "public_block",
    "read_index_source",
    "read_revision",
    "read_scope",
    "read_state",
    "resolve_material_text",
    "restore_material_text",
    "save_item_text",
    "save_material_text",
    "state_path",
    "text_set_digest_for_kb",
    "text_set_digest_from_source_set",
    "text_set_proof",
]


def prepare_clear_user_override(
    subject_id: str,
    material_id: str,
    *,
    expected_text_revision: str,
    expected_material_revision: str,
) -> tuple[str, dict] | None:
    """Return the state text that removes one current user pointer.

    This is a read-only preparation for a larger atomic publication.  It never
    writes; the caller must either commit the returned state text in the same
    transaction as the replacement body/provenance or discard it.
    """

    state = read_state(subject_id)
    pointer = state["materials"].get(material_id)
    if pointer is None:
        return None
    if (
        str(pointer.get("text_revision") or "") != str(expected_text_revision)
        or str(pointer.get("material_revision") or "") != str(expected_material_revision)
    ):
        raise WorkbenchError(WorkbenchCode.REVISION_CONFLICT)
    materials = {key: dict(value) for key, value in state["materials"].items() if key != material_id}
    payload = {
        "schema_version": SCHEMA_VERSION,
        "revision": _state_revision(materials),
        "materials": materials,
        "updated_at": utc_now(),
    }
    validated = _validate_state(payload)
    return json.dumps(validated, ensure_ascii=False, sort_keys=True, separators=(",", ":")) + "\n", {
        "state_revision": validated["revision"], "removed_text_revision": str(expected_text_revision)
    }
