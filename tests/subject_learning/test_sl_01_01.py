"""SL-01-01 pure contract tests.

No application runtime, temporary home, model client or network is needed:
the module under test is deliberately pure.  The only optional write is the
cross-language sample file requested explicitly through ``SL01_EVIDENCE_DIR``.
"""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys

import pytest

from deeptutor.subjects.learning.contracts import (
    API_ROUTES,
    COMMAND_ACTIONS,
    SCHEMA_REGISTRY,
    ContractCode,
    ContractViolation,
    canonical_json,
    is_fact_eligible,
    validate_command_envelope,
    validate_concept,
    validate_content_part,
    validate_course_node,
    validate_course_tree,
    validate_generation,
    validate_identity,
    validate_material_binding,
    validate_material_learning_meta,
    validate_migration_preview,
    validate_parse_plan,
    validate_pipeline_run,
    validate_query_result,
    validate_question,
    validate_read_query_envelope,
    validate_relation,
    validate_relation_graph,
    validate_rerank_request,
    validate_rerank_result,
    validate_source_ref,
    validate_subject_query,
    validate_unit_quality,
    validate_work_signature,
)

SHA_A = "a" * 64
SHA_B = "b" * 64
SHA_C = "c" * 64
SHA_D = "d" * 64
REQ = "11111111-1111-4111-8111-111111111111"

DISCIPLINES = ("science", "computer", "business", "humanities", "law", "language")


def source(
    material: str,
    quote: str,
    *,
    locator: dict | None = None,
    sha: str = SHA_A,
    text_revision: str = "txt_r1",
    asset_hash: str | None = None,
) -> dict:
    result = {
        "material_id": material,
        "material_revision": "matrev_r1",
        "source_sha256": sha,
        "text_revision": text_revision,
        "block_id": "blk_1",
        "locator": locator or {"kind": "page", "page": 1},
        "quote": quote,
        "content_hash": hashlib.sha256(quote.encode("utf-8")).hexdigest(),
    }
    if asset_hash is not None:
        result["asset_hash"] = asset_hash
    return result


def content(part_id: str, text: str, *, kind: str = "text", quote: str | None = None, complete: str = "complete") -> dict:
    source_ref = source(
        "mat_a",
        text if quote is None else quote,
        locator={"kind": "text_range", "start": 0, "end": max(1, len(text if quote is None else quote))},
    )
    result = {
        "id": part_id,
        "kind": kind,
        "text": text,
        "source_refs": [source_ref],
        "completeness": complete,
    }
    if kind == "image":
        result["asset_ref"] = "asset_chart_1"
        result["source_refs"][0] = source(
            "mat_a",
            "",
            locator={"kind": "image_region", "image_id": "img_1", "x": 0.1, "y": 0.2, "width": 0.5, "height": 0.4},
            asset_hash=SHA_D,
        )
        result["source_refs"][0]["quote"] = None
    return result


def question(discipline: str, *, answer: bool = True, status: str = "complete", missing: list[str] | None = None) -> dict:
    statement_text = {
        "science": "A block starts from rest on a frictionless ramp of height h = 2.0 m. Find its speed at the bottom.",
        "computer": "Complete the function `sorted_unique(xs)` without changing the input list.",
        "business": "Using the 2025 table, compute the gross margin percentage and state the currency.",
        "humanities": "Compare two historians' interpretations of the 1919 settlement.",
        "law": "Under the 2024 regulation, does the exception in Article 7(2) apply to the stated facts?",
        "language": "Lisez le passage et expliquez la différence entre « déjà » et « encore ».",
    }[discipline]
    answer_parts = [content("part_answer", "A worked source answer.", quote="A worked source answer.")] if answer else None
    return {
        "id": "qst_" + discipline,
        "material_id": "mat_a",
        "source_number": "1",
        "course_node_ids": ["nod_" + discipline],
        "statement_parts": [content("part_statement", statement_text)],
        "conditions": [content("part_condition", "All symbols have their usual meaning.", quote="All symbols have their usual meaning.")],
        "subquestions": [
            {
                "id": "sub_1",
                "label": "(a)",
                "statement_parts": [content("part_sub_1", "Show the intermediate step.", quote="Show the intermediate step.")],
            }
        ],
        "source_answer": answer_parts,
        "source_analysis": [content("part_analysis", "The source explanation is retained.", quote="The source explanation is retained.")] if answer else None,
        "source_refs": [source("mat_a", statement_text)],
        "extraction_status": status,
        "missing_parts": missing or [],
        "revision": "qrev_1",
    }


