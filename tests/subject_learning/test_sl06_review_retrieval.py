"""Regression checks for retrieval cache, range scope and raw rank paths."""
from types import SimpleNamespace

from deeptutor.services.rag.pipelines.llamaindex import retrievers
from deeptutor.subjects.learning import retrieval_snapshot as snapshots


def test_snapshot_reuses_generation_and_invalidates(monkeypatch):
    snapshots.clear_cache()
    state = {"generation": "one", "builds": 0}
    monkeypatch.setattr(snapshots, "_valid_subject", lambda _: None)
    monkeypatch.setattr(snapshots, "generation_for", lambda *a, **kw: state["generation"])
    def build(*a, **kw):
        state["builds"] += 1
        return {"generation_id": "different"}
    monkeypatch.setattr(snapshots, "build_snapshot", build)
    first = snapshots.get_snapshot("subject")
    assert snapshots.get_snapshot("subject") is first
    assert state["builds"] == 1
    state["generation"] = "two"
    assert snapshots.get_snapshot("subject")["generation_id"] == "two"
    assert state["builds"] == 2
    snapshots.clear_cache()


def test_chapter_binding_requires_whole_block():
    def binding(node, scope, validity="current"):
        return {"course_node_id": node, "source_scope": scope, "validity": validity}
    rows = [binding("whole", {"kind": "whole"}),
            binding("page", {"kind": "range", "locator": {"kind": "page", "page": 2}}),
            binding("part", {"kind": "range", "locator": {"kind": "text_range", "start": 1, "end": 3}}),
            binding("stale", {"kind": "whole"}, "stale")]
    nodes, partial = snapshots._block_nodes(rows, {"text": "abcd", "page": 2}, 1)
    assert nodes == ["page", "whole"]
    assert partial
    assert snapshots._block_nodes(rows, {"text": "abcd", "page": 1}, 2)[0] == ["whole"]


def test_raw_paths_never_build_bm25_or_query_unverified_vector(monkeypatch, tmp_path):
    class Index:
        docstore = SimpleNamespace(docs={"one": 1})
        def as_retriever(self, **kwargs):
            raise AssertionError("unverified vector queried")
    class BM25:
        @staticmethod
        def from_defaults(**kwargs):
            raise AssertionError("BM25 rebuilt during query")
    monkeypatch.setattr(retrievers, "_import_bm25_retriever", lambda: BM25)
    result = retrievers.retrieve_ranked_paths(Index(), tmp_path, "word", vector_enabled=False)
    assert result["vector"] == result["bm25"] == []
    assert set(result["degraded_reasons"]) == {"vector_unavailable", "bm25_unavailable"}


def test_raw_node_without_block_maps_only_unique_current_source():
    from deeptutor.services.rag.pipelines.llamaindex.pipeline import LlamaIndexPipeline
    from deeptutor.subjects.learning.retrieval_sources import map_raw_candidates
    metadata = {"material_id": "m", "material_revision": "r", "text_revision": "t", "effective_text_signature": "s"}
    node = SimpleNamespace(node=SimpleNamespace(text="unique passage", metadata=metadata, node_id="c"), score=0.2)
    raw = LlamaIndexPipeline._raw_candidate(node, path="vector", rank=1, generation="g")
    assert raw is not None and not raw["block_id"]
    raw["scope"] = {"subject_id": "sub", "owner_scope": "owner", "kb_ref": "ref", "kb_name": "kb"}
    material = {**metadata, "kb_ref": "ref", "kb_name": "kb"}
    unit = {"unit_id": "u", "material_id": "m", "block_id": "b", "text": "a unique passage here"}
    snapshot = {"subject_id": "sub", "owner_scope": "owner", "materials": {"m": material}, "units": [unit]}
    assert map_raw_candidates(snapshot, [raw], {"u"})[0]["vector"] == ["u"]
    snapshot["units"].append({**unit, "unit_id": "v", "block_id": "b2"})
    assert map_raw_candidates(snapshot, [raw], {"u"})[0]["vector"] == []
    snapshot["units"].pop()
    raw["text_revision"] = "old"
    assert map_raw_candidates(snapshot, [raw], {"u"})[0]["vector"] == []


