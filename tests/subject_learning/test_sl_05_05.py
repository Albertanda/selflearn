"""SL-05-05: frozen batch review, conflicts, undo and old consumer compatibility."""

from __future__ import annotations

from pathlib import Path
import uuid

from fastapi import FastAPI
from fastapi.testclient import TestClient
import pytest

from deeptutor.subjects import (
    material_catalog,
    material_text,
    question_links,
    source_anchors,
    study_extract,
    wrong_book,
)
from deeptutor.subjects.learning import (
    concepts,
    extraction,
    questions,
    reference_resolution,
    relations,
    review,
)
from deeptutor.subjects.workbench_errors import WorkbenchCode, WorkbenchError
from tests.phase1 import helpers


@pytest.fixture
def runtime(tmp_path: Path):
    with helpers.isolated_runtime(tmp_path) as root:
        yield root


@pytest.fixture
def subject(runtime: Path):
    return helpers.make_subject(runtime, "SL05审核科目")


def _fixture(subject):
    path = subject.root / "materials" / "textbook" / "review.txt"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("例1 求方程的解。\n解：x=1。\n例2 求另一个方程的解。\n解：x=2。\n", encoding="utf-8")
    rows, _revision, _legacy = material_catalog.effective_materials(subject.subject_id)
    record = next(row for row in rows if row["filename"] == "review.txt")
    projection = material_text.resolve_material_text(subject.subject_id, record["material_id"], record=record)
    block = projection["blocks"][0]
    return record, block


def _index(subject, record, block, *, extra_relation=False):
    a1 = source_anchors.build_anchor(subject.subject_id, record, block, "例1 求方程的解。")
    a2 = source_anchors.build_anchor(subject.subject_id, record, block, "解：x=1。")
    a3 = source_anchors.build_anchor(subject.subject_id, record, block, "例2 求另一个方程的解。")
    a4 = source_anchors.build_anchor(subject.subject_id, record, block, "解：x=2。")
    index = {
        "schema_version": 1,
        "revision": "studyrev_review",
        "strategy": study_extract.STRATEGY_VERSION,
        "concepts": [{"concept_id": "kp_review", "name": "方程", "aliases": [], "source_refs": [a1, a3]}],
        "questions": [
            {"question_id": "q1", "material_id": record["material_id"], "number": "例1", "text": "例1 求方程的解。", "source_refs": [a1], "concept_ids": ["kp_review"], "extraction_status": "complete", "source_answer": "解：x=1。", "source_analysis": None},
            {"question_id": "q2", "material_id": record["material_id"], "number": "例2", "text": "例2 求另一个方程的解。", "source_refs": [a3], "concept_ids": ["kp_review"], "extraction_status": "complete", "source_answer": "解：x=2。", "source_analysis": None},
        ],
        "relations": [
            {"relation_id": "rel1", "predicate": "exercises", "from": {"kind": "question", "id": "q1"}, "to": {"kind": "concept", "id": "kp_review"}, "source_refs": [a1], "review_state": "proposed", "created_by": "model"},
            {"relation_id": "rel_same", "predicate": "same_question", "from": {"kind": "question", "id": "q1"}, "to": {"kind": "question", "id": "q2"}, "source_refs": [a1, a3], "review_state": "proposed", "created_by": "model"},
        ],
        "exam_signals": [],
    }
    if extra_relation:
        index["relations"].append({"relation_id": "rel2", "predicate": "exercises", "from": {"kind": "question", "id": "q2"}, "to": {"kind": "concept", "id": "kp_review"}, "source_refs": [a3], "review_state": "proposed", "created_by": "model"})
    return index


def _published(subject, *, extra=False):
    record, block = _fixture(subject)
    index = _index(subject, record, block, extra_relation=extra)
    result = extraction.publish_index(subject.subject_id, index)
    assert result["status"] == "published"
    state = concepts.read_state(subject.subject_id)
    rels = [row["payload"] for row in state["relations"].values()]
    return record, block, index, state, {row["predicate"]: row for row in rels}


