"""Independent synthetic boundary checks for the SL-01 contract review."""
from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from deeptutor.subjects.learning.contracts import (
    API_ROUTES,
    READ_ONLY_ROUTES,
    ContractViolation,
    is_fact_eligible,
    validate_budget,
    validate_contract,
    validate_course_tree,
    validate_relation,
    validate_relation_graph,
    validate_source_ref,
    validate_unit_quality,
    validate_usage_record,
)


def source():
    return {
        "material_id": "mat_a", "material_revision": "r1", "source_sha256": "a" * 64,
        "text_revision": "t1", "block_id": "b1", "locator": {"kind": "page", "page": 1},
        "quote": "source", "content_hash": "b" * 64,
    }


def part():
    return {"id": "p1", "kind": "text", "text": "source", "source_refs": [source()], "completeness": "complete"}


def question():
    return {
        "id": "qst_a", "material_id": "mat_a", "source_number": None,
        "course_node_ids": [], "statement_parts": [part()], "conditions": [], "subquestions": [],
        "source_answer": None, "source_analysis": None, "source_refs": [source()],
        "extraction_status": "complete", "missing_parts": [], "revision": "r1",
    }


def cases():
    from tests.subject_learning.test_sl_01_01 import _all_samples

    pipeline = _all_samples()["pipeline_run"]
    binding = {"id": "bnd_a", "material_id": "mat_a", "course_node_id": "nod_a", "source_scope": {"kind": "whole", "surprise": True}, "source_revision": "r1", "validity": "current"}
    bad_question = question()
    bad_question["conditions"] = [{**part(), "id": "condition", "completeness": "incomplete"}]
    unknown_question = question()
    unknown_question["subquestions"] = [{"id": "sub1", "label": "a", "statement_parts": [{**part(), "kind": "unknown", "completeness": "unknown"}]}]
    query_result = {"generation_id": "gen_a", "intent": "unknown", "results": [], "coverage": {"numerator": None, "denominator": 1}, "degraded_reasons": [], "usage": {"wire_calls": 0, "input_tokens": None, "output_tokens": None, "reused_units": 0}}
    budget = {"max_wire_calls": 1, "max_input_tokens": 10, "max_output_tokens": 10, "max_single_output": 10, "max_concurrency": 1, "deadline_at": "2026-02-30T00:00:00Z"}
    migration = {"schema_version": 1, "source_versions": {"materials": "legacy_1"}, "counts": {}, "unmapped_items": [], "required_bytes": 0, "available_bytes": 0, "backup_required": True, "rollback_supported": True}
    return [
        {"name": "persisted_pipeline_cas_revision", "schema": "pipeline_run", "payload": {**pipeline, "revision": "lrev_stored"}, "expected": "accepted"},
        {"name": "invalid_pipeline_cas_revision", "schema": "pipeline_run", "payload": {**pipeline, "revision": None}, "expected": "invalid_input"},
        {"name": "whole_scope_unknown_field", "schema": "material_binding", "payload": binding, "expected": "unknown_field"},
        {"name": "astral_query_codepoint_boundary", "schema": "subject_query", "payload": {"query": "𠮷" * 2000, "filters": {}}, "expected": "accepted"},
        {"name": "explicit_null_limit", "schema": "subject_query", "payload": {"query": "x", "filters": {}, "limit": None}, "expected": "invalid_input"},
        {"name": "explicit_null_mode", "schema": "subject_query", "payload": {"query": "x", "filters": {}, "mode": None}, "expected": "invalid_enum"},
        {"name": "explicit_null_filter", "schema": "subject_query", "payload": {"query": "x", "filters": {"roles": None}}, "expected": "invalid_input"},
        {"name": "one_sided_coverage", "schema": "query_result", "payload": query_result, "expected": "invalid_range"},
        {"name": "impossible_deadline", "schema": "budget", "payload": budget, "expected": "invalid_input"},
        {"name": "incomplete_condition_complete_question", "schema": "question", "payload": bad_question, "expected": "incomplete_cannot_be_complete"},
        {"name": "unknown_subquestion_complete_question", "schema": "question", "payload": unknown_question, "expected": "incomplete_cannot_be_complete"},
        {"name": "unknown_schema_inherited_name", "schema": "toString", "payload": {}, "expected": "unknown_schema"},
        {"name": "unknown_schema_proto", "schema": "__proto__", "payload": {}, "expected": "unknown_schema"},
        {"name": "migration_unknown_version", "schema": "migration_preview", "payload": {**migration, "schema_version": 2}, "expected": "unsupported_schema_version"},
        {"name": "migration_proto_key_preserved", "schema": "migration_preview", "payload": {**migration, "source_versions": {"__proto__": "legacy"}, "counts": {"__proto__": 1}}, "expected": "accepted"},
        {"name": "unsafe_budget_integer", "schema": "budget", "payload": {**budget, "deadline_at": None, "max_wire_calls": 2 ** 53}, "expected": "invalid_input"},
        {"name": "negative_budget", "schema": "budget", "payload": {**budget, "deadline_at": None, "max_wire_calls": -1}, "expected": "invalid_range"},
        {"name": "boolean_budget", "schema": "budget", "payload": {**budget, "deadline_at": None, "max_wire_calls": True}, "expected": "invalid_input"},
        {"name": "valid_leap_deadline", "schema": "budget", "payload": {**budget, "deadline_at": "2024-02-29T23:59:59.123456Z"}, "expected": "accepted"},
        {"name": "invalid_nonleap_deadline", "schema": "budget", "payload": {**budget, "deadline_at": "2025-02-29T23:59:59Z"}, "expected": "invalid_input"},
        {"name": "unlocated_image_evidence", "schema": "source_ref", "payload": {**source(), "quote": None, "asset_hash": "c" * 64, "locator": {"kind": "unlocated"}}, "expected": "invalid_input"},
        {"name": "valid_image_evidence", "schema": "content_part", "payload": {**part(), "kind": "image", "text": "", "asset_ref": "asset_a", "source_refs": [{**source(), "quote": None, "asset_hash": "c" * 64}]}, "expected": "accepted"},
        {"name": "asset_evidence_needs_asset_ref", "schema": "content_part", "payload": {**part(), "source_refs": [{**source(), "quote": None, "asset_hash": "c" * 64}]}, "expected": "invalid_input"},
        {"name": "unknown_content_kind", "schema": "content_part", "payload": {**part(), "kind": "unknown", "completeness": "complete"}, "expected": "incomplete_cannot_be_complete"},
        {"name": "multiline_code_preserved", "schema": "content_part", "payload": {**part(), "kind": "code", "text": "if x <= 2:\n\treturn 'déjà 😀'\n"}, "expected": "accepted"},
    ]


