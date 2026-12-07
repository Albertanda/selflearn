"""Canonical concepts, aliases, redirects and reversible merge/split.

This module is the shared, bounded canonical store for SL-05.  The store is a
single versioned document (``learning/sl05_knowledge.json``) so a command that
touches several concepts, questions, relations or audit records is one atomic
replacement, not a set of files that can be observed half-applied.  The
existing :mod:`deeptutor.subjects.json_store` lock and atomic writer provide
the storage primitives; contracts remain the shape authority.

Identity rules
--------------
* ``display_name`` is the normalized user-facing name.  Exact source wording is
  kept as explicit aliases (source mentions) with language and evidence; an
  ``ai_inferred`` alias is never presented as a source quote.
* A merge keeps every old concept record, marks it ``merged`` and gives it a
  redirect to the target.  A split keeps the old record, marks it ``split`` and
  lists the new targets.  Resolution follows redirects with a depth bound and
  rejects cycles; a split is intentionally ambiguous unless the caller chooses
  one target.
* Undo restores the affected records only when no later edit changed them.  It
  never blindly overwrites newer user work.
* Legacy knowledge points are mapped only by an explicit concept id; a unique
  name match is stored as a *candidate*, and everything else remains
  ``legacy_unmapped``.  Names are never treated as confirmed identity.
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

from deeptutor.subjects import json_store, material_catalog, material_text, source_anchors, store
from deeptutor.subjects.learning import contracts
from deeptutor.subjects.learning.repository import (
    RepositoryIdempotencyConflict,
    RepositoryRevisionConflict,
)
from deeptutor.subjects.workbench_contracts import utc_now
from deeptutor.subjects.workbench_errors import WorkbenchCode, WorkbenchError

STATE_FILE = "learning/sl05_knowledge.json"
SCHEMA_VERSION = 1
EMPTY_REVISION = "sl05_empty"
MAX_CONCEPTS = 5_000
MAX_COMMANDS = 2_000
MAX_REDIRECT_DEPTH = 8
MAX_OPERATIONS = 64
MAX_REQUESTS = 300
MAX_ALIASES = 100
MAX_EVIDENCE = 200
MAX_LEGACY = 5_000
MAX_QUESTIONS = 20_000
MAX_RELATIONS = 20_000
CONCEPT_STATUSES = ("active", "merged", "split")
LEGACY_STATUSES = ("mapped", "candidate", "legacy_unmapped")

_ID_RE = re.compile(r"^[a-z][a-z0-9_]{1,11}_[A-Za-z0-9_-]{1,100}$")


# ---------------------------------------------------------------------------
# generic state primitives (shared by questions/relations/review)
# ---------------------------------------------------------------------------
def _invalid(detail: str) -> WorkbenchError:
    return WorkbenchError(WorkbenchCode.INVALID_INPUT, detail=detail)


def _conflict(detail: str = "") -> WorkbenchError:
    return WorkbenchError(WorkbenchCode.CONCEPT_CONFLICT, detail=detail)


def canonical(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), default=str)


def digest(value: Any) -> str:
    return hashlib.sha256(canonical(value).encode("utf-8")).hexdigest()


def new_id(prefix: str) -> str:
    return f"{prefix}_{uuid.uuid4().hex[:24]}"


def _new_revision() -> str:
    return "sl05rev_" + hashlib.sha256(uuid.uuid4().bytes).hexdigest()[:28]


def _payload_revision(payload: Mapping[str, Any]) -> str:
    seed = canonical({k: v for k, v in payload.items() if k != "revision"})
    return "crev_" + hashlib.sha256((seed + uuid.uuid4().hex).encode("utf-8")).hexdigest()[:28]


def _empty_state() -> dict[str, Any]:
    return {
        "schema_version": SCHEMA_VERSION,
        "revision": EMPTY_REVISION,
        "concepts": {},
        "legacy": {},
        "operations": {},
        "requests": {},
        "questions": {},
        "relations": {},
        "signals": {},
        "review_batches": {},
        "source_publication": None,
    }


def state_path(subject_id: str) -> Path:
    directory = store.subject_dir(subject_id)
    path = directory / STATE_FILE
    return json_store.confined(directory, path)


def _ensure_learning_dir(subject_id: str) -> Path:
    directory = store.subject_dir(subject_id)
    learning = directory / "learning"
    learning = json_store.confined(directory, learning)
    if not learning.exists():
        json_store.make_directory(learning)
    elif not learning.is_dir() or learning.is_symlink():
        from deeptutor.subjects.errors import StorageIOError

        raise StorageIOError("学习数据目录不是受信目录。", path=learning.name)
    return directory


def _validate_concept_record(subject_id: str, concept_id: str, row: Any, *, path: Path) -> dict[str, Any]:
    if not isinstance(row, dict):
        raise json_store.corrupt_error(path.name, "概念记录不是对象")
    required = {
        "payload",
        "status",
        "merged_into",
        "split_into",
        "legacy_ids",
        "created_at",
        "updated_at",
    }
    if set(row) != required:
        raise json_store.corrupt_error(path.name, "概念记录字段不完整")
    if row.get("status") not in CONCEPT_STATUSES:
        raise json_store.corrupt_error(path.name, "概念状态非法")
    try:
        payload = contracts.validate_concept(row["payload"])
    except contracts.ContractViolation as exc:
        raise json_store.corrupt_error(path.name, f"概念不符合契约 ({exc.code})") from None
    if payload != row["payload"] or payload["id"] != concept_id:
        raise json_store.corrupt_error(path.name, "概念记录未规范化或 id 不一致")
    merged = row.get("merged_into")
    if merged is not None and not isinstance(merged, str):
        raise json_store.corrupt_error(path.name, "merged_into 非法")
    split = row.get("split_into")
    if not isinstance(split, list) or any(not isinstance(item, str) for item in split):
        raise json_store.corrupt_error(path.name, "split_into 非法")
    legacy_ids = row.get("legacy_ids")
    if not isinstance(legacy_ids, list) or any(not isinstance(item, str) for item in legacy_ids):
        raise json_store.corrupt_error(path.name, "legacy_ids 非法")
    if not isinstance(row.get("created_at"), str) or not isinstance(row.get("updated_at"), str):
        raise json_store.corrupt_error(path.name, "概念时间戳非法")
    return row


def _validate_state(subject_id: str, data: Any, *, path: Path) -> dict[str, Any]:
    if not isinstance(data, dict):
        raise json_store.corrupt_error(path.name, "学习规范数据不是对象")
    expected = {
        "schema_version",
        "revision",
        "concepts",
        "legacy",
        "operations",
        "requests",
        "questions",
        "relations",
        "signals",
        "review_batches",
        "source_publication",
    }
    if set(data) != expected:
        raise json_store.corrupt_error(path.name, "学习规范数据字段不完整")
    if data.get("schema_version") != SCHEMA_VERSION:
        raise json_store.corrupt_error(path.name, "不支持的学习规范 schema")
    if not isinstance(data.get("revision"), str) or not data["revision"]:
        raise json_store.corrupt_error(path.name, "学习规范 revision 非法")
    for name in ("concepts", "legacy", "operations", "requests", "questions", "relations", "signals", "review_batches"):
        if not isinstance(data.get(name), dict):
            raise json_store.corrupt_error(path.name, f"{name} 不是对象")
    if len(data["concepts"]) > MAX_CONCEPTS or len(data["legacy"]) > MAX_LEGACY:
        raise json_store.corrupt_error(path.name, "规范概念或旧映射超过上限")
    if len(data["questions"]) > MAX_QUESTIONS or len(data["relations"]) > MAX_RELATIONS:
        raise json_store.corrupt_error(path.name, "规范题目或关系超过上限")
    for concept_id, row in data["concepts"].items():
        _validate_concept_record(subject_id, str(concept_id), row, path=path)
    for legacy_id, row in data["legacy"].items():
        if not isinstance(legacy_id, str) or not isinstance(row, dict) or row.get("status") not in LEGACY_STATUSES:
            raise json_store.corrupt_error(path.name, "旧映射记录非法")
    for request_id, row in data["requests"].items():
        if (
            not isinstance(request_id, str)
            or not isinstance(row, dict)
            or set(row) != {"digest", "result"}
            or not isinstance(row["digest"], str)
            or not isinstance(row["result"], dict)
        ):
            raise json_store.corrupt_error(path.name, "请求回执非法")
    if data.get("source_publication") is not None and not isinstance(data["source_publication"], dict):
        raise json_store.corrupt_error(path.name, "source_publication 非法")
    return data


def read_state(subject_id: str) -> dict[str, Any]:
    """Read the canonical state without creating directories or files."""
    from deeptutor.subjects.learning import publication_transactions

    publication_transactions.assert_readable(subject_id)
    directory = store.subject_dir(subject_id)
    path = json_store.confined(directory, directory / STATE_FILE)
    raw = json_store.read_object(path, default=_empty_state())
    publication_transactions.assert_readable(subject_id)
    return _validate_state(subject_id, raw, path=path)


def _trim(payload: dict[str, Any]) -> None:
    if len(payload["requests"]) > MAX_REQUESTS:
        for key in list(payload["requests"])[: len(payload["requests"]) - MAX_REQUESTS]:
            payload["requests"].pop(key, None)
    if len(payload["operations"]) > MAX_OPERATIONS:
        ordered = sorted(
            payload["operations"],
            key=lambda key: str((payload["operations"][key] or {}).get("created_at") or ""),
        )
        for key in ordered[: len(ordered) - MAX_OPERATIONS]:
            payload["operations"].pop(key, None)


def run_command(
    subject_id: str,
    *,
    request_id: str,
    expected_revision: str,
    action: str,
    payload: Any,
    mutate: Callable[[dict[str, Any]], dict[str, Any]],
    validator: Callable[[dict[str, Any]], None] | None = None,
) -> dict[str, Any]:
    """Idempotent, revision-checked, single-file atomic command.

    The request receipt and the entity/audit changes are written by the same
    atomic object replacement.  A replay returns the original result before
    checking the (possibly stale) expected revision.
    """
    from deeptutor.subjects.workbench_contracts import require_revision, require_uuid4

    request_id = require_uuid4(request_id)
    expected_revision = require_revision(expected_revision, what="规范学习 revision")
    request_digest = digest({"action": action, "payload": payload})
    directory = _ensure_learning_dir(subject_id)
    path = json_store.confined(directory, directory / STATE_FILE)
    with store.subject_transaction(subject_id, directory=directory) as tx:
        from deeptutor.subjects.learning import publication_transactions

        publication_transactions.recover_pending(subject_id)
        state = json_store.read_object(path, default=_empty_state())
        state = _validate_state(subject_id, state, path=path)
        prior = state["requests"].get(request_id)
        if prior is not None:
            if prior["digest"] != request_digest:
                raise RepositoryIdempotencyConflict()
            return {**copy.deepcopy(prior["result"]), "duplicate": True}
        if expected_revision != state["revision"]:
            raise RepositoryRevisionConflict(str(state["revision"]))
        working = copy.deepcopy(state)
        result = mutate(working)
        working["revision"] = _new_revision()
        if validator is not None:
            validator(working)
        _validate_state(subject_id, working, path=path)
        public = {**result, "revision": working["revision"], "duplicate": False}
        if not isinstance(public, dict):
            raise _invalid("命令结果必须是对象")
        working["requests"][request_id] = {"digest": request_digest, "result": public}
        _trim(working)
        tx.write_object(path, working)
        return public


# ---------------------------------------------------------------------------
# source evidence
# ---------------------------------------------------------------------------
def _block_fact_eligible(projection: Mapping[str, Any], block: Mapping[str, Any]) -> bool:
    from deeptutor.subjects import document_block_selection, exam_rows
    from deeptutor.subjects.learning import quality_policy

    if exam_rows.confirmed_block(block):
        return True
    if exam_rows.pending_block(block):
        return False
    # The page warning still describes the omitted region. Match the formal
    # selection already consumed by indexing instead of rejecting its citation.
    if projection.get("formal_published") and document_block_selection.is_selected_prose(block):
        return True

    pages = [row for row in projection.get("quality_pages") or [] if isinstance(row, Mapping)]
    page, slide = block.get("page"), block.get("slide")
    matches = [row for row in pages if (page is not None and row.get("page") == page) or (slide is not None and row.get("slide") == slide)]
    if matches:
        return all(contracts.is_fact_eligible(row.get("unit_quality") or quality_policy.from_legacy_page(row)) for row in matches)
    if pages and (page is not None or slide is not None):
        return False
    return str(projection.get("quality") or "complete") == "complete"


_PUBLICATION_SOURCES: ContextVar[dict | None] = ContextVar("study_publication_sources", default=None)


@contextmanager
def publication_source_scope():
    """Share source reads only within one locked canonical-publication mutation."""
    token = _PUBLICATION_SOURCES.set({})
    try:
        yield
    finally:
        _PUBLICATION_SOURCES.reset(token)


def source_projection(subject_id: str, material_id: str) -> tuple[dict, dict]:
    cache = _PUBLICATION_SOURCES.get()
    key = (subject_id, material_id)
    if cache is not None and key in cache:
        return cache[key]
    record, _revision, _legacy = material_catalog.find_material(subject_id, material_id)
    if record.get("deleted"):
        raise _invalid("来源材料已删除")
    projection = material_text.resolve_material_text(subject_id, material_id, record=record)
    if cache is not None:
        cache[key] = (record, projection)
    return record, projection


def _current_block(subject_id: str, material_id: str, block_id: str) -> tuple[dict[str, Any], dict[str, Any], dict[str, Any]]:
    record, projection = source_projection(subject_id, material_id)
    if projection.get("status") != "available":
        raise _invalid("当前来源正文不可用")
    block = next((row for row in projection.get("blocks") or [] if str(row.get("id")) == block_id), None)
    if block is None:
        raise _invalid("来源块不存在")
    return dict(record), dict(projection), dict(block)


def source_ref_from_spec(subject_id: str, spec: Mapping[str, Any]) -> dict[str, Any]:
    """Build a normalized C02 source ref from an anchor-like or minimal spec.

    ``{material_id, block_id, quote}`` is sufficient.  Supplied versions are
    checked against the current source; they are never silently replaced.
    """
    if not isinstance(spec, Mapping):
        raise _invalid("来源证据必须是对象")
    material_id = spec.get("material_id")
    block_id = spec.get("block_id")
    if not isinstance(material_id, str) or not isinstance(block_id, str):
        raise _invalid("来源证据缺少 material_id/block_id")
    record, projection, block = _current_block(subject_id, material_id, block_id)
    quote = spec.get("quote")
    from deeptutor.subjects import courseware_publication
    from deeptutor.subjects import exam_rows as _exam_rows
    if courseware_publication.guarded(block):
        # A pending reading may be cited as disputed evidence, never as a bare answer.
        if quote not in (block["text"], courseware_publication.pointer(block["text"])):
            raise _invalid("待核对材料必须一并引用各读法、证据和原页位置")
    elif _exam_rows.pending_block(block):
        if quote != block.get("text"):
            raise _invalid("试卷待核证据必须同时引用读法和待核提示")
    elif not _block_fact_eligible(projection, block):
        raise _invalid("来源单元未通过事实质量门禁")
    if quote is not None and not isinstance(quote, str):
        raise _invalid("来源引用必须是文本")
    if isinstance(quote, str) and quote and quote not in str(block.get("text") or ""):
        raise _invalid("来源引用不是原文的精确片段")
    material_revision = str(record.get("revision") or "")
    source_sha = str(record.get("sha256") or "")
    text_revision = str(projection.get("text_revision") or "")
    supplied_revision = spec.get("material_revision")
    if supplied_revision is not None and str(supplied_revision) != material_revision:
        raise _invalid("来源材料版本已变化")
    supplied_sha = spec.get("source_sha256") or spec.get("artifact_sha256")
    if supplied_sha is not None and str(supplied_sha) != source_sha:
        raise _invalid("来源文件摘要已变化")
    supplied_text = spec.get("text_revision")
    if supplied_text is not None and str(supplied_text) != text_revision:
        raise _invalid("来源正文版本已变化")
    if quote is None:
        asset_hash = spec.get("asset_hash")
        if not isinstance(asset_hash, str):
            raise _invalid("无引用的图片证据需要资产摘要")
        locator = spec.get("locator")
        if not isinstance(locator, Mapping) or locator.get("kind") == "unlocated":
            raise _invalid("图片证据需要可定位位置")
    else:
        text = str(block.get("text") or "")
        supplied = spec.get("locator")
        if supplied is not None:
            try:
                supplied = contracts.validate_locator(supplied)
            except contracts.ContractViolation as exc:
                raise _invalid(f"来源位置非法 ({exc.code})") from None
        from deeptutor.subjects import exam_rows
        exam_scoped = exam_rows.confirmed_block(block) or exam_rows.pending_block(block)
        verified_exam_page = (
            source_anchors.exam_scope_page(subject_id, record, block, quote, text_revision)
            if exam_scoped else None
        )
        if exam_scoped and verified_exam_page is None and supplied != {"kind": "unlocated"}:
            raise _invalid("试卷确认范围已变化，请重新核对")
        unlocated = block.get("mapping") == "user_edited_unlocated"
        if unlocated:
            confirmed_page = source_anchors.confirmed_exam_page(subject_id, record, block, quote, text_revision)
            locator = {"kind": "page", "page": confirmed_page} if confirmed_page else {"kind": "unlocated"}
            if supplied and supplied["kind"] not in ("unlocated", "text_range") and supplied != locator:
                raise _invalid("编辑正文没有可验证的物理位置")
        elif supplied and supplied["kind"] in ("page", "slide"):
            kind = supplied["kind"]
            if block.get(kind) != supplied[kind]:
                raise _invalid("来源物理位置与原文不一致")
            if exam_scoped and kind == "page" and verified_exam_page != supplied[kind]:
                raise _invalid("试卷确认范围已变化，不能保留精确定位")
            locator = supplied
        elif supplied and supplied["kind"] == "text_range":
            if text[supplied["start"]:supplied["end"]] != quote:
                raise _invalid("来源字符范围与引用不一致")
            locator = supplied
        elif supplied and supplied["kind"] == "unlocated":
            if exam_scoped:
                locator = ({"kind": "page", "page": verified_exam_page}
                           if verified_exam_page else {"kind": "unlocated"})
            else:
                locator = supplied
        elif supplied and supplied["kind"] != "unlocated":
            raise _invalid("无法验证的来源位置")
        elif block.get("page") is not None:
            if exam_scoped:
                locator = ({"kind": "page", "page": verified_exam_page}
                           if verified_exam_page else {"kind": "unlocated"})
            else:
                locator = {"kind": "page", "page": block["page"]}
        elif block.get("slide") is not None:
            locator = {"kind": "slide", "slide": block["slide"]}
        else:
            start = text.find(quote)
            locator = {"kind": "text_range", "start": start, "end": start + len(quote)}
    content_hash = str(spec.get("content_hash") or "")
    expected_content_hash = hashlib.sha256((quote or "").encode("utf-8")).hexdigest()
    if content_hash and content_hash != expected_content_hash:
        raise _invalid("来源内容摘要不匹配")
    result: dict[str, Any] = {
        "material_id": material_id,
        "material_revision": material_revision,
        "source_sha256": source_sha,
        "text_revision": text_revision,
        "block_id": block_id,
        "locator": locator,
        "quote": quote,
        "content_hash": expected_content_hash,
    }
    if quote is None:
        result["asset_hash"] = str(spec["asset_hash"])
    try:
        return contracts.validate_source_ref(result)
    except contracts.ContractViolation as exc:
        raise _invalid(f"来源证据不符合契约 ({exc.code})") from None


def _current_ref(subject_id: str, ref: Mapping[str, Any]) -> dict[str, Any]:
    """Project one stored ref's validity without writing anything."""
    state = "current"
    try:
        record, _revision, _legacy = material_catalog.find_material(subject_id, str(ref.get("material_id")))
        if record.get("deleted"):
            state = "source_deleted"
        elif (
            str(record.get("revision") or "") != str(ref.get("material_revision") or "")
            or str(record.get("sha256") or "") != str(ref.get("source_sha256") or "")
        ):
            state = "stale"
        else:
            from deeptutor.subjects import document_pairs, index_publications
            publications = index_publications.read_state(subject_id)
            mid = str(record['material_id'])
            stored = publications.get('study', {}).get(mid) or {}
            if (document_pairs.active_variant_context(subject_id, mid) is not None
                    or stored.get('document_pair_id')):
                if index_publications.current_entry(subject_id, record, 'study', state=publications) is None:
                    return {**dict(ref), "validity": "stale"}
            if record.get("representation") == "lecture_signals":
                from deeptutor.subjects import lesson_signal_publication
                if not lesson_signal_publication.is_current(subject_id, record):
                    return {**dict(ref), "validity": "stale"}
            if record.get("representation") == "cleaned_transcript":
                from deeptutor.subjects import lecture_projection
                if not lecture_projection.text_is_current(subject_id, record, str(ref.get("quote") or "")):
                    return {**dict(ref), "validity": "stale"}
            projection = material_text.resolve_material_text(subject_id, str(ref["material_id"]), record=record)
            if projection.get("status") != "available" or str(projection.get("text_revision") or "") != str(ref.get("text_revision") or ""):
                state = "stale"
            else:
                block = next((row for row in projection.get("blocks") or [] if str(row.get("id")) == str(ref.get("block_id"))), None)
                quote = ref.get("quote")
                from deeptutor.subjects import exam_rows as _exam_rows
                if (block is None or (not _block_fact_eligible(projection, block)
                                      and not _exam_rows.pending_block(block))
                        or (quote is not None and quote not in str(block.get("text") or ""))):
                    state = "stale"
                elif _exam_rows.confirmed_block(block) or _exam_rows.pending_block(block):
                    verified = source_anchors.exam_scope_page(
                        subject_id, record, block, quote, projection["text_revision"]
                    )
                    locator = ref.get("locator") or {}
                    if verified is None or (locator.get("kind") == "page" and verified != locator.get("page")):
                        state = "stale"
                    if (locator.get("kind") == "text_range"
                            and str(block.get("text") or "")[locator["start"]:locator["end"]] != quote):
                        state = "stale"
                elif ref.get("locator", {}).get("kind") in ("page", "slide"):
                    locator = ref["locator"]
                    kind = locator["kind"]
                    position = block.get(kind)
                    if block.get("mapping") == "user_edited_unlocated":
                        position = source_anchors.confirmed_exam_page(
                            subject_id, record, block, quote, projection["text_revision"]
                        ) if kind == "page" else None
                    if position != locator[kind]:
                        state = "stale"
                elif ref.get("locator", {}).get("kind") == "text_range":
                    locator = ref["locator"]
                    if str(block.get("text") or "")[locator["start"]:locator["end"]] != quote:
                        state = "stale"
    except Exception:
        state = "source_deleted"
    return {**dict(ref), "validity": state}


