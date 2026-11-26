"""SL-06-04: shared query service, page envelope, cursor/cache and API."""

from __future__ import annotations

import asyncio
import hashlib
import json
from pathlib import Path

from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
import pytest

from deeptutor.api.routers import subject_learning
from deeptutor.api.routers.auth import require_auth
from deeptutor.subjects import material_catalog, store
from deeptutor.subjects.learning import contracts, query_service, retrieval_sources
from deeptutor.subjects.workbench_errors import WorkbenchError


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


def _tree_digest(root: Path) -> str:
    rows = []
    for path in sorted(root.rglob("*")):
        if path.is_file():
            rows.append((str(path.relative_to(root)), hashlib.sha256(path.read_bytes()).hexdigest()))
    return hashlib.sha256(json.dumps(rows, sort_keys=True).encode()).hexdigest()


def test_query_service_contract_coverage_and_no_side_effects(sl06_benchmark, monkeypatch):
    # Exercise the real default-provider seam without external embedding calls.
    # Production retrieval may report unknown wire usage; this controlled seam
    # can prove zero. A separate regression validates the production fan-out.
    async def raw_fixture(*args, **kwargs):
        return {"candidates": [], "degraded_reasons": [], "wire_calls": 0}

    monkeypatch.setattr(retrieval_sources, "fetch_raw_candidates", raw_fixture)
    subject = sl06_benchmark["subjects"]["science"]["subject_id"]
    root = sl06_benchmark["subjects"]["science"]["root"]
    before = _tree_digest(root)
    result = query_service.query(subject, query=_query("Explain the difference between speed and velocity."))
    after = _tree_digest(root)
    assert before == after
    contracts.validate_query_page(result)
    assert result["schema_version"] == 1
    assert result["query_result"]["generation_id"].startswith("snap_")
    assert result["query_result"]["intent"] == "concept"
    assert result["query_result"]["results"]
    assert result["query_result"]["coverage"]["numerator"] > 0
    assert result["query_result"]["usage"]["wire_calls"] == 0
    assert result["query_result"]["usage"]["input_tokens"] is None
    payload = json.dumps(result, ensure_ascii=False)
    assert "/home/" not in payload and "storage_path" not in payload and "kb_dir" not in payload
    assert result["query_result"]["results"][0]["citations"]


def test_no_answer_and_filters_are_structured(sl06_benchmark):
    subject = sl06_benchmark["subjects"]["science"]["subject_id"]
    empty = query_service.query(subject, query=_query("What is the 2027 tuition fee for this science course?"))
    assert empty["query_result"]["results"] == []
    assert "explicit_year_not_in_sources" in empty["query_result"]["degraded_reasons"]
    filtered = query_service.query(
        subject,
        query=_query("dimension check", filters={
            "course_node_ids": [], "material_ids": ["mat_sci_supp"], "kinds": [],
            "roles": [], "years": [], "terms": [],
        }),
    )
    assert filtered["query_result"]["results"]
    assert {row["entity_ref"]["id"] for row in filtered["query_result"]["results"]} == {"mat_sci_supp"}
    missing = query_service.query(
        subject,
        query=_query("velocity", filters={
            "course_node_ids": [], "material_ids": ["mat_does_not_exist"], "kinds": [],
            "roles": [], "years": [], "terms": [],
        }),
    )
    assert missing["query_result"]["results"] == []
    assert "filter_no_match" in missing["query_result"]["degraded_reasons"]


