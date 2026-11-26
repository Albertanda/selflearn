"""Coordinator acceptance for explicit index authorization and published sources."""

from __future__ import annotations

import asyncio
import uuid

from fastapi import BackgroundTasks
import pytest

from deeptutor.subjects import manual_index_build, material_catalog, workbench_jobs
from tests.subject_workbench.test_source_preparation import _upload


@pytest.fixture
def embeddings(monkeypatch):
    from llama_index.core import Settings

    from deeptutor.services.embedding.config import EmbeddingConfig
    from tests.phase1.helpers import FakeEmbeddingClient

    class MeteredEmbedding(FakeEmbeddingClient):
        async def embed(self, texts, progress_callback=None, *, input_type=None):
            from deeptutor.services.embedding.metering import current_request_meter

            meter = current_request_meter()
            if meter is None:
                return await super().embed(texts, progress_callback, input_type=input_type)
            with meter.attempt(
                {"input": texts, "model": "sd06-embedding"}, kind="embedding"
            ) as attempt:
                attempt.mark_sent()
                result = await super().embed(texts, progress_callback, input_type=input_type)
                attempt.settle({"usage": {"prompt_tokens": 5, "total_tokens": 5}})
                return result

    fake = MeteredEmbedding(dimensions=8)
    cfg = EmbeddingConfig(
        model="sd06-embedding",
        api_key="fictitious",
        base_url="http://127.0.0.1:9/v1/embeddings",
        effective_url="http://127.0.0.1:9/v1/embeddings",
        binding="openai",
        provider_name="openai",
        dim=8,
        send_dimensions=False,
    )
    for name in (
        "deeptutor.services.embedding.config",
        "deeptutor.services.embedding",
        "deeptutor.services.rag.pipelines.llamaindex.embedding_adapter",
    ):
        monkeypatch.setattr(name + ".get_embedding_config", lambda: cfg)
    for name in (
        "deeptutor.services.embedding",
        "deeptutor.services.embedding.client",
        "deeptutor.services.rag.pipelines.llamaindex.embedding_adapter",
    ):
        monkeypatch.setattr(name + ".get_embedding_client", lambda *a, **k: fake)
    monkeypatch.setattr(Settings, "_embed_model", None, raising=False)
    return fake


def _build(sid, ids, types=("retrieval",), **kwargs):
    tasks = BackgroundTasks()
    result = manual_index_build.create_build(
        sid,
        request_id=str(uuid.uuid4()),
        expected_catalog_revision=material_catalog.effective_materials(sid)[1],
        material_ids=ids,
        index_types=list(types),
        background_tasks=tasks,
        **kwargs,
    )
    asyncio.run(tasks())
    return manual_index_build.read_build(sid, result["build_id"])


def test_manual_build_runs_real_child_and_finishes(wb_client, wb_subject, embeddings):
    row = _upload(wb_client, wb_subject, "one.txt", b"ALPHA UNIQUE FACT", "text/plain", "textbook")
    assert not embeddings.calls
    result = _build(wb_subject.subject_id, [row["material_id"]])
    assert result["job"]["status"] == "completed", result
    assert embeddings.calls
    assert result["children"] and all(
        child["status"] == "completed" for child in result["children"].values()
    )


def test_legacy_upload_does_not_index(wb_client, wb_subject, monkeypatch):
    calls = []

    async def forbidden(*a, **k):
        calls.append(1)

    monkeypatch.setattr("deeptutor.subjects.uploads.run_reserved_index_task", forbidden)
    response = wb_client.post(
        f"/api/v1/subjects/{wb_subject.subject_id}/knowledge/upload",
        files={"files": ("old.txt", b"LEGACY CONTENT", "text/plain")},
        data={"type": "textbook"},
    )
    assert response.status_code == 200, response.text
    assert not calls
    assert response.json()["operation"] == "prepare"


