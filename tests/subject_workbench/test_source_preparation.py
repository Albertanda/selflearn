"""SUB-FIX1-C/E: explicit source preparation and derived OCR sources."""

from __future__ import annotations

import asyncio
from pathlib import Path
import uuid

import pytest

from deeptutor.subjects import (
    material_catalog,
    material_reader,
    source_ocr,
    source_preparation,
    store,
    study_extract,
    study_index,
    workbench_jobs,
)
from tests.subject_workbench.test_study_jobs import _fake_model


def _pdf_bytes() -> bytes:
    import pymupdf

    doc = pymupdf.open()
    page = doc.new_page()
    page.insert_text((72, 72), "KP_CONDITIONAL Probability definition.", fontsize=11)
    page.insert_text((72, 96), "Example1 Compute P(A|B).", fontsize=11)
    return doc.tobytes()


def _jpeg_bytes() -> bytes:
    import io

    from PIL import Image

    image = Image.effect_noise((96, 96), 90).convert("RGB")
    buffer = io.BytesIO()
    image.save(buffer, format="JPEG", quality=90)
    return buffer.getvalue()


def _upload(client, subject, name: str, body: bytes, mime: str, kind: str):
    revision = client.get(f"/api/v1/subjects/{subject.subject_id}").json()["revision"]
    response = client.post(
        f"/api/v1/subjects/{subject.subject_id}/materials/upload",
        files=[("files", (name, body, mime))],
        data={"kind": kind, "request_id": str(uuid.uuid4()), "expected_revision": revision},
    )
    assert response.status_code == 202, response.text
    rows = client.get(f"/api/v1/subjects/{subject.subject_id}/materials?limit=100").json()["items"]
    return next(row for row in rows if row["filename"] == name)


def _fake_window(text_marker: str):
    async def _window(window, *, max_tokens, subject_id):
        block = window["blocks"][0]
        text = str(block["text"])
        name = text_marker if text_marker in text else "Example1"
        quote = text
        return {
            "concepts": [
                {"name": name, "quote": quote, "block_id": block["id"], "aliases": []}
            ],
            "questions": [
                {
                    "number": "Example1",
                    "text": text,
                    "source_refs": [{"block_id": block["id"], "quote": text}],
                    "concept_names": [name],
                    "question_type": "计算题",
                    "source_answer": None,
                    "source_analysis": None,
                    "extraction_status": "incomplete",
                }
            ],
            "relations": [],
            "exam_signals": [],
        }

    return _window


def _build(subject, material_id, monkeypatch, window, *, allow_quality_review=False):
    _fake_model(monkeypatch)
    monkeypatch.setattr(study_extract, "_request_window", window)
    status = study_index.get_status(subject.subject_id)
    return study_index.create_build_job(
        subject.subject_id,
        material_ids=[material_id],
        expected_revision=str(status["revision"]),
        request_id=str(uuid.uuid4()),
        background_tasks=None,
        allow_quality_review=allow_quality_review,
    )


def _run_parent(subject, job_id):
    asyncio.run(study_index.run_study_job(subject.subject_id, job_id))
    return workbench_jobs.read_job(subject.subject_id, job_id)


def test_get_and_preview_do_not_create_parse_or_ocr_artifacts(
    wb_client, wb_subject, no_worker
):
    row = _upload(wb_client, wb_subject, "lecture.pdf", _pdf_bytes(), "application/pdf", "textbook")
    cache_root = store.current_subject_paths().get_parse_cache_root()
    before = sorted(p.relative_to(cache_root).as_posix() for p in cache_root.rglob("*")) if cache_root.exists() else []
    status = study_index.get_status(wb_subject.subject_id)
    assert status["latest_job"] is None
    assert status["preparation"] is None
    detail = material_reader.parsed_material(
        wb_subject.subject_id, row["material_id"], limit=30, cursor=None
    )
    assert detail["status"] == "unavailable"
    after = sorted(p.relative_to(cache_root).as_posix() for p in cache_root.rglob("*")) if cache_root.exists() else []
    assert after == before
    # A no-cache PDF still needs preparation, but the GET above did not create it.
    assert source_preparation.needs_preparation(
        wb_subject.subject_id,
        material_catalog.find_material(wb_subject.subject_id, row["material_id"])[0],
    ) is True


