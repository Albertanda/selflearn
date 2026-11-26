"""SUB-R1-04: durable queued/running/completed jobs, retry and recovery."""

from __future__ import annotations

import asyncio
from pathlib import Path
import uuid

import pytest

from deeptutor.api.utils.task_id_manager import TaskIDManager
from deeptutor.subjects import (
    material_catalog,
    material_manifest,
    uploads,
    workbench_indexing,
    workbench_jobs,
)


def _upload(client, subject, *, name="讲义.txt", body=b"index me\n", kind="textbook"):
    revision = client.get(f"/api/v1/subjects/{subject.subject_id}").json()["revision"]
    response = client.post(
        f"/api/v1/subjects/{subject.subject_id}/materials/upload",
        files=[("files", (name, body, "text/plain"))],
        data={"kind": kind, "request_id": str(uuid.uuid4()), "expected_revision": revision},
    )
    assert response.status_code == 202, response.text
    from tests.subject_workbench.sd06_helpers import queue_retrieval
    return queue_retrieval(subject.subject_id, response.json())


def _kb(subject):
    return Path(subject.knowledge_bases) / "textbook-kb"


def _task_complete(task_id: str) -> None:
    manager = TaskIDManager.get_instance()
    manager.update_task_status(task_id, "completed")


def _persist_artifacts(subject_id, kb_name):
    """Minimal on-disk artifacts for state-machine tests; integration tests
    independently build/query the real LlamaIndex pipeline."""
    import json
    root = uploads.kb_paths(subject_id, kb_name, create=False)[0] / 'version-1'
    root.mkdir(exist_ok=True)
    for name, value in {'docstore.json': {'docstore/data': {'node': {'__data__': {'text':'fixture'}}}},
                        'index_store.json': {'index_store/data': {'index': {'type':'vector_store'}}},
                        'default__vector_store.json': {'embedding_dict': {'node': [0.1, 0.2]}}}.items():
        (root / name).write_text(json.dumps(value))


@pytest.fixture
def success_runner(monkeypatch):
    calls: list[tuple[str, str, str]] = []

    async def runner(subject_id: str, kb_name: str, task_id: str) -> None:
        calls.append((subject_id, kb_name, task_id))
        from deeptutor.knowledge.manager import KnowledgeBaseManager

        manager = KnowledgeBaseManager(base_dir=str(uploads.kb_base_path(subject_id)))
        manager.update_kb_status(
            name=kb_name,
            status="ready",
            progress={"stage": "completed", "message": "ok", "percent": 100, "task_id": task_id},
        )
        _task_complete(task_id)
        _persist_artifacts(subject_id, kb_name)

    monkeypatch.setattr(workbench_indexing, "_run_index", runner)
    return calls


def test_upload_returns_durable_queued_job_then_completes_only_after_verification(
    wb_client, wb_subject, no_worker, success_runner
):
    body = _upload(wb_client, wb_subject)
    job = body["job"]
    assert job["status"] == "queued"
    assert job["revision"].startswith("jrev_")
    stored = workbench_jobs.read_job(wb_subject.subject_id, job["job_id"])
    assert stored["status"] == "queued"
    # The response did not lie: no worker has run yet.
    assert material_manifest.load_index_state(
        _kb(wb_subject), subject_id=wb_subject.subject_id, kb_name="textbook-kb"
    ) is None

    asyncio.run(workbench_indexing.run_index_job(wb_subject.subject_id, job["job_id"]))
    completed = workbench_jobs.read_job(wb_subject.subject_id, job["job_id"])
    assert completed["status"] == "completed"
    assert completed["error"] is None
    assert completed["progress"]["processed"] == 1
    state = material_manifest.load_index_state(
        _kb(wb_subject), subject_id=wb_subject.subject_id, kb_name="textbook-kb"
    )
    assert state["status"] == "ready"
    rows, _revision, _legacy = material_catalog.effective_materials(wb_subject.subject_id)
    target = next(row for row in rows if row["material_id"] == body["materials"][0]["material_id"])
    assert target["index_state"] == "indexed"

    # Replaying a completed worker is a no-op, never a second run.
    asyncio.run(workbench_indexing.run_index_job(wb_subject.subject_id, job["job_id"]))
    assert len(success_runner) == 1


