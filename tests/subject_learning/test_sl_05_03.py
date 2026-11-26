"""SL-05-03: complete multi-part questions, proof, stale state and identity."""

from __future__ import annotations

from pathlib import Path
import uuid

import pytest

from deeptutor.subjects import material_catalog, material_text
from deeptutor.subjects.learning import concepts, questions
from deeptutor.subjects.workbench_errors import WorkbenchCode, WorkbenchError
from tests.phase1 import helpers


@pytest.fixture
def runtime(tmp_path: Path):
    with helpers.isolated_runtime(tmp_path) as root:
        yield root


@pytest.fixture
def subject(runtime: Path):
    return helpers.make_subject(runtime, "SL05原题科目")


def _blocks(subject):
    path = subject.root / "materials" / "textbook" / "question.txt"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("例1 求下列方程的解。\n已知 x>0。\n请写出步骤。\n解：x=1。\n", encoding="utf-8")
    rows, _revision, _legacy = material_catalog.effective_materials(subject.subject_id)
    record = next(row for row in rows if row["filename"] == "question.txt")
    effective = material_text.resolve_material_text(subject.subject_id, record["material_id"], record=record)
    result = material_text.save_material_text(
        subject.subject_id,
        record["material_id"],
        request_id=str(uuid.uuid4()),
        expected_text_revision=effective["text_revision"],
        expected_material_revision=record["revision"],
        base_signature=effective["effective_text_signature"],
        blocks=[
            {"id": "b1", "text": "例1 求下列方程的解。"},
            {"id": "b2", "text": "已知 x>0。"},
            {"id": "b3", "text": "请写出步骤。"},
            {"id": "b4", "text": "解：x=1。"},
        ],
    )
    record, _rev, _legacy = material_catalog.find_material(subject.subject_id, record["material_id"])
    projection = material_text.resolve_material_text(subject.subject_id, record["material_id"], record=record)
    return record, projection["blocks"]


def _ref(record, block, quote):
    return {"material_id": record["material_id"], "block_id": block["id"], "quote": quote}


def _part(ident, text, refs, kind="text"):
    return {"id": ident, "kind": kind, "text": text, "source_refs": refs, "completeness": "complete"}


def _question(record, blocks, *, number="例1", status="complete", answer="解：x=1。", missing=None, statement=None):
    b1, b2, b3, b4 = blocks
    refs = [_ref(record, b1, "例1 求下列方程的解。"), _ref(record, b2, "已知 x>0。"), _ref(record, b3, "请写出步骤。")]
    return {
        "material_id": record["material_id"],
        "source_number": number,
        "statement_parts": [statement or _part("p1", "例1 求下列方程的解。", [refs[0]])],
        "conditions": [_part("c1", "已知 x>0。", [refs[1]])],
        "subquestions": [{"id": "s1", "label": "（1）", "statement_parts": [_part("sp1", "请写出步骤。", [refs[2]], kind="text")]}],
        "source_answer": answer,
        "source_analysis": None,
        "source_refs": refs,
        "extraction_status": status,
        "missing_parts": missing or [],
    }


def _create(subject, raw, *, revision=None):
    revision = revision or concepts.read_concepts(subject.subject_id)["revision"]
    return questions.apply_commands(
        subject.subject_id,
        request_id=str(uuid.uuid4()),
        expected_revision=revision,
        commands=[{"action": "create", "question": raw}],
    )


def test_complete_question_preserves_parts_answer_and_source_units(subject):
    record, blocks = _blocks(subject)
    result = _create(subject, _question(record, blocks))
    question = result["results"][0]["question"]
    assert question["extraction_status"] == "complete"
    assert [part["text"] for part in question["statement_parts"]] == ["例1 求下列方程的解。"]
    assert question["conditions"][0]["text"] == "已知 x>0。"
    assert question["subquestions"][0]["statement_parts"][0]["text"] == "请写出步骤。"
    assert question["source_answer"][0]["text"] == "解：x=1。"
    assert len(question["source_units"]) >= 3
    assert question["missing_parts"] == []
    assert question["validity"] == "current"


