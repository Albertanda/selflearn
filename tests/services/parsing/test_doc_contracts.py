"""DOC-R1 D1-01: strict recognition contracts and legacy IR compatibility."""

from __future__ import annotations

from copy import deepcopy
import json
from pathlib import Path

import jsonschema
import pytest

from deeptutor.services.parsing import recognition_contracts as contracts
from deeptutor.services.parsing.types import ParsedDocument

ROOT = Path(__file__).resolve().parents[3]
PLAN = ROOT / "plans" / "document-recognition-r1"
SCHEMAS = json.loads((PLAN / "schemas.json").read_text(encoding="utf-8"))
EXAMPLES = json.loads((PLAN / "examples.json").read_text(encoding="utf-8"))

def _schema_for(name: str) -> dict:
    return {
        "$schema": SCHEMAS["$schema"],
        "$ref": f"#/$defs/{name}",
        "$defs": SCHEMAS["$defs"],
    }


@pytest.mark.parametrize(
    ("name", "validator"),
    [
        ("EngineRequest", contracts.validate_engine_request),
        ("QualityIssue", contracts.validate_quality_issue),
        ("RecognitionBlock", contracts.validate_recognition_block),
        ("ParseRevision", contracts.validate_parse_revision),
        ("DocumentState", contracts.validate_document_state),
    ],
)
def test_plan_examples_validate_against_both_schema_and_runtime(name, validator) -> None:
    jsonschema.validate(EXAMPLES[name], _schema_for(name))
    assert validator(EXAMPLES[name]) == EXAMPLES[name]


def test_artifact_digest_is_recomputed_and_tampering_is_rejected() -> None:
    document = deepcopy(EXAMPLES["ParseRevision"])
    assert contracts.artifact_digest(document) == document["artifact_sha256"]

    document["blocks"][0]["text"] = "$u_t+u u_x-a u_{xx}=0$"
    with pytest.raises(contracts.RecognitionContractError, match="artifact_sha256"):
        contracts.validate_parse_revision(document)


def test_contract_rejects_bool_pages_nan_bad_bbox_and_unknown_fields() -> None:
    block = deepcopy(EXAMPLES["RecognitionBlock"])
    block["page"] = True
    with pytest.raises(contracts.RecognitionContractError):
        contracts.validate_recognition_block(block)

    block = deepcopy(EXAMPLES["RecognitionBlock"])
    block["bbox"] = [0, 0, float("nan"), 1]
    with pytest.raises(contracts.RecognitionContractError):
        contracts.validate_recognition_block(block)

    block = deepcopy(EXAMPLES["RecognitionBlock"])
    block["bbox"] = [0.2, 0.2, 0.1, 0.9]
    with pytest.raises(contracts.RecognitionContractError, match="bbox"):
        contracts.validate_recognition_block(block)

    block = deepcopy(EXAMPLES["RecognitionBlock"])
    block["absolute_path"] = "/home/albert/private/source.pdf"
    with pytest.raises(contracts.RecognitionContractError):
        contracts.validate_recognition_block(block)


def test_engine_request_rejects_credentials_and_unknown_knobs() -> None:
    request = deepcopy(EXAMPLES["EngineRequest"])
    request["api_token"] = "secret-token"
    with pytest.raises(contracts.RecognitionContractError):
        contracts.validate_engine_request(request)

    request = deepcopy(EXAMPLES["EngineRequest"])
    request["headers"] = {"Authorization": "Bearer secret"}
    with pytest.raises(contracts.RecognitionContractError):
        contracts.validate_engine_request(request)


def test_page_slide_mutual_exclusion_and_coverage_total_are_enforced() -> None:
    block = deepcopy(EXAMPLES["RecognitionBlock"])
    block["slide"] = 5
    with pytest.raises(contracts.RecognitionContractError):
        contracts.validate_recognition_block(block)

    document = deepcopy(EXAMPLES["ParseRevision"])
    document["coverage"]["total"] = 72
    # Recompute the outer digest so this test reaches the coverage invariant.
    document["artifact_sha256"] = contracts.artifact_digest(document)
    with pytest.raises(contracts.RecognitionContractError, match="coverage.total"):
        contracts.validate_parse_revision(document)


def test_duplicate_asset_and_block_ids_are_rejected() -> None:
    document = deepcopy(EXAMPLES["ParseRevision"])
    duplicate = deepcopy(document["blocks"][0])
    duplicate["order"] = 1
    document["blocks"].append(duplicate)
    document["artifact_sha256"] = contracts.artifact_digest(document)
    with pytest.raises(contracts.RecognitionContractError, match="block ids"):
        contracts.validate_parse_revision(document)


def test_empty_state_is_fixed_and_legacy_quality_projection_is_narrow() -> None:
    state = contracts.empty_document_state()
    assert state["revision"] == contracts.EMPTY_STATE_REVISION
    assert state["materials"] == {}
    assert contracts.validate_document_state(state) == state
    assert contracts.to_legacy_quality("pass") == "complete"
    assert contracts.to_legacy_quality("unknown") == "needs_review"
    assert contracts.to_legacy_quality("unreadable") == "unreadable"


def test_existing_parsed_document_constructors_keep_working() -> None:
    legacy = ParsedDocument(
        "# title",
        [{"type": "text", "text": "body"}],
        None,
        "0123456789abcdef",
        "sig",
        "text_only",
        Path("/tmp/work"),
    )
    assert legacy.markdown == "# title"
    assert legacy.has_structure is True
    assert legacy.recognition is None

    keyword = ParsedDocument(markdown="plain")
    assert keyword.blocks is None
    assert keyword.workdir is None

    recognized = ParsedDocument(
        markdown="", recognition={"status": "ready", "blocks": []}
    )
    assert recognized.recognition == {"status": "ready", "blocks": []}
