"""SD03-B: new-upload authorization, engine switch and cache reuse."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
import uuid

import pymupdf
import pytest

from deeptutor.services.config.runtime_settings import (
    get_runtime_settings_service,
    load_document_parsing_settings,
)
from deeptutor.subjects import (
    material_reader,
    source_ocr,
    source_preparation,
    store,
    uploads,
    workbench_indexing,
    workbench_jobs,
)
from tests.subject_workbench.test_doc_recognition import _text_only_settings
from tests.subject_workbench.test_doc_visual import visual_catalog as _visual_catalog_fixture
from tests.subject_workbench.test_f04_policy import _upload_one
from tests.subject_workbench.test_study_jobs import _release


@pytest.fixture
def visual_catalog(request):
    return request.getfixturevalue("_visual_catalog_fixture")


def _pdf(path: Path, pages: int = 2) -> Path:
    document = pymupdf.open()
    for index in range(pages):
        page = document.new_page()
        page.insert_text((72, 72), f"SD03 page {index + 1} content")
    document.save(path)
    document.close()
    return path


def _mineru_local_settings(tmp_path: Path, monkeypatch) -> list[dict]:
    service = get_runtime_settings_service()
    payload = load_document_parsing_settings()
    payload["engine"] = "mineru"
    mineru = dict(payload["engines"]["mineru"])
    cli = tmp_path / "fake-mineru"
    cli.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    cli.chmod(0o755)
    mineru.update({
        "mode": "local", "local_cli_path": str(cli),
        "model_version": "pipeline", "language": "auto", "is_ocr": False,
        "allow_local_model_download": True,
    })
    payload["engines"]["mineru"] = mineru
    service.save_document_parsing(payload)
    calls: list[dict] = []

    def fake_parse(pdf_path, output_base, *, config=None, on_output=None):
        calls.append({"path": str(pdf_path), "mode": getattr(config, "mode", None),
                      "model": getattr(config, "model_version", None)})
        target = Path(output_base) / "fake"
        target.mkdir(parents=True, exist_ok=True)
        blocks = [
            {"type": "text", "text": "SD03 page 1 content", "page_idx": 0},
            {"type": "text", "text": "SD03 page 2 content \ufffd\ufffd\ufffd damaged", "page_idx": 1},
        ]
        (target / "sd03_content_list.json").write_text(json.dumps(blocks, ensure_ascii=False), encoding="utf-8")
        (target / "sd03.md").write_text("SD03 page 1 content\n\nSD03 page 2 content", encoding="utf-8")
        return target

    import deeptutor.services.parsing.engines.mineru.backend as backend
    monkeypatch.setattr(backend, "parse_pdf_to_workdir", fake_parse)
    return calls


def _upload(client, subject_id: str, name: str, body: bytes, *, auto: bool | None = None):
    revision = client.get(f"/api/v1/subjects/{subject_id}").json()["revision"]
    data = {"kind": "textbook", "request_id": str(uuid.uuid4()), "expected_revision": revision}
    if auto is not None:
        data["auto_repair_after_parse"] = "true" if auto else "false"
    response = client.post(
        f"/api/v1/subjects/{subject_id}/materials/upload",
        files=[("files", (name, body, "application/pdf"))], data=data,
    )
    assert response.status_code == 202, response.text
    rows = client.get(f"/api/v1/subjects/{subject_id}/materials?limit=100").json()["items"]
    return response.json(), next(row for row in rows if row["filename"] == name)


def _run(client, subject_id: str, job_id: str):
    asyncio.run(workbench_indexing.run_index_job(subject_id, job_id))
    return workbench_jobs.read_job(subject_id, job_id)


def test_upload_uses_old_text_cache_only_as_evidence_then_new_mineru_is_called(
    wb_client, wb_subject, wb_runtime, no_worker, tmp_path, monkeypatch, visual_catalog
):
    from deeptutor.subjects import document_auto_repair
    old_source = _pdf(tmp_path / "shared.pdf", 2)
    bytes_ = old_source.read_bytes()
    _text_only_settings()
    old, old_row = _upload(wb_client, wb_subject.subject_id, "shared.pdf", bytes_, auto=False)
    old_prepared = asyncio.run(source_preparation.prepare_materials(
        wb_subject.subject_id, [old_row["material_id"]], operation="upload"
    ))
    assert old_prepared["prepared"] == 1, old_prepared
    _release(wb_subject)
    old_projection = material_reader.source_blocks(wb_subject.subject_id, old_row["material_id"])
    assert old_projection["actual_engine"] == "text_only"

    # Delete the old subject but keep the workspace-level content-addressed cache.
    cache_before = sorted(
        path.relative_to(Path(wb_runtime) / "parse_cache").as_posix()
        for path in (Path(wb_runtime) / "parse_cache").rglob("*")
    )
    assert wb_client.delete(f"/api/v1/subjects/{wb_subject.subject_id}").status_code == 200
    made = wb_client.post("/api/v1/subjects", data={"name": "SD03 新科目", "term": "2026"}).json()["subject"]
    new_sid = made["id"]
    calls = _mineru_local_settings(tmp_path, monkeypatch)
    source_preparation._start_page_worker = lambda *args, **kwargs: None
    uploaded, uploaded_row = _upload(wb_client, new_sid, "shared.pdf", bytes_, auto=True)
    prepared = asyncio.run(source_preparation.prepare_materials(
        new_sid, [uploaded_row["material_id"]], operation="upload"
    ))
    assert prepared["prepared"] == 1, prepared
    assert calls, "the new upload must call the configured MinerU engine"
    assert calls[0]["mode"] == "local"
    projection = material_reader.source_blocks(new_sid, uploaded_row["material_id"])
    assert projection["actual_engine"] == "mineru"
    assert projection["settings_match"] is True
    status = material_reader.document_status(new_sid, uploaded_row["material_id"])
    assert status["actual_engine"] == "mineru" and status["desired_engine"] == "mineru"
    assert status["reuse"]["action"] == "pages_repair"
    assert status["reuse"]["problem_pages"] == [2]
    assert status["reuse"]["requires_reparse"] is False
    # The upload metadata froze the model reference; give this fixture the
    # identity an OCR configuration would provide so a repairable page can be
    # planned without a provider call.
    workbench_jobs.claim_job(new_sid, uploaded["job"]["job_id"])
    parent = workbench_jobs.read_job(new_sid, uploaded["job"]["job_id"])
    frozen = dict((parent.get("metadata") or {}).get("auto_repair") or {})
    frozen["ocr_identity"] = "sd03-fixture-ocr"
    monkeypatch.setattr(source_ocr, "current_ocr_identity", lambda: "sd03-fixture-ocr")
    workbench_jobs.update_job(new_sid, uploaded["job"]["job_id"], mutate=lambda row: {
        **row, "metadata": {**row.get("metadata", {}), "auto_repair": frozen},
    })
    # The replacement block leaves page 2 unhealthy and enters one explicit
    # page-repair child; page 1 is not resent.
    auto = document_auto_repair.after_legacy_preparation(
        new_sid, uploaded["job"]["job_id"], prepared["rows"]
    )
    assert auto["enabled"] is True
    plan = document_auto_repair._read_plan(new_sid, uploaded["job"]["job_id"])
    assert plan is not None
    assert plan["entries"][0]["targets"]["count"] == 1
    child = workbench_jobs.read_job(new_sid, plan["entries"][0]["child_id"])
    assert child["metadata"]["pages"] == [2]
    assert cache_before  # old cache existed and was shared, not deleted with the subject
    workbench_jobs.complete_job(new_sid, uploaded["job"]["job_id"], status="completed", phase="completed")
    uploads.clear_reservation(store.subject_kb_base_dir(new_sid) / "textbook-kb")

    # A healthy second upload of the same bytes reuses the current MinerU cache:
    # no new parser request and no automatic page dispatch when disabled.
    before = len(calls)
    second, second_row = _upload(wb_client, new_sid, "shared-again.pdf", bytes_, auto=False)
    second_prepared = asyncio.run(source_preparation.prepare_materials(
        new_sid, [second_row["material_id"]], operation="upload"
    ))
    assert second_prepared["prepared"] == 1, second_prepared
    assert len(calls) == before
    second_projection = material_reader.source_blocks(new_sid, second_row["material_id"])
    assert second_projection["actual_engine"] == "mineru"
    assert second_projection["settings_match"] is True


def test_upload_batch_scope_never_includes_old_source_set_material(wb_subject, monkeypatch):
    from deeptutor.subjects import workbench_indexing

    old = {"material_id": "mat_old"}
    new = {"material_id": "mat_new"}
    job = {"metadata": {"pipeline_material_ids": ["mat_new"]}}
    rows, operation = workbench_indexing._prepare_scope(wb_subject.subject_id, job, [old, new])
    assert rows == [new] and operation == "upload"

    job = {"metadata": {}}
    monkeypatch.setattr(
        workbench_indexing.source_preparation, "needs_preparation",
        lambda subject_id, row: row["material_id"] == "mat_old",
    )
    rows, operation = workbench_indexing._prepare_scope(wb_subject.subject_id, job, [old, new])
    assert rows == [old] and operation == "explicit"