def refs_validity(subject_id: str, refs: Sequence[Mapping[str, Any]]) -> str:
    states = [_current_ref(subject_id, item)["validity"] for item in refs]
    if not states:
        return "current"
    if any(item == "source_deleted" for item in states):
        return "source_deleted"
    if any(item != "current" for item in states):
        return "stale"
    return "current"


def anchor_for_ref(subject_id: str, ref: Mapping[str, Any]) -> dict[str, Any] | None:
    """Reconstruct the current anchor for a stored source ref, if still exact."""
    try:
        record, _revision, _legacy = material_catalog.find_material(subject_id, str(ref["material_id"]))
        projection = material_text.resolve_material_text(subject_id, str(ref["material_id"]), record=record)
        block = next((row for row in projection.get("blocks") or [] if str(row.get("id")) == str(ref["block_id"])), None)
        if block is None or not isinstance(ref.get("quote"), str):
            return None
        projected_block = dict(block)
        if isinstance(ref.get("text_revision"), str):
            projected_block["text_revision"] = ref["text_revision"]
        if ref.get("mapping") in material_text.MAPPINGS:
            projected_block["mapping"] = ref["mapping"]
        # build_anchor derives the anchor id from the text revision, so it must
        # see the stored proof fields rather than only the live block shape.
        return source_anchors.build_anchor(subject_id, record, projected_block, str(ref["quote"]))
    except Exception:
        return None


