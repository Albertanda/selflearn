"""Independent DOC-R2 acceptance regressions; no external parser/model calls."""

import uuid

import pytest

from deeptutor.multi_user.context import get_current_user
from deeptutor.subjects import document_recognition as doc
from deeptutor.subjects import material_text
from tests.subject_workbench.test_doc_api import (  # noqa: F401
    _capabilities,
    _pdf,
    _status,
)
from tests.subject_workbench.test_doc_api import (
    wb_client as _api_client,
)
from tests.subject_workbench.test_doc_recognition import (
    _adopt,
    _candidate,
    _create,
    _fake_parse,
    _make_manual,
    _run,
    _text_only_settings,
    _upload_one,
    _write_error_candidate,
)

wb_client = _api_client


def test_cloud_capabilities_do_not_disable_pdf_page_scope():
    caps = doc.capabilities()
    cloud = [row for row in caps["options"] if row["request"]["backend_mode"] == "cloud"]
    assert cloud
    assert all(row["scope"] == "all_or_pages" for row in cloud)
    assert caps["page_ranges"]["pptx"] == "all_only"


def test_partial_parser_cannot_smuggle_original_page_numbers():
    with pytest.raises(doc.WorkbenchError) as caught:
        doc._map_local_pages([dict(page=5)], {1: 5, 2: 14})
    assert caught.value.code == doc.WorkbenchCode.DOC_ARTIFACT_INVALID


@pytest.mark.parametrize("field,value", [
    ("pages", [True]), ("pages", [1.0]), ("max_pages", True),
    ("force", "false"), ("allow_fallback", 1), ("unexpected", "ignored"),
])
def test_http_rejects_coercion_without_creating_jobs(
    wb_client, wb_subject, no_worker, field, value
):
    _text_only_settings()
    mid = _upload_one(wb_client, wb_subject, name="strict.pdf", body=_pdf())
    status = _status(wb_client, wb_subject, mid)
    option = next(row for row in _capabilities(wb_client, wb_subject)["options"]
                  if row["option_id"] == "text_only")
    body = dict(request_id=str(uuid.uuid4()),
                expected_material_revision=status["material_revision"],
                expected_effective_text_signature=status["effective_text_signature"],
                engine_request=option["request"], scope="pages", pages=[1],
                force=True, allow_fallback=False, max_pages=200)
    body[field] = value
    response = wb_client.post(
        f"/api/v1/subjects/{wb_subject.subject_id}/materials/{mid}/document-parse-jobs",
        json=body,
    )
    assert response.status_code == 422, response.text
    assert not doc.workbench_jobs.list_job_records(wb_subject.subject_id, kind="document_parse")


def test_unknown_manual_action_is_rejected(wb_client, wb_subject, no_worker):
    _text_only_settings()
    mid = _upload_one(wb_client, wb_subject)
    document = _write_error_candidate(wb_subject, mid)
    status = _status(wb_client, wb_subject, mid)
    response = wb_client.post(
        f"/api/v1/subjects/{wb_subject.subject_id}/materials/{mid}"
        f"/document-parses/{document['parse_revision']}/adopt",
        json=dict(request_id=str(uuid.uuid4()), manual_action="discard_manual",
                  expected_material_revision=status["material_revision"],
                  expected_document_state_revision=status["document_state_revision"],
                  expected_text_revision=status["effective_text_revision"],
                  expected_effective_text_signature=status["effective_text_signature"],
                  review_ack=dict(artifact_sha256=document["artifact_sha256"],
                                  accepted_issue_codes=["replacement_character"])),
    )
    assert response.status_code == 422, response.text
    assert not doc.document_state.state_path(wb_subject.subject_id).exists()


def test_parse_replay_after_adoption_returns_original_job(
    wb_client, wb_subject, no_worker, monkeypatch
):
    _text_only_settings()
    mid = _upload_one(wb_client, wb_subject)
    calls = _fake_parse(monkeypatch, [{"type": "text", "text": "NEW", "page_idx": 0}])
    created = _create(wb_subject, mid)
    record = doc.workbench_jobs.read_job(wb_subject.subject_id, created["job"]["job_id"])
    request_id = next(key for key, row in doc.workbench_jobs._read_request_log(
        wb_subject.subject_id)["requests"].items()
        if row["result"]["job_id"] == record["job_id"])
    meta = record["metadata"]
    job = _run(wb_subject, record["job_id"])
    _adopt(wb_subject, mid, _candidate(wb_subject, job)["parse_revision"])
    repeated = doc.create_parse_job(
        wb_subject.subject_id, mid, request_id=request_id,
        auto_repair_after_parse=False,
        **{key: meta[key] for key in (
            "expected_material_revision", "expected_effective_text_signature",
            "engine_request", "scope", "pages", "force", "allow_fallback", "max_pages")},
    )
    assert repeated["duplicate"] is True
    assert repeated["job"]["job_id"] == record["job_id"]
    assert calls["count"] == 1


def test_queued_parse_refuses_changed_effective_baseline(
    wb_client, wb_subject, no_worker, monkeypatch
):
    _text_only_settings()
    mid = _upload_one(wb_client, wb_subject)
    created = _create(wb_subject, mid)
    _make_manual(wb_client, wb_subject, mid)
    before = material_text.current_text_identity(wb_subject.subject_id, mid)
    calls = _fake_parse(monkeypatch, [{"type": "text", "text": "SHOULD NOT CALL"}])
    job = _run(wb_subject, created["job"]["job_id"])
    assert job["status"] == "failed", job
    assert job["error"]["code"] == "workbench_doc_revision_conflict"
    assert calls["count"] == 0
    assert job["metadata"]["candidate_parse_revision"] is None
    assert material_text.current_text_identity(wb_subject.subject_id, mid) == before


def test_adoption_receipt_preserves_actor_and_exact_ack(wb_client, wb_subject, no_worker):
    _text_only_settings()
    mid = _upload_one(wb_client, wb_subject)
    document = _write_error_candidate(wb_subject, mid)
    request_id = str(uuid.uuid4())
    ack = dict(artifact_sha256=document["artifact_sha256"],
               accepted_issue_codes=["replacement_character"])
    _adopt(wb_subject, mid, document["parse_revision"], request_id=request_id, review_ack=ack)
    receipt = doc.read_adoption_requests(wb_subject.subject_id)["requests"][request_id]
    assert receipt["request_id"] == request_id
    assert receipt["payload_digest"] == receipt["digest"]
    assert receipt["actor_id"] == get_current_user().id
    assert receipt["created_at"] == receipt["at"]
    assert receipt["review_ack"] == ack
