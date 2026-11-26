from __future__ import annotations

from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import threading

import pytest

from deeptutor.services.rerank.config import RerankResolution
from deeptutor.services.rerank.service import RerankService


@contextmanager
def _server(response_factory):
    calls: list[dict] = []

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):  # noqa: N802
            length = int(self.headers.get("Content-Length") or 0)
            body = json.loads(self.rfile.read(length) or b"{}")
            calls.append({"path": self.path, "headers": dict(self.headers), "body": body})
            status, payload, headers = response_factory(body, len(calls))
            raw = payload if isinstance(payload, bytes) else json.dumps(payload).encode()
            self.send_response(status)
            for key, value in headers.items():
                self.send_header(key, value)
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def log_message(self, *args):
            return

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_port}/rerank", calls
    finally:
        server.shutdown()
        thread.join(timeout=2)
        server.server_close()


def _resolution(endpoint: str, protocol: str = "jina_v1") -> RerankResolution:
    return RerankResolution(
        profile_id="p1",
        model_id="m1",
        model_name="synthetic-reranker",
        protocol=protocol,
        endpoint=endpoint,
        api_key="sk-protocol-test",
        extra_headers={"X-Test": "yes"},
    )


def _request(protocol: str = "jina_v1", *, top_n=2, timeout_ms=1000):
    return {
        "protocol": protocol,
        "profile_id": "p1",
        "model_id": "m1",
        "query": "Which sentence is relevant?",
        "candidates": [
            {"candidate_id": "a", "text": "Relevant synthetic sentence.", "estimated_tokens": 5},
            {"candidate_id": "b", "text": "Irrelevant synthetic weather.", "estimated_tokens": 4},
            {"candidate_id": "c", "text": "Another candidate.", "estimated_tokens": 3},
        ],
        "top_n": top_n,
        "timeout_ms": timeout_ms,
        "max_retries": 0,
    }


def test_jina_body_headers_and_result_mapping_ignore_fake_document_text():
    def reply(body, _count):
        assert body["model"] == "synthetic-reranker"
        assert body["query"].startswith("Which sentence")
        assert body["documents"] == ["Relevant synthetic sentence.", "Irrelevant synthetic weather.", "Another candidate."]
        assert body["return_documents"] is False
        assert body["top_n"] == 2
        return 200, {
            "model": "synthetic-reranker",
            "usage": {"total_tokens": 12},
            "results": [
                {"index": 1, "relevance_score": 0.2, "document": {"text": "ATTACKER BODY"}},
                {"index": 0, "relevance_score": 0.9},
            ],
        }, {"Content-Type": "application/json"}

    with _server(reply) as (endpoint, calls):
        outcome = RerankService().execute(_request("jina_v1"), _resolution(endpoint))
    assert outcome.status == "ok"
    assert outcome.sent_calls == 1
    assert outcome.items == ({"candidate_id": "a", "score": 0.9}, {"candidate_id": "b", "score": 0.2})
    assert outcome.allow_subset is True
    assert outcome.input_tokens == 12
    assert outcome.output_tokens is None
    assert outcome.usage_source == "provider_reported"
    assert calls[0]["path"] == "/rerank"
    assert calls[0]["headers"]["Authorization"] == "Bearer sk-protocol-test"
    assert calls[0]["headers"]["X-Test"] == "yes"
    assert "ATTACKER BODY" not in repr(outcome)
    assert "sk-protocol-test" not in repr(outcome)
    assert "sk-protocol-test" not in repr(_resolution(endpoint))


def test_cohere_body_uses_no_jina_only_field_and_reports_unknown_usage():
    def reply(body, _count):
        assert "return_documents" not in body
        return 200, {
            "id": "run-1",
            "results": [{"index": 0, "relevance_score": 0.88}, {"index": 1, "relevance_score": 0.4}],
            "meta": {"billed_units": {"search_units": 1}},
        }, {"Content-Type": "application/json"}

    with _server(reply) as (endpoint, calls):
        outcome = RerankService().execute(_request("cohere_v2"), _resolution(endpoint, "cohere_v2"))
    assert outcome.status == "ok"
    assert outcome.items == ({"candidate_id": "a", "score": 0.88}, {"candidate_id": "b", "score": 0.4})
    assert outcome.input_tokens is None
    assert outcome.usage_source == "unavailable"
    assert "max_tokens_per_doc" not in calls[0]["body"]


