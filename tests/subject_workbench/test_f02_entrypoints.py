"""F02-03: default snapshots, batched planning and continuation entry points."""

from __future__ import annotations

import asyncio
import uuid

import pytest

from deeptutor.subjects import study_index, workbench_jobs
from deeptutor.subjects.workbench_contracts import job_view
from tests.phase1 import helpers
from tests.subject_learning.test_sl_03_04 import (
    _client,
    _fake_model_and_plan,
    _index_runner,
    _setup_material,
)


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


def _limited(calls: int, **overrides):
    value = {
        "version": 2,
        "mode": "limited",
        "max_wire_calls": calls,
        "max_input_tokens": 2_000_000,
        "max_output_tokens": 2_000_000,
        "max_single_output": 4096,
        "max_concurrency": 1,
        "deadline_at": None,
    }
    value.update(overrides)
    return value


@pytest.fixture
def runtime(tmp_path):
    with helpers.isolated_runtime(tmp_path) as root:
        yield root


@pytest.fixture
def subject(runtime):
    return helpers.make_subject(runtime, "F02入口科目")


@pytest.fixture
def api(runtime):
    with _client() as client:
        yield client


@pytest.fixture
def no_worker(monkeypatch):
    calls: list[tuple[str, str]] = []
    monkeypatch.setattr(
        "deeptutor.subjects.material_mutations._schedule_worker",
        lambda _tasks, subject_id, job_id: calls.append((subject_id, job_id)),
    )
    return calls


def _save_many_blocks(api, subject, material_id: str, count: int) -> None:
    preview = api.get(
        f"/api/v1/subjects/{subject.subject_id}/materials/{material_id}/text-preview?limit=100"
    ).json()
    material = next(
        row for row in api.get(f"/api/v1/subjects/{subject.subject_id}/materials?limit=100").json()["items"]
        if row["material_id"] == material_id
    )
    response = api.put(
        f"/api/v1/subjects/{subject.subject_id}/materials/{material_id}/text-revisions",
        json={
            "request_id": str(uuid.uuid4()),
            "expected_text_revision": preview["text_revision"],
            "expected_material_revision": material["revision"],
            "base_signature": preview["effective_text_signature"],
            "blocks": [
                {"id": None, "text": f"UNIT {index} " + ("bounded material " * 8)}
                for index in range(count)
            ],
        },
    )
    assert response.status_code == 200, response.text


def _create(api, subject, material_id, budget=None, request_id=None):
    status = study_index.get_status(subject.subject_id)
    return study_index.create_build_job(
        subject.subject_id,
        material_ids=[material_id],
        expected_revision=str(status["revision"]),
        request_id=request_id or str(uuid.uuid4()),
        background_tasks=None,
        authorized_budget=budget,
    )


def test_new_job_without_explicit_budget_freezes_v2_learning_default(api, subject, no_worker, monkeypatch):
    setup = _setup_material(api, subject, monkeypatch)
    _fake_model_and_plan(monkeypatch)
    before = study_index.get_status(subject.subject_id)["revision"]
    created = _create(api, subject, setup["material_id"], budget=None)
    job = workbench_jobs.read_job(subject.subject_id, created["job"]["job_id"])
    budget = job["metadata"]["authorized_budget"]
    assert budget["version"] == 2
    assert budget["mode"] == "limited"
    assert budget["max_wire_calls"] == 128
    assert budget["max_input_tokens"] == 8_000_000
    assert budget["max_output_tokens"] == 524_288
    assert budget["max_single_output"] == 4096
    assert budget["max_concurrency"] == 2
    assert budget["deadline_at"]
    assert job["metadata"]["plan_batch_windows"] == 128
    assert study_index.get_status(subject.subject_id)["revision"] == before


