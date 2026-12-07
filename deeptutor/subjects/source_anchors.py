"""Verifiable source anchors for learning entities (SUB-R3).

An anchor is a small, server-issued citation into one immutable material
revision: material id + revision + artifact digest + block id + exact quote.
It never contains a host path.  Building and resolving anchors only reads
existing parse/text artifacts; it never invokes a parser, OCR, an embedding
model or an LLM.

The physical page is always 1-based.  The parser's original page position is
kept separately (for example MinerU's zero-based ``page_idx``) instead of
guessing a textbook page.  Character ranges are Unicode code-point half-open
offsets **inside the referenced block text**, which is the only unit the block
itself exposes independently of the parser.
"""

from __future__ import annotations

from contextlib import contextmanager
from contextvars import ContextVar
from functools import wraps
import hashlib
import re
from typing import Any, Mapping, Sequence

from deeptutor.subjects import material_catalog, material_text
from deeptutor.subjects.workbench_contracts import HASH_RE, MATERIAL_ID_RE
from deeptutor.subjects.workbench_errors import WorkbenchCode, WorkbenchError

ANCHOR_ID_RE = re.compile(r"^src_[A-Za-z0-9_-]{1,100}$")
TEXT_REVISION_RE = re.compile(r"^(?:auto|txtrev)_[A-Za-z0-9_-]{1,100}$")
MAX_QUOTE = 4000
_FIELDS = {
    "anchor_id",
    "subject_id",
    "material_id",
    "material_revision",
    "artifact_sha256",
    "block_id",
    "quote",
    "char_range",
    "page",
    "slide",
    "section",
    "time_range",
    "parser_position",
    "validity",
    "user_edited",
}
_OPTIONAL_FIELDS = {"text_revision", "mapping"}
_MAPPINGS = material_text.MAPPINGS
_VALIDITY = ("current", "stale", "source_deleted")
_PARSER_FIELDS = ("page_idx", "page", "page_number", "page_no", "slide_idx", "slide")
_PARSER_BASES = ("zero_based", "one_based", "unknown")


def _invalid(detail: str) -> WorkbenchError:
    return WorkbenchError(WorkbenchCode.INVALID_INPUT, detail=detail)


def _safe_text(value: Any, what: str, *, maximum: int = 256, allow_empty: bool = False) -> str:
    if not isinstance(value, str):
        raise _invalid(f"{what} 必须是文本")
    text = value
    if not allow_empty and not text.strip():
        raise _invalid(f"{what} 不能为空")
    if len(text) > maximum:
        raise _invalid(f"{what} 过长")
    if "\x00" in text:
        raise _invalid(f"{what} 含非法字符")
    return text


def _safe_page(value: Any, what: str) -> int | None:
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        raise _invalid(f"{what} 必须是 1 开始的整数")
    return value


def _safe_section(value: Any) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str):
        raise _invalid("section 必须是文本")
    text = value.strip()
    return text[:1000] if text else None


def _safe_parser_position(value: Any) -> dict | None:
    if value is None:
        return None
    if not isinstance(value, Mapping) or set(value) != {"field", "value", "basis"}:
        raise _invalid("parser_position 字段非法")
    field = value.get("field")
    basis = value.get("basis")
    number = value.get("value")
    if field not in _PARSER_FIELDS or basis not in _PARSER_BASES:
        raise _invalid("parser_position 字段非法")
    if isinstance(number, bool) or not isinstance(number, int) or number < 0:
        raise _invalid("parser_position 数值非法")
    return {"field": str(field), "value": int(number), "basis": str(basis)}


def _safe_char_range(value: Any) -> dict | None:
    if value is None:
        return None
    if not isinstance(value, Mapping) or set(value) != {"start", "end", "unit"}:
        raise _invalid("char_range 字段非法")
    start, end = value.get("start"), value.get("end")
    if value.get("unit") != "codepoint":
        raise _invalid("char_range 单位必须是 codepoint")
    if (
        isinstance(start, bool)
        or isinstance(end, bool)
        or not isinstance(start, int)
        or not isinstance(end, int)
        or start < 0
        or end <= start
    ):
        raise _invalid("char_range 范围非法")
    return {"start": start, "end": end, "unit": "codepoint"}


def _safe_time_range(value: Any) -> dict | None:
    if value is None:
        return None
    if not isinstance(value, Mapping) or set(value) != {"start_ms", "end_ms", "accuracy"}:
        raise _invalid("time_range 字段非法")
    start, end = value.get("start_ms"), value.get("end_ms")
    if value.get("accuracy") != "chunk":
        raise _invalid("time_range 精度必须是 chunk")
    if (
        isinstance(start, bool)
        or isinstance(end, bool)
        or not isinstance(start, int)
        or not isinstance(end, int)
        or start < 0
        or end <= start
    ):
        raise _invalid("time_range 范围非法")
    return {"start_ms": start, "end_ms": end, "accuracy": "chunk"}