# ---------------------------------------------------------------------------
# concept normalization
# ---------------------------------------------------------------------------
def _bounded(value: Any, what: str, *, maximum: int = 512, allow_empty: bool = False) -> str:
    if not isinstance(value, str):
        raise _invalid(f"{what} 必须是文本")
    if not allow_empty and not value.strip():
        raise _invalid(f"{what} 不能为空")
    if len(value) > maximum:
        raise _invalid(f"{what} 过长")
    if any(ord(ch) < 32 and ch not in "\n\t" for ch in value):
        raise _invalid(f"{what} 含控制字符")
    return value.strip()


def _normalize_aliases(
    subject_id: str,
    aliases: Any,
    *,
    display_name: str,
) -> list[dict[str, Any]]:
    if aliases is None:
        return []
    if not isinstance(aliases, list) or len(aliases) > MAX_ALIASES:
        raise _invalid("概念别名必须是有限数组")
    out: list[dict[str, Any]] = []
    seen: set[tuple[str, str, str]] = set()
    for raw in aliases:
        if not isinstance(raw, Mapping):
            raise _invalid("概念别名必须是对象")
        literal = _bounded(raw.get("literal"), "别名原文", maximum=512)
        language = _bounded(raw.get("language") or "und", "别名语言", maximum=35)
        origin = str(raw.get("origin") or "user_asserted")
        review_state = str(raw.get("review_state") or "proposed")
        if origin not in contracts.ORIGINS:
            raise _invalid("别名来源非法")
        if review_state not in contracts.RELATION_REVIEW:
            raise _invalid("别名审核状态非法")
        refs_raw = raw.get("evidence") or []
        if not isinstance(refs_raw, list) or len(refs_raw) > 64:
            raise _invalid("别名证据必须是有限数组")
        refs = [source_ref_from_spec(subject_id, item) for item in refs_raw]
        if origin == "source_explicit":
            if not refs:
                raise _invalid("原文别名必须带精确来源证据")
            if not any(literal in str(item.get("quote") or "") for item in refs):
                raise _invalid("原文别名必须出现在其来源引用中")
        if origin == "ai_inferred" and any(literal in str(item.get("quote") or "") for item in refs):
            # Allowed (a suggestion may cite the context it came from), but it
            # is still not relabelled as source_explicit.
            pass
        key = (language.casefold(), literal.casefold(), origin)
        alias = {"language": language, "literal": literal, "origin": origin, "evidence": refs, "review_state": review_state}
        if key in seen:
            _merge_aliases(out, [alias])
            continue
        seen.add(key)
        out.append(alias)
    return out


