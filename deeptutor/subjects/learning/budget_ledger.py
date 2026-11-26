"""C07 atomic budget reservations and real usage ledger for SL-03.

One JSON ledger per durable job.  Every mutation is a locked read-modify-write
under the subject's trusted data root.  A reservation is created before a
request can be sent; :meth:`BudgetLedger.mark_sent` is the pre-wire marker.  A
sent but unsettled attempt is never assumed free: reconciliation converts it to
``unknown`` and leaves its actual token fields ``null``.

This is deliberately not a pricing system.  It records what the provider or a
local fixture reports, distinguishes reserved from actual values, and never
turns a missing usage field into zero.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import hashlib
import json
import math
from pathlib import Path
import re
from typing import Any, Mapping, Sequence
import uuid

from deeptutor.subjects import json_store, store
from deeptutor.subjects.learning import contracts

SCHEMA_VERSION = 1
LEDGER_VERSION = "sl03-budget-ledger-v2"
LEDGER_COMPAT_VERSIONS = frozenset({"sl03-budget-ledger-v1", LEDGER_VERSION})
LEDGER_DIR = "learning_work/budget_ledgers"
SEGMENT_ATTEMPTS = 128
MAX_TEXT = 256
DEFAULT_LEARNING_CALLS = 128
DEFAULT_LEARNING_INPUT_TOKENS = 8_000_000
DEFAULT_LEARNING_OUTPUT_TOKENS = 524_288
DEFAULT_LEARNING_SINGLE_OUTPUT = 4096
DEFAULT_LEARNING_CONCURRENCY = 2
DEFAULT_LEARNING_DEADLINE_SECONDS = 86_400
DEFAULT_RETRIEVAL_CALLS = 256
DEFAULT_RETRIEVAL_INPUT_TOKENS = 16_000_000
DEFAULT_RETRIEVAL_OUTPUT_TOKENS = 1_048_576
DEFAULT_RETRIEVAL_SINGLE_OUTPUT = 16_384
DEFAULT_RETRIEVAL_CONCURRENCY = 1
DEFAULT_RETRIEVAL_DEADLINE_SECONDS = 86_400
_ID_RE = re.compile(r"^att_[A-Za-z0-9_-]{8,80}$")
_LEDGER_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,159}$")
_ACTIVE = {"reserved", "sent"}
_SETTLED = {"succeeded", "failed", "cancelled", "unknown"}


class BudgetError(RuntimeError):
    """Typed, path-free budget rejection or storage failure."""

    def __init__(self, code: str, message: str) -> None:
        self.code = str(code)
        self.message = str(message)
        super().__init__(self.message)

    def public(self) -> dict[str, str]:
        return {"code": self.code, "message": self.message}


def utc_now() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def _parse_time(value: str) -> datetime:
    text = str(value)
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    parsed = datetime.fromisoformat(text)
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def _iso(value: datetime) -> str:
    return value.astimezone(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def _default_v2(
    *,
    mode: str,
    calls: int,
    input_tokens: int,
    output_tokens: int,
    single_output: int,
    concurrency: int,
    deadline_at: str | None,
) -> dict[str, Any]:
    return {
        "version": 2,
        "mode": mode,
        "max_wire_calls": calls if mode == "limited" else None,
        "max_input_tokens": input_tokens if mode == "limited" else None,
        "max_output_tokens": output_tokens if mode == "limited" else None,
        "max_single_output": int(single_output),
        "max_concurrency": int(concurrency),
        "deadline_at": deadline_at,
    }


def normalize_budget(
    value: Mapping[str, Any] | None,
    *,
    now: datetime | None = None,
    default_calls: int = DEFAULT_LEARNING_CALLS,
    default_input_tokens: int = DEFAULT_LEARNING_INPUT_TOKENS,
    default_output_tokens: int = DEFAULT_LEARNING_OUTPUT_TOKENS,
    default_single_output: int = DEFAULT_LEARNING_SINGLE_OUTPUT,
    default_concurrency: int = DEFAULT_LEARNING_CONCURRENCY,
    default_deadline_seconds: int = DEFAULT_LEARNING_DEADLINE_SECONDS,
    enforce_finite: bool = False,
) -> dict[str, Any]:
    """Validate a V2 budget or preserve a legacy V1 explicit authorization.

    ``value=None`` yields a new V2 limited snapshot. An explicit mapping with
    no ``version`` remains the historical V1 shape and keeps its original caps
    and two-hour deadline meaning. V2 unlimited is represented by null
    cumulative limits; it is never coerced back to a finite integer.
    """
    now = now or datetime.now(timezone.utc)
    if value is not None and not isinstance(value, Mapping):
        raise BudgetError("invalid_budget", "预算必须是对象")
    raw = dict(value or {})
    deadline_seconds = raw.pop("deadline_seconds", None)
    if deadline_seconds is not None:
        if (
            isinstance(deadline_seconds, bool)
            or not isinstance(deadline_seconds, int)
            or deadline_seconds <= 0
            or deadline_seconds > contracts.MAX_SAFE_INTEGER
        ):
            raise BudgetError("invalid_budget", "相对期限必须是正整数秒")
        if "deadline_at" not in raw:
            try:
                raw["deadline_at"] = _iso(now + timedelta(seconds=deadline_seconds))
            except (OverflowError, ValueError) as exc:
                raise BudgetError("invalid_budget", "任务期限超出可表示范围") from exc
    if value is None or "version" in raw:
        version = raw.get("version", 2)
        if version not in (2,):
            raise BudgetError("invalid_budget", "预算版本不支持")
        mode = str(raw.get("mode") or "limited")
        if mode not in ("limited", "unlimited"):
            raise BudgetError("invalid_budget", "预算模式必须是 limited 或 unlimited")
        if raw.get("deadline_at") is None and mode == "limited" and deadline_seconds is None:
            raw["deadline_at"] = _iso(now + timedelta(seconds=default_deadline_seconds))
        if mode == "limited":
            for key, fallback in (
                ("max_wire_calls", default_calls),
                ("max_input_tokens", default_input_tokens),
                ("max_output_tokens", default_output_tokens),
            ):
                if key not in raw:
                    raw[key] = fallback
        else:
            for key in ("max_wire_calls", "max_input_tokens", "max_output_tokens"):
                if key not in raw:
                    raw[key] = None
        raw.setdefault("version", 2)
        raw.setdefault("mode", mode)
        raw.setdefault("max_single_output", default_single_output)
        raw.setdefault("max_concurrency", default_concurrency)
        raw.setdefault("deadline_at", None)
        try:
            normalized = contracts.validate_budget(raw)
        except Exception as exc:
            raise BudgetError("invalid_budget", "预算字段不合法") from exc
        if normalized["mode"] == "limited":
            if normalized["max_single_output"] > normalized["max_output_tokens"]:
                raise BudgetError("invalid_budget", "单次输出不能超过总输出预留")
        deadline_at = normalized.get("deadline_at")
        if deadline_at is not None:
            deadline = _parse_time(str(deadline_at))
            if deadline <= now:
                raise BudgetError("invalid_budget", "截止时间必须晚于当前时间")
        elif normalized["mode"] == "limited" and enforce_finite:
            raise BudgetError("invalid_budget", "有限预算必须设置截止时间")
        return normalized

    # Legacy V1 wire shape. Preserve its historical bounds and meaning.
    legacy = {
        "max_wire_calls": int(default_calls),
        "max_input_tokens": int(default_input_tokens),
        "max_output_tokens": int(default_output_tokens),
        "max_single_output": int(default_single_output),
        "max_concurrency": 1,
        "deadline_at": _iso(now + timedelta(hours=2)),
    }
    legacy.update(raw)
    if legacy.get("deadline_at") is None:
        legacy["deadline_at"] = _iso(now + timedelta(hours=2))
    try:
        normalized = contracts.validate_budget(legacy)
    except Exception as exc:
        raise BudgetError("invalid_budget", "预算字段不合法") from exc
    if normalized["max_wire_calls"] <= 0:
        raise BudgetError("invalid_budget", "最大调用数必须为正整数")
    if normalized["max_wire_calls"] > 256:
        raise BudgetError("invalid_budget", "单次最大调用数不能超过 256")
    if normalized["max_input_tokens"] <= 0 or normalized["max_output_tokens"] <= 0:
        raise BudgetError("invalid_budget", "输入/输出预留上限必须为正整数")
    if normalized["max_output_tokens"] > 1_048_576:
        raise BudgetError("invalid_budget", "输出预留上限过大")
    if normalized["max_single_output"] <= 0 or normalized["max_single_output"] > 16_384:
        raise BudgetError("invalid_budget", "单次输出上限不合法")
    if normalized["max_single_output"] > normalized["max_output_tokens"]:
        raise BudgetError("invalid_budget", "单次输出不能超过总输出预留")
    if normalized["max_concurrency"] < 1 or normalized["max_concurrency"] > 4:
        raise BudgetError("invalid_budget", "并发上限必须在 1..4")
    deadline = _parse_time(str(normalized["deadline_at"]))
    if deadline <= now:
        raise BudgetError("invalid_budget", "截止时间必须晚于当前时间")
    if deadline > now + timedelta(days=7):
        raise BudgetError("invalid_budget", "截止时间不能超过 7 天")
    return normalized


def _int_or_none(value: Any) -> int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int) and value >= 0:
        return value
    if isinstance(value, float) and math.isfinite(value) and value >= 0 and value.is_integer():
        return int(value)
    return None


def usage_from_response(response: Any) -> dict[str, Any]:
    """Extract only provider-reported usage, preserving unknown as null."""
    raw = getattr(response, "raw_response", None)
    raw_usage = raw.get("usage") if isinstance(raw, Mapping) else None
    if not isinstance(raw_usage, Mapping):
        candidate = getattr(response, "usage", None)
        fields_set = getattr(response, "model_fields_set", None)
        explicitly_reported = fields_set is None or "usage" in fields_set
        if isinstance(candidate, Mapping) and explicitly_reported and any(
            _int_or_none(candidate.get(key)) not in {None, 0}
            for key in ("prompt_tokens", "completion_tokens", "total_tokens", "input_tokens", "output_tokens")
        ):
            raw_usage = candidate
    if not isinstance(raw_usage, Mapping):
        return {
            "actual_input_tokens": None,
            "actual_output_tokens": None,
            "actual_reasoning_tokens": None,
            "actual_cached_input_tokens": None,
            "usage_source": "unavailable",
            "usage_complete": False,
            "reasoning_included_in_output": True,
        }
    prompt = _int_or_none(raw_usage.get("prompt_tokens", raw_usage.get("input_tokens")))
    completion = _int_or_none(raw_usage.get("completion_tokens", raw_usage.get("output_tokens")))
    reasoning = None
    details = raw_usage.get("completion_tokens_details")
    if isinstance(details, Mapping):
        reasoning = _int_or_none(details.get("reasoning_tokens"))
    if reasoning is None:
        reasoning = _int_or_none(raw_usage.get("reasoning_tokens"))
    cached = None
    details = raw_usage.get("prompt_tokens_details")
    if isinstance(details, Mapping):
        cached = _int_or_none(details.get("cached_tokens"))
    if cached is None:
        cached = _int_or_none(raw_usage.get("prompt_cache_hit_tokens"))
    if cached is None:
        cached = _int_or_none(raw_usage.get("cache_read_input_tokens"))
    complete = prompt is not None and completion is not None
    known = prompt is not None or completion is not None or reasoning is not None or cached is not None
    return {
        "actual_input_tokens": prompt,
        "actual_output_tokens": completion,
        "actual_reasoning_tokens": reasoning,
        "actual_cached_input_tokens": cached,
        "usage_source": "provider_reported" if known else "unavailable",
        "usage_complete": complete,
        "reasoning_included_in_output": True,
    }


def _path(subject_id: str, ledger_id: str) -> Path:
    if _LEDGER_ID_RE.fullmatch(str(ledger_id)) is None:
        raise BudgetError("invalid_ledger", "预算账本 id 非法")
    root = store.subject_dir(subject_id)
    directory = json_store.confined(root, root / LEDGER_DIR)
    return json_store.confined(directory, directory / f"{ledger_id}.json")


def _directory(subject_id: str) -> Path:
    root = store.subject_dir(subject_id)
    directory = json_store.confined(root, root / LEDGER_DIR)
    json_store.make_directory(directory)
    return directory


def _empty_ledger(
    subject_id: str,
    ledger_id: str,
    budget: Mapping[str, Any],
    *,
    metadata: Mapping[str, Any] | None,
) -> dict[str, Any]:
    now = utc_now()
    return {
        "schema_version": SCHEMA_VERSION,
        "ledger_version": LEDGER_VERSION,
        "ledger_id": ledger_id,
        "subject_id": subject_id,
        "status": "active",
        "budget": dict(budget),
        "metadata": dict(metadata or {}),
        "attempts": [],
        "created_at": now,
        "updated_at": now,
        "stop_reason": None,
        "continued_from": None,
    }


def _validate(payload: Any) -> dict[str, Any]:
    if not isinstance(payload, dict):
        raise BudgetError("corrupt_ledger", "预算账本不是对象")
    if payload.get("schema_version") != SCHEMA_VERSION or payload.get("ledger_version") not in LEDGER_COMPAT_VERSIONS:
        raise BudgetError("corrupt_ledger", "预算账本版本不支持")
    if not isinstance(payload.get("attempts"), list):
        raise BudgetError("corrupt_ledger", "预算尝试记录非法")
    return payload


def _segments_dir(subject_id: str, ledger_id: str) -> Path:
    if _LEDGER_ID_RE.fullmatch(str(ledger_id)) is None:
        raise BudgetError("invalid_ledger", "预算账本 id 非法")
    root = store.subject_dir(subject_id)
    directory = json_store.confined(root, root / LEDGER_DIR)
    return json_store.confined(directory, directory / str(ledger_id) / "segments")


def _segment_digest(payload: Mapping[str, Any]) -> str:
    return hashlib.sha256(json.dumps(payload, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode()).hexdigest()


def _pending_path(path: Path) -> Path:
    return path.with_name("." + path.name + ".pending")


def _segment_payload(index: int, rows: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    return {"schema_version": SCHEMA_VERSION, "segment_index": index, "attempts": [dict(row) for row in rows]}


def _load_segments(subject_id: str, ledger_id: str, *, manifest=None, overrides=None) -> list[dict[str, Any]]:
    directory = _segments_dir(subject_id, ledger_id)
    overrides = overrides or {}
    entries = (manifest if manifest is not None else
               [{"name": path.name} for path in sorted(directory.glob("seg-*.json"))])
    attempts: list[dict[str, Any]] = []
    seen: set[str] = set()
    for index, entry in enumerate(entries):
        name = entry.get("name")
        if not isinstance(name, str) or re.fullmatch(r"seg-[0-9]{6,}\.json", name) is None:
            raise BudgetError("corrupt_ledger", "预算分段名称非法")
        if manifest is not None and name != f"seg-{index:06d}.json":
            raise BudgetError("corrupt_ledger", "预算分段顺序不完整")
        path = json_store.confined(directory, directory / name)
        try:
            payload = overrides.get(name)
            if payload is None:
                text = json_store._read_text(path)
                if text is None:
                    raise ValueError("missing segment")
                payload = json_store._strict_loads(text, source=path)
            if not isinstance(payload, dict) or not isinstance(payload.get("attempts"), list):
                raise ValueError("invalid segment")
            if manifest is not None and (entry.get("sha256") != _segment_digest(payload)
                                         or entry.get("count") != len(payload["attempts"])):
                raise ValueError("segment mismatch")
        except Exception as exc:
            raise BudgetError("corrupt_ledger", "预算分段无法验证") from exc
        for row in payload["attempts"]:
            if not isinstance(row, dict) or not isinstance(row.get("attempt_id"), str) or row["attempt_id"] in seen:
                raise BudgetError("corrupt_ledger", "预算分段尝试非法或重复")
            seen.add(row["attempt_id"])
            attempts.append(dict(row))
    return attempts


def _merge_segments(payload: dict[str, Any], segments: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    """Segment rows are authoritative for attempts they contain.

    Legacy heads can contain inline rows. New heads reference verified segments;
    a pending commit supplies both the intended head and updated segment rows.
    """
    by_id: dict[str, dict[str, Any]] = {}
    order: list[str] = []
    for row in payload.get("attempts") or []:
        if isinstance(row, dict) and isinstance(row.get("attempt_id"), str):
            by_id[row["attempt_id"]] = dict(row)
            order.append(row["attempt_id"])
    for row in segments:
        attempt_id = str(row["attempt_id"])
        if attempt_id not in by_id:
            order.append(attempt_id)
        by_id[attempt_id] = dict(row)
    payload["attempts"] = [by_id[attempt_id] for attempt_id in order if attempt_id in by_id]
    return payload


def _load(path: Path, *, subject_id: str | None = None, ledger_id: str | None = None) -> dict[str, Any] | None:
    pending_text = json_store._read_text(_pending_path(path))
    text = json_store._read_text(path)
    if text is None and pending_text is None:
        return None
    try:
        pending = json_store._strict_loads(pending_text, source=_pending_path(path)) if pending_text else None
        payload = _validate(pending["head"] if pending is not None else json_store._strict_loads(text, source=path))
        if pending is not None and not isinstance(pending.get("updates"), dict):
            raise ValueError("invalid pending transaction")
    except Exception as exc:
        raise BudgetError("corrupt_ledger", "预算账本无法读取") from exc
    if subject_id is not None and ledger_id is not None:
        payload = _merge_segments(payload, _load_segments(
            subject_id, ledger_id, manifest=payload.get("segment_manifest"),
            overrides=pending["updates"] if pending is not None else None))
    return payload


def _save(path: Path, payload: dict[str, Any]) -> None:
    json_store.make_directory(path.parent)
    json_store.atomic_write_object(path, payload)


def _commit(subject_id: str, ledger_id: str, path: Path, payload: dict[str, Any]) -> None:
    """Commit affected segments and head metadata using a recoverable intent.

    The durable intent is the commit point. Readers apply any pending intent
    in memory, so a failed head write cannot reopen a cancelled ledger.
    """
    directory = _segments_dir(subject_id, ledger_id)
    json_store.make_directory(directory)
    manifest = []
    updates = {}
    attempts = payload["attempts"]
    for offset in range(0, len(attempts), SEGMENT_ATTEMPTS):
        index = offset // SEGMENT_ATTEMPTS
        name = f"seg-{index:06d}.json"
        segment = _segment_payload(index, attempts[offset:offset + SEGMENT_ATTEMPTS])
        digest = _segment_digest(segment)
        manifest.append({"name": name, "count": len(segment["attempts"]), "sha256": digest})
        target = json_store.confined(directory, directory / name)
        previous = json_store._read_text(target)
        if previous is None or json_store._strict_loads(previous, source=target) != segment:
            updates[name] = segment
    head = {**payload, "segment_manifest": manifest,
            "attempts": attempts if len(attempts) <= SEGMENT_ATTEMPTS else []}
    json_store.atomic_write_object(_pending_path(path), {"head": head, "updates": updates})
    for name, segment in updates.items():
        json_store.atomic_write_object(json_store.confined(directory, directory / name), segment)
    _save(path, head)
    _pending_path(path).unlink(missing_ok=True)


def _attempt_public(row: Mapping[str, Any]) -> dict[str, Any]:
    reasoning_in_output = bool(row.get("reasoning_included_in_output", True))
    return {
        "attempt_id": str(row.get("attempt_id") or ""),
        "provider_profile_id": str(row.get("provider_profile_id") or ""),
        "model_id": str(row.get("model_id") or ""),
        "status": str(row.get("status") or "unknown"),
        "reserved_input_tokens": int(row.get("reserved_input_tokens") or 0),
        "reserved_output_tokens": int(row.get("reserved_output_tokens") or 0),
        "actual_input_tokens": row.get("actual_input_tokens"),
        "actual_output_tokens": row.get("actual_output_tokens"),
        "actual_reasoning_tokens": row.get("actual_reasoning_tokens"),
        "actual_cached_input_tokens": row.get("actual_cached_input_tokens"),
        "reasoning_included_in_output": reasoning_in_output,
        "usage_source": str(row.get("usage_source") or "unavailable"),
        "usage_complete": bool(row.get("usage_complete", False)),
        "units": int(row.get("units") or 1),
        "cache_reused": bool(row.get("cache_reused")),
        "diagnostic_code": row.get("diagnostic_code"),
        "created_at": str(row.get("created_at") or ""),
        "sent_at": row.get("sent_at"),
        "settled_at": row.get("settled_at"),
        "released": bool(row.get("released")),
    }


def _summarize(payload: Mapping[str, Any]) -> dict[str, Any]:
    budget = dict(payload.get("budget") or {})
    attempts = [row for row in payload.get("attempts") or [] if isinstance(row, Mapping)]
    public_rows = [_attempt_public(row) for row in attempts]
    released = {row["attempt_id"] for row in public_rows if row.get("released")}
    reserved_input = sum(row["reserved_input_tokens"] for row in public_rows if row["attempt_id"] not in released)
    reserved_output = sum(row["reserved_output_tokens"] for row in public_rows if row["attempt_id"] not in released)
    wire_calls = sum(
        1
        for row in public_rows
        if row["status"] in {"sent", "succeeded", "failed", "unknown"}
        and not row.get("released")
    )
    active = [
        row for row in public_rows
        if row["status"] in _ACTIVE and not row.get("released")
    ]
    unsent = sum(1 for row in active if row["status"] == "reserved")
    known_input = sum(row["actual_input_tokens"] for row in public_rows if isinstance(row.get("actual_input_tokens"), int))
    known_output = sum(row["actual_output_tokens"] for row in public_rows if isinstance(row.get("actual_output_tokens"), int))
    known_reasoning = sum(row["actual_reasoning_tokens"] for row in public_rows if isinstance(row.get("actual_reasoning_tokens"), int))
    know_input = any(isinstance(row.get("actual_input_tokens"), int) for row in public_rows)
    know_output = any(isinstance(row.get("actual_output_tokens"), int) for row in public_rows)
    know_reasoning = any(isinstance(row.get("actual_reasoning_tokens"), int) for row in public_rows)
    unknown_attempts = sum(1 for row in public_rows if row["status"] == "unknown")
    missing_usage = sum(
        1
        for row in public_rows
        if row["status"] in {"succeeded", "failed"} and (
            row["usage_source"] == "unavailable"
            or row["actual_input_tokens"] is None
            or row["actual_output_tokens"] is None
        )
    )
    settled_rows = [
        row for row in public_rows if row["status"] in {"succeeded", "failed"}
    ]
    complete = bool(settled_rows) and all(
        row["usage_source"] != "unavailable"
        and row["actual_input_tokens"] is not None
        and row["actual_output_tokens"] is not None
        for row in settled_rows
    ) and unknown_attempts == 0 and not active
    def remaining(key: str, used: int) -> int | None:
        limit = budget.get(key)
        if limit is None:
            return None
        return max(0, int(limit) - used)

    return {
        "status": str(payload.get("status") or "active"),
        "budget": budget,
        "attempts": public_rows,
        "attempt_count": len(public_rows),
        "wire_calls": wire_calls,
        "active_concurrency": len(active),
        "reserved_input_tokens": reserved_input,
        "reserved_output_tokens": reserved_output,
        "estimated_input_tokens": reserved_input,
        "estimated_output_tokens": None,
        "estimate_source": "reserved_input_bound",
        "actual_input_tokens": known_input if know_input else None,
        "actual_output_tokens": known_output if know_output else None,
        "actual_reasoning_tokens": known_reasoning if know_reasoning else None,
        "actual_usage_complete": complete,
        "known_usage_attempts": sum(
            1 for row in public_rows if row["usage_source"] != "unavailable"
        ),
        "unknown_usage_attempts": unknown_attempts + missing_usage,
        "cache_reused": sum(1 for row in public_rows if row.get("cache_reused")),
        "remaining": {
            "wire_calls": remaining("max_wire_calls", wire_calls + unsent),
            "input_tokens": remaining("max_input_tokens", reserved_input),
            "output_tokens": remaining("max_output_tokens", reserved_output),
            "concurrency": max(0, int(budget.get("max_concurrency") or 1) - len(active)),
        },
        "stop_reason": payload.get("stop_reason"),
    }


def recovery_block(summary, authorization):
    if not authorization or summary["budget"] != authorization or summary["status"] not in {"completed", "active"}:
        return "budget_unavailable"
    if any(a["status"] in {"sent", "reserved"} for a in summary["attempts"]):
        return "delivery_unknown"
    limit = authorization.get("deadline_at")
    if limit and _parse_time(limit) <= datetime.now(timezone.utc):
        return "budget_unavailable"
    if any(summary["remaining"][key] == 0 for key in ("wire_calls", "input_tokens", "output_tokens")):
        return "budget_unavailable"
    return ""


class BudgetLedger:
    """One durable ledger, with all checks performed before the wire call."""

    def __init__(self, subject_id: str, ledger_id: str) -> None:
        self.subject_id = subject_id
        self.ledger_id = ledger_id
        self.path = _path(subject_id, ledger_id)

    @classmethod
    def open(
        cls,
        subject_id: str,
        ledger_id: str,
        *,
        budget: Mapping[str, Any] | None = None,
        metadata: Mapping[str, Any] | None = None,
        default_calls: int = DEFAULT_LEARNING_CALLS,
        default_input_tokens: int = DEFAULT_LEARNING_INPUT_TOKENS,
        default_output_tokens: int = DEFAULT_LEARNING_OUTPUT_TOKENS,
        default_single_output: int = DEFAULT_LEARNING_SINGLE_OUTPUT,
        default_concurrency: int = DEFAULT_LEARNING_CONCURRENCY,
        default_deadline_seconds: int = DEFAULT_LEARNING_DEADLINE_SECONDS,
    ) -> "BudgetLedger":
        ledger = cls(subject_id, ledger_id)
        directory = _directory(subject_id)
        with json_store.json_transaction(directory):
            existing = _load(ledger.path, subject_id=subject_id, ledger_id=ledger_id)
            if existing is not None:
                return ledger
            normalized = normalize_budget(
                budget,
                default_calls=default_calls,
                default_input_tokens=default_input_tokens,
                default_output_tokens=default_output_tokens,
                default_single_output=default_single_output,
                default_concurrency=default_concurrency,
                default_deadline_seconds=default_deadline_seconds,
            )
            _save(ledger.path, _empty_ledger(subject_id, ledger_id, normalized, metadata=metadata))
        return ledger

    def read(self) -> dict[str, Any]:
        with json_store.json_transaction(_directory(self.subject_id)):
            payload = _load(self.path, subject_id=self.subject_id, ledger_id=self.ledger_id)
            if payload is None:
                raise BudgetError("missing_ledger", "预算账本不存在")
            return payload

    def summary(self) -> dict[str, Any]:
        return _summarize(self.read())

    def _mutate(self, fn) -> dict[str, Any]:
        directory = _directory(self.subject_id)
        with json_store.json_transaction(directory):
            payload = _load(self.path, subject_id=self.subject_id, ledger_id=self.ledger_id)
            if payload is None:
                raise BudgetError("missing_ledger", "预算账本不存在")
            payload["updated_at"] = utc_now()
            try:
                fn(payload)
            except BaseException:
                # A rejected reservation may still have durably changed the
                # ledger status (for example deadline_exceeded).
                _commit(self.subject_id, self.ledger_id, self.path, payload)
                raise
            payload["updated_at"] = utc_now()
            _commit(self.subject_id, self.ledger_id, self.path, payload)
            return payload

    def resume_remaining(self, original_budget: Mapping[str, Any]) -> None:
        """Reopen an interrupted document repair using the same cumulative limits and deadline."""
        def resume(payload):
            reason = recovery_block(_summarize(payload), original_budget)
            if reason:
                raise BudgetError(reason, "原补读授权不可继续，请核对任务及预算。")
            payload["status"] = "active"
        self._mutate(resume)

    def reauthorize(self, budget: Mapping[str, Any], *, request_id: str) -> dict[str, Any]:
        """Explicitly change the cumulative allowance while retaining every attempt."""
        normalized = normalize_budget(budget)
        def apply(payload):
            history = payload["metadata"].setdefault("authorizations", [])
            if any(row["request_id"] == request_id for row in history):
                return
            history.append({"request_id": request_id, "budget": dict(payload["budget"])})
            payload["budget"] = normalized
            payload["status"] = "active"
            payload["stop_reason"] = None
        return _summarize(self._mutate(apply))

    def _check_active_and_deadline(self, payload: dict[str, Any]) -> None:
        if payload.get("status") != "active":
            raise BudgetError("budget_closed", "预算账本已关闭")
        deadline_at = (payload.get("budget") or {}).get("deadline_at")
        if deadline_at is None:
            return
        deadline = _parse_time(str(deadline_at))
        if datetime.now(timezone.utc) > deadline:
            payload["status"] = "exhausted"
            payload["stop_reason"] = {
                "code": "deadline_exceeded",
                "message": "已到授权截止时间，未发送新的模型调用。",
                "action": "extend_budget",
            }
            raise BudgetError("deadline_exceeded", "已到授权截止时间，未发送新的模型调用")

    def reserve(
        self,
        *,
        input_tokens: int,
        output_tokens: int,
        model_id: str,
        provider_profile_id: str = "",
        units: int = 1,
        cache_reused: bool = False,
        attempt_id: str | None = None,
    ) -> dict[str, Any]:
        requested_input = _int_or_none(input_tokens)
        requested_output = _int_or_none(output_tokens)
        if requested_input is None or requested_output is None:
            raise BudgetError("invalid_budget", "预留 token 必须是非负整数")

        def _apply(payload: dict[str, Any]) -> None:
            self._check_active_and_deadline(payload)
            budget = payload["budget"]
            if requested_output > int(budget["max_single_output"]):
                raise BudgetError("single_output_exceeded", "单次输出超过授权上限")
            summary = _summarize(payload)
            remaining = summary["remaining"]
            if remaining.get("wire_calls") is not None and remaining["wire_calls"] < 1:
                raise BudgetError("wire_calls_exhausted", "授权调用数已用尽")
            if remaining.get("input_tokens") is not None and summary["reserved_input_tokens"] + requested_input > int(budget["max_input_tokens"]):
                raise BudgetError("input_tokens_exhausted", "输入预留预算已用尽")
            if remaining.get("output_tokens") is not None and summary["reserved_output_tokens"] + requested_output > int(budget["max_output_tokens"]):
                raise BudgetError("output_tokens_exhausted", "输出预留预算已用尽")
            if summary["active_concurrency"] + 1 > int(budget["max_concurrency"]):
                raise BudgetError("concurrency_exhausted", "并发预算已用尽")
            identifier = str(attempt_id or f"att_{uuid.uuid4().hex}")
            if _ID_RE.fullmatch(identifier) is None:
                raise BudgetError("invalid_attempt", "尝试 id 非法")
            if any(str(row.get("attempt_id")) == identifier for row in payload["attempts"]):
                raise BudgetError("duplicate_attempt", "尝试 id 重复")
            now = utc_now()
            payload["attempts"].append(
                {
                    "attempt_id": identifier,
                    "provider_profile_id": str(provider_profile_id or "")[:MAX_TEXT],
                    "model_id": str(model_id or "")[:MAX_TEXT],
                    "status": "reserved",
                    "reserved_input_tokens": requested_input,
                    "reserved_output_tokens": requested_output,
                    "actual_input_tokens": None,
                    "actual_output_tokens": None,
                    "actual_reasoning_tokens": None,
                    "actual_cached_input_tokens": None,
                    "reasoning_included_in_output": True,
                    "usage_source": "unavailable",
                    "units": max(1, int(units)),
                    "cache_reused": bool(cache_reused),
                    "diagnostic_code": None,
                    "created_at": now,
                    "sent_at": None,
                    "settled_at": None,
                    "released": False,
                }
            )

        payload = self._mutate(_apply)
        row = next(
            row for row in payload["attempts"] if row.get("attempt_id") == payload["attempts"][-1]["attempt_id"]
        )
        return _attempt_public(row)

    def _attempt_by_id(self, payload: Mapping[str, Any], attempt_id: str) -> dict[str, Any]:
        for row in payload.get("attempts") or []:
            if isinstance(row, dict) and row.get("attempt_id") == attempt_id:
                return row
        raise BudgetError("attempt_not_found", "预算尝试不存在")

    def mark_sent(self, attempt_id: str) -> dict[str, Any]:
        def _apply(payload: dict[str, Any]) -> None:
            self._check_active_and_deadline(payload)
            row = self._attempt_by_id(payload, attempt_id)
            if row.get("status") != "reserved":
                raise BudgetError("attempt_state", "只有已预留的尝试可以标记发送")
            row["status"] = "sent"
            row["sent_at"] = utc_now()

        payload = self._mutate(_apply)
        return _attempt_public(self._attempt_by_id(payload, attempt_id))

    def settle(
        self,
        attempt_id: str,
        *,
        usage: Mapping[str, Any] | None,
        status: str = "succeeded",
        diagnostic_code: str | None = None,
        reasoning_included_in_output: bool = True,
    ) -> dict[str, Any]:
        if status not in {"succeeded", "failed"}:
            raise BudgetError("invalid_status", "结算状态只能是 succeeded/failed")

        def _apply(payload: dict[str, Any]) -> None:
            row = self._attempt_by_id(payload, attempt_id)
            if row.get("status") in _SETTLED:
                return
            if row.get("status") not in {"sent", "reserved"}:
                raise BudgetError("attempt_state", "尝试状态不支持结算")
            if status == "succeeded" and row.get("status") != "sent":
                raise BudgetError("attempt_state", "未发送的预留不能结算为成功")
            if status == "failed" and row.get("status") == "reserved":
                row["status"] = "cancelled"
                row["released"] = True
                row["diagnostic_code"] = str(diagnostic_code or "never_sent")[:MAX_TEXT]
                row["settled_at"] = utc_now()
                return
            usage_rows = dict(usage or {})
            source = str(usage_rows.get("usage_source") or "unavailable")
            if source not in {"provider_reported", "local_estimate", "unavailable"}:
                source = "unavailable"
            actual_input = _int_or_none(usage_rows.get("actual_input_tokens"))
            actual_output = _int_or_none(usage_rows.get("actual_output_tokens"))
            actual_reasoning = _int_or_none(usage_rows.get("actual_reasoning_tokens"))
            if source == "unavailable":
                actual_input = actual_output = actual_reasoning = None
            row["actual_input_tokens"] = actual_input
            row["actual_output_tokens"] = actual_output
            row["actual_reasoning_tokens"] = actual_reasoning
            row["actual_cached_input_tokens"] = _int_or_none(usage_rows.get("actual_cached_input_tokens"))
            row["usage_source"] = source
            row["usage_complete"] = bool(source != "unavailable"
                                         and actual_input is not None and actual_output is not None)
            row["reasoning_included_in_output"] = bool(reasoning_included_in_output)
            row["status"] = status
            row["diagnostic_code"] = str(diagnostic_code or "")[:MAX_TEXT] or None
            row["settled_at"] = utc_now()
            if row.get("status") == "failed" and source == "unavailable":
                # A failed wire attempt with no reported usage is explicitly
                # unknown, not a zero-cost success.
                row["status"] = "failed"

        payload = self._mutate(_apply)
        return _attempt_public(self._attempt_by_id(payload, attempt_id))

    def release(self, attempt_id: str, *, reason: str = "not_sent") -> dict[str, Any]:
        def _apply(payload: dict[str, Any]) -> None:
            row = self._attempt_by_id(payload, attempt_id)
            if row.get("status") != "reserved":
                return
            row["status"] = "cancelled"
            row["released"] = True
            row["diagnostic_code"] = str(reason)[:MAX_TEXT]

        payload = self._mutate(_apply)
        return _attempt_public(self._attempt_by_id(payload, attempt_id))

    def mark_unknown(self, attempt_id: str, *, reason: str = 'sent_result_unknown') -> dict[str, Any]:
        """Preserve one sent request whose response was never established."""
        def apply(payload):
            row = self._attempt_by_id(payload, attempt_id)
            if row['status'] in _SETTLED:
                return
            if row['status'] != 'sent':
                raise BudgetError('attempt_state', '仅已发送请求可以标记结果未知')
            row.update(status='unknown', usage_source='unavailable', actual_input_tokens=None,
                actual_output_tokens=None, actual_reasoning_tokens=None, diagnostic_code=reason,
                settled_at=utc_now())
        return _summarize(self._mutate(apply))

    def fail(
        self,
        attempt_id: str,
        *,
        diagnostic_code: str,
        usage: Mapping[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Fail one attempt; a never-sent reservation is released, not charged."""
        def _apply(payload: dict[str, Any]) -> None:
            row = self._attempt_by_id(payload, attempt_id)
            if row.get("status") in _SETTLED:
                return
            if row.get("status") == "reserved":
                row["status"] = "cancelled"
                row["released"] = True
                row["diagnostic_code"] = str(diagnostic_code)[:MAX_TEXT]
                row["settled_at"] = utc_now()
                return
            usage_rows = dict(usage or {})
            source = str(usage_rows.get("usage_source") or "unavailable")
            if source not in {"provider_reported", "local_estimate", "unavailable"}:
                source = "unavailable"
            actual_input = _int_or_none(usage_rows.get("actual_input_tokens"))
            actual_output = _int_or_none(usage_rows.get("actual_output_tokens"))
            actual_reasoning = _int_or_none(usage_rows.get("actual_reasoning_tokens"))
            if source == "unavailable":
                actual_input = actual_output = actual_reasoning = None
            row.update(
                {
                    "status": "failed",
                    "usage_source": source,
                    "actual_input_tokens": actual_input,
                    "actual_output_tokens": actual_output,
                    "actual_reasoning_tokens": actual_reasoning,
                    "diagnostic_code": str(diagnostic_code)[:MAX_TEXT],
                    "settled_at": utc_now(),
                }
            )

        payload = self._mutate(_apply)
        return _attempt_public(self._attempt_by_id(payload, attempt_id))

    def cancel_active(self, *, reason: str = "cancelled") -> dict[str, Any]:
        def _apply(payload: dict[str, Any]) -> None:
            for row in payload.get("attempts") or []:
                if not isinstance(row, dict):
                    continue
                if row.get("status") == "reserved":
                    row["status"] = "cancelled"
                    row["released"] = True
                    row["diagnostic_code"] = reason[:MAX_TEXT]
                    row["settled_at"] = utc_now()
                elif row.get("status") == "sent":
                    row["status"] = "unknown"
                    row["usage_source"] = "unavailable"
                    row["actual_input_tokens"] = None
                    row["actual_output_tokens"] = None
                    row["actual_reasoning_tokens"] = None
                    row["diagnostic_code"] = reason[:MAX_TEXT]
                    row["settled_at"] = utc_now()
            payload["status"] = "closed"
            payload["stop_reason"] = {
                "code": reason,
                "message": "任务已取消，已发送但未结算的调用记为未知。",
                "action": "resume",
            }

        payload = self._mutate(_apply)
        return _summarize(payload)

    def reconcile(self) -> dict[str, Any]:
        """On worker restart: reserved was never sent; sent has unknown cost."""
        def _apply(payload: dict[str, Any]) -> None:
            changed = False
            for row in payload.get("attempts") or []:
                if not isinstance(row, dict):
                    continue
                if row.get("status") == "reserved":
                    row["status"] = "cancelled"
                    row["released"] = True
                    row["diagnostic_code"] = "worker_restarted_before_send"
                    row["settled_at"] = utc_now()
                    changed = True
                elif row.get("status") == "sent":
                    row["status"] = "unknown"
                    row["usage_source"] = "unavailable"
                    row["actual_input_tokens"] = None
                    row["actual_output_tokens"] = None
                    row["actual_reasoning_tokens"] = None
                    row["diagnostic_code"] = "worker_restarted_after_send"
                    row["settled_at"] = utc_now()
                    changed = True
            if changed:
                payload["updated_at"] = utc_now()

        payload = self._mutate(_apply)
        return _summarize(payload)

    def complete(self) -> dict[str, Any]:
        """Close a normally completed ledger without inventing a stop reason."""
        def _apply(payload: dict[str, Any]) -> None:
            payload["status"] = "completed"
            payload["stop_reason"] = None

        return _summarize(self._mutate(_apply))

    def close(self, *, code: str, message: str, action: str = "resume") -> dict[str, Any]:
        def _apply(payload: dict[str, Any]) -> None:
            for row in payload.get("attempts") or []:
                if isinstance(row, dict) and row.get("status") == "reserved":
                    row["status"] = "cancelled"
                    row["released"] = True
                    row["diagnostic_code"] = code[:MAX_TEXT]
                    row["settled_at"] = utc_now()
            payload["status"] = "closed"
            payload["stop_reason"] = {
                "code": str(code)[:MAX_TEXT],
                "message": str(message)[:512],
                "action": str(action)[:64],
            }

        payload = self._mutate(_apply)
        return _summarize(payload)


