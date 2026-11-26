"""SL-03-05: adopt/save remains committed when only the downstream update fails."""

from __future__ import annotations

import asyncio
from contextlib import contextmanager
import json
from pathlib import Path
import subprocess
import sys
import uuid

from fastapi import FastAPI
from fastapi.testclient import TestClient
import pytest

from deeptutor.api.utils.task_id_manager import TaskIDManager
from deeptutor.subjects import material_catalog, material_text, uploads, workbench_indexing
from deeptutor.subjects.learning import adoption_updates
from tests.phase1 import helpers
from tests.subject_workbench.test_doc_recognition import (
    _candidate,
    _create,
    _fake_parse,
    _run,
    _status,
)
from tests.subject_workbench.test_doc_state import (
    _engine_request,
    _material_record,
    _text_only_settings,
)
from tests.subject_workbench.test_mat1_presentation import _release, _upload


@contextmanager
def _client():
    from deeptutor.api.routers import (
        document_recognition,
        subject_learning,
        subject_workbench,
        subjects,
    )

    app = FastAPI()
    app.include_router(subjects.router, prefix="/api/v1/subjects")
    app.include_router(subject_workbench.router, prefix="/api/v1/subjects")
    app.include_router(subject_learning.router, prefix="/api/v1/subjects")
    app.include_router(document_recognition.router, prefix="/api/v1/subjects")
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
    return helpers.make_subject(runtime, "SL03采纳科目")


@pytest.fixture
def client(runtime: Path):
    with _client() as value:
        yield value


@pytest.fixture
def no_worker(monkeypatch):
    calls: list[tuple[str, str]] = []

    def record(_tasks, subject_id: str, job_id: str) -> None:
        calls.append((subject_id, job_id))

    monkeypatch.setattr("deeptutor.subjects.material_mutations._schedule_worker", record)
    return calls


def _index_runner(monkeypatch):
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


def _upload_and_publish(client, subject, monkeypatch, body: bytes = b"ORIGINAL BODY"):
    _text_only_settings()
    result = _upload(client, subject, [("notes.txt", body, "text/plain")])
    assert result.status_code == 202, result.text
    _release(subject)
    material_id = result.json()["materials"][0]["material_id"]
    _index_runner(monkeypatch)
    asyncio.run(
        workbench_indexing.run_index_job(
            subject.subject_id, result.json()["job"]["job_id"]
        )
    )
    return material_id


def _candidate_document(subject, material_id, monkeypatch, text: str = "CANDIDATE BODY"):
    _fake_parse(monkeypatch, [{"type": "text", "text": text, "page_idx": 0}])
    created = _create(subject, material_id)
    job = _run(subject, created["job"]["job_id"])
    return _candidate(subject, job)


def _adopt_body(status: dict, *, request_id: str | None = None) -> dict:
    return {
        "request_id": request_id or str(uuid.uuid4()),
        "expected_material_revision": status["material_revision"],
        "expected_document_state_revision": status["document_state_revision"],
        "expected_text_revision": status["effective_text_revision"],
        "expected_effective_text_signature": status["effective_text_signature"],
        "preserve_manual": False,
        "replace_manual": False,
        "confirm_replace_manual": False,
        "followup": "update",
    }