def validate_anchor_shape(payload: Mapping[str, Any]) -> dict:
    """Validate the published SourceAnchor shape (optional text revision)."""
    if not isinstance(payload, Mapping) or not (
        set(payload) == _FIELDS
        or set(payload) == _FIELDS | _OPTIONAL_FIELDS
        or set(payload) == _FIELDS | {"text_revision"}
    ):
        raise _invalid("来源锚点字段非法")
    anchor_id = payload.get("anchor_id")
    if not isinstance(anchor_id, str) or ANCHOR_ID_RE.fullmatch(anchor_id) is None:
        raise _invalid("来源锚点 id 非法")
    subject_id = _safe_text(payload.get("subject_id"), "subject_id")
    material_id = payload.get("material_id")
    if not isinstance(material_id, str) or MATERIAL_ID_RE.fullmatch(material_id) is None:
        raise _invalid("材料 id 非法")
    material_revision = _safe_text(payload.get("material_revision"), "material_revision")
    digest = payload.get("artifact_sha256")
    if not isinstance(digest, str) or HASH_RE.fullmatch(digest) is None:
        raise _invalid("来源摘要非法")
    block_id = _safe_text(payload.get("block_id"), "block_id")
    quote = _safe_text(payload.get("quote"), "quote", maximum=MAX_QUOTE)
    parser = _safe_parser_position(payload.get("parser_position"))
    page = _safe_page(payload.get("page"), "page")
    slide = _safe_page(payload.get("slide"), "slide")
    if page is not None and parser is not None and parser.get("field") == "page_idx":
        if parser.get("basis") != "zero_based" or int(parser["value"]) + 1 != page:
            raise _invalid("页码与解析器原始位置不一致")
    if slide is not None and parser is not None and parser.get("field") == "slide_idx":
        if parser.get("basis") != "zero_based" or int(parser["value"]) + 1 != slide:
            raise _invalid("幻灯片页码与解析器原始位置不一致")
    validity = payload.get("validity")
    if validity not in _VALIDITY:
        raise _invalid("来源有效性非法")
    if not isinstance(payload.get("user_edited"), bool):
        raise _invalid("user_edited 必须是布尔值")
    text_revision = payload.get("text_revision")
    if text_revision is not None and (
        not isinstance(text_revision, str)
        or TEXT_REVISION_RE.fullmatch(text_revision) is None
    ):
        raise _invalid("来源正文版本非法")
    mapping = payload.get("mapping")
    if mapping is not None and mapping not in _MAPPINGS:
        raise _invalid("来源正文映射非法")
    out = {
        "anchor_id": anchor_id,
        "subject_id": subject_id,
        "material_id": material_id,
        "material_revision": material_revision,
        "artifact_sha256": digest,
        "block_id": block_id,
        "quote": quote,
        "char_range": _safe_char_range(payload.get("char_range")),
        "page": page,
        "slide": slide,
        "section": _safe_section(payload.get("section")),
        "time_range": _safe_time_range(payload.get("time_range")),
        "parser_position": parser,
        "validity": str(validity),
        "user_edited": bool(payload["user_edited"]),
    }
    if text_revision is not None:
        out["text_revision"] = text_revision
    if mapping is not None:
        out["mapping"] = mapping
    return out


def anchor_id_for(
    *,
    subject_id: str,
    material_id: str,
    material_revision: str,
    sha256: str,
    block_id: str,
    quote: str,
    start: int,
    end: int,
    user_edited: bool,
    text_revision: str | None = None,
) -> str:
    payload = [
        subject_id,
        material_id,
        material_revision,
        sha256,
        block_id,
        quote,
        int(start),
        int(end),
        bool(user_edited),
    ]
    if text_revision is not None:
        payload.append(str(text_revision))
    seed = "\0".join(str(value) for value in payload).encode("utf-8")
    return "src_" + hashlib.sha256(seed).hexdigest()[:28]


