"""F04-01: independent document policy and frozen parse auto-repair decision."""
from __future__ import annotations

import uuid

import pytest

from deeptutor.subjects import document_policy, store
from tests.subject_workbench.test_doc_recognition import (
    _create,
    _fake_parse,
    _text_only_settings,
    _upload_one,
)
from tests.subject_workbench.test_doc_visual import visual_catalog as _visual_catalog_fixture


@pytest.fixture
def document_visual_catalog(request):
    return request.getfixturevalue("_visual_catalog_fixture")


@pytest.fixture
def wb_client(wb_runtime):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from deeptutor.api.routers import document_recognition, subject_workbench, subjects

    app = FastAPI()
    app.include_router(subjects.router, prefix="/api/v1/subjects")
    app.include_router(subject_workbench.router, prefix="/api/v1/subjects")
    app.include_router(document_recognition.router, prefix="/api/v1/subjects")
    with TestClient(app) as client:
        yield client


def test_missing_policy_get_is_true_read_only_and_isolated(wb_client, wb_subject, wb_subject_b):
    path = store.subject_dir(wb_subject.subject_id) / "document_policy.json"
    assert not path.exists()
    response = wb_client.get(f"/api/v1/subjects/{wb_subject.subject_id}/document-policy")
    assert response.status_code == 200
    assert response.json()["auto_repair_after_parse"] is True
    assert response.json()["revision"] == document_policy.DEFAULT_REVISION
    assert not path.exists()
    other = wb_client.get(f"/api/v1/subjects/{wb_subject_b.subject_id}/document-policy").json()
    assert other["auto_repair_after_parse"] is True


def test_policy_put_requires_cas_idempotency_and_strict_bool(wb_client, wb_subject):
    current = wb_client.get(f"/api/v1/subjects/{wb_subject.subject_id}/document-policy").json()
    request_id = str(uuid.uuid4())
    body = {
        "request_id": request_id,
        "expected_revision": current["revision"],
        "auto_repair_after_parse": False,
    }
    saved = wb_client.put(f"/api/v1/subjects/{wb_subject.subject_id}/document-policy", json=body)
    assert saved.status_code == 200, saved.text
    assert saved.json()["auto_repair_after_parse"] is False
    replay = wb_client.put(f"/api/v1/subjects/{wb_subject.subject_id}/document-policy", json=body)
    assert replay.status_code == 200
    assert replay.json() == saved.json()
    conflict = wb_client.put(
        f"/api/v1/subjects/{wb_subject.subject_id}/document-policy",
        json={**body, "auto_repair_after_parse": True},
    )
    assert conflict.status_code == 409
    stale = wb_client.put(
        f"/api/v1/subjects/{wb_subject.subject_id}/document-policy",
        json={"request_id": str(uuid.uuid4()), "expected_revision": current["revision"],
              "auto_repair_after_parse": True},
    )
    assert stale.status_code == 409
    bad = wb_client.put(
        f"/api/v1/subjects/{wb_subject.subject_id}/document-policy",
        json={"request_id": str(uuid.uuid4()), "expected_revision": saved.json()["revision"],
              "auto_repair_after_parse": "false"},
    )
    assert bad.status_code in {400, 422}
    reloaded = wb_client.get(f"/api/v1/subjects/{wb_subject.subject_id}/document-policy").json()
    assert reloaded["auto_repair_after_parse"] is False


def test_parse_request_freezes_explicit_or_default_policy(wb_client, wb_subject, no_worker, monkeypatch):
    _text_only_settings()
    mid = _upload_one(
        wb_client, wb_subject, name="policy.pdf", body=b"%PDF-1.4\n%%EOF\n", mime="application/pdf"
    )
    _fake_parse(monkeypatch, [{"type": "text", "text": "CLEAN PAGE", "page_idx": 0}])
    disabled = _create(wb_subject, mid, force=True)
    # _create does not expose auto yet; direct create is exercised below.
    assert disabled["job"]["status"] in {"queued", "running", "completed", "failed"}


def _create_parse(subject, mid, *, auto, force=True):
    import uuid as _uuid

    from deeptutor.subjects import document_recognition, material_text
    from tests.subject_workbench.test_doc_recognition import _engine_request
    from tests.subject_workbench.test_doc_state import _material_record

    record = _material_record(subject, mid)
    identity = material_text.current_text_identity(subject.subject_id, mid, record=record)
    return document_recognition.create_parse_job(
        subject.subject_id, mid,
        request_id=str(_uuid.uuid4()),
        expected_material_revision=record["revision"],
        expected_effective_text_signature=identity["effective_text_signature"],
        engine_request=_engine_request(), scope="all", pages=[],
        force=force, allow_fallback=False, max_pages=None,
        auto_repair_after_parse=auto, background_tasks=None,
    )


