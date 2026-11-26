"""F02-01/02: Budget V2, subject defaults and segmented ledger boundaries."""

from __future__ import annotations

import json
from pathlib import Path
import uuid

from fastapi import FastAPI
from fastapi.testclient import TestClient
import pytest

from deeptutor.api.routers import subject_learning, subject_workbench, subjects
from deeptutor.subjects import json_store
from deeptutor.subjects.learning import (
    budget_ledger,
    budget_settings,
    contracts,
    processing_policy,
)
from tests.phase1 import helpers


def _client():
    app = FastAPI()
    app.include_router(subjects.router, prefix="/api/v1/subjects")
    app.include_router(subject_workbench.router, prefix="/api/v1/subjects")
    app.include_router(subject_learning.router, prefix="/api/v1/subjects")
    return TestClient(app, raise_server_exceptions=False)


@pytest.fixture
def runtime(tmp_path: Path):
    with helpers.isolated_runtime(tmp_path) as root:
        yield root


@pytest.fixture
def subject(runtime: Path):
    return helpers.make_subject(runtime, "F02预算科目")


@pytest.fixture
def api(runtime: Path):
    with _client() as client:
        yield client


def _unlimited(**overrides):
    value = {
        "version": 2,
        "mode": "unlimited",
        "max_wire_calls": None,
        "max_input_tokens": None,
        "max_output_tokens": None,
        "max_single_output": 4096,
        "max_concurrency": 2,
        "deadline_at": None,
    }
    value.update(overrides)
    return value


def _limited(**overrides):
    value = {
        "version": 2,
        "mode": "limited",
        "max_wire_calls": 3,
        "max_input_tokens": 100_000,
        "max_output_tokens": 20_000,
        "max_single_output": 4096,
        "max_concurrency": 2,
        "deadline_at": None,
    }
    value.update(overrides)
    return value


def _settings_group(**overrides):
    value = {
        "version": 2,
        "mode": "limited",
        "max_wire_calls": 128,
        "max_input_tokens": 8_000_000,
        "max_output_tokens": 524_288,
        "max_single_output": 4096,
        "max_concurrency": 2,
        "deadline_seconds": 86_400,
    }
    value.update(overrides)
    return value


def test_budget_v2_accepts_limited_unlimited_and_legacy():
    legacy = contracts.validate_budget({
        "max_wire_calls": 2, "max_input_tokens": 10, "max_output_tokens": 10,
        "max_single_output": 10, "max_concurrency": 1, "deadline_at": None,
    })
    assert "version" not in legacy
    assert legacy["max_wire_calls"] == 2

    limited = contracts.validate_budget(_limited())
    assert limited["version"] == 2 and limited["mode"] == "limited"
    unlimited = contracts.validate_budget(_unlimited())
    assert unlimited["max_wire_calls"] is None
    assert unlimited["deadline_at"] is None

    for invalid in (
        _unlimited(max_wire_calls=0),
        _unlimited(max_wire_calls=False),
        _unlimited(max_single_output=0),
        _unlimited(max_concurrency=5),
        _limited(max_wire_calls=None),
        _limited(max_output_tokens=0),
        _limited(max_single_output=True),
    ):
        with pytest.raises(contracts.ContractViolation):
            contracts.validate_budget(invalid)


def test_normalize_v2_defaults_and_null_never_become_finite():
    normalized = budget_ledger.normalize_budget(None)
    assert normalized["version"] == 2
    assert normalized["mode"] == "limited"
    assert normalized["max_wire_calls"] == 128
    assert normalized["max_input_tokens"] == 8_000_000
    assert normalized["max_output_tokens"] == 524_288
    assert normalized["max_single_output"] == 4096
    assert normalized["max_concurrency"] == 2
    assert normalized["deadline_at"]

    unlimited = budget_ledger.normalize_budget(_unlimited())
    assert unlimited["max_wire_calls"] is None
    assert unlimited["max_input_tokens"] is None
    assert unlimited["max_output_tokens"] is None
    assert unlimited["deadline_at"] is None


