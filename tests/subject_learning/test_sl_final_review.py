"""Cross-stage regressions for page/slide eligibility and shared-query caching."""

import pytest

from deeptutor.subjects import study_extract
from deeptutor.subjects.learning import (
    quality_policy,
    query_service,
    retrieval_snapshot,
    retrieval_sources,
)
from tests.subject_learning.test_sl06_review_query import _query


def _slide(number, status, **fields):
    row = {"slide": number, "status": status, **fields}
    return quality_policy.annotate_legacy_pages([row])[0]


@pytest.mark.parametrize(
    ("row", "expected"),
    [
        (_slide(1, "complete", has_visual_content=True, review_state="accepted"), False),
        (_slide(1, "complete", validity="stale"), False),
        (_slide(1, "needs_review", reason="math_syntax_error", review_state="accepted"), True),
    ],
)
def test_query_obeys_recognition_unit_quality(row, expected):
    quality = retrieval_snapshot._block_quality(
        {"quality": "complete", "quality_pages": [row]}, {"slide": 1}
    )
    assert quality["fact_eligible"] is expected
    assert quality["risk"] == row["unit_quality"]["risk"]
    assert quality["validity"] == row["unit_quality"]["validity"]


def test_partial_ppt_only_sends_eligible_slides_to_study_model(monkeypatch):
    rows = [
        _slide(1, "complete"),
        _slide(2, "warning"),
        _slide(5, "complete", validity="stale"),
        _slide(3, "needs_review", reason="math_syntax_error", review_state="accepted"),
    ]
    blocks = [{"id": f"b{i}", "slide": i, "text": f"Slide {i}"} for i in range(1, 6)]
    source = {
        "material_id": "m",
        "material_revision": "r",
        "sha256": "hash",
        "supported": True,
        "quality_pages": rows,
        "blocks": blocks,
    }
    monkeypatch.setattr(study_extract, "source_materials", lambda *args: [source])
    planned = study_extract.plan_jobs("s", ["m"], {})["sources"][0]
    assert [b["id"] for w in planned["windows"] for b in w["blocks"]] == ["b1", "b3"]
    assert planned["blocked_slides"] == [2, 4, 5]
    explicit = study_extract.plan_jobs("s", ["m"], {}, allow_quality_review=True)["sources"][0]
    assert [b["id"] for w in explicit["windows"] for b in w["blocks"]] == ["b1", "b2", "b3"]


def test_raw_timeout_retries_on_next_explicit_query(sl06_benchmark, monkeypatch):
    subject = sl06_benchmark["subjects"]["science"]["subject_id"]
    calls = []

    async def raw(*args, **kwargs):
        calls.append(1)
        if len(calls) == 1:
            raise TimeoutError
        return {"candidates": [], "degraded_reasons": [], "wire_calls": 1}

    monkeypatch.setattr(retrieval_sources, "fetch_raw_candidates", raw)
    query_service.clear_cache()
    first = query_service.query(subject, query=_query())["query_result"]
    assert first["results"] and "raw_retrieval_degraded" in first["degraded_reasons"]
    second = query_service.query(subject, query=_query())["query_result"]
    assert len(calls) == 2 and "raw_retrieval_degraded" not in second["degraded_reasons"]
    assert query_service.query(subject, query=_query())["query_result"]["usage"]["wire_calls"] == 0
    assert len(calls) == 2


def test_diversity_uses_material_ownership_at_query_entry(sl06_benchmark, monkeypatch):
    from deeptutor.subjects.learning import retrieval_fusion

    subject = sl06_benchmark["subjects"]["science"]["subject_id"]
    original = retrieval_fusion.diversity_select
    observed = []

    def check(rows, **kwargs):
        observed.extend(row.get("material_id") for row in rows)
        return original(rows, **kwargs)

    monkeypatch.setattr(retrieval_fusion, "diversity_select", check)
    query_service.query(subject, query=_query(), vector_provider=lambda *args: [])
    assert observed and all(observed)


