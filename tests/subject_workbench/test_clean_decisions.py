"""SUB-R2-02: deterministic blocks and strict decision validation."""
from __future__ import annotations

import json

import pytest

from deeptutor.subjects.lecture_cleaning import (
    CleanDecisionError,
    MAX_CONTEXT_CHARS,
    MAX_DECISIONS_PER_WINDOW,
    MAX_WINDOW_CHARS,
    build_blocks,
    build_window_plan,
    coverage_for_windows,
    parse_decision_output,
    validate_decision_payload,
)

RAW = (
    "老师：今天讲条件概率。P(A|B)=P(A∩B)/P(B)，其中 P(B)>0。这个必考。\n\n"
    "老师：看例 1，一批零件有 3 个次品，随机不放回抽取 2 个。\n\n"
    "（电话铃响）喂，我晚点回你。\n\n"
    "学生：老师，这个去年考过但今年不考吗？\n\n"
    "老师：去年考过，但今年明确不考。重点还是条件概率。\n\n"
    "……静音……"
)


def decisions_for(blocks, mapping=None):
    mapping = mapping or {}
    rows = []
    for block in blocks:
        decision, reason, speaker = mapping.get(block["id"], ("keep", "teaching", "teacher"))
        rows.append({
            "block_id": block["id"],
            "decision": decision,
            "reason": reason,
            "speaker_hint": speaker,
        })
    return rows


def test_blocks_are_exact_original_slices_and_do_not_lose_formulas_or_negation():
    blocks = build_blocks(RAW, "lraw_test")
    assert blocks
    assert "".join(block["text"] for block in blocks).replace("\n", "").replace(" ", "") == RAW.replace("\n", "").replace(" ", "")
    for block in blocks:
        assert block["text"] == RAW[block["char_start"]:block["char_end"]]
        assert len(block["text"]) <= 1600
    joined = "".join(block["text"] for block in blocks)
    assert "P(A|B)=P(A∩B)/P(B)" in joined
    assert "今年明确不考" in joined
    assert "例 1" in joined


def test_windows_cover_each_block_once_and_respect_context_and_size_limits():
    raw = "\n".join(f"第{i}句：条件概率的定义与例题。" for i in range(400))
    blocks = build_blocks(raw, "lraw_windows")
    windows = build_window_plan(blocks)
    all_ids = [row["id"] for window in windows for row in window["decisions"]]
    assert all_ids == [block["id"] for block in blocks]
    assert len(all_ids) == len(set(all_ids))
    for window in windows:
        assert len(window["decisions"]) <= MAX_DECISIONS_PER_WINDOW
        assert sum(len(row["text"]) + 1 for row in window["decisions"]) + sum(
            len(row["text"]) + 1 for row in window["context"]
        ) <= MAX_WINDOW_CHARS
        assert sum(len(row["text"]) + 1 for row in window["context"]) <= MAX_CONTEXT_CHARS


def test_valid_ordered_decisions_are_accepted_and_review_defaults_are_not_selected():
    blocks = build_blocks(RAW, "lraw_test")
    decisions = decisions_for(blocks)
    decisions[1].update(decision="review", reason="speaker_uncertain", speaker_hint="unknown")
    parsed = validate_decision_payload({"decisions": decisions}, blocks)
    assert [row["block_id"] for row in parsed] == [row["id"] for row in blocks]
    assert parsed[1]["decision"] == "review"


@pytest.mark.parametrize("mutate", [
    lambda rows: rows[:-1],
    lambda rows: rows + [dict(rows[0])],
    lambda rows: rows[:-1] + [{**rows[-1], "block_id": "lb_fake"}],
    lambda rows: [dict(rows[1]), dict(rows[0])] + rows[2:],
    lambda rows: [{**rows[0], "decision": "maybe"}] + rows[1:],
    lambda rows: [{**rows[0], "reason": "whatever"}] + rows[1:],
    lambda rows: [{**rows[0], "speaker_hint": "verified"}] + rows[1:],
    lambda rows: [{**rows[0], "text": "模型改写正文"}] + rows[1:],
])
def test_missing_duplicate_fake_reordered_invalid_and_unknown_fields_are_rejected(mutate):
    blocks = build_blocks(RAW, "lraw_test")
    rows = decisions_for(blocks)
    with pytest.raises(CleanDecisionError):
        validate_decision_payload({"decisions": mutate(rows)}, blocks)


def test_empty_truncated_fenced_trailing_and_non_object_outputs_are_not_success():
    blocks = build_blocks(RAW, "lraw_test")
    good = json.dumps({"decisions": decisions_for(blocks)}, ensure_ascii=False)
    assert parse_decision_output(good, blocks)
    for bad in ("", "   ", "{", '{"decisions": [', '{"decisions": [], "other": 1}',
                '{"decisions": []} trailing', "[]"):
        with pytest.raises(CleanDecisionError):
            parse_decision_output(bad, blocks)
    with pytest.raises(CleanDecisionError):
        parse_decision_output(good + good, blocks)


def test_coverage_is_semantically_consistent_after_partial_failure():
    long_raw = "\n".join(f"第{i}句：条件概率的定义、例题与考试提醒。" for i in range(500))
    blocks = build_blocks(long_raw, "lraw_cov")
    windows = build_window_plan(blocks)
    assert len(windows) >= 2
    completed = {0: decisions_for(windows[0]["decisions"])}
    coverage = coverage_for_windows(blocks, windows, completed, failed_window=1)
    assert coverage["processed"] == coverage["successful"] + coverage["failed"]
    assert coverage["total"] == coverage["processed"] + coverage["unprocessed"]
    assert coverage["state"] in ("partial", "failed")
    done = {index: decisions_for(window["decisions"]) for index, window in enumerate(windows)}
    full = coverage_for_windows(blocks, windows, done)
    assert full["state"] == "complete"
    assert full["successful"] == len(blocks)
    assert full["unprocessed"] == 0