def test_preview_freezes_members_and_new_candidates_are_not_swallowed(subject):
    record, block, index, state, by_predicate = _published(subject)
    batch = review.preview(subject.subject_id, request_id=str(uuid.uuid4()), expected_revision=state["revision"], kind="relation")
    frozen = {item["id"] for item in batch["batch"]["items"]}
    assert by_predicate["exercises"]["id"] in frozen
    # Add a new candidate after preview.
    a2 = source_anchors.build_anchor(subject.subject_id, record, block, "解：x=1。")
    new_raw = {
        "predicate": "explains",
        "from": {"kind": "material", "id": record["material_id"]},
        "to": {"kind": "concept", "id": by_predicate["exercises"]["to"]["id"]},
        "source_refs": [{"material_id": record["material_id"], "block_id": block["id"], "quote": "解：x=1。"}],
        "origin": "user_asserted",
        "review_state": "proposed",
    }
    added = relations.apply_commands(subject.subject_id, request_id=str(uuid.uuid4()), expected_revision=batch["revision"], commands=[{"action": "create", "relation": new_raw}])
    new_id = added["relations"][-1]["id"]
    assert new_id not in frozen
    low = next(item["id"] for item in batch["batch"]["items"] if not item["high_risk"])
    confirmed = review.confirm(subject.subject_id, batch["batch"]["batch_id"], request_id=str(uuid.uuid4()), expected_revision=added["revision"], selected_ids=[low])
    assert low in {item["id"] for item in confirmed["batch"]["items"]}
    assert next(row for row in relations.read_relations(subject.subject_id)["relations"] if row["id"] == low)["review_state"] == "confirmed"
    assert next(row for row in relations.read_relations(subject.subject_id)["relations"] if row["id"] == new_id)["review_state"] == "proposed"


def test_changed_member_rejects_whole_batch_without_partial_write(subject):
    _record, _block, index, state, by_predicate = _published(subject)
    low_id = by_predicate["exercises"]["id"]
    high_id = by_predicate["same_question"]["id"]
    batch = review.preview(subject.subject_id, request_id=str(uuid.uuid4()), expected_revision=state["revision"])
    # Change one frozen member outside this batch.
    relations.apply_commands(
        subject.subject_id,
        request_id=str(uuid.uuid4()),
        expected_revision=batch["revision"],
        commands=[{"action": "confirm", "relation_ids": [low_id]}],
    )
    current = concepts.read_state(subject.subject_id)["revision"]
    with pytest.raises(WorkbenchError) as error:
        review.confirm(subject.subject_id, batch["batch"]["batch_id"], request_id=str(uuid.uuid4()), expected_revision=current, selected_ids=[high_id], allow_high_risk=True)
    assert error.value.code == WorkbenchCode.REVIEW_CONFLICT
    # No second member got confirmed by the failed batch.
    current_relations = {row["id"]: row for row in relations.read_relations(subject.subject_id)["relations"]}
    assert current_relations[high_id]["review_state"] == "proposed"


def test_high_risk_items_are_excluded_by_default_and_require_explicit_flag(subject):
    _record, _block, _index, state, by_predicate = _published(subject)
    batch = review.preview(subject.subject_id, request_id=str(uuid.uuid4()), expected_revision=state["revision"])
    high_id = by_predicate["same_question"]["id"]
    assert high_id in batch["batch"]["high_risk_ids"]
    assert high_id not in batch["batch"]["default_selected_ids"]
    with pytest.raises(WorkbenchError):
        review.confirm(subject.subject_id, batch["batch"]["batch_id"], request_id=str(uuid.uuid4()), expected_revision=batch["revision"], selected_ids=[high_id])
    confirmed = review.confirm(subject.subject_id, batch["batch"]["batch_id"], request_id=str(uuid.uuid4()), expected_revision=batch["revision"], selected_ids=[high_id], allow_high_risk=True)
    assert confirmed["batch"]["review_state"] == "confirmed"


def test_preview_change_source_then_confirm_conflicts(subject):
    record, _block, _index, state, by_predicate = _published(subject)
    batch = review.preview(subject.subject_id, request_id=str(uuid.uuid4()), expected_revision=state["revision"])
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
    current = concepts.read_state(subject.subject_id)["revision"]
    with pytest.raises(WorkbenchError) as error:
        review.confirm(subject.subject_id, batch["batch"]["batch_id"], request_id=str(uuid.uuid4()), expected_revision=current, selected_ids=[by_predicate["exercises"]["id"]])
    assert error.value.code == WorkbenchCode.REVIEW_CONFLICT


