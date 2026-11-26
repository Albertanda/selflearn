"""Minimal request builders and strict response parsing for rerank protocols.

Only fields needed by the two explicit protocols are sent.  The adapters never
infer a protocol from a provider name and never accept replacement document
text from a response.
"""

from __future__ import annotations

import math
from typing import Any, Mapping

from deeptutor.subjects.learning import contracts

from .config import (
    MAX_CANDIDATES,
    MAX_DEADLINE_MS,
    MAX_INPUT_TOKENS,
    MAX_PER_CANDIDATE_TOKENS,
    RerankResolution,
)


class RerankProtocolError(ValueError):
    def __init__(self, code: str, detail: str = ""):
        self.code = code
        super().__init__(detail or code)


def request_body(request: Mapping[str, Any], resolution: RerankResolution) -> dict[str, Any]:
    """Build the protocol-specific body from validated candidate text."""
    validated = contracts.validate_rerank_request({**request, "protocol": resolution.protocol})
    body: dict[str, Any] = {
        "model": resolution.model_name,
        "query": validated["query"],
        "documents": [row["text"] for row in validated["candidates"]],
    }
    if validated.get("top_n") is not None:
        body["top_n"] = validated["top_n"]
    if resolution.protocol == "jina_v1":
        # Ask for no document echoes; the service never trusts them anyway.
        body["return_documents"] = False
    return body


def request_headers(resolution: RerankResolution) -> dict[str, str]:
    headers = {
        "Content-Type": "application/json",
        "Accept": "application/json",
        "Accept-Encoding": "identity",
    }
    headers.update(resolution.extra_headers)
    if resolution.api_key and "Authorization" not in headers:
        headers["Authorization"] = f"Bearer {resolution.api_key}"
    return headers


def parse_response(
    payload: Any,
    *,
    request: Mapping[str, Any],
    resolution: RerankResolution,
) -> tuple[dict[str, Any], int | None, int | None, str]:
    """Return ``(validated_result, input_tokens, output_tokens, usage_source)``.

    Response document/text fields are deliberately ignored.  Only an integer
    in-range index and a finite relevance score can influence the result.
    """
    if not isinstance(payload, Mapping):
        raise RerankProtocolError("invalid_response")
    raw_results = payload.get("results")
    if not isinstance(raw_results, list) or not raw_results:
        raise RerankProtocolError("invalid_response")
    candidates = list(contracts.validate_rerank_request({**request, "protocol": resolution.protocol})["candidates"])
    top_n = request.get("top_n")
    allow_subset = top_n is not None
    max_results = min(len(candidates), int(top_n)) if allow_subset else len(candidates)
    if len(raw_results) != max_results:
        raise RerankProtocolError("invalid_response")
    items: list[dict[str, Any]] = []
    seen: set[int] = set()
    for row in raw_results:
        if not isinstance(row, Mapping):
            raise RerankProtocolError("invalid_response")
        index = row.get("index")
        score = row.get("relevance_score")
        if (
            isinstance(index, bool)
            or not isinstance(index, int)
            or index < 0
            or index >= len(candidates)
            or index in seen
        ):
            raise RerankProtocolError("invalid_index")
        if isinstance(score, bool) or not isinstance(score, (int, float)) or not math.isfinite(float(score)):
            raise RerankProtocolError("invalid_score")
        seen.add(index)
        items.append({"candidate_id": str(candidates[index]["candidate_id"]), "score": float(score)})
    if not allow_subset and len(items) != len(candidates):
        raise RerankProtocolError("incomplete_result")
    items.sort(key=lambda item: -float(item["score"]))
    validated = contracts.validate_rerank_result(
        {
            "status": "ok",
            "items": items,
            "degraded_reasons": [],
            "allow_subset": allow_subset,
        },
        request={**request, "protocol": resolution.protocol},
    )
    input_tokens: int | None = None
    output_tokens: int | None = None
    usage_source = "unavailable"
    usage = payload.get("usage")
    if resolution.protocol == "jina_v1" and isinstance(usage, Mapping):
        value = usage.get("total_tokens")
        if isinstance(value, int) and not isinstance(value, bool) and value >= 0:
            input_tokens = value
            usage_source = "provider_reported"
    meta = payload.get("meta")
    if resolution.protocol == "cohere_v2" and isinstance(meta, Mapping):
        billed = meta.get("billed_units")
        if isinstance(billed, Mapping):
            units = billed.get("input_tokens")
            if isinstance(units, int) and not isinstance(units, bool) and units >= 0:
                input_tokens = units
                usage_source = "provider_reported"
    return validated, input_tokens, output_tokens, usage_source


__all__ = [
    "MAX_CANDIDATES",
    "MAX_DEADLINE_MS",
    "MAX_INPUT_TOKENS",
    "MAX_PER_CANDIDATE_TOKENS",
    "RerankProtocolError",
    "parse_response",
    "request_body",
    "request_headers",
]
