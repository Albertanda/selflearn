"""SL-02-03: durable upload coordination over the existing workbench worker."""

from __future__ import annotations

import asyncio
from contextlib import contextmanager
import json
from pathlib import Path
import uuid

from fastapi import FastAPI
from fastapi.testclient import TestClient
import pytest

from deeptutor.api.utils.task_id_manager import TaskIDManager
from deeptutor.subjects import (
    uploads,
    workbench_indexing,
    workbench_jobs,
)
from deeptutor.subjects.learning import pipeline_runs as runs
from deeptutor.subjects.learning.repository import LearningRepository
from deeptutor.subjects.workbench_errors import WorkbenchCode, WorkbenchError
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
    return helpers.make_subject(runtime, "SL02流水线科目")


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


def _upload(client, subject, *, body: bytes = b"durable pipeline\n", request_id: str | None = None, name: str = "pipeline.txt"):
    revision = client.get(f"/api/v1/subjects/{subject.subject_id}").json()["revision"]
    response = client.post(
        f"/api/v1/subjects/{subject.subject_id}/materials/upload",
        files=[("files", (name, body, "text/plain"))],
        data={
            "kind": "textbook",
            "request_id": request_id or str(uuid.uuid4()),
            "expected_revision": revision,
        },
    )
    return response, revision


def _persist_artifacts(subject_id: str, kb_name: str) -> None:
    root = uploads.kb_paths(subject_id, kb_name, create=False)[0] / "version-1"
    root.mkdir(exist_ok=True)
    for name, value in {
        "docstore.json": {"docstore/data": {"node": {"__data__": {"text": "fixture"}}}},
        "index_store.json": {"index_store/data": {"index": {"type": "vector_store"}}},
        "default__vector_store.json": {"embedding_dict": {"node": [0.1, 0.2]}},
    }.items():
        (root / name).write_text(json.dumps(value), encoding="utf-8")


def _success_runner(monkeypatch):
    from deeptutor.subjects.learning import initial_publication
    if hasattr(initial_publication.publish_after_preparation, '_original'):
        monkeypatch.setattr(initial_publication, 'publish_after_preparation', initial_publication.publish_after_preparation._original)
    calls: list[tuple[str, str, str]] = []

    async def runner(subject_id: str, kb_name: str, task_id: str) -> None:
        calls.append((subject_id, kb_name, task_id))
        from deeptutor.knowledge.manager import KnowledgeBaseManager

        KnowledgeBaseManager(base_dir=str(uploads.kb_base_path(subject_id))).update_kb_status(
            name=kb_name,
            status="ready",
            progress={"stage": "completed", "message": "ok", "percent": 100, "task_id": task_id},
        )
        TaskIDManager.get_instance().update_task_status(task_id, "completed")
        _persist_artifacts(subject_id, kb_name)

    monkeypatch.setattr(workbench_indexing, "_run_index", runner)
    return calls


def _failure_runner(monkeypatch):
    from deeptutor.subjects.learning import initial_publication
    original = initial_publication.publish_after_preparation
    def failure(*args, **kwargs):
        raise RuntimeError('synthetic publication failure with secret /tmp/path')
    failure._original = original
    monkeypatch.setattr('deeptutor.subjects.learning.initial_publication.publish_after_preparation', failure)


def _repo(subject_id: str) -> LearningRepository:
    from deeptutor.services.path_service import get_path_service

    service = get_path_service()
    return LearningRepository.for_path_service(
        service,
        owner_scope=runs.owner_scope_for(service),
        subject_id=subject_id,
    )


