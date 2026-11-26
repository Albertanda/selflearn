"""DOC-R3 visual job, candidate, edit and adoption HTTP contracts."""

from __future__ import annotations

from copy import deepcopy
import uuid

import pymupdf
import pytest

from deeptutor.subjects import (
    document_recognition,
    document_state,
    document_visual,
    material_text,
)
from tests.subject_workbench.test_doc_recognition import (
    _candidate,
    _create,
    _fake_parse,
    _run,
    _text_only_settings,
    _upload_one,
)
from tests.subject_workbench.test_doc_state import _material_record
from tests.subject_workbench.test_doc_visual import (
    _base_blocks,
    _catalog,
    _fake_vision,
    _model_ref,
    _pdf_pages,
)


@pytest.fixture
def wb_client(wb_runtime):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from deeptutor.api.routers import (
        document_recognition as document_recognition_router,
    )
    from deeptutor.api.routers import (
        subject_workbench,
        subjects,
    )

    app = FastAPI()
    app.include_router(subjects.router, prefix="/api/v1/subjects")
    app.include_router(subject_workbench.router, prefix="/api/v1/subjects")
    app.include_router(document_recognition_router.router, prefix="/api/v1/subjects")
    with TestClient(app) as client:
        yield client


@pytest.fixture
def visual_catalog(monkeypatch):
    catalog = _catalog()
    monkeypatch.setattr(document_visual, "_load_catalog", lambda: deepcopy(catalog))
    return catalog


def _status(client, subject, mid):
    response = client.get(
        f"/api/v1/subjects/{subject.subject_id}/materials/{mid}/document-status"
    )
    assert response.status_code == 200, response.text
    return response.json()


def _visual_body(status, base, **overrides):
    body = {
        "request_id": str(uuid.uuid4()),
        "expected_material_revision": status["material_revision"],
        "expected_effective_text_signature": status["effective_text_signature"],
        "base_parse_revision": base["parse_revision"],
        "model_ref": _model_ref(),
        "targets": [{"page": 5, "asset_id": None, "bbox": None}],
        "max_calls": 1,
        "max_output_tokens_per_call": 512,
        "max_reserved_output_tokens": 512,
    }
    body.update(overrides)
    return body


def _setup(client, subject, monkeypatch, *, pages=5):
    _text_only_settings()
    mid = _upload_one(
        client,
        subject,
        name="visual-api.pdf",
        body=_pdf_pages(pages),
        mime="application/pdf",
    )
    _fake_parse(monkeypatch, _base_blocks(pages))
    base = _candidate(
        subject,
        _run(subject, _create(subject, mid, force=True)["job"]["job_id"]),
    )
    return mid, base


def test_visual_capabilities_are_secret_free_and_strict(
    wb_client, wb_subject, no_worker, monkeypatch, visual_catalog
):
    _text_only_settings()
    mid = _upload_one(wb_client, wb_subject)
    caps = wb_client.get(
        f"/api/v1/subjects/{wb_subject.subject_id}/document-capabilities"
    )
    assert caps.status_code == 200, caps.text
    payload = caps.json()
    visual = payload["visual_remediation"]
    assert visual["available"] is True
    assert visual["models"][0]["fingerprint"] == _model_ref()["fingerprint"]
    assert visual["limits"]["max_calls"] is None
    assert visual["limits"]["max_output_tokens_per_call"] == 4096
    assert visual["limits"]["max_timeout_seconds"] == 120
    assert "api_key" not in caps.text
    assert "vision.invalid" not in caps.text
    status = _status(wb_client, wb_subject, mid)
    bad = wb_client.post(
        f"/api/v1/subjects/{wb_subject.subject_id}/materials/{mid}/document-visual-jobs",
        json={
            "request_id": str(uuid.uuid4()),
            "expected_material_revision": status["material_revision"],
            "expected_effective_text_signature": status["effective_text_signature"],
            "base_parse_revision": "dprev_" + "0" * 32,
            "model_ref": _model_ref(),
            "targets": [{"page": True, "asset_id": None, "bbox": None}],
            "max_calls": 1,
            "max_output_tokens_per_call": 512,
            "max_reserved_output_tokens": 512,
        },
    )
    assert bad.status_code == 422
    missing = wb_client.post(
        f"/api/v1/subjects/{wb_subject.subject_id}/materials/{mid}/document-visual-jobs",
        json={**_visual_body(status, {"parse_revision": "dprev_" + "0" * 32}), "targets": [{"page": 1}]},
    )
    assert missing.status_code == 422