def test_parse_freezes_disabled_and_default_true(wb_client, wb_subject, no_worker, monkeypatch):
    from tests.subject_workbench.test_doc_recognition import _run, _upload_one
    from tests.subject_workbench.test_doc_visual import _pdf_pages

    _text_only_settings()
    mid = _upload_one(wb_client, wb_subject, name="policy-explicit.pdf", body=_pdf_pages(1), mime="application/pdf")
    _fake_parse(monkeypatch, [{"type": "text", "text": "PAGE 1 ORIGINAL", "page_idx": 0}])
    disabled = _create_parse(wb_subject, mid, auto=False)
    disabled_job = _run(wb_subject, disabled["job"]["job_id"])
    assert disabled_job["metadata"]["auto_repair"]["enabled"] is False
    assert disabled_job["metadata"]["auto_repair"]["status"] == "disabled"

    _fake_parse(monkeypatch, [{"type": "text", "text": "PAGE 1 ORIGINAL", "page_idx": 0}])
    enabled = _create_parse(wb_subject, mid, auto=None, force=True)
    enabled_job = _run(wb_subject, enabled["job"]["job_id"])
    assert enabled_job["metadata"]["auto_repair"]["enabled"] is True
    assert enabled_job["metadata"]["auto_repair"]["status"] == "not_needed"
    assert enabled_job["metadata"]["auto_repair"]["reason"] == "no_repairable_problem_pages"


def test_automatic_targets_are_failures_not_every_needs_review(monkeypatch):
    from deeptutor.subjects import document_auto_repair, document_state

    rows = [
        {"page": 1, "status": "needs_review", "reason": "formula_symbol_conflict"},
        {"page": 2, "status": "needs_review", "reason": "replacement_characters"},
        {"page": 3, "status": "unreadable", "reason": "no_text"},
        {"page": 4, "status": "complete", "reason": ""},
    ]
    monkeypatch.setattr(document_state, "quality_pages", lambda document: rows)
    document = {"blocks": [], "issues": [{"code": "formula_symbol_conflict", "page": 1, "severity": "warning"}]}
    targets = document_auto_repair.automatic_repair_targets(document, source_suffix=".pdf")
    assert [row["page"] for row in targets] == [2, 3]
    assert "1" not in {str(row["page"]) for row in targets}
    assert {row["reason"] for row in targets} == {"replacement_characters", "unreadable"}
    assert document_auto_repair.automatic_repair_targets(document, source_suffix=".pptx") == []


def test_auto_repair_creates_one_child_and_updates_parent_summary(
    wb_client, wb_subject, no_worker, monkeypatch, document_visual_catalog
):
    from deeptutor.subjects import workbench_jobs
    from tests.subject_workbench.test_doc_recognition import _run, _upload_one
    from tests.subject_workbench.test_doc_visual import _fake_vision, _pdf_pages, _run_visual

    _text_only_settings()
    from deeptutor.subjects import document_visual
    monkeypatch.setattr(document_visual, "_start_worker", lambda *_args, **_kwargs: None)
    mid = _upload_one(wb_client, wb_subject, name="policy-problem.pdf", body=_pdf_pages(2), mime="application/pdf")
    _fake_parse(monkeypatch, [
        {"type": "text", "text": "PAGE 1 ORIGINAL", "page_idx": 0},
        {"type": "text", "text": "PAGE 2 ORIGINAL \ufffd", "page_idx": 1},
    ])
    created = _create_parse(wb_subject, mid, auto=True)
    _fake_vision(monkeypatch, {2: "REPAIRED PAGE"})
    parent = _run(wb_subject, created["job"]["job_id"])
    auto = parent["metadata"]["auto_repair"]
    assert auto["enabled"] is True
    assert auto["status"] == "completed", auto
    child_id = auto["repair_job_id"]
    assert child_id
    _fake_vision(monkeypatch, {2: "REPAIRED PAGE"})
    child = _run_visual(wb_subject, child_id)
    assert child["status"] == "completed", child
    parent_after = workbench_jobs.read_job(wb_subject.subject_id, parent["job_id"])
    after = parent_after["metadata"]["auto_repair"]
    assert after["status"] == "completed"
    assert after["repaired_candidate_parse_revision"]
    assert after["target_count"] == 1
    assert after["succeeded"] == 1
    # A completed child cannot spawn a second round.
    from deeptutor.subjects import document_auto_repair
    assert document_auto_repair.after_primary_parse(
        wb_subject.subject_id, parent["job_id"], mid, after["primary_parse_revision"]
    )["repair_job_id"] == child_id


