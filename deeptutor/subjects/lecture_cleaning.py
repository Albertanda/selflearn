"""Bounded, deterministic lecture cleaning (SUB-R2).

The LLM never rewrites a lecture.  It receives an ordered list of immutable
source blocks and may only return ``keep`` / ``drop`` / ``review`` plus a finite
reason and a non-verified speaker hint.  The server verifies exact, ordered
coverage and builds the text itself from the original blocks.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
import hashlib
import json
import logging
import re
from pathlib import Path
import threading
from typing import Any, Mapping, Sequence

from deeptutor.subjects import json_store, lectures, material_catalog, subject_operations, workbench_jobs
from deeptutor.subjects.workbench_contracts import (
    coverage_view,
    job_view,
    require_revision,
    require_uuid4,
)
from deeptutor.subjects.workbench_errors import WorkbenchCode, WorkbenchError

logger = logging.getLogger(__name__)

MAX_WINDOW_CHARS = 8000
MAX_CONTEXT_CHARS = 400
MAX_DECISIONS_PER_WINDOW = 48
MAX_WINDOWS = 128
MAX_OUTPUT_TOKENS = 4096
TOTAL_OUTPUT_BUDGET = 262_144
REQUEST_TIMEOUT_SECONDS = 120
MAX_BLOCK_CHARS = 1600
MAX_BLOCKS = 100_000
WINDOW_CACHE_VERSION = 2

DECISIONS = ("keep", "drop", "review")
REASONS = (
    "teaching",
    "exam_signal",
    "irrelevant",
    "noise",
    "speaker_uncertain",
    "mixed_content",
    "context_needed",
)
SPEAKERS = ("teacher", "other", "unknown")

_SYSTEM_PROMPT = """LECTURE_CLEAN_V1
你是一个课堂录音清洗决策器。你只能对给定的原始文本块做三类决策，不能改写、概括、翻译或补写任何原文。
决策：
- keep: 确定属于本次授课内容，应保留；
- drop: 确定是电话闲聊、纯噪音、与课程无关的内容；
- review: 说话人不明、学生课程问题、上下文依赖、混合内容或把握不足，交给用户确认。
必须保留公式、条件、数字、例题、解题步骤、提问语境，以及“必考/重点/不考/去年考过但今年不考”等考试提醒和否定词；不得把“不考”变成“考”。
speaker_hint 只能是 teacher / other / unknown，只是建议，系统不会做声纹识别。
reason 只能是 teaching / exam_signal / irrelevant / noise / speaker_uncertain / mixed_content / context_needed。
只输出一个 JSON 对象，顶层只能有 decisions。decisions 必须按输入 DECIDE_BLOCKS_JSON 的顺序，恰好覆盖每个 block 一次，不得遗漏、重复、增加或重排；每项只能有 block_id、decision、reason、speaker_hint 四个字段。
示例：{"decisions":[{"block_id":"lb_example","decision":"keep","reason":"teaching","speaker_hint":"teacher"}]}
"""


class CleanDecisionError(ValueError):
    """A model output failed strict decision validation."""


@dataclass(frozen=True)
class CleanFailure(Exception):
    code: str
    message: str
    retryable: bool = True

    def __str__(self) -> str:
        return self.code


# ---------------------------------------------------------------------------
# Deterministic blocks and windows
# ---------------------------------------------------------------------------
def _sentence_spans(text: str, start: int, end: int) -> list[tuple[int, int]]:
    spans: list[tuple[int, int]] = []
    cursor = start
    index = start
    while index < end:
        char = text[index]
        boundary = char in "。！？!?；;\n"
        if not boundary and char == ".":
            following = text[index + 1] if index + 1 < len(text) else " "
            boundary = following.isspace() and (index == start or not text[index - 1].isdigit())
        if boundary:
            stop = index + 1
            while stop < end and text[stop] in "\"'”’）)]】":
                stop += 1
            spans.extend(_split_long(text, cursor, stop))
            cursor = stop
            index = stop
            continue
        index += 1
    if cursor < end:
        spans.extend(_split_long(text, cursor, end))
    return spans


def _split_long(text: str, start: int, end: int) -> list[tuple[int, int]]:
    if end - start <= MAX_BLOCK_CHARS:
        return [(start, end)]
    spans: list[tuple[int, int]] = []
    cursor = start
    while end - cursor > MAX_BLOCK_CHARS:
        limit = cursor + MAX_BLOCK_CHARS
        cut = -1
        for mark in ("，", ",", "、", " ", "\t"):
            pos = text.rfind(mark, cursor + MAX_BLOCK_CHARS // 2, limit)
            if pos > cut:
                cut = pos + 1
        if cut <= cursor:
            cut = limit
        spans.append((cursor, cut))
        cursor = cut
    if cursor < end:
        spans.append((cursor, end))
    return spans


def build_blocks(text: str, raw_revision: str) -> list[dict]:
    """Split a raw snapshot into deterministic, exact, non-overlapping blocks."""
    if not isinstance(text, str) or not isinstance(raw_revision, str):
        raise TypeError("text and raw_revision must be strings")
    blocks: list[dict] = []
    # Paragraphs are separated by blank lines; every non-empty line is still a
    # safe lower bound when a transcript uses no blank lines.
    for match in re.finditer(r"(?m)^[^\n]*$", text):
        line_start, line_end = match.span()
        line = text[line_start:line_end]
        if not line.strip():
            continue
        lead = len(line) - len(line.lstrip())
        trail = len(line.rstrip())
        start = line_start + lead
        end = line_start + trail
        if end <= start:
            continue
        for span_start, span_end in _sentence_spans(text, start, end):
            while span_start < span_end and text[span_start].isspace():
                span_start += 1
            while span_end > span_start and text[span_end - 1].isspace():
                span_end -= 1
            if span_end <= span_start:
                continue
            block_text = text[span_start:span_end]
            if not block_text.strip():
                continue
            block_id = "lb_" + hashlib.sha256(
                f"{raw_revision}\0{span_start}\0{span_end}\0{block_text}".encode("utf-8")
            ).hexdigest()[:20]
            blocks.append(
                {
                    "id": block_id,
                    "text": block_text,
                    "char_start": span_start,
                    "char_end": span_end,
                }
            )
    # A hard cap protects JSON/schema limits. The API reports a bounded error
    # instead of silently dropping the tail.
    if len(blocks) > MAX_BLOCKS:
        raise WorkbenchError(WorkbenchCode.INVALID_INPUT, detail="课堂原文块数超过上限，请拆分课堂")
    return blocks


def build_window_plan(blocks: Sequence[Mapping[str, Any]], *, context_window: int | None = None, max_tokens: int = MAX_OUTPUT_TOKENS) -> list[dict]:
    """Greedy windows: <=8000 source code points, <=48 decisions, <=400 context."""
    windows: list[dict] = []
    index = 0
    while index < len(blocks):
        context: list[dict] = []
        context_chars = 0
        for previous in reversed(blocks[:index]):
            size = len(str(previous["text"])) + 1
            if context_chars + size > MAX_CONTEXT_CHARS:
                break
            context.insert(0, dict(previous))
            context_chars += size
        decisions: list[dict] = []
        used = 0
        # Reserve enough output for each strict JSON decision, including IDs.
        decision_cap = min(MAX_DECISIONS_PER_WINDOW, max(1, (max_tokens - 256) // 128))
        while index + len(decisions) < len(blocks) and len(decisions) < decision_cap:
            candidate = blocks[index + len(decisions)]
            size = len(str(candidate["text"])) + 1
            if decisions and used + size + context_chars > MAX_WINDOW_CHARS:
                break
            if not decisions and size + context_chars > MAX_WINDOW_CHARS:
                # One block never exceeds 1600 chars, so this only drops some
                # context and still processes the block without loss.
                context = []
                context_chars = 0
            trial = {"context": context, "decisions": [*decisions, dict(candidate)]}
            if context_window and _prompt_token_bound(trial) + max_tokens > context_window:
                if decisions:
                    break
                context = []
                context_chars = 0
                trial["context"] = []
                if _prompt_token_bound(trial) + max_tokens > context_window:
                    raise WorkbenchError(WorkbenchCode.INVALID_INPUT, detail="默认模型上下文不足以容纳一个课堂块，请选择上下文更大的模型")
            decisions.append(dict(candidate))
            used += size
        if not decisions:  # pragma: no cover - blocks are bounded
            raise WorkbenchError(WorkbenchCode.INVALID_INPUT, detail="无法为课堂原文建立清洗窗口")
        windows.append(
            {
                "index": len(windows),
                "decisions": decisions,
                "context": context,
                "source_chars": used + context_chars,
            }
        )
        index += len(decisions)
    if len(windows) > MAX_WINDOWS:
        raise WorkbenchError(
            WorkbenchCode.INVALID_INPUT,
            detail="课堂原文超过 128 个有界清洗窗口，请拆分课堂后重试",
        )
    return windows


def window_plan_digest(raw_revision: str, windows: Sequence[Mapping[str, Any]], model_fingerprint: str, *, nonce: str = "") -> str:
    payload = {
        "raw_revision": raw_revision,
        "model": model_fingerprint,
        "nonce": nonce,
        "windows": [
            {
                "context": [row["id"] for row in window.get("context") or []],
                "decisions": [[row["id"], row["text"]] for row in window.get("decisions") or []],
            }
            for window in windows
        ],
    }
    return hashlib.sha256(json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode()).hexdigest()


# ---------------------------------------------------------------------------
# Strict model JSON validation
# ---------------------------------------------------------------------------
def validate_decision_payload(payload: Any, expected_blocks: Sequence[Mapping[str, Any]]) -> list[dict]:
    if not isinstance(payload, dict) or set(payload) != {"decisions"}:
        raise CleanDecisionError("top-level fields must be exactly decisions")
    rows = payload.get("decisions")
    if not isinstance(rows, list):
        raise CleanDecisionError("decisions must be an array")
    expected = [str(block["id"]) for block in expected_blocks]
    if len(rows) != len(expected):
        raise CleanDecisionError("decisions must cover every block exactly once")
    out: list[dict] = []
    for index, row in enumerate(rows):
        if not isinstance(row, dict) or set(row) != {"block_id", "decision", "reason", "speaker_hint"}:
            raise CleanDecisionError("decision fields are not exact")
        if row.get("block_id") != expected[index]:
            raise CleanDecisionError("decision order or block_id differs from the source")
        if row.get("decision") not in DECISIONS:
            raise CleanDecisionError("invalid decision")
        if row.get("reason") not in REASONS:
            raise CleanDecisionError("invalid reason")
        if row.get("speaker_hint") not in SPEAKERS:
            raise CleanDecisionError("invalid speaker_hint")
        out.append(
            {
                "block_id": str(row["block_id"]),
                "decision": str(row["decision"]),
                "reason": str(row["reason"]),
                "speaker_hint": str(row["speaker_hint"]),
            }
        )
    if [row["block_id"] for row in out] != expected or len(set(expected)) != len(expected):
        raise CleanDecisionError("coverage is not an exact ordered bijection")
    return out


def parse_decision_output(raw: str, expected_blocks: Sequence[Mapping[str, Any]]) -> list[dict]:
    from deeptutor.subjects.model_output import ModelOutputError, parse_model_object

    if not isinstance(raw, str) or not raw.strip():
        raise CleanDecisionError("empty model output")
    try:
        payload = parse_model_object(raw)
    except ModelOutputError as exc:
        raise CleanDecisionError(f"invalid JSON: {exc.reason}") from exc
    return validate_decision_payload(payload, expected_blocks)


def coverage_for_windows(
    blocks: Sequence[Mapping[str, Any]],
    windows: Sequence[Mapping[str, Any]],
    completed: Mapping[int, Sequence[Mapping[str, Any]]],
    *,
    failed_window: int | None = None,
    cancelled: bool = False,
) -> dict:
    total = len(blocks)
    successful = sum(len(rows) for rows in completed.values())
    failed = len(windows[failed_window]["decisions"]) if failed_window is not None and failed_window < len(windows) else 0
    processed = successful + failed
    unprocessed = max(0, total - processed)
    if completed or failed:
        state = "complete" if unprocessed == 0 and failed == 0 and not cancelled else ("partial" if successful else "failed")
    else:
        state = "not_started"
    if total == 0:
        state = "complete"
    return coverage_view(
        total=total,
        successful=successful,
        failed=failed,
        unprocessed=unprocessed,
        processed=processed,
        state=state,
    )


# ---------------------------------------------------------------------------
# Model call seam
# ---------------------------------------------------------------------------
_LLM_CALLS = {"attempts": 0, "successes": 0, "failures": 0, "windows": 0}
_LLM_LOCK = threading.Lock()


def reset_call_stats_for_tests() -> None:
    with _LLM_LOCK:
        for key in _LLM_CALLS:
            _LLM_CALLS[key] = 0


def call_stats() -> dict:
    with _LLM_LOCK:
        return dict(_LLM_CALLS)


def _record_call(kind: str) -> None:
    with _LLM_LOCK:
        _LLM_CALLS[kind] = _LLM_CALLS.get(kind, 0) + 1


def model_identity() -> dict:
    """Non-secret default-model identity; credentials are read only at call time."""
    try:
        from deeptutor.services.llm.config import get_llm_config

        config = get_llm_config()
        model = str(getattr(config, "model", "") or "")
        provider = str(getattr(config, "provider_name", "") or getattr(config, "binding", "") or "")
        base = str(getattr(config, "base_url", "") or "")
        fingerprint = hashlib.sha256(
            json.dumps(
                {"model": model, "provider": provider, "base": base.split("?")[0],
                 "effective_url": getattr(config, "effective_url", None),
                 "api_version": getattr(config, "api_version", None),
                 "protocol": getattr(config, "protocol", None),
                 "reasoning_effort": getattr(config, "reasoning_effort", None),
                 "temperature": getattr(config, "temperature", None),
                 "top_p": getattr(config, "top_p", None),
                 "extra_headers": getattr(config, "extra_headers", None),
                 "credential_scope": getattr(config, "api_key", None),
                 "context_window": getattr(config, "context_window", None),
                 "max_output_tokens": getattr(config, "max_output_tokens", None),
                 "max_tokens": getattr(config, "max_tokens", None)},
                separators=(",", ":"),
            ).encode()
        ).hexdigest()[:24]
        return {"model": model[:120], "provider": provider[:80], "fingerprint": fingerprint,
                "context_window": getattr(config, "context_window", None),
                "output_limit": getattr(config, "max_output_tokens", None) or getattr(config, "max_tokens", None)}
    except Exception:
        return {"model": "", "provider": "", "fingerprint": ""}


def _prompt_for_window(window: Mapping[str, Any]) -> str:
    context = [
        {"id": row["id"], "text": row["text"]}
        for row in window.get("context") or []
    ]
    decisions = [
        {"id": row["id"], "text": row["text"]}
        for row in window.get("decisions") or []
    ]
    return (
        "以下上下文块仅用于理解，不要为它们输出决策：\n"
        f"CONTEXT_BLOCKS_JSON:\n{json.dumps(context, ensure_ascii=False, separators=(',', ':'))}\n"
        "为下面每个块各输出一个决策，严格按数组顺序：\n"
        f"DECIDE_BLOCKS_JSON:\n{json.dumps(decisions, ensure_ascii=False, separators=(',', ':'))}"
    )


def _prompt_token_bound(window: Mapping[str, Any]) -> int:
    # UTF-8 byte count is a conservative tokenizer-independent upper estimate;
    # include JSON IDs, instructions and message framing, not just source text.
    return len((_SYSTEM_PROMPT + _prompt_for_window(window)).encode("utf-8")) + 256


def plan_for_model(blocks: Sequence[Mapping[str, Any]], model: Mapping[str, Any]) -> tuple[list[dict], int, int]:
    context = model.get("context_window")
    context = context if isinstance(context, int) and context > 0 else None
    limit = model.get("output_limit")
    cap = min(MAX_OUTPUT_TOKENS, limit) if isinstance(limit, int) and limit > 0 else MAX_OUTPUT_TOKENS
    if context:
        cap = min(cap, context // 4)
    if cap < 256:
        raise WorkbenchError(WorkbenchCode.INVALID_INPUT, detail="默认模型输出预算不足，请调整模型配置")
    while True:
        windows = build_window_plan(blocks, context_window=context, max_tokens=cap)
        if not windows or len(windows) * 2 * cap <= TOTAL_OUTPUT_BUDGET:
            for window in windows:
                window["model_fingerprint"] = str(model.get("fingerprint") or "")
            return windows, cap, len(windows) * 2 * cap
        smaller = min(cap - 1, TOTAL_OUTPUT_BUDGET // (2 * len(windows)))
        if smaller < 256:
            raise WorkbenchError(WorkbenchCode.INVALID_INPUT, detail="课堂超出清洗预算，请拆分课堂")
        cap = smaller


def extraction_call_options(config: Any) -> dict:
    """Reserve the answer budget for bounded extraction on known connections.

    Do not guess reasoning parameters for custom gateways or change the user's
    chat defaults. An unknown connection keeps its configured behaviour.
    """
    from deeptutor.services.llm.reasoning_controls import controls_for

    controls = controls_for(
        getattr(config, "provider_name", None) or getattr(config, "binding", None),
        getattr(config, "model", None),
        base_url=getattr(config, "base_url", None),
    )
    if controls.supported and controls.can_disable is True:
        return {"reasoning_effort": "none"}
    return {}


async def _request_window(window: Mapping[str, Any], *, max_tokens: int) -> list[dict]:
    from deeptutor.services.llm.config import get_llm_config
    from deeptutor.services.llm.factory import complete_response
    from deeptutor.subjects.generation import validate_subject_response

    config = get_llm_config()
    expected_model = str(window.get("model_fingerprint") or "")
    if expected_model and expected_model != str(model_identity().get("fingerprint") or ""):
        raise WorkbenchError(WorkbenchCode.DEPENDENCY_UNAVAILABLE, detail="默认模型配置已变化，请重新创建任务")
    model = str(getattr(config, "model", "") or "")
    if not model:
        raise WorkbenchError(WorkbenchCode.DEPENDENCY_UNAVAILABLE, detail="未配置默认模型")
    limit = getattr(config, "max_output_tokens", None) or getattr(config, "max_tokens", None)
    context = getattr(config, "context_window", None)
    if (limit and max_tokens > limit) or (context and _prompt_token_bound(window) + max_tokens > context):
        raise WorkbenchError(WorkbenchCode.INVALID_INPUT, detail="模型预算已变化，请重新创建清洗任务")
    response = await asyncio.wait_for(
        complete_response(
            prompt=_prompt_for_window(window),
            system_prompt=_SYSTEM_PROMPT,
            model=model,
            api_key=str(getattr(config, "api_key", "") or ""),
            base_url=str(getattr(config, "base_url", "") or ""),
            max_tokens=max_tokens,
            # This worker already owns its single retry and total budget.
            max_retries=0,
            **extraction_call_options(config),
        ),
        timeout=REQUEST_TIMEOUT_SECONDS,
    )
    raw = validate_subject_response(response, max_tokens=max_tokens)
    return parse_decision_output(raw, window["decisions"])


async def _request_with_retry(window: Mapping[str, Any], *, max_tokens: int) -> list[dict]:
    """At most two attempts per window; cancellation waits for the call to exit."""
    last: BaseException | None = None
    for attempt in range(2):
        _record_call("attempts")
        task = asyncio.create_task(_request_window(window, max_tokens=max_tokens))
        try:
            decisions = await asyncio.shield(task)
            _record_call("successes")
            return decisions
        except asyncio.CancelledError:
            # Never release the worker/lease while the provider coroutine may
            # still publish or consume a response.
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
            _record_call("failures")
            if attempt == 0:
                continue
            break
    assert last is not None
    raise last


# ---------------------------------------------------------------------------
# Persistent worker
# ---------------------------------------------------------------------------
_CANCELS: dict[str, threading.Event] = {}
_CANCELS_LOCK = threading.Lock()
_TASKS: set[asyncio.Task] = set()


def _event(subject_id: str, job_id: str) -> threading.Event:
    key = f"{subject_id}:{job_id}"
    with _CANCELS_LOCK:
        event = _CANCELS.get(key)
        if event is None:
            event = threading.Event()
            _CANCELS[key] = event
        return event


def cancel_event_for_tests(subject_id: str, job_id: str) -> threading.Event:
    return _event(subject_id, job_id)


def _cleanup_event(subject_id: str, job_id: str) -> None:
    with _CANCELS_LOCK:
        _CANCELS.pop(f"{subject_id}:{job_id}", None)


def _cache_root(subject_id: str, raw_revision: str, plan_digest: str) -> Path:
    root = store_subject_dir(subject_id)
    return json_store.confined(
        root, root / lectures.WORK_DIR / raw_revision / plan_digest
    )


def store_subject_dir(subject_id: str) -> Path:
    from deeptutor.subjects import store

    return store.subject_dir(subject_id)


def _cache_path(subject_id: str, raw_revision: str, plan_digest: str, window_index: int) -> Path:
    root = _cache_root(subject_id, raw_revision, plan_digest)
    return json_store.confined(root, root / f"window-{window_index:03d}.json")


def _read_cached_decisions(
    subject_id: str,
    raw_revision: str,
    plan_digest: str,
    window_index: int,
    expected_blocks: Sequence[Mapping[str, Any]],
    fingerprint: str,
) -> list[dict] | None:
    path = _cache_path(subject_id, raw_revision, plan_digest, window_index)
    if not path.is_file() or path.is_symlink():
        return None
    try:
        payload = json_store._strict_loads(path.read_text(encoding="utf-8"), source=path)
    except Exception:
        return None
    if not isinstance(payload, dict) or payload.get("model_fingerprint") != fingerprint:
        return None
    try:
        return validate_decision_payload({"decisions": payload.get("decisions")}, expected_blocks)
    except CleanDecisionError:
        return None


def _write_cached_decisions(
    subject_id: str,
    raw_revision: str,
    plan_digest: str,
    window_index: int,
    decisions: Sequence[Mapping[str, Any]],
    fingerprint: str,
) -> None:
    path = _cache_path(subject_id, raw_revision, plan_digest, window_index)
    json_store.make_directory(path.parent)
    json_store.atomic_write_object(
        path,
        {
            "schema_version": WINDOW_CACHE_VERSION,
            "model_fingerprint": fingerprint,
            "decisions": [dict(row) for row in decisions],
        },
    )


def _budget_for_windows(count: int) -> tuple[int, int]:
    """Per-attempt output cap and the worst-case total across one retry.

    A window is allowed at most two attempts (the single permitted retry), so
    the total budget is reserved for both attempts up front. This keeps the
    whole job within C14's 262144-token output ceiling even when every first
    attempt is malformed.
    """
    if count <= 0:
        return 0, 0
    per = TOTAL_OUTPUT_BUDGET // (count * 2)
    per = max(1024, min(MAX_OUTPUT_TOKENS, per))
    return per, count * 2 * per


def _job_metadata(subject_id: str, lecture_id: str, raw_revision: str, raw_sha: str, model: Mapping[str, Any], windows: Sequence[Mapping[str, Any]], plan_digest: str, per_window: int, budget: int) -> dict:
    return {
        "lecture_id": lecture_id,
        "raw_revision": raw_revision,
        "raw_sha256": raw_sha,
        "model": str(model.get("model") or ""),
        "model_provider": str(model.get("provider") or ""),
        "model_fingerprint": str(model.get("fingerprint") or ""),
        "context_window": model.get("context_window"),
        "output_limit": model.get("output_limit"),
        "plan_digest": plan_digest,
        "window_count": len(windows),
        "max_tokens_per_window": per_window,
        "output_token_budget": budget,
    }


def _validate_job_context(subject_id: str, job: Mapping[str, Any]) -> tuple[dict, str, list[dict], list[dict]]:
    metadata = job.get("metadata") if isinstance(job.get("metadata"), dict) else {}
    lecture_id = str(metadata.get("lecture_id") or "")
    raw_revision = str(metadata.get("raw_revision") or "")
    if not lecture_id or not raw_revision:
        raise WorkbenchError(WorkbenchCode.SOURCE_UNAVAILABLE, detail="清洗任务缺少课堂来源")
    detail = lectures.get_lecture_detail(subject_id, lecture_id)
    if detail["lecture"]["raw_revision"] != raw_revision:
        raise WorkbenchError(WorkbenchCode.SOURCE_CHANGED)
    text = lectures.read_raw(subject_id, {"raw_path": _record_raw_path(subject_id, lecture_id), "raw_sha256": detail["lecture"]["raw_sha256"]})
    blocks = build_blocks(text, raw_revision)
    windows = build_window_plan(blocks)
    return metadata, text, blocks, windows


def _record_raw_path(subject_id: str, lecture_id: str) -> str:
    state = lectures._read_state(subject_id)
    if state is None:
        raise WorkbenchError(WorkbenchCode.LECTURE_NOT_FOUND)
    row = next((item for item in state["lectures"] if item.get("lecture_id") == lecture_id), None)
    if row is None:
        raise WorkbenchError(WorkbenchCode.LECTURE_NOT_FOUND)
    return str(row.get("raw_path") or "")


def _finish(
    subject_id: str,
    job_id: str,
    *,
    status: str,
    phase: str,
    coverage: Mapping[str, Any] | None = None,
    error_code: str | None = None,
    error_message: str | None = None,
    processed: int | None = None,
) -> None:
    workbench_jobs.complete_job(
        subject_id,
        job_id,
        status=status,
        phase=phase,
        coverage=coverage,
        error_code=error_code,
        error_message=error_message,
        retryable=status in ("failed", "interrupted", "cancelled"),
        processed=processed,
    )


def _safe_failure(exc: BaseException) -> tuple[str, str]:
    from deeptutor.services.llm.exceptions import LLMEmptyResponseError, LLMReasoningBudgetExhausted
    from deeptutor.subjects.errors import SubjectOutputTruncated
    from deeptutor.subjects.model_output import ModelOutputError

    if isinstance(exc, WorkbenchError):
        code = exc.code.value
        message = exc.spec.message
        if code in ("invalid_model_output", "output_truncated", "empty_model_output"):
            return f"workbench_{code}", message
        if code in ("provider_unavailable", "dependency_unavailable"):
            return f"workbench_{code}", message
        if code == "source_changed":
            return "workbench_source_changed", "课堂原文已变化，未发布清洗稿。"
        return "workbench_storage_error", "授课内容整理失败，请重试。"
    if isinstance(exc, CleanDecisionError):
        return "workbench_invalid_model_output", "模型输出未通过严格块决策校验，请重试。"
    if isinstance(exc, SubjectOutputTruncated):
        return "workbench_output_truncated", "模型未能在单次输出限额内完成片段分类，未发布整理稿。已完成片段保留，请重试；反复失败时可换用其他模型。"
    if isinstance(exc, LLMReasoningBudgetExhausted):
        return "workbench_output_truncated", "模型在推理过程中耗尽单次输出限额，未生成片段分类。已完成片段保留，请关闭该模型的深度思考或换用其他模型后重试。"
    if isinstance(exc, LLMEmptyResponseError):
        return "workbench_empty_model_output", "模型返回空内容，未发布清洗稿。"
    if isinstance(exc, ModelOutputError):
        return "workbench_invalid_model_output", "模型输出不是完整 JSON，请重试。"
    return "workbench_provider_unavailable", "清洗模型暂时不可用，请重试。"


def _warnings(blocks: Sequence[Mapping[str, Any]], decisions: Sequence[Mapping[str, Any]]) -> list[str]:
    review = sum(1 for row in decisions if row["decision"] == "review")
    dropped = sum(1 for row in decisions if row["decision"] == "drop")
    kept = sum(1 for row in decisions if row["decision"] == "keep")
    out = ["没有声纹/说话人分离；说话人标记只是模型建议，未验证。"]
    if review:
        out.append(f"有 {review} 个待确认片段，默认不会自动导入。")
    if dropped:
        out.append(f"已剔除 {dropped} 个片段，可在预览中查看被剔除原文。")
    if not kept:
        out.append("未检测到明确的授课内容，不会创建空讲义。")
    return out


def _decisions_from_windows(
    blocks: Sequence[Mapping[str, Any]],
    windows: Sequence[Mapping[str, Any]],
    completed: Mapping[int, Sequence[Mapping[str, Any]]],
) -> list[dict]:
    by_id = {block["id"]: block for block in blocks}
    rows: list[dict] = []
    order = {block["id"]: index for index, block in enumerate(blocks)}
    for window in windows:
        for decision in completed.get(int(window["index"]), []):
            block_id = decision["block_id"]
            if block_id not in by_id:
                raise CleanDecisionError("window decision references a foreign block")
            rows.append(
                {
                    "id": block_id,
                    "text": by_id[block_id]["text"],
                    "decision": decision["decision"],
                    "reason": decision["reason"],
                    "speaker_hint": decision["speaker_hint"],
                    "speaker_verified": False,
                }
            )
    rows.sort(key=lambda row: order[row["id"]])
    if [row["id"] for row in rows] != [block["id"] for block in blocks]:
        raise CleanDecisionError("windows do not cover all blocks exactly once")
    return rows


async def run_clean_job(subject_id: str, job_id: str) -> None:
    owned = asyncio.current_task()
    if owned is not None:
        _TASKS.add(owned)
    lease = None
    try:
        try:
            job = workbench_jobs.claim_job(subject_id, job_id)
        except WorkbenchError:
            existing = workbench_jobs.read_job(subject_id, job_id)
            if existing.get("status") == "cancelled":
                return
            if existing.get("status") == "queued":
                _finish(subject_id, job_id, status="failed", phase="llm_busy", error_code="workbench_job_busy", error_message="科目已有学习生成任务，请等待完成后重试。")
            return
        task_event = _event(subject_id, job_id)
        if job.get("status") == "cancelled":
            return
        try:
            lease = subject_operations.acquire_activity(subject_id, kind="lecture-clean")
        except Exception:
            _finish(
                subject_id,
                job_id,
                status="failed",
                phase="dependency_unavailable",
                error_code="workbench_dependency_unavailable",
                error_message="科目当前有独占操作，清洗任务未启动，请重试。",
            )
            return
        metadata = job.get("metadata") if isinstance(job.get("metadata"), dict) else {}
        lecture_id = str(metadata.get("lecture_id") or "")
        raw_revision = str(metadata.get("raw_revision") or "")
        raw_sha = str(metadata.get("raw_sha256") or "")
        fingerprint = str(metadata.get("model_fingerprint") or "")
        plan_digest = str(metadata.get("plan_digest") or "")
        per_window = int(metadata.get("max_tokens_per_window") or MAX_OUTPUT_TOKENS)
        detail = lectures.get_lecture_detail(subject_id, lecture_id)
        raw = lectures.read_raw(
            subject_id,
            {
                "raw_path": _record_raw_path(subject_id, lecture_id),
                "raw_sha256": detail["lecture"]["raw_sha256"],
            },
        )
        if hashlib.sha256(raw.encode()).hexdigest() != raw_sha:
            raise WorkbenchError(WorkbenchCode.SOURCE_CHANGED)
        blocks = build_blocks(raw, raw_revision)
        windows, planned_cap, _budget = plan_for_model(blocks, metadata)
        if planned_cap != per_window:
            raise WorkbenchError(WorkbenchCode.SOURCE_CHANGED)
        if window_plan_digest(raw_revision, windows, fingerprint, nonce=str(metadata.get("plan_nonce") or "")) != plan_digest:
            raise WorkbenchError(WorkbenchCode.SOURCE_CHANGED)
        completed: dict[int, list[dict]] = {}
        for window in windows:
            if str(model_identity().get("fingerprint") or "") != fingerprint:
                raise WorkbenchError(WorkbenchCode.DEPENDENCY_UNAVAILABLE, detail="默认模型配置已变化，请重新创建任务")
            if task_event.is_set() or workbench_jobs.read_job(subject_id, job_id).get("cancel_requested"):
                _finish(
                    subject_id,
                    job_id,
                    status="cancelled",
                    phase="cancelled",
                    coverage=coverage_for_windows(blocks, windows, completed, cancelled=True),
                    processed=len(completed),
                )
                return
            index = int(window["index"])
            workbench_jobs.update_job(
                subject_id,
                job_id,
                mutate=lambda record: {
                    **record,
                    "phase": "cleaning",
                    "progress": {**record.get("progress", {}), "processed": index},
                    "coverage": coverage_for_windows(blocks, windows, completed),
                },
            )
            cached = _read_cached_decisions(
                subject_id, raw_revision, plan_digest, index, window["decisions"], fingerprint
            )
            if cached is None:
                try:
                    cached = await _request_with_retry(window, max_tokens=per_window)
                except Exception:
                    workbench_jobs.update_job(subject_id, job_id, mutate=lambda record: {
                        **record, "coverage": coverage_for_windows(blocks, windows, completed, failed_window=index)
                    })
                    raise
                try:
                    _write_cached_decisions(
                        subject_id, raw_revision, plan_digest, index, cached, fingerprint
                    )
                except Exception:
                    logger.warning("Could not cache validated clean window", exc_info=True)
            completed[index] = cached
            _record_call("windows")
        current_record = workbench_jobs.read_job(subject_id, job_id)
        latest = lectures.latest_clean_job(subject_id, lecture_id, raw_revision)
        if latest is not None and latest.get("job_id") != job_id:
            # A newer attempt owns this raw revision; this late worker must not
            # overwrite its preview even if its own model calls finished.
            _finish(
                subject_id,
                job_id,
                status="cancelled" if current_record.get("cancel_requested") or task_event.is_set() else "interrupted",
                phase="cancelled" if current_record.get("cancel_requested") or task_event.is_set() else "interrupted",
                coverage=coverage_for_windows(blocks, windows, completed, cancelled=True),
                processed=len(completed),
            )
            return
        if task_event.is_set() or current_record.get("cancel_requested"):
            _finish(
                subject_id,
                job_id,
                status="cancelled",
                phase="cancelled",
                coverage=coverage_for_windows(blocks, windows, completed, cancelled=True),
                processed=len(completed),
            )
            return
        if str(model_identity().get("fingerprint") or "") != fingerprint:
            raise WorkbenchError(WorkbenchCode.DEPENDENCY_UNAVAILABLE)
        decisions = _decisions_from_windows(blocks, windows, completed)
        selected = [row["id"] for row in decisions if row["decision"] == "keep"]
        coverage = coverage_view(
            total=len(blocks),
            successful=len(blocks),
            failed=0,
            unprocessed=0,
            processed=len(blocks),
            state="complete",
        )
        if blocks:
            lectures.save_clean_preview(
                subject_id,
                lecture_id,
                raw_revision=raw_revision,
                blocks=decisions,
                selected_block_ids=selected,
                coverage=coverage,
                warnings=_warnings(blocks, decisions),
            )
        else:
            # A silent/empty transcript is a complete analysis with no teaching
            # content. No model is called and no material is published.
            lectures.save_clean_preview(
                subject_id,
                lecture_id,
                raw_revision=raw_revision,
                blocks=[],
                selected_block_ids=[],
                coverage=coverage,
                warnings=["未检测到任何课堂内容，不会创建空讲义。"],
            )
        _finish(
            subject_id,
            job_id,
            status="completed",
            phase="completed",
            coverage=coverage,
            processed=len(windows),
        )
    except asyncio.CancelledError:
        try:
            record = workbench_jobs.read_job(subject_id, job_id)
            metadata = record.get("metadata") if isinstance(record.get("metadata"), dict) else {}
            _finish(
                subject_id,
                job_id,
                status="interrupted",
                phase="interrupted",
                error_code="workbench_dependency_unavailable",
                error_message="服务关闭，清洗任务已中断，请重试。",
                coverage=record.get("coverage"),
            )
        except Exception:
            pass
        raise
    except BaseException as exc:
        logger.warning("Lecture clean job failed: %s", type(exc).__name__)
        code, message = _safe_failure(exc)
        try:
            record = workbench_jobs.read_job(subject_id, job_id)
            coverage = record.get("coverage")
            _finish(
                subject_id,
                job_id,
                status="failed",
                phase="failed",
                error_code=code,
                error_message=message,
                coverage=coverage if isinstance(coverage, dict) else None,
            )
        except Exception:
            logger.warning("Could not persist clean failure", exc_info=True)
    finally:
        if lease is not None:
            lease.release()
        if owned is not None:
            _TASKS.discard(owned)
        _cleanup_event(subject_id, job_id)


def start_clean_worker(background_tasks: Any, subject_id: str, job_id: str) -> None:
    background_tasks.add_task(run_clean_job, subject_id, job_id)


def _schedule(background_tasks: Any, subject_id: str, job_id: str) -> None:
    start_clean_worker(background_tasks, subject_id, job_id)


def _create_or_reuse(
    subject_id: str,
    *,
    lecture_id: str,
    raw_revision: str,
    expected_revision: str,
    request_id: str,
    request_digest: str,
    background_tasks: Any,
    attempt: int = 1,
    retry_of: str | None = None,
    stage: str = "clean",
    force: bool = False,
    plan_nonce: str = "",
) -> dict:
    detail = lectures.get_lecture_detail(subject_id, lecture_id)
    if detail["lecture"]["raw_revision"] != raw_revision:
        raise WorkbenchError(WorkbenchCode.REVISION_CONFLICT)
    # A completed preview for this exact raw is an idempotent result even though
    # creating it advanced the lecture revision; re-running must not spend model
    # tokens merely because the client still holds the pre-clean revision.
    current_clean = detail["lecture"].get("clean_revision")
    if not force and current_clean and detail["clean"] and detail["clean"].get("raw_revision") == raw_revision:
        existing = lectures.latest_clean_job(subject_id, lecture_id, raw_revision)
        if existing and existing.get("status") == "completed":
            return {
                "job": job_view(existing),
                "duplicate": True,
                "clean_revision": current_clean,
                "window_count": 0,
            }
    if expected_revision != detail["lecture"]["revision"]:
        raise WorkbenchError(WorkbenchCode.REVISION_CONFLICT)
    raw = lectures.read_raw(
        subject_id,
        {"raw_path": _record_raw_path(subject_id, lecture_id), "raw_sha256": detail["lecture"]["raw_sha256"]},
    )
    raw_sha = hashlib.sha256(raw.encode()).hexdigest()
    blocks = build_blocks(raw, raw_revision)
    model = model_identity()
    windows, per_window, budget = plan_for_model(blocks, model)
    fingerprint = str(model.get("fingerprint") or "")
    if force:
        import uuid
        plan_nonce = uuid.uuid4().hex
    plan_digest = window_plan_digest(raw_revision, windows, fingerprint, nonce=plan_nonce)
    active = workbench_jobs.active_llm_job(subject_id)
    if active is not None:
        if (
            active.get("kind") == "lecture_clean"
            and (active.get("metadata") or {}).get("lecture_id") == lecture_id
            and (active.get("metadata") or {}).get("raw_revision") == raw_revision
        ):
            return {
                "job": job_view(active),
                "duplicate": True,
                "clean_revision": None,
                "window_count": len(windows),
            }
        raise WorkbenchError(WorkbenchCode.JOB_BUSY)
    coverage = coverage_view(total=len(blocks), state="not_started")
    metadata = _job_metadata(subject_id, lecture_id, raw_revision, raw_sha, model, windows, plan_digest, per_window, budget)
    metadata["plan_nonce"] = plan_nonce
    result = workbench_jobs.create_job(
        subject_id,
        kind="lecture_clean",
        kb_name="",
        source_revision=raw_revision,
        source_set=[],
        task_id="",
        materials_dir="",
        expected_source_fingerprint=raw_sha,
        request_id=request_id,
        request_digest=request_digest,
        attempt=attempt,
        retry_of=retry_of,
        phase="queued",
        progress_total=len(windows),
        progress_unit="windows",
        coverage=coverage,
        metadata=metadata,
        exclusive_key="llm_derived",
    )
    if result.get("duplicate"):
        return {**result, "clean_revision": None, "window_count": len(windows)}
    job_id = str(result["job"]["job_id"])
    try:
        _schedule(background_tasks, subject_id, job_id)
    except BaseException as exc:
        try:
            workbench_jobs.complete_job(
                subject_id,
                job_id,
                status="failed",
                phase="scheduler_failed",
                error_code="workbench_storage_error",
                error_message="清洗任务未能启动，请重试。",
            )
        except Exception:
            pass
        raise WorkbenchError(WorkbenchCode.STORAGE_ERROR, cause=exc) from exc
    return {**result, "clean_revision": None, "window_count": len(windows)}


def create_clean_job(
    subject_id: str,
    *,
    lecture_id: str,
    raw_revision: str,
    expected_revision: str,
    request_id: str,
    background_tasks: Any,
    force: bool = False,
) -> dict:
    require_uuid4(request_id)
    require_revision(expected_revision)
    state = lectures._read_state(subject_id)
    if state is None:
        raise WorkbenchError(WorkbenchCode.LECTURE_NOT_FOUND)
    record = next((row for row in state["lectures"] if row.get("lecture_id") == lecture_id), None)
    if record is None:
        raise WorkbenchError(WorkbenchCode.LECTURE_NOT_FOUND)
    digest = material_catalog.request_digest(
        "lecture_clean",
        {
            "lecture_id": lecture_id,
            "raw_revision": raw_revision,
            "expected_revision": expected_revision,
            "force": force,
        },
    )
    prior = workbench_jobs.lookup_result(subject_id, request_id, digest)
    if prior is not None:
        return {"job": prior, "duplicate": True, "clean_revision": None, "window_count": 0}
    lease = subject_operations.acquire_activity(subject_id, kind="lecture-clean-enqueue")
    try:
        result = _create_or_reuse(
            subject_id,
            lecture_id=lecture_id,
            raw_revision=raw_revision,
            expected_revision=expected_revision,
            request_id=request_id,
            request_digest=digest,
            background_tasks=background_tasks,
            force=force,
        )
        workbench_jobs.remember_result(subject_id, request_id, digest, result["job"])
        return result
    finally:
        lease.release()


def retry_clean_job(
    subject_id: str,
    failed_job_id: str,
    *,
    request_id: str,
    request_digest: str,
    background_tasks: Any,
) -> dict:
    failed = workbench_jobs.read_job(subject_id, failed_job_id)
    if failed.get("kind") != "lecture_clean":
        raise WorkbenchError(WorkbenchCode.JOB_NOT_FOUND)
    if failed.get("status") not in ("failed", "interrupted", "cancelled"):
        raise WorkbenchError(WorkbenchCode.INVALID_INPUT, detail="job is not retryable")
    metadata = failed.get("metadata") if isinstance(failed.get("metadata"), dict) else {}
    lecture_id = str(metadata.get("lecture_id") or "")
    raw_revision = str(metadata.get("raw_revision") or "")
    state = lectures._read_state(subject_id)
    if state is None:
        raise WorkbenchError(WorkbenchCode.LECTURE_NOT_FOUND)
    row = next((item for item in state["lectures"] if item.get("lecture_id") == lecture_id), None)
    if row is None or row.get("raw_revision") != raw_revision:
        raise WorkbenchError(WorkbenchCode.SOURCE_CHANGED, detail="课堂原文已变化，请重新清洗")
    digest = material_catalog.request_digest("lecture_clean_retry", {"failed_job_id": failed_job_id})
    if digest != request_digest:
        raise WorkbenchError(WorkbenchCode.INVALID_INPUT)
    prior = workbench_jobs.lookup_result(subject_id, request_id, digest)
    if prior is not None:
        return {"job": prior, "duplicate": True, "clean_revision": None, "window_count": 0}
    lease = subject_operations.acquire_activity(subject_id, kind="lecture-clean-enqueue")
    try:
        result = _create_or_reuse(
            subject_id,
            lecture_id=lecture_id,
            raw_revision=raw_revision,
            expected_revision=str(row["revision"]),
            request_id=request_id,
            request_digest=digest,
            background_tasks=background_tasks,
            attempt=int(failed.get("attempt") or 1) + 1,
            retry_of=failed_job_id,
            stage="retry",
            plan_nonce=str(metadata.get("plan_nonce") or ""),
        )
        workbench_jobs.remember_result(subject_id, request_id, digest, result["job"])
        return result
    finally:
        lease.release()


async def shutdown_clean_workers() -> int:
    tasks = [task for task in _TASKS if task is not asyncio.current_task() and not task.done()]
    for task in tasks:
        task.cancel()
    if tasks:
        await asyncio.gather(*tasks, return_exceptions=True)
    return len(tasks)


__all__ = [
    "CleanDecisionError",
    "MAX_CONTEXT_CHARS",
    "MAX_DECISIONS_PER_WINDOW",
    "MAX_OUTPUT_TOKENS",
    "MAX_WINDOWS",
    "MAX_WINDOW_CHARS",
    "TOTAL_OUTPUT_BUDGET",
    "build_blocks",
    "build_window_plan",
    "call_stats",
    "cancel_event_for_tests",
    "coverage_for_windows",
    "create_clean_job",
    "parse_decision_output",
    "reset_call_stats_for_tests",
    "retry_clean_job",
    "run_clean_job",
    "shutdown_clean_workers",
    "start_clean_worker",
    "validate_decision_payload",
    "window_plan_digest",
]
