"""SL-02-04: guarded first publication, partial text and generation binding."""

from __future__ import annotations

import asyncio
from contextlib import contextmanager
import json
from pathlib import Path
import uuid

from fastapi import FastAPI
from fastapi.testclient import TestClient
import pymupdf
import pytest

from deeptutor.api.utils.task_id_manager import TaskIDManager
from deeptutor.services.parsing import cache
from deeptutor.subjects import (
    material_catalog,
    material_manifest,
    material_reader,
    material_text,
    uploads,
    workbench_indexing,
    workbench_jobs,
)
from deeptutor.subjects.learning import initial_publication, pipeline_runs
from deeptutor.subjects.learning.generations import GenerationPublisher
from tests.phase1 import helpers


@contextmanager
def _client():
    from deeptutor.api.routers import subject_workbench, subjects

    app = FastAPI()
    app.include_router(subjects.router, prefix="/api/v1/subjects")
    app.include_router(subject_workbench.router, prefix="/api/v1/subjects")
    with TestClient(app, raise_server_exceptions=False) as client:
        yield client


@pytest.fixture(autouse=True)
def _reset_uploads():
    uploads.reset_registry_for_tests()
    yield
    uploads.reset_registry_for_tests()


@pytest.fixture
def runtime(tmp_path: Path):
    with helpers.isolated_runtime(tmp_path) as root:
        yield root


@pytest.fixture
def subject(runtime: Path):
    return helpers.make_subject(runtime, "SL02发布科目")


@pytest.fixture
def client(runtime: Path):
    with _client() as value:
        yield value


@pytest.fixture
def no_worker(monkeypatch):
    calls: list[tuple[str, str]] = []

    def record(_tasks, subject_id: str, job_id: str) -> None:
        calls.append((subject_id, job_id))

    monkeypatch.setattr(
        "deeptutor.subjects.material_mutations._schedule_worker", record
    )
    return calls


def _upload(client, subject, *, body: bytes = b"first publication text\n", name="pub.txt"):
    revision = client.get(f"/api/v1/subjects/{subject.subject_id}").json()["revision"]
    response = client.post(
        f"/api/v1/subjects/{subject.subject_id}/materials/upload",
        files=[("files", (name, body, "text/plain"))],
        data={
            "kind": "textbook",
            "request_id": str(uuid.uuid4()),
            "expected_revision": revision,
        },
    )
    assert response.status_code == 202, response.text
    return response.json()


def _success_runner(monkeypatch):
    async def runner(subject_id: str, kb_name: str, task_id: str) -> None:
        from deeptutor.knowledge.manager import KnowledgeBaseManager

        KnowledgeBaseManager(base_dir=str(uploads.kb_base_path(subject_id))).update_kb_status(
            name=kb_name,
            status="ready",
            progress={"stage": "completed", "message": "ok", "percent": 100, "task_id": task_id},
        )
        TaskIDManager.get_instance().update_task_status(task_id, "completed")
        root = uploads.kb_paths(subject_id, kb_name, create=False)[0] / "version-1"
        root.mkdir(exist_ok=True)
        for name, value in {
            "docstore.json": {"docstore/data": {"node": {"__data__": {"text": "fixture"}}}},
            "index_store.json": {"index_store/data": {"index": {"type": "vector_store"}}},
            "default__vector_store.json": {"embedding_dict": {"node": [0.1, 0.2]}},
        }.items():
            (root / name).write_text(json.dumps(value), encoding="utf-8")

    monkeypatch.setattr(workbench_indexing, "_run_index", runner)


def _record(subject_id: str, material_id: str):
    return material_catalog.find_material(subject_id, material_id)[0]


def _pdf(path: Path, pages: int = 3) -> Path:
    document = pymupdf.open()
    for index in range(pages):
        page = document.new_page()
        page.insert_text((72, 72), f"source page {index + 1}")
    document.save(path)
    document.close()
    return path


def _fake_parse_cache(subject_id: str, material_id: str) -> None:
    record = _record(subject_id, material_id)
    source = material_reader.resolve_material_file(subject_id, record)
    source_hash = cache.source_hash_from_path(source)
    from deeptutor.subjects import store

    root = store.current_subject_paths().get_parse_cache_root()
    signature = "fixture-initial-publication"
    directory = cache.reserve(root, source_hash, signature)
    blocks = [
        {"type": "text", "text": "GOOD PAGE ONE", "page_idx": 0},
        {"type": "text", "text": "BAD " + "\ufffd" * 4 + " " + "x" * 100, "page_idx": 1},
        {"type": "text", "text": "GOOD PAGE THREE", "page_idx": 2},
    ]
    (directory / "fixture_content_list.json").write_text(
        json.dumps(blocks, ensure_ascii=False), encoding="utf-8"
    )
    (directory / "fixture.md").write_text("GOOD PAGE ONE\nBAD\nGOOD PAGE THREE", encoding="utf-8")
    cache.write_manifest(
        directory,
        {
            "engine": "fixture",
            "signature": signature,
            "source_hash": source_hash,
            "source_name": source.name,
        },
    )


