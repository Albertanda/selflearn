"""SL-06 B-layer fixed benchmark through the real subject query service."""

from __future__ import annotations

from collections import defaultdict
import hashlib
import json
import math
import os
from pathlib import Path
import statistics
import time

import pytest

from deeptutor.subjects.learning import query_intent, query_service, retrieval_snapshot
from tests.subject_learning.evaluate import evaluate_metrics

FIXTURES = Path(__file__).resolve().parent / "fixtures"
DISCIPLINES = ("science", "computer", "business", "humanities", "law", "language")
SETTINGS = {"filters": {"course_node_ids": [], "material_ids": [], "kinds": [], "roles": [], "years": [], "terms": []}, "mode": "factual", "limit": 20, "cursor": None}


def _gain(grade: int) -> float:
    return float((2 ** grade) - 1)


def _dcg(grades: list[int], k: int) -> float:
    return sum(_gain(grade) / math.log2(rank + 1) for rank, grade in enumerate(grades[:k], 1))


def _vector(text: str, dims: int = 64) -> list[float]:
    vector = [0.0] * dims
    for token in query_intent.tokenize(text):
        digest = hashlib.sha256(token.encode("utf-8")).digest()
        vector[digest[0] % dims] += 1.0
    norm = math.sqrt(sum(value * value for value in vector)) or 1.0
    return [value / norm for value in vector]


def _cosine(left: list[float], right: list[float]) -> float:
    return sum(a * b for a, b in zip(left, right, strict=False))


def fixture_vector_provider(snapshot, query, allowed_ids, top_n):
    """Deterministic fixture vectors; no labels and no model/provider call."""
    qv = _vector(query)
    rows = []
    for unit_id in allowed_ids:
        unit = (snapshot.get("unit_by_id") or {}).get(unit_id)
        if not unit:
            continue
        rows.append((unit_id, _cosine(qv, _vector(str(unit.get("search_text") or "")))))
    rows.sort(key=lambda item: (-item[1], item[0]))
    return [unit_id for unit_id, _score in rows[:12]]


def _metric(rows: list[dict], baseline_mrr: float | None = None) -> dict:
    answerable = [row for row in rows if row["expected_behavior"] != "no_answer"]
    no_answer = [row for row in rows if row["expected_behavior"] == "no_answer"]
    recall = [row["recall_at_10"] for row in answerable]
    ndcg = [row["ndcg_at_5"] for row in answerable]
    mrr = [row["mrr_at_5"] for row in answerable]
    exact = [row for row in answerable if row["exact_single_target"]]
    return {
        "queries": len(rows),
        "answerable_queries": len(answerable),
        "no_answer_queries": len(no_answer),
        "recall_at_10": round(statistics.fmean(recall), 12) if recall else None,
        "ndcg_at_5": round(statistics.fmean(ndcg), 12) if ndcg else None,
        "mrr_at_5": round(statistics.fmean(mrr), 12) if mrr else None,
        "macrr_drop_vs_baseline": round((baseline_mrr or 0.0) - (statistics.fmean(mrr) if mrr else 0.0), 12) if baseline_mrr is not None else None,
        "exact_single_target_queries": len(exact),
        "exact_single_target_top1_rate": round(sum(row["exact_top1"] for row in exact) / len(exact), 12) if exact else None,
        "no_answer_abstention_rate": round(sum(row["abstained"] for row in no_answer) / len(no_answer), 12) if no_answer else None,
        "no_answer_false_positive_count": sum(row["false_positive"] for row in no_answer),
        "excluded_sibling_hit_count": sum(row.get("excluded_sibling_hit") for row in answerable),
        "scope_leak_count": sum(row.get("scope_leak") for row in answerable),
        "failed_queries": [row["query_id"] for row in rows if not row["passed"]],
    }


