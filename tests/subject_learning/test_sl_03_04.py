"""SL-03-04: explicit continuation, finite policy and one-shot idempotency."""

from __future__ import annotations

import asyncio
from contextlib import contextmanager
import json
from pathlib import Path
import uuid

from fastapi import FastAPI
from fastapi.testclient import TestClient
import pytest

from deeptutor.api.utils.task_id_manager import TaskIDManager
from deeptutor.subjects import (
    study_extract,
    study_index,
    uploads,
    workbench_indexing,
    workbench_jobs,
)
from deeptutor.subjects.learning import budget_ledger, pipeline_runs, processing_policy
from tests.phase1 import helpers


@contextmanager
def _client():
    from deeptutor.api.routers import subject_learning, subject_workbench, subjects

    app = FastAPI()
    app.include_router(subjects.router, prefix="/api/v1/subjects")
    app.include_router(subject_workbench.router, prefix="/api/v1/subjects")
    app.include_router(subject_learning.router, prefix="/api/v1/subjects")
    with TestClient(app, raise_server_exceptions=False) as client:
        yield client


@pytest.fixture(autouse=True)
def _reset_uploads():
    uploads.reset_registry_for_tests()
    yield
    uploads.reset_registry_for_tests()


@pytest.fixture
def runtime(tmp_path: Path):
    with helpers.isolated_runtime(tmp_path) as root:
        yield root


@pytest.fixture
def subject(runtime: Path):
    return helpers.make_subject(runtime, "SL03继续科目")


@pytest.fixture
def client(runtime: Path):
    with _client() as value:
        yield value


@pytest.fixture
def no_worker(monkeypatch):
    calls: list[tuple[str, str]] = []

    def record(_tasks, subject_id: str, job_id: str) -> None:
        calls.append((subject_id, job_id))

    monkeypatch.setattr("deeptutor.subjects.material_mutations._schedule_worker", record)
    return calls


def _index_runner(monkeypatch):
    async def runner(subject_id: str, kb_name: str, task_id: str) -> None:
        from deeptutor.knowledge.manager import KnowledgeBaseManager

        KnowledgeBaseManager(base_dir=str(uploads.kb_base_path(subject_id))).update_kb_status(
            name=kb_name,
            status="ready",
            progress={"stage": "completed", "message": "ok", "percent": 100, "task_id": task_id},
        )
        TaskIDManager.get_instance().update_task_status(task_id, "completed")
        root = uploads.kb_paths(subject_id, kb_name, create=False)[0] / "version-1"
        root.mkdir(exist_ok=True)
        for name, value in {
            "docstore.json": {"docstore/data": {"node": {"__data__": {"text": "fixture"}}}},
            "index_store.json": {"index_store/data": {"index": {"type": "vector_store"}}},
            "default__vector_store.json": {"embedding_dict": {"node": [0.1, 0.2]}},
        }.items():
            (root / name).write_text(json.dumps(value), encoding="utf-8")

    monkeypatch.setattr(workbench_indexing, "_run_index", runner)


