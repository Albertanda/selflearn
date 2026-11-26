"""Coordinator regressions for real visual call routing and lossless revisions."""

import asyncio
import io
import uuid

from PIL import Image
import pytest

from deeptutor.services.llm.types import TutorResponse
from deeptutor.subjects import document_recognition as doc
from deeptutor.subjects import document_state, subject_operations
from deeptutor.subjects import document_visual as visual
from deeptutor.subjects.workbench_errors import WorkbenchCode, WorkbenchError
from tests.subject_workbench.test_doc_recognition import (
    _adopt,
    _candidate,
    _create,
    _fake_parse,
    _run,
    _text_only_settings,
    _upload_one,
)
from tests.subject_workbench.test_doc_visual import (
    _base_candidate,
    _create_visual,
    _fake_vision,
    _identity,
    _pdf_pages,
    _run_visual,
    _visual_candidate,
)
from tests.subject_workbench.test_doc_visual import (
    visual_catalog as _visual_catalog,
)

visual_catalog = _visual_catalog


def test_keyless_local_vision_does_not_fall_back_to_default(monkeypatch):
    captured = []

    def no_global():
        raise AssertionError("local vision must not depend on a default LLM")

    class Provider:
        async def chat_with_retry(self, **kwargs):
            return TutorResponse(content="LOCAL", finish_reason="stop")

    def provider(config):
        captured.append(config)
        return Provider()

    monkeypatch.setattr(visual.factory, "get_llm_config", no_global)
    monkeypatch.setattr(visual.factory, "get_runtime_provider", provider)
    image = io.BytesIO()
    Image.new("RGB", (16, 16), "white").save(image, format="PNG")
    result = asyncio.run(visual._call_vision(
        runtime=dict(model="gpt-4o", api_key="", base_url="http://127.0.0.1:18099/v1",
                     binding="openai", extra_headers={}),
        image_bytes=image.getvalue(), page=1, bbox=None, max_tokens=64,
    ))
    assert result["text"] == "LOCAL"
    assert captured[0].base_url == "http://127.0.0.1:18099/v1"
    assert captured[0].api_key == ""


def _machine(client, subject, monkeypatch, *, region=False, text="MACHINE", top="TOP OUTSIDE", finish="stop"):
    _text_only_settings()
    mid = _upload_one(client, subject, name="review.pdf", body=_pdf_pages(2))
    if region:
        _fake_parse(monkeypatch, [
            dict(type="text", text=top, page_idx=0, bbox=[0, 0, 1, 0.4]),
            dict(type="text", text="REGION", page_idx=0, bbox=[0, 0.4, 1, 0.7]),
            dict(type="text", text="BOTTOM OUTSIDE", page_idx=0, bbox=[0, 0.7, 1, 1]),
            dict(type="text", text="PAGE TWO", page_idx=1),
        ])
        base = _candidate(subject, _run(subject, _create(subject, mid)["job"]["job_id"]))
    else:
        base, _ = _base_candidate(subject, mid, monkeypatch, pages=2)
    _fake_vision(monkeypatch, {1: text}, finish=finish)
    job = _run_visual(subject, _create_visual(
        subject, mid, base,
        targets=[dict(page=1, asset_id=None, bbox=[0, 0.4, 1, 0.7] if region else None)],
    )["job"]["job_id"])
    assert job["status"] == "completed", job
    machine, provenance = _visual_candidate(subject, job)
    return mid, machine, provenance


def _edit(subject, mid, machine, text):
    identity, record = _identity(subject, mid)
    job = visual.create_visual_edit(
        subject.subject_id, mid, machine["parse_revision"], request_id=str(uuid.uuid4()),
        expected_material_revision=record["revision"],
        expected_effective_text_signature=identity["effective_text_signature"],
        edits=[dict(page=1, text=text)],
    )["job"]
    return document_state.read_parse_revision(
        subject.subject_id, mid, job["document"]["candidate_parse_revision"])


