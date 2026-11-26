"""Review probes for ACCEPTANCE sections 1/2/4; never edit frozen inputs."""

from __future__ import annotations

import copy
from importlib.metadata import PackageNotFoundError, version
import json
import math
import os
from pathlib import Path

import pytest

from tests.subject_learning import evaluate as evaluator


def _temporary_dataset(tmp_path: Path, mutate):
    corpus, queries, manifest = evaluator.load_dataset()
    mutate(queries)
    frozen = [query for query in queries["queries"] if query["split"] == "frozen"]
    queries["freeze"]["hash"] = evaluator._sha(frozen)
    queries["freeze"]["query_ids"] = [query["query_id"] for query in frozen]
    for name, value in (("corpus.json", corpus), ("queries.json", queries)):
        (tmp_path / name).write_text(json.dumps(value, ensure_ascii=False), encoding="utf-8")
    manifest = copy.deepcopy(manifest)
    manifest["corpus"]["sha256"] = evaluator._file_sha(tmp_path / "corpus.json")
    manifest["queries"]["sha256"] = evaluator._file_sha(tmp_path / "queries.json")
    manifest["queries"]["canonical_sha256"] = evaluator._sha(queries)
    manifest["queries"]["freeze_hash"] = queries["freeze"]["hash"]
    return corpus, queries, manifest


def test_review_acceptance_cutoffs_are_available():
    result = evaluator.evaluate_metrics({"target": 2}, ["x1", "x2", "x3", "x4", "x5", "target"])
    assert result["recall_at_10"] == 1.0
    assert result["mrr_at_5"] == 0.0
    assert result["ndcg_at_5"] == 0.0


def test_review_gold_records_have_required_relevance_grades():
    corpus, queries, manifest = evaluator.load_dataset()
    gold = evaluator.load_gold()
    evaluator.validate_gold(corpus, queries, manifest, gold)
    assert {ref["relevance"] for row in gold["queries"] for ref in row["judgments"]} == {0, 2}


def test_review_label_material_must_own_its_block(tmp_path: Path):
    def mutate(queries):
        queries["queries"][0]["relevant"][0]["material_id"] = "mat_sci_supp"
    corpus, queries, manifest = _temporary_dataset(tmp_path, mutate)
    with pytest.raises(evaluator.DatasetError):
        evaluator.validate_dataset(corpus, queries, manifest, root=tmp_path)


def test_review_relevant_and_excluded_must_be_disjoint(tmp_path: Path):
    def mutate(queries):
        query = queries["queries"][0]
        query["excluded"].append(copy.deepcopy(query["relevant"][0]))
    corpus, queries, manifest = _temporary_dataset(tmp_path, mutate)
    with pytest.raises(evaluator.DatasetError):
        evaluator.validate_dataset(corpus, queries, manifest, root=tmp_path)


def test_review_material_filter_is_applied_before_ranking(tmp_path: Path):
    def mutate(queries):
        queries["queries"][5]["filters"] = {"material_ids": ["mat_sci_supp"]}
    corpus, queries, manifest = _temporary_dataset(tmp_path, mutate)
    baseline = evaluator.run_baseline(corpus, queries, manifest, root=tmp_path)
    allowed = {block["block_id"] for document in corpus["documents"]
               if document["material_id"] == "mat_sci_supp" for block in document["blocks"]}
    assert set(baseline["query_results"][5]["ranked_ids"]) <= allowed


def test_review_answerable_cross_subject_leak_is_a_failure(monkeypatch):
    corpus, queries, manifest = evaluator.load_dataset()
    monkeypatch.setattr(evaluator, "_rank", lambda *args, **kwargs: [
        {"block_id": "sci-main-b2"}, {"block_id": "bus-main-b1"},
    ])
    result = evaluator.run_baseline(corpus, queries, manifest)["query_results"][0]
    assert result["cross_subject_leaks"] == ["bus-main-b1"]
    assert result["passed"] is False