def open_for_job(
    subject_id: str,
    job_id: str,
    *,
    budget: Mapping[str, Any] | None = None,
    metadata: Mapping[str, Any] | None = None,
    default_calls: int = DEFAULT_LEARNING_CALLS,
    default_input_tokens: int = DEFAULT_LEARNING_INPUT_TOKENS,
    default_output_tokens: int = DEFAULT_LEARNING_OUTPUT_TOKENS,
    default_single_output: int = DEFAULT_LEARNING_SINGLE_OUTPUT,
    default_concurrency: int = DEFAULT_LEARNING_CONCURRENCY,
    default_deadline_seconds: int = DEFAULT_LEARNING_DEADLINE_SECONDS,
) -> BudgetLedger:
    return BudgetLedger.open(
        subject_id,
        job_id,
        budget=budget,
        metadata=metadata,
        default_calls=default_calls,
        default_input_tokens=default_input_tokens,
        default_output_tokens=default_output_tokens,
        default_single_output=default_single_output,
        default_concurrency=default_concurrency,
        default_deadline_seconds=default_deadline_seconds,
    )


def reconcile_all() -> int:
    """Startup ledger scan: sent-but-unsettled becomes unknown, never free."""
    count = 0
    try:
        root = store.subjects_root()
        if not root.is_dir():
            return 0
        for child in sorted(root.iterdir()):
            if not child.is_dir() or child.is_symlink() or not store.is_valid_subject_id(child.name):
                continue
            directory = child / LEDGER_DIR
            if not directory.is_dir() or directory.is_symlink():
                continue
            for path in sorted(directory.glob("*.json")):
                if path.is_symlink() or not path.is_file():
                    continue
                try:
                    BudgetLedger(child.name, path.stem).reconcile()
                    count += 1
                except Exception:
                    continue
    except Exception:
        return count
    return count