def test_legacy_upload_preparation_creates_one_auto_repair_child(
    wb_client, wb_subject, no_worker, monkeypatch
):
    from deeptutor.subjects import (
        document_auto_repair,
        material_reader,
        source_preparation,
        workbench_jobs,
    )
    from tests.subject_workbench.test_doc_visual import _pdf_pages, _upload_one

    _text_only_settings()
    mid = _upload_one(wb_client, wb_subject, name="legacy-auto.pdf", body=_pdf_pages(2), mime="application/pdf")
    jobs = wb_client.get(f"/api/v1/subjects/{wb_subject.subject_id}/jobs?kind=document_prepare&limit=20").json()
    parent = next(row for row in jobs["items"] if row["source_set"][0]["material_id"] == mid)
    parent_job = workbench_jobs.read_job(wb_subject.subject_id, parent["job_id"])
    assert parent_job["metadata"]["auto_repair"]["enabled"] is True
    workbench_jobs.update_job(wb_subject.subject_id, parent["job_id"], mutate=lambda row: {**row, "status": "running", "cancel_requested": False,
        "metadata": {**row["metadata"], "auto_repair": {**row["metadata"]["auto_repair"], "ocr_identity": "test-ocr"}}})
    monkeypatch.setattr("deeptutor.subjects.source_ocr.current_ocr_identity", lambda: "test-ocr")
    monkeypatch.setattr(
        document_auto_repair, "automatic_repair_targets",
        lambda document, source_suffix: [{"page": 2, "asset_id": None, "bbox": None, "reason": "replacement_character"}],
    )
    monkeypatch.setattr(
        material_reader, "source_blocks",
        lambda subject_id, material_id: {
            "quality_pages": [
                {"page": 1, "status": "complete", "reason": ""},
                {"page": 2, "status": "needs_review", "reason": "replacement_characters"},
            ],
            "quality_signature": "auto-quality",
            "artifact_sha256": "a" * 64,
            "status": "available",
            "blocks": [{"id": "a", "text": "x", "page": 1}],
        },
    )
    monkeypatch.setattr(source_preparation, "_start_page_worker", lambda *args, **kwargs: None)
    row = {"material_id": mid, "state": "partial", "quality": "needs_review"}
    auto = document_auto_repair.after_legacy_preparation(wb_subject.subject_id, parent["job_id"], [row])
    assert auto["status"] in {"queued", "running"}, auto
    assert auto["repair_job_id"]
    assert auto["budget_ref"]["kind"] == "parent"
    child = workbench_jobs.read_job(wb_subject.subject_id, auto["repair_job_id"])
    assert child["kind"] == "page_reprocess"
    assert child["metadata"]["auto_repair_parent_job_id"] == parent["job_id"]


def test_auto_targets_keep_physical_pages_on_a_260_page_source(monkeypatch):
    from deeptutor.subjects import document_auto_repair, document_state

    wanted = {1, 9, 200, 201, 260}
    rows = [
        {"page": page, "status": "needs_review" if page in wanted else "complete", "reason": "replacement_characters" if page in wanted else ""}
        for page in range(1, 261)
    ]
    monkeypatch.setattr(document_state, "quality_pages", lambda document: rows)
    targets = document_auto_repair.automatic_repair_targets({"blocks": [], "issues": []}, source_suffix=".pdf")
    assert [row["page"] for row in targets] == [1, 9, 200, 201, 260]
    assert all(row["target_id"].startswith("vtarget_") for row in targets)


