from __future__ import annotations

import asyncio
import contextvars
import json
import logging
import threading
import time

import httpx
import pytest

from deeptutor.services.rerank.config import RerankResolution
from deeptutor.services.rerank.service import MAX_RESPONSE_BYTES, RerankService, _request_slots


def request(top_n=2):
    return {"protocol": "jina_v1", "profile_id": "p", "model_id": "m", "query": "test",
            "candidates": [{"candidate_id": str(i), "text": f"document {i}", "estimated_tokens": 4} for i in range(3)],
            "top_n": top_n, "timeout_ms": 1000, "max_retries": 0}


def resolution(protocol="jina_v1", **kwargs):
    return RerankResolution(profile_id="p", model_id="m", model_name="test", protocol=protocol,
                            endpoint="http://gateway.test/path?token=url-secret", api_key="test-secret", **kwargs)


def service(handler):
    return RerankService(client_factory=lambda timeout: httpx.AsyncClient(transport=httpx.MockTransport(handler), timeout=timeout))


@pytest.mark.parametrize("protocol", ["jina_v1", "cohere_v2"])
def test_wire_protocol_and_strict_subset(protocol, caplog):
    calls = []
    def handler(req):
        calls.append(req)
        data = json.loads(req.content)
        assert data["model"] == "test" and data["documents"] == ["document 0", "document 1", "document 2"]
        assert data["top_n"] == 2 and ("return_documents" in data) == (protocol == "jina_v1")
        assert req.headers["authorization"] == "Bearer test-secret"
        return httpx.Response(200, json={"results": [{"index": 2, "relevance_score": 0.8, "document": "fake"}, {"index": 0, "relevance_score": 0.5}], "meta": {"billed_units": {"input_tokens": 7}}})
    with caplog.at_level(logging.DEBUG):
        result = service(handler).execute(request(), resolution(protocol))
    assert result.status == "ok" and [x["candidate_id"] for x in result.items] == ["2", "0"]
    assert len(calls) == 1 and "fake" not in repr(result)
    assert "url-secret" not in caplog.text and "test-secret" not in caplog.text
    assert "url-secret" not in repr(resolution())
    if protocol == "cohere_v2":
        assert result.input_tokens == 7 and result.output_tokens is None


def test_missing_subset_and_bad_indices_fail_closed():
    for rows in ([{"index": 0, "relevance_score": 1}],
                 [{"index": 0, "relevance_score": 1}, {"index": 0, "relevance_score": 0}],
                 [{"index": 0, "relevance_score": float("nan")}, {"index": 1, "relevance_score": 0}]):
        result = service(lambda req: httpx.Response(200, json={"results": rows})).execute(request(), resolution())
        assert result.status == "degraded" and result.items == ()


def test_limits_and_retries_enforced_before_send():
    calls = []
    svc = service(lambda req: calls.append(req) or httpx.Response(500))
    req = request()
    req["max_retries"] = 1
    assert svc.execute(req, resolution()).sent_calls == 0
    req = request()
    req["candidates"][0]["text"] = "😀" * 2000
    assert svc.execute(req, resolution()).sent_calls == 0
    assert svc.execute(request(), resolution(max_candidates=2)).sent_calls == 0
    assert not calls


class SlowStream(httpx.AsyncByteStream):
    async def __aiter__(self):
        while True:
            await asyncio.sleep(.03)
            yield b" "


def test_absolute_deadline_stops_trickling_body():
    req = request()
    req["timeout_ms"] = 150
    start = time.monotonic()
    result = service(lambda req: httpx.Response(200, stream=SlowStream())).execute(req, resolution())
    assert time.monotonic() - start < .7
    assert result.status == "degraded" and result.degraded_reasons == ("rerank_timeout",)


def test_response_size_is_bounded():
    result = service(lambda req: httpx.Response(200, content=b"x" * (MAX_RESPONSE_BYTES + 1))).execute(request(), resolution())
    assert result.degraded_reasons == ("rerank_response_too_large",)


def test_rejects_encoded_response_and_reserved_headers():
    calls = []
    def handler(req):
        calls.append(req)
        assert req.headers["accept-encoding"] == "identity"
        return httpx.Response(200, headers={"Content-Encoding": "gzip"}, stream=SlowStream())
    svc = service(handler)
    assert svc.execute(request(), resolution()).status == "degraded"
    assert svc.execute(request(), resolution(extra_headers={"authorization": "secret"})).sent_calls == 0
    assert len(calls) == 1


def test_blocked_workers_hold_slots_and_never_send_after_deadline():
    owner = contextvars.ContextVar("test_rerank_owner")
    release = threading.Event()
    all_started = threading.Event()
    lock = threading.Lock()
    observed = []
    sends = []
    outcomes = []

    def factory(timeout):
        with lock:
            observed.append(owner.get())
            if len(observed) == 4:
                all_started.set()
        release.wait(3)
        return httpx.AsyncClient(transport=httpx.MockTransport(
            lambda req: sends.append(req) or httpx.Response(200, json={})), timeout=timeout)

    svc = RerankService(client_factory=factory)
    def call(index):
        owner.set(f"owner-{index}")
        req = request()
        req["timeout_ms"] = 400
        outcomes.append(svc.execute(req, resolution()))

    callers = [threading.Thread(target=call, args=(i,)) for i in range(4)]
    try:
        for caller in callers:
            caller.start()
        assert all_started.wait(2)
        for caller in callers:
            caller.join(2)
        assert all(not caller.is_alive() for caller in callers)
        assert len(outcomes) == 4
        assert all(o.degraded_reasons == ("rerank_timeout",) and o.sent_calls == 0 for o in outcomes)
        busy = svc.execute(request(), resolution())
        assert busy.degraded_reasons == ("rerank_busy",) and busy.sent_calls == 0
        assert set(observed) == {f"owner-{i}" for i in range(4)}
    finally:
        release.set()
        for caller in callers:
            caller.join(2)
    # Wait for the workers, which outlive their timed-out callers, to release
    # their slots before returning to the rest of the suite.
    end = time.monotonic() + 2
    acquired = 0
    while time.monotonic() < end:
        acquired = 0
        while acquired < 4 and _request_slots.acquire(blocking=False):
            acquired += 1
        for _ in range(acquired):
            _request_slots.release()
        if acquired == 4:
            break
        time.sleep(.01)
    assert acquired == 4
    assert not sends
