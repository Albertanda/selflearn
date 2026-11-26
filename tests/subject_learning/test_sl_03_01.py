"""SL-03-01: real dependency registration and deterministic invalidation."""

from __future__ import annotations

from copy import deepcopy

from deeptutor.subjects.learning import dependencies as deps


def _block(block_id: str, text: str, *, page: int | None = None, source_id: str | None = None) -> dict:
    return {
        "id": block_id,
        "source_block_id": source_id,
        "text": text,
        "page": page,
        "slide": None,
        "mapping": "exact",
        "char_range": None,
        "source_range": None,
    }


def _source(material_id: str = "mat_source_1") -> dict:
    blocks = [
        _block("b1", "PAGE ONE definition $x^2$", page=1, source_id="src_1"),
        _block("b2", "PAGE TWO exercise $u_t=u_{xx}$", page=2, source_id="src_2"),
        _block("b3", "PAGE THREE condition $x \\in [0,1]$", page=3, source_id="src_3"),
        _block("b4", "PAGE FOUR continuation", page=4, source_id="src_4"),
        _block("b5", "PAGE FIVE boundary condition", page=5, source_id="src_5"),
        _block("b6", "PAGE SIX summary", page=6, source_id="src_6"),
    ]
    windows = [
        {"index": 0, "blocks": blocks[0:2], "context": []},
        {"index": 1, "blocks": blocks[2:4], "context": [blocks[1]]},
        {"index": 2, "blocks": blocks[4:6], "context": [blocks[3]]},
    ]
    return {
        "material_id": material_id,
        "sha256": "a" * 64,
        "text_revision": "txtrev_1",
        "effective_text_signature": "sig_text_1",
        "blocks": blocks,
        "windows": deepcopy(windows),
    }


def _question(material_id: str = "mat_source_1") -> dict:
    return {
        "question_id": "q_cross_page",
        "material_id": material_id,
        "text": "PAGE THREE condition $x \\in [0,1]$",
        "number": "1",
        "extraction_status": "complete",
        "source_refs": [
            {"block_id": "b3", "quote": "PAGE THREE condition $x \\in [0,1]$"},
        ],
    }


def _relation() -> dict:
    return {
        "from_question_id": "q_cross_page",
        "to_question_id": "q_cross_page_2",
        "predicate": "similar_to",
    }


def _graph(
    source: dict | None = None,
    *,
    model: str = "model-a",
    dimensions: int | None = 1024,
    index_text_revision: str | None = None,
    questions: list[dict] | None = None,
    relations: list[dict] | None = None,
) -> dict:
    source = source or _source()
    questions = questions if questions is not None else [_question(source["material_id"])]
    if len(questions) == 1:
        second = {
            **questions[0],
            "question_id": "q_cross_page_2",
            "number": "2",
            "text": "PAGE FOUR continuation",
            "source_refs": [{"block_id": "b4", "quote": "PAGE FOUR continuation"}],
        }
        questions = [*questions, second]
    index = {
        "scope": "subject:sl03",
        "model": model,
        "dimensions": dimensions,
        "chunk_algorithm": "chunk-v1",
        "parser_signature": "parser-v1",
    }
    graph = deps.build_work_graph(
        {"sources": [source]},
        model_fingerprint=model,
        strategy="study-extract-v1",
        max_output_tokens=4096,
        subject_id="sub_sl03",
        questions=questions,
        relations=relations if relations is not None else [_relation()],
        index=index,
    )
    if index_text_revision is not None:
        # Rebuild the index node with a changed text revision while leaving the
        # other nodes unchanged.
        for node in graph["nodes"]:
            if node["kind"] == "index_artifact":
                node["signature"] = deps.signature(
                    "index_artifact",
                    content={
                        "manifest": [
                            {
                                "material_id": source["material_id"],
                                "sha256": source["sha256"],
                                "text_revision": index_text_revision,
                                "effective_text_signature": source["effective_text_signature"],
                            }
                        ],
                        "chunk_algorithm": "chunk-v1",
                        "parser_signature": "parser-v1",
                    },
                    algorithm=deps.INDEX_ALGORITHM,
                    model=model,
                    dimensions=dimensions,
                    scope="subject:sl03",
                )
    return graph


