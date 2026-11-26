"""Coordinator regressions: real execution boundaries, never external models."""
import asyncio
import hashlib
import json
import uuid
from types import SimpleNamespace

import pytest

from deeptutor.subjects import document_fidelity as fidelity, document_quality_jobs as jobs
from deeptutor.subjects import document_visual, workbench_jobs
from deeptutor.subjects.learning import budget_ledger
from deeptutor.subjects.workbench_errors import WorkbenchError
from tests.subject_workbench.test_dq02_jobs import _setup, _make_job, _vision, _verifier
from tests.subject_workbench.test_dq02_composition import _part, _ref
from tests.subject_workbench.test_dq02_verification import _payload, CANDIDATE, IMAGE, INVENTORY


def test_atomic_group_spans_address_actual_composed_text():
    result = fidelity.compose_candidate([
        _part("QUESTION", 1, region="r1", group="q1"),
        _part("CONDITION", 2, region="r2", group="q1"),
    ], owner="material")
    for seg in result["segments"]:
        assert result["text"][seg["span"]["start"]:seg["span"]["end"]] == seg["text"]


def test_pending_atomic_group_retains_every_part():
    result = fidelity.compose_candidate([
        _part("QUESTION", 1, region="r1", group="q1"),
        _part("", 2, region="r2", group="q1", status="pending"),
    ], owner="material")
    assert len(result["pending"]) == 2


def test_region_ids_are_scoped_to_source_and_page():
    result = fidelity.compose_candidate([
        _part("A", 1, region="r1", ref=_ref("mat_a")),
        _part("B", 2, region="r1", ref=_ref("mat_b")),
    ], owner="pair")
    assert result["text"] == "AB"


def test_overlapping_crops_with_different_region_ids_remain_pending():
    left = {**_ref(), "bbox": [0, 0, 0.6, 1]}
    right = {**_ref(), "bbox": [0.4, 0, 1, 1]}
    result = fidelity.compose_candidate([
        _part("left", 1, region="left", ref=left), _part("right", 2, region="right", ref=right),
    ], owner="material")
    assert result["text"] == "left"
    assert result["pending"][0]["status"] == "overlap_unresolved"


def test_unknown_reading_order_cannot_be_inferred_from_input_array():
    result = fidelity.compose_candidate([_part("B", None, region="rB"),
        _part("A", 1, region="rA")], owner="material")
    assert result["text"] == "A"
    assert len(result["pending"]) == 1


def test_conflicting_overlap_remains_pending_instead_of_silently_dropped():
    result = fidelity.compose_candidate([
        _part("A", 1, region="r1"), _part("B", 1, region="r1", cid="other"),
    ], owner="material")
    assert result["pending"]


@pytest.mark.parametrize("change", [
    {"image_refs": ["b" * 64]},
    {"reviewed_regions": ["r_body"]},
    {"image_refs": [{"crop_hash": "b" * 64, "full_image_hash": "e" * 64}]},
    {"coverage_result": "complete", "fidelity_result": "match"},
    {"issues": [{"code": "text_difference", "quoted_text": [], "candidate_span": None}]},
    {"review_id": "../../escape"},
])
def test_malformed_or_contradictory_review_is_unresolved(change):
    result = fidelity.validate_verification(_payload(**change), candidate=CANDIDATE,
        image_evidence=IMAGE, inventory_digest=INVENTORY)
    assert result["status"] == "unresolved"


def test_empty_agreement_is_not_complete():
    result = fidelity.compare_transcript("", "")
    assert result["coverage_result"] != "complete"
    assert result["fidelity_result"] != "match"


def test_cache_is_bound_to_output_limit():
    base = {"plan_id": "p", "model_ref": {}, "budget": {"max_single_output": 1024}}
    changed = {**base, "budget": {"max_single_output": 4096}}
    assert jobs._cache_key(base, {"target_id": "t"}, {"crop_hash": "h"}) != jobs._cache_key(
        changed, {"target_id": "t"}, {"crop_hash": "h"})


