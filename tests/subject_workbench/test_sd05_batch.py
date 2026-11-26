"""SD05-A/B: subject batch summary, marks and shared-budget worker."""

from __future__ import annotations

import asyncio
from pathlib import Path
import uuid

import pymupdf
import pytest

from deeptutor.subjects import (
    document_batch_repair,
    document_repair_marks,
    material_pages,
    material_text,
    source_ocr,
    source_preparation,
    workbench_jobs,
)
from deeptutor.subjects.learning import budget_ledger
from tests.subject_workbench.test_source_preparation import _upload


def _pdf(path: Path, pages: int, *, bad_pages: set[int] | None = None) -> bytes:
    bad = bad_pages or set()
    document = pymupdf.open()
    for number in range(1, pages + 1):
        page = document.new_page()
        text = f"SD05 page {number} normal" if number not in bad else f"SD05 page {number} \ue000 bad"
        page.insert_text((72, 72), text)
    data = document.tobytes()
    document.close()
    return data


def _prepare(wb_client, subject, tmp_path, name="sd05.pdf", pages=2, bad_pages=None):
    body = _pdf(tmp_path / name, pages, bad_pages=bad_pages)
    row = _upload(wb_client, subject, name, body, "application/pdf", "textbook")
    asyncio.run(source_preparation.prepare_materials(
        subject.subject_id, [row["material_id"]], operation="upload"
    ))
    return row


def _mark_pages(subject_id, row, pages):
    projection = material_pages.material_reader.source_blocks(subject_id, row["material_id"])
    for page in pages:
        document_repair_marks.mark_page(
            subject_id, row["material_id"], request_id=str(uuid.uuid4()),
            expected_material_revision=row["revision"], expected_source_sha256=row["sha256"],
            expected_parse_revision=projection.get("parse_revision"),
            locator={"page": page}, action="mark",
        )


@pytest.fixture
def fake_vision(monkeypatch):
    calls = []
    identity = "sd05-local-ocr"

    async def ensure(path, page_idx, **kwargs):
        calls.append(page_idx + 1)
        return {
            "status": "complete", "artifact_sha256": "a" * 64,
            "usage": {"input_tokens": 10, "output_tokens": 5, "usage_source": "reported"},
            "page_idx": page_idx,
        }

    monkeypatch.setattr(source_ocr, "current_ocr_identity", lambda: identity)
    monkeypatch.setattr(source_ocr, "ensure_pdf_page_ocr", ensure)
    return calls


def test_summary_merges_reasons_and_marks_are_read_only(wb_client, wb_subject, tmp_path, fake_vision):
    one = _prepare(wb_client, wb_subject, tmp_path, "a.pdf", 2, {1, 2})
    two = _prepare(wb_client, wb_subject, tmp_path, "b.pdf", 2, {1, 2})
    _mark_pages(wb_subject.subject_id, one, [1, 2])
    _mark_pages(wb_subject.subject_id, two, [1, 2])
    summary = document_batch_repair.summary(wb_subject.subject_id)
    assert summary["target_count"] == 4
    assert {row["material_id"] for row in summary["targets"]} == {one["material_id"], two["material_id"]}
    # A physical page has one target with all reasons, not duplicate entries.
    keys = [(row["material_id"], row["locator"].get("page")) for row in summary["targets"]]
    assert len(keys) == len(set(keys))
    assert all(row["reasons"] for row in summary["targets"])
    before = sorted((p.relative_to(tmp_path), p.stat().st_mtime_ns) for p in tmp_path.rglob("*"))
    again = document_batch_repair.summary(wb_subject.subject_id)
    after = sorted((p.relative_to(tmp_path), p.stat().st_mtime_ns) for p in tmp_path.rglob("*"))
    assert again == summary
    assert before == after
    # An explicit mark on an otherwise normal page becomes a stable target.
    normal = _prepare(wb_client, wb_subject, tmp_path, "c.pdf", 2, set())
    _mark_pages(wb_subject.subject_id, normal, [2])
    marked = document_batch_repair.summary(wb_subject.subject_id)
    marked_row = next(row for row in marked["targets"] if row["material_id"] == normal["material_id"] and row["page"] == 2)
    assert marked_row["marked"] is True
    assert "user_marked_missed" in marked_row["reasons"]


