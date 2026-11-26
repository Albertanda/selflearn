"""DQ-01-03: deterministic candidate coverage and shortfall goldens."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from deeptutor.subjects import document_candidate_quality as quality
from deeptutor.subjects import document_quality_contracts as contracts

FIXTURE = Path(__file__).resolve().parents[1] / "fixtures/document_quality/cases.json"


def _ref():
    return {"material_id": "mat_" + "a" * 32, "source_sha256": "b" * 64,
            "material_revision": "rev", "unit_kind": "page", "unit_id": "u1",
            "physical_number": 1}


def _inventory(case):
    ref = _ref()
    region_rows, texts = [], {}
    for row in case["inventory"]["regions"]:
        item = dict(row)
        text = item.pop("text", "")
        item["source_ref"] = ref
        validated = contracts.region(item, source_ref_value=ref)
        region_rows.append(validated)
        texts[validated["region_id"]] = text
    return contracts.inventory({
        "source_ref": ref, "scope_state": case["inventory"]["scope_state"],
        "regions": region_rows, "region_texts": texts, "parser_revision": "p",
        "text_revision": "t",
    }, allow_internal=True)


def test_frozen_cases_are_split_from_answer_labels():
    cases = json.loads(FIXTURE.read_text(encoding="utf-8"))["cases"]
    for case in cases:
        inv = _inventory(case)
        result = quality.assess(candidate_id="c", text=case["candidate"], inventory=inv,
                                source_refs=[inv["regions"][0]["source_ref"] if inv["regions"] else _ref()])
        assert result["coverage_state"] == case["expected"], case["id"]
        assert result["assessed_by"] == "rule"
        assert "issues" in result
        # The expected label is not an input to assess().
        assert "expected" not in result


def test_title_only_and_footer_only_never_cover_known_body():
    for case_id in ("title_only_missing_body", "footer_only_missing_body"):
        case = next(row for row in json.loads(FIXTURE.read_text())["cases"] if row["id"] == case_id)
        inv = _inventory(case)
        result = quality.assess(candidate_id="c", text=case["candidate"], inventory=inv,
                                source_refs=[inv["regions"][0]["source_ref"]])
        assert result["coverage_state"] == "definite_gap"
        assert any(issue["code"] == "missing_required_region" for issue in result["issues"])


def test_same_short_text_across_two_candidates_is_not_completeness():
    case = next(row for row in json.loads(FIXTURE.read_text())["cases"] if row["id"] == "title_only_missing_body")
    inv = _inventory(case)
    left, right = quality.assess_pair(
        left_id="left", left_text=case["candidate"], right_id="right",
        right_text=case["candidate"], inventory=inv,
        source_refs=[inv["regions"][0]["source_ref"]],
    )
    assert left["coverage_state"] == right["coverage_state"] == "definite_gap"


def test_long_text_does_not_override_unknown_inventory():
    case = next(row for row in json.loads(FIXTURE.read_text())["cases"] if row["id"] == "unknown_inventory")
    inv = _inventory(case)
    result = quality.assess(candidate_id="c", text="x" * 20_000, inventory=inv,
                            source_refs=[_ref()])
    assert result["coverage_state"] == "unknown"
    assert any(issue["code"] == "unknown_inventory" for issue in result["issues"])


def test_blank_page_can_be_complete_and_short_page_not_length_failed():
    cases = json.loads(FIXTURE.read_text())["cases"]
    blank = next(row for row in cases if row["id"] == "blank_page")
    short = next(row for row in cases if row["id"] == "short_definition_complete")
    for case in (blank, short):
        inv = _inventory(case)
        result = quality.assess(candidate_id="c", text=case["candidate"], inventory=inv,
                                source_refs=[_ref()])
        assert result["coverage_state"] == "covered"


def test_code_indentation_and_symbols_are_not_normalized_away():
    cases = json.loads(FIXTURE.read_text())["cases"]
    for case_id in ("code_indent_loss", "pure_formula_complete"):
        case = next(row for row in cases if row["id"] == case_id)
        inv = _inventory(case)
        result = quality.assess(candidate_id="c", text=case["candidate"], inventory=inv,
                                source_refs=[_ref()])
        assert result["coverage_state"] == case["expected"]


def test_model_acceptable_cannot_clear_known_gap():
    case = next(row for row in json.loads(FIXTURE.read_text())["cases"] if row["id"] == "title_only_missing_body")
    inv = _inventory(case)
    rule = quality.assess(candidate_id="c", text=case["candidate"], inventory=inv,
                          source_refs=[inv["regions"][0]["source_ref"]])
    model = dict(rule)
    model["coverage_state"] = "covered"
    model["assessed_by"] = "model"
    assert contracts.is_clear(model) is False
    assert contracts.quality_summary([model])["quality_complete"] is False
