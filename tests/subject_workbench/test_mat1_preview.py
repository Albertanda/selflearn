"""SUB-MAT1 read-only full text preview, ordering and bound cursors."""

from __future__ import annotations

import json
from pathlib import Path
import uuid

from deeptutor.subjects import store, uploads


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


def _upload(client, subject, specs, metadata=None, new_item=None):
    data = {
        "kind": "textbook",
        "request_id": str(uuid.uuid4()),
        "expected_revision": _rev(client, subject),
    }
    if metadata is not None:
        data["file_metadata_json"] = json.dumps(metadata)
    if new_item is not None:
        data["new_item"] = json.dumps(new_item)
    return client.post(
        f"/api/v1/subjects/{subject.subject_id}/materials/upload",
        files=[("files", (name, body, mime)) for name, body, mime in specs],
        data=data,
    )


def _create_item(client, subject, ids, title="作业1"):
    return client.post(
        f"/api/v1/subjects/{subject.subject_id}/material-items",
        json={
            "request_id": str(uuid.uuid4()),
            "expected_meta_revision": _meta_rev(client, subject),
            "kind": "textbook",
            "title": title,
            "note": "项目备注",
            "material_ids": ids,
        },
    )


def _all_material_blocks(client, subject, material_id, limit=40):
    cursor = None
    out = []
    pages = 0
    while True:
        suffix = f"&cursor={cursor}" if cursor else ""
        response = client.get(
            f"/api/v1/subjects/{subject.subject_id}/materials/{material_id}/text-preview?limit={limit}{suffix}"
        )
        assert response.status_code == 200, response.text
        body = response.json()
        out.extend(body["blocks"])
        pages += 1
        cursor = body["next_cursor"]
        if not cursor:
            return out, pages, body


def test_material_full_pagination_and_read_only_no_write(wb_client, wb_subject, no_worker):
    paragraphs = [f"第{i}段：$x_{{{i}}}^2 + \\frac{{1}}{{2}}$" for i in range(1, 121)]
    body = ("\n\n".join(paragraphs) + "\n").encode("utf-8")
    uploaded = _upload(wb_client, wb_subject, [("long.txt", body, "text/plain")])
    assert uploaded.status_code == 202, uploaded.text
    material = uploaded.json()["materials"][0]
    _release(wb_subject)
    subject_dir = store.subject_dir(wb_subject.subject_id)
    before = sorted(path.relative_to(subject_dir).as_posix() for path in subject_dir.rglob("*"))
    blocks, pages, last = _all_material_blocks(wb_client, wb_subject, material["material_id"])
    assert len(blocks) == 120
    assert pages >= 3
    assert last["total_blocks"] == 120
    assert last["total_chars"] == sum(len(row["text"]) for row in blocks)
    assert [block["text"] for block in blocks] == paragraphs
    assert last["status"] == "available"
    assert last["text_revision"].startswith("auto_")
    assert last["read_only_reason"] is None
    assert last["origin"] == "plain_text"
    assert all(not row["presentation"]["display_name"] for row in [material])
    after = sorted(path.relative_to(subject_dir).as_posix() for path in subject_dir.rglob("*"))
    assert after == before
    # No parse cache or text revision was created by reading.
    assert not any("text_revisions" in value or "parse_cache" in value for value in after)


