"""P2-A: read-only row comparison without inventing same-source identity."""
from __future__ import annotations

from deeptutor.subjects import exam_rows


def _row(text, *, row_id, role="working", script="handwriting", bbox=None, question="", context=None):
    return {
        "id": row_id, "text": text, "question": question, "role": role, "script": script,
        "bbox": bbox or [0.1, 0.2, 0.6, 0.3], "context_bbox": context or [0, 0, 1, 1],
        "page": 2, "order": 0, "evidence": [{"receipt_sha256": "r", "image_sha256": "i", "model": "m"}],
    }


def _layout(text, *, block_id="layout_0", bbox=None):
    return {
        "id": block_id, "text": text, "bbox": bbox or [0.05, 0.15, 0.9, 0.4],
        "block_index": 0, "label": "display_formula", "receipt_sha256": "layout-receipt",
        "source_sha256": "s" * 64, "provider": "PaddleOCR",
        "provenance": {"kind": "local_layout", "receipt": "layout-receipt"},
        "scope": "layout_block", "readonly": True,
    }


def test_layout_term_conflict_preserves_both_readings_and_original_row_identity():
    row = _row("Paraboloid", row_id="exam_answer", role="answer",
               bbox=[0.35, 0.25, 0.55, 0.33])
    layout = _layout("(x-1)^2+(z+1)^2=6y+3 Parabola", bbox=[0.05, 0.18, 0.9, 0.38])
    comparison = exam_rows.build_comparison([row], [layout], page=2, source_sha256="s" * 64)
    assert comparison["readonly"] is True
    assert comparison["rows"][0]["id"] == "exam_answer"
    assert comparison["rows"][0]["text"] == "Paraboloid"
    assert comparison["layout_blocks"][0]["text"].endswith("Parabola")
    assert comparison["layout_blocks"][0]["readonly"] is True
    conflict = comparison["conflicts"][0]
    assert conflict["kind"] == "term_conflict"
    assert conflict["row_term"] == "paraboloid" and conflict["layout_term"] == "parabola"
    assert conflict["resolved_by_row_id"] is None
    assert not comparison["groups"]


def test_cancellation_conflict_keeps_raw_cancel_and_is_not_resolved_by_role():
    first = _row(r"$\cancel{2x}+\cancel{4y}+x^2-\cancel{x}+\frac{1}{4}=\frac{5}{2}$",
                 row_id="exam_cancel_a", bbox=[0.10, 0.30, 0.80, 0.38])
    second = _row(r"$\cancel{x}+\cancel{2y}+x^2-\cancel{x}+\frac{1}{4}=\frac{5}{2}$",
                  row_id="exam_cancel_b", bbox=[0.11, 0.31, 0.81, 0.39])
    layout = _layout(first["text"], bbox=[0.05, 0.25, 0.9, 0.45])
    decision = {"exam_cancel_a": {"attribution": {"role": "answer", "script": "handwriting"},
                                  "applied": first["text"]}}
    comparison = exam_rows.build_comparison(
        [first, second], [layout], decisions=decision, page=2, source_sha256="s" * 64
    )
    conflict = comparison["conflicts"][0]
    assert conflict["kind"] == "reading_conflict"
    assert conflict["resolved_by_row_id"] is None
    assert "\\cancel{2x}" in comparison["rows"][0]["text"]
    assert "\\cancel{x}" in comparison["rows"][1]["text"]
    assert comparison["layout_blocks"][0]["text"] == first["text"]


def test_box_offset_to_neighbour_stays_possible_not_same_source():
    left = _row("2x + 4y = 5", row_id="left", bbox=[0.1, 0.2, 0.6, 0.28])
    right = _row("x^2 = 1", row_id="right", bbox=[0.1, 0.29, 0.6, 0.37])
    layout_left = _layout("2x+4y=5", block_id="layout_left", bbox=[0.05, 0.18, 0.7, 0.27])
    layout_right = _layout("x^2=1", block_id="layout_right", bbox=[0.05, 0.30, 0.7, 0.39])
    comparison = exam_rows.build_comparison(
        [left, right], [layout_left, layout_right], page=2, source_sha256="s" * 64
    )
    assert not comparison["groups"]
    assert not comparison["conflicts"]


def test_same_word_at_different_positions_and_cross_role_are_not_merged():
    first = _row("Paraboloid", row_id="a", role="answer", bbox=[0.1, 0.2, 0.4, 0.3])
    second = _row("Paraboloid", row_id="b", role="answer", bbox=[0.1, 0.7, 0.4, 0.8])
    third = _row("Paraboloid", row_id="c", role="working", bbox=[0.1, 0.2, 0.4, 0.3])
    comparison = exam_rows.build_comparison([first, second, third], [], page=2, source_sha256="s" * 64)
    assert not comparison["groups"]