def test_default_worker_sends_independent_raw_transcription_and_real_verification(
    wb_client, wb_subject, no_worker, monkeypatch,
):
    setup = _setup(wb_client, wb_subject, no_worker, monkeypatch)
    job, plan, _ = _make_job(wb_subject, *setup)
    ref = {"profile_id": "fixture", "model_id": "fixture", "fingerprint": "a" * 64}
    monkeypatch.setattr(document_visual, "resolve_model_ref", lambda _: {
        "runtime": {"model": "fixture", "api_key": "", "base_url": "http://127.0.0.1"},
        "output_limit": 4096})
    jobs._update_meta(wb_subject.subject_id, job["job_id"], lambda m: {**m, "model_ref": ref})
    calls = []
    raw = "  code:\n    x = 1\n"
    async def response(**kwargs):
        calls.append(kwargs)
        return SimpleNamespace(content=raw if len(calls) == 1 else '{"pass": true}',
            finish_reason="stop", usage=None)
    monkeypatch.setattr(document_visual.factory, "complete_response", response)
    result = asyncio.run(jobs.run_job(wb_subject.subject_id, job["job_id"]))
    assert len(calls) == 2
    assert "[UNREADABLE]" in calls[0]["prompt"]
    assert raw in calls[1]["prompt"] or json.dumps(raw) in calls[1]["prompt"]
    assert all(c["max_retries"] == 0 and c["strict_image_attempt"] for c in calls)
    assert "Return only the requested JSON review" in calls[1]["system_prompt"]
    assert result["quality_review"]["candidates"][0]["text"] == raw
    assert len(budget_ledger.BudgetLedger(wb_subject.subject_id, job["job_id"]).summary()["attempts"]) == 2


def test_source_change_after_crop_sends_zero(wb_client, wb_subject, no_worker, monkeypatch):
    setup = _setup(wb_client, wb_subject, no_worker, monkeypatch)
    job, plan, _ = _make_job(wb_subject, *setup)
    original = jobs._crop_for_target
    def crop(*args):
        result = original(*args)
        jobs._record_source(args[0], args[2]["unit_ref"]).write_bytes(b"replaced source")
        return result
    monkeypatch.setattr(jobs, "_crop_for_target", crop)
    calls = []
    result = asyncio.run(jobs.run_job(wb_subject.subject_id, job["job_id"],
        vision=_vision(calls), verifier=_verifier(plan["plan_id"])))
    assert calls == []
    assert result["quality_review"]["candidates"] == []


def test_cancel_during_transcription_does_not_save_or_verify_late_result(
    wb_client, wb_subject, no_worker, monkeypatch,
):
    setup = _setup(wb_client, wb_subject, no_worker, monkeypatch)
    job, plan, _ = _make_job(wb_subject, *setup)
    async def vision(*args):
        current = jobs.get_job(wb_subject.subject_id, job["job_id"])
        assert current["status"] == "running"
        jobs.cancel_job(wb_subject.subject_id, job["job_id"], request_id=str(uuid.uuid4()),
                       expected_job_revision=current["revision"])
        return await _vision([])(*args)
    result = asyncio.run(jobs.run_job(wb_subject.subject_id, job["job_id"],
        vision=vision, verifier=_verifier(plan["plan_id"])))
    assert result["status"] == "cancelled"
    assert not result["quality_review"]["candidates"]
    assert len(budget_ledger.BudgetLedger(wb_subject.subject_id, job["job_id"]).summary()["attempts"]) == 1