def _normalize_evidence(subject_id: str, evidence: Any) -> list[dict[str, Any]]:
    if evidence is None:
        return []
    if not isinstance(evidence, list) or len(evidence) > MAX_EVIDENCE:
        raise _invalid("概念证据必须是有限数组")
    out: list[dict[str, Any]] = []
    seen: set[str] = set()
    for item in evidence:
        ref = source_ref_from_spec(subject_id, item)
        key = canonical(ref)
        if key in seen:
            continue
        seen.add(key)
        out.append(ref)
    return out


def _course_node_ids(value: Any) -> list[str]:
    if value is None:
        return []
    if not isinstance(value, list) or len(value) > 100:
        raise _invalid("课程节点必须是有限数组")
    ids = []
    for item in value:
        if not isinstance(item, str) or contracts.ENTITY_ID_RE.fullmatch(item) is None:
            raise _invalid("课程节点 id 非法")
        if item not in ids:
            ids.append(item)
    return ids


def _descriptions(value: Any) -> list[dict[str, Any]]:
    if value is None:
        return []
    if not isinstance(value, list) or len(value) > 50:
        raise _invalid("概念说明必须是有限数组")
    out = []
    for item in value:
        try:
            out.append(contracts.validate_content_part(item))
        except contracts.ContractViolation as exc:
            raise _invalid(f"概念说明不符合契约 ({exc.code})") from None
    return out


def normalize_concept_input(subject_id: str, raw: Mapping[str, Any], *, concept_id: str | None = None) -> dict[str, Any]:
    if not isinstance(raw, Mapping):
        raise _invalid("概念必须是对象")
    ident = concept_id or raw.get("id") or new_id("con")
    if not isinstance(ident, str) or contracts.ENTITY_ID_RE.fullmatch(ident) is None:
        raise _invalid("概念 id 非法")
    display_name = _bounded(raw.get("display_name") or raw.get("name"), "规范概念名", maximum=512)
    kind = str(raw.get("kind") or "concept")
    if kind not in contracts.CONCEPT_KINDS:
        raise _invalid("概念类型非法")
    aliases = _normalize_aliases(subject_id, raw.get("aliases"), display_name=display_name)
    node_ids = _course_node_ids(raw.get("course_node_ids"))
    if node_ids:
        from deeptutor.subjects.learning import course_tree

        known = {str(row["id"]) for row in course_tree.read_tree(subject_id)["nodes"]}
        missing = [item for item in node_ids if item not in known]
        if missing:
            raise _invalid("概念引用的课程节点不存在")
    evidence = _normalize_evidence(subject_id, raw.get("evidence"))
    descriptions = _descriptions(raw.get("descriptions"))
    redirects = raw.get("redirects") or []
    if not isinstance(redirects, list) or len(redirects) > MAX_REDIRECT_DEPTH:
        raise _invalid("redirect 必须是有限数组")
    clean_redirects: list[str] = []
    for item in redirects:
        if not isinstance(item, str) or contracts.ENTITY_ID_RE.fullmatch(item) is None:
            raise _invalid("redirect id 非法")
        if item == ident:
            raise _invalid("概念不能 redirect 到自己")
        if item not in clean_redirects:
            clean_redirects.append(item)
    payload = {
        "id": ident,
        "display_name": display_name,
        "kind": kind,
        "aliases": aliases,
        "course_node_ids": node_ids,
        "descriptions": descriptions,
        "evidence": evidence,
        "revision": str(raw.get("revision") or _payload_revision({"id": ident, "display_name": display_name})),
        "redirects": clean_redirects,
    }
    try:
        return contracts.validate_concept(payload)
    except contracts.ContractViolation as exc:
        raise _invalid(f"概念不符合契约 ({exc.code})") from None


