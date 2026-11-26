"""Coordinator acceptance at automatic-repair authorization boundaries."""
from __future__ import annotations

import asyncio
import uuid

import pytest

from deeptutor.subjects import document_auto_repair as auto
from deeptutor.subjects import (
    document_policy,
    document_recognition,
    material_reader,
    source_preparation,
    workbench_jobs,
)
from deeptutor.subjects.learning import budget_ledger
from tests.subject_workbench.test_doc_recognition import (
    _engine_request,
    _fake_parse,
    _text_only_settings,
)
from tests.subject_workbench.test_doc_visual import _fake_vision, _identity, _pdf_pages, _upload_one
from tests.subject_workbench.test_doc_visual import visual_catalog as _catalog_fixture
from tests.subject_workbench.test_f04_policy import wb_client as _client_fixture


@pytest.fixture
def wb_client(request):
    return request.getfixturevalue("_client_fixture")


@pytest.fixture
def visual_catalog(request):
    return request.getfixturevalue("_catalog_fixture")


def _create(subject, mid, *, request_id=None, enabled=None, budget=None):
    identity, record = _identity(subject, mid)
    return document_recognition.create_parse_job(subject.subject_id, mid, request_id=request_id or str(uuid.uuid4()),
        expected_material_revision=record["revision"], expected_effective_text_signature=identity["effective_text_signature"],
        engine_request=_engine_request(), scope="all", pages=[], force=True, allow_fallback=False, max_pages=None,
        auto_repair_after_parse=enabled, auto_repair_budget=budget, background_tasks=None)


def test_legacy_projection_uses_its_actual_quality_rows():
    projection = {"quality_pages": [{"page": 1, "status": "complete", "reason": ""},
                                    {"page": 2, "status": "needs_review", "reason": "replacement_characters"}], "blocks": []}
    assert [t["page"] for t in auto.automatic_repair_targets(projection, source_suffix=".pdf")] == [2]


@pytest.mark.parametrize("explicit", [False, True])
def test_legacy_auto_plan_respects_frozen_model_output_limit(tmp_path, monkeypatch, explicit):
    monkeypatch.setattr(auto, "_root", lambda *a: tmp_path)
    monkeypatch.setattr(auto.source_ocr, "current_ocr_identity", lambda: "frozen-ocr")
    monkeypatch.setattr(auto.document_visual, "resolve_model_ref", lambda ref: {"output_limit": 512})
    policy = {"policy_revision": "frozen"}
    if explicit:
        policy["authorized_budget"] = auto.repair_plan.default_budget(1, model_output_limit=4096)
    entry = auto._entry("subject", "parent", {"auto_repair": policy},
                        {"material_id": "m", "revision": "r", "sha256": "a" * 64},
                        [{"page": 1}], kind="page_reprocess", model_ref={"model_id": "small"})
    assert entry["budget"]["max_single_output"] == 512


def test_missing_snapshot_never_backfills_old_parent(wb_subject, monkeypatch):
    monkeypatch.setattr(workbench_jobs, "read_job", lambda *a: {"metadata": {}})
    writes = []
    monkeypatch.setattr(auto, "_write_parent", lambda *a: writes.append(a))
    dto, _ = auto._legacy_parent_dto(wb_subject.subject_id, "old")
    assert dto["enabled"] is False
    assert writes == []


def test_parse_replay_survives_subject_policy_change(wb_client, wb_subject, no_worker):
    _text_only_settings()
    mid = _upload_one(wb_client, wb_subject, name="replay.pdf", body=_pdf_pages(1), mime="application/pdf")
    request_id = str(uuid.uuid4())
    first = _create(wb_subject, mid, request_id=request_id)
    p = document_policy.read_policy(wb_subject.subject_id)
    document_policy.update_policy(wb_subject.subject_id, request_id=str(uuid.uuid4()), expected_revision=p["revision"], auto_repair_after_parse=False)
    second = _create(wb_subject, mid, request_id=request_id)
    assert second["duplicate"] and first["job"]["job_id"] == second["job"]["job_id"]