def outcome(case):
    try:
        validate_contract(case["schema"], case["payload"])
    except ContractViolation as error:
        return error.code
    return "accepted"


@pytest.mark.parametrize("case", cases(), ids=lambda case: case["name"])
def test_review_contract_boundary(case):
    assert outcome(case) == case["expected"]
    if case["name"] == "migration_proto_key_preserved":
        assert validate_contract(case["schema"], case["payload"]) == case["payload"]


def test_source_range_does_not_exceed_current_codepoint_block():
    citation = {**source(), "quote": "😀", "locator": {"kind": "text_range", "start": 0, "end": 3}}
    with pytest.raises(ContractViolation):
        validate_source_ref(citation, content_text="😀a")


@pytest.mark.parametrize("invalid", [float("nan"), float("inf"), float("-inf"), 10 ** 400])
def test_budget_rejects_nonfinite_and_nonrepresentable_integer(invalid):
    budget = {"max_wire_calls": invalid, "max_input_tokens": 10, "max_output_tokens": 10, "max_single_output": 10, "max_concurrency": 1, "deadline_at": None}
    with pytest.raises(ContractViolation):
        validate_budget(budget)


def test_usage_unknown_remains_null_and_unavailable_cannot_claim_zero():
    usage = {"attempt_id": "att_a", "provider_profile_id": "prof_a", "model_id": "fixture", "status": "unknown", "reserved_input_tokens": 1, "reserved_output_tokens": 1, "actual_input_tokens": None, "actual_output_tokens": None, "actual_reasoning_tokens": None, "usage_source": "unavailable", "units": 1, "cache_reused": False, "diagnostic_code": None}
    assert validate_usage_record(usage)["actual_output_tokens"] is None
    with pytest.raises(ContractViolation):
        validate_usage_record({**usage, "actual_output_tokens": 0})