def test_review_existing_metric_boundaries_and_duplicate_ids():
    result = evaluator.evaluate_ranked(["target", "target"], ["x", "x", "target"])
    assert result["recall_at_5"] == 1.0
    assert result["mrr_at_10"] == 0.5
    beyond_ten = evaluator.evaluate_ranked(["target"], [f"x{i}" for i in range(10)] + ["target"])
    assert beyond_ten["mrr_at_10"] == 0.0
    assert beyond_ten["ndcg_at_10"] == 0.0


def test_review_entire_committed_baseline_is_reproducible():
    corpus, queries, manifest = evaluator.load_dataset()
    baseline_path = Path(__file__).resolve().parents[2] / "plans/subject-learning-foundation/BASELINE.json"
    committed = json.loads(baseline_path.read_text(encoding="utf-8"))
    assert evaluator.run_baseline(corpus, queries, manifest) == committed


def test_review_graded_gain_entity_dedup_and_unreachable_recall():
    result = evaluator.evaluate_metrics({"a": 2, "a2": 2, "b": 1}, ["x", "a", "a2", "b"], entities={"a": "same", "a2": "same"})
    assert result["ranked_entities"] == ["x", "same", "b"]
    assert result["relevant_entities"] == 2
    assert result["recall_at_10"] == 1.0
    assert result["mrr_at_5"] == 0.5
    expected = (3 / math.log2(3) + 1 / math.log2(4)) / (3 + 1 / math.log2(3))
    assert result["ndcg_at_5"] == pytest.approx(expected)
    large = evaluator.evaluate_metrics({str(i): 2 for i in range(12)}, [str(i) for i in range(12)])
    assert large["recall_at_10"] == large["max_recall_at_10"] == 10 / 12
    for ranking in ([], ["x"]):
        no_answer = evaluator.evaluate_metrics({}, ranking)
        assert all(no_answer[key] is None for key in ("recall_at_10", "mrr_at_5", "ndcg_at_5"))
        assert no_answer["false_positive"] == bool(ranking)


@pytest.mark.parametrize("change", ["hash", "grade", "duplicate", "entity", "merge"])
def test_review_gold_overlay_mutations_fail_closed(change):
    corpus, queries, manifest = evaluator.load_dataset()
    gold = evaluator.load_gold()
    if change == "hash":
        gold["base"]["freeze_hash"] = "0" * 64
    elif change == "grade":
        gold["queries"][0]["judgments"][0]["relevance"] = True
    elif change == "duplicate":
        gold["queries"][1] = copy.deepcopy(gold["queries"][0])
    elif change == "entity":
        gold["entities"]["sci-main-b4"] = gold["entities"]["sci-main-b5"]
    else:
        gold["entity_merges"][0]["reason"] = ""
    with pytest.raises(evaluator.DatasetError):
        evaluator.validate_gold(corpus, queries, manifest, gold)


def test_review_overlay_macros_exclude_no_answer_and_keep_all_groups():
    corpus, queries, manifest = evaluator.load_dataset()
    gold = evaluator.load_gold()
    requests = evaluator.retrieval_requests(queries)
    assert all(set(request) == {"query_id", "query", "discipline", "filters"} for request in requests)
    report = evaluator.score_rankings(corpus, queries, manifest, gold, evaluator.reference_rankings(corpus, requests))
    scored = [row for row in report["query_results"] if row["answerable"]]
    assert report["metrics"]["all"]["recall_at_10"] == pytest.approx(sum(row["recall_at_10"] for row in scored) / len(scored))
    assert report["metrics"]["all"]["answerable_queries"] == 66
    assert report["metrics"]["all"]["no_answer_queries"] == 6
    assert set(report["metrics"]["by_discipline"]) == set(evaluator.DISCIPLINES)
    assert report["metrics"]["development"]["queries"] == 48
    assert report["metrics"]["frozen"]["queries"] == 24


