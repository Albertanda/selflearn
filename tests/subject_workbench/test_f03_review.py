"""Coordinator regressions at real F03 publication and replay boundaries."""
from __future__ import annotations

import asyncio
import uuid

import pytest

from deeptutor.subjects import document_state, document_visual, repair_plan, workbench_jobs
from deeptutor.subjects.workbench_errors import WorkbenchError
from tests.subject_workbench.test_doc_visual import (
    _base_candidate,
    _fake_vision,
    _model_ref,
    _pdf_pages,
    _run_visual,
    _text_only_settings,
    _upload_one,
)
from tests.subject_workbench.test_doc_visual import (
    visual_catalog as _catalog_fixture,
)
from tests.subject_workbench.test_f03_visual import (  # noqa: F401
    _create,
    _quality_rows,
)
from tests.subject_workbench.test_f03_visual import (
    wb_client as _client_fixture,
)


@pytest.fixture
def visual_catalog(request):
    return request.getfixturevalue("_catalog_fixture")


@pytest.fixture
def wb_client(request):
    return request.getfixturevalue("_client_fixture")


@pytest.mark.parametrize("value", [None, {"mode": "selected", "targets": [1]}])
def test_bad_selection_is_a_domain_error(value):
    with pytest.raises(WorkbenchError):
        repair_plan.normalize_selection(value)


def test_complete_image_has_no_problem_target():
    doc = {"coverage": {"units": [{"page": 1, "state": "recognized"}]}, "blocks": [], "issues": []}
    assert repair_plan.all_problem_targets(doc, source_suffix=".png") == []


def _setup(wb_client, subject, monkeypatch, count):
    _text_only_settings()
    mid = _upload_one(wb_client, subject, name="coordinator.pdf", body=_pdf_pages(count), mime="application/pdf")
    base, _ = _base_candidate(subject, mid, monkeypatch, pages=count)
    monkeypatch.setattr(document_state, "quality_pages", lambda document: _quality_rows(count))
    return mid, base


def test_seventeen_page_candidate_is_actually_readable(wb_client, wb_subject, no_worker, monkeypatch, visual_catalog):
    mid, base = _setup(wb_client, wb_subject, monkeypatch, 17)
    _fake_vision(monkeypatch, {p: f"REPAIRED {p}" for p in range(1, 18)})
    made = _create(wb_subject, mid, base, selection={"mode": "all_problems"})
    job = _run_visual(wb_subject, made["job"]["job_id"])
    assert job["status"] == "completed"
    revision = job["metadata"]["candidate_parse_revision"]
    document = document_state.read_parse_revision(wb_subject.subject_id, mid, revision)
    assert {b["page"] for b in document["blocks"] if b["text"].startswith("REPAIRED")} == set(range(1, 18))


def test_default_budget_replay_ignores_new_clock(wb_client, wb_subject, no_worker, monkeypatch, visual_catalog):
    mid, base = _setup(wb_client, wb_subject, monkeypatch, 1)
    original = repair_plan.default_budget
    count = 0

    def moving_default(*args, **kwargs):
        nonlocal count
        result = original(*args, **kwargs)
        count += 1
        return {**result, "deadline_at": f"2099-01-0{count}T00:00:00Z"}

    monkeypatch.setattr(repair_plan, "default_budget", moving_default)
    request_id = str(uuid.uuid4())
    first = _create(wb_subject, mid, base, selection={"mode": "all_problems"}, request_id=request_id)
    second = _create(wb_subject, mid, base, selection={"mode": "all_problems"}, request_id=request_id)
    assert second["duplicate"]
    assert second["job"]["job_id"] == first["job"]["job_id"]


def test_failed_resume_candidate_keeps_prior_successes(wb_client, wb_subject, no_worker, monkeypatch, visual_catalog):
    mid, base = _setup(wb_client, wb_subject, monkeypatch, 3)
    calls = _fake_vision(monkeypatch, {1: "REPAIRED ONE", 2: "REPAIRED TWO", 3: "REPAIRED THREE"})
    budget = repair_plan.default_budget(3, model_output_limit=None)
    budget.update(max_wire_calls=1, max_output_tokens=4096)
    first = _create(wb_subject, mid, base, selection={"mode": "all_problems"}, budget=budget)
    paused = _run_visual(wb_subject, first["job"]["job_id"])
    assert len(calls) == 1
    assert paused["metadata"]["usage"]["model_calls"] == 1
    assert paused["metadata"]["attempt_batches"]["count"] == 1
    retry = _create(wb_subject, mid, base, selection={"mode": "failed", "prior_job_id": paused["job_id"]})
    final = _run_visual(wb_subject, retry["job"]["job_id"])
    assert len(calls) == 3
    document = document_state.read_parse_revision(wb_subject.subject_id, mid, final["metadata"]["candidate_parse_revision"])
    text = "\n".join(b["text"] for b in document["blocks"])
    assert "REPAIRED ONE" in text
    assert "REPAIRED TWO" in text
    assert "REPAIRED THREE" in text
    provenance = document_state.read_visual_provenance(wb_subject.subject_id, mid, document["parse_revision"], document)
    assert provenance["usage"]["model_calls"] == 3


