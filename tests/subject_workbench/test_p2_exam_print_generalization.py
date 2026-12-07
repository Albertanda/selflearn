"""P2-C deterministic layout fixtures for exam_print boundaries."""
from __future__ import annotations

from deeptutor.subjects import exam_print


def _row(text, *, q="1.", bbox, rid, context=(0, 0, 1, 1), script="print", role="stem"):
    return {"id": rid, "question": q, "script": script, "role": role, "text": text,
            "bbox": list(bbox), "context_bbox": list(context), "order": 0,
            "evidence": [{"receipt_sha256": "full"}]}


def _block(text, *, index=0, bbox):
    return {"text": text, "index": index, "bbox": list(bbox), "label": "text",
            "provenance": {"receipt": "layout"}}


def test_cross_column_same_label_is_split_and_not_reconciled_across_columns():
    rows = [
        _row("Left question text", bbox=(0.05, 0.2, 0.45, 0.3), rid="left"),
        _row("Right question text", bbox=(0.55, 0.2, 0.95, 0.3), rid="right"),
    ]
    groups, warnings = exam_print._group_rows(rows)
    assert len(groups) == 2
    assert any(item["code"] == "duplicate_printed_question_label" for item in warnings)
    left = _block("1. Left question text", index=0, bbox=(0.05, 0.2, 0.45, 0.3))
    right = _block("1. Right question text", index=1, bbox=(0.55, 0.2, 0.95, 0.3))
    chosen, problems = exam_print._reconcile_question(groups[0], [left, right])
    assert not problems and [entry["block"] for entry in chosen] == [left]


def test_unlabelled_continuation_does_not_cross_column_boundary():
    rows = [
        _row("Left question text", bbox=(0.05, 0.2, 0.45, 0.3), rid="left"),
        _row("Right question text", bbox=(0.55, 0.2, 0.95, 0.3), rid="right"),
        _row("continuation of left", q="", bbox=(0.05, 0.3, 0.45, 0.4), rid="cont"),
    ]
    groups, warnings = exam_print._group_rows(rows)
    assert [group["question"] for group in groups] == ["1", "1"]
    assert [row["id"] for row in groups[0]["rows"]] == ["left"]
    assert any(item["code"] == "printed_question_unbound" for item in warnings)


def test_layout_block_with_footer_or_duplicate_text_is_not_adopted():
    row = _row("Find the area.", bbox=(0.1, 0.2, 0.6, 0.3), rid="one")
    group = {"question": "1", "rows": [row]}
    exact = "1. Find the area."
    selected, warnings = exam_print._reconcile_question(group, [_block(exact, bbox=(0.1, 0.2, 0.7, 0.35))])
    assert len(selected) == 1 and not warnings
    selected, warnings = exam_print._reconcile_question(group, [
        _block(exact + " 3 of 6", bbox=(0.1, 0.2, 0.7, 0.4)),
    ])
    assert not selected and warnings[0]["code"] == "printed_block_has_unverified_text"
    selected, warnings = exam_print._reconcile_question(group, [
        _block(exact, index=0, bbox=(0.1, 0.2, 0.7, 0.35)),
        _block(exact, index=1, bbox=(0.1, 0.2, 0.7, 0.35)),
    ])
    assert not selected and warnings[0]["code"] == "printed_block_ambiguous"


def test_missing_or_wrong_box_never_matches_and_handwriting_is_not_a_stem():
    row = _row("Find the area.", bbox=(0.1, 0.2, 0.6, 0.3), rid="one")
    group = {"question": "1", "rows": [row]}
    # Far-away block contains the same words but cannot be this row.
    selected, warnings = exam_print._reconcile_question(group, [
        _block("1. Find the area.", bbox=(0.1, 0.8, 0.7, 0.9)),
    ])
    assert not selected and warnings[0]["code"] == "printed_block_missing"
    handwriting = _row("Find the area.", bbox=(0.1, 0.2, 0.6, 0.3), rid="hand",
                       script="handwriting", role="answer")
    groups, _warnings = exam_print._group_rows([handwriting])
    assert groups == []


def test_question_order_conflict_does_not_make_an_unlabelled_row_a_stem():
    rows = [
        _row("Question two text", q="2.", bbox=(0.05, 0.1, 0.9, 0.2), rid="q2"),
        _row("Question one text", q="1.", bbox=(0.05, 0.4, 0.9, 0.5), rid="q1"),
        _row("unowned line", q="", bbox=(0.05, 0.6, 0.9, 0.7), rid="orphan"),
    ]
    groups, warnings = exam_print._group_rows(rows)
    # The unlabelled line is after Q1 and same crop, so a labelled-order
    # continuation is allowed only as the Q1 continuation; the blocks still
    # have to match the complete Q1 text.  A conflicting Q2 block cannot be
    # used for that group.
    assert [group["question"] for group in groups] == ["2", "1"]
    q1 = next(group for group in groups if group["question"] == "1")
    chosen, problems = exam_print._reconcile_question(q1, [
        _block("2. Question two text", bbox=(0.05, 0.1, 0.9, 0.2)),
    ])
    assert not chosen and problems


def test_single_model_path_without_layout_stays_a_candidate():
    row = _row("Find the area.", bbox=(0.1, 0.2, 0.6, 0.3), rid="one")
    group = {"question": "1", "rows": [row]}
    selected, warnings = exam_print._reconcile_question(group, [])
    assert selected == []
    assert warnings and warnings[0]["code"] == "printed_block_missing"
    groups, orphan = exam_print._group_rows([])
    assert groups == [] and orphan == []
