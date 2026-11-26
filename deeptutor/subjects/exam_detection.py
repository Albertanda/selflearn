"""Exam-point detection (M4) — find teacher-stressed examinable content
in lecture transcripts (e.g. ASR output).

Pipeline: transcript → LLM detection (signal-based) → **validated** candidates
(level explicit/emphasis, evidence quoted verbatim from the transcript) →
deterministic negative-signal filtering → user confirmation → store.

Why this module was rewritten (C06):

* A legal ``{"points": []}`` ("no signals found") and a *failed* detection used
  to look identical: the parser returned ``[]`` for bad JSON, a missing
  ``points`` key, a wrong ``level`` and merely empty candidates alike, and
  :func:`detect_points` turned every exception into
  ``{"points": [], "error": str(exc)}`` — a 200 response reporting "nothing
  found". Now a legal empty list succeeds and every failure is raised as a
  named C02 error, so the route can never report ``detected=0`` for a broken
  model.
* The evidence must be a **direct quote**: after whitespace normalisation it has
  to occur in the transcript. Rewriting punctuation or words, or a merely
  similar phrase, makes the whole round ``invalid_model_output`` — candidates
  are never silently dropped and never partially saved.
* The deterministic negative-phrase guardrail ("不考/不会考/不用重点看/了解即可")
  runs **after** schema and citation validation, so exclusion can never hide a
  malformed candidate.

The prompt version is bumped to ``v4``: ``v3`` shipped an example whose
``evidence`` was not actually a substring of its own input, which taught the
model to paraphrase quotes. :data:`DETECT_PROMPT_VERSION` always names the
prompt this module really sends, and both are returned to the caller.
"""

from __future__ import annotations

import json
import re

from deeptutor.services.llm.config import get_llm_config
from deeptutor.subjects import model_output
from deeptutor.subjects.errors import SubjectOperationError, map_subject_exception
from deeptutor.subjects.generation import complete_subject_text
from deeptutor.subjects.json_store import invalid_input
from deeptutor.subjects.model_output import ModelOutputError, parse_model_object

DETECT_PROMPT_VERSION = "v4"

DETECT_PROMPT_V4 = """你是一名严谨的课程助教，任务是从大学课堂讲课转写文本中识别【教师明确暗示会考】的内容。

## 识别信号（按强度分级）
- explicit（明示）：教师明确说【今年/本学期】考试会考。信号词如："这是重中之重""期末肯定要考""必考""一定会考""每年都考""考试重点""重点掌握""这里会考""必出""大题必考"等。注意："每年都考/每年都出题"属于明确的考试暗示，可判 explicit；但"去年考过/往年考过"只是历史经验，判 emphasis。
- emphasis（强调）：教师强烈提示重要性但没有直说【今年会考】。信号词如："这个很重要""特别重要""一定要重视""务必掌握""最关键""最容易错""经常考""往年考过""去年考过""基础中的基础""年年都要用到""大家注意""重点""核心""多练几遍"等。

## 输出要求
只输出 JSON（不要任何其他文字）：
{"points": [{"content": "考点内容的完整描述（含具体知识点/公式/结论）", "level": "explicit", "evidence": "原文中的直接引文（教师原话，越短越好，且必须能在转写原文中逐字找到）", "kp": "所属知识点名称（如：一阶线性方程、洛必达法则）"}]}

## 规则
1. 只提取有明确依据的考点，宁缺毋滥；闲聊、过渡句、题外话不要提取。
2. explicit 必须真的有"必考/肯定考/每年都考/重中之重"这类【指向今年考试】的字面信号；只有"重要/注意/重视"而没有考试指向的归为 emphasis；"去年考过/往年考过"归为 emphasis。
3. 教师用强语气强调（"很重要+一定要重视""务必掌握""基础中的基础""几乎年年都要用到"）即使没有"考"字，也要提取为 emphasis——知识点主题本身可以作为考点内容。
4. 教师明确说"不用重点看""不会考""了解即可""看看书就行"的内容，即使前面有"重要"字样，也【不要】提取（负向信号优先）。
5. evidence 必须是原文引文，不得改写、不得增删标点或词语。
6. 同一知识点被多次强调时合并为一条，evidence 取最强的那句。
7. 找不到任何考点时输出 {"points": []}。

## 示例
输入："这个内容很重要，大家一定要重视起来，几乎年年都要用到。"
输出：{"points": [{"content": "常微分方程组的解法（整体重要性）", "level": "emphasis", "evidence": "这个内容很重要，大家一定要重视起来，几乎年年都要用到", "kp": "常微分方程组"}]}

输入："去年期末考试最后一道大题就考的消元法，大家今年注意。"
输出：{"points": [{"content": "消元法解常微分方程组", "level": "emphasis", "evidence": "去年期末考试最后一道大题就考的消元法", "kp": "消元法"}]}

输入："这个不难，不用重点看，大家了解一下就行。"
输出：{"points": []}
"""