def relation(start="cpt_a", end="cpt_b"):
    return {"id": "rel_" + start, "predicate": "requires", "from": {"kind": "concept", "id": start}, "to": {"kind": "concept", "id": end}, "source_refs": [source()], "origin": "user_asserted", "review_state": "confirmed", "validity": "current", "revision": "r1"}


def test_course_tree_and_relation_graph_boundaries():
    nodes = [{"id": "nod_" + str(i), "parent_id": "nod_" + str(i - 1) if i else None, "title": "节点", "order": 0, "node_kind": "topic", "revision": "r1"} for i in range(9)]
    assert len(validate_course_tree(nodes[:8])) == 8
    with pytest.raises(ContractViolation):
        validate_course_tree(nodes)
    cyclic = [dict(nodes[0], parent_id="nod_1"), nodes[1]]
    with pytest.raises(ContractViolation):
        validate_course_tree(cyclic)
    with pytest.raises(ContractViolation):
        validate_relation(relation(), entity_subjects={"concept:cpt_a": "science", "concept:cpt_b": "language"})
    with pytest.raises(ContractViolation):
        validate_relation_graph([relation(), relation("cpt_b", "cpt_a")])
    chain = [relation(f"cpt_{i}", f"cpt_{i+1}") for i in range(1500)]
    assert len(validate_relation_graph(chain)) == 1500


def test_quality_dimensions_remain_independent():
    for processing in ("pending", "processed", "failed", "unsupported"):
        for risk in ("pass", "warning", "error", "unknown"):
            for review in ("unreviewed", "accepted", "rejected"):
                for validity in ("current", "stale", "deleted", "unavailable"):
                    quality = {"unit_id": "unit_a", "locator": {"kind": "page", "page": 1}, "processing": processing, "risk": risk, "review_state": review, "validity": validity, "rule_version": "r1", "issues": [], "coverage": {"numerator": None, "denominator": None}}
                    assert validate_unit_quality(quality) == quality
                    assert is_fact_eligible(quality) == (processing == "processed" and validity == "current" and review != "rejected" and (risk == "pass" or risk == "warning" and review == "accepted"))


def test_all_relation_endpoint_pairs():
    allowed = {"explains": {("material", "concept")}, "exercises": {("question", "concept")}, "similar_to": {("question", "question")}, "same_question": {("question", "question")}, "exam_signal": {("exam_signal", "concept"), ("exam_signal", "question")}, "wrong_attempt_of": {("wrong_entry", "question")}, "requires": {("concept", "concept")}, "applies_under": {("concept", "concept")}}
    kinds = ("material", "concept", "question", "exam_signal", "wrong_entry", "course_node")
    for predicate, pairs in allowed.items():
        for left in kinds:
            for right in kinds:
                edge = {**relation(), "predicate": predicate, "from": {"kind": left, "id": "ent_a"}, "to": {"kind": right, "id": "ent_b"}}
                if predicate == "exam_signal":
                    edge["exam_signal"] = {"claim": "uncertain", "quote": "source", "term": None, "exam_year": None}
                if (left, right) in pairs:
                    assert validate_relation(edge)["predicate"] == predicate
                else:
                    with pytest.raises(ContractViolation) as error:
                        validate_relation(edge)
                    assert error.value.code == "invalid_relation_pair"


def test_review_emit_cases():
    target = os.environ.get("SL01_REVIEW_EVIDENCE_DIR")
    if not target:
        pytest.skip("optional independent cross-language evidence")
    Path(target).mkdir(parents=True, exist_ok=True)
    evidence = {"cases": [{**case, "python_outcome": outcome(case)} for case in cases()], "api_routes": API_ROUTES, "read_only_routes": sorted(READ_ONLY_ROUTES)}
    Path(target, "review-cases.json").write_text(json.dumps(evidence, ensure_ascii=False, indent=2), encoding="utf-8")