def test_selected_subset_never_embeds_unselected_and_survives_delete(
    wb_client, wb_subject, embeddings
):
    from deeptutor.subjects import index_publications

    sid = wb_subject.subject_id
    rows = [
        _upload(
            wb_client,
            wb_subject,
            f"file{n}.txt",
            f"FACT-CODE-{n}-UNIQUE".encode(),
            "text/plain",
            "textbook",
        )
        for n in range(4)
    ]
    result = _build(sid, [r["material_id"] for r in rows[:3]])
    assert result["job"]["status"] == "completed", result
    assert result["coverage"]["retrieval"]["complete"] == 3
    assert set(index_publications.entries(sid)) == {r["material_id"] for r in rows[:3]}
    assert "FACT-CODE-3-UNIQUE" not in str(embeddings.calls)
    query = wb_client.post(
        f"/api/v1/subjects/{sid}/knowledge/textbook-kb/query", data={"query": "FACT-CODE"}
    )
    assert query.status_code == 200, query.text
    assert set(r["material_id"] for r in query.json()["result"]["sources"]) <= {
        r["material_id"] for r in rows[:3]
    }
    before = len(embeddings.calls)
    deleted = wb_client.request(
        "DELETE",
        f"/api/v1/subjects/{sid}/materials/{rows[0]['material_id']}",
        json={
            "request_id": str(uuid.uuid4()),
            "expected_material_revision": rows[0]["revision"],
            "expected_revision": material_catalog.effective_materials(sid)[1],
        },
    )
    assert deleted.status_code == 200, deleted.text
    assert len(embeddings.calls) == before
    query = wb_client.post(
        f"/api/v1/subjects/{sid}/knowledge/textbook-kb/query", data={"query": "FACT-CODE"}
    )
    assert query.status_code == 200, query.text
    ids = {r["material_id"] for r in query.json()["result"]["sources"]}
    assert rows[0]["material_id"] not in ids
    assert ids & {r["material_id"] for r in rows[1:3]}
    assert not any(
        j["kind"] == "retrieval_index" and j["status"] in ("running", "queued")
        for j in workbench_jobs.list_job_records(sid)
    )


def test_manual_replay_uses_original_request_before_catalog_cas(wb_client, wb_subject, embeddings):
    sid = wb_subject.subject_id
    row = _upload(wb_client, wb_subject, "replay.txt", b"REPLAY-FACT", "text/plain", "textbook")
    tasks = BackgroundTasks()
    args = dict(
        request_id=str(uuid.uuid4()),
        expected_catalog_revision=material_catalog.effective_materials(sid)[1],
        material_ids=[row["material_id"]],
        index_types=["retrieval"],
    )
    made = manual_index_build.create_build(sid, **args, background_tasks=tasks)
    asyncio.run(tasks())
    before = len(embeddings.calls)
    replay = manual_index_build.create_build(sid, **args)
    assert replay["duplicate"] and replay["build_id"] == made["build_id"]
    assert len(embeddings.calls) == before
    other = _build(sid, [row["material_id"]])
    assert other["job"]["status"] == "completed"
    assert len(embeddings.calls) == before


def _budget(calls):
    return {
        "version": 2,
        "mode": "limited",
        "max_wire_calls": calls,
        "max_input_tokens": 100000,
        "max_output_tokens": 65536,
        "max_single_output": 4096,
        "max_concurrency": 1,
        "deadline_seconds": 3600,
    }


def test_retrieval_shared_budget_resume_skips_successful_library(wb_client, wb_subject, embeddings):
    sid = wb_subject.subject_id
    one = _upload(wb_client, wb_subject, "one.txt", b"FIRST-MANUAL-FACT", "text/plain", "textbook")
    two = _upload(
        wb_client, wb_subject, "two.txt", b"SECOND-MANUAL-FACT", "text/plain", "assignment"
    )
    result = _build(sid, [one["material_id"], two["material_id"]], retrieval_budget=_budget(1))
    assert result["coverage"]["retrieval"]["complete"] == 1, result
    assert result["budget"]["retrieval"]["wire_calls"] == 1
    assert len(embeddings.calls) == 1
    tasks = BackgroundTasks()
    resumed = manual_index_build.resume_build(
        sid,
        result["build_id"],
        request_id=str(uuid.uuid4()),
        retrieval_budget=_budget(2),
        background_tasks=tasks,
    )
    asyncio.run(tasks())
    after = manual_index_build.read_build(sid, resumed["build_id"])
    assert after["coverage"]["retrieval"]["complete"] == 2, after
    assert after["budget"]["retrieval"]["wire_calls"] == 2
    assert len(embeddings.calls) == 2


