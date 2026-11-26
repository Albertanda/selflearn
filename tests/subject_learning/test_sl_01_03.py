"""SL-01-03 read-only legacy projection and its zero-write contract."""

from __future__ import annotations

import copy
import hashlib
import json
from pathlib import Path

from deeptutor.subjects.learning import contracts
from deeptutor.subjects.learning.legacy_projection import (
    READ_PRIORITY,
    project_snapshot,
    read_legacy_snapshot,
)

SHA_A = "a" * 64
SHA_B = "b" * 64


def _text(material_id: str, sha: str, text_revision: str, blocks: list[dict]) -> dict:
    return {
        "material_id": material_id,
        "material_revision": "matrev_" + material_id[-1],
        "source_sha256": sha,
        "text_revision": text_revision,
        "status": "available",
        "quality": "pass",
        "quality_signature": "quality_r1",
        "origin": "auto",
        "stale_user_revision": False,
        "blocks": blocks,
    }


def _block(block_id: str, text: str, page: int = 1) -> dict:
    return {
        "id": block_id,
        "text": text,
        "source_block_id": block_id,
        "page": page,
        "slide": None,
        "section": None,
        "char_range": {"start": 0, "end": len(text), "unit": "codepoint"},
        "mapping": "exact",
        "quality_status": "pass",
        "quality_reason": "",
    }


def _anchor(material_id: str, text_revision: str, block_id: str, quote: str, *, validity: str = "current") -> dict:
    return {
        "anchor_id": "src_" + block_id,
        "material_id": material_id,
        "material_revision": "matrev_" + material_id[-1],
        "text_revision": text_revision,
        "block_id": block_id,
        "quote": quote,
        "page": 1,
        "validity": validity,
    }


def _snapshot() -> dict:
    text_a = _text("mat_a", SHA_A, "txt_a", [_block("blk_a", "Example question. Answer: 3.5. Analysis: divide by two.")])
    text_b = _text("mat_b", SHA_B, "txt_b", [_block("blk_b", "Second example. Answer: 7.", page=2)])
    q1 = {
        "question_id": "legacy-q1",
        "material_id": "mat_a",
        "number": "例1",
        "text": "Example question.",
        "question_type": "计算题",
        "concept_ids": ["kp1"],
        "source_refs": [_anchor("mat_a", "txt_a", "blk_a", "Example question.")],
        "source_answer": "3.5",
        "source_analysis": "divide by two",
        "extraction_status": "complete",
    }
    q2 = {
        "question_id": "legacy-q2",
        "material_id": "mat_b",
        "number": "例1",
        "text": "Second example.",
        "question_type": "计算题",
        "concept_ids": ["kp1"],
        "source_refs": [_anchor("mat_b", "txt_b", "blk_b", "Second example.")],
        "source_answer": "7",
        "source_analysis": None,
        "extraction_status": "complete",
    }
    q3 = {
        "question_id": "legacy-q3",
        "material_id": "mat_a",
        "number": "例2",
        "text": "Example question.",
        "concept_ids": [],
        "source_refs": [_anchor("mat_a", "txt_a", "blk_a", "Example question.", validity="stale")],
        "source_answer": None,
        "source_analysis": None,
        "extraction_status": "complete",
    }
    q4 = {
        "question_id": "legacy-q4",
        "material_id": "mat_a",
        "number": "例3",
        "text": "No anchor question.",
        "concept_ids": [],
        "source_refs": [],
        "source_answer": "unverifiable",
        "extraction_status": "complete",
    }
    q5 = {
        "question_id": "legacy-q5",
        "material_id": "mat_a",
        "number": "例4",
        "text": "Example question.",
        "concept_ids": [],
        "source_refs": [_anchor("mat_a", "txt_a", "blk_a", "Example question.")],
        "source_answer": "not present in source",
        "source_analysis": None,
        "extraction_status": "complete",
    }
    return {
        "schema_version": 1,
        "subject_id": "science",
        "legacy_versions": {"catalog_revision": "cat_1", "study_index_revision": "idx_1"},
        "materials": [
            {"material_id": "mat_a", "revision": "matrev_a", "filename": "a.md", "kind": "textbook", "sha256": SHA_A},
            {"material_id": "mat_b", "revision": "matrev_b", "filename": "b.md", "kind": "textbook", "sha256": SHA_B},
        ],
        "texts": {"mat_a": text_a, "mat_b": text_b},
        "knowledge_points": [
            {"id": "kp1", "name": "条件概率", "path": "ch1", "source": "manual", "wrong_ids": ["w1"], "exam_point_ids": []},
            {"id": "kp2", "name": "条件概率", "path": "ch2", "source": "manual", "wrong_ids": [], "exam_point_ids": []},
            {"id": "kp3", "name": "随机变量", "path": "ch2", "source": "llm", "wrong_ids": [], "exam_point_ids": []},
        ],
        "study_index": {"revision": "idx_1", "questions": [q1, q2, q3, q4, q5]},
        "question_links": {
            "schema_version": 1,
            "revision": "ql_1",
            "links": [
                {"wrong_entry_id": "wrong1", "question_id": "legacy-q1", "concept_ids": ["kp1"], "source_refs": [_anchor("mat_a", "txt_a", "blk_a", "Example question.")], "review_state": "confirmed", "validity": "current"},
                {"wrong_entry_id": "wrong2", "question_id": "legacy-q4", "concept_ids": [], "source_refs": [], "review_state": "proposed", "validity": "stale"},
            ],
        },
    }


