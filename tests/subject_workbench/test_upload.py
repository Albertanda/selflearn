"""SUB-R1-06: explicit category uploads, replacement and shared C07 publication."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
import uuid

from deeptutor.subjects import material_catalog, uploads
from deeptutor.subjects.workbench_errors import WorkbenchCode, WorkbenchError


def _release(subject, kb_name: str = "textbook-kb") -> None:
    uploads.reset_registry_for_tests()
    # Releasing a reservation also drops its activity lease.
    try:
        uploads.clear_reservation(Path(subject.knowledge_bases) / kb_name)
    except Exception:
        pass


def _rev(client, subject) -> str:
    return client.get(f"/api/v1/subjects/{subject.subject_id}").json()["revision"]


def _upload(client, subject, *, kind, specs, replacements=None, request_id=None, revision=None):
    data = {
        "kind": kind,
        "request_id": request_id or str(uuid.uuid4()),
        "expected_revision": revision or _rev(client, subject),
    }
    if replacements is not None:
        data["replacements"] = json.dumps(replacements)
    return client.post(
        f"/api/v1/subjects/{subject.subject_id}/materials/upload",
        files=[("files", (name, body, mime)) for name, body, mime in specs],
        data=data,
    )


def test_same_pdf_becomes_three_categories_with_distinct_ids(wb_client, wb_subject, no_worker):
    body = b"same fictional PDF bytes"
    ids = []
    for kind in ("textbook", "ppt", "past_exam"):
        response = _upload(wb_client, wb_subject, kind=kind, specs=[("same.pdf", body, "application/pdf")])
        assert response.status_code == 202, response.text
        material = response.json()["materials"][0]
        assert material["kind"] == kind
        ids.append(material["material_id"])
    assert len(set(ids)) == 3
    listed = wb_client.get(f"/api/v1/subjects/{wb_subject.subject_id}/materials?limit=100").json()["items"]
    by_id = {row["material_id"]: row for row in listed}
    for material_id, kind in zip(ids, ("textbook", "ppt", "past_exam")):
        assert by_id[material_id]["kind"] == kind
        assert by_id[material_id]["filename"] == "same.pdf"
    # The same bytes live in the category directories only.
    for kind in ("textbook", "ppt", "past_exam"):
        assert (Path(wb_subject.materials) / kind / "same.pdf").read_bytes() == body


def test_same_name_conflict_requires_explicit_replacement_and_keeps_id(
    wb_client, wb_subject, no_worker
):
    first = _upload(
        wb_client, wb_subject, kind="textbook", specs=[("same.pdf", b"one", "application/pdf")]
    )
    assert first.status_code == 202, first.text
    original = first.json()["materials"][0]
    _release(wb_subject, "textbook-kb")
    conflict = _upload(
        wb_client, wb_subject, kind="textbook", specs=[("same.pdf", b"two", "application/pdf")]
    )
    assert conflict.status_code == 409, conflict.text
    assert conflict.json()["error"]["code"] == "workbench_source_changed"
    _release(wb_subject, "textbook-kb")
    replaced = _upload(
        wb_client,
        wb_subject,
        kind="textbook",
        specs=[("same.pdf", b"two", "application/pdf")],
        replacements=[
            {
                "file_index": 0,
                "material_id": original["material_id"],
                "expected_material_revision": original["revision"],
            }
        ],
    )
    assert replaced.status_code == 202, replaced.text
    updated = replaced.json()["materials"][0]
    assert updated["material_id"] == original["material_id"]
    assert updated["revision"] != original["revision"]
    assert (Path(wb_subject.materials) / "textbook" / "same.pdf").read_bytes() == b"two"
    kb_dir = Path(wb_subject.knowledge_bases) / "textbook-kb"
    assert (kb_dir / "raw" / "same.pdf").read_bytes() == b"two"


def test_stale_replacement_revision_is_409_and_changes_nothing(wb_client, wb_subject, no_worker):
    first = _upload(
        wb_client, wb_subject, kind="textbook", specs=[("same.pdf", b"one", "application/pdf")]
    ).json()
    original = first["materials"][0]
    _release(wb_subject, "textbook-kb")
    before = (Path(wb_subject.materials) / "textbook" / "same.pdf").read_bytes()
    stale = _upload(
        wb_client,
        wb_subject,
        kind="textbook",
        specs=[("same.pdf", b"two", "application/pdf")],
        replacements=[
            {"file_index": 0, "material_id": original["material_id"], "expected_material_revision": "matrev_stale"}
        ],
    )
    assert stale.status_code == 409
    assert (Path(wb_subject.materials) / "textbook" / "same.pdf").read_bytes() == before


def test_audio_in_document_batch_is_rejected(wb_client, wb_subject, no_worker):
    response = _upload(
        wb_client, wb_subject, kind="textbook", specs=[("lecture.mp3", b"not-audio", "audio/mpeg")]
    )
    assert response.status_code == 400
    assert response.json()["error"]["code"] == "invalid_input"
    assert not (Path(wb_subject.materials) / "textbook" / "lecture.mp3").exists()


def test_duplicate_request_returns_same_result_without_second_commit(
    wb_client, wb_subject, no_worker
):
    request_id = str(uuid.uuid4())
    revision = _rev(wb_client, wb_subject)
    first = _upload(
        wb_client,
        wb_subject,
        kind="textbook",
        specs=[("same.txt", b"one", "text/plain")],
        request_id=request_id,
        revision=revision,
    )
    assert first.status_code == 202, first.text
    _release(wb_subject, "textbook-kb")
    replay = _upload(
        wb_client,
        wb_subject,
        kind="textbook",
        specs=[("same.txt", b"one", "text/plain")],
        request_id=request_id,
        revision=revision,
    )
    assert replay.status_code == 202, replay.text
    assert replay.json()["duplicate"] is True
    assert replay.json()["materials"][0]["material_id"] == first.json()["materials"][0]["material_id"]
    rows, _revision, _legacy = material_catalog.effective_materials(wb_subject.subject_id)
    assert len([row for row in rows if row["filename"] == "same.txt"]) == 1


def test_commit_failure_rolls_back_bytes_manifest_and_job(wb_client, wb_subject, no_worker, monkeypatch):
    revision = _rev(wb_client, wb_subject)

    def fail(*_args, **_kwargs):
        raise WorkbenchError(WorkbenchCode.STORAGE_ERROR, cause=OSError("injected catalog failure"))

    monkeypatch.setattr(material_catalog, "commit_upload", fail)
    response = _upload(
        wb_client,
        wb_subject,
        kind="textbook",
        specs=[("broken.txt", b"bytes", "text/plain")],
        revision=revision,
    )
    assert response.status_code == 500, response.text
    assert not (Path(wb_subject.materials) / "textbook" / "broken.txt").exists()
    kb_dir = Path(wb_subject.knowledge_bases) / "textbook-kb"
    assert not (kb_dir / "raw" / "broken.txt").exists()
    assert not (kb_dir / "subject_sources.json").exists()
    rows, _revision_after, _legacy = material_catalog.effective_materials(wb_subject.subject_id)
    assert all(row["filename"] != "broken.txt" for row in rows)
    jobs = wb_client.get(f"/api/v1/subjects/{wb_subject.subject_id}/jobs").json()["items"]
    assert any(job["status"] == "failed" and job["phase"] == "publication_failed" for job in jobs)


def test_legacy_auto_route_keeps_working_and_updates_existing_catalog(
    wb_client, wb_subject, no_worker
):
    # First explicit workbench write creates the catalog.
    first = _upload(
        wb_client, wb_subject, kind="textbook", specs=[("workbench.txt", b"a", "text/plain")]
    )
    assert first.status_code == 202
    _release(wb_subject, "textbook-kb")
    legacy = wb_client.post(
        f"/api/v1/subjects/{wb_subject.subject_id}/knowledge/upload",
        files=[("files", ("legacy.pdf", b"%%PDF-1.4 fictional", "application/pdf"))],
        data={"type": "auto"},
    )
    assert legacy.status_code == 200, legacy.text
    _release(wb_subject, "textbook-kb")
    rows, _revision, _legacy = material_catalog.effective_materials(wb_subject.subject_id)
    found = [row for row in rows if row["filename"] == "legacy.pdf"]
    assert len(found) == 1
    assert found[0]["kind"] == "textbook"


def test_cross_subject_same_filename_is_isolated(wb_client, wb_subject, wb_subject_b, no_worker):
    a = _upload(wb_client, wb_subject, kind="textbook", specs=[("same.pdf", b"A", "application/pdf")])
    b = _upload(wb_client, wb_subject_b, kind="textbook", specs=[("same.pdf", b"B", "application/pdf")])
    assert a.status_code == 202 and b.status_code == 202
    assert (Path(wb_subject.materials) / "textbook" / "same.pdf").read_bytes() == b"A"
    assert (Path(wb_subject_b.materials) / "textbook" / "same.pdf").read_bytes() == b"B"
    a_id = a.json()["materials"][0]["material_id"]
    assert wb_client.get(f"/api/v1/subjects/{wb_subject_b.subject_id}/materials/{a_id}").status_code == 404


def test_second_copy_failure_leaves_neither_copy(wb_client, wb_subject, no_worker, monkeypatch):
    revision = _rev(wb_client, wb_subject)
    original = uploads.publish_pairs

    def fail_on_second(pairs, *, backup_root, rollback):
        # Publish the authoritative copy, then fail before/during raw.  The
        # caller's rollback must remove the first copy too.
        original(pairs[:1], backup_root=backup_root, rollback=rollback)
        raise OSError("injected second-copy failure")

    monkeypatch.setattr(uploads, "publish_pairs", fail_on_second)
    response = _upload(
        wb_client,
        wb_subject,
        kind="textbook",
        specs=[("two-copy.txt", b"bytes", "text/plain")],
        revision=revision,
    )
    assert response.status_code == 500
    assert not (Path(wb_subject.materials) / "textbook" / "two-copy.txt").exists()
    kb_dir = Path(wb_subject.knowledge_bases) / "textbook-kb"
    assert not (kb_dir / "raw" / "two-copy.txt").exists()


def test_enqueue_failure_rolls_back_catalog_and_bytes(wb_client, wb_subject, no_worker, monkeypatch):
    from deeptutor.subjects import material_mutations

    revision = _rev(wb_client, wb_subject)

    def fail_schedule(*_args, **_kwargs):
        raise OSError("injected enqueue failure")

    monkeypatch.setattr(material_mutations, "_schedule_worker", fail_schedule)
    response = _upload(
        wb_client,
        wb_subject,
        kind="textbook",
        specs=[("no-queue.txt", b"bytes", "text/plain")],
        revision=revision,
    )
    assert response.status_code == 500
    assert not (Path(wb_subject.materials) / "textbook" / "no-queue.txt").exists()
    rows, _revision_after, _legacy = material_catalog.effective_materials(wb_subject.subject_id)
    assert all(row["filename"] != "no-queue.txt" for row in rows)
    jobs = wb_client.get(f"/api/v1/subjects/{wb_subject.subject_id}/jobs").json()["items"]
    assert any(job["status"] == "failed" for job in jobs)


def test_global_same_name_library_is_never_touched(wb_runtime, wb_client, wb_subject, no_worker):
    from tests.phase1 import helpers

    global_root = helpers.global_kb_root(wb_runtime)
    helpers.make_kb(global_root, "textbook-kb", "GLOBAL-ONLY")
    marker = global_root / "textbook-kb" / "raw" / "GLOBAL-ONLY-0.txt"
    before = marker.read_bytes()
    body = _upload(
        wb_client, wb_subject, kind="textbook", specs=[("same.txt", b"SUBJECT-ONLY", "text/plain")]
    )
    assert body.status_code == 202
    _release(wb_subject, "textbook-kb")
    deleted = wb_client.request(
        "DELETE",
        f"/api/v1/subjects/{wb_subject.subject_id}/materials/{body.json()['materials'][0]['material_id']}",
        json={
            "request_id": str(uuid.uuid4()),
            "expected_revision": body.json()["catalog_revision"],
            "expected_material_revision": body.json()["materials"][0]["revision"],
        },
    )
    assert deleted.status_code == 200, deleted.text
    assert marker.read_bytes() == before
    assert (global_root / "textbook-kb" / "raw" / "same.txt").exists() is False