def _lecture_time_range(
    subject_id: str, record: Mapping[str, Any], quote: str
) -> dict | None:
    """Only a real retained chunk containing the exact quote may supply time."""
    if record.get("representation") != "cleaned_transcript" or not record.get("lecture_id"):
        return None
    lecture_id = str(record.get("lecture_id") or "")
    raw_revision = str(record.get("import_raw_revision") or "")
    clean_revision = str(record.get("import_clean_revision") or "")
    if not lecture_id or not raw_revision or not clean_revision:
        return None
    try:
        from deeptutor.subjects import lectures

        state = lectures._read_state(subject_id)
        row = next(
            (item for item in (state or {}).get("lectures", []) if item.get("lecture_id") == lecture_id),
            None,
        )
        if row is None or row.get("raw_revision") != raw_revision:
            return None
        clean = lectures.get_clean_record(subject_id, lecture_id, clean_revision)
        if clean.get("user_edited"):
            return None
        block = next(
            (item for item in lectures.detection_blocks(clean) if quote in str(item.get("text") or "")),
            None,
        )
        if block is None:
            return None
        from deeptutor.subjects.lecture_cleaning import build_blocks

        raw = lectures.read_raw(subject_id, row)
        raw_blocks = {str(item["id"]): item for item in build_blocks(raw, raw_revision)}
        raw_block = raw_blocks.get(str(block.get("id")))
        if raw_block is None:
            return None
        start = int(raw_block.get("char_start") or 0)
        end = int(raw_block.get("char_end") or 0)
        for chunk in row.get("time_chunks") or []:
            if int(chunk.get("start_char") or 0) <= start and end <= int(chunk.get("end_char") or -1):
                return {
                    "start_ms": int(chunk["start_ms"]),
                    "end_ms": int(chunk["end_ms"]),
                    "accuracy": "chunk",
                }
    except Exception:
        return None
    return None


def _lecture_user_edited(subject_id: str, record: Mapping[str, Any]) -> bool:
    if record.get("representation") != "cleaned_transcript":
        return False
    from deeptutor.subjects import lectures
    clean = lectures.get_clean_record(subject_id, str(record.get("lecture_id") or ""), str(record.get("import_clean_revision") or ""))
    return bool(clean.get("user_edited"))


def build_anchor(
    subject_id: str,
    record: Mapping[str, Any],
    block: Mapping[str, Any],
    quote: str,
    *,
    user_edited: bool = False,
    source_range: Mapping[str, Any] | None = None,
) -> dict:
    """Build one anchor after verifying the quote is an exact block substring."""
    if not isinstance(quote, str) or not quote or len(quote) > MAX_QUOTE:
        raise _invalid("来源引用长度非法")
    text = block.get("text")
    block_id = block.get("id")
    if not isinstance(text, str) or not isinstance(block_id, str) or not block_id:
        raise _invalid("来源块非法")
    lower, upper = 0, len(text)
    if source_range is not None:
        lower, upper = int(source_range["start"]), int(source_range["end"])
        if not 0 <= lower <= upper <= len(text):
            raise _invalid("来源切片范围非法")
    start = text.find(quote, lower, upper)
    if start < 0:
        raise _invalid("来源引用不是原文的精确片段")
    end = start + len(quote)
    digest = str(record.get("sha256") or "")
    revision = str(record.get("revision") or "")
    material_id = str(record.get("material_id") or "")
    block_mapping = str(block.get("mapping") or "exact")
    text_revision = block.get("text_revision")
    if text_revision is not None and (
        not isinstance(text_revision, str)
        or TEXT_REVISION_RE.fullmatch(text_revision) is None
    ):
        raise _invalid("来源正文版本非法")
    user_edited = (
        bool(user_edited)
        or block_mapping in {"user_edited_unlocated", "quality_region"}
        or _lecture_user_edited(subject_id, record)
    )
    if HASH_RE.fullmatch(digest) is None or not revision or not material_id:
        raise _invalid("来源材料版本非法")
    page = _safe_page(block.get("page"), "page")
    slide = _safe_page(block.get("slide"), "slide")
    parser = _safe_parser_position(block.get("parser_position"))
    anchor = {
        "anchor_id": anchor_id_for(
            subject_id=subject_id,
            material_id=material_id,
            material_revision=revision,
            sha256=digest,
            block_id=block_id,
            quote=quote,
            start=start,
            end=end,
            user_edited=bool(user_edited),
            text_revision=text_revision if isinstance(text_revision, str) else None,
        ),
        "subject_id": subject_id,
        "material_id": material_id,
        "material_revision": revision,
        "artifact_sha256": digest,
        "block_id": block_id,
        "quote": quote,
        "char_range": {"start": start, "end": end, "unit": "codepoint"},
        "page": page,
        "slide": slide,
        "section": _safe_section(block.get("section")),
        "time_range": _lecture_time_range(subject_id, record, quote),
        "parser_position": parser,
        "validity": "current",
        "user_edited": bool(user_edited),
    }
    if isinstance(text_revision, str):
        anchor["text_revision"] = text_revision
        anchor["mapping"] = block_mapping
    return validate_anchor_shape(anchor)


