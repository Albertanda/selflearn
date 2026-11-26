"""DQ-02-06: real crop -> transcription -> review -> composed candidate chain."""

from __future__ import annotations

import asyncio
import hashlib
import json
from pathlib import Path

import pymupdf
import pytest

from deeptutor.subjects import document_fidelity, document_quality_jobs, material_text
from tests.subject_workbench.test_doc_recognition import (
    _candidate, _create, _fake_parse, _material_record, _run, _text_only_settings, _upload_one,
)


def _source_pdf():
    document = pymupdf.open(); page = document.new_page(width=420, height=520)
    page.insert_text((45, 55), "TITLE OF PAGE", fontsize=14)
    page.insert_text((45, 260), "BODY CONTENT THAT MUST REMAIN", fontsize=14)
    page.draw_rect(pymupdf.Rect(40, 240, 380, 290), color=(0.8, 0.1, 0.1), width=2)
    data = document.tobytes(); document.close(); return data


def _setup(wb_client, wb_subject, no_worker, monkeypatch):
    _text_only_settings()
    mid = _upload_one(wb_client, wb_subject, name="integration-source.pdf", body=_source_pdf(),
                      mime="application/pdf")
    _fake_parse(monkeypatch, [{"type": "text", "text": "TITLE OF PAGE", "page_idx": 0}])
    job = _run(wb_subject, _create(wb_subject, mid, force=True)["job"]["job_id"])
    document = _candidate(wb_subject, job)
    record = _material_record(wb_subject, mid)
    identity = material_text.current_text_identity(wb_subject.subject_id, mid, record=record)
    return mid, record, document, identity


def _job(wb_subject, mid, record, document, identity):
    from deeptutor.subjects import document_quality_routing
    plan = document_quality_routing.material_review_plan(
        wb_subject.subject_id, mid, expected_material_revision=record["revision"],
        expected_parse_revision=document["parse_revision"],
        expected_text_revision=identity["text_revision"],
    )
    target = plan["targets"][0]
    created = document_quality_jobs.create_job(
        wb_subject.subject_id, request_id=__import__("uuid").uuid4().__str__(),
        owner="material", owner_id=mid, plan_id=plan["plan_id"],
        plan_request={"expected_material_revision": record["revision"],
                      "expected_parse_revision": document["parse_revision"],
                      "expected_text_revision": identity["text_revision"]},
        target_ids=[target["target_id"]],
        budget={"version": 2, "mode": "limited", "max_wire_calls": 3,
                "max_input_tokens": 100_000, "max_output_tokens": 20_000,
                "max_single_output": 1024, "max_concurrency": 1},
    )
    return created["job"], plan


def _vision():
    async def fake(image_bytes, page, bbox, max_tokens):
        return {"text": "TITLE OF PAGE\nBODY CONTENT THAT MUST REMAIN", "finish_reason": "stop",
                "usage_source": "provider_reported", "actual_input_tokens": 12,
                "actual_output_tokens": 8, "usage_complete": True}
    return fake


def _verifier(plan_id):
    async def fake(candidate, evidence):
        span = {"start": 0, "end": 5, "unit": "codepoint"}
        return {"review": {
            "review_id": "vr_integration", "candidate_id": candidate["candidate_id"],
            "candidate_text_sha256": hashlib.sha256(candidate["text"].encode()).hexdigest(),
            "inventory_digest": plan_id,
            "image_refs": [{"crop_hash": evidence["crop_hash"], "full_image_hash": evidence["full_image_hash"]}],
            "reviewed_regions": [{"region_id": evidence["region_id"]}],
            "coverage_result": "partial", "fidelity_result": "mismatch",
            "issues": [{"code": "critical_symbol_difference", "region_id": evidence["region_id"],
                        "candidate_span": span, "quoted_text": candidate["text"][:5],
                        "observed_difference": "needs human review", "certainty": "uncertain",
                        "evidence_refs": ["pixels"]}],
        }, "usage": {"usage_source": "provider_reported", "actual_input_tokens": 5,
                     "actual_output_tokens": 3, "usage_complete": True}}
    return fake


def test_quality_job_returns_crop_candidate_review_without_adoption(wb_client, wb_subject, no_worker, monkeypatch):
    mid, record, document, identity = _setup(wb_client, wb_subject, no_worker, monkeypatch)
    before = material_text.current_text_identity(wb_subject.subject_id, mid, record=record)
    job, plan = _job(wb_subject, mid, record, document, identity)
    finished = asyncio.run(document_quality_jobs.run_job(
        wb_subject.subject_id, job["job_id"], vision=_vision(), verifier=_verifier(plan["plan_id"]),
    ))
    assert finished["quality_review"]["candidates"]
    candidate = finished["quality_review"]["candidates"][0]
    assert candidate["adopted"] is False
    review = finished["quality_review"]["reviews"][0]
    assert review["user_confirmed"] is False
    assert review["machine_reviewed"] is True
    composed = finished["quality_review"]["composed"]
    assert composed["status"] == "candidate"
    assert composed["text"] == candidate["text"]
    image_step = next(step for step in finished["quality_review"]["steps"]
                      if step.get("evidence") and step.get("image_refs"))
    evidence = image_step["evidence"]
    response = wb_client.get(
        f"/api/v1/subjects/{wb_subject.subject_id}/document-quality-jobs/{job['job_id']}/images/{evidence['image_id']}"
    )
    assert response.status_code == 200
    assert hashlib.sha256(response.content).hexdigest() == evidence["crop_hash"]
    from PIL import Image
    from io import BytesIO
    with Image.open(BytesIO(response.content)) as image:
        assert image.width > 50 and image.height > 50
    after = material_text.current_text_identity(wb_subject.subject_id, mid, record=record)
    assert after == before
    assert document_quality_jobs.get_job(wb_subject.subject_id, job["job_id"])["status"] in {"completed", "failed"}


def test_offline_replay_uses_new_directory_and_reports_24_and_294(tmp_path):
    from scripts import check_document_quality_evidence as replay
    evidence = Path(".phase1-evidence/dl-full-live-xvecjhtk").resolve()
    if not evidence.is_dir():
        pytest.skip("frozen historical evidence is unavailable")
    out = tmp_path / "replay"
    assert replay.main(["--evidence", str(evidence), "--out", str(out)]) == 0
    rows = json.loads((out / "replay-24.json").read_text())["rows"]
    overview = json.loads((out / "replay-all-294.json").read_text())
    assert len(rows) == 24 and overview["pages"] == 294
    assert overview["model_calls"] == 0 and overview["index_jobs"] == 0


def test_composed_candidate_keeps_pending_and_different_positions():
    from deeptutor.subjects import document_quality_contracts as qc
    ref = {"material_id": "mat_x", "source_sha256": "a" * 64, "material_revision": "rev1",
           "unit_kind": "page", "unit_id": "page:1", "physical_number": 1}
    parts = [{"candidate_id": "c1", "text": "x^2", "source_ref": ref,
              "regions": [{"region_id": "r1", "order": 1}], "status": "located"},
             {"candidate_id": "c2", "text": "x^2", "source_ref": ref,
              "regions": [{"region_id": "r2", "order": 2}], "status": "located"},
             {"candidate_id": "c3", "text": "", "source_ref": ref,
              "regions": [{"region_id": "r3", "order": 3}], "status": "pending"}]
    result = document_fidelity.compose_candidate(parts, owner="material")
    assert result["text"] == "x^2x^2"
    assert len(result["pending"]) == 1
    assert result["source_refs"][0]["material_revision"] == "rev1"
