"""Optional, bounded rerank policy around the shared retrieval ranking.

The base candidate list is always preserved.  A reranker may only reorder a
validated subset of *original* unit ids; failures produce a degradation reason
and return the base order unchanged.  No provider response body, document text
or model switch is accepted.
"""

from __future__ import annotations

from dataclasses import dataclass
import hashlib
import json
from typing import Any, Mapping, Sequence

from deeptutor.services.rerank.config import (
    MAX_CANDIDATES,
    MAX_DEADLINE_MS,
    MAX_INPUT_TOKENS,
    MAX_PER_CANDIDATE_TOKENS,
    RerankConfigError,
    RerankResolution,
    resolve_rerank,
)
from deeptutor.services.rerank.service import RerankOutcome, RerankService
from deeptutor.subjects.learning import contracts, query_intent

MAX_QUERY_CHARS = 2_000


@dataclass(frozen=True, slots=True)
class RerankDecision:
    ranked: tuple[dict[str, Any], ...]
    resolution: RerankResolution | None = None
    outcome: RerankOutcome | None = None
    degraded_reasons: tuple[str, ...] = ()
    diagnostics: Mapping[str, Any] | None = None

    @property
    def calls(self) -> int:
        return int(self.outcome.sent_calls) if self.outcome is not None else 0


def rerank_signature(resolution: RerankResolution | None) -> str:
    if resolution is None:
        return "disabled"
    payload = {
        "protocol": resolution.protocol,
        "profile_id": resolution.profile_id,
        "model_id": resolution.model_id,
        "model_name": resolution.model_name,
        "api_version": resolution.api_version,
        "endpoint": resolution.endpoint,
        "top_n": resolution.top_n,
        "max_candidates": resolution.max_candidates,
        "max_input_tokens": resolution.max_input_tokens,
        "max_per_candidate_tokens": resolution.max_per_candidate_tokens,
        "max_deadline_ms": resolution.timeout_ms,
        "max_retries": resolution.max_retries,
        # Rotating credentials or headers must invalidate a completed result,
        # without ever putting the secret itself in a cache key or log.
        "credential": hashlib.sha256(
            (resolution.api_key + "\0" + json.dumps(resolution.extra_headers, sort_keys=True)).encode()
        ).hexdigest()[:16],
    }
    return "rerank_" + hashlib.sha256(
        json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()
    ).hexdigest()[:24]


def current_resolution(*, catalog: Mapping[str, Any] | None = None) -> tuple[RerankResolution | None, str | None]:
    try:
        return resolve_rerank(catalog=catalog, require_enabled=True), None
    except RerankConfigError as exc:
        if exc.code in ("disabled", "not_configured"):
            return None, None
        return None, "rerank_config_invalid"


