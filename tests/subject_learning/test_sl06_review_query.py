"""Regression tests for scope and return-time retrieval boundaries."""
import pytest

from deeptutor.subjects.learning import (
    query_service,
    retrieval_context,
    retrieval_snapshot,
    retrieval_sources,
)
from deeptutor.subjects.workbench_errors import WorkbenchError


@pytest.fixture(autouse=True)
def no_live_retrieval(monkeypatch):
    async def fake(*args, **kwargs):
        return {"candidates": [], "degraded_reasons": [], "wire_calls": 0}
    monkeypatch.setattr(retrieval_sources, "fetch_raw_candidates", fake)


def _query(cursor=None):
    return {"query": "Explain the difference between speed and velocity.",
            "filters": {"course_node_ids": [], "material_ids": [], "kinds": [],
                        "roles": [], "years": [], "terms": []},
            "mode": "factual", "limit": 1, "cursor": cursor}


def test_empty_mount_does_not_load_snapshot(sl06_benchmark, monkeypatch):
    subject = sl06_benchmark["subjects"]["science"]["subject_id"]
    monkeypatch.setattr(retrieval_snapshot, "get_snapshot", lambda *a, **k: pytest.fail("empty mount read content"))
    result = query_service.query(subject, query=_query(), mounted_refs=[])
    assert result["query_result"]["results"] == []
    assert "no_mounted_kb" in result["query_result"]["degraded_reasons"]


def test_cached_results_revalidate_and_cursor_binds_scope(sl06_benchmark, monkeypatch):
    subject = sl06_benchmark["subjects"]["science"]["subject_id"]
    query_service.clear_cache()
    first = query_service.query(subject, query=_query(), owner_scope="one")
    assert first["next_cursor"]
    with pytest.raises(WorkbenchError):
        query_service.query(subject, query=_query(first["next_cursor"]), owner_scope="two")
    monkeypatch.setattr(retrieval_context, "_authorized_names", lambda _: set())
    second = query_service.query(subject, query=_query(), owner_scope="one")
    assert second["query_result"]["results"] == []
    assert "source_stale_filtered" in second["query_result"]["degraded_reasons"]


def test_question_expansion_requires_every_part_within_allowed_units(sl06_benchmark):
    subject = sl06_benchmark["subjects"]["science"]["subject_id"]
    from tests.subject_learning.test_sl_06_03 import _create_question
    question = _create_question(subject)
    snapshot = retrieval_snapshot.get_snapshot(subject, force=True)
    unit = next(u for u in snapshot["units"] if u["block_id"] == "sci-main-b1")
    rows, _, _ = retrieval_context.expand_results(subject, snapshot,
        [{"unit_id": unit["unit_id"], "matched_by": ["keyword"]}], intent="question",
        allowed_unit_ids={unit["unit_id"]})
    assert rows and rows[0]["entity_ref"]["kind"] == "material"
    assert question["id"] not in str(rows)


def test_mount_scope_filters_before_expansion_and_binds_cursor(sl06_benchmark):
    subject = sl06_benchmark["subjects"]["science"]["subject_id"]
    snapshot = retrieval_snapshot.get_snapshot(subject)
    refs = sorted({row["kb_ref"] for row in snapshot["materials"].values()})
    assert len(refs) >= 2
    all_result = query_service.query(subject, query=_query())
    assert all_result["next_cursor"]
    with pytest.raises(WorkbenchError):
        query_service.query(subject, query=_query(all_result["next_cursor"]), mounted_refs=[refs[0]])
    result = query_service.query(subject, query=_query(), mounted_refs=[refs[0]])
    for row in result["query_result"]["results"]:
        for citation in row["citations"]:
            assert snapshot["materials"][citation["material_id"]]["kb_ref"] == refs[0]


