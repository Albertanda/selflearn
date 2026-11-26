"""SUB-FIX2: explicit bounded PDF problem-page OCR and effective projection."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
import uuid

import pymupdf

from deeptutor.services.parsing import cache
from deeptutor.services.parsing.engines.text_only.engine import PDF_PAGE_QUALITY_STRATEGY
from deeptutor.subjects import source_ocr, store, study_extract, study_index, workbench_jobs
from tests.subject_workbench.test_study_jobs import _fake_model


def _pdf_two_pages(tmp_path: Path) -> Path:
    document = pymupdf.open()
    first = document.new_page()
    first.insert_text((72, 72), "FIRST PAGE ORIGINAL", fontsize=11)
    second = document.new_page()
    second.insert_text((72, 72), "SECOND PAGE PRESERVE", fontsize=11)
    path = tmp_path / "pages.pdf"
    path.write_bytes(document.tobytes())
    document.close()
    return path


def _upload(client, subject, path: Path):
    revision = client.get(f"/api/v1/subjects/{subject.subject_id}").json()["revision"]
    response = client.post(
        f"/api/v1/subjects/{subject.subject_id}/materials/upload",
        files=[("files", (path.name, path.read_bytes(), "application/pdf"))],
        data={"kind": "textbook", "request_id": str(uuid.uuid4()), "expected_revision": revision},
    )
    assert response.status_code == 202, response.text
    return next(
        row
        for row in client.get(
            f"/api/v1/subjects/{subject.subject_id}/materials?limit=100"
        ).json()["items"]
        if row["filename"] == path.name
    )


def _fake_parse_cache(source: Path, *, page_one_status: str = "needs_review") -> Path:
    source_hash = cache.source_hash_from_path(source)
    signature = "fixture-pdf-v1"
    directory = cache.reserve(
        store.current_subject_paths().get_parse_cache_root(), source_hash, signature
    )
    blocks = [
        {"type": "text", "text": "FIRST PAGE ORIGINAL", "page_idx": 0},
        {"type": "text", "text": "SECOND PAGE PRESERVE", "page_idx": 1},
    ]
    (directory / "pages_content_list.json").write_text(
        json.dumps(blocks), encoding="utf-8"
    )
    (directory / "pages.md").write_text(
        "--- Page 1 ---\nFIRST PAGE ORIGINAL\n\n--- Page 2 ---\nSECOND PAGE PRESERVE",
        encoding="utf-8",
    )
    (directory / "pages_page_quality.json").write_text(
        json.dumps(
            {
                "pages": [
                    {
                        "page": 1,
                        "page_idx": 0,
                        "chars": 19,
                        "replacement_count": 4,
                        "replacement_ratio": 0.2,
                        "status": page_one_status,
                        "reason": "replacement_characters",
                        "strategy": PDF_PAGE_QUALITY_STRATEGY,
                    },
                    {
                        "page": 2,
                        "page_idx": 1,
                        "chars": 21,
                        "replacement_count": 0,
                        "replacement_ratio": 0.0,
                        "status": "complete",
                        "reason": "",
                        "strategy": PDF_PAGE_QUALITY_STRATEGY,
                    },
                ]
            }
        ),
        encoding="utf-8",
    )
    cache.write_manifest(
        directory,
        {
            "engine": "fixture",
            "signature": signature,
            "source_hash": source_hash,
            "source_name": source.name,
        },
    )
    return directory


def test_only_problem_pages_can_be_selected_and_budget_is_exposed(
    wb_client, wb_subject, no_worker, tmp_path: Path
):
    source = _pdf_two_pages(tmp_path)
    row = _upload(wb_client, wb_subject, source)
    _fake_parse_cache(source)
    base = f"/api/v1/subjects/{wb_subject.subject_id}/materials/{row['material_id']}/pages/reprocess"
    complete_page = wb_client.post(
        base,
        json={
            "request_id": str(uuid.uuid4()),
            "expected_material_revision": row["revision"],
            "pages": [2],
        },
    )
    assert complete_page.status_code == 400
    too_many = wb_client.post(
        base,
        json={
            "request_id": str(uuid.uuid4()),
            "expected_material_revision": row["revision"],
            "pages": list(range(1, 10)),
        },
    )
    assert too_many.status_code == 400
    assert source_ocr.PDF_PAGE_MAX_TOKENS == 4096
    assert source_ocr.PDF_PAGE_TOTAL_BUDGET is None
    assert source_ocr.MAX_REPROCESS_PAGES is None


def test_explicit_page_ocr_replaces_only_selected_page_and_keeps_review_status(
    wb_client, wb_subject, no_worker, tmp_path: Path, monkeypatch
):
    source = _pdf_two_pages(tmp_path)
    row = _upload(wb_client, wb_subject, source)
    _fake_parse_cache(source)
    calls: list[tuple[str, str]] = []

    async def fake_ocr(path, *, source_file, max_tokens):
        assert max_tokens == 4096
        calls.append((str(path), source_file))
        return source_ocr.OcrResult("complete", "OCR PAGE ONE FULL", "", "complete")

    monkeypatch.setattr(source_ocr, "transcribe_image", fake_ocr)
    response = wb_client.post(
        f"/api/v1/subjects/{wb_subject.subject_id}/materials/{row['material_id']}/pages/reprocess",
        json={
            "request_id": str(uuid.uuid4()),
            "expected_material_revision": row["revision"],
            "pages": [1],
        },
    )
    assert response.status_code == 202, response.text
    job = workbench_jobs.read_job(
        wb_subject.subject_id, response.json()["job"]["job_id"]
    )
    assert job["status"] in ("completed", "failed"), job
    assert job["kind"] == "page_reprocess"
    assert job["status"] == "completed", job
    assert job["coverage"]["successful"] == 1
    assert calls and calls[0][1].startswith("pages.pdf page 1")
    from deeptutor.subjects import material_reader

    projection = material_reader.source_blocks(wb_subject.subject_id, row["material_id"])
    assert projection["status"] == "available"
    assert projection["page_ocr_pages"] == [1]
    assert projection["quality"] == "needs_review"
    assert projection["quality_reason"] == "pdf_page_ocr_reprocessed"
    first = next(block for block in projection["blocks"] if block.get("page") == 1)
    second = next(block for block in projection["blocks"] if block.get("page") == 2)
    assert "OCR PAGE ONE FULL" in first["text"]
    assert "SECOND PAGE PRESERVE" in second["text"]
    assert first["derived_from"]["kind"] == "pdf_page_ocr"
    assert first["derived_from"]["exact_pixels"] is False
    quality = {row["page"]: row for row in projection["quality_pages"]}
    assert quality[1]["status"] == "needs_review"
    assert quality[1]["reason"] == "pdf_page_ocr_reprocessed"
    assert quality[2]["status"] == "complete"


def test_page_ocr_failure_does_not_claim_complete_or_rewrite_original(
    wb_client, wb_subject, no_worker, tmp_path: Path, monkeypatch
):
    source = _pdf_two_pages(tmp_path)
    row = _upload(wb_client, wb_subject, source)
    _fake_parse_cache(source)
    before = source.read_bytes()

    async def fail(path, *, source_file):
        return source_ocr.OcrResult("unsupported", "", "vision_unavailable", "unavailable")

    monkeypatch.setattr(source_ocr, "transcribe_image", fail)
    response = wb_client.post(
        f"/api/v1/subjects/{wb_subject.subject_id}/materials/{row['material_id']}/pages/reprocess",
        json={
            "request_id": str(uuid.uuid4()),
            "expected_material_revision": row["revision"],
            "pages": [1],
        },
    )
    assert response.status_code == 202, response.text
    job = workbench_jobs.read_job(wb_subject.subject_id, response.json()["job"]["job_id"])
    assert job["status"] == "failed", job
    assert job["error"]["code"] == "workbench_vision_unavailable"
    assert source.read_bytes() == before
    from deeptutor.subjects import material_reader

    projection = material_reader.source_blocks(wb_subject.subject_id, row["material_id"])
    assert "FIRST PAGE ORIGINAL" in projection["blocks"][0]["text"]
    assert "OCR PAGE ONE" not in projection["blocks"][0]["text"]


def _build_with_quality_authorization(client, subject, row, monkeypatch, *, allow: bool):
    _fake_model(monkeypatch)
    seen: list[str] = []

    async def fake(window, *, max_tokens, subject_id):
        seen.extend(str(block["text"]) for block in window["blocks"])
        return {"concepts": [], "questions": [], "relations": [], "exam_signals": []}

    monkeypatch.setattr(study_extract, "_request_window", fake)
    revision = study_index.get_status(subject.subject_id)["revision"]
    created = study_index.create_build_job(
        subject.subject_id,
        material_ids=[row["material_id"]],
        expected_revision=str(revision),
        request_id=str(uuid.uuid4()),
        background_tasks=None,
        allow_quality_review=allow,
    )
    import asyncio

    asyncio.run(study_index.run_study_job(subject.subject_id, created["job"]["job_id"]))
    job = workbench_jobs.read_job(subject.subject_id, created["job"]["job_id"])
    return job, seen


def test_quality_gate_excludes_bad_page_by_default_and_authorization_is_explicit(
    wb_client, wb_subject, no_worker, tmp_path: Path, monkeypatch
):
    source = _pdf_two_pages(tmp_path)
    row = _upload(wb_client, wb_subject, source)
    _fake_parse_cache(source)
    monkeypatch.setattr(study_extract, "MAX_WINDOW_CHARS", 8000)
    default_job, default_seen = _build_with_quality_authorization(
        wb_client, wb_subject, row, monkeypatch, allow=False
    )
    assert default_job["status"] == "completed", default_job
    assert all("FIRST PAGE ORIGINAL" not in text for text in default_seen)
    assert any("SECOND PAGE PRESERVE" in text for text in default_seen)
    index = study_index.read_index(wb_subject.subject_id)
    coverage = next(
        item for item in index["coverage"]["materials"] if item["material_id"] == row["material_id"]
    )
    assert coverage["state"] == "partial"
    assert coverage["quality_reason"] == "replacement_characters"
    assert coverage["unsupported_reason"] is None

    authorized_job, authorized_seen = _build_with_quality_authorization(
        wb_client, wb_subject, row, monkeypatch, allow=True
    )
    assert authorized_job["status"] == "completed", authorized_job
    assert any("FIRST PAGE ORIGINAL" in text for text in authorized_seen)
    assert authorized_job["metadata"]["allow_quality_review"] is True
    quality = {
        item["page"]: item for item in study_extract.source_materials(
            wb_subject.subject_id, [row["material_id"]]
        )[0]["quality_pages"]
    }
    assert quality[1]["status"] == "needs_review"


def test_quality_authorization_version_cannot_survive_a_changed_page_gate(
    wb_client, wb_subject, no_worker, tmp_path: Path, monkeypatch
):
    source = _pdf_two_pages(tmp_path)
    row = _upload(wb_client, wb_subject, source)
    cache_dir = _fake_parse_cache(source)
    _fake_model(monkeypatch)

    async def fake(window, *, max_tokens, subject_id):
        return {"concepts": [], "questions": [], "relations": [], "exam_signals": []}

    monkeypatch.setattr(study_extract, "_request_window", fake)
    created = study_index.create_build_job(
        wb_subject.subject_id,
        material_ids=[row["material_id"]],
        expected_revision=str(study_index.get_status(wb_subject.subject_id)["revision"]),
        request_id=str(uuid.uuid4()),
        background_tasks=None,
        start_worker=False,
        allow_quality_review=True,
    )
    job_id = created["job"]["job_id"]
    payload = json.loads((cache_dir / "pages_page_quality.json").read_text())
    payload["pages"][0]["reason"] = "changed_quality_reason"
    (cache_dir / "pages_page_quality.json").write_text(json.dumps(payload), encoding="utf-8")
    asyncio.run(study_index.run_study_job(wb_subject.subject_id, job_id))
    failed = workbench_jobs.read_job(wb_subject.subject_id, job_id)
    assert failed["status"] == "failed", failed
    assert failed["error"]["code"] == "workbench_source_changed"
    assert study_index.read_index(wb_subject.subject_id) is None


def test_new_selected_selection_allows_healthy_page_and_reports_total_on_out_of_range(
    wb_client, wb_subject, no_worker, tmp_path: Path, monkeypatch
):
    source = _pdf_two_pages(tmp_path)
    row = _upload(wb_client, wb_subject, source)
    _fake_parse_cache(source)
    base = f"/api/v1/subjects/{wb_subject.subject_id}/materials/{row['material_id']}/pages/reprocess"

    async def fake_ocr(path, *, source_file, max_tokens):
        return source_ocr.OcrResult("complete", "OCR HEALTHY PAGE TWO", "", "complete")

    monkeypatch.setattr(source_ocr, "transcribe_image", fake_ocr)
    healthy = wb_client.post(base, json={
        "request_id": str(uuid.uuid4()),
        "expected_material_revision": row["revision"],
        "selection": {"mode": "selected", "targets": [{"page": 2}]},
    })
    assert healthy.status_code == 202, healthy.text
    job = workbench_jobs.read_job(wb_subject.subject_id, healthy.json()["job"]["job_id"])
    assert job["status"] == "completed", job
    from deeptutor.subjects import material_reader
    projection = material_reader.source_blocks(wb_subject.subject_id, row["material_id"])
    page_two = next(block for block in projection["blocks"] if block.get("page") == 2)
    assert "OCR HEALTHY PAGE TWO" in page_two["text"]

    outside = wb_client.post(base, json={
        "request_id": str(uuid.uuid4()),
        "expected_material_revision": row["revision"],
        "selection": {"mode": "selected", "targets": [{"page": 24}]},
    })
    assert outside.status_code == 400
    payload = outside.json()
    assert "2 页" in payload["error"]["message"] and "24" in payload["error"]["message"]


def test_new_selected_selection_allows_page_missing_from_old_quality_table(
    wb_client, wb_subject, no_worker, tmp_path: Path, monkeypatch
):
    source = _pdf_two_pages(tmp_path)
    row = _upload(wb_client, wb_subject, source)
    cache_dir = _fake_parse_cache(source)
    quality_path = cache_dir / "pages_page_quality.json"
    payload = json.loads(quality_path.read_text(encoding="utf-8"))
    payload["pages"] = [payload["pages"][0]]
    quality_path.write_text(json.dumps(payload), encoding="utf-8")
    async def fake_ocr(path, *, source_file, max_tokens):
        return source_ocr.OcrResult("complete", "OCR MISSING QUALITY ROW", "", "complete")
    monkeypatch.setattr(source_ocr, "transcribe_image", fake_ocr)
    response = wb_client.post(
        f"/api/v1/subjects/{wb_subject.subject_id}/materials/{row['material_id']}/pages/reprocess",
        json={
            "request_id": str(uuid.uuid4()),
            "expected_material_revision": row["revision"],
            "selection": {"mode": "selected", "targets": [{"page": 2}]},
        },
    )
    assert response.status_code == 202, response.text
    job = workbench_jobs.read_job(wb_subject.subject_id, response.json()["job"]["job_id"])
    assert job["status"] == "completed", job


def test_mixed_legacy_pages_and_selection_returns_readable_conflict(
    wb_client, wb_subject, no_worker, tmp_path: Path
):
    source = _pdf_two_pages(tmp_path)
    row = _upload(wb_client, wb_subject, source)
    _fake_parse_cache(source)
    response = wb_client.post(
        f"/api/v1/subjects/{wb_subject.subject_id}/materials/{row['material_id']}/pages/reprocess",
        json={
            "request_id": str(uuid.uuid4()),
            "expected_material_revision": row["revision"],
            "pages": [1],
            "selection": {"mode": "selected", "targets": [{"page": 1}]},
        },
    )
    assert response.status_code == 400
    payload = response.json()
    assert payload["error"]["code"] == "workbench_invalid_input"
    assert "不能同时" in payload["error"]["message"]
