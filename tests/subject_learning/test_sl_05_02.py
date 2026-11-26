"""SL-05-02: bounded concept/relation proposals and independent review axes."""

from __future__ import annotations

from pathlib import Path
import uuid

import pytest

from deeptutor.subjects import material_catalog, material_text
from deeptutor.subjects.learning import concept_proposals, concepts, relations
from deeptutor.subjects.workbench_errors import WorkbenchCode, WorkbenchError
from tests.phase1 import helpers


@pytest.fixture
def runtime(tmp_path: Path):
    with helpers.isolated_runtime(tmp_path) as root:
        yield root


@pytest.fixture
def subject(runtime: Path):
    return helpers.make_subject(runtime, "SL05建议科目")


def _source(subject, text="条件概率定义。边界条件与初始条件不同。A 需要 B。B 是基础。"):
    path = subject.root / "materials" / "textbook" / "proposal.txt"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    rows, _revision, _legacy = material_catalog.effective_materials(subject.subject_id)
    record = next(row for row in rows if row["filename"] == "proposal.txt")
    projection = material_text.resolve_material_text(subject.subject_id, record["material_id"], record=record)
    return record, projection["blocks"][0]


def _create(subject, name, *, aliases=None, kind="concept"):
    current = concepts.read_concepts(subject.subject_id)["revision"]
    result = concepts.apply_commands(
        subject.subject_id,
        request_id=str(uuid.uuid4()),
        expected_revision=current,
        commands=[{"action": "create", "display_name": name, "kind": kind, "aliases": aliases or []}],
    )
    return next(row for row in result["concepts"] if row["display_name"] == name), result["revision"]


def _rel(subject, record, block, *, quote, predicate, first, second, review="proposed", origin="ai_inferred", exam=None, year=0):
    ref = {"material_id": record["material_id"], "block_id": block["id"], "quote": quote}
    payload = {
        "action": "create",
        "relation": {
            "predicate": predicate,
            "from": first,
            "to": second,
            "source_refs": [ref],
            "origin": origin,
            "review_state": review,
        },
    }
    if exam is not None:
        payload["relation"]["exam_signal"] = exam
    return payload


def test_proposals_are_bounded_candidates_and_never_change_identity(subject):
    _create(subject, "条件概率")
    _create(subject, "条件概率定义")
    _create(subject, "边界条件")
    _create(subject, "初始条件")
    before = concepts.read_concepts(subject.subject_id)
    result = concept_proposals.propose(subject.subject_id)
    after = concepts.read_concepts(subject.subject_id)
    assert before == after
    assert result["count"] <= 120
    assert result["bounded"]["comparisons"] <= 2048
    pairs = {tuple(sorted((row["from_concept_id"], row["to_concept_id"]))) for row in result["proposals"]}
    names = {row["id"]: row["display_name"] for row in after["concepts"]}
    assert any({names[a], names[b]} == {"条件概率", "条件概率定义"} for a, b in pairs)
    # Boundary and initial conditions are similar but not identity candidates
    # under the bounded rule.
    assert not any({names[a], names[b]} == {"边界条件", "初始条件"} for a, b in pairs)
    assert all(row["origin"] == "ai_inferred" and row["review_state"] == "proposed" for row in result["proposals"])


def test_proposals_do_not_compare_every_concept_pair(subject):
    current = concepts.read_concepts(subject.subject_id)["revision"]
    commands = [{"action": "create", "display_name": f"独立单词{i}", "kind": "concept"} for i in range(60)]
    result = concepts.apply_commands(subject.subject_id, request_id=str(uuid.uuid4()), expected_revision=current, commands=commands)
    assert len(result["concepts"]) == 60
    proposals = concept_proposals.propose(subject.subject_id)
    assert proposals["bounded"]["comparisons"] < 60 * 59 // 2


def test_relation_origin_review_and_validity_are_independent_and_stale_not_fact(subject):
    record, block = _source(subject)
    a, _ = _create(subject, "A")
    b, revision = _create(subject, "B")
    quote = "A 需要 B。"
    result = relations.apply_commands(
        subject.subject_id,
        request_id=str(uuid.uuid4()),
        expected_revision=revision,
        commands=[_rel(subject, record, block, quote=quote, predicate="requires", first={"kind": "concept", "id": a["id"]}, second={"kind": "concept", "id": b["id"]})],
    )
    relation_id = result["relations"][0]["id"]
    assert result["relations"][0]["review_state"] == "proposed"
    assert result["relations"][0]["origin"] == "ai_inferred"
    assert relations.context_relations(subject.subject_id) == []
    confirmed = relations.apply_commands(
        subject.subject_id,
        request_id=str(uuid.uuid4()),
        expected_revision=result["revision"],
        commands=[{"action": "confirm", "relation_ids": [relation_id]}],
    )
    assert confirmed["relations"][0]["review_state"] == "confirmed"
    assert relations.fact_relations(subject.subject_id)
    # A source text change does not erase the audit decision, but it removes
    # the relation from current facts.
    from deeptutor.subjects import material_text

    text_state = material_text.read_state(subject.subject_id)
    # Use the public text revision route through the service's subject lock.
    projection = material_text.resolve_material_text(subject.subject_id, record["material_id"], record=record)
    block_id = projection["blocks"][0]["id"]
    material_text.save_material_text(
        subject.subject_id,
        record["material_id"],
        request_id=str(uuid.uuid4()),
        expected_text_revision=projection["text_revision"],
        expected_material_revision=record["revision"],
        base_signature=projection["effective_text_signature"],
        blocks=[{"id": block_id, "text": "changed source"}],
    )
    current = relations.read_relations(subject.subject_id)["relations"][0]
    assert current["review_state"] == "confirmed"
    assert current["validity"] == "stale"
    assert relations.fact_relations(subject.subject_id) == []


