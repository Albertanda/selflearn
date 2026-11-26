"""SUB-R1-05: multi-file delete, immediate invalidation and fault rollback."""

from __future__ import annotations

import json
from pathlib import Path
import uuid

import pytest

from deeptutor.subjects import material_catalog, material_manifest, uploads, workbench_jobs


def _rev(client, subject) -> str:
    return client.get(f"/api/v1/subjects/{subject.subject_id}").json()["revision"]


def _upload(client, subject, specs):
    revision = _rev(client, subject)
    response = client.post(
        f"/api/v1/subjects/{subject.subject_id}/materials/upload",
        files=[("files", (name, body, "text/plain")) for name, body in specs],
        data={"kind": "textbook", "request_id": str(uuid.uuid4()), "expected_revision": revision},
    )
    assert response.status_code == 202, response.text
    return response.json()


def _release(subject):
    uploads.reset_registry_for_tests()


def _ready_index(subject, texts: dict[str, str]):
    kb = Path(subject.knowledge_bases) / "textbook-kb"
    raw = kb / "raw"
    files = material_manifest.source_files(raw)
    manifest = material_manifest.build_manifest(
        subject_id=subject.subject_id, kb_name="textbook-kb", files=files
    )
    material_manifest.save_manifest(kb, manifest)
    state = {
        "schema_version": material_manifest.INDEX_STATE_SCHEMA_VERSION,
        "subject_id": subject.subject_id,
        "kb_name": "textbook-kb",
        "status": "ready",
        "fingerprint": material_manifest.fingerprint(files),
        "shape": material_manifest.shape(files),
        "documents": len(files),
        "task_id": "seed-task",
        "reason": "ready",
        "updated_at": material_manifest.utc_now(),
    }
    material_manifest.save_index_state(kb, state)
    version = kb / "version-1"
    version.mkdir(parents=True, exist_ok=True)
    data = {}
    for name, text in texts.items():
        data[f"node-{name}"] = {"__data__": {"text": text, "metadata": {"file_name": name}}}
    (version / "docstore.json").write_text(json.dumps({"docstore/data": data}), encoding="utf-8")
    (version / "meta.json").write_text("{}", encoding="utf-8")
    config = Path(subject.knowledge_bases) / "kb_config.json"
    config.write_text(
        json.dumps({"knowledge_bases": {"textbook-kb": {"status": "ready"}}}), encoding="utf-8"
    )
    return kb


def _delete(client, subject, material, revision, request_id=None, material_revision=None):
    return client.request(
        "DELETE",
        f"/api/v1/subjects/{subject.subject_id}/materials/{material['material_id']}",
        json={
            "request_id": request_id or str(uuid.uuid4()),
            "expected_revision": revision,
            "expected_material_revision": material_revision or material["revision"],
        },
    )


def test_delete_queues_rebuild_and_old_chunks_immediately_disappear(
    wb_client, wb_subject, no_worker
):
    body = _upload(wb_client, wb_subject, [("one.txt", b"ONE-CONTENT"), ("two.txt", b"TWO-CONTENT")])
    _release(wb_subject)
    first, second = body["materials"]
    kb = _ready_index(wb_subject, {"one.txt": "ONE-CONTENT unique", "two.txt": "TWO-CONTENT unique"})
    chunks = wb_client.get(
        f"/api/v1/subjects/{wb_subject.subject_id}/materials/{first['material_id']}/retrieval-chunks"
    )
    assert chunks.status_code == 200
    assert chunks.json()["status"] == "available"
    assert any("ONE-CONTENT" in item["text"] for item in chunks.json()["items"])

    response = _delete(wb_client, wb_subject, first, body["catalog_revision"])
    assert response.status_code == 200, response.text
    result = response.json()
    assert result["deleted"] is True
    assert result['rebuild_job'] is None
    assert result['knowledge_state'] == 'needs_update'
    assert not (Path(wb_subject.materials) / "textbook" / "one.txt").exists()
    assert not (kb / "raw" / "one.txt").exists()
    assert (kb / "raw" / "two.txt").exists()
    after = wb_client.get(
        f"/api/v1/subjects/{wb_subject.subject_id}/materials/{first['material_id']}/retrieval-chunks"
    )
    assert after.json()["status"] == "unavailable"
    state = material_manifest.load_index_state(
        kb, subject_id=wb_subject.subject_id, kb_name="textbook-kb"
    )
    assert state["status"] == "error"
    assert state["reason"] == "material_deleted"


def test_delete_last_file_sends_no_embedding_and_marks_empty(
    wb_client, wb_subject, no_worker, monkeypatch
):
    body = _upload(wb_client, wb_subject, [("only.txt", b"ONLY")])
    _release(wb_subject)
    material = body["materials"][0]
    called = {"run": 0}
    jobs_before = len(workbench_jobs.list_job_records(wb_subject.subject_id, kind="retrieval_index"))

    async def explode(*_args, **_kwargs):
        called["run"] += 1
        raise AssertionError("embedding/index must not run for an empty KB")

    monkeypatch.setattr("deeptutor.subjects.workbench_indexing._run_index", explode)
    response = _delete(wb_client, wb_subject, material, body["catalog_revision"])
    assert response.status_code == 200, response.text
    result = response.json()
    assert result["knowledge_state"] == "empty"
    assert result["rebuild_job"] is None
    from deeptutor.subjects import store
    assert store.get_knowledge_record(wb_subject.subject_id, "textbook-kb")["documents"] == 0
    assert called["run"] == 0
    # The original upload job remains history; the delete creates no rebuild job.
    assert len(workbench_jobs.list_job_records(wb_subject.subject_id, kind="retrieval_index")) == jobs_before


