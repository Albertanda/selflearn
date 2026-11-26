"""Independent SUB-FIX1 review: immutable inputs, faithful math and OCR boundaries."""

import asyncio
import copy
import hashlib
from pathlib import Path
import uuid

from lxml import etree
import pytest

from deeptutor.subjects import (
    material_catalog,
    material_reader,
    source_ocr,
    source_preparation,
    study_index,
    workbench_jobs,
)
from tests.subject_workbench.test_source_preparation import (
    _build,
    _fake_window,
    _jpeg_bytes,
    _pdf_bytes,
    _run_parent,
    _upload,
)


def _replace(subject, row, body):
    catalog = material_catalog.read_catalog(subject.subject_id)
    record = next(r for r in catalog["materials"] if r["material_id"] == row["material_id"])
    for field in ("storage_path", "raw_path"):
        (Path(subject.root) / record[field]).write_bytes(body)
    record.update(
        sha256=hashlib.sha256(body).hexdigest(),
        size_bytes=len(body),
        revision="matrev_replaced_review",
    )
    material_catalog.json_store.atomic_write_object(
        material_catalog.catalog_path(subject.subject_id), catalog
    )


@pytest.mark.parametrize(
    "xml,expected",
    [
        (
            '<m:nary><m:naryPr><m:chr m:val="∫"/></m:naryPr><m:e><m:r><m:t>f(x)</m:t></m:r></m:e></m:nary>',
            "∫",
        ),
        (
            "<m:eqArr><m:e><m:r><m:t>x=1</m:t></m:r></m:e><m:e><m:r><m:t>y=2</m:t></m:r></m:e></m:eqArr>",
            "x=1",
        ),
        (
            '<m:d><m:dPr><m:begChr m:val="["/><m:endChr m:val="]"/></m:dPr><m:e><m:r><m:t>x</m:t></m:r></m:e></m:d>',
            "\\left[",
        ),
    ],
)
def test_math_retains_properties_and_equation_array(xml, expected):
    from deeptutor.services.parsing.office_math import render_omml

    node = etree.fromstring(
        (
            '<m:oMath xmlns:m="http://schemas.openxmlformats.org/officeDocument/2006/math">'
            + xml
            + "</m:oMath>"
        ).encode()
    )
    result = render_omml(node)
    assert expected in result.text, result
    if "eqArr" in xml:
        assert "y=2" in result.text


def test_preparation_rejects_catalog_replacement_after_enqueue(
    wb_client, wb_subject, no_worker, monkeypatch
):
    row = _upload(wb_client, wb_subject, "queued.pdf", _pdf_bytes(), "application/pdf", "textbook")
    parent = _build(wb_subject, row["material_id"], monkeypatch, _fake_window("KP_CONDITIONAL"))[
        "job"
    ]["job_id"]
    _replace(wb_subject, row, _pdf_bytes() + b"\n% source revision changed")
    final = _run_parent(wb_subject, parent)
    assert final["status"] == "failed", final
    assert final["error"]["code"] == "workbench_source_changed"
    assert not final["metadata"].get("child_job_id")


def test_recovery_never_replans_completed_parent_for_changed_source(
    wb_client, wb_subject, no_worker, monkeypatch
):
    row = _upload(
        wb_client, wb_subject, "prepared.pdf", _pdf_bytes(), "application/pdf", "textbook"
    )
    parent = _build(wb_subject, row["material_id"], monkeypatch, _fake_window("KP_CONDITIONAL"))[
        "job"
    ]["job_id"]
    original = study_index._start_child_from_prepared
    monkeypatch.setattr(study_index, "_start_child_from_prepared", lambda *args: None)
    final = _run_parent(wb_subject, parent)
    assert final["metadata"]["prepared"]
    _replace(wb_subject, row, _pdf_bytes() + b"\n% replaced after preparation")
    assert original(wb_subject.subject_id, parent) is None
    assert not [
        r
        for r in workbench_jobs.list_job_records(wb_subject.subject_id, kind="study_index")
        if r["job_id"] != parent
    ]


def test_partial_ocr_is_retryable_and_not_a_finished_source(
    wb_client, wb_subject, no_worker, monkeypatch
):
    row = _upload(wb_client, wb_subject, "partial.jpg", _jpeg_bytes(), "image/jpeg", "assignment")
    record = material_catalog.find_material(wb_subject.subject_id, row["material_id"])[0]
    path = material_reader.resolve_material_file(wb_subject.subject_id, record)

    async def partial(*args, **kwargs):
        return source_ocr.OcrResult("partial", "Example1 truncated", "output_truncated", "partial")

    monkeypatch.setattr(source_ocr, "transcribe_image", partial)
    asyncio.run(source_ocr.ensure_ocr_artifact(path, source_file=path.name))
    assert source_preparation.needs_preparation(wb_subject.subject_id, record) is True


