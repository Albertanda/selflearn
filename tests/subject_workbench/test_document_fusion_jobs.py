"""DL-04-03 bounded, shared-budget visual jobs."""

from __future__ import annotations

import asyncio
import uuid

import pytest

from deeptutor.subjects import document_fusion_jobs as jobs
from deeptutor.subjects.learning import budget_ledger
from tests.subject_workbench.test_document_fusion_publication import _confirmed_and_built


def _create(client, subject, document, result, segments=None, budget=None):
    segments = segments or [result["units"][0]["segments"][0]["segment_id"]]
    return jobs.create_job(
        subject.subject_id, document["document_id"], request_id=str(uuid.uuid4()),
        expected_fusion_revision=result["fusion_revision"],
        expected_document_revision=result["document_revision"],
        segment_ids=segments,
        budget=budget or {"version": 2, "mode": "limited", "max_wire_calls": 4,
                          "max_input_tokens": 100_000, "max_output_tokens": 20_000,
                          "max_single_output": 1024, "max_concurrency": 1},
        model_ref={"profile_id": "test-profile", "model_id": "test-model", "fingerprint": "a" * 64},
    )


def test_visual_job_shares_one_ledger_and_never_sends_without_trusted_pixels(
    wb_client, wb_subject, no_worker, monkeypatch
):
    document, confirmed, result = _confirmed_and_built(wb_client, wb_subject)
    monkeypatch.setattr(jobs, "_model_runtime", lambda model_ref: {"model": "fake"})
    seen = []

    async def fake_vision(runtime, image_bytes, page, bbox, max_tokens):
        seen.append((page, bbox, len(image_bytes)))
        return {"text": "视觉补读结果", "usage_source": "local_estimate",
                "actual_input_tokens": 10, "actual_output_tokens": 5}

    job = _create(wb_client, wb_subject, document, result)
    finished = asyncio.run(jobs.run_job(wb_subject.subject_id, job["job_id"], vision=fake_vision))
    from deeptutor.services.parsing import pptx_page_preview

    assert finished["status"] in {"completed", "failed"}
    assert finished["coverage"]["succeeded"] >= 1
    if pptx_page_preview.tool_status()["available"]:
        assert finished["coverage"]["succeeded"] == 2
    else:
        assert finished["coverage"]["unsupported"] >= 1
    assert seen and all(page >= 1 for page, _bbox, _size in seen)
    summary = budget_ledger.BudgetLedger(wb_subject.subject_id, job["job_id"]).summary()
    assert len(summary["attempts"]) == finished["coverage"]["succeeded"]
    assert all(row["status"] == "succeeded" for row in summary["attempts"])
    # The visual result is a candidate, not an adopted segment.
    fusion = wb_client.get(
        f"/api/v1/subjects/{wb_subject.subject_id}/document-pairs/{document['document_id']}/fusion"
    )
    if fusion.status_code == 200:
        unit = fusion.json()["units"][0]
        assert any(candidate.get("method") == "vision_candidate"
                   for candidate in unit["segments"][0]["candidates"])


def test_visual_budget_exhaustion_never_retries_or_sends_extra(wb_client, wb_subject, no_worker, monkeypatch):
    document, confirmed, result = _confirmed_and_built(wb_client, wb_subject)
    monkeypatch.setattr(jobs, "_model_runtime", lambda model_ref: {"model": "fake"})
    calls = []

    async def fake_vision(runtime, image_bytes, page, bbox, max_tokens):
        calls.append(page)
        return {"text": "ok", "usage_source": "local_estimate",
                "actual_input_tokens": 1, "actual_output_tokens": 1}

    segments = [segment["segment_id"] for unit in result["units"] for segment in unit["segments"]]
    job = _create(wb_client, wb_subject, document, result, segments=segments,
                  budget={"version": 2, "mode": "limited", "max_wire_calls": 1,
                          "max_input_tokens": 100_000, "max_output_tokens": 20_000,
                          "max_single_output": 1024, "max_concurrency": 1})
    finished = asyncio.run(jobs.run_job(wb_subject.subject_id, job["job_id"], vision=fake_vision))
    assert len(calls) == 1
    assert finished["coverage"]["failed"] >= 1
    assert finished["phase"] == "budget_exhausted"
    assert "预算已用尽" in finished["error"]
    assert finished["budget_summary"]["status"] != "running"
    summary = budget_ledger.BudgetLedger(wb_subject.subject_id, job["job_id"]).summary()
    assert len(summary["attempts"]) == 1