def _setup_material(client, subject, monkeypatch):
    revision = client.get(f"/api/v1/subjects/{subject.subject_id}").json()["revision"]
    upload = client.post(
        f"/api/v1/subjects/{subject.subject_id}/materials/upload",
        files=[("files", ("continue.txt", b"seed\\n", "text/plain"))],
        data={"kind": "textbook", "request_id": str(uuid.uuid4()), "expected_revision": revision},
    )
    assert upload.status_code == 202, upload.text
    upload_body = upload.json()
    _index_runner(monkeypatch)
    asyncio.run(workbench_indexing.run_index_job(subject.subject_id, upload_body["job"]["job_id"]))
    material_id = upload_body["materials"][0]["material_id"]
    preview = client.get(
        f"/api/v1/subjects/{subject.subject_id}/materials/{material_id}/text-preview?limit=100"
    ).json()
    material = next(
        row
        for row in client.get(f"/api/v1/subjects/{subject.subject_id}/materials?limit=100").json()["items"]
        if row["material_id"] == material_id
    )
    blocks = [
        {"id": None, "text": f"UNIT {index} " + ("bounded material " * 8)}
        for index in range(2)
    ]
    saved = client.put(
        f"/api/v1/subjects/{subject.subject_id}/materials/{material_id}/text-revisions",
        json={
            "request_id": str(uuid.uuid4()),
            "expected_text_revision": preview["text_revision"],
            "expected_material_revision": material["revision"],
            "base_signature": preview["effective_text_signature"],
            "blocks": blocks,
        },
    )
    assert saved.status_code == 200, saved.text
    run = pipeline_runs.latest_for_material(subject.subject_id, material_id)
    assert run is not None
    return {
        "material_id": material_id,
        "upload_job": upload_body["job"],
        "run": run,
        "saved": saved.json(),
    }


def _fake_model_and_plan(monkeypatch):
    monkeypatch.setattr(
        "deeptutor.subjects.lecture_cleaning.model_identity",
        lambda: {
            "model": "sl03-continue",
            "fingerprint": "d" * 24,
            "provider": "local",
            "context_window": 65536,
            "output_limit": 4096,
        },
    )
    original = study_extract.plan_jobs

    def regrouped(subject_id, material_ids, model, *, allow_quality_review=False):
        plan = original(subject_id, material_ids, model, allow_quality_review=allow_quality_review)
        total = 0
        for source in plan["sources"]:
            if not source.get("supported"):
                continue
            windows = []
            for index, block in enumerate(source.get("blocks") or []):
                windows.append(
                    {
                        "index": index,
                        "blocks": [dict(block)],
                        "context": [],
                        "source_chars": len(str(block.get("text") or "")) + 1,
                        "material_id": source["material_id"],
                        "material_revision": source["material_revision"],
                        "model_fingerprint": plan["model_fingerprint"],
                    }
                )
            source["windows"] = windows
            total += len(windows)
        plan["window_count"] = total
        plan["output_budget"] = total * 2 * int(plan["max_tokens_per_window"])
        plan["coverage_total"] = total
        return plan

    monkeypatch.setattr(study_extract, "plan_jobs", regrouped)
    calls: list[str] = []

    async def fake(window, *, max_tokens, subject_id, on_send=None, on_usage=None):
        block = window["blocks"][0]
        text = str(block["text"])
        calls.append(text)
        if on_send is not None:
            on_send()
        if on_usage is not None:
            on_usage(
                {
                    "actual_input_tokens": len(text),
                    "actual_output_tokens": 10,
                    "actual_reasoning_tokens": None,
                    "usage_source": "provider_reported",
                }
            )
        return {
            "concepts": [
                {"name": text[:40], "quote": text, "block_id": block["id"], "aliases": []}
            ],
            "questions": [],
            "relations": [],
            "exam_signals": [],
        }

    monkeypatch.setattr(study_extract, "_request_window", fake)
    return calls


def _budget(calls: int) -> dict:
    from datetime import datetime, timedelta, timezone

    return {
        "max_wire_calls": calls,
        "max_input_tokens": 100_000,
        "max_output_tokens": 8192,
        "max_single_output": 4096,
        "max_concurrency": 1,
        "deadline_at": (datetime.now(timezone.utc) + timedelta(hours=1))
        .isoformat()
        .replace("+00:00", "Z"),
    }


def _create_study(subject, material_id, budget):
    status = study_index.get_status(subject.subject_id)
    result = study_index.create_build_job(
        subject.subject_id,
        material_ids=[material_id],
        expected_revision=str(status["revision"]),
        request_id=str(uuid.uuid4()),
        background_tasks=None,
        authorized_budget=budget,
    )
    asyncio.run(study_index.run_study_job(subject.subject_id, result["job"]["job_id"]))
    return workbench_jobs.read_job(subject.subject_id, result["job"]["job_id"])


