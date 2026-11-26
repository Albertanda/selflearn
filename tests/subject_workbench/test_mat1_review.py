"""Independent SUB-MAT1 concurrency and preview snapshot regressions."""
import copy
import uuid

import pytest

from deeptutor.subjects import material_presentation, material_reader, subject_operations
from deeptutor.subjects.workbench_errors import WorkbenchCode, WorkbenchError
from tests.subject_workbench.test_mat1_presentation import _create_item, _release, _upload


def test_metadata_write_respects_exclusive_subject_lease(wb_client, wb_subject, no_worker):
    response = _upload(wb_client, wb_subject, [("a.txt", b"A", "text/plain")])
    row = response.json()["materials"][0]
    _release(wb_subject)
    with subject_operations.acquire_activity(wb_subject.subject_id, mode=subject_operations.EXCLUSIVE):
        result = _create_item(wb_client, wb_subject, kind="textbook", title="group", note="", ids=[row["material_id"]])
    assert result.status_code == 409, result.text


def test_preview_cursor_rejects_changed_parser_layout_with_same_text(wb_client, wb_subject, no_worker, monkeypatch):
    response = _upload(wb_client, wb_subject, [("a.txt", b"A\n\nB", "text/plain")])
    row = response.json()["materials"][0]
    _release(wb_subject)
    projection = material_reader.source_blocks(wb_subject.subject_id, row["material_id"])
    monkeypatch.setattr(material_reader, "source_blocks", lambda *args: copy.deepcopy(projection))
    base = f"/api/v1/subjects/{wb_subject.subject_id}/materials/{row['material_id']}/text-preview"
    first = wb_client.get(base, params={"limit": 1}).json()
    assert first["next_cursor"]
    projection["parser_signature"] = "new-parser-same-markdown"
    projection["blocks"][1]["id"] = "different-block"
    second = wb_client.get(base, params={"limit": 1, "cursor": first["next_cursor"]})
    assert second.status_code == 409, second.text


def test_append_project_checks_final_member_limit_as_user_input(wb_client, wb_subject, no_worker, monkeypatch):
    response = _upload(wb_client, wb_subject, [(f"{i}.txt", b"A", "text/plain") for i in range(3)])
    rows = response.json()["materials"]
    _release(wb_subject)
    created = _create_item(wb_client, wb_subject, kind="textbook", title="group", note="", ids=[rows[0]["material_id"]]).json()
    meta = material_presentation.read_meta(wb_subject.subject_id)
    active = {row["material_id"]: row for row in rows}
    monkeypatch.setattr(material_presentation, "MAX_MEMBERS", 2)
    with pytest.raises(WorkbenchError) as error:
        material_presentation.apply_upload_metadata(meta, kind="textbook",
            material_ids=[row["material_id"] for row in rows[1:]], active=active,
            item_id=created["item"]["item_id"], item_expected_revision=created["item"]["revision"])
    assert error.value.code == WorkbenchCode.INVALID_INPUT


def test_join_project_requires_revision(wb_client, wb_subject, no_worker):
    response = _upload(wb_client, wb_subject, [("a.txt", b"A", "text/plain")])
    row = response.json()["materials"][0]
    _release(wb_subject)
    created = _create_item(wb_client, wb_subject, kind="textbook", title="group", note="", ids=[]).json()
    result = _upload(wb_client, wb_subject, [("b.txt", b"B", "text/plain")],
        item_id=created["item"]["item_id"], item_rev="")
    assert result.status_code == 400, result.text