def test_policy_corrupt_request_history_is_not_silently_reset(wb_subject):
    path = document_policy._requests_path(wb_subject.subject_id)
    path.write_text("{broken", encoding="utf-8")
    from deeptutor.subjects.workbench_errors import WorkbenchError
    with pytest.raises(WorkbenchError):
        document_policy.update_policy(wb_subject.subject_id, request_id=str(uuid.uuid4()), expected_revision=document_policy.DEFAULT_REVISION, auto_repair_after_parse=False)


def test_shared_parent_ledger_is_still_active_after_child(wb_client, wb_subject, no_worker, monkeypatch):
    _text_only_settings()
    mid = _upload_one(wb_client, wb_subject, name="shared.pdf", body=_pdf_pages(1), mime="application/pdf")
    parent = next(j for j in workbench_jobs.list_job_records(wb_subject.subject_id) if j.get("kind") == "document_prepare")
    _, record = _identity(wb_subject, mid)
    monkeypatch.setattr(material_reader, "source_blocks", lambda *a: {"status": "available", "quality_pages": [{"page": 1, "status": "needs_review", "reason": "replacement_characters"}], "quality_signature": "stable"})
    async def ocr(*args, **kwargs):
        return {"status": "needs_review", "artifact_sha256": "b" * 64, "usage": {"usage_source": "unavailable"}}
    monkeypatch.setattr("deeptutor.subjects.source_ocr.ensure_pdf_page_ocr", ocr)
    ledger = budget_ledger.open_for_job(wb_subject.subject_id, parent["job_id"], budget=auto.repair_plan.default_budget(1, model_output_limit=4096))
    child = source_preparation.create_page_reprocess_job(wb_subject.subject_id, material_id=mid, pages=[1],
        expected_material_revision=record["revision"], request_id=str(uuid.uuid4()), background_tasks=None,
        budget={**auto.repair_plan.default_budget(1, model_output_limit=4096), "max_single_output": 4096}, budget_ledger_id=parent["job_id"], auto_repair_parent_job_id=parent["job_id"])
    asyncio.run(source_preparation.run_page_reprocess_job(wb_subject.subject_id, child["job"]["job_id"]))
    assert ledger.summary()["status"] == "active"
    ledger.reserve(input_tokens=1, output_tokens=0, model_id="embedding")


def test_parent_stays_running_until_auto_child_finishes(wb_client, wb_subject, no_worker, monkeypatch, visual_catalog):
    _text_only_settings()
    mid = _upload_one(wb_client, wb_subject, name="parent.pdf", body=_pdf_pages(2), mime="application/pdf")
    _fake_parse(monkeypatch, [{"type": "text", "text": "BROKEN \ufffd", "page_idx": p} for p in range(2)])
    made = _create(wb_subject, mid, enabled=True)
    seen = []
    async def vision(**kwargs):
        seen.append(workbench_jobs.read_job(wb_subject.subject_id, made["job"]["job_id"])["status"])
        return {"text": f"REPAIRED {kwargs['page']}", "actual_input_tokens": 2, "actual_output_tokens": 3, "usage_complete": True}
    monkeypatch.setattr("deeptutor.subjects.document_visual._call_vision", vision)
    asyncio.run(document_recognition.run_document_parse_job(wb_subject.subject_id, made["job"]["job_id"]))
    parent = workbench_jobs.read_job(wb_subject.subject_id, made["job"]["job_id"])
    assert seen == ["running", "running"]
    assert parent["metadata"]["auto_repair"]["status"] == "completed"


