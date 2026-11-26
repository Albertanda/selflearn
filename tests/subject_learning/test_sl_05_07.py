"""SL-05-07: old/new id resolution, redirects, ambiguity, stale/deleted reasons."""

from __future__ import annotations

from pathlib import Path
import uuid

import pytest

from deeptutor.subjects import material_catalog, material_text, source_anchors, study_extract
from deeptutor.subjects.learning import (
    concepts,
    extraction,
    questions,
    reference_resolution,
    relations,
)
from deeptutor.subjects.workbench_errors import WorkbenchCode, WorkbenchError
from tests.phase1 import helpers


@pytest.fixture
def runtime(tmp_path: Path):
    with helpers.isolated_runtime(tmp_path) as root:
        yield root


@pytest.fixture
def subject(runtime: Path):
    return helpers.make_subject(runtime, "SL05旧链路科目")


def _publish(subject, *, text="例1 求方程的解。\n解：x=1。\n例2 求另一个方程的解。\n解：x=2。"):
    path = subject.root / "materials" / "textbook" / "legacy.txt"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    rows, _revision, _legacy = material_catalog.effective_materials(subject.subject_id)
    record = next(row for row in rows if row["filename"] == "legacy.txt")
    projection = material_text.resolve_material_text(subject.subject_id, record["material_id"], record=record)
    block = projection["blocks"][0]
    first = source_anchors.build_anchor(subject.subject_id, record, block, "例1 求方程的解。")
    second = source_anchors.build_anchor(subject.subject_id, record, block, "解：x=1。")
    third = source_anchors.build_anchor(subject.subject_id, record, block, "例2 求另一个方程的解。")
    fourth = source_anchors.build_anchor(subject.subject_id, record, block, "解：x=2。")
    index = {
        "schema_version": 1,
        "revision": "studyrev_legacy_resolution",
        "strategy": study_extract.STRATEGY_VERSION,
        "concepts": [
            {"concept_id": "kp_old_a", "name": "方程", "aliases": [], "source_refs": [first]},
            {"concept_id": "kp_old_b", "name": "解", "aliases": [], "source_refs": [second]},
        ],
        "questions": [
            {"question_id": "q_old_a", "material_id": record["material_id"], "number": "例1", "text": "例1 求方程的解。", "source_refs": [first], "concept_ids": ["kp_old_a"], "extraction_status": "complete", "source_answer": "解：x=1。", "source_analysis": None},
            {"question_id": "q_old_b", "material_id": record["material_id"], "number": "例2", "text": "例2 求另一个方程的解。", "source_refs": [third], "concept_ids": ["kp_old_b"], "extraction_status": "complete", "source_answer": "解：x=2。", "source_analysis": None},
        ],
        "relations": [{"relation_id": "rel_old_ex", "predicate": "exercises", "from": {"kind": "question", "id": "q_old_a"}, "to": {"kind": "concept", "id": "kp_old_a"}, "source_refs": [first], "review_state": "confirmed", "created_by": "user"}],
        "exam_signals": [],
    }
    assert extraction.publish_index(subject.subject_id, index)["status"] == "published"
    state = concepts.read_state(subject.subject_id)
    return record, block, state, index


def _canonical(state, old_id):
    return str((state.get("source_publication") or {}).get("concept_map", {}).get(old_id) or "")


def test_old_concept_question_ids_resolve_to_new_and_show_source(subject):
    _record, _block, state, _index = _publish(subject)
    old_concept = _canonical(state, "kp_old_a")
    resolved = reference_resolution.resolve(subject.subject_id, "concept", "kp_old_a")
    assert resolved["status"] == "resolved"
    assert resolved["canonical_id"] == old_concept
    resolved_q = reference_resolution.resolve(subject.subject_id, "question", "q_old_a")
    assert resolved_q["status"] == "resolved"
    assert resolved_q["question"]["source_units"]
    view = reference_resolution.question_view(subject.subject_id, "q_old_a")
    assert view["material_name"] == "legacy.txt"
    assert view["source_links"][0]["quote"] == "例1 求方程的解。"
    assert view["source_links"][0]["url"]