def reconcile_job(subject_id: str, job_id: str) -> dict[str, Any] | None:
    path = _path(subject_id, job_id)
    if not path.is_file():
        return None
    try:
        ledger = BudgetLedger(subject_id, job_id)
        return ledger.reconcile()
    except BudgetError:
        raise
    except Exception:
        return None


__all__ = [
    "BudgetError",
    "BudgetLedger",
    "DEFAULT_LEARNING_CALLS",
    "DEFAULT_LEARNING_CONCURRENCY",
    "DEFAULT_LEARNING_DEADLINE_SECONDS",
    "DEFAULT_LEARNING_INPUT_TOKENS",
    "DEFAULT_LEARNING_OUTPUT_TOKENS",
    "DEFAULT_LEARNING_SINGLE_OUTPUT",
    "DEFAULT_RETRIEVAL_CALLS",
    "DEFAULT_RETRIEVAL_CONCURRENCY",
    "DEFAULT_RETRIEVAL_DEADLINE_SECONDS",
    "DEFAULT_RETRIEVAL_INPUT_TOKENS",
    "DEFAULT_RETRIEVAL_OUTPUT_TOKENS",
    "DEFAULT_RETRIEVAL_SINGLE_OUTPUT",
    "LEDGER_VERSION",
    "SCHEMA_VERSION",
    "SEGMENT_ATTEMPTS",
    "normalize_budget",
    "open_for_job",
    "reconcile_all",
    "reconcile_job",
    "usage_from_response",
]
