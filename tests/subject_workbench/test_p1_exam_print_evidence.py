from deeptutor.subjects import exam_print


def _row(text, *, row_id="one", question="1.", bbox=None):
    return {
        "id": row_id, "question": question, "script": "print", "role": "stem",
        "bbox": bbox or [0.1, 0.2, 0.6, 0.3], "context_bbox": [0, 0, 1, 1],
        "evidence": [{"receipt_sha256": "crop"}], "text": text,
    }


def _block(text, *, index=0, box=None):
    return {"index": index, "bbox": box or [0.1, 0.2, 0.7, 0.32], "text": text,
            "provenance": {"receipt": "layout"}}


def test_printed_matching_preserves_conditions_and_order():
    row = _row(r"Find the distance from $(1, 2, -3)$ to $y=-2$, for $x<1$.")
    for wrong in (
        r"1. Find the distance from $(1, 2, -3)$ to $y=+2$, for $x<1$.",
        r"1. Find the distance from $(2, 1, -3)$ to $y=-2$, for $x<1$.",
        r"1. Find the distance from $(1, 2, -3)$ to $y=-2$, for $x\le 1$.",
        r"2. Find the distance from $(1, 2, -3)$ to $y=-2$, for $x<1$.",
        r"1. Find the distance from $(1, 2, -3)$ to $y=-2$, for $X<1$.",
    ):
        selected, warnings = exam_print._reconcile_question({"question": "1", "rows": [row]}, [_block(wrong)])
        assert warnings and selected == []
    exact = _block("1. Find the distance from (1, 2, −3) to y = −2, for x < 1.")
    selected, warnings = exam_print._reconcile_question({"question": "1", "rows": [row]}, [exact])
    assert not warnings and selected[0]["block"] == exact


def test_printed_block_with_unverified_extra_is_rejected():
    lead = _row("Find the area.")
    continuation = _row(
        r"The radius is $\dfrac{1}{2}$.", row_id="two", question="", bbox=[0.1, 0.30, 0.6, 0.4]
    )
    group = {"question": "1", "rows": [lead, continuation]}
    verified = r"1. Find the area. The radius is $\frac{1}{2}$."
    spanning = [0.1, 0.2, 0.7, 0.4]
    selection, warnings = exam_print._reconcile_question(group, [_block(verified, box=spanning)])
    assert len(selection) == 1 and not warnings

    for suffix in (" Answer: 8.", " 3 of 6"):
        selection, warnings = exam_print._reconcile_question(group, [_block(verified + suffix, box=spanning)])
        assert not selection and warnings[0]["code"] == "printed_block_has_unverified_text"


def test_orphan_row_and_ambiguous_geometry_stay_pending():
    row = _row("Find the area.")
    other_crop = _row("Radius is 2.", row_id="two", question="", bbox=[0.1, 0.3, 0.7, 0.4])
    other_crop["evidence"] = [{"receipt_sha256": "different-crop"}]
    groups, warnings = exam_print._group_rows([row, other_crop])
    assert groups == [{"question": "1", "rows": [row]}]
    assert warnings[0]["code"] == "printed_question_unbound"

    text = "1. Find the area."
    first, second = _block(text), _block(text, index=1, box=[0.12, 0.21, 0.7, 0.34])
    selection, warnings = exam_print._reconcile_question(groups[0], [first, second])
    assert not selection and warnings[0]["code"] == "printed_block_ambiguous"



def test_revoke_page_adoption_keeps_later_exam_decisions():
    import pytest

    from deeptutor.subjects.material_pages import _check_exam_revoke_snapshot
    from deeptutor.subjects.workbench_errors import WorkbenchError

    snapshot = {"exam_decisions": {"one": {"block_id": "old", "applied": "First reading"}}}
    rebound = {"exam_decisions": {"one": {"block_id": "new", "applied": "First reading"}}}
    _check_exam_revoke_snapshot(rebound, snapshot)
    for changed in ({}, {"exam_decisions": {"one": {"block_id": "new", "applied": "Human correction"}}},
                    {"exam_decisions": {**rebound["exam_decisions"], "two": {"applied": "Another row"}}}):
        with pytest.raises(WorkbenchError) as conflict:
            _check_exam_revoke_snapshot(changed, snapshot)
        assert conflict.value.public()["detail"].startswith("整页操作无法安全保留")
