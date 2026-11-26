"""F03-02/03 integration: all problems, batches, failed retry, force/cache, budgets."""
from __future__ import annotations

import asyncio
import uuid

import pytest

from deeptutor.subjects import document_state, document_visual, repair_plan, workbench_jobs
from tests.subject_workbench.test_doc_visual import (
    _base_candidate,
    _fake_vision,
    _identity,
    _model_ref,
    _pdf_pages,
    _run_visual,
    _upload_one,
)
from tests.subject_workbench.test_doc_visual import (
    visual_catalog as _visual_catalog_fixture,
)


@pytest.fixture
def wb_client(wb_runtime):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from deeptutor.api.routers import document_recognition, subject_workbench, subjects

    app = FastAPI()
    app.include_router(subjects.router, prefix="/api/v1/subjects")
    app.include_router(subject_workbench.router, prefix="/api/v1/subjects")
    app.include_router(document_recognition.router, prefix="/api/v1/subjects")
    with TestClient(app) as client:
        yield client


@pytest.fixture
def visual_catalog(request):
    return request.getfixturevalue("_visual_catalog_fixture")


def _quality_rows(count: int):
    return [
        {"page": page, "slide": None, "status": "needs_review", "reason": "quality"}
        for page in range(1, count + 1)
    ]


def _create(
    subject,
    mid,
    base,
    *,
    selection,
    force=False,
    budget=None,
    request_id=None,
):
    identity, record = _identity(subject, mid)
    return document_visual.create_visual_job(
        subject.subject_id,
        mid,
        request_id=request_id or str(uuid.uuid4()),
        expected_material_revision=record["revision"],
        expected_effective_text_signature=identity["effective_text_signature"],
        base_parse_revision=base["parse_revision"],
        model_ref=_model_ref(),
        selection=selection,
        force=force,
        budget=budget,
        background_tasks=None,
    )


def test_all_problems_batches_17_targets_without_caps(
    wb_client, wb_subject, no_worker, monkeypatch, visual_catalog
):
    from tests.subject_workbench.test_doc_visual import _text_only_settings

    _text_only_settings()
    mid = _upload_one(wb_client, wb_subject, name="f03-all.pdf", body=_pdf_pages(18), mime="application/pdf")
    base, _ = _base_candidate(wb_subject, mid, monkeypatch, pages=18)
    monkeypatch.setattr(
        "deeptutor.subjects.document_state.quality_pages",
        lambda document: _quality_rows(17),
    )
    calls = _fake_vision(monkeypatch, {page: f"TRANSCRIPT {page}" for page in range(1, 18)})
    created = _create(
        wb_subject, mid, base,
        selection={"mode": "all_problems", "targets": [], "prior_job_id": None},
    )
    job = _run_visual(wb_subject, created["job"]["job_id"])
    assert job["status"] == "completed", job
    assert [row["page"] for row in calls] == list(range(1, 18))
    meta = job["metadata"]
    assert meta["target_count"] == 17
    assert meta["selection"]["mode"] == "all_problems"
    assert "target_plan" not in meta
    assert meta["target_batches"]["count"] == 17
    assert meta["target_batches"]["batch_size"] == 128
    assert meta["target_summary"]["succeeded"] == 17
    assert meta["budget"]["max_wire_calls"] == 34
    assert meta["budget"]["max_single_output"] == 4096


