"""SL-03-02: real study-worker checkpoints and scoped embedding reuse."""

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
from deeptutor.services.embedding.adapters import EmbeddingRequest, EmbeddingResponse
from deeptutor.services.embedding.client import (
    EmbeddingClient,
    index_embedding_cache_stats,
    reset_index_embedding_cache,
    set_index_embedding_cache,
)
from deeptutor.services.embedding.config import EmbeddingConfig
from deeptutor.subjects import (
    material_catalog,
    material_text,
    study_extract,
    study_index,
    uploads,
    workbench_indexing,
    workbench_jobs,
)
from tests.phase1 import helpers


@contextmanager
def _client():
    from deeptutor.api.routers import subject_workbench, subjects

    app = FastAPI()
    app.include_router(subjects.router, prefix="/api/v1/subjects")
    app.include_router(subject_workbench.router, prefix="/api/v1/subjects")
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
    return helpers.make_subject(runtime, "SL03增量科目")


@pytest.fixture
def client(runtime: Path):
    with _client() as value:
        yield value


@pytest.fixture
def no_upload_worker(monkeypatch):
    calls: list[tuple[str, str]] = []

    def record(_tasks, subject_id: str, job_id: str) -> None:
        calls.append((subject_id, job_id))

    monkeypatch.setattr("deeptutor.subjects.material_mutations._schedule_worker", record)
    return calls


def _index_runner(monkeypatch):
    calls: list[tuple[str, str, str]] = []

    async def runner(subject_id: str, kb_name: str, task_id: str) -> None:
        calls.append((subject_id, kb_name, task_id))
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
    return calls


def _upload_and_make_nine_blocks(client, subject, monkeypatch):
    revision = client.get(f"/api/v1/subjects/{subject.subject_id}").json()["revision"]
    upload = client.post(
        f"/api/v1/subjects/{subject.subject_id}/materials/upload",
        files=[("files", ("nine.txt", b"seed\n", "text/plain"))],
        data={"kind": "textbook", "request_id": str(uuid.uuid4()), "expected_revision": revision},
    )
    assert upload.status_code == 202, upload.text
    body = upload.json()
    _index_runner(monkeypatch)
    asyncio.run(
        workbench_indexing.run_index_job(subject.subject_id, body["job"]["job_id"])
    )
    material_id = body["materials"][0]["material_id"]
    preview = client.get(
        f"/api/v1/subjects/{subject.subject_id}/materials/{material_id}/text-preview?limit=100"
    )
    assert preview.status_code == 200, preview.text
    before = preview.json()
    blocks = [
        {"id": None, "text": f"UNIT {index:02d} " + ("learnable material " * 8), "source_block_id": None}
        for index in range(9)
    ]
    blocks[4]["text"] += " FAIL-ME"
    current_material = next(
        row
        for row in client.get(f"/api/v1/subjects/{subject.subject_id}/materials?limit=100").json()["items"]
        if row["material_id"] == material_id
    )
    saved = client.put(
        f"/api/v1/subjects/{subject.subject_id}/materials/{material_id}/text-revisions",
        json={
            "request_id": str(uuid.uuid4()),
            "expected_text_revision": before["text_revision"],
            "expected_material_revision": current_material["revision"],
            "base_signature": before["effective_text_signature"],
            "blocks": blocks,
        },
    )
    assert saved.status_code == 200, saved.text
    return material_id, saved.json()


def _one_window_per_block(monkeypatch):
    original = study_extract.plan_jobs

    def regrouped(subject_id, material_ids, model, *, allow_quality_review=False):
        plan = original(
            subject_id,
            material_ids,
            model,
            allow_quality_review=allow_quality_review,
        )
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
            source["planning_blocks"] = len(windows)
            total += len(windows)
        plan["window_count"] = total
        plan["output_budget"] = total * 2 * int(plan["max_tokens_per_window"])
        plan["coverage_total"] = total
        return plan

    monkeypatch.setattr(study_extract, "plan_jobs", regrouped)


def _fake_window(monkeypatch, *, fail_marker: str = "FAIL-ME"):
    calls: list[str] = []

    async def fake(window, *, max_tokens, subject_id, on_send=None, on_usage=None):
        block = window["blocks"][0]
        text = str(block["text"])
        calls.append(text)
        if on_send is not None:
            on_send()
        if fail_marker and fail_marker in text:
            raise study_extract.ExtractionError("synthetic invalid window", rule="schema.invalid")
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


def _fake_model(monkeypatch):
    monkeypatch.setattr(
        "deeptutor.subjects.lecture_cleaning.model_identity",
        lambda: {
            "model": "sl03-fixture",
            "fingerprint": "e" * 24,
            "provider": "local",
            "context_window": 65536,
            "output_limit": 4096,
        },
    )


def _build(subject, monkeypatch, material_id):
    _fake_model(monkeypatch)
    _one_window_per_block(monkeypatch)
    status = study_index.get_status(subject.subject_id)
    result = study_index.create_build_job(
        subject.subject_id,
        material_ids=[material_id],
        expected_revision=str(status["revision"]),
        request_id=str(uuid.uuid4()),
        background_tasks=None,
    )
    asyncio.run(study_index.run_study_job(subject.subject_id, result["job"]["job_id"]))
    return workbench_jobs.read_job(subject.subject_id, result["job"]["job_id"])


