"""DQ-02-05: one parent budget across crop/transcribe/verify."""

from __future__ import annotations

import asyncio
import hashlib
import os
import uuid

import pymupdf
import pytest

from deeptutor.subjects import document_quality_jobs, material_text, workbench_jobs
from deeptutor.subjects.learning import budget_ledger
from tests.subject_workbench.test_doc_recognition import (
    _candidate, _create, _fake_parse, _material_record, _run, _text_only_settings, _upload_one,
)


def _source_pdf(text: str = "BODY CONTENT THAT MUST REMAIN") -> bytes:
    document = pymupdf.open(); page = document.new_page(width=400, height=500)
    page.insert_text((50, 55), "TITLE OF PAGE", fontsize=14)
    page.insert_text((50, 250), text, fontsize=14)
    data = document.tobytes(); document.close(); return data


def _setup(wb_client, wb_subject, no_worker, monkeypatch):
    _text_only_settings()
    mid = _upload_one(wb_client, wb_subject, name="quality-source.pdf", body=_source_pdf(),
                      mime="application/pdf")
    _fake_parse(monkeypatch, [{"type": "text", "text": "TITLE OF PAGE", "page_idx": 0}])
    job = _run(wb_subject, _create(wb_subject, mid, force=True)["job"]["job_id"])
    document = _candidate(wb_subject, job)
    record = _material_record(wb_subject, mid)
    identity = material_text.current_text_identity(wb_subject.subject_id, mid, record=record)
    return mid, record, document, identity


def _make_job(wb_subject, mid, record, document, identity, *, max_calls=4):
    from deeptutor.subjects import document_quality_routing
    plan = document_quality_routing.material_review_plan(
        wb_subject.subject_id, mid, expected_material_revision=record["revision"],
        expected_parse_revision=document["parse_revision"],
        expected_text_revision=identity["text_revision"],
    )
    target = plan["targets"][0]
    created = document_quality_jobs.create_job(
        wb_subject.subject_id, request_id=str(uuid.uuid4()), owner="material", owner_id=mid,
        plan_id=plan["plan_id"],
        plan_request={"expected_material_revision": record["revision"],
                      "expected_parse_revision": document["parse_revision"],
                      "expected_text_revision": identity["text_revision"]},
        target_ids=[target["target_id"]],
        budget={"version": 2, "mode": "limited", "max_wire_calls": max_calls,
                "max_input_tokens": 100_000, "max_output_tokens": 20_000,
                "max_single_output": 1024, "max_concurrency": 1},
    )
    return created["job"], plan, target


def _vision(calls, *, fail_after=None):
    async def fake(image_bytes, page, bbox, max_tokens):
        calls.append({"page": page, "bbox": bbox, "bytes": len(image_bytes)})
        if fail_after is not None and len(calls) > fail_after:
            raise asyncio.TimeoutError()
        return {"text": "TITLE OF PAGE\nBODY CONTENT THAT MUST REMAIN",
                "finish_reason": "stop", "truncated": False,
                "usage_source": "provider_reported",
                "actual_input_tokens": 100, "actual_output_tokens": 20, "usage_complete": True}
    return fake


def _verifier(plan_id):
    async def fake(candidate, evidence):
        text = candidate["text"]
        span = {"start": 0, "end": min(5, len(text)), "unit": "codepoint"}
        return {"review": {
            "review_id": "vr_" + hashlib.sha256(text.encode()).hexdigest()[:12],
            "candidate_id": candidate["candidate_id"],
            "candidate_text_sha256": hashlib.sha256(text.encode()).hexdigest(),
            "inventory_digest": plan_id,
            "image_refs": [{"crop_hash": evidence["crop_hash"], "full_image_hash": evidence["full_image_hash"]}],
            "reviewed_regions": [{"region_id": evidence["region_id"]}],
            "coverage_result": "partial", "fidelity_result": "mismatch",
            "issues": [{"code": "critical_symbol_difference", "region_id": evidence["region_id"],
                        "candidate_span": span, "quoted_text": text[span["start"]:span["end"]],
                        "observed_difference": "local review needs human check",
                        "certainty": "uncertain", "evidence_refs": ["pixels"]}],
        }, "usage": {"usage_source": "provider_reported", "actual_input_tokens": 50,
                     "actual_output_tokens": 10, "usage_complete": True}}
    return fake


