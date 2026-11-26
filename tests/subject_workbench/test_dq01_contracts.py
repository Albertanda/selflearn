"""DQ-01-01/02: four-dimensional quality and inventory contracts."""

from __future__ import annotations

import copy
import hashlib
import json
from pathlib import Path

import pytest

from deeptutor.subjects import document_quality_contracts as contracts
from deeptutor.subjects.workbench_errors import WorkbenchError

FIXTURE = Path(__file__).resolve().parents[1] / "fixtures/document_quality/cases.json"


def _ref(mid="mat_" + "a" * 32, sha="b" * 64):
    return {"material_id": mid, "source_sha256": sha, "material_revision": "rev1",
            "unit_kind": "page", "unit_id": "u1", "physical_number": 1}


def _inventory(regions=(), scope="complete", ref=None):
    ref = ref or _ref()
    rows = []
    texts = {}
    for index, item in enumerate(regions):
        row = contracts.region({**item, "source_ref": ref, "order": item.get("order", index)},
                               source_ref_value=ref)
        rows.append(row)
        texts[row["region_id"]] = item.get("text", "")
    return contracts.inventory({"source_ref": ref, "scope_state": scope, "regions": rows,
                                "region_texts": texts, "parser_revision": "p1",
                                "text_revision": "t1"}, allow_internal=True)


def test_fixture_manifest_and_quality_contract_roundtrip():
    payload = json.loads(FIXTURE.read_text(encoding="utf-8"))
    assert payload["schema_version"] == 1
    for row in payload["cases"]:
        inv = _inventory(row["inventory"]["regions"], row["inventory"]["scope_state"])
        assert contracts.public_inventory(inv)["scope_state"] in contracts.SCOPE_STATES
        candidate = row["candidate"]
        assessment = contracts.assessment({
            "inventory_digest": contracts.digest("inv", inv),
            "candidate_digest": contracts.digest("cand", candidate),
            "coverage_state": row["expected"],
            "fidelity_state": "unchecked",
            "confirmation_state": "unconfirmed",
            "reviewed_scope": [r["region_id"] for r in inv["regions"]],
            "issues": [],
            "stale": False,
            "assessed_by": "rule",
        })
        assert assessment["coverage_state"] == row["expected"]
        assert assessment["assessed_by"] == "rule"
        assert assessment["confirmation_state"] == "unconfirmed"


def test_invalid_ids_bbox_spans_and_cross_source_are_rejected():
    ref = _ref()
    with pytest.raises(WorkbenchError):
        contracts.region({"source_ref": ref, "kind": "body", "required": True,
                          "bbox": [0.8, 0.1, 0.2, 0.4], "region_status": "located"})
    with pytest.raises(WorkbenchError):
        contracts.issue({"code": "missing_required_region",
                         "candidate_span": {"start": 8, "end": 2, "unit": "codepoint"}})
    other = _ref(mid="mat_" + "c" * 32)
    with pytest.raises(WorkbenchError):
        contracts.inventory({"source_ref": ref, "scope_state": "complete",
                             "regions": [{"source_ref": other, "kind": "body", "required": True,
                                          "bbox": [0.1, 0.1, 0.9, 0.9],
                                          "region_status": "located"}]})
    with pytest.raises(WorkbenchError):
        contracts.assessment({"inventory_digest": "", "candidate_digest": "",
                              "coverage_state": "covered"})


def test_legacy_missing_quality_is_unknown_and_never_covered():
    legacy = contracts.legacy_assessment()
    assert legacy["coverage_state"] == "unknown"
    assert legacy["fidelity_state"] == "unknown"
    assert legacy["assessed_by"] == "legacy_unknown"
    assert contracts.is_clear(legacy) is False
    summary = contracts.quality_summary([legacy])
    assert summary["quality_complete"] is False
    assert summary["quality_pending"] is True


def test_fixture_sha256_manifest_matches():
    digest = hashlib.sha256(FIXTURE.read_bytes()).hexdigest()
    assert digest == (FIXTURE.parent / "SHA256SUMS").read_text().split()[0]


def test_region_matches_and_candidate_quality_codepoint_spans():
    ref = _ref()
    region = contracts.region({"source_ref": ref, "kind": "body", "required": True,
                               "bbox": [0.1, 0.1, 0.9, 0.9], "region_status": "located"})
    match = contracts.region_match({"region_id": region["region_id"],
        "candidate_span": {"start": 0, "end": 4, "unit": "codepoint"},
        "match_kind": "direct", "mapping_evidence": ["exact block"]})
    cq = contracts.candidate_quality({"candidate_id": "fc_test",
        "candidate_text_sha256": "c" * 64, "region_matches": [match]}, raw_text="abcd")
    assert cq["region_matches"][0]["candidate_span"] == {"start": 0, "end": 4, "unit": "codepoint"}
    with pytest.raises(WorkbenchError):
        contracts.candidate_quality({"candidate_id": "fc_test",
            "candidate_text_sha256": "c" * 64, "region_matches": [match]}, raw_text="ab")
    with pytest.raises(WorkbenchError):
        contracts.region_match({"region_id": region["region_id"], "match_kind": "direct"})
