"""SUB-MAT1 presentation metadata and flat project behavior."""

from __future__ import annotations

import json
from pathlib import Path
import uuid

from deeptutor.subjects import material_presentation, store, uploads


def _release(subject, kb_name: str = "textbook-kb") -> None:
    uploads.reset_registry_for_tests()
    try:
        uploads.clear_reservation(Path(subject.knowledge_bases) / kb_name)
    except Exception:
        pass


def _rev(client, subject) -> str:
    return client.get(f"/api/v1/subjects/{subject.subject_id}").json()["revision"]


def _meta_rev(client, subject) -> str:
    return client.get(f"/api/v1/subjects/{subject.subject_id}/material-items").json()["revision"]


def _upload(client, subject, specs, *, kind="textbook", metadata=None, new_item=None, item_id=None, item_rev=None, request_id=None):
    data = {
        "kind": kind,
        "request_id": request_id or str(uuid.uuid4()),
        "expected_revision": _rev(client, subject),
    }
    if metadata is not None:
        data["file_metadata_json"] = json.dumps(metadata)
    if new_item is not None:
        data["new_item"] = json.dumps(new_item)
    if item_id:
        data["item_id"] = item_id
        data["item_expected_revision"] = item_rev or ""
    return client.post(
        f"/api/v1/subjects/{subject.subject_id}/materials/upload",
        files=[("files", (name, body, mime)) for name, body, mime in specs],
        data=data,
    )


def _create_item(client, subject, *, kind, title, note, ids, expected=None, request_id=None):
    return client.post(
        f"/api/v1/subjects/{subject.subject_id}/material-items",
        json={
            "request_id": request_id or str(uuid.uuid4()),
            "expected_meta_revision": expected or _meta_rev(client, subject),
            "kind": kind,
            "title": title,
            "note": note,
            "material_ids": ids,
        },
    )


def test_reads_do_not_create_presentation_file(wb_client, wb_subject, no_worker):
    _release(wb_subject)
    subject_dir = store.subject_dir(wb_subject.subject_id)
    before = sorted(path.relative_to(subject_dir).as_posix() for path in subject_dir.rglob("*"))
    base = f"/api/v1/subjects/{wb_subject.subject_id}"
    assert wb_client.get(base).status_code == 200
    assert wb_client.get(f"{base}/materials").status_code == 200
    assert wb_client.get(f"{base}/material-items").status_code == 200
    after = sorted(path.relative_to(subject_dir).as_posix() for path in subject_dir.rglob("*"))
    assert after == before
    assert not (subject_dir / "subject_materials_meta.json").exists()


def test_display_name_and_note_persist_without_touching_content(wb_client, wb_subject, no_worker):
    response = _upload(wb_client, wb_subject, [("chapter.txt", b"content", "text/plain")])
    assert response.status_code == 202, response.text
    material = response.json()["materials"][0]
    _release(wb_subject)
    before_revision = _rev(wb_client, wb_subject)
    path = Path(wb_subject.materials) / "textbook" / "chapter.txt"
    before_bytes = path.read_bytes()
    meta_revision = _meta_rev(wb_client, wb_subject)
    updated = wb_client.patch(
        f"/api/v1/subjects/{wb_subject.subject_id}/materials/{material['material_id']}/presentation",
        json={
            "request_id": str(uuid.uuid4()),
            "expected_meta_revision": meta_revision,
            "display_name": "第一章 线性代数",
            "note": "课堂作业前的阅读材料",
        },
    )
    assert updated.status_code == 200, updated.text
    body = updated.json()
    assert body["meta_revision"] != meta_revision
    detail = wb_client.get(
        f"/api/v1/subjects/{wb_subject.subject_id}/materials/{material['material_id']}"
    ).json()
    assert detail["filename"] == "chapter.txt"
    assert detail["presentation"]["display_name"] == "第一章 线性代数"
    assert detail["presentation"]["note"] == "课堂作业前的阅读材料"
    assert detail["revision"] == material["revision"]
    assert _rev(wb_client, wb_subject) == before_revision
    assert path.read_bytes() == before_bytes

    stale = wb_client.patch(
        f"/api/v1/subjects/{wb_subject.subject_id}/materials/{material['material_id']}/presentation",
        json={
            "request_id": str(uuid.uuid4()),
            "expected_meta_revision": meta_revision,
            "note": "stale",
        },
    )
    assert stale.status_code == 409
    cleared = wb_client.patch(
        f"/api/v1/subjects/{wb_subject.subject_id}/materials/{material['material_id']}/presentation",
        json={
            "request_id": str(uuid.uuid4()),
            "expected_meta_revision": body["meta_revision"],
            "display_name": None,
        },
    )
    assert cleared.status_code == 200
    assert cleared.json()["presentation"]["display_name"] is None
    assert cleared.json()["presentation"]["note"] == "课堂作业前的阅读材料"


