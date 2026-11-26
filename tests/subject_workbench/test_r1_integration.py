"""SUB-R1 end-to-end: fail, retry without re-upload, search, delete, lose search."""

from __future__ import annotations

import asyncio
from pathlib import Path
import uuid

import pytest

from deeptutor.subjects import workbench_indexing, workbench_jobs
from tests.phase1.helpers import FakeEmbeddingClient


class ToggleEmbedding(FakeEmbeddingClient):
    def __init__(self, *, dimensions: int = 8) -> None:
        super().__init__(dimensions=dimensions)
        self.fail = True

    async def embed(self, texts, progress_callback=None, *, input_type=None):
        if self.fail:
            self._record(texts=[texts] if isinstance(texts, str) else list(texts), input_type=input_type)
            raise RuntimeError("injected embedding outage")
        return await super().embed(texts, progress_callback, input_type=input_type)


def _patch_embedding(monkeypatch, fake):
    from deeptutor.services.embedding.config import EmbeddingConfig

    cfg = EmbeddingConfig(
        model="stub-embedding",
        api_key="sk-fictitious",
        base_url="http://127.0.0.1:9/v1/embeddings",
        effective_url="http://127.0.0.1:9/v1/embeddings",
        binding="openai",
        provider_name="openai",
        provider_mode="standard",
        dim=8,
        send_dimensions=False,
    )
    monkeypatch.setattr("deeptutor.services.embedding.config.get_embedding_config", lambda: cfg)
    monkeypatch.setattr("deeptutor.services.embedding.get_embedding_config", lambda: cfg)
    monkeypatch.setattr("deeptutor.services.embedding.get_embedding_client", lambda *a, **k: fake)
    monkeypatch.setattr("deeptutor.services.embedding.client.get_embedding_client", lambda *a, **k: fake)
    monkeypatch.setattr(
        "deeptutor.services.rag.pipelines.llamaindex.embedding_adapter.get_embedding_config",
        lambda: cfg,
    )
    monkeypatch.setattr(
        "deeptutor.services.rag.pipelines.llamaindex.embedding_adapter.get_embedding_client",
        lambda *a, **k: fake,
    )
    from llama_index.core import Settings

    monkeypatch.setattr(Settings, "_embed_model", None, raising=False)


def test_failed_index_retry_recovers_actual_search_then_delete_kills_it(
    wb_client, wb_subject, no_worker, monkeypatch
):
    fake = ToggleEmbedding()
    _patch_embedding(monkeypatch, fake)
    filename = "概率论复习.txt"
    marker = "SUB-R1-UNIQUE-PROBABILITY-FACT-7C21"
    revision = wb_client.get(f"/api/v1/subjects/{wb_subject.subject_id}").json()["revision"]
    uploaded = wb_client.post(
        f"/api/v1/subjects/{wb_subject.subject_id}/materials/upload",
        files=[("files", (filename, f"{marker}：条件概率的定义。".encode(), "text/plain"))],
        data={"kind": "textbook", "request_id": str(uuid.uuid4()), "expected_revision": revision},
    )
    assert uploaded.status_code == 202, uploaded.text
    material = uploaded.json()["materials"][0]
    from tests.subject_workbench.sd06_helpers import queue_retrieval
    job = queue_retrieval(wb_subject.subject_id, uploaded.json())['job']

    asyncio.run(workbench_indexing.run_index_job(wb_subject.subject_id, job["job_id"]))
    failed = workbench_jobs.read_job(wb_subject.subject_id, job["job_id"])
    assert failed["status"] == "failed", failed
    blocked = wb_client.post(
        f"/api/v1/subjects/{wb_subject.subject_id}/knowledge/textbook-kb/query",
        data={"query": marker},
    )
    assert blocked.status_code in (409, 503)

    fake.fail = False
    retried = wb_client.post(
        f"/api/v1/subjects/{wb_subject.subject_id}/jobs/{job['job_id']}/retry",
        json={"request_id": str(uuid.uuid4()), "expected_revision": failed["revision"]},
    )
    assert retried.status_code == 202, retried.text
    new_job = retried.json()["job"]
    asyncio.run(workbench_indexing.run_index_job(wb_subject.subject_id, new_job["job_id"]))
    completed = workbench_jobs.read_job(wb_subject.subject_id, new_job["job_id"])
    assert completed["status"] == "completed", completed
    # The source file was not uploaded again.
    assert (Path(wb_subject.materials) / "textbook" / filename).is_file()
    query = wb_client.post(
        f"/api/v1/subjects/{wb_subject.subject_id}/knowledge/textbook-kb/query",
        data={"query": marker},
    )
    assert query.status_code == 200, query.text
    assert marker in str(query.json()["result"])

    chunks = wb_client.get(
        f"/api/v1/subjects/{wb_subject.subject_id}/materials/{material['material_id']}/retrieval-chunks"
    )
    assert chunks.json()["status"] == "available"
    assert marker in str(chunks.json()["items"])

    fresh = wb_client.get(f"/api/v1/subjects/{wb_subject.subject_id}/materials").json()["revision"]
    current = wb_client.get(
        f"/api/v1/subjects/{wb_subject.subject_id}/materials/{material['material_id']}"
    ).json()
    deleted = wb_client.request(
        "DELETE",
        f"/api/v1/subjects/{wb_subject.subject_id}/materials/{material['material_id']}",
        json={
            "request_id": str(uuid.uuid4()),
            "expected_revision": fresh,
            "expected_material_revision": current["revision"],
        },
    )
    assert deleted.status_code == 200, deleted.text
    assert deleted.json()["knowledge_state"] == "empty"
    after = wb_client.post(
        f"/api/v1/subjects/{wb_subject.subject_id}/knowledge/textbook-kb/query",
        data={"query": marker},
    )
    assert after.status_code == 409
    assert marker not in after.text