def test_digest_cache_tracks_ctime_and_path(monkeypatch, tmp_path):
    import os

    from deeptutor.subjects import material_manifest
    first = tmp_path / "owner1" / "source"
    second = tmp_path / "owner2" / "source"
    first.parent.mkdir()
    second.parent.mkdir()
    first.write_text("abcd")
    second.write_text("abcd")
    material_manifest._DIGEST_CACHE.clear()
    original = material_manifest.os.open
    calls = []
    def counted(*args, **kwargs):
        calls.append(args[0])
        return original(*args, **kwargs)
    monkeypatch.setattr(material_manifest.os, "open", counted)
    digest = material_manifest._sha256_file(first)
    assert material_manifest._sha256_file(first) == digest
    assert len(calls) == 1
    assert material_manifest._sha256_file(second) == digest
    assert len(calls) == 2
    old = first.stat()
    first.write_text("wxyz")
    os.utime(first, ns=(old.st_atime_ns, old.st_mtime_ns))
    assert material_manifest._sha256_file(first) != digest
    assert len(calls) == 3


def test_raw_node_missing_effective_signature_is_rejected():
    from deeptutor.services.rag.pipelines.llamaindex.pipeline import LlamaIndexPipeline
    meta = {"material_id": "m", "block_id": "b", "material_revision": "r", "text_revision": "t"}
    node = SimpleNamespace(node=SimpleNamespace(text="source", metadata=meta), score=0.1)
    assert LlamaIndexPipeline._raw_candidate(node, path="vector", rank=1, generation="g") is None


def test_raw_executor_preserves_current_user(monkeypatch, tmp_path):
    import asyncio
    import logging
    import threading

    from deeptutor.multi_user.context import (
        get_current_user_or_none,
        reset_current_user,
        set_current_user,
    )
    from deeptutor.multi_user.models import CurrentUser, UserScope
    from deeptutor.services.rag.pipelines.llamaindex import pipeline as module

    storage_dir = tmp_path / "index"
    storage_dir.mkdir()
    (storage_dir / "docstore.json").write_text("{}")
    pipeline = object.__new__(module.LlamaIndexPipeline)
    pipeline.logger = logging.getLogger(__name__)
    pipeline.kb_base_dir = str(tmp_path)
    pipeline._signature_provider = lambda: None
    monkeypatch.setattr(pipeline, "_configure_settings", lambda: None)
    monkeypatch.setattr(module, "resolve_kb_dir", lambda *_: tmp_path)
    from deeptutor.services.rag import embedding_signature
    monkeypatch.setattr(embedding_signature, "resolve_unique_index_config", lambda *_: (storage_dir, None, "embedding_identity_unavailable"))
    main_thread = threading.get_ident()
    seen = []
    def retrieve(*args, **kwargs):
        seen.append((get_current_user_or_none(), threading.get_ident()))
        return {"vector": [], "bm25": [], "degraded_reasons": []}
    monkeypatch.setattr(module.storage, "retrieve_ranked_nodes", retrieve)
    user = CurrentUser(id="user-a", username="a", role="user", scope=UserScope(kind="user", user_id="user-a", root=tmp_path))
    token = set_current_user(user)
    try:
        result = asyncio.run(pipeline.raw_candidates("query", "kb"))
    finally:
        reset_current_user(token)
    assert result["status"] == "empty"
    assert seen == [(user, seen[0][1])]
    assert seen[0][1] != main_thread