def test_study_only_budget_resume_never_embeds(wb_client, wb_subject, embeddings, monkeypatch):
    from deeptutor.subjects import study_extract
    from tests.subject_workbench.test_study_jobs import _fake_model, _fake_window_factory

    _fake_model(monkeypatch)
    sid = wb_subject.subject_id
    rows = [
        _upload(
            wb_client,
            wb_subject,
            f"study{n}.txt",
            f"知识点：主题{n}".encode(),
            "text/plain",
            "textbook",
        )
        for n in (1, 2)
    ]
    calls = []
    original = _fake_window_factory()

    async def extract(*args, **kwargs):
        calls.append(1)
        return await original(*args, **kwargs)

    monkeypatch.setattr(study_extract, "_request_window", extract)
    result = _build(sid, [r["material_id"] for r in rows], types=["study"], study_budget=_budget(1))
    assert not embeddings.calls
    assert result["coverage"]["study"]["complete"] == 1, result
    assert result["budget"]["study"]["wire_calls"] == 1
    tasks = BackgroundTasks()
    next_build = manual_index_build.resume_build(
        sid,
        result["build_id"],
        request_id=str(uuid.uuid4()),
        study_budget=_budget(2),
        background_tasks=tasks,
    )
    asyncio.run(tasks())
    after = manual_index_build.read_build(sid, next_build["build_id"])
    assert after["coverage"]["study"]["complete"] == 2, after
    assert after["budget"]["study"]["wire_calls"] == 2 and len(calls) == 2
    assert not embeddings.calls


def test_unknown_embedding_result_is_charged_and_not_resent(
    wb_client, wb_subject, embeddings, monkeypatch
):
    sid = wb_subject.subject_id
    row = _upload(
        wb_client, wb_subject, "uncertain.txt", b"UNCERTAIN-SOURCE", "text/plain", "textbook"
    )

    def interrupted(text):
        raise TimeoutError("no response after send")

    monkeypatch.setattr(embeddings, "_vector", interrupted)
    failed = _build(sid, [row["material_id"]], retrieval_budget=_budget(2))
    assert failed["budget"]["retrieval"]["wire_calls"] == 1
    calls = len(embeddings.calls)
    tasks = BackgroundTasks()
    resumed = manual_index_build.resume_build(
        sid,
        failed["build_id"],
        request_id=str(uuid.uuid4()),
        retrieval_budget=_budget(4),
        background_tasks=tasks,
    )
    asyncio.run(tasks())
    result = manual_index_build.read_build(sid, resumed["build_id"])
    assert len(embeddings.calls) == calls
    assert "sent_result_unknown" in result["errors"].values()
    assert result["budget"]["retrieval"]["wire_calls"] == 1


def test_frozen_manifest_stops_if_source_is_deleted_before_execution(
    wb_client, wb_subject, embeddings
):
    sid = wb_subject.subject_id
    row = _upload(wb_client, wb_subject, "frozen.txt", b"FROZEN-SOURCE", "text/plain", "textbook")
    tasks = BackgroundTasks()
    made = manual_index_build.create_build(
        sid,
        request_id=str(uuid.uuid4()),
        expected_catalog_revision=material_catalog.effective_materials(sid)[1],
        material_ids=[row["material_id"]],
        index_types=["retrieval"],
        background_tasks=tasks,
    )
    deleted = wb_client.request(
        "DELETE",
        f"/api/v1/subjects/{sid}/materials/{row['material_id']}",
        json={
            "request_id": str(uuid.uuid4()),
            "expected_material_revision": row["revision"],
            "expected_revision": material_catalog.effective_materials(sid)[1],
        },
    )
    assert deleted.status_code == 200, deleted.text
    asyncio.run(tasks())
    result = manual_index_build.read_build(sid, made["build_id"])
    assert result["job"]["status"] == "failed", result
    assert not result["children"] and not embeddings.calls


def test_parent_cancel_drains_child_and_never_starts_next_library(
    wb_client, wb_subject, embeddings, monkeypatch
):
    sid = wb_subject.subject_id
    rows = [
        _upload(
            wb_client, wb_subject, kind + ".txt", (kind + " CONTENT").encode(), "text/plain", kind
        )
        for kind in ("textbook", "assignment")
    ]
    tasks = BackgroundTasks()
    made = manual_index_build.create_build(
        sid,
        request_id=str(uuid.uuid4()),
        expected_catalog_revision=material_catalog.effective_materials(sid)[1],
        material_ids=[r["material_id"] for r in rows],
        index_types=["retrieval"],
        background_tasks=tasks,
    )
    original = embeddings._vector

    def cancel_then_respond(text):
        current = workbench_jobs.read_job(sid, made["build_id"])
        if not current.get("cancel_requested"):
            workbench_jobs.request_cancel(
                sid, current["job_id"], expected_revision=current["revision"]
            )
        return original(text)

    monkeypatch.setattr(embeddings, "_vector", cancel_then_respond)
    asyncio.run(tasks())
    result = manual_index_build.read_build(sid, made["build_id"])
    assert result["job"]["status"] == "cancelled", result
    assert len(result["children"]) == 1 and len(embeddings.calls) == 1
    assert not any(c["status"] in ("queued", "running") for c in result["children"].values())


