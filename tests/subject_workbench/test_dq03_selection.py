"""DQ-03-01: explicit quality-candidate import, selection, revoke and confirmation."""

from __future__ import annotations

import asyncio
import hashlib
import uuid

from deeptutor.subjects import document_fusion, document_quality_jobs, workbench_jobs
from tests.subject_workbench.test_dq02_coordinator import _verifier
from tests.subject_workbench.test_dq02_jobs import _vision
from tests.subject_workbench.test_document_fusion_publication import _confirmed_and_built


def _quality_candidate(wb_client, wb_subject, monkeypatch):
    import pymupdf
    from tests.subject_workbench import test_document_alignment as fixtures
    original_pdf = fixtures._pdf_bytes
    def pdf_with_diagram(pages):
        doc = pymupdf.open(stream=original_pdf(pages), filetype="pdf")
        doc[0].draw_rect(pymupdf.Rect(80, 200, 450, 600), color=(1, 0, 0), fill=(0.7, 0.1, 0.1))
        data = doc.tobytes(); doc.close(); return data
    monkeypatch.setattr(fixtures, "_pdf_bytes", pdf_with_diagram)
    document, _confirmed, result = _confirmed_and_built(wb_client, wb_subject)
    body = {"expected_fusion_revision": result["fusion_revision"],
            "expected_document_revision": result["document_revision"],
            "expected_alignment_revision": result["alignment_revision"], "mode": "all_problems"}
    root = f"/api/v1/subjects/{wb_subject.subject_id}"
    plan_response = wb_client.post(root + f"/document-pairs/{document['document_id']}/fusion/review-plan", json=body)
    assert plan_response.status_code == 200, plan_response.text
    plan = plan_response.json()
    target = (plan["targets"] + plan["unresolved"])[0]
    created = document_quality_jobs.create_job(
        wb_subject.subject_id, request_id=str(uuid.uuid4()), owner="pair",
        owner_id=document["document_id"], plan_id=plan["plan_id"], plan_request=body,
        target_ids=[target["target_id"]],
        budget={"version": 2, "mode": "limited", "max_wire_calls": 3,
                "max_input_tokens": 100_000, "max_output_tokens": 20_000,
                "max_single_output": 1024, "max_concurrency": 1},
    )["job"]
    calls = []
    finished = asyncio.run(document_quality_jobs.run_job(
        wb_subject.subject_id, created["job_id"], vision=_vision(calls), verifier=_verifier(plan["plan_id"]),
    ))
    assert finished["quality_review"]["candidates"]
    return document, result, finished, plan