def test_merge_then_old_link_follows_redirect_and_split_requires_choice(subject):
    _record, _block, state, _index = _publish(subject)
    a = _canonical(state, "kp_old_a")
    b = _canonical(state, "kp_old_b")
    merged = concepts.apply_commands(
        subject.subject_id,
        request_id=str(uuid.uuid4()),
        expected_revision=state["revision"],
        commands=[{"action": "merge", "source_ids": [b], "target_id": a}],
    )
    resolved = reference_resolution.resolve(subject.subject_id, "concept", "kp_old_b")
    assert resolved["status"] == "resolved"
    assert resolved["canonical_id"] == a
    split = concepts.apply_commands(
        subject.subject_id,
        request_id=str(uuid.uuid4()),
        expected_revision=merged["revision"],
        commands=[{"action": "split", "concept_id": a, "targets": [{"display_name": "甲类", "kind": "concept"}, {"display_name": "乙类", "kind": "concept"}]}],
    )
    ambiguous = reference_resolution.resolve(subject.subject_id, "concept", "kp_old_a")
    assert ambiguous["status"] == "ambiguous"
    assert len(ambiguous["choices"]) == 2
    # Both old ids are interpretable; neither silently picks one split target.
    assert reference_resolution.resolve(subject.subject_id, "concept", "kp_old_b")["status"] == "ambiguous"
    # Undo restores unambiguous old links.
    operation = split["results"][0]["operation_id"]
    concepts.undo(subject.subject_id, operation, request_id=str(uuid.uuid4()), expected_revision=split["revision"])
    assert reference_resolution.resolve(subject.subject_id, "concept", "kp_old_b")["status"] == "resolved"


def test_same_number_different_source_is_two_questions_and_view_keeps_identity(subject):
    _record, _block, state, _index = _publish(subject)
    qrows = questions.read_questions(subject.subject_id)["questions"]
    assert len(qrows) == 2
    assert qrows[0]["source_number"] == "例1" and qrows[1]["source_number"] == "例2"
    assert qrows[0]["id"] != qrows[1]["id"]
    for row in qrows:
        resolved = reference_resolution.resolve(subject.subject_id, "question", row["id"])
        assert resolved["status"] == "resolved"
        assert resolved["canonical_id"] == row["id"]


def test_stale_question_returns_reason_and_never_fabricates_current(subject):
    record, _block, _state, _index = _publish(subject)
    projection = material_text.resolve_material_text(subject.subject_id, record["material_id"], record=record)
    material_text.save_material_text(
        subject.subject_id,
        record["material_id"],
        request_id=str(uuid.uuid4()),
        expected_text_revision=projection["text_revision"],
        expected_material_revision=record["revision"],
        base_signature=projection["effective_text_signature"],
        blocks=[{"id": projection["blocks"][0]["id"], "text": "changed source"}],
    )
    resolved = reference_resolution.resolve(subject.subject_id, "question", "q_old_a")
    assert resolved["status"] == "stale"
    assert resolved["reason"] == "source_changed"
    view = reference_resolution.question_view(subject.subject_id, "q_old_a")
    assert view["source_links"][0]["status"] == "stale"


def test_unmapped_old_record_is_explicit_and_name_match_is_not_identity(subject):
    _record, _block, state, _index = _publish(subject)
    # An old index concept that was not projected (e.g. a legacy-only record)
    # resolves to a read-only projection and, if a same-name canonical concept
    # exists, lists candidates only.
    result = reference_resolution.resolve(subject.subject_id, "concept", "kp_missing")
    assert result["status"] == "not_found"
    # A legacy map entry with a matching name but no explicit id is candidate,
    # never mapped.
    current = concepts.read_concepts(subject.subject_id)["revision"]
    concepts.apply_commands(subject.subject_id, request_id=str(uuid.uuid4()), expected_revision=current, commands=[{"action": "import_legacy", "points": [{"id": "legacy_kp", "name": "方程"}]}])
    state = concepts.read_state(subject.subject_id)
    assert state["legacy"]["legacy_kp"]["status"] == "candidate"
    result = reference_resolution.resolve(subject.subject_id, "concept", "legacy_kp")
    assert result["status"] == "candidate"
    assert result["choices"]


def test_old_navigation_still_has_five_tabs_and_does_not_add_sixth():
    from pathlib import Path

    source = (Path(__file__).resolve().parents[2] / "web" / "lib" / "subject-ui-navigation.ts").read_text(encoding="utf-8")
    assert 'SUBJECT_TABS = ["materials", "study", "wrong", "exam", "summary"]' in source
    assert '"canonical"' not in source