def test_chain_overlap_is_ambiguous_and_never_verified():
    rows = [
        _row("aa bb cc", row_id="a", bbox=[0.1, 0.2, 0.5, 0.3]),
        _row("aa bb cc", row_id="b", bbox=[0.1, 0.25, 0.5, 0.35]),
        _row("aa bb cc", row_id="c", bbox=[0.1, 0.30, 0.5, 0.40]),
    ]
    comparison = exam_rows.build_comparison(rows, [], page=2, source_sha256="s" * 64)
    group = comparison["groups"][0]
    assert group["confidence"] == "ambiguous"
    assert group["kind"] == "possible_correspondence"
    assert set(group["row_ids"]) == {"a", "b", "c"}
    assert not any(item.get("confidence") == "verified" for item in comparison["groups"])


def test_replace_is_atomic_explicit_and_keeps_old_history():
    old = _row("Parabola", row_id="old", role="answer", bbox=[0.1, 0.2, 0.4, 0.3])
    new = _row("Paraboloid", row_id="new", role="answer", bbox=[0.1, 0.2, 0.4, 0.3])
    entry = {
        "exam_decisions": {"old": {"block_id": "blk", "applied": "【答案 · 手写】 Parabola",
                                    "before": "", "added": True, "page": 2,
                                    "evidence": old["evidence"], "attribution": {"question": "1", "role": "answer", "script": "handwriting"}}},
        "blocks": [{"id": "blk", "text": "【答案 · 手写】 Parabola", "page": 2}],
    }
    unit = {"current_blocks": entry["blocks"], "parse_blocks": []}
    exam_rows.decide(entry, unit, new, "replace_exam_row", replace_row_id="old")
    assert list(entry["exam_decisions"]) == ["new"]
    assert entry["exam_decisions"]["new"]["replaced_row_id"] == "old"
    assert entry["exam_decision_history"][-1]["action"] == "replace_exam_row"
    assert "Paraboloid" in entry["blocks"][0]["text"]
    assert "Parabola" not in entry["blocks"][0]["text"]



def test_multiline_layout_does_not_prove_distinct_or_distant_rows_identical():
    layout = _layout("Use the preceding result.\nUse the preceding result.",
                     bbox=[.05, .12, .90, .64])
    rows = [
        _row("Use the preceding result.", row_id="left", question="1", bbox=[.1, .17, .7, .22]),
        _row("Use the preceding result.", row_id="right", question="2", bbox=[.1, .17, .7, .22]),
        _row("Use the preceding result.", row_id="lower", question="1", bbox=[.1, .45, .7, .50]),
        _row("Use the preceding result.", row_id="printed", role="stem", script="print",
             question="1", bbox=[.1, .17, .7, .22]),
    ]
    result = exam_rows.build_comparison(rows, [layout], page=2, source_sha256="s" * 64)
    assert not any(group["confidence"] == "verified" for group in result["groups"])
    assert not any("right" in group["row_ids"] or "printed" in group["row_ids"]
                   for group in result["groups"])


def test_exact_pair_needs_independent_tight_layout_without_collapsing_formula_signs():
    left = _row("derive x + 2y = 5", row_id="left", question="1", bbox=[.10, .22, .70, .27])
    right = _row("derive x - 2y = 5", row_id="right", question="1", bbox=[.11, .223, .71, .273])
    for row in (left, right):
        row["evidence"] = [{"receipt_sha256": row["id"], "image_sha256": "i", "model": "other engine"}]
    layout = _layout(left["text"], bbox=[.095, .21, .72, .281])
    result = exam_rows.build_comparison([left, right], [layout], page=2, source_sha256="s" * 64)
    assert len(result["groups"]) == 1
    assert result["groups"][0]["confidence"] == "verified"
    assert result["groups"][0]["kind"] == "reading_conflict"
    assert result["conflicts"][0]["resolved_by_row_id"] is None

    selected = {"right": {"applied": right["text"], "replaced_row_id": "left"}}
    reviewed = exam_rows.build_comparison([left, right], [layout], decisions=selected, page=2)
    assert reviewed["conflicts"][0]["resolved_by_row_id"] == "right"
    assert {row["id"] for row in reviewed["rows"]} == {"left", "right"}

    selected["right"]["applied"] = "~~" + right["text"] + "~~"
    struck = exam_rows.build_comparison([left, right], [layout], decisions=selected, page=2)
    assert struck["conflicts"][0]["resolved_by_row_id"] is None
    selected["right"]["applied"] = right["text"]
    for row in (left, right):
        row["evidence"][0]["model"] = layout["provider"]
    shared = exam_rows.build_comparison([left, right], [layout], decisions=selected, page=2)
    assert shared["groups"][0]["confidence"] == "possible"
    assert shared["conflicts"][0]["resolved_by_row_id"] is None


def test_one_layout_with_chain_overlap_never_enables_replacement():
    rows = []
    for index, top in enumerate((.21, .232, .254)):
        row = _row("derive x + 2y = 5", row_id=str(index), question="1",
                   bbox=[.10, top, .70, top + .045])
        row["evidence"] = [{"receipt_sha256": str(index), "image_sha256": "i", "model": "other engine"}]
        rows.append(row)
    layout = _layout(rows[0]["text"], bbox=[.09, .20, .72, .30])
    result = exam_rows.build_comparison(rows, [layout], page=2, source_sha256="s" * 64)
    assert len(result["groups"]) == 1
    assert result["groups"][0]["confidence"] == "ambiguous"