def test_subject_budget_settings_get_is_read_only_and_put_is_typed(subject, api):
    path = budget_settings._path(subject.subject_id)
    assert not path.exists()
    first = api.get(f"/api/v1/subjects/{subject.subject_id}/learning/budget-settings")
    second = api.get(f"/api/v1/subjects/{subject.subject_id}/learning/budget-settings")
    assert first.status_code == second.status_code == 200
    assert first.json() == second.json()
    assert first.json()["revision"] == budget_settings.DEFAULT_REVISION
    assert first.json()["learning_index"]["max_wire_calls"] == 128
    assert first.json()["learning_index"]["max_input_tokens"] == 8_000_000
    assert first.json()["learning_index"]["max_output_tokens"] == 524_288
    assert first.json()["learning_index"]["max_concurrency"] == 2
    assert first.json()["learning_index"]["deadline_seconds"] == 86_400
    assert first.json()["retrieval_index"]["max_wire_calls"] == 256
    assert not path.exists(), "GET must not create settings"

    body = {
        "request_id": str(uuid.uuid4()),
        "expected_revision": budget_settings.DEFAULT_REVISION,
        "learning_index": _settings_group(mode="unlimited", max_wire_calls=None,
            max_input_tokens=None, max_output_tokens=None, deadline_seconds=None),
        "retrieval_index": _settings_group(
            max_wire_calls=300, max_input_tokens=20_000_000,
            max_output_tokens=2_000_000, max_single_output=16_384,
            max_concurrency=1, deadline_seconds=172_800,
        ),
    }
    saved = api.put(f"/api/v1/subjects/{subject.subject_id}/learning/budget-settings", json=body)
    assert saved.status_code == 200, saved.text
    payload = saved.json()
    assert payload["settings"]["learning_index"]["mode"] == "unlimited"
    assert payload["settings"]["learning_index"]["max_wire_calls"] is None
    assert payload["settings"]["retrieval_index"]["deadline_seconds"] == 172_800
    assert path.exists()

    replay = api.put(f"/api/v1/subjects/{subject.subject_id}/learning/budget-settings", json=body)
    assert replay.status_code == 200
    assert replay.json()["duplicate"] is True

    conflict = dict(body)
    conflict["learning_index"] = _settings_group()
    response = api.put(f"/api/v1/subjects/{subject.subject_id}/learning/budget-settings", json=conflict)
    assert response.status_code == 409

    stale = dict(body)
    stale["request_id"] = str(uuid.uuid4())
    stale["expected_revision"] = budget_settings.DEFAULT_REVISION
    stale["learning_index"] = _settings_group()
    response = api.put(f"/api/v1/subjects/{subject.subject_id}/learning/budget-settings", json=stale)
    assert response.status_code == 409

    policy_before = processing_policy.read_policy(subject.subject_id)
    assert policy_before["auto_extract"] is False
    assert budget_settings.read_settings(subject.subject_id)["learning_index"]["mode"] == "unlimited"
    assert processing_policy.read_policy(subject.subject_id)["auto_extract"] is False


def test_budget_settings_are_subject_isolated_and_relative(subject, runtime, api):
    other = helpers.make_subject(runtime, "F02预算科目B")
    body = {
        "request_id": str(uuid.uuid4()),
        "expected_revision": budget_settings.DEFAULT_REVISION,
        "learning_index": _settings_group(max_wire_calls=17, max_input_tokens=90_000, max_output_tokens=50_000),
    }
    response = api.put(f"/api/v1/subjects/{subject.subject_id}/learning/budget-settings", json=body)
    assert response.status_code == 200, response.text
    stored = budget_settings.read_settings(subject.subject_id)
    assert stored["learning_index"]["max_wire_calls"] == 17
    assert "deadline_at" not in stored["learning_index"]
    assert stored["learning_index"]["deadline_seconds"] == 86_400
    other_settings = budget_settings.read_settings(other.subject_id)
    assert other_settings["revision"] == budget_settings.DEFAULT_REVISION
    assert other_settings["learning_index"]["max_wire_calls"] == 128