def test_cursor_pages_and_is_bound_to_query_and_generation(sl06_benchmark):
    subject = sl06_benchmark["subjects"]["science"]["subject_id"]
    first = query_service.query(subject, query=_query("Explain the difference between speed and velocity.", limit=1))
    assert first["next_cursor"]
    second = query_service.query(
        subject,
        query=_query("Explain the difference between speed and velocity.", limit=1, cursor=first["next_cursor"]),
    )
    first_ids = [row["result_id"] for row in first["query_result"]["results"]]
    second_ids = [row["result_id"] for row in second["query_result"]["results"]]
    assert first_ids and second_ids
    assert set(first_ids).isdisjoint(second_ids)
    with pytest.raises(WorkbenchError):
        query_service.query(
            subject,
            query=_query("a different query", limit=1, cursor=first["next_cursor"]),
        )
    # A changed catalog generation invalidates the old cursor.
    catalog_path = Path(sl06_benchmark["subjects"]["science"]["root"]) / "materials_catalog.json"
    payload = json.loads(catalog_path.read_text(encoding="utf-8"))
    payload["revision"] = "matcat_after_edit"
    catalog_path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    with pytest.raises(WorkbenchError) as excinfo:
        query_service.query(
            subject,
            query=_query("Explain the difference between speed and velocity.", limit=1, cursor=first["next_cursor"]),
        )
    assert excinfo.value.code.value == "revision_conflict"


def test_cache_is_owner_scoped(sl06_benchmark):
    subject = sl06_benchmark["subjects"]["science"]["subject_id"]
    query_service.clear_cache()
    a1 = query_service.query(subject, query=_query("energy"), owner_scope="owner-a")
    b1 = query_service.query(subject, query=_query("energy"), owner_scope="owner-b")
    a2 = query_service.query(subject, query=_query("energy"), owner_scope="owner-a")
    assert b1["query_result"]["usage"]["reused_units"] == 0
    assert a1["query_result"]["usage"]["reused_units"] == 0
    assert a2["query_result"]["usage"]["reused_units"] > 0


@pytest.mark.asyncio
async def test_http_query_auth_shape_cursor_and_errors(sl06_benchmark):
    subject = sl06_benchmark["subjects"]["science"]["subject_id"]
    app = FastAPI()
    app.include_router(subject_learning.router, prefix="/api/v1/subjects")
    app.dependency_overrides[require_auth] = lambda: None
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        body = {
            "schema_version": 1,
            "query": _query("What is velocity?", limit=2),
        }
        response = await client.post(f"/api/v1/subjects/{subject}/learning/query", json=body)
        assert response.status_code == 200, response.text
        payload = response.json()
        contracts.validate_query_page(payload)
        assert payload["query_result"]["results"]
        assert "storage_path" not in response.text and "/home/" not in response.text
        cursor = payload["next_cursor"]
        if cursor:
            page2 = await client.post(
                f"/api/v1/subjects/{subject}/learning/query",
                json={**body, "query": {**body["query"], "cursor": cursor}},
            )
            assert page2.status_code == 200
            assert page2.json()["query_result"]["results"]
        invalid = await client.post(
            f"/api/v1/subjects/{subject}/learning/query",
            json={"schema_version": 1, "query": "not-an-object"},
        )
        assert invalid.status_code in (400, 422)
        forbidden = await client.post(
            f"/api/v1/subjects/{subject}/learning/query",
            json={"schema_version": 1, "query": {**_query("x"), "subject_id": subject}},
        )
        assert forbidden.status_code == 400
        long = await client.post(
            f"/api/v1/subjects/{subject}/learning/query",
            json={"schema_version": 1, "query": _query("x" * 2001)},
        )
        assert long.status_code in (400, 422)


@pytest.mark.asyncio
async def test_empty_subject_is_actionable_and_no_global_fallback(sl01_runtime):
    created = store.create_subject("SL06 empty")
    subject = created["id"]
    result = query_service.query(subject, query=_query("anything"))
    assert result["query_result"]["results"] == []
    assert "no_ready_kb" in result["query_result"]["degraded_reasons"]
    app = FastAPI()
    app.include_router(subject_learning.router, prefix="/api/v1/subjects")
    app.dependency_overrides[require_auth] = lambda: None
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        response = await client.post(f"/api/v1/subjects/{subject}/learning/query", json={"schema_version": 1, "query": _query("anything")})
        assert response.status_code == 200
        assert response.json()["query_result"]["results"] == []