def test_incomplete_worker_is_failed_not_completed(wb_client, wb_subject, no_worker, monkeypatch):
    body = _upload(wb_client, wb_subject)
    job = body["job"]
    called = {"n": 0}

    async def no_publication(subject_id: str, kb_name: str, task_id: str) -> None:
        called["n"] += 1
        # Return without marking the task complete or KB ready.

    monkeypatch.setattr(workbench_indexing, "_run_index", no_publication)
    asyncio.run(workbench_indexing.run_index_job(wb_subject.subject_id, job["job_id"]))
    failed = workbench_jobs.read_job(wb_subject.subject_id, job["job_id"])
    assert called["n"] == 1
    assert failed["status"] == "failed"
    assert failed["error"]["code"].startswith("workbench_")
    assert len(failed["error"]["code"]) <= 80
    # No absolute path/upstream body is exposed.
    assert "/home/" not in str(failed["error"])


def test_retry_creates_new_attempt_and_recovers_after_embedding_failure(
    wb_client, wb_subject, no_worker, monkeypatch
):
    body = _upload(wb_client, wb_subject)
    first = body["job"]

    async def fail(subject_id: str, kb_name: str, task_id: str) -> None:
        return None

    monkeypatch.setattr(workbench_indexing, "_run_index", fail)
    asyncio.run(workbench_indexing.run_index_job(wb_subject.subject_id, first["job_id"]))
    failed = workbench_jobs.read_job(wb_subject.subject_id, first["job_id"])
    assert failed["status"] == "failed"

    async def succeed(subject_id: str, kb_name: str, task_id: str) -> None:
        from deeptutor.knowledge.manager import KnowledgeBaseManager

        KnowledgeBaseManager(base_dir=str(uploads.kb_base_path(subject_id))).update_kb_status(
            name=kb_name, status="ready", progress={"stage": "completed", "task_id": task_id}
        )
        _task_complete(task_id)
        _persist_artifacts(subject_id, kb_name)

    monkeypatch.setattr(workbench_indexing, "_run_index", succeed)
    response = wb_client.post(
        f"/api/v1/subjects/{wb_subject.subject_id}/jobs/{first['job_id']}/retry",
        json={"request_id": str(uuid.uuid4()), "expected_revision": failed["revision"]},
    )
    assert response.status_code == 202, response.text
    new_job = response.json()["job"]
    assert new_job["job_id"] != first["job_id"]
    assert new_job["attempt"] == 2
    # The no-worker fixture suppressed the scheduled background call; run the
    # real worker explicitly to prove attempt 2 actually recovers retrieval.
    asyncio.run(workbench_indexing.run_index_job(wb_subject.subject_id, new_job["job_id"]))
    stored = workbench_jobs.read_job(wb_subject.subject_id, new_job["job_id"])
    assert stored["status"] == "completed"


def test_cancel_queued_job_is_terminal_and_releases_reservation(wb_client, wb_subject, no_worker):
    body = _upload(wb_client, wb_subject)
    job = body["job"]
    response = wb_client.post(
        f"/api/v1/subjects/{wb_subject.subject_id}/jobs/{job['job_id']}/cancel",
        json={"request_id": str(uuid.uuid4()), "expected_revision": job["revision"]},
    )
    assert response.status_code == 202, response.text
    cancelled = response.json()["job"]
    assert cancelled["status"] == "cancelled"
    assert cancelled["can_retry"] is True
    # The queued worker, when it finally runs, only releases our reservation.
    asyncio.run(workbench_indexing.run_index_job(wb_subject.subject_id, job["job_id"]))
    assert uploads.reservation_for(_kb(wb_subject)) is None


def test_startup_recovery_marks_running_and_queued_interrupted(wb_client, wb_subject, no_worker):
    body = _upload(wb_client, wb_subject)
    job = body["job"]
    # Simulate a worker that had started before the process died.
    workbench_jobs.claim_job(wb_subject.subject_id, job["job_id"])
    # An actual live worker must survive another process's startup. Simulate
    # a dead process identity rather than claiming in this still-live process.
    workbench_jobs.update_job(wb_subject.subject_id, job["job_id"],
                             mutate=lambda row: {**row, "worker": {"pid": 99999999}})
    recovered = workbench_jobs.recover_interrupted_jobs(wb_subject.subject_id)
    assert job["job_id"] in recovered
    stored = workbench_jobs.read_job(wb_subject.subject_id, job["job_id"])
    assert stored["status"] == "interrupted"
    assert stored["error"]["retryable"] is True
    # GET/recovery did not rerun the index or spend a model call.
    assert material_manifest.load_index_state(
        _kb(wb_subject), subject_id=wb_subject.subject_id, kb_name="textbook-kb"
    ) is None