def _new_concept_record(payload: Mapping[str, Any]) -> dict[str, Any]:
    now = utc_now()
    return {
        "payload": dict(payload),
        "status": "active",
        "merged_into": None,
        "split_into": [],
        "legacy_ids": [],
        "created_at": now,
        "updated_at": now,
    }


def _touch(record: dict[str, Any]) -> None:
    record["payload"]["revision"] = _payload_revision(record["payload"])
    record["updated_at"] = utc_now()


def _active_record(state: Mapping[str, Any], concept_id: str) -> dict[str, Any]:
    record = state["concepts"].get(concept_id)
    if record is None:
        raise WorkbenchError(WorkbenchCode.CONCEPT_NOT_FOUND)
    if record["status"] != "active":
        raise WorkbenchError(WorkbenchCode.CONCEPT_AMBIGUOUS, detail="概念已合并或拆分，请使用当前身份")
    return record


def resolve_concept(state: Mapping[str, Any], concept_id: str) -> dict[str, Any]:
    """Resolve every branch with a shared, bounded ancestry; never guess a split."""
    if not isinstance(concept_id, str) or not concept_id:
        return {"status": "not_found", "requested_id": "", "canonical_id": None, "choices": [], "path": []}

    def walk(current: str, path: list[str]) -> dict[str, Any]:
        if current in path or len(path) > MAX_REDIRECT_DEPTH:
            return {"status": "conflict", "canonical_id": None, "choices": [], "path": path, "reason": "redirect_cycle_or_depth"}
        path = [*path, current]
        record = state["concepts"].get(current)
        if record is None:
            return {"status": "not_found", "canonical_id": None, "choices": [], "path": path}
        if record["status"] == "merged":
            target = record.get("merged_into")
            if not isinstance(target, str) or not target:
                return {"status": "conflict", "canonical_id": None, "choices": [], "path": path, "reason": "missing_redirect"}
            result = walk(target, path)
            if result["status"] == "not_found":
                return {"status": "conflict", "canonical_id": None, "choices": [], "path": result["path"], "reason": "missing_redirect"}
            return result
        if record["status"] == "split":
            choices: list[str] = []
            branches = record.get("split_into") or []
            if not branches:
                return {"status": "conflict", "canonical_id": None, "choices": [], "path": path, "reason": "missing_redirect"}
            for choice in branches:
                branch = walk(str(choice), path)
                if branch["status"] not in ("resolved", "ambiguous"):
                    return {"status": "conflict", "canonical_id": None, "choices": [], "path": branch["path"], "reason": branch.get("reason", "missing_redirect")}
                for item in branch.get("choices") or [branch.get("canonical_id")]:
                    if item and item not in choices:
                        choices.append(item)
            if len(choices) == 1:
                return {"status": "resolved", "canonical_id": choices[0], "choices": [], "path": path, "reason": "split_converged"}
            return {"status": "ambiguous", "canonical_id": None, "choices": choices, "path": path, "reason": "split"}
        if record["status"] != "active":
            return {"status": "conflict", "canonical_id": None, "choices": [], "path": path, "reason": "invalid_status"}
        return {"status": "resolved", "canonical_id": current, "choices": [], "path": path}

    if concept_id not in state["concepts"]:
        legacy = state["legacy"].get(concept_id)
        if legacy is not None:
            return {"status": legacy["status"], "requested_id": concept_id, "canonical_id": legacy.get("concept_id"), "choices": list(legacy.get("candidate_ids") or []), "path": [concept_id], "reason": legacy.get("reason") or "legacy"}
    return {"requested_id": concept_id, **walk(concept_id, [])}


def _public_concept(subject_id: str, record: Mapping[str, Any], *, canonical_id: str | None = None) -> dict[str, Any]:
    payload = copy.deepcopy(record["payload"])
    source_mentions = []
    for index, alias in enumerate(payload.get("aliases") or []):
        if alias.get("origin") != "source_explicit":
            continue
        source_mentions.append(
            {
                "mention_id": f"smt_{hashlib.sha256(canonical([payload['id'], index, alias]).encode()).hexdigest()[:24]}",
                "literal": alias["literal"],
                "language": alias["language"],
                "origin": alias["origin"],
                "review_state": alias["review_state"],
                "source_refs": [dict(item) for item in alias.get("evidence") or []],
                "validity": refs_validity(subject_id, alias.get("evidence") or []),
            }
        )
    evidence_states = []
    for ref in payload.get("evidence") or []:
        current = _current_ref(subject_id, ref)
        evidence_states.append({"block_id": current.get("block_id"), "validity": current["validity"]})
    return {
        **payload,
        "canonical_id": canonical_id or payload["id"],
        "status": record["status"],
        "merged_into": record.get("merged_into"),
        "split_into": list(record.get("split_into") or []),
        "legacy_ids": list(record.get("legacy_ids") or []),
        "source_mentions": source_mentions,
        "evidence_validity": evidence_states,
        "validity": refs_validity(subject_id, payload.get("evidence") or []),
    }


def read_concepts(
    subject_id: str,
    *,
    include_redirects: bool = False,
    include_legacy_unmapped: bool = True,
) -> dict[str, Any]:
    state = read_state(subject_id)
    rows = []
    for concept_id in sorted(state["concepts"]):
        record = state["concepts"][concept_id]
        if record["status"] == "active":
            rows.append(_public_concept(subject_id, record))
        elif include_redirects:
            view = _public_concept(
                subject_id,
                record,
                canonical_id=resolve_concept(state, concept_id).get("canonical_id"),
            )
            view["resolution"] = resolve_concept(state, concept_id)
            rows.append(view)
    rows.sort(key=lambda item: (str(item["display_name"]).casefold(), str(item["id"])))
    legacy = []
    if include_legacy_unmapped:
        for legacy_id in sorted(state["legacy"]):
            row = state["legacy"][legacy_id]
            if row.get("status") == "legacy_unmapped":
                legacy.append({"legacy_id": legacy_id, **copy.deepcopy(row)})
    return {
        "revision": state["revision"],
        "concepts": rows,
        "count": len(rows),
        "legacy_unmapped": legacy,
        "legacy_unmapped_count": len(legacy),
    }


def get_concept(subject_id: str, concept_id: str) -> dict[str, Any]:
    state = read_state(subject_id)
    resolution = resolve_concept(state, concept_id)
    canonical = resolution.get("canonical_id")
    if resolution["status"] == "ambiguous":
        raise WorkbenchError(
            WorkbenchCode.CONCEPT_AMBIGUOUS,
            detail="概念已拆分，请明确选择目标",
        )
    if resolution["status"] in ("legacy_unmapped", "candidate"):
        raise WorkbenchError(WorkbenchCode.CONCEPT_NOT_FOUND)
    if resolution["status"] != "resolved" or not canonical:
        raise WorkbenchError(WorkbenchCode.CONCEPT_NOT_FOUND)
    record = state["concepts"][canonical]
    return {
        "concept": _public_concept(subject_id, record, canonical_id=canonical),
        "resolution": resolution,
        "revision": state["revision"],
    }


