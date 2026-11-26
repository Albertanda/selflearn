"""SL-06-02: exact location, BM25, rank-only RRF and relation expansion."""

from __future__ import annotations

from pathlib import Path

from deeptutor.subjects.learning import query_intent, retrieval_fusion, retrieval_snapshot


def _unit_for_block(snapshot, block_id: str) -> str:
    return next(unit["unit_id"] for unit in snapshot["units"] if unit["block_id"] == block_id)


def test_snapshot_is_current_and_generation_bound(sl06_benchmark):
    science = sl06_benchmark["subjects"]["science"]["subject_id"]
    first = retrieval_snapshot.get_snapshot(science)
    second = retrieval_snapshot.get_snapshot(science)
    assert first["generation_id"] == second["generation_id"]
    assert first["generation_id"].startswith("snap_")
    assert first["source_unit_count"] == 18
    assert all(unit["source_revision"] if "source_revision" in unit else True for unit in first["units"])
    assert all(unit["material_revision"] and unit["text_revision"] and unit["block_id"] for unit in first["units"])
    assert all(unit["quality"]["fact_eligible"] for unit in first["units"])
    assert first["coverage"] == {"numerator": 18, "denominator": 18}
    # The snapshot is read-only and reconstructs the frozen block identity.
    assert {unit["block_id"] for unit in first["units"]} == {
        block["block_id"]
        for doc in sl06_benchmark["corpus"]["documents"]
        if doc["discipline"] == "science"
        for block in doc["blocks"]
    }


def test_exact_locator_handles_same_number_and_comparison_symbols(sl06_benchmark):
    science = sl06_benchmark["subjects"]["science"]["subject_id"]
    snapshot = retrieval_snapshot.get_snapshot(science)
    query = "Find Example 1 in Chapter 1 and Example 1 in Chapter 2."
    groups = query_intent.exact_groups(query)
    units, ambiguous = retrieval_snapshot.exact_rank(snapshot, groups)
    assert not ambiguous
    assert {snapshot["unit_by_id"][unit]["block_id"] for unit in units} == {
        "sci-main-b3",
        "sci-supp-b1",
    }

    cs = sl06_benchmark["subjects"]["computer"]["subject_id"]
    cs_snapshot = retrieval_snapshot.get_snapshot(cs)
    groups = query_intent.exact_groups("Which comparison preserves equal-key order, < or <=?")
    units, ambiguous = retrieval_snapshot.exact_rank(cs_snapshot, groups)
    assert not ambiguous
    assert [cs_snapshot["unit_by_id"][unit]["block_id"] for unit in units] == ["cs-main-b3"]


def test_ambiguous_example_is_a_candidate_list_not_a_guess(sl06_benchmark):
    science = sl06_benchmark["subjects"]["science"]["subject_id"]
    snapshot = retrieval_snapshot.get_snapshot(science)
    units, ambiguous = retrieval_snapshot.exact_rank(
        snapshot, query_intent.exact_groups("Find Example 1.")
    )
    assert ambiguous is True
    assert len(units) >= 2
    assert all(snapshot["unit_by_id"][unit]["block_id"].lower().startswith("sci-") for unit in units)


def test_bm25_preserves_accents_and_ranks_concepts(sl06_benchmark):
    language = sl06_benchmark["subjects"]["language"]["subject_id"]
    snapshot = retrieval_snapshot.get_snapshot(language)
    ranked = retrieval_snapshot.bm25_rank(snapshot, "Quel est le sens de « déjà » ?", limit=10)
    blocks = [snapshot["unit_by_id"][unit]["block_id"] for unit in ranked]
    assert "lang-main-b1" in blocks
    assert query_intent.tokenize("déjà") == ["déjà"]
    assert query_intent.tokenize("<=") == ["<="]


def test_rrf_uses_ranks_only_and_role_is_only_a_tiebreak():
    fused = retrieval_fusion.rrf(
        {
            "exact": ["u2"],
            "keyword": ["u2", "u1"],
            "vector": ["u3", "u2"],
        }
    )
    scores = {row["unit_id"]: row["score"] for row in fused}
    # No path's raw score is accepted by this API at all; only positions count.
    assert scores["u2"] > scores["u3"] > scores["u1"]
    assert fused[0]["unit_id"] == "u2"
    rows = [
        {"unit_id": "practice", "score": 0.1, "material_id": "m1"},
        {"unit_id": "primary", "score": 0.1, "material_id": "m1"},
        {"unit_id": "higher", "score": 0.2, "material_id": "m1"},
    ]
    adjusted = retrieval_fusion.role_tiebreak(rows, {"practice": "practice", "primary": "primary", "higher": "practice"})
    assert [row["unit_id"] for row in adjusted] == ["higher", "primary", "practice"]


def test_relation_expansion_is_bounded_and_excludes_high_risk():
    snapshot = {
        "units": [
            {"unit_id": "seed", "material_id": "m1"},
            *[{"unit_id": f"r{i}", "material_id": "m2"} for i in range(20)],
            {"unit_id": "same", "material_id": "m3"},
            {"unit_id": "exam", "material_id": "m4"},
        ],
        "unit_by_id": {
            "seed": {"unit_id": "seed"},
            **{f"r{i}": {"unit_id": f"r{i}"} for i in range(20)},
            "same": {"unit_id": "same"},
            "exam": {"unit_id": "exam"},
        },
        "relations": [
            {"id": "rel_ok", "predicate": "similar_to", "origin": "user_asserted", "units": ["seed", *[f"r{i}" for i in range(20)]]},
            {"id": "rel_same", "predicate": "same_question", "origin": "ai_inferred", "units": ["seed", "same"]},
            {"id": "rel_exam", "predicate": "exam_signal", "origin": "source_explicit", "units": ["seed", "exam"]},
        ],
        "entity_units": {},
    }
    rows = retrieval_snapshot.relation_expansion(snapshot, ["seed"], max_new=12)
    assert len(rows) == 12
    assert {row["unit_id"] for row in rows}.isdisjoint({"same", "exam"})
    assert all(row["predicate"] == "similar_to" for row in rows)


def test_rule_intent_name_year_and_abstention_are_explainable():
    assert query_intent.classify("Explain the difference between speed and velocity.")["intent"] == "concept"
    assert query_intent.classify("Connect the interface contract with the implementation behaviour.")["intent"] == "relation"
    assert query_intent.classify("Is entropy required in the 2026 science exam scope?")["intent"] == "exam"
    assert query_intent.classify("Find Example 1 in Chapter 1 and Example 1 in Chapter 2.")["intent"] == "exact"
    assert query_intent.classify("Write a function that returns a sorted copy.")["intent"] == "question"
    groups = query_intent.exact_groups("What is Product A's 2025 gross margin and currency?")
    assert any(group["kind"] == "name_year" and group["terms"] == ["product a", "2025"] for group in groups)
    assert query_intent.unanswerable_reason("What did the author personally think?") == "personal_opinion_not_in_sources"
    assert query_intent.unanswerable_reason("Will a court definitely rule in my favour?") == "legal_outcome_requires_advice"
    assert query_intent.unanswerable_reason("What is the exact runtime on the unspecified GPU?") == "unspecified_input"
    assert query_intent.unanswerable_reason("What is the only correct translation?") == "absolute_answer_not_supported"
    assert query_intent.unanswerable_reason("Explain the difference between speed and velocity.") is None
