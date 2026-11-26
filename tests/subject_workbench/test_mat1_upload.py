"""SUB-MAT1 upload binding for per-file presentation and project membership."""

from __future__ import annotations

import json
from pathlib import Path
import uuid

from deeptutor.subjects import material_catalog, material_presentation, uploads


def _release(subject, kb_name="textbook-kb"):
    uploads.reset_registry_for_tests()
    try:
        uploads.clear_reservation(Path(subject.knowledge_bases) / kb_name)
    except Exception:
        pass


def _rev(client, subject):
    return client.get(f"/api/v1/subjects/{subject.subject_id}").json()["revision"]


def _meta_rev(client, subject):
    return client.get(f"/api/v1/subjects/{subject.subject_id}/material-items").json()["revision"]


def _upload(client, subject, specs, *, kind="textbook", metadata=None, new_item=None, item=None, request_id=None):
    data = {
        "kind": kind,
        "request_id": request_id or str(uuid.uuid4()),
        "expected_revision": _rev(client, subject),
    }
    if metadata is not None:
        data["file_metadata_json"] = json.dumps(metadata)
    if new_item is not None:
        data["new_item"] = json.dumps(new_item)
    if item is not None:
        data["item_id"] = item["item_id"]
        data["item_expected_revision"] = item["revision"]
    return client.post(
        f"/api/v1/subjects/{subject.subject_id}/materials/upload",
        files=[("files", (name, body, mime)) for name, body, mime in specs],
        data=data,
    )


def test_file_metadata_binds_by_index_and_new_item_has_upload_order(
    wb_client, wb_subject, no_worker
):
    response = _upload(
        wb_client,
        wb_subject,
        [("b.txt", b"B", "text/plain"), ("a.txt", b"A", "text/plain")],
        metadata=[
            {"file_index": 0, "display_name": "第二份", "note": "备注 B"},
            {"file_index": 1, "display_name": "第一份"},
        ],
        new_item={"title": "作业1", "note": "两图作业"},
    )
    assert response.status_code == 202, response.text
    body = response.json()
    assert [row["filename"] for row in body["materials"]] == ["b.txt", "a.txt"]
    assert [row["presentation"]["display_name"] for row in body["materials"]] == ["第二份", "第一份"]
    assert body["materials"][0]["presentation"]["note"] == "备注 B"
    item = body["metadata"]["item"]
    assert item["title"] == "作业1"
    assert [member["material_id"] for member in item["members"]] == [
        body["materials"][0]["material_id"], body["materials"][1]["material_id"]
    ]
    assert item["note"] == "两图作业"

    # The presentation is a projection, not a path rename.
    assert (Path(wb_subject.materials) / "textbook" / "b.txt").read_bytes() == b"B"
    detail = wb_client.get(
        f"/api/v1/subjects/{wb_subject.subject_id}/materials/{body['materials'][0]['material_id']}"
    ).json()
    assert detail["filename"] == "b.txt"
    assert detail["presentation"]["display_name"] == "第二份"


def test_same_name_replacement_preserves_presentation_and_membership(
    wb_client, wb_subject, no_worker
):
    first = _upload(
        wb_client,
        wb_subject,
        [("same.txt", b"one", "text/plain")],
        metadata=[{"file_index": 0, "display_name": "旧显示名", "note": "旧备注"}],
        new_item={"title": "作业1", "note": ""},
    )
    assert first.status_code == 202, first.text
    material = first.json()["materials"][0]
    item = first.json()["metadata"]["item"]
    _release(wb_subject)
    conflict = _upload(wb_client, wb_subject, [("same.txt", b"two", "text/plain")])
    assert conflict.status_code == 409

    replaced = wb_client.post(
        f"/api/v1/subjects/{wb_subject.subject_id}/materials/upload",
        files=[("files", ("same.txt", b"two", "text/plain"))],
        data={
            "kind": "textbook",
            "request_id": str(uuid.uuid4()),
            "expected_revision": _rev(wb_client, wb_subject),
            "replacements": json.dumps([{
                "file_index": 0,
                "material_id": material["material_id"],
                "expected_material_revision": material["revision"],
            }]),
        },
    )
    assert replaced.status_code == 202, replaced.text
    updated = replaced.json()["materials"][0]
    assert updated["material_id"] == material["material_id"]
    assert updated["revision"] != material["revision"]
    assert updated["presentation"]["display_name"] == "旧显示名"
    assert updated["presentation"]["note"] == "旧备注"
    items = replaced.json()["items"]
    assert len(items) == 1
    assert items[0]["item_id"] == item["item_id"]
    assert [row["material_id"] for row in items[0]["members"]] == [material["material_id"]]