def test_ocr_changed_bytes_are_not_published(wb_runtime, tmp_path, monkeypatch):
    path = tmp_path / "changed.jpg"
    path.write_bytes(_jpeg_bytes())

    async def changed(*args, **kwargs):
        path.write_bytes(_jpeg_bytes() + b"changed")
        return source_ocr.OcrResult("complete", "Example1 original image text", "", "complete")

    monkeypatch.setattr(source_ocr, "transcribe_image", changed)
    artifact = asyncio.run(source_ocr.ensure_ocr_artifact(path, source_file=path.name))
    assert artifact is None or not artifact.get("blocks")
    assert not list(source_ocr._cache_root().rglob("manifest.json"))


def test_ocr_uses_one_candidate_without_factory_retries(wb_runtime, tmp_path, monkeypatch):
    from types import SimpleNamespace

    from deeptutor.services.llm import factory
    from deeptutor.services.rag.pipelines.llamaindex import image_description

    path = tmp_path / "candidate.jpg"
    path.write_bytes(_jpeg_bytes())
    calls = []
    monkeypatch.setattr(
        image_description,
        "_candidate_configs",
        lambda: [
            ("first", SimpleNamespace(model="first")),
            ("second", SimpleNamespace(model="second")),
        ],
    )

    async def failed(**kwargs):
        calls.append(kwargs)
        raise RuntimeError("synthetic failure")

    monkeypatch.setattr(factory, "complete_response", failed)
    asyncio.run(source_ocr.transcribe_image(path, source_file=path.name))
    assert len(calls) == 1, calls
    assert calls[0].get("max_retries") == 0


def test_existing_png_ocr_is_shared_by_retrieval(wb_runtime, tmp_path, monkeypatch):
    from PIL import Image

    from deeptutor.services.rag.pipelines.llamaindex import document_loader
    from deeptutor.services.rag.pipelines.llamaindex.image_description import ImageDescription

    path = tmp_path / "exercise.png"
    Image.new("RGB", (32, 32), "white").save(path)

    async def full(*args, **kwargs):
        return source_ocr.OcrResult("needs_review", "Example1 FULL_SOURCE_BODY", "", "needs_review")

    monkeypatch.setattr(source_ocr, "transcribe_image", full)
    asyncio.run(source_ocr.ensure_ocr_artifact(path, source_file=path.name))

    async def short(path, **kw):
        return ImageDescription(
            "来自图像：short summary",
            "image_description",
            kw["source_file"],
            None,
            None,
            kw["asset_ref"],
            None,
        )

    monkeypatch.setattr(document_loader, "describe_image_for_index", short)
    monkeypatch.setattr(
        document_loader.LlamaIndexDocumentLoader, "_legacy_image_node_clients", lambda self: None
    )
    docs = asyncio.run(document_loader.LlamaIndexDocumentLoader().load([str(path)]))
    assert "FULL_SOURCE_BODY" in docs[0].text


def test_cancelled_parse_thread_drains_without_publishing(
    wb_client, wb_subject, no_worker, monkeypatch
):
    import threading

    from deeptutor.services.parsing.service import ParseService

    row = _upload(wb_client, wb_subject, "slow.pdf", _pdf_bytes(), "application/pdf", "textbook")
    record = material_catalog.find_material(wb_subject.subject_id, row["material_id"])[0]
    started = threading.Event()
    release = threading.Event()
    original = ParseService.parse

    def slow(self, *args, **kwargs):
        started.set()
        assert release.wait(3)
        return original(self, *args, **kwargs)

    monkeypatch.setattr(ParseService, "parse", slow)

    async def run():
        task = asyncio.create_task(source_preparation._prepare_one(wb_subject.subject_id, record))
        assert await asyncio.to_thread(started.wait, 2)
        task.cancel()
        await asyncio.sleep(0.02)
        was_done = task.done()
        release.set()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert not was_done

    asyncio.run(run())
    assert not list(ParseService()._cache_root().rglob("manifest.json"))