def test_project_crud_reorder_and_dissolve_keep_files(wb_client, wb_subject, no_worker):
    specs = [("a.txt", b"A", "text/plain"), ("b.txt", b"B", "text/plain"), ("c.txt", b"C", "text/plain")]
    uploaded = _upload(wb_client, wb_subject, specs)
    assert uploaded.status_code == 202, uploaded.text
    first, second, third = uploaded.json()["materials"]
    _release(wb_subject)
    catalog_before = _rev(wb_client, wb_subject)
    created = _create_item(
        wb_client, wb_subject, kind="textbook", title="作业1", note="第一章",
        ids=[second["material_id"], first["material_id"]],
    )
    assert created.status_code == 201, created.text
    item = created.json()["item"]
    assert [row["material_id"] for row in item["members"]] == [second["material_id"], first["material_id"]]
    assert item["note"] == "第一章"
    meta_revision = created.json()["meta_revision"]

    renamed = wb_client.patch(
        f"/api/v1/subjects/{wb_subject.subject_id}/material-items/{item['item_id']}",
        json={
            "request_id": str(uuid.uuid4()),
            "expected_meta_revision": meta_revision,
            "title": "作业1（改）",
            "note": "备注也改",
            "material_ids": [first["material_id"], second["material_id"]],
        },
    )
    assert renamed.status_code == 200, renamed.text
    assert renamed.json()["item"]["title"] == "作业1（改）"
    assert [row["material_id"] for row in renamed.json()["item"]["members"]] == [first["material_id"], second["material_id"]]
    meta_revision = renamed.json()["meta_revision"]

    second_item = _create_item(
        wb_client, wb_subject, kind="textbook", title="作业2", note="",
        ids=[third["material_id"]],
    )
    assert second_item.status_code == 201
    duplicate = wb_client.patch(
        f"/api/v1/subjects/{wb_subject.subject_id}/material-items/{item['item_id']}",
        json={
            "request_id": str(uuid.uuid4()),
            "expected_meta_revision": second_item.json()["meta_revision"],
            "position": 1,
        },
    )
    assert duplicate.status_code == 200
    assert duplicate.json()["item"]["position"] == 1
    assert duplicate.json()["meta_revision"] != meta_revision

    dissolved = wb_client.request(
        "DELETE",
        f"/api/v1/subjects/{wb_subject.subject_id}/material-items/{item['item_id']}",
        json={
            "request_id": str(uuid.uuid4()),
            "expected_meta_revision": duplicate.json()["meta_revision"],
        },
    )
    assert dissolved.status_code == 200, dissolved.text
    assert set(dissolved.json()["kept_material_ids"]) == {first["material_id"], second["material_id"]}
    listed = wb_client.get(f"/api/v1/subjects/{wb_subject.subject_id}/materials?limit=100").json()
    textbook_ids = {row["material_id"] for row in listed["items"] if row["kind"] == "textbook"}
    assert textbook_ids == {first["material_id"], second["material_id"], third["material_id"]}
    items = wb_client.get(f"/api/v1/subjects/{wb_subject.subject_id}/material-items").json()
    assert [row["title"] for row in items["items"]] == ["作业2"]
    assert _rev(wb_client, wb_subject) == catalog_before
    for material in (first, second, third):
        detail = wb_client.get(
            f"/api/v1/subjects/{wb_subject.subject_id}/materials/{material['material_id']}"
        ).json()
        assert detail["sha256"] == material["sha256"]
        assert detail["revision"] == material["revision"]
        assert detail["filename"] == material["filename"]


def test_cross_subject_item_is_not_visible(wb_client, wb_subject, wb_subject_b, no_worker):
    uploaded = _upload(wb_client, wb_subject, [("a.txt", b"A", "text/plain")])
    material = uploaded.json()["materials"][0]
    _release(wb_subject)
    created = _create_item(
        wb_client, wb_subject, kind="textbook", title="作业1", note="", ids=[material["material_id"]]
    )
    assert created.status_code == 201
    item_id = created.json()["item"]["item_id"]
    other = wb_client.get(f"/api/v1/subjects/{wb_subject_b.subject_id}/material-items/{item_id}")
    assert other.status_code == 404
    assert other.json()["error"]["code"] == "workbench_material_not_found"


def test_project_rejects_cross_kind_and_double_membership(wb_client, wb_subject, no_worker):
    grade = _upload(wb_client, wb_subject, [("grade.txt", b"G", "text/plain")], kind="textbook")
    slides = _upload(wb_client, wb_subject, [("slides.txt", b"S", "text/plain")], kind="ppt")
    assert grade.status_code == 202 and slides.status_code == 202
    a = grade.json()["materials"][0]
    b = slides.json()["materials"][0]
    _release(wb_subject, "textbook-kb")
    _release(wb_subject, "ppt-kb")
    bad = _create_item(wb_client, wb_subject, kind="textbook", title="坏项目", note="", ids=[a["material_id"], b["material_id"]])
    assert bad.status_code == 400, bad.text
    good = _create_item(wb_client, wb_subject, kind="textbook", title="作业1", note="", ids=[a["material_id"]])
    assert good.status_code == 201
    again = _create_item(wb_client, wb_subject, kind="textbook", title="作业2", note="", ids=[a["material_id"]])
    assert again.status_code == 400