def test_default_budget_covers_each_source_and_uses_active_vision(wb_client, wb_subject, no_worker, monkeypatch):
    document, _, result = _confirmed_and_built(wb_client, wb_subject)
    active = {"profile_id": "chosen-profile", "model_id": "chosen-model", "fingerprint": "b" * 64}
    monkeypatch.setattr("deeptutor.subjects.document_auto_repair._model_ref", lambda: active)
    monkeypatch.setattr(jobs.document_visual, "visual_models", lambda: {"models": [
        {"profile_id": "first-but-not-selected", "availability": {"available": True}},
    ]})
    segments = [segment["segment_id"] for unit in result["units"] for segment in unit["segments"]]
    job = jobs.create_job(wb_subject.subject_id, document["document_id"], request_id=str(uuid.uuid4()),
        expected_fusion_revision=result["fusion_revision"], expected_document_revision=result["document_revision"],
        segment_ids=segments)
    assert job["model_ref"] == active
    assert job["budget"]["max_wire_calls"] == len(job["targets"])
    assert job["budget"]["max_input_tokens"] >= 4096 * len(job["targets"])
    assert job["budget"]["max_output_tokens"] >= 4096 * len(job["targets"])
    assert job["budget"]["max_single_output"] == 4096


def test_cancelled_job_sends_nothing(wb_client, wb_subject, no_worker, monkeypatch):
    document, confirmed, result = _confirmed_and_built(wb_client, wb_subject)
    monkeypatch.setattr(jobs, "_model_runtime", lambda model_ref: {"model": "fake"})
    calls = []

    async def fake_vision(*args, **kwargs):
        calls.append(1)
        return {"text": "should not run"}

    job = _create(wb_client, wb_subject, document, result)
    jobs.cancel_job(wb_subject.subject_id, job["job_id"])
    finished = asyncio.run(jobs.run_job(wb_subject.subject_id, job["job_id"], vision=fake_vision))
    assert finished["status"] == "cancelled"
    assert calls == []


def test_unknown_delivery_is_never_retried(wb_client, wb_subject, no_worker, monkeypatch):
    document, confirmed, result = _confirmed_and_built(wb_client, wb_subject)
    monkeypatch.setattr(jobs, "_model_runtime", lambda model_ref: {"model": "fake"})
    calls = []

    async def unknown(*args, **kwargs):
        calls.append(1)
        raise asyncio.TimeoutError()

    job = _create(wb_client, wb_subject, document, result,
                  budget={"version": 2, "mode": "limited", "max_wire_calls": 1,
                          "max_input_tokens": 100_000, "max_output_tokens": 20_000,
                          "max_single_output": 1024, "max_concurrency": 1})
    finished = asyncio.run(jobs.run_job(wb_subject.subject_id, job["job_id"], vision=unknown))
    assert len(calls) == 1
    assert finished["status"] in {"failed", "completed"}
    summary = budget_ledger.BudgetLedger(wb_subject.subject_id, job["job_id"]).summary()
    assert len(summary["attempts"]) == 1
    assert summary["attempts"][0]["status"] == "unknown"
    # A retry of the same failed/unknown job must not create a second send.
    again = asyncio.run(jobs.run_job(wb_subject.subject_id, job["job_id"], vision=unknown))
    assert len(calls) == 1
    assert again["status"] in {"failed", "completed"}
