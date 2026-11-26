"""SUB-TEXT1 immutable revisions, atomic project save and stale-source rules."""

from __future__ import annotations

import json
from pathlib import Path
import uuid

from deeptutor.subjects import material_catalog, material_text, store, uploads


def _rev(client, subject):
    return client.get(f"/api/v1/subjects/{subject.subject_id}").json()["revision"]


def _upload(client, subject, specs, kind="textbook"):
    response = client.post(
        f"/api/v1/subjects/{subject.subject_id}/materials/upload",
        files=[("files", (name, body, mime)) for name, body, mime in specs],
        data={
            "kind": kind,
            "request_id": str(uuid.uuid4()),
            "expected_revision": _rev(client, subject),
        },
    )
    assert response.status_code == 202, response.text
    return response.json()["materials"]


def _release(subject, kb_name="textbook-kb"):
    uploads.reset_registry_for_tests()
    try:
        uploads.clear_reservation(Path(subject.knowledge_bases) / kb_name)
    except Exception:
        pass


def _preview(client, subject, material_id):
    response = client.get(
        f"/api/v1/subjects/{subject.subject_id}/materials/{material_id}/text-preview?limit=100"
    )
    assert response.status_code == 200, response.text
    return response.json()


def _material_record(subject, material_id):
    rows, _revision, _legacy = material_catalog.effective_materials(
        subject.subject_id, include_deleted=True
    )
    return next(row for row in rows if row["material_id"] == material_id)


def test_single_material_edit_roundtrip_atomic_and_no_get_write(wb_client, wb_subject, no_worker):
    text = "第一段 $a^2+b^2=c^2$\n\n第二段 😀 emoji\n\n第三段 $$\\frac{1}{2}$$"
    material = _upload(
        wb_client,
        wb_subject,
        [("math.md", text.encode("utf-8"), "text/markdown")],
    )[0]
    _release(wb_subject)
    subject_dir = store.subject_dir(wb_subject.subject_id)
    before_files = {
        path.relative_to(subject_dir).as_posix(): path.read_bytes()
        for path in subject_dir.rglob("*")
        if path.is_file() and path.name not in {".deeptutor.lock"}
    }
    before = _preview(wb_client, wb_subject, material["material_id"])
    after_files = {
        path.relative_to(subject_dir).as_posix(): path.read_bytes()
        for path in subject_dir.rglob("*")
        if path.is_file() and path.name not in {".deeptutor.lock"}
    }
    assert after_files == before_files
    assert before["read_only_reason"] is None
    assert before["edit_available"] is True
    assert before["blocks"][0]["mapping"] == "exact"
    assert before["blocks"][0]["page"] is None

    first_page = wb_client.get(
        f"/api/v1/subjects/{wb_subject.subject_id}/materials/{material['material_id']}/text-preview?limit=1"
    ).json()
    assert first_page["next_cursor"]
    blocks = [dict(row) for row in before["blocks"]]
    blocks[0]["text"] = "第一段 $a^3+b^3=c^3$ 人工校订"
    blocks[1]["text"] = "第二段 😀 emoji 保留"
    edit_body = {
        "request_id": str(uuid.uuid4()),
        "expected_text_revision": before["text_revision"],
        "expected_material_revision": material["revision"],
        "base_signature": before["effective_text_signature"],
        "blocks": blocks,
    }
    response = wb_client.put(
        f"/api/v1/subjects/{wb_subject.subject_id}/materials/{material['material_id']}/text-revisions",
        json=edit_body,
    )
    assert response.status_code == 200, response.text
    saved = response.json()
    assert saved["user_edited"] is True
    assert saved["text_revision"].startswith("txtrev_")
    assert saved["reindex_required"] is True
    edited = _preview(wb_client, wb_subject, material["material_id"])
    assert edited["text_revision"] == saved["text_revision"]
    assert edited["user_edited"] is True
    assert edited["origin"] == "user_edit"
    assert edited["blocks"][0]["text"] == blocks[0]["text"]
    assert edited["blocks"][0]["page"] is None
    assert edited["blocks"][0]["slide"] is None
    assert edited["blocks"][0]["parser_position"] is None
    assert edited["blocks"][0]["mapping"] == "user_edited_unlocated"
    assert edited["blocks"][1]["mapping"] == "user_edited_unlocated"
    assert edited["blocks"][2]["text"] == blocks[2]["text"]
    assert edited["blocks"][2]["mapping"] == "exact"
    assert edited["total_chars"] == sum(len(row["text"]) for row in edited["blocks"])
    # A preview cursor issued before the edit cannot silently continue into the
    # new revision.
    stale_cursor = wb_client.get(
        f"/api/v1/subjects/{wb_subject.subject_id}/materials/{material['material_id']}/text-preview"
        f"?limit=1&cursor={first_page['next_cursor']}"
    )
    assert stale_cursor.status_code == 409
    # Replaying the exact request is idempotent and does not create another
    # revision.
    replay = wb_client.put(
        f"/api/v1/subjects/{wb_subject.subject_id}/materials/{material['material_id']}/text-revisions",
        json=edit_body,
    )
    assert replay.status_code == 200, replay.text
    assert replay.json()["duplicate"] is True
    assert replay.json()["text_revision"] == saved["text_revision"]
    assert _preview(wb_client, wb_subject, material["material_id"])["text_revision"] == saved["text_revision"]
    # Original bytes and parse cache were not overwritten by an edit.
    assert _material_record(wb_subject, material["material_id"])["sha256"] == material["sha256"]
    revision_files = list((subject_dir / "material_text_revisions").rglob("*.json"))
    assert len(revision_files) >= 2  # auto baseline + user revision
    state = material_text.read_state(wb_subject.subject_id)
    assert state["materials"][material["material_id"]]["text_revision"] == saved["text_revision"]
    # GET after saving reads the same pointer without adding files.
    after_edit = {
        path.relative_to(subject_dir).as_posix(): path.read_bytes()
        for path in subject_dir.rglob("*")
        if path.is_file() and path.name not in {".deeptutor.lock"}
    }
    _preview(wb_client, wb_subject, material["material_id"])
    assert {
        path.relative_to(subject_dir).as_posix(): path.read_bytes()
        for path in subject_dir.rglob("*")
        if path.is_file() and path.name not in {".deeptutor.lock"}
    } == after_edit
    assert saved["user_edited"] is True

    # A stale base is a 409 and never overwrites the current draft.
    stale = wb_client.put(
        f"/api/v1/subjects/{wb_subject.subject_id}/materials/{material['material_id']}/text-revisions",
        json={
            "request_id": str(uuid.uuid4()),
            "expected_text_revision": before["text_revision"],
            "expected_material_revision": material["revision"],
            "base_signature": before["effective_text_signature"],
            "blocks": blocks,
        },
    )
    assert stale.status_code == 409
    assert _preview(wb_client, wb_subject, material["material_id"])["text_revision"] == saved["text_revision"]

    # Restore automatic text is a new user revision, not deletion of history.
    restored = wb_client.post(
        f"/api/v1/subjects/{wb_subject.subject_id}/materials/{material['material_id']}/text-revisions/restore",
        json={
            "request_id": str(uuid.uuid4()),
            "expected_text_revision": edited["text_revision"],
            "expected_material_revision": material["revision"],
            "base_signature": edited["effective_text_signature"],
        },
    )
    assert restored.status_code == 200, restored.text
    restored_body = restored.json()
    assert restored_body["restored_from_auto"] is True
    current = _preview(wb_client, wb_subject, material["material_id"])
    assert current["user_edited"] is True
    assert current["text_revision"] == restored_body["text_revision"]
    assert [row["text"] for row in current["blocks"]] == [row["text"] for row in before["blocks"]]
    assert current["blocks"][0]["mapping"] == "exact"


