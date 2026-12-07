"""Independent material authorizations never modify a parent budget or resend an unknown request."""

import asyncio
import uuid

import pytest

from deeptutor.subjects import teaching_figure_agent as agent
from deeptutor.subjects import teaching_figure_review as review
from deeptutor.subjects import teaching_figure_wire as wire
from deeptutor.subjects.learning.budget_ledger import BudgetLedger
from deeptutor.subjects.workbench_errors import WorkbenchError
from tests.subject_workbench.test_teaching_figure_review import material


def test_explicit_allowance_keeps_previous_charge_and_frozen_recipients(
    wb_client, wb_subject, no_worker, monkeypatch
):
    sid, mid, rec, url = material(wb_client, wb_subject)
    refs = {
        "planner": {"profile_id": "a", "model_id": "alpha", "fingerprint": "1" * 64},
        "vision": None,
    }
    monkeypatch.setattr(wire, "model_refs", lambda: refs)
    monkeypatch.setattr(
        wire,
        "recipients",
        lambda _: [{"role": "planner", "model": "alpha", "host": "models.invalid"}],
    )
    owner = BudgetLedger.open(sid, "previous-owner", default_calls=1)
    before = owner.reserve(input_tokens=50, output_tokens=20, model_id="alpha")
    owner.mark_sent(before["attempt_id"])
    owner.settle(
        before["attempt_id"],
        usage={
            "actual_input_tokens": 10,
            "actual_output_tokens": 16,
            "usage_source": "provider_reported",
        },
    )
    review.start(sid, rec, run_id="run-initial", ledger_id=owner.ledger_id, models=refs)
    review._merge(
        sid,
        rec,
        inventory_complete=True,
        state="paused",
        stop_reason="wire_calls_exhausted",
        figures=[{"figure_id": "lost"}, {"figure_id": "pending"}],
        results={"lost": {"unknown_delivery": True}},
    )
    view = wb_client.get(url).json()
    assert view["supplement_offer"]["recipients"][0]["host"] == "models.invalid"
    oldsum = owner.summary()
    denied = wb_client.post(
        url + "/start", json={"expected_revision": view["revision"], "recognize": True}
    )
    assert denied.status_code == 400 and owner.summary()["wire_calls"] == 1
    quota = {
        "model_stamp": view["supplement_offer"]["model_stamp"],
        "request_id": str(uuid.uuid4()),
        "calls": 4,
    }
    bad = wb_client.post(
        url + "/start",
        json={
            "expected_revision": view["revision"],
            "recognize": True,
            "supplement": dict(quota, model_stamp="a" * 64),
        },
    )
    assert bad.status_code == 409
    performed = []

    async def fake(sid_, record, fig, *, ledger, **kw):
        performed.append((ledger.ledger_id, fig["figure_id"]))
        return {
            "status": "reviewable",
            "coverage": "answered",
            "stop_reason": "evidence_selected",
            "claims": [],
        }

    monkeypatch.setattr(agent, "review_figure", fake)
    req = {"expected_revision": view["revision"], "recognize": True, "supplement": quota}
    first = wb_client.post(url + "/start", json=req)
    assert first.status_code == 202, first.text
    after = wb_client.get(url).json()
    assert performed == [(after["ledger_id"], "pending")]
    assert (
        after["ledger_id"] != owner.ledger_id
        and after["state"] == "paused"
        and after["stop_reason"] == "delivery_unconfirmed"
    )
    assert (
        after["billing_history"][0]["actual_input_tokens"] == 10
        and after["budget"]["remaining"]["wire_calls"] == 4
    )
    assert owner.summary()["budget"] == oldsum["budget"]
    assert wb_client.post(url + "/start", json=req).status_code == 202
    assert len(performed) == 1 and len(wb_client.get(url).json()["supplements"]) == 1


def test_new_model_requires_separate_confirmation(wb_client, wb_subject, no_worker, monkeypatch):
    sid, mid, rec, url = material(wb_client, wb_subject)
    old = {"planner": {"model_id": "previous"}, "vision": None}
    new = {"planner": {"model_id": "next"}, "vision": None}
    monkeypatch.setattr(wire, "model_refs", lambda: new)
    monkeypatch.setattr(
        wire, "recipients", lambda _: [{"role": "planner", "model": "next", "host": "new.invalid"}]
    )
    owner = BudgetLedger.open(sid, "upload-existing", default_calls=18)
    review.start(sid, rec, run_id="upload", ledger_id=owner.ledger_id, models=old)
    review._merge(sid, rec, state="paused", inventory_complete=True, figures=[{"figure_id": "f"}])
    view = wb_client.get(url).json()
    assert view["supplement_offer"]["reason"] == "model_changed"
    assert (
        wb_client.post(
            url + "/start", json={"expected_revision": view["revision"], "recognize": True}
        ).status_code
        == 400
    )
    assert owner.summary()["wire_calls"] == 0 and review._read(sid, rec)["models"] == old


def test_crash_tombstone_prevents_rebinding_an_unknown_call_to_a_new_profile(
    wb_client, wb_subject, no_worker, monkeypatch
):
    from deeptutor.subjects import json_store

    sid, mid, rec, url = material(wb_client, wb_subject)
    old = {"planner": {"model_id": "old"}, "vision": None}
    new = {"planner": {"model_id": "new"}, "vision": None}
    monkeypatch.setattr(wire, "model_refs", lambda: new)
    monkeypatch.setattr(
        wire,
        "recipients",
        lambda _: [{"role": "planner", "host": "example.invalid", "model": "new"}],
    )
    ledger = BudgetLedger.open(sid, "initial-run")
    review.start(sid, rec, run_id="job", ledger_id=ledger.ledger_id, models=old)
    review._merge(
        sid, rec, state="interrupted", inventory_complete=True, figures=[{"figure_id": "one"}]
    )
    key = "a" * 64
    receipt = {"status": "unknown_delivery", "request": {"figure_id": "one"}, "cache_key": key}
    folder = review._root(sid, rec) / "agent_cache"
    json_store.make_directory(folder)
    json_store.atomic_write_object(
        folder / (key + ".json"), dict(receipt, integrity=wire.digest(receipt))
    )
    view = wb_client.get(url).json()
    body = {
        "recognize": True,
        "expected_revision": view["revision"],
        "supplement": {
            "request_id": str(uuid.uuid4()),
            "calls": 4,
            "model_stamp": view["supplement_offer"]["model_stamp"],
        },
    }
    assert wb_client.post(url + "/start", json=body).status_code == 400
    after = wb_client.get(url).json()
    assert after["unknown_figures"] == 1 and "supplement_offer" not in after
    assert after["ledger_id"] == ledger.ledger_id and not after.get("supplements")


def test_upload_recovery_honours_manual_pause(wb_client, wb_subject, no_worker):
    sid, mid, rec, _ = material(wb_client, wb_subject)
    review.start(sid, rec, run_id="job", ledger_id="same-original")
    review.cancel(sid, mid)
    again = review.start(sid, rec, run_id="retried-upload", ledger_id="different")
    assert (
        again["cancel_requested"]
        and again["state"] == "paused"
        and again["ledger_id"] == "same-original"
    )