def _pipeline(client, subject, run_id):
    return client.get(
        f"/api/v1/subjects/{subject.subject_id}/pipelines/{run_id}"
    ).json()["pipeline"]


def test_worker_publishes_first_explicit_text_and_binds_generation(
    client, subject, no_worker, monkeypatch
):
    body = _upload(client, subject)
    material_id = body["materials"][0]["material_id"]
    _success_runner(monkeypatch)
    asyncio.run(
        workbench_indexing.run_index_job(subject.subject_id, body["job"]["job_id"])
    )
    assert workbench_jobs.read_job(
        subject.subject_id, body["job"]["job_id"]
    )["status"] == "completed"
    pipeline = _pipeline(client, subject, body["pipeline"]["run_id"])
    assert pipeline["status"] == "completed", pipeline
    assert next(
        row for row in pipeline["stages"] if row["stage"] == "publish"
    )["status"] == "completed"
    effective = material_text.resolve_material_text(subject.subject_id, material_id)
    assert effective["text_revision"].startswith("txtrev_")
    assert effective["user_edited"] is False
    assert effective["blocks"]
    publication = client.get(
        f"/api/v1/subjects/{subject.subject_id}/materials/{material_id}/publication"
    ).json()["publication"]
    assert publication["auto_published"] is True
    assert publication["text_revision"] == effective["text_revision"]
    assert publication["generation_id"] == pipeline["snapshot"]["generation_id"]

    kb_dir = uploads.kb_paths(subject.subject_id, "textbook-kb", create=False)[0]
    state = material_manifest.load_index_state(
        kb_dir, subject_id=subject.subject_id, kb_name="textbook-kb"
    )
    assert state is None, 'Preparing a document must not publish an index generation'
    from tests.subject_workbench.sd06_helpers import queue_retrieval
    explicit = queue_retrieval(subject.subject_id, body)
    asyncio.run(workbench_indexing.run_index_job(subject.subject_id, explicit['job']['job_id']))
    state = material_manifest.load_index_state(kb_dir, subject_id=subject.subject_id, kb_name='textbook-kb')
    assert state['text_revisions'][material_id] == effective['text_revision']
    preview = client.get(
        f"/api/v1/subjects/{subject.subject_id}/materials/{material_id}/text-preview"
    )
    assert preview.status_code == 200, preview.text
    assert "first publication text" in json.dumps(preview.json(), ensure_ascii=False)


def test_partial_pdf_publishes_only_eligible_pages_and_records_omission(
    client, subject, no_worker, tmp_path: Path
):
    pdf = _pdf(tmp_path / "partial.pdf")
    revision = client.get(f"/api/v1/subjects/{subject.subject_id}").json()["revision"]
    response = client.post(
        f"/api/v1/subjects/{subject.subject_id}/materials/upload",
        files=[("files", ("partial.pdf", pdf.read_bytes(), "application/pdf"))],
        data={
            "kind": "textbook",
            "request_id": str(uuid.uuid4()),
            "expected_revision": revision,
        },
    )
    assert response.status_code == 202, response.text
    body = response.json()
    material_id = body["materials"][0]["material_id"]
    _fake_parse_cache(subject.subject_id, material_id)
    projection = material_reader.source_blocks(subject.subject_id, material_id)
    assert projection["status"] == "available"
    assert {row.get("page") for row in projection["blocks"]} == {1, 2, 3}

    result = initial_publication.publish_after_preparation(
        subject.subject_id,
        [material_id],
        job_id=body["job"]["job_id"],
        auto_publish=True,
    )
    assert result["status"] == "published", result
    assert result["adopted"] is True
    effective = material_text.resolve_material_text(subject.subject_id, material_id)
    pages = {row.get("page") for row in effective["blocks"]}
    assert pages == {1, 3}
    assert all("BAD" not in str(row.get("text")) for row in effective["blocks"])
    publication = initial_publication.read_publication(subject.subject_id, material_id)
    assert publication is not None
    assert publication["eligible_units"] == [
        f"{material_id}|page:1",
        f"{material_id}|page:3",
    ]
    assert publication["omitted_units"][0]["unit_id"] == f"{material_id}|page:2"
    assert publication["omitted_units"][0]["code"] == "replacement_characters"
    generation_artifact = initial_publication.read_generation_artifact(subject.subject_id)
    assert set(generation_artifact["generation"]["eligible_units"]) == {
        f"{material_id}|page:1",
        f"{material_id}|page:3",
    }
    assert f"{material_id}|page:2|replacement_characters" in generation_artifact[
        "generation"
    ]["omitted_units"]