def test_adoption_succeeds_but_dispatch_failure_keeps_text_and_retry_only_updates(
    client, subject, no_worker, monkeypatch
):
    material_id = _upload_and_publish(client, subject, monkeypatch)
    candidate = _candidate_document(subject, material_id, monkeypatch)
    status = _status(subject, material_id)
    body = _adopt_body(status)
    from deeptutor.subjects import material_mutations

    def down(*_args, **_kwargs):
        raise RuntimeError("synthetic dispatch down")

    monkeypatch.setattr(material_mutations, "rebuild_index", down)
    adopted = client.post(
        f"/api/v1/subjects/{subject.subject_id}/materials/{material_id}/document-parses/{candidate['parse_revision']}/adopt",
        json=body,
    )
    assert adopted.status_code == 200, adopted.text
    result = adopted.json()
    assert result["adopted"] is True
    assert result["update_status"] == "failed"
    assert result["update"]["error_code"] == "update_dispatch_failed"
    assert result["reindex_required"] is True
    after = _status(subject, material_id)
    assert after["effective_text_revision"] != status["effective_text_revision"]
    preview = client.get(
        f"/api/v1/subjects/{subject.subject_id}/materials/{material_id}/text-preview?limit=100"
    )
    assert preview.status_code == 200
    assert "CANDIDATE BODY" in preview.text
    intents = adoption_updates.list_intents(subject.subject_id)
    assert len(intents) == 1
    intent = intents[0]
    assert intent["status"] == "failed"
    assert intent["job_id"] is None

    duplicate = client.post(
        f"/api/v1/subjects/{subject.subject_id}/materials/{material_id}/document-parses/{candidate['parse_revision']}/adopt",
        json=body,
    )
    assert duplicate.status_code == 200, duplicate.text
    duplicate_payload = duplicate.json()
    assert duplicate_payload["duplicate"] is True
    assert duplicate_payload["update"]["intent_id"] == intent["intent_id"]
    assert duplicate_payload["update"]["attempts"] == intent["attempts"]
    assert _status(subject, material_id)["effective_text_revision"] == after["effective_text_revision"]
    assert len(adoption_updates.list_intents(subject.subject_id)) == 1
    current_intent = adoption_updates.read_intent(subject.subject_id, intent["intent_id"])
    assert current_intent is not None

    # Restore the real path by removing the test double.
    monkeypatch.undo()
    # Re-apply only the no-worker seam so retry queues durably without running
    # the provider-backed index worker.
    calls: list[tuple[str, str]] = []

    def record(_tasks, subject_id: str, job_id: str) -> None:
        calls.append((subject_id, job_id))

    monkeypatch.setattr("deeptutor.subjects.material_mutations._schedule_worker", record)
    retry_body = {"request_id": str(uuid.uuid4()), "expected_revision": current_intent["revision"]}
    retry = client.post(
        f"/api/v1/subjects/{subject.subject_id}/learning/updates/{intent['intent_id']}/retry",
        json=retry_body,
    )
    assert retry.status_code == 202, retry.text
    retried = retry.json()["update"]
    assert retried["status"] == "queued", retried
    assert retried["job_id"]
    assert retried["text_revision"] == after["effective_text_revision"]
    assert _status(subject, material_id)["effective_text_revision"] == after["effective_text_revision"]
    assert calls
    replay = client.post(
        f"/api/v1/subjects/{subject.subject_id}/learning/updates/{intent['intent_id']}/retry",
        json=retry_body,
    )
    assert replay.status_code == 202, replay.text
    assert replay.json()["duplicate"] is True
    assert replay.json()["update"]["job_id"] == retried["job_id"]
    assert len(calls) == 1
    conflict = client.post(
        f"/api/v1/subjects/{subject.subject_id}/learning/updates/{intent['intent_id']}/retry",
        json={**retry_body, "expected_revision": retried["revision"]},
    )
    assert conflict.status_code == 409, conflict.text


def test_adoption_update_staged_before_dispatch_is_recovered_without_readopting(
    client, subject, no_worker, monkeypatch
):
    material_id = _upload_and_publish(client, subject, monkeypatch)
    candidate = _candidate_document(subject, material_id, monkeypatch)
    body = _adopt_body(_status(subject, material_id))
    from deeptutor.subjects import material_mutations

    def down(*_args, **_kwargs):
        raise RuntimeError("dispatch down before queue")

    monkeypatch.setattr(material_mutations, "rebuild_index", down)
    adopted = client.post(
        f"/api/v1/subjects/{subject.subject_id}/materials/{material_id}/document-parses/{candidate['parse_revision']}/adopt",
        json=body,
    )
    assert adopted.status_code == 200
    result = adopted.json()
    intent = adoption_updates.list_intents(subject.subject_id)[0]
    assert result["update_status"] == "failed"
    assert intent["status"] == "failed"
    text_before = _status(subject, material_id)["effective_text_revision"]
    document_before = _status(subject, material_id)["document_state_revision"]

    # Process restart: the test double is removed; recovery queues the missing
    # update with a collector and does not call adopt_candidate again.
    monkeypatch.undo()
    calls: list[tuple[str, str]] = []

    def record(_tasks, subject_id: str, job_id: str) -> None:
        calls.append((subject_id, job_id))

    monkeypatch.setattr("deeptutor.subjects.material_mutations._schedule_worker", record)
    recovered = adoption_updates.recover_all()
    assert recovered and recovered[0][0] == subject.subject_id
    recovered_intent = adoption_updates.read_intent(subject.subject_id, intent["intent_id"])
    assert recovered_intent["status"] == "queued"
    assert recovered_intent["job_id"]
    assert _status(subject, material_id)["effective_text_revision"] == text_before
    assert _status(subject, material_id)["document_state_revision"] == document_before