def test_default_raw_candidates_use_current_unique_unit(sl06_benchmark, monkeypatch):
    subject = sl06_benchmark["subjects"]["science"]["subject_id"]
    snapshot = retrieval_snapshot.get_snapshot(subject)
    unit = next(u for u in snapshot["units"] if u["block_id"] == "sci-main-b2")
    material = snapshot["materials"][unit["material_id"]]
    seen = []
    async def fake(subject_id, text, *, allowed_kb_refs, concurrency, deadline_monotonic):
        assert isinstance(deadline_monotonic, float)
        seen.append(allowed_kb_refs)
        return {"wire_calls": 1, "degraded_reasons": [], "candidates": [{
            "path": "vector", "rank": 1, "text": unit["text"],
            "material_id": unit["material_id"], "material_revision": unit["material_revision"],
            "text_revision": unit["text_revision"],
            "effective_text_signature": unit["effective_text_signature"],
            "scope": {"subject_id": subject, "owner_scope": snapshot["owner_scope"],
                      "kb_ref": material["kb_ref"], "kb_name": material["kb_name"]}}]}
    monkeypatch.setattr(retrieval_sources, "fetch_raw_candidates", fake)
    query_service.clear_cache()
    result = query_service.query(subject, query=_query(), mounted_refs=[material["kb_ref"]])
    assert seen == [{material["kb_ref"]}]
    assert result["query_result"]["usage"]["wire_calls"] == 1
    assert any("vector" in row["matched_by"] for row in result["query_result"]["results"])


def test_query_usage_accepts_unknown_and_rejects_invalid_counts(sl06_benchmark):
    from deeptutor.subjects.learning import contracts
    subject = sl06_benchmark["subjects"]["science"]["subject_id"]
    query_service.clear_cache()
    result = query_service.query(subject, query=_query())["query_result"]
    result["usage"]["wire_calls"] = None
    assert contracts.validate_query_result(result)["usage"]["wire_calls"] is None
    for bad in (-1, True):
        result["usage"]["wire_calls"] = bad
        with pytest.raises(contracts.ContractViolation):
            contracts.validate_query_result(result)


def test_raw_bridge_deadline_bounded_workers_and_context(monkeypatch):
    import asyncio
    import contextvars
    import threading
    import time

    owner = contextvars.ContextVar("test_owner", default="missing")
    release = threading.Event()
    entered = []
    lock = threading.Lock()
    async def blocked(subject_id, text, *, allowed_kb_refs, concurrency, deadline_monotonic):
        assert concurrency == 1
        assert isinstance(deadline_monotonic, float)
        def worker():
            # Capture context in the coroutine, since generic run_in_executor
            # itself does not propagate ContextVars into its worker.
            with lock:
                entered.append((subject_id, text, captured))
            release.wait(2)
        captured = owner.get()
        await asyncio.get_running_loop().run_in_executor(None, worker)
        return {"candidates": [], "degraded_reasons": [], "wire_calls": 0}
    monkeypatch.setattr(retrieval_sources, "fetch_raw_candidates", blocked)
    monkeypatch.setattr(query_service, "RAW_DEADLINE_SECONDS", 0.05)
    snapshot = {"materials": {"m": {"kb_ref": "ref"}},
                "units": [{"unit_id": "u", "material_id": "m"}]}
    try:
        for i in range(4):
            owner.set(f"owner-{i}")
            start = time.monotonic()
            _, reasons, _ = query_service._raw_candidates(f"s{i}", snapshot, f"q{i}", {"u"})
            assert time.monotonic() - start < 0.25
            assert "raw_retrieval_degraded" in reasons
        assert len(entered) == 4
        start = time.monotonic()
        _, reasons, _ = query_service._raw_candidates("extra", snapshot, "extra", {"u"})
        assert time.monotonic() - start < 0.1
        assert "raw_retrieval_busy" in reasons
        assert entered == [(f"s{i}", f"q{i}", f"owner-{i}") for i in range(4)]
    finally:
        release.set()
    # No queued request may start after a timed-out request leaves the caller.
    time.sleep(0.1)
    assert len(entered) == 4
