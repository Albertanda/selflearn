"""SL-05-04: versioned extraction projection, suggestions and cache boundary."""

from __future__ import annotations

import json
from pathlib import Path
import uuid

import pytest

from deeptutor.subjects import material_catalog, material_text, source_anchors, study_extract
from deeptutor.subjects.learning import concepts, extraction, questions, relations
from tests.phase1 import helpers


@pytest.fixture
def runtime(tmp_path: Path):
    with helpers.isolated_runtime(tmp_path) as root:
        yield root


@pytest.fixture
def subject(runtime: Path):
    return helpers.make_subject(runtime, "SL05抽取科目")


def _fixture(subject):
    path = subject.root / "materials" / "textbook" / "extract.txt"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("例1 求方程的解。\n解：x=1。\n", encoding="utf-8")
    rows, _revision, _legacy = material_catalog.effective_materials(subject.subject_id)
    record = next(row for row in rows if row["filename"] == "extract.txt")
    projection = material_text.resolve_material_text(subject.subject_id, record["material_id"], record=record)
    return record, projection["blocks"][0], projection


def _anchor(subject, record, block, quote):
    return source_anchors.build_anchor(subject.subject_id, record, block, quote)


def _index(subject, record, block, *, strategy=study_extract.STRATEGY_VERSION, revision="studyrev_sl05"):
    first = _anchor(subject, record, block, "例1 求方程的解。")
    second = _anchor(subject, record, block, "解：x=1。")
    return {
        "schema_version": 1,
        "revision": revision,
        "strategy": strategy,
        "concepts": [{"concept_id": "kp_old", "name": "方程", "aliases": [], "source_refs": [first]}],
        "questions": [{
            "question_id": "q_old",
            "material_id": record["material_id"],
            "number": "例1",
            "text": "例1 求方程的解。",
            "source_refs": [first],
            "concept_ids": ["kp_old"],
            "extraction_status": "complete",
            "source_answer": "解：x=1。",
            "source_analysis": None,
        }],
        "relations": [{
            "relation_id": "rel_old",
            "predicate": "exercises",
            "from": {"kind": "question", "id": "q_old"},
            "to": {"kind": "concept", "id": "kp_old"},
            "source_refs": [first, second],
            "review_state": "confirmed",
            "created_by": "model",
        }],
        "exam_signals": [],
    }


def test_schema_and_prompt_are_versioned_and_old_cache_strategy_differs():
    assert study_extract.EXTRACTION_SCHEMA_VERSION == 2
    assert study_extract.PROMPT_VERSION == "study_extract_v2"
    assert study_extract.STRATEGY_VERSION == "study-extract-v5"
    assert "STUDY_EXTRACT_V2" in study_extract._SYSTEM_PROMPT
    # A V2 payload is accepted, while an arbitrary extra key is not.
    blocks = [{"id": "b1", "text": "条件概率定义。", "material_id": "mat_a", "material_revision": "matrev_a"}]
    payload = {
        "schema_version": 2,
        "concepts": [{"name": "条件概率", "quote": "条件概率定义。", "block_id": "b1", "aliases": [], "kind": "definition"}],
        "questions": [],
        "relations": [],
        "exam_signals": [],
    }
    result = study_extract.validate_extraction_payload(payload, blocks)
    assert result["schema_version"] == 2
    assert result["concepts"][0]["kind"] == "definition"
    payload["schema_version"] = 1
    with pytest.raises(study_extract.ExtractionError):
        study_extract.validate_extraction_payload(payload, blocks)


def test_publish_projects_evidence_bound_entities_and_maps_legacy_ids(subject):
    record, block, _projection = _fixture(subject)
    index = _index(subject, record, block)
    before = concepts.read_concepts(subject.subject_id)
    result = extraction.publish_index(subject.subject_id, index)
    assert result["status"] == "published"
    assert result["concepts"] == 1 and result["questions"] == 1 and result["relations"] == 1
    after = concepts.read_concepts(subject.subject_id)
    assert before["count"] == 0 and after["count"] == 1
    question = questions.read_questions(subject.subject_id)["questions"][0]
    assert question["source_answer"][0]["text"] == "解：x=1。"
    assert question["legacy_ids"] == ["q_old"]
    relation = relations.read_relations(subject.subject_id)["relations"][0]
    assert relation["review_state"] == "confirmed"
    assert relation["source_refs"][0]["quote"] == "例1 求方程的解。"
    # Same published index revision is a no-op, even if called twice.
    duplicate = extraction.publish_index(subject.subject_id, index)
    assert duplicate["status"] == "duplicate"
    assert len(concepts.read_concepts(subject.subject_id)["concepts"]) == 1


def test_legacy_strategy_is_not_relabelled_and_writes_nothing(subject):
    record, block, _projection = _fixture(subject)
    index = _index(subject, record, block, strategy="study-extract-v4")
    result = extraction.publish_index(subject.subject_id, index)
    assert result["status"] == "legacy_schema"
    assert concepts.read_concepts(subject.subject_id)["count"] == 0
    assert not (subject.root / concepts.STATE_FILE).exists()