def test_batch_worker_shared_budget_pause_and_resume(wb_client, wb_subject, tmp_path, fake_vision):
    a = _prepare(wb_client, wb_subject, tmp_path, "a.pdf", 2, {1, 2})
    b = _prepare(wb_client, wb_subject, tmp_path, "b.pdf", 2, {1, 2})
    _mark_pages(wb_subject.subject_id, a, [1, 2])
    _mark_pages(wb_subject.subject_id, b, [1, 2])
    summary = document_batch_repair.summary(wb_subject.subject_id)
    assert {row["material_id"] for row in summary["targets"]} == {a["material_id"], b["material_id"]}
    budget = {"version": 2, "mode": "limited", "max_wire_calls": 1,
              "max_input_tokens": 10_000, "max_output_tokens": 4_096,
              "max_single_output": 512, "max_concurrency": 1, "deadline_seconds": 3600}
    created = document_batch_repair.create_batch(
        wb_subject.subject_id, request_id=str(uuid.uuid4()),
        expected_summary_version=summary["version"], budget=budget,
    )
    job_id = created["job"]["job_id"]
    asyncio.run(document_batch_repair.run_batch(wb_subject.subject_id, job_id))
    paused = workbench_jobs.read_job(wb_subject.subject_id, job_id)
    assert paused["status"] == "interrupted"
    results = paused["metadata"]["results"]
    assert sum(row["status"] == "succeeded" for row in results) == 1
    assert sum(row["status"] == "unprocessed" for row in results) >= 1
    first_calls = list(fake_vision)
    ledger_before = budget_ledger.BudgetLedger(wb_subject.subject_id, job_id).summary()
    assert ledger_before["wire_calls"] == 1
    resumed = document_batch_repair.resume_batch(
        wb_subject.subject_id, job_id, request_id=str(uuid.uuid4()),
        budget={**budget, "max_wire_calls": 4, "deadline_seconds": 3600},
    )
    new_id = resumed["job"]["job_id"]
    asyncio.run(document_batch_repair.run_batch(wb_subject.subject_id, new_id))
    final = workbench_jobs.read_job(wb_subject.subject_id, new_id)
    assert final["status"] == "completed"
    final_rows = final["metadata"]["results"]
    assert sum(row["status"] == "succeeded" for row in final_rows) == 4
    assert len(fake_vision) == len(first_calls) + 3
    assert sum(row["status"] == "succeeded" for row in paused["metadata"]["results"]) == 1


def test_api_summary_mark_start_and_resume_use_normal_routes(wb_client, wb_subject, tmp_path, fake_vision):
    a = _prepare(wb_client, wb_subject, tmp_path, "api-a.pdf", 2, {1, 2})
    b = _prepare(wb_client, wb_subject, tmp_path, "api-b.pdf", 2, {1, 2})
    projection = material_pages.material_reader.source_blocks(wb_subject.subject_id, a["material_id"])
    for row in (a, b):
        for page in (1, 2):
            response = wb_client.post(
                f"/api/v1/subjects/{wb_subject.subject_id}/document-repair/marks",
                json={
                    "request_id": str(uuid.uuid4()), "material_id": row["material_id"],
                    "expected_material_revision": row["revision"],
                    "expected_source_sha256": row["sha256"],
                    "expected_parse_revision": projection.get("parse_revision"),
                    "locator": {"page": page}, "action": "mark",
                },
            )
            assert response.status_code == 200, response.text
    summary_response = wb_client.get(f"/api/v1/subjects/{wb_subject.subject_id}/document-repair/summary")
    assert summary_response.status_code == 200, summary_response.text
    summary = summary_response.json()
    assert summary["target_count"] >= 4
    budget = {"version": 2, "mode": "limited", "max_wire_calls": 1,
              "max_input_tokens": 10_000, "max_output_tokens": 4_096,
              "max_single_output": 512, "max_concurrency": 1, "deadline_seconds": 3600}
    started = wb_client.post(
        f"/api/v1/subjects/{wb_subject.subject_id}/document-repair",
        json={"request_id": str(uuid.uuid4()), "expected_summary_version": summary["version"], "budget": budget},
    )
    assert started.status_code == 200, started.text
    job_id = started.json()["job"]["job_id"]
    paused = wb_client.get(f"/api/v1/subjects/{wb_subject.subject_id}/document-repair/{job_id}").json()
    assert paused["job"]["status"] == "interrupted"
    resumed = wb_client.post(
        f"/api/v1/subjects/{wb_subject.subject_id}/document-repair/{job_id}/resume",
        json={"request_id": str(uuid.uuid4()), "budget": {**budget, "max_wire_calls": 4}},
    )
    assert resumed.status_code == 200, resumed.text
    final = wb_client.get(f"/api/v1/subjects/{wb_subject.subject_id}/document-repair/{resumed.json()['job']['job_id']}").json()
    assert final["job"]["status"] == "completed"
    assert sum(row["status"] == "succeeded" for row in final["results"]) == 4