def test_policy_default_is_read_only_and_enabling_auto_requires_a_finite_budget(
    client, subject, no_worker
):
    before = processing_policy._path(subject.subject_id)
    assert not before.exists()
    first = client.get(f"/api/v1/subjects/{subject.subject_id}/learning/processing-policy")
    second = client.get(f"/api/v1/subjects/{subject.subject_id}/learning/processing-policy")
    assert first.status_code == 200
    assert first.json()["policy"]["auto_extract"] is False
    assert first.json()["revision"] == processing_policy.DEFAULT_REVISION
    assert second.json() == first.json()
    assert not before.exists(), "GET policy must not initialize a file"

    missing_budget = client.put(
        f"/api/v1/subjects/{subject.subject_id}/learning/processing-policy",
        json={
            "request_id": str(uuid.uuid4()),
            "expected_revision": processing_policy.DEFAULT_REVISION,
            "auto_extract": True,
        },
    )
    assert missing_budget.status_code in (400, 422), missing_budget.text
    assert not before.exists()

    enabled = client.put(
        f"/api/v1/subjects/{subject.subject_id}/learning/processing-policy",
        json={
            "request_id": str(uuid.uuid4()),
            "expected_revision": processing_policy.DEFAULT_REVISION,
            "auto_extract": True,
            "auto_extract_budget": _budget(2),
        },
    )
    assert enabled.status_code == 200, enabled.text
    policy = enabled.json()["policy"]
    assert policy["auto_extract"] is True
    assert policy["auto_extract_budget"]["max_wire_calls"] == 2
    assert before.is_file()

    stale = client.put(
        f"/api/v1/subjects/{subject.subject_id}/learning/processing-policy",
        json={
            "request_id": str(uuid.uuid4()),
            "expected_revision": processing_policy.DEFAULT_REVISION,
            "auto_extract": False,
            "auto_extract_budget": None,
        },
    )
    assert stale.status_code == 409, stale.text

    disabled = client.put(
        f"/api/v1/subjects/{subject.subject_id}/learning/processing-policy",
        json={
            "request_id": str(uuid.uuid4()),
            "expected_revision": policy["revision"],
            "auto_extract": False,
            "auto_extract_budget": None,
        },
    )
    assert disabled.status_code == 200, disabled.text
    assert disabled.json()["policy"]["auto_extract"] is False


