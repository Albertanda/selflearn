"""Scale the real dependency planner and embedding cache; no model quality claim."""
import asyncio
from copy import deepcopy

from deeptutor.services.embedding.client import (
    reset_index_embedding_cache,
    set_index_embedding_cache,
)
from deeptutor.subjects.learning import dependencies
from tests.subject_learning.test_sl_03_02 import _embedding_client


def test_thousand_units_recompute_only_changed_embedding_and_dependency_closure(tmp_path):
    texts = [f"Synthetic lecture source unit {n}: method and conditions." for n in range(1000)]
    client, adapter = _embedding_client()
    token = set_index_embedding_cache(tmp_path / "cache")
    try:
        asyncio.run(client.embed(texts))
        assert sum(map(len, adapter.calls)) == 1000
        adapter.calls.clear()
        texts[421] += " Corrected boundary condition."
        asyncio.run(client.embed(texts))
        assert adapter.calls == [[texts[421]]]
        adapter.calls.clear()
        asyncio.run(client.embed(texts))
        assert adapter.calls == []
    finally:
        reset_index_embedding_cache(token)

    nodes = [{"unit_id": f"b{n}", "signature": f"s{n}", "kind": "block", "dependencies": []}
             for n in range(1000)]
    nodes += [{"unit_id": f"w{n}", "signature": f"ws{n}", "kind": "window",
               "dependencies": [{"unit_id": f"b{k}", "signature": f"s{k}"}
                                for k in range(n * 10, n * 10 + 10)]} for n in range(100)]
    nodes += [{"unit_id": f"p{n}", "signature": f"ps{n}", "kind": "parent",
               "dependencies": [{"unit_id": f"w{k}", "signature": f"ws{k}"}
                                for k in range(n * 10, n * 10 + 10)]} for n in range(10)]
    before = {"nodes": nodes}
    after = deepcopy(before)
    after["nodes"][421]["signature"] = "corrected"
    plan = dependencies.invalidation_plan(before, after)
    assert {row["unit_id"] for row in plan["run"]} == {"b421", "w42", "p4"}
    assert len(plan["reuse"]) == 1107
    # A completed rebuild records the new dependency signatures. Keeping the
    # stale edge would correctly ask the planner to rebuild again.
    after["nodes"][1042]["dependencies"][1]["signature"] = "corrected"
    after["nodes"][1042]["signature"] = "rebuilt-window"
    after["nodes"][1104]["dependencies"][2]["signature"] = "rebuilt-window"
    assert dependencies.invalidation_plan(after, after)["run"] == []