def test_job_real_crop_transcribe_verify_shares_one_parent_ledger_and_does_not_adopt(
    wb_client, wb_subject, no_worker, monkeypatch,
):
    mid, record, document, identity = _setup(wb_client, wb_subject, no_worker, monkeypatch)
    job, plan, target = _make_job(wb_subject, mid, record, document, identity)
    assert job["quality_review"]["steps"]
    calls = []
    seen_images = []
    async def verify(candidate, evidence):
        seen_images.append((evidence["crop_hash"], evidence["requested_bbox"], evidence["actual_bbox"]))
        return await _verifier(plan["plan_id"])(candidate, evidence)
    finished = asyncio.run(document_quality_jobs.run_job(
        wb_subject.subject_id, job["job_id"], vision=_vision(calls), verifier=verify,
    ))
    assert calls and len(calls) == 1
    assert seen_images
    crop_step = next(s for s in finished["quality_review"]["steps"] if s.get("evidence"))
    pixels = document_quality_jobs.image_bytes(wb_subject.subject_id, job["job_id"], crop_step["evidence"]["image_id"])
    assert seen_images[0][0] == hashlib.sha256(pixels).hexdigest()
    assert finished["quality_review"]["candidates"]
    assert finished["quality_review"]["reviews"]
    assert finished["quality_review"]["reviews"][0]["user_confirmed"] is False
    # No effective text or publication changed; task completion is not adoption.
    after_identity = material_text.current_text_identity(wb_subject.subject_id, mid, record=record)
    assert after_identity == identity
    summary = budget_ledger.BudgetLedger(wb_subject.subject_id, job["job_id"]).summary()
    assert len(summary["attempts"]) == 2  # one transcription, one verification
    assert summary["attempts"][0]["usage_source"] == "provider_reported"
    assert finished["coverage"]["succeeded"] >= 2
    out = os.environ.get("DQ02_EVIDENCE_DIR")
    if out:
        from pathlib import Path as _Path
        import json as _json
        target_dir = _Path(out)
        target_dir.mkdir(parents=True, exist_ok=True)
        (target_dir / "parent-budget-ledger.json").write_text(_json.dumps({
            "job_id": job["job_id"], "plan_id": plan["plan_id"],
            "budget": finished.get("budget"), "budget_summary": summary,
            "coverage": finished.get("coverage"), "steps": finished["quality_review"]["steps"],
            "candidates": finished["quality_review"]["candidates"],
            "reviews": finished["quality_review"]["reviews"],
        }, ensure_ascii=False, indent=2) + "\n")


def test_budget_exhaustion_sends_only_one_wire_call_and_keeps_quality_job(
    wb_client, wb_subject, no_worker, monkeypatch,
):
    mid, record, document, identity = _setup(wb_client, wb_subject, no_worker, monkeypatch)
    job, plan, target = _make_job(wb_subject, mid, record, document, identity, max_calls=1)
    calls = []
    finished = asyncio.run(document_quality_jobs.run_job(
        wb_subject.subject_id, job["job_id"], vision=_vision(calls),
        verifier=_verifier(plan["plan_id"]),
    ))
    assert len(calls) == 1
    assert finished["quality_review"]["candidates"]
    summary = budget_ledger.BudgetLedger(wb_subject.subject_id, job["job_id"]).summary()
    assert len(summary["attempts"]) == 1
    assert finished["coverage"]["state"] in {"partial", "failed"}