def test_failed_selection_retries_only_failed_pages(
    wb_client, wb_subject, no_worker, monkeypatch, visual_catalog
):
    from tests.subject_workbench.test_doc_visual import _text_only_settings

    _text_only_settings()
    mid = _upload_one(wb_client, wb_subject, name="f03-failed.pdf", body=_pdf_pages(18), mime="application/pdf")
    base, _ = _base_candidate(wb_subject, mid, monkeypatch, pages=18)
    monkeypatch.setattr(
        "deeptutor.subjects.document_state.quality_pages",
        lambda document: _quality_rows(17),
    )
    _fake_vision(monkeypatch, {page: "" if page == 7 else f"OK {page}" for page in range(1, 18)})
    first = _create(wb_subject, mid, base, selection={"mode": "all_problems", "targets": []})
    failed_job = _run_visual(wb_subject, first["job"]["job_id"])
    assert failed_job["metadata"]["target_summary"]["failed"] == 1
    assert failed_job["status"] == "completed"
    calls = _fake_vision(monkeypatch, {7: "RECOVERED 7"})
    retried = document_visual.create_visual_job(
        wb_subject.subject_id, mid,
        request_id=str(uuid.uuid4()),
        expected_material_revision=failed_job["metadata"]["expected_material_revision"],
        expected_effective_text_signature=failed_job["metadata"]["expected_effective_text_signature"],
        base_parse_revision=failed_job["metadata"]["base_parse_revision"],
        model_ref=_model_ref(),
        selection={"mode": "failed", "prior_job_id": failed_job["job_id"], "targets": []},
        background_tasks=None,
    )
    retried_job = workbench_jobs.read_job(wb_subject.subject_id, retried["job"]["job_id"])
    assert retried_job["metadata"]["target_count"] == 1
    recovered = _run_visual(wb_subject, retried["job"]["job_id"])
    assert [row["page"] for row in calls] == [7]
    assert recovered["metadata"]["target_summary"]["succeeded"] == 1


def test_force_bypasses_cache_but_same_force_request_is_idempotent(
    wb_client, wb_subject, no_worker, monkeypatch, visual_catalog
):
    from tests.subject_workbench.test_doc_visual import _text_only_settings

    _text_only_settings()
    mid = _upload_one(wb_client, wb_subject, name="f03-cache.pdf", body=_pdf_pages(3), mime="application/pdf")
    base, _ = _base_candidate(wb_subject, mid, monkeypatch, pages=3)
    calls = _fake_vision(monkeypatch, {1: "CACHE ME"})
    selected = {"mode": "selected", "targets": [{"page": 1, "asset_id": None, "bbox": None}]}
    first = _create(wb_subject, mid, base, selection=selected)
    _run_visual(wb_subject, first["job"]["job_id"])
    assert len(calls) == 1
    second = _create(wb_subject, mid, base, selection=selected)
    cached_job = _run_visual(wb_subject, second["job"]["job_id"])
    assert len(calls) == 1
    assert cached_job["metadata"]["target_summary"]["cache_reused"] == 1
    request_id = str(uuid.uuid4())
    forced = _create(wb_subject, mid, base, selection=selected, force=True, request_id=request_id)
    replay = _create(wb_subject, mid, base, selection=selected, force=True, request_id=request_id)
    assert replay["duplicate"] is True
    forced_job = _run_visual(wb_subject, forced["job"]["job_id"])
    assert len(calls) == 2
    assert forced_job["metadata"]["target_summary"]["cache_reused"] == 0


