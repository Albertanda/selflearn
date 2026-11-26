#!/usr/bin/env python3
"""Validate the SL-01 gold dataset and run the deterministic lexical baseline.

This is a *reference* BM25 baseline over the authored synthetic corpus.  It is
not the future product retriever and its rankings are not an answer key.  There
is no vector store, parser, reranker, model or network call here.  The frozen
query labels are hashed so later stages can prove they were not edited after
the baseline was recorded.

Usage:
    python tests/subject_learning/evaluate.py --output <new-evidence.json>
    python tests/subject_learning/evaluate.py --gold-overlay --output <new-graded-evidence.json>
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
from pathlib import Path
import platform
import re
from typing import Any, Iterable, Mapping, Sequence

FIXTURE_ROOT = Path(__file__).resolve().parent / "fixtures"
DISCIPLINES = ("science", "computer", "business", "humanities", "law", "language")
REQUIRED_FORMATS = ("txt", "md", "native_pdf", "scanned_pdf", "pptx", "docx", "jpg", "png")
REQUIRED_TAGS = (
    "exact_locator",
    "concept_method",
    "complete_question",
    "cross_material",
    "exam_evidence",
    "no_answer",
    "last_year_not_this_year",
    "same_number_different_chapter",
    "same_name_different_subject",
    "cross_page_file",
    "incomplete_question",
    "semantic_similar_not_merge",
)
CJK_RE = re.compile(r"[\u3400-\u9fff\u3040-\u30ff\uac00-\ud7af]")
TOKEN_RE = re.compile(r"[^\W_]+", re.UNICODE)
TOP_K = 10
RRF_K = 60
K1 = 1.2
B = 0.75
MIN_SCORE = 1.0


class DatasetError(ValueError):
    """The authored dataset, its labels, or its frozen manifest is invalid."""


def _canonical(value: Any) -> bytes:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")


def _sha(value: Any) -> str:
    return hashlib.sha256(_canonical(value)).hexdigest()


def _file_sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _require(condition: bool, message: str) -> None:
    if not condition:
        raise DatasetError(message)


def load_dataset(root: Path = FIXTURE_ROOT) -> tuple[dict[str, Any], dict[str, Any], dict[str, Any]]:
    root = Path(root)
    corpus = json.loads((root / "corpus.json").read_text(encoding="utf-8"))
    queries = json.loads((root / "queries.json").read_text(encoding="utf-8"))
    manifest = json.loads((root / "manifest.json").read_text(encoding="utf-8"))
    _require(isinstance(corpus, dict), "corpus root must be an object")
    _require(isinstance(queries, dict), "queries root must be an object")
    _require(isinstance(manifest, dict), "manifest root must be an object")
    return corpus, queries, manifest


def validate_dataset(
    corpus: Mapping[str, Any],
    queries_doc: Mapping[str, Any],
    manifest: Mapping[str, Any],
    *,
    root: Path = FIXTURE_ROOT,
) -> dict[str, Any]:
    """Fail closed on counts, provenance, labels, hashes and frozen labels."""
    _require(corpus.get("schema_version") == 1, "corpus schema_version must be 1")
    _require(queries_doc.get("schema_version") == 1, "queries schema_version must be 1")
    _require(manifest.get("schema_version") == 1, "manifest schema_version must be 1")
    _require(corpus.get("synthetic") is True, "corpus must be synthetic")
    _require(corpus.get("personal_data") is False, "corpus must not contain personal data")
    _require(corpus.get("external_sources") is False, "corpus must not copy external sources")
    _require(corpus.get("license") == "CC0-1.0", "corpus license must be recorded")
    _require(bool(corpus.get("authors")), "corpus author must be recorded")
    _require(bool(corpus.get("method")), "corpus generation method must be recorded")

    documents = corpus.get("documents")
    _require(isinstance(documents, list), "documents must be an array")
    _require(len(documents) == 24, "exactly 24 synthetic documents are required")
    formats: dict[str, int] = {}
    by_discipline: dict[str, list[Mapping[str, Any]]] = {name: [] for name in DISCIPLINES}
    material_ids: set[str] = set()
    block_ids: set[str] = set()
    block_text: dict[str, str] = {}
    block_material: dict[str, str] = {}
    ambiguous_terms: dict[str, set[str]] = {}
    semantic_pairs: dict[str, set[str]] = {}
    for index, document in enumerate(documents):
        _require(isinstance(document, Mapping), f"document {index} is not an object")
        material_id = document.get("material_id")
        _require(isinstance(material_id, str) and material_id.startswith("mat_"), f"document {index} material id invalid")
        _require(material_id not in material_ids, f"duplicate material id {material_id}")
        material_ids.add(material_id)
        discipline = document.get("discipline")
        _require(discipline in DISCIPLINES, f"{material_id} discipline invalid")
        by_discipline[discipline].append(document)
        _require(document.get("synthetic") is True, f"{material_id} must be synthetic")
        _require(bool(document.get("author")), f"{material_id} author missing")
        _require(bool(document.get("method")), f"{material_id} method missing")
        _require(document.get("license") == "CC0-1.0", f"{material_id} license missing")
        fmt = document.get("format")
        _require(fmt in REQUIRED_FORMATS, f"{material_id} format invalid")
        formats[fmt] = formats.get(fmt, 0) + 1
        _require(document.get("role") in ("primary", "reference", "practice", "assessment"), f"{material_id} role invalid")
        blocks = document.get("blocks")
        _require(isinstance(blocks, list) and len(blocks) >= 3, f"{material_id} needs at least 3 blocks")
        for block in blocks:
            _require(isinstance(block, Mapping), f"{material_id} block invalid")
            block_id = block.get("block_id")
            _require(isinstance(block_id, str) and block_id, f"{material_id} block id missing")
            _require(block_id not in block_ids, f"duplicate block id {block_id}")
            block_ids.add(block_id)
            text = block.get("text")
            _require(isinstance(text, str) and text.strip(), f"{block_id} text missing")
            _require("http://" not in text and "https://" not in text and "/home/" not in text, f"{block_id} looks external/personal")
            block_text[block_id] = text
            block_material[block_id] = material_id
            if block.get("incomplete_question"):
                _require("incomplete" in text.lower() or "(" in text, f"{block_id} incomplete marker unclear")
            term = block.get("ambiguous_term")
            if isinstance(term, str) and term:
                ambiguous_terms.setdefault(term.casefold(), set()).add(discipline)
            pair = block.get("semantic_pair")
            if isinstance(pair, str) and pair:
                semantic_pairs.setdefault(pair, set()).add(block_id)

    _require(all(len(rows) == 4 for rows in by_discipline.values()), "each discipline must have exactly 4 materials")
    _require(all({row["role"] for row in rows} == {"primary", "reference", "practice", "assessment"} for rows in by_discipline.values()), "each discipline needs all material roles")
    _require(set(formats) == set(REQUIRED_FORMATS), "all eight required physical formats must appear")
    _require(all(count >= 1 for count in formats.values()), "snapshot format counts invalid")
    _require(len(semantic_pairs) >= 6, "at least one semantic near-pair per discipline is required")
    _require(all(len(block_ids_for_pair) >= 2 for block_ids_for_pair in semantic_pairs.values()), "semantic pair must have two distinct blocks")
    # Every discipline must appear in at least one cross-discipline same-name term.
    for discipline in DISCIPLINES:
        _require(any(discipline in subjects and len(subjects) >= 2 for subjects in ambiguous_terms.values()), f"{discipline} lacks a cross-subject ambiguous term")

    declared = queries_doc.get("queries")
    _require(isinstance(declared, list), "queries must be an array")
    _require(len(declared) == 72, "exactly 72 queries are required")
    query_ids: set[str] = set()
    query_counts: dict[str, dict[str, int]] = {name: {"development": 0, "frozen": 0} for name in DISCIPLINES}
    tag_counts: dict[str, int] = {}
    for index, query in enumerate(declared):
        _require(isinstance(query, Mapping), f"query {index} is not an object")
        qid = query.get("query_id")
        _require(isinstance(qid, str) and qid, f"query {index} id missing")
        _require(qid not in query_ids, f"duplicate query id {qid}")
        query_ids.add(qid)
        discipline = query.get("discipline")
        _require(discipline in DISCIPLINES, f"{qid} discipline invalid")
        split = query.get("split")
        _require(split in ("development", "frozen"), f"{qid} split invalid")
        query_counts[discipline][split] += 1
        _require(isinstance(query.get("query"), str) and query["query"].strip(), f"{qid} query text missing")
        _require(isinstance(query.get("intent"), str) and query["intent"], f"{qid} intent missing")
        _require(("relevant" in query), f"{qid} relevant label is missing")
        _require(("excluded" in query), f"{qid} excluded label is missing")
        relevant = query.get("relevant")
        excluded = query.get("excluded")
        _require(isinstance(relevant, list), f"{qid} relevant must be an array")
        _require(isinstance(excluded, list), f"{qid} excluded must be an array")
        for ref in [*relevant, *excluded]:
            _require(isinstance(ref, Mapping), f"{qid} label reference invalid")
            _require(ref.get("material_id") in material_ids, f"{qid} label material missing")
            _require(ref.get("block_id") in block_ids, f"{qid} label block missing")
            _require(block_material[ref["block_id"]] == ref["material_id"], f"{qid} label material does not own block")
        relevant_ids = [ref["block_id"] for ref in relevant]
        excluded_ids = [ref["block_id"] for ref in excluded]
        _require(len(set(relevant_ids)) == len(relevant_ids), f"{qid} duplicate relevant label")
        _require(len(set(excluded_ids)) == len(excluded_ids), f"{qid} duplicate excluded label")
        _require(not set(relevant_ids).intersection(excluded_ids), f"{qid} relevant/excluded overlap")
        filters = query.get("filters", {})
        _require(isinstance(filters, Mapping), f"{qid} filters must be an object")
        _require(set(filters) <= {"material_ids", "kinds", "roles"}, f"{qid} unsupported reference filter")
        for key, values in filters.items():
            _require(isinstance(values, list) and all(isinstance(value, str) for value in values), f"{qid} invalid {key} filter")
        expected = query.get("expected_behavior")
        _require(expected in ("answer", "no_answer", "partial", "disambiguate"), f"{qid} expected behavior invalid")
        if expected == "no_answer":
            _require(not relevant, f"{qid} no-answer query must have no relevant labels")
        else:
            _require(bool(relevant), f"{qid} answerable query must have relevant labels")
        tags = query.get("tags")
        _require(isinstance(tags, list), f"{qid} tags missing")
        for tag in tags:
            _require(tag in REQUIRED_TAGS, f"{qid} unknown tag {tag}")
            tag_counts[tag] = tag_counts.get(tag, 0) + 1
    _require(all(counts == {"development": 8, "frozen": 4} for counts in query_counts.values()), "each discipline needs 8 development and 4 frozen queries")
    _require(set(tag_counts) == set(REQUIRED_TAGS), "all required query categories must be represented")
    _require(sum(1 for query in declared if query["relevant"] and len({row["material_id"] for row in query["relevant"]}) >= 2) >= 1, "at least one cross-file query is required")
    _require(sum(1 for document in documents for block in document["blocks"] if block.get("incomplete_question")) >= 1, "at least one incomplete question is required")
    _require(sum(1 for query in declared if query.get("expected_behavior") == "no_answer") >= 6, "per-discipline no-answer coverage is required")
    _require(all(any(query["discipline"] == discipline and query["expected_behavior"] == "no_answer" for query in declared) for discipline in DISCIPLINES), "each discipline needs a no-answer query")

    freeze = queries_doc.get("freeze")
    _require(isinstance(freeze, Mapping), "freeze metadata missing")
    frozen_bodies = [query for query in declared if query["split"] == "frozen"]
    _require(freeze.get("hash") == _sha(frozen_bodies), "frozen query hash does not match frozen labels")
    _require(freeze.get("query_ids") == [query["query_id"] for query in frozen_bodies], "frozen query ids do not match")

    _require(manifest.get("dataset_id") == corpus.get("dataset_id") == queries_doc.get("dataset_id"), "dataset ids differ")
    _require(manifest.get("synthetic") is True and manifest.get("personal_data") is False, "manifest synthetic flags invalid")
    _require(manifest.get("license") == "CC0-1.0", "manifest license missing")
    _require(manifest.get("counts", {}).get("documents") == 24, "manifest document count invalid")
    _require(manifest.get("counts", {}).get("queries") == 72, "manifest query count invalid")
    _require(manifest.get("formats") == dict(sorted(formats.items())), "manifest format counts differ")
    corpus_path = root / "corpus.json"
    queries_path = root / "queries.json"
    _require(manifest.get("corpus", {}).get("sha256") == _file_sha(corpus_path), "corpus file hash differs from manifest")
    _require(manifest.get("queries", {}).get("sha256") == _file_sha(queries_path), "queries file hash differs from manifest")
    _require(manifest.get("corpus", {}).get("canonical_sha256") == _sha(corpus), "corpus canonical hash differs")
    _require(manifest.get("queries", {}).get("canonical_sha256") == _sha(queries_doc), "queries canonical hash differs")
    _require(manifest.get("queries", {}).get("freeze_hash") == freeze.get("hash"), "manifest freeze hash differs")
    _require(manifest.get("queries", {}).get("frozen_query_ids") == freeze["query_ids"], "manifest frozen query ids differ")
    expected_docs = {
        document["material_id"]: _sha(document) for document in documents
    }
    actual_docs = {row["material_id"]: row["sha256"] for row in manifest.get("document_hashes", [])}
    _require(expected_docs == actual_docs, "manifest document hashes differ")
    return {
        "documents": len(documents),
        "queries": len(declared),
        "formats": formats,
        "by_discipline": {name: len(rows) for name, rows in by_discipline.items()},
        "split": {"development": 48, "frozen": 24},
        "tag_counts": tag_counts,
        "freeze_hash": freeze["hash"],
        "corpus_sha256": manifest["corpus"]["sha256"],
        "queries_sha256": manifest["queries"]["sha256"],
    }


def tokenize(text: str) -> list[str]:
    """NFKC/casefold tokens that preserve accents; CJK gets char+bigram terms."""
    normalized = str(text).casefold()
    raw = TOKEN_RE.findall(normalized)
    tokens: list[str] = []
    for token in raw:
        tokens.append(token)
        if CJK_RE.search(token):
            tokens.extend(list(token))
            tokens.extend(token[i : i + 2] for i in range(len(token) - 1))
    return tokens


def _blocks(corpus: Mapping[str, Any]) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for document in corpus.get("documents") or []:
        for block in document.get("blocks") or []:
            rows.append(
                {
                    "material_id": document["material_id"],
                    "discipline": document["discipline"],
                    "kind": document.get("kind"),
                    "role": document.get("role"),
                    "block_id": block["block_id"],
                    "text": block["text"],
                    "tokens": tokenize(f"{document.get('title', '')}\n{block.get('text', '')}"),
                }
            )
    return rows


def _rank(query: str, corpus: Mapping[str, Any], discipline: str, *, limit: int = TOP_K, filters: Mapping[str, Any] | None = None) -> list[dict[str, Any]]:
    rows = [row for row in _blocks(corpus) if row["discipline"] == discipline]
    for key, field in (("material_ids", "material_id"), ("kinds", "kind"), ("roles", "role")):
        selected = (filters or {}).get(key)
        if selected:
            rows = [row for row in rows if row.get(field) in selected]
    query_tokens = tokenize(query)
    if not rows or not query_tokens:
        return []
    doc_freq: dict[str, int] = {}
    for row in rows:
        for token in set(row["tokens"]):
            doc_freq[token] = doc_freq.get(token, 0) + 1
    n_docs = len(rows)
    avg_len = sum(len(row["tokens"]) for row in rows) / max(1, n_docs)
    scored: list[dict[str, Any]] = []
    for row in rows:
        counts: dict[str, int] = {}
        for token in row["tokens"]:
            counts[token] = counts.get(token, 0) + 1
        score = 0.0
        for token in set(query_tokens):
            freq = counts.get(token, 0)
            if not freq:
                continue
            df = doc_freq.get(token, 0)
            idf = math.log(1 + (n_docs - df + 0.5) / (df + 0.5))
            denom = freq + K1 * (1 - B + B * len(row["tokens"]) / max(1e-9, avg_len))
            score += idf * (freq * (K1 + 1)) / denom
        if score > 0:
            scored.append({"material_id": row["material_id"], "block_id": row["block_id"], "score": round(score, 6)})
    scored.sort(key=lambda item: (-item["score"], item["block_id"]))
    top = scored[:limit]
    if not top or top[0]["score"] < MIN_SCORE:
        return []
    return top


def evaluate_ranked(relevant: Iterable[str], ranked: Iterable[str]) -> dict[str, Any]:
    """Binary-relevance Recall@5, MRR@10 and nDCG@10 for one ranking."""
    rel = list(dict.fromkeys(str(item) for item in relevant))
    ranked_list = list(dict.fromkeys(str(item) for item in ranked))[:TOP_K]
    rel_set = set(rel)
    if not rel_set:
        return {
            "answerable": False,
            "recall_at_5": None,
            "mrr_at_10": None,
            "ndcg_at_10": None,
            "abstained": not ranked_list,
            "false_positive": bool(ranked_list),
            "first_relevant_rank": None,
            "retrieved_relevant": 0,
        }
    hits = [index + 1 for index, item in enumerate(ranked_list) if item in rel_set]
    recall = len(set(ranked_list[:5]) & rel_set) / len(rel_set)
    mrr = 1.0 / hits[0] if hits else 0.0
    dcg = sum(1.0 / math.log2(rank + 1) for rank in hits)
    ideal = sum(1.0 / math.log2(rank + 1) for rank in range(1, min(len(rel_set), TOP_K) + 1))
    return {
        "answerable": True,
        "recall_at_5": recall,
        "mrr_at_10": mrr,
        "ndcg_at_10": dcg / ideal if ideal else 0.0,
        "abstained": not ranked_list,
        "false_positive": False,
        "first_relevant_rank": hits[0] if hits else None,
        "retrieved_relevant": len(set(ranked_list) & rel_set),
    }


def _aggregate(rows: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    answerable = [row for row in rows if row["answerable"]]
    no_answer = [row for row in rows if not row["answerable"]]
    def mean(key: str) -> float | None:
        values = [float(row[key]) for row in answerable if row.get(key) is not None]
        return sum(values) / len(values) if values else None
    return {
        "queries": len(rows),
        "answerable_queries": len(answerable),
        "no_answer_queries": len(no_answer),
        "recall_at_5": mean("recall_at_5"),
        "mrr_at_10": mean("mrr_at_10"),
        "ndcg_at_10": mean("ndcg_at_10"),
        "no_answer_abstention_rate": (
            sum(1 for row in no_answer if row["abstained"]) / len(no_answer) if no_answer else None
        ),
        "no_answer_false_positive_count": sum(1 for row in no_answer if row["false_positive"]),
        "forbidden_hit_queries": sum(1 for row in rows if row["forbidden_hits"]),
        "failed_queries": [row["query_id"] for row in rows if not row["passed"]],
    }


def run_baseline(
    corpus: Mapping[str, Any],
    queries_doc: Mapping[str, Any],
    manifest: Mapping[str, Any],
    *,
    root: Path = FIXTURE_ROOT,
) -> dict[str, Any]:
    validation = validate_dataset(corpus, queries_doc, manifest, root=root)
    block_discipline = {
        block["block_id"]: document["discipline"]
        for document in corpus["documents"]
        for block in document["blocks"]
    }
    rows: list[dict[str, Any]] = []
    for query in queries_doc["queries"]:
        ranked = _rank(str(query["query"]), corpus, str(query["discipline"]), filters=query.get("filters"))
        ranked_ids = [row["block_id"] for row in ranked]
        relevant_ids = [row["block_id"] for row in query["relevant"]]
        result = evaluate_ranked(relevant_ids, ranked_ids)
        forbidden = {row["block_id"] for row in query.get("excluded") or []}
        forbidden_hits = [block_id for block_id in ranked_ids if block_id in forbidden]
        # Subject scope is part of the query contract, not a post-hoc metric.
        wrong_subject = [block_id for block_id in ranked_ids if block_discipline.get(block_id) not in (None, query["discipline"])]
        expected = query["expected_behavior"]
        passed = True
        reasons: list[str] = []
        if result["answerable"]:
            if result["retrieved_relevant"] == 0:
                passed = False
                reasons.append("lexical_miss")
        else:
            if result["false_positive"]:
                passed = False
                reasons.append("no_answer_false_positive")
        if wrong_subject:
            passed = False
            reasons.append("cross_subject_leak")
        if forbidden_hits:
            passed = False
            reasons.append("forbidden_similar_hit")
        if expected == "partial" and result["answerable"] and result["retrieved_relevant"] == 0:
            passed = False
            reasons.append("partial_evidence_missing")
        rows.append(
            {
                "query_id": query["query_id"],
                "discipline": query["discipline"],
                "split": query["split"],
                "intent": query["intent"],
                "expected_behavior": expected,
                **result,
                "forbidden_hits": forbidden_hits,
                "cross_subject_leaks": wrong_subject,
                "passed": passed,
                "failure_reasons": reasons,
                "ranked_ids": ranked_ids,
            }
        )
    by_discipline = {name: _aggregate([row for row in rows if row["discipline"] == name]) for name in DISCIPLINES}
    by_intent = {
        intent: _aggregate([row for row in rows if row["intent"] == intent])
        for intent in sorted({row["intent"] for row in rows})
    }
    split = {name: _aggregate([row for row in rows if row["split"] == name]) for name in ("development", "frozen")}
    failures = [
        {"query_id": row["query_id"], "discipline": row["discipline"], "reasons": row["failure_reasons"]}
        for row in rows
        if row["failure_reasons"]
    ]
    baseline = {
        "schema_version": 1,
        "dataset_id": corpus["dataset_id"],
        "dataset_version": corpus["version"],
        "validation": validation,
        "environment": {
            "python": platform.python_version(),
            "platform": platform.system(),
            "implementation": "tests/subject_learning/evaluate.py",
            "retrieval_mode": "lexical_bm25_reference",
            "vector_mode": "none",
            "rerank_mode": "disabled",
            "parser_mode": "not_used",
            "live_model_calls": 0,
            "product_retrieval": "not_run",
            "real_parser_quality": "not_run",
            "ocr_quality": "not_run",
            "asr_quality": "not_run",
        },
        "params": {"k1": K1, "b": B, "top_k": TOP_K, "min_score": MIN_SCORE, "rrf_k_unused": RRF_K},
        "metrics": {
            "all": _aggregate(rows),
            "development": split["development"],
            "frozen": split["frozen"],
            "by_discipline": by_discipline,
            "by_intent": by_intent,
        },
        "query_results": rows,
        "failures": failures,
        "limitations": [
            "This is a deterministic lexical reference baseline, not the product retrieval implementation.",
            "No embedding, reranker, parser, OCR, ASR or live model was called; vector_mode=none.",
            "Gold labels are synthetic and frozen; the baseline must not be treated as target answers for later stages.",
            "The no-answer threshold is a fixed lexical control, not a calibrated abstention policy.",
            "Metrics measure retrieval over authored blocks, not real document recognition quality.",
        ],
    }
    baseline["metrics"]["failure_count"] = len(failures)
    baseline["metrics"]["passed_queries"] = sum(1 for row in rows if row["passed"])
    return baseline


def load_gold(root: Path = FIXTURE_ROOT) -> dict[str, Any]:
    """Load the separately versioned overlay without rewriting original labels."""
    value = json.loads((Path(root) / "gold_overlay.json").read_text(encoding="utf-8"))
    _require(isinstance(value, dict), "gold overlay must be an object")
    return value


def validate_gold(corpus, queries_doc, manifest, gold, *, root: Path = FIXTURE_ROOT):
    validation = validate_dataset(corpus, queries_doc, manifest, root=root)
    _require(gold.get("schema_version") == 1, "gold schema_version must be 1")
    _require(gold.get("default_relevance") == 0, "unjudged relevance must be 0")
    _require(gold.get("base") == {
        "corpus_sha256": validation["corpus_sha256"],
        "queries_sha256": validation["queries_sha256"],
        "freeze_hash": validation["freeze_hash"],
    }, "gold base hashes differ")
    provenance = gold.get("provenance")
    _require(isinstance(provenance, Mapping) and all(provenance.get(key) for key in ("author", "method", "effective_from", "quality_claim")), "gold provenance missing")
    owners = {block["block_id"]: document for document in corpus["documents"] for block in document["blocks"]}
    entities = gold.get("entities")
    _require(isinstance(entities, Mapping) and set(entities) == set(owners), "gold entity coverage differs")
    _require(all(isinstance(value, str) and value for value in entities.values()), "gold entity id missing")
    expected_entities = {block_id: f"block:{block_id}" for block_id in owners}
    used: set[str] = set()
    merge_ids: set[str] = set()
    merges = gold.get("entity_merges")
    _require(isinstance(merges, list), "gold merge audit missing")
    for merge in merges:
        _require(isinstance(merge, Mapping), "gold merge must be an object")
        ids = merge.get("block_ids")
        _require(isinstance(ids, list) and len(ids) >= 2 and all(isinstance(block_id, str) for block_id in ids), "gold merge members invalid")
        _require(len(set(ids)) == len(ids), "gold merge members duplicated")
        _require(all(block_id in owners and block_id not in used for block_id in ids), "gold merge member missing or repeated")
        entity_id = merge.get("entity_id")
        _require(isinstance(entity_id, str) and entity_id and not entity_id.startswith("block:"), "gold merged entity id invalid")
        _require(entity_id not in merge_ids, "gold merged entity id duplicated")
        _require(bool(merge.get("reason")), "gold merge evidence missing")
        _require(len({owners[block_id]["discipline"] for block_id in ids}) == 1, "gold merges subjects")
        used.update(ids)
        merge_ids.add(entity_id)
        expected_entities.update({block_id: entity_id for block_id in ids})
    _require(dict(entities) == expected_entities, "gold entity mapping lacks merge audit")
    declared = gold.get("queries")
    _require(isinstance(declared, list), "gold queries must be an array")
    by_query = {query["query_id"]: query for query in queries_doc["queries"]}
    _require(len(declared) == len(by_query), "gold query coverage differs")
    seen = set()
    for row in declared:
        _require(isinstance(row, Mapping), "gold query must be an object")
        query_id = row.get("query_id")
        _require(isinstance(query_id, str) and query_id in by_query and query_id not in seen, "gold query missing or duplicated")
        seen.add(query_id)
        judgments = row.get("judgments")
        _require(isinstance(judgments, list), f"{query_id} judgments missing")
        query = by_query[query_id]
        # This overlay intentionally copies labels; no retrospective relabeling.
        expected = {(ref["material_id"], ref["block_id"]): 2 for ref in query["relevant"]}
        expected.update({(ref["material_id"], ref["block_id"]): 0 for ref in query["excluded"]})
        actual = {}
        for judgment in judgments:
            _require(isinstance(judgment, Mapping), f"{query_id} judgment invalid")
            key = (judgment.get("material_id"), judgment.get("block_id"))
            grade = judgment.get("relevance")
            _require(type(grade) is int and grade in (0, 1, 2), f"{query_id} relevance must be 0/1/2")
            _require(key not in actual, f"{query_id} duplicate judgment")
            actual[key] = grade
        _require(actual == expected, f"{query_id} overlay changes original judgments")
    return {**validation, "gold_overlay_id": gold.get("overlay_id"), "gold_canonical_sha256": _sha(gold)}


def evaluate_metrics(relevance: Mapping[str, int], ranked: Iterable[str], *, entities: Mapping[str, str] | None = None) -> dict[str, Any]:
    """Graded entity metrics; first occurrence wins before applying cutoffs.

    nDCG uses gain 2**grade-1. Relevant entities have grade > 0; evidence
    blocks of one entity receive its maximum authored relevance grade.
    Empty labels produce null retrieval metrics, with abstention separate.
    """
    entity_map = entities or {}
    grades: dict[str, int] = {}
    for block_id, grade in relevance.items():
        _require(type(grade) is int and grade in (0, 1, 2), "relevance must be 0/1/2")
        entity_id = entity_map.get(block_id, block_id)
        grades[entity_id] = max(grades.get(entity_id, 0), grade)
    ranked_entities = list(dict.fromkeys(entity_map.get(block_id, block_id) for block_id in ranked))
    relevant = {entity_id for entity_id, grade in grades.items() if grade > 0}
    hits = [rank for rank, entity_id in enumerate(ranked_entities, 1) if entity_id in relevant]
    if relevant:
        recall = len(set(ranked_entities[:10]) & relevant) / len(relevant)
        mrr = 1.0 / hits[0] if hits and hits[0] <= 5 else 0.0
        def gain(grade):
            return 2 ** grade - 1
        dcg = sum(gain(grades.get(entity_id, 0)) / math.log2(rank + 1) for rank, entity_id in enumerate(ranked_entities[:5], 1))
        ideal = sum(gain(grade) / math.log2(rank + 1) for rank, grade in enumerate(sorted(grades.values(), reverse=True)[:5], 1))
        ndcg = dcg / ideal
    else:
        recall = mrr = ndcg = None
    return {
        "answerable": bool(relevant), "recall_at_10": recall, "mrr_at_5": mrr, "ndcg_at_5": ndcg,
        "max_recall_at_10": min(len(relevant), 10) / len(relevant) if relevant else None,
        "relevant_entities": len(relevant), "ranked_entities": ranked_entities,
        "first_relevant_rank": hits[0] if hits else None,
        "abstained": not ranked_entities, "false_positive": not relevant and bool(ranked_entities),
    }


def _aggregate_gold(rows):
    supported = [row for row in rows if row["status"] == "scored"]
    answerable = [row for row in supported if row["answerable"]]
    no_answer = [row for row in supported if not row["answerable"]]
    exact = [row for row in answerable if row["intent"] == "exact" and row["relevant_entities"] == 1]
    return {
        "queries": len(rows), "scored_queries": len(supported), "not_supported_queries": len(rows) - len(supported),
        "answerable_queries": len(answerable), "no_answer_queries": len(no_answer),
        **{key: sum(row[key] for row in answerable) / len(answerable) if answerable else None
           for key in ("recall_at_10", "mrr_at_5", "ndcg_at_5", "max_recall_at_10")},
        "exact_single_target_queries": len(exact),
        "exact_single_target_top1_rate": sum(row["first_relevant_rank"] == 1 for row in exact) / len(exact) if exact else None,
        "no_answer_abstention_rate": sum(row["abstained"] for row in no_answer) / len(no_answer) if no_answer else None,
        "no_answer_false_positive_count": sum(row["false_positive"] for row in no_answer),
        "failed_queries": [row["query_id"] for row in supported if not row["passed"]],
    }


def score_rankings(corpus, queries_doc, manifest, gold, rankings, *, root: Path = FIXTURE_ROOT, environment=None):
    """Score independent rankings. Gold is never passed to retrieval adapters."""
    validation = validate_gold(corpus, queries_doc, manifest, gold, root=root)
    _require(set(rankings) == {query["query_id"] for query in queries_doc["queries"]}, "ranking query coverage differs")
    owners = {block["block_id"]: document for document in corpus["documents"] for block in document["blocks"]}
    judgments = {row["query_id"]: {ref["block_id"]: ref["relevance"] for ref in row["judgments"]} for row in gold["queries"]}
    rows = []
    for query in queries_doc["queries"]:
        entry = rankings[query["query_id"]]
        base = {key: query[key] for key in ("query_id", "discipline", "split", "intent", "expected_behavior")}
        if isinstance(entry, Mapping) and entry.get("status") == "not_supported":
            _require(isinstance(entry.get("reason"), str) and bool(entry["reason"]), "not_supported requires a reason")
            rows.append({**base, "status": "not_supported", "reason": entry["reason"]})
            continue
        _require(isinstance(entry, list), f"{query['query_id']} ranking must be a list")
        _require(all(isinstance(ref, Mapping) and isinstance(ref.get("block_id"), str) and isinstance(ref.get("material_id"), str) for ref in entry), f"{query['query_id']} ranked source schema invalid")
        ids = [ref["block_id"] for ref in entry]
        result = evaluate_metrics(judgments[query["query_id"]], ids, entities=gold["entities"])
        forbidden = {ref["block_id"] for ref in query["excluded"]}
        violations = []
        for ref in entry:
            document = owners.get(ref["block_id"])
            if document is None or ref.get("material_id") != document["material_id"]:
                violations.append("unknown_or_mismatched_source")
                continue
            if document["discipline"] != query["discipline"]:
                violations.append("cross_subject_leak")
            for key, field in (("material_ids", "material_id"), ("kinds", "kind"), ("roles", "role")):
                selected = query.get("filters", {}).get(key)
                if selected and document.get(field) not in selected:
                    violations.append("filter_leak")
        if forbidden.intersection(ids):
            violations.append("forbidden_similar_hit")
        if result["false_positive"]:
            violations.append("no_answer_false_positive")
        if result["answerable"] and result["first_relevant_rank"] is None:
            violations.append("retrieval_miss")
        rows.append({**base, "status": "scored", **result, "ranked_ids": ids,
                     "passed": not violations, "failure_reasons": sorted(set(violations))})
    metrics = {
        "all": _aggregate_gold(rows),
        "development": _aggregate_gold([row for row in rows if row["split"] == "development"]),
        "frozen": _aggregate_gold([row for row in rows if row["split"] == "frozen"]),
        "by_discipline": {name: _aggregate_gold([row for row in rows if row["discipline"] == name]) for name in DISCIPLINES},
        "by_intent": {name: _aggregate_gold([row for row in rows if row["intent"] == name]) for name in sorted({row["intent"] for row in rows})},
    }
    observations = {
        "scope": "Observations only; SL-06/08 release gates are not claimed passed by this component baseline.",
        "recall_at_10_ge_0_90": metrics["all"]["recall_at_10"] >= 0.90 if metrics["all"]["recall_at_10"] is not None else None,
        "ndcg_at_5_ge_0_80": metrics["all"]["ndcg_at_5"] >= 0.80 if metrics["all"]["ndcg_at_5"] is not None else None,
        "each_discipline_recall_at_10_ge_0_80": all(row["recall_at_10"] is not None and row["recall_at_10"] >= 0.80 for row in metrics["by_discipline"].values()),
        "no_answer_false_positives": metrics["all"]["no_answer_false_positive_count"],
    }
    return {"schema_version": 2, "validation": validation, "environment": environment or {}, "acceptance_observations": observations,
            "metric_definition": {"recall": "macro Recall@10 over answerable queries", "mrr": "MRR@5", "ndcg": "nDCG@5; gain=2**grade-1", "deduplication": "entity before cutoffs; first ranking occurrence; maximum relevance", "no_answer": "excluded from retrieval means; abstention reported separately"},
            "metrics": metrics, "query_results": rows}


def reference_rankings(corpus, requests):
    return {request["query_id"]: _rank(request["query"], corpus, request["discipline"], filters=request.get("filters")) for request in requests}


def retrieval_requests(queries_doc):
    """Only public request fields cross the retrieval boundary."""
    return [{key: query[key] for key in ("query_id", "query", "discipline", "filters")} for query in queries_doc["queries"]]


def product_rankings(corpus, requests, work_dir: Path):
    """Run current product BM25/RRF composition with label-independent vectors.

    This is a component baseline over authored source nodes. It does not run
    the subject HTTP boundary, parsing or source-revision resolver. Explicit
    configuration prevents reading user model/settings files. MockEmbedding
    produces constant vectors; it cannot encode gold candidates or rankings.
    """
    try:
        from llama_index.core import VectorStoreIndex
        from llama_index.core.embeddings import MockEmbedding
        from llama_index.core.schema import TextNode

        from deeptutor.services.rag.pipelines.llamaindex.config import RetrievalConfig
        from deeptutor.services.rag.pipelines.llamaindex.retrievers import (
            _import_bm25_retriever,
            build_retriever,
        )
    except ImportError:
        return {request["query_id"]: {"status": "not_supported", "reason": "Product retrieval dependencies unavailable; no substitute ranking fabricated."} for request in requests}

    work_dir = Path(work_dir)
    work_dir.mkdir(parents=True, exist_ok=True)
    if _import_bm25_retriever() is None:
        return {request["query_id"]: {"status": "not_supported", "reason": "Optional product BM25 dependency unavailable; no substitute ranking fabricated."} for request in requests}
    retrievers = {}
    for discipline in DISCIPLINES:
        nodes = [TextNode(id_=block["block_id"], text=f"{document['title']}\n{block['text']}",
                          metadata={"material_id": document["material_id"], "discipline": discipline,
                                    "source_sha256": _sha(document), "text_revision": "sl01-authored-v1"})
                 for document in corpus["documents"] if document["discipline"] == discipline
                 for block in document["blocks"]]
        index = VectorStoreIndex(nodes, embed_model=MockEmbedding(embed_dim=8))
        retrievers[discipline] = build_retriever(index, work_dir / discipline, top_k=10, config=RetrievalConfig())
        _require(type(retrievers[discipline]).__name__ == "QueryFusionRetriever", "product hybrid composition degraded; do not label vector-only results BM25/RRF")
    results = {}
    for request in requests:
        if any(request.get("filters", {}).values()):
            results[request["query_id"]] = {"status": "not_supported", "reason": "Current retrieval composition has no subject material/kind/role filter interface."}
            continue
        nodes = retrievers[request["discipline"]].retrieve(request["query"])
        results[request["query_id"]] = [{"material_id": node.node.metadata["material_id"], "block_id": node.node.node_id, "score": float(node.score or 0)} for node in nodes]
    return results


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", default=str(FIXTURE_ROOT))
    parser.add_argument("--output", required=True)
    parser.add_argument("--gold-overlay", action="store_true", help="score the new graded/entity overlay; preserve historical baseline")
    args = parser.parse_args(argv)
    corpus, queries, manifest = load_dataset(Path(args.root))
    if args.gold_overlay:
        baseline = score_rankings(corpus, queries, manifest, load_gold(Path(args.root)),
                                  reference_rankings(corpus, retrieval_requests(queries)), root=Path(args.root),
                                  environment={"retrieval_mode": "lexical_bm25_reference", "product_retrieval": "not_run", "vector_mode": "none", "live_model_calls": 0})
    else:
        baseline = run_baseline(corpus, queries, manifest, root=Path(args.root))
    output = Path(args.output)
    historical = Path(__file__).resolve().parents[2] / "plans/subject-learning-foundation/BASELINE.json"
    _require(not args.gold_overlay or output.resolve() != historical, "graded overlay must not overwrite historical BASELINE.json")
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(baseline, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(
        json.dumps(
            {
                "documents": baseline["validation"]["documents"],
                "queries": baseline["validation"]["queries"],
                "metrics": baseline["metrics"]["all"],
                "freeze_hash": baseline["validation"]["freeze_hash"],
            },
            ensure_ascii=False,
            sort_keys=True,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