def test_review_unsupported_queries_are_not_scored_as_zero():
    corpus, queries, manifest = evaluator.load_dataset()
    rankings = {query["query_id"]: {"status": "not_supported", "reason": "fixture capability absent"} for query in queries["queries"]}
    report = evaluator.score_rankings(corpus, queries, manifest, evaluator.load_gold(), rankings)
    assert report["metrics"]["all"]["not_supported_queries"] == 72
    assert report["metrics"]["all"]["scored_queries"] == 0
    assert report["metrics"]["all"]["mrr_at_5"] is None
    assert report["metrics"]["all"]["recall_at_10"] is None


def test_review_v2_ranking_source_violations_fail_without_relabeling():
    corpus, queries, manifest = evaluator.load_dataset()
    rankings = evaluator.reference_rankings(corpus, evaluator.retrieval_requests(queries))
    rankings[queries["queries"][0]["query_id"]].append({"block_id": "bus-main-b1", "material_id": "mat_bus_main"})
    report = evaluator.score_rankings(corpus, queries, manifest, evaluator.load_gold(), rankings)
    assert "cross_subject_leak" in report["query_results"][0]["failure_reasons"]
    assert report["query_results"][0]["passed"] is False


def test_review_current_product_algorithm_baseline(sl01_runtime, tmp_path: Path):
    corpus, queries, manifest = evaluator.load_dataset()
    requests = evaluator.retrieval_requests(queries)
    rankings = evaluator.product_rankings(corpus, requests, tmp_path / "product-algorithm")
    repeated = evaluator.product_rankings(corpus, requests, tmp_path / "product-repeat")
    assert rankings == repeated
    packages = {}
    for name in ("llama-index-core", "llama-index-retrievers-bm25", "bm25s"):
        try:
            packages[name] = version(name)
        except PackageNotFoundError:
            packages[name] = "not_installed"
    environment = {
        "retrieval_mode": "current_product_llamaindex_hybrid_component",
        "implementation": "deeptutor/services/rag/pipelines/llamaindex/retrievers.py:build_retriever",
        "product_algorithm": "real BM25 and reciprocal-rank fusion; real vector ranking over constant fixture embeddings",
        "vector_mode": "fixture_constant", "embedding_model": "MockEmbedding(embed_dim=8)",
        "live_model_calls": 0, "rerank_mode": "disabled", "parser_mode": "not_used",
        "subject_endpoint": "not_run", "source_validity": "fixed current synthetic nodes; production resolver not_run",
        "exact_locator_capability": "not_supported", "subject_filter_capability": "not_supported",
        "baseline_effective_from": manifest["queries"]["freeze_hash"],
        "historical_improvement_claim": False,
        "dependency_versions": packages,
        "source_sha256": evaluator._file_sha(Path(__file__).resolve().parents[2] / "deeptutor/services/rag/pipelines/llamaindex/retrievers.py"),
    }
    report = evaluator.score_rankings(corpus, queries, manifest, evaluator.load_gold(), rankings, environment=environment)
    if all(isinstance(entry, list) for entry in rankings.values()):
        assert report["metrics"]["all"]["scored_queries"] == 72
        assert report["metrics"]["all"]["answerable_queries"] == 66
    else:
        assert report["metrics"]["all"]["not_supported_queries"] == 72
        assert report["metrics"]["all"]["recall_at_10"] is None
    assert set(rankings) == {request["query_id"] for request in requests}
    filtered = dict(requests[0], filters={"material_ids": ["mat_sci_main"]})
    assert evaluator.product_rankings(corpus, [filtered], tmp_path / "product-filter")[filtered["query_id"]]["status"] == "not_supported"
    evidence = os.environ.get("SL01_REVIEW_BASELINE_EVIDENCE_DIR")
    if evidence:
        out = Path(evidence)
        out.mkdir(parents=True, exist_ok=True)
        reference = evaluator.score_rankings(corpus, queries, manifest, evaluator.load_gold(), evaluator.reference_rankings(corpus, requests), environment={"retrieval_mode": "lexical_bm25_reference", "vector_mode": "none", "product_retrieval": "not_run", "live_model_calls": 0})
        (out / "product-current.json").write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        (out / "reference-graded.json").write_text(json.dumps(reference, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