def test_import_select_revoke_and_confirm_are_separate(wb_client, wb_subject, no_worker, monkeypatch):
    document, result, job, plan = _quality_candidate(wb_client, wb_subject, monkeypatch)
    candidate = job["quality_review"]["candidates"][0]
    root = f"/api/v1/subjects/{wb_subject.subject_id}"
    base = f"{root}/document-pairs/{document['document_id']}"
    import_body = {
        "request_id": str(uuid.uuid4()), "expected_fusion_revision": result["fusion_revision"],
        "expected_document_revision": result["document_revision"],
        "expected_alignment_revision": result["alignment_revision"],
        "quality_job_id": job["job_id"], "expected_job_revision": job["revision"],
        "candidate_ids": [candidate["candidate_id"]],
    }
    imported = wb_client.post(base + "/fusion/quality-candidates", json=import_body)
    assert imported.status_code == 201, imported.text
    imported_body = imported.json()
    assert imported_body["imported_candidate_ids"] == [candidate["candidate_id"]]
    fusion = wb_client.get(base + "/fusion").json()
    imported_candidate = next(c for u in fusion["units"] for s in u["segments"] for c in s["candidates"]
                              if c["candidate_id"] == candidate["candidate_id"])
    assert imported_candidate["method"] == "quality_candidate"
    assert imported_candidate["quality_job_id"] == job["job_id"]
    replay = wb_client.post(base + "/fusion/quality-candidates", json=import_body)
    assert replay.status_code == 201
    assert replay.json()["fusion_revision"] == imported_body["fusion_revision"]
    segment = next(s for u in fusion["units"] for s in u["segments"]
                   if any(c["candidate_id"] == candidate["candidate_id"] for c in s["candidates"]))
    selected = wb_client.patch(base + "/fusion/selection", json={
        "request_id": str(uuid.uuid4()), "expected_fusion_revision": imported_body["fusion_revision"],
        "expected_document_revision": fusion["document_revision"],
        "expected_alignment_revision": fusion["alignment_revision"],
        "logical_unit_id": segment["logical_unit_id"], "segment_id": segment["segment_id"],
        "candidate_id": candidate["candidate_id"], "action": "select",
    })
    assert selected.status_code == 200, selected.text
    selected_segment = next(s for u in selected.json()["units"] for s in u["segments"]
                            if s["segment_id"] == segment["segment_id"])
    assert selected_segment["selection"]["decision"] == "user_selected"
    conflict_count = len(selected_segment.get("conflicts") or [])
    revoked = wb_client.patch(base + "/fusion/selection", json={
        "request_id": str(uuid.uuid4()), "expected_fusion_revision": selected.json()["fusion_revision"],
        "expected_document_revision": fusion["document_revision"],
        "expected_alignment_revision": fusion["alignment_revision"],
        "logical_unit_id": segment["logical_unit_id"], "segment_id": segment["segment_id"],
        "action": "revoke",
    })
    assert revoked.status_code == 200, revoked.text
    revoked_segment = next(s for u in revoked.json()["units"] for s in u["segments"]
                           if s["segment_id"] == segment["segment_id"])
    assert revoked_segment["selection"] is None
    assert len(revoked_segment.get("conflicts") or []) == conflict_count
    assessment = next(c["quality_assessment"] for u in revoked.json()["units"] for s in u["segments"]
                      for c in s["candidates"] if c["candidate_id"] == candidate["candidate_id"])
    image_hash = next(c.get("quality_evidence", {}).get("crop_hash")
                      for u in revoked.json()["units"] for s in u["segments"]
                      for c in s["candidates"] if c["candidate_id"] == candidate["candidate_id"])
    region = (candidate.get("regions") or [{}])[0].get("region_id") or candidate.get("region_id")
    confirm = wb_client.post(base + "/fusion/quality-confirmations", json={
        "request_id": str(uuid.uuid4()), "expected_fusion_revision": revoked.json()["fusion_revision"],
        "expected_document_revision": fusion["document_revision"],
        "expected_alignment_revision": fusion["alignment_revision"],
        "candidate_id": candidate["candidate_id"], "text_hash": candidate["raw_text_sha256"],
        "assessment_id": assessment["assessment_id"], "image_hash": image_hash,
        "region_ids": [region],
    })
    assert confirm.status_code == 200, confirm.text
    confirmed = confirm.json()["quality_assessment"]
    assert confirmed["assessed_by"] == "user" and confirmed["confirmation_state"] == "user_confirmed"
    assert confirm.json()["quality_assessment"]["coverage_state"] == assessment["coverage_state"]
    forged = wb_client.post(base + "/fusion/quality-confirmations", json={
        "request_id": str(uuid.uuid4()), "expected_fusion_revision": revoked.json()["fusion_revision"],
        "expected_document_revision": fusion["document_revision"],
        "expected_alignment_revision": fusion["alignment_revision"],
        "candidate_id": candidate["candidate_id"], "text_hash": candidate["raw_text_sha256"],
        "assessment_id": assessment["assessment_id"], "image_hash": image_hash,
        "region_ids": [region], "actor": "admin", "assessed_by": "user",
    })
    assert forged.status_code == 400
    stale = wb_client.post(base + "/fusion/quality-confirmations", json={
        "request_id": str(uuid.uuid4()), "expected_fusion_revision": result["fusion_revision"],
        "expected_document_revision": fusion["document_revision"],
        "expected_alignment_revision": fusion["alignment_revision"],
        "candidate_id": candidate["candidate_id"], "text_hash": candidate["raw_text_sha256"],
        "assessment_id": assessment["assessment_id"], "image_hash": image_hash,
        "region_ids": [region],
    })
    assert stale.status_code in {400, 409}


def test_import_rejects_wrong_job_and_old_plan(wb_client, wb_subject, no_worker, monkeypatch):
    document, result, job, plan = _quality_candidate(wb_client, wb_subject, monkeypatch)
    root = f"/api/v1/subjects/{wb_subject.subject_id}"
    body = {"request_id": str(uuid.uuid4()), "expected_fusion_revision": result["fusion_revision"],
            "expected_document_revision": result["document_revision"],
            "expected_alignment_revision": result["alignment_revision"],
            "quality_job_id": job["job_id"], "expected_job_revision": job["revision"],
            "candidate_ids": [job["quality_review"]["candidates"][0]["candidate_id"]]}
    bad = {**body, "expected_job_revision": "jrev_old"}
    assert wb_client.post(root + f"/document-pairs/{document['document_id']}/fusion/quality-candidates",
                          json=bad).status_code in {400, 409}
    body["quality_job_id"] = "swj_missing"
    assert wb_client.post(root + f"/document-pairs/{document['document_id']}/fusion/quality-candidates",
                          json=body).status_code in {400, 404, 409}