def test_preparation_retry_after_parser_failure_can_finish(
    wb_client, wb_subject, no_worker, monkeypatch
):
    from deeptutor.services.parsing.service import ParseService
    from deeptutor.services.parsing.types import ParserError

    row = _upload(wb_client, wb_subject, "retry.pdf", _pdf_bytes(), "application/pdf", "textbook")
    parent = _build(wb_subject, row["material_id"], monkeypatch, _fake_window("KP_CONDITIONAL"))[
        "job"
    ]["job_id"]
    original = ParseService.parse
    monkeypatch.setattr(
        ParseService,
        "parse",
        lambda *a, **k: (_ for _ in ()).throw(ParserError("synthetic failure")),
    )
    failed = _run_parent(wb_subject, parent)
    assert failed["status"] == "failed"
    monkeypatch.setattr(ParseService, "parse", original)
    response = study_index.retry_build_job(
        wb_subject.subject_id,
        parent,
        expected_revision=failed["revision"],
        request_id=str(uuid.uuid4()),
        background_tasks=None,
    )
    final = _run_parent(wb_subject, response["job"]["job_id"])
    assert final["retry_of"] == parent and final["attempt"] == 2
    assert (
        workbench_jobs.read_job(wb_subject.subject_id, final["metadata"]["child_job_id"])["status"]
        == "completed"
    )


def test_corrupted_ocr_ir_is_rejected_by_both_readers(
    wb_client, wb_subject, no_worker, monkeypatch
):
    row = _upload(wb_client, wb_subject, "integrity.jpg", _jpeg_bytes(), "image/jpeg", "assignment")
    record = material_catalog.find_material(wb_subject.subject_id, row["material_id"])[0]
    path = material_reader.resolve_material_file(wb_subject.subject_id, record)

    async def full(*args, **kwargs):
        return source_ocr.OcrResult("complete", "Example1 intact", "", "complete")

    monkeypatch.setattr(source_ocr, "transcribe_image", full)
    asyncio.run(source_ocr.ensure_ocr_artifact(path, source_file=path.name))
    cache = next(source_ocr._cache_root().rglob("ocr_content_list.json"))
    cache.write_text("[]")
    assert source_ocr.load_ocr_artifact_for_path(path) is None
    assert (
        material_reader.source_blocks(wb_subject.subject_id, row["material_id"])["status"]
        == "unavailable"
    )


def test_native_response_rejects_duplicate_indexes():
    from deeptutor.services.embedding.adapters.dashscope_native import (
        DashScopeMultiModalEmbeddingAdapter,
    )

    response = {
        "output": {
            "embeddings": [
                {"text_index": 0, "embedding": [0.2, 0.3]},
                {"text_index": 0, "embedding": [0.4, 0.5]},
            ]
        }
    }
    with pytest.raises(ValueError):
        DashScopeMultiModalEmbeddingAdapter._parse_response(
            response, "text-embedding-v4", expected_count=2
        )


def test_native_timeout_has_timeout_category(monkeypatch):
    import httpx

    from deeptutor.services.embedding.adapters.base import EmbeddingRequest
    from deeptutor.services.embedding.adapters.dashscope_native import (
        DashScopeMultiModalEmbeddingAdapter,
    )
    from deeptutor.subjects.workbench_errors import failure_code_for_exception

    async def timeout(*args, **kwargs):
        raise httpx.ReadTimeout("synthetic timeout")

    monkeypatch.setattr(httpx.AsyncClient, "post", timeout)
    adapter = DashScopeMultiModalEmbeddingAdapter(
        {
            "model": "text-embedding-v4",
            "base_url": "https://example.invalid/text-embedding/text-embedding",
        }
    )
    with pytest.raises(Exception) as caught:
        asyncio.run(adapter.embed(EmbeddingRequest(texts=["a"], model="text-embedding-v4")))
    assert failure_code_for_exception(caught.value) == "request_timeout"


def test_ocr_budget_leaves_excess_material_unprocessed(
    wb_client, wb_subject, no_worker, monkeypatch
):
    from tests.subject_learning.test_sl_02_02 import _capabilities
    from tests.subject_workbench.test_study_jobs import _release

    # Declare the synthetic vision capability as well as its call substitute;
    # otherwise the SL-02 parse plan correctly blocks before any OCR request.
    monkeypatch.setattr(source_preparation.parse_plan, "configured_capabilities", _capabilities)
    rows = []
    for name in ("one.jpg", "two.jpg"):
        rows.append(_upload(wb_client, wb_subject, name, _jpeg_bytes(), "image/jpeg", "assignment"))
        _release(wb_subject)
    calls = []

    async def full(*args, **kwargs):
        calls.append(args)
        return source_ocr.OcrResult("complete", "Example1 budgeted", "", "complete")

    monkeypatch.setattr(source_ocr, "transcribe_image", full)
    monkeypatch.setattr(source_preparation, "MAX_OCR_OUTPUT_BUDGET", source_ocr.OCR_MAX_TOKENS)
    result = asyncio.run(
        source_preparation.prepare_materials(
            wb_subject.subject_id, [row["material_id"] for row in rows]
        )
    )
    assert len(calls) == 1
    assert result["ocr_output_budget"] == source_ocr.OCR_MAX_TOKENS
    assert sum(row["reason"] == "ocr_budget_exhausted" for row in result["rows"]) == 1


