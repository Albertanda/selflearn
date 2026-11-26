"""Coordinator regressions for durable budget commits and task partitioning."""

from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import uuid

import pytest

from deeptutor.subjects import json_store
from deeptutor.subjects.learning import budget_ledger, budget_settings
from tests.subject_learning.test_f02_budget import (
    _settings_group,
    _unlimited,
)
from tests.subject_learning.test_f02_budget import (
    api as api,
)
from tests.subject_learning.test_f02_budget import (
    runtime as runtime,
)
from tests.subject_learning.test_f02_budget import (
    subject as subject,
)


def test_cancel_commit_recovers_when_head_write_fails(subject, monkeypatch):
    ledger = budget_ledger.BudgetLedger.open(
        subject.subject_id, "review-cancel", budget=_unlimited()
    )
    row = ledger.reserve(input_tokens=2, output_tokens=2, model_id="fixture")
    ledger.mark_sent(row["attempt_id"])
    save = budget_ledger._save

    def fail_head(path, payload):
        if payload["status"] == "closed":
            raise OSError("crash before head write")
        return save(path, payload)

    monkeypatch.setattr(budget_ledger, "_save", fail_head)
    with pytest.raises(OSError):
        ledger.cancel_active()
    monkeypatch.setattr(budget_ledger, "_save", save)
    recovered = ledger.summary()
    assert recovered["status"] == "closed"
    assert recovered["attempts"][0]["status"] == "unknown"
    with pytest.raises(budget_ledger.BudgetError):
        ledger.reserve(input_tokens=1, output_tokens=1, model_id="fixture")


def test_segment_mutation_keeps_head_bounded_and_old_segment_unchanged(subject, monkeypatch):
    ledger = budget_ledger.BudgetLedger.open(
        subject.subject_id, "review-segments", budget=_unlimited()
    )
    for i in range(130):
        row = ledger.reserve(input_tokens=1, output_tokens=1, model_id="fixture")
        ledger.release(row["attempt_id"])
    writes = []
    original = json_store.atomic_write_object

    def counted(path, payload):
        writes.append(Path(path).name)
        return original(path, payload)

    monkeypatch.setattr(json_store, "atomic_write_object", counted)
    row = ledger.reserve(input_tokens=1, output_tokens=1, model_id="fixture")
    assert "seg-000000.json" not in writes
    assert len(json.loads(ledger.path.read_text())["attempts"]) <= 128
    assert ledger.summary()["attempt_count"] == 131


@pytest.mark.parametrize("seconds", [None, 2**53 - 1], ids=["missing", "overflow"])
def test_settings_deadline_rejects_overflow_and_defaults_missing(subject, api, seconds):
    group = _settings_group()
    if seconds is None:
        group.pop("deadline_seconds")
    else:
        group["deadline_seconds"] = seconds
    response = api.put(
        f"/api/v1/subjects/{subject.subject_id}/learning/budget-settings",
        json={
            "request_id": str(uuid.uuid4()),
            "expected_revision": budget_settings.DEFAULT_REVISION,
            "learning_index": group,
        },
    )
    assert response.status_code == (200 if seconds is None else 400), response.text


def test_unlimited_subject_default_preserves_explicit_deadline(subject, api):
    group = _settings_group(
        mode="unlimited",
        max_wire_calls=None,
        max_input_tokens=None,
        max_output_tokens=None,
        deadline_seconds=3600,
    )
    response = api.put(
        f"/api/v1/subjects/{subject.subject_id}/learning/budget-settings",
        json={
            "request_id": str(uuid.uuid4()),
            "expected_revision": budget_settings.DEFAULT_REVISION,
            "learning_index": group,
        },
    )
    assert response.status_code == 200, response.text
    saved = response.json()["settings"]["learning_index"]
    assert saved["deadline_seconds"] == 3600
    now = datetime.now(timezone.utc).replace(microsecond=0)
    budget = budget_settings.materialize_budget(saved, now=now)
    assert datetime.fromisoformat(budget["deadline_at"].replace("Z", "+00:00")) == now + timedelta(
        hours=1
    )


def test_runtime_deadline_overflow_is_a_budget_error():
    budget = _unlimited()
    budget.pop("deadline_at")
    budget["deadline_seconds"] = 2**53 - 1
    with pytest.raises(budget_ledger.BudgetError):
        budget_ledger.normalize_budget(budget)


def test_damaged_segment_cannot_silently_replenish_budget(subject):
    ledger = budget_ledger.BudgetLedger.open(
        subject.subject_id, "review-integrity", budget=_unlimited()
    )
    for i in range(129):
        row = ledger.reserve(input_tokens=1, output_tokens=1, model_id="fixture")
        ledger.release(row["attempt_id"])
    segment = ledger.path.parent / ledger.ledger_id / "segments" / "seg-000000.json"
    segment.unlink()
    with pytest.raises(budget_ledger.BudgetError):
        ledger.summary()


def test_immutable_batches_preserve_old_checkpoint_on_failure(tmp_path, monkeypatch):
    from deeptutor.subjects.learning import study_batches

    root = tmp_path / "batches"
    old = study_batches.write_rows(root, [{"value": i} for i in range(260)])
    original = json_store.atomic_write_object

    def fail_manifest(path, payload):
        if "batches" in payload:
            raise OSError("crash before checkpoint publication")
        return original(path, payload)

    monkeypatch.setattr(json_store, "atomic_write_object", fail_manifest)
    with pytest.raises(OSError):
        study_batches.write_rows(root, [{"value": i + 10} for i in range(260)])
    assert [r["value"] for r in study_batches.read_rows(root, old)] == list(range(260))
