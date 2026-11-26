"""SUB-R3-06: wrong-book ↔ source question sidecar without fake attempts."""

from __future__ import annotations

import uuid

from deeptutor.subjects import (
    knowledge_points,
    material_catalog,
    question_links,
    study_index,
    wrong_book,
)
from tests.subject_workbench.test_study_jobs import _fake_window_factory, _run_build, _upload


def _built(wb_client, wb_subject, monkeypatch):
    row = _upload(
        wb_client,
        wb_subject,
        "question.txt",
        "知识点：条件概率\n\n例1 设P(B)>0，求P(A|B)。",
    )
    _job, job = _run_build(
        wb_subject, [row["material_id"]], monkeypatch, _fake_window_factory()
    )
    assert job["status"] == "completed", job
    index = study_index.read_index(wb_subject.subject_id)
    return row, index, index["questions"][0]


def test_add_source_question_creates_zero_attempt_entry_and_link(
    wb_client, wb_subject, no_worker, monkeypatch
):
    _row, _index, question = _built(wb_client, wb_subject, monkeypatch)
    before = wb_client.get(
        f"/api/v1/subjects/{wb_subject.subject_id}/wrong-book/not-an-entry/links"
    )
    assert before.status_code == 400
    revision = question_links.read_links(wb_subject.subject_id)["revision"]
    added = question_links.add_question_as_wrong(
        wb_subject.subject_id,
        question["question_id"],
        expected_revision=revision,
        request_id=str(uuid.uuid4()),
    )
    entry = added["entry"]
    assert entry["attempts"] == []
    assert entry["status"] == "untracked"
    assert added["attempts_added"] == 0
    assert added["link"]["review_state"] == "confirmed"
    assert added["link"]["validity"] == "current"
    stored = wrong_book.load(wb_subject.subject_id)
    assert len(stored) == 1
    assert stored[0]["attempts"] == []
    assert stored[0]["status"] == "untracked"
    # The source answer was absent, so no answer was invented.
    assert stored[0]["answer"] == ""
    relations = study_index.list_relations(
        wb_subject.subject_id,
        entity_kind=None,
        entity_id=None,
        review_state=None,
        limit=100,
        cursor=None,
    )["items"]
    assert not any(row["predicate"] == "wrong_attempt_of" for row in relations)

    aggregate = knowledge_points.aggregate(wb_subject.subject_id)
    point = next(item for item in aggregate if item["name"] == "条件概率")
    assert point["mastery"] is None
    assert point["evidence_count"] == 0


def test_repeat_add_is_idempotent_and_does_not_duplicate_entry(
    wb_client, wb_subject, no_worker, monkeypatch
):
    _row, _index, question = _built(wb_client, wb_subject, monkeypatch)
    revision = question_links.read_links(wb_subject.subject_id)["revision"]
    request_id = str(uuid.uuid4())
    first = question_links.add_question_as_wrong(
        wb_subject.subject_id,
        question["question_id"],
        expected_revision=revision,
        request_id=request_id,
    )
    second = question_links.add_question_as_wrong(
        wb_subject.subject_id,
        question["question_id"],
        expected_revision=revision,
        request_id=request_id,
    )
    assert second["duplicate"] is True
    assert second["entry"]["id"] == first["entry"]["id"]
    assert len(wrong_book.load(wb_subject.subject_id)) == 1


def test_manual_entry_can_be_linked_without_changing_attempts_or_mastery(
    wb_client, wb_subject, no_worker, monkeypatch
):
    _row, _index, question = _built(wb_client, wb_subject, monkeypatch)
    entry = wrong_book.add_entry(wb_subject.subject_id, question="手工历史错题", kp="条件概率")
    wrong_book.record_attempt(wb_subject.subject_id, entry["id"], correct=False)
    before = next(item for item in wrong_book.load(wb_subject.subject_id) if item["id"] == entry["id"])
    revision = question_links.read_links(wb_subject.subject_id)["revision"]
    result = question_links.set_link(
        wb_subject.subject_id,
        entry["id"],
        question_id=question["question_id"],
        concept_ids=[str(question["concept_ids"][0])],
        expected_revision=revision,
        request_id=str(uuid.uuid4()),
    )
    assert result["link"]["question_id"] == question["question_id"]
    after = next(item for item in wrong_book.load(wb_subject.subject_id) if item["id"] == entry["id"])
    assert after["attempts"] == before["attempts"]
    assert after["mastery"] == before["mastery"]
    assert after["status"] == before["status"]
    current = question_links.get_link(wb_subject.subject_id, entry["id"])
    assert current["attempts"] == 1
    assert current["link"]["validity"] == "current"
    relations = study_index.list_relations(
        wb_subject.subject_id,
        entity_kind=None,
        entity_id=None,
        review_state=None,
        limit=100,
        cursor=None,
    )["items"]
    assert any(
        row["predicate"] == "wrong_attempt_of"
        and row["from"] == {"kind": "wrong_entry", "id": entry["id"]}
        for row in relations
    )


def test_cross_subject_question_is_rejected(wb_client, wb_subject, wb_subject_b, no_worker, monkeypatch):
    _row, _index, question = _built(wb_client, wb_subject, monkeypatch)
    entry = wrong_book.add_entry(wb_subject_b.subject_id, question="B 科目错题")
    revision = question_links.read_links(wb_subject_b.subject_id)["revision"]
    try:
        question_links.set_link(
            wb_subject_b.subject_id,
            entry["id"],
            question_id=question["question_id"],
            concept_ids=[],
            expected_revision=revision,
            request_id=str(uuid.uuid4()),
        )
    except Exception:
        pass
    else:  # pragma: no cover
        raise AssertionError("cross-subject question link was accepted")


def test_source_deletion_keeps_history_but_marks_link_source_deleted(
    wb_client, wb_subject, no_worker, monkeypatch
):
    row, _index, question = _built(wb_client, wb_subject, monkeypatch)
    revision = question_links.read_links(wb_subject.subject_id)["revision"]
    added = question_links.add_question_as_wrong(
        wb_subject.subject_id,
        question["question_id"],
        expected_revision=revision,
        request_id=str(uuid.uuid4()),
    )
    material_catalog.mark_replaced_and_deleted(
        wb_subject.subject_id,
        material_id=row["material_id"],
        expected_material_revision=row["revision"],
        request_id=str(uuid.uuid4()),
    )
    current = question_links.get_link(wb_subject.subject_id, added["entry_id"])
    assert current["link"]["validity"] == "source_deleted"
    assert len(wrong_book.load(wb_subject.subject_id)) == 1
    assert wrong_book.load(wb_subject.subject_id)[0]["attempts"] == []
