"""Coordinator regressions: legacy labels must not manufacture current evidence."""

import copy

import pytest

from deeptutor.subjects.learning.legacy_projection import project_snapshot
from tests.subject_learning.test_sl_01_03 import _snapshot


@pytest.mark.parametrize("field,value", [
    ("quote", "Invented evidence"),
    ("block_id", "absent_block"),
    ("text_revision", "txt_old"),
    ("material_revision", "matrev_old"),
    ("text_revision", ""),
])
def test_unverifiable_anchor_stays_unmapped(field, value):
    snapshot = _snapshot()
    question = snapshot["study_index"]["questions"][0]
    question["source_refs"][0][field] = value
    result = project_snapshot(snapshot)
    assert not any(row["legacy_id"] == "legacy-q1" for row in result["questions"])
    failure = next(row for row in result["legacy_unmapped"] if row.get("legacy_id") == "legacy-q1")
    assert failure["legacy_record"] == question


def test_material_identity_and_availability_are_required_for_current_sources():
    for update in ({"material_id": "mat_other"}, {"status": "unavailable"}):
        snapshot = _snapshot()
        snapshot["texts"]["mat_a"].update(update)
        result = project_snapshot(snapshot)
        assert not any(row["legacy_id"] == "legacy-q1" for row in result["questions"])


def test_dropped_anchor_does_not_turn_partial_question_into_complete():
    snapshot = _snapshot()
    question = snapshot["study_index"]["questions"][0]
    invalid = copy.deepcopy(question["source_refs"][0])
    invalid["block_id"] = "absent_continuation"
    question["source_refs"].append(invalid)
    projected = project_snapshot(snapshot)["questions"][0]["question"]
    assert projected["extraction_status"] == "incomplete"
    assert "legacy_source_reference_unmapped" in projected["missing_parts"]


def test_current_label_cannot_validate_invented_question_body():
    snapshot = _snapshot()
    snapshot["study_index"]["questions"][0]["text"] = "Entirely invented problem statement"
    projected = project_snapshot(snapshot)["questions"][0]["question"]
    assert projected["extraction_status"] == "incomplete"
    assert "legacy_statement_not_anchored" in projected["missing_parts"]


def test_locator_comes_from_verified_block_and_preserves_audio_time():
    snapshot = _snapshot()
    snapshot["study_index"]["questions"][0]["source_refs"][0]["page"] = 900
    result = project_snapshot(snapshot)
    assert result["questions"][0]["question"]["source_refs"][0]["locator"] == {"kind": "page", "page": 1}
    block = snapshot["texts"]["mat_a"]["blocks"][0]
    block.pop("page")
    block["time_range"] = {"start_ms": 200, "end_ms": 500, "accuracy": "chunk"}
    result = project_snapshot(snapshot)
    assert result["materials"][0]["content_parts"][0]["source_refs"][0]["locator"] == {
        "kind": "time_range", "start_ms": 200, "end_ms": 500,
    }


def test_block_warning_is_not_promoted_to_complete_by_document_pass():
    snapshot = _snapshot()
    snapshot["texts"]["mat_a"]["blocks"][0]["quality_status"] = "needs_review"
    material = project_snapshot(snapshot)["materials"][0]
    assert material["content_parts"][0]["completeness"] != "complete"
    assert material["quality"][0]["risk"] == "warning"


def test_catalog_replacement_and_foreign_subject_cannot_be_current():
    snapshot = _snapshot()
    snapshot["materials"][0]["revision"] = "matrev_replaced"
    result = project_snapshot(snapshot)
    assert not any(row["legacy_id"] == "legacy-q1" for row in result["questions"])
    snapshot = _snapshot()
    snapshot["study_index"]["questions"][0]["source_refs"][0]["subject_id"] = "another-subject"
    result = project_snapshot(snapshot)
    assert not any(row["legacy_id"] == "legacy-q1" for row in result["questions"])