def _kinds(rows: list[dict]) -> list[str]:
    return [row["kind"] for row in rows]


def test_one_edited_page_only_invalidates_its_window_and_cross_window_dependency():
    original = _source()
    changed = deepcopy(original)
    changed["blocks"][1]["text"] = "PAGE TWO edited exercise $u_t = a u_{xx}$"
    changed["text_revision"] = "txtrev_2"
    changed["windows"] = [
        {"index": 0, "blocks": changed["blocks"][0:2], "context": []},
        {"index": 1, "blocks": changed["blocks"][2:4], "context": [changed["blocks"][1]]},
        {"index": 2, "blocks": changed["blocks"][4:6], "context": [changed["blocks"][3]]},
    ]
    before = _graph(original)
    after = _graph(changed)
    plan = deps.invalidation_plan(before, after)
    run_ids = {row["unit_id"] for row in plan["run"]}
    reuse_ids = {row["unit_id"] for row in plan["reuse"]}
    run_windows = {
        node["unit_id"]
        for node in after["nodes"]
        if node["kind"] == "window" and node["unit_id"] in run_ids
    }
    windows = [node for node in after["nodes"] if node["kind"] == "window"]
    assert len(run_windows) == 2, plan
    # The next window changes because PAGE TWO is its real context.  The third
    # window is outside that closure and must be reusable.
    assert len(windows) == 3
    assert len(reuse_ids & {node["unit_id"] for node in windows}) == 1
    assert all(
        plan["reasons"][node["unit_id"]]["code"] in {"signature_changed", "dependency_changed"}
        for node in windows
        if node["unit_id"] in run_ids
    )
    assert plan["call_plan"]["llm"] >= 1
    assert plan["call_plan"]["parser"] == 0
    assert any(node["kind"] == "block" and node["unit_id"] in run_ids for node in after["nodes"])
    assert plan["reuse"], "unaffected artifacts must remain reusable"
    assert any(node["kind"] == "index_artifact" and node["unit_id"] in run_ids for node in after["nodes"])


def test_changed_model_refuses_window_and_index_reuse_and_dimension_refuses_index():
    base = _graph()
    model_change = deps.invalidation_plan(base, _graph(model="model-b"))
    assert "window" in set(_kinds(model_change["run"]))
    assert "index_artifact" in set(_kinds(model_change["run"]))
    assert model_change["call_plan"]["llm"] == 3
    assert model_change["call_plan"]["index"] == 1

    dimension_change = deps.invalidation_plan(base, _graph(dimensions=768))
    assert "window" not in set(_kinds(dimension_change["run"]))
    assert "index_artifact" in set(_kinds(dimension_change["run"]))
    assert dimension_change["call_plan"]["llm"] == 0
    assert dimension_change["call_plan"]["index"] == 1


def test_display_only_metadata_changes_have_zero_parse_embedding_and_llm_calls():
    source = _source()
    # Presentation metadata lives outside the graph.  Rebuilding from the same
    # source proves that a display name/note/group-order edit cannot invalidate
    # any source, window, embedding or index node.
    before = _graph(source)
    changed = deepcopy(source)
    changed["display_name"] = "renamed.pdf"
    changed["note"] = "a note"
    changed["item_position"] = 9
    after = _graph(changed)
    plan = deps.invalidation_plan(before, after)
    assert plan["run"] == []
    assert plan["invalid"] == []
    assert plan["call_plan"] == {"parser": 0, "embedding": 0, "llm": 0, "index": 0, "metadata": 0}
    assert plan["summary"]["display_only"] is True
    assert deps.display_change_plan(before)["call_plan"]["llm"] == 0


