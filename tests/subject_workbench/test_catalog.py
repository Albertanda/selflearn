"""SUB-R1-02: legacy projection, stable identity and first-write initialization."""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import uuid

from deeptutor.subjects import material_catalog, store


def _write(path: Path, payload) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def _legacy(subject, *, status="error", raw=True):
    materials = Path(subject.materials) / "textbook"
    materials.mkdir(parents=True, exist_ok=True)
    (materials / "same.pdf").write_bytes(b"%PDF-1.4 legacy fixture")
    _write(Path(subject.root) / "knowledge.json", [{"kb_name": "textbook-kb", "type": "textbook", "documents": 1}])
    kb = Path(subject.knowledge_bases) / "textbook-kb"
    (kb / "raw").mkdir(parents=True, exist_ok=True)
    if raw:
        (kb / "raw" / "same.pdf").write_bytes(b"%PDF-1.4 legacy fixture")
    _write(
        Path(subject.knowledge_bases) / "kb_config.json",
        {"knowledge_bases": {"textbook-kb": {"status": status}}},
    )
    return kb


def _inventory(root: Path) -> dict:
    out = {}
    for path in sorted(root.rglob("*")):
        rel = path.relative_to(root).as_posix()
        info = path.lstat()
        out[rel] = (info.st_mode, info.st_size, info.st_mtime_ns)
    return out


def test_two_gets_return_stable_projection_without_writing(wb_client, wb_subject):
    _legacy(wb_subject)
    before = _inventory(Path(wb_subject.root))
    first = wb_client.get(f"/api/v1/subjects/{wb_subject.subject_id}/materials")
    second = wb_client.get(f"/api/v1/subjects/{wb_subject.subject_id}/materials")
    assert first.status_code == second.status_code == 200
    assert first.json() == second.json()
    assert first.json()["revision"].startswith("legacy:")
    rows = first.json()["items"]
    legacy = [row for row in rows if row["filename"] == "same.pdf"]
    assert len(legacy) == 1
    assert legacy[0]["material_id"].startswith("mat_")
    assert legacy[0]["index_state"] == "failed"
    assert not (Path(wb_subject.root) / "materials_catalog.json").exists()
    assert _inventory(Path(wb_subject.root)) == before


def test_projection_id_is_stable_across_content_replacement_but_revision_changes(wb_client, wb_subject):
    _legacy(wb_subject)
    first = wb_client.get(f"/api/v1/subjects/{wb_subject.subject_id}/materials").json()["items"]
    target = next(row for row in first if row["filename"] == "same.pdf")
    (Path(wb_subject.materials) / "textbook" / "same.pdf").write_bytes(b"%PDF-1.4 changed")
    second = wb_client.get(f"/api/v1/subjects/{wb_subject.subject_id}/materials").json()["items"]
    changed = next(row for row in second if row["filename"] == "same.pdf")
    assert changed["material_id"] == target["material_id"]
    assert changed["revision"] != target["revision"]
    assert changed["sha256"] != target["sha256"]


def test_first_explicit_write_initializes_catalog_and_preserves_legacy(tmp_path, wb_client, wb_subject, no_worker):
    _legacy(wb_subject)
    legacy_bytes = (Path(wb_subject.materials) / "textbook" / "same.pdf").read_bytes()
    revision = wb_client.get(f"/api/v1/subjects/{wb_subject.subject_id}").json()["revision"]
    response = wb_client.post(
        f"/api/v1/subjects/{wb_subject.subject_id}/materials/upload",
        files=[("files", ("new.txt", b"new material", "text/plain"))],
        data={"kind": "textbook", "request_id": str(uuid.uuid4()), "expected_revision": revision},
    )
    assert response.status_code == 202, response.text
    catalog = material_catalog.read_catalog(wb_subject.subject_id)
    assert catalog is not None
    assert {row["filename"] for row in catalog["materials"]} >= {"same.pdf", "new.txt"}
    assert (Path(wb_subject.materials) / "textbook" / "same.pdf").read_bytes() == legacy_bytes
    # Existing old fields stay where they were.
    records = store.load_knowledge_records(wb_subject.subject_id)
    assert records[0]["kb_name"] == "textbook-kb"


def test_legacy_ids_differ_across_subject_and_category(wb_runtime, wb_subject, wb_subject_b):
    from tests.phase1 import helpers

    _legacy(wb_subject)
    _legacy(wb_subject_b)
    a = wb_client = None  # noqa: F841 - readability
    project_a = material_catalog.effective_materials(wb_subject.subject_id)[0]
    project_b = material_catalog.effective_materials(wb_subject_b.subject_id)[0]
    a_id = next(row["material_id"] for row in project_a if row["filename"] == "same.pdf")
    b_id = next(row["material_id"] for row in project_b if row["filename"] == "same.pdf")
    assert a_id != b_id
    # The same filename in another category is a different identity.
    other = material_catalog.material_id_for(wb_subject.subject_id, "ppt", "same.pdf")
    assert other != a_id


def test_symlinked_legacy_file_is_not_followed(wb_client, wb_subject):
    _legacy(wb_subject)
    outside = Path(wb_subject.root).parent / "outside-secret.txt"
    outside.write_text("SECRET", encoding="utf-8")
    link = Path(wb_subject.materials) / "textbook" / "link.txt"
    link.symlink_to(outside)
    rows = wb_client.get(f"/api/v1/subjects/{wb_subject.subject_id}/materials").json()["items"]
    assert all(row["filename"] != "link.txt" for row in rows)
    assert outside.read_text(encoding="utf-8") == "SECRET"
