"""DQ-04-01 frozen cross-type benchmark; labels are applied only after product rules."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

from deeptutor.subjects import document_fidelity
from deeptutor.subjects import document_candidate_quality as candidate_quality
from deeptutor.subjects import document_quality_contracts as contracts

FIXTURE = Path(__file__).resolve().parents[1] / "fixtures/document_quality"
CASES = FIXTURE / "dq04-v2/inputs.json"
MANIFEST = FIXTURE / "dq04-v2/manifest.json"
LABELS = FIXTURE / "dq04-v2/labels.json"


def _load():
    return json.loads(CASES.read_text(encoding="utf-8"))


def _source_ref(case: dict) -> dict:
    return {"material_id": f"mat_{case['source_group']}", "source_sha256": case["source_image_sha256"],
            "material_revision": "matrev_dq04", "unit_kind": "page", "unit_id": "page:1",
            "physical_number": 1}


def _inventory(case: dict, ref: dict) -> dict:
    regions = []
    for index, row in enumerate(case["inventory"].get("regions") or []):
        regions.append(contracts.region({
            "source_ref": ref, "kind": row.get("kind", "body"), "required": row.get("required"),
            "order": row.get("order", index), "bbox": row.get("bbox"),
            "coordinate_space": "page_normalized", "evidence_kind": row.get("evidence_kind", "source_structure"),
            "region_status": row.get("region_status", "located"),
        }))
    return contracts.inventory({"source_ref": ref, "scope_state": case["inventory"].get("scope_state", "complete"),
                                "regions": regions, "parser_revision": "dq04", "text_revision": "dq04",
                                "region_texts": {reg["region_id"]: row.get("text", "")
                                                 for reg, row in zip(regions, case["inventory"].get("regions") or [])}},
                               allow_internal=True)


def predict(case: dict) -> dict:
    """Product-only input: source identity, inventory and candidate; no labels."""

    ref = _source_ref(case)
    inv = _inventory(case, ref)
    assessment = candidate_quality.assess(candidate_id=f"c_{case['id']}", text=case["candidate"],
                                          inventory=inv, source_refs=[ref])
    source_text = "\n".join(r["text"] for r in case["inventory"]["regions"])
    compared = document_fidelity.compare_transcript(case["candidate"], source_text, content_type=case["category"])
    return {
        "fidelity_issue_codes": [i["code"] for i in compared["issues"]], "id": case["id"], "split": case["split"], "category": case["category"],
        "coverage_state": assessment["coverage_state"], "complete": contracts.is_clear(assessment),
        "unknown": assessment["coverage_state"] in {"unknown", "unchecked"},
        "issue_codes": [issue["code"] for issue in assessment.get("issues") or []],
        "assessment": assessment, "calls": 0,
    }


def score(cases: list[dict]) -> dict:
    rows = []
    predictions = [predict(case) for case in cases]
    labels = json.loads(LABELS.read_text())
    for prediction in predictions:
        expected = labels[prediction["id"]]
        wrong_auto = bool(prediction["complete"] and (
            not expected["content_complete"] or expected.get("critical_symbol_error")
            or expected.get("wrong_auto_adopt")))
        false_block = bool((not prediction["complete"]) and expected["content_complete"]
                           and not expected.get("unknown"))
        rows.append({**prediction, "expected": expected, "wrong_auto": wrong_auto,
                     "false_block": false_block})
    splits = {}
    for split in ("development", "holdout"):
        rows_for_split = [row for row in rows if row["split"] == split]
        categories = {}
        for row in rows_for_split:
            cat = categories.setdefault(row["category"], {"n": 0, "complete": 0, "unknown": 0,
                "content_missing_detected": 0, "critical_symbol_error_detected": 0,
                "wrong_auto": 0, "false_block": 0, "calls": 0})
            cat["n"] += 1; cat["complete"] += int(row["complete"]); cat["unknown"] += int(row["unknown"])
            cat["content_missing_detected"] += int(not row["expected"]["content_complete"] and not row["expected"].get("unknown") and not row["expected"].get("critical_symbol_error") and not row["complete"])
            cat["critical_symbol_error_detected"] += int(row["expected"].get("critical_symbol_error")
                                                           and "critical_symbol_difference" in row["fidelity_issue_codes"])
            cat["wrong_auto"] += int(row["wrong_auto"]); cat["false_block"] += int(row["false_block"])
        for category, counts in categories.items():
            labels_in_group = [r["expected"] for r in rows_for_split if r["category"] == category]
            counts["known_correct_candidates"] = sum(e["content_complete"] and not e.get("unknown") for e in labels_in_group)
            counts["known_incorrect_candidates"] = sum(not e["content_complete"] and not e.get("unknown") for e in labels_in_group)
            counts["known_missing_body"] = sum(not e["content_complete"] and not e.get("unknown") and not e.get("critical_symbol_error") for e in labels_in_group)
            counts["known_critical_symbol_errors"] = sum(e.get("critical_symbol_error", False) for e in labels_in_group)
        splits[split] = {"n": len(rows_for_split), "categories": categories,
                         "wrong_auto": sum(row["wrong_auto"] for row in rows_for_split),
                         "false_block": sum(row["false_block"] for row in rows_for_split),
                         "unknown": sum(row["unknown"] for row in rows_for_split),
                         "calls": 0}
    return {"rows": rows, "splits": splits,
            "wrong_auto": sum(row["wrong_auto"] for row in rows),
            "false_block": sum(row["false_block"] for row in rows), "calls": 0}


def test_fixture_is_frozen_with_labels_and_media_separate():
    data = _load(); manifest = json.loads(MANIFEST.read_text(encoding="utf-8"))
    assert data["version"] == manifest["version"] == "dq04-benchmark-v2"
    assert manifest["cases_sha256"] == hashlib.sha256(CASES.read_bytes()).hexdigest()
    assert manifest["labels_sha256"] == hashlib.sha256(LABELS.read_bytes()).hexdigest()
    assert set(json.loads(LABELS.read_text())) == {c["id"] for c in data["cases"]}
    assert {key: len(value) for key, value in manifest["split"].items()} == {"development": 7, "holdout": 7}
    assert manifest["sources"]
    for name, row in manifest["sources"].items():
        path = FIXTURE / "dq04-v2" / name
        assert path.is_file()
        assert hashlib.sha256(path.read_bytes()).hexdigest() == row
    groups = {}
    for case in data["cases"]:
        assert "expected" not in case and case["inventory"] is not None
        assert (FIXTURE / case["source_image"]).is_file()
        assert hashlib.sha256((FIXTURE / case["source_image"]).read_bytes()).hexdigest() == case["source_image_sha256"]
        groups.setdefault(case["source_group"], set()).add(case["split"])
    assert all(len(splits) == 1 for splits in groups.values())
    assert {case["category"] for case in data["cases"]} >= {
        "body", "short_page", "math", "math_condition", "chemistry_unit", "table", "code",
        "scanned_unknown", "source_error", "fragment", "critical_symbol",
    }


def test_labels_are_not_inputs_and_swapping_labels_does_not_change_predictions():
    data = _load()
    for case in data["cases"]:
        prediction = predict(case)
        assert predict({**case, "expected": {"content_complete": not prediction["complete"]}}) == prediction
    assert set(json.loads(LABELS.read_text())) == {c["id"] for c in data["cases"]}


def test_known_negatives_have_zero_wrong_auto_and_legal_short_pages_pass():
    result = score(_load()["cases"])
    assert result["wrong_auto"] == 0, result
    assert result["false_block"] == 0, result
    assert result["splits"]["development"]["n"] > 0 and result["splits"]["holdout"]["n"] > 0
    for row in result["rows"]:
        if row["id"] in {"dev_short_legal", "holdout_short_legal"}:
            assert row["complete"] is True
        if row["id"] in {"holdout_fragment", "holdout_wrong_symbol"}:
            assert row["complete"] is False
        if row["id"] == "holdout_scanned":
            assert row["unknown"] is True
        if row["id"] == "holdout_source_error":
            assert row["complete"] is True


def test_benchmark_reports_all_outcome_channels_and_zero_cost():
    result = score(_load()["cases"])
    for split in ("development", "holdout"):
        for category in result["splits"][split]["categories"].values():
            assert set(category) >= {"n", "content_missing_detected", "critical_symbol_error_detected",
                                     "wrong_auto", "false_block", "unknown", "calls"}
    assert result["calls"] == 0


def test_wrong_symbol_is_detected_directly_and_scan_does_not_count_as_missing():
    result = score(_load()["cases"])
    categories = result["splits"]["holdout"]["categories"]
    assert categories["critical_symbol"]["critical_symbol_error_detected"] == 1
    assert categories["scanned_unknown"]["content_missing_detected"] == 0
    original = next(c for c in _load()["cases"] if c["id"] == "holdout_source_error")
    assert predict(original)["complete"]
    altered = predict({**original, "candidate": "2 H2O2 -> 2 H2O + O2"})
    assert not altered["complete"]
    assert "extra_text" in altered["fidelity_issue_codes"]
