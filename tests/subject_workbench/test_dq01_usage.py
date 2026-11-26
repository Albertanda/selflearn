"""DQ-01-05: real visual adapter -> BudgetLedger usage chain."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest

from deeptutor.subjects import document_visual
from deeptutor.subjects.learning import budget_ledger


def _runtime():
    return {"model": "local-vision-test", "api_key": "", "base_url": "http://127.0.0.1:1/v1",
            "api_version": "", "binding": "openai", "extra_headers": {}}


def test_call_vision_preserves_provider_reported_usage_into_ledger(wb_subject, monkeypatch):
    async def fake_complete(**kwargs):
        assert kwargs["max_retries"] == 0
        return SimpleNamespace(
            content="visible transcription",
            finish_reason="stop",
            raw_response={"usage": {"prompt_tokens": 17, "completion_tokens": 9,
                                    "completion_tokens_details": {"reasoning_tokens": 2},
                                    "prompt_tokens_details": {"cached_tokens": 4}}},
            usage={"prompt_tokens": 17, "completion_tokens": 9},
        )
    monkeypatch.setattr(document_visual.factory, "complete_response", fake_complete)
    result = asyncio.run(document_visual._call_vision(
        runtime=_runtime(), image_bytes=b"png", page=1, bbox=None, max_tokens=64,
    ))
    assert result["usage_source"] == "provider_reported"
    assert result["usage_complete"] is True
    assert (result["actual_input_tokens"], result["actual_output_tokens"],
            result["actual_reasoning_tokens"], result["actual_cached_input_tokens"]) == (17, 9, 2, 4)

    ledger = budget_ledger.BudgetLedger.open(wb_subject.subject_id, "dq01-usage-ledger",
        budget={"version": 2, "mode": "limited", "max_wire_calls": 2,
                "max_input_tokens": 1000, "max_output_tokens": 1000,
                "max_single_output": 64, "max_concurrency": 1})
    attempt = ledger.reserve(input_tokens=17, output_tokens=9, model_id="local-vision-test")
    ledger.mark_sent(attempt["attempt_id"])
    ledger.settle(attempt["attempt_id"], usage=result, status="succeeded")
    summary = ledger.summary()
    row = summary["attempts"][0]
    assert row["usage_source"] == "provider_reported"
    assert (row["actual_input_tokens"], row["actual_output_tokens"],
            row["actual_reasoning_tokens"], row["actual_cached_input_tokens"]) == (17, 9, 2, 4)
    assert row["usage_complete"] is True


def test_explicit_provider_zero_is_not_treated_as_unknown(wb_subject, monkeypatch):
    async def fake_complete(**kwargs):
        return SimpleNamespace(content="blank result", finish_reason="stop",
            raw_response={"usage": {"prompt_tokens": 0, "completion_tokens": 0}},
            usage={"prompt_tokens": 0, "completion_tokens": 0})
    monkeypatch.setattr(document_visual.factory, "complete_response", fake_complete)
    result = asyncio.run(document_visual._call_vision(
        runtime=_runtime(), image_bytes=b"png", page=1, bbox=None, max_tokens=64))
    assert result["usage_source"] == "provider_reported"
    assert result["usage_complete"] is True
    assert result["actual_input_tokens"] == 0
    assert result["actual_output_tokens"] == 0


def test_missing_usage_stays_unavailable_and_is_not_backfilled(wb_subject, monkeypatch):
    async def fake_complete(**kwargs):
        return SimpleNamespace(content="text", finish_reason="stop", raw_response=None, usage=None)
    monkeypatch.setattr(document_visual.factory, "complete_response", fake_complete)
    result = asyncio.run(document_visual._call_vision(
        runtime=_runtime(), image_bytes=b"png", page=1, bbox=None, max_tokens=64))
    assert result["usage_source"] == "unavailable"
    assert result["actual_input_tokens"] is None and result["actual_output_tokens"] is None
    ledger = budget_ledger.BudgetLedger.open(wb_subject.subject_id, "dq01-unknown-ledger",
        budget={"version": 2, "mode": "limited", "max_wire_calls": 1,
                "max_input_tokens": 1000, "max_output_tokens": 1000,
                "max_single_output": 64, "max_concurrency": 1})
    attempt = ledger.reserve(input_tokens=10, output_tokens=10, model_id="local")
    ledger.mark_sent(attempt["attempt_id"])
    ledger.settle(attempt["attempt_id"], usage=result, status="succeeded")
    row = ledger.summary()["attempts"][0]
    assert row["usage_source"] == "unavailable"
    assert row["actual_input_tokens"] is None
    assert row["actual_output_tokens"] is None


def test_normalized_response_without_raw_usage_keeps_nonzero_counts(monkeypatch):
    response = SimpleNamespace(usage={"prompt_tokens": 3, "completion_tokens": 5},
                               raw_response=None)
    result = document_visual._usage_from_response(response)
    assert result["usage_source"] == "provider_reported"
    assert result["actual_input_tokens"] == 3
    assert result["actual_output_tokens"] == 5


def test_all_zero_normalized_placeholder_stays_unknown():
    response = SimpleNamespace(usage={"prompt_tokens": 0, "completion_tokens": 0},
                               raw_response=None)
    result = document_visual._usage_from_response(response)
    assert result["usage_source"] == "unavailable"
    assert result["actual_input_tokens"] is None


def test_ledger_default_does_not_upgrade_unknown_to_provider():
    result = budget_ledger.usage_from_response(SimpleNamespace(usage=None, raw_response=None))
    assert result["usage_source"] == "unavailable"
    assert result["usage_complete"] is False
    assert result["actual_input_tokens"] is None


def test_actual_vision_job_path_keeps_usage_in_job_ledger(wb_client, wb_subject, no_worker, monkeypatch):
    import asyncio
    from deeptutor.subjects import document_fusion_jobs as jobs
    from tests.subject_workbench.test_document_fusion_publication import _confirmed_and_built
    from tests.subject_workbench.test_document_fusion_jobs import _create

    document, confirmed, result = _confirmed_and_built(wb_client, wb_subject)
    monkeypatch.setattr(jobs, "_model_runtime", lambda model_ref: {"model": "local"})

    async def fake_complete(**kwargs):
        return SimpleNamespace(content="re-read text", finish_reason="stop",
            raw_response={"usage": {"prompt_tokens": 11, "completion_tokens": 7}},
            usage={"prompt_tokens": 11, "completion_tokens": 7})
    monkeypatch.setattr(document_visual.factory, "complete_response", fake_complete)
    job = _create(wb_client, wb_subject, document, result,
                  budget={"version": 2, "mode": "limited", "max_wire_calls": 4,
                          "max_input_tokens": 100_000, "max_output_tokens": 20_000,
                          "max_single_output": 1024, "max_concurrency": 1})
    finished = asyncio.run(jobs.run_job(wb_subject.subject_id, job["job_id"]))
    assert finished["coverage"]["succeeded"] >= 1
    summary = budget_ledger.BudgetLedger(wb_subject.subject_id, job["job_id"]).summary()
    assert summary["attempts"]
    assert all(row["usage_source"] == "provider_reported" for row in summary["attempts"])
    assert all(row["actual_input_tokens"] == 11 and row["actual_output_tokens"] == 7
               for row in summary["attempts"])


def test_ledger_all_zero_normalized_placeholder_is_unknown():
    response = SimpleNamespace(usage={"prompt_tokens": 0, "completion_tokens": 0}, raw_response=None)
    result = budget_ledger.usage_from_response(response)
    assert result["usage_source"] == "unavailable"
    assert result["actual_input_tokens"] is None
    assert result["actual_output_tokens"] is None
