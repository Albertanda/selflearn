"""SUB-R1-02: legacy repair preview and one-way raw repair."""

from __future__ import annotations

import json
from pathlib import Path
import uuid

from deeptutor.subjects import material_catalog, material_manifest, uploads


def _legacy(subject):
    root = Path(subject.root)
    textbook = Path(subject.materials) / "textbook"
    textbook.mkdir(parents=True, exist_ok=True)
    (textbook / "same.txt").write_text("ORIGINAL", encoding="utf-8")
    (textbook / "missing.txt").write_text("ONLY-ORIGINAL", encoding="utf-8")
    kb = Path(subject.knowledge_bases) / "textbook-kb"
    (kb / "raw").mkdir(parents=True, exist_ok=True)
    (kb / "raw" / "same.txt").write_text("DIFFERENT", encoding="utf-8")
    (kb / "raw" / "raw-only.txt").write_text("ONLY-RAW", encoding="utf-8")
    files = material_manifest.source_files(kb / "raw")
    material_manifest.save_manifest(
        kb,
        material_manifest.build_manifest(
            subject_id=subject.subject_id, kb_name="textbook-kb", files=files
        ),
    )
    (Path(subject.knowledge_bases) / "kb_config.json").write_text(
        json.dumps({"knowledge_bases": {"textbook-kb": {"status": "error"}}}), encoding="utf-8"
    )
    return kb


def _revision(client, subject):
    return client.get(f"/api/v1/subjects/{subject.subject_id}").json()["revision"]


def test_preview_reports_one_way_repairs_and_never_writes(wb_client, wb_subject):
    _legacy(wb_subject)
    revision = _revision(wb_client, wb_subject)
    before = {p.relative_to(wb_subject.root).as_posix(): p.read_bytes() for p in Path(wb_subject.root).rglob("*") if p.is_file()}
    response = wb_client.post(
        f"/api/v1/subjects/{wb_subject.subject_id}/materials/repair-preview",
        json={"expected_revision": revision},
    )
    assert response.status_code == 200, response.text
    preview = response.json()
    kinds = {row["filename"]: row["kind"] for row in preview["differences"]}
    assert kinds["same.txt"] == "raw_differs"
    assert kinds["missing.txt"] == "raw_missing"
    assert kinds["raw-only.txt"] == "original_missing"
    assert preview["can_repair"] is True
    assert preview["preview_revision"].startswith("preview_")
    after = {p.relative_to(wb_subject.root).as_posix(): p.read_bytes() for p in Path(wb_subject.root).rglob("*") if p.is_file()}
    assert after == before
    assert not (Path(wb_subject.root) / "materials_catalog.json").exists()


def test_repair_copies_only_from_originals_and_requires_explicit_rebuild(wb_client, wb_subject, monkeypatch):
    kb = _legacy(wb_subject)
    called = {"index": 0}

    async def no_index(*_args, **_kwargs):
        called["index"] += 1

    monkeypatch.setattr("deeptutor.subjects.workbench_indexing._run_index", no_index)
    revision = _revision(wb_client, wb_subject)
    preview = wb_client.post(
        f"/api/v1/subjects/{wb_subject.subject_id}/materials/repair-preview",
        json={"expected_revision": revision},
    ).json()
    response = wb_client.post(
        f"/api/v1/subjects/{wb_subject.subject_id}/materials/repair",
        json={
            "request_id": str(uuid.uuid4()),
            "expected_revision": revision,
            "preview_revision": preview["preview_revision"],
            "action": "sync_raw_from_materials",
        },
    )
    assert response.status_code == 200, response.text
    result = response.json()
    assert result["repaired"] == 2
    assert result["index_rebuilt"] is False
    assert (kb / "raw" / "same.txt").read_text(encoding="utf-8") == "ORIGINAL"
    assert (kb / "raw" / "missing.txt").read_text(encoding="utf-8") == "ONLY-ORIGINAL"
    # raw-only is retained in raw and still reported; it was not used to
    # recreate an absent authoritative original.
    assert (kb / "raw" / "raw-only.txt").exists()
    assert not (Path(wb_subject.materials) / "textbook" / "raw-only.txt").exists()
    assert any(row["filename"] == "raw-only.txt" for row in result["remaining_differences"])
    assert called["index"] == 0
    assert material_catalog.read_catalog(wb_subject.subject_id) is not None
    assert uploads.reservation_for(kb) is None
    config = json.loads((Path(wb_subject.knowledge_bases) / "kb_config.json").read_text())
    assert config["knowledge_bases"]["textbook-kb"]["status"] == "stale"


def test_source_change_between_preview_and_repair_is_409(wb_client, wb_subject):
    _legacy(wb_subject)
    revision = _revision(wb_client, wb_subject)
    preview = wb_client.post(
        f"/api/v1/subjects/{wb_subject.subject_id}/materials/repair-preview",
        json={"expected_revision": revision},
    ).json()
    (Path(wb_subject.materials) / "textbook" / "same.txt").write_text("CHANGED", encoding="utf-8")
    response = wb_client.post(
        f"/api/v1/subjects/{wb_subject.subject_id}/materials/repair",
        json={
            "request_id": str(uuid.uuid4()),
            "expected_revision": revision,
            "preview_revision": preview["preview_revision"],
            "action": "sync_raw_from_materials",
        },
    )
    assert response.status_code == 409
    assert response.json()["error"]["code"] in (
        "workbench_source_changed",
        "workbench_revision_conflict",
    )


def test_copy_failure_restores_previous_raw(wb_client, wb_subject, monkeypatch):
    kb = _legacy(wb_subject)
    previous = (kb / "raw" / "same.txt").read_text(encoding="utf-8")
    revision = _revision(wb_client, wb_subject)
    preview = wb_client.post(
        f"/api/v1/subjects/{wb_subject.subject_id}/materials/repair-preview",
        json={"expected_revision": revision},
    ).json()
    from deeptutor.subjects import material_repair

    original = material_repair._copy_atomic
    calls = {"n": 0}

    def fail_second(source, target):
        calls["n"] += 1
        if calls["n"] == 2:
            raise OSError("injected copy failure")
        return original(source, target)

    monkeypatch.setattr(material_repair, "_copy_atomic", fail_second)
    response = wb_client.post(
        f"/api/v1/subjects/{wb_subject.subject_id}/materials/repair",
        json={
            "request_id": str(uuid.uuid4()),
            "expected_revision": revision,
            "preview_revision": preview["preview_revision"],
            "action": "sync_raw_from_materials",
        },
    )
    assert response.status_code == 500
    assert (kb / "raw" / "same.txt").read_text(encoding="utf-8") == previous
    assert not (kb / "raw" / "missing.txt").exists()


def test_repair_request_id_is_idempotent(wb_client, wb_subject):
    _legacy(wb_subject)
    revision = _revision(wb_client, wb_subject)
    preview = wb_client.post(
        f"/api/v1/subjects/{wb_subject.subject_id}/materials/repair-preview",
        json={"expected_revision": revision},
    ).json()
    request_id = str(uuid.uuid4())
    payload = {
        "request_id": request_id,
        "expected_revision": revision,
        "preview_revision": preview["preview_revision"],
        "action": "sync_raw_from_materials",
    }
    first = wb_client.post(f"/api/v1/subjects/{wb_subject.subject_id}/materials/repair", json=payload)
    second = wb_client.post(f"/api/v1/subjects/{wb_subject.subject_id}/materials/repair", json=payload)
    assert first.status_code == second.status_code == 200
    assert second.json()["duplicate"] is True
    assert second.json()["repaired"] == first.json()["repaired"]