def test_fixed_six_discipline_benchmark(sl06_benchmark):
    queries_doc = sl06_benchmark["queries"]
    queries = queries_doc["queries"]
    overlay = json.loads((FIXTURES / "gold_overlay.json").read_text(encoding="utf-8"))
    entity_map = dict(overlay["entities"])
    overlay_queries = {row["query_id"]: row for row in overlay["queries"]}
    baseline = json.loads(
        (Path(__file__).resolve().parents[2] / "plans/subject-learning-foundation/BASELINE_REVIEW_PRODUCT.json").read_text(encoding="utf-8")
    )
    query_service.clear_cache()
    latencies: list[float] = []
    rows: list[dict] = []
    builds: dict[str, float] = {}
    for discipline in DISCIPLINES:
        subject_id = sl06_benchmark["subjects"][discipline]["subject_id"]
        allowed_materials = set(sl06_benchmark["subjects"][discipline]["materials"])
        started = time.perf_counter()
        snapshot = retrieval_snapshot.get_snapshot(subject_id)
        builds[discipline] = round((time.perf_counter() - started) * 1000, 3)
        assert snapshot["generation_id"].startswith("snap_")
        for query in [row for row in queries if row["discipline"] == discipline]:
            started = time.perf_counter()
            page = query_service.query(
                subject_id,
                query={**SETTINGS, "query": query["query"]},
                owner_scope="sl06-benchmark",
                vector_provider=fixture_vector_provider,
            )
            elapsed = (time.perf_counter() - started) * 1000
            latencies.append(elapsed)
            result = page["query_result"]
            ranked_blocks: list[str] = []
            for item in result["results"]:
                for ref in item["citations"]:
                    block_id = str(ref.get("block_id") or "")
                    if block_id and block_id not in ranked_blocks:
                        ranked_blocks.append(block_id)
            ranked_entities = list(dict.fromkeys(entity_map.get(block_id, f"block:{block_id}") for block_id in ranked_blocks))
            judgments = (overlay_queries.get(query["query_id"]) or {}).get("judgments") or []
            grades: dict[str, int] = {}
            for judgment in judgments:
                block_id = str(judgment["block_id"])
                entity = entity_map.get(block_id, f"block:{block_id}")
                grades[entity] = max(grades.get(entity, 0), int(judgment.get("relevance") or 0))
            if not grades:
                for ref in query.get("relevant") or []:
                    block_id = str(ref["block_id"])
                    grades[entity_map.get(block_id, f"block:{block_id}")] = 2
            relevant = {entity for entity, grade in grades.items() if grade > 0}
            excluded_blocks = {str(ref["block_id"]) for ref in query.get("excluded") or []}
            scope_leak = any(
                str(ref.get("material_id") or "") not in allowed_materials
                for item in result["results"] for ref in item["citations"]
            )
            excluded_sibling_hit = bool(set(ranked_blocks[:10]) & excluded_blocks) and not scope_leak
            # Use the frozen metric implementation: MRR@5 must be zero when
            # the first relevant entity appears after the fifth result.
            scored = evaluate_metrics(grades, ranked_entities)
            recall = scored["recall_at_10"] or 0.0
            ndcg = scored["ndcg_at_5"] or 0.0
            mrr = scored["mrr_at_5"] or 0.0
            no_answer = query["expected_behavior"] == "no_answer"
            abstained = no_answer and not result["results"]
            false_positive = no_answer and bool(result["results"])
            exact_single = bool(relevant) and len(relevant) == 1 and "exact_locator" in (query.get("tags") or [])
            exact_top1 = bool(exact_single and ranked_entities and ranked_entities[0] in relevant)
            passed = (abstained if no_answer else recall > 0.0) and not scope_leak and not false_positive
            rows.append({
                "query_id": query["query_id"],
                "discipline": discipline,
                "split": query["split"],
                "intent": query["intent"],
                "expected_behavior": query["expected_behavior"],
                "status": "scored",
                "answerable": not no_answer,
                "ranked_entities": ranked_entities[:10],
                "ranked_blocks": ranked_blocks[:10],
                "relevant_entities": len(relevant),
                "recall_at_10": round(recall, 12),
                "ndcg_at_5": round(ndcg, 12),
                "mrr_at_5": round(mrr, 12),
                "exact_single_target": exact_single,
                "exact_top1": exact_top1,
                "abstained": abstained,
                "false_positive": false_positive,
                "excluded_sibling_hit": excluded_sibling_hit,
                "scope_leak": scope_leak,
                "degraded_reasons": list(result.get("degraded_reasons") or []),
                "passed": bool(passed),
            })
    all_metric = _metric(rows, baseline["metrics"]["all"]["mrr_at_5"])
    by_discipline = {
        discipline: _metric([row for row in rows if row["discipline"] == discipline], baseline["metrics"]["by_discipline"][discipline]["mrr_at_5"])
        for discipline in DISCIPLINES
    }
    by_split = {
        split: _metric([row for row in rows if row["split"] == split])
        for split in ("development", "frozen")
    }
    by_intent = {
        intent: _metric([row for row in rows if row["intent"] == intent])
        for intent in sorted({row["intent"] for row in rows})
    }
    warm = sorted(latencies[6:]) if len(latencies) > 6 else sorted(latencies)
    metrics = {
        "schema_version": 1,
        "dataset_id": queries_doc["dataset_id"],
        "freeze_hash": queries_doc["freeze"]["hash"],
        "environment": {
            "retrieval_mode": "subject_query_service",
            "vector_mode": "fixture",
            "fixture_method": "sha256 token hashing cosine; no labels/provider calls",
            "embedding_model": "deterministic fixture-vector-v1",
            "live_model_calls": 0,
            "rerank_mode": "disabled",
            "parser_mode": "not_used",
            "vector_claims": "fixture-only; not real semantic model quality",
            "gold_overlay_id": overlay["overlay_id"],
            "gold_entity_count": len(entity_map),
        },
        "thresholds": {
            "macro_recall_at_10": 0.90,
            "ndcg_at_5": 0.80,
            "per_discipline_recall_at_10": 0.80,
            "mrr_drop_vs_baseline_max": 0.05,
            "exact_single_target_top1": 1.0,
            "no_answer_false_positive_count": 0,
            "scope_leak_count": 0,
        },
        "metrics": {
            "all": all_metric,
            "by_discipline": by_discipline,
            "by_split": by_split,
            "by_intent": by_intent,
        },
        "latency_ms": {
            "cold_snapshot_build_by_discipline": builds,
            "query_p50_warm": round(statistics.median(warm), 3) if warm else None,
            "query_p95_warm": round(sorted(warm)[max(0, math.ceil(len(warm) * 0.95) - 1)], 3) if warm else None,
            "query_p50_all": round(statistics.median(latencies), 3) if latencies else None,
            "query_p95_all": round(sorted(latencies)[max(0, math.ceil(len(latencies) * 0.95) - 1)], 3) if latencies else None,
            "sample_count": len(latencies),
        },
        "query_results": rows,
    }
    out_dir = Path(os.environ.get("SL01_EVIDENCE_DIR", str(Path.cwd() / "benchmark-output")))
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "sl06-benchmark.json").write_text(json.dumps(metrics, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    assert all_metric["recall_at_10"] >= 0.90, all_metric
    assert all_metric["ndcg_at_5"] >= 0.80, all_metric
    for discipline, metric in by_discipline.items():
        assert metric["recall_at_10"] >= 0.80, (discipline, metric)
        assert metric["macrr_drop_vs_baseline"] <= 0.05, (discipline, metric)
    assert all_metric["no_answer_false_positive_count"] == 0, all_metric
    assert all_metric["scope_leak_count"] == 0, all_metric
    if all_metric["exact_single_target_queries"]:
        assert all_metric["exact_single_target_top1_rate"] == 1.0, all_metric