def test_finite_budget_pauses_and_failed_retry_does_not_repeat_successes(
    wb_client, wb_subject, no_worker, monkeypatch, visual_catalog
):
    from tests.subject_workbench.test_doc_visual import _text_only_settings

    _text_only_settings()
    mid = _upload_one(wb_client, wb_subject, name="f03-budget.pdf", body=_pdf_pages(18), mime="application/pdf")
    base, _ = _base_candidate(wb_subject, mid, monkeypatch, pages=18)
    monkeypatch.setattr(
        "deeptutor.subjects.document_state.quality_pages",
        lambda document: _quality_rows(17),
    )
    calls = _fake_vision(monkeypatch, {page: f"OK {page}" for page in range(1, 18)})
    limited = repair_plan.default_budget(17, model_output_limit=None)
    limited.update({"max_wire_calls": 2, "max_output_tokens": 2 * limited["max_single_output"]})
    first = _create(
        wb_subject, mid, base,
        selection={"mode": "all_problems", "targets": []},
        budget=limited,
    )
    paused = _run_visual(wb_subject, first["job"]["job_id"])
    assert paused["status"] == "completed"
    assert paused["phase"] == "completed_partial"
    assert paused["metadata"]["stop_reason"]["code"] in {"wire_calls_exhausted", "output_tokens_exhausted"}
    assert len(calls) == 2
    assert paused["metadata"]["target_summary"]["succeeded"] == 2
    assert paused["metadata"]["target_summary"]["unprocessed"] == 15
    calls.clear()
    retried = document_visual.create_visual_job(
        wb_subject.subject_id, mid,
        request_id=str(uuid.uuid4()),
        expected_material_revision=paused["metadata"]["expected_material_revision"],
        expected_effective_text_signature=paused["metadata"]["expected_effective_text_signature"],
        base_parse_revision=paused["metadata"]["base_parse_revision"],
        model_ref=_model_ref(),
        selection={"mode": "failed", "prior_job_id": paused["job_id"], "targets": []},
        budget={"version": 2, "mode": "limited", "max_wire_calls": 40,
                "max_input_tokens": 40 * 4096, "max_output_tokens": 40 * 4096,
                "max_single_output": 4096, "max_concurrency": 2,
                "deadline_seconds": 86_400},
        background_tasks=None,
    )
    retried_job = workbench_jobs.read_job(wb_subject.subject_id, retried["job"]["job_id"])
    assert retried_job["metadata"]["target_count"] == 15
    finished = _run_visual(wb_subject, retried["job"]["job_id"])
    assert [row["page"] for row in calls] == list(range(3, 18))
    assert finished["metadata"]["target_summary"]["succeeded"] == 15


def test_parse_admits_260_physical_pages_without_global_cap(
    wb_client, wb_subject, no_worker, monkeypatch
):
    from tests.subject_workbench.test_doc_recognition import (
        _create as _create_parse,
    )
    from tests.subject_workbench.test_doc_recognition import (
        _fake_parse,
        _text_only_settings,
    )
    from tests.subject_workbench.test_doc_recognition import (
        _upload_one as _upload_parse,
    )

    _text_only_settings()
    mid = _upload_parse(
        wb_client, wb_subject, name="f03-long.pdf", body=_pdf_pages(1), mime="application/pdf"
    )
    _fake_parse(monkeypatch, [{"type": "text", "text": "PAGE 1", "page_idx": 0}])
    monkeypatch.setattr(
        "deeptutor.subjects.document_recognition._source_units",
        lambda path: [{"page": index} for index in range(1, 261)],
    )
    created = _create_parse(
        wb_subject, mid, scope="all", force=True, max_pages=None
    )
    job = workbench_jobs.read_job(wb_subject.subject_id, created["job"]["job_id"])
    assert job["progress"]["total"] == 260
    assert job["metadata"]["max_pages"] is None
    workbench_jobs.request_cancel(
        wb_subject.subject_id, job["job_id"], expected_revision=job["revision"]
    )


def test_legacy_page_reprocess_all_problems_has_no_eight_page_cap(
    wb_client, wb_subject, no_worker, monkeypatch
):
    from deeptutor.subjects import material_reader, source_preparation
    from tests.subject_workbench.test_doc_visual import _identity, _upload_one

    mid = _upload_one(
        wb_client, wb_subject, name="f03-legacy.pdf", body=_pdf_pages(17), mime="application/pdf"
    )
    identity, record = _identity(wb_subject, mid)
    monkeypatch.setattr(
        material_reader,
        "source_blocks",
        lambda subject_id, material_id: {
            "status": "available",
            "quality_pages": _quality_rows(17),
            "quality_signature": "quality-17",
            "artifact_sha256": "a" * 64,
        },
    )
    created = source_preparation.create_page_reprocess_job(
        wb_subject.subject_id,
        material_id=mid,
        selection={"mode": "all_problems", "targets": [], "prior_job_id": None},
        expected_material_revision=record["revision"],
        request_id=str(uuid.uuid4()),
        background_tasks=None,
    )
    job = workbench_jobs.read_job(wb_subject.subject_id, created["job"]["job_id"])
    assert job["metadata"]["target_count"] == 17
    assert job["metadata"]["pages"] == list(range(1, 18))
    assert job["metadata"]["budget"]["max_wire_calls"] == 34
    assert job["metadata"]["selection"]["mode"] == "all_problems"