def test_original_index_models_and_owner_catalog_are_bound(monkeypatch, tmp_path):
    import asyncio
    import json
    import logging

    from llama_index.core import Settings

    from deeptutor.multi_user import paths
    from deeptutor.services.embedding import client
    from deeptutor.services.embedding.config import EmbeddingConfig
    from deeptutor.services.rag.embedding_signature import (
        resolve_unique_index_config,
        signature_from_config,
    )
    from deeptutor.services.rag.pipelines.llamaindex import pipeline as module

    catalog_path = tmp_path / "owner-a" / "model_catalog.json"
    catalog_path.parent.mkdir()
    def profile(name, dim):
        return {"id": name, "binding": "openai", "api_key": "fixture", "base_url": "https://fixture.invalid/v1/embeddings", "models": [{"id": name, "model": name, "dimension": dim}]}
    a, b = profile("model-a", 2), profile("model-b", 3)
    catalog = {"services": {"embedding": {"profiles": [a, b], "active_profile_id": "model-b", "active_model_id": "model-b"}}}
    catalog_path.write_text(json.dumps(catalog))
    def make_kb(name, dim):
        kb = tmp_path / name
        version = kb / "version-1"
        version.mkdir(parents=True)
        (version / "docstore.json").write_text("{}")
        cfg = EmbeddingConfig(model=name, api_key="fixture", binding="openai", base_url="https://fixture.invalid/v1/embeddings", effective_url="https://fixture.invalid/v1/embeddings", dim=dim)
        sig = signature_from_config(cfg)
        from dataclasses import asdict
        (version / "meta.json").write_text(json.dumps({**asdict(sig), "signature": sig.hash()}))
        return kb
    first, second = make_kb("model-a", 2), make_kb("model-b", 3)
    monkeypatch.setattr(paths, "get_current_path_service", lambda: SimpleNamespace(get_settings_file=lambda _: catalog_path))
    monkeypatch.setattr(module, "resolve_kb_dir", lambda _base, name: tmp_path / name)
    captured = []
    class FakeClient:
        def __init__(self, config):
            self.config = config
        async def embed(self, texts, **kwargs):
            return [[1.0] * self.config.dim]
    monkeypatch.setattr(client, "EmbeddingClient", FakeClient)
    def ranked(path, query, **kwargs):
        captured.append((path.parent.name, kwargs["query_embedding"]))
        return {"vector": [], "bm25": [], "degraded_reasons": []}
    monkeypatch.setattr(module.storage, "retrieve_ranked_nodes", ranked)
    p = object.__new__(module.LlamaIndexPipeline)
    p.logger = logging.getLogger(__name__)
    p.kb_base_dir = str(tmp_path)
    p._signature_provider = lambda: None
    original_default = Settings._embed_model
    asyncio.run(p.raw_candidates("word", "model-a"))
    asyncio.run(p.raw_candidates("word", "model-b"))
    assert captured == [("model-a", [1.0, 1.0]), ("model-b", [1.0, 1.0, 1.0])]
    assert Settings._embed_model is original_default
    assert json.loads(catalog_path.read_text()) == catalog
    assert resolve_unique_index_config(first, {"services": {"embedding": {"profiles": [b]}}})[1] is None
    duplicate = {"services": {"embedding": {"profiles": [a, {**a, "id": "other"}]}}}
    assert resolve_unique_index_config(first, duplicate)[2] == "embedding_identity_ambiguous"
    (first / "version-2").mkdir()
    (first / "version-2" / "docstore.json").write_text("{}")
    assert resolve_unique_index_config(first, catalog)[2] == "index_identity_ambiguous"
    bad = tmp_path / "bad"
    bad.mkdir()
    (bad / "version-1").symlink_to(second / "version-1", target_is_directory=True)
    assert resolve_unique_index_config(bad, catalog)[1] is None
    meta = second / "version-1" / "meta.json"
    meta.write_text('{"signature": "incorrect"}')
    assert resolve_unique_index_config(second, catalog)[2] == "index_signature_unavailable"


def test_raw_index_requires_explicit_query_vector(tmp_path):
    from llama_index.core import VectorStoreIndex
    from llama_index.core.embeddings import MockEmbedding
    from llama_index.core.schema import TextNode

    from deeptutor.services.rag.pipelines.llamaindex import storage
    node = TextNode(text="fixture source", embedding=[1.0, 0.0])
    index = VectorStoreIndex([node], embed_model=MockEmbedding(embed_dim=2))
    index.storage_context.persist(persist_dir=str(tmp_path))
    loaded = storage._raw_index(tmp_path)
    import pytest
    with pytest.raises(RuntimeError, match="implicit embedding forbidden"):
        loaded.as_retriever(similarity_top_k=1).retrieve("fixture")
    ranked = storage.retrieve_ranked_nodes(tmp_path, "fixture", query_embedding=[1.0, 0.0])
    assert ranked["vector_available"]
    assert ranked["vector"][0].node.text == "fixture source"