def _match_snippet(text: str, query: str, limit: int) -> str:
    value = str(text or "")
    if len(value.encode("utf-8")) <= limit:
        return value
    lower = value.casefold()
    positions = [lower.find(term.casefold()) for term in query_intent.query_terms(query)[:12]]
    positions = [position for position in positions if position >= 0]
    start = max(0, (min(positions) - limit // 3) if positions else 0)
    # Cut only at UTF-8 code point boundaries; the original text is untouched.
    return value[start:].encode("utf-8")[:limit].decode("utf-8", errors="ignore")


def _candidate_rows(
    ranked: Sequence[Mapping[str, Any]],
    units: Mapping[str, Mapping[str, Any]],
    query: str,
    resolution: RerankResolution,
) -> tuple[list[dict[str, Any]], list[str]]:
    candidates: list[dict[str, Any]] = []
    # The query is part of the outbound input budget too.
    total = len(str(query)[:MAX_QUERY_CHARS].encode("utf-8"))
    reasons: list[str] = []
    candidate_limit = min(MAX_CANDIDATES, resolution.max_candidates)
    per_limit = min(MAX_PER_CANDIDATE_TOKENS, resolution.max_per_candidate_tokens)
    total_limit = min(MAX_INPUT_TOKENS, resolution.max_input_tokens)
    if len(ranked) > candidate_limit:
        reasons.append("rerank_budget_truncated")
    for row in ranked[:candidate_limit]:
        unit_id = str(row.get("unit_id") or "")
        unit = units.get(unit_id)
        if unit is None:
            continue
        remaining = total_limit - total
        if remaining <= 0:
            reasons.append("rerank_budget_truncated")
            break
        max_bytes = min(per_limit, remaining)
        original = str(unit.get("text") or "")
        text = _match_snippet(original, query, max_bytes)
        if len(original.encode("utf-8")) > max_bytes:
            reasons.append("rerank_budget_truncated")
        if not text:
            continue
        estimated = len(text.encode("utf-8"))
        candidates.append(
            {"candidate_id": unit_id, "text": text, "estimated_tokens": estimated}
        )
        total += estimated
    return candidates, list(dict.fromkeys(reasons))


def apply_rerank(
    resolution: RerankResolution | None,
    *,
    query: str,
    ranked: Sequence[Mapping[str, Any]],
    units: Mapping[str, Mapping[str, Any]],
    service: RerankService | None = None,
) -> RerankDecision:
    """Return a base-complete ordering; never raise for provider failure."""
    base = tuple(dict(row) for row in ranked)
    if resolution is None:
        return RerankDecision(ranked=base)
    candidates, reasons = _candidate_rows(ranked, units, query, resolution)
    if not candidates:
        return RerankDecision(
            ranked=base,
            resolution=resolution,
            degraded_reasons=("rerank_no_candidates",),
            diagnostics={
                "status": "degraded",
                "calls": 0,
                "input_tokens": None,
                "output_tokens": None,
                "usage_source": "unavailable",
                "protocol": resolution.protocol,
                "profile_id": resolution.profile_id,
                "model_id": resolution.model_id,
                "elapsed_ms": 0,
                "allow_subset": False,
            },
        )
    top_n = min(len(candidates), resolution.top_n) if resolution.top_n is not None else None
    request = {
        "protocol": resolution.protocol,
        "profile_id": resolution.profile_id,
        "model_id": resolution.model_id,
        "query": str(query)[:MAX_QUERY_CHARS],
        "candidates": candidates,
        "top_n": top_n,
        "timeout_ms": min(MAX_DEADLINE_MS, resolution.timeout_ms),
        "max_retries": 0,
    }
    try:
        contracts.validate_rerank_request(request)
    except contracts.ContractViolation:
        return RerankDecision(ranked=base, resolution=resolution, degraded_reasons=("rerank_invalid_request",))
    outcome = (service or RerankService()).execute(request, resolution)
    diagnostics = dict(outcome.diagnostics())
    if outcome.status != "ok":
        return RerankDecision(
            ranked=base,
            resolution=resolution,
            outcome=outcome,
            degraded_reasons=tuple([*outcome.degraded_reasons, *reasons]),
            diagnostics=diagnostics,
        )
    try:
        checked = contracts.validate_rerank_result(outcome.result(), request=request)
        if checked["allow_subset"] and (top_n is None or len(checked["items"]) != top_n):
            raise ValueError("unexpected subset")
    except (contracts.ContractViolation, ValueError):
        diagnostics["status"] = "degraded"
        return RerankDecision(ranked=base, resolution=resolution, outcome=outcome,
                              degraded_reasons=("rerank_invalid_response",), diagnostics=diagnostics)
    # Exact locator evidence stays ahead of a learned score.  The provider may
    # only order the remaining candidates; it never receives or returns bodies.
    by_id = {str(row.get("unit_id")): row for row in ranked}
    exact_ids = [
        str(row.get("unit_id"))
        for row in ranked
        if "exact" in (row.get("matched_by") or [])
    ]
    exact_set = set(exact_ids)
    item_order = sorted(
        (
            (str(item.get("candidate_id")), float(item.get("score") or 0.0), index)
            for index, item in enumerate(checked["items"])
            if str(item.get("candidate_id")) in by_id
        ),
        key=lambda item: (-item[1], item[2]),
    )
    reranked_ids = [candidate_id for candidate_id, _score, _index in item_order if candidate_id not in exact_set]
    result = list(exact_ids)
    result.extend(reranked_ids)
    # A top_n subset is allowed: all remaining base candidates retain their
    # original relative order after the reranked subset.
    seen = set(result)
    for row in ranked:
        unit_id = str(row.get("unit_id"))
        if unit_id not in seen:
            result.append(unit_id)
            seen.add(unit_id)
    ordered = [dict(by_id[unit_id]) for unit_id in result if unit_id in by_id]
    if reasons:
        degraded = tuple(reasons)
    else:
        degraded = ()
    return RerankDecision(
        ranked=tuple(ordered),
        resolution=resolution,
        outcome=outcome,
        degraded_reasons=degraded,
        diagnostics=diagnostics,
    )


__all__ = [
    "MAX_QUERY_CHARS",
    "RerankDecision",
    "apply_rerank",
    "current_resolution",
    "rerank_signature",
]