def concept(discipline: str) -> dict:
    alias = {
        "science": ("en", "free fall"),
        "computer": ("en", "stable sort"),
        "business": ("zh", "毛利率"),
        "humanities": ("en", "settlement"),
        "law": ("en", "Article 7(2)"),
        "language": ("fr", "déjà"),
    }[discipline]
    return {
        "id": "cpt_" + discipline,
        "display_name": {"science": "conservation of energy", "computer": "stable ordering", "business": "gross margin", "humanities": "post-war settlement", "law": "statutory exception", "language": "aspectual adverb"}[discipline],
        "kind": "concept",
        "aliases": [
            {
                "language": alias[0],
                "literal": alias[1],
                "origin": "source_explicit",
                "evidence": [source("mat_a", alias[1])],
                "review_state": "confirmed",
            }
        ],
        "course_node_ids": ["nod_" + discipline],
        "descriptions": [content("part_desc", "A source-grounded description.")],
        "evidence": [source("mat_a", alias[1])],
        "revision": "crev_1",
        "redirects": [],
    }


def relation(discipline: str) -> dict:
    return {
        "id": "rel_" + discipline,
        "predicate": "exercises",
        "from": {"kind": "question", "id": "qst_" + discipline},
        "to": {"kind": "concept", "id": "cpt_" + discipline},
        "source_refs": [source("mat_a", "A worked source answer.")],
        "origin": "source_explicit",
        "review_state": "confirmed",
        "validity": "current",
        "revision": "rrev_1",
    }


def quality() -> dict:
    return {
        "unit_id": "page_1",
        "locator": {"kind": "page", "page": 1},
        "processing": "processed",
        "risk": "pass",
        "review_state": "unreviewed",
        "validity": "current",
        "rule_version": "rules_1",
        "issues": [],
        "coverage": {"numerator": 1, "denominator": 1},
    }


def generation() -> dict:
    return {
        "generation_id": "gen_1",
        "subject_revision": "subrev_1",
        "effective_text_manifest": {"mat_a": "txt_r1"},
        "index_signature": "sig_1",
        "eligible_units": ["page_1"],
        "omitted_units": [],
        "artifact_refs": [{"name": "index.json", "sha256": SHA_B, "size_bytes": 10}],
        "created_at": "2026-11-04T00:00:00Z",
    }


def budget() -> dict:
    return {
        "max_wire_calls": 2,
        "max_input_tokens": 1000,
        "max_output_tokens": 200,
        "max_single_output": 100,
        "max_concurrency": 1,
        "deadline_at": "2026-11-04T01:00:00Z",
    }


def pipeline() -> dict:
    return {
        "run_id": "run_1",
        "material_ids": ["mat_a"],
        "stages": [
            {"stage": "document_parse", "status": "completed", "reason": None, "started_at": "2026-11-04T00:00:00Z", "finished_at": "2026-11-04T00:01:00Z"},
            {"stage": "quality", "status": "completed", "reason": None, "started_at": None, "finished_at": None},
            {"stage": "publish", "status": "awaiting_review", "reason": "quality warning", "started_at": None, "finished_at": None},
        ],
        "snapshot": {"text_revisions": {"mat_a": "txt_r1"}, "generation_id": None},
        "policy": {"auto_publish": False, "auto_extract": False, "policy_revision": "pol_1"},
        "budget": budget(),
        "status": "awaiting_review",
        "child_job_refs": [{"stage": "document_parse", "job_id": "job_1", "kind": "document_parse"}],
        "checkpoint": {"completed_steps": ["document_parse", "quality"], "failed_steps": [], "last_step": "publish", "updated_at": "2026-11-04T00:01:00Z"},
    }


def query_result() -> dict:
    return {
        "generation_id": "gen_1",
        "intent": "question",
        "results": [
            {
                "result_id": "res_1",
                "entity_ref": {"kind": "question", "id": "qst_science"},
                "content_parts": [content("part_result", "A block starts from rest.")],
                "citations": [source("mat_a", "A block starts from rest.")],
                "completeness": "complete",
                "source_revision": "txt_r1",
                "quality": {"risk": "pass", "review_state": "accepted", "validity": "current", "coverage": {"numerator": 1, "denominator": 1}},
                "matched_by": ["exact", "keyword"],
            }
        ],
        "coverage": {"numerator": 1, "denominator": 1},
        "degraded_reasons": [],
        "usage": {"wire_calls": 1, "input_tokens": None, "output_tokens": None, "reused_units": 0},
    }