def test_continue_is_bound_to_old_run_and_budget_and_double_submit_is_one_job(
    client, subject, no_worker, monkeypatch
):
    setup = _setup_material(client, subject, monkeypatch)
    calls = _fake_model_and_plan(monkeypatch)
    first = _create_study(subject, setup["material_id"], _budget(1))
    assert first["status"] == "completed", first
    assert first["stop_reason"]["code"] == "budget_exhausted", first
    assert len(calls) == 1
    first_budget = __import__(
        "deeptutor.subjects.workbench_contracts", fromlist=["job_view"]
    ).job_view(first)["budget"]
    assert first_budget["wire_calls"] == 1
    assert first_budget["remaining"]["wire_calls"] == 0

    run = setup["run"]
    body = {
        "action": "continue",
        "request_id": str(uuid.uuid4()),
        "job_id": first["job_id"],
        "expected_job_revision": first["revision"],
        "run_id": run["run_id"],
        "expected_run_revision": run["revision"],
        "budget": _budget(2),
    }
    response = client.post(
        f"/api/v1/subjects/{subject.subject_id}/learning/pipeline-runs",
        json=body,
    )
    assert response.status_code == 202, response.text
    payload = response.json()
    assert payload["continuation"]["previous_job_id"] == first["job_id"]
    assert payload["continuation"]["run_id"] == run["run_id"]
    new_job_id = payload["job"]["job_id"]
    assert new_job_id != first["job_id"]
    retried = workbench_jobs.read_job(subject.subject_id, new_job_id)
    assert retried["status"] == "completed", retried
    assert retried["retry_of"] == first["job_id"]
    assert retried["metadata"]["authorized_budget"]["max_wire_calls"] == 2
    assert retried["metadata"]["continued_from_run_id"] == run["run_id"]
    assert len(calls) == 2, calls
    assert "UNIT 1" in calls[-1]
    new_budget = __import__(
        "deeptutor.subjects.workbench_contracts", fromlist=["job_view"]
    ).job_view(retried)["budget"]
    assert new_budget["wire_calls"] == 1

    def expired(*args, **kwargs):
        raise budget_ledger.BudgetError("invalid_budget", "synthetic expired budget")

    monkeypatch.setattr(budget_ledger, "normalize_budget", expired)
    replay = client.post(
        f"/api/v1/subjects/{subject.subject_id}/learning/pipeline-runs",
        json=body,
    )
    assert replay.status_code == 202, replay.text
    assert replay.json()["duplicate"] is True
    assert replay.json()["job"]["job_id"] == new_job_id
    assert len(calls) == 2, "same request_id must not create another study attempt"
    changed = client.post(
        f"/api/v1/subjects/{subject.subject_id}/learning/pipeline-runs",
        json={**body, "expected_run_revision": "different_run_revision"},
    )
    assert changed.status_code == 409, changed.text
    assert workbench_jobs.read_job(subject.subject_id, first["job_id"])["stop_reason"]["code"] == "budget_exhausted"


def test_continue_rejects_changed_text_snapshot_and_invalid_budget(
    client, subject, no_worker, monkeypatch
):
    setup = _setup_material(client, subject, monkeypatch)
    _fake_model_and_plan(monkeypatch)
    first = _create_study(subject, setup["material_id"], _budget(1))
    base = {
        "action": "continue",
        "request_id": str(uuid.uuid4()),
        "job_id": first["job_id"],
        "expected_job_revision": first["revision"],
        "run_id": setup["run"]["run_id"],
        "expected_run_revision": setup["run"]["revision"],
        "budget": _budget(2),
    }
    invalid = client.post(
        f"/api/v1/subjects/{subject.subject_id}/learning/pipeline-runs",
        json={**base, "budget": {**_budget(2), "max_input_tokens": 0}},
    )
    assert invalid.status_code in (400, 422), invalid.text

    preview = client.get(
        f"/api/v1/subjects/{subject.subject_id}/materials/{setup['material_id']}/text-preview?limit=100"
    ).json()
    material = next(
        row
        for row in client.get(f"/api/v1/subjects/{subject.subject_id}/materials?limit=100").json()["items"]
        if row["material_id"] == setup["material_id"]
    )
    changed = client.put(
        f"/api/v1/subjects/{subject.subject_id}/materials/{setup['material_id']}/text-revisions",
        json={
            "request_id": str(uuid.uuid4()),
            "expected_text_revision": preview["text_revision"],
            "expected_material_revision": material["revision"],
            "base_signature": preview["effective_text_signature"],
            "blocks": [
                {"id": block["id"], "text": block["text"] + " changed", "source_block_id": block.get("source_block_id")}
                for block in preview["blocks"]
            ],
        },
    )
    assert changed.status_code == 200, changed.text
    stale = client.post(
        f"/api/v1/subjects/{subject.subject_id}/learning/pipeline-runs",
        json=base,
    )
    assert stale.status_code == 409, stale.text
    assert "source" in stale.text.lower() or "版本" in stale.text