def _current_record(subject_id: str, material_id: str) -> Mapping[str, Any] | None:
    try:
        record, _revision, _legacy = material_catalog.find_material(subject_id, material_id)
        return record
    except Exception:
        return None


class _SourceCache:
    def __init__(self) -> None:
        self._rows: dict[tuple[str, str], dict] = {}

    def projection(self, subject_id: str, material_id: str) -> dict:
        key = (subject_id, material_id)
        if key not in self._rows:
            try:
                projection = material_text.resolve_material_text(subject_id, material_id)
                self._rows[key] = dict(projection)
            except Exception:
                self._rows[key] = {"status": "unavailable", "blocks": []}
        return self._rows[key]


_READ_CACHE: ContextVar[_SourceCache | None] = ContextVar("study_source_read_cache", default=None)


@contextmanager
def read_scope():
    if _READ_CACHE.get() is not None:
        yield
        return
    token = _READ_CACHE.set(_SourceCache())
    try:
        with material_text.read_scope():
            yield
    finally:
        _READ_CACHE.reset(token)


def cached_read(function):
    @wraps(function)
    def run(*args, **kwargs):
        with read_scope():
            return function(*args, **kwargs)
    return run


def refresh_anchor(
    subject_id: str,
    payload: Mapping[str, Any],
    *,
    cache: _SourceCache | None = None,
) -> dict:
    """Re-check the actual current material revision/block/quote on every read."""
    anchor = validate_anchor_shape(payload)
    if anchor["subject_id"] != subject_id:
        raise WorkbenchError(WorkbenchCode.INVALID_INPUT, detail="来源不属于当前科目")
    record = _current_record(subject_id, anchor["material_id"])
    if record is None or record.get("deleted"):
        return {**anchor, "validity": "source_deleted"}
    if record.get("representation") == "lecture_signals":
        from deeptutor.subjects import lesson_signal_publication
        if not lesson_signal_publication.is_current(subject_id, record):
            return {**anchor, "validity": "stale"}
    if (
        str(record.get("revision") or "") != anchor["material_revision"]
        or str(record.get("sha256") or "") != anchor["artifact_sha256"]
    ):
        return {**anchor, "validity": "stale"}
    if record.get("representation") == "cleaned_transcript":
        from deeptutor.subjects import lecture_projection
        if not lecture_projection.text_is_current(subject_id, record, anchor["quote"]):
            return {**anchor, "validity": "stale"}
        if not lecture_projection.is_current(subject_id, record):
            anchor = {**anchor, "time_range": None}
    projection = (cache or _READ_CACHE.get() or _SourceCache()).projection(subject_id, anchor["material_id"])
    status, blocks = projection.get("status"), projection.get("blocks") or []
    if status != "available":
        return {**anchor, "validity": "stale"}
    try:
        projection_source_sha = str(
            projection.get("source_file_sha256")
            or projection.get("source_sha256")
            or ""
        )
        if projection_source_sha != anchor["artifact_sha256"]:
            return {**anchor, "validity": "stale"}
    except Exception:
        return {**anchor, "validity": "stale"}
    anchor_text_revision = anchor.get("text_revision")
    projection_text_revision = projection.get("text_revision")
    if anchor_text_revision is not None:
        if str(anchor_text_revision) != str(projection_text_revision):
            return {**anchor, "validity": "stale"}
    elif projection.get("user_edited"):
        # A legacy anchor cannot silently follow a newer user revision.
        return {**anchor, "validity": "stale"}
    block = next((row for row in blocks if str(row.get("id")) == anchor["block_id"]), None)
    if block is None or anchor["quote"] not in str(block.get("text") or ""):
        return {**anchor, "validity": "stale"}
    char_range = anchor.get("char_range")
    if char_range is not None:
        text = str(block.get("text") or "")
        start, end = int(char_range["start"]), int(char_range["end"])
        if end > len(text) or text[start:end] != anchor["quote"]:
            return {**anchor, "validity": "stale"}
    if anchor.get("page") is not None and block.get("page") != anchor["page"]:
        return {**anchor, "validity": "stale"}
    if anchor.get("slide") is not None and block.get("slide") != anchor["slide"]:
        return {**anchor, "validity": "stale"}
    from deeptutor.subjects import exam_rows
    if (
        (exam_rows.confirmed_block(block) or exam_rows.pending_block(block))
        and not _derived_page_is_located(subject_id, record, block, anchor)
    ):
        return {**anchor, "validity": "stale"}
    if anchor.get("parser_position") is not None and block.get("parser_position") != anchor["parser_position"]:
        return {**anchor, "validity": "stale"}
    if anchor.get("section") is not None and block.get("section") != anchor["section"]:
        return {**anchor, "validity": "stale"}
    try:
        actual_edited = (
            bool(projection.get("user_edited"))
            or block.get("mapping") in {"user_edited_unlocated", "quality_region"}
            or _lecture_user_edited(subject_id, record)
        )
        if (
            anchor_text_revision and not anchor["user_edited"] and block.get("mapping") == "exact"
            and record.get("representation") != "cleaned_transcript"
        ):
            # Page adoption shares the user revision store. The revision, quote,
            # coordinates and block mapping identify this unchanged source span.
            actual_edited = False
        if actual_edited != anchor["user_edited"]:
            return {**anchor, "validity": "stale"}
        if anchor.get("mapping") is not None and anchor["mapping"] != str(
            block.get("mapping") or "exact"
        ):
            return {**anchor, "validity": "stale"}
        if anchor.get("time_range") is not None and anchor["time_range"] != _lecture_time_range(subject_id, record, anchor["quote"]):
            return {**anchor, "validity": "stale"}
    except Exception:
        return {**anchor, "validity": "stale"}
    start = int((anchor.get("char_range") or {}).get("start", str(block["text"]).find(anchor["quote"])))
    expected_id = anchor_id_for(subject_id=subject_id, material_id=anchor["material_id"], material_revision=anchor["material_revision"], sha256=anchor["artifact_sha256"], block_id=anchor["block_id"], quote=anchor["quote"], start=start, end=start + len(anchor["quote"]), user_edited=anchor["user_edited"], text_revision=anchor_text_revision)
    if anchor["anchor_id"] != expected_id:
        return {**anchor, "validity": "stale"}
    return {**anchor, "validity": "current"}