def _preview(client, subject, material_id):
    response = client.get(
        f"/api/v1/subjects/{subject.subject_id}/materials/{material_id}/text-preview?limit=100"
    )
    assert response.status_code == 200, response.text
    return response.json()


def _save_edit(client, subject, material_id, base, replace_index: int, text: str):
    blocks = []
    for index, block in enumerate(base["blocks"]):
        item = {
            "id": block["id"],
            "text": text if index == replace_index else block["text"],
            "source_block_id": block.get("source_block_id"),
        }
        blocks.append(item)
    material = next(
        row
        for row in client.get(f"/api/v1/subjects/{subject.subject_id}/materials?limit=100").json()["items"]
        if row["material_id"] == material_id
    )
    response = client.put(
        f"/api/v1/subjects/{subject.subject_id}/materials/{material_id}/text-revisions",
        json={
            "request_id": str(uuid.uuid4()),
            "expected_text_revision": base["text_revision"],
            "expected_material_revision": material["revision"],
            "base_signature": base["effective_text_signature"],
            "blocks": blocks,
        },
    )
    assert response.status_code == 200, response.text
    return response.json()


def test_nine_windows_one_failure_retry_only_calls_failed_window(
    client, subject, no_upload_worker, monkeypatch
):
    material_id, _saved = _upload_and_make_nine_blocks(client, subject, monkeypatch)
    _index_runner(monkeypatch)
    calls = _fake_window(monkeypatch)
    first = _build(subject, monkeypatch, material_id)
    assert first["status"] == "completed", first
    assert first["coverage"]["state"] == "partial", first
    assert len(calls) == 10, calls  # nine successful + two attempts on the failed window
    assert sum("FAIL-ME" in text for text in calls) == 2
    checkpoint = first["metadata"]["work_checkpoint"]
    assert checkpoint["stored_windows"] == 8, checkpoint
    assert checkpoint["computed_windows"] == 8, checkpoint

    retry_calls = _fake_window(monkeypatch, fail_marker="")
    _index_runner(monkeypatch)
    retry = study_index.retry_build_job(
        subject.subject_id,
        first["job_id"],
        expected_revision=str(first["revision"]),
        request_id=str(uuid.uuid4()),
        background_tasks=None,
    )
    assert retry["job"]["job_id"] != first["job_id"]
    asyncio.run(study_index.run_study_job(subject.subject_id, retry["job"]["job_id"]))
    retried = workbench_jobs.read_job(subject.subject_id, retry["job"]["job_id"])
    assert retried["status"] == "completed", retried
    assert retried["coverage"]["state"] == "complete", retried
    assert retry_calls and all("FAIL-ME" in text for text in retry_calls), retry_calls
    assert len(retry_calls) == 1, retry_calls  # only the failed window, no successful window recall
    retry_checkpoint = retried["metadata"]["work_checkpoint"]
    assert retry_checkpoint["reused_windows"] == 8, retry_checkpoint
    assert retry_checkpoint["computed_windows"] == 1, retry_checkpoint
    assert retry_checkpoint["stored_windows"] == 9, retry_checkpoint
    assert _preview(client, subject, material_id)["text_revision"] == _saved["text_revision"]


def test_editing_one_unit_reuses_all_other_window_checkpoints(
    client, subject, no_upload_worker, monkeypatch
):
    material_id, _saved = _upload_and_make_nine_blocks(client, subject, monkeypatch)
    _index_runner(monkeypatch)
    calls = _fake_window(monkeypatch, fail_marker="")
    first = _build(subject, monkeypatch, material_id)
    assert first["status"] == "completed", first
    assert len(calls) == 9
    assert first["metadata"]["work_checkpoint"]["stored_windows"] == 9

    base = _preview(client, subject, material_id)
    _save_edit(client, subject, material_id, base, 4, "UNIT 04 EDITED " + ("new material " * 8))
    before_edit_checkpoints = len(
        __import__("deeptutor.subjects.learning.checkpoints", fromlist=["list_window_signatures"])
        .list_window_signatures(subject.subject_id)
    )
    assert before_edit_checkpoints == 9

    calls.clear()
    second = _build(subject, monkeypatch, material_id)
    assert second["status"] == "completed", second
    assert len(calls) == 1, calls
    assert "EDITED" in calls[0]
    summary = second["metadata"]["work_checkpoint"]
    assert summary["reused_windows"] == 8, summary
    assert summary["computed_windows"] == 1, summary
    assert summary["stored_windows"] == 10, summary
    assert study_index.read_index(subject.subject_id) is not None
    second_view = __import__(
        "deeptutor.subjects.workbench_contracts", fromlist=["job_view"]
    ).job_view(second)
    assert second_view["budget"]["wire_calls"] == 1, second_view["budget"]
    assert second_view["budget"]["actual_input_tokens"] is not None, second_view["budget"]
    assert second_view["budget"]["actual_usage_complete"] is True, second_view["budget"]