def test_upload_persists_pipeline_before_202_and_worker_completes_it(
    client, subject, no_worker, monkeypatch
):
    response, _revision = _upload(client, subject)
    assert response.status_code == 202, response.text
    payload = response.json()
    pipeline = payload["pipeline"]
    assert pipeline is not None
    assert pipeline["revision"].startswith("lrev_")
    assert pipeline["status"] == "queued"
    assert pipeline["progress"] == {"completed": 0, "total": 4}
    assert [row["stage"] for row in pipeline["stages"]] == [
        "document_parse", "quality", "publish", "retrieval_index"
    ]
    assert pipeline["child_job_refs"] == [
        {
            "stage": "retrieval_index",
            "job_id": payload["job"]["job_id"],
            "kind": "document_prepare",
        }
    ]
    material_id = payload["materials"][0]["material_id"]
    assert pipeline["material_ids"] == [material_id]
    assert "/tmp/" not in json.dumps(pipeline)
    assert len(no_worker) == 1

    read = client.get(
        f"/api/v1/subjects/{subject.subject_id}/pipelines/{pipeline['run_id']}"
    )
    assert read.status_code == 200, read.text
    assert read.json()["pipeline"]["run_id"] == pipeline["run_id"]
    by_material = client.get(
        f"/api/v1/subjects/{subject.subject_id}/materials/{material_id}/pipeline"
    )
    assert by_material.status_code == 200, by_material.text
    assert by_material.json()["pipeline"]["run_id"] == pipeline["run_id"]
    assert client.get(
        f"/api/v1/subjects/{subject.subject_id}/materials?limit=10"
    ).json()["items"]
    assert len(no_worker) == 1

    _success_runner(monkeypatch)
    asyncio.run(
        workbench_indexing.run_index_job(
            subject.subject_id, payload["job"]["job_id"]
        )
    )
    completed = client.get(
        f"/api/v1/subjects/{subject.subject_id}/pipelines/{pipeline['run_id']}"
    ).json()["pipeline"]
    assert completed["status"] == "completed", completed
    stages = {row["stage"]: row for row in completed["stages"]}
    assert stages["document_parse"]["status"] == "skipped"
    assert stages["quality"]["status"] == "skipped"
    assert stages["publish"]["status"] == "completed"
    assert stages['retrieval_index']['status'] == 'skipped'
    assert stages['retrieval_index']['reason'] == 'manual_build_required'
    assert completed["progress"] == {"completed": 4, "total": 4}


def test_upload_replay_returns_one_pipeline_run(client, subject, no_worker):
    request_id = str(uuid.uuid4())
    first, first_revision = _upload(client, subject, request_id=request_id)
    assert first.status_code == 202, first.text
    second = client.post(
        f"/api/v1/subjects/{subject.subject_id}/materials/upload",
        files=[("files", ("pipeline.txt", b"durable pipeline\n", "text/plain"))],
        data={
            "kind": "textbook",
            "request_id": request_id,
            "expected_revision": first_revision,
        },
    )
    assert second.status_code == 202, second.text
    body = second.json()
    assert body["duplicate"] is True
    assert body["job"]["job_id"] == first.json()["job"]["job_id"]
    assert body["pipeline"]["run_id"] == first.json()["pipeline"]["run_id"]
    repository = _repo(subject.subject_id)
    assert len(repository.list("pipeline_runs")) == 1


def test_cancel_marks_pipeline_cancelled(client, subject, no_worker):
    response, _ = _upload(client, subject)
    assert response.status_code == 202, response.text
    body = response.json()
    canceled = client.post(
        f"/api/v1/subjects/{subject.subject_id}/jobs/{body['job']['job_id']}/cancel",
        json={
            "request_id": str(uuid.uuid4()),
            "expected_revision": body["job"]["revision"],
        },
    )
    assert canceled.status_code == 202, canceled.text
    assert canceled.json()["job"]["status"] == "cancelled"
    pipeline = client.get(
        f"/api/v1/subjects/{subject.subject_id}/pipelines/{body['pipeline']['run_id']}"
    ).json()["pipeline"]
    assert pipeline["status"] == "cancelled"