def test_default_change_does_not_change_existing_snapshot_or_replay(api, subject, no_worker, monkeypatch):
    setup = _setup_material(api, subject, monkeypatch)
    _fake_model_and_plan(monkeypatch)
    request_id = str(uuid.uuid4())
    created = _create(api, subject, setup["material_id"], budget=None, request_id=request_id)
    original = workbench_jobs.read_job(subject.subject_id, created["job"]["job_id"])["metadata"]["authorized_budget"]

    settings = api.get(f"/api/v1/subjects/{subject.subject_id}/learning/budget-settings").json()
    update = api.put(
        f"/api/v1/subjects/{subject.subject_id}/learning/budget-settings",
        json={
            "request_id": str(uuid.uuid4()),
            "expected_revision": settings["revision"],
            "learning_index": {
                "version": 2,
                "mode": "unlimited",
                "max_wire_calls": None,
                "max_input_tokens": None,
                "max_output_tokens": None,
                "max_single_output": 4096,
                "max_concurrency": 2,
                "deadline_seconds": None,
            },
        },
    )
    assert update.status_code == 200, update.text
    replay = _create(api, subject, setup["material_id"], budget=None, request_id=request_id)
    assert replay["duplicate"] is True
    assert replay["job"]["job_id"] == created["job"]["job_id"]
    frozen = workbench_jobs.read_job(subject.subject_id, created["job"]["job_id"])["metadata"]["authorized_budget"]
    assert frozen == original
    assert frozen["mode"] == "limited"
    assert frozen["max_wire_calls"] == 128


def test_160_windows_complete_under_unlimited_and_persist_batch_checkpoint(api, subject, no_worker, monkeypatch):
    setup = _setup_material(api, subject, monkeypatch)
    _save_many_blocks(api, subject, setup["material_id"], 160)
    calls = _fake_model_and_plan(monkeypatch)
    created = _create(api, subject, setup["material_id"], budget=_unlimited())
    job_id = created["job"]["job_id"]
    asyncio.run(study_index.run_study_job(subject.subject_id, job_id))
    job = workbench_jobs.read_job(subject.subject_id, job_id)
    assert job["status"] == "completed", job
    assert job["phase"] == "completed"
    assert len(calls) == 160
    assert job["coverage"]["windows_planned"] == 160
    assert job["coverage"]["windows_succeeded"] == 160
    assert len(job["metadata"]["leaf_states"]) <= 128
    assert job["metadata"]["leaf_state_checkpoint"]["count"] == 160
    assert job["metadata"]["plan_batches"][setup["material_id"]]["count"] == 160
    assert job["metadata"]["batch_count"] == 2
    assert job["metadata"]["batch_index"] == 1
    assert job["metadata"]["batch_checkpoint"]["processed_windows"] == 160
    summary = job_view(job)["budget"]
    assert summary["attempt_count"] == 160
    assert summary["remaining"]["wire_calls"] is None
    assert summary["remaining"]["input_tokens"] is None
    assert summary["remaining"]["output_tokens"] is None


def test_limited_pause_then_explicit_continue_reuses_successful_windows(api, subject, no_worker, monkeypatch):
    setup = _setup_material(api, subject, monkeypatch)
    _save_many_blocks(api, subject, setup["material_id"], 160)
    calls = _fake_model_and_plan(monkeypatch)
    first = _create(api, subject, setup["material_id"], budget=_limited(2))
    first_id = first["job"]["job_id"]
    asyncio.run(study_index.run_study_job(subject.subject_id, first_id))
    paused = workbench_jobs.read_job(subject.subject_id, first_id)
    assert paused["phase"] == "completed_partial"
    assert paused["stop_reason"]["code"] == "budget_exhausted"
    assert paused["coverage"]["windows_succeeded"] == 2
    assert len(calls) == 2

    status = study_index.get_status(subject.subject_id)
    retry = study_index.retry_build_job(
        subject.subject_id,
        first_id,
        expected_revision=paused["revision"],
        request_id=str(uuid.uuid4()),
        background_tasks=None,
        authorized_budget=_limited(300),
        continued_from_run_id=None,
    )
    second_id = retry["job"]["job_id"]
    assert second_id != first_id
    asyncio.run(study_index.run_study_job(subject.subject_id, second_id))
    completed = workbench_jobs.read_job(subject.subject_id, second_id)
    assert completed["status"] == "completed", completed
    assert completed["phase"] == "completed"
    assert completed["coverage"]["windows_succeeded"] == 160
    assert len(calls) == 160, "the two successful windows must not be sent again"
    assert completed["metadata"]["authorized_budget"]["max_wire_calls"] == 300
    # A changed default cannot rewrite either task's frozen snapshot.
    assert paused["metadata"]["authorized_budget"]["max_wire_calls"] == 2
    assert completed["metadata"]["authorized_budget"]["max_wire_calls"] == 300