def test_pdf_preparation_parent_publishes_then_creates_exact_window_child(
    wb_client, wb_subject, no_worker, monkeypatch
):
    row = _upload(wb_client, wb_subject, "lecture.pdf", _pdf_bytes(), "application/pdf", "textbook")
    result = _build(wb_subject, row["material_id"], monkeypatch, _fake_window("KP_CONDITIONAL"))
    parent_id = result["job"]["job_id"]
    parent = workbench_jobs.read_job(wb_subject.subject_id, parent_id)
    assert parent["phase"] == "preparing_sources"
    assert parent["metadata"]["preparation_parent"] is True

    final = _run_parent(wb_subject, parent_id)
    assert final["status"] == "completed", final
    assert final["metadata"]["prepared"] is True
    child_id = final["metadata"]["child_job_id"]
    assert child_id
    child = workbench_jobs.read_job(wb_subject.subject_id, child_id)
    assert child["status"] == "completed", child
    assert child["metadata"]["window_count"] >= 1
    index = study_index.read_index(wb_subject.subject_id)
    assert index is not None
    assert index["questions"]
    assert "KP_CONDITIONAL" in index["questions"][0]["text"]


def test_preparation_cancel_does_not_create_child_or_publish(
    wb_client, wb_subject, no_worker, monkeypatch
):
    row = _upload(wb_client, wb_subject, "lecture.pdf", _pdf_bytes(), "application/pdf", "textbook")
    result = _build(wb_subject, row["material_id"], monkeypatch, _fake_window("KP_CONDITIONAL"))
    parent_id = result["job"]["job_id"]
    parent = workbench_jobs.read_job(wb_subject.subject_id, parent_id)
    workbench_jobs.request_cancel(
        wb_subject.subject_id, parent_id, expected_revision=parent["revision"]
    )
    final = _run_parent(wb_subject, parent_id)
    assert final["status"] == "cancelled"
    assert not final["metadata"].get("child_job_id")
    assert study_index.read_index(wb_subject.subject_id) is None


def test_source_change_during_preparation_blocks_child(
    wb_client, wb_subject, no_worker, monkeypatch
):
    row = _upload(wb_client, wb_subject, "lecture.pdf", _pdf_bytes(), "application/pdf", "textbook")
    result = _build(wb_subject, row["material_id"], monkeypatch, _fake_window("KP_CONDITIONAL"))
    parent_id = result["job"]["job_id"]
    record = material_catalog.find_material(wb_subject.subject_id, row["material_id"])[0]
    path = material_reader.resolve_material_file(wb_subject.subject_id, record)
    path.write_bytes(b"%PDF-1.4 changed after the request")
    final = _run_parent(wb_subject, parent_id)
    assert final["status"] == "failed"
    assert final["error"]["code"] == "workbench_source_changed"
    assert not final["metadata"].get("child_job_id")
    assert study_index.read_index(wb_subject.subject_id) is None


def test_zero_windows_does_not_call_extraction_model(
    wb_client, wb_subject, no_worker, monkeypatch
):
    row = _upload(wb_client, wb_subject, "scan.pdf", b"%PDF-1.4 no text cache", "application/pdf", "textbook")
    _fake_model(monkeypatch)
    called = {"n": 0}

    async def never(window, *, max_tokens, subject_id):
        called["n"] += 1
        raise AssertionError("must not call extraction")

    monkeypatch.setattr(study_extract, "_request_window", never)
    status = study_index.get_status(wb_subject.subject_id)
    result = study_index.create_build_job(
        wb_subject.subject_id,
        material_ids=[row["material_id"]],
        expected_revision=str(status["revision"]),
        request_id=str(uuid.uuid4()),
        background_tasks=None,
    )
    final = _run_parent(wb_subject, result["job"]["job_id"])
    assert final["status"] == "failed"
    assert final["error"]["code"] == "workbench_source_missing"
    assert called["n"] == 0
    assert study_index.read_index(wb_subject.subject_id) is None
    status_after = study_index.get_status(wb_subject.subject_id)
    assert status_after["preparation"] is not None, status_after
    assert status_after["preparation"]["rows"][0]["filename"] == "scan.pdf"


