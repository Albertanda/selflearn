"""Coordinator regressions for the explicit batch-repair contract."""

from __future__ import annotations

import asyncio
import time
import uuid

import pytest

from deeptutor.subjects import document_batch_repair as batch
from deeptutor.subjects import document_repair_marks as marks
from deeptutor.subjects import material_text, source_ocr, workbench_jobs
from deeptutor.subjects.learning import budget_ledger
from deeptutor.subjects.workbench_errors import WorkbenchError
from tests.subject_workbench.test_sd04_pages import _review
from tests.subject_workbench.test_sd05_batch import _mark_pages, _prepare
from tests.subject_workbench.test_sd05_batch import fake_vision as fake_vision


def _budget(calls):
    return {
        "version": 2,
        "mode": "limited",
        "max_wire_calls": calls,
        "max_input_tokens": 100000,
        "max_output_tokens": 65536,
        "max_single_output": 512,
        "max_concurrency": 1,
        "deadline_seconds": 3600,
    }


def _create(subject, budget=None):
    value = batch.summary(subject.subject_id)
    return batch.create_batch(
        subject.subject_id,
        request_id=str(uuid.uuid4()),
        expected_summary_version=value["version"],
        budget=budget or _budget(20),
    )["job"]["job_id"]


def test_create_replay_is_independent_of_default_deadline(
    wb_client, wb_subject, tmp_path, fake_vision
):
    row = _prepare(wb_client, wb_subject, tmp_path)
    _mark_pages(wb_subject.subject_id, row, [1])
    summary = batch.summary(wb_subject.subject_id)
    args = dict(
        request_id=str(uuid.uuid4()), expected_summary_version=summary["version"], budget=_budget(2)
    )
    first = batch.create_batch(wb_subject.subject_id, **args)
    time.sleep(1.1)
    second = batch.create_batch(wb_subject.subject_id, **args)
    assert second["duplicate"] and second["job"]["job_id"] == first["job"]["job_id"]


def test_resume_retains_cumulative_budget_usage(wb_client, wb_subject, tmp_path, fake_vision):
    row = _prepare(wb_client, wb_subject, tmp_path, pages=3)
    _mark_pages(wb_subject.subject_id, row, [1, 2, 3])
    sid = wb_subject.subject_id
    job = _create(wb_subject, _budget(1))
    asyncio.run(batch.run_batch(sid, job))
    next_job = batch.resume_batch(sid, job, request_id=str(uuid.uuid4()), budget=_budget(3))["job"][
        "job_id"
    ]
    asyncio.run(batch.run_batch(sid, next_job))
    state = workbench_jobs.read_job(sid, next_job)
    ledger_id = state["metadata"]["budget_ledger_id"]
    assert budget_ledger.BudgetLedger(sid, ledger_id).summary()["wire_calls"] == 3
    assert state["coverage"]["total"] == 3 and state["coverage"]["successful"] == 3


def test_cancel_last_file_does_not_become_completed(
    wb_client, wb_subject, tmp_path, fake_vision, monkeypatch
):
    row = _prepare(wb_client, wb_subject, tmp_path)
    _mark_pages(wb_subject.subject_id, row, [1, 2])
    sid = wb_subject.subject_id
    job = _create(wb_subject)
    original = source_ocr.ensure_pdf_page_ocr

    async def cancel(*args, **kwargs):
        current = workbench_jobs.read_job(sid, job)
        workbench_jobs.request_cancel(sid, job, expected_revision=current["revision"])
        return await original(*args, **kwargs)

    monkeypatch.setattr(source_ocr, "ensure_pdf_page_ocr", cancel)
    asyncio.run(batch.run_batch(sid, job))
    assert workbench_jobs.read_job(sid, job)["status"] == "cancelled"
    assert len(fake_vision) == 1


def test_changed_text_or_review_after_freeze_prevents_send(
    wb_client, wb_subject, tmp_path, fake_vision
):
    row = _prepare(wb_client, wb_subject, tmp_path)
    _mark_pages(wb_subject.subject_id, row, [1])
    job = _create(wb_subject)
    _review(wb_subject.subject_id, row, page=1)
    asyncio.run(batch.run_batch(wb_subject.subject_id, job))
    assert fake_vision == []


def test_mark_beyond_page_200(wb_client, wb_subject, tmp_path, fake_vision):
    row = _prepare(wb_client, wb_subject, tmp_path, pages=205)
    _mark_pages(wb_subject.subject_id, row, [205])
    assert any(target["page"] == 205 for target in batch.summary(wb_subject.subject_id)["targets"])