#: The prompt actually sent for :data:`DETECT_PROMPT_VERSION`. The returned
#: ``version`` is always looked up from this table, so a caller can never be
#: told "v4" while an older prompt was used.
DETECT_PROMPT = DETECT_PROMPT_V4

_PROMPTS_BY_VERSION: dict[str, str] = {DETECT_PROMPT_VERSION: DETECT_PROMPT}

#: Detection levels the model may emit (C06). ``inferred`` is a *storage*
#: compatibility level for historical manual rows and is never produced here.
DETECT_LEVELS: tuple[str, ...] = ("explicit", "emphasis")

#: Deterministic negative-signal guardrail (C06). This is a literal-text
#: guardrail, not a semantic classifier.
NEGATIVE_PHRASES: tuple[str, ...] = (
    "不会考",
    "不用重点看",
    "不考",
    "了解即可",
    "看看书就行",
)

WARNING_NEGATIVE_EVIDENCE = "negative_evidence_excluded"

#: Server-side rejection reasons (never projected to the caller).
REASON_POINTS_MISSING = "points_missing"
REASON_POINTS_NOT_A_LIST = "points_not_a_list"
REASON_CANDIDATE_NOT_AN_OBJECT = "candidate_not_an_object"
REASON_CONTENT_MISSING = "content_missing"
REASON_CONTENT_NOT_A_STRING = "content_not_a_string"
REASON_CONTENT_BLANK = "content_blank"
REASON_EVIDENCE_MISSING = "evidence_missing"
REASON_EVIDENCE_NOT_A_STRING = "evidence_not_a_string"
REASON_EVIDENCE_BLANK = "evidence_blank"
REASON_KP_MISSING = "kp_missing"
REASON_KP_NOT_A_STRING = "kp_not_a_string"
REASON_LEVEL_MISSING = "level_missing"
REASON_LEVEL_NOT_A_STRING = "level_not_a_string"
REASON_LEVEL_UNKNOWN = "level_unknown"
REASON_EVIDENCE_NOT_IN_TRANSCRIPT = "evidence_not_in_transcript"
REASON_RAW_INVALID_UNICODE = "raw_invalid_unicode"

_WHITESPACE = re.compile(r"\s+")


def normalize_whitespace(text: str) -> str:
    """Whitespace-only normalisation used by the quote and dedupe comparisons.

    Every run of whitespace is removed, so a quote may differ from the
    transcript only in spacing/line breaks. Punctuation, characters and word
    order must still match exactly — no semantic similarity is accepted.
    """
    return _WHITESPACE.sub("", text)


def prompt_for_version(version: str) -> str:
    """The prompt for *version*; an unknown version is a caller error."""
    try:
        return _PROMPTS_BY_VERSION[version]
    except KeyError:
        raise invalid_input(f"未知的检测提示词版本：{version}") from None


def _model_body(raw: str) -> str:
    """The model's body without its reasoning block.

    Reuses the stripper that ``parse_model_object`` already validated (the parse
    succeeded, so the block is closed); ``raw`` must never carry the model's
    chain of thought to the client (C06).
    """
    stripped = model_output._strip_think_blocks(raw)  # reuse the vetted stripper
    body = stripped.strip()
    try:
        body.encode("utf-8")
    except UnicodeEncodeError as exc:
        # Even ignored model fields remain in the returned raw body. Validate
        # that response before the route can publish any exam points.
        raise ModelOutputError(REASON_RAW_INVALID_UNICODE, cause=exc) from exc
    return body