def test_manifest_failure_rolls_back_both_copies_and_catalog(
    wb_client, wb_subject, no_worker, monkeypatch
):
    body = _upload(wb_client, wb_subject, [("keep.txt", b"KEEP"), ("gone.txt", b"GONE")])
    _release(wb_subject)
    gone = next(row for row in body["materials"] if row["filename"] == "gone.txt")
    kb = Path(wb_subject.knowledge_bases) / "textbook-kb"
    original = material_manifest.save_manifest

    def fail(*_args, **_kwargs):
        raise OSError("/home/albert/secret path must not leak")

    monkeypatch.setattr(material_manifest, "save_manifest", fail)
    response = _delete(wb_client, wb_subject, gone, body["catalog_revision"])
    monkeypatch.setattr(material_manifest, "save_manifest", original)
    assert response.status_code == 500
    assert "/home/" not in response.text
    assert (Path(wb_subject.materials) / "textbook" / "gone.txt").is_file()
    assert (kb / "raw" / "gone.txt").is_file()
    stored = material_catalog.find_material(wb_subject.subject_id, gone["material_id"])[0]
    assert stored["deleted"] is False


def test_active_worker_blocks_delete_without_removing_files(wb_client, wb_subject, no_worker):
    body = _upload(wb_client, wb_subject, [("busy.txt", b"BUSY")])
    material = body["materials"][0]
    response = _delete(wb_client, wb_subject, material, body["catalog_revision"])
    assert response.status_code == 409
    assert (Path(wb_subject.materials) / "textbook" / "busy.txt").is_file()


def test_delete_is_idempotent_and_stale_revision_conflicts(wb_client, wb_subject, no_worker):
    body = _upload(wb_client, wb_subject, [("one.txt", b"ONE")])
    _release(wb_subject)
    material = body["materials"][0]
    request_id = str(uuid.uuid4())
    first = _delete(
        wb_client, wb_subject, material, body["catalog_revision"], request_id=request_id
    )
    assert first.status_code == 200, first.text
    replay = _delete(
        wb_client, wb_subject, material, body["catalog_revision"], request_id=request_id
    )
    assert replay.status_code == 200
    assert replay.json() == first.json()
    stale = _delete(
        wb_client, wb_subject, material, "cat_stale", request_id=str(uuid.uuid4())
    )
    assert stale.status_code == 409


def test_cross_subject_same_name_is_not_deleted(wb_client, wb_subject, wb_subject_b, no_worker):
    a = _upload(wb_client, wb_subject, [("same.txt", b"A")])
    b = _upload(wb_client, wb_subject_b, [("same.txt", b"B")])
    _release(wb_subject)
    _release(wb_subject_b)
    response = _delete(
        wb_client, wb_subject, a["materials"][0], a["catalog_revision"]
    )
    assert response.status_code == 200
    assert (Path(wb_subject_b.materials) / "textbook" / "same.txt").read_bytes() == b"B"
    assert wb_client.get(
        f"/api/v1/subjects/{wb_subject_b.subject_id}/materials/{b['materials'][0]['material_id']}"
    ).status_code == 200


def test_rebuild_failure_still_keeps_deleted_content_unsearchable(
    wb_client, wb_subject, no_worker, monkeypatch
):
    import asyncio

    body = _upload(wb_client, wb_subject, [("one.txt", b"ONE"), ("two.txt", b"TWO")])
    _release(wb_subject)
    first = next(row for row in body["materials"] if row["filename"] == "one.txt")
    _ready_index(wb_subject, {"one.txt": "ONE unique", "two.txt": "TWO unique"})
    deleted = _delete(wb_client, wb_subject, first, body["catalog_revision"])
    assert deleted.status_code == 200, deleted.text
    assert deleted.json()['rebuild_job'] is None
    from tests.subject_workbench.sd06_helpers import queue_retrieval
    rebuild = queue_retrieval(wb_subject.subject_id, {}, kb_name='textbook-kb')['job']

    async def fail(*_args, **_kwargs):
        raise RuntimeError("injected rebuild failure")

    monkeypatch.setattr("deeptutor.subjects.workbench_indexing._run_index", fail)
    asyncio.run(
        __import__(
            "deeptutor.subjects.workbench_indexing", fromlist=["run_index_job"]
        ).run_index_job(wb_subject.subject_id, rebuild["job_id"])
    )
    failed = workbench_jobs.read_job(wb_subject.subject_id, rebuild["job_id"])
    assert failed["status"] == "failed"
    chunks = wb_client.get(
        f"/api/v1/subjects/{wb_subject.subject_id}/materials/{first['material_id']}/retrieval-chunks"
    )
    assert chunks.json()["status"] == "unavailable"
    assert wb_client.post(
        f"/api/v1/subjects/{wb_subject.subject_id}/knowledge/textbook-kb/query",
        data={"query": "ONE unique"},
    ).status_code != 200