def test_visual_job_candidate_edit_and_explicit_adoption_api(
    wb_client, wb_subject, no_worker, monkeypatch, visual_catalog
):
    mid, base = _setup(wb_client, wb_subject, monkeypatch)
    calls = _fake_vision(monkeypatch, {5: r"u_t + u u_x - a u_{xx} = 0"})
    status = _status(wb_client, wb_subject, mid)
    response = wb_client.post(
        f"/api/v1/subjects/{wb_subject.subject_id}/materials/{mid}/document-visual-jobs",
        json=_visual_body(status, base),
    )
    assert response.status_code == 202, response.text
    job_id = response.json()["job"]["job_id"]
    assert len(calls) == 1
    job = wb_client.get(
        f"/api/v1/subjects/{wb_subject.subject_id}/jobs/{job_id}"
    ).json()["job"]
    assert job["status"] == "completed", job
    assert job["document"]["kind"] == "document_visual"
    assert job["document"]["usage"]["actual_total_tokens"] == 120
    assert job["document"]["attempts"][0]["request_started"] is True
    parse_revision = job["document"]["candidate_parse_revision"]
    candidate = wb_client.get(
        f"/api/v1/subjects/{wb_subject.subject_id}/materials/{mid}"
        f"/document-parses/{parse_revision}?limit=100"
    )
    assert candidate.status_code == 200, candidate.text
    body = candidate.json()
    assert body["visual"]["profile_id"] == "vision-main"
    assert body["visual"]["model"] == "gpt-4o"
    assert body["visual"]["targets"][0]["page"] == 5
    assert body["visual"]["targets"][0]["input_asset_id"].startswith("asset_")
    assert body["visual"]["usage"]["actual_total_tokens"] == 120
    assert body["visual"]["comparisons"][0]["conflicts"][0]["kind"] == "alpha_vs_a"
    assert "formula_symbol_conflict" in body["review_required_codes"]
    assert body["visual_suggestions"]
    status = _status(wb_client, wb_subject, mid)
    assert any(row["parse_revision"] == parse_revision for row in status["recent_candidates"])
    assert "visual_transcribe" in status["allowed_actions"]
    assert r"\alpha" in "\n".join(row["text"] for row in base["blocks"])
    ack = {
        "artifact_sha256": body["artifact_sha256"],
        "visual_artifact_sha256": body["visual"]["visual_artifact_sha256"],
        "accepted_issue_codes": body["review_required_codes"],
    }
    response = wb_client.post(
        f"/api/v1/subjects/{wb_subject.subject_id}/materials/{mid}"
        f"/document-parses/{parse_revision}/visual-edits",
        json={
            "request_id": str(uuid.uuid4()),
            "expected_material_revision": status["material_revision"],
            "expected_effective_text_signature": status["effective_text_signature"],
            "edits": [{"page": 5, "text": r"u_t + u u_x - \alpha u_{xx} = 0"}],
        },
    )
    assert response.status_code == 201, response.text
    edit_job_id = response.json()["job"]["job_id"]
    edited = wb_client.get(
        f"/api/v1/subjects/{wb_subject.subject_id}/jobs/{edit_job_id}"
    ).json()["job"]
    assert edited["status"] == "completed"
    new_revision = edited["document"]["candidate_parse_revision"]
    assert new_revision != parse_revision
    edited_candidate = wb_client.get(
        f"/api/v1/subjects/{wb_subject.subject_id}/materials/{mid}"
        f"/document-parses/{new_revision}?limit=100"
    ).json()
    assert edited_candidate["visual"]["edited_pages"] == [5]
    assert not any(
        row["code"] == "formula_symbol_conflict"
        for row in edited_candidate["issues"]
    )
    old_ack = wb_client.post(
        f"/api/v1/subjects/{wb_subject.subject_id}/materials/{mid}"
        f"/document-parses/{new_revision}/adopt",
        json={
            "request_id": str(uuid.uuid4()),
            "expected_material_revision": edited_candidate["material_revision"],
            "expected_document_state_revision": edited_candidate["document_state_revision"],
            "expected_text_revision": edited_candidate["effective_text_revision"],
            "expected_effective_text_signature": edited_candidate["effective_text_signature"],
            "candidate_parse_revision": new_revision,
            "manual_action": "preserve_manual",
            "review_ack": ack,
        },
    )
    assert old_ack.status_code == 409, old_ack.text
    assert old_ack.json()["error"]["code"] == "workbench_doc_review_required"
    adopted = wb_client.post(
        f"/api/v1/subjects/{wb_subject.subject_id}/materials/{mid}"
        f"/document-parses/{new_revision}/adopt",
        json={
            "request_id": str(uuid.uuid4()),
            "expected_material_revision": edited_candidate["material_revision"],
            "expected_document_state_revision": edited_candidate["document_state_revision"],
            "expected_text_revision": edited_candidate["effective_text_revision"],
            "expected_effective_text_signature": edited_candidate["effective_text_signature"],
            "candidate_parse_revision": new_revision,
            "manual_action": "preserve_manual",
        },
    )
    assert adopted.status_code == 200, adopted.text
    result = adopted.json()
    assert result["adopted"] is True
    assert result["visual_artifact_sha256"] == edited_candidate["visual"]["visual_artifact_sha256"]
    assert result["reindex_required"] is True
    state = document_state.read_state(wb_subject.subject_id)
    assert state["materials"][mid]["parse_revision"] == new_revision
    machine = document_state.read_parse_revision(
        wb_subject.subject_id, mid, parse_revision
    )
    assert machine["artifact_sha256"] == body["artifact_sha256"]


