"""SL-06-01: authorized raw candidates and bounded subject fan-out."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from deeptutor.multi_user.context import reset_current_user
from deeptutor.services.rag.pipelines.llamaindex import retrievers
from deeptutor.services.rag.pipelines.llamaindex.pipeline import LlamaIndexPipeline
from deeptutor.services.rag.service import RAGService
from deeptutor.subjects import material_manifest, store
from deeptutor.subjects.learning import retrieval_sources
from tests.phase1 import helpers
from tests.phase1.test_p1_41 import _user


def _ready_kb(subject, kb_name: str, marker: str, kind: str = "textbook") -> Path:
    """Create a registered, source-consistent, ready library with no RAG index."""
    base = Path(subject.root) / "knowledge_bases"
    kb_dir = helpers.make_kb(base, kb_name, marker)
    materials = Path(subject.root) / "materials" / kind
    materials.mkdir(parents=True, exist_ok=True)
    for child in (kb_dir / "raw").iterdir():
        (materials / child.name).write_bytes(child.read_bytes())
    store.upsert_knowledge_record(
        subject.subject_id,
        {"kb_name": kb_name, "type": kind, "status": "ready"},
    )
    config_path = base / "kb_config.json"
    payload = json.loads(config_path.read_text(encoding="utf-8")) if config_path.exists() else {}
    entries = payload.setdefault("knowledge_bases", {})
    entries[kb_name] = {"status": "ready", "updated_at": "2026-11-07T00:00:00Z"}
    config_path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")

    files = material_manifest.source_files(kb_dir / "raw")
    material_manifest.save_manifest(
        kb_dir,
        material_manifest.build_manifest(
            subject_id=subject.subject_id, kb_name=kb_name, files=files
        ),
    )
    material_manifest.save_index_state(
        kb_dir,
        {
            "schema_version": 1,
            "subject_id": subject.subject_id,
            "kb_name": kb_name,
            "status": "ready",
            "fingerprint": material_manifest.fingerprint(files),
            "shape": material_manifest.shape(files),
            "documents": len(files),
            "task_id": None,
            "updated_at": "2026-11-07T00:00:00Z",
        },
    )
    return kb_dir


class FakeService:
    def __init__(self, signatures: dict[str, str]):
        self.signatures = signatures
        self.calls: list[tuple[str, str]] = []
        self.search_calls = 0

    async def search(self, *args, **kwargs):
        self.search_calls += 1
        raise AssertionError("subject fan-out must never call the answer/synthesis path")

    async def raw_candidates(self, query: str, kb_name: str, *, top_k: int = 15):
        self.calls.append((query, kb_name))
        marker = Path(self.signatures[kb_name]).name
        signature = "sig-" + "a" * 8 if self.signatures[kb_name] == "a" else "sig-" + "b" * 8
        return {
            "status": "ok",
            "provider": "llamaindex",
            "signature": signature,
            "generation": "gen-" + marker,
            "vector_available": True,
            "bm25_available": True,
            "degraded_reasons": [],
            "candidates": [
                {
                    "path": "vector",
                    "rank": 1,
                    "chunk_id": f"{kb_name}-v1",
                    "text": f"{marker} vector evidence",
                    "source_revision": f"matrev_{marker}@txtrev_{marker}@blk_1",
                    "material_id": f"mat_{marker}",
                    "block_id": "blk_1",
                    "generation": "gen-" + marker,
                },
                {
                    "path": "bm25",
                    "rank": 1,
                    "chunk_id": f"{kb_name}-b1",
                    "text": f"{marker} lexical evidence",
                    "source_revision": f"matrev_{marker}@txtrev_{marker}@blk_2",
                    "material_id": f"mat_{marker}",
                    "block_id": "blk_2",
                    "generation": "gen-" + marker,
                },
            ],
            "top_k": top_k,
        }


@pytest.mark.asyncio
async def test_same_name_cross_user_isolated_and_signatures_not_merged(sl01_runtime: Path):
    _, alice = _user("sl06-alice")
    try:
        a = SimpleNamespace(subject_id=store.create_subject("SL06 Alice")["id"])
        a.root = store.subject_dir(a.subject_id)
        _ready_kb(a, "shared-kb", "alice-marker", "textbook")
        _ready_kb(a, "second-kb", "alice-second", "ppt")
        # Different user, same display label and same KB name.
        _, bob = _user("sl06-bob")
        try:
            b = SimpleNamespace(subject_id=store.create_subject("SL06 Alice")["id"])
            b.root = store.subject_dir(b.subject_id)
            _ready_kb(b, "shared-kb", "bob-marker", "textbook")
        finally:
            reset_current_user(bob)
        _, bob_again = _user("sl06-bob")
        try:
            # Confirm Bob's tree is a distinct registered resource.
            assert store.get_subject(b.subject_id) is not None
        finally:
            reset_current_user(bob_again)

        fake = FakeService({"shared-kb": "a", "second-kb": "b"})
        result = await retrieval_sources.fetch_raw_candidates(
            a.subject_id,
            "energy",
            service_factory=lambda _base, _provider: fake,
        )
        assert fake.search_calls == 0
        assert result["synthesis_calls"] == 0
        assert result["queried_kb_count"] == 2
        assert result["registered_kb_count"] == 2
        assert {row["scope"]["kb_name"] for row in result["candidates"]} == {"shared-kb", "second-kb"}
        assert all(row["scope"]["subject_id"] == a.subject_id for row in result["candidates"])
        assert all(row["scope"]["owner_scope"].startswith("workspace_") for row in result["candidates"])
        assert all(row["generation"].startswith("gen-") for row in result["candidates"])
        assert all(row["source_revision"] for row in result["candidates"])
        assert "bob-marker" not in json.dumps(result, ensure_ascii=False)
        assert "multiple_embedding_signatures" in result["degraded_reasons"]
        assert {row["embedding_signature"] for row in result["candidates"]} == {
            "sig-" + "a" * 8,
            "sig-" + "b" * 8,
        }
    finally:
        reset_current_user(alice)


@pytest.mark.asyncio
async def test_not_ready_and_fanout_cap_are_explicit(sl01_runtime: Path):
    subject = helpers.make_subject(sl01_runtime, "SL06 limits")
    _ready_kb(subject, "one", "one-marker", "textbook")
    _ready_kb(subject, "two", "two-marker", "ppt")
    # A third registration without a ready index must not be queried.
    store.upsert_knowledge_record(
        subject.subject_id,
        {"kb_name": "not-ready", "type": "assignment", "status": "error"},
    )
    fake = FakeService({"one": "a", "two": "b"})
    result = await retrieval_sources.fetch_raw_candidates(
        subject.subject_id,
        "limit",
        max_kbs=1,
        service_factory=lambda _base, _provider: fake,
    )
    assert result["queried_kb_count"] == 1
    assert result["registered_kb_count"] == 3
    assert result["omitted_kb_count"] == 2
    assert "kb_limit:1" in result["degraded_reasons"]
    assert "not-ready" not in {row["kb_name"] for row in result["kbs"]}
    assert fake.calls[0][1] == "one"


@pytest.mark.asyncio
async def test_service_raw_adapter_does_not_call_search_or_create_index(tmp_path: Path, monkeypatch):
    class Pipeline:
        def __init__(self):
            self.search_calls = 0
            self.raw_calls = 0

        async def search(self, *args, **kwargs):
            self.search_calls += 1
            raise AssertionError("raw adapter must not use search")

        async def raw_candidates(self, query: str, kb_name: str, **kwargs):
            self.raw_calls += 1
            return {
                "status": "ok",
                "provider": "llamaindex",
                "signature": "sig",
                "generation": "gen",
                "vector_available": True,
                "bm25_available": False,
                "degraded_reasons": ["bm25_unavailable"],
                "candidates": [],
            }

    pipeline = Pipeline()
    service = RAGService(kb_base_dir=str(tmp_path), provider="llamaindex")
    service._pipelines["llamaindex"] = pipeline
    result = await service.raw_candidates("q", "kb")
    assert pipeline.raw_calls == 1
    assert pipeline.search_calls == 0
    assert result["provider"] == "llamaindex"
    assert result["degraded_reasons"] == ["bm25_unavailable"]


def test_ranked_retriever_paths_keep_separate_ranks_and_degrade(monkeypatch, tmp_path):
    class Retriever:
        def __init__(self, rows):
            self.rows = rows

        def retrieve(self, query):
            return [SimpleNamespace(node=SimpleNamespace(text=f"{query}-{name}"), score=score) for name, score in self.rows]

    class Index:
        def as_retriever(self, similarity_top_k):
            return Retriever([("v1", 0.9), ("v2", 0.1)])

    class PersistedBM25:
        @staticmethod
        def from_persist_dir(_path):
            return Retriever([("b1", 12.0)])

    (tmp_path / retrievers.BM25_PERSIST_DIRNAME).mkdir()
    monkeypatch.setattr(retrievers, "_import_bm25_retriever", lambda: PersistedBM25)
    result = retrievers.retrieve_ranked_paths(Index(), tmp_path, "q", top_k=5, query_embedding=[1.0])
    assert [row.node.text for row in result["vector"]] == ["q-v1", "q-v2"]
    assert [row.node.text for row in result["bm25"]] == ["q-b1"]
    assert result["vector_available"] and result["bm25_available"]
    assert result["degraded_reasons"] == []


def test_raw_candidate_requires_current_attribution():
    node = SimpleNamespace(
        score=0.7,
        node=SimpleNamespace(
            text="A precise source block.",
            node_id="node-1",
            metadata={
                "material_id": "mat_1",
                "block_id": "blk_1",
                "material_revision": "matrev_1",
                "text_revision": "txtrev_1",
                "effective_text_signature": "sig_1",
            },
        ),
    )
    row = LlamaIndexPipeline._raw_candidate(node, path="vector", rank=1, generation="gen_1")
    assert row is not None
    assert row["source_revision"] == "matrev_1@txtrev_1@blk_1"
    assert row["generation"] == "gen_1"
    assert row["path"] == "vector"
    assert row["rank"] == 1
    orphan = SimpleNamespace(node=SimpleNamespace(text="x", node_id="n", metadata={}), score=None)
    assert LlamaIndexPipeline._raw_candidate(orphan, path="vector", rank=1, generation="g") is None
    assert LlamaIndexPipeline._raw_candidate(
        SimpleNamespace(node=SimpleNamespace(text="", node_id="n", metadata={}), score=None),
        path="vector", rank=1, generation="g",
    ) is None


@pytest.mark.asyncio
async def test_missing_index_is_explicit_and_read_only(sl01_runtime: Path, monkeypatch):
    from deeptutor.services.rag.index_versioning import EmbeddingSignature
    import deeptutor.services.rag.pipelines.llamaindex.pipeline as pipeline_module

    monkeypatch.setattr(pipeline_module, "configure_llamaindex_settings", lambda _logger: None)
    monkeypatch.setattr(
        pipeline_module,
        "signature_from_embedding_config",
        lambda: EmbeddingSignature("fixture", "fixture-embed", 8, "", ""),
    )
    subject = helpers.make_subject(sl01_runtime, "SL06 no index")
    kb_dir = _ready_kb(subject, "ready-without-index", "no-index", "textbook")
    before = sorted(str(path.relative_to(kb_dir)) for path in kb_dir.rglob("*"))
    service = RAGService(kb_base_dir=str(Path(subject.root) / "knowledge_bases"), provider="llamaindex")
    result = await service.raw_candidates("anything", "ready-without-index")
    after = sorted(str(path.relative_to(kb_dir)) for path in kb_dir.rglob("*"))
    assert result["status"] == "unavailable"
    assert result["degraded_reasons"] == ["no_matching_index"]
    assert result["candidates"] == []
    assert before == after
    assert not any(path.name.startswith("version-") for path in kb_dir.iterdir())


@pytest.mark.asyncio
async def test_unconfigured_embedding_degrades_without_fallback(sl01_runtime: Path):
    subject = helpers.make_subject(sl01_runtime, "SL06 no embedding")
    _ready_kb(subject, "ready-without-index", "no-index", "textbook")
    service = RAGService(kb_base_dir=str(Path(subject.root) / "knowledge_bases"), provider="llamaindex")
    result = await service.raw_candidates("anything", "ready-without-index")
    assert result["status"] == "unavailable"
    assert result["degraded_reasons"] == ["no_matching_index"]
    assert result["candidates"] == []