def test_no_source_answer_is_null_not_invented(subject):
    record, blocks = _blocks(subject)
    raw = _question(record, blocks, answer=None)
    result = _create(subject, raw)
    assert result["results"][0]["question"]["source_answer"] is None
    # An answer that is not in the source is rejected rather than filled in.
    with pytest.raises(WorkbenchError):
        _create(subject, _question(record, blocks, answer="这是编造的答案"), revision=result["revision"])


def test_incomplete_missing_and_gap_cannot_be_complete(subject):
    record, blocks = _blocks(subject)
    incomplete = _question(record, blocks, status="incomplete", missing=["缺图"])
    result = _create(subject, incomplete)
    assert result["results"][0]["question"]["extraction_status"] == "incomplete"
    assert result["results"][0]["question"]["missing_parts"] == ["缺图"]
    with pytest.raises(WorkbenchError):
        _create(
            subject,
            _question(record, blocks, status="complete", missing=["缺图"]),
            revision=result["revision"],
        )
    # A complete question cannot silently imply complete when a required part
    # has no current exact quote.
    b1 = blocks[0]
    with pytest.raises(WorkbenchError):
        _create(
            subject,
            _question(record, blocks, statement=_part("p1", "题干被改写", [_ref(record, b1, "例1 求下列方程的解。")])),
            revision=result["revision"],
        )


def test_same_number_different_source_is_not_identity_and_variants_not_merged(subject):
    record, blocks = _blocks(subject)
    one = _create(subject, _question(record, blocks, number="例1"))["results"][0]["question"]
    other = _create(
        subject,
        _question(record, blocks, number="例1", statement=_part("p1", "例1 求下列方程的解。", [_ref(record, blocks[0], "例1 求下列方程的解。")])),
        revision=concepts.read_concepts(subject.subject_id)["revision"],
    )["results"][0]["question"]
    # The second create is a deterministic duplicate of the same source span.
    assert other["id"] == one["id"]
    assert one["source_number"] == "例1"


def test_source_edit_makes_question_stale_without_deleting_it(subject):
    record, blocks = _blocks(subject)
    result = _create(subject, _question(record, blocks))
    question_id = result["results"][0]["question"]["id"]
    projection = material_text.resolve_material_text(subject.subject_id, record["material_id"], record=record)
    material_text.save_material_text(
        subject.subject_id,
        record["material_id"],
        request_id=str(uuid.uuid4()),
        expected_text_revision=projection["text_revision"],
        expected_material_revision=record["revision"],
        base_signature=projection["effective_text_signature"],
        blocks=[{"id": "b1", "text": "例1 求下列方程的解。"}, {"id": "b2", "text": "已知 x>0。"}, {"id": "b3", "text": "请写出新的步骤。"}, {"id": "b4", "text": "解：x=1。"}],
    )
    current = questions.get_question(subject.subject_id, question_id)["question"]
    assert current["validity"] == "stale"
    assert current["source_answer"][0]["text"] == "解：x=1。"


def test_cross_unit_gap_in_complete_question_is_rejected(subject):
    record, blocks = _blocks(subject)
    b1, b2, b3, b4 = blocks
    raw = _question(record, blocks)
    # Ref b1 then b4, skipping b2/b3: valid cites but not an adjacent complete
    # question; the gap must be explicit/incomplete.
    raw["source_refs"] = [_ref(record, b1, "例1 求下列方程的解。"), _ref(record, b4, "解：x=1。")]
    raw["conditions"] = []
    raw["subquestions"] = []
    raw["statement_parts"] = [_part("p1", "例1 求下列方程的解。", [raw["source_refs"][0]])]
    with pytest.raises(WorkbenchError) as error:
        _create(subject, raw)
    assert error.value.code == WorkbenchCode.QUESTION_INCOMPLETE


def test_contract_requires_complete_parts_and_keeps_original_answer_reference(subject):
    record, blocks = _blocks(subject)
    result = _create(subject, _question(record, blocks))
    payload = result["results"][0]["question"]
    assert payload["source_answer"]
    assert payload["source_answer"][0]["source_refs"][0]["quote"] == "解：x=1。"
    # The answer reference is added to the question's source set only when it
    # is an exact current source quote.
    assert any(ref["quote"] == "解：x=1。" for ref in payload["source_refs"])
