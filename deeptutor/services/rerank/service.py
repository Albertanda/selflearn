"""Bounded synchronous transport for one optional rerank call."""

from __future__ import annotations

import asyncio
import contextvars
from dataclasses import dataclass
import json
import logging
import queue
import threading
import time
from typing import Any, Callable, Mapping

import httpx

from deeptutor.subjects.learning import contracts

from .adapters import RerankProtocolError, parse_response, request_body, request_headers
from .config import (
    MAX_CANDIDATES,
    MAX_DEADLINE_MS,
    MAX_INPUT_TOKENS,
    MAX_PER_CANDIDATE_TOKENS,
    RerankConfigError,
    RerankResolution,
    _endpoint,
    _headers,
)

logger = logging.getLogger(__name__)

MAX_RESPONSE_BYTES = 262_144
MAX_REQUEST_BYTES = 196_608
MAX_ACTIVE_REQUESTS = 4
ClientFactory = Callable[[float], Any]
_request_slots = threading.BoundedSemaphore(MAX_ACTIVE_REQUESTS)

# httpx logs full URLs at INFO and httpcore can log headers at DEBUG. Suppress
# only records from this request's context, without changing other clients.
_private_request = contextvars.ContextVar("rerank_private_request", default=False)

class _PrivateRequestFilter(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        return not _private_request.get()

_private_filter = _PrivateRequestFilter()
for _name in ("httpx", "httpcore.connection", "httpcore.http11", "httpcore.http2",
              "httpcore.http_proxy", "httpcore.socks_proxy"):
    logging.getLogger(_name).addFilter(_private_filter)

class _ResponseTooLarge(Exception):
    pass


@dataclass(frozen=True, slots=True)
class RerankOutcome:
    status: str
    items: tuple[dict[str, Any], ...] = ()
    degraded_reasons: tuple[str, ...] = ()
    sent_calls: int = 0
    input_tokens: int | None = None
    output_tokens: int | None = None
    usage_source: str = "unavailable"
    protocol: str = ""
    profile_id: str = ""
    model_id: str = ""
    elapsed_ms: int = 0
    allow_subset: bool = False

    def result(self) -> dict[str, Any]:
        return {
            "status": self.status,
            "items": list(self.items),
            "degraded_reasons": list(self.degraded_reasons),
            "allow_subset": self.allow_subset,
        }

    def diagnostics(self) -> dict[str, Any]:
        return {
            "status": self.status,
            "calls": self.sent_calls,
            "input_tokens": self.input_tokens,
            "output_tokens": self.output_tokens,
            "usage_source": self.usage_source,
            "protocol": self.protocol,
            "profile_id": self.profile_id,
            "model_id": self.model_id,
            "elapsed_ms": self.elapsed_ms,
            "allow_subset": self.allow_subset,
        }


class RerankService:
    """One request, no retries, no provider switch, no fallback body."""

    def __init__(self, *, client_factory: ClientFactory | None = None):
        self._client_factory = client_factory or self._default_client

    @staticmethod
    def _default_client(timeout_seconds: float) -> httpx.AsyncClient:
        return httpx.AsyncClient(
            timeout=httpx.Timeout(
                timeout_seconds,
                connect=min(2.0, timeout_seconds),
                pool=min(2.0, timeout_seconds),
            ),
            follow_redirects=False,
            trust_env=False,
        )

    def execute(
        self,
        request: Mapping[str, Any],
        resolution: RerankResolution,
    ) -> RerankOutcome:
        started = time.monotonic()
        try:
            validated = contracts.validate_rerank_request(
                {**request, "protocol": resolution.protocol}
            )
            _endpoint(resolution.endpoint)
            _headers(resolution.extra_headers)
            body = request_body(validated, resolution)
            headers = request_headers(resolution)
            if validated["max_retries"] != 0 or resolution.max_retries != 0:
                raise RerankProtocolError("invalid_request")
            limits = (resolution.max_candidates, resolution.max_input_tokens,
                      resolution.max_per_candidate_tokens, resolution.timeout_ms)
            if any(isinstance(v, bool) or not isinstance(v, int) or v < 1 for v in limits):
                raise RerankProtocolError("invalid_request")
            if len(validated["candidates"]) > min(MAX_CANDIDATES, resolution.max_candidates):
                raise RerankProtocolError("invalid_request")
            # In the absence of a verified provider tokenizer, one token per
            # UTF-8 byte is the conservative estimate, including the query.
            estimates = [len(row["text"].encode("utf-8")) for row in validated["candidates"]]
            query_estimate = len(validated["query"].encode("utf-8"))
            if (any(n > min(MAX_PER_CANDIDATE_TOKENS, resolution.max_per_candidate_tokens) for n in estimates)
                or sum(estimates) + query_estimate > min(MAX_INPUT_TOKENS, resolution.max_input_tokens)):
                raise RerankProtocolError("invalid_request")
            encoded = json.dumps(body, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
            if len(encoded) > MAX_REQUEST_BYTES:
                raise RerankProtocolError("rerank_request_too_large")
        except (contracts.ContractViolation, RerankProtocolError, RerankConfigError, UnicodeError, TypeError, ValueError) as exc:
            code = getattr(exc, "code", "invalid_request")
            return self._degraded("invalid_request", code, resolution, started)

        timeout_seconds = min(
            MAX_DEADLINE_MS,
            resolution.timeout_ms,
            max(1, int(validated.get("timeout_ms") or MAX_DEADLINE_MS)),
        ) / 1000.0
        remaining = timeout_seconds - (time.monotonic() - started)
        if remaining <= 0:
            return self._degraded("timeout", "rerank_timeout", resolution, started)
        if not _request_slots.acquire(blocking=False):
            return self._degraded("busy", "rerank_busy", resolution, started)

        deadline = started + timeout_seconds
        sent = threading.Event()
        async def send() -> tuple[int, bytes]:
            token = _private_request.set(True)
            try:
                async with self._client_factory(remaining) as client:
                    if time.monotonic() >= deadline:
                        raise asyncio.TimeoutError()
                    sent.set()
                    async with client.stream("POST", resolution.endpoint, headers=headers, content=encoded) as response:
                        status = response.status_code
                        if status < 200 or status >= 300:
                            return status, b""
                        if response.headers.get("content-encoding", "identity").lower() != "identity":
                            raise _ResponseTooLarge()
                        content = bytearray()
                        async for chunk in response.aiter_bytes():
                            if len(content) + len(chunk) > MAX_RESPONSE_BYTES:
                                raise _ResponseTooLarge()
                            content.extend(chunk)
                        return status, bytes(content)
            finally:
                _private_request.reset(token)

        # A dedicated event loop permits a real total deadline even when the
        # synchronous API is called by an already-running event loop.
        result: queue.Queue[Any] = queue.Queue(maxsize=1)
        def run() -> None:
            async def bounded() -> tuple[int, bytes]:
                return await asyncio.wait_for(send(), timeout=max(0, deadline - time.monotonic()))
            try:
                result.put((True, asyncio.run(bounded())))
            except Exception as exc:
                result.put((False, exc))
            finally:
                _request_slots.release()

        context = contextvars.copy_context()
        worker = threading.Thread(target=context.run, args=(run,), daemon=True)
        try:
            worker.start()
        except Exception:
            _request_slots.release()
            return self._degraded("unreachable", "rerank_unreachable", resolution, started)
        try:
            success, value = result.get(timeout=remaining)
            if not success:
                raise value
            status, content = value
        except (queue.Empty, asyncio.TimeoutError, httpx.TimeoutException):
            return self._degraded("timeout", "rerank_timeout", resolution, started, sent=sent.is_set())
        except _ResponseTooLarge:
            return self._degraded("invalid_response", "rerank_response_too_large", resolution, started, sent=True)
        except httpx.HTTPError:
            return self._degraded("unreachable", "rerank_unreachable", resolution, started, sent=sent.is_set())
        except Exception:
            return self._degraded("unreachable", "rerank_unreachable", resolution, started, sent=sent.is_set())

        if status in (301, 302, 303, 307, 308):
            return self._degraded("redirect_rejected", "rerank_redirect_rejected", resolution, started, sent=True)
        if status == 429:
            return self._degraded("rate_limited", "rerank_rate_limited", resolution, started, sent=True)
        if status in (401, 403):
            return self._degraded("auth_failed", "rerank_auth_failed", resolution, started, sent=True)
        if status == 413:
            return self._degraded("too_large", "rerank_request_too_large", resolution, started, sent=True)
        if status < 200 or status >= 300:
            return self._degraded("upstream_error", "rerank_upstream_error", resolution, started, sent=True)
        try:
            payload = json.loads(content.decode("utf-8"))
            validated_result, input_tokens, output_tokens, usage_source = parse_response(
                payload,
                request=validated,
                resolution=resolution,
            )
        except (UnicodeError, json.JSONDecodeError, RerankProtocolError, contracts.ContractViolation, KeyError, TypeError):
            return self._degraded("invalid_response", "rerank_invalid_response", resolution, started, sent=True)
        except Exception:
            return self._degraded("invalid_response", "rerank_invalid_response", resolution, started, sent=True)
        elapsed = int((time.monotonic() - started) * 1000)
        return RerankOutcome(
            status="ok",
            items=tuple(validated_result["items"]),
            degraded_reasons=(),
            sent_calls=1,
            input_tokens=input_tokens,
            output_tokens=output_tokens,
            usage_source=usage_source,
            protocol=resolution.protocol,
            profile_id=resolution.profile_id,
            model_id=resolution.model_id,
            elapsed_ms=elapsed,
            allow_subset=bool(validated_result.get("allow_subset")),
        )

    @staticmethod
    def _degraded(
        code: str,
        reason: str,
        resolution: RerankResolution,
        started: float,
        *,
        sent: bool = False,
    ) -> RerankOutcome:
        return RerankOutcome(
            status="degraded",
            degraded_reasons=(reason,),
            sent_calls=1 if sent else 0,
            protocol=resolution.protocol,
            profile_id=resolution.profile_id,
            model_id=resolution.model_id,
            elapsed_ms=int((time.monotonic() - started) * 1000),
        )


__all__ = ["MAX_RESPONSE_BYTES", "RerankOutcome", "RerankService"]