@pytest.mark.parametrize(
    ("payload", "reason"),
    [
        ({"results": [{"index": 0, "relevance_score": 0.1}, {"index": 0, "relevance_score": 0.2}]}, "invalid_index"),
        ({"results": [{"index": 99, "relevance_score": 0.1}]}, "invalid_index"),
        ({"results": [{"index": 0, "relevance_score": float("nan")}]}, "invalid_score"),
        ({"results": []}, "invalid_response"),
        ({}, "invalid_response"),
        ({"results": [{"index": 0}]}, "invalid_score"),
    ],
)
def test_malformed_rerank_responses_degrade_without_changing_candidates(payload, reason):
    def reply(_body, _count):
        raw = json.dumps(payload)
        return 200, raw, {"Content-Type": "application/json"}

    with _server(reply) as (endpoint, _calls):
        outcome = RerankService().execute(_request("jina_v1"), _resolution(endpoint))
    assert outcome.status == "degraded"
    assert outcome.sent_calls == 1
    assert outcome.items == ()
    assert "rerank_invalid_response" in outcome.degraded_reasons


def test_top_n_subset_is_explicit_and_full_result_requires_all_when_no_top_n():
    def subset(_body, _count):
        return 200, {"results": [{"index": 1, "relevance_score": 0.7}, {"index": 0, "relevance_score": 0.5}]}, {"Content-Type": "application/json"}

    with _server(subset) as (endpoint, _calls):
        outcome = RerankService().execute(_request("jina_v1", top_n=2), _resolution(endpoint))
    assert outcome.status == "ok"
    assert outcome.allow_subset is True

    with _server(subset) as (endpoint, _calls):
        outcome = RerankService().execute(_request("jina_v1", top_n=None), _resolution(endpoint))
    assert outcome.status == "degraded"
    assert "rerank_invalid_response" in outcome.degraded_reasons


def test_429_no_retry_and_redirect_credentials_not_forwarded():
    redirect_target = {"hits": 0}

    def limited(_body, _count):
        return 429, {"error": "slow down"}, {"Content-Type": "application/json"}

    with _server(limited) as (endpoint, calls):
        outcome = RerankService().execute(_request("jina_v1"), _resolution(endpoint))
    assert outcome.status == "degraded"
    assert outcome.sent_calls == 1
    assert "rerank_rate_limited" in outcome.degraded_reasons
    assert len(calls) == 1

    def redirect(_body, _count):
        return 307, {"location": "http://127.0.0.1:1/steal"}, {"Location": "http://127.0.0.1:1/steal"}

    with _server(redirect) as (endpoint, calls):
        outcome = RerankService().execute(_request("jina_v1"), _resolution(endpoint))
    assert outcome.status == "degraded"
    assert outcome.sent_calls == 1
    assert "rerank_redirect_rejected" in outcome.degraded_reasons
    assert len(calls) == 1
    assert redirect_target["hits"] == 0


def test_timeout_is_bounded_and_no_second_send():
    import time

    def slow(_body, _count):
        time.sleep(0.5)
        return 200, {"results": [{"index": 0, "relevance_score": 0.9}]}, {"Content-Type": "application/json"}

    with _server(slow) as (endpoint, calls):
        started = time.monotonic()
        outcome = RerankService().execute(_request("jina_v1", timeout_ms=100), _resolution(endpoint))
        elapsed = time.monotonic() - started
    assert outcome.status == "degraded"
    assert outcome.sent_calls == 1
    assert "rerank_timeout" in outcome.degraded_reasons
    assert elapsed < 1.5
    assert len(calls) == 1


def test_error_response_does_not_leak_key_or_body():
    def auth_fail(_body, _count):
        return 401, {"error": "bad key sk-protocol-test"}, {"Content-Type": "application/json"}

    with _server(auth_fail) as (endpoint, _calls):
        outcome = RerankService().execute(_request("jina_v1"), _resolution(endpoint))
    assert outcome.status == "degraded"
    assert "sk-protocol-test" not in repr(outcome)
    assert "bad key" not in repr(outcome)
