"""SUB-R3-04: evidence-bound cross-material relations and exam signals."""

from __future__ import annotations

import asyncio
import uuid

from deeptutor.subjects import exam_points, source_anchors, study_index, study_relations
from tests.subject_workbench.test_study_jobs import (
    _fake_window_factory,
    _run_build,
    _upload,
)


def _lecture_material(wb_client, wb_subject):
    return _upload(
        wb_client,
        wb_subject,
        "lecture.txt",
        "2026年秋季课堂\n\n知识点：条件概率\n\n条件概率这个知识点必考。\n\n去年考过条件概率，但今年不考。",
        kind="other",
    )


def test_exam_signals_keep_exact_negation_time_and_unverified_speaker(
    wb_client, wb_subject, no_worker, monkeypatch
):
    row = _lecture_material(wb_client, wb_subject)
    _job, job = _run_build(
        wb_subject, [row["material_id"]], monkeypatch, _fake_window_factory()
    )
    assert job["status"] == "completed", job
    index = study_index.read_index(wb_subject.subject_id)
    claims = {signal["claim"]: signal for signal in index["exam_signals"]}
    assert claims["required"]["quote"] == "条件概率这个知识点必考。"
    assert claims["excluded"]["quote"] == "去年考过条件概率，但今年不考。"
    assert claims["excluded"]["term"] == "2026秋"
    assert claims["excluded"]["speaker_verified"] is False
    assert claims["excluded"]["review_state"] == "proposed"
    assert claims["excluded"]["source_status"] == "located"
    assert claims["excluded"]["source_refs"][0]["validity"] == "current"
    relations = [
        relation for relation in index["relations"] if relation["predicate"] == "exam_signal"
    ]
    assert relations
    assert all(relation["review_state"] == "proposed" for relation in relations)