def command() -> dict:
    return {
        "schema_version": 1,
        "request_id": REQ,
        "expected_revision": "subrev_1",
        "action": "organize",
        "payload": {"course_node_ids": ["nod_science"]},
    }


def test_six_disciplines_round_trip_without_information_loss():
    for discipline in DISCIPLINES:
        first = validate_question(question(discipline))
        serialized = canonical_json(first)
        second = validate_question(json.loads(serialized))
        assert canonical_json(second) == serialized
        assert first["id"] == "qst_" + discipline
        assert canonical_json(validate_concept(concept(discipline))) == canonical_json(
            validate_concept(json.loads(canonical_json(concept(discipline))))
        )
        assert validate_relation(relation(discipline))["predicate"] == "exercises"


def test_names_and_languages_do_not_participate_in_identity():
    left = concept("science")
    right = json.loads(json.dumps(left))
    right["display_name"] = "完全不同的显示名称"
    right["aliases"][0]["language"] = "zh"
    right["aliases"][0]["literal"] = "自由落体"
    # Evidence is still a real source quote; identity is the opaque id.
    left_valid = validate_concept(left)
    right_valid = validate_concept(right)
    assert left_valid["id"] == right_valid["id"] == "cpt_science"
    assert left_valid["display_name"] != right_valid["display_name"]


def test_math_code_discussion_and_no_answer_questions_are_all_expressible():
    math = question("science")
    math["statement_parts"][0]["kind"] = "math"
    math["statement_parts"][0]["text"] = r"v=\sqrt{2gh}"
    validate_question(math)

    code = question("computer")
    code["statement_parts"][0]["kind"] = "code"
    code["statement_parts"][0]["text"] = "def sorted_unique(xs):\n    return sorted(set(xs))\n"
    validate_question(code)

    discussion = question("humanities")
    discussion["source_answer"] = [content("part_discussion", "Two defensible readings exist.")]
    validate_question(discussion)

    no_answer = question("humanities", answer=False)
    no_answer["source_number"] = None
    validated = validate_question(no_answer)
    assert validated["source_answer"] is None
    assert validated["extraction_status"] == "complete"


def test_image_source_can_omit_quote_but_needs_asset_hash_and_real_locator():
    part = content("part_figure", "", kind="image")
    validated = validate_content_part(part)
    assert validated["source_refs"][0]["quote"] is None
    broken = json.loads(json.dumps(part))
    del broken["source_refs"][0]["asset_hash"]
    with pytest.raises(ContractViolation) as caught:
        validate_content_part(broken)
    assert caught.value.code == ContractCode.INVALID_INPUT


def test_invalid_ranges_and_offsets_are_rejected():
    with pytest.raises(ContractViolation) as page:
        validate_source_ref(source("mat_a", "x", locator={"kind": "page", "page": 0}))
    assert page.value.code == ContractCode.INVALID_RANGE

    with pytest.raises(ContractViolation):
        validate_source_ref(source("mat_a", "x", locator={"kind": "time_range", "start_ms": 10, "end_ms": 10}))
    with pytest.raises(ContractViolation):
        validate_source_ref(
            source(
                "mat_a",
                "x",
                locator={"kind": "image_region", "image_id": "img", "x": 0.8, "y": 0, "width": 0.3, "height": 0.2},
            )
        )
    # Unicode code points are valid; emoji count as one code point and ranges
    # are never interpreted as bytes or UTF-16 units.
    valid = source("mat_a", "😀x", locator={"kind": "text_range", "start": 0, "end": 2})
    assert validate_source_ref(valid)["locator"]["end"] == 2