def test_suggestions_are_separate_and_never_source_explicit(subject):
    record, block, projection = _fixture(subject)
    ref = {"material_id": record["material_id"], "block_id": block["id"], "quote": "例1 求方程的解。"}
    normalized = extraction.validate_normalization_suggestions(
        [{"literal": "方程求解", "language": "zh-CN", "source_refs": [ref]}],
        subject_id=subject.subject_id,
        source_refs=[ref],
    )
    assert normalized["suggestions"][0]["origin"] == "ai_inferred"
    assert normalized["suggestions"][0]["source_explicit"] is False
    rejected = extraction.validate_normalization_suggestions(
        [{"literal": "编造名称", "source_refs": [{"material_id": record["material_id"], "block_id": block["id"], "quote": "不在原文"}]}],
        subject_id=subject.subject_id,
        source_refs=[ref],
    )
    assert rejected["suggestions"] == []
    assert rejected["rejected"]

    relation_hints = extraction.validate_relation_suggestions([
        {"from_concept_id": "con_a", "to_concept_id": "con_b", "predicate": "requires", "source_refs": [ref]},
        {"from_concept_id": "con_a", "to_concept_id": "con_b", "predicate": "requires", "source_refs": []},
    ])
    assert len(relation_hints["suggestions"]) == 1
    assert relation_hints["suggestions"][0]["review_state"] == "proposed"
    assert relation_hints["rejected"]


def test_window_signature_changes_with_schema_prompt_source_and_model(subject):
    record, block, _projection = _fixture(subject)
    ref = {"material_id": record["material_id"], "material_revision": record["revision"], "text_revision": "auto_a", "block_id": block["id"]}
    first = extraction.window_signature(subject_id=subject.subject_id, source_refs=[ref], model_fingerprint="m1")
    second = extraction.window_signature(subject_id=subject.subject_id, source_refs=[ref], model_fingerprint="m2")
    third = extraction.window_signature(subject_id=subject.subject_id, source_refs=[ref], model_fingerprint="m1", prompt_version="new_prompt")
    fourth = extraction.window_signature(subject_id=subject.subject_id, source_refs=[ref], model_fingerprint="m1", schema_version=3)
    assert len({first, second, third, fourth}) == 4
    assert first.startswith("sig_")


def test_publish_does_not_call_a_model_or_reparse_source(subject, monkeypatch):
    record, block, _projection = _fixture(subject)
    index = _index(subject, record, block)
    calls: list[str] = []

    def fail(*args, **kwargs):
        calls.append("unexpected")
        raise AssertionError("canonical projection must not call a model/parser")

    monkeypatch.setattr(study_extract, "_request_window", fail)
    result = extraction.publish_index(subject.subject_id, index)
    assert result["status"] == "published"
    assert calls == []


def test_schema_v2_optional_conditions_subquestions_and_missing_parts_are_validated():
    from deeptutor.subjects import study_extract

    blocks = [{"id": "b1", "text": "例1 求方程。已知 x>0。解：x=1。", "material_id": "mat_a", "material_revision": "matrev_a"}]
    payload = {
        "schema_version": 2,
        "concepts": [],
        "questions": [{
            "number": "例1",
            "text": "例1 求方程。",
            "source_refs": [{"block_id": "b1", "quote": "例1 求方程。"}],
            "concept_names": [],
            "question_type": "计算题",
            "source_answer": "解：x=1。",
            "source_analysis": None,
            "extraction_status": "incomplete",
            "conditions": [{"block_id": "b1", "quote": "已知 x>0。"}],
            "subquestions": [{"label": "（1）", "source_refs": [{"block_id": "b1", "quote": "已知 x>0。"}]}],
            "missing_parts": ["缺图"],
        }],
        "relations": [],
        "exam_signals": [],
    }
    result = study_extract.validate_extraction_payload(payload, blocks)
    question = result["questions"][0]
    assert question["conditions"][0]["quote"] == "已知 x>0。"
    assert question["subquestions"][0]["label"] == "（1）"
    assert question["missing_parts"] == ["缺图"]
    payload["questions"][0]["missing_parts"] = ["缺图"]
    payload["questions"][0]["extraction_status"] = "complete"
    with pytest.raises(study_extract.ExtractionError):
        study_extract.validate_extraction_payload(payload, blocks)


def test_published_multi_part_question_keeps_separate_conditions_and_subquestions(subject):
    record, block, _projection = _fixture(subject)
    index = _index(subject, record, block)
    index["questions"][0]["conditions"] = [{"block_id": block["id"], "quote": "解：x=1。"}]
    index["questions"][0]["subquestions"] = [{"label": "（1）", "source_refs": [{"block_id": block["id"], "quote": "解：x=1。"}]}]
    result = extraction.publish_index(subject.subject_id, index)
    assert result["status"] == "published"
    question = questions.read_questions(subject.subject_id)["questions"][0]
    assert len(question["conditions"]) == 1
    assert question["conditions"][0]["text"] == "解：x=1。"
    assert question["subquestions"][0]["label"] == "（1）"