class _CountingAdapter:
    SUPPORTS_INPUT_TYPE = True

    def __init__(self) -> None:
        self.calls: list[list[str]] = []

    async def embed(self, request: EmbeddingRequest) -> EmbeddingResponse:
        self.calls.append(list(request.texts))
        return EmbeddingResponse(
            embeddings=[[float(len(text) % 97), 1.0, 2.0] for text in request.texts],
            model=request.model,
            dimensions=3,
            usage={"prompt_tokens": 1, "total_tokens": 1},
        )


def _embedding_client(model: str = "embed-a", dim: int = 3) -> tuple[EmbeddingClient, _CountingAdapter]:
    config = EmbeddingConfig(
        model=model,
        api_key="synthetic",
        base_url="http://127.0.0.1:9/v1",
        effective_url="http://127.0.0.1:9/v1/embeddings",
        binding="openai",
        dim=dim,
        batch_size=4,
    )
    client = EmbeddingClient(config)
    adapter = _CountingAdapter()
    client.adapter = adapter
    return client, adapter


def test_scoped_embedding_cache_avoids_wire_calls_and_invalidates_by_model_or_dimension(tmp_path: Path):
    cache_root = tmp_path / "subject" / "learning_work" / "embedding_cache" / "kb"
    token = set_index_embedding_cache(cache_root)
    try:
        client, adapter = _embedding_client()
        first = asyncio.run(client.embed(["alpha unit", "beta unit"]))
        # A second identical call is served from the scoped cache; no adapter
        # request is created at all.
        second = asyncio.run(client.embed(["alpha unit", "beta unit"]))
        assert first == second
        assert len(adapter.calls) == 1
        stats = index_embedding_cache_stats()
        assert stats["hits"] == 2, stats
        assert stats["wire_batches"] == 1, stats

        # Only the new unit goes to the wire.
        third = asyncio.run(client.embed(["alpha unit", "gamma unit"]))
        assert len(third) == 2
        assert adapter.calls[-1] == ["gamma unit"]

        # Different dimension/model identity cannot read this cache.
        other, other_adapter = _embedding_client(model="embed-b")
        asyncio.run(other.embed(["alpha unit", "beta unit"]))
        assert other_adapter.calls and other_adapter.calls[0] == ["alpha unit", "beta unit"]
    finally:
        reset_index_embedding_cache(token)


def test_retrieval_worker_sets_subject_scoped_embedding_cache(client, subject, no_upload_worker, monkeypatch):
    observed: dict[str, str] = {}

    async def success(subject_id: str, kb_name: str, task_id: str) -> None:
        from deeptutor.services.embedding.client import current_index_embedding_cache_path

        path = current_index_embedding_cache_path()
        observed["path"] = str(path) if path is not None else ""
        observed["subject_id"] = subject_id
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

    monkeypatch.setattr(workbench_indexing, "_run_index", success)
    revision = client.get(f"/api/v1/subjects/{subject.subject_id}").json()["revision"]
    upload = client.post(
        f"/api/v1/subjects/{subject.subject_id}/materials/upload",
        files=[("files", ("cache.txt", b"cache scope\n", "text/plain"))],
        data={"kind": "textbook", "request_id": str(uuid.uuid4()), "expected_revision": revision},
    )
    assert upload.status_code == 202, upload.text
    from tests.subject_workbench.sd06_helpers import queue_retrieval
    body = queue_retrieval(subject.subject_id, upload.json())
    asyncio.run(workbench_indexing.run_index_job(subject.subject_id, body["job"]["job_id"]))
    assert observed["subject_id"] == subject.subject_id
    expected = str(
        Path(subject.root) / "learning_work" / "embedding_cache" / str(body["materials"][0]["kb_name"])
    )
    assert observed["path"] == expected


def test_checkpoint_reader_rejects_dependency_mismatch_and_tampered_output(subject):
    from deeptutor.subjects.learning import checkpoints

    signature = "sig_" + "a" * 64
    output = {"concepts": [], "questions": [], "relations": [], "exam_signals": []}
    checkpoints.write_window(
        subject.subject_id,
        signature,
        output,
        dependencies={"unit_a": "sig_" + "1" * 64},
        model_fingerprint="fixture",
        strategy="fixture",
    )
    assert checkpoints.read_window(
        subject.subject_id,
        signature,
        dependencies={"unit_a": "sig_" + "1" * 64},
    ) is not None
    assert checkpoints.read_window(
        subject.subject_id,
        signature,
        dependencies={"unit_a": "sig_" + "2" * 64},
    ) is None

    path = checkpoints.window_path(subject.subject_id, signature)
    payload = json.loads(path.read_text(encoding="utf-8"))
    payload["output"] = {"concepts": [{"injected": True}], "questions": [], "relations": [], "exam_signals": []}
    path.write_text(json.dumps(payload), encoding="utf-8")
    assert checkpoints.read_window(
        subject.subject_id,
        signature,
        dependencies={"unit_a": "sig_" + "1" * 64},
    ) is None