def test_emit_sd05_batch_evidence(wb_client, wb_subject, tmp_path, fake_vision):
    import json
    import os

    target = os.environ.get("SL01_EVIDENCE_DIR")
    if not target:
        return
    a = _prepare(wb_client, wb_subject, tmp_path, "ev-a.pdf", 2, {1, 2})
    b = _prepare(wb_client, wb_subject, tmp_path, "ev-b.pdf", 2, {1, 2})
    _mark_pages(wb_subject.subject_id, a, [1, 2])
    _mark_pages(wb_subject.subject_id, b, [1, 2])
    summary_value = document_batch_repair.summary(wb_subject.subject_id)
    budget = {"version": 2, "mode": "limited", "max_wire_calls": 1,
              "max_input_tokens": 10_000, "max_output_tokens": 4_096,
              "max_single_output": 512, "max_concurrency": 1, "deadline_seconds": 3600}
    created = document_batch_repair.create_batch(
        wb_subject.subject_id, request_id=str(uuid.uuid4()),
        expected_summary_version=summary_value["version"], budget=budget,
    )
    first_id = created["job"]["job_id"]
    asyncio.run(document_batch_repair.run_batch(wb_subject.subject_id, first_id))
    paused = workbench_jobs.read_job(wb_subject.subject_id, first_id)
    calls_after_pause = list(fake_vision)
    paused_ledger = budget_ledger.BudgetLedger(wb_subject.subject_id, first_id).summary()
    resumed = document_batch_repair.resume_batch(
        wb_subject.subject_id, first_id, request_id=str(uuid.uuid4()),
        budget={**budget, "max_wire_calls": 4, "deadline_seconds": 3600},
    )
    second_id = resumed["job"]["job_id"]
    asyncio.run(document_batch_repair.run_batch(wb_subject.subject_id, second_id))
    final = workbench_jobs.read_job(wb_subject.subject_id, second_id)
    final_ledger = budget_ledger.BudgetLedger(wb_subject.subject_id, final["metadata"]["budget_ledger_id"]).summary()
    Path(target).mkdir(parents=True, exist_ok=True)
    (Path(target) / "sd05-batch-evidence.json").write_text(json.dumps({
        "summary": {"target_count": summary_value["target_count"], "counts": summary_value["counts"],
                    "files": [{"filename": row["filename"], "unit_count": row["unit_count"],
                               "target_count": row["target_count"], "counts": row["counts"]}
                              for row in summary_value["files"]]},
        "paused": {"job_id": first_id, "status": paused["status"],
                   "results": paused["metadata"]["results"], "budget": paused_ledger,
                   "calls": calls_after_pause},
        "resumed": {"job_id": second_id, "status": final["status"],
                    "results": final["metadata"]["results"], "budget": final_ledger,
                    "calls": fake_vision},
    }, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