def test_region_edit_and_reedit_preserve_every_outside_block(
    wb_client, wb_subject, no_worker, monkeypatch, visual_catalog
):
    mid, machine, _ = _machine(wb_client, wb_subject, monkeypatch, region=True)
    edited = _edit(wb_subject, mid, machine, "CORRECTED REGION")
    edited = _edit(wb_subject, mid, edited, "CORRECTED AGAIN")
    assert [b["text"] for b in edited["blocks"]] == [
        "TOP OUTSIDE", "CORRECTED AGAIN", "BOTTOM OUTSIDE", "PAGE TWO"]
    untouched = [b for b in machine["blocks"] if b["text"] != "MACHINE"]
    after = [b for b in edited["blocks"] if b["text"] != "CORRECTED AGAIN"]
    assert untouched == after


def test_edit_holds_activity_lease_for_asset_copy(
    wb_client, wb_subject, no_worker, monkeypatch, visual_catalog
):
    mid, machine, _ = _machine(wb_client, wb_subject, monkeypatch)
    original = visual._copy_revision_assets

    def guarded(*args, **kwargs):
        assert "document-visual-edit" in subject_operations.active_lease_kinds(wb_subject.subject_id)
        return original(*args, **kwargs)

    monkeypatch.setattr(visual, "_copy_revision_assets", guarded)
    _edit(wb_subject, mid, machine, "CORRECTED")
    assert "document-visual-edit" not in subject_operations.active_lease_kinds(wb_subject.subject_id)


def test_edit_prefill_retains_text_after_twenty_thousand_characters(
    wb_client, wb_subject, no_worker, monkeypatch, visual_catalog
):
    mid, machine, _ = _machine(wb_client, wb_subject, monkeypatch)
    full = "x" * 20_100 + "TAIL MUST SURVIVE"
    edited = _edit(wb_subject, mid, machine, full)
    view = doc.candidate_view(wb_subject.subject_id, mid, edited["parse_revision"], cursor=None, limit=100)
    assert view["visual"]["comparisons"][0]["candidate"] == full


def test_old_artifact_ack_is_rejected_even_when_new_candidate_has_no_conflict(
    wb_client, wb_subject, no_worker, monkeypatch, visual_catalog
):
    mid, machine, _ = _machine(wb_client, wb_subject, monkeypatch)
    edited = _edit(wb_subject, mid, machine, "CORRECTED")
    with pytest.raises(WorkbenchError) as error:
        _adopt(wb_subject, mid, edited["parse_revision"], review_ack=dict(
            artifact_sha256=machine["artifact_sha256"], accepted_issue_codes=[]))
    assert error.value.code == WorkbenchCode.DOC_REVIEW_REQUIRED
    assert not document_state.state_path(wb_subject.subject_id).exists()


def test_region_processing_and_edit_cannot_clear_outside_quality_errors(
    wb_client, wb_subject, no_worker, monkeypatch, visual_catalog
):
    mid, machine, _ = _machine(wb_client, wb_subject, monkeypatch, region=True, top="TOP \ufffd\ufffd\ufffd")
    assert any(issue["code"] == "replacement_character" for issue in machine["issues"])
    edited = _edit(wb_subject, mid, machine, "CORRECTED REGION")
    assert any(issue["code"] == "replacement_character" for issue in edited["issues"])


def test_issue_retention_keeps_more_than_one_thousand_distinct_warnings():
    rows = [dict(code="replacement_character", page=1, block_ids=[f"b{i}"])
            for i in range(1005)]
    kept = visual._retained_issues(rows, {"b0"}, set())
    assert len(kept) == 1004
    assert rows[0]["block_ids"] == ["b0"]


def test_manual_completion_clears_only_resolved_partial_state(
    wb_client, wb_subject, no_worker, monkeypatch, visual_catalog
):
    mid, machine, original = _machine(wb_client, wb_subject, monkeypatch, finish="length")
    assert original["visual_partial"] is True
    edited = _edit(wb_subject, mid, machine, "HUMAN COMPLETED PAGE")
    provenance = document_state.read_visual_provenance(
        wb_subject.subject_id, mid, edited["parse_revision"], edited)
    assert provenance["visual_partial"] is False
    assert provenance["usage"]["model_calls"] == 1
    assert provenance["usage"]["new_model_calls"] == 0
    assert edited["coverage"]["complete"] is True
