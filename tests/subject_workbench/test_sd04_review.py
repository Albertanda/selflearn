"""Coordinator regressions for versioned page decisions and full previews."""

from __future__ import annotations

import json
from pathlib import Path
import uuid

import pytest

from deeptutor.subjects import material_pages, material_text
from deeptutor.subjects.workbench_errors import WorkbenchError
from tests.subject_workbench.test_sd04_pages import _prepare, _review


def test_reconfirm_keeps_the_saved_page_edit(wb_client, wb_subject, tmp_path):
    row, _ = _prepare(wb_client, wb_subject, tmp_path, pages=3)
    _review(
        wb_subject.subject_id,
        row,
        page=2,
        action="edit_and_confirm",
        blocks=[{"text": "EDITED page two"}],
    )
    _review(wb_subject.subject_id, row, page=2)
    view = material_pages.document_preview(wb_subject.subject_id, row["material_id"])
    assert view["units"][1]["text"] == "EDITED page two"


def test_review_publishes_a_new_effective_identity_and_preserves_other_pages(
    wb_client, wb_subject, tmp_path
):
    row, _ = _prepare(wb_client, wb_subject, tmp_path, pages=3)
    sid, mid = wb_subject.subject_id, row["material_id"]
    before = material_text.resolve_material_text(sid, mid)
    _review(sid, row, page=2, action="edit_and_confirm", blocks=[{"text": "EDITED page two"}])
    after = material_text.resolve_material_text(sid, mid)
    assert after["effective_text_signature"] != before["effective_text_signature"]
    assert after["text_revision"] != before["text_revision"]
    assert "EDITED page two" in [b["text"] for b in after["blocks"]]
    assert {b["page"] for b in after["blocks"]} == {1, 2, 3}
    assert material_text.read_revision(sid, mid, after["text_revision"])["blocks"]


def test_page_reviews_are_invalidated_by_original_or_parse_change(
    wb_client, wb_subject, tmp_path, monkeypatch
):
    row, _ = _prepare(wb_client, wb_subject, tmp_path, pages=3)
    sid, mid = wb_subject.subject_id, row["material_id"]
    _review(sid, row, page=1)
    original = material_pages.material_reader.source_blocks

    def changed(*args, **kwargs):
        return {**original(*args, **kwargs), "parse_revision": "dprev_changed"}

    monkeypatch.setattr(material_pages.material_reader, "source_blocks", changed)
    assert material_pages.document_preview(sid, mid)["units"][0]["review_state"] != "confirmed"


def test_stale_review_request_is_rejected(wb_client, wb_subject, tmp_path):
    row, _ = _prepare(wb_client, wb_subject, tmp_path, pages=3)
    sid, mid = wb_subject.subject_id, row["material_id"]
    before = material_pages.document_preview(sid, mid)
    _review(sid, row, page=1, action="exclude")
    with pytest.raises(WorkbenchError):
        material_pages.review_page(
            sid,
            mid,
            request_id=str(uuid.uuid4()),
            expected_material_revision=row["revision"],
            expected_source_sha256=row["sha256"],
            expected_parse_revision=before["parse_revision"],
            expected_effective_text_signature=before["effective_text_signature"],
            locator={"page": 1},
            action="confirm",
        )


def test_receipt_failure_rolls_back_page_decision(wb_client, wb_subject, tmp_path, monkeypatch):
    row, _ = _prepare(wb_client, wb_subject, tmp_path, pages=3)
    sid = wb_subject.subject_id
    before = material_pages.read_state(sid)

    def fail(*args, **kwargs):
        raise OSError("disk full")

    monkeypatch.setattr(material_text, "_remember", fail)
    with pytest.raises(OSError):
        _review(sid, row, page=1)
    assert material_pages.read_state(sid) == before


def test_group_preview_reaches_pages_beyond_200(wb_client, wb_subject, tmp_path):
    from tests.subject_workbench.test_mat1_preview import _create_item

    row, _ = _prepare(wb_client, wb_subject, tmp_path, pages=205)
    made = _create_item(wb_client, wb_subject, [row["material_id"]], title="Long group")
    assert made.status_code == 201
    item = made.json()["item"]["item_id"]
    cursor = None
    pages = []
    while True:
        view = material_pages.item_document_preview(
            wb_subject.subject_id, item, limit=40, cursor=cursor
        )
        pages.extend(unit["page"] for unit in view["units"])
        cursor = view["next_cursor"]
        if not cursor:
            break
    assert pages == list(range(1, 206))


def test_exclusion_changes_version_and_filters_both_retrieval_inputs(
    wb_client, wb_subject, tmp_path
):
    from deeptutor.subjects import study_extract
    from deeptutor.subjects.learning import retrieval_snapshot

    row, _ = _prepare(wb_client, wb_subject, tmp_path, pages=3)
    sid, mid = wb_subject.subject_id, row["material_id"]
    old = material_text.resolve_material_text(sid, mid)
    _review(sid, row, page=2, action="exclude")
    current = material_text.resolve_material_text(sid, mid)
    assert current["effective_text_signature"] != old["effective_text_signature"]
    assert {block["page"] for block in current["blocks"]} == {1, 3}
    snapshot = retrieval_snapshot.build_snapshot(sid)
    assert all(unit["page"] != 2 for unit in snapshot["units"])
    plan = study_extract.plan_jobs(sid, [mid], {"context_window": 8192, "output_limit": 4096})
    assert all(block["page"] != 2 for source in plan["sources"] for block in source["blocks"])