def test_unlimited_ledger_survives_600_attempts_and_segment_recovery(subject):
    ledger = budget_ledger.BudgetLedger.open(
        subject.subject_id, "f02-unlimited", budget=_unlimited(max_concurrency=4)
    )
    for index in range(600):
        attempt_id = f"att_f02{index:013d}"
        row = ledger.reserve(
            input_tokens=1, output_tokens=1, model_id="fixture", attempt_id=attempt_id,
        )
        if index % 4 == 0:
            ledger.mark_sent(attempt_id)
            ledger.settle(attempt_id, usage={"actual_input_tokens": 1, "actual_output_tokens": 1,
                "actual_reasoning_tokens": None, "usage_source": "provider_reported"})
        elif index % 4 == 1:
            ledger.mark_sent(attempt_id)
            ledger.fail(attempt_id, diagnostic_code="fixture_failed")
        elif index % 4 == 2:
            ledger.release(attempt_id)
        else:
            ledger.mark_sent(attempt_id)
            ledger.settle(attempt_id, usage=None, status="failed")
    summary = ledger.summary()
    assert summary["attempt_count"] == 600
    assert summary["wire_calls"] == 450
    assert summary["reserved_input_tokens"] == 450
    assert summary["reserved_output_tokens"] == 450
    assert summary["remaining"]["wire_calls"] is None
    assert summary["remaining"]["input_tokens"] is None
    assert summary["remaining"]["output_tokens"] is None

    segments = sorted(ledger.path.parent.joinpath("f02-unlimited", "segments").glob("seg-*.json"))
    assert len(segments) == 5
    assert sum(len(json.loads(path.read_text(encoding="utf-8"))["attempts"]) for path in segments) == 600

    # Simulate a crash after a segment commit but before the head aggregate.
    head = json.loads(ledger.path.read_text(encoding="utf-8"))
    head["attempts"] = head["attempts"][:-1]
    json_store.atomic_write_object(ledger.path, head)
    recovered = ledger.summary()
    assert recovered["attempt_count"] == 600
    assert recovered["attempts"][-1]["attempt_id"] == "att_f02" + f"{599:013d}"


def test_unlimited_ledger_keeps_unknown_usage_and_cancel(subject):
    ledger = budget_ledger.BudgetLedger.open(subject.subject_id, "f02-unknown", budget=_unlimited())
    sent = ledger.reserve(input_tokens=5, output_tokens=5, model_id="fixture")
    ledger.mark_sent(sent["attempt_id"])
    cancelled = ledger.cancel_active(reason="cancelled")
    assert cancelled["status"] == "closed"
    assert cancelled["remaining"]["wire_calls"] is None
    assert cancelled["attempts"][0]["status"] == "unknown"
    assert cancelled["attempts"][0]["actual_input_tokens"] is None
    assert cancelled["attempts"][0]["usage_source"] == "unavailable"


def test_emit_f02_budget_samples_when_requested(subject):
    import os

    target = os.environ.get("SL01_EVIDENCE_DIR")
    if not target:
        pytest.skip("budget cross-language samples are emitted only for the evidence run")
    ledger = budget_ledger.BudgetLedger.open(subject.subject_id, "f02-samples", budget=_unlimited())
    row = ledger.reserve(input_tokens=10, output_tokens=5, model_id="fixture")
    ledger.mark_sent(row["attempt_id"])
    ledger.settle(row["attempt_id"], usage={
        "actual_input_tokens": 8, "actual_output_tokens": 5,
        "actual_reasoning_tokens": None, "usage_source": "provider_reported",
    })
    samples = {
        "legacy": contracts.validate_budget({
            "max_wire_calls": 2, "max_input_tokens": 1000, "max_output_tokens": 200,
            "max_single_output": 100, "max_concurrency": 1,
            "deadline_at": "2026-11-04T01:00:00Z",
        }),
        "limited": contracts.validate_budget(_limited()),
        "unlimited": contracts.validate_budget(_unlimited()),
        "summary": ledger.summary(),
        "settings": budget_settings.read_settings(subject.subject_id),
    }
    output = Path(target) / "budget-samples.json"
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(samples, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