def refresh_anchors(subject_id: str, anchors: Sequence[Mapping[str, Any]]) -> list[dict]:
    cache = _READ_CACHE.get() or _SourceCache()
    return [refresh_anchor(subject_id, item, cache=cache) for item in anchors]


def validity_for(anchors: Sequence[Mapping[str, Any]]) -> str:
    states = [str(item.get("validity") or "stale") for item in anchors]
    if not states or any(state == "source_deleted" for state in states):
        return "source_deleted"
    if any(state != "current" for state in states):
        return "stale"
    return "current"


def all_current(anchors: Sequence[Mapping[str, Any]]) -> bool:
    return bool(anchors) and all(item.get("validity") == "current" for item in anchors)


def _matches_parser_span(
    subject_id: str, material_id: str, block: Mapping[str, Any]
) -> bool:
    """Verify a selected passage against the actual parser block and page."""
    from deeptutor.subjects import material_reader

    try:
        span = _safe_char_range(block.get("source_range"))
        if span is None:
            return False
        raw = material_reader.source_blocks(subject_id, material_id)
    except (WorkbenchError, OSError, ValueError):
        return False
    source_id = block.get("source_block_id")
    for source in raw.get("blocks") or []:
        if source.get("id") == source_id and source.get("page") == block.get("page"):
            text = str(source.get("text") or "")
            start, end = span["start"], span["end"]
            return end <= len(text) and text[start:end] == block["text"]
    return False


def _matches_page_block(block, candidates) -> bool:
    """Match the exact restored block, rather than a nearby original page."""
    return any(
        all(row.get(key) == block.get(key) for key in ("id", "page", "text", "source_block_id"))
        for row in candidates
    )


def _matches_local_derivation(subject_id, record, block) -> bool:
    """Revalidate a changed span using only the referenced page's saved evidence."""
    from deeptutor.subjects import document_local_reading, material_reader

    page = block["page"]
    text = block["text"]
    reason = block.get("quality_reason")
    pending = reason == "courseware_semantic_pending"
    if pending:
        warning = f"【教材原文待核对 · 第 {page} 页】\n"
        if not text.startswith(warning):
            return False
        text = text.removeprefix(warning)
    raw = material_reader.source_blocks(subject_id, record["material_id"])
    page_blocks = [row for row in raw.get("blocks") or [] if row.get("page") == page]
    if not any(row.get("id") == block.get("source_block_id") for row in page_blocks):
        return False
    selection = document_local_reading.select(subject_id, record, {**raw, "blocks": page_blocks})
    choice = selection.get(page) or {}
    if not choice or (not pending and choice.get("reason") != reason):
        return False
    # A policy revision can regenerate block ids. The raw block id, physical
    # page and entire independently reproduced text remain the binding.
    matches = [
        row for row in choice.get("blocks") or []
        if row.get("mapping") == "quality_region" and row.get("page") == page
        and row.get("source_block_id") == block["source_block_id"] and row.get("text") == text
    ]
    return len(matches) == 1