def test_delete_and_replace_invalidate_immediately_without_reusing_stale_questions_or_relations():
    before = _graph()
    after = deps.build_work_graph(
        {"sources": []},
        model_fingerprint="model-a",
        strategy="study-extract-v1",
        max_output_tokens=4096,
        subject_id="sub_sl03",
        questions=[],
        relations=[],
        index=None,
    )
    plan = deps.invalidation_plan(before, after)
    assert plan["reuse"] == []
    invalid_kinds = set(_kinds(plan["invalid"]))
    assert {"material", "block", "window", "question", "relation", "parent", "index_artifact"} <= invalid_kinds
    assert all(row["reason"] == "removed" for row in plan["invalid"])

    replacement = _source("mat_source_2")
    replacement["sha256"] = "b" * 64
    replaced = _graph(replacement, questions=[_question("mat_source_2")])
    plan = deps.invalidation_plan(before, replaced)
    assert not plan["reuse"], "a same-name replacement must not inherit old evidence"
    assert plan["invalid"]


def test_ids_ignore_array_position_and_reorder_does_not_change_signatures():
    source = _source()
    before = _graph(source)
    reordered = deepcopy(source)
    # Only the array order changes; the same windows keep their real content.
    reordered["windows"] = list(reversed(reordered["windows"]))
    after = _graph(reordered)
    before_ids = sorted(node["unit_id"] for node in before["nodes"])
    after_ids = sorted(node["unit_id"] for node in after["nodes"])
    assert before_ids == after_ids
    plan = deps.invalidation_plan(before, after)
    assert plan["run"] == []
    assert plan["summary"]["model_calls"] == 0


def test_window_checkpoint_signature_covers_text_context_model_and_token_budget():
    source = _source()
    material = {key: source[key] for key in ("material_id", "sha256", "text_revision", "effective_text_signature")}
    window = source["windows"][0]
    first = deps.window_signature(
        material,
        window,
        blocks=source["blocks"],
        model_fingerprint="model-a",
        strategy="study-extract-v1",
        max_output_tokens=4096,
        subject_id="sub_sl03",
    )
    repeated = deps.window_signature(
        material,
        window,
        blocks=source["blocks"],
        model_fingerprint="model-a",
        strategy="study-extract-v1",
        max_output_tokens=4096,
        subject_id="sub_sl03",
    )
    assert first == repeated
    changed = deepcopy(source)
    changed["windows"][0]["context"] = [changed["blocks"][2]]
    with_context = deps.window_signature(
        material,
        changed["windows"][0],
        blocks=changed["blocks"],
        model_fingerprint="model-a",
        strategy="study-extract-v1",
        max_output_tokens=4096,
        subject_id="sub_sl03",
    )
    assert with_context != first
    other_model = deps.window_signature(
        material,
        window,
        blocks=source["blocks"],
        model_fingerprint="model-b",
        strategy="study-extract-v1",
        max_output_tokens=4096,
        subject_id="sub_sl03",
    )
    assert other_model != first
    other_budget = deps.window_signature(
        material,
        window,
        blocks=source["blocks"],
        model_fingerprint="model-a",
        strategy="study-extract-v1",
        max_output_tokens=2048,
        subject_id="sub_sl03",
    )
    assert other_budget != first


def test_question_relation_and_index_dependencies_are_registered_with_real_edges():
    source = _source()
    graph = _graph(source)
    by_kind = {kind: [node for node in graph["nodes"] if node["kind"] == kind] for kind in ("question", "relation", "index_artifact", "parent")}
    assert len(by_kind["question"]) == 2
    assert by_kind["question"][0]["dependencies"]
    assert {row["unit_id"] for row in by_kind["relation"][0]["dependencies"]} == {
        node["unit_id"] for node in by_kind["question"]
    }
    assert len(by_kind["parent"]) == 1
    assert len(by_kind["parent"][0]["dependencies"]) == 3
    assert by_kind["index_artifact"][0]["dependencies"]


