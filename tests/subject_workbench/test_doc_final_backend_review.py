"""Transaction failure and stale-identity regressions for document adoption."""

import uuid

import pytest

from deeptutor.subjects import document_recognition as doc
from deeptutor.subjects import document_state, material_text
from deeptutor.subjects.workbench_errors import WorkbenchCode, WorkbenchError
from tests.subject_workbench.test_doc_recognition import (
    _adopt,
    _candidate,
    _create,
    _fake_parse,
    _make_manual,
    _run,
    _status,
    _text_only_settings,
    _upload_one,
)


def test_replace_manual_rolls_back_all_pointers_if_receipt_write_fails(
    wb_client, wb_subject, no_worker, monkeypatch
):
    _text_only_settings()
    mid = _upload_one(wb_client, wb_subject, body=b"OLD")
    _make_manual(wb_client, wb_subject, mid, "HUMAN")
    _fake_parse(monkeypatch, [{"type": "text", "text": "NEW", "page_idx": 0}])
    candidate = _candidate(wb_subject, _run(wb_subject, _create(wb_subject, mid)["job"]["job_id"]))
    before_text = material_text.read_state(wb_subject.subject_id)
    before_doc = document_state.read_state(wb_subject.subject_id)
    before_effective = material_text.resolve_material_text(wb_subject.subject_id, mid)
    request_path = doc._requests_path(wb_subject.subject_id)
    before_receipt = request_path.read_bytes() if request_path.exists() else None
    original_remember = doc._remember_adoption

    def fail_after_receipt(*args, **kwargs):
        original_remember(*args, **kwargs)
        raise RuntimeError("injected failure after receipt")

    monkeypatch.setattr(doc, "_remember_adoption", fail_after_receipt)
    request_id = str(uuid.uuid4())
    with pytest.raises(RuntimeError, match="injected failure"):
        _adopt(wb_subject, mid, candidate["parse_revision"], replace_manual=True,
               confirm=True, request_id=request_id)
    assert material_text.read_state(wb_subject.subject_id) == before_text
    assert document_state.read_state(wb_subject.subject_id) == before_doc
    assert (request_path.read_bytes() if request_path.exists() else None) == before_receipt
    after = material_text.resolve_material_text(wb_subject.subject_id, mid)
    assert after["effective_text_signature"] == before_effective["effective_text_signature"]
    assert [row["text"] for row in after["blocks"]] == ["HUMAN"]
    monkeypatch.setattr(doc, "_remember_adoption", original_remember)
    result = _adopt(wb_subject, mid, candidate["parse_revision"], replace_manual=True,
                    confirm=True, request_id=request_id)
    assert result["adopted"] and not result["duplicate"]


def test_candidate_cannot_overwrite_manual_text_added_after_review(
    wb_client, wb_subject, no_worker, monkeypatch
):
    _text_only_settings()
    mid = _upload_one(wb_client, wb_subject, body=b"OLD")
    _fake_parse(monkeypatch, [{"type": "text", "text": "NEW", "page_idx": 0}])
    candidate = _candidate(wb_subject, _run(wb_subject, _create(wb_subject, mid)["job"]["job_id"]))
    reviewed = _status(wb_subject, mid)
    _make_manual(wb_client, wb_subject, mid, "LATER HUMAN")
    with pytest.raises(WorkbenchError) as error:
        _adopt(wb_subject, mid, candidate["parse_revision"],
               expected_state=reviewed["document_state_revision"],
               expected_text=reviewed["effective_text_revision"],
               expected_signature=reviewed["effective_text_signature"])
    assert error.value.code == WorkbenchCode.DOC_REVISION_CONFLICT
    assert document_state.read_state(wb_subject.subject_id)["materials"] == {}
    effective = material_text.resolve_material_text(wb_subject.subject_id, mid)
    assert [row["text"] for row in effective["blocks"]] == ["LATER HUMAN"]