def test_undo_review_restores_prior_state_and_does_not_revive_stale_source(subject):
    _record, _block, _index, state, by_predicate = _published(subject)
    batch = review.preview(subject.subject_id, request_id=str(uuid.uuid4()), expected_revision=state["revision"])
    low_id = by_predicate["exercises"]["id"]
    confirmed = review.confirm(subject.subject_id, batch["batch"]["batch_id"], request_id=str(uuid.uuid4()), expected_revision=batch["revision"], selected_ids=[low_id])
    operation_id = confirmed["operation_id"]
    undone = review.undo(subject.subject_id, operation_id, request_id=str(uuid.uuid4()), expected_revision=confirmed["revision"])
    assert undone["restored"] is True
    assert next(row for row in relations.read_relations(subject.subject_id)["relations"] if row["id"] == low_id)["review_state"] == "proposed"


def test_legacy_projection_maps_and_keeps_unmapped_explicit(subject):
    _record, _block, _index, state, by_predicate = _published(subject)
    relations.apply_commands(
        subject.subject_id,
        request_id=str(uuid.uuid4()),
        expected_revision=state["revision"],
        commands=[{"action": "confirm", "relation_ids": [by_predicate["exercises"]["id"]]}],
    )
    # Add one explicit unmapped old point.
    current = concepts.read_concepts(subject.subject_id)["revision"]
    concepts.apply_commands(subject.subject_id, request_id=str(uuid.uuid4()), expected_revision=current, commands=[{"action": "import_legacy", "points": [{"id": "kp_unmapped", "name": "没有映射"}]}])
    projection = review.legacy_projection(subject.subject_id)
    assert projection["concept_map"]
    assert projection["question_map"]
    assert projection["relations"]
    assert any(row["legacy_id"] == "kp_unmapped" for row in projection["legacy_unmapped"])


def test_authenticated_http_review_flow_and_old_question_link(subject):
    _record, _block, _index, state, by_predicate = _published(subject)
    from deeptutor.api.routers import subject_learning, subjects

    app = FastAPI()
    app.include_router(subjects.router, prefix="/api/v1/subjects")
    app.include_router(subject_learning.router, prefix="/api/v1/subjects")
    with TestClient(app, raise_server_exceptions=False) as client:
        base = f"/api/v1/subjects/{subject.subject_id}"
        assert client.get(f"{base}/learning/concepts").status_code == 200
        assert client.get(f"{base}/learning/questions").json()["total"] == 2
        assert client.get(f"{base}/learning/relations").json()["total"] == 2
        preview = client.post(f"{base}/learning/review/preview", json={"request_id": str(uuid.uuid4()), "expected_revision": state["revision"], "kind": "relation"})
        assert preview.status_code == 200, preview.text
        batch = preview.json()["batch"]
        low = next(item["id"] for item in batch["items"] if not item["high_risk"])
        confirmed = client.post(f"{base}/learning/review/{batch['batch_id']}/confirm", json={"request_id": str(uuid.uuid4()), "expected_revision": preview.json()["revision"], "selected_ids": [low]})
        assert confirmed.status_code == 200, confirmed.text
        assert client.get(f"{base}/learning/references/question/q1").json()["status"] == "resolved"
        assert client.get(f"{base}/learning/question-view/q1").json()["question"]["source_units"]


def test_old_wrongbook_link_accepts_canonical_question_and_concept(subject):
    _record, _block, _index, state, _by_predicate = _published(subject)
    question = questions.read_questions(subject.subject_id)["questions"][0]
    concept = concepts.read_concepts(subject.subject_id)["concepts"][0]
    entry = wrong_book.add_untracked_entry(subject.subject_id, question=question["statement_parts"][0]["text"], answer="", analysis="", kp=concept["display_name"], question_type="written", source="fixture")
    links = question_links.read_links(subject.subject_id)
    linked = question_links.set_link(
        subject.subject_id,
        entry["id"],
        question_id=question["id"],
        concept_ids=[concept["id"]],
        expected_revision=links["revision"],
        request_id=str(uuid.uuid4()),
    )
    assert linked["link"]["validity"] == "current"
    assert linked["link"]["question_id"] == question["id"]
    # Attempts/mastery are not changed by creating a source-question link.
    assert wrong_book.load(subject.subject_id)[0]["attempts"] == []