def test_unknown_schema_unknown_fields_and_forged_identity_are_rejected():
    with pytest.raises(ContractViolation) as schema:
        from deeptutor.subjects.learning.contracts import validate_contract

        validate_contract("not_a_contract", {})
    assert schema.value.code == ContractCode.UNKNOWN_SCHEMA

    forged = quality()
    forged["surprise"] = 1
    with pytest.raises(ContractViolation) as unknown:
        validate_unit_quality(forged)
    assert unknown.value.code == ContractCode.UNKNOWN_FIELD

    with pytest.raises(ContractViolation) as identity:
        validate_identity(
            {"owner_scope": "user_a", "subject_id": "subject-b", "entity_id": "qst_1"},
            trusted_owner_scope="user_a",
            route_subject_id="subject-a",
        )
    assert identity.value.code == ContractCode.CROSS_SUBJECT
    with pytest.raises(ContractViolation) as owner:
        validate_identity(
            {"owner_scope": "user_b", "subject_id": "subject-a", "entity_id": "qst_1"},
            trusted_owner_scope="user_a",
            route_subject_id="subject-a",
        )
    assert owner.value.code == ContractCode.IDENTITY_MISMATCH


def test_quote_must_match_current_source_block():
    assert validate_source_ref(source("mat_a", "abc"), content_text="xxabcxx")["quote"] == "abc"
    with pytest.raises(ContractViolation) as caught:
        validate_source_ref(source("mat_a", "abc"), content_text="ab")
    assert caught.value.code == ContractCode.QUOTE_MISMATCH


def test_relation_endpoints_cross_subject_and_cycles_are_rejected():
    with pytest.raises(ContractViolation) as cross:
        validate_relation(
            relation("science"),
            entity_subjects={"question:qst_science": "subject-a", "concept:cpt_science": "subject-b"},
        )
    assert cross.value.code == ContractCode.CROSS_SUBJECT

    bad = relation("science")
    bad["predicate"] = "requires"
    bad["from"] = {"kind": "question", "id": "qst_science"}
    with pytest.raises(ContractViolation) as pair:
        validate_relation(bad)
    assert pair.value.code == ContractCode.INVALID_RELATION_PAIR

    def requires(rid: str, frm: str, to: str) -> dict:
        row = relation("science")
        row.update(
            {
                "id": rid,
                "predicate": "requires",
                "from": {"kind": "concept", "id": frm},
                "to": {"kind": "concept", "id": to},
            }
        )
        return row

    with pytest.raises(ContractViolation) as cycle:
        validate_relation_graph([requires("rel_a", "cpt_a", "cpt_b"), requires("rel_b", "cpt_b", "cpt_a")])
    assert cycle.value.code == ContractCode.RELATION_CYCLE


def test_question_and_quality_cannot_claim_false_completeness():
    incomplete = question("science", status="incomplete")
    with pytest.raises(ContractViolation) as caught:
        validate_question(incomplete)
    assert caught.value.code == ContractCode.INCOMPLETE_CANNOT_BE_COMPLETE

    complete = question("science")
    complete["missing_parts"] = ["page 2"]
    with pytest.raises(ContractViolation):
        validate_question(complete)

    assert is_fact_eligible(quality()) is True
    warning = quality()
    warning["risk"] = "warning"
    assert is_fact_eligible(warning) is False
    warning["review_state"] = "accepted"
    assert is_fact_eligible(warning) is True
    stale = quality()
    stale["validity"] = "stale"
    assert is_fact_eligible(stale) is False


def test_course_tree_depth_and_cycles_are_bounded():
    nodes = [
        {"id": "nod_a", "parent_id": None, "title": "A", "order": 0, "node_kind": "unit", "revision": "r1"},
        {"id": "nod_b", "parent_id": "nod_a", "title": "B", "order": 0, "node_kind": "chapter", "revision": "r1"},
    ]
    assert len(validate_course_tree(nodes)) == 2
    cyclic = [
        {"id": "nod_a", "parent_id": "nod_b", "title": "A", "order": 0, "node_kind": "unit", "revision": "r1"},
        {"id": "nod_b", "parent_id": "nod_a", "title": "B", "order": 0, "node_kind": "chapter", "revision": "r1"},
    ]
    with pytest.raises(ContractViolation) as cycle:
        validate_course_tree(cyclic)
    assert cycle.value.code == ContractCode.RELATION_CYCLE