def test_source_replacement_marks_old_user_revision_stale(wb_client, wb_subject, no_worker):
    material = _upload(
        wb_client,
        wb_subject,
        [("replace.md", b"old $x$\n\nold two", "text/markdown")],
    )[0]
    _release(wb_subject)
    base = _preview(wb_client, wb_subject, material["material_id"])
    blocks = [dict(row) for row in base["blocks"]]
    blocks[0]["text"] = "old $x$ edited"
    saved = wb_client.put(
        f"/api/v1/subjects/{wb_subject.subject_id}/materials/{material['material_id']}/text-revisions",
        json={
            "request_id": str(uuid.uuid4()),
            "expected_text_revision": base["text_revision"],
            "expected_material_revision": material["revision"],
            "base_signature": base["effective_text_signature"],
            "blocks": blocks,
        },
    )
    assert saved.status_code == 200, saved.text
    replaced = wb_client.post(
        f"/api/v1/subjects/{wb_subject.subject_id}/materials/upload",
        files=[("files", ("replace.md", b"new $y$\n\nnew two", "text/markdown"))],
        data={
            "kind": "textbook",
            "request_id": str(uuid.uuid4()),
            "expected_revision": _rev(wb_client, wb_subject),
            "replacements": json.dumps(
                [
                    {
                        "file_index": 0,
                        "material_id": material["material_id"],
                        "expected_material_revision": material["revision"],
                    }
                ]
            ),
        },
    )
    assert replaced.status_code == 202, replaced.text
    _release(wb_subject)
    current = _preview(wb_client, wb_subject, material["material_id"])
    assert current["stale_user_revision"] is True
    assert current["user_edited"] is False
    assert current["text_revision"].startswith("auto_")
    assert "new $y$" in "\n".join(row["text"] for row in current["blocks"])
    assert "edited" not in "\n".join(row["text"] for row in current["blocks"])