def test_mark_receipt_failure_rolls_back_state(wb_client, wb_subject, tmp_path, monkeypatch):
    row = _prepare(wb_client, wb_subject, tmp_path)
    before = marks.read_state(wb_subject.subject_id)

    def fail(*args, **kwargs):
        raise OSError("receipt failure")

    monkeypatch.setattr(material_text, "_remember", fail)
    with pytest.raises(OSError):
        _mark_pages(wb_subject.subject_id, row, [1])
    assert marks.read_state(wb_subject.subject_id) == before


@pytest.fixture
def visual_catalog(request):
    return request.getfixturevalue("_visual_catalog_fixture")


from tests.subject_workbench.test_doc_visual import visual_catalog as _visual_catalog_fixture


def test_pinned_pdf_uses_visual_candidate_and_keeps_current_text(
    wb_client, wb_subject, no_worker, tmp_path, monkeypatch, fake_vision, visual_catalog
):
    from tests.subject_workbench.test_doc_recognition import (
        _adopt,
        _text_only_settings,
        _upload_one,
    )
    from tests.subject_workbench.test_doc_state import _material_record
    from tests.subject_workbench.test_doc_visual import _base_candidate, _fake_vision, _pdf_pages

    _text_only_settings()
    mid = _upload_one(
        wb_client, wb_subject, name="pinned.pdf", body=_pdf_pages(2), mime="application/pdf"
    )
    base, _ = _base_candidate(wb_subject, mid, monkeypatch, pages=2)
    _adopt(wb_subject, mid, base["parse_revision"])
    record = _material_record(wb_subject, mid)
    _mark_pages(wb_subject.subject_id, record, [2])
    calls = _fake_vision(monkeypatch, {2: "NEW CANDIDATE PAGE TWO"})
    sid = wb_subject.subject_id
    before = material_text.read_state(sid)
    parent = _create(wb_subject)
    asyncio.run(batch.run_batch(sid, parent))
    job = workbench_jobs.read_job(sid, parent)
    assert job["metadata"]["counts"]["succeeded"] == 1
    assert [call["page"] for call in calls] == [2]
    child = workbench_jobs.read_job(sid, next(iter(job["metadata"]["children"].values())))
    assert child["kind"] == "document_visual" and child["metadata"]["candidate_parse_revision"]
    assert material_text.read_state(sid) == before


def test_standalone_image_batch_persists_ocr_candidate_with_output_limit(
    wb_client, wb_subject, no_worker, tmp_path, monkeypatch, fake_vision
):
    import io

    from PIL import Image

    from tests.subject_workbench.test_source_preparation import _upload

    image = io.BytesIO()
    Image.new("RGB", (50, 40), (60, 100, 140)).save(image, format="PNG")
    row = _upload(
        wb_client, wb_subject, "homework.png", image.getvalue(), "image/png", "assignment"
    )
    sid = wb_subject.subject_id
    seen = []

    async def transcribe(*args, **kwargs):
        seen.append(kwargs["max_tokens"])
        return source_ocr.OcrResult(
            "needs_review",
            "IMAGE TRANSCRIPTION",
            quality="needs_review",
            usage={
                "actual_input_tokens": 4,
                "actual_output_tokens": 5,
                "usage_source": "provider_reported",
            },
        )

    monkeypatch.setattr(source_ocr, "transcribe_image", transcribe)
    parent = _create(wb_subject, _budget(2))
    asyncio.run(batch.run_batch(sid, parent))
    job = workbench_jobs.read_job(sid, parent)
    assert job["metadata"]["counts"]["succeeded"] == 1 and seen == [512]
    assert not material_text.read_state(sid)["materials"]


def test_unknown_sent_result_is_not_automatically_retried(
    wb_client, wb_subject, tmp_path, monkeypatch, fake_vision
):
    row = _prepare(wb_client, wb_subject, tmp_path, pages=1)
    _mark_pages(wb_subject.subject_id, row, [1])
    calls = []

    async def uncertain(*args, **kwargs):
        calls.append(1)
        raise RuntimeError("connection lost after send")

    monkeypatch.setattr(source_ocr, "ensure_pdf_page_ocr", uncertain)
    parent = _create(wb_subject)
    asyncio.run(batch.run_batch(wb_subject.subject_id, parent))
    job = workbench_jobs.read_job(wb_subject.subject_id, parent)
    assert job["metadata"]["results"][0]["status"] == "unknown"
    assert not batch.batch_view(wb_subject.subject_id, parent)["job"]["can_retry"]
    assert len(calls) == 1
    with pytest.raises(WorkbenchError):
        batch.resume_batch(
            wb_subject.subject_id, parent, request_id=str(uuid.uuid4()), budget=_budget(5)
        )
    assert len(calls) == 1