def concept_counts_for_nodes(state: Mapping[str, Any], node_ids: Sequence[str]) -> dict[str, int]:
    wanted = set(node_ids)
    out = {node_id: 0 for node_id in wanted}
    for record in state["concepts"].values():
        if record["status"] != "active":
            continue
        for node_id in set(record["payload"].get("course_node_ids") or []) & wanted:
            out[node_id] += 1
    return out


def legacy_ids_for_concept(state: Mapping[str, Any], concept_id: str) -> list[str]:
    out = []
    for legacy_id, row in state["legacy"].items():
        if row.get("status") == "mapped" and row.get("concept_id") == concept_id:
            out.append(legacy_id)
    return sorted(out)


def _merge_aliases(target: list[dict[str, Any]], incoming: Sequence[Mapping[str, Any]]) -> None:
    indexed = {(item["language"].casefold(), item["literal"].casefold(), item["origin"]): item for item in target}
    for item in incoming:
        key = (str(item["language"]).casefold(), str(item["literal"]).casefold(), str(item["origin"]))
        existing = indexed.get(key)
        if existing is None:
            added = copy.deepcopy(dict(item))
            target.append(added)
            indexed[key] = added
            continue
        refs = existing.setdefault("evidence", [])
        seen = {canonical(ref) for ref in refs}
        for ref in item.get("evidence") or []:
            key_ref = canonical(ref)
            if key_ref not in seen:
                if len(refs) >= 64:
                    raise _invalid("别名证据超过上限")
                refs.append(copy.deepcopy(ref))
                seen.add(key_ref)


def _merge_refs(target: list[dict[str, Any]], incoming: Sequence[Mapping[str, Any]], limit: int) -> None:
    seen = {canonical(item) for item in target}
    for item in incoming:
        key = canonical(item)
        if key in seen:
            continue
        if len(target) >= limit:
            break
        seen.add(key)
        target.append(copy.deepcopy(dict(item)))


def _operation_result(state: Mapping[str, Any], operation: Mapping[str, Any]) -> dict[str, Any]:
    return {
        "operation_id": operation["operation_id"],
        "action": operation["action"],
        "affected_ids": list(operation.get("affected_ids") or []),
        "created_ids": list(operation.get("created_ids") or []),
    }


def _record_operation(
    state: dict[str, Any],
    *,
    action: str,
    affected: Mapping[str, Any],
    created: Sequence[str],
    result: Mapping[str, Any],
    request_id: str,
) -> dict[str, Any]:
    operation_id = new_id("op")
    after = {
        concept_id: (
            None
            if state["concepts"].get(concept_id) is None
            else {
                "revision": state["concepts"][concept_id]["payload"].get("revision"),
                "updated_at": state["concepts"][concept_id].get("updated_at"),
                "record_digest": digest(state["concepts"][concept_id]),
            }
        )
        for concept_id in set(affected) | set(created)
    }
    state["operations"][operation_id] = {
        "operation_id": operation_id,
        "action": action,
        "before": copy.deepcopy(dict(affected)),
        "created_ids": list(created),
        "after": after,
        "affected_ids": sorted(set(affected) | set(created)),
        "request_id": request_id,
        "created_at": utc_now(),
        "undone_at": None,
    }
    return {"operation_id": operation_id, "action": action, "affected_ids": sorted(set(affected) | set(created)), "created_ids": list(created), **dict(result)}


# ---------------------------------------------------------------------------
# commands
# ---------------------------------------------------------------------------
def _cmd_create(state: dict[str, Any], subject_id: str, command: Mapping[str, Any]) -> dict[str, Any]:
    raw = command.get("concept") if isinstance(command.get("concept"), Mapping) else command
    requested = command.get("concept_id") or command.get("id")
    if requested is not None and (not isinstance(requested, str) or any(row["payload"]["id"] == requested for row in state["concepts"].values())):
        raise _invalid("概念 id 已存在或非法")
    payload = normalize_concept_input(subject_id, raw, concept_id=requested if isinstance(requested, str) else None)
    if payload["id"] in state["concepts"]:
        raise _invalid("概念 id 已存在")
    if sum(1 for row in state["concepts"].values() if row["status"] == "active") >= MAX_CONCEPTS:
        raise _invalid("概念数量超过上限")
    record = _new_concept_record(payload)
    state["concepts"][payload["id"]] = record
    return {"concept": _public_concept(subject_id, record), "created": True}


def _cmd_update(state: dict[str, Any], subject_id: str, command: Mapping[str, Any]) -> dict[str, Any]:
    concept_id = str(command.get("concept_id") or "")
    record = _active_record(state, concept_id)
    before = copy.deepcopy(record)
    raw = copy.deepcopy(record["payload"])
    for key in ("display_name", "kind", "aliases", "course_node_ids", "descriptions", "evidence"):
        if key in command:
            raw[key] = command[key]
    payload = normalize_concept_input(subject_id, raw, concept_id=concept_id)
    record["payload"] = payload
    _touch(record)
    state["concepts"][concept_id] = record
    result = _record_operation(
        state,
        action="update",
        affected={concept_id: before},
        created=[],
        result={"concept": _public_concept(subject_id, record)},
        request_id=str(command.get("_request_id") or ""),
    )
    return result


def _cmd_add_mention(state: dict[str, Any], subject_id: str, command: Mapping[str, Any]) -> dict[str, Any]:
    concept_id = str(command.get("concept_id") or "")
    resolution = resolve_concept(state, concept_id)
    if resolution["status"] == "ambiguous":
        raise WorkbenchError(WorkbenchCode.CONCEPT_AMBIGUOUS)
    if resolution["status"] != "resolved":
        raise WorkbenchError(WorkbenchCode.CONCEPT_NOT_FOUND)
    canonical = str(resolution["canonical_id"])
    record = _active_record(state, canonical)
    before = copy.deepcopy(record)
    raw_alias = {
        "literal": command.get("literal"),
        "language": command.get("language") or "und",
        "origin": command.get("origin") or "user_asserted",
        "evidence": command.get("evidence") or command.get("source_refs") or [],
        "review_state": command.get("review_state") or "proposed",
    }
    alias = _normalize_aliases(subject_id, [raw_alias], display_name=record["payload"]["display_name"])[0]
    _merge_aliases(record["payload"]["aliases"], [alias])
    _touch(record)
    state["concepts"][canonical] = record
    return _record_operation(
        state,
        action="add_mention",
        affected={canonical: before},
        created=[],
        result={"concept": _public_concept(subject_id, record)},
        request_id=str(command.get("_request_id") or ""),
    )