def test_resume_rechecks_current_plan(wb_client, wb_subject, no_worker, monkeypatch):
    setup = _setup(wb_client, wb_subject, no_worker, monkeypatch)
    job, plan, _ = _make_job(wb_subject, *setup)
    interrupted = workbench_jobs.update_job(wb_subject.subject_id, job["job_id"],
        mutate=lambda row: {**row, "status": "interrupted"})
    monkeypatch.setattr(jobs, "_plan_for", lambda _: {"plan_id": "changed"})
    with pytest.raises(WorkbenchError):
        jobs.resume_job(wb_subject.subject_id, job["job_id"], request_id=str(uuid.uuid4()),
            expected_job_revision=interrupted["revision"], expected_plan_id=plan["plan_id"])


def test_candidate_is_durable_before_verifier_and_crash_never_resends(
    wb_client, wb_subject, no_worker, monkeypatch,
):
    setup = _setup(wb_client, wb_subject, no_worker, monkeypatch)
    job, plan, _ = _make_job(wb_subject, *setup)
    calls, observed = [], []
    async def crash(candidate, evidence):
        observed.extend(jobs.get_job(wb_subject.subject_id, job["job_id"])["quality_review"]["candidates"])
        raise asyncio.CancelledError()
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(jobs.run_job(wb_subject.subject_id, job["job_id"], vision=_vision(calls), verifier=crash))
    assert observed
    stopped = jobs.get_job(wb_subject.subject_id, job["job_id"])
    assert stopped["status"] == "interrupted"
    resumed = jobs.resume_job(wb_subject.subject_id, job["job_id"], request_id=str(uuid.uuid4()),
        expected_job_revision=stopped["revision"], expected_plan_id=plan["plan_id"])
    result = asyncio.run(jobs.run_job(wb_subject.subject_id, resumed["job_id"],
        vision=_vision(calls), verifier=_verifier(plan["plan_id"])))
    assert len(calls) == 1
    assert result["quality_review"]["candidates"]
    assert any(s["status"] == "unknown" for s in result["quality_review"]["steps"])


def test_real_pair_api_plan_runs_without_mocking_plan(wb_client, wb_subject, no_worker, monkeypatch):
    from tests.subject_workbench.test_document_fusion_publication import _confirmed_and_built
    from tests.subject_workbench import test_document_alignment as fixtures
    import pymupdf
    original_pdf = fixtures._pdf_bytes
    def pdf_with_diagram(pages):
        doc = pymupdf.open(stream=original_pdf(pages), filetype="pdf")
        doc[0].draw_rect(pymupdf.Rect(80, 200, 450, 600), color=(1, 0, 0), fill=(0.7, 0.1, 0.1))
        data = doc.tobytes(); doc.close(); return data
    monkeypatch.setattr(fixtures, "_pdf_bytes", pdf_with_diagram)
    document, confirmed, result = _confirmed_and_built(wb_client, wb_subject)
    body = {"expected_fusion_revision": result["fusion_revision"],
        "expected_document_revision": result["document_revision"],
        "expected_alignment_revision": result["alignment_revision"], "mode": "all_problems"}
    root = f"/api/v1/subjects/{wb_subject.subject_id}"
    response = wb_client.post(root + f"/document-pairs/{document['document_id']}/fusion/review-plan", json=body)
    assert response.status_code == 200, response.text
    plan = response.json()
    target = next(t for t in plan["targets"] + plan["unresolved"] if t["unit_ref"]["unit_kind"] == "page")
    calls, results = [], []
    original = jobs.run_job
    async def local(*args):
        results.append(await original(*args, vision=_vision(calls), verifier=_verifier(plan["plan_id"])))
    monkeypatch.setattr(jobs, "run_job", local)
    response = wb_client.post(root + "/document-quality-jobs", json={"request_id": str(uuid.uuid4()),
        "owner": "pair", "owner_id": document["document_id"], "plan_request": body,
        "plan_id": plan["plan_id"], "target_ids": [target["target_id"]]})
    assert response.status_code == 202, response.text
    assert len(calls) == 1
    assert results[0]["quality_review"]["candidates"]
    assert results[0]["quality_review"]["reviews"][0]["machine_reviewed"]
    assert len(budget_ledger.BudgetLedger(wb_subject.subject_id, results[0]["job_id"]).summary()["attempts"]) == 2