def _candidate(raw: object, transcript: str) -> dict:
    """Validate one candidate: schema first, then the direct-quote requirement."""
    if not isinstance(raw, dict):
        raise ModelOutputError(REASON_CANDIDATE_NOT_AN_OBJECT)

    if "content" not in raw:
        raise ModelOutputError(REASON_CONTENT_MISSING)
    if not isinstance(raw["content"], str):
        raise ModelOutputError(REASON_CONTENT_NOT_A_STRING)
    content = raw["content"].strip()
    if not content:
        raise ModelOutputError(REASON_CONTENT_BLANK)

    if "evidence" not in raw:
        raise ModelOutputError(REASON_EVIDENCE_MISSING)
    if not isinstance(raw["evidence"], str):
        raise ModelOutputError(REASON_EVIDENCE_NOT_A_STRING)
    evidence = raw["evidence"].strip()
    if not evidence:
        raise ModelOutputError(REASON_EVIDENCE_BLANK)

    if "kp" not in raw:
        raise ModelOutputError(REASON_KP_MISSING)
    if not isinstance(raw["kp"], str):
        raise ModelOutputError(REASON_KP_NOT_A_STRING)
    kp = raw["kp"].strip()

    if "level" not in raw:
        raise ModelOutputError(REASON_LEVEL_MISSING)
    level = raw["level"]
    if not isinstance(level, str):
        raise ModelOutputError(REASON_LEVEL_NOT_A_STRING)
    # C06 的枚举是**精确**的：'EXPLICIT'、' Explicit '、'emphasis\n' 都不是
    # explicit/emphasis。这里不做 strip/lower 修错，否则等于用"归一化"把非法
    # level 变成合法考点写进集合（这正是本轮 R1 要挡的行为）。
    if level not in DETECT_LEVELS:
        raise ModelOutputError(REASON_LEVEL_UNKNOWN)

    # JSON decoding accepts escaped lone surrogates; neither our UTF-8 files
    # nor HTTP responses can encode them. This is invalid model output rather
    # than a later serialization/storage failure after validation succeeds.
    for field, value in (("content", content), ("evidence", evidence), ("kp", kp)):
        try:
            value.encode("utf-8")
        except UnicodeEncodeError as exc:
            raise ModelOutputError(f"{field}_invalid_unicode", cause=exc) from exc

    if normalize_whitespace(evidence) not in normalize_whitespace(transcript):
        # Not a direct quote: the whole round fails (C06) instead of dropping
        # this candidate and reporting the rest as a success.
        raise ModelOutputError(REASON_EVIDENCE_NOT_IN_TRANSCRIPT)

    return {"content": content, "level": level, "evidence": evidence, "kp": kp}


def parse_points(raw: str, transcript: str) -> tuple[list[dict], int]:
    """Validate one model reply into candidates plus the excluded count.

    Returns:
        ``(points, excluded)`` where *excluded* counts candidates that passed
        schema **and** citation validation but were removed by the deterministic
        negative-phrase guardrail.

    Raises:
        ModelOutputError: the reply is not exactly one complete JSON object, the
            top level has no ``points`` array, a candidate is not an object, a
            required field is missing/has the wrong type/is blank, the level is
            not exactly ``explicit``/``emphasis``, or an evidence quote is not
            present in the transcript.
    """
    data = parse_model_object(raw)
    if "points" not in data:
        raise ModelOutputError(REASON_POINTS_MISSING)
    candidates = data["points"]
    if not isinstance(candidates, list):
        raise ModelOutputError(REASON_POINTS_NOT_A_LIST)

    points: list[dict] = []
    excluded = 0
    for item in candidates:
        # Schema and citation are checked before the negative-signal filter:
        # exclusion must never mask an illegal candidate.
        point = _candidate(item, transcript)
        if any(phrase in normalize_whitespace(point["evidence"]) for phrase in NEGATIVE_PHRASES):
            excluded += 1
            continue
        points.append(point)
    return points, excluded