def test_legacy_incomplete_coordinator_is_readable_without_new_work(
    wb_client, wb_subject, embeddings
):
    sid = wb_subject.subject_id
    row = _upload(wb_client, wb_subject, "legacy.txt", b"LEGACY-SOURCE", "text/plain", "textbook")
    tasks = BackgroundTasks()
    made = manual_index_build.create_build(
        sid,
        request_id=str(uuid.uuid4()),
        expected_catalog_revision=material_catalog.effective_materials(sid)[1],
        material_ids=[row["material_id"]],
        index_types=["retrieval"],
        background_tasks=tasks,
    )
    workbench_jobs.update_job(
        sid,
        made["build_id"],
        mutate=lambda j: {**j, "metadata": {"index_types": ["retrieval"], "child_jobs": []}},
    )
    before = workbench_jobs.read_job(sid, made["build_id"])
    result = manual_index_build.read_build(sid, made["build_id"])
    assert result["job"]["phase"] == "legacy_incomplete"
    assert result["job"]["can_retry"] is False
    assert workbench_jobs.read_job(sid, made["build_id"]) == before
    assert not embeddings.calls


def test_new_explicit_build_does_not_treat_partial_study_as_complete(
    wb_client, wb_subject, embeddings, monkeypatch
):
    from deeptutor.subjects import study_extract
    from tests.subject_workbench.test_study_jobs import _fake_model, _fake_window_factory

    _fake_model(monkeypatch)
    monkeypatch.setattr(study_extract, "MAX_WINDOW_CHARS", 80)
    monkeypatch.setattr(study_extract, "_request_window", _fake_window_factory())
    sid = wb_subject.subject_id
    row = _upload(
        wb_client,
        wb_subject,
        "multiwindow.txt",
        ("知识点：主题一" + "甲" * 50 + "\n\n知识点：主题二" + "乙" * 50).encode(),
        "text/plain",
        "textbook",
    )
    first = _build(sid, [row["material_id"]], types=["study"], study_budget=_budget(1))
    assert first["coverage"]["study"]["partial"] == 1, first
    coverage = first["coverage"]["study"]["materials"][0]
    assert coverage["indexed_blocks"] < coverage["eligible_blocks"]
    second = _build(sid, [row["material_id"]], types=["study"], study_budget=_budget(4))
    assert second["coverage"]["study"]["complete"] == 1, second
    assert "study" in second["children"]
    assert not embeddings.calls


def test_legacy_proof_respects_current_body_and_revoked_registration(
    wb_client, wb_subject, embeddings, monkeypatch
):
    from deeptutor.subjects import index_publications, json_store, store

    sid = wb_subject.subject_id
    row = _upload(
        wb_client, wb_subject, "old-proof.txt", b"LEGACY ELIGIBLE BODY", "text/plain", "textbook"
    )
    _build(sid, [row["material_id"]])
    state = index_publications.read_state(sid)
    state["retrieval"] = {}
    json_store.atomic_write_object(store.subject_dir(sid) / index_publications.NAME, state)
    assert row["material_id"] in index_publications.entries(sid)
    original = index_publications.manifest_row
    with monkeypatch.context() as scoped:
        scoped.setattr(
            index_publications,
            "manifest_row",
            lambda *args: {**original(*args), "blocks": [], "eligible_blocks": 0},
        )
        assert row["material_id"] not in index_publications.entries(sid)
    assert row["material_id"] in index_publications.entries(sid)
    import json

    path = store.subject_dir(sid) / "knowledge.json"
    path.write_text(
        json.dumps([r for r in json.loads(path.read_text()) if r["kb_name"] != row["kb_name"]])
    )
    assert row["material_id"] not in index_publications.entries(sid)


