"""P2-B: exam pending context must not become a default fact or unique answer."""
from __future__ import annotations

import json

from deeptutor.subjects import exam_rows, study_extract
from deeptutor.subjects.learning import retrieval_snapshot


def _block(text, *, reason, role="unknown", block_id="b1"):
    return {"id": block_id, "text": text, "page": 2, "slide": None,
            "mapping": "quality_region", "quality_status": "confirmed" if reason != "exam_scope_pending" else "needs_review",
            "quality_reason": reason, "source_block_id": block_id,
            "exam_pending": reason == "exam_scope_pending", "exam_role": role,
            "exam_answer_eligible": reason == "exam_answer_confirmed"}


def test_pending_block_is_retained_as_warning_but_not_fact_eligible():
    assert exam_rows.pending_block(_block("pending", reason="exam_scope_pending"))
    assert exam_rows.confirmed_block(_block("printed", reason="exam_printed_confirmed"))
    quality = retrieval_snapshot._block_quality(
        {"quality": "needs_review", "quality_pages": []},
        _block("pending", reason="exam_scope_pending"),
    )
    assert quality["fact_eligible"] is False
    assert quality["status"] == "needs_review"
    quality = retrieval_snapshot._block_quality(
        {"quality": "needs_review", "quality_pages": []},
        _block("Paraboloid", reason="exam_answer_confirmed", role="answer"),
    )
    assert quality["fact_eligible"] is True


def test_study_validator_drops_answer_derived_from_an_adjacent_exam_block():
    pending = _block("clean stem", reason="exam_printed_confirmed", role="stem", block_id="stem")
    adjacent = _block("Paraboloid", reason="exam_answer_confirmed", role="answer", block_id="answer")
    payload = {
        "concepts": [],
        "questions": [{
            "number": "1", "text": "clean stem",
            "source_refs": [{"block_id": "stem", "quote": "clean stem"}],
            "concept_names": [], "question_type": None,
            "source_answer": "Paraboloid", "source_analysis": None,
            "extraction_status": "complete",
        }],
        "relations": [], "exam_signals": [],
    }
    result = study_extract.validate_extraction_payload(payload, [pending, adjacent])
    question = result["questions"][0]
    assert question["source_answer"] is None
    assert question["extraction_status"] == "incomplete"


def test_study_validator_drops_answer_from_pending_ref_even_if_quoted():
    pending = _block("Paraboloid", reason="exam_scope_pending", role="answer", block_id="pending")
    payload = {
        "concepts": [],
        "questions": [{
            "number": "1", "text": "Paraboloid",
            "source_refs": [{"block_id": "pending", "quote": "Paraboloid"}],
            "concept_names": [], "question_type": None,
            "source_answer": "Paraboloid", "source_analysis": None,
            "extraction_status": "complete",
        }],
        "relations": [], "exam_signals": [],
    }
    result = study_extract.validate_extraction_payload(payload, [pending])
    assert result["questions"][0]["source_answer"] is None
    assert result["questions"][0]["extraction_status"] == "incomplete"


def test_study_answer_must_be_in_same_question_evidence():
    stem = _block("clean stem", reason="exam_printed_confirmed", role="stem", block_id="stem")
    answer = _block("Paraboloid", reason="exam_answer_confirmed", role="answer", block_id="answer")
    payload = {
        "concepts": [],
        "questions": [{
            "number": "1", "text": "clean stem",
            "source_refs": [{"block_id": "stem", "quote": "clean stem"}],
            "concept_names": [], "question_type": None,
            "source_answer": "Paraboloid", "source_analysis": None,
            "extraction_status": "complete",
        }],
        "relations": [], "exam_signals": [],
    }
    result = study_extract.validate_extraction_payload(payload, [stem, answer])
    assert result["questions"][0]["source_answer"] is None
