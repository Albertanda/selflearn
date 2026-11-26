"""DQ-02-02: independent transcription and type-aware raw comparisons."""

from __future__ import annotations

import json

import pytest

from deeptutor.subjects import document_fidelity as fidelity
from deeptutor.subjects.workbench_errors import WorkbenchError


def _source_ref() -> dict:
    return {"material_id": "mat_fidelity", "source_sha256": "a" * 64,
            "material_revision": "matrev_1", "unit_kind": "page", "unit_id": "page:1",
            "physical_number": 1}


def test_transcription_input_contains_only_image_and_range():
    request = fidelity.transcription_request(
        image_ref="img_" + "1" * 24, reading_range="PDF page 1, body only",
        source_ref=_source_ref(), order_hint="top to bottom",
    )
    assert request["image_ref"].startswith("img_")
    keys = set(request)
    assert not keys & {"candidate", "candidate_text", "expected", "answer", "solution"}
    assert request["image_ref"] and request["reading_range"]
    with pytest.raises(WorkbenchError):
        fidelity.assert_independent_input({"image_ref": "img", "candidate": "known"})
    with pytest.raises(WorkbenchError):
        fidelity.assert_independent_input({"image_ref": "img", "answer": "x"})


@pytest.mark.parametrize(("candidate", "transcript", "expected"), [
    ("a", "α", "critical_symbol_difference"),
    ("l", "1", "critical_symbol_difference"),
    ("x^2", "x²", "critical_symbol_difference"),
    ("x_i", "xᵢ", "text_difference"),
    ("NH4+", "NH4⁺", "critical_symbol_difference"),
    ("not allowed", "allowed", "negation_difference"),
    ("2024-01-02", "2024-01-03", "date_difference"),
    ("5 mm", "5 cm", "unit_difference"),
])
def test_character_and_meaning_classes_are_not_silently_normalized(candidate, transcript, expected):
    result = fidelity.compare_transcript(candidate, transcript, content_type="formula" if "^" in candidate or "NH" in candidate else "text")
    assert result["fidelity_result"] == "mismatch"
    assert any(issue["code"] == expected for issue in result["issues"]), result["issues"]
    assert result["raw_candidate"] == candidate
    assert result["raw_transcript"] == transcript


def test_table_and_code_keep_rows_and_indentation():
    table = fidelity.compare_transcript("a | b\nc | d", "a | b\nc | e", content_type="table")
    assert any(issue["code"] == "table_cell_difference" for issue in table["issues"])
    code = fidelity.compare_transcript("def f():\n    return 1", "def f():\n  return 1", content_type="code")
    assert any(issue["code"] == "code_indentation_difference" for issue in code["issues"])
    assert code["fidelity_result"] == "mismatch"


def test_unreadable_marker_is_a_local_uncertain_issue():
    result = fidelity.compare_transcript("abc", "ab[UNREADABLE]", region_id="r_1")
    assert any(issue["code"] == "unreadable_glyph" and issue["certainty"] == "uncertain"
               for issue in result["issues"])
    assert result["fidelity_result"] == "mismatch"


def test_agreement_is_not_marked_covered_or_user_confirmed():
    result = fidelity.compare_transcript("same text", "same text")
    assert result["fidelity_result"] == "match"
    assert result["coverage_result"] == "complete"
    assert result["user_confirmed"] is False
    assert result["machine_reviewed"] is True