def _matches_confirmed_exam_row(subject_id, record, block, anchor) -> bool:
    """Only a quote wholly within one current, archived row can open its original page."""
    from deeptutor.subjects import exam_rows, material_pages, material_reader

    span = anchor.get("char_range")
    if not span or not exam_rows.eligible(record):
        return False
    mid, page = record["material_id"], anchor["page"]
    raw = material_reader.source_blocks(subject_id, mid)
    review = material_pages.material_reviews(subject_id, mid, record=record, projection=raw)
    if review.get("text_revision") != anchor.get("text_revision"):
        return False
    entry = (review.get("pages") or {}).get(f"page:{page}") or {}
    if entry.get("review_state") != "confirmed":
        return False
    matches = []
    for row_id, decision in (entry.get("exam_decisions") or {}).items():
        if decision.get("page") != page or decision.get("block_id") != block["id"]:
            continue
        applied = decision.get("applied")
        region = exam_rows._unique_line(block["text"], applied) if applied else None
        if region and region[0] <= span["start"] < span["end"] <= region[1]:
            matches.append((row_id, decision))
    if len(matches) != 1:
        return False
    row_id, decision = matches[0]
    return any(
        row["id"] == row_id and row["page"] == page
        and any(proof in row["evidence"] for proof in decision.get("evidence") or [])
        for row in exam_rows.readings(subject_id, record, page)
    )


def confirmed_exam_scope_page(subject_id, record, block, quote, text_revision) -> int | None:
    """Revalidate one confirmed exam block against its current page scope."""
    from deeptutor.subjects import exam_rows

    page = block.get("page")
    if (not exam_rows.confirmed_block(block) or type(page) is not int or page < 1
            or not isinstance(quote, str) or not quote or not text_revision):
        return None
    text = str(block.get("text") or "")
    start = text.find(quote)
    if start < 0 or text.find(quote, start + 1) >= 0:
        return None
    anchor = {"page": page, "text_revision": text_revision,
              "char_range": {"start": start, "end": start + len(quote)}}
    return page if _matches_confirmed_exam_scope(subject_id, record, block, anchor) else None


def exam_scope_page(subject_id, record, block, quote, text_revision) -> int | None:
    """Resolve confirmed rows and unresolved hints against their live scope."""
    from deeptutor.subjects import exam_rows

    if not exam_rows.pending_block(block):
        return confirmed_exam_scope_page(subject_id, record, block, quote, text_revision)
    page = block.get("page")
    if type(page) is not int or page < 1 or quote != block.get("text") or not text_revision:
        return None
    anchor = {"page": page, "text_revision": text_revision}
    return page if _matches_pending_exam_scope(subject_id, record, block, anchor) else None


def confirmed_exam_page(subject_id, record, block, quote, text_revision) -> int | None:
    """Return a physical page for an exact citation to one confirmed exam row."""
    page = block.get("page")
    if block.get("mapping") != "user_edited_unlocated" or type(page) is not int or page < 1:
        return None
    if not isinstance(quote, str) or not quote or not text_revision:
        return None
    text = block["text"]
    start = text.find(quote)
    if start < 0 or text.find(quote, start + 1) >= 0:
        return None
    anchor = {
        "page": page,
        "text_revision": text_revision,
        "char_range": {"start": start, "end": start + len(quote)},
    }
    return page if _derived_page_is_located(subject_id, record, block, anchor) else None


def _confirmed_exam_entry(subject_id, record, page):
    from deeptutor.subjects import material_pages, material_reader, material_text

    projection = material_reader.source_blocks(subject_id, record["material_id"])
    review = material_pages.material_reviews(
        subject_id, record["material_id"], record=record, projection=projection
    )
    entry = (review.get("pages") or {}).get(f"page:{page}") or {}
    current = material_pages.exam_scope_is_current(
        subject_id, record, page, entry,
        projection=projection,
        effective=material_text.resolve_material_text(
            subject_id, record["material_id"], record=record
        ),
    )
    return entry, current