def test_unknown_delivery_is_not_resent_by_run_or_resume(
    wb_client, wb_subject, no_worker, monkeypatch,
):
    mid, record, document, identity = _setup(wb_client, wb_subject, no_worker, monkeypatch)
    job, plan, target = _make_job(wb_subject, mid, record, document, identity, max_calls=2)
    calls = []
    finished = asyncio.run(document_quality_jobs.run_job(
        wb_subject.subject_id, job["job_id"], vision=_vision(calls, fail_after=0),
        verifier=_verifier(plan["plan_id"]),
    ))
    assert len(calls) == 1
    stream = budget_ledger.BudgetLedger(wb_subject.subject_id, job["job_id"]).summary()
    assert len(stream["attempts"]) == 1
    assert stream["attempts"][0]["status"] == "unknown"
    again = asyncio.run(document_quality_jobs.run_job(
        wb_subject.subject_id, job["job_id"], vision=_vision(calls), verifier=_verifier(plan["plan_id"]),
    ))
    assert len(calls) == 1
    assert again["job_id"] == job["job_id"]


def test_cancel_before_run_sends_zero_and_get_does_not_start(wb_client, wb_subject, no_worker, monkeypatch):
    mid, record, document, identity = _setup(wb_client, wb_subject, no_worker, monkeypatch)
    job, plan, target = _make_job(wb_subject, mid, record, document, identity)
    calls = []
    document_quality_jobs.cancel_job(
        wb_subject.subject_id, job["job_id"], request_id=str(uuid.uuid4()),
        expected_job_revision=job["revision"],
    )
    asyncio.run(document_quality_jobs.run_job(
        wb_subject.subject_id, job["job_id"], vision=_vision(calls), verifier=_verifier(plan["plan_id"]),
    ))
    assert calls == []
    assert document_quality_jobs.get_job(wb_subject.subject_id, job["job_id"])["status"] == "cancelled"


def test_explicit_resume_handles_only_unsent_steps(wb_client, wb_subject, no_worker, monkeypatch):
    mid, record, document, identity = _setup(wb_client, wb_subject, no_worker, monkeypatch)
    job, plan, target = _make_job(wb_subject, mid, record, document, identity)
    interrupted = workbench_jobs.update_job(
        wb_subject.subject_id, job["job_id"],
        mutate=lambda row: {**row, "status": "interrupted", "phase": "interrupted"},
    )
    resumed = document_quality_jobs.resume_job(
        wb_subject.subject_id, job["job_id"], request_id=str(uuid.uuid4()),
        expected_job_revision=interrupted["revision"], expected_plan_id=plan["plan_id"],
    )
    assert resumed["status"] == "queued"
    calls = []
    asyncio.run(document_quality_jobs.run_job(
        wb_subject.subject_id, job["job_id"], vision=_vision(calls), verifier=_verifier(plan["plan_id"]),
    ))
    assert len(calls) == 1
    summary = budget_ledger.BudgetLedger(wb_subject.subject_id, job["job_id"]).summary()
    assert len(summary["attempts"]) == 2



def test_source_change_before_crop_blocks_all_model_calls(wb_client, wb_subject, no_worker, monkeypatch):
    mid, record, document, identity = _setup(wb_client, wb_subject, no_worker, monkeypatch)
    job, plan, target = _make_job(wb_subject, mid, record, document, identity)
    from deeptutor.subjects.workbench_errors import WorkbenchCode, WorkbenchError
    def changed(*args, **kwargs):
        raise WorkbenchError(WorkbenchCode.DOC_SOURCE_CHANGED)
    monkeypatch.setattr(document_quality_jobs, "_record_source", changed)
    calls = []
    finished = asyncio.run(document_quality_jobs.run_job(
        wb_subject.subject_id, job["job_id"], vision=_vision(calls), verifier=_verifier(plan["plan_id"]),
    ))
    assert calls == []
    assert finished["quality_review"]["candidates"] == []
    assert finished["status"] in {"failed", "completed"}


