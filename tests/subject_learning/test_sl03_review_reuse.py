"""Coordinator regressions for the actual extraction and embedding reuse boundaries."""
import asyncio
from copy import deepcopy
import json

import pytest

from deeptutor.services.embedding.client import index_embedding_cache_stats, reset_index_embedding_cache, set_index_embedding_cache
from deeptutor.subjects.learning import checkpoints, dependencies
from tests.subject_learning.test_sl_03_02 import _embedding_client


def test_endpoint_is_a_cache_boundary_and_nested_scope_restores_stats(tmp_path):
    client, adapter = _embedding_client()
    outer = set_index_embedding_cache(tmp_path / "first")
    try:
        asyncio.run(client.embed(["same"]))
        client.config.effective_url = "http://127.0.0.1:12345/v1/embeddings"
        asyncio.run(client.embed(["same"]))
        inner = set_index_embedding_cache(tmp_path / "second")
        try:
            asyncio.run(client.embed(["same"]))
        finally:
            reset_index_embedding_cache(inner)
        assert adapter.calls == [["same"]] * 3
        assert index_embedding_cache_stats()["wire_texts"] == 2
    finally:
        reset_index_embedding_cache(outer)


def test_corrupt_vector_is_recomputed_and_duplicate_inputs_keep_order(tmp_path):
    client, adapter = _embedding_client()
    token = set_index_embedding_cache(tmp_path)
    try:
        answers = asyncio.run(client.embed(["a", "bigger", "a"]))
        assert answers[0] == answers[2] != answers[1]
        assert adapter.calls == [["a", "bigger"]]
        for path in tmp_path.rglob("*.json"):
            path.write_text(path.read_text().replace("1.0", "999.0"))
        assert asyncio.run(client.embed(["a", "bigger"])) == answers[:2]
        assert adapter.calls == [["a", "bigger"], ["a", "bigger"]]
    finally:
        reset_index_embedding_cache(token)


def test_real_llamaindex_chunks_preserve_citations_and_reuse_unchanged_input(tmp_path):
    from llama_index.core.node_parser import SentenceSplitter
    from llama_index.core.schema import MetadataMode
    from deeptutor.services.rag.pipelines.llamaindex.document_loader import LlamaIndexDocumentLoader

    loader = LlamaIndexDocumentLoader()
    path = tmp_path / "course.pdf"
    paragraphs = [("Word " * 45) + f"lecture {n}." for n in range(12)]
    # Deterministic offline tokenizer, actual LlamaIndex splitting and metadata types.
    splitter = SentenceSplitter(chunk_size=125, chunk_overlap=0, tokenizer=str.split)
    def chunks(revision):
        entry = {"text": "\n\n".join(paragraphs), "skip_parse": True,
                 "text_revision": revision, "effective_text_signature": revision,
                 "material_revision": revision, "material_id": "material-u"}
        docs = asyncio.run(loader.load([str(path)], effective_texts={path.name: entry}))
        nodes = splitter.get_nodes_from_documents(docs)
        assert all(node.metadata["text_revision"] == revision for node in nodes)
        return [node.get_content(metadata_mode=MetadataMode.EMBED) for node in nodes]

    client, adapter = _embedding_client()
    token = set_index_embedding_cache(tmp_path / "cache")
    try:
        first = chunks("revision-A")
        asyncio.run(client.embed(first))
        adapter.calls.clear()
        paragraphs[4] = paragraphs[4].replace("lecture", "changed")
        after = chunks("revision-B")
        asyncio.run(client.embed(after))
        assert len(first) >= 4
        assert set(after) - set(first) == {item for batch in adapter.calls for item in batch}
        assert sum(map(len, adapter.calls)) == 1
    finally:
        reset_index_embedding_cache(token)


def test_forced_and_orphan_dependencies_propagate_to_the_entire_closure():
    graph = {"nodes": [
        {"unit_id": name, "signature": name, "kind": kind,
         "dependencies": [{"unit_id": parent, "signature": parent} for parent in parents]}
        for name, kind, parents in [("b", "block", []), ("w", "window", ["b"]), ("p", "parent", ["w"])]
    ]}
    assert dependencies.display_change_plan(graph)["summary"]["changed_content_units"] == 0
    assert {r["unit_id"] for r in dependencies.invalidation_plan(graph, graph, force=["b"])["run"]} == {"b", "w", "p"}
    after = deepcopy(graph)
    after["nodes"].pop(0)
    result = dependencies.invalidation_plan(graph, after)
    assert {r["unit_id"] for r in result["run"]} == {"w", "p"}
    assert not result["reuse"]


def test_contract_question_edit_and_typed_relations_do_not_collide():
    args = dict(material_id="material", block_nodes={})
    question = {"id": "q", "statement_parts": [{"text": "first statement"}], "source_refs": []}
    old = dependencies.question_unit(question, **args)
    question["statement_parts"][0]["text"] = "corrected statement"
    new = dependencies.question_unit(question, **args)
    assert old["unit_id"] == new["unit_id"] and old["signature"] != new["signature"]
    relation = {"predicate": "uses", "from": {"kind": "question", "id": "q"}, "to": {"kind": "concept", "id": "a"}}
    first = dependencies.relation_unit(relation, question_nodes={"q": old})
    relation["to"]["id"] = "b"
    second = dependencies.relation_unit(relation, question_nodes={"q": new})
    assert first["unit_id"] != second["unit_id"]
    assert second["dependencies"] == [{"unit_id": new["unit_id"], "signature": new["signature"]}]


@pytest.mark.parametrize("bad_deps", [False, 7, "bad", [{}], None])
def test_malformed_checkpoint_recomputes(monkeypatch, tmp_path, bad_deps):
    monkeypatch.setattr(checkpoints, "_root", lambda _: tmp_path)
    sig = "sig_" + "2" * 64
    checkpoints.write_window("subject", sig, {}, model_fingerprint="m", strategy="s")
    path = checkpoints.window_path("subject", sig)
    row = json.loads(path.read_text())
    row["dependencies"] = bad_deps
    path.write_text(json.dumps(row))
    assert checkpoints.read_window("subject", sig, dependencies=[]) is None