def test_http_create_status_and_cancel_with_explicit_v2(api, subject, no_worker, monkeypatch):
    setup = _setup_material(api, subject, monkeypatch)
    _fake_model_and_plan(monkeypatch)
    async def _noop(*_args, **_kwargs):
        return None
    monkeypatch.setattr(study_index, "run_study_job", _noop)
    status = api.get(f"/api/v1/subjects/{subject.subject_id}/study-index/status").json()
    response = api.post(
        f"/api/v1/subjects/{subject.subject_id}/study-index/jobs",
        json={
            "request_id": str(uuid.uuid4()),
            "expected_revision": status["revision"],
            "material_ids": [setup["material_id"]],
            "mode": "build",
            "budget": _limited(3),
        },
    )
    assert response.status_code == 202, response.text
    job = response.json()["job"]
    internal = workbench_jobs.read_job(subject.subject_id, job["job_id"])
    assert internal["metadata"]["authorized_budget"]["version"] == 2
    assert internal["metadata"]["authorized_budget"]["max_wire_calls"] == 3
    read = api.get(f"/api/v1/subjects/{subject.subject_id}/jobs/{job['job_id']}")
    assert read.status_code == 200
    current = read.json()["job"]
    cancel = api.post(
        f"/api/v1/subjects/{subject.subject_id}/jobs/{job['job_id']}/cancel",
        json={"request_id": str(uuid.uuid4()), "expected_revision": current["revision"]},
    )
    assert cancel.status_code == 202, cancel.text
    after = api.get(f"/api/v1/subjects/{subject.subject_id}/jobs/{job['job_id']}").json()["job"]
    assert after["status"] == "cancelled"
    assert after["cancel_requested"] is True


def test_retrieval_upload_freezes_subject_default_and_unlimited_override(api, subject, no_worker):
    revision = api.get(f"/api/v1/subjects/{subject.subject_id}").json()["revision"]
    upload = api.post(
        f"/api/v1/subjects/{subject.subject_id}/materials/upload",
        files=[("files", ("f02-retrieval.txt", b"retrieval seed\n", "text/plain"))],
        data={"kind": "textbook", "request_id": str(uuid.uuid4()), "expected_revision": revision},
    )
    assert upload.status_code == 202, upload.text
    from tests.subject_workbench.sd06_helpers import queue_retrieval
    assert upload.json()['job']['kind'] == 'document_prepare'
    body = queue_retrieval(subject.subject_id, upload.json())
    job = workbench_jobs.read_job(subject.subject_id, body["job"]["job_id"])
    budget = job["metadata"]["authorized_budget"]
    assert budget["version"] == 2
    assert budget["mode"] == "limited"
    assert budget["max_wire_calls"] == 256
    assert budget["max_input_tokens"] == 16_000_000
    assert budget["max_output_tokens"] == 1_048_576
    assert budget["max_single_output"] == 16_384
    assert budget["max_concurrency"] == 1
    assert budget["deadline_at"]

    settings = api.get(f"/api/v1/subjects/{subject.subject_id}/learning/budget-settings").json()
    response = api.put(
        f"/api/v1/subjects/{subject.subject_id}/learning/budget-settings",
        json={
            "request_id": str(uuid.uuid4()),
            "expected_revision": settings["revision"],
            "retrieval_index": {
                "version": 2,
                "mode": "unlimited",
                "max_wire_calls": None,
                "max_input_tokens": None,
                "max_output_tokens": None,
                "max_single_output": 16_384,
                "max_concurrency": 1,
                "deadline_seconds": None,
            },
        },
    )
    assert response.status_code == 200, response.text
    revision = api.get(f"/api/v1/subjects/{subject.subject_id}").json()["revision"]
    upload = api.post(
        f"/api/v1/subjects/{subject.subject_id}/materials/upload",
        files=[("files", ("f02-retrieval-unlimited.txt", b"retrieval seed 2\n", "text/plain"))],
        data={"kind": "ppt", "request_id": str(uuid.uuid4()), "expected_revision": revision},
    )
    assert upload.status_code == 202, upload.text
    body = queue_retrieval(subject.subject_id, upload.json())
    unlimited = workbench_jobs.read_job(subject.subject_id, body["job"]["job_id"])["metadata"]["authorized_budget"]
    assert unlimited["mode"] == "unlimited"
    assert unlimited["max_wire_calls"] is None
    assert unlimited["deadline_at"] is None


