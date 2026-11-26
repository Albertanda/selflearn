"""SD06-A: upload is prepare-only until an explicit manual build."""

from __future__ import annotations

import time

from fastapi import BackgroundTasks
import pymupdf

from deeptutor.subjects import material_catalog, workbench_jobs
from tests.subject_workbench.test_sd06_review import embeddings as embeddings
from tests.subject_workbench.test_source_preparation import _upload


def _pdf() -> bytes:
    doc = pymupdf.open()
    for n in (1, 2, 3):
        page = doc.new_page()
        page.insert_text((72, 72), f"SD06 prepare page {n}")
    data = doc.tobytes()
    doc.close()
    return data


def _wait(subject_id, job_id):
    for _ in range(200):
        job = workbench_jobs.read_job(subject_id, job_id)
        if job["status"] in {"completed", "failed", "cancelled", "interrupted"}:
            return job
        time.sleep(0.05)
    return workbench_jobs.read_job(subject_id, job_id)


def test_upload_creates_prepare_job_without_retrieval_or_study_job(wb_client, wb_subject, tmp_path):
    row = _upload(wb_client, wb_subject, "prepare.pdf", _pdf(), "application/pdf", "textbook")
    jobs_before = workbench_jobs.list_job_records(wb_subject.subject_id)
    job = next(row for row in jobs_before if row.get("kind") == "document_prepare")
    assert job["kind"] == "document_prepare", job
    assert job["status"] == "completed", job
    assert job["metadata"]["intent"] == "prepare_only"
    assert job["metadata"]["index_state"] in {"not_built", "needs_update"}
    jobs = workbench_jobs.list_job_records(wb_subject.subject_id)
    assert not any(row.get("kind") in {"retrieval_index", "study_index"} for row in jobs), jobs
    record, _catalog, _legacy = material_catalog.find_material(
        wb_subject.subject_id, row["material_id"]
    )
    assert record.get("index_state") in {"not_indexed", "stale"}, record
    preview = wb_client.get(
        f"/api/v1/subjects/{wb_subject.subject_id}/materials/{row['material_id']}/text-preview?limit=10"
    )
    assert preview.status_code == 200, preview.text
    assert "SD06 prepare page 1" in preview.text
    pipeline = wb_client.get(
        f"/api/v1/subjects/{wb_subject.subject_id}/pipelines/{job['metadata']['pipeline_run_id']}"
    )
    assert pipeline.status_code == 200, pipeline.text
    stages = {stage["stage"]: stage for stage in pipeline.json()["pipeline"]["stages"]}
    assert stages["retrieval_index"]["status"] == "skipped"
    assert stages["retrieval_index"]["reason"] == "manual_build_required"


def test_manual_build_requires_explicit_types_and_creates_children(
    wb_client, wb_subject, tmp_path, embeddings
):
    from deeptutor.subjects import manual_index_build, material_catalog

    row = _upload(wb_client, wb_subject, "build.pdf", _pdf(), "application/pdf", "textbook")
    jobs = workbench_jobs.list_job_records(wb_subject.subject_id)
    prepare_job = next(job for job in jobs if job.get("kind") == "document_prepare")
    _wait(wb_subject.subject_id, prepare_job["job_id"])
    catalog = material_catalog.read_catalog(wb_subject.subject_id)
    tasks = BackgroundTasks()
    result = manual_index_build.create_build(
        wb_subject.subject_id,
        request_id=str(__import__("uuid").uuid4()),
        expected_catalog_revision=catalog["revision"],
        material_ids=[row["material_id"]],
        index_types=["retrieval"],
        background_tasks=tasks,
    )
    __import__("asyncio").run(tasks())
    assert result["build_id"]
    build = workbench_jobs.read_job(wb_subject.subject_id, result["build_id"])
    assert build["metadata"]["index_types"] == ["retrieval"]
    assert build["status"] == "completed"
    assert build["metadata"]["children"].get("retrieval:textbook-kb")
    assert "study" not in build["metadata"]["children"]
    assert not any(
        job.get("kind") == "study_index"
        for job in workbench_jobs.list_job_records(wb_subject.subject_id)
    )
