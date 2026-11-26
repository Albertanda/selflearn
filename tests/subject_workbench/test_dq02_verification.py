"""DQ-02-03: local verification of sourced model review records."""

from __future__ import annotations

import hashlib
import json

from deeptutor.subjects import document_fidelity as fidelity


CANDIDATE = {"candidate_id": "fc_test", "text": "alpha = 1 and beta = not 2"}
IMAGE = [{"region_id": "r_body", "crop_hash": "b" * 64, "full_image_hash": "c" * 64}]
INVENTORY = "d" * 64


def _payload(**overrides):
    base = {
        "review_id": "vr_test",
        "candidate_id": "fc_test",
        "candidate_text_sha256": hashlib.sha256(CANDIDATE["text"].encode()).hexdigest(),
        "inventory_digest": INVENTORY,
        "image_refs": [{"crop_hash": "b" * 64, "full_image_hash": "c" * 64}],
        "reviewed_regions": [{"region_id": "r_body"}],
        "coverage_result": "partial",
        "fidelity_result": "mismatch",
        "issues": [{"code": "critical_symbol_difference", "region_id": "r_body",
                    "candidate_span": {"start": 0, "end": 5, "unit": "codepoint"},
                    "quoted_text": "alpha", "observed_difference": "a/α ambiguity",
                    "certainty": "observed", "evidence_refs": ["pixels"]}],
    }
    base.update(overrides)
    return base


def test_valid_review_is_bound_to_candidate_span_image_and_inventory():
    record = fidelity.validate_verification(_payload(), candidate=CANDIDATE, image_evidence=IMAGE,
                                            inventory_digest=INVENTORY)
    assert record["status"] == "reviewed"
    assert record["machine_reviewed"] is True and record["user_confirmed"] is False
    assert record["candidate_text_sha256"] == hashlib.sha256(CANDIDATE["text"].encode()).hexdigest()
    assert record["issues"][0]["candidate_span"]["unit"] == "codepoint"


def test_always_pass_cannot_clear_known_gap():
    payload = _payload(coverage_result="complete", fidelity_result="match", issues=[])
    record = fidelity.validate_verification(payload, candidate=CANDIDATE, image_evidence=IMAGE,
                                            inventory_digest=INVENTORY, known_gap=True)
    assert record["status"] == "unresolved"
    assert "known_gap_cannot_be_cleared_by_review" in record["errors"]


def test_pass_without_image_region_evidence_is_unresolved():
    payload = _payload(coverage_result="complete", fidelity_result="match", issues=[],
                       image_refs=[], reviewed_regions=[])
    record = fidelity.validate_verification(payload, candidate=CANDIDATE, image_evidence=IMAGE,
                                            inventory_digest=INVENTORY)
    assert record["status"] == "unresolved"
    assert "image_refs_missing" in record["errors"]


def test_wrong_candidate_hash_or_id_is_unresolved():
    for field, value in [("candidate_id", "fc_wrong"),
                         ("candidate_text_sha256", "e" * 64),
                         ("inventory_digest", "f" * 64)]:
        record = fidelity.validate_verification(_payload(**{field: value}), candidate=CANDIDATE,
                                                image_evidence=IMAGE, inventory_digest=INVENTORY)
        assert record["status"] == "unresolved", field
        assert any("candidate" in error or "inventory" in error for error in record["errors"])


def test_wrong_or_old_image_reference_is_unresolved():
    payload = _payload(image_refs=[{"crop_hash": "9" * 64, "full_image_hash": "c" * 64}])
    record = fidelity.validate_verification(payload, candidate=CANDIDATE, image_evidence=IMAGE,
                                            inventory_digest=INVENTORY)
    assert record["status"] == "unresolved"
    assert "image_reference_invalid" in record["errors"]


def test_quote_span_mismatch_and_out_of_bounds_are_rejected():
    bad_quote = _payload()
    bad_quote["issues"][0]["quoted_text"] = "wrong"
    record = fidelity.validate_verification(bad_quote, candidate=CANDIDATE, image_evidence=IMAGE,
                                            inventory_digest=INVENTORY)
    assert record["status"] == "unresolved"
    assert "issue_quote_mismatch" in record["errors"]
    bad_span = _payload()
    bad_span["issues"][0]["candidate_span"] = {"start": 0, "end": 999, "unit": "codepoint"}
    record = fidelity.validate_verification(bad_span, candidate=CANDIDATE, image_evidence=IMAGE,
                                            inventory_digest=INVENTORY)
    assert record["status"] == "unresolved"
    assert "issue_span_invalid" in record["errors"]


def test_truncated_or_malformed_json_is_unresolved():
    for raw in ('{"review_id": "x", "candidate_id":', "not json"):
        record = fidelity.validate_verification(raw, candidate=CANDIDATE, image_evidence=IMAGE,
                                                 inventory_digest=INVENTORY)
        assert record["status"] == "unresolved"
        assert record["errors"]


def test_review_has_no_adopted_replacement_field():
    record = fidelity.validate_verification(_payload(), candidate=CANDIDATE, image_evidence=IMAGE,
                                            inventory_digest=INVENTORY)
    assert "corrected_text" not in record and "adopted_text" not in record
    assert "text" not in record