def test_auto_study_only_runs_after_enabled_finite_policy(
    client, subject, no_worker, monkeypatch
):
    setup = _setup_material(client, subject, monkeypatch)
    calls = _fake_model_and_plan(monkeypatch)
    retrieval_job = workbench_jobs.read_job(
        subject.subject_id, setup["upload_job"]["job_id"]
    )
    assert processing_policy.maybe_auto_study(subject.subject_id, retrieval_job) is None
    assert calls == []

    policy = processing_policy.update_policy(
        subject.subject_id,
        request_id=str(uuid.uuid4()),
        expected_revision=processing_policy.DEFAULT_REVISION,
        auto_extract=True,
        auto_extract_budget=_budget(2),
    )
    assert policy["policy"]["auto_extract"] is True
    auto_job = processing_policy.maybe_auto_study(
        subject.subject_id,
        workbench_jobs.read_job(subject.subject_id, setup["upload_job"]["job_id"]),
    )
    assert auto_job is not None
    assert auto_job["kind"] == "study_index"
    stored = workbench_jobs.read_job(subject.subject_id, auto_job["job_id"])
    assert stored["metadata"]["authorized_budget"]["max_wire_calls"] == 2
    assert stored["metadata"]["authorized_budget"]["deadline_at"]
    meta = workbench_jobs.read_job(subject.subject_id, setup["upload_job"]["job_id"])["metadata"]
    assert meta["auto_study_job_id"] == auto_job["job_id"]
    assert processing_policy.maybe_auto_study(
        subject.subject_id,
        workbench_jobs.read_job(subject.subject_id, setup["upload_job"]["job_id"]),
    ) is None


def test_policy_replay_does_not_revalidate_expired_or_regenerate_default_budget(
    subject, monkeypatch
):
    request = {
        "request_id": str(uuid.uuid4()),
        "expected_revision": processing_policy.DEFAULT_REVISION,
        "auto_extract": True,
        "auto_extract_budget": {key: value for key, value in _budget(2).items() if key != "deadline_at"},
    }
    first = processing_policy.update_policy(subject.subject_id, **request)

    def expired(*args, **kwargs):
        raise budget_ledger.BudgetError("invalid_budget", "synthetic expired budget")

    monkeypatch.setattr(budget_ledger, "normalize_budget", expired)
    replay = processing_policy.update_policy(subject.subject_id, **request)
    assert replay["duplicate"] is True
    assert replay["policy"] == first["policy"]


def test_auto_study_uses_pipeline_material_scope(subject, monkeypatch):
    processing_policy.update_policy(
        subject.subject_id, request_id=str(uuid.uuid4()),
        expected_revision=processing_policy.DEFAULT_REVISION,
        auto_extract=True, auto_extract_budget=_budget(2),
    )
    captured = []
    monkeypatch.setattr(workbench_jobs, "list_job_records", lambda *a, **kw: [])
    monkeypatch.setattr(study_index, "get_status", lambda *a: {"revision": "fixture"})

    def create(*args, **kwargs):
        captured.append(kwargs)
        return {"job": {"job_id": "fixture_study", "kind": "study_index"}}

    monkeypatch.setattr(study_index, "create_build_job", create)
    job = {
        "job_id": "fixture_retrieval", "status": "completed",
        "metadata": {"pipeline_material_ids": ["selected"]},
        "source_set": [{"material_id": "selected"}, {"material_id": "unrelated"}],
    }
    assert processing_policy.maybe_auto_study(subject.subject_id, job)
    assert captured[0]["material_ids"] == ["selected"]
    assert captured[0]["authorized_budget"]["max_wire_calls"] == 2


def test_policy_receipt_failure_does_not_enable_auto_learning(subject, monkeypatch):
    def fail_receipt(*args, **kwargs):
        raise OSError("synthetic receipt write failure")

    monkeypatch.setattr(processing_policy, "_remember", fail_receipt)
    with pytest.raises(OSError):
        processing_policy.update_policy(
            subject.subject_id, request_id=str(uuid.uuid4()),
            expected_revision=processing_policy.DEFAULT_REVISION,
            auto_extract=True, auto_extract_budget=_budget(2),
        )
    assert processing_policy.read_policy(subject.subject_id)["auto_extract"] is False
