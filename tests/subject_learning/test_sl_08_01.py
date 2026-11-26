from __future__ import annotations

import json
from pathlib import Path

from deeptutor.subjects.learning import query_service
from tests.subject_learning.test_sl06_benchmark import (
    DISCIPLINES,
    SETTINGS,
    fixture_vector_provider,
)


def test_six_discipline_dataset_and_real_query_path(sl06_benchmark):
    queries_doc = sl06_benchmark["queries"]
    queries = queries_doc["queries"]
    assert set(sl06_benchmark["subjects"]) == set(DISCIPLINES)
    assert len(queries) == 72
    for discipline in DISCIPLINES:
        subject = sl06_benchmark["subjects"][discipline]
        segment = [row for row in queries if row["discipline"] == discipline]
        assert len(segment) == 12
        assert len(subject["materials"]) >= 4
        assert {row["split"] for row in segment} == {"development", "frozen"}
        result = query_service.query(
            subject["subject_id"],
            query={**SETTINGS, "query": segment[0]["query"]},
            owner_scope="sl08-matrix",
            vector_provider=fixture_vector_provider,
        )
        contract = result["query_result"]
        assert contract["generation_id"].startswith("snap_")
        assert contract["usage"]["input_tokens"] is None
        assert contract["coverage"]["numerator"] > 0
        assert contract["results"]
        for row in contract["results"]:
            assert row["citations"]
            assert row["source_revision"]
            for ref in row["citations"]:
                assert ref["quote"] and ref["block_id"] and ref["material_id"]


def test_query_intents_cover_acceptance_matrix(sl06_benchmark):
    queries = sl06_benchmark["queries"]["queries"]
    intents = {row["intent"] for row in queries}
    assert {"exact", "concept", "question", "relation", "exam", "no_answer"} <= intents
    assert any(row["expected_behavior"] == "no_answer" for row in queries)
    assert any(row["split"] == "frozen" for row in queries)
    assert any("exact_locator" in (row.get("tags") or []) for row in queries)
