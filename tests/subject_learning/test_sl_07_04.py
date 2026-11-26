from __future__ import annotations

from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import threading
from typing import Any, Mapping

import pytest

from deeptutor.services.rerank.config import RerankResolution
from deeptutor.services.rerank.service import RerankOutcome
from deeptutor.subjects.learning import query_service, rerank_policy, retrieval_sources
from tests.phase1 import helpers


def _query(text: str, **overrides):
    value = {
        "query": text,
        "filters": {
            "course_node_ids": [], "material_ids": [], "kinds": [],
            "roles": [], "years": [], "terms": [],
        },
        "mode": "factual",
        "limit": 10,
        "cursor": None,
    }
    value.update(overrides)
    return value


def _catalog(enabled: bool, endpoint: str, *, protocol: str = "jina_v1") -> dict[str, Any]:
    return {
        "version": 1,
        "services": {
            "rerank": {
                "enabled": enabled,
                "active_profile_id": "rp",
                "active_model_id": "rm",
                "profiles": [
                    {
                        "id": "rp",
                        "name": "local protocol",
                        "binding": protocol,
                        "base_url": endpoint,
                        "api_key": "",
                        "extra_headers": {},
                        "models": [{"id": "rm", "name": "local", "model": "synthetic-reranker"}],
                    }
                ],
            }
        },
    }


class FakeCatalog:
    def __init__(self, catalog: dict[str, Any]):
        self.catalog = catalog

    def load(self) -> dict[str, Any]:
        return self.catalog


@contextmanager
def _server(handler):
    calls: list[dict[str, Any]] = []

    class H(BaseHTTPRequestHandler):
        def do_POST(self):  # noqa: N802
            raw = self.rfile.read(int(self.headers.get("Content-Length") or 0))
            body = json.loads(raw or b"{}")
            calls.append({"body": body, "headers": dict(self.headers)})
            status, payload = handler(body, len(calls))
            data = json.dumps(payload).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def log_message(self, *args):
            return

    server = ThreadingHTTPServer(("127.0.0.1", 0), H)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        with helpers.block_external_network(
            allow_endpoints=[("127.0.0.1", server.server_port)]
        ):
            yield f"http://127.0.0.1:{server.server_port}/rerank", calls
    finally:
        server.shutdown()
        thread.join(timeout=2)
        server.server_close()


def _install(monkeypatch, catalog: dict[str, Any]) -> None:
    monkeypatch.setattr(
        "deeptutor.services.rerank.config.get_model_catalog_service",
        lambda: FakeCatalog(catalog),
    )


def _ids(page: Mapping[str, Any]) -> list[str]:
    return [row["result_id"] for row in page["query_result"]["results"]]


def test_disabled_has_zero_calls_and_failure_preserves_full_base_order(sl06_benchmark, monkeypatch):
    subject = sl06_benchmark["subjects"]["science"]["subject_id"]
    query = "Explain the difference between speed and velocity."
    calls = {"raw": 0}

    async def raw_fixture(*args, **kwargs):
        calls["raw"] += 1
        return {"candidates": [], "degraded_reasons": [], "wire_calls": 0}

    monkeypatch.setattr(retrieval_sources, "fetch_raw_candidates", raw_fixture)
    disabled = _catalog(False, "http://127.0.0.1:9/rerank")
    _install(monkeypatch, disabled)
    query_service.clear_cache()
    baseline = query_service.query(subject, query=_query(query))
    assert baseline["query_result"]["results"]
    assert "rerank" not in baseline
    assert calls["raw"] == 1

    def fail(_body, _count):
        return 429, {"error": "rate limited"}

    with _server(fail) as (endpoint, server_calls):
        _install(monkeypatch, _catalog(True, endpoint))
        query_service.clear_cache()
        degraded = query_service.query(subject, query=_query(query))
    assert _ids(degraded) == _ids(baseline)
    assert degraded["rerank"]["calls"] == 1
    assert degraded["rerank"]["status"] == "degraded"
    assert "rerank_rate_limited" in degraded["query_result"]["degraded_reasons"]
    assert len(server_calls) == 1


def test_enabled_success_reorders_only_ids_and_switching_config_reuses_base(sl06_benchmark, monkeypatch):
    subject = sl06_benchmark["subjects"]["science"]["subject_id"]
    query = "Explain the difference between speed and velocity."
    raw_calls = {"n": 0}

    async def raw_fixture(*args, **kwargs):
        raw_calls["n"] += 1
        return {"candidates": [], "degraded_reasons": [], "wire_calls": 0}

    monkeypatch.setattr(retrieval_sources, "fetch_raw_candidates", raw_fixture)
    _install(monkeypatch, _catalog(False, "http://127.0.0.1:9/rerank"))
    query_service.clear_cache()
    base = query_service.query(subject, query=_query(query))
    base_ids = _ids(base)
    assert len(base_ids) >= 2

    def reverse(_body, _count):
        count = len(_body["documents"])
        return 200, {
            "results": [
                {"index": index, "relevance_score": float(index), "document": {"text": "FAKE BODY"}}
                for index in range(count - 1, -1, -1)
            ]
        }

    with _server(reverse) as (endpoint, server_calls):
        _install(monkeypatch, _catalog(True, endpoint))
        # Same base generation/query; only rerank config changes.
        reranked = query_service.query(subject, query=_query(query))
        assert raw_calls["n"] == 1  # base retrieval cache was reused
        assert reranked["rerank"]["calls"] == 1
        assert reranked["rerank"]["status"] == "ok"
        assert "FAKE BODY" not in json.dumps(reranked)
        assert set(_ids(reranked)) == set(base_ids)
        assert _ids(reranked) != base_ids
        assert len(server_calls) == 1

        # Disabling must reuse the same base retrieval and restore the base order.
        _install(monkeypatch, _catalog(False, endpoint))
        disabled_again = query_service.query(subject, query=_query(query))
        assert raw_calls["n"] == 1
        assert "rerank" not in disabled_again
        assert _ids(disabled_again) == base_ids
        assert len(server_calls) == 1


