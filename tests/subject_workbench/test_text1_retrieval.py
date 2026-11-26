"""SUB-TEXT1 retrieval proof: edited text is the only text embedded/queryable."""

from __future__ import annotations

import asyncio
from pathlib import Path
import uuid

from deeptutor.subjects import material_manifest, material_text, workbench_indexing, workbench_jobs
from tests.phase1.helpers import FakeEmbeddingClient


def _install_embedding(monkeypatch, fake):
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


def _revision(client, subject):
    return client.get(f"/api/v1/subjects/{subject.subject_id}").json()["revision"]


def _upload(client, subject, text):
    response = client.post(
        f"/api/v1/subjects/{subject.subject_id}/materials/upload",
        files=[("files", ("formula.md", text.encode(), "text/markdown"))],
        data={
            "kind": "textbook",
            "request_id": str(uuid.uuid4()),
            "expected_revision": _revision(client, subject),
        },
    )
    assert response.status_code == 202, response.text
    from tests.subject_workbench.sd06_helpers import queue_retrieval
    return response.json()["materials"][0], queue_retrieval(subject.subject_id,response.json())['job']


def _run(client, subject, job_id):
    asyncio.run(workbench_indexing.run_index_job(subject.subject_id, job_id))
    job = workbench_jobs.read_job(subject.subject_id, job_id)
    assert job["status"] == "completed", job
    return job


def _preview(client, subject, material_id):
    response = client.get(
        f"/api/v1/subjects/{subject.subject_id}/materials/{material_id}/text-preview?limit=100"
    )
    assert response.status_code == 200, response.text
    return response.json()


def _query_raw(client, subject):
    return client.post(
        f"/api/v1/subjects/{subject.subject_id}/knowledge/textbook-kb/query",
        data={"query": "formula"},
    )


def _query(client, subject):
    response = _query_raw(client, subject)
    assert response.status_code == 200, response.text
    return response.json()["result"]


def _rebuild(client, subject):
    response = client.post(
        f"/api/v1/subjects/{subject.subject_id}/knowledge/textbook-kb/index-jobs",
        json={
            "request_id": str(uuid.uuid4()),
            "expected_revision": _revision(client, subject),
            "mode": "rebuild",
        },
    )
    assert response.status_code == 202, response.text
    body = response.json()
    assert body["noop"] is False
    return _run(client, subject, body["job"]["job_id"])