def test_text_save_only_vs_save_and_update_keeps_written_text(client, subject, no_worker, monkeypatch):
    material_id = _upload_and_publish(client, subject, monkeypatch)
    preview = client.get(
        f"/api/v1/subjects/{subject.subject_id}/materials/{material_id}/text-preview?limit=100"
    ).json()
    material = next(
        row
        for row in client.get(f"/api/v1/subjects/{subject.subject_id}/materials?limit=100").json()["items"]
        if row["material_id"] == material_id
    )
    blocks = [dict(row) for row in preview["blocks"]]
    blocks[0]["text"] = "USER SAVED TEXT " + blocks[0]["text"]
    request_id = str(uuid.uuid4())
    from deeptutor.subjects import material_mutations

    def down(*_args, **_kwargs):
        raise RuntimeError("index update down")

    monkeypatch.setattr(material_mutations, "rebuild_index", down)
    response = client.put(
        f"/api/v1/subjects/{subject.subject_id}/materials/{material_id}/text-revisions",
        json={
            "request_id": request_id,
            "expected_text_revision": preview["text_revision"],
            "expected_material_revision": material["revision"],
            "base_signature": preview["effective_text_signature"],
            "blocks": blocks,
            "followup": "update",
        },
    )
    assert response.status_code == 200, response.text
    saved = response.json()
    assert saved["update_status"] == "failed"
    assert saved["update"]["error_code"] == "update_dispatch_failed"
    assert saved["text_revision"]
    after = client.get(
        f"/api/v1/subjects/{subject.subject_id}/materials/{material_id}/text-preview?limit=100"
    )
    assert "USER SAVED TEXT" in after.text
    assert _status(subject, material_id)["effective_text_revision"] == saved["text_revision"]

    # The same request id replays the already-committed text; it does not create
    # a second user revision.
    replay = client.put(
        f"/api/v1/subjects/{subject.subject_id}/materials/{material_id}/text-revisions",
        json={
            "request_id": request_id,
            "expected_text_revision": preview["text_revision"],
            "expected_material_revision": material["revision"],
            "base_signature": preview["effective_text_signature"],
            "blocks": blocks,
            "followup": "update",
        },
    )
    assert replay.status_code == 200, replay.text
    assert replay.json()["duplicate"] is True
    assert replay.json()["text_revision"] == saved["text_revision"]
    assert _status(subject, material_id)["effective_text_revision"] == saved["text_revision"]
    changed_payload = client.put(
        f"/api/v1/subjects/{subject.subject_id}/materials/{material_id}/text-revisions",
        json={
            "request_id": request_id,
            "expected_text_revision": preview["text_revision"],
            "expected_material_revision": material["revision"],
            "base_signature": preview["effective_text_signature"],
            "blocks": blocks,
            "followup": "none",
        },
    )
    assert changed_payload.status_code == 409, changed_payload.text

    # Retrying the update alone never rewrites the text revision.
    intent = saved["update"]
    monkeypatch.undo()
    calls2: list[tuple[str, str]] = []

    def record2(_tasks, subject_id: str, job_id: str) -> None:
        calls2.append((subject_id, job_id))

    monkeypatch.setattr("deeptutor.subjects.material_mutations._schedule_worker", record2)
    retry = client.post(
        f"/api/v1/subjects/{subject.subject_id}/learning/updates/{intent['intent_id']}/retry",
        json={"request_id": str(uuid.uuid4()), "expected_revision": intent["revision"]},
    )
    assert retry.status_code in (202, 409), retry.text
    assert _status(subject, material_id)["effective_text_revision"] == saved["text_revision"]


