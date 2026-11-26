from concurrent.futures import ThreadPoolExecutor
from contextvars import copy_context
from dataclasses import replace
import threading
import time

from deeptutor.services.rerank.config import RerankResolution
from deeptutor.services.rerank.service import RerankOutcome
from deeptutor.subjects.learning import query_service, rerank_policy, retrieval_sources
from tests.subject_learning.test_sl_07_04 import _catalog, _install, _query, _server


def resolution(**changes):
    return replace(RerankResolution(profile_id="p", model_id="m", model_name="model", protocol="jina_v1", endpoint="http://127.0.0.1:9", api_key=""), **changes)


def test_signature_covers_actual_model_version_and_credentials():
    base = resolution()
    signature = rerank_policy.rerank_signature(base)
    for change in ({"model_name": "other"}, {"api_version": "v2"}, {"api_key": "new"}, {"top_n": 1}, {"max_candidates": 2}):
        assert rerank_policy.rerank_signature(replace(base, **change)) != signature


def test_smaller_budgets_and_invalid_provider_subset_preserve_original():
    rows = [{"unit_id": str(i), "matched_by": ["keyword"]} for i in range(4)]
    units = {str(i): {"text": "a" * 100} for i in range(4)}
    class Service:
        def execute(self, request, config):
            assert len(request["candidates"]) == 2
            assert sum(c["estimated_tokens"] for c in request["candidates"]) + 1 <= 5
            assert all(c["estimated_tokens"] <= 3 for c in request["candidates"])
            return RerankOutcome(status="ok", items=({"candidate_id": "1", "score": 1.0},), allow_subset=True, sent_calls=1)
    decision = rerank_policy.apply_rerank(resolution(max_candidates=2, max_input_tokens=5, max_per_candidate_tokens=3), query="q", ranked=rows, units=units, service=Service())
    assert list(decision.ranked) == rows
    assert "rerank_invalid_response" in decision.degraded_reasons


def test_switch_reuses_unknown_base_usage_and_concurrent_calls_once(sl06_benchmark, monkeypatch):
    subject = sl06_benchmark["subjects"]["science"]["subject_id"]
    raw_calls = []
    async def raw(*args, **kwargs):
        raw_calls.append(1)
        return {"candidates": [], "degraded_reasons": [], "wire_calls": None}
    monkeypatch.setattr(retrieval_sources, "fetch_raw_candidates", raw)
    query_service.clear_cache()
    _install(monkeypatch, _catalog(False, "http://127.0.0.1:9"))
    q = _query("Explain the difference between speed and velocity.")
    first = query_service.query(subject, query=q)
    assert first["query_result"]["usage"]["wire_calls"] is None
    def handler(body, count):
        time.sleep(.1)
        return 200, {"results": [{"index": i, "relevance_score": float(i)} for i in range(len(body["documents"]))]}
    with _server(handler) as (endpoint, calls):
        _install(monkeypatch, _catalog(True, endpoint))
        barrier = threading.Barrier(2)
        def run():
            barrier.wait()
            return query_service.query(subject, query=q)
        with ThreadPoolExecutor(max_workers=2) as executor:
            futures = [executor.submit(copy_context().run, run) for _ in range(2)]
            pages = [f.result() for f in futures]
        assert len(calls) == 1
        assert len(raw_calls) == 1
        assert sorted(p["query_result"]["usage"]["wire_calls"] for p in pages) == [0, 1]
        assert sorted(p["rerank"]["calls"] for p in pages) == [0, 1]