async def detect_points(
    transcript: str,
    *,
    term: str = "",
    source: str = "lecture",
    language: str = "zh",
    prompt_version: str = DETECT_PROMPT_VERSION,
) -> dict:
    """Run detection and return ``{version, points, raw, warnings}``.

    ``points`` are validated, unconfirmed candidates (the caller decides the
    confirmation policy and commits them in one batch). Failures — provider,
    truncation, budget exhausted, unusable body, non-quote evidence — propagate
    as typed C02 errors; an empty list always means "the model really found
    nothing".
    """
    if not isinstance(transcript, str):
        raise invalid_input("课堂转写必须是字符串")
    if not transcript.strip():
        raise invalid_input("课堂转写不能为空")
    if not isinstance(term, str):
        raise invalid_input("学期必须是字符串")
    if not isinstance(source, str):
        raise invalid_input("来源必须是字符串")

    prompt = prompt_for_version(prompt_version)
    try:
        cfg = get_llm_config()
        raw = await complete_subject_text(
            prompt=prompt + "\n\n## 课堂转写文本\n" + transcript,
            system_prompt=(
                "你是课堂考点提取助手，只输出 JSON。"
                if language.startswith("zh")
                else "You extract exam points from lectures. JSON only."
            ),
            model=cfg.model,
            api_key=cfg.api_key,
            base_url=cfg.base_url,
        )
    except SubjectOperationError:
        # Already projectable (truncation / empty / budget / parse): keep it.
        raise
    except Exception as exc:  # noqa: BLE001 - real provider/transport failures
        raise map_subject_exception(exc) from exc

    points, excluded = parse_points(raw, transcript)
    for point in points:
        point["term"] = term
        point["source"] = source
        point["anchor"] = ""

    warnings: list[dict] = []
    if excluded:
        warnings.append(
            {
                "code": WARNING_NEGATIVE_EVIDENCE,
                "message": f"已按负向信号排除 {excluded} 条候选（不考/不会考/不用重点看/了解即可等）。",
                "count": excluded,
            }
        )

    return {
        "version": prompt_version,
        "points": points,
        "raw": _model_body(raw),
        "warnings": warnings,
    }


__all__ = (
    "DETECT_LEVELS",
    "DETECT_PROMPT",
    "DETECT_PROMPT_V4",
    "DETECT_PROMPT_VERSION",
    "NEGATIVE_PHRASES",
    "WARNING_NEGATIVE_EVIDENCE",
    "detect_points",
    "normalize_whitespace",
    "parse_points",
    "prompt_for_version",
)


# ---------------------------------------------------------------------------
# C07 versioned classroom signals and bounded windows
# ---------------------------------------------------------------------------

SIGNAL_KINDS: tuple[str, ...] = (
    "emphasis",
    "explicit_exam",
    "possible_exam",
    "past_exam_recollection",
    "excluded_exam",
)

DETECT_PROMPT_V5 = """你是一名严谨的课程助教。请按窗口识别课堂中与考试相关的原话证据。
只输出 JSON: {"points":[{"topic":"主题","content":"可核对的描述","signal_kind":"emphasis|explicit_exam|possible_exam|past_exam_recollection|excluded_exam","evidence":[{"block_id":"输入块 id","quote":"块内逐字原话"}],"year_basis":null}]}
规则:
1. quote 必须逐字来自当前 TARGET_BLOCKS 中所给 block_id，不得改写、补标点或跨块拼接；topic 是概括，content 与 quote 分开。
   CONTEXT 仅供理解，不可单独作为证据。需要跨块引文时为每块分别填写 evidence。
   signal_kind 必须从示例的五种类型中选择一个值，不可复制带竖线的完整字符串。
2. "去年/往年考过"是 past_exam_recollection，不等于今年必考；"可能考"是 possible_exam；
   "不考/不会考/不用重点看"是 excluded_exam，必须保留为否定证据。
3. 只有明确指向本学期考试的"必考/肯定考"才是 explicit_exam；一般强调是 emphasis。
4. 无证据不得补全主题；无法确定时宁可省略。允许 {"points":[]}。
"""


DETECT_PROMPT_V6 = """你是一名严谨的课程助教，从 TARGET_BLOCKS 中选择有原话依据的课堂重点和考试提醒。
只输出一个 JSON 对象，例如：
{"points":[{"topic":"主题","content":"可核对的概括","signal_kind":"emphasis","evidence":[{"block_id":"输入中真实存在的 id"}],"year_basis":null}]}
每项 evidence 只填 block_id，不要抄录或改写 quote，程序会从该块复制完整原话。
CONTEXT_BEFORE 和 CONTEXT_AFTER 仅供消歧，不可作为证据编号。
signal_kind 只可选择以下一种：
- emphasis：明确强调的重点，不要把普通讲解的每个步骤都列为重点；
- explicit_exam：原话明确指向本学期的“必考/肯定考/一定考”，不可把“可能”“不一定”或问句当成必考；
- possible_exam：可能考；
- past_exam_recollection：往年考过，不等于今年必考；
- excluded_exam：不考、不要求，必须保留否定。
需要多块共同支持时分别填写 evidence；保留年份、条件和否定。无法确定则省略，不可补写题目条件或考试结论。
一个主题合并相关证据，避免逐句重复；无信号时输出 {"points":[]}。
"""