def test_unknown_raw_usage_stays_unknown_but_rerank_call_is_separate(sl06_benchmark, monkeypatch):
    subject = sl06_benchmark["subjects"]["science"]["subject_id"]

    async def raw_unknown(*args, **kwargs):
        return {"candidates": [], "degraded_reasons": [], "wire_calls": None}

    monkeypatch.setattr(retrieval_sources, "fetch_raw_candidates", raw_unknown)

    def ok(body, _count):
        return 200, {"results": [{"index": 0, "relevance_score": 1.0}]}

    with _server(ok) as (endpoint, _calls):
        _install(monkeypatch, _catalog(True, endpoint))
        query_service.clear_cache()
        page = query_service.query(subject, query=_query("velocity"))
    assert page["query_result"]["usage"]["wire_calls"] is None
    assert page["rerank"]["calls"] == 1
    assert page["rerank"]["usage_source"] == "unavailable"


def test_exact_match_is_not_demoted_by_provider_scores():
    resolution = RerankResolution(
        profile_id="p", model_id="m", model_name="m", protocol="jina_v1",
        endpoint="http://127.0.0.1:9/rerank", api_key="",
    )

    class Service:
        def execute(self, _request, _resolution):
            return RerankOutcome(
                status="ok",
                items=(
                    {"candidate_id": "b", "score": 99.0},
                    {"candidate_id": "exact", "score": 1.0},
                ),
                sent_calls=1,
                protocol="jina_v1",
                profile_id="p",
                model_id="m",
                allow_subset=False,
            )

    ranked = [
        {"unit_id": "exact", "matched_by": ["exact"]},
        {"unit_id": "b", "matched_by": ["keyword"]},
    ]
    decision = rerank_policy.apply_rerank(
        resolution,
        query="chapter 1 problem 2",
        ranked=ranked,
        units={
            "exact": {"text": "exact target", "unit_id": "exact"},
            "b": {"text": "other", "unit_id": "b"},
        },
        service=Service(),
    )
    assert [row["unit_id"] for row in decision.ranked] == ["exact", "b"]


def test_top_n_subset_keeps_remaining_candidates_in_base_order():
    resolution = RerankResolution(
        profile_id="p", model_id="m", model_name="m", protocol="cohere_v2",
        endpoint="http://127.0.0.1:9/rerank", api_key="", top_n=2,
    )

    class Service:
        def execute(self, _request, _resolution):
            return RerankOutcome(
                status="ok",
                items=(
                    {"candidate_id": "b", "score": 0.9},
                    {"candidate_id": "a", "score": 0.8},
                ),
                sent_calls=1,
                protocol="cohere_v2",
                profile_id="p",
                model_id="m",
                allow_subset=True,
            )

    rows = [
        {"unit_id": "a", "matched_by": ["keyword"]},
        {"unit_id": "b", "matched_by": ["keyword"]},
        {"unit_id": "c", "matched_by": ["keyword"]},
    ]
    decision = rerank_policy.apply_rerank(
        resolution,
        query="q",
        ranked=rows,
        units={row["unit_id"]: {"text": row["unit_id"], "unit_id": row["unit_id"]} for row in rows},
        service=Service(),
    )
    assert [row["unit_id"] for row in decision.ranked] == ["b", "a", "c"]


def test_cursor_is_bound_to_rerank_configuration(sl06_benchmark, monkeypatch):
    from deeptutor.subjects.workbench_errors import WorkbenchError

    subject = sl06_benchmark["subjects"]["science"]["subject_id"]
    query = "Explain the difference between speed and velocity."
    _install(monkeypatch, _catalog(False, "http://127.0.0.1:9/rerank"))
    query_service.clear_cache()
    first = query_service.query(subject, query=_query(query, limit=1))
    assert first["next_cursor"]
    # Enabling a different final-sort configuration invalidates the cursor
    # before any provider call can happen.
    _install(monkeypatch, _catalog(True, "http://127.0.0.1:9/rerank"))
    with pytest.raises(WorkbenchError):
        query_service.query(subject, query=_query(query, limit=1, cursor=first["next_cursor"]))