def test_stale_project_revision_and_idempotent_replay(wb_client, wb_subject, no_worker):
    uploaded = _upload(wb_client, wb_subject, [("x.txt", b"X", "text/plain")])
    material = uploaded.json()["materials"][0]
    _release(wb_subject)
    request_id = str(uuid.uuid4())
    expected = _meta_rev(wb_client, wb_subject)
    first = _create_item(
        wb_client, wb_subject, kind="textbook", title="作业1", note="", ids=[material["material_id"]],
        expected=expected, request_id=request_id,
    )
    assert first.status_code == 201
    assert first.json()["duplicate"] is False
    replay = _create_item(
        wb_client, wb_subject, kind="textbook", title="作业1", note="", ids=[material["material_id"]],
        expected=expected, request_id=request_id,
    )
    assert replay.status_code == 201
    assert replay.json()["duplicate"] is True
    assert replay.json()["item"]["item_id"] == first.json()["item"]["item_id"]
    items = wb_client.get(f"/api/v1/subjects/{wb_subject.subject_id}/material-items").json()
    assert len(items["items"]) == 1
    stale = _create_item(
        wb_client, wb_subject, kind="textbook", title="作业2", note="", ids=[material["material_id"]],
        expected=expected,
    )
    assert stale.status_code == 409


def test_deleted_member_is_filtered_with_warning_and_metadata_survives(wb_client, wb_subject, no_worker):
    uploaded = _upload(wb_client, wb_subject, [("keep.txt", b"K", "text/plain"), ("gone.txt", b"G", "text/plain")])
    keep, gone = uploaded.json()["materials"]
    _release(wb_subject)
    created = _create_item(
        wb_client, wb_subject, kind="textbook", title="作业1", note="",
        ids=[keep["material_id"], gone["material_id"]],
    )
    assert created.status_code == 201
    item = created.json()["item"]
    deleted = wb_client.request(
        "DELETE",
        f"/api/v1/subjects/{wb_subject.subject_id}/materials/{gone['material_id']}",
        json={
            "request_id": str(uuid.uuid4()),
            "expected_revision": _rev(wb_client, wb_subject),
            "expected_material_revision": gone["revision"],
        },
    )
    assert deleted.status_code == 200, deleted.text
    listed = wb_client.get(f"/api/v1/subjects/{wb_subject.subject_id}/material-items").json()
    row = next(value for value in listed["items"] if value["item_id"] == item["item_id"])
    assert [member["material_id"] for member in row["members"]] == [keep["material_id"]]
    assert row["missing_member_ids"] == [gone["material_id"]]
    assert row["missing_count"] == 1
    # The no_worker fixture leaves the deletion's exclusive rebuild lease queued.
    # Simulate finishing that worker before editing; a live exclusive lease must block writes.
    _release(wb_subject)
    # Editing the title after a member tombstone must not reject or silently rewrite history.
    patched = wb_client.patch(
        f"/api/v1/subjects/{wb_subject.subject_id}/material-items/{item['item_id']}",
        json={
            "request_id": str(uuid.uuid4()),
            "expected_meta_revision": listed["revision"],
            "title": "作业1历史",
        },
    )
    assert patched.status_code == 200, patched.text
    assert patched.json()["item"]["missing_member_ids"] == [gone["material_id"]]


def test_corrupt_metadata_is_rejected_not_reset(wb_client, wb_subject, no_worker):
    path = material_presentation.meta_path(wb_subject.subject_id)
    path.write_text('{"schema_version":1,"revision":"x","files":[],"items":[]}', encoding="utf-8")
    response = wb_client.get(f"/api/v1/subjects/{wb_subject.subject_id}/material-items")
    assert response.status_code == 500
    assert path.exists()


def test_export_contains_presentation_without_paths(wb_client, wb_subject, no_worker):
    import zipfile

    from deeptutor.subjects import export_bundle

    uploaded = _upload(wb_client, wb_subject, [("export.txt", b"EXPORT", "text/plain")])
    material = uploaded.json()["materials"][0]
    _release(wb_subject)
    wb_client.patch(
        f"/api/v1/subjects/{wb_subject.subject_id}/materials/{material['material_id']}/presentation",
        json={
            "request_id": str(uuid.uuid4()),
            "expected_meta_revision": _meta_rev(wb_client, wb_subject),
            "display_name": "导出显示名",
            "note": "导出备注",
        },
    )
    created = _create_item(
        wb_client, wb_subject, kind="textbook", title="作业1", note="导出项目",
        ids=[material["material_id"]],
    )
    assert created.status_code == 201
    result = export_bundle.export_subject_bundle(wb_subject.subject_id)
    with zipfile.ZipFile(result["zip_path"]) as archive:
        payload = json.loads(archive.read("learning/subject_materials_meta.json"))
        assert payload["items"][0]["title"] == "作业1"
        assert payload["files"][material["material_id"]]["display_name"] == "导出显示名"
        assert "storage" not in json.dumps(payload)
        assert str(wb_subject.root) not in json.dumps(payload)