def test_join_existing_project_and_stale_item_revision(wb_client, wb_subject, no_worker):
    first = _upload(
        wb_client,
        wb_subject,
        [("one.txt", b"1", "text/plain")],
        new_item={"title": "作业1", "note": ""},
    )
    assert first.status_code == 202
    item = first.json()["metadata"]["item"]
    _release(wb_subject)
    stale = _upload(
        wb_client,
        wb_subject,
        [("two.txt", b"2", "text/plain")],
        item={"item_id": item["item_id"], "revision": "itmrev_stale"},
    )
    assert stale.status_code == 409
    _release(wb_subject)
    # The failed request must not leave a second file or project member behind.
    listed_before = wb_client.get(f"/api/v1/subjects/{wb_subject.subject_id}/materials?limit=100").json()
    assert {row["filename"] for row in listed_before["items"] if row["kind"] == "textbook"} == {"one.txt"}
    joined = _upload(
        wb_client,
        wb_subject,
        [("two.txt", b"2", "text/plain")],
        metadata=[{"file_index": 0, "display_name": "第二份"}],
        item=item,
    )
    assert joined.status_code == 202, joined.text
    updated = joined.json()["metadata"]["item"]
    assert [row["material_id"] for row in updated["members"]] == [
        item["members"][0]["material_id"], joined.json()["materials"][0]["material_id"]
    ]
    assert joined.json()["materials"][0]["presentation"]["display_name"] == "第二份"


def test_duplicate_upload_request_preserves_item_and_metadata(wb_client, wb_subject, no_worker):
    request_id = str(uuid.uuid4())
    revision = _rev(wb_client, wb_subject)
    data = {
        "kind": "textbook",
        "request_id": request_id,
        "expected_revision": revision,
        "file_metadata_json": json.dumps([{"file_index": 0, "display_name": "唯一", "note": "保留"}]),
        "new_item": json.dumps({"title": "作业1", "note": ""}),
    }
    first = wb_client.post(
        f"/api/v1/subjects/{wb_subject.subject_id}/materials/upload",
        files=[("files", ("same.txt", b"same", "text/plain"))],
        data=data,
    )
    assert first.status_code == 202, first.text
    _release(wb_subject)
    replay = wb_client.post(
        f"/api/v1/subjects/{wb_subject.subject_id}/materials/upload",
        files=[("files", ("same.txt", b"same", "text/plain"))],
        data=data,
    )
    assert replay.status_code == 202, replay.text
    assert replay.json()["duplicate"] is True
    assert replay.json()["materials"][0]["material_id"] == first.json()["materials"][0]["material_id"]
    assert replay.json()["materials"][0]["presentation"]["display_name"] == "唯一"
    items = wb_client.get(f"/api/v1/subjects/{wb_subject.subject_id}/material-items").json()["items"]
    assert len(items) == 1
    assert len(items[0]["members"]) == 1


def test_invalid_metadata_and_project_inputs_are_rejected(wb_client, wb_subject, no_worker):
    bad_index = _upload(
        wb_client, wb_subject, [("a.txt", b"A", "text/plain")],
        metadata=[{"file_index": 1, "display_name": "x"}],
    )
    assert bad_index.status_code == 400
    duplicate = _upload(
        wb_client, wb_subject, [("a.txt", b"A", "text/plain")],
        metadata=[{"file_index": 0}, {"file_index": 0, "note": "x"}],
    )
    assert duplicate.status_code == 400
    both = wb_client.post(
        f"/api/v1/subjects/{wb_subject.subject_id}/materials/upload",
        files=[("files", ("a.txt", b"A", "text/plain"))],
        data={
            "kind": "textbook",
            "request_id": str(uuid.uuid4()),
            "expected_revision": _rev(wb_client, wb_subject),
            "file_metadata_json": json.dumps([]),
            "new_item": json.dumps({"title": "作业1"}),
            "item_id": "itm_missing",
            "item_expected_revision": "itmrev_missing",
        },
    )
    assert both.status_code == 400


def test_catalog_failure_rolls_back_new_presentation_file(
    wb_client, wb_subject, no_worker, monkeypatch
):
    # First establish a metadata snapshot, then force only the catalog JSON
    # write to fail.  The presentation write that precedes it must be restored.
    initial = _upload(
        wb_client, wb_subject, [("one.txt", b"1", "text/plain")],
        metadata=[{"file_index": 0, "display_name": "One"}],
    )
    assert initial.status_code == 202, initial.text
    _release(wb_subject)
    before = material_presentation.meta_path(wb_subject.subject_id).read_bytes()
    original = material_catalog.json_store.atomic_write_object
    failed_once = False

    def fail_catalog(path, payload):
        nonlocal failed_once
        if Path(path).name == material_catalog.CATALOG_NAME and not failed_once:
            failed_once = True
            raise OSError("injected catalog failure after presentation write")
        return original(path, payload)

    monkeypatch.setattr(material_catalog.json_store, "atomic_write_object", fail_catalog)
    failed = _upload(
        wb_client, wb_subject, [("two.txt", b"2", "text/plain")],
        metadata=[{"file_index": 0, "display_name": "Two"}],
        new_item={"title": "作业2", "note": ""},
    )
    assert failed.status_code == 500, failed.text
    assert material_presentation.meta_path(wb_subject.subject_id).read_bytes() == before
    listed = wb_client.get(f"/api/v1/subjects/{wb_subject.subject_id}/materials?limit=100").json()
    assert {row["filename"] for row in listed["items"] if row["kind"] == "textbook"} == {"one.txt"}
    items = wb_client.get(f"/api/v1/subjects/{wb_subject.subject_id}/material-items").json()["items"]
    assert items == []
    assert not (Path(wb_subject.materials) / "textbook" / "two.txt").exists()