def test_edit_rebuild_uses_only_new_text_and_old_vectors_are_blocked(
    wb_client, wb_subject, no_worker, monkeypatch
):
    fake = FakeEmbeddingClient(dimensions=8)
    _install_embedding(monkeypatch, fake)
    material, job = _upload(wb_client, wb_subject, "OLD-FORMULA $x^2$ UNIQUE-OLD")
    _run(wb_client, wb_subject, job["job_id"])
    old_calls = [row for call in fake.calls for row in call.payload.get("texts", [])]
    old_text_digest = material_manifest.load_index_state(
        Path(wb_subject.knowledge_bases) / "textbook-kb",
        subject_id=wb_subject.subject_id,
        kb_name="textbook-kb",
    )["text_set_digest"]
    assert any("OLD-FORMULA" in row for row in old_calls)
    base = _preview(wb_client, wb_subject, material["material_id"])
    assert base["user_edited"] is False
    edited_text = "NEW-FORMULA $x^3$ UNIQUE-NEW"
    saved = wb_client.put(
        f"/api/v1/subjects/{wb_subject.subject_id}/materials/{material['material_id']}/text-revisions",
        json={
            "request_id": str(uuid.uuid4()),
            "expected_text_revision": base["text_revision"],
            "expected_material_revision": material["revision"],
            "base_signature": base["effective_text_signature"],
            "blocks": [{"id": base["blocks"][0]["id"], "text": edited_text, "source_block_id": base["blocks"][0]["source_block_id"]}],
        },
    )
    assert saved.status_code == 200, saved.text
    current = _preview(wb_client, wb_subject, material["material_id"])
    assert edited_text in "\n".join(row["text"] for row in current["blocks"])
    kb = Path(wb_subject.knowledge_bases) / "textbook-kb"
    files = material_manifest.source_files(kb / "raw")
    fingerprint = material_manifest.fingerprint(files)
    assert workbench_indexing.can_reuse_current_index(
        wb_subject.subject_id, "textbook-kb", expected_fingerprint=fingerprint
    ) is False
    # The old subject query route cannot fall back to the old vector.
    stale_response = _query_raw(wb_client, wb_subject)
    assert stale_response.status_code in (200, 409)
    if stale_response.status_code == 200:
        stale_query = stale_response.json()["result"]
        assert stale_query.get("needs_reindex") is True
        assert "OLD-FORMULA" not in str(stale_query)
    else:
        assert "not ready" in stale_response.text
        assert "OLD-FORMULA" not in stale_response.text
    chunks = wb_client.get(
        f"/api/v1/subjects/{wb_subject.subject_id}/materials/{material['material_id']}/retrieval-chunks"
    ).json()
    assert chunks["status"] == "unavailable"

    _rebuild(wb_client, wb_subject)
    new_calls = [row for call in fake.calls for row in call.payload.get("texts", [])]
    rebuild_calls = new_calls[len(old_calls):]
    assert rebuild_calls, "rebuild did not call embeddings"
    assert any("NEW-FORMULA" in row for row in rebuild_calls)
    assert all("OLD-FORMULA" not in row for row in rebuild_calls)
    # Exactly one node source document per material, not original + edited copy.
    state = material_manifest.load_index_state(
        kb, subject_id=wb_subject.subject_id, kb_name="textbook-kb"
    )
    assert state["status"] == "ready"
    assert state["documents"] == 1
    assert state["text_set_digest"]
    assert state["text_revisions"][material["material_id"]] == saved.json()["text_revision"]
    assert workbench_indexing.can_reuse_current_index(
        wb_subject.subject_id, "textbook-kb", expected_fingerprint=fingerprint
    ) is True
    fresh = _query(wb_client, wb_subject)
    assert "NEW-FORMULA" in str(fresh)
    assert "OLD-FORMULA" not in str(fresh)
    source = fresh["sources"][0]
    assert source["text_revision"] == saved.json()["text_revision"]
    assert source["effective_text_signature"] == saved.json()["effective_text_signature"]
    assert source["material_id"] == material["material_id"]
    chunks = wb_client.get(
        f"/api/v1/subjects/{wb_subject.subject_id}/materials/{material['material_id']}/retrieval-chunks"
    ).json()
    assert chunks["status"] == "available"
    assert chunks["items"][0]["text_revision"] == saved.json()["text_revision"]
    assert "NEW-FORMULA" in chunks["items"][0]["text"]

    # Even if a stale ready banner survived, the query boundary itself must
    # reject vectors whose text proof is older than the current revision.
    old_ready = dict(state)
    old_ready["status"] = "ready"
    old_ready["text_set_digest"] = old_text_digest
    old_ready["text_revisions"] = {material["material_id"]: base["text_revision"]}
    material_manifest.save_index_state(kb, old_ready)
    from deeptutor.services.rag.service import RAGService

    guarded = asyncio.run(
        RAGService(kb_base_dir=str(Path(wb_subject.knowledge_bases))).search(
            "formula", "textbook-kb"
        )
    )
    assert guarded.get("needs_reindex") is True
    assert guarded.get("sources") == []
    assert "NEW-FORMULA" not in str(guarded)

    # A second edit immediately invalidates the NOOP proof again.
    second_base = _preview(wb_client, wb_subject, material["material_id"])
    second = wb_client.put(
        f"/api/v1/subjects/{wb_subject.subject_id}/materials/{material['material_id']}/text-revisions",
        json={
            "request_id": str(uuid.uuid4()),
            "expected_text_revision": second_base["text_revision"],
            "expected_material_revision": material["revision"],
            "base_signature": second_base["effective_text_signature"],
            "blocks": [{"id": second_base["blocks"][0]["id"], "text": "THIRD-FORMULA $x^4$", "source_block_id": second_base["blocks"][0]["source_block_id"]}],
        },
    )
    assert second.status_code == 200, second.text
    assert workbench_indexing.can_reuse_current_index(
        wb_subject.subject_id, "textbook-kb", expected_fingerprint=fingerprint
    ) is False
    final_stale = _query_raw(wb_client, wb_subject)
    assert final_stale.status_code in (200, 409)
    assert "THIRD-FORMULA" not in final_stale.text
    assert "NEW-FORMULA" not in final_stale.text
    # State still names the last published text, not the new pointer.
    stored = material_manifest.load_index_state(
        kb, subject_id=wb_subject.subject_id, kb_name="textbook-kb"
    )
    assert stored["status"] == "error"
