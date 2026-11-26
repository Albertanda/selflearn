"""SL-01-04 six-discipline synthetic corpus, frozen labels and baseline tests."""

from __future__ import annotations

import copy
import json
import math
from pathlib import Path

import pytest

from tests.subject_learning import evaluate as evaluator
from tests.subject_learning.fixtures import generate as generator

FIXTURES = Path(__file__).resolve().parent / "fixtures"
BASELINE = Path(__file__).resolve().parents[2] / "plans" / "subject-learning-foundation" / "BASELINE.json"


def _loaded():
    return evaluator.load_dataset(FIXTURES)


def test_24_materials_72_queries_formats_and_provenance():
    corpus, queries, manifest = _loaded()
    report = evaluator.validate_dataset(corpus, queries, manifest, root=FIXTURES)
    assert report["documents"] == 24
    assert report["queries"] == 72
    assert report["split"] == {"development": 48, "frozen": 24}
    assert set(report["formats"]) == set(evaluator.REQUIRED_FORMATS)
    assert all(count == 4 for count in report["by_discipline"].values())
    assert report["freeze_hash"] == "125b9cc00fd979572aac5aa62ed80e37e930b412bffe112c6c007da60ef9da36"
    assert manifest["synthetic"] is True
    assert manifest["personal_data"] is False
    assert manifest["external_sources"] is False
    assert manifest["license"] == "CC0-1.0"
    assert all(document["synthetic"] for document in corpus["documents"])
    assert all("author" in document and "method" in document for document in corpus["documents"])


def test_all_required_query_categories_and_splits_are_present():
    corpus, queries, manifest = _loaded()
    report = evaluator.validate_dataset(corpus, queries, manifest, root=FIXTURES)
    assert set(report["tag_counts"]) == set(evaluator.REQUIRED_TAGS)
    for discipline in evaluator.DISCIPLINES:
        rows = [query for query in queries["queries"] if query["discipline"] == discipline]
        assert len(rows) == 12
        assert sum(1 for query in rows if query["split"] == "development") == 8
        assert sum(1 for query in rows if query["split"] == "frozen") == 4
        tags = {tag for query in rows for tag in query["tags"]}
        assert {"exact_locator", "concept_method", "complete_question", "cross_material", "exam_evidence", "no_answer"}.issubset(tags)
    frozen = [query for query in queries["queries"] if query["split"] == "frozen"]
    assert evaluator._sha(frozen) == queries["freeze"]["hash"]


def test_missing_or_duplicate_labels_fail_closed():
    corpus, queries, manifest = _loaded()
    missing = copy.deepcopy(queries)
    missing["queries"][0].pop("relevant")
    with pytest.raises(evaluator.DatasetError, match="relevant label"):
        evaluator.validate_dataset(corpus, missing, manifest, root=FIXTURES)

    duplicate = copy.deepcopy(queries)
    duplicate["queries"][1]["query_id"] = duplicate["queries"][0]["query_id"]
    with pytest.raises(evaluator.DatasetError, match="duplicate query id"):
        evaluator.validate_dataset(corpus, duplicate, manifest, root=FIXTURES)

    bad_ref = copy.deepcopy(queries)
    bad_ref["queries"][0]["relevant"].append({"material_id": "mat_missing", "block_id": "blk_missing"})
    with pytest.raises(evaluator.DatasetError, match="label material missing"):
        evaluator.validate_dataset(corpus, bad_ref, manifest, root=FIXTURES)

    bad_freeze = copy.deepcopy(queries)
    bad_freeze["freeze"]["hash"] = "0" * 64
    with pytest.raises(evaluator.DatasetError, match="frozen query hash"):
        evaluator.validate_dataset(corpus, bad_freeze, manifest, root=FIXTURES)

    bad_manifest = copy.deepcopy(manifest)
    bad_manifest["document_hashes"][0]["sha256"] = "0" * 64
    with pytest.raises(evaluator.DatasetError, match="document hashes"):
        evaluator.validate_dataset(corpus, queries, bad_manifest, root=FIXTURES)