def test_worker_failure_marks_pipeline_failed_with_safe_reason(
    client, subject, no_worker, monkeypatch
):
    response, _ = _upload(client, subject)
    body = response.json()
    _failure_runner(monkeypatch)
    asyncio.run(
        workbench_indexing.run_index_job(
            subject.subject_id, body["job"]["job_id"]
        )
    )
    job = workbench_jobs.read_job(subject.subject_id, body["job"]["job_id"])
    assert job["status"] == "failed"
    pipeline = client.get(
        f"/api/v1/subjects/{subject.subject_id}/pipelines/{body['pipeline']['run_id']}"
    ).json()["pipeline"]
    assert pipeline["status"] == "failed", pipeline
    failed = [row for row in pipeline["stages"] if row["status"] == "failed"]
    assert failed
    assert all("synthetic provider" not in str(row.get("reason")) for row in failed)
    assert all("/tmp/path" not in json.dumps(row) for row in pipeline["stages"])


def test_recovery_reflects_missing_and_interrupted_child_jobs(
    client, subject, runtime, no_worker
):
    response, _ = _upload(client, subject)
    body = response.json()
    workbench_jobs.job_path(subject.subject_id, body["job"]["job_id"]).unlink()
    runs.recover_for_subject(subject.subject_id)
    pipeline = client.get(
        f"/api/v1/subjects/{subject.subject_id}/pipelines/{body['pipeline']['run_id']}"
    ).json()["pipeline"]
    assert pipeline["status"] == "failed"
    assert next(
        row for row in pipeline["stages"] if row["stage"] == "retrieval_index"
    )["reason"] == "child_job_missing"

    second_subject = helpers.make_subject(runtime, "SL02恢复科目B")
    second, _ = _upload(client, second_subject, body=b"second pipeline\n", name="second.txt")
    second_body = second.json()
    workbench_jobs.update_job(
        second_subject.subject_id,
        second_body["job"]["job_id"],
        mutate=lambda record: {
            **record,
            "status": "interrupted",
            "phase": "interrupted",
            "error": {
                "code": "workbench_dependency_unavailable",
                "message": "interrupted",
                "retryable": True,
            },
        },
    )
    runs.recover_for_subject(second_subject.subject_id)
    interrupted = client.get(
        f"/api/v1/subjects/{second_subject.subject_id}/pipelines/{second_body['pipeline']['run_id']}"
    ).json()["pipeline"]
    assert interrupted["status"] == "failed"


def test_child_enqueue_failure_leaves_no_material_or_fake_202(
    client, subject, no_worker, monkeypatch
):
    original_queue = workbench_indexing.queue_job

    def fail(*_args, **_kwargs):
        raise WorkbenchError(WorkbenchCode.STORAGE_ERROR, detail="synthetic enqueue failure")

    monkeypatch.setattr(workbench_indexing, "queue_job", fail)
    failed, _ = _upload(client, subject)
    assert failed.status_code >= 500
    items = client.get(
        f"/api/v1/subjects/{subject.subject_id}/materials?limit=10"
    ).json()["items"]
    assert [row for row in items if row["kind"] == "textbook"] == []
    assert _repo(subject.subject_id).list("pipeline_runs") == []

    monkeypatch.setattr(workbench_indexing, "queue_job", original_queue)
    retried, _ = _upload(client, subject)
    assert retried.status_code == 202, retried.text
    assert retried.json()["pipeline"]["status"] == "queued"


