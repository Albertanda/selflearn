"""SUB-R3-05: relation review, pagination, correction and source validity."""

from __future__ import annotations

import uuid

import pytest

from deeptutor.subjects import study_extract, study_index
from deeptutor.subjects.workbench_errors import WorkbenchError
from tests.subject_workbench.test_study_jobs import (
    _fake_window_factory,
    _run_build,
    _upload,
)


def _two_question_index(wb_client, wb_subject, monkeypatch):
    row = _upload(
        wb_client,
        wb_subject,
        "two.txt",
        "知识点：条件概率\n\n例1 求P(A|B)。\n\n例2 求P(B|A)。",
    )
    _job, job = _run_build(
        wb_subject,
        [row["material_id"]],
        monkeypatch,
        _fake_window_factory(question_relations=True),
    )
    assert job["status"] == "completed", job
    index = study_index.read_index(wb_subject.subject_id)
    assert index is not None
    return row, index


def test_review_revision_conflict_and_reject_are_durable(
    wb_client, wb_subject, no_worker, monkeypatch
):
    _row, index = _two_question_index(wb_client, wb_subject, monkeypatch)
    relation = next(item for item in index["relations"] if item["predicate"] == "similar_to")
    rejected = study_index.review_relation(
        wb_subject.subject_id,
        relation["relation_id"],
        review_state="rejected",
        expected_revision=index["revision"],
        request_id=str(uuid.uuid4()),
    )
    assert rejected["review_state"] == "rejected"
    with pytest.raises(WorkbenchError) as exc:
        study_index.review_relation(
            wb_subject.subject_id,
            relation["relation_id"],
            review_state="confirmed",
            expected_revision=index["revision"],
            request_id=str(uuid.uuid4()),
        )
    assert exc.value.code.value == "revision_conflict"
    # Same input rebuild preserves the rejection rather than reviving a candidate.
    _job, job = _run_build(
        wb_subject,
        [str(index["source_set"][0]["material_id"])],
        monkeypatch,
        _fake_window_factory(question_relations=True),
    )
    assert job["status"] == "completed", job
    rebuilt = study_index.read_index(wb_subject.subject_id)
    kept = next(item for item in rebuilt["relations"] if item["relation_id"] == relation["relation_id"])
    assert kept["review_state"] == "rejected"
    assert study_index.context_summary(wb_subject.subject_id) == ""


def test_manual_same_question_correction_is_confirmed_and_bounded(
    wb_client, wb_subject, no_worker, monkeypatch
):
    _row, index = _two_question_index(wb_client, wb_subject, monkeypatch)
    questions = index["questions"]
    assert len(questions) == 2
    first, second = questions
    refs = [*first["source_refs"][:1], *second["source_refs"][:1]]
    manual = study_index.create_manual_relation(
        wb_subject.subject_id,
        first={"kind": "question", "id": first["question_id"]},
        second={"kind": "question", "id": second["question_id"]},
        predicate="same_question",
        source_refs=refs,
        expected_revision=index["revision"],
        request_id=str(uuid.uuid4()),
    )
    assert manual["review_state"] == "confirmed"
    assert manual["created_by"] == "user"
    assert manual["validity"] == "current"
    # Reject the model's merely-similar suggestion: the explicit user mapping
    # is the only confirmed relation.
    similar = next(item for item in index["relations"] if item["predicate"] == "similar_to")
    current = study_index.read_index(wb_subject.subject_id)
    study_index.review_relation(
        wb_subject.subject_id,
        similar["relation_id"],
        review_state="rejected",
        expected_revision=current["revision"],
        request_id=str(uuid.uuid4()),
    )
    summary = study_index.context_summary(wb_subject.subject_id)
    assert "same_question" in summary
    assert "similar_to" not in summary


def test_relation_listing_is_paginated_and_get_does_not_call_a_model(
    wb_client, wb_subject, no_worker, monkeypatch
):
    _row, index = _two_question_index(wb_client, wb_subject, monkeypatch)

    async def fail(*args, **kwargs):
        raise AssertionError("GET must not call the model")

    monkeypatch.setattr(study_extract, "_request_window", fail)
    page = study_index.list_relations(
        wb_subject.subject_id,
        entity_kind=None,
        entity_id=None,
        review_state=None,
        limit=1,
        cursor=None,
    )
    assert len(page["items"]) == 1
    assert page["next_cursor"]
    assert page["revision"] == index["revision"]
    second = study_index.list_relations(
        wb_subject.subject_id,
        entity_kind=None,
        entity_id=None,
        review_state=None,
        limit=1,
        cursor=page["next_cursor"],
    )
    assert len(second["items"]) == 1
    assert second["items"][0]["relation_id"] != page["items"][0]["relation_id"]
    detail = study_index.get_concept_detail(
        wb_subject.subject_id,
        index["concepts"][0]["concept_id"],
    )
    assert detail["questions"]["proposed"]
    assert "revision" in detail


def test_manual_relation_rejects_foreign_or_unlocated_endpoint(
    wb_client, wb_subject, no_worker, monkeypatch
):
    _row, index = _two_question_index(wb_client, wb_subject, monkeypatch)
    question = index["questions"][0]
    with pytest.raises(WorkbenchError):
        study_index.create_manual_relation(
            wb_subject.subject_id,
            first={"kind": "question", "id": "q_foreign"},
            second={"kind": "concept", "id": index["concepts"][0]["concept_id"]},
            predicate="exercises",
            source_refs=[question["source_refs"][0]],
            expected_revision=index["revision"],
            request_id=str(uuid.uuid4()),
        )