def test_auto_study_accepts_explicit_v2_unlimited_policy(api, subject, no_worker, monkeypatch):
    from deeptutor.subjects.learning import processing_policy

    setup = _setup_material(api, subject, monkeypatch)
    _fake_model_and_plan(monkeypatch)
    retrieval_job = workbench_jobs.read_job(subject.subject_id, setup["upload_job"]["job_id"])
    policy = processing_policy.update_policy(
        subject.subject_id,
        request_id=str(uuid.uuid4()),
        expected_revision=processing_policy.DEFAULT_REVISION,
        auto_extract=True,
        auto_extract_budget=_unlimited(),
    )
    assert policy["policy"]["auto_extract"] is True
    job = processing_policy.maybe_auto_study(subject.subject_id, retrieval_job)
    assert job is not None
    stored = workbench_jobs.read_job(subject.subject_id, job["job_id"])
    budget = stored["metadata"]["authorized_budget"]
    assert budget["mode"] == "unlimited"
    assert budget["max_wire_calls"] is None
    assert budget["deadline_at"] is None


def test_custom_single_output_reaches_plan_and_real_request(api, subject, no_worker, monkeypatch):
    setup = _setup_material(api, subject, monkeypatch)
    _fake_model_and_plan(monkeypatch)
    seen: list[int] = []

    async def fake(window, *, max_tokens, subject_id):
        seen.append(int(max_tokens))
        return {"concepts": [], "questions": [], "relations": [], "exam_signals": []}

    monkeypatch.setattr("deeptutor.subjects.study_extract._request_window", fake)
    created = _create(api, subject, setup["material_id"], budget=_limited(10, max_single_output=2048))
    job_id = created["job"]["job_id"]
    stored = workbench_jobs.read_job(subject.subject_id, job_id)
    assert stored["metadata"]["max_tokens_per_window"] == 2048
    asyncio.run(study_index.run_study_job(subject.subject_id, job_id))
    finished = workbench_jobs.read_job(subject.subject_id, job_id)
    assert finished["status"] == "completed", finished
    assert seen and set(seen) == {2048}
    assert finished["metadata"]["authorized_budget"]["max_single_output"] == 2048


def test_single_output_over_model_limit_returns_clear_error(api, subject, no_worker, monkeypatch):
    setup = _setup_material(api, subject, monkeypatch)
    _fake_model_and_plan(monkeypatch)
    status = api.get(f"/api/v1/subjects/{subject.subject_id}/study-index/status").json()
    response = api.post(
        f"/api/v1/subjects/{subject.subject_id}/study-index/jobs",
        json={
            "request_id": str(uuid.uuid4()),
            "expected_revision": status["revision"],
            "material_ids": [setup["material_id"]],
            "mode": "build",
            "budget": _limited(10, max_single_output=8192),
        },
    )
    assert response.status_code == 400, response.text
    message = response.json()["error"]["message"]
    assert "单次输出上限" in message
    assert "8192" in message