def test_generation_pipeline_query_and_metadata_contracts_validate():
    assert validate_generation(generation())["generation_id"] == "gen_1"
    assert validate_pipeline_run(pipeline())["status"] == "awaiting_review"
    assert validate_subject_query({"query": "free fall", "filters": {}, "limit": 20})["limit"] == 20
    with pytest.raises(ContractViolation):
        validate_subject_query({"query": "x", "filters": {}, "limit": 21})
    assert validate_query_result(query_result())["results"][0]["entity_ref"]["kind"] == "question"
    bad_coverage = query_result()
    bad_coverage["coverage"] = {"numerator": None, "denominator": 1}
    with pytest.raises(ContractViolation):
        validate_query_result(bad_coverage)
    binding = {
        "id": "bnd_1",
        "material_id": "mat_a",
        "course_node_id": "nod_a",
        "source_scope": {"kind": "range", "locator": {"kind": "page", "page": 2}},
        "source_revision": "txt_r1",
        "validity": "current",
    }
    assert validate_material_binding(binding)["source_scope"]["kind"] == "range"
    meta = {
        "material_id": "mat_a",
        "role": "primary",
        "role_source": "explicit",
        "note": "",
        "bindings": [binding],
        "revision": "mrev_1",
    }
    assert validate_material_learning_meta(meta)["role"] == "primary"


def test_parse_signature_rerank_and_migration_contracts_are_bounded():
    plan = {
        "source_signature": {"sha256": SHA_A, "size_bytes": 10, "mime_type": "application/pdf", "suffix": ".pdf"},
        "content_probe": {"text_layer": "none", "image_units": 2, "sampled_units": 2, "ocr_needed": True},
        "selected_engine": "configured_ocr",
        "capability_snapshot": {"parser": "pdf", "ocr": "local_ocr", "vlm": None, "policy_revision": "pol_1"},
        "fallback_policy": "blocked_configuration",
        "estimated_units": 2,
        "policy_revision": "pol_1",
    }
    assert validate_parse_plan(plan)["content_probe"]["ocr_needed"] is True
    signature = {
        "algorithm_version": "v1",
        "owner_scope": "user_a",
        "subject_id": "science",
        "source_sha256": SHA_A,
        "text_revision": "txt_r1",
        "block_hashes": [SHA_B],
        "parser_version": "pdf_1",
        "chunker_version": "chunk_1",
        "embedding_signature": "emb_1",
        "model_signature": None,
    }
    validated_signature = validate_work_signature(signature)
    assert "note" not in validated_signature
    signature["note"] = "renaming must not invalidate"
    with pytest.raises(ContractViolation) as unknown:
        validate_work_signature(signature)
    assert unknown.value.code == ContractCode.UNKNOWN_FIELD

    request = {
        "protocol": "jina_v1",
        "profile_id": "prof_1",
        "model_id": "rerank-fixture",
        "query": "quantum",
        "candidates": [
            {"candidate_id": "c1", "text": "one", "estimated_tokens": 3},
            {"candidate_id": "c2", "text": "two", "estimated_tokens": 4},
        ],
        "top_n": 2,
        "timeout_ms": 10000,
        "max_retries": 0,
    }
    assert validate_rerank_request(request)["top_n"] == 2
    result = {"status": "ok", "items": [{"candidate_id": "c2", "score": 0.9}, {"candidate_id": "c1", "score": 0.1}], "degraded_reasons": [], "allow_subset": False}
    assert validate_rerank_result(result, request=request)["items"][0]["candidate_id"] == "c2"
    replaced = json.loads(json.dumps(result))
    replaced["items"][0]["text"] = "supplier replacement"
    with pytest.raises(ContractViolation):
        validate_rerank_result(replaced, request=request)
    with pytest.raises(ContractViolation):
        validate_rerank_result({"status": "ok", "items": [{"candidate_id": "c9", "score": 1}], "degraded_reasons": [], "allow_subset": True}, request=request)

    preview = {
        "schema_version": 1,
        "source_versions": {"materials": "legacy_1"},
        "counts": {"materials": 2, "concepts": 3},
        "unmapped_items": ["kp_unknown"],
        "required_bytes": 100,
        "available_bytes": 200,
        "backup_required": True,
        "rollback_supported": True,
    }
    assert validate_migration_preview(preview)["counts"]["concepts"] == 3
    preview["required_bytes"] = 300
    with pytest.raises(ContractViolation):
        validate_migration_preview(preview)


