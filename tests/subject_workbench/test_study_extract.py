"""SUB-R3-02: strict evidence-bound concept/question extraction."""

from __future__ import annotations

import pytest

from deeptutor.subjects import study_extract


def _block(block_id: str, text: str, *, page: int | None = None) -> dict:
    return {
        "id": block_id,
        "text": text,
        "page": page,
        "slide": None,
        "section": None,
        "material_id": "mat_a",
        "material_revision": "matrev_a",
    }


def _valid_payload() -> dict:
    return {
        "concepts": [
            {
                "name": "条件概率",
                "quote": "条件概率定义 P(A|B)=P(AB)/P(B)。",
                "block_id": "b1",
                "aliases": ["条件概率定义"],
            }
        ],
        "questions": [
            {
                "number": "例1",
                "text": "例1 设P(B)>0，写出条件概率的定义。",
                "source_refs": [
                    {"block_id": "b2", "quote": "例1 设P(B)>0，写出条件概率的定义。"}
                ],
                "concept_names": ["条件概率"],
                "question_type": "定义题",
                "source_answer": None,
                "source_analysis": None,
                "extraction_status": "complete",
            }
        ],
        "relations": [],
        "exam_signals": [],
    }


def test_valid_extraction_keeps_exact_question_and_missing_answer_unknown():
    blocks = [
        _block("b1", "条件概率定义 P(A|B)=P(AB)/P(B)。"),
        _block("b2", "例1 设P(B)>0，写出条件概率的定义。"),
    ]
    result = study_extract.validate_extraction_payload(_valid_payload(), blocks)
    assert result["questions"][0]["text"] == "例1 设P(B)>0，写出条件概率的定义。"
    assert result["questions"][0]["source_answer"] is None
    assert result["questions"][0]["extraction_status"] == "complete"
    assert result["concepts"][0]["name"] == "条件概率"


def test_cross_page_question_is_merged_from_exact_refs_and_marked_incomplete():
    first = "例1 设随机变量序列独立同分布，"
    second = "（续）证明样本均值依概率收敛。"
    blocks = [_block("p1", first, page=2), _block("p2", second, page=3)]
    payload = {
        "concepts": [
            {"name": "大数定律", "quote": "大数定律", "block_id": "p1", "aliases": []}
        ],
        "questions": [
            {
                "number": "例1",
                "text": first + "\n" + second,
                "source_refs": [
                    {"block_id": "p1", "quote": first},
                    {"block_id": "p2", "quote": second},
                ],
                "concept_names": ["大数定律"],
                "question_type": None,
                "source_answer": None,
                "source_analysis": None,
                "extraction_status": "incomplete",
            }
        ],
        "relations": [],
        "exam_signals": [],
    }
    # The concept quote must be a real substring; this fixture's first block has
    # no standalone "大数定律" text, so use the existing subject candidate path.
    payload["concepts"] = []
    payload["questions"][0]["concept_names"] = []
    result = study_extract.validate_extraction_payload(
        payload, blocks, existing_concept_names=["大数定律"]
    )
    assert result["questions"][0]["text"] == first + "\n" + second
    assert result["questions"][0]["extraction_status"] == "incomplete"


def test_two_chapters_with_example_one_get_distinct_stable_ids():
    common = dict(
        subject_id="s1",
        material_id="mat_a",
        material_revision="matrev_a",
        number="例1",
    )
    first = study_extract.stable_question_id(
        **common,
        refs=[{"block_id": "b1", "quote": "例1 条件概率。"}],
        text="例1 条件概率。",
    )
    second = study_extract.stable_question_id(
        **common,
        refs=[{"block_id": "b2", "quote": "例1 随机变量。"}],
        text="例1 随机变量。",
    )
    again = study_extract.stable_question_id(
        **common,
        refs=[{"block_id": "b1", "quote": "例1 条件概率。"}],
        text="例1 条件概率。",
    )
    assert first != second
    assert first == again
    assert first.startswith("q_")


@pytest.mark.parametrize(
    "mutate, message",
    [
        (lambda p: p["concepts"][0].update(quote="编造的原文"), "exact"),
        (lambda p: p["questions"][0].update(text="被改写后的题目"), "exact"),
        (
            lambda p: p["questions"][0].update(
                source_answer="未经源文给出的答案"
            ),
            "source_answer",
        ),
        (lambda p: p["concepts"][0].update(secret="extra"), "fields"),
        (lambda p: p["questions"][0].update(concept_names=["不存在的知识点"]), "concept"),
        (
            lambda p: p["questions"][0].update(
                source_refs=[{"block_id": "outside", "quote": "x"}]
            ),
            "block_id",
        ),
    ],
)
def test_invented_quote_text_answer_or_attributes_are_rejected(mutate, message):
    payload = _valid_payload()
    mutate(payload)
    blocks = [
        _block("b1", "条件概率定义 P(A|B)=P(AB)/P(B)。"),
        _block("b2", "例1 设P(B)>0，写出条件概率的定义。"),
    ]
    with pytest.raises(study_extract.ExtractionError) as exc:
        study_extract.validate_extraction_payload(payload, blocks)
    assert message in str(exc.value)


def test_plan_windows_are_bounded_and_split_many_blocks():
    blocks = [_block(f"b{i}", "x" * 1500) for i in range(20)]
    windows = study_extract.plan_material_windows(
        blocks, context_window=None, max_tokens=2048
    )
    assert len(windows) >= 4
    assert all(len(window["blocks"]) >= 1 for window in windows)
    assert sum(len(window["blocks"]) for window in windows) == len(blocks)
    assert all(window["source_chars"] <= study_extract.MAX_WINDOW_CHARS for window in windows)
    # Every source block appears exactly once as a decision block, and only as
    # bounded context in later windows.
    ids = [row["id"] for window in windows for row in window["blocks"]]
    assert ids == [row["id"] for row in blocks]


def _fake_source(index: int) -> dict:
    return {
        "record": {"material_id": f"mat_{index}", "revision": "matrev_x", "sha256": "a" * 64},
        "material_id": f"mat_{index}",
        "material_revision": "matrev_x",
        "sha256": "a" * 64,
        "filename": f"f{index}.txt",
        "kind": "textbook",
        "representation": "document",
        "supported": True,
        "unsupported_reason": "",
        "blocks": [_block("b1", "知识点：测试\n\n例1 题。")],
    }


def test_many_windows_and_large_output_estimate_are_planned_not_rejected(monkeypatch):
    model = {"model": "stub", "fingerprint": "f" * 24, "context_window": None, "output_limit": 4096}
    monkeypatch.setattr(
        study_extract, "source_materials", lambda subject_id, ids: [_fake_source(i) for i in range(129)]
    )
    plan = study_extract.plan_jobs("s1", None, model)
    assert plan["window_count"] == 129
    monkeypatch.setattr(
        study_extract, "source_materials", lambda subject_id, ids: [_fake_source(i) for i in range(40)]
    )
    plan = study_extract.plan_jobs("s1", None, model)
    assert plan["window_count"] == 40
    assert plan["output_budget"] > study_extract.TOTAL_OUTPUT_BUDGET
    from deeptutor.subjects.workbench_errors import WorkbenchError

    with pytest.raises(WorkbenchError):
        study_extract.plan_jobs("s1", None, model, max_single_output=8192)
