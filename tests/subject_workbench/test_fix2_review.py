"""Independent failure/recovery and source-location regression tests."""
import asyncio
import uuid

import pymupdf
import pytest

from deeptutor.subjects import (
    material_reader,
    source_ocr,
    study_extract,
    study_index,
    workbench_jobs,
)
from deeptutor.subjects.errors import SubjectOutputTruncated
from tests.subject_workbench.test_fix2_page_ocr import _fake_parse_cache, _pdf_two_pages
from tests.subject_workbench.test_fix2_page_ocr import _upload as upload_pdf
from tests.subject_workbench.test_fix2_recovery import _empty_output, _run
from tests.subject_workbench.test_study_jobs import _fake_model, _upload


def test_split_resume_does_not_repeat_successful_leaf(wb_client, wb_subject, no_worker, monkeypatch):
    row = _upload(wb_client, wb_subject, "split.txt", "甲" * 1200)
    async def first(window, **kwargs):
        if window["_leaf_id"] == "r":
            raise SubjectOutputTruncated(diagnostics={"finish_reason": "length"})
        if window["_leaf_id"] == "r2":
            raise study_extract.ExtractionError("bad", rule="evidence.quote_exact")
        return _empty_output()
    job_id, job = _run(wb_subject, [row["material_id"]], monkeypatch, first)
    calls = []
    async def second(window, **kwargs):
        calls.append(window["_leaf_id"])
        return _empty_output()
    monkeypatch.setattr(study_extract, "_request_window", second)
    result = study_index.retry_build_job(wb_subject.subject_id, job_id,
        expected_revision=job["revision"], request_id=str(uuid.uuid4()), background_tasks=None)
    asyncio.run(study_index.run_study_job(wb_subject.subject_id, result["job"]["job_id"]))
    assert calls == ["r2"]


def test_split_duplicate_quote_keeps_distinct_source_positions(wb_client, wb_subject, no_worker, monkeypatch):
    row = _upload(wb_client, wb_subject, "repeated.txt", "重复题" + "甲" * 597 + "重复题" + "乙" * 597)
    async def fake(window, **kwargs):
        if window["_leaf_id"] == "r":
            raise SubjectOutputTruncated(diagnostics={"finish_reason": "length"})
        block = window["blocks"][0]
        out = _empty_output()
        out["questions"] = [{"number": "1", "text": "重复题",
            "source_refs": [{"block_id": block["id"], "quote": "重复题"}],
            "concept_names": [], "question_type": None, "source_answer": None,
            "source_analysis": None, "extraction_status": "complete"}]
        return out
    _, job = _run(wb_subject, [row["material_id"]], monkeypatch, fake)
    assert job["status"] == "completed"
    questions = study_index.read_index(wb_subject.subject_id)["questions"]
    assert len(questions) == 2
    assert sorted(q["source_refs"][0]["char_range"]["start"] for q in questions) == [0, 600]


def test_cancel_between_split_leaves_prevents_more_calls(wb_client, wb_subject, no_worker, monkeypatch):
    row = _upload(wb_client, wb_subject, "cancel-leaf.txt", "甲" * 1200)
    calls = []
    async def fake(window, **kwargs):
        calls.append(window["_leaf_id"])
        if window["_leaf_id"] == "r":
            raise SubjectOutputTruncated(diagnostics={"finish_reason": "length"})
        jobs = workbench_jobs.list_job_records(wb_subject.subject_id, kind="study_index")
        study_index.cancel_event_for_tests(wb_subject.subject_id, jobs[0]["job_id"]).set()
        return _empty_output()
    _, job = _run(wb_subject, [row["material_id"]], monkeypatch, fake)
    assert calls == ["r", "r1"]
    assert job["status"] == "cancelled"


def test_ocr_page_blocks_have_unique_ids_and_allow_learning(wb_client, wb_subject, no_worker, tmp_path, monkeypatch):
    source = _pdf_two_pages(tmp_path)
    row = upload_pdf(wb_client, wb_subject, source)
    _fake_parse_cache(source)
    async def fake(path, **kwargs):
        return source_ocr.OcrResult("complete", "OCR NEW PAGE", "", "complete")
    monkeypatch.setattr(source_ocr, "transcribe_image", fake)
    asyncio.run(source_ocr.ensure_pdf_page_ocr(source, 1, source_file=source.name))
    projection = material_reader.source_blocks(wb_subject.subject_id, row["material_id"])
    ids = [b["id"] for b in projection["blocks"]]
    assert len(ids) == len(set(ids))
    for block in projection["blocks"]:
        if block.get("page") == 2:
            assert block["id"] != projection["blocks"][0]["id"]


def test_scanned_pdf_exposes_problem_pages_without_fabricated_text(wb_client, wb_subject, no_worker, tmp_path):
    from deeptutor.services.parsing.service import ParseService
    from deeptutor.subjects import store
    doc = pymupdf.open()
    page = doc.new_page()
    page.draw_rect(pymupdf.Rect(10, 10, 200, 200))
    path = tmp_path / "scan.pdf"
    path.write_bytes(doc.tobytes())
    doc.close()
    row = upload_pdf(wb_client, wb_subject, path)
    ParseService(cache_root=store.current_subject_paths().get_parse_cache_root()).parse(path, engine="text_only")
    projection = material_reader.source_blocks(wb_subject.subject_id, row["material_id"])
    assert projection["quality_pages"][0]["status"] == "unreadable"
    assert projection["blocks"] == []


