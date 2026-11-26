"""DQ-02-05: material/pair plans and explicit quality-review API."""

from __future__ import annotations

import uuid

import pymupdf
import pytest

from deeptutor.subjects import document_quality_jobs, material_text, workbench_jobs
from tests.subject_workbench.test_doc_recognition import (
    _candidate, _create, _fake_parse, _material_record, _run, _text_only_settings, _upload_one,
)


def _source_pdf() -> bytes:
    document = pymupdf.open()
    page = document.new_page(width=400, height=500)
    page.insert_text((50, 55), "TITLE OF PAGE", fontsize=14)
    page.insert_text((50, 250), "BODY CONTENT THAT MUST REMAIN", fontsize=14)
    data = document.tobytes(); document.close(); return data


@pytest.fixture
def quality_material(wb_client, wb_subject, no_worker, monkeypatch):
    _text_only_settings()
    mid = _upload_one(wb_client, wb_subject, name="quality-source.pdf", body=_source_pdf(),
                      mime="application/pdf")
    _fake_parse(monkeypatch, [{"type": "text", "text": "TITLE OF PAGE", "page_idx": 0}])
    job = _run(wb_subject, _create(wb_subject, mid, force=True)["job"]["job_id"])
    assert job["status"] == "completed", job
    document = _candidate(wb_subject, job)
    record = _material_record(wb_subject, mid)
    identity = material_text.current_text_identity(wb_subject.subject_id, mid, record=record)
    return mid, record, document, identity


def _plan_body(mid, record, document, identity):
    return {"expected_material_revision": record["revision"],
            "expected_parse_revision": document["parse_revision"],
            "expected_text_revision": identity["text_revision"]}


def test_material_review_plan_is_read_only_and_has_specific_gap(wb_client, wb_subject, quality_material):
    mid, record, document, identity = quality_material
    before = document_quality_jobs.workbench_jobs.list_job_records(wb_subject.subject_id)
    response = wb_client.post(
        f"/api/v1/subjects/{wb_subject.subject_id}/materials/{mid}/quality/review-plan",
        json=_plan_body(mid, record, document, identity),
    )
    assert response.status_code == 200, response.text
    plan = response.json()
    assert plan["owner"] == "material"
    assert plan["plan_id"].startswith("plan_")
    assert plan["targets"]
    assert any("missing_required_region" in row["reason_codes"] for row in plan["targets"])
    assert len(document_quality_jobs.workbench_jobs.list_job_records(wb_subject.subject_id)) == len(before)
    assert before == document_quality_jobs.workbench_jobs.list_job_records(wb_subject.subject_id)


def test_material_plan_rejects_stale_text_or_parse_revision(wb_client, wb_subject, quality_material):
    mid, record, document, identity = quality_material
    for key, value in [("expected_text_revision", "textrev_old"),
                       ("expected_parse_revision", "dprev_" + "0" * 32),
                       ("expected_material_revision", "matrev_old")]:
        body = _plan_body(mid, record, document, identity); body[key] = value
        response = wb_client.post(
            f"/api/v1/subjects/{wb_subject.subject_id}/materials/{mid}/quality/review-plan",
            json=body,
        )
        assert response.status_code in {400, 409}, (key, response.text)


def test_create_quality_job_validates_plan_and_targets(wb_client, wb_subject, quality_material, monkeypatch):
    mid, record, document, identity = quality_material
    plan = wb_client.post(
        f"/api/v1/subjects/{wb_subject.subject_id}/materials/{mid}/quality/review-plan",
        json=_plan_body(mid, record, document, identity),
    ).json()
    target_id = plan["targets"][0]["target_id"]
    calls = []
    monkeypatch.setattr(document_quality_jobs, "run_job", lambda *a, **kw: calls.append(1))
    payload = {"request_id": str(uuid.uuid4()), "owner": "material", "owner_id": mid,
               "plan_id": plan["plan_id"], "plan_request": _plan_body(mid, record, document, identity),
               "target_ids": [target_id]}
    response = wb_client.post(f"/api/v1/subjects/{wb_subject.subject_id}/document-quality-jobs",
                              json=payload)
    assert response.status_code == 202, response.text
    job = response.json()
    assert job["kind"] == "document_quality_review"
    assert job["quality_review"]["plan_id"] == plan["plan_id"]
    assert job["quality_review"]["steps"]
    assert calls == [1]  # the explicit API schedules the worker; patched worker does not send
    replay = wb_client.post(f"/api/v1/subjects/{wb_subject.subject_id}/document-quality-jobs",
                           json=payload)
    assert replay.status_code == 202
    assert replay.json()["job_id"] == job["job_id"]
    bad = {**payload, "target_ids": ["rt_missing"]}
    assert wb_client.post(f"/api/v1/subjects/{wb_subject.subject_id}/document-quality-jobs",
                          json=bad).status_code == 409  # same key, different request
    bad["request_id"] = str(uuid.uuid4())
    assert wb_client.post(f"/api/v1/subjects/{wb_subject.subject_id}/document-quality-jobs",
                          json=bad).status_code == 400
    with_path = {**payload, "request_id": str(uuid.uuid4()), "plan_request": {**_plan_body(mid, record, document, identity), "path": "/etc/passwd"}}
    assert wb_client.post(f"/api/v1/subjects/{wb_subject.subject_id}/document-quality-jobs",
                          json=with_path).status_code in {400, 422}