@pytest.mark.parametrize("rotation", [0, 90, 180, 270])
def test_pdf_structure_bbox_and_crop_pixels_share_rotated_cropbox_frame(tmp_path, rotation):
    import pymupdf
    from PIL import Image
    from io import BytesIO
    from deeptutor.subjects import document_pair_sources
    path = tmp_path / "rotated.pdf"
    doc = pymupdf.open(); page = doc.new_page(width=400, height=500)
    page.draw_rect(pymupdf.Rect(80, 100, 230, 150), color=None, fill=(0.9, 0.1, 0.1))
    page.insert_text((100, 130), "SOURCE", fontsize=14)
    page.set_cropbox(pymupdf.Rect(30, 40, 380, 480)); page.set_rotation(rotation)
    doc.save(path); doc.close()
    block = document_pair_sources.pdf_page_blocks(path)[1][0]
    e = document_visual.render_region_evidence(path, page=1, bbox=block["bbox"], padding=0.01)
    image = Image.open(BytesIO(e["image_bytes"])).convert("RGB")
    pixels = list(image.getdata())
    assert sum(r > 150 and g < 80 and b < 80 for r, g, b in pixels) / len(pixels) > 0.6


@pytest.mark.parametrize("budget", [
    {"version": 2, "mode": "unlimited", "max_wire_calls": None, "max_input_tokens": None,
     "max_output_tokens": None, "max_single_output": 3072, "max_concurrency": 1},
    {"version": 2, "mode": "limited", "max_wire_calls": 3, "max_input_tokens": 20000,
     "max_output_tokens": 10000, "max_single_output": 128, "max_concurrency": 1},
])
def test_authorized_output_cap_and_unlimited_budget_are_respected(
    wb_client, wb_subject, no_worker, monkeypatch, budget,
):
    setup = _setup(wb_client, wb_subject, no_worker, monkeypatch)
    job, plan, target = _make_job(wb_subject, *setup)
    jobs.cancel_job(wb_subject.subject_id, job["job_id"], request_id=str(uuid.uuid4()),
                    expected_job_revision=job["revision"])
    created = jobs.create_job(wb_subject.subject_id, request_id=str(uuid.uuid4()),
        owner="material", owner_id=setup[0], plan_id=plan["plan_id"],
        plan_request=job["metadata"]["plan_request"], target_ids=[target["target_id"]], budget=budget)
    caps = []
    async def call(*args):
        caps.append(args[-1]); return await _vision([])(*args)
    finished = asyncio.run(jobs.run_job(wb_subject.subject_id, created["job"]["job_id"],
        vision=call, verifier=_verifier(plan["plan_id"])))
    assert caps == [budget["max_single_output"]]
    assert finished["coverage"]["state"] == "complete"
    assert finished["metadata"]["budget"]["max_wire_calls"] == budget["max_wire_calls"]


def test_malformed_budget_is_rejected_before_job_registration(wb_client, wb_subject, no_worker, monkeypatch):
    setup = _setup(wb_client, wb_subject, no_worker, monkeypatch)
    job, plan, target = _make_job(wb_subject, *setup)
    before = len(workbench_jobs.list_job_records(wb_subject.subject_id))
    with pytest.raises(WorkbenchError):
        jobs.create_job(wb_subject.subject_id, request_id=str(uuid.uuid4()), owner="material",
            owner_id=setup[0], plan_id=plan["plan_id"], plan_request=job["metadata"]["plan_request"],
            target_ids=[target["target_id"]], budget={"version": 2, "max_wire_calls": "invalid"})
    assert len(workbench_jobs.list_job_records(wb_subject.subject_id)) == before


