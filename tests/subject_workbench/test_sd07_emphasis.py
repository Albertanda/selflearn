"""SD07-A2/B1: lecture sources, citations and bounded emphasis planning."""

from __future__ import annotations

import json

import pytest

from deeptutor.subjects import exam_detection


def test_plan_windows_covers_long_input_and_keeps_context():
    blocks = [
        {"id": f"b{i}", "text": ("理科" if i % 2 else "人文") + f" 第{i}段 " + "内容" * 40}
        for i in range(12)
    ]
    windows = exam_detection.plan_windows(blocks, max_chars=300, overlap=1)
    assert len(windows) >= 3
    assert [row["id"] for row in blocks] == [
        row["id"] for window in windows for row in window["blocks"]
    ]
    assert all(window["char_count"] <= 300 for window in windows)
    assert windows[0]["context_after"] and windows[1]["context_before"]


def test_parse_v5_keeps_categories_and_rejects_fake_quote():
    blocks = [
        {"id": "b1", "text": "这个定理去年考过，但今年不考。"},
        {"id": "b2", "text": "这个结论可能考，重点理解。"},
    ]
    raw = json.dumps(
        {
            "points": [
                {
                    "topic": "定理",
                    "content": "定理去年考过，今年不考",
                    "signal_kind": "past_exam_recollection",
                    "evidence": [{"block_id": "b1", "quote": "去年考过"}],
                },
                {
                    "topic": "结论",
                    "content": "结论可能考",
                    "signal_kind": "possible_exam",
                    "evidence": [{"block_id": "b2", "quote": "这个结论可能考"}],
                },
            ]
        },
        ensure_ascii=False,
    )
    points = exam_detection.parse_points_v5(raw, blocks)
    assert [row["signal_kind"] for row in points] == ["past_exam_recollection", "possible_exam"]
    assert points[0]["candidate_id"].startswith("ec_")
    bad = json.dumps(
        {
            "points": [
                {
                    "topic": "x",
                    "content": "x",
                    "signal_kind": "explicit_exam",
                    "evidence": [{"block_id": "b1", "quote": "今年必考"}],
                }
            ]
        },
        ensure_ascii=False,
    )
    with pytest.raises(Exception):
        exam_detection.parse_points_v5(bad, blocks)