def parse_block_points_v6(raw: str, blocks: list[dict]) -> list[dict]:
    """Resolve explicit block selections, then apply the same literal/claim checks.

    V5 responses containing quotes remain strictly checked; never silently fix
    a paraphrase or replace a contradictory quote with a source block.
    """
    data = parse_model_object(raw)
    lookup = {b["id"]: b for b in blocks}
    if isinstance(data, dict) and isinstance(data.get("points"), list):
        for item in data["points"]:
            if not isinstance(item, dict) or not isinstance(item.get("evidence"), list):
                continue
            for evidence in item["evidence"]:
                if isinstance(evidence, dict) and set(evidence) == {"block_id"}:
                    block_id = evidence["block_id"]
                    if not isinstance(block_id, str) or block_id not in lookup:
                        raise ModelOutputError(REASON_EVIDENCE_NOT_IN_TRANSCRIPT)
                    evidence["quote"] = lookup[block_id]["text"]
    return parse_points_v5(json.dumps(data, ensure_ascii=False), blocks)


def plan_windows(
    blocks: list[dict], max_chars: int = 12_000, overlap: int = 1, max_blocks: int = 16
) -> list[dict]:
    """Bound core plus context, splitting long source blocks without losing text."""
    if isinstance(max_chars, bool) or not isinstance(max_chars, int) or max_chars < 64:
        raise ValueError("max_chars must be at least 64")
    width = max_chars // 2
    pieces = []
    for block in blocks:
        if not isinstance(block, dict) or not isinstance(block.get("id"), str):
            raise ValueError("invalid source block")
        text = block.get("text")
        if not isinstance(text, str):
            raise ValueError("invalid source text")
        for start in range(0, len(text), width):
            part = text[start : start + width]
            if not part.strip():
                continue
            pieces.append(
                {
                    **block,
                    "id": block["id"] if len(text) <= width else f"{block['id']}@{start}",
                    "source_block_id": block.get("source_block_id") or block["id"],
                    "source_offset": start,
                    "text": part,
                }
            )
    windows = []
    start = 0
    while start < len(pieces):
        end, size = start, 0
        while (
            end < len(pieces)
            and end - start < max(1, max_blocks)
            and size + len(pieces[end]["text"]) <= width
        ):
            size += len(pieces[end]["text"])
            end += 1
        if end == start:
            raise ValueError("unbounded source fragment")
        context_limit = max_chars // 4
        before = [
            {**b, "text": b["text"][-context_limit:]}
            for b in pieces[max(0, start - min(overlap, 1)) : start]
        ]
        after = [
            {**b, "text": b["text"][:context_limit]} for b in pieces[end : end + min(overlap, 1)]
        ]
        core = pieces[start:end]
        windows.append(
            {
                "window_id": f"w{len(windows):05d}",
                "blocks": core,
                "context_before": before,
                "context_after": after,
                "block_ids": [b["id"] for b in core],
                "char_count": sum(len(b["text"]) for b in [*before, *core, *after]),
            }
        )
        start = end
    return windows