def test_prepared_parent_recovery_is_idempotent(
    wb_client, wb_subject, no_worker, monkeypatch
):
    row = _upload(wb_client, wb_subject, "lecture.pdf", _pdf_bytes(), "application/pdf", "textbook")
    result = _build(wb_subject, row["material_id"], monkeypatch, _fake_window("KP_CONDITIONAL"))
    parent_id = result["job"]["job_id"]
    # Prepare the source once, then simulate a crash after the parent completed
    # but before its child was created.
    prepared = asyncio.run(
        source_preparation.prepare_materials(wb_subject.subject_id, [row["material_id"]])
    )
    assert prepared["ready"]
    parent = workbench_jobs.read_job(wb_subject.subject_id, parent_id)
    metadata = dict(parent["metadata"])
    metadata["prepared"] = True
    metadata["prepared_rows"] = prepared["rows"]
    from deeptutor.subjects.lecture_cleaning import model_identity
    metadata["plan_digest"] = study_extract.window_digest(study_extract.plan_jobs(wb_subject.subject_id, [row["material_id"]], model_identity()))
    metadata["child_job_id"] = ""
    workbench_jobs.update_job(
        wb_subject.subject_id,
        parent_id,
        mutate=lambda record: {**record, "metadata": metadata},
    )
    workbench_jobs.complete_job(
        wb_subject.subject_id, parent_id, status="completed", phase="prepared"
    )
    recovered = study_index.recover_prepared_parents()
    matches = [item for item in recovered if item[0] == wb_subject.subject_id]
    assert len(matches) == 1
    child_id = matches[0][1]
    assert workbench_jobs.read_job(wb_subject.subject_id, child_id)["status"] == "queued"
    # A second scan sees the linked child and does not create another.
    again = [item for item in study_index.recover_prepared_parents() if item[0] == wb_subject.subject_id]
    assert again == []


def test_jpg_derived_ocr_is_public_study_source_and_resolves_to_original(
    wb_client, wb_subject, no_worker, monkeypatch
):
    # The deterministic OCR seam also declares its configured capability;
    # uploading an image must not bypass the real capability gate.
    from tests.subject_learning.test_sl_02_02 import _capabilities

    monkeypatch.setattr(source_preparation.parse_plan, "configured_capabilities", _capabilities)
    full_text = (
        "Example1 EXERCISE_Q_FULL_TEXT 求 u_t=u_xx，并说明边界条件。\n"
        + " ".join(f"condition_{index}: preserve this line" for index in range(45))
        + "\nDo not add an answer."
    )

    async def fake_ocr(path, *, source_file):
        return source_ocr.OcrResult(status="complete", text=full_text, quality="complete")

    monkeypatch.setattr(source_ocr, "transcribe_image", fake_ocr)
    row = _upload(wb_client, wb_subject, "exercise.jpg", _jpeg_bytes(), "image/jpeg", "assignment")
    result = _build(wb_subject, row["material_id"], monkeypatch, _fake_window("EXERCISE_Q_FULL_TEXT"), allow_quality_review=True)
    final = _run_parent(wb_subject, result["job"]["job_id"])
    assert final["status"] == "completed", final

    projection = material_reader.source_blocks(wb_subject.subject_id, row["material_id"])
    assert projection["status"] == "available"
    assert projection["derived"] is True
    assert projection["quality"] == "needs_review"
    assert projection["blocks"][0]["derived_from"]["kind"] == "image_ocr"
    assert "EXERCISE_Q_FULL_TEXT" in projection["blocks"][0]["text"]
    index = study_index.read_index(wb_subject.subject_id)
    assert index is not None
    question = index["questions"][0]
    assert "EXERCISE_Q_FULL_TEXT" in question["text"]
    detail = study_index.get_question_detail(wb_subject.subject_id, question["question_id"])
    assert detail["source_material"]["derived_source"] is True
    assert detail["source_material"]["source_quality"] == "needs_review"
    link = detail["source_links"][0]
    assert link["status"] == "current"
    assert link["url"]
    assert link["url"].startswith("/api/v1/subjects/")