def test_failed_text_pointer_commit_rolls_back_staged_update_intent(
    client, subject, no_worker, monkeypatch
):
    material_id = _upload_and_publish(client, subject, monkeypatch)
    prefix = f"/api/v1/subjects/{subject.subject_id}/materials/{material_id}"
    preview = client.get(prefix + "/text-preview?limit=100").json()
    record, _, _ = material_catalog.find_material(subject.subject_id, material_id)
    before = adoption_updates.list_intents(subject.subject_id)
    blocks = [dict(row) for row in preview["blocks"]]
    blocks[0]["text"] = "FAULT INJECTED SAVE " + blocks[0]["text"]
    staged = []

    def fail_pointer(*args, **kwargs):
        # The durable intent was written before the pointer commit boundary.
        staged.extend(adoption_updates.list_intents(subject.subject_id))
        raise RuntimeError("synthetic interruption before pointer publication")

    monkeypatch.setattr(material_text, "_write_state", fail_pointer)
    result = client.put(prefix + "/text-revisions", json={
        "request_id": str(uuid.uuid4()),
        "expected_text_revision": preview["text_revision"],
        "expected_material_revision": record["revision"],
        "base_signature": preview["effective_text_signature"],
        "blocks": blocks,
        "followup": "update",
    })
    assert result.status_code == 500
    assert staged, "fault must occur after intent persistence"
    assert adoption_updates.list_intents(subject.subject_id) == before
    after = client.get(prefix + "/text-preview?limit=100").json()
    assert after["text_revision"] == preview["text_revision"]
    assert "FAULT INJECTED SAVE" not in str(after["blocks"])


def test_uncommitted_new_intent_does_not_supersede_current_text_recovery(
    client, subject, no_worker, monkeypatch
):
    material_id = _upload_and_publish(client, subject, monkeypatch)
    record, _, _ = material_catalog.find_material(subject.subject_id, material_id)
    projection = material_text.resolve_material_text(subject.subject_id, material_id, record=record)
    old = adoption_updates.stage_text_update(
        subject.subject_id, material_id=material_id,
        material_revision=record["revision"],
        text_revision=projection["text_revision"],
        effective_text_signature=projection["effective_text_signature"],
    )
    # Terminate a child immediately after its durable intent write, before
    # publishing a text pointer. This is fault injection, not physical power loss.
    script = '''
import json, os, sys
from pathlib import Path
from deeptutor.subjects.learning import adoption_updates as updates
updates._intents_path = lambda _: Path(sys.argv[1])
record = json.loads(sys.argv[4])
updates.material_catalog.find_material = lambda *a: (record, record["revision"], False)
updates.stage_text_update(
    sys.argv[2], material_id=sys.argv[3], material_revision=record["revision"],
    text_revision="txt_unpublished_fixture",
    effective_text_signature="unpublished_fixture_signature",
)
os._exit(23)
'''
    terminated = subprocess.run(
        [sys.executable, "-c", script,
         str(adoption_updates.intents_path(subject.subject_id)),
         subject.subject_id, material_id, json.dumps(record)],
        capture_output=True, text=True, timeout=90,
    )
    assert terminated.returncode == 23, terminated.stderr
    newer = {"intent_id": adoption_updates._intent_id(
        material_id, "txt_unpublished_fixture", "retrieval_index"
    )}
    assert adoption_updates.read_intent(subject.subject_id, old["intent_id"])["status"] == "pending"
    stale = asyncio.run(adoption_updates.dispatch(subject.subject_id, newer["intent_id"]))
    assert stale["status"] == "stale"
    assert not stale["retryable"]
    current = asyncio.run(adoption_updates.dispatch(subject.subject_id, old["intent_id"]))
    assert current["status"] in ("queued", "skipped")
    assert current["error_code"] != "source_text_changed"