def parse_points_v5(raw: str, blocks: list[dict]) -> list[dict]:
    """Exact evidence and conservative claim validation; reject an invalid window."""
    import hashlib

    data = parse_model_object(raw)
    rows = data.get("points") if isinstance(data, dict) and set(data) == {"points"} else None
    if not isinstance(rows, list) or len(rows) > 100:
        raise ModelOutputError(REASON_POINTS_NOT_A_LIST)
    lookup = {str(row["id"]): row for row in blocks}
    out = []
    for item in rows:
        if not isinstance(item, dict) or set(item) - {
            "topic",
            "content",
            "signal_kind",
            "evidence",
            "year_basis",
        }:
            raise ModelOutputError(REASON_CANDIDATE_NOT_AN_OBJECT)
        kind = item.get("signal_kind")
        if kind not in SIGNAL_KINDS:
            raise ModelOutputError("signal_kind_unknown")
        for key in ("topic", "content"):
            if not isinstance(item.get(key), str) or not item[key].strip() or len(item[key]) > 2000:
                raise ModelOutputError("invalid_" + key)
        evs = item.get("evidence")
        if not isinstance(evs, list) or not 1 <= len(evs) <= 32:
            raise ModelOutputError(REASON_EVIDENCE_MISSING)
        evidence = []
        full_context = []
        for ev in evs:
            if not isinstance(ev, dict) or set(ev) != {"block_id", "quote"}:
                raise ModelOutputError("evidence_not_an_object")
            block = lookup.get(ev.get("block_id"))
            quote = ev.get("quote")
            if (
                block is None
                or not isinstance(quote, str)
                or not quote.strip()
                or len(quote) > 4000
                or quote not in block["text"]
            ):
                raise ModelOutputError(REASON_EVIDENCE_NOT_IN_TRANSCRIPT)
            char_range = block.get("char_range")
            if char_range:
                pos = (
                    int(char_range["start"])
                    + int(block.get("source_offset") or 0)
                    + block["text"].index(quote)
                )
                char_range = {"start": pos, "end": pos + len(quote), "unit": "codepoint"}
            evidence.append(
                {
                    "block_id": block.get("source_block_id") or block["id"],
                    "quote": quote,
                    "char_range": char_range,
                    "time_range": block.get("time_range"),
                }
            )
            full_context.append(block["text"])
        quoted = "\n".join(e["quote"] for e in evidence)
        if kind == "explicit_exam" and (
            not re.search(
                r"必考|肯定.{0,3}考|一定.{0,3}考|will be (?:on|in) the exam", quoted, re.I
            )
            or re.search(r"不考|不会考|可能|不一定|也许|未必|吗|[?？]", quoted)
        ):
            raise ModelOutputError("unsupported_explicit_exam")
        if (
            kind == "explicit_exam"
            and re.search(r"去年|往年|以前|不考|不会考", "\n".join(full_context))
            and not re.search(r"今年|本学期|现在|本次", quoted)
        ):
            raise ModelOutputError("exam_time_or_negation_context_ambiguous")
        if kind == "excluded_exam" and (
            not re.search(r"不考|不会考|不用重点看|不要求|not (?:tested|on the exam)", quoted, re.I)
            or re.search(r"吗|[?？]", quoted)
        ):
            raise ModelOutputError("unsupported_excluded_exam")
        if kind == "past_exam_recollection" and not re.search(
            r"去年|往年|以前.{0,5}考|last year|previous|(?:19|20|21)\d{2}", quoted, re.I
        ):
            raise ModelOutputError("unsupported_past_exam")
        if kind == "possible_exam" and not re.search(
            r"可能|也许|未必|不一定|might|may|possibly", quoted, re.I
        ):
            raise ModelOutputError("unsupported_possible_exam")
        canonical = json.dumps(
            [kind, item["topic"].strip(), evidence], ensure_ascii=False, sort_keys=True
        )
        basis = item.get("year_basis")
        out.append(
            {
                "candidate_id": "ec_" + hashlib.sha256(canonical.encode()).hexdigest()[:24],
                "topic": item["topic"].strip(),
                "content": item["content"].strip(),
                "signal_kind": kind,
                "level": "explicit" if kind == "explicit_exam" else "emphasis",
                "evidence": evidence,
                "year_basis": basis if isinstance(basis, str) and basis in quoted else None,
                "speaker_verified": False,
            }
        )
    return merge_candidates(out)


def merge_candidates(points: list[dict]) -> list[dict]:
    """Merge repeated same-topic claims, retaining every distinct literal reference."""
    import hashlib

    merged = {}
    for point in points:
        key = (point["signal_kind"], normalize_whitespace(point["topic"]).casefold())
        if key not in merged:
            merged[key] = {**point, "evidence": []}
        target = merged[key]
        for ref in point["evidence"]:
            if not any(
                e["block_id"] == ref["block_id"] and e["quote"] == ref["quote"]
                for e in target["evidence"]
            ):
                target["evidence"].append(dict(ref))
        target["candidate_id"] = (
            "ec_"
            + hashlib.sha256(
                json.dumps([key, target["evidence"]], sort_keys=True, ensure_ascii=False).encode()
            ).hexdigest()[:24]
        )
    return list(merged.values())