def test_all_legacy_materials_share_budget_without_nested_meter(wb_client, wb_subject, no_worker, monkeypatch):
    from deeptutor.services.embedding.metering import current_request_meter, request_meter_scope
    from deeptutor.subjects import source_ocr
    from deeptutor.subjects.learning.processing_meter import ProcessingMeter

    _text_only_settings()
    mids = [_upload_one(wb_client, wb_subject, name=f"batch{i}.pdf", body=_pdf_pages(1), mime="application/pdf") for i in range(2)]
    records = [_identity(wb_subject, mid)[1] for mid in mids]
    parent = next(j for j in workbench_jobs.list_job_records(wb_subject.subject_id) if j["kind"] == "document_prepare")
    budget = dict(auto.repair_plan.default_budget(1, model_output_limit=4096))
    budget["max_wire_calls"] = 3
    def prepare(row):
        return {**row, "status": "running", "cancel_requested": False,
                "source_set": [{"material_id": r["material_id"], "material_revision": r["revision"], "sha256": r["sha256"]} for r in records],
                "metadata": {**row["metadata"], "authorized_budget": budget,
                             "auto_repair": {**row["metadata"]["auto_repair"], "ocr_identity": "frozen-vision"}}}
    workbench_jobs.update_job(wb_subject.subject_id, parent["job_id"], mutate=prepare)
    monkeypatch.setattr(source_ocr, "current_ocr_identity", lambda: "frozen-vision")
    monkeypatch.setattr(material_reader, "source_blocks", lambda *a: {"status": "available", "quality_pages": [{"page": 1, "status": "needs_review", "reason": "replacement_characters"}], "quality_signature": "stable"})
    calls = []
    async def ocr(*args, **kwargs):
        assert current_request_meter() is None
        calls.append(kwargs["material_id"])
        return {"status": "needs_review", "artifact_sha256": "b" * 64,
                "usage": {"actual_input_tokens": 2, "actual_output_tokens": 3, "usage_source": "provider_reported"}}
    monkeypatch.setattr(source_ocr, "ensure_pdf_page_ocr", ocr)
    meter = ProcessingMeter(wb_subject.subject_id, parent["job_id"], lambda: False, budget)
    ledger = meter._ledger()
    with request_meter_scope(meter):
        dto = asyncio.run(auto.run_legacy_round(wb_subject.subject_id, parent["job_id"], [{"material_id": mid, "state": "partial"} for mid in mids]))
    assert set(calls) == set(mids)
    assert dto["target_count"] == dto["succeeded"] == 2
    assert len(dto["child_jobs"]) == 2
    assert ledger.summary()["wire_calls"] == 2
    assert ledger.summary()["status"] == "active"
    with meter.attempt({"model": "embedding"}, kind="embedding") as attempt:
        attempt.mark_sent()
        attempt.settle({"usage": {"prompt_tokens": 1, "completion_tokens": 0}})
    assert ledger.summary()["wire_calls"] == 3


def test_cancel_parent_stops_next_visual_page(wb_client, wb_subject, no_worker, monkeypatch, visual_catalog):
    _text_only_settings()
    mid = _upload_one(wb_client, wb_subject, name="cancel.pdf", body=_pdf_pages(3), mime="application/pdf")
    _fake_parse(monkeypatch, [{"type": "text", "text": "BROKEN \ufffd", "page_idx": p} for p in range(3)])
    made = _create(wb_subject, mid, enabled=True)
    calls = []
    async def vision(**kwargs):
        calls.append(kwargs["page"])
        parent = workbench_jobs.read_job(wb_subject.subject_id, made["job"]["job_id"])
        workbench_jobs.request_cancel(wb_subject.subject_id, parent["job_id"], expected_revision=parent["revision"])
        return {"text": "TRANSCRIPT", "actual_input_tokens": 2, "actual_output_tokens": 3, "usage_complete": True}
    monkeypatch.setattr("deeptutor.subjects.document_visual._call_vision", vision)
    asyncio.run(document_recognition.run_document_parse_job(wb_subject.subject_id, made["job"]["job_id"]))
    parent = workbench_jobs.read_job(wb_subject.subject_id, made["job"]["job_id"])
    assert parent["status"] == "cancelled"
    assert parent["metadata"]["auto_repair"]["status"] == "cancelled"
    assert calls == [1]


def test_dispatch_head_failure_reuses_frozen_child(wb_client, wb_subject, no_worker, monkeypatch, visual_catalog):
    from tests.subject_workbench.test_doc_recognition import _run

    _text_only_settings()
    mid = _upload_one(wb_client, wb_subject, name="dispatch.pdf", body=_pdf_pages(1), mime="application/pdf")
    _fake_parse(monkeypatch, [{"type": "text", "text": "BROKEN \ufffd", "page_idx": 0}])
    made = _create(wb_subject, mid, enabled=True)
    saved = auto._save_plan
    failed = False
    def fail_link(subject_id, parent_id, plan):
        nonlocal failed
        if not failed and any(e.get("child_id") for e in plan["entries"]):
            failed = True
            raise OSError("simulated link commit failure")
        return saved(subject_id, parent_id, plan)
    monkeypatch.setattr(auto, "_save_plan", fail_link)
    parent = _run(wb_subject, made["job"]["job_id"])
    children = [j for j in workbench_jobs.list_job_records(wb_subject.subject_id) if j["kind"] == "document_visual"]
    assert len(children) == 1 and children[0]["status"] == "queued"
    workbench_jobs.update_job(wb_subject.subject_id, parent["job_id"], mutate=lambda row: {**row, "status": "running", "cancel_requested": False})
    calls = _fake_vision(monkeypatch, {1: "RECOVERED"})
    dto = asyncio.run(auto.run_primary_round(wb_subject.subject_id, parent["job_id"], mid, parent["metadata"]["candidate_parse_revision"]))
    assert dto["status"] == "completed"
    assert len(calls) == 1
    assert len([j for j in workbench_jobs.list_job_records(wb_subject.subject_id) if j["kind"] == "document_visual"]) == 1