def _matches_confirmed_exam_scope(subject_id, record, block, anchor) -> bool:
    """A confirmed exam block can open its physical page only while its scope is current."""
    page = anchor.get("page")
    entry, current = _confirmed_exam_entry(subject_id, record, page)
    scope = entry.get("review_scope") or {}
    if (not current or entry.get("review_state") != "confirmed"
            or anchor.get("text_revision") != scope.get("text_revision")):
        return False
    blocks = [row for row in entry.get("blocks") or [] if isinstance(row, Mapping)]
    source_id = str(block.get("source_block_id") or "")
    if source_id.startswith("exam_"):
        # The original receipt must still decode this row; a removed or
        # changed receipt cannot leave a precise page link behind.
        from deeptutor.subjects import exam_rows
        if not any(row.get("id") == source_id for row in exam_rows.readings(
                subject_id, record, page)):
            return False
    return any(
        str(row.get("id")) == str(block.get("id"))
        and str(row.get("text")) == str(block.get("text"))
        and row.get("page") == page
        for row in blocks
    )


def _matches_pending_exam_scope(subject_id, record, block, anchor) -> bool:
    """Pending hints may point to the page, but never to a precise verified row."""
    page = anchor.get("page")
    entry, current = _confirmed_exam_entry(subject_id, record, page)
    scope = entry.get("review_scope") or {}
    if not current or anchor.get("text_revision") != scope.get("text_revision"):
        return False
    source_id = str(block.get("source_block_id") or "")
    if source_id.startswith("exam_"):
        from deeptutor.subjects import exam_rows
        if not any(row.get("id") == source_id for row in exam_rows.readings(
                subject_id, record, page)):
            return False
    return any(
        str(row.get("id")) == str(block.get("id"))
        for row in entry.get("blocks") or [] if isinstance(row, Mapping)
    )


def _derived_page_is_located(subject_id, record, block, anchor) -> bool:
    from deeptutor.subjects import exam_print, exam_rows
    from deeptutor.subjects.errors import SubjectStorageError

    if not record or anchor.get("page") is None or anchor.get("text_revision") is None:
        return False
    try:
        if block.get("mapping") == "user_edited_unlocated":
            return _matches_confirmed_exam_row(subject_id, record, block, anchor)
        if block.get("mapping") != "quality_region" or not block.get("source_block_id"):
            return False
        reason = block.get("quality_reason")
        if reason in {"local_fraction_repair", "local_figure_relation", "courseware_semantic_pending"}:
            return _matches_local_derivation(subject_id, record, block)
        if reason == "exam_print_draft":
            draft = exam_print.printed_draft(subject_id, record, anchor["page"]) or {}
            return _matches_page_block(block, draft.get("blocks") or [])
        if exam_rows.confirmed_block(block):
            return _matches_confirmed_exam_scope(subject_id, record, block, anchor)
        if exam_rows.pending_block(block):
            return _matches_pending_exam_scope(subject_id, record, block, anchor)
    except (WorkbenchError, SubjectStorageError, OSError, RuntimeError, ValueError):
        # A missing receipt or an unavailable derivation must not turn into a page hint.
        return False
    return False


def resolve_anchor(subject_id: str, anchor: Mapping[str, Any]) -> dict:
    """Resolve one anchor to its actual text and a controlled material URL."""
    cache = _READ_CACHE.get() or _SourceCache()
    current = refresh_anchor(subject_id, anchor, cache=cache)
    result: dict[str, Any] = {
        "anchor": current,
        "status": current["validity"],
        "block_text": None,
        "url": None,
    }
    record = _current_record(subject_id, current["material_id"])
    if record and record.get("representation") == "lecture_signals":
        from deeptutor.subjects import lesson_signal_indexing
        try:
            result["lesson_sources"] = lesson_signal_indexing.evidence_links(
                subject_id, record, current["block_id"], source_sha256=current["artifact_sha256"])
        except WorkbenchError:
            result["lesson_sources"] = []
    if current["validity"] == "stale" and record and current.get("user_edited"):
        from deeptutor.subjects import exam_rows

        projection = cache.projection(subject_id, current["material_id"])
        if (record.get("sha256") == current["artifact_sha256"]
                and projection.get("text_revision") == current.get("text_revision")):
            block = next((row for row in projection.get("blocks") or []
                          if str(row.get("id")) == current["block_id"]), None)
            if (exam_rows.confirmed_block(block) or exam_rows.pending_block(block)):
                span = current.get("char_range") or {}
                body = str(block.get("text") or "")
                if span and body[span["start"]:span["end"]] == current["quote"]:
                    result["url"] = f"/api/v1/subjects/{subject_id}/materials/{current['material_id']}/text-preview"
    if current["validity"] == "current":
        projection = cache.projection(subject_id, current["material_id"])
        block = next(
            (row for row in projection.get("blocks") or [] if str(row.get("id")) == current["block_id"]),
            None,
        )
        if block is not None:
            result["block_text"] = str(block.get("text") or "")[:MAX_QUOTE]
            base_url = (
                f"/api/v1/subjects/{subject_id}/materials/"
                f"{current['material_id']}/file"
            )
            located_source = (
                current.get("mapping") == "quality_region"
                and current.get("page") is not None
                and block.get("source_block_id")
                and (
                    projection.get("formula_review_revision")
                    or _matches_parser_span(subject_id, current["material_id"], block)
                )
            )
            if (
                current.get("user_edited")
                and not located_source
                and not _derived_page_is_located(subject_id, record, block, current)
            ):
                # Arbitrary edits have no trusted original coordinates. Send
                # those citations to the corresponding effective text.
                base_url = (
                    f"/api/v1/subjects/{subject_id}/materials/"
                    f"{current['material_id']}/text-preview"
                )
                result["url"] = base_url
                return result
            if current.get("page"):
                base_url += f"#page={current['page']}"
            elif current.get("slide"):
                base_url += f"#slide={current['slide']}"
            else:
                base_url += f"#block={current['block_id']}"
            result["url"] = base_url
        else:  # pragma: no cover - refresh_anchor just proved it exists
            result["status"] = "stale"
    return result


