"""Regression tests for frozen review and source assertion boundaries."""
import pytest

from deeptutor.subjects.learning import relations, review
from deeptutor.subjects.workbench_errors import WorkbenchError


def test_required_signal_needs_positive_source_and_excluded_mixed_year_rejected():
    for claim, quote, year in [
        ("required", "这是一份普通讲义。", None),
        ("required", "考点不确定是否必考。", None),
        ("excluded", "2025年考过，但2026年不考。", 2025),
    ]:
        with pytest.raises(WorkbenchError):
            relations._normalize_signal("s", {"claim": claim, "quote": quote, "term": None, "exam_year": year}, refs=[{"quote": quote}], current_year=2026)


def test_frozen_concept_proposal_must_preserve_source_snapshot(monkeypatch):
    item = {"kind":"concept_proposal", "id":"p", "revision":"proposal_v1", "predicate":"alias_of", "from_concept_id":"a", "to_concept_id":"b", "literals":["A", "B"], "review_state":"proposed", "risk":False, "high_risk":False, "source_refs":[{"quote":"old"}], "summary":"A / B -> b"}
    monkeypatch.setattr(review.concept_proposals, "propose", lambda *a, **k: {"proposals":[{"id":"p", "predicate":"alias_of", "from_concept_id":"a", "to_concept_id":"b", "literals":["A", "B"], "source_refs":[{"quote":"new"}]}]})
    with pytest.raises(WorkbenchError):
        review._revalidate_batch("s", {"concepts":{}}, {"items":[item]})


def test_review_undo_rejects_concept_edited_after_confirmation(monkeypatch):
    state = {"operations":{"op":{"domain":"review", "before_concepts":{"c":{"payload":{"revision":"old"}}}, "after_concepts":{"c":"after"}}}, "concepts":{"c":{"payload":{"revision":"new"}}}, "review_batches":{}}
    monkeypatch.setattr(review.concepts, "run_command", lambda *a, mutate, **kw: mutate(state))
    with pytest.raises(WorkbenchError):
        review.undo("s", "op", request_id="r", expected_revision="r")


def test_source_explicit_exam_signal_must_name_its_concept():
    state = {"concepts": {"c": {"status": "active", "payload": {"display_name": "微积分", "aliases": []}}}}
    payload = {"predicate": "exam_signal", "origin": "source_explicit", "to": {"kind": "concept", "id": "c"}, "exam_signal": {"claim": "required", "quote": "物理今年必考", "term": None, "exam_year": None}, "source_refs": [{"quote": "物理今年必考"}]}
    with pytest.raises(WorkbenchError):
        relations._validate_assertion(state, "s", payload)
    payload["exam_signal"]["quote"] = "微积分和物理，物理今年必考"
    payload["source_refs"][0]["quote"] = payload["exam_signal"]["quote"]
    with pytest.raises(WorkbenchError):
        relations._validate_assertion(state, "s", payload)


def test_merged_concepts_cannot_turn_confirmed_relation_into_self_edge(monkeypatch):
    state = {"concepts": {"a": {"status":"merged", "merged_into":"b"}, "b": {"status":"active"}}, "relations": {"r": {"payload": {"id":"r", "predicate":"requires", "from":{"kind":"concept","id":"a"}, "to":{"kind":"concept","id":"b"}, "validity":"current", "review_state":"confirmed"}}}}
    with pytest.raises(WorkbenchError):
        relations._validate_graph(state)


def test_confirmed_old_relation_with_ambiguous_split_is_not_current(monkeypatch):
    monkeypatch.setattr(relations.concepts, "refs_validity", lambda *_: "current")
    state = {"concepts": {"a":{"status":"split", "split_into":["b", "c"]}, "b":{"status":"active"}, "c":{"status":"active"}, "d":{"status":"active"}}}
    record = {"payload": {"id":"r", "predicate":"requires", "from":{"kind":"concept","id":"a"}, "to":{"kind":"concept","id":"d"}, "source_refs":[{}], "review_state":"confirmed", "origin":"user_asserted"}}
    assert relations._public_relation("s", record, state)["validity"] == "stale"


def test_legacy_unlocated_signal_never_claims_current(monkeypatch):
    from deeptutor.subjects import study_relations
    monkeypatch.setattr(study_relations.exam_points, "load", lambda _: [{"id":"e", "confirmed":True, "content":"考试重点", "level":"explicit"}])
    signal = study_relations.legacy_signals("s")[0]
    assert signal["validity"] == "stale"
    assert signal["source_status"] == "legacy_unlocated"


def test_confirmed_signal_without_supported_relation_is_stale(monkeypatch):
    monkeypatch.setattr(relations.concepts, "refs_validity", lambda *_: "current")
    signal = {"signal_id": "s1", "review_state": "confirmed", "source_refs": [{"quote":"wrong"}]}
    assert relations._public_signal("subject", signal, {"relations": {}})["validity"] == "stale"


def test_human_review_of_inferred_exam_association_preserves_inferred_origin():
    payload = {"predicate": "exam_signal", "origin": "ai_inferred",
               "exam_signal": {"claim": "excluded", "quote": "不考", "term": None, "exam_year": None},
               "source_refs": [{"quote": "不考"}]}
    relations._validate_assertion({}, "subject", payload)
    assert payload["origin"] == "ai_inferred"
    payload["exam_signal"]["claim"] = "required"
    with pytest.raises(WorkbenchError):
        relations._validate_assertion({}, "subject", payload)


def test_preview_default_selection_can_confirm_an_inferred_exam_association(tmp_path):
    import uuid

    from deeptutor.subjects import source_anchors
    from deeptutor.subjects.learning import concepts, extraction
    from tests.phase1 import helpers
    from tests.subject_learning.test_sl_05_07 import _publish

    with helpers.isolated_runtime(tmp_path) as root:
        subject = helpers.make_subject(root, "inferred review")
        record, block, _state, index = _publish(subject, text="例1 求方程的解。\n解：x=1。\n例2 求另一个方程的解。\n解：x=2。\n不考")
        index["revision"] = "studyrev_inferred_review"
        index["exam_signals"] = [{"signal_id": "signal_review", "claim": "excluded", "quote": "不考",
                                 "concept_ids": ["kp_old_a"], "review_state": "proposed", "created_by": "model",
                                 "source_refs": [source_anchors.build_anchor(subject.subject_id, record, block, "不考")]}]
        extraction.publish_index(subject.subject_id, index)
        state = concepts.read_state(subject.subject_id)
        result = review.preview(subject.subject_id, request_id=str(uuid.uuid4()), expected_revision=state["revision"], kind="relation")
        batch = result["batch"]
        assert batch["default_selected_ids"]
        review.confirm(subject.subject_id, batch["batch_id"], request_id=str(uuid.uuid4()),
                       expected_revision=result["revision"], selected_ids=batch["default_selected_ids"])
        signal_relation = next(row for row in concepts.read_state(subject.subject_id)["relations"].values() if row["payload"]["predicate"] == "exam_signal")
        assert signal_relation["payload"]["origin"] == "ai_inferred"
        assert signal_relation["payload"]["review_state"] == "confirmed"