def test_prepared_plan_digest_cannot_change_before_child(
    wb_client, wb_subject, no_worker, monkeypatch
):
    import json

    from deeptutor.services.parsing.service import ParseService

    row = _upload(wb_client, wb_subject, "digest.pdf", _pdf_bytes(), "application/pdf", "textbook")
    parent = _build(wb_subject, row["material_id"], monkeypatch, _fake_window("KP_CONDITIONAL"))[
        "job"
    ]["job_id"]
    original = study_index._start_child_from_prepared
    monkeypatch.setattr(study_index, "_start_child_from_prepared", lambda *args: None)
    final = _run_parent(wb_subject, parent)
    assert final["metadata"]["prepared"]
    blocks = next(ParseService()._cache_root().rglob("*_content_list.json"))
    payload = json.loads(blocks.read_text())
    payload[0]["text"] += " changed cache body"
    blocks.write_text(json.dumps(payload))
    assert original(wb_subject.subject_id, parent) is None
    assert workbench_jobs.read_job(wb_subject.subject_id, parent)["status"] == "failed"


def test_all_material_scope_does_not_grow_after_enqueue(
    wb_client, wb_subject, no_worker, monkeypatch
):
    from tests.subject_workbench.test_study_jobs import _release

    row = _upload(wb_client, wb_subject, "scope.pdf", _pdf_bytes(), "application/pdf", "textbook")
    _release(wb_subject)
    parent = _build(wb_subject, row["material_id"], monkeypatch, _fake_window("KP_CONDITIONAL"))[
        "job"
    ]["job_id"]
    workbench_jobs.update_job(
        wb_subject.subject_id,
        parent,
        mutate=lambda r: {
            **r,
            "metadata": {**r["metadata"], "all_materials": True, "requested_material_ids": None},
        },
    )
    _upload(
        wb_client,
        wb_subject,
        "later.txt",
        b"New material after queued scope",
        "text/plain",
        "other",
    )
    _release(wb_subject)
    final = _run_parent(wb_subject, parent)
    assert final["status"] == "failed" and final["error"]["code"] == "workbench_source_changed"


def test_retrieval_ocr_reserves_the_same_model_writer(wb_client, wb_subject, no_worker):
    from deeptutor.subjects.workbench_errors import WorkbenchError

    row = _upload(wb_client, wb_subject, "writer.jpg", _jpeg_bytes(), "image/jpeg", "assignment")
    job = workbench_jobs.list_job_records(wb_subject.subject_id, kind="document_prepare")[0]
    workbench_jobs.claim_job(wb_subject.subject_id, job["job_id"])

    def other():
        return workbench_jobs.create_job(
            wb_subject.subject_id,
            kind="lecture_clean",
            kb_name="",
            source_revision="source_synthetic",
            source_set=[],
            task_id="",
            materials_dir="",
            expected_source_fingerprint="",
            request_id=str(uuid.uuid4()),
            request_digest=str(uuid.uuid4()),
            exclusive_key="llm_derived",
        )["job"]

    active = other()
    with pytest.raises(WorkbenchError):
        workbench_jobs.reserve_llm_for_job(wb_subject.subject_id, job["job_id"])
    workbench_jobs.complete_job(
        wb_subject.subject_id, active["job_id"], status="completed", phase="completed"
    )
    workbench_jobs.reserve_llm_for_job(wb_subject.subject_id, job["job_id"])
    with pytest.raises(WorkbenchError):
        other()
    assert workbench_jobs.active_llm_job(wb_subject.subject_id)["job_id"] == job["job_id"]
    workbench_jobs.complete_job(
        wb_subject.subject_id, job["job_id"], status="completed", phase="completed"
    )
    assert other()["status"] == "queued"


@pytest.mark.parametrize("route", ["primary", "rich_fallback", "text_fallback"])
def test_office_alternate_content_keeps_math_once(route):
    from deeptutor.utils.document_extractor import _extract_pptx_ooxml
    from deeptutor.utils.document_images import _extract_pptx_rich_ooxml, extract_pptx_rich

    fixture = Path(__file__).resolve().parents[2] / "web/e2e/fixtures/review-math-properties.pptx"
    data = fixture.read_bytes()
    if route == "text_fallback":
        text = _extract_pptx_ooxml(data, fixture.name)
    else:
        text = "\n".join(
            (
                extract_pptx_rich(data) if route == "primary" else _extract_pptx_rich_ooxml(data)
            ).slides
        )
    assert text.count("∫") == 1
    assert text.count("x=1") == 1 and text.count("y=2") == 1
    assert "FALLBACK_DO_NOT_REPEAT" not in text