def test_existing_manual_text_is_preserved_and_new_parse_is_candidate(
    client, subject, no_worker
):
    body = _upload(client, subject, body=b"original automatic\n")
    material_id = body["materials"][0]["material_id"]
    job = body["job"]
    canceled = client.post(
        f"/api/v1/subjects/{subject.subject_id}/jobs/{job['job_id']}/cancel",
        json={"request_id": str(uuid.uuid4()), "expected_revision": job["revision"]},
    )
    assert canceled.status_code == 202, canceled.text
    effective = material_text.resolve_material_text(subject.subject_id, material_id)
    record = _record(subject.subject_id, material_id)
    blocks = [
        {"id": row["id"], "text": row["text"], "source_block_id": row.get("source_block_id")}
        for row in effective["blocks"]
    ]
    blocks[0]["text"] = "USER MANUAL KEEP"
    saved = material_text.save_material_text(
        subject.subject_id,
        material_id,
        request_id=str(uuid.uuid4()),
        expected_text_revision=effective["text_revision"],
        expected_material_revision=str(record["revision"]),
        base_signature=effective["effective_text_signature"],
        blocks=blocks,
    )
    assert saved["user_edited"] is True
    before = material_text.resolve_material_text(subject.subject_id, material_id)
    result = initial_publication.publish_after_preparation(
        subject.subject_id,
        [material_id],
        job_id=job["job_id"],
        auto_publish=True,
    )
    assert result["status"] == "awaiting_review", result
    assert result["adopted"] is False
    after = material_text.resolve_material_text(subject.subject_id, material_id)
    assert after["text_revision"] == before["text_revision"]
    assert after["user_edited"] is True
    assert after["blocks"][0]["text"] == "USER MANUAL KEEP"
    publication = initial_publication.read_publication(subject.subject_id, material_id)
    assert publication["candidate_only"] is True
    assert publication["reason"] == "manual_preserved"


def test_generation_failure_keeps_adopted_text_and_reports_update_failure(
    client, subject, no_worker, monkeypatch
):
    body = _upload(client, subject)
    material_id = body["materials"][0]["material_id"]

    def fail_stage(*_args, **_kwargs):
        raise RuntimeError("synthetic generation stage failure")

    monkeypatch.setattr(GenerationPublisher, "stage", fail_stage)
    result = initial_publication.publish_after_preparation(
        subject.subject_id,
        [material_id],
        job_id=body["job"]["job_id"],
        auto_publish=True,
    )
    assert result["status"] == "failed"
    assert result["adopted"] is True
    assert result["update_status"] == "failed"
    effective = material_text.resolve_material_text(subject.subject_id, material_id)
    assert effective["text_revision"].startswith("txtrev_")
    assert effective["blocks"]


def test_delete_race_cannot_revive_material_and_manual_is_not_overwritten(
    client, subject, no_worker
):
    body = _upload(client, subject, body=b"deleted race\n")
    material_id = body["materials"][0]["material_id"]
    record = _record(subject.subject_id, material_id)
    job = body["job"]
    canceled = client.post(
        f"/api/v1/subjects/{subject.subject_id}/jobs/{job['job_id']}/cancel",
        json={"request_id": str(uuid.uuid4()), "expected_revision": job["revision"]},
    )
    assert canceled.status_code == 202, canceled.text
    stored = workbench_jobs.read_job(subject.subject_id, job["job_id"])
    kb_dir = uploads.kb_paths(subject.subject_id, "textbook-kb", create=False)[0]
    uploads.clear_reservation(kb_dir, task_id=str(stored.get("task_id") or ""))
    deleted = client.request(
        "DELETE",
        f"/api/v1/subjects/{subject.subject_id}/materials/{material_id}",
        json={
            "request_id": str(uuid.uuid4()),
            "expected_revision": body["catalog_revision"],
            "expected_material_revision": str(record["revision"]),
        },
    )
    assert deleted.status_code == 200, deleted.text
    result = initial_publication.publish_after_preparation(
        subject.subject_id,
        [material_id],
        job_id=body["job"]["job_id"],
        auto_publish=True,
    )
    assert result["status"] == "failed"
    assert result["adopted"] is False
    state = material_text.read_state(subject.subject_id)
    assert material_id not in state["materials"]


def test_cancelled_publication_writes_no_text(client, subject, no_worker):
    body = _upload(client, subject)
    material_id = body["materials"][0]["material_id"]
    result = initial_publication.publish_after_preparation(
        subject.subject_id,
        [material_id],
        job_id=body["job"]["job_id"],
        auto_publish=True,
        cancel=lambda: True,
    )
    assert result["status"] == "awaiting_review"
    assert result["adopted"] is False
    assert material_text.read_state(subject.subject_id)["materials"].get(material_id) is None
    assert initial_publication.read_publication(subject.subject_id, material_id) is None