@pytest.mark.parametrize("query", ["2099 exam", "2099 年期末试卷"])
def test_exam_year_in_material_metadata_counts_as_scoped_evidence(sl06_benchmark, monkeypatch, query):
    from deeptutor.subjects import material_catalog

    subject = sl06_benchmark["subjects"]["science"]["subject_id"]
    original = material_catalog.effective_materials
    rows, _, _ = original(subject)
    chosen = next(row["material_id"] for row in rows if row["kind"] == "past_exam")

    def with_year(*args, **kwargs):
        records, revision, legacy = original(*args, **kwargs)
        return (
            [{**r, "exam_year": 2099} if r["material_id"] == chosen else r for r in records],
            revision,
            legacy,
        )

    monkeypatch.setattr(material_catalog, "effective_materials", with_year)
    retrieval_snapshot.clear_cache(subject)
    request = _query()
    request["query"] = query
    request["filters"]["material_ids"] = [chosen]
    page = query_service.query(subject, query=request, vector_provider=lambda *args: [])
    assert page["query_result"]["results"]
    assert all("exam" in row["matched_by"] for row in page["query_result"]["results"])
    assert "explicit_year_not_in_sources" not in page["query_result"]["degraded_reasons"]
    request["filters"]["material_ids"] = [
        next(row["material_id"] for row in rows if row["material_id"] != chosen)
    ]
    other = query_service.query(subject, query=request, vector_provider=lambda *args: [])
    assert not other["query_result"]["results"]
    assert "explicit_year_not_in_sources" in other["query_result"]["degraded_reasons"]


def test_preview_opens_bound_citation_and_refuses_stale_version(sl06_benchmark):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from deeptutor.api.routers import subject_workbench
    from deeptutor.api.routers.auth import require_auth

    app = FastAPI()
    app.include_router(subject_workbench.router, prefix="/api/v1/subjects")
    app.dependency_overrides[require_auth] = lambda: None
    wb_client = TestClient(app)
    subject = sl06_benchmark["subjects"]["science"]["subject_id"]
    units = retrieval_snapshot.get_snapshot(subject)["units"]
    target = units[-1]
    url = f"/api/v1/subjects/{subject}/materials/{target['material_id']}/text-preview"
    params = {
        "limit": 1,
        "block_id": target["block_id"],
        "material_revision": target["material_revision"],
        "text_revision": target["text_revision"],
    }
    response = wb_client.get(url, params=params)
    assert response.status_code == 200, response.text
    assert response.json()["blocks"][0]["id"] == target["block_id"]
    for key in ("text_revision", "material_revision", "block_id"):
        assert wb_client.get(url, params={**params, key: "obsolete"}).status_code == 409


def test_exam_query_does_not_label_unrelated_text_as_exam_evidence(sl06_benchmark):
    subject = sl06_benchmark["subjects"]["science"]["subject_id"]
    snapshot = retrieval_snapshot.get_snapshot(subject)
    mid = next(mid for mid, row in snapshot["materials"].items() if row["kind"] == "textbook")
    request = _query()
    request["query"] = "exam speed and velocity"
    request["filters"]["material_ids"] = [mid]
    page = query_service.query(subject, query=request, vector_provider=lambda *args: [])
    result = page["query_result"]
    assert result["intent"] == "exam" and result["results"]
    assert all("exam" not in row["matched_by"] for row in result["results"])


def test_changed_ranking_refuses_continuation(sl06_benchmark, monkeypatch):
    from deeptutor.subjects.learning import retrieval_context
    from deeptutor.subjects.workbench_errors import WorkbenchCode, WorkbenchError

    subject = sl06_benchmark["subjects"]["science"]["subject_id"]

    async def raw(*args, **kwargs):
        return {"candidates": [], "degraded_reasons": [], "wire_calls": 0}

    monkeypatch.setattr(retrieval_sources, "fetch_raw_candidates", raw)
    query_service.clear_cache()
    first = query_service.query(subject, query=_query())
    assert first["next_cursor"]
    original = retrieval_context.revalidate_results

    def drop_first(*args, **kwargs):
        rows, dropped, reasons = original(*args, **kwargs)
        return rows[1:], dropped + 1, reasons

    monkeypatch.setattr(retrieval_context, "revalidate_results", drop_first)
    with pytest.raises(WorkbenchError) as exc:
        query_service.query(subject, query=_query(first["next_cursor"]))
    assert exc.value.code == WorkbenchCode.REVISION_CONFLICT


def test_unreviewed_image_requires_explicit_extraction_authorization(monkeypatch):
    source = {
        "material_id": "img",
        "material_revision": "r",
        "sha256": "hash",
        "supported": True,
        "preparation_quality": "needs_review",
        "quality_pages": [],
        "blocks": [{"id": "ocr", "text": "OCR transcript"}],
    }
    monkeypatch.setattr(study_extract, "source_materials", lambda *args: [source])
    default = study_extract.plan_jobs("s", ["img"], {})["sources"][0]
    assert not default["windows"] and default["unsupported_reason"] == "quality_needs_review"
    explicit = study_extract.plan_jobs("s", ["img"], {}, allow_quality_review=True)["sources"][0]
    assert explicit["windows"] and explicit["preparation_quality"] == "needs_review"
