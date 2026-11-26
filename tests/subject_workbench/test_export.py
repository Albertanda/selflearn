"""SUB-R1-09: catalog whitelist and read-only legacy projection in exports."""

from __future__ import annotations

import json
from pathlib import Path
import uuid
import zipfile

from deeptutor.subjects import export_bundle, json_store, uploads


def _upload(client, subject, name="lecture.txt"):
    revision = client.get(f"/api/v1/subjects/{subject.subject_id}").json()["revision"]
    response = client.post(
        f"/api/v1/subjects/{subject.subject_id}/materials/upload",
        files=[("files", (name, b"EXPORT-ME", "text/plain"))],
        data={"kind": "textbook", "request_id": str(uuid.uuid4()), "expected_revision": revision},
    )
    assert response.status_code == 202, response.text
    return response.json()


def _export(subject):
    uploads.reset_registry_for_tests()
    return export_bundle.export_subject_bundle(subject.subject_id)


def test_export_contains_catalog_and_materials_but_no_private_jobs(wb_subject, wb_client, no_worker):
    _upload(wb_client, wb_subject)
    result = _export(wb_subject)
    path = Path(result["zip_path"])
    assert path.is_file()
    with zipfile.ZipFile(path) as archive:
        assert archive.testzip() is None
        names = set(archive.namelist())
        assert "learning/materials_catalog.json" in names
        assert "learning/subject_materials_meta.json" in names
        assert "learning/material_text_revisions.json" in names
        assert "learning/materials/textbook/lecture.txt" in names
        assert "learning/knowledge.json" in names
        assert not any(name.startswith("learning/workbench_jobs") for name in names)
        assert not any(name.startswith("settings") for name in names)
        catalog = json.loads(archive.read("learning/materials_catalog.json"))
        assert any(row["filename"] == "lecture.txt" for row in catalog["materials"])
        assert catalog["schema_version"] == 1
    manifest = result["manifest"]
    assert any(row["path"] == "learning/materials_catalog.json" for row in manifest["files"])


def test_legacy_export_generates_projection_without_writing_catalog(wb_subject, wb_client):
    textbook = Path(wb_subject.materials) / "textbook"
    textbook.mkdir(parents=True, exist_ok=True)
    (textbook / "legacy.txt").write_text("LEGACY", encoding="utf-8")
    json_store.atomic_write_list(
        Path(wb_subject.root) / "knowledge.json",
        [{"kb_name": "textbook-kb", "type": "textbook", "documents": 1}],
    )
    before = (Path(wb_subject.root) / "materials_catalog.json").exists()
    result = _export(wb_subject)
    assert before is False
    assert not (Path(wb_subject.root) / "materials_catalog.json").exists()
    with zipfile.ZipFile(result["zip_path"]) as archive:
        names = set(archive.namelist())
        assert "learning/materials_catalog.json" in names
        assert "learning/material_text_revisions.json" in names
        catalog = json.loads(archive.read("learning/materials_catalog.json"))
        assert catalog["legacy_projection"] is True
        assert any(row["filename"] == "legacy.txt" for row in catalog["materials"])
