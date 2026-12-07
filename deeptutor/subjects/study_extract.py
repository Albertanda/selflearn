"""Evidence-bound concept/question extraction for the learning index (SUB-R3).

The model may only point at exact block ids and exact source quotes.  Question
text is rebuilt from those quotes rather than accepted as free prose, so an
answer or formula that is absent from the source can never be invented.  Stable
question ids are derived from the source revision + ordered anchor positions;
two chapters both called "例 1" therefore remain two entities.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import re
from typing import Any, Mapping, Sequence

from deeptutor.subjects import exam_rows, material_catalog
from deeptutor.subjects.learning import contracts, quality_policy
from deeptutor.subjects.workbench_errors import WorkbenchCode, WorkbenchError

MAX_WINDOW_CHARS = 8000
MAX_CONTEXT_CHARS = 400
MAX_WINDOWS = 128  # legacy display/planning hint; no longer a task hard stop
MAX_OUTPUT_TOKENS = 4096
TOTAL_OUTPUT_BUDGET = 262_144  # legacy estimate; V2 budgets are authoritative
REQUEST_TIMEOUT_SECONDS = 120
MAX_CONCEPTS = 30
MAX_QUESTIONS = 20
MAX_SIGNALS = 10
MAX_RELATIONS = 20
MAX_QUOTE = 4000
MAX_QUESTION_TEXT = 32_000
STRATEGY_VERSION = "study-extract-v5"
EXTRACTION_SCHEMA_VERSION = 2
PROMPT_VERSION = "study_extract_v2"
#: Two attempts are the maximum for one leaf. A truncated leaf is not retried
#: with the same prompt; it is split only when that is deterministic and the
#: resulting ranges still map to the original blocks.
MAX_WINDOW_ATTEMPTS = 2
MAX_SPLIT_DEPTH = 2
MIN_SPLIT_CHARS = 200
PROVIDER_DIAGNOSTIC_CODES = frozenset(
    {"provider_rate_limit", "provider_unavailable", "timeout"}
)
DIAGNOSTIC_CODES = frozenset(
    {
        "provider_auth",
        "provider_rate_limit",
        "provider_unavailable",
        "timeout",
        "output_truncated",
        "reasoning_budget_exhausted",
        "empty_output",
        "invalid_json",
        "schema_invalid",
        "evidence_mismatch",
        "source_changed",
        "budget_exhausted",
        "cancelled",
        "internal_error",
    }
)

QUESTION_ID_RE = re.compile(r"^q_[A-Za-z0-9_-]{1,100}$")
PREDICATES = ("similar_to", "same_question")
SIGNAL_CLAIMS = ("required", "emphasized", "excluded", "uncertain")
CONCEPT_KINDS = (
    "concept",
    "definition",
    "principle",
    "theorem",
    "formula",
    "method",
    "procedure",
    "case",
    "pattern",
    "other",
)

_SYSTEM_PROMPT = """STUDY_EXTRACT_V2 (schema=2, prompt=study_extract_v2)
你是学习资料知识点与原题提取器。你只能依据给定的 SOURCE_BLOCKS_JSON 中真实存在的块和原文，不能使用外部知识补全。
输出一个 JSON 对象，顶层必须有 concepts、questions、relations、exam_signals 四个数组；可额外给出 "schema_version": 2。
所有 quote 必须是某个块 text 的连续精确子串；block_id 必须是给定 id。禁止编造页码、题号、答案、公式或来源。
concepts 每项只能有 name、quote、block_id、aliases，可选 kind。kind 只能是 concept/definition/principle/theorem/formula/method/procedure/case/pattern/other。name 和每个 alias 都必须出现在 quote 中；aliases 无证据时用 []。aliases 可以是字符串，或 {literal, language} 对象。
questions 每项必须且只能有 number、text、source_refs、concept_names、question_type、source_answer、source_analysis、extraction_status 八个字段；可选 conditions、subquestions、missing_parts。
- source_refs 是 1..10 个 {block_id, quote}；text 必须等于这些 quote 按顺序用换行、空格或直接拼接得到的原文，不得改写、补字或省略。
- 跨页/跨块题可给多个 source_refs；题号不是身份，“例 1”可在不同章节重复。
- conditions/subquestions 如给出，各是 1..10 个 {block_id, quote}，按原文顺序；missing_parts 只在题干/条件/图片缺失时列出短原因。
- source_answer/source_analysis 只在源文确实包含答案/解析时填写其精确原文片段，否则必须为 null。
- 缺公式、缺条件或上下文不完整时 extraction_status 必须为 incomplete，仍保持 text 为原文。
- concept_names 只能来自本窗口 concepts 的 name（表示候选知识点），不能自动宣称已确认关系。
relations 每项只能有 from_question、to_question、predicate 三个字段；索引从 0 开始；predicate 只能是 similar_to 或 same_question。相似不等于同题，必须保守。
exam_signals 每项只能有 claim、quote、block_id、term、exam_year、concept_names 六个字段。claim 只能是 required/emphasized/excluded/uncertain；term/year 只在原文明确时填写，否则 null；必须保留“不考”“去年考过但今年不考”和原句否定。
没有可靠结果时返回四个空数组。只输出 JSON，不要解释。
"""


class ExtractionError(ValueError):
    """Model output or planned source failed strict evidence validation.

    ``rule`` is a controlled server-side identifier, never a provider message.
    It distinguishes malformed JSON/schema from an exact-quote failure so the
    next attempt can receive a narrow, deterministic correction instruction.
    """

    def __init__(self, message: str = "invalid extraction", *, rule: str = "schema.invalid") -> None:
        self.rule = str(rule)[:80]
        super().__init__(message)


class WindowBudgetExhausted(Exception):
    """The task-wide wire-call or output-token reservation is exhausted."""


def _invalid(detail: str) -> WorkbenchError:
    return WorkbenchError(WorkbenchCode.INVALID_INPUT, detail=detail)


def _bounded_text(value: Any, what: str, *, maximum: int, allow_empty: bool = False) -> str:
    if not isinstance(value, str):
        raise ExtractionError(f"{what} must be text")
    if not allow_empty and not value.strip():
        raise ExtractionError(f"{what} is empty")
    if len(value) > maximum:
        raise ExtractionError(f"{what} is too long")
    return value


def material_records(subject_id: str, material_ids: Sequence[str] | None) -> list[dict]:
    """Resolve requested ids in this subject only; deletion is not "current"."""
    rows, _revision, _legacy = material_catalog.effective_materials(subject_id, include_deleted=True)
    by_id = {str(row.get("material_id")): row for row in rows}
    from deeptutor.subjects import document_pairs

    if material_ids is None:
        # Historical fusion materials remain in the catalog for citation replay.
        # Each ready pair contributes exactly its current, explicit build source.
        selected = {r["material_id"] for r in rows
                    if not r.get("deleted") and r.get("derivation_kind") != "paired_fusion"}
        for choice in document_pairs.index_choices(subject_id, rows):
            selected.difference_update(choice["member_material_ids"])
            if choice["ready"] and choice.get("build_material_id"):
                selected.add(choice["build_material_id"])
        from deeptutor.subjects import lecture_projection
        for choice in lecture_projection.choices(subject_id, rows):
            if choice.get("lecture_id") and choice["id"].startswith("lecture:"):
                selected.difference_update(choice["material_ids"])
                target = choice.get("build_material_id")
                if not target:
                    target = next((mid for mid in choice["material_ids"] if by_id[mid].get("representation") == "raw_transcript"), None)
                if target:
                    selected.add(target)
        return [dict(row) for row in rows if row["material_id"] in selected]

    if not isinstance(material_ids, Sequence) or isinstance(material_ids, (str, bytes)):
        raise _invalid("material_ids 必须是数组")
    if len(material_ids) > 10_000:
        raise _invalid("material_ids 过多")
    material_ids = document_pairs.resolve_selection_ids(subject_id, material_ids, records=rows)
    seen: set[str] = set()
    out: list[dict] = []
    for raw in material_ids:
        if not isinstance(raw, str) or not raw:
            raise _invalid("material_id 非法")
        if raw in seen:
            continue
        seen.add(raw)
        record = by_id.get(raw)
        if record is None or record.get("deleted"):
            raise WorkbenchError(WorkbenchCode.MATERIAL_NOT_FOUND)
        out.append(dict(record))
    out.sort(key=lambda row: str(row["material_id"]))
    return out


def _supported(record: Mapping[str, Any]) -> tuple[bool, str]:
    if record.get("representation") in {"cleaned_transcript", "lecture_signals"} and record.get("subject_id"):
        from deeptutor.subjects import lecture_projection
        if not lecture_projection.is_current(str(record["subject_id"]), record):
            return False, "lecture_source_changed"
    representation = str(record.get("representation") or "document")
    if representation == "recording":
        return False, "recording_without_text"
    if representation == "raw_transcript" and record.get("kind") == "lecture":
        return False, "raw_lecture_requires_cleaned_transcript"
    return True, ""


def _copy_block(record: Mapping[str, Any], block: Mapping[str, Any]) -> dict:

    text = block.get("text")
    block_id = block.get("id")
    if not isinstance(text, str) or not text or not isinstance(block_id, str) or not block_id:
        raise ExtractionError("source block is invalid")
    return {
        "id": block_id,
        "text": text,
        "page": block.get("page") if isinstance(block.get("page"), int) else None,
        "slide": block.get("slide") if isinstance(block.get("slide"), int) else None,
        "section": block.get("section") if isinstance(block.get("section"), str) else None,
        "char_range": dict(block["char_range"]) if isinstance(block.get("char_range"), dict) else None,
        "parser_position": dict(block["parser_position"]) if isinstance(block.get("parser_position"), dict) else None,
        "quality_status": str(block.get("quality_status") or "") or None,
        "quality_reason": str(block.get("quality_reason") or "") or None,
        "material_id": str(record["material_id"]),
        "material_revision": str(record.get("revision") or ""),
        "text_revision": str(block.get("text_revision") or ""),
        "effective_text_signature": str(block.get("effective_text_signature") or ""),
        "source_block_id": block.get("source_block_id")
        if isinstance(block.get("source_block_id"), str)
        else None,
        "source_range": dict(block["source_range"])
        if isinstance(block.get("source_range"), dict)
        else None,
        "mapping": str(block.get("mapping") or "exact"),
        "exam_pending": exam_rows.pending_block(block),
        "exam_role": exam_rows.block_role(block) if exam_rows.confirmed_block(block) else None,
        "exam_answer_eligible": exam_rows.answer_capable_block(block),
    }


def index_blocks(subject_id: str, record: Mapping[str, Any], projection: Mapping[str, Any]) -> list[dict]:
    """Freeze exactly the same reviewed page blocks at planning and publication."""
    from deeptutor.subjects import material_pages, material_reader, material_text

    mid = str(record["material_id"])
    pointer = material_text.read_state(subject_id)["materials"].get(mid)
    raw_projection = material_reader.source_blocks(subject_id, mid)
    reviewed = material_pages.index_page_blocks(
        subject_id, record, projection=raw_projection,
        effective=projection, has_pointer=pointer is not None and material_text._pointer_matches(pointer, record),
    )
    exam_pages = (
        material_pages.material_reviews(subject_id, mid, record=record, projection=raw_projection).get("pages") or {}
        if exam_rows.eligible(record) else {}
    )
    effective_by_id = {
        str(block.get("id")): block for block in projection.get("blocks") or []
        if isinstance(block, Mapping)
    }
    rows = []
    for block in (reviewed if reviewed is not None else projection.get("blocks") or []):
        merged = dict(block)
        current = effective_by_id.get(str(block.get("id")))
        if current is not None:
            # Page review deliberately stores concise edit blocks.  The
            # effective revision is the authority for source mapping and
            # coordinates; otherwise a later anchor would be born stale.
            for key in ("source_block_id", "source_range", "char_range",
                        "quality_status", "quality_reason", "mapping", "parser_position"):
                if key in current:
                    merged[key] = current[key]
        current_block = _copy_block(record, merged)
        page_review = exam_pages.get(f"page:{merged.get('page')}") or {}
        if exam_rows.confirmed_block(merged) or exam_rows.pending_block(merged) or page_review.get("exam_row_review"):
            scope = page_review.get("review_scope") or {}
            label = (scope.get("block_questions") or {}).get(str(merged.get("id")))
            current_block.update(exam_managed=True, exam_scope_id=scope.get("scope_id"), exam_question=label)
        rows.append({**current_block,
                     "text_revision": str(projection.get("text_revision") or ""),
                     "effective_text_signature": str(projection.get("effective_text_signature") or "")})
    return rows


def source_materials(subject_id: str, material_ids: Sequence[str] | None) -> list[dict]:
    from deeptutor.subjects import material_text

    out: list[dict] = []
    for record in material_records(subject_id, material_ids):
        supported, reason = _supported(record)
        item: dict[str, Any] = {
            "record": record,
            "material_id": str(record["material_id"]),
            "material_revision": str(record.get("revision") or ""),
            "sha256": str(record.get("sha256") or ""),
            "filename": str(record.get("filename") or ""),
            "kind": str(record.get("kind") or ""),
            "representation": str(record.get("representation") or "document"),
            "supported": supported,
            "unsupported_reason": reason,
            "text_revision": "unavailable",
            "effective_text_signature": "unavailable",
            "text_origin": "unavailable",
            "preparation_quality": "complete",
            "preparation_reason": "",
            "quality_pages": [],
            "quality_signature": "",
            "blocked_pages": [],
            "blocks": [],
        }
        if supported:
            try:
                projection = material_text.resolve_material_text(
                    subject_id, str(record["material_id"]), record=record
                )
            except Exception:
                projection = {"status": "unavailable", "blocks": []}
            item["text_revision"] = str(projection.get("text_revision") or "unavailable")
            item["effective_text_signature"] = str(
                projection.get("effective_text_signature") or "unavailable"
            )
            item["text_origin"] = str(projection.get("origin") or "unavailable")
            if projection.get("status") == "available":
                item["blocks"] = index_blocks(subject_id, record, projection)
                item["preparation_quality"] = str(projection.get("quality") or "complete")
                item["preparation_reason"] = str(projection.get("quality_reason") or "")
                if record.get("representation") == "lecture_signals":
                    # The existing body is already approved for publication;
                    # missing recordings are coverage, not OCR corruption.
                    # Partial coverage requires a separate build authorization.
                    item["preparation_quality"] = "complete"
                    item["preparation_reason"] = ""
                    item["lesson_coverage"] = record.get("coverage")
                item["quality_pages"] = [
                    dict(row) for row in projection.get("quality_pages") or [] if isinstance(row, Mapping)
                ]
                item["quality_signature"] = str(projection.get("quality_signature") or "")
            else:
                item["supported"] = False
                item["unsupported_reason"] = "no_existing_parse_or_text"
        out.append(item)
    return out


def _prompt_token_bound(window: Mapping[str, Any]) -> int:
    return len((_SYSTEM_PROMPT + _prompt_for_window(window)).encode("utf-8")) + 320


def _prompt_for_window(window: Mapping[str, Any]) -> str:
    context = [
        {"id": row["id"], "text": row["text"]}
        for row in window.get("context") or []
    ]
    blocks = [
        {
            "id": row["id"], "text": row["text"], "page": row.get("page"), "slide": row.get("slide"),
            **({"exam_question": row.get("exam_question"), "exam_role": row.get("exam_role"),
                "exam_answer_eligible": bool(row.get("exam_answer_eligible"))}
               if row.get("exam_managed") else {}),
        }
        for row in window.get("blocks") or []
    ]
    prompt = (
        "CONTEXT_BLOCKS_JSON（仅帮助理解，不要为这些块提取实体）：\n"
        f"{json.dumps(context, ensure_ascii=False, separators=(',', ':'))}\n"
        "SOURCE_BLOCKS_JSON（只能引用这些块）：\n"
        f"{json.dumps(blocks, ensure_ascii=False, separators=(',', ':'))}"
    )
    if any(row.get("exam_managed") for row in window.get("blocks") or []):
        prompt += (
            "\n已核对试卷按 exam_question 归属。题目正文引用题干、子问及选项。"
            "若填写原卷答案，source_refs 同时引用该题题干和 exam_answer_eligible 对应的答案原句。"
        )
    feedback = window.get("_feedback")
    if isinstance(feedback, str) and feedback:
        prompt += f"\n\nPREVIOUS_ATTEMPT_VALIDATION_FEEDBACK:\n{feedback[:2000]}"
    return prompt


def _window_for(blocks: Sequence[Mapping[str, Any]], start: int, count: int) -> dict:
    context: list[dict] = []
    used_context = 0
    for previous in reversed(blocks[:start]):
        size = len(str(previous["text"])) + 1
        if used_context + size > MAX_CONTEXT_CHARS:
            break
        context.insert(0, dict(previous))
        used_context += size
    selected = [dict(row) for row in blocks[start : start + count]]
    return {
        "index": 0,
        "blocks": selected,
        "context": context,
        "source_chars": sum(len(str(row["text"])) + 1 for row in selected) + used_context,
    }


def plan_material_windows(
    blocks: Sequence[Mapping[str, Any]],
    *,
    context_window: int | None,
    max_tokens: int,
) -> list[dict]:
    """Greedy per-material windows: <=8000 source code points, <=400 context."""
    bounded_blocks = []
    for block in blocks:
        text = str(block["text"])
        if len(text) + 1 > MAX_WINDOW_CHARS:
            from deeptutor.subjects import courseware_publication
            if courseware_publication.guarded(block):
                bounded_blocks.append({**block, "text": courseware_publication.pointer(text)})
                continue
            width = max(1, MAX_WINDOW_CHARS - 1)
            for offset in range(0, len(text), width):
                bounded_blocks.append({**dict(block), "text": text[offset:offset + width],
                    "_source_range": {"start": offset, "end": min(len(text), offset + width)}})
        else:
            bounded_blocks.append(block)
    blocks = bounded_blocks
    windows: list[dict] = []
    index = 0
    while index < len(blocks):
        count = 0
        while index + count < len(blocks):
            trial_count = count + 1
            trial = _window_for(blocks, index, trial_count)
            too_large = trial["source_chars"] > MAX_WINDOW_CHARS and count > 0
            if too_large:
                break
            if context_window and _prompt_token_bound(trial) + max_tokens > context_window:
                if count == 0:
                    trial = _window_for(blocks, index, 1)
                    trial["context"] = []
                    trial["source_chars"] = len(str(trial["blocks"][0]["text"])) + 1
                    if _prompt_token_bound(trial) + max_tokens > context_window:
                        raise _invalid("默认模型上下文不足以容纳一个资料块，请选择上下文更大的模型")
                else:
                    break
            count = trial_count
        if count == 0:  # pragma: no cover - guarded above
            raise _invalid("无法为资料建立学习提取窗口")
        window = _window_for(blocks, index, count)
        if window["source_chars"] > MAX_WINDOW_CHARS:
            # A full-size first block leaves no room for preceding context.
            window["context"] = []
            window["source_chars"] = sum(len(str(row["text"])) + 1 for row in window["blocks"])
        if context_window and _prompt_token_bound(window) + max_tokens > context_window:
            window["context"] = []
            window["source_chars"] = sum(len(str(row["text"])) + 1 for row in window["blocks"])
        window["index"] = len(windows)
        windows.append(window)
        index += count
    return windows


def plan_jobs(
    subject_id: str,
    material_ids: Sequence[str] | None,
    model: Mapping[str, Any],
    *,
    allow_quality_review: bool = False,
    max_single_output: int | None = None,
) -> dict:
    """Plan bounded extraction windows without any model or parser call.

    Pages whose PDF text failed the replacement-character gate are excluded by
    default.  A caller may explicitly authorize the frozen material revision to
    proceed with ``needs_review`` text; that authorization is stored in the job
    metadata and changes the plan digest.
    """
    from deeptutor.subjects.lecture_cleaning import (
        model_identity,  # noqa: F401 - shared identity format
    )

    from deeptutor.subjects import courseware_publication

    sources = source_materials(subject_id, material_ids)
    if not sources:
        raise _invalid("没有选中可构建的资料")
    context = model.get("context_window")
    context = context if isinstance(context, int) and context > 0 else None
    limit = model.get("output_limit")
    requested = int(max_single_output or MAX_OUTPUT_TOKENS)
    if requested < 1:
        raise _invalid("单次输出上限必须为正整数")
    if isinstance(limit, int) and limit > 0 and requested > limit:
        raise _invalid(f"单次输出上限 {requested} 超过当前模型已知输出能力 {limit}，请调整模型或预算")
    cap = min(requested, limit) if isinstance(limit, int) and limit > 0 else requested
    if context:
        cap = min(cap, max(512, context // 3))
    if cap < 512:
        raise _invalid("默认模型输出预算不足，请调整模型配置")
    plan_sources: list[dict] = []
    total_windows = 0
    for source in sources:
        item = dict(source)
        if not source["supported"]:
            item["windows"] = []
            item["coverage_state"] = "unsupported"
            plan_sources.append(item)
            continue
        physical = quality_policy.physical_quality_map(source.get("quality_pages") or [])
        blocked = {key for key, unit in physical.items() if not contracts.is_fact_eligible(unit)}
        eligible_blocks = []
        for block in source["blocks"]:
            key = quality_policy.physical_unit_key(block)
            quality = (physical.get(key, {}) if physical else
                       quality_policy.logical_block_quality(source.get("preparation_quality", "complete"), block))
            eligible = contracts.is_fact_eligible(quality)
            # P0-A selected fragments are server-produced from a source-bound
            # visual/text warning. They remain warning-qualified, but must be
            # usable by the learning plan; the page warning is retained by the
            # projection and citations.
            selected_region = block.get("mapping") == "quality_region"
            if exam_rows.pending_block(block):
                # A pending exam hint is a retrievable warning, not a source
                # fact for study extraction.  Index it separately so a model
                # cannot turn an unadopted reading into a learning fact.
                blocked.add(key)
                continue
            if not eligible and not selected_region:
                blocked.add(key)
            override = (allow_quality_review and quality.get("validity") == "current"
                        and quality.get("processing") == "processed"
                        and quality.get("review_state") != "rejected")
            # A formally published disputed block is evidence of uncertainty. Its
            # complete qualification is retained by the material-result builder.
            if eligible or selected_region or override or courseware_publication.guarded(block):
                eligible_blocks.append(block)
        item["planning_blocks"] = len(eligible_blocks)
        item["blocked_pages"] = sorted(n for kind, n in blocked if kind == "page")
        item["blocked_slides"] = sorted(n for kind, n in blocked if kind == "slide")
        if blocked and not item.get("preparation_reason"):
            item["preparation_reason"] = "quality_needs_review"
        windows = plan_material_windows(eligible_blocks, context_window=context, max_tokens=cap)
        if not windows:
            item["supported"] = False
            item["unsupported_reason"] = (
                "quality_needs_review" if blocked else "no_existing_parse_or_text"
            )
            item["windows"] = []
            item["coverage_state"] = "unsupported"
            plan_sources.append(item)
            continue
        for window in windows:
            window["material_id"] = source["material_id"]
            window["material_revision"] = source["material_revision"]
            window["model_fingerprint"] = str(model.get("fingerprint") or "")
        total_windows += len(windows)
        item["windows"] = windows
        item["coverage_state"] = "unprocessed"
        plan_sources.append(item)
    budget = total_windows * 2 * cap
    source_set = [
        {
            "material_id": item["material_id"],
            "material_revision": item["material_revision"],
            "sha256": item["sha256"],
            "text_revision": item.get("text_revision"),
            "effective_text_signature": item.get("effective_text_signature"),
        }
        for item in plan_sources
    ]
    return {
        "strategy": STRATEGY_VERSION,
        "all_materials": material_ids is None,
        "allow_quality_review": bool(allow_quality_review),
        "model_fingerprint": str(model.get("fingerprint") or ""),
        "max_tokens_per_window": cap,
        "window_count": total_windows,
        "output_budget": budget,
        "sources": plan_sources,
        "source_set": source_set,
        "coverage_total": total_windows,
        "material_count": len(plan_sources),
    }


def window_digest(plan: Mapping[str, Any]) -> str:
    payload = {
        "strategy": plan.get("strategy"),
        "model": plan.get("model_fingerprint"),
        "sources": [
            {
                "material_id": item.get("material_id"),
                "material_revision": item.get("material_revision"),
                "text_revision": item.get("text_revision"),
                "effective_text_signature": item.get("effective_text_signature"),
                "windows": [
                    {
                        "blocks": [
                            [
                                row["id"],
                                row["text"],
                                row.get("_source_range"),
                                row.get("mapping"),
                                row.get("text_revision"),
                            ]
                            for row in window.get("blocks") or []
                        ],
                        "context": [[row["id"], row.get("text")] for row in window.get("context") or []],
                    }
                    for window in item.get("windows") or []
                ],
            }
            for item in plan.get("sources") or []
        ],
    }
    return hashlib.sha256(
        json.dumps(payload, ensure_ascii=False, separators=(",", ":"), sort_keys=True).encode("utf-8")
    ).hexdigest()


def _exact_quote(block: Mapping[str, Any], quote: Any) -> str:
    value = _bounded_text(quote, "quote", maximum=MAX_QUOTE)
    raw_text = str(block.get("text") or "")
    if value not in raw_text:
        raise ExtractionError("quote is not an exact source substring", rule="evidence.quote_exact")
    if block.get("exam_pending") and value != raw_text:
        raise ExtractionError("quote omits the exam review warning", rule="evidence.exam_warning")
    return value


def _concept_name(value: Any, quote: str) -> str:
    name = _bounded_text(value, "concept name", maximum=100)
    if name not in quote:
        raise ExtractionError("concept name is not present in its quote", rule="evidence.concept_exact")
    return name


def _question_text_from_refs(refs: Sequence[Mapping[str, str]]) -> str:
    quotes = [str(row["quote"]) for row in refs]
    for separator in ("\n", "", " ", "\n\n"):
        text = separator.join(quotes)
        if len(text) <= MAX_QUESTION_TEXT:
            return text
    raise ExtractionError("question text is too long")


def _exam_question_identity(block):
    identity = tuple(block.get(key) for key in ("material_id", "page", "exam_scope_id", "exam_question"))
    return identity if all(identity) else None


def validate_extraction_payload(
    payload: Any,
    blocks: Sequence[Mapping[str, Any]],
    *,
    existing_concept_names: Sequence[str] = (),
) -> dict:
    """Strict schema + source verification; any invented fact rejects the window.

    Schema 1 (exactly four arrays) remains readable.  Schema 2 may additionally
    carry ``schema_version: 2`` and optional concept kinds/question structure;
    an unknown extra top-level key is still rejected, so an old result can never
    masquerade as a richer new one.
    """
    if not isinstance(payload, Mapping):
        raise ExtractionError("top-level fields must be exactly concepts/questions/relations/exam_signals", rule="schema.top_level")
    top_keys = set(payload)
    schema_version = 1
    if top_keys == {"concepts", "questions", "relations", "exam_signals", "schema_version"}:
        if payload.get("schema_version") != 2:
            raise ExtractionError("unsupported extraction schema version", rule="schema.top_level")
        schema_version = 2
    elif top_keys != {"concepts", "questions", "relations", "exam_signals"}:
        raise ExtractionError("top-level fields must be exactly concepts/questions/relations/exam_signals", rule="schema.top_level")
    block_by_id = {str(row["id"]): row for row in blocks}
    if len(block_by_id) != len(blocks):
        raise ExtractionError("duplicate source block id")
    existing = {str(name).strip().casefold(): str(name).strip() for name in existing_concept_names if str(name).strip()}

    raw_concepts = payload.get("concepts")
    if not isinstance(raw_concepts, list) or len(raw_concepts) > MAX_CONCEPTS:
        raise ExtractionError("concepts must be a bounded array")
    concepts: list[dict] = []
    concept_names: set[str] = set()
    for row in raw_concepts:
        fields = set(row) if isinstance(row, Mapping) else set()
        if not isinstance(row, Mapping) or fields not in (
            {"name", "quote", "block_id", "aliases"},
            {"name", "quote", "block_id", "aliases", "kind"},
        ):
            raise ExtractionError("concept fields are not exact", rule="schema.concept_fields")
        kind = row.get("kind", "concept")
        if kind not in CONCEPT_KINDS:
            raise ExtractionError("invalid concept kind", rule="schema.concept_fields")
        block = block_by_id.get(str(row.get("block_id")))
        if block is None:
            raise ExtractionError("concept block_id is not in this window", rule="evidence.block_id")
        quote = _exact_quote(block, row.get("quote"))
        name = _concept_name(row.get("name"), quote)
        aliases = row.get("aliases")
        if not isinstance(aliases, list) or len(aliases) > 20:
            raise ExtractionError("aliases must be a bounded array")
        clean_aliases: list[str] = []
        for alias in aliases:
            if isinstance(alias, Mapping):
                if set(alias) != {"literal", "language"}:
                    raise ExtractionError("alias fields are not exact", rule="schema.concept_fields")
                item = _bounded_text(alias.get("literal"), "alias", maximum=100)
                language = _bounded_text(alias.get("language") or "und", "alias language", maximum=35)
                if len(language) < 2:
                    raise ExtractionError("alias language is invalid", rule="schema.concept_fields")
            else:
                item = _bounded_text(alias, "alias", maximum=100)
            if item not in quote:
                raise ExtractionError("alias is not present in its quote", rule="evidence.alias_exact")
            if item != name and item not in clean_aliases:
                clean_aliases.append(item)
        if name.casefold() in concept_names:
            continue
        concept_names.add(name.casefold())
        concepts.append(
            {"name": name, "quote": quote, "block_id": str(block["id"]), "aliases": clean_aliases, "kind": kind}
        )

    def _concept_list(value: Any) -> list[str]:
        if not isinstance(value, list) or len(value) > 10:
            raise ExtractionError("concept_names must be a bounded array")
        out: list[str] = []
        for item in value:
            name = _bounded_text(item, "concept name", maximum=100)
            key = name.casefold()
            if key in concept_names:
                canonical = next(c["name"] for c in concepts if c["name"].casefold() == key)
                if canonical not in out:
                    out.append(canonical)
            elif key in existing:
                canonical = existing[key]
                if canonical not in out:
                    out.append(canonical)
            else:
                raise ExtractionError("question refers to a concept not extracted or stored in this subject", rule="evidence.concept_reference")
        return out

    raw_questions = payload.get("questions")
    if not isinstance(raw_questions, list) or len(raw_questions) > MAX_QUESTIONS:
        raise ExtractionError("questions must be a bounded array")
    questions: list[dict] = []
    aggregated_text = "\n".join(str(row.get("text") or "") for row in blocks)
    for row in raw_questions:
        expected = {
            "number",
            "text",
            "source_refs",
            "concept_names",
            "question_type",
            "source_answer",
            "source_analysis",
            "extraction_status",
        }
        optional = {"conditions", "subquestions", "missing_parts"}
        if not isinstance(row, Mapping) or not expected.issubset(set(row)) or (set(row) - expected - optional):
            raise ExtractionError("question fields are not exact", rule="schema.question_fields")
        number = row.get("number")
        if number is not None:
            number = _bounded_text(number, "number", maximum=100)
        refs_raw = row.get("source_refs")
        if not isinstance(refs_raw, list) or not (1 <= len(refs_raw) <= 10):
            raise ExtractionError("source_refs must contain 1..10 refs", rule="schema.source_refs")
        refs: list[dict] = []
        positions: list[tuple[int, int, int]] = []
        block_order = {str(block["id"]): index for index, block in enumerate(blocks)}
        for ref in refs_raw:
            if not isinstance(ref, Mapping) or set(ref) != {"block_id", "quote"}:
                raise ExtractionError("source_ref fields are not exact", rule="schema.source_ref_fields")
            block = block_by_id.get(str(ref.get("block_id")))
            if block is None:
                raise ExtractionError("question block_id is not in this window", rule="evidence.block_id")
            quote = _exact_quote(block, ref.get("quote"))
            start = str(block["text"]).find(quote)
            position = (block_order[str(block["id"])], start, start + len(quote))
            if positions and (position[:2] <= positions[-1][:2] or (position[0] == positions[-1][0] and position[1] < positions[-1][2])):
                raise ExtractionError("question source refs repeat, overlap or reverse source order", rule="evidence.ref_order")
            positions.append(position)
            refs.append({"block_id": str(block["id"]), "quote": quote})
        def _optional_refs(value: Any, path: str) -> list[dict]:
            if value is None:
                return []
            if not isinstance(value, list) or len(value) > 10:
                raise ExtractionError(f"{path} must be a bounded array", rule="schema.question_fields")
            out = []
            for item in value:
                if not isinstance(item, Mapping) or set(item) != {"block_id", "quote"}:
                    raise ExtractionError(f"{path} ref fields are not exact", rule="schema.question_fields")
                block = block_by_id.get(str(item.get("block_id")))
                if block is None:
                    raise ExtractionError(f"{path} block_id is not in this window", rule="evidence.block_id")
                quote = _exact_quote(block, item.get("quote"))
                out.append({"block_id": str(block["id"]), "quote": quote})
            return out

        conditions = _optional_refs(row.get("conditions"), "conditions")
        subquestions = []
        raw_subquestions = row.get("subquestions") or []
        if not isinstance(raw_subquestions, list) or len(raw_subquestions) > 10:
            raise ExtractionError("subquestions must be a bounded array", rule="schema.question_fields")
        for index, child in enumerate(raw_subquestions):
            if not isinstance(child, Mapping):
                raise ExtractionError("subquestion must be object", rule="schema.question_fields")
            label = child.get("label")
            if label is not None:
                label = _bounded_text(label, "subquestion label", maximum=128)
            child_refs = _optional_refs(child.get("source_refs"), f"subquestions[{index}]")
            if not child_refs and child.get("block_id") is not None:
                child_refs = _optional_refs([{"block_id": child.get("block_id"), "quote": child.get("quote")}], f"subquestions[{index}]")
            if not child_refs:
                raise ExtractionError("subquestion needs source evidence", rule="schema.question_fields")
            subquestions.append({"label": label or str(index + 1), "source_refs": child_refs})
        missing_parts = []
        raw_missing = row.get("missing_parts") or []
        if not isinstance(raw_missing, list) or len(raw_missing) > 50:
            raise ExtractionError("missing_parts must be a bounded array", rule="schema.question_fields")
        for item in raw_missing:
            missing_parts.append(_bounded_text(item, "missing part", maximum=256))
        if str(row.get("extraction_status")) == "complete" and missing_parts:
            raise ExtractionError("complete question cannot have missing parts", rule="schema.question_fields")

        text = _bounded_text(row.get("text"), "question text", maximum=MAX_QUESTION_TEXT)
        all_refs = [*refs, *conditions, *(ref for child in subquestions for ref in child["source_refs"])]
        ref_blocks = [block_by_id[ref["block_id"]] for ref in all_refs]
        exam_managed = any(
            block.get("exam_managed") or block.get("exam_role") is not None for block in ref_blocks
        )
        statement_refs = [
            ref for ref in refs
            if block_by_id[ref["block_id"]].get("exam_role") in {"stem", "subquestion", "choice"}
        ]
        expected_texts = {
            separator.join(ref["quote"] for ref in choice)
            for choice in (refs, statement_refs) if choice
            for separator in ("\n", "", " ", "\n\n")
        }
        if text not in expected_texts:
            raise ExtractionError("question text is not an exact ordered concatenation of its source refs", rule="evidence.question_text")
        text = _question_text_from_refs(refs)
        question_type = row.get("question_type")
        if question_type is not None:
            question_type = _bounded_text(question_type, "question_type", maximum=100)
        status = row.get("extraction_status")
        if status not in ("complete", "incomplete"):
            raise ExtractionError("invalid extraction_status")
        answer = row.get("source_answer")
        analysis = row.get("source_analysis")
        if answer is not None:
            answer = _bounded_text(answer, "source_answer", maximum=16_000)
            if answer not in aggregated_text:
                raise ExtractionError("source_answer is not present in the source window", rule="evidence.answer_exact")
        if analysis is not None:
            analysis = _bounded_text(analysis, "source_analysis", maximum=32_000)
            if analysis not in aggregated_text:
                raise ExtractionError("source_analysis is not present in the source window", rule="evidence.analysis_exact")
        if any(block.get("exam_pending") for block in ref_blocks):
            # Pending exam hints are context only.  Never persist a derived
            # answer or analysis from them, even if the model repeats text.
            answer = None
            analysis = None
            status = "incomplete"
        elif exam_managed:
            identities = {_exam_question_identity(block) for block in ref_blocks}
            identity = next(iter(identities)) if len(identities) == 1 else None
            bound = bool(identity and any(
                block_by_id[ref["block_id"]].get("exam_role") == "stem" for ref in statement_refs
            ) and (not number or exam_rows._question_label(number) == identity[-1]))
            if statement_refs:
                text = _question_text_from_refs(statement_refs)
            if answer is not None and not (bound and any(
                block_by_id[ref["block_id"]].get("exam_answer_eligible") and answer in ref["quote"]
                for ref in refs
            )):
                answer = None
                status = "incomplete"
            if analysis is not None and not (bound and any(
                block_by_id[ref["block_id"]].get("exam_role") == "working"
                and not exam_rows._contains_cancellation(block_by_id[ref["block_id"]].get("text"))
                and analysis in ref["quote"]
                for ref in refs
            )):
                analysis = None
                status = "incomplete"
        questions.append(
            {
                "number": number,
                "text": text,
                "source_refs": refs,
                "concept_names": _concept_list(row.get("concept_names")),
                "question_type": question_type,
                "source_answer": answer,
                "source_analysis": analysis,
                "extraction_status": str(status),
                **({"conditions": conditions} if conditions else {}),
                **({"subquestions": subquestions} if subquestions else {}),
                **({"missing_parts": missing_parts} if missing_parts else {}),
            }
        )

    raw_relations = payload.get("relations")
    if not isinstance(raw_relations, list) or len(raw_relations) > MAX_RELATIONS:
        raise ExtractionError("relations must be a bounded array")
    relations: list[dict] = []
    seen_relations: set[tuple[int, int, str]] = set()
    for row in raw_relations:
        if not isinstance(row, Mapping) or set(row) != {"from_question", "to_question", "predicate"}:
            raise ExtractionError("relation fields are not exact", rule="schema.relation_fields")
        first, second = row.get("from_question"), row.get("to_question")
        if (
            isinstance(first, bool)
            or isinstance(second, bool)
            or not isinstance(first, int)
            or not isinstance(second, int)
            or not (0 <= first < len(questions))
            or not (0 <= second < len(questions))
            or first == second
            or row.get("predicate") not in PREDICATES
        ):
            raise ExtractionError("invalid relation")
        key = (min(first, second), max(first, second), str(row["predicate"]))
        if key in seen_relations:
            continue
        seen_relations.add(key)
        relations.append({"from_question": first, "to_question": second, "predicate": str(row["predicate"])})

    raw_signals = payload.get("exam_signals")
    if not isinstance(raw_signals, list) or len(raw_signals) > MAX_SIGNALS:
        raise ExtractionError("exam_signals must be a bounded array")
    signals: list[dict] = []
    for row in raw_signals:
        expected = {"claim", "quote", "block_id", "term", "exam_year", "concept_names"}
        if not isinstance(row, Mapping) or set(row) != expected:
            raise ExtractionError("exam signal fields are not exact", rule="schema.signal_fields")
        block = block_by_id.get(str(row.get("block_id")))
        if block is None:
            raise ExtractionError("exam signal block_id is not in this window", rule="evidence.block_id")
        quote = _exact_quote(block, row.get("quote"))
        if row.get("claim") not in SIGNAL_CLAIMS:
            raise ExtractionError("invalid exam claim")
        term = row.get("term")
        if term is not None:
            term = _bounded_text(term, "term", maximum=256)
        year = row.get("exam_year")
        if year is not None and (
            isinstance(year, bool) or not isinstance(year, int) or year < 1900 or year > 2200
        ):
            raise ExtractionError("invalid exam_year")
        signals.append(
            {
                "claim": str(row["claim"]),
                "quote": quote,
                "block_id": str(block["id"]),
                "term": term,
                "exam_year": year,
                "concept_names": _concept_list(row.get("concept_names")),
            }
        )
    return {
        "schema_version": schema_version,
        "concepts": concepts,
        "questions": questions,
        "relations": relations,
        "exam_signals": signals,
    }


def parse_extraction_output(
    raw: str,
    blocks: Sequence[Mapping[str, Any]],
    *,
    existing_concept_names: Sequence[str] = (),
) -> dict:
    from deeptutor.subjects.model_output import ModelOutputError, parse_model_object

    if not isinstance(raw, str) or not raw.strip():
        raise ExtractionError("empty model output")
    try:
        payload = parse_model_object(raw)
    except ModelOutputError as exc:
        raise ExtractionError(f"invalid JSON: {exc.reason}", rule=f"json.{exc.reason}") from exc
    return validate_extraction_payload(payload, blocks, existing_concept_names=existing_concept_names)


def _all_existing_concept_names(subject_id: str) -> list[str]:
    from deeptutor.subjects import knowledge_points

    return [str(row.get("name") or "") for row in knowledge_points.load(subject_id)]


def _error_details(exc: BaseException) -> dict[str, Any]:
    """Collect only fixed diagnostic fields already present on a typed error."""
    details: dict[str, Any] = {}
    for attribute in ("diagnostics", "details"):
        value = getattr(exc, attribute, None)
        if isinstance(value, Mapping):
            details.update({str(key): item for key, item in value.items()})
    usage = details.get("usage")
    if isinstance(usage, Mapping):
        details.update({str(key): item for key, item in usage.items()})
    return details


def _safe_int(value: Any) -> int | None:
    if isinstance(value, bool):
        return None
    return int(value) if isinstance(value, int) else None


def _status_of(exc: BaseException) -> int | None:
    for attribute in ("status_code", "status"):
        value = getattr(exc, attribute, None)
        if isinstance(value, int) and not isinstance(value, bool):
            return value
    return None


def classify_window_failure(exc: BaseException) -> dict[str, Any]:
    """Return a stable diagnostic decision without copying exception text.

    The real first cause of the reported historical failure is still unknown.
    This function therefore reports what the typed exception proves, and maps a
    completely unknown exception to ``internal_error`` rather than pretending it
    was a provider outage.
    """
    from asyncio import CancelledError
    from asyncio import TimeoutError as AsyncTimeoutError

    from deeptutor.services.llm.exceptions import (
        LLMAPIError,
        LLMAuthenticationError,
        LLMConfigError,
        LLMEmptyResponseError,
        LLMProviderError,
        LLMProviderTransportError,
        LLMRateLimitError,
        LLMReasoningBudgetExhausted,
        LLMTimeoutError,
    )
    from deeptutor.subjects.errors import SubjectOutputTruncated
    from deeptutor.subjects.model_output import ModelOutputError
    from deeptutor.subjects.workbench_errors import WorkbenchCode, WorkbenchError

    finish_reason = None
    completion_tokens = None
    details = _error_details(exc)
    raw_finish = details.get("finish_reason")
    if raw_finish in ("stop", "length", "max_tokens", "max_output_tokens", "content_filter", "tool_calls", "end_turn"):
        finish_reason = raw_finish
    completion_tokens = _safe_int(details.get("completion_tokens"))

    code = "internal_error"
    rule = "internal.unclassified"
    retryable = False
    action = "inspect"

    if isinstance(exc, CancelledError):
        code, rule, retryable, action = "cancelled", "task.cancelled", False, "resume"
    elif isinstance(exc, (TimeoutError, AsyncTimeoutError, LLMTimeoutError)):
        code, rule, retryable, action = "timeout", "provider.timeout", True, "wait_retry"
    elif isinstance(exc, LLMAuthenticationError):
        code, rule, retryable, action = "provider_auth", "provider.status_401", False, "reauth"
    elif isinstance(exc, LLMRateLimitError):
        code, rule, retryable, action = "provider_rate_limit", "provider.status_429", True, "wait_retry"
    elif isinstance(exc, LLMConfigError):
        code, rule, retryable, action = "provider_unavailable", "provider.dependency_unavailable", False, "fix_config"
    elif isinstance(exc, LLMReasoningBudgetExhausted):
        code = "reasoning_budget_exhausted"
        rule = "output.reasoning_budget_exhausted"
        retryable, action = True, "reduce_scope"
    elif isinstance(exc, SubjectOutputTruncated):
        code = "output_truncated"
        rule = f"output.finish_reason_{finish_reason or 'truncated'}"[:80]
        retryable, action = True, "split_window"
    elif isinstance(exc, LLMEmptyResponseError):
        code, rule, retryable, action = "empty_output", "output.empty", True, "retry"
    elif isinstance(exc, ModelOutputError):
        code = "invalid_json"
        reason = str(getattr(exc, "reason", "invalid"))
        rule = "json." + reason if "json." + reason in ['evidence.alias_exact', 'evidence.analysis_exact', 'evidence.answer_exact', 'evidence.block_id', 'evidence.concept_exact', 'evidence.concept_reference', 'evidence.question_text', 'evidence.quote_exact', 'evidence.ref_order', 'json.decoder_limit', 'json.empty_output', 'json.invalid_json', 'json.non_finite_number', 'json.not_a_json_object', 'json.not_a_string', 'json.trailing_content', 'json.trailing_content_after_fence', 'json.unclosed_fence', 'json.unclosed_think', 'schema.concept_fields', 'schema.invalid', 'schema.question_fields', 'schema.relation_fields', 'schema.signal_fields', 'schema.source_ref_fields', 'schema.source_refs', 'schema.top_level'] else "json.invalid_json"
        retryable, action = True, "retry"
    elif isinstance(exc, ExtractionError):
        candidate_rule = str(getattr(exc, "rule", "schema.invalid"))
        rule = candidate_rule if candidate_rule in ['evidence.alias_exact', 'evidence.analysis_exact', 'evidence.answer_exact', 'evidence.block_id', 'evidence.concept_exact', 'evidence.concept_reference', 'evidence.question_text', 'evidence.quote_exact', 'evidence.ref_order', 'json.decoder_limit', 'json.empty_output', 'json.invalid_json', 'json.non_finite_number', 'json.not_a_json_object', 'json.not_a_string', 'json.trailing_content', 'json.trailing_content_after_fence', 'json.unclosed_fence', 'json.unclosed_think', 'schema.concept_fields', 'schema.invalid', 'schema.question_fields', 'schema.relation_fields', 'schema.signal_fields', 'schema.source_ref_fields', 'schema.source_refs', 'schema.top_level'] else "schema.invalid"
        if rule.startswith("json."):
            code, retryable, action = "invalid_json", True, "retry"
        elif rule.startswith("evidence."):
            code, retryable, action = "evidence_mismatch", True, "retry"
        else:
            code, retryable, action = "schema_invalid", True, "retry"
    elif isinstance(exc, WindowBudgetExhausted):
        code, rule, retryable, action = "budget_exhausted", "task.budget_exhausted", False, "reduce_scope"
    elif isinstance(exc, WorkbenchError):
        if exc.code == WorkbenchCode.SOURCE_CHANGED:
            code, rule, retryable, action = "source_changed", "source.changed", False, "refresh_source"
        elif exc.code == WorkbenchCode.OUTPUT_TRUNCATED:
            code, rule, retryable, action = "output_truncated", "output.truncated", True, "split_window"
        elif exc.code == WorkbenchCode.EMPTY_MODEL_OUTPUT:
            code, rule, retryable, action = "empty_output", "output.empty", True, "retry"
        elif exc.code == WorkbenchCode.INVALID_MODEL_OUTPUT:
            code, rule, retryable, action = "schema_invalid", "schema.workbench_invalid", True, "retry"
        elif "预算" in str(exc.detail or ""):
            code, rule, retryable, action = "budget_exhausted", "task.model_budget_changed", False, "reduce_scope"
        elif exc.code == WorkbenchCode.DEPENDENCY_UNAVAILABLE:
            code, rule, retryable, action = "provider_unavailable", "provider.dependency_unavailable", False, "fix_config"
        elif exc.code in (WorkbenchCode.PROVIDER_UNAVAILABLE, WorkbenchCode.RATE_LIMITED):
            code = "provider_rate_limit" if exc.code == WorkbenchCode.RATE_LIMITED else "provider_unavailable"
            rule = "provider.unavailable"
            retryable, action = True, "wait_retry"
        elif exc.code == WorkbenchCode.REQUEST_TIMEOUT:
            code, rule, retryable, action = "timeout", "provider.timeout", True, "wait_retry"
        else:
            code, rule = "internal_error", f"workbench.{exc.code.value}"[:80]
            retryable, action = False, "inspect"
    elif isinstance(exc, LLMProviderTransportError):
        code, rule, retryable, action = "provider_unavailable", "provider.transport", True, "wait_retry"
    elif isinstance(exc, (LLMProviderError, LLMAPIError)):
        status = _status_of(exc)
        if status in (401, 403):
            code, rule, retryable, action = "provider_auth", f"provider.status_{status}", False, "reauth"
        elif status == 429:
            code, rule, retryable, action = "provider_rate_limit", "provider.status_429", True, "wait_retry"
        elif status in (408, 504):
            code, rule, retryable, action = "timeout", f"provider.status_{status}", True, "wait_retry"
        else:
            code, rule, retryable, action = "provider_unavailable", "provider.error", True, "wait_retry"
    elif isinstance(exc, (ConnectionError, OSError)):
        code, rule, retryable, action = "provider_unavailable", "provider.transport", True, "wait_retry"

    if code not in DIAGNOSTIC_CODES:
        code, rule, retryable, action = "internal_error", "internal.unclassified", False, "inspect"
    return {
        "code": code,
        "rule": rule,
        "retryable": bool(retryable),
        "action": action,
        "finish_reason": finish_reason,
        "completion_tokens": completion_tokens,
    }


def _feedback_for(info: Mapping[str, Any]) -> str:
    code = str(info.get("code") or "")
    if code in ("invalid_json", "schema_invalid", "evidence_mismatch"):
        return (
            "上一次输出未通过受控校验。只输出一个完整 JSON 对象，顶层恰好包含 "
            "concepts/questions/relations/exam_signals 四个数组；所有 block_id 必须来自 "
            "SOURCE_BLOCKS_JSON，所有 quote 必须是对应块 text 的连续精确子串；"
            "question text 必须按 source_refs 顺序逐字拼接，禁止改写、补字或编造答案。"
        )
    if code == "empty_output":
        return "上一次没有返回正文。请只输出一个符合字段要求的 JSON 对象；没有可靠结果时输出四个空数组。"
    return ""


async def _request_window(
    window: Mapping[str, Any],
    *,
    max_tokens: int,
    subject_id: str,
    on_send: Any = None,
    on_usage: Any = None,
) -> dict:
    from deeptutor.services.llm.config import get_llm_config
    from deeptutor.services.llm.factory import complete_response
    from deeptutor.subjects.generation import validate_subject_response

    config = get_llm_config()
    expected = str(window.get("model_fingerprint") or "")
    from deeptutor.subjects.lecture_cleaning import model_identity

    if expected and expected != str(model_identity().get("fingerprint") or ""):
        raise WorkbenchError(WorkbenchCode.DEPENDENCY_UNAVAILABLE, detail="默认模型配置已变化，请重新创建学习索引任务")
    model = str(getattr(config, "model", "") or "")
    if not model:
        raise WorkbenchError(WorkbenchCode.DEPENDENCY_UNAVAILABLE, detail="未配置默认模型")
    limit = getattr(config, "max_output_tokens", None) or getattr(config, "max_tokens", None)
    context = getattr(config, "context_window", None)
    if (limit and max_tokens > limit) or (context and _prompt_token_bound(window) + max_tokens > context):
        raise _invalid("模型预算已变化，请重新创建学习索引任务")
    response = await asyncio.wait_for(
        complete_response(
            prompt=_prompt_for_window(window),
            system_prompt=_SYSTEM_PROMPT,
            model=model,
            api_key=str(getattr(config, "api_key", "") or ""),
            base_url=str(getattr(config, "base_url", "") or ""),
            max_tokens=max_tokens,
            max_retries=0,
            on_wire_send=on_send,
        ),
        timeout=REQUEST_TIMEOUT_SECONDS,
    )
    if on_usage is not None:
        from deeptutor.subjects.learning.budget_ledger import usage_from_response

        on_usage(usage_from_response(response))
    raw = validate_subject_response(response, max_tokens=max_tokens)
    return parse_extraction_output(
        raw,
        window["blocks"],
        existing_concept_names=_all_existing_concept_names(subject_id),
    )


async def request_with_retry(
    window: Mapping[str, Any],
    *,
    max_tokens: int,
    subject_id: str,
    before_attempt: Any = None,
    on_attempt: Any = None,
    on_send: Any = None,
    on_usage: Any = None,
) -> dict:
    """At most two attempts for one leaf; provider retries stay disabled.

    ``before_attempt`` must perform the task-wide budget reservation *before*
    the request is created. ``on_attempt`` receives
    ``(exception, attempt_number, classification)`` for every failed attempt so
    the durable worker can persist a bounded diagnostic. A truncated output is
    not retried in place: it is raised to the worker for deterministic splitting.
    """
    last: BaseException | None = None
    feedback = ""
    for attempt in range(MAX_WINDOW_ATTEMPTS):
        attempt_window: Mapping[str, Any] = window
        if feedback and attempt > 0:
            attempt_window = {**dict(window), "_feedback": feedback}
        if before_attempt is not None:
            import inspect

            # New budget hooks reserve the actual retry prompt, including its
            # validation feedback. Historical single-argument hooks still work.
            try:
                accepts_window = "window" in inspect.signature(before_attempt).parameters
            except (TypeError, ValueError):
                accepts_window = False
            if accepts_window:
                before_attempt(max_tokens, window=attempt_window)
            else:
                before_attempt(max_tokens)
        request_kwargs: dict[str, Any] = {}
        if on_send is not None or on_usage is not None:
            # Existing callers and test doubles implement the historical
            # three-argument real function.  Forward the optional ledger hooks
            # only when that callable actually declares them.
            import inspect

            try:
                parameters = inspect.signature(_request_window).parameters
                if on_send is not None and "on_send" in parameters:
                    request_kwargs["on_send"] = on_send
                if on_usage is not None and "on_usage" in parameters:
                    request_kwargs["on_usage"] = on_usage
            except (TypeError, ValueError):
                request_kwargs = {}
        task = asyncio.create_task(
            _request_window(
                attempt_window,
                max_tokens=max_tokens,
                subject_id=subject_id,
                **request_kwargs,
            )
        )
        try:
            return await asyncio.shield(task)
        except asyncio.CancelledError:
            while not task.done():
                try:
                    await asyncio.shield(task)
                except asyncio.CancelledError:
                    continue
                except BaseException:
                    break
            if not task.cancelled():
                task.exception()
            raise
        except BaseException as exc:
            last = exc
            info = classify_window_failure(exc)
            if on_attempt is not None:
                on_attempt(exc, attempt + 1, info)
            code = str(info["code"])
            if code in ("output_truncated", "reasoning_budget_exhausted"):
                # The worker owns the bounded split, not an identical retry.
                break
            if code in (
                "provider_auth",
                "source_changed",
                "budget_exhausted",
                "cancelled",
                "internal_error",
            ) or not info["retryable"]:
                break
            if attempt + 1 >= MAX_WINDOW_ATTEMPTS:
                break
            feedback = _feedback_for(info)
    assert last is not None
    raise last


def stable_question_id(
    *,
    subject_id: str,
    material_id: str,
    material_revision: str,
    refs: Sequence[Mapping[str, Any]],
    number: str | None,
    text: str,
    text_revision: str | None = None,
) -> str:
    payload = {
        "subject_id": subject_id,
        "material_id": material_id,
        "material_revision": material_revision,
        "text_revision": text_revision,
        "refs": [
            [str(ref.get("block_id")), str(ref.get("quote"))]
            + ([ref["_source_range"]] if ref.get("_source_range") else [])
            for ref in refs
        ],
    }
    digest = hashlib.sha256(
        json.dumps(payload, ensure_ascii=False, separators=(",", ":"), sort_keys=True).encode("utf-8")
    ).hexdigest()
    return "q_" + digest[:28]


def _merge_concepts(target: dict[str, dict], rows: Sequence[Mapping[str, Any]], anchors: Sequence[Mapping[str, Any]]) -> None:
    for row, anchor in zip(rows, anchors):
        key = str(row["name"])
        item = target.setdefault(
            key,
            {"name": key, "aliases": [], "source_refs": []},
        )
        for alias in row.get("aliases") or []:
            if alias not in item["aliases"] and alias != key:
                item["aliases"].append(str(alias))
        if anchor not in item["source_refs"]:
            item["source_refs"].append(dict(anchor))


def build_material_result(
    subject_id: str,
    source: Mapping[str, Any],
    windows: Sequence[Mapping[str, Any]],
    outputs: Mapping[int, Mapping[str, Any]],
) -> dict:
    """Turn validated per-window JSON into anchored study entities."""
    from deeptutor.subjects import courseware_publication, source_anchors

    record = source["record"]
    block_by_id = {str(block["id"]): block for block in source.get("blocks") or []}
    concepts: dict[str, dict] = {}
    questions: dict[str, dict] = {}
    signals: list[dict] = []
    relation_rows: list[dict] = []
    previous_question_id: str | None = None
    previous_window = -1
    block_order = {str(block["id"]): index for index, block in enumerate(source.get("blocks") or [])}
    for window in windows:
        index = int(window["index"])
        output = outputs.get(index)
        if output is None:
            continue
        output = courseware_publication.guarded_output(output, window, block_by_id)
        local_questions: list[dict] = []
        for row in output.get("concepts") or []:
            block = block_by_id[str(row["block_id"])]
            anchor = source_anchors.build_anchor(subject_id, record, block, str(row["quote"]), source_range=row.get("_source_range"))
            _merge_concepts(concepts, [row], [anchor])
        for row in output.get("questions") or []:
            anchors = []
            for ref in row["source_refs"]:
                block = block_by_id[str(ref["block_id"])]
                anchors.append(source_anchors.build_anchor(subject_id, record, block, str(ref["quote"]), source_range=ref.get("_source_range")))
            question_id = stable_question_id(
                subject_id=subject_id,
                material_id=str(source["material_id"]),
                material_revision=str(source["material_revision"]),
                text_revision=str(source.get("text_revision") or "") or None,
                refs=row["source_refs"],
                number=row.get("number"),
                text=str(row["text"]),
            )
            question = {
                "question_id": question_id,
                "subject_id": subject_id,
                "material_id": str(source["material_id"]),
                "material_revision": str(source["material_revision"]),
                "text_revision": str(source.get("text_revision") or "") or None,
                "text": str(row["text"]),
                "number": row.get("number"),
                "question_type": row.get("question_type"),
                "concept_ids": [],
                "concept_names": list(row.get("concept_names") or []),
                "source_refs": anchors,
                "extraction_status": str(row["extraction_status"]),
                "source_answer": row.get("source_answer"),
                "source_analysis": row.get("source_analysis"),
                "missing_parts": list(row.get("missing_parts") or []),
                "conditions": list(row.get("conditions") or []),
                "subquestions": list(row.get("subquestions") or []),
            }
            prior = questions.get(previous_question_id or "")
            if (prior and any(
                courseware_publication.guarded(block_by_id.get(r["block_id"], {}))
                or block_by_id.get(r["block_id"], {}).get("exam_managed")
                for r in [*prior["source_refs"], *anchors]
            )):
                prior = None  # Never inherit a single answer from an adjacent continuation.
            if prior and index == previous_window + 1 and re.match(r"^[（(]续[）)]", str(row["text"])):
                last = prior["source_refs"][-1]
                first = anchors[0]
                contiguous = block_order.get(str(last["block_id"]), -2) + 1 == block_order.get(str(first["block_id"]), -1)
                compatible = row.get("number") in (None, prior.get("number"))
                if contiguous and compatible and len(prior["source_refs"]) + len(anchors) <= 10 and len(prior["text"]) + len(question["text"]) + 1 <= MAX_QUESTION_TEXT:
                    old_id = str(prior["question_id"])
                    question["source_refs"] = [*prior["source_refs"], *anchors]
                    question["text"] = str(prior["text"]) + "\n" + question["text"]
                    question["number"] = prior.get("number")
                    question["concept_names"] = list(dict.fromkeys([*prior.get("concept_names", []), *question["concept_names"]]))
                    question["source_answer"] = question["source_answer"] or prior.get("source_answer")
                    question["source_analysis"] = question["source_analysis"] or prior.get("source_analysis")
                    if prior.get("extraction_status") == "incomplete":
                        question["extraction_status"] = "incomplete"
                    question_id = stable_question_id(subject_id=subject_id, material_id=str(source["material_id"]), material_revision=str(source["material_revision"]), text_revision=str(source.get("text_revision") or "") or None, refs=question["source_refs"], number=question["number"], text=question["text"])
                    question["question_id"] = question_id
                    del questions[old_id]
                    for relation in relation_rows:
                        for key in ("from_question_id", "to_question_id"):
                            if relation[key] == old_id:
                                relation[key] = question_id
            existing = questions.get(question_id)
            if existing is None:
                questions[question_id] = question
            else:
                for anchor in anchors:
                    if anchor not in existing["source_refs"]:
                        existing["source_refs"].append(anchor)
                for name in question["concept_names"]:
                    if name not in existing["concept_names"]:
                        existing["concept_names"].append(name)
            local_questions.append(question_id)
            previous_question_id = question_id
            previous_window = index
        for row in output.get("relations") or []:
            first = int(row["from_question"])
            second = int(row["to_question"])
            if first >= len(local_questions) or second >= len(local_questions):
                raise ExtractionError("relation points outside validated questions")
            relation_rows.append(
                {
                    "from_question_id": local_questions[first],
                    "to_question_id": local_questions[second],
                    "predicate": str(row["predicate"]),
                }
            )
        for row in output.get("exam_signals") or []:
            block = block_by_id[str(row["block_id"])]
            anchor = source_anchors.build_anchor(subject_id, record, block, str(row["quote"]), source_range=row.get("_source_range"))
            source_text = "\n".join(str(block["text"]) for block in source.get("blocks") or [])
            term = record.get("term")
            if not term and row.get("term"):
                def normalize(value: object) -> str:
                    return re.sub(r"[\s年季学期]", "", str(value))

                if normalize(row["term"]) in normalize(source_text):
                    term = row["term"]
            year = record.get("exam_year")
            if year is None and row.get("exam_year") is not None and str(row["exam_year"]) in source_text:
                year = row["exam_year"]
            signals.append(
                {
                    "claim": str(row["claim"]),
                    "quote": str(row["quote"]),
                    "term": term,
                    "exam_year": year,
                    "speaker_verified": False,
                    "source_refs": [anchor],
                    "review_state": "proposed",
                    "validity": "current",
                    "source_status": "located",
                    "concept_names": list(row.get("concept_names") or []),
                }
            )
    if record.get("lecture_projection") or record.get("representation") == "lecture_signals":
        from deeptutor.subjects import lecture_projection
        signals = lecture_projection.study_signals(subject_id, source, concepts) or []
    return {
        "material_id": str(source["material_id"]),
        "concepts": list(concepts.values()),
        "questions": list(questions.values()),
        "relations": relation_rows,
        "exam_signals": signals,
    }


__all__ = [
    "ExtractionError",
    "MAX_OUTPUT_TOKENS",
    "MAX_WINDOW_CHARS",
    "STRATEGY_VERSION",
    "build_material_result",
    "material_records",
    "parse_extraction_output",
    "plan_jobs",
    "request_with_retry",
    "source_materials",
    "stable_question_id",
    "validate_extraction_payload",
    "window_digest",
]