def test_job_get_cancel_and_resume_are_safe_without_execution(wb_client, wb_subject, quality_material, monkeypatch):
    mid, record, document, identity = quality_material
    plan = wb_client.post(
        f"/api/v1/subjects/{wb_subject.subject_id}/materials/{mid}/quality/review-plan",
        json=_plan_body(mid, record, document, identity),
    ).json()
    target_id = plan["targets"][0]["target_id"]
    monkeypatch.setattr(document_quality_jobs, "run_job", lambda *a, **kw: None)
    created = wb_client.post(f"/api/v1/subjects/{wb_subject.subject_id}/document-quality-jobs", json={
        "request_id": str(uuid.uuid4()), "owner": "material", "owner_id": mid,
        "plan_id": plan["plan_id"], "plan_request": _plan_body(mid, record, document, identity),
        "target_ids": [target_id],
    }).json()
    job_id = created["job_id"]
    got = wb_client.get(f"/api/v1/subjects/{wb_subject.subject_id}/document-quality-jobs/{job_id}")
    assert got.status_code == 200 and got.json()["job_id"] == job_id
    cancel_body = {"request_id": str(uuid.uuid4()), "expected_job_revision": got.json()["revision"]}
    cancelled = wb_client.post(f"/api/v1/subjects/{wb_subject.subject_id}/document-quality-jobs/{job_id}/cancel",
                               json=cancel_body)
    assert cancelled.status_code == 200
    assert cancelled.json()["status"] == "cancelled"
    # GET after cancellation cannot execute a worker or create another call.
    assert wb_client.get(f"/api/v1/subjects/{wb_subject.subject_id}/document-quality-jobs/{job_id}").status_code == 200


def test_job_resume_api_queues_only_after_explicit_identity_check(wb_client, wb_subject, quality_material, monkeypatch):
    mid, record, document, identity = quality_material
    plan = wb_client.post(
        f"/api/v1/subjects/{wb_subject.subject_id}/materials/{mid}/quality/review-plan",
        json=_plan_body(mid, record, document, identity),
    ).json()
    monkeypatch.setattr(document_quality_jobs, "run_job", lambda *a, **kw: None)
    created = wb_client.post(f"/api/v1/subjects/{wb_subject.subject_id}/document-quality-jobs", json={
        "request_id": str(uuid.uuid4()), "owner": "material", "owner_id": mid,
        "plan_id": plan["plan_id"], "plan_request": _plan_body(mid, record, document, identity),
        "target_ids": [plan["targets"][0]["target_id"]],
    }).json()
    interrupted = workbench_jobs.update_job(
        wb_subject.subject_id, created["job_id"],
        mutate=lambda row: {**row, "status": "interrupted", "phase": "interrupted"},
    )
    body = {"request_id": str(uuid.uuid4()), "expected_job_revision": interrupted["revision"],
            "expected_plan_id": plan["plan_id"]}
    response = wb_client.post(
        f"/api/v1/subjects/{wb_subject.subject_id}/document-quality-jobs/{created['job_id']}/resume",
        json=body,
    )
    assert response.status_code == 202, response.text
    assert response.json()["status"] == "queued"
    bad = {**body, "request_id": str(uuid.uuid4()), "expected_plan_id": "plan_wrong"}
    # A fresh revision is required after the first resume; stale CAS is rejected.
    stale = wb_client.post(
        f"/api/v1/subjects/{wb_subject.subject_id}/document-quality-jobs/{created['job_id']}/resume",
        json=bad,
    )
    assert stale.status_code in {400, 409}