def test_cancel_and_resume_are_idempotent_and_keep_original_budget(wb_client, wb_subject, no_worker, monkeypatch):
    setup = _setup(wb_client, wb_subject, no_worker, monkeypatch)
    job, plan, _ = _make_job(wb_subject, *setup)
    rid = str(uuid.uuid4())
    stopped = jobs.cancel_job(wb_subject.subject_id, job["job_id"], request_id=rid, expected_job_revision=job["revision"])
    assert jobs.cancel_job(wb_subject.subject_id, job["job_id"], request_id=rid,
                          expected_job_revision=job["revision"])["duplicate"]
    rid = str(uuid.uuid4())
    kwargs = dict(request_id=rid, expected_job_revision=stopped["revision"], expected_plan_id=plan["plan_id"])
    resumed = jobs.resume_job(wb_subject.subject_id, job["job_id"], **kwargs)
    assert jobs.resume_job(wb_subject.subject_id, job["job_id"], **kwargs)["duplicate"]
    assert resumed["metadata"]["budget"] == job["metadata"]["budget"]


def test_transcription_cache_is_not_used_after_source_changes(wb_client, wb_subject, no_worker, monkeypatch):
    setup = _setup(wb_client, wb_subject, no_worker, monkeypatch)
    job, plan, _ = _make_job(wb_subject, *setup)
    async def change_after_send(*args):
        target = job["quality_review"]["targets"][0]
        jobs._record_source(wb_subject.subject_id, target["unit_ref"]).write_bytes(b"changed during call")
        return await _vision([])(*args)
    result = asyncio.run(jobs.run_job(wb_subject.subject_id, job["job_id"], vision=change_after_send,
                                    verifier=_verifier(plan["plan_id"])))
    assert not result["quality_review"]["candidates"]
    assert len(budget_ledger.BudgetLedger(wb_subject.subject_id, job["job_id"]).summary()["attempts"]) == 1


def test_one_justified_expansion_preserves_crop_and_shares_budget(wb_client, wb_subject, no_worker, monkeypatch):
    setup = _setup(wb_client, wb_subject, no_worker, monkeypatch)
    job, plan, _ = _make_job(wb_subject, *setup)
    assert job["quality_review"]["targets"][0]["bbox"]
    calls = []
    async def read(*args):
        result = await _vision(calls)(*args)
        if len(calls) == 1:
            result["text"] = "BODY [UNREADABLE]"
        return result
    result = asyncio.run(jobs.run_job(wb_subject.subject_id, job["job_id"], vision=read,
                                    verifier=_verifier(plan["plan_id"])))
    assert len(calls) == 2 and calls[0]["bbox"] and calls[1]["bbox"] is None
    assert len(result["quality_review"]["candidates"]) == 2
    assert result["quality_review"]["candidates"][0]["text"] == "BODY [UNREADABLE]"
    assert result["quality_review"]["candidates"][1]["scope"] == "full_page"
    assert len(budget_ledger.BudgetLedger(wb_subject.subject_id, job["job_id"]).summary()["attempts"]) == 3


def test_new_fragment_cannot_get_always_pass_review(wb_client, wb_subject, no_worker, monkeypatch):
    setup = _setup(wb_client, wb_subject, no_worker, monkeypatch)
    job, plan, _ = _make_job(wb_subject, *setup)
    async def fragment(*args):
        result = await _vision([])(*args); result["text"] = "TITLE"; return result
    async def pass_review(candidate, evidence):
        response = await _verifier(plan["plan_id"])(candidate, evidence)
        response["review"].update(coverage_result="complete", fidelity_result="match", issues=[])
        return response
    result = asyncio.run(jobs.run_job(wb_subject.subject_id, job["job_id"], vision=fragment, verifier=pass_review))
    assert result["quality_review"]["candidates"][0]["quality_assessment"]["coverage_state"] == "definite_gap"
    assert result["quality_review"]["reviews"][0]["status"] == "unresolved"