def test_all_problems_without_problem_pages_returns_stable_4xx(
    wb_client, wb_subject, no_worker, monkeypatch, visual_catalog
):
    from deeptutor.subjects.workbench_errors import WorkbenchCode, WorkbenchError
    from tests.subject_workbench.test_doc_visual import _text_only_settings

    _text_only_settings()
    mid = _upload_one(wb_client, wb_subject, name="f03-clean.pdf", body=_pdf_pages(3), mime="application/pdf")
    base, _ = _base_candidate(wb_subject, mid, monkeypatch, pages=3)
    monkeypatch.setattr("deeptutor.subjects.document_state.quality_pages", lambda document: [])
    with pytest.raises(WorkbenchError) as exc:
        _create(wb_subject, mid, base, selection={"mode": "all_problems", "targets": []})
    assert exc.value.code == WorkbenchCode.DOC_NO_PROBLEM_PAGES
    with pytest.raises(WorkbenchError):
        _create(
            wb_subject, mid, base,
            selection={"mode": "all_problems", "targets": [{"page": 1}]},
        )


def test_unlimited_budget_covers_all_frozen_targets(
    wb_client, wb_subject, no_worker, monkeypatch, visual_catalog
):
    from tests.subject_workbench.test_doc_visual import _text_only_settings

    _text_only_settings()
    mid = _upload_one(wb_client, wb_subject, name="f03-unlimited.pdf", body=_pdf_pages(18), mime="application/pdf")
    base, _ = _base_candidate(wb_subject, mid, monkeypatch, pages=18)
    monkeypatch.setattr(
        "deeptutor.subjects.document_state.quality_pages",
        lambda document: _quality_rows(17),
    )
    calls = _fake_vision(monkeypatch, {page: f"ALL {page}" for page in range(1, 18)})
    created = _create(
        wb_subject, mid, base,
        selection={"mode": "all_problems", "targets": []},
        budget={"version": 2, "mode": "unlimited", "max_wire_calls": None,
                "max_input_tokens": None, "max_output_tokens": None,
                "max_single_output": 4096, "max_concurrency": 2,
                "deadline_at": None},
    )
    job = _run_visual(wb_subject, created["job"]["job_id"])
    assert job["status"] == "completed", job
    assert len(calls) == 17
    assert job["metadata"]["target_summary"]["succeeded"] == 17
    assert job["metadata"]["budget"]["mode"] == "unlimited"


def test_http_visual_body_accepts_more_than_eight_targets(
    wb_client, wb_subject, no_worker, monkeypatch, visual_catalog
):
    from tests.subject_workbench.test_doc_visual import _text_only_settings

    _text_only_settings()
    mid = _upload_one(wb_client, wb_subject, name="f03-http.pdf", body=_pdf_pages(18), mime="application/pdf")
    base, _ = _base_candidate(wb_subject, mid, monkeypatch, pages=18)
    identity, record = _identity(wb_subject, mid)
    response = wb_client.post(
        f"/api/v1/subjects/{wb_subject.subject_id}/materials/{mid}/document-visual-jobs",
        json={
            "request_id": str(uuid.uuid4()),
            "expected_material_revision": record["revision"],
            "expected_effective_text_signature": identity["effective_text_signature"],
            "base_parse_revision": base["parse_revision"],
            "model_ref": _model_ref(),
            "selection": {"mode": "selected", "targets": [
                {"page": page, "asset_id": None, "bbox": None} for page in range(1, 18)
            ]},
            "force": True,
        },
    )
    assert response.status_code == 202, response.text
    job = workbench_jobs.read_job(wb_subject.subject_id, response.json()["job"]["job_id"])
    assert job["metadata"]["target_count"] == 17
    assert job["metadata"]["force"] is True
    assert job["metadata"]["budget"]["max_wire_calls"] == 34