def test_active_vision_connection_wins_over_first_available(monkeypatch):
    monkeypatch.setattr(auto.document_visual, "_load_catalog", lambda: {"services": {"vision": {"active_profile_id": "b", "active_model_id": "mb"}}})
    monkeypatch.setattr(auto.document_visual, "visual_models", lambda: {"models": [
        {"profile_id": "a", "model_id": "ma", "fingerprint": "a" * 64, "availability": {"available": True}},
        {"profile_id": "b", "model_id": "mb", "fingerprint": "b" * 64, "availability": {"available": True}},
    ]})
    assert auto._model_ref()["profile_id"] == "b"


def test_explicit_parent_retry_freezes_policy_and_keeps_successes(wb_client, wb_subject, no_worker, monkeypatch, visual_catalog):
    from deeptutor.subjects import document_state, repair_plan

    _text_only_settings()
    mid = _upload_one(wb_client, wb_subject, name="retry.pdf", body=_pdf_pages(3), mime="application/pdf")
    parsing = _fake_parse(monkeypatch, [{"type": "text", "text": "BROKEN \ufffd", "page_idx": p} for p in range(3)])
    calls = _fake_vision(monkeypatch, {p: f"REPAIRED {p}" for p in range(1, 4)})
    budget = repair_plan.default_budget(3, model_output_limit=4096)
    budget.update(max_wire_calls=1, max_output_tokens=4096)
    first = _create(wb_subject, mid, enabled=None, budget=budget)
    asyncio.run(document_recognition.run_document_parse_job(wb_subject.subject_id, first["job"]["job_id"]))
    parent = workbench_jobs.read_job(wb_subject.subject_id, first["job"]["job_id"])
    assert parent["phase"] == "completed_partial"
    assert parent["metadata"]["auto_repair"]["succeeded"] == 1
    policy = document_policy.read_policy(wb_subject.subject_id)
    document_policy.update_policy(wb_subject.subject_id, request_id=str(uuid.uuid4()), expected_revision=policy["revision"], auto_repair_after_parse=False)
    retry_id = str(uuid.uuid4())
    more = repair_plan.default_budget(3, model_output_limit=4096)
    retry = document_recognition.retry_parse_job(wb_subject.subject_id, parent["job_id"], request_id=retry_id,
        expected_revision=parent["revision"], budget=more, background_tasks=None)
    asyncio.run(document_recognition.run_document_parse_job(wb_subject.subject_id, retry["job"]["job_id"]))
    done = workbench_jobs.read_job(wb_subject.subject_id, retry["job"]["job_id"])
    state = done["metadata"]["auto_repair"]
    assert state["enabled"] and state["status"] == "completed", done
    assert state["succeeded"] == 3 and state["unprocessed"] == 0
    assert state["budget_ref"] == {"kind": "derived"}
    assert [c["page"] for c in calls] == [1, 2, 3]
    assert parsing["count"] == 1
    document = document_state.read_parse_revision(wb_subject.subject_id, mid, state["repaired_candidate_parse_revision"])
    assert {b["page"] for b in document["blocks"] if b["text"].startswith("REPAIRED")} == {1, 2, 3}
    again = document_recognition.retry_parse_job(wb_subject.subject_id, parent["job_id"], request_id=retry_id,
        expected_revision=parent["revision"], budget=more, background_tasks=None)
    assert again["duplicate"] and again["job"]["job_id"] == done["job_id"]