def test_pipeline_projection_failure_after_commit_is_recoverable_by_replay(
    client, subject, no_worker, monkeypatch
):
    original = runs.create_for_upload
    calls = {"count": 0}

    def flaky(*args, **kwargs):
        calls["count"] += 1
        if calls["count"] == 1:
            raise RuntimeError("synthetic projection write failure")
        return original(*args, **kwargs)

    monkeypatch.setattr(runs, "create_for_upload", flaky)
    request_id = str(uuid.uuid4())
    failed, failed_revision = _upload(client, subject, request_id=request_id)
    assert failed.status_code >= 500
    items = client.get(
        f"/api/v1/subjects/{subject.subject_id}/materials?limit=10"
    ).json()["items"]
    assert len([row for row in items if row["kind"] == "textbook"]) == 1
    assert _repo(subject.subject_id).list("pipeline_runs") == []

    replay = client.post(
        f"/api/v1/subjects/{subject.subject_id}/materials/upload",
        files=[("files", ("pipeline.txt", b"durable pipeline\n", "text/plain"))],
        data={
            "kind": "textbook",
            "request_id": request_id,
            "expected_revision": failed_revision,
        },
    )
    assert replay.status_code == 202, replay.text
    body = replay.json()
    assert body["duplicate"] is True
    assert body["pipeline"] is not None
    assert body["pipeline"]["status"] == "queued"
    assert len(_repo(subject.subject_id).list("pipeline_runs")) == 1


def test_quality_and_blocked_states_are_visible_on_the_same_run(
    client, subject, no_worker
):
    response, _ = _upload(client, subject)
    body = response.json()
    subject_id = subject.subject_id
    job_id = body["job"]["job_id"]
    run_id = body["pipeline"]["run_id"]

    runs.preparation_finished(
        subject_id,
        job_id,
        [{"state": "partial", "quality": "needs_review"}],
    )
    awaiting = client.get(
        f"/api/v1/subjects/{subject_id}/pipelines/{run_id}"
    ).json()["pipeline"]
    assert awaiting["status"] == "awaiting_review"
    assert next(
        row for row in awaiting["stages"] if row["stage"] == "quality"
    )["status"] == "awaiting_review"

    runs.preparation_finished(
        subject_id,
        job_id,
        [{"state": "unsupported", "quality": "unavailable"}],
    )
    blocked = client.get(
        f"/api/v1/subjects/{subject_id}/pipelines/{run_id}"
    ).json()["pipeline"]
    assert blocked["status"] == "blocked_configuration"
    assert next(
        row for row in blocked["stages"] if row["stage"] == "quality"
    )["reason"] == "source_unsupported"


def test_retry_creates_a_new_child_job_under_the_same_run(
    client, subject, no_worker, monkeypatch
):
    response, _ = _upload(client, subject)
    body = response.json()
    _failure_runner(monkeypatch)
    asyncio.run(
        workbench_indexing.run_index_job(subject.subject_id, body["job"]["job_id"])
    )
    failed_job = workbench_jobs.read_job(subject.subject_id, body["job"]["job_id"])
    assert failed_job["status"] == "failed"

    _success_runner(monkeypatch)
    retried = client.post(
        f"/api/v1/subjects/{subject.subject_id}/jobs/{body['job']['job_id']}/retry",
        json={
            "request_id": str(uuid.uuid4()),
            "expected_revision": failed_job["revision"],
        },
    )
    assert retried.status_code == 202, retried.text
    new_job = retried.json()["job"]
    assert new_job["job_id"] != body["job"]["job_id"]
    assert new_job["status"] == "queued"

    asyncio.run(workbench_indexing.run_index_job(subject.subject_id, new_job["job_id"]))
    pipeline = client.get(
        f"/api/v1/subjects/{subject.subject_id}/pipelines/{body['pipeline']['run_id']}"
    ).json()["pipeline"]
    assert pipeline["status"] == "completed", pipeline
    assert next(
        row for row in pipeline["child_job_refs"] if row["stage"] == "retrieval_index"
    )["job_id"] == new_job["job_id"]


def test_pipeline_status_projection_is_stage_based() -> None:
    def statuses(*values: str) -> str:
        return runs._status_from_stages(
            [{"stage": "x", "status": value} for value in values]
        )

    assert statuses("completed", "skipped") == "completed"
    assert statuses("completed", "awaiting_review") == "awaiting_review"
    assert statuses("completed", "blocked_configuration") == "blocked_configuration"
    assert statuses("completed", "failed") == "failed"
    assert statuses("completed", "queued") == "queued"
    assert statuses("running", "queued") == "running"