def test_utf8_budget_includes_query_and_keeps_original_text():
    rows = [{"unit_id": "a", "matched_by": ["keyword"]}, {"unit_id": "b", "matched_by": ["keyword"]}]
    units = {"a": {"text": "汉😀x"}, "b": {"text": "ééz"}}
    original = {key: dict(value) for key, value in units.items()}
    class Service:
        def execute(self, request, config):
            assert request["query"] == "字"
            candidates = request["candidates"]
            assert [row["text"] for row in candidates] == ["汉", "é"]
            assert [row["estimated_tokens"] for row in candidates] == [3, 2]
            assert len(request["query"].encode("utf-8")) + sum(row["estimated_tokens"] for row in candidates) == 8
            return RerankOutcome(status="ok", items=tuple({"candidate_id": row["candidate_id"], "score": 1.0} for row in candidates), sent_calls=1)
    decision = rerank_policy.apply_rerank(resolution(max_input_tokens=8, max_per_candidate_tokens=5), query="字", ranked=rows, units=units, service=Service())
    assert units == original
    assert list(decision.ranked) == rows
    assert "rerank_budget_truncated" in decision.degraded_reasons


def test_query_consuming_budget_sends_nothing():
    class Service:
        def execute(self, request, config):
            raise AssertionError("budget exhausted before sending")
    rows = [{"unit_id": "a", "matched_by": ["keyword"]}]
    decision = rerank_policy.apply_rerank(resolution(max_input_tokens=3), query="汉", ranked=rows, units={"a": {"text": "x"}}, service=Service())
    assert list(decision.ranked) == rows
    assert decision.calls == 0
    assert "rerank_no_candidates" in decision.degraded_reasons


def test_failed_rerank_is_retried_only_on_next_query_with_base_reused(sl06_benchmark, monkeypatch):
    subject = sl06_benchmark["subjects"]["science"]["subject_id"]
    raw_calls = []
    async def raw(*args, **kwargs):
        raw_calls.append(1)
        return {"candidates": [], "degraded_reasons": [], "wire_calls": 2}
    monkeypatch.setattr(retrieval_sources, "fetch_raw_candidates", raw)
    query_service.clear_cache()
    def handler(body, count):
        if count == 1:
            return 429, {"error": "temporary"}
        return 200, {"results": [{"index": i, "relevance_score": float(i)} for i in range(len(body["documents"]))]}
    with _server(handler) as (endpoint, calls):
        _install(monkeypatch, _catalog(True, endpoint))
        q = _query("Explain the difference between speed and velocity.")
        first = query_service.query(subject, query=q)
        assert len(calls) == 1
        assert first["rerank"]["status"] == "degraded"
        assert first["query_result"]["usage"]["wire_calls"] == 3
        second = query_service.query(subject, query=q)
        assert len(calls) == 2
        assert second["rerank"]["status"] == "ok"
        assert second["query_result"]["usage"]["wire_calls"] == 1
        assert len(raw_calls) == 1
        third = query_service.query(subject, query=q)
        assert len(calls) == 2
        assert third["rerank"]["calls"] == 0
        assert third["query_result"]["usage"]["wire_calls"] == 0


def test_cached_rerank_does_not_repeat_provider_usage(sl06_benchmark, monkeypatch):
    subject = sl06_benchmark["subjects"]["science"]["subject_id"]
    async def raw(*args, **kwargs):
        return {"candidates": [], "degraded_reasons": [], "wire_calls": 0}
    monkeypatch.setattr(retrieval_sources, "fetch_raw_candidates", raw)
    query_service.clear_cache()
    def handler(body, count):
        return 200, {"results": [{"index": i, "relevance_score": float(i)} for i in range(len(body["documents"]))], "usage": {"total_tokens": 123}}
    with _server(handler) as (endpoint, calls):
        _install(monkeypatch, _catalog(True, endpoint))
        q = _query("Explain the difference between speed and velocity.")
        first = query_service.query(subject, query=q)
        assert first["rerank"]["calls"] == 1
        assert first["rerank"]["input_tokens"] == 123
        assert first["rerank"]["usage_source"] == "provider_reported"
        replay = query_service.query(subject, query=q)
        assert len(calls) == 1
        assert replay["rerank"]["calls"] == 0
        assert replay["rerank"]["input_tokens"] is None
        assert replay["rerank"]["output_tokens"] is None
        assert replay["rerank"]["usage_source"] == "unavailable"
        assert replay["rerank"]["elapsed_ms"] == 0
        assert replay["query_result"]["usage"]["wire_calls"] == 0
        assert replay["query_result"]["usage"]["reused_units"] > 0