def test_similar_is_only_proposed_until_confirmed_and_never_becomes_same_question(
    wb_client, wb_subject, no_worker, monkeypatch
):
    row = _upload(
        wb_client,
        wb_subject,
        "questions.txt",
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
    relation = next(item for item in index["relations"] if item["predicate"] == "similar_to")
    assert relation["review_state"] == "proposed"
    assert relation["created_by"] == "model"
    assert not any(item["predicate"] == "same_question" for item in index["relations"])
    assert study_index.context_summary(wb_subject.subject_id) == ""

    confirmed = study_index.review_relation(
        wb_subject.subject_id,
        relation["relation_id"],
        review_state="confirmed",
        expected_revision=index["revision"],
        request_id=str(uuid.uuid4()),
    )
    assert confirmed["review_state"] == "confirmed"
    assert confirmed["validity"] == "current"
    summary = study_index.context_summary(wb_subject.subject_id)
    assert "相似" not in summary  # the summary names the predicate, not a claim of sameness
    assert "similar_to" in summary
    assert "/sources/src_" in summary


def test_source_deletion_makes_confirmed_relation_stale_and_removes_it_from_context(
    wb_client, wb_subject, no_worker, monkeypatch
):
    row = _upload(
        wb_client,
        wb_subject,
        "questions.txt",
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
    relation = next(item for item in index["relations"] if item["predicate"] == "similar_to")
    study_index.review_relation(
        wb_subject.subject_id,
        relation["relation_id"],
        review_state="confirmed",
        expected_revision=index["revision"],
        request_id=str(uuid.uuid4()),
    )
    assert study_index.context_summary(wb_subject.subject_id)

    from deeptutor.subjects import material_catalog

    material_catalog.mark_replaced_and_deleted(
        wb_subject.subject_id,
        material_id=row["material_id"],
        expected_material_revision=row["revision"],
        request_id=str(uuid.uuid4()),
    )
    current = study_index.read_index(wb_subject.subject_id)
    refreshed = next(
        item for item in current["relations"] if item["relation_id"] == relation["relation_id"]
    )
    assert refreshed["review_state"] == "confirmed"
    assert study_relations.public_relation(wb_subject.subject_id, refreshed)["validity"] == "source_deleted"
    assert study_index.context_summary(wb_subject.subject_id) == ""
    question_detail = study_index.get_question_detail(
        wb_subject.subject_id, index["questions"][0]["question_id"]
    )
    assert question_detail["question"]["source_refs"][0]["validity"] == "source_deleted"
    assert question_detail["source_links"][0]["status"] == "source_deleted"
    concept_id = next(
        row["concept_id"] for row in index["concepts"] if row["name"] == "条件概率"
    )
    concept_detail = study_index.get_concept_detail(wb_subject.subject_id, concept_id)
    assert concept_detail["concept"]["source_refs"][0]["validity"] == "source_deleted"


def test_legacy_confirmed_exam_point_stays_confirmed_and_legacy_unlocated(
    wb_client, wb_subject, no_worker
):
    point = exam_points.add_point(
        wb_subject.subject_id,
        content="旧考点：条件概率",
        level="explicit",
        evidence="旧课堂证据",
        kp="条件概率",
        term="2025秋",
    )
    confirmed = exam_points.set_confirmed(wb_subject.subject_id, point["id"], True)
    assert confirmed is not None and confirmed["confirmed"] is True
    signals = study_relations.legacy_signals(wb_subject.subject_id)
    target = next(item for item in signals if item["exam_point_id"] == point["id"])
    assert target["review_state"] == "confirmed"
    assert target["source_status"] == "legacy_unlocated"
    assert target["source_refs"] == []
    assert target["speaker_verified"] is False
    # Reading never rewrites the legacy record.
    stored = next(item for item in exam_points.load(wb_subject.subject_id) if item["id"] == point["id"])
    assert stored["confirmed"] is True
    assert stored["id"] == point["id"]


def test_cross_term_required_and_excluded_signals_are_both_retained(
    wb_client, wb_subject, no_worker, monkeypatch
):
    old = _upload(
        wb_client,
        wb_subject,
        "lecture-2025.txt",
        "2025年秋季课堂\n\n知识点：条件概率\n\n老师：条件概率这个知识点必考。",
        kind="other",
    )
    current = _upload(
        wb_client,
        wb_subject,
        "lecture-2026.txt",
        "2026年秋季课堂\n\n知识点：条件概率\n\n老师：去年考过条件概率，但今年不考。",
        kind="other",
    )

    async def fake(window, *, max_tokens, subject_id):
        blocks = window["blocks"]
        joined = "\n".join(str(row["text"]) for row in blocks)
        term = "2025秋" if "2025年秋季课堂" in joined else "2026秋"
        concepts = []
        if "知识点：条件概率" in joined:
            concepts.append(
                {"name": "条件概率", "quote": "知识点：条件概率", "block_id": next(
                    row["id"] for row in blocks if "知识点：条件概率" in str(row["text"])
                ), "aliases": []}
            )
        signals = []
        for block in blocks:
            text = str(block["text"])
            if "必考" in text and "不考" not in text:
                signals.append({"claim": "required", "quote": text, "block_id": block["id"], "term": term, "exam_year": None, "concept_names": ["条件概率"]})
            if "今年不考" in text:
                signals.append({"claim": "excluded", "quote": text, "block_id": block["id"], "term": term, "exam_year": None, "concept_names": ["条件概率"]})
        return {"concepts": concepts, "questions": [], "relations": [], "exam_signals": signals}

    _job, job = _run_build(
        wb_subject, [old["material_id"], current["material_id"]], monkeypatch, fake
    )
    assert job["status"] == "completed", job
    index = study_index.read_index(wb_subject.subject_id)
    pairs = {(row["claim"], row["term"]) for row in index["exam_signals"]}
    assert ("required", "2025秋") in pairs
    assert ("excluded", "2026秋") in pairs
    excluded = next(row for row in index["exam_signals"] if row["claim"] == "excluded")
    assert excluded["quote"] == "老师：去年考过条件概率，但今年不考。"