def test_legacy_failed_pages_includes_unreached_targets(monkeypatch, wb_subject):
    from deeptutor.subjects import source_preparation

    monkeypatch.setattr(workbench_jobs, "read_job", lambda *a: {
        "kind": "page_reprocess", "metadata": {"material_id": "m", "pages": [1, 2, 3], "results": [{"page": 1, "status": "success"}]},
    })
    assert source_preparation._legacy_failed_pages(wb_subject.subject_id, "j", material_id="m") == [2, 3]


def test_mineru_batches_resume_with_distinct_assets_and_original_pages(tmp_path, monkeypatch):
    from PIL import Image
    import pymupdf

    from deeptutor.subjects import document_recognition

    source = tmp_path / "long.pdf"
    with pymupdf.open() as pdf:
        for _ in range(260):
            pdf.new_page()
        pdf.save(source)
    calls = []
    fail_once = True

    def parser(subject_id, job_id, meta, record, source, work_dir, *, request, phase):
        nonlocal fail_once
        pages = meta["pages"]
        if pages[0] == 33 and fail_once:
            fail_once = False
            raise RuntimeError("parser interrupted")
        calls.append(pages)
        assets = tmp_path / phase
        assets.mkdir(exist_ok=True)
        Image.new("RGB", (2, 2), (pages[0] % 255, 10, 20)).save(assets / "image.png")
        return {"blocks": [{"page_idx": i, "type": "image", "img_path": "image.png", "image_caption": [f"PAGE {p}"]} for i, p in enumerate(pages)],
                "asset_dir": assets, "markdown": "", "usage": {"parse_calls": 1}}

    monkeypatch.setattr(document_recognition, "_parse_once", parser)
    args = ("s", "j", {"scope": "all"}, {}, source, tmp_path)
    with pytest.raises(RuntimeError):
        document_recognition._parse_text_batches(*args, request={"engine": "mineru"})
    parsed = document_recognition._parse_text_batches(*args, request={"engine": "mineru"})
    assert len(calls) == 9
    assert [r["page_idx"] for r in parsed["blocks"]] == list(range(260))
    assert len({r["img_path"] for r in parsed["blocks"]}) == 9
    assert all((parsed["asset_dir"] / r["img_path"]).is_file() for r in parsed["blocks"])


def test_nonconsecutive_selected_parser_pages_keep_global_positions(tmp_path, monkeypatch):
    import pymupdf

    from deeptutor.subjects import document_recognition

    source = tmp_path / "long.pdf"
    with pymupdf.open() as pdf:
        for _ in range(260):
            pdf.new_page()
        pdf.save(source)
    calls = []

    def parser(*args, request, phase):
        selected = args[2]["pages"]
        calls.append(selected)
        return {"blocks": [{"type": "text", "page_idx": i, "text": f"PAGE {p}"} for i, p in enumerate(selected)], "usage": {"parse_calls": 1}}

    monkeypatch.setattr(document_recognition, "_parse_once", parser)
    monkeypatch.setattr(document_recognition, "PARSE_BATCH_PAGES", 2)
    parsed = document_recognition._parse_text_batches("s", "j", {"scope": "pages", "pages": [1, 9, 200, 201, 260]}, {}, source, tmp_path, request={"engine": "mineru"})
    assert calls == [[1, 9], [200, 201], [260]]
    assert [r["page_idx"] + 1 for r in parsed["blocks"]] == [1, 9, 200, 201, 260]


@pytest.mark.parametrize("partial", [False, True])
def test_legacy_seventeen_pages_send_explicit_output_and_record_usage(wb_client, wb_subject, no_worker, monkeypatch, partial):
    from deeptutor.subjects import material_reader, source_ocr, source_preparation
    from deeptutor.subjects.learning import budget_ledger
    from tests.subject_workbench.test_doc_visual import _identity

    mid = _upload_one(wb_client, wb_subject, name="legacy17.pdf", body=_pdf_pages(17), mime="application/pdf")
    _, record = _identity(wb_subject, mid)
    monkeypatch.setattr(material_reader, "source_blocks", lambda *a: {"status": "available", "quality_pages": _quality_rows(17), "quality_signature": "stable", "artifact_sha256": "a" * 64})
    calls = []

    async def ocr(path, *, source_file, max_tokens):
        calls.append(max_tokens)
        return source_ocr.OcrResult("partial" if partial else "complete", f"TRANSCRIPT {source_file}", usage={"actual_input_tokens": 2, "actual_output_tokens": 3, "usage_source": "provider_reported", "usage_complete": True})

    monkeypatch.setattr(source_ocr, "transcribe_image", ocr)
    created = source_preparation.create_page_reprocess_job(wb_subject.subject_id, material_id=mid,
        expected_material_revision=record["revision"], request_id=str(uuid.uuid4()), background_tasks=None,
        selection={"mode": "all_problems"}, budget={"version": 2, "mode": "unlimited", "max_wire_calls": None,
        "max_input_tokens": None, "max_output_tokens": None, "max_single_output": 1536, "max_concurrency": 1, "deadline_at": None})
    job_id = created["job"]["job_id"]
    asyncio.run(source_preparation.run_page_reprocess_job(wb_subject.subject_id, job_id))
    job = workbench_jobs.read_job(wb_subject.subject_id, job_id)
    assert job["status"] == ("failed" if partial else "completed"), job
    attempts = 34 if partial else 17
    assert calls == [1536] * attempts
    ledger = budget_ledger.open_for_job(wb_subject.subject_id, job_id)
    summary = ledger.summary()
    assert summary["wire_calls"] == attempts
    assert summary["actual_output_tokens"] == 3 * attempts
    assert summary["status"] == ("closed" if partial else "completed")