def test_all_pages_can_be_excluded_without_losing_source_preview(wb_client, wb_subject, tmp_path):
    row, _ = _prepare(wb_client, wb_subject, tmp_path, pages=2)
    for page in (1, 2):
        _review(wb_subject.subject_id, row, page=page, action="exclude")
    assert not material_text.resolve_material_text(wb_subject.subject_id, row["material_id"])[
        "blocks"
    ]
    full = material_pages.document_preview(wb_subject.subject_id, row["material_id"])
    assert full["total_units"] == 2 and all(unit["text"] for unit in full["units"])
    assert all(not unit["fact_eligible"] for unit in full["units"])


def test_pending_page_commit_blocks_readers_and_recovers_on_next_write(
    wb_client, wb_subject, tmp_path, monkeypatch
):
    from deeptutor.subjects.learning import publication_transactions as tx

    row, _ = _prepare(wb_client, wb_subject, tmp_path, pages=2)
    sid = wb_subject.subject_id
    before = material_pages.read_state(sid)
    remove = tx._remove_journal

    def fail(*args):
        raise OSError("interrupted before journal cleanup")

    monkeypatch.setattr(tx, "_remove_journal", fail)
    with pytest.raises(OSError):
        _review(sid, row, page=1, action="exclude")
    with pytest.raises(WorkbenchError):
        material_pages.document_preview(sid, row["material_id"])
    monkeypatch.setattr(tx, "_remove_journal", remove)
    with material_text._transaction(sid):
        pass
    assert material_pages.read_state(sid) == before


def test_original_pdf_is_inline_and_version_checked(wb_client, wb_subject, tmp_path):
    row, _ = _prepare(wb_client, wb_subject, tmp_path, pages=2)
    url = f"/api/v1/subjects/{wb_subject.subject_id}/materials/{row['material_id']}/file"
    response = wb_client.get(url, params={"expected_source_sha256": row["sha256"]})
    assert response.status_code == 200 and response.headers["content-disposition"].startswith(
        "inline"
    )
    assert wb_client.get(url, params={"expected_source_sha256": "0" * 64}).status_code == 409
    assert (
        wb_client.get(url, params={"download": "true"})
        .headers["content-disposition"]
        .startswith("attachment")
    )


def test_legacy_page_edits_remain_visible_and_can_be_reconfirmed(wb_client, wb_subject, tmp_path):
    row, _ = _prepare(wb_client, wb_subject, tmp_path, pages=3)
    sid, mid = wb_subject.subject_id, row["material_id"]
    state = material_pages.read_state(sid)
    state["materials"][mid] = {
        "source_sha256": row["sha256"],
        "material_revision": row["revision"],
        "parse_revision": None,
        "pages": {
            "page:1": {
                "review_state": "confirmed",
                "origin": "user_edit",
                "blocks": [{"id": "legacy-1", "text": "LEGACY EDIT ONE", "page": 1, "slide": None}],
            },
            "page:2": {
                "review_state": "confirmed",
                "origin": "user_edit",
                "blocks": [{"id": "legacy-2", "text": "LEGACY EDIT TWO", "page": 2, "slide": None}],
            },
        },
    }
    material_pages._write_state(sid, state)
    view = material_pages.document_preview(sid, mid)
    assert view["units"][0]["text"] == "LEGACY EDIT ONE"
    assert view["units"][0]["review_state"] == "unreviewed"
    _review(sid, row, page=1)
    view = material_pages.document_preview(sid, mid)
    assert view["units"][0]["text"] == "LEGACY EDIT ONE"
    assert view["units"][1]["text"] == "LEGACY EDIT TWO"


def test_missing_page_can_be_entered_and_confirmed_without_a_parse_cache(
    wb_client, wb_subject, tmp_path
):
    from tests.subject_workbench.test_sd04_pages import _pdf
    from tests.subject_workbench.test_source_preparation import _upload

    row = _upload(
        wb_client,
        wb_subject,
        "missing.pdf",
        _pdf(tmp_path / "missing.pdf", pages=2),
        "application/pdf",
        "textbook",
    )
    sid, mid = wb_subject.subject_id, row["material_id"]
    import shutil
    from deeptutor.services.parsing import cache
    from deeptutor.subjects import store, material_reader

    record = material_reader.get_material(sid, mid)[1]
    source = material_reader.resolve_material_file(sid, record)
    key = cache.source_hash_from_path(source)
    root = store.current_subject_paths().get_parse_cache_root()
    shutil.rmtree(root / key[:2] / key)
    state = material_text.read_state(sid)
    state["materials"].pop(mid, None)
    material_text._write_state(sid, state["materials"])
    assert material_reader.source_blocks(sid, mid)["status"] != "available"
    _review(sid, row, page=1, action="edit_and_confirm", blocks=[{"text": "USER ENTERED PAGE"}])
    effective = material_text.resolve_material_text(sid, mid)
    assert [block["text"] for block in effective["blocks"]] == ["USER ENTERED PAGE"]
    assert material_pages.document_preview(sid, mid)["units"][0]["review_state"] == "confirmed"