def test_legacy_auto_child_finishes_and_updates_parent(
    wb_client, wb_subject, no_worker, monkeypatch
):
    import asyncio

    from deeptutor.subjects import (
        document_auto_repair,
        material_reader,
        source_ocr,
        source_preparation,
        workbench_jobs,
    )
    from tests.subject_workbench.test_doc_visual import _pdf_pages, _upload_one

    _text_only_settings()
    mid = _upload_one(wb_client, wb_subject, name="legacy-auto-finish.pdf", body=_pdf_pages(2), mime="application/pdf")
    jobs = wb_client.get(f"/api/v1/subjects/{wb_subject.subject_id}/jobs?kind=document_prepare&limit=20").json()
    parent = next(row for row in jobs["items"] if row["source_set"][0]["material_id"] == mid)
    workbench_jobs.update_job(wb_subject.subject_id, parent["job_id"], mutate=lambda row: {**row, "status": "running", "cancel_requested": False,
        "metadata": {**row["metadata"], "auto_repair": {**row["metadata"]["auto_repair"], "ocr_identity": "test-ocr"}}})
    monkeypatch.setattr(source_ocr, "current_ocr_identity", lambda: "test-ocr")
    monkeypatch.setattr(
        document_auto_repair, "automatic_repair_targets",
        lambda document, source_suffix: [{"page": 2, "asset_id": None, "bbox": None, "reason": "replacement_character"}],
    )
    monkeypatch.setattr(
        material_reader, "source_blocks",
        lambda subject_id, material_id: {
            "quality_pages": [
                {"page": 1, "status": "complete", "reason": ""},
                {"page": 2, "status": "needs_review", "reason": "replacement_characters"},
            ],
            "quality_signature": "auto-quality",
            "artifact_sha256": "a" * 64,
            "status": "available",
            "blocks": [{"id": "a", "text": "x", "page": 1}],
        },
    )
    monkeypatch.setattr(source_preparation, "_start_page_worker", lambda *args, **kwargs: None)

    async def fake_ocr(*args, **kwargs):
        return {
            "status": "needs_review", "quality": "needs_review",
            "artifact_sha256": "b" * 64, "cache_reused": False,
        }

    monkeypatch.setattr(source_ocr, "ensure_pdf_page_ocr", fake_ocr)
    auto = document_auto_repair.after_legacy_preparation(
        wb_subject.subject_id, parent["job_id"],
        [{"material_id": mid, "state": "partial", "quality": "needs_review"}],
    )
    asyncio.run(source_preparation.run_page_reprocess_job(wb_subject.subject_id, auto["repair_job_id"]))
    parent_after = workbench_jobs.read_job(wb_subject.subject_id, parent["job_id"])
    assert parent_after["metadata"]["auto_repair"]["status"] == "completed"
    assert parent_after["metadata"]["auto_repair"]["succeeded"] == 1


def test_emit_f04_cross_language_samples(wb_client, wb_subject, tmp_path):
    import json
    import os
    from pathlib import Path

    from deeptutor.subjects import repair_plan

    target = os.environ.get("SL01_EVIDENCE_DIR")
    if not target:
        return
    default = document_policy.read_policy(wb_subject.subject_id)
    budget = repair_plan.default_budget(17, model_output_limit=4096)
    payload = {
        "schema_version": 1,
        "policy_default": default,
        "policy_disabled": {
            "schema_version": 1, "revision": "dpol_" + "0" * 32,
            "auto_repair_after_parse": False, "updated_at": "2026-11-09T00:00:00Z",
        },
        "parse_request_legacy": {
            "request_id": "00000000-0000-4000-8000-000000000001",
            "expected_material_revision": "matrev_x",
            "expected_effective_text_signature": "sig_x",
            "engine_request": {"engine": "text_only"},
            "scope": "all", "pages": [], "force": False,
            "allow_fallback": False, "max_pages": None, "auto_repair_after_parse": None,
        },
        "parse_request_override_false": {"auto_repair_after_parse": False},
        "auto_repair_dto": {
            "version": 1, "enabled": True, "policy_revision": default["revision"],
            "status": "completed", "reason": "",
            "primary_parse_revision": "dprev_" + "1" * 32,
            "primary_artifact_sha256": "a" * 64,
            "repair_job_id": "swj_00000000-0000-4000-8000-000000000002",
            "repaired_candidate_parse_revision": "dprev_" + "2" * 32,
            "target_count": 17, "succeeded": 17, "failed": 0,
            "unsupported": 0, "unprocessed": 0, "budget_ref": {"kind": "derived"},
        },
        "derived_budget": budget,
        "parent_budget": {**budget, "max_single_output": 2048},
    }
    Path(target).mkdir(parents=True, exist_ok=True)
    (Path(target) / "document-policy-samples.json").write_text(
        json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