def test_force_checkpoint_survives_head_failure_without_resending_success(wb_client, wb_subject, no_worker, monkeypatch, visual_catalog):
    mid, base = _setup(wb_client, wb_subject, monkeypatch, 3)
    calls = _fake_vision(monkeypatch, {p: f"RECOVERED {p}" for p in range(1, 4)})
    first = _create(wb_subject, mid, base, selection={"mode": "all_problems"}, force=True)
    update = workbench_jobs.update_job
    failed = False

    def fail_head(subject_id, job_id, *, mutate):
        nonlocal failed
        record = workbench_jobs.read_job(subject_id, job_id)
        changed = mutate(record)
        if not failed and (changed.get("metadata") or {}).get("attempt_batches"):
            failed = True
            raise OSError("simulated head publication failure")
        return update(subject_id, job_id, mutate=mutate)

    monkeypatch.setattr(workbench_jobs, "update_job", fail_head)
    stopped = _run_visual(wb_subject, first["job"]["job_id"])
    assert stopped["status"] == "failed"
    assert len(calls) == 1
    resumed = _create(wb_subject, mid, base, selection={"mode": "failed", "prior_job_id": stopped["job_id"]}, force=True)
    final = _run_visual(wb_subject, resumed["job"]["job_id"])
    assert [call["page"] for call in calls] == [1, 2, 3]
    doc = document_state.read_parse_revision(wb_subject.subject_id, mid, final["metadata"]["candidate_parse_revision"])
    assert {b["page"] for b in doc["blocks"] if b["text"].startswith("RECOVERED")} == {1, 2, 3}


def test_legacy_large_state_has_bounded_heads(wb_client, wb_subject, no_worker, monkeypatch):
    from deeptutor.subjects import material_reader, page_reprocess_state, source_preparation
    from tests.subject_workbench.test_doc_visual import _identity

    mid = _upload_one(wb_client, wb_subject, name="legacy130.pdf", body=_pdf_pages(130), mime="application/pdf")
    _, record = _identity(wb_subject, mid)
    monkeypatch.setattr(material_reader, "source_blocks", lambda *a: {"status": "available", "quality_pages": _quality_rows(130), "quality_signature": "stable", "artifact_sha256": "a" * 64})
    created = source_preparation.create_page_reprocess_job(wb_subject.subject_id, material_id=mid, expected_material_revision=record["revision"],
        request_id=str(uuid.uuid4()), selection={"mode": "all_problems"}, background_tasks=None)
    job_id = created["job"]["job_id"]
    job = workbench_jobs.read_job(wb_subject.subject_id, job_id)
    assert job["metadata"]["pages"] == []
    assert page_reprocess_state.pages(wb_subject.subject_id, job_id, job["metadata"]) == list(range(1, 131))
    values = [{"page": p, "status": "success"} for p in range(1, 131)]
    source_preparation._update_page_job(wb_subject.subject_id, job_id, values, 130)
    job = workbench_jobs.read_job(wb_subject.subject_id, job_id)
    assert job["metadata"]["results"] == []
    assert page_reprocess_state.results(wb_subject.subject_id, job_id, job["metadata"]) == values


def test_real_text_parser_260_pages_publishes_complete_candidate(wb_client, wb_subject, no_worker, monkeypatch):
    from deeptutor.subjects import document_recognition
    from tests.subject_workbench.test_doc_recognition import _create as create_parse

    _text_only_settings()
    mid = _upload_one(wb_client, wb_subject, name="actual260.pdf", body=_pdf_pages(260), mime="application/pdf")
    created = create_parse(wb_subject, mid, force=True, max_pages=None)
    job_id = created["job"]["job_id"]
    original = document_recognition._generate_candidate
    errors = []

    def generate(*args):
        try:
            return original(*args)
        except Exception as exc:
            errors.append(str(exc))
            raise

    monkeypatch.setattr(document_recognition, "_generate_candidate", generate)
    asyncio.run(document_recognition.run_document_parse_job(wb_subject.subject_id, job_id))
    job = workbench_jobs.read_job(wb_subject.subject_id, job_id)
    assert job["status"] == "completed", errors
    doc = document_state.read_parse_revision(wb_subject.subject_id, mid, job["metadata"]["candidate_parse_revision"])
    assert {row["page"] for row in doc["blocks"]} == set(range(1, 261))
    assert job["metadata"]["usage"]["parse_calls"] == 9
