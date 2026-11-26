"""SUB-R1-04: actual local LlamaIndex build with a deterministic embedding fake."""

from __future__ import annotations

import asyncio
from pathlib import Path
import uuid

import pytest

from deeptutor.subjects import workbench_indexing, workbench_jobs
from tests.phase1 import helpers
from tests.phase1.helpers import FakeEmbeddingClient


@pytest.mark.parametrize("declared_dim", [8, 0])
def test_actual_llamaindex_retrieval_hits_uploaded_text(
    wb_client, wb_subject, no_worker, monkeypatch, declared_dim
):
    from deeptutor.services.embedding.config import EmbeddingConfig

    fake = FakeEmbeddingClient(dimensions=8)
    cfg = EmbeddingConfig(
        model="stub-embedding",
        api_key="sk-fictitious",
        base_url="http://127.0.0.1:9/v1/embeddings",
        effective_url="http://127.0.0.1:9/v1/embeddings",
        binding="openai",
        provider_name="openai",
        provider_mode="standard",
        dim=declared_dim,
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

    revision = wb_client.get(f"/api/v1/subjects/{wb_subject.subject_id}").json()["revision"]
    response = wb_client.post(
        f"/api/v1/subjects/{wb_subject.subject_id}/materials/upload",
        files=[("files", ("lecture.txt", b"UNIQUE-LOCAL-RETRIEVAL-FACT-9F3A", "text/plain"))],
        data={"kind": "textbook", "request_id": str(uuid.uuid4()), "expected_revision": revision},
    )
    assert response.status_code == 202, response.text
    from tests.subject_workbench.sd06_helpers import queue_retrieval
    job = queue_retrieval(wb_subject.subject_id, response.json())['job']
    asyncio.run(workbench_indexing.run_index_job(wb_subject.subject_id, job["job_id"]))
    stored = workbench_jobs.read_job(wb_subject.subject_id, job["job_id"])
    assert stored["status"] == "completed", stored
    assert fake.calls, "actual indexer never called the embedding fake"
    query = wb_client.post(
        f"/api/v1/subjects/{wb_subject.subject_id}/knowledge/textbook-kb/query",
        data={"query": "UNIQUE-LOCAL-RETRIEVAL-FACT-9F3A"},
    )
    assert query.status_code == 200, query.text
    payload = query.json()["result"]
    assert "UNIQUE-LOCAL-RETRIEVAL-FACT-9F3A" in str(payload), payload
    material = response.json()["materials"][0]
    assert payload["sources"][0]["material_id"] == material["material_id"]
    assert payload["sources"][0]["material_revision"] == material["revision"]
    assert payload["sources"][0]["block_id"].startswith("blk_")
    chunks = wb_client.get(
        f"/api/v1/subjects/{wb_subject.subject_id}/materials/{material['material_id']}/retrieval-chunks"
    )
    assert chunks.status_code == 200
    chunk = chunks.json()["items"][0]
    assert chunk["material_id"] == material["material_id"]
    assert chunk["material_revision"] == material["revision"]
    assert chunk["artifact_sha256"] == material["sha256"]
    if declared_dim == 0:
        # The unknown catalog hint stayed unknown; the actual vectors supplied
        # their real dimension and the index still passed persistence checks.
        assert (Path(wb_subject.knowledge_bases) / "textbook-kb" / "version-1" / "docstore.json").is_file()


def test_mixed_or_invalid_vector_dimensions_fail_explicitly():
    from deeptutor.services.embedding.validation import validate_embedding_batch

    validate_embedding_batch([[0.1] * 8 + [0.2]], expected_count=1)
    with pytest.raises(ValueError, match="inconsistent vector dimensions"):
        validate_embedding_batch([[0.1] * 8, [0.2] * 7], expected_count=2)
    with pytest.raises(ValueError, match="invalid vector"):
        validate_embedding_batch([[0.1, None, 0.2]], expected_count=1)
    with pytest.raises(ValueError, match="empty"):
        validate_embedding_batch([[]], expected_count=1)


@pytest.mark.parametrize("declared_dim", [8])
def test_noop_requires_source_parser_and_embedding_identity(
    wb_client, wb_subject, no_worker, monkeypatch, declared_dim
):
    from deeptutor.services.embedding.config import EmbeddingConfig
    from deeptutor.subjects import material_manifest
    from tests.phase1.helpers import FakeEmbeddingClient

    cfg = EmbeddingConfig(
        model="stub-embedding",
        api_key="sk-fictitious",
        base_url="http://127.0.0.1:9/v1/embeddings",
        effective_url="http://127.0.0.1:9/v1/embeddings",
        binding="openai",
        provider_name="openai",
        provider_mode="standard",
        dim=declared_dim,
        send_dimensions=False,
    )
    fake = FakeEmbeddingClient(dimensions=8)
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
    revision = wb_client.get(f"/api/v1/subjects/{wb_subject.subject_id}").json()["revision"]
    uploaded = wb_client.post(
        f"/api/v1/subjects/{wb_subject.subject_id}/materials/upload",
        files=[("files", ("noop.txt", b"NOOP SOURCE TEXT", "text/plain"))],
        data={"kind": "textbook", "request_id": str(uuid.uuid4()), "expected_revision": revision},
    )
    assert uploaded.status_code == 202
    from tests.subject_workbench.sd06_helpers import queue_retrieval
    job = queue_retrieval(wb_subject.subject_id, uploaded.json())['job']
    asyncio.run(workbench_indexing.run_index_job(wb_subject.subject_id, job["job_id"]))
    assert workbench_jobs.read_job(wb_subject.subject_id, job["job_id"])["status"] == "completed"
    kb = Path(wb_subject.knowledge_bases) / "textbook-kb"
    files = material_manifest.source_files(kb / "raw")
    fingerprint = material_manifest.fingerprint(files)
    assert workbench_indexing.can_reuse_current_index(
        wb_subject.subject_id, "textbook-kb", expected_fingerprint=fingerprint
    ) is True
    # Same embedding version but a different parser identity is not a NOOP.
    state = material_manifest.load_index_state(
        kb, subject_id=wb_subject.subject_id, kb_name="textbook-kb"
    )
    assert state.get("parser_signature")
    state["parser_signature"] = "different-parser"
    material_manifest.save_index_state(kb, state)
    assert workbench_indexing.can_reuse_current_index(
        wb_subject.subject_id, "textbook-kb", expected_fingerprint=fingerprint
    ) is False
    # Restore parser identity, then change the source fingerprint.
    state["parser_signature"] = workbench_indexing.active_parser_signature()
    material_manifest.save_index_state(kb, state)
    assert workbench_indexing.can_reuse_current_index(
        wb_subject.subject_id, "textbook-kb", expected_fingerprint="0" * 64
    ) is False