def test_project_multi_file_save_is_all_or_nothing(wb_client, wb_subject, no_worker):
    materials = _upload(
        wb_client,
        wb_subject,
        [
            ("p1.md", b"one $a$", "text/markdown"),
            ("p2.md", b"two $b$", "text/markdown"),
        ],
    )
    _release(wb_subject)
    meta = wb_client.get(
        f"/api/v1/subjects/{wb_subject.subject_id}/material-items"
    ).json()
    created = wb_client.post(
        f"/api/v1/subjects/{wb_subject.subject_id}/material-items",
        json={
            "request_id": str(uuid.uuid4()),
            "expected_meta_revision": meta["revision"],
            "kind": "textbook",
            "title": "项目",
            "material_ids": [row["material_id"] for row in materials],
        },
    )
    assert created.status_code == 201, created.text
    item = created.json()["item"]
    preview = wb_client.get(
        f"/api/v1/subjects/{wb_subject.subject_id}/material-items/{item['item_id']}/text-preview?limit=100"
    ).json()
    members = []
    for member in preview["members"]:
        section = next(
            row for row in preview["sections"] if row["material_id"] == member["material_id"]
        )
        blocks = [dict(row) for row in section["blocks"]]
        blocks[0]["text"] += " 项目改"
        members.append(
            {
                "material_id": member["material_id"],
                "expected_text_revision": member["text_revision"],
                "expected_material_revision": member["material_revision"],
                "base_signature": member["effective_text_signature"],
                "blocks": blocks,
            }
        )
    conflict_members = [dict(row) for row in members]
    conflict_members[1]["base_signature"] = "wrong"
    failed = wb_client.post(
        f"/api/v1/subjects/{wb_subject.subject_id}/material-items/{item['item_id']}/text-revisions",
        json={
            "request_id": str(uuid.uuid4()),
            "expected_item_revision": preview["item_revision"],
            "expected_preview_revision": preview["preview_revision"],
            "members": conflict_members,
        },
    )
    assert failed.status_code == 409, failed.text
    unchanged = wb_client.get(
        f"/api/v1/subjects/{wb_subject.subject_id}/material-items/{item['item_id']}/text-preview?limit=100"
    ).json()
    assert [row["text_revision"] for row in unchanged["members"]] == [
        row["text_revision"] for row in preview["members"]
    ]
    saved = wb_client.post(
        f"/api/v1/subjects/{wb_subject.subject_id}/material-items/{item['item_id']}/text-revisions",
        json={
            "request_id": str(uuid.uuid4()),
            "expected_item_revision": preview["item_revision"],
            "expected_preview_revision": preview["preview_revision"],
            "members": members,
        },
    )
    assert saved.status_code == 201, saved.text
    result = saved.json()
    assert len(result["members"]) == 2
    assert all(row["text_revision"].startswith("txtrev_") for row in result["members"])
    after = wb_client.get(
        f"/api/v1/subjects/{wb_subject.subject_id}/material-items/{item['item_id']}/text-preview?limit=100"
    ).json()
    all_text = "\n".join(
        block["text"] for section in after["sections"] for block in section["blocks"]
    )
    assert all_text.count("项目改") == 2
    assert after["preview_revision"] != preview["preview_revision"]


def test_export_only_referenced_revisions_and_history_is_reachable(wb_client, wb_subject, no_worker):
    material = _upload(
        wb_client, wb_subject, [("export.md", b"export $z$", "text/markdown")]
    )[0]
    _release(wb_subject)
    base = _preview(wb_client, wb_subject, material["material_id"])
    blocks = [dict(row) for row in base["blocks"]]
    blocks[0]["text"] = "export $z$ edited"
    saved = wb_client.put(
        f"/api/v1/subjects/{wb_subject.subject_id}/materials/{material['material_id']}/text-revisions",
        json={
            "request_id": str(uuid.uuid4()),
            "expected_text_revision": base["text_revision"],
            "expected_material_revision": material["revision"],
            "base_signature": base["effective_text_signature"],
            "blocks": blocks,
        },
    )
    assert saved.status_code == 200, saved.text
    # Plant an unreferenced crash orphan: it must never be exported as current.
    orphan = store.subject_dir(wb_subject.subject_id) / "material_text_revisions" / material["material_id"] / "txtrev_orphan123.json"
    orphan.parent.mkdir(parents=True, exist_ok=True)
    orphan.write_text(
        json.dumps(
            {
                "schema_version": 1,
                "material_id": material["material_id"],
                "text_revision": "txtrev_orphan123",
                "source_sha256": material["sha256"],
                "material_revision": material["revision"],
                "parser_signature": None,
                "base_text_revision": None,
                "origin": "user_edit",
                "blocks": [],
                "created_at": "2026-01-01T00:00:00Z",
                "content_sha256": "0" * 64,
                "restored_from_auto": False,
            }
        ),
        encoding="utf-8",
    )
    projection = material_text.export_projection(wb_subject.subject_id)
    ids = {row["text_revision"] for row in projection["revisions"]}
    assert saved.json()["text_revision"] in ids
    assert "txtrev_orphan123" not in ids
    assert any(row["base_text_revision"] is None for row in projection["revisions"])