def test_job_listing_and_revision_conflict(wb_client, wb_subject, no_worker):
    body = _upload(wb_client, wb_subject)
    job = body["job"]
    listing = wb_client.get(f"/api/v1/subjects/{wb_subject.subject_id}/jobs?kind=retrieval_index")
    assert listing.status_code == 200
    assert listing.json()["items"][0]["job_id"] == job["job_id"]
    response = wb_client.post(
        f"/api/v1/subjects/{wb_subject.subject_id}/jobs/{job['job_id']}/cancel",
        json={"request_id": str(uuid.uuid4()), "expected_revision": "jrev_wrong"},
    )
    assert response.status_code == 409
    assert response.json()["error"]["code"] == "workbench_revision_conflict"


def test_llamaindex_unknown_embedding_dimension_is_pending_but_other_engines_stay_strict(
    monkeypatch,
):
    from deeptutor.services.rag import preflight

    monkeypatch.setattr(preflight, "_active_embedding", lambda: ("stub-embedding", 0))
    monkeypatch.setattr(preflight, "_active_chat_model", lambda: ("chat", "stub"))
    index = preflight._llamaindex_preflight()
    embedding = next(c for c in index["checks"] if c["key"] == "embedding")
    assert embedding["ok"] is True
    assert "待探测" in embedding["detail"]
    graph = preflight._graphrag_preflight()
    graph_embedding = next(c for c in graph["checks"] if c["key"] == "embedding")
    assert graph_embedding["ok"] is False


def test_cancel_waits_for_worker_and_late_success_cannot_publish(
    wb_client, wb_subject, no_worker, monkeypatch
):
    import threading

    body = _upload(wb_client, wb_subject)
    job = body["job"]
    started = threading.Event()
    release = threading.Event()

    async def slow_success(subject_id: str, kb_name: str, task_id: str) -> None:
        started.set()
        await asyncio.to_thread(release.wait, 5)
        from deeptutor.knowledge.manager import KnowledgeBaseManager

        KnowledgeBaseManager(base_dir=str(uploads.kb_base_path(subject_id))).update_kb_status(
            name=kb_name, status="ready", progress={"stage": "completed", "task_id": task_id}
        )
        _task_complete(task_id)

    monkeypatch.setattr(workbench_indexing, "_run_index", slow_success)

    async def scenario() -> None:
        worker = asyncio.create_task(
            workbench_indexing.run_index_job(wb_subject.subject_id, job["job_id"])
        )
        assert await asyncio.to_thread(started.wait, 5)
        running = workbench_jobs.read_job(wb_subject.subject_id, job["job_id"])
        assert running["status"] == "running"
        workbench_jobs.request_cancel(
            wb_subject.subject_id, job["job_id"], expected_revision=running["revision"]
        )
        workbench_indexing.cancel_event_for_tests(wb_subject.subject_id, job["job_id"]).set()
        release.set()
        await worker

    asyncio.run(scenario())
    cancelled = workbench_jobs.read_job(wb_subject.subject_id, job["job_id"])
    assert cancelled["status"] == "cancelled"
    assert cancelled["cancel_requested"] is True
    # Even though the worker finished its call, the late success was not left
    # as the current retrievable index.
    state = material_manifest.load_index_state(
        _kb(wb_subject), subject_id=wb_subject.subject_id, kb_name="textbook-kb"
    )
    assert state["status"] == "error"
    assert state["reason"] == "job_cancelled"


def test_two_processes_cannot_claim_one_job(wb_client, wb_subject, no_worker):
    import os
    import subprocess
    import sys
    import textwrap

    body = _upload(wb_client, wb_subject)
    job_id = body["job"]["job_id"]
    script = textwrap.dedent(
        """
        import sys
        from deeptutor.subjects import workbench_jobs
        try:
            workbench_jobs.claim_job(sys.argv[1], sys.argv[2])
            print("claimed")
        except Exception as exc:
            print("lost:" + type(exc).__name__)
        """
    )
    env = dict(os.environ)
    env["PYTHONPATH"] = str(Path(__file__).resolve().parents[2])
    processes = [
        subprocess.Popen(
            [sys.executable, "-c", script, wb_subject.subject_id, job_id],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            env=env,
        )
        for _ in range(2)
    ]
    outputs = []
    for process in processes:
        stdout, stderr = process.communicate(timeout=60)
        assert process.returncode == 0, stderr
        outputs.append(stdout.strip())
    assert sorted(outputs) == ["claimed", "lost:WorkbenchError"]
    assert workbench_jobs.read_job(wb_subject.subject_id, job_id)["status"] == "running"