def test_metrics_match_a_hand_computed_ranking():
    result = evaluator.evaluate_ranked(["a", "c"], ["b", "a", "c"])
    assert result["recall_at_5"] == 1.0
    assert result["mrr_at_10"] == 0.5
    expected_ndcg = (1 / math.log2(3) + 1 / math.log2(4)) / (1 + 1 / math.log2(3))
    assert abs(result["ndcg_at_10"] - expected_ndcg) < 1e-12
    empty = evaluator.evaluate_ranked([], ["x"])
    assert empty["answerable"] is False
    assert empty["false_positive"] is True
    abstained = evaluator.evaluate_ranked([], [])
    assert abstained["abstained"] is True


def test_baseline_is_deterministic_and_does_not_claim_live_quality():
    corpus, queries, manifest = _loaded()
    first = evaluator.run_baseline(corpus, queries, manifest, root=FIXTURES)
    second = evaluator.run_baseline(corpus, queries, manifest, root=FIXTURES)
    assert first["metrics"] == second["metrics"]
    assert first["query_results"] == second["query_results"]
    assert len(first["query_results"]) == 72
    assert first["environment"]["live_model_calls"] == 0
    assert first["environment"]["vector_mode"] == "none"
    assert first["environment"]["product_retrieval"] == "not_run"
    assert first["environment"]["real_parser_quality"] == "not_run"
    assert all(row["cross_subject_leaks"] == [] for row in first["query_results"])
    # Failures are retained rather than tuned away.
    assert first["metrics"]["failure_count"] == len(first["failures"])
    assert any(row["reasons"] == ["no_answer_false_positive"] for row in first["failures"])
    assert any("forbidden_similar_hit" in row["reasons"] for row in first["failures"])


def test_committed_baseline_matches_valid_current_dataset():
    corpus, queries, manifest = _loaded()
    report = evaluator.run_baseline(corpus, queries, manifest, root=FIXTURES)
    assert BASELINE.exists()
    committed = json.loads(BASELINE.read_text(encoding="utf-8"))
    assert committed["validation"]["freeze_hash"] == report["validation"]["freeze_hash"]
    assert committed["metrics"]["all"]["queries"] == 72
    assert committed["metrics"]["all"]["recall_at_5"] == report["metrics"]["all"]["recall_at_5"]
    assert committed["metrics"]["failure_count"] == report["metrics"]["failure_count"]
    assert committed["environment"]["live_model_calls"] == 0


def test_physical_formats_are_generated_only_in_a_temp_directory(tmp_path: Path):
    pytest.importorskip("reportlab")
    pytest.importorskip("fitz")
    pytest.importorskip("docx")
    pytest.importorskip("pptx")
    pytest.importorskip("PIL")
    corpus, _, _ = _loaded()
    before = copy.deepcopy(corpus)
    out = tmp_path / "physical"
    result = generator.generate_corpus(corpus, out)
    assert corpus == before
    assert result["count"] == 24
    assert set(result["formats"]) == set(evaluator.REQUIRED_FORMATS)
    assert len(list(out.iterdir())) == 24
    assert all((out / row["filename"]).is_file() and row["size_bytes"] > 0 for row in result["files"])

    from docx import Document
    from PIL import Image
    from pptx import Presentation
    import pymupdf

    native = pymupdf.open(out / "business-main.pdf")
    assert sum(len(page.get_text()) for page in native) > 100
    scanned = pymupdf.open(out / "science-exam.pdf")
    assert scanned.page_count >= 1
    assert sum(len(page.get_text()) for page in scanned) == 0
    assert Image.open(out / "science-practice.jpg").size[0] > 100
    assert Image.open(out / "humanities-exam.png").size[1] > 100
    assert len(Presentation(out / "humanities-supp.pptx").slides) >= 2
    assert len(Document(out / "computer-practice.docx").paragraphs) >= 4


def test_generator_rejects_path_escape(tmp_path: Path):
    corpus, _, _ = _loaded()
    broken = copy.deepcopy(corpus)
    broken["documents"][0]["filename"] = "../escape.txt"
    with pytest.raises(ValueError, match="single path segment"):
        generator.generate_corpus(broken, tmp_path / "out")
    assert not (tmp_path / "escape.txt").exists()