def test_confirmed_requires_cycle_rejects_whole_batch_and_leaves_state(subject):
    record, block = _source(subject)
    a, _ = _create(subject, "A")
    b, revision = _create(subject, "B")
    one = relations.apply_commands(
        subject.subject_id,
        request_id=str(uuid.uuid4()),
        expected_revision=revision,
        commands=[_rel(subject, record, block, quote="A 需要 B。", predicate="requires", first={"kind": "concept", "id": a["id"]}, second={"kind": "concept", "id": b["id"]}, review="confirmed", origin="user_asserted")],
    )
    before = concepts.read_state(subject.subject_id)
    with pytest.raises(WorkbenchError) as error:
        relations.apply_commands(
            subject.subject_id,
            request_id=str(uuid.uuid4()),
            expected_revision=one["revision"],
            commands=[_rel(subject, record, block, quote="B 是基础。", predicate="requires", first={"kind": "concept", "id": b["id"]}, second={"kind": "concept", "id": a["id"]}, review="confirmed", origin="user_asserted")],
        )
    assert error.value.code == WorkbenchCode.RELATION_CONFLICT
    after = concepts.read_state(subject.subject_id)
    assert len(after["relations"]) == 1
    assert after["revision"] == before["revision"]


def test_requires_without_evidence_is_rejected(subject):
    a, _ = _create(subject, "A")
    b, revision = _create(subject, "B")
    with pytest.raises(WorkbenchError):
        relations.apply_commands(
            subject.subject_id,
            request_id=str(uuid.uuid4()),
            expected_revision=revision,
            commands=[{"action": "create", "relation": {"predicate": "requires", "from": {"kind": "concept", "id": a["id"]}, "to": {"kind": "concept", "id": b["id"]}, "source_refs": [], "origin": "user_asserted", "review_state": "confirmed"}}],
        )


def test_negation_year_and_high_risk_default_exclusion(subject):
    record, block = _source(subject, "考点2026 年必考，去年考过但今年不考。")
    a, revision = _create(subject, "考点")
    quote = "考点2026 年必考"
    result = relations.apply_commands(
        subject.subject_id,
        request_id=str(uuid.uuid4()),
        expected_revision=revision,
        commands=[_rel(subject, record, block, quote=quote, predicate="exam_signal", first={"kind": "exam_signal", "id": "sig_pending"}, second={"kind": "concept", "id": a["id"]}, origin="source_explicit", review="proposed", exam={"claim": "required", "quote": quote, "term": None, "exam_year": 2026})],
    )
    rel = result["relations"][0]
    assert rel["exam_signal"]["claim"] == "required"
    assert rel["exam_signal"]["exam_year"] == 2026
    assert rel["high_risk"] is True
    review = __import__("deeptutor.subjects.learning.review", fromlist=["preview"])
    batch = review.preview(subject.subject_id, request_id=str(uuid.uuid4()), expected_revision=result["revision"])
    assert rel["id"] in batch["batch"]["high_risk_ids"]
    assert rel["id"] not in batch["batch"]["default_selected_ids"]
    with pytest.raises(WorkbenchError):
        review.confirm(
            subject.subject_id,
            batch["batch"]["batch_id"],
            request_id=str(uuid.uuid4()),
            expected_revision=batch["revision"],
            selected_ids=[rel["id"]],
        )


def test_excluded_negation_is_preserved_and_required_negation_is_rejected(subject):
    record, block = _source(subject, "考点今年不考。")
    a, revision = _create(subject, "考点")
    quote = "考点今年不考。"
    with pytest.raises(WorkbenchError):
        relations.apply_commands(
            subject.subject_id,
            request_id=str(uuid.uuid4()),
            expected_revision=revision,
            commands=[_rel(subject, record, block, quote=quote, predicate="exam_signal", first={"kind": "exam_signal", "id": "sig_pending"}, second={"kind": "concept", "id": a["id"]}, origin="source_explicit", review="proposed", exam={"claim": "required", "quote": quote, "term": None, "exam_year": None})],
        )
    result = relations.apply_commands(
        subject.subject_id,
        request_id=str(uuid.uuid4()),
        expected_revision=revision,
        commands=[_rel(subject, record, block, quote=quote, predicate="exam_signal", first={"kind": "exam_signal", "id": "sig_pending"}, second={"kind": "concept", "id": a["id"]}, origin="source_explicit", review="proposed", exam={"claim": "excluded", "quote": quote, "term": None, "exam_year": None})],
    )
    assert result["signals"][0]["claim"] == "excluded"
    assert "不考" in result["signals"][0]["quote"]


def test_relation_suggestion_validation_never_confirms(subject):
    record, block = _source(subject)
    a, _ = _create(subject, "A")
    b, _ = _create(subject, "B")
    hints = [{
        "from_concept_id": a["id"],
        "to_concept_id": b["id"],
        "predicate": "requires",
        "source_refs": [{"material_id": record["material_id"], "block_id": block["id"], "quote": "A 需要 B。"}],
    }]
    result = concept_proposals.propose_relations(subject.subject_id, hints)
    assert result["count"] == 1
    assert result["proposals"][0]["origin"] == "ai_inferred"
    assert result["proposals"][0]["review_state"] == "proposed"
    assert concepts.read_state(subject.subject_id)["relations"] == {}