def test_command_envelope_requires_uuid_revision_and_no_identity_in_body():
    assert validate_command_envelope(command())["action"] in COMMAND_ACTIONS
    for field, value in (("request_id", "not-a-uuid"), ("expected_revision", ""), ("schema_version", 2)):
        broken = command()
        broken[field] = value
        with pytest.raises(ContractViolation):
            validate_command_envelope(broken)
    body_identity = command()
    body_identity["subject_id"] = "subject-b"
    with pytest.raises(ContractViolation) as caught:
        validate_command_envelope(body_identity)
    assert caught.value.code == ContractCode.UNKNOWN_FIELD
    payload_identity = command()
    payload_identity["payload"] = {"subject_id": "subject-b"}
    with pytest.raises(ContractViolation) as payload_caught:
        validate_command_envelope(payload_identity)
    assert payload_caught.value.code == ContractCode.IDENTITY_MISMATCH


def test_read_query_envelope_is_subject_free_and_route_scoped():
    envelope = {"schema_version": 1, "query": {"query": "example", "filters": {}}}
    assert validate_read_query_envelope(envelope)["query"]["limit"] == 10
    envelope["query"]["subject_id"] = "subject-b"
    with pytest.raises(ContractViolation) as caught:
        validate_read_query_envelope(envelope)
    assert caught.value.code == ContractCode.IDENTITY_MISMATCH


def test_api_route_table_is_frozen_and_query_is_read_only():
    assert API_ROUTES["query"] == {"method": "POST", "path": "/api/v1/subjects/{subject_id}/learning/query"}
    assert API_ROUTES["pipeline_run"]["path"].endswith("/pipelines/{run_id}")
    assert set(API_ROUTES) == {
        "overview",
        "course",
        "concepts",
        "questions",
        "relations",
        "pipeline_run",
        "pipeline_runs",
        "query",
        "budget_settings",
        "course_commands",
        "concept_commands",
        "relation_review",
    }