def _canonical(value: object) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def test_projection_is_pure_repeatable_and_keeps_legacy_ids():
    snapshot = _snapshot()
    before = copy.deepcopy(snapshot)
    first = project_snapshot(snapshot)
    second = project_snapshot(snapshot)
    assert snapshot == before
    assert _canonical(first) == _canonical(second)
    assert first["read_only"] is True
    assert first["projection_revision"] == second["projection_revision"]
    assert first["legacy_snapshot_sha256"] == second["legacy_snapshot_sha256"]
    assert first["read_priority"] == list(READ_PRIORITY)
    assert {row["legacy_id"] for row in first["concepts"]} == {"kp1", "kp2", "kp3"}
    assert all(row["mapping_status"] == "mapped_candidate" for row in first["concepts"])
    for row in first["concepts"]:
        assert contracts.validate_concept(row["concept"]) == row["concept"]


def test_same_name_points_remain_two_concepts_and_only_a_review_candidate():
    projection = project_snapshot(_snapshot())
    same_name = [row for row in projection["concepts"] if row["legacy_name"] == "条件概率"]
    assert len(same_name) == 2
    assert same_name[0]["concept"]["id"] != same_name[1]["concept"]["id"]
    candidates = projection["name_match_candidates"]
    assert len(candidates) == 1
    assert candidates[0]["reason"] == "same_legacy_name_requires_review"
    assert candidates[0]["left_concept_id"] != candidates[0]["right_concept_id"]


def test_concept_identity_does_not_change_with_display_name():
    one = _snapshot()
    two = _snapshot()
    two["knowledge_points"][0]["name"] = "A completely different display name"
    a = project_snapshot(one)["concepts"][0]["concept"]["id"]
    b = project_snapshot(two)["concepts"][0]["concept"]["id"]
    assert a == b


def test_same_number_in_different_materials_are_distinct_questions():
    projection = project_snapshot(_snapshot())
    by_legacy = {row["legacy_id"]: row for row in projection["questions"]}
    assert by_legacy["legacy-q1"]["question"]["source_number"] == "例1"
    assert by_legacy["legacy-q2"]["question"]["source_number"] == "例1"
    assert by_legacy["legacy-q1"]["question"]["id"] != by_legacy["legacy-q2"]["question"]["id"]
    assert by_legacy["legacy-q1"]["question"]["material_id"] == "mat_a"
    assert by_legacy["legacy-q2"]["question"]["material_id"] == "mat_b"
    for row in projection["questions"]:
        assert contracts.validate_question(row["question"]) == row["question"]