def _cmd_merge(state: dict[str, Any], subject_id: str, command: Mapping[str, Any]) -> dict[str, Any]:
    source_ids = command.get("source_ids")
    if not isinstance(source_ids, list) or not source_ids or len(source_ids) > 50:
        raise _invalid("merge.source_ids 必须是非空有限数组")
    cleaned: list[str] = []
    for raw in source_ids:
        if not isinstance(raw, str):
            raise _invalid("merge 来源 id 非法")
        resolution = resolve_concept(state, raw)
        if resolution["status"] == "ambiguous":
            raise WorkbenchError(WorkbenchCode.CONCEPT_AMBIGUOUS)
        if resolution["status"] != "resolved":
            raise WorkbenchError(WorkbenchCode.CONCEPT_NOT_FOUND)
        canonical = str(resolution["canonical_id"])
        if canonical not in cleaned:
            cleaned.append(canonical)
    target_raw = command.get("target_id") or command.get("target_concept_id")
    target_id: str | None = None
    if target_raw is not None:
        if not isinstance(target_raw, str):
            raise _invalid("merge.target_id 非法")
        resolution = resolve_concept(state, target_raw)
        if resolution["status"] == "ambiguous":
            raise WorkbenchError(WorkbenchCode.CONCEPT_AMBIGUOUS)
        if resolution["status"] == "not_found":
            raise WorkbenchError(WorkbenchCode.CONCEPT_NOT_FOUND)
        if resolution["status"] != "resolved":
            raise WorkbenchError(WorkbenchCode.CONCEPT_NOT_FOUND)
        target_id = str(resolution["canonical_id"])
    if target_id is None:
        base = state["concepts"][cleaned[0]]
        raw = {
            "display_name": command.get("display_name") or base["payload"]["display_name"],
            "kind": command.get("kind") or base["payload"]["kind"],
            "aliases": [],
            "course_node_ids": [],
            "descriptions": [],
            "evidence": [],
        }
        target_payload = normalize_concept_input(subject_id, raw)
        target_id = target_payload["id"]
    else:
        if target_id in cleaned:
            cleaned = [item for item in cleaned if item != target_id]
            if not cleaned:
                raise _invalid("merge 至少需要一个不同的来源概念")
        target_payload = copy.deepcopy(state["concepts"][target_id]["payload"])
        display_name = _bounded(command.get("display_name") or target_payload["display_name"], "规范概念名", maximum=512)
        kind = str(command.get("kind") or target_payload["kind"])
        if kind not in contracts.CONCEPT_KINDS:
            raise _invalid("概念类型非法")
        target_payload["display_name"] = display_name
        target_payload["kind"] = kind
        target_payload["revision"] = _payload_revision(target_payload)
        try:
            target_payload = contracts.validate_concept(target_payload)
        except contracts.ContractViolation as exc:
            raise _invalid(f"概念不符合契约 ({exc.code})") from None
    target_existing = state["concepts"].get(target_id)
    target_record = copy.deepcopy(target_existing) if target_existing is not None else _new_concept_record(target_payload)
    if target_existing is not None:
        target_record["payload"] = target_payload
    affected: dict[str, Any] = {}
    created: list[str] = []
    if target_existing is None:
        created.append(target_id)
    affected[target_id] = copy.deepcopy(target_existing) if target_existing is not None else None
    for source_id in cleaned:
        if source_id == target_id:
            continue
        source = state["concepts"][source_id]
        if source["status"] != "active":
            raise WorkbenchError(WorkbenchCode.CONCEPT_AMBIGUOUS)
        affected[source_id] = copy.deepcopy(source)
        target_record["payload"]["aliases"] = [
            *target_record["payload"].get("aliases", []),
        ]
        _merge_aliases(target_record["payload"]["aliases"], source["payload"].get("aliases") or [])
        old_name_alias = {
            "language": "und",
            "literal": source["payload"]["display_name"],
            "origin": "user_asserted",
            "evidence": [],
            "review_state": "confirmed",
        }
        _merge_aliases(target_record["payload"]["aliases"], [old_name_alias])
        _merge_refs(target_record["payload"]["evidence"], source["payload"].get("evidence") or [], MAX_EVIDENCE)
        _merge_refs(target_record["payload"]["descriptions"], source["payload"].get("descriptions") or [], 50)
        for node_id in source["payload"].get("course_node_ids") or []:
            if node_id not in target_record["payload"]["course_node_ids"]:
                target_record["payload"]["course_node_ids"].append(node_id)
        source["payload"]["redirects"] = [target_id]
        source["status"] = "merged"
        source["merged_into"] = target_id
        _touch(source)
        state["concepts"][source_id] = source
    target_record["status"] = "active"
    target_record["merged_into"] = None
    target_record["split_into"] = []
    _touch(target_record)
    state["concepts"][target_id] = target_record
    return _record_operation(
        state,
        action="merge",
        affected=affected,
        created=created,
        result={
            "target": _public_concept(subject_id, target_record),
            "merged_ids": [item for item in cleaned if item != target_id],
        },
        request_id=str(command.get("_request_id") or ""),
    )


def _cmd_split(state: dict[str, Any], subject_id: str, command: Mapping[str, Any]) -> dict[str, Any]:
    source_id = command.get("concept_id") or command.get("source_id")
    if not isinstance(source_id, str):
        raise _invalid("split 缺少来源概念")
    resolution = resolve_concept(state, source_id)
    if resolution["status"] == "ambiguous":
        raise WorkbenchError(WorkbenchCode.CONCEPT_AMBIGUOUS)
    if resolution["status"] != "resolved":
        raise WorkbenchError(WorkbenchCode.CONCEPT_NOT_FOUND)
    source_id = str(resolution["canonical_id"])
    source = _active_record(state, source_id)
    targets = command.get("targets")
    if not isinstance(targets, list) or len(targets) < 2 or len(targets) > 8:
        raise _invalid("split.targets 必须包含 2..8 个目标")
    before_source = copy.deepcopy(source)
    created: list[str] = []
    new_rows: list[dict[str, Any]] = []
    target_ids: list[str] = []
    for index, raw in enumerate(targets):
        if not isinstance(raw, Mapping):
            raise _invalid("split 目标必须是对象")
        payload = normalize_concept_input(subject_id, raw)
        if payload["id"] in state["concepts"] or payload["id"] in target_ids:
            raise _invalid("split 目标 id 冲突")
        target_ids.append(payload["id"])
        record = _new_concept_record(payload)
        record["legacy_ids"] = []
        new_rows.append(record)
        created.append(payload["id"])
    if len(set(target_ids)) != len(target_ids):
        raise _invalid("split 目标 id 重复")
    source["status"] = "split"
    source["split_into"] = target_ids
    source["payload"]["redirects"] = target_ids[:MAX_REDIRECT_DEPTH]
    _touch(source)
    state["concepts"][source_id] = source
    for record in new_rows:
        state["concepts"][record["payload"]["id"]] = record
    return _record_operation(
        state,
        action="split",
        affected={source_id: before_source},
        created=created,
        result={
            "source_id": source_id,
            "targets": [_public_concept(subject_id, record) for record in new_rows],
            "target_ids": target_ids,
        },
        request_id=str(command.get("_request_id") or ""),
    )


def _restore_operation(state: dict[str, Any], operation_id: str) -> dict[str, Any]:
    operation = state["operations"].get(operation_id)
    if operation is None:
        raise _invalid("撤销操作不存在")
    if operation.get("undone_at"):
        raise _conflict("该操作已经撤销")
    for concept_id, expected in (operation.get("after") or {}).items():
        current = state["concepts"].get(concept_id)
        current_revision = None if current is None else current["payload"].get("revision")
        expected_revision = None if expected is None else expected.get("revision")
        expected_digest = expected.get("record_digest") if isinstance(expected, Mapping) else None
        if current_revision != expected_revision or (expected_digest is not None and (current is None or digest(current) != expected_digest)):
            raise _conflict("操作后概念已再次修改，不能撤销")
    before = operation.get("before") or {}
    for concept_id in list(state["concepts"]):
        if concept_id in (operation.get("created_ids") or []) and concept_id not in before:
            del state["concepts"][concept_id]
    for concept_id, snapshot in before.items():
        if snapshot is None:
            state["concepts"].pop(concept_id, None)
        else:
            state["concepts"][concept_id] = copy.deepcopy(snapshot)
    operation["undone_at"] = utc_now()
    return {
        "operation_id": operation_id,
        "action": "undo",
        "restored_ids": sorted(before),
        "removed_ids": [item for item in operation.get("created_ids") or [] if item not in before],
    }