def test_import_has_no_file_or_network_side_effects(tmp_path: Path):
    home = tmp_path / "empty-home"
    home.mkdir()
    env = {
        "DEEPTUTOR_HOME": str(home),
        "PYTHONDONTWRITEBYTECODE": "1",
        "PYTHONPATH": str(Path(__file__).resolve().parents[2]),
        "HOME": str(tmp_path / "home"),
    }
    completed = subprocess.run(
        [sys.executable, "-c", "import deeptutor.subjects.learning.contracts as c; assert c.SCHEMA_VERSION == 1"],
        cwd=tmp_path,
        env=env,
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert completed.returncode == 0, completed.stderr
    assert list(home.iterdir()) == []


def _all_samples() -> dict[str, dict]:
    full_question = question("science")
    return {
        "source_ref": source("mat_a", "A block starts from rest."),
        "content_part": content("part_statement", "A block starts from rest."),
        "unit_quality": quality(),
        "course_node": validate_course_node(
            {"id": "nod_a", "parent_id": None, "title": "Mechanics", "order": 0, "node_kind": "unit", "revision": "r1"}
        ),
        "material_binding": validate_material_binding(
            {
                "id": "bnd_1",
                "material_id": "mat_a",
                "course_node_id": "nod_a",
                "source_scope": {"kind": "whole"},
                "source_revision": "txt_r1",
                "validity": "current",
            }
        ),
        "material_learning_meta": {
            "material_id": "mat_a",
            "role": "primary",
            "role_source": "explicit",
            "note": "",
            "bindings": [],
            "revision": "mrev_1",
        },
        "concept": concept("science"),
        "question": full_question,
        "relation": relation("science"),
        "generation": generation(),
        "pipeline_run": pipeline(),
        "subject_query": {"query": "block", "filters": {}, "mode": "factual", "limit": 10, "cursor": None},
        "query_result": query_result(),
        "query_page": {
            "schema_version": 1,
            "query_result": {
                **query_result(),
                "usage": {**query_result()["usage"], "wire_calls": None},
            },
            "total": 1,
            "next_cursor": None,
            "rerank": {
                "status": "degraded",
                "calls": 1,
                "input_tokens": None,
                "output_tokens": None,
                "usage_source": "unavailable",
                "protocol": "jina_v1",
                "profile_id": "prof_1",
                "model_id": "rerank-fixture",
                "elapsed_ms": 12,
                "allow_subset": False,
            },
        },
        "command": command(),
        "read_query": {"schema_version": 1, "query": {"query": "block", "filters": {}, "mode": "factual", "limit": 10, "cursor": None}},
        "usage_record": {
            "attempt_id": "att_1",
            "provider_profile_id": "prof_1",
            "model_id": "fixture",
            "status": "succeeded",
            "reserved_input_tokens": 10,
            "reserved_output_tokens": 5,
            "actual_input_tokens": 8,
            "actual_output_tokens": None,
            "actual_reasoning_tokens": None,
            "usage_source": "provider_reported",
            "units": 0,
            "cache_reused": False,
            "diagnostic_code": None,
        },
        "budget": budget(),
        "budget_settings": {
            "schema_version": 1,
            "revision": "bset_default",
            "learning_index": {
                "version": 2, "mode": "limited", "max_wire_calls": 128,
                "max_input_tokens": 8_000_000, "max_output_tokens": 524_288,
                "max_single_output": 4096, "max_concurrency": 2, "deadline_seconds": 86_400,
            },
            "retrieval_index": {
                "version": 2, "mode": "limited", "max_wire_calls": 256,
                "max_input_tokens": 16_000_000, "max_output_tokens": 1_048_576,
                "max_single_output": 16_384, "max_concurrency": 1, "deadline_seconds": 86_400,
            },
            "updated_at": None,
            "revision_basis": "d" * 32,
        },
        "parse_plan": {
            "source_signature": {"sha256": SHA_A, "size_bytes": 10, "mime_type": "application/pdf", "suffix": ".pdf"},
            "content_probe": {"text_layer": "none", "image_units": 2, "sampled_units": 2, "ocr_needed": True},
            "selected_engine": "configured_ocr",
            "capability_snapshot": {"parser": "pdf", "ocr": "local_ocr", "vlm": None, "policy_revision": "pol_1"},
            "fallback_policy": "blocked_configuration",
            "estimated_units": 2,
            "policy_revision": "pol_1",
        },
        "work_signature": {
            "algorithm_version": "v1",
            "owner_scope": "user_a",
            "subject_id": "science",
            "source_sha256": SHA_A,
            "text_revision": "txt_r1",
            "block_hashes": [SHA_B],
            "parser_version": "pdf_1",
            "chunker_version": "chunk_1",
            "embedding_signature": "emb_1",
            "model_signature": None,
        },
        "rerank_request": {
            "protocol": "jina_v1",
            "profile_id": "prof_1",
            "model_id": "rerank-fixture",
            "query": "quantum",
            "candidates": [
                {"candidate_id": "c1", "text": "one", "estimated_tokens": 3},
                {"candidate_id": "c2", "text": "two", "estimated_tokens": 4},
            ],
            "top_n": 2,
            "timeout_ms": 10000,
            "max_retries": 0,
        },
        "rerank_result": {
            "status": "ok",
            "items": [{"candidate_id": "c2", "score": 0.9}, {"candidate_id": "c1", "score": 0.1}],
            "degraded_reasons": [],
            "allow_subset": False,
        },
        "rerank_diagnostics": {
            "status": "degraded",
            "calls": 1,
            "input_tokens": None,
            "output_tokens": None,
            "usage_source": "unavailable",
            "protocol": "jina_v1",
            "profile_id": "prof_1",
            "model_id": "rerank-fixture",
            "elapsed_ms": 12,
            "allow_subset": False,
        },
        "migration_preview": {
            "schema_version": 1,
            "source_versions": {"materials": "legacy_1"},
            "counts": {"materials": 2, "concepts": 3},
            "unmapped_items": ["kp_unknown"],
            "required_bytes": 100,
            "available_bytes": 200,
            "backup_required": True,
            "rollback_supported": True,
        },
    }


def test_frontend_sample_manifest_when_requested(tmp_path: Path):
    """Emit canonical payloads for the TypeScript parity test when asked.

    Normal test runs do not write anything.  The evidence command sets
    ``SL01_EVIDENCE_DIR`` and both suites then consume exactly the same bytes.
    """
    target = os.environ.get("SL01_EVIDENCE_DIR")
    if not target:
        pytest.skip("cross-language manifest is emitted only for the evidence run")
    output = Path(target) / "contract-samples.json"
    output.parent.mkdir(parents=True, exist_ok=True)
    samples = {}
    for name, payload in _all_samples().items():
        validated = SCHEMA_REGISTRY[name](payload)
        samples[name] = validated
    output.write_text(canonical_json(samples), encoding="utf-8")
    assert json.loads(output.read_text(encoding="utf-8"))["question"]["id"] == "qst_science"