def test_unknown_finish_reason_is_not_leaked():
    exc = SubjectOutputTruncated(diagnostics={"finish_reason": "sk-private-provider-data"})
    assert "sk-private" not in repr(study_extract.classify_window_failure(exc))


def test_page_worker_holds_activity_and_shutdown_drains_call(wb_client, wb_subject, no_worker, tmp_path, monkeypatch):
    from deeptutor.subjects import source_preparation, subject_operations
    source = _pdf_two_pages(tmp_path)
    row = upload_pdf(wb_client, wb_subject, source)
    _fake_parse_cache(source)
    class Background:
        def add_task(self, *args):
            pass
    created = source_preparation.create_page_reprocess_job(wb_subject.subject_id,
        material_id=row["material_id"], pages=[1], expected_material_revision=row["revision"],
        request_id=str(uuid.uuid4()), background_tasks=Background())
    drained = []
    async def scenario():
        started, release = asyncio.Event(), asyncio.Event()
        async def fake(path, page, **kwargs):
            assert "page-ocr" in subject_operations.active_lease_kinds(wb_subject.subject_id)
            started.set()
            await release.wait()
            assert kwargs["cancel"]()
            drained.append(True)
            return None
        monkeypatch.setattr(source_ocr, "ensure_pdf_page_ocr", fake)
        task = asyncio.create_task(source_preparation.run_page_reprocess_job(wb_subject.subject_id, created["job"]["job_id"]))
        await asyncio.wait_for(started.wait(), 3)
        shutdown = asyncio.create_task(source_preparation.shutdown_page_workers())
        await asyncio.sleep(0)
        assert not shutdown.done()
        release.set()
        assert await shutdown == 1
        await asyncio.gather(task, return_exceptions=True)
    asyncio.run(scenario())
    assert drained == [True]
    assert "page-ocr" not in subject_operations.active_lease_kinds(wb_subject.subject_id)
    job = workbench_jobs.read_job(wb_subject.subject_id, created["job"]["job_id"])
    assert job["status"] == "interrupted"
    assert job["coverage"]["total"] == 1


def test_retry_rejects_replaced_bytes_before_creating_job(wb_client, wb_subject, no_worker, monkeypatch):
    from deeptutor.subjects.workbench_errors import WorkbenchError
    row = _upload(wb_client, wb_subject, "changed.txt", "甲" * 800)
    async def bad(window, **kwargs):
        raise study_extract.ExtractionError("bad")
    job_id, job = _run(wb_subject, [row["material_id"]], monkeypatch, bad)
    from deeptutor.subjects import material_catalog
    record = material_catalog.find_material(wb_subject.subject_id, row["material_id"])[0]
    material_reader.resolve_material_file(wb_subject.subject_id, record).write_text("乙" * 800)
    with pytest.raises(WorkbenchError):
        study_index.retry_build_job(wb_subject.subject_id, job_id, expected_revision=job["revision"],
            request_id=str(uuid.uuid4()), background_tasks=None)


def test_partial_split_is_not_counted_as_complete_window(wb_client, wb_subject, no_worker, monkeypatch):
    row = _upload(wb_client, wb_subject, "partial-window.txt", "甲" * 1200)
    async def fake(window, **kwargs):
        if window["_leaf_id"] == "r":
            raise SubjectOutputTruncated(diagnostics={"finish_reason": "length"})
        if window["_leaf_id"] == "r2":
            raise study_extract.ExtractionError("bad")
        return _empty_output()
    _, job = _run(wb_subject, [row["material_id"]], monkeypatch, fake)
    assert job["coverage"]["windows_succeeded"] == 0
    assert job["progress"]["processed"] == 0
    assert job["metadata"]["inference_budget"]["calls"] == 4


def test_retrieval_loader_uses_page_ocr_once_and_preserves_other_pages(wb_runtime, tmp_path, monkeypatch):
    import deeptutor.services.parsing as parsing
    from deeptutor.services.parsing.service import ParseService
    from deeptutor.services.rag.pipelines.llamaindex.document_loader import (
        LlamaIndexDocumentLoader,
        _ImageCoverage,
    )
    from deeptutor.subjects import store
    source = _pdf_two_pages(tmp_path)
    service = ParseService(cache_root=store.current_subject_paths().get_parse_cache_root())
    service.parse(source, engine="text_only")
    async def fake(path, **kwargs):
        return source_ocr.OcrResult("complete", "OCR CORRECTED FIRST PAGE", "", "complete")
    monkeypatch.setattr(source_ocr, "transcribe_image", fake)
    asyncio.run(source_ocr.ensure_pdf_page_ocr(source, 0, source_file=source.name))
    monkeypatch.setattr(parsing, "get_parse_service", lambda: service)
    text, _ = LlamaIndexDocumentLoader()._parse_document(source, _ImageCoverage())
    assert text.count("OCR CORRECTED FIRST PAGE") == 1
    assert "FIRST PAGE ORIGINAL" not in text
    assert "SECOND PAGE PRESERVE" in text
    assert text.index("OCR CORRECTED") < text.index("SECOND PAGE")