def _cmd_undo(state: dict[str, Any], command: Mapping[str, Any]) -> dict[str, Any]:
    operation_id = command.get("operation_id")
    if not isinstance(operation_id, str):
        raise _invalid("undo 缺少 operation_id")
    return _restore_operation(state, operation_id)


def _cmd_import_legacy(state: dict[str, Any], subject_id: str, command: Mapping[str, Any]) -> dict[str, Any]:
    from deeptutor.subjects import knowledge_points

    points = command.get("points")
    if points is None:
        points = knowledge_points.load(subject_id)
    if not isinstance(points, list) or len(points) > MAX_LEGACY:
        raise _invalid("旧知识点必须是有限数组")
    active = [row for row in state["concepts"].values() if row["status"] == "active"]
    by_name: dict[str, list[str]] = {}
    for record in active:
        payload = record["payload"]
        names = {str(payload["display_name"]).strip().casefold()}
        for alias in payload.get("aliases") or []:
            if alias.get("origin") == "source_explicit":
                names.add(str(alias["literal"]).strip().casefold())
        for name in names:
            by_name.setdefault(name, []).append(str(payload["id"]))
    mapped = candidate = unmapped = 0
    for raw in points:
        if not isinstance(raw, Mapping):
            raise _invalid("旧知识点记录必须是对象")
        legacy_id = raw.get("id")
        name = raw.get("name")
        if not isinstance(legacy_id, str) or not legacy_id or not isinstance(name, str):
            raise _invalid("旧知识点缺少 id/name")
        explicit = raw.get("concept_id")
        existing = state["legacy"].get(legacy_id)
        if isinstance(existing, Mapping) and existing.get("status") == "mapped":
            if explicit is not None:
                resolution = resolve_concept(state, str(explicit))
                old = resolve_concept(state, str(existing.get("concept_id") or ""))
                if resolution["status"] != "resolved" or old["status"] != "resolved" or resolution["canonical_id"] != old["canonical_id"]:
                    raise _conflict("旧知识点已有确认映射，请显式修改")
            mapped += 1
            continue
        if isinstance(explicit, str):
            resolution = resolve_concept(state, explicit)
            if resolution["status"] == "resolved":
                state["legacy"][legacy_id] = {
                    "status": "mapped",
                    "concept_id": resolution["canonical_id"],
                    "candidate_ids": [],
                    "name": name,
                    "reason": "explicit_id",
                }
                mapped += 1
                continue
        matches = sorted(set(by_name.get(name.strip().casefold()) or []))
        if len(matches) == 1:
            state["legacy"][legacy_id] = {
                "status": "candidate",
                "concept_id": matches[0],
                "candidate_ids": matches,
                "name": name,
                "reason": "name_match_requires_confirmation",
            }
            candidate += 1
        elif len(matches) > 1:
            state["legacy"][legacy_id] = {
                "status": "legacy_unmapped",
                "concept_id": None,
                "candidate_ids": matches,
                "name": name,
                "reason": "ambiguous_name_match",
            }
            unmapped += 1
        else:
            state["legacy"][legacy_id] = {
                "status": "legacy_unmapped",
                "concept_id": None,
                "candidate_ids": [],
                "name": name,
                "reason": "no_exact_concept_or_alias",
            }
            unmapped += 1
    # Attach legacy ids to their mapped concepts so old references remain
    # discoverable without changing the concept's semantic fields.
    for record in state["concepts"].values():
        record["legacy_ids"] = legacy_ids_for_concept(state, str(record["payload"]["id"]))
    return {"mapped": mapped, "candidate": candidate, "legacy_unmapped": unmapped}


def _cmd_confirm_legacy(state: dict[str, Any], command: Mapping[str, Any]) -> dict[str, Any]:
    legacy_id = command.get("legacy_id")
    concept_id = command.get("concept_id")
    if not isinstance(legacy_id, str) or not isinstance(concept_id, str):
        raise _invalid("confirm_legacy 缺少 legacy_id/concept_id")
    if legacy_id not in state["legacy"]:
        raise _invalid("旧知识点映射不存在")
    resolution = resolve_concept(state, concept_id)
    if resolution["status"] == "ambiguous":
        raise WorkbenchError(WorkbenchCode.CONCEPT_AMBIGUOUS)
    if resolution["status"] != "resolved":
        raise WorkbenchError(WorkbenchCode.CONCEPT_NOT_FOUND)
    row = state["legacy"][legacy_id]
    row.update(
        {
            "status": "mapped",
            "concept_id": resolution["canonical_id"],
            "candidate_ids": [],
            "reason": "user_confirmed",
        }
    )
    for record in state["concepts"].values():
        record["legacy_ids"] = legacy_ids_for_concept(state, str(record["payload"]["id"]))
    return {"legacy_id": legacy_id, "concept_id": resolution["canonical_id"], "status": "mapped"}


def _validate_concept_relations(state: dict[str, Any]) -> None:
    from deeptutor.subjects.learning import relations

    relations._validate_graph(state)


def apply_commands(
    subject_id: str,
    *,
    request_id: str,
    expected_revision: str,
    commands: Sequence[Mapping[str, Any]],
) -> dict[str, Any]:
    """Apply one bounded concept/legacy command batch atomically."""
    if not isinstance(commands, Sequence) or isinstance(commands, (str, bytes)) or not commands or len(commands) > MAX_COMMANDS:
        raise _invalid("概念命令必须是非空有限数组")
    clean = []
    for command in commands:
        if not isinstance(command, Mapping):
            raise _invalid("概念命令必须是对象")
        clean.append(dict(command))

    def run(state: dict[str, Any]) -> dict[str, Any]:
        results = []
        for command in clean:
            command["_request_id"] = request_id
            action = command.get("action")
            if action == "create":
                results.append(_cmd_create(state, subject_id, command))
            elif action == "update":
                results.append(_cmd_update(state, subject_id, command))
            elif action == "add_mention":
                results.append(_cmd_add_mention(state, subject_id, command))
            elif action == "merge":
                results.append(_cmd_merge(state, subject_id, command))
            elif action == "split":
                results.append(_cmd_split(state, subject_id, command))
            elif action == "undo":
                results.append(_cmd_undo(state, command))
            elif action == "import_legacy":
                results.append(_cmd_import_legacy(state, subject_id, command))
            elif action == "confirm_legacy":
                results.append(_cmd_confirm_legacy(state, command))
            else:
                raise _invalid("未知的概念命令")
        return {
            "results": results,
            "concepts": [_public_concept(subject_id, row) for row in state["concepts"].values() if row["status"] == "active"],
        }

    return run_command(
        subject_id,
        request_id=request_id,
        expected_revision=expected_revision,
        action="concepts",
        payload=clean,
        mutate=run,
        validator=_validate_concept_relations,
    )


def undo(
    subject_id: str,
    operation_id: str,
    *,
    request_id: str,
    expected_revision: str,
) -> dict[str, Any]:
    return apply_commands(
        subject_id,
        request_id=request_id,
        expected_revision=expected_revision,
        commands=[{"action": "undo", "operation_id": operation_id}],
    )


__all__ = [
    "EMPTY_REVISION",
    "MAX_REDIRECT_DEPTH",
    "STATE_FILE",
    "anchor_for_ref",
    "apply_commands",
    "concept_counts_for_nodes",
    "digest",
    "get_concept",
    "legacy_ids_for_concept",
    "new_id",
    "normalize_concept_input",
    "read_concepts",
    "read_state",
    "refs_validity",
    "resolve_concept",
    "run_command",
    "source_ref_from_spec",
    "state_path",
]
