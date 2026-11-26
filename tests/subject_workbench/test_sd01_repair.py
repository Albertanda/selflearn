"""SD01 boundary regressions for explicit source-page OCR and partial retries."""

import uuid

from deeptutor.subjects import source_ocr, workbench_jobs
from tests.subject_workbench.test_fix2_page_ocr import _fake_parse_cache, _pdf_two_pages, _upload


def test_manual_selection_checks_original_and_requires_unambiguous_base(
    wb_client, wb_subject, no_worker, tmp_path, monkeypatch
):
    from deeptutor.subjects import material_reader, source_preparation

    source = _pdf_two_pages(tmp_path)
    row = _upload(wb_client, wb_subject, source)
    _fake_parse_cache(source)
    base = f"/api/v1/subjects/{wb_subject.subject_id}"
    endpoint = f"{base}/materials/{row['material_id']}/pages/reprocess"

    def select(pages):
        return wb_client.post(endpoint, json={
            "request_id": str(uuid.uuid4()), "expected_material_revision": row["revision"],
            "selection": {"mode": "selected", "targets": [{"page": page} for page in pages]},
        })

    for pages in ([0], [-1], [False], [1, 1], [3]):
        assert select(pages).status_code == 400
    projection = material_reader.source_blocks(wb_subject.subject_id, row["material_id"])
    for status in ("ambiguous", "error", "unavailable"):
        monkeypatch.setattr(material_reader, "source_blocks", lambda *args, status=status: {**projection, "status": status})
        assert select([1]).status_code == 409
    monkeypatch.setattr(material_reader, "source_blocks", lambda *args: projection)

    def damaged(path):
        raise ValueError("damaged document")

    monkeypatch.setattr(source_preparation, "_pdf_page_count", damaged)
    rejected = select([1])
    assert rejected.status_code == 400
    assert "原件" in rejected.json()["error"]["message"]
    assert not wb_client.get(f"{base}/jobs?kind=page_reprocess").json()["items"]


def test_manual_page_with_empty_quality_table_can_resume_without_resending_success(
    wb_client, wb_subject, no_worker, tmp_path, monkeypatch
):
    from deeptutor.subjects import material_reader, repair_plan

    source = _pdf_two_pages(tmp_path)
    row = _upload(wb_client, wb_subject, source)
    _fake_parse_cache(source)
    original = material_reader.source_blocks
    monkeypatch.setattr(material_reader, "source_blocks", lambda *args: {**original(*args), "quality_pages": []})
    sent = []

    async def ocr(path, *, source_file, max_tokens):
        sent.append(source_file)
        return source_ocr.OcrResult("complete", "LEGIBLE TEXT", "", "complete")

    monkeypatch.setattr(source_ocr, "transcribe_image", ocr)
    endpoint = f"/api/v1/subjects/{wb_subject.subject_id}/materials/{row['material_id']}/pages/reprocess"
    budget = repair_plan.default_budget(1, model_output_limit=4096)
    budget["max_wire_calls"] = 1

    def post(selection):
        response = wb_client.post(endpoint, json={
            "request_id": str(uuid.uuid4()), "expected_material_revision": row["revision"],
            "selection": selection, "force": True, "budget": budget,
        })
        assert response.status_code == 202, response.text
        return workbench_jobs.read_job(wb_subject.subject_id, response.json()["job"]["job_id"])

    paused = post({"mode": "selected", "targets": [{"page": 1}, {"page": 2}]})
    assert paused["phase"] == "completed_partial"
    done = post({"mode": "failed", "prior_job_id": paused["job_id"]})
    assert done["phase"] == "completed"
    assert len(sent) == 2 and "page 1" in sent[0] and "page 2" in sent[1]