def context_lines(subject_id: str, anchors: Sequence[Mapping[str, Any]], *, limit: int = 3) -> list[str]:
    """Bounded, untrusted source citations for prompts."""
    rows: list[str] = []
    for anchor in list(anchors)[: max(0, limit)]:
        current = refresh_anchor(subject_id, anchor)
        if current["validity"] != "current":
            continue
        where = f"第{current['page']}页" if current.get("page") else (
            f"幻灯片{current['slide']}" if current.get("slide") else current["block_id"]
        )
        rows.append(
            f"{where}：{current['quote'][:200]} "
            f"（来源：/api/v1/subjects/{subject_id}/sources/{current['anchor_id']}）"
        )
    return rows


def enrich_retrieval_sources(
    subject_id: str, sources: Sequence[dict], *, kb_name: str | None = None
) -> list[dict]:
    """Add optional material/revision/block facts to existing retrieval sources.

    This does not run a parser: it only uses the material catalog plus an
    already saved parse/text projection.  A source whose snippet cannot be
    matched to a saved block keeps the older DTO fields and gains no invented
    block id.
    """
    rows, _revision, _legacy = material_catalog.effective_materials(subject_id)
    by_name: dict[str, dict] = {}
    for row in rows:
        if row.get("deleted"):
            continue
        if kb_name and str(row.get("kb_name") or "") != kb_name:
            continue
        by_name.setdefault(str(row.get("filename") or ""), row)
    out: list[dict] = []
    cache: dict[str, list[dict]] = {}
    for original in sources:
        source = dict(original)
        filename = str(source.get("title") or source.get("file_name") or "")
        record = by_name.get(filename)
        if record is None:
            out.append(source)
            continue
        source.setdefault("material_id", str(record.get("material_id") or ""))
        source.setdefault("material_revision", str(record.get("revision") or ""))
        source.setdefault("artifact_sha256", str(record.get("sha256") or ""))
        snippet = str(source.get("content") or source.get("text") or "")[:120]
        if snippet:
            material_id = str(record["material_id"])
            if material_id not in cache:
                try:
                    projection = material_text.resolve_material_text(
                        subject_id, material_id, record=record
                    )
                    cache[material_id] = list(projection.get("blocks") or [])
                    source.setdefault("text_revision", str(projection.get("text_revision") or ""))
                    source.setdefault(
                        "effective_text_signature",
                        str(projection.get("effective_text_signature") or ""),
                    )
                except Exception:
                    cache[material_id] = []
            block = next((item for item in cache[material_id] if snippet in str(item.get("text") or "")), None)
            if block is not None:
                source.setdefault("block_id", str(block.get("id") or ""))
                source.setdefault("page", block.get("page"))
                source.setdefault("slide", block.get("slide"))
                source.setdefault("parser_position", block.get("parser_position"))
                source.setdefault("mapping", str(block.get("mapping") or "exact"))
        out.append(source)
    return out


__all__ = [
    "ANCHOR_ID_RE",
    "MAX_QUOTE",
    "all_current",
    "anchor_id_for",
    "build_anchor",
    "confirmed_exam_page",
    "confirmed_exam_scope_page",
    "context_lines",
    "enrich_retrieval_sources",
    "refresh_anchor",
    "refresh_anchors",
    "resolve_anchor",
    "validate_anchor_shape",
    "validity_for",
]