def test_retrieval_uses_derived_ocr_instead_of_short_description(
    wb_client, wb_subject, no_worker, monkeypatch
):
    from deeptutor.services.rag.pipelines.llamaindex import document_loader

    full_text = "Example1 OCR_RETRIEVAL_FULL 题干完整保留。\n第二行公式 x^2+1。"

    async def fake_ocr(path, *, source_file):
        return source_ocr.OcrResult(status="needs_review", text=full_text, quality="needs_review")

    async def forbidden(*args, **kwargs):
        raise AssertionError("description must not replace a faithful OCR source")

    monkeypatch.setattr(source_ocr, "transcribe_image", fake_ocr)
    monkeypatch.setattr(document_loader, "describe_image_for_index", forbidden)
    row = _upload(wb_client, wb_subject, "exercise.jpg", _jpeg_bytes(), "image/jpeg", "assignment")
    record = material_catalog.find_material(wb_subject.subject_id, row["material_id"])[0]
    path = material_reader.resolve_material_file(wb_subject.subject_id, record)
    docs = asyncio.run(
        document_loader.LlamaIndexDocumentLoader().load([str(path)])
    )
    assert docs
    assert "OCR_RETRIEVAL_FULL" in docs[0].text
    assert docs[0].metadata["content_kind"] == "derived_ocr"
    assert docs[0].metadata["ocr_status"] == "needs_review"
    assert "source_sha256" not in docs[0].metadata


def test_ocr_with_no_vision_candidate_and_vector_are_named_unsupported(
    wb_client, wb_subject, monkeypatch, tmp_path
):
    from deeptutor.services.rag.pipelines.llamaindex import image_description

    jpg = tmp_path / "exercise.jpg"
    jpg.write_bytes(_jpeg_bytes())
    monkeypatch.setattr(image_description, "_candidate_configs", lambda: [])
    result = asyncio.run(source_ocr.transcribe_image(jpg, source_file="exercise.jpg"))
    assert result.status == "unsupported"
    assert result.reason == "vision_unavailable"

    svg = tmp_path / "diagram.svg"
    svg.write_text("<svg xmlns='http://www.w3.org/2000/svg'></svg>", encoding="utf-8")
    result = asyncio.run(source_ocr.transcribe_image(svg, source_file="diagram.svg"))
    assert result.status == "unsupported"
    assert result.reason


def test_partial_ocr_artifact_is_never_reported_complete(
    wb_client, wb_subject, monkeypatch, tmp_path
):
    jpg = tmp_path / "exercise.jpg"
    jpg.write_bytes(_jpeg_bytes())

    async def partial(path, *, source_file):
        return source_ocr.OcrResult(
            status="partial",
            text="Example1 PARTIAL_OCR 题干仍然保留，但后面被截断。",
            reason="output_truncated",
            quality="partial",
        )

    monkeypatch.setattr(source_ocr, "transcribe_image", partial)
    artifact = asyncio.run(
        source_ocr.ensure_ocr_artifact(jpg, source_file="exercise.jpg")
    )
    assert artifact is not None
    assert artifact["status"] == "partial"
    assert artifact["quality"] == "partial"
    assert artifact["blocks"][0]["derived_from"]["kind"] == "image_ocr"
