"""P2 learning and retrieval regressions for answer role and scoped evidence."""

from copy import deepcopy

import pytest

from deeptutor.subjects import exam_rows, material_page_evidence, material_pages, study_extract
from deeptutor.subjects.learning import questions, retrieval_snapshot


def _scoped_block(block_id, text, role, *, number="1", eligible=False, pending=False, page=2, scope="review-2"):
    return {
        "id": block_id, "material_id": "exam-material", "text": text, "page": page,
        "exam_question": number, "exam_scope_id": scope, "exam_managed": True,
        "exam_role": role, "exam_answer_eligible": eligible, "exam_pending": pending,
    }


def _extract(blocks, refs, answer="Paraboloid", *, number="1", conditions=None, text=None):
    row = {
        "number": number, "text": text if text is not None else refs[0][1],
        "source_refs": [{"block_id": block_id, "quote": quote} for block_id, quote in refs],
        "concept_names": [], "question_type": None,
        "source_answer": answer, "source_analysis": None, "extraction_status": "complete",
    }
    if conditions:
        row["conditions"] = conditions
    return study_extract.validate_extraction_payload(
        {"questions": [row], "concepts": [], "relations": [], "exam_signals": []}, blocks
    )["questions"][0]


def test_scoped_answer_requires_current_stem_and_exact_same_question_quote():
    stem = _scoped_block("stem", "Name the surface.", "stem")
    answer = _scoped_block("answer", "Name: Paraboloid", "answer", eligible=True)
    other = _scoped_block("different", "A different question's condition", "stem", number="4")
    blocks = [stem, answer, other]
    refs = [("stem", stem["text"]), ("answer", "Paraboloid")]
    literal = _extract(blocks, refs)
    assert literal["text"] == stem["text"] and literal["source_answer"] == "Paraboloid"
    assert _extract(blocks, refs, number="4")["source_answer"] is None
    assert _extract(blocks, [("answer", "Paraboloid")])["source_answer"] is None
    assert _extract(blocks, [("stem", stem["text"]), ("answer", "Name:")])["source_answer"] is None
    assert _extract(blocks, refs, conditions=[{"block_id": "different", "quote": other["text"]}])["source_answer"] is None
    assert _extract([stem, {**answer, "exam_question": "4"}, other], refs)["source_answer"] is None
    assert _extract([stem, {**answer, "exam_scope_id": "another"}, other], refs)["source_answer"] is None
    assert _extract([stem, {**answer, "exam_answer_eligible": False}, other], refs)["source_answer"] is None


def test_citing_pending_requires_warning_and_never_populates_answer():
    body = "【试卷待核 · 第 3 页】Paraboloid（原页可核对，不作为唯一答案）"
    pending = _scoped_block("pending", body, None, pending=True)
    with pytest.raises(study_extract.ExtractionError, match="omits the exam review warning"):
        _extract([pending], [("pending", "Paraboloid")])
    answer = _extract([pending], [("pending", body)])
    assert answer["source_answer"] is None and answer["extraction_status"] == "incomplete"
    assert answer["text"] == body and answer["source_refs"] == [{"block_id": "pending", "quote": body}]


def test_explicit_cancellation_and_ambiguous_scope_cannot_qualify_an_answer():
    hand = {
        "id": "hand", "question": "", "role": "answer", "script": "handwriting", "text": "Paraboloid",
        "bbox": [0.20, 0.28, 0.75, 0.33], "context_bbox": [0.05, 0.05, 0.95, 0.45],
    }
    printed = {"question": "1.", "rows": [{"bbox": [0.10, 0.10, 0.80, 0.14]}]}
    comparison = {"rows": [hand], "printed_questions": [printed]}
    entry = {
        "review_scope": {"scope_id": "scope", "confirmed_row_ids": ["hand"]},
        "exam_decisions": {"hand": {"applied": "Paraboloid", "attribution": {"role": "answer"}}},
    }
    assert exam_rows.answer_eligibility(comparison, entry, scope_current=True)["hand"]["answer_eligible"]
    crossing = {**comparison, "printed_questions": [
        printed, {"question": "4", "rows": [{"bbox": [0.10, 0.38, 0.80, 0.41]}]},
    ]}
    assert exam_rows.answer_eligibility(crossing, entry, scope_current=True)["hand"]["reason"] == "no_same_question"
    wrong = deepcopy(entry)
    wrong["exam_decisions"]["hand"]["attribution"]["question"] = "4"
    assert exam_rows.answer_eligibility(comparison, wrong, scope_current=True)["hand"]["reason"] == "no_same_question"
    cancellation = chr(92) + "cancel{Paraboloid}"
    struck = {**comparison, "rows": [{**hand, "text": cancellation}]}
    assert exam_rows.answer_eligibility(struck, entry, scope_current=True)["hand"]["reason"] == "cancelled_or_struck"
    assert not exam_rows.answer_capable_block({"quality_reason": "exam_answer_confirmed", "text": cancellation})
    assert not exam_rows.answer_capable_block({"quality_reason": "exam_answer_unqualified", "text": "Paraboloid"})


def test_parser_archive_mutation_changes_warm_snapshot_generation(tmp_path, monkeypatch):
    record = {"material_id": "exam", "sha256": "c" * 64, "kind": "exam", "filename": "exam.pdf"}
    review = {"materials": {"exam": {"pages": {"page:2": {"review_scope": {"source_sha256": "c" * 64, "page": 2}}}}}}
    monkeypatch.setattr(material_pages, "read_state", lambda _sid: review)
    monkeypatch.setattr(exam_rows, "eligible", lambda _record: True)
    monkeypatch.setattr(exam_rows, "_root", lambda *_args: tmp_path / "rows")
    monkeypatch.setattr(material_page_evidence, "_directory", lambda *_args: tmp_path / "layout")
    read = lambda: retrieval_snapshot._exam_evidence_revision("isolated", [record])
    initial = read()
    capture = tmp_path / "rows" / "2" / "receipt.json"
    capture.parent.mkdir(parents=True)
    capture.write_text("first")
    added = read()
    assert added != initial
    capture.write_text("changed payload")
    assert read() != added
    capture.unlink()
    assert read() == initial


def test_canonical_api_requires_positive_bound_refs(monkeypatch):
    from deeptutor.subjects import source_anchors
    from deeptutor.subjects.learning import concepts

    blocks = {
        "stem": {"id": "stem", "page": 2, "quality_reason": "exam_printed_confirmed"},
        "answer": {"id": "answer", "page": 2, "text": "Paraboloid", "quality_reason": "exam_answer_confirmed"},
        "other": {"id": "other", "page": 2, "text": "Paraboloid", "quality_reason": "exam_answer_unqualified"},
    }
    lookup = {"stem": "1", "answer": "1", "other": "4"}
    state = {"review_scope": {"scope_id": "scope", "block_questions": lookup}}
    monkeypatch.setattr(concepts, "_current_block", lambda _sid, mid, block_id: ({"material_id": mid}, {}, blocks[block_id]))
    monkeypatch.setattr(source_anchors, "_confirmed_exam_entry", lambda *_args: (state, True))
    stem, answer, other = [{"material_id": "exam", "block_id": block_id} for block_id in blocks]
    assert questions._scoped_exam_refs("safe", [stem, answer], "1") == ([answer], [])
    assert questions._scoped_exam_refs("safe", [stem, answer], "4") == ([], [])
    assert questions._scoped_exam_refs("safe", [answer], "1") == ([], [])
    assert questions._scoped_exam_refs("safe", [stem, answer, other], "1") == ([], [])