def test_exact_success_cache_avoids_a_second_transcription_call(wb_client, wb_subject, no_worker, monkeypatch):
    from deeptutor.subjects import document_quality_routing
    mid, record, document, identity = _setup(wb_client, wb_subject, no_worker, monkeypatch)
    job1, plan, target = _make_job(wb_subject, mid, record, document, identity)
    calls1 = []
    asyncio.run(document_quality_jobs.run_job(
        wb_subject.subject_id, job1["job_id"], vision=_vision(calls1), verifier=_verifier(plan["plan_id"]),
    ))
    assert len(calls1) == 1
    created = document_quality_jobs.create_job(
        wb_subject.subject_id, request_id=str(uuid.uuid4()), owner="material", owner_id=mid,
        plan_id=plan["plan_id"],
        plan_request={"expected_material_revision": record["revision"],
                      "expected_parse_revision": document["parse_revision"],
                      "expected_text_revision": identity["text_revision"]},
        target_ids=[target["target_id"]],
        budget={"version": 2, "mode": "limited", "max_wire_calls": 4,
                "max_input_tokens": 100_000, "max_output_tokens": 20_000,
                "max_single_output": 1024, "max_concurrency": 1},
    )
    calls2 = []
    finished = asyncio.run(document_quality_jobs.run_job(
        wb_subject.subject_id, created["job"]["job_id"], vision=_vision(calls2),
        verifier=_verifier(plan["plan_id"]),
    ))
    assert calls2 == []
    assert finished["quality_review"]["candidates"][0]["cache_hit"] is True


def test_pair_owner_job_uses_one_shared_ledger_and_returns_candidates(wb_client, wb_subject, no_worker, monkeypatch):
    from deeptutor.subjects import material_catalog, document_quality_contracts as qc
    from tests.subject_workbench.test_document_fusion_publication import _confirmed_and_built
    document, _confirmed, _result = _confirmed_and_built(wb_client, wb_subject)
    pdf_variant = next(row for row in document["variants"] if row["format"] == "pdf")
    record = material_catalog.find_material(wb_subject.subject_id, pdf_variant["material_id"])[0]
    source = {"material_id": record["material_id"], "source_sha256": record["sha256"],
              "material_revision": record["revision"], "unit_kind": "page", "unit_id": "page:1",
              "physical_number": 1}
    target = qc.repair_target({"unit_ref": qc.source_ref(source), "region_id": None,
                               "action": "transcribe", "reason_codes": ["missing_required_region"],
                               "estimated_wire_calls": 1, "max_single_output": 1024})
    plan = qc.repair_plan({"owner": "pair", "source_refs": [source],
                           "expected_revisions": {"fusion_revision": "rev_f"},
                           "assessment_ids": [], "targets": [target], "skipped": [],
                           "unresolved": [], "estimates": {"wire_calls_upper": 1}})
    monkeypatch.setattr(document_quality_jobs, "_plan_for", lambda body: plan)
    job = document_quality_jobs.create_job(
        wb_subject.subject_id, request_id=str(uuid.uuid4()), owner="pair",
        owner_id=document["document_id"], plan_id=plan["plan_id"], plan_request={},
        target_ids=[target["target_id"]],
        budget={"version": 2, "mode": "limited", "max_wire_calls": 3,
                "max_input_tokens": 100_000, "max_output_tokens": 20_000,
                "max_single_output": 1024, "max_concurrency": 1},
    )["job"]
    assert job["quality_review"]["owner"] == "pair"
    calls = []
    finished = asyncio.run(document_quality_jobs.run_job(
        wb_subject.subject_id, job["job_id"], vision=_vision(calls), verifier=_verifier(plan["plan_id"]),
    ))
    assert len(calls) == 1
    assert finished["quality_review"]["candidates"]
    summary = budget_ledger.BudgetLedger(wb_subject.subject_id, job["job_id"]).summary()
    assert len(summary["attempts"]) >= 1