def test_changed_embedding_identity_requires_a_real_new_build(
    wb_client, wb_subject, embeddings, monkeypatch
):
    from deeptutor.subjects import index_publications, workbench_indexing

    sid = wb_subject.subject_id
    row = _upload(
        wb_client, wb_subject, "model-change.txt", b"MODEL CHANGE SOURCE", "text/plain", "textbook"
    )
    first = _build(sid, [row["material_id"]])
    assert first["job"]["status"] == "completed"
    prior_calls = len(embeddings.calls)
    old_identity = workbench_indexing._embedding_hash()
    monkeypatch.setattr(
        workbench_indexing, "_embedding_hash", lambda: "changed-" + str(old_identity)
    )
    second = _build(sid, [row["material_id"]])
    assert second["job"]["status"] == "completed", second
    assert second["children"] and len(embeddings.calls) > prior_calls
    assert index_publications.entries(sid)[row["material_id"]][
        "model_fingerprint"
    ] == "changed-" + str(old_identity)


def test_study_noop_requires_the_same_model_identity(
    wb_client, wb_subject, embeddings, monkeypatch
):
    from deeptutor.subjects import lecture_cleaning, study_extract
    from tests.subject_workbench.test_study_jobs import _fake_model, _fake_window_factory

    _fake_model(monkeypatch)
    calls = []
    original = _fake_window_factory()

    async def extract(*args, **kwargs):
        calls.append(1)
        return await original(*args, **kwargs)

    monkeypatch.setattr(study_extract, "_request_window", extract)
    sid = wb_subject.subject_id
    row = _upload(
        wb_client,
        wb_subject,
        "study-model.txt",
        "知识点：模型指纹与来源".encode(),
        "text/plain",
        "textbook",
    )
    first = _build(sid, [row["material_id"]], types=["study"])
    assert first["coverage"]["study"]["complete"] == 1
    assert len(calls) == 1
    unchanged = _build(sid, [row["material_id"]], types=["study"])
    assert not unchanged["children"] and len(calls) == 1
    identity = lecture_cleaning.model_identity()
    monkeypatch.setattr(
        lecture_cleaning, "model_identity", lambda: {**identity, "fingerprint": "e" * 24}
    )
    changed = _build(sid, [row["material_id"]], types=["study"])
    assert changed["coverage"]["study"]["complete"] == 1, changed
    assert "study" in changed["children"] and len(calls) == 2
    assert not embeddings.calls


def test_interrupted_parent_resumes_without_resending_finished_child(
    wb_client, wb_subject, embeddings, monkeypatch
):
    sid = wb_subject.subject_id
    rows = [
        _upload(
            wb_client,
            wb_subject,
            kind + "-restart.txt",
            (kind + " RESTART SOURCE").encode(),
            "text/plain",
            kind,
        )
        for kind in ("textbook", "assignment")
    ]
    tasks = BackgroundTasks()
    made = manual_index_build.create_build(
        sid,
        request_id=str(uuid.uuid4()),
        expected_catalog_revision=material_catalog.effective_materials(sid)[1],
        material_ids=[r["material_id"] for r in rows],
        index_types=["retrieval"],
        retrieval_budget=_budget(2),
        background_tasks=tasks,
    )
    original = manual_index_build._run_child

    async def interrupt_after_child(*args):
        await original(*args)
        raise asyncio.CancelledError

    with monkeypatch.context() as scoped:
        scoped.setattr(manual_index_build, "_run_child", interrupt_after_child)
        with pytest.raises(asyncio.CancelledError):
            asyncio.run(tasks())
    interrupted = manual_index_build.read_build(sid, made["build_id"])
    assert interrupted["job"]["status"] == "interrupted"
    assert len(embeddings.calls) == 1
    assert interrupted["budget"]["retrieval"]["wire_calls"] == 1
    resume_tasks = BackgroundTasks()
    resumed = manual_index_build.resume_build(
        sid,
        made["build_id"],
        request_id=str(uuid.uuid4()),
        retrieval_budget=_budget(2),
        background_tasks=resume_tasks,
    )
    assert len(embeddings.calls) == 1
    asyncio.run(resume_tasks())
    result = manual_index_build.read_build(sid, resumed["build_id"])
    assert result["coverage"]["retrieval"]["complete"] == 2, result
    assert result["budget"]["retrieval"]["wire_calls"] == 2 and len(embeddings.calls) == 2