def test_completed_child_is_recovered_after_parent_checkpoint_failure(
    wb_client, wb_subject, tmp_path, monkeypatch, fake_vision
):
    row = _prepare(wb_client, wb_subject, tmp_path, pages=2)
    _mark_pages(wb_subject.subject_id, row, [1, 2])
    sid = wb_subject.subject_id
    parent = _create(wb_subject, _budget(1))
    original = batch._checkpoint

    def crash(*args, **kwargs):
        raise OSError("parent checkpoint interrupted")

    monkeypatch.setattr(batch, "_checkpoint", crash)
    asyncio.run(batch.run_batch(sid, parent))
    assert len(fake_vision) == 1
    monkeypatch.setattr(batch, "_checkpoint", original)
    resumed = batch.resume_batch(sid, parent, request_id=str(uuid.uuid4()), budget=_budget(2))[
        "job"
    ]["job_id"]
    asyncio.run(batch.run_batch(sid, resumed))
    assert len(fake_vision) == 2
    assert workbench_jobs.read_job(sid, resumed)["metadata"]["counts"]["succeeded"] == 2


def test_205_page_worker_plan_is_not_truncated(wb_client, wb_subject, tmp_path, fake_vision):
    import copy

    from deeptutor.subjects import material_pages

    row = _prepare(wb_client, wb_subject, tmp_path, pages=205)
    sid = wb_subject.subject_id
    # Seed the same subject-local marker schema for a synthetic long document.
    _mark_pages(sid, row, [1])
    state = marks.read_state(sid)
    first = state["materials"][row["material_id"]]["pages"]["page:1"]
    state["materials"][row["material_id"]]["pages"] = {
        f"page:{number}": {**copy.deepcopy(first), "locator": {"page": number, "slide": None}}
        for number in range(1, 206)
    }
    marks._write(sid, state)
    summary = batch.summary(sid)
    assert summary["target_count"] == summary["total_pages"] == 205
    assert sum(summary["counts"].values()) == 205
    budget = {
        **_budget(1),
        "mode": "unlimited",
        "max_wire_calls": None,
        "max_input_tokens": None,
        "max_output_tokens": None,
    }
    parent = _create(wb_subject, budget)
    asyncio.run(batch.run_batch(sid, parent))
    job = workbench_jobs.read_job(sid, parent)
    assert fake_vision == list(range(1, 206))
    assert job["coverage"]["successful"] == job["coverage"]["total"] == 205
    assert len(batch.batch_view(sid, parent)["results"]) == 205
    assert batch.batch_view(sid, parent)["budget"]["wire_calls"] == 205
    assert (
        material_pages.document_preview(sid, row["material_id"], page_number=205)["units"][0][
            "page"
        ]
        == 205
    )


def test_model_change_and_concurrent_parent_send_nothing(
    wb_client, wb_subject, tmp_path, fake_vision, monkeypatch
):
    from deeptutor.subjects.workbench_errors import WorkbenchError

    row = _prepare(wb_client, wb_subject, tmp_path)
    _mark_pages(wb_subject.subject_id, row, [1])
    parent = _create(wb_subject)
    with pytest.raises(WorkbenchError):
        _create(wb_subject)
    monkeypatch.setattr(source_ocr, "current_ocr_identity", lambda: "changed-model")
    asyncio.run(batch.run_batch(wb_subject.subject_id, parent))
    assert not fake_vision
    job = workbench_jobs.read_job(wb_subject.subject_id, parent)
    assert job["coverage"]["successful"] == 0
    assert job["phase"] == "completed_partial" and job["retryable"]


def test_invalid_budget_or_empty_scope_is_not_expanded(wb_client, wb_subject):
    base = f"/api/v1/subjects/{wb_subject.subject_id}/document-repair"
    for bad in ({"material_ids": []}, {"material_ids": "wrong"}, {"budget": "wrong"}):
        response = wb_client.post(
            base,
            json={"request_id": str(uuid.uuid4()), "expected_summary_version": "unused", **bad},
        )
        assert response.status_code == 400