def test_only_exact_source_answers_become_new_content_parts():
    projection = project_snapshot(_snapshot())
    rows = {row["legacy_id"]: row for row in projection["questions"]}
    assert rows["legacy-q1"]["question"]["source_answer"][0]["text"] == "3.5"
    assert rows["legacy-q1"]["question"]["source_analysis"][0]["text"] == "divide by two"
    assert rows["legacy-q5"]["question"]["source_answer"] is None
    assert rows["legacy-q5"]["question"]["extraction_status"] == "incomplete"
    assert "legacy_source_answer_not_anchored" in rows["legacy-q5"]["question"]["missing_parts"]
    assert rows["legacy-q5"]["legacy_source_answer"] == "not present in source"


def test_stale_and_unmapped_questions_keep_explicit_status():
    projection = project_snapshot(_snapshot())
    rows = {row["legacy_id"]: row for row in projection["questions"]}
    assert rows["legacy-q3"]["mapping_status"] == "mapped_stale"
    assert rows["legacy-q3"]["legacy_validity"] == "stale"
    reasons = {item.get("legacy_id"): item["reason"] for item in projection["legacy_unmapped"]}
    assert reasons["legacy-q4"] == "no_source_reference"
    assert rows["legacy-q1"]["mapping_status"] == "mapped_current"


def test_unknown_coverage_and_missing_versions_are_not_guessed():
    snapshot = _snapshot()
    snapshot["texts"]["mat_a"]["quality"] = "unknown"
    projection = project_snapshot(snapshot)
    material = projection["materials"][0]
    assert material["content_parts"][0]["completeness"] == "unknown"
    assert material["quality"][0]["coverage"] == {"numerator": None, "denominator": None}
    assert material["quality"][0]["risk"] == "unknown"

    missing = _snapshot()
    del missing["texts"]["mat_a"]["text_revision"]
    for question in missing["study_index"]["questions"]:
        if question["material_id"] == "mat_a":
            for anchor in question["source_refs"]:
                anchor.pop("text_revision", None)
    missing_projection = project_snapshot(missing)
    assert missing_projection["materials"][0]["projection_status"] == "legacy_unmapped"
    assert missing_projection["materials"][0]["reason"] == "text_revision_missing"
    assert any(item.get("legacy_id") == "legacy-q1" for item in missing_projection["legacy_unmapped"])


def test_wrong_book_links_are_preserved_or_explicitly_unmapped():
    projection = project_snapshot(_snapshot())
    assert projection["question_links"][0]["legacy_wrong_entry_id"] == "wrong1"
    assert projection["question_links"][0]["question_id"].startswith("qst_legacy_")
    assert any(
        item.get("kind") == "question_link" and item.get("legacy_id") == "wrong2"
        for item in projection["legacy_unmapped"]
    )


def test_duplicate_legacy_question_ids_do_not_merge_or_collide():
    snapshot = _snapshot()
    duplicate = copy.deepcopy(snapshot["study_index"]["questions"][0])
    snapshot["study_index"]["questions"].append(duplicate)
    projection = project_snapshot(snapshot)
    ids = [row["question"]["id"] for row in projection["questions"] if row["legacy_id"] == "legacy-q1"]
    assert len(ids) == 2
    assert len(set(ids)) == 2
    # The old link cannot pick one of two same-id questions.
    ambiguities = [item for item in projection["legacy_unmapped"] if item.get("legacy_id") == "wrong1"]
    assert ambiguities and ambiguities[0]["reason"] == "question_legacy_ambiguous"


def test_actual_legacy_readers_are_read_only_and_do_not_create_dirs(tmp_path: Path):
    from tests.phase1 import helpers

    with helpers.isolated_runtime(tmp_path) as root:
        subject = helpers.make_subject(root, "projection-subject")
        before = helpers.tree_digest(Path(root))
        first = read_legacy_snapshot(subject.subject_id)
        second = read_legacy_snapshot(subject.subject_id)
        after = helpers.tree_digest(Path(root))
        assert before == after
        assert first["subject_id"] == subject.subject_id
        assert second["materials"] == first["materials"]
        projected = project_snapshot(first)
        assert projected["read_only"] is True
        assert projected["legacy_snapshot_sha256"] == project_snapshot(first)["legacy_snapshot_sha256"]
        # The helper creates a lecture marker only; no model, parser or migration
        # may have written a new learning directory during either read.
        assert not (subject.root / "learning").exists()