def test_raw_owner_cannot_use_other_owners_catalog(monkeypatch, tmp_path):
    import asyncio
    from dataclasses import asdict
    import json
    import logging

    from deeptutor.multi_user import paths
    from deeptutor.multi_user.context import (
        get_current_user_or_none,
        reset_current_user,
        set_current_user,
    )
    from deeptutor.multi_user.models import CurrentUser, UserScope
    from deeptutor.services.embedding.config import EmbeddingConfig
    from deeptutor.services.rag.embedding_signature import signature_from_config
    from deeptutor.services.rag.pipelines.llamaindex import pipeline as module

    kb = tmp_path / "kb"
    version = kb / "version-1"
    version.mkdir(parents=True)
    (version / "docstore.json").write_text("{}")
    url = "https://fixture.invalid/v1/embeddings"
    sig = signature_from_config(EmbeddingConfig(model="model-a", api_key="key-a", binding="openai", base_url=url, effective_url=url, dim=2))
    (version / "meta.json").write_text(json.dumps({**asdict(sig), "signature": sig.hash()}))
    cat_a = tmp_path / "a.json"
    cat_a.write_text(json.dumps({"services": {"embedding": {"profiles": [{"id": "a", "binding": "openai", "base_url": url, "api_key": "key-a", "models": [{"id": "a", "model": "model-a", "dimension": 2}]}]}}}))
    cat_b = tmp_path / "b.json"
    cat_b.write_text(json.dumps({"services": {"embedding": {"profiles": []}}}))
    monkeypatch.setattr(paths, "get_current_path_service", lambda: SimpleNamespace(get_settings_file=lambda _: cat_a if get_current_user_or_none().id == "a" else cat_b))
    monkeypatch.setattr(module, "resolve_kb_dir", lambda *_: kb)
    seen = []
    monkeypatch.setattr(module.storage, "retrieve_ranked_nodes", lambda _path, _query, **kw: seen.append(kw) or {"vector": [], "bm25": [], "degraded_reasons": []})
    user = CurrentUser(id="b", username="b", role="user", scope=UserScope(kind="user", user_id="b", root=tmp_path))
    p = object.__new__(module.LlamaIndexPipeline)
    p.logger = logging.getLogger(__name__)
    p.kb_base_dir = str(tmp_path)
    token = set_current_user(user)
    try:
        result = asyncio.run(p.raw_candidates("word", "kb"))
    finally:
        reset_current_user(token)
    assert "embedding_identity_unavailable" in result["degraded_reasons"]
    assert seen[0]["vector_enabled"] is False
    assert seen[0]["query_embedding"] is None


def test_custom_gateway_signature_matches_and_keeps_catalog_context(tmp_path, monkeypatch):
    from dataclasses import asdict
    import json

    from deeptutor.services.config import provider_runtime
    from deeptutor.services.embedding.config import EmbeddingConfig
    from deeptutor.services.rag.embedding_signature import (
        resolve_unique_index_config,
        signature_from_config,
    )
    url = "https://school.invalid/embeddings"
    version = tmp_path / "version-1"
    version.mkdir()
    (version / "docstore.json").write_text("{}")
    signature = signature_from_config(EmbeddingConfig(model="school-model", api_key="fixture", binding="custom", base_url=url, effective_url=url, dim=2))
    (version / "meta.json").write_text(json.dumps({**asdict(signature), "signature": signature.hash()}))
    profile = {"id": "p", "binding": "custom", "base_url": url, "api_key": "fixture", "models": [{"id": "m", "model": "school-model", "dimension": 2}]}
    catalog = {"custom_providers": {"school": {"enabled": True}}, "services": {"llm": {"preserve": True}, "embedding": {"profiles": [profile]}}}
    original = provider_runtime.resolve_embedding_runtime_config
    def inspect(loaded):
        assert loaded["custom_providers"] == catalog["custom_providers"]
        assert loaded["services"]["llm"] == catalog["services"]["llm"]
        return original(loaded)
    monkeypatch.setattr(provider_runtime, "resolve_embedding_runtime_config", inspect)
    _, config, reason = resolve_unique_index_config(tmp_path, catalog)
    assert reason == ""
    assert signature_from_config(config) == signature


def test_raw_deadline_prevents_late_embedding(monkeypatch, tmp_path):
    import asyncio
    import logging
    import time

    from deeptutor.services.embedding import client
    from deeptutor.services.embedding.config import EmbeddingConfig
    from deeptutor.services.rag import embedding_signature
    from deeptutor.services.rag.pipelines.llamaindex import pipeline as module
    version = tmp_path / "version-1"
    version.mkdir()
    (version / "docstore.json").write_text("{}")
    cfg = EmbeddingConfig(model="m", api_key="key", binding="custom", base_url="https://fixture.invalid", dim=2)
    monkeypatch.setattr(embedding_signature, "resolve_unique_index_config", lambda *_: (version, cfg, ""))
    monkeypatch.setattr(module, "resolve_kb_dir", lambda *_: tmp_path)
    monkeypatch.setattr(client, "EmbeddingClient", lambda *_: (_ for _ in ()).throw(AssertionError("late embedding started")))
    p = object.__new__(module.LlamaIndexPipeline)
    p.logger = logging.getLogger(__name__)
    p.kb_base_dir = str(tmp_path)
    result = asyncio.run(p.raw_candidates("word", "kb", deadline_monotonic=time.monotonic() - 1))
    assert result["degraded_reasons"] == ["retrieval_timeout"]