def test_index_artifact_reuse_requires_same_text_and_embedding_signature():
    base = _graph()
    same = _graph()
    assert deps.invalidation_plan(base, same)["run"] == []

    changed_text = _graph(index_text_revision="txtrev_2")
    plan = deps.invalidation_plan(base, changed_text)
    index_rows = [row for row in plan["run"] if row["kind"] == "index_artifact"]
    assert index_rows and plan["call_plan"]["index"] == 1

    changed_model = _graph(model="model-b")
    plan = deps.invalidation_plan(base, changed_model)
    assert any(row["kind"] == "index_artifact" for row in plan["run"])


def test_embedding_cache_key_changes_only_with_actual_embedding_inputs():
    first = deps.embedding_unit("same text", model="embed-a", dimensions=1024, scope="subject:sl03")
    same = deps.embedding_unit("same text", model="embed-a", dimensions=1024, scope="subject:sl03")
    other_dimension = deps.embedding_unit("same text", model="embed-a", dimensions=768, scope="subject:sl03")
    other_text = deps.embedding_unit("other text", model="embed-a", dimensions=1024, scope="subject:sl03")
    other_scope = deps.embedding_unit("same text", model="embed-a", dimensions=1024, scope="subject:other")
    assert first["unit_id"] == same["unit_id"]
    assert first["signature"] == same["signature"]
    assert first["unit_id"] != other_text["unit_id"]
    assert first["signature"] != other_dimension["signature"]
    assert first["signature"] != other_scope["signature"]


def test_1000_units_and_64_scopes_remain_a_bounded_dependency_plan():
    from deeptutor.subjects.learning import dependencies as deps

    def make_source(material_id: str, prefix: str, count: int) -> dict:
        blocks = [
            _block(f"{prefix}b{index}", f"{prefix} unit {index}", page=index + 1, source_id=f"{prefix}s{index}")
            for index in range(count)
        ]
        windows = [
            {"index": index, "blocks": [block], "context": []}
            for index, block in enumerate(blocks)
        ]
        return {
            "material_id": material_id,
            "sha256": "c" * 64,
            "text_revision": "txtrev_scale",
            "effective_text_signature": "sig_scale",
            "blocks": blocks,
            "windows": windows,
        }

    big = make_source("mat_scale", "u", 1000)
    before = deps.build_work_graph(
        {"sources": [big]},
        model_fingerprint="model-scale",
        strategy="study-extract-v1",
        max_output_tokens=4096,
        subject_id="sub_scale",
    )
    changed = deepcopy(big)
    changed["blocks"][500]["text"] = "u unit 500 changed"
    after = deps.build_work_graph(
        {"sources": [changed]},
        model_fingerprint="model-scale",
        strategy="study-extract-v1",
        max_output_tokens=4096,
        subject_id="sub_scale",
    )
    plan = deps.invalidation_plan(before, after)
    run_windows = [row for row in plan["run"] if row["kind"] == "window"]
    assert len(run_windows) == 1, plan["call_plan"]
    assert plan["call_plan"]["llm"] == 1
    assert sum(1 for row in plan["reuse"] if row["kind"] == "window") == 999

    scopes = [
        make_source(f"mat_scope_{index:02d}", f"scope{index:02d}_", 16)
        for index in range(64)
    ]
    graph = deps.build_work_graph(
        {"sources": scopes},
        model_fingerprint="model-scale",
        strategy="study-extract-v1",
        max_output_tokens=4096,
        subject_id="sub_scale",
    )
    assert len([row for row in graph["nodes"] if row["kind"] == "material"]) == 64
    assert len([row for row in graph["nodes"] if row["kind"] == "window"]) == 64 * 16
    assert graph["summary"]["nodes"] == len(graph["nodes"])