def test_pinned_visual_resume_uses_same_total_budget(
    wb_client, wb_subject, no_worker, tmp_path, monkeypatch, fake_vision, visual_catalog
):
    from tests.subject_workbench.test_doc_recognition import (
        _adopt,
        _text_only_settings,
        _upload_one,
    )
    from tests.subject_workbench.test_doc_state import _material_record
    from tests.subject_workbench.test_doc_visual import _base_candidate, _fake_vision, _pdf_pages

    _text_only_settings()
    mid = _upload_one(
        wb_client, wb_subject, name="resume-pinned.pdf", body=_pdf_pages(2), mime="application/pdf"
    )
    base, _ = _base_candidate(wb_subject, mid, monkeypatch, pages=2)
    _adopt(wb_subject, mid, base["parse_revision"])
    row = _material_record(wb_subject, mid)
    _mark_pages(wb_subject.subject_id, row, [1, 2])
    calls = _fake_vision(monkeypatch, {1: "ONE", 2: "TWO"})
    sid = wb_subject.subject_id
    before = material_text.read_state(sid)
    parent = _create(wb_subject, _budget(1))
    asyncio.run(batch.run_batch(sid, parent))
    assert workbench_jobs.read_job(sid, parent)["status"] == "interrupted"
    assert len(calls) == 1
    resumed = batch.resume_batch(sid, parent, request_id=str(uuid.uuid4()), budget=_budget(2))[
        "job"
    ]["job_id"]
    asyncio.run(batch.run_batch(sid, resumed))
    result = batch.batch_view(sid, resumed)
    assert result["budget"]["wire_calls"] == 2
    assert result["job"]["coverage"]["total"] == result["job"]["coverage"]["successful"] == 2
    assert [call["page"] for call in calls] == [1, 2]
    assert material_text.read_state(sid) == before


def test_async_worker_interruption_can_resume_without_resending_unknown(
    wb_client, wb_subject, tmp_path, monkeypatch, fake_vision
):
    row = _prepare(wb_client, wb_subject, tmp_path, pages=3)
    sid = wb_subject.subject_id
    _mark_pages(sid, row, [1, 2, 3])
    parent = _create(wb_subject, _budget(3))
    original = source_ocr.ensure_pdf_page_ocr
    sent = []

    async def interrupt(path, page_idx, **kwargs):
        sent.append(page_idx + 1)
        if page_idx == 1:
            raise asyncio.CancelledError()
        return await original(path, page_idx, **kwargs)

    monkeypatch.setattr(source_ocr, "ensure_pdf_page_ocr", interrupt)
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(batch.run_batch(sid, parent))
    assert workbench_jobs.read_job(sid, parent)["status"] == "interrupted"
    result = batch.batch_view(sid, parent)
    assert [row["status"] for row in result["results"]] == ["succeeded", "unknown", "unprocessed"]
    resumed = batch.resume_batch(sid, parent, request_id=str(uuid.uuid4()), budget=_budget(3))[
        "job"
    ]["job_id"]
    asyncio.run(batch.run_batch(sid, resumed))
    result = batch.batch_view(sid, resumed)
    assert sent == [1, 2, 3]
    assert result["budget"]["wire_calls"] == 3
    assert [row["status"] for row in result["results"]] == ["succeeded", "unknown", "succeeded"]


def test_model_change_between_pages_stops_before_next_reservation(
    wb_client, wb_subject, tmp_path, monkeypatch, fake_vision
):
    row = _prepare(wb_client, wb_subject, tmp_path, pages=2)
    sid = wb_subject.subject_id
    _mark_pages(sid, row, [1, 2])
    parent = _create(wb_subject)
    original = source_ocr.ensure_pdf_page_ocr

    async def change(*args, **kwargs):
        result = await original(*args, **kwargs)
        monkeypatch.setattr(source_ocr, "current_ocr_identity", lambda: "other-provider")
        return result

    monkeypatch.setattr(source_ocr, "ensure_pdf_page_ocr", change)
    asyncio.run(batch.run_batch(sid, parent))
    result = batch.batch_view(sid, parent)
    assert fake_vision == [1]
    assert result["budget"]["wire_calls"] == 1
    assert result["job"]["coverage"]["successful"] == 1
    assert result["results"][1]["reason"] == "workbench_doc_revision_conflict"