def test_missing_text_is_explicit_and_does_not_parse(wb_client, wb_subject, no_worker):
    fake_pdf = b"%PDF-1.4\n% synthetic no parser artifact\n"
    uploaded = _upload(
        wb_client,
        wb_subject,
        [("missing.pdf", fake_pdf, "application/pdf")],
    )
    assert uploaded.status_code == 202, uploaded.text
    material = uploaded.json()["materials"][0]
    _release(wb_subject, "textbook-kb")
    before = sorted(path.as_posix() for path in Path(wb_subject.root).rglob("*"))
    response = wb_client.get(
        f"/api/v1/subjects/{wb_subject.subject_id}/materials/{material['material_id']}/text-preview"
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["status"] == "unavailable"
    assert body["blocks"] == []
    assert body["next_cursor"] is None
    assert "text_unavailable" in body["quality_reasons"]
    assert body["read_only_reason"] == "text_unavailable"
    after = sorted(path.as_posix() for path in Path(wb_subject.root).rglob("*"))
    assert after == before


def test_item_preview_orders_all_files_and_keeps_missing_placeholder(wb_client, wb_subject, no_worker):
    first_text = "\n\n".join(f"文件一-{i}" for i in range(1, 71))
    second_text = "\n\n".join(f"文件二-{i}" for i in range(1, 56))
    uploaded = _upload(
        wb_client,
        wb_subject,
        [
            ("first.md", first_text.encode(), "text/markdown"),
            ("second.md", second_text.encode(), "text/markdown"),
            ("third.pdf", b"%PDF-1.4\n% no text artifact\n", "application/pdf"),
        ],
        metadata=[
            {"file_index": 0, "display_name": "第一份"},
            {"file_index": 1, "display_name": "第二份"},
        ],
    )
    assert uploaded.status_code == 202, uploaded.text
    first, second, third = uploaded.json()["materials"]
    _release(wb_subject, "textbook-kb")
    created = _create_item(
        wb_client, wb_subject, [second["material_id"], first["material_id"], third["material_id"]]
    )
    assert created.status_code == 201, created.text
    item = created.json()["item"]
    cursor = None
    sections: list[dict] = []
    blocks: list[dict] = []
    pages = 0
    while True:
        suffix = f"&cursor={cursor}" if cursor else ""
        response = wb_client.get(
            f"/api/v1/subjects/{wb_subject.subject_id}/material-items/{item['item_id']}/text-preview?limit=25{suffix}"
        )
        assert response.status_code == 200, response.text
        body = response.json()
        pages += 1
        sections.extend(body["sections"])
        for section in body["sections"]:
            blocks.extend(section["blocks"])
        cursor = body["next_cursor"]
        if not cursor:
            break
    assert pages >= 6
    assert body["total_blocks"] == 125
    # Every block is present exactly once and file order follows the member list.
    assert [row["text"] for row in blocks] == [f"文件二-{i}" for i in range(1, 56)] + [f"文件一-{i}" for i in range(1, 71)]
    assert [row["material_id"] for row in body["members"]] == [second["material_id"], first["material_id"], third["material_id"]]
    assert body["sections"][-1]["material_id"] == third["material_id"]
    assert body["sections"][-1]["placeholder"] is True
    assert body["sections"][-1]["placeholder_reason"] == "text_unavailable"
    assert body["sections"][-1]["blocks"] == []
    assert body["read_only_reason"] == "text_unavailable"
    assert body["total_units"] == 126


def test_item_cursor_is_409_after_reorder_or_content_change(wb_client, wb_subject, no_worker):
    uploaded = _upload(
        wb_client,
        wb_subject,
        [("a.txt", b"A", "text/plain"), ("b.txt", b"B", "text/plain")],
    )
    a, b = uploaded.json()["materials"]
    _release(wb_subject)
    created = _create_item(wb_client, wb_subject, [a["material_id"], b["material_id"]])
    item = created.json()["item"]
    first_page = wb_client.get(
        f"/api/v1/subjects/{wb_subject.subject_id}/material-items/{item['item_id']}/text-preview?limit=1"
    ).json()
    assert first_page["next_cursor"]
    # Reorder the members using the project revision returned by create.
    patched = wb_client.patch(
        f"/api/v1/subjects/{wb_subject.subject_id}/material-items/{item['item_id']}",
        json={
            "request_id": str(uuid.uuid4()),
            "expected_meta_revision": created.json()["meta_revision"],
            "material_ids": [b["material_id"], a["material_id"]],
        },
    )
    assert patched.status_code == 200, patched.text
    stale = wb_client.get(
        f"/api/v1/subjects/{wb_subject.subject_id}/material-items/{item['item_id']}/text-preview"
        f"?limit=1&cursor={first_page['next_cursor']}"
    )
    assert stale.status_code == 409
    assert stale.json()["error"]["code"] == "workbench_revision_conflict"

    # A same-name replacement changes the material revision and invalidates a
    # material preview cursor while keeping the material identity.
    material_page = wb_client.get(
        f"/api/v1/subjects/{wb_subject.subject_id}/materials/{a['material_id']}/text-preview?limit=1"
    )
    # A one-block plain text file has no next cursor; make a second file page
    # with several blocks to exercise the content-version branch.
    long_upload = _upload(
        wb_client,
        wb_subject,
        [("long.txt", ("p1\n\np2\n\np3").encode(), "text/plain")],
    )
    assert long_upload.status_code == 202
    long_material = long_upload.json()["materials"][0]
    _release(wb_subject)
    long_first = wb_client.get(
        f"/api/v1/subjects/{wb_subject.subject_id}/materials/{long_material['material_id']}/text-preview?limit=1"
    ).json()
    assert long_first["next_cursor"]
    replaced = wb_client.post(
        f"/api/v1/subjects/{wb_subject.subject_id}/materials/upload",
        files=[("files", ("long.txt", b"new-1\n\nnew-2\n\nnew-3", "text/plain"))],
        data={
            "kind": "textbook",
            "request_id": str(uuid.uuid4()),
            "expected_revision": _rev(wb_client, wb_subject),
            "replacements": json.dumps([{
                "file_index": 0,
                "material_id": long_material["material_id"],
                "expected_material_revision": long_material["revision"],
            }]),
        },
    )
    assert replaced.status_code == 202, replaced.text
    stale_material = wb_client.get(
        f"/api/v1/subjects/{wb_subject.subject_id}/materials/{long_material['material_id']}/text-preview"
        f"?limit=1&cursor={long_first['next_cursor']}"
    )
    assert stale_material.status_code == 409


def test_deleted_member_stays_as_ordered_placeholder(wb_client, wb_subject, no_worker):
    uploaded = _upload(
        wb_client,
        wb_subject,
        [("keep.txt", b"keep", "text/plain"), ("gone.txt", b"gone", "text/plain")],
    )
    keep, gone = uploaded.json()["materials"]
    _release(wb_subject)
    created = _create_item(wb_client, wb_subject, [gone["material_id"], keep["material_id"]])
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
    preview = wb_client.get(
        f"/api/v1/subjects/{wb_subject.subject_id}/material-items/{item['item_id']}/text-preview"
    )
    assert preview.status_code == 200, preview.text
    body = preview.json()
    assert body["missing_member_ids"] == [gone["material_id"]]
    assert [row["material_id"] for row in body["members"]] == [gone["material_id"], keep["material_id"]]
    assert body["members"][0]["status"] == "missing"
    assert body["sections"][0]["material_id"] == gone["material_id"]
    assert body["sections"][0]["placeholder"] is True
    assert body["sections"][0]["placeholder_reason"] == "material_deleted"
    assert body["sections"][1]["material_id"] == keep["material_id"]
    assert [block["text"] for block in body["sections"][1]["blocks"]] == ["keep"]