def test_visual_target_image_is_served_only_through_candidate_asset_api(
    wb_client, wb_subject, no_worker, monkeypatch, visual_catalog
):
    mid, base = _setup(wb_client, wb_subject, monkeypatch)
    _fake_vision(monkeypatch, {5: "VISUAL PAGE 5"})
    status = _status(wb_client, wb_subject, mid)
    response = wb_client.post(
        f"/api/v1/subjects/{wb_subject.subject_id}/materials/{mid}/document-visual-jobs",
        json=_visual_body(status, base),
    )
    assert response.status_code == 202
    job = wb_client.get(
        f"/api/v1/subjects/{wb_subject.subject_id}/jobs/{response.json()['job']['job_id']}"
    ).json()["job"]
    parse_revision = job["document"]["candidate_parse_revision"]
    candidate = wb_client.get(
        f"/api/v1/subjects/{wb_subject.subject_id}/materials/{mid}"
        f"/document-parses/{parse_revision}?limit=100"
    ).json()
    asset_id = candidate["visual"]["targets"][0]["input_asset_id"]
    image = wb_client.get(
        f"/api/v1/subjects/{wb_subject.subject_id}/materials/{mid}"
        f"/document-parses/{parse_revision}/assets/{asset_id}"
    )
    assert image.status_code == 200
    assert image.headers["content-type"].startswith("image/png")
    assert image.content.startswith(b"\x89PNG\r\n\x1a\n")
    missing = wb_client.get(
        f"/api/v1/subjects/{wb_subject.subject_id}/materials/{mid}"
        f"/document-parses/{parse_revision}/assets/asset_{'0' * 32}"
    )
    assert missing.status_code == 404
