"""Startup receipt migration uses only offline artifacts and obeys the current tenant."""

import asyncio
import contextvars
from types import SimpleNamespace
import uuid

from deeptutor.subjects import courseware_drafts as drafts
from deeptutor.subjects import courseware_preparation as prep
from deeptutor.subjects import courseware_receipt_recovery as recovery
from deeptutor.subjects import courseware_upgrade as upgrade
from deeptutor.subjects import json_store, material_reader, workbench_jobs
from tests.subject_workbench.test_courseware_receipts import BODY, fixture


def _idle(sid):
    for row in workbench_jobs.list_job_records(sid):
        if row["status"] == "queued":
            workbench_jobs.complete_job(sid, row["job_id"], status="cancelled", phase="cancelled")


def _never(*args, **kwargs):
    raise AssertionError("offline recovery attempted unrelated work")


def test_dirty_unpublished_draft_recovers_offline_after_idle_and_survives_bad_neighbor(
    wb_client, wb_subject, no_worker, monkeypatch
):
    sid, mid, _, _, _ = fixture(wb_client, wb_subject)
    state = drafts._state(sid, mid)
    state["edits"]["1"] = {"text": "Verified local correction"}
    drafts._save(sid, mid, state)
    # A damaged historical draft must not prevent other materials from being recovered.
    bad = drafts._root(sid, "mat_" + uuid.uuid4().hex)
    json_store.make_directory(bad)
    (bad / "draft.json").write_text("{broken")
    for owner, name in (
        (prep, "run_material"),
        (prep, "_call"),
        (upgrade, "_model"),
        (upgrade, "scan"),
        (upgrade, "drive"),
    ):
        monkeypatch.setattr(owner, name, _never)
    first = recovery.recover_workspace()
    assert first["material_busy"] == 1 and first["failed_materials"] == 1
    assert drafts._state(sid, mid) == state
    _idle(sid)
    old_jobs = workbench_jobs.list_job_records(sid)
    result = recovery.recover_workspace()
    assert (
        result["recovered"] == 1
        and result["recovered_pages"] == 2
        and result["failed_materials"] == 1
    )
    assert workbench_jobs.list_job_records(sid) == old_jobs
    repaired = drafts._state(sid, mid)
    assert repaired["edits"] == state["edits"]
    row = repaired["pages"]["1"]
    assert row["versions"][row["latest"]]["text"] == BODY
    monkeypatch.setattr(recovery, "_context", _never)
    repeated = recovery.recover_workspace()
    assert repeated["unchanged"] == 1 and repeated["recovered_pages"] == 0
    assert drafts._state(sid, mid) == repaired


def test_startup_does_not_touch_formal_publication(wb_client, wb_subject, no_worker):
    sid, mid, _, base, _ = fixture(wb_client, wb_subject)
    _idle(sid)
    state = drafts._state(sid, mid)
    state["edits"] = {"1": {"text": "Checked first page"}, "2": {"text": "Checked second page"}}
    drafts._save(sid, mid, state)
    snap = wb_client.get(base).json()
    response = wb_client.post(
        base + "/confirm",
        json={
            "request_id": str(uuid.uuid4()),
            "expected_revision": snap["revision"],
            "accept_partial": True,
        },
    )
    assert response.is_success, response.text
    previous = drafts._state(sid, mid)
    result = recovery.recover_workspace()
    assert result["published"] == 1 and result["recovered_pages"] == 0
    assert drafts._state(sid, mid) == previous


def test_startup_skips_source_replaced_since_reading(wb_client, wb_subject, no_worker):
    sid, mid, record, _, _ = fixture(wb_client, wb_subject)
    _idle(sid)
    previous = drafts._state(sid, mid)
    material_reader.resolve_material_file(sid, record).write_bytes(b"replacement for isolated test")
    result = recovery.recover_workspace()
    assert result["source_changed"] == 1 and result["recovered_pages"] == 0
    assert drafts._state(sid, mid) == previous


def test_all_tenants_receive_offline_step_before_authorized_work(monkeypatch):
    from deeptutor.multi_user import context
    from deeptutor.subjects import document_repair_recovery

    monkeypatch.setattr(
        context, "_current_user", contextvars.ContextVar("migration-owner", default=None)
    )
    owner = SimpleNamespace(id="enrolled")
    monkeypatch.setattr(document_repair_recovery, "_registered_scopes", lambda: [owner])
    monkeypatch.setattr(upgrade.store, "load_subjects", lambda: [{}])
    trace = []

    def mark(action):
        user = context.get_current_user_or_none()
        trace.append((action, user.id if user else "local"))

    monkeypatch.setattr(recovery, "recover_workspace", lambda: mark("offline"))

    async def drive():
        mark("drive")

    async def scan():
        mark("scan")

    async def old_round():
        mark("existing_jobs")

    monkeypatch.setattr(upgrade, "drive", drive)
    monkeypatch.setattr(upgrade, "scan", scan)
    asyncio.run(upgrade.recover_visible(resume_reading_jobs=old_round))
    assert trace == [
        ("offline", "local"),
        ("offline", "enrolled"),
        ("existing_jobs", "local"),
        ("drive", "local"),
        ("scan", "local"),
        ("drive", "enrolled"),
        ("scan", "enrolled"),
    ]
    assert context.get_current_user_or_none() is None
    token = context.set_current_user(owner)
    try:
        trace.clear()
        asyncio.run(upgrade.recover_visible())
        assert trace == [("offline", "enrolled"), ("drive", "enrolled"), ("scan", "enrolled")]
    finally:
        context.reset_current_user(token)


def test_newly_active_material_is_rechecked_before_the_write(
    wb_client, wb_subject, no_worker, monkeypatch
):
    sid, mid, _, _, _ = fixture(wb_client, wb_subject)
    _idle(sid)
    initial = drafts._state(sid, mid)
    checks = []

    def guard(*_):
        checks.append(1)
        return "material_busy" if len(checks) > 1 else None

    monkeypatch.setattr(recovery, "_startup_protection", guard)
    report = recovery.recover_workspace()
    assert len(checks) == 2
    assert report["material_busy"] == 1 and report["recovered_pages"] == 0
    assert drafts._state(sid, mid) == initial
