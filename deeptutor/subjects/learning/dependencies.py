"""C06 dependency graph, content signatures and incremental invalidation.

This module is deliberately pure: it never parses a file, calls a provider or
writes a cache.  Callers persist the returned plan/checkpoints with their
existing storage and workers.  The same helpers are used by the learning
window checkpoint and by the subject retrieval-index cache so a display-only
change can never be mistaken for new source work.

Design rules
------------
* Unit ids are content/identity addressed.  A list position is not part of any
  id, so inserting an unrelated block cannot renumber the work that follows it.
* A signature covers the actual prompt/input content, the exact algorithm
  version and every model/dimension/strategy field that changes output.
* Dependencies are explicit and carry the *signature seen at build time*.  A
  reused artifact is valid only when all recorded dependencies still match.
* A removed source is invalid immediately: it produces no reusable node and
  every node that depended on it is invalidated, even if its own old bytes are
  still on disk.
"""

from __future__ import annotations

from collections import defaultdict, deque
import hashlib
import json
from typing import Any, Iterable, Mapping, Sequence

SCHEMA_VERSION = 1
DEPENDENCY_VERSION = "sl03-dependencies-v1"
BLOCK_ALGORITHM = "source-block-v1"
WINDOW_ALGORITHM = "study-window-v1"
QUESTION_ALGORITHM = "study-question-v1"
RELATION_ALGORITHM = "study-relation-v1"
EMBEDDING_ALGORITHM = "llamaindex-embedding-v1"
INDEX_ALGORITHM = "subject-index-v1"

#: Node kinds that represent a paid/model or expensive deterministic artifact.
MODEL_WORK_KINDS = frozenset({"window", "embedding"})
ARTIFACT_KINDS = frozenset({"index_artifact", "parent"})
RUN_KINDS = frozenset({"window", "embedding", "index_artifact"})


def canonical_json(value: Any) -> str:
    return json.dumps(
        value,
        ensure_ascii=False,
        separators=(",", ":"),
        sort_keys=True,
        allow_nan=False,
    )


def content_hash(value: Any) -> str:
    return hashlib.sha256(canonical_json(value).encode("utf-8")).hexdigest()


def stable_id(kind: str, *parts: Any) -> str:
    """Return an opaque, position-independent id for one logical unit."""
    prefix = "".join(ch for ch in str(kind).lower() if ch.isalnum())[:6] or "unit"
    digest = content_hash({"kind": str(kind), "parts": list(parts)})
    return f"{prefix}_{digest[:32]}"


def signature(
    kind: str,
    *,
    content: Any,
    algorithm: str,
    model: str | None = None,
    dimensions: int | None = None,
    scope: str | None = None,
    dependencies: Sequence[Mapping[str, Any]] = (),
) -> str:
    """One canonical work signature.

    ``dependencies`` must be ``[{unit_id, signature}, ...]``.  Signatures are
    sorted by unit id so graph traversal order does not affect reuse.
    """
    dep_rows = sorted(
        (
            {
                "unit_id": str(row["unit_id"]),
                "signature": str(row["signature"]),
            }
            for row in dependencies
            if isinstance(row, Mapping)
        ),
        key=lambda row: row["unit_id"],
    )
    payload = {
        "schema_version": SCHEMA_VERSION,
        "dependency_version": DEPENDENCY_VERSION,
        "kind": str(kind),
        "algorithm": str(algorithm),
        "model": str(model or ""),
        "dimensions": int(dimensions) if dimensions is not None else None,
        "scope": str(scope or ""),
        "content": content,
        "dependencies": dep_rows,
    }
    return "sig_" + content_hash(payload)


def _deps(nodes: Iterable[Mapping[str, Any]]) -> list[dict[str, str]]:
    rows: dict[str, str] = {}
    for node in nodes:
        unit_id = str(node.get("unit_id") or "")
        if not unit_id:
            continue
        rows[unit_id] = str(node.get("signature") or "")
    return [{"unit_id": key, "signature": rows[key]} for key in sorted(rows)]


def _node(
    *,
    kind: str,
    unit_id: str,
    node_signature: str,
    dependencies: Sequence[Mapping[str, Any]],
    content_digest: str,
    metadata: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    return {
        "schema_version": SCHEMA_VERSION,
        "unit_id": unit_id,
        "kind": kind,
        "signature": node_signature,
        "content_hash": content_digest,
        "dependencies": _deps(dependencies),
        "metadata": dict(metadata or {}),
    }


def _material_node(material: Mapping[str, Any], *, subject_id: str | None) -> dict[str, Any]:
    material_id = str(material["material_id"])
    payload = {
        "material_id": material_id,
        "sha256": str(material.get("sha256") or ""),
    }
    # The material node is the original-source identity.  A per-unit text edit
    # must not invalidate every window through this parent: text revisions are
    # carried by the index artifact and by the actual block/window content.
    node_id = stable_id("material", subject_id or "", material_id)
    sig = signature(
        "material",
        content=payload,
        algorithm="source-v1",
        scope=subject_id,
    )
    return _node(
        kind="material",
        unit_id=node_id,
        node_signature=sig,
        dependencies=(),
        content_digest=content_hash(payload),
        metadata={"material_id": material_id},
    )


def _block_identity(material_id: str, block: Mapping[str, Any]) -> dict[str, Any]:
    """Stable source identity, never an array index.

    Parsers that provide ``source_block_id`` are honoured.  Otherwise the
    locator/content hash is used; inserting a block before it cannot change the
    identity of another block.
    """
    explicit = block.get("source_block_id")
    locator = {
        "page": block.get("page"),
        "slide": block.get("slide"),
        "char_range": block.get("char_range"),
        "mapping": block.get("mapping"),
    }
    if isinstance(explicit, str) and explicit:
        identity: dict[str, Any] = {"material_id": material_id, "source_block_id": explicit}
    else:
        identity = {
            "material_id": material_id,
            "locator": locator,
            "text_sha256": content_hash(str(block.get("text") or "")),
        }
    return identity


def block_unit(
    material: Mapping[str, Any],
    block: Mapping[str, Any],
    *,
    material_node: Mapping[str, Any] | None = None,
    subject_id: str | None = None,
) -> dict[str, Any]:
    material_id = str(material["material_id"])
    identity = _block_identity(material_id, block)
    content = {
        **identity,
        "text": str(block.get("text") or ""),
        "page": block.get("page"),
        "slide": block.get("slide"),
        "char_range": block.get("char_range"),
        "mapping": str(block.get("mapping") or ""),
        "source_range": block.get("source_range"),
    }
    unit_id = stable_id("block", subject_id or "", identity)
    deps = [material_node] if material_node is not None else []
    sig = signature(
        "block",
        content=content,
        algorithm=BLOCK_ALGORITHM,
        scope=subject_id,
        dependencies=deps,
    )
    return _node(
        kind="block",
        unit_id=unit_id,
        node_signature=sig,
        dependencies=deps,
        content_digest=content_hash(content),
        metadata={
            "material_id": material_id,
            "block_id": str(block.get("id") or ""),
            "source_block_id": block.get("source_block_id"),
            "page": block.get("page"),
            "slide": block.get("slide"),
        },
    )


def _window_ref(block: Mapping[str, Any]) -> dict[str, Any]:
    return {
        "block_id": str(block.get("id") or ""),
        "source_block_id": block.get("source_block_id"),
        "page": block.get("page"),
        "slide": block.get("slide"),
        "source_range": block.get("source_range") or block.get("_source_range"),
    }


def window_unit(
    material: Mapping[str, Any],
    window: Mapping[str, Any],
    *,
    blocks: Sequence[Mapping[str, Any]],
    block_nodes: Mapping[str, Mapping[str, Any]],
    model_fingerprint: str,
    strategy: str,
    max_output_tokens: int,
    prompt_version: str = "study-extract-prompt-v1",
    subject_id: str | None = None,
) -> dict[str, Any]:
    """Build one extraction-window node including cross-page context.

    The *source blocks* (not the greedy window index) determine the unit id.
    Context is a real dependency: editing a preceding block changes the prompt
    and therefore invalidates this window even when its own page is untouched.
    """
    material_id = str(material["material_id"])
    selected = [dict(row) for row in window.get("blocks") or []]
    context = [dict(row) for row in window.get("context") or []]
    deps: list[dict[str, Any]] = []
    for row in [*selected, *context]:
        block_id = str(row.get("id") or "")
        node = block_nodes.get(block_id)
        if node is not None:
            deps.append(node)
    selected_refs = [_window_ref(row) for row in selected]
    unit_id = stable_id(
        "window",
        subject_id or "",
        material_id,
        [
            {
                "block_id": row.get("block_id"),
                "source_block_id": row.get("source_block_id"),
                "page": row.get("page"),
                "slide": row.get("slide"),
                "range": row.get("source_range"),
            }
            for row in selected_refs
        ],
    )
    content = {
        "material_id": material_id,
        "sha256": str(material.get("sha256") or ""),
        "blocks": [
            {
                "id": str(row.get("id") or ""),
                "text": str(row.get("text") or ""),
                "page": row.get("page"),
                "slide": row.get("slide"),
                "_source_range": row.get("_source_range"),
                "mapping": row.get("mapping"),
            }
            for row in selected
        ],
        "context": [
            {
                "id": str(row.get("id") or ""),
                "text": str(row.get("text") or ""),
                "page": row.get("page"),
            }
            for row in context
        ],
        "model_fingerprint": str(model_fingerprint),
        "strategy": str(strategy),
        "max_output_tokens": int(max_output_tokens),
        "prompt_version": str(prompt_version),
    }
    sig = signature(
        "window",
        content=content,
        algorithm=f"{WINDOW_ALGORITHM}:{strategy}",
        model=str(model_fingerprint),
        scope=subject_id,
        dependencies=deps,
    )
    return _node(
        kind="window",
        unit_id=unit_id,
        node_signature=sig,
        dependencies=deps,
        content_digest=content_hash(content),
        metadata={
            "material_id": material_id,
            "window_index": int(window.get("index") or 0),
            "block_ids": [str(row.get("id") or "") for row in selected],
            "context_ids": [str(row.get("id") or "") for row in context],
            "model_fingerprint": str(model_fingerprint),
        },
    )


def question_unit(
    question: Mapping[str, Any],
    *,
    material_id: str,
    block_nodes: Mapping[str, Mapping[str, Any]],
    subject_id: str | None = None,
) -> dict[str, Any]:
    refs = [dict(row) for row in question.get("source_refs") or []]
    deps = []
    for ref in refs:
        owner = ref.get("material_id") or material_id
        block_id = ref.get("block_id") or ""
        dependency = block_nodes.get(f"{owner}\0{block_id}")
        if dependency is None:
            dependency = {"unit_id": stable_id("missing_block", owner, block_id), "signature": ""}
        deps.append(dependency)
    content = {"material_id": material_id, **dict(question)}
    identity = question.get("id") or question.get("question_id") or [refs, question.get("text")]
    unit_id = stable_id("question", subject_id or "", material_id, identity)
    sig = signature(
        "question",
        content=content,
        algorithm=QUESTION_ALGORITHM,
        scope=subject_id,
        dependencies=deps,
    )
    return _node(
        kind="question",
        unit_id=unit_id,
        node_signature=sig,
        dependencies=deps,
        content_digest=content_hash(content),
        metadata={"material_id": material_id},
    )


def relation_unit(
    relation: Mapping[str, Any],
    *,
    question_nodes: Mapping[str, Mapping[str, Any]],
    subject_id: str | None = None,
) -> dict[str, Any]:
    endpoints = []
    deps = []
    for side in ("from", "to"):
        ref = relation.get(side) or {"kind": "question", "id": relation.get(f"{side}_question_id")}
        endpoints.append(ref)
        if ref.get("kind") == "question":
            key = str(ref.get("id") or "")
            deps.append(question_nodes.get(key) or {"unit_id": stable_id("missing_question", key), "signature": ""})
    content = dict(relation)
    identity = relation.get("id") or [endpoints, relation.get("predicate")]
    unit_id = stable_id("relation", subject_id or "", identity)
    sig = signature(
        "relation",
        content=content,
        algorithm=RELATION_ALGORITHM,
        scope=subject_id,
        dependencies=deps,
    )
    return _node(
        kind="relation",
        unit_id=unit_id,
        node_signature=sig,
        dependencies=deps,
        content_digest=content_hash(content),
    )


def parent_unit(
    material_id: str,
    *,
    window_nodes: Sequence[Mapping[str, Any]],
    subject_id: str | None = None,
) -> dict[str, Any]:
    """Material-level parent over all windows; invalidates on any child change."""
    content = {
        "material_id": material_id,
        "windows": sorted(str(row.get("unit_id") or "") for row in window_nodes),
    }
    unit_id = stable_id("parent", subject_id or "", material_id)
    sig = signature(
        "parent",
        content=content,
        algorithm="material-parent-v1",
        scope=subject_id,
        dependencies=window_nodes,
    )
    return _node(
        kind="parent",
        unit_id=unit_id,
        node_signature=sig,
        dependencies=window_nodes,
        content_digest=content_hash(content),
        metadata={"material_id": material_id},
    )


def embedding_unit(
    text: str,
    *,
    model: str,
    dimensions: int | None,
    scope: str,
    algorithm: str = EMBEDDING_ALGORITHM,
) -> dict[str, Any]:
    text_digest = hashlib.sha256(str(text).encode("utf-8")).hexdigest()
    content = {"text_sha256": text_digest, "chars": len(str(text))}
    unit_id = stable_id("embedding", scope, text_digest)
    sig = signature(
        "embedding",
        content=content,
        algorithm=algorithm,
        model=model,
        dimensions=dimensions,
        scope=scope,
    )
    return _node(
        kind="embedding",
        unit_id=unit_id,
        node_signature=sig,
        dependencies=(),
        content_digest=text_digest,
        metadata={"text_sha256": text_digest},
    )


def index_artifact_unit(
    *,
    scope: str,
    materials: Sequence[Mapping[str, Any]],
    model: str,
    dimensions: int | None,
    chunk_algorithm: str,
    parser_signature: str | None,
    material_nodes: Sequence[Mapping[str, Any]] = (),
) -> dict[str, Any]:
    manifest = sorted(
        (
            {
                "material_id": str(row.get("material_id") or ""),
                "sha256": str(row.get("sha256") or ""),
                "text_revision": str(row.get("text_revision") or ""),
                "effective_text_signature": str(row.get("effective_text_signature") or ""),
            }
            for row in materials
        ),
        key=lambda row: row["material_id"],
    )
    content = {
        "manifest": manifest,
        "chunk_algorithm": str(chunk_algorithm),
        "parser_signature": str(parser_signature or ""),
    }
    unit_id = stable_id("index", scope, manifest)
    sig = signature(
        "index_artifact",
        content=content,
        algorithm=INDEX_ALGORITHM,
        model=str(model),
        dimensions=dimensions,
        scope=scope,
        dependencies=material_nodes,
    )
    return _node(
        kind="index_artifact",
        unit_id=unit_id,
        node_signature=sig,
        dependencies=material_nodes,
        content_digest=content_hash(content),
        metadata={"documents": len(manifest)},
    )


def _plan_sources(payload: Mapping[str, Any]) -> list[Mapping[str, Any]]:
    if isinstance(payload.get("sources"), list):
        return [row for row in payload["sources"] if isinstance(row, Mapping)]
    if isinstance(payload.get("materials"), list):
        return [row for row in payload["materials"] if isinstance(row, Mapping)]
    return []


def build_work_graph(
    payload: Mapping[str, Any],
    *,
    model_fingerprint: str,
    strategy: str,
    max_output_tokens: int,
    subject_id: str | None = None,
    questions: Sequence[Mapping[str, Any]] = (),
    relations: Sequence[Mapping[str, Any]] = (),
    index: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Register material/block/window/question/relation/index dependencies.

    ``payload`` may be a C04 ``plan_jobs`` result or a material list.  When a
    material provides ``blocks`` and ``windows`` the actual window context is
    recorded.  No parser, model or filesystem access occurs.
    """
    nodes: list[dict[str, Any]] = []
    material_nodes: dict[str, dict[str, Any]] = {}
    block_nodes: dict[str, dict[str, Any]] = {}
    windows_by_material: dict[str, list[dict[str, Any]]] = {}
    for source in _plan_sources(payload):
        material = {
            "material_id": str(source["material_id"]),
            "sha256": str(source.get("sha256") or ""),
            "text_revision": str(source.get("text_revision") or ""),
            "effective_text_signature": str(source.get("effective_text_signature") or ""),
        }
        material_node = _material_node(material, subject_id=subject_id)
        material_nodes[material["material_id"]] = material_node
        nodes.append(material_node)
        blocks = [row for row in source.get("blocks") or [] if isinstance(row, Mapping)]
        local_block_nodes: dict[str, dict[str, Any]] = {}
        for block in blocks:
            node = block_unit(
                material,
                block,
                material_node=material_node,
                subject_id=subject_id,
            )
            nodes.append(node)
            block_id = str(block.get("id") or "")
            if block_id:
                local_block_nodes[block_id] = node
                block_nodes[f"{material['material_id']}\0{block_id}"] = node
        for window in source.get("windows") or []:
            if not isinstance(window, Mapping):
                continue
            node = window_unit(
                material,
                window,
                blocks=blocks,
                block_nodes=local_block_nodes,
                model_fingerprint=model_fingerprint,
                strategy=strategy,
                max_output_tokens=max_output_tokens,
                subject_id=subject_id,
            )
            nodes.append(node)
            windows_by_material.setdefault(material["material_id"], []).append(node)
    question_nodes: dict[str, dict[str, Any]] = {}
    for question in questions:
        material_id = str(question.get("material_id") or "")
        if not material_id:
            continue
        node = question_unit(
            question,
            material_id=material_id,
            block_nodes=block_nodes,
            subject_id=subject_id,
        )
        nodes.append(node)
        question_id = str(question.get("question_id") or question.get("id") or "")
        if question_id:
            question_nodes[question_id] = node
    for relation in relations:
        node = relation_unit(
            relation,
            question_nodes=question_nodes,
            subject_id=subject_id,
        )
        nodes.append(node)
    for material_id, children in windows_by_material.items():
        if not children:
            continue
        nodes.append(parent_unit(material_id, window_nodes=children, subject_id=subject_id))
    if index is not None:
        materials_for_index = [
            {
                "material_id": str(row["material_id"]),
                "sha256": str(row.get("sha256") or ""),
                "text_revision": str(row.get("text_revision") or ""),
                "effective_text_signature": str(row.get("effective_text_signature") or ""),
            }
            for row in _plan_sources(payload)
        ]
        nodes.append(
            index_artifact_unit(
                scope=str(index.get("scope") or ""),
                materials=materials_for_index,
                model=str(index.get("model") or ""),
                dimensions=index.get("dimensions"),
                chunk_algorithm=str(index.get("chunk_algorithm") or ""),
                parser_signature=index.get("parser_signature"),
                material_nodes=list(material_nodes.values()),
            )
        )
    deduped = {str(node["unit_id"]): node for node in nodes}
    ordered = [deduped[key] for key in sorted(deduped)]
    return {
        "schema_version": SCHEMA_VERSION,
        "dependency_version": DEPENDENCY_VERSION,
        "algorithm": {
            "window": WINDOW_ALGORITHM,
            "embedding": EMBEDDING_ALGORITHM,
            "index": INDEX_ALGORITHM,
        },
        "nodes": ordered,
        "summary": {
            "nodes": len(ordered),
            "windows": sum(1 for node in ordered if node["kind"] == "window"),
            "questions": sum(1 for node in ordered if node["kind"] == "question"),
            "relations": sum(1 for node in ordered if node["kind"] == "relation"),
        },
    }


def _by_id(graph: Mapping[str, Any]) -> dict[str, Mapping[str, Any]]:
    nodes = graph.get("nodes")
    if isinstance(nodes, list):
        return {
            str(row["unit_id"]): row
            for row in nodes
            if isinstance(row, Mapping) and row.get("unit_id")
        }
    if isinstance(nodes, Mapping):
        return {
            str(key): row
            for key, row in nodes.items()
            if isinstance(row, Mapping)
        }
    return {}


def _dep_signature_map(node: Mapping[str, Any]) -> dict[str, str]:
    return {
        str(row.get("unit_id")): str(row.get("signature") or "")
        for row in node.get("dependencies") or []
        if isinstance(row, Mapping)
    }


def invalidation_plan(
    previous: Mapping[str, Any] | None,
    current: Mapping[str, Any],
    *,
    force: Sequence[str] = (),
) -> dict[str, Any]:
    """Compare two graphs and explain exactly which work may be reused.

    The result is intentionally conservative.  A new unit, a changed signature,
    a missing/removed dependency or a changed dependency signature all force a
    rerun; a removed unit is immediately invalid.  No file is trusted merely
    because it still exists.
    """
    old = _by_id(previous or {})
    new = _by_id(current)
    forced = {str(item) for item in force}
    reuse: list[dict[str, Any]] = []
    run: list[dict[str, Any]] = []
    invalid: list[dict[str, Any]] = []
    reasons: dict[str, dict[str, Any]] = {}

    def _reason(unit_id: str, code: str, **detail: Any) -> None:
        reasons[unit_id] = {"code": code, **detail}

    for unit_id, node in new.items():
        before = old.get(unit_id)
        if unit_id in forced:
            _reason(unit_id, "forced")
            run.append(node)
            continue
        if before is None:
            _reason(unit_id, "new_unit")
            run.append(node)
            continue
        old_sig = str(before.get("signature") or "")
        new_sig = str(node.get("signature") or "")
        if old_sig != new_sig:
            _reason(unit_id, "signature_changed")
            run.append(node)
            continue
        old_deps = _dep_signature_map(before)
        new_deps = _dep_signature_map(node)
        changed = sorted(
            key
            for key in set(old_deps) | set(new_deps)
            if old_deps.get(key) != new_deps.get(key)
        )
        if changed:
            _reason(unit_id, "dependency_changed", dependencies=changed)
            run.append(node)
            continue
        reuse.append(node)
    for unit_id, node in old.items():
        if unit_id not in new:
            _reason(unit_id, "removed")
            invalid.append(node)
    # Check the graph itself, including stale edges left behind after removal.
    # Propagate once per edge, even when a forced rebuild keeps its old signature.
    dependents = defaultdict(set)
    pending = deque(row["unit_id"] for row in run)
    dirty = set(pending)
    for unit_id, node in new.items():
        for parent, recorded in _dep_signature_map(node).items():
            dependents[parent].add(unit_id)
            if parent not in new or new[parent].get("signature") != recorded:
                if unit_id not in dirty:
                    _reason(unit_id, "dependency_changed", dependencies=[parent])
                    dirty.add(unit_id)
                    pending.append(unit_id)
    while pending:
        parent = pending.popleft()
        for child in dependents[parent] - dirty:
            _reason(child, "dependency_changed", dependencies=[parent])
            dirty.add(child)
            pending.append(child)
    run = [node for key, node in new.items() if key in dirty]
    reuse = [node for key, node in new.items() if key not in dirty]

    def count(kind: str) -> int:
        return sum(1 for row in run if str(row.get("kind")) == kind)

    display_changed = {
        str(node.get("unit_id"))
        for node in [*run, *invalid]
        if str(node.get("kind")) in {"material", "block", "window"}
    }
    call_plan = {
        "parser": 0,
        "embedding": count("embedding"),
        "llm": count("window"),
        "index": count("index_artifact"),
        "metadata": 0,
    }
    return {
        "schema_version": SCHEMA_VERSION,
        "dependency_version": DEPENDENCY_VERSION,
        "reuse": [
            {
                "unit_id": str(node["unit_id"]),
                "kind": str(node.get("kind") or ""),
                "signature": str(node.get("signature") or ""),
            }
            for node in reuse
        ],
        "run": [
            {
                "unit_id": str(node["unit_id"]),
                "kind": str(node.get("kind") or ""),
                "signature": str(node.get("signature") or ""),
            }
            for node in run
        ],
        "invalid": [
            {
                "unit_id": str(node["unit_id"]),
                "kind": str(node.get("kind") or ""),
                "reason": "removed",
            }
            for node in invalid
        ],
        "reasons": reasons,
        "call_plan": call_plan,
        "summary": {
            "reused": len(reuse),
            "rerun": len(run),
            "invalidated": len(invalid),
            "model_calls": call_plan["embedding"] + call_plan["llm"],
            "display_only": not run and not invalid,
            "changed_content_units": len(display_changed),
        },
    }


def display_change_plan(graph: Mapping[str, Any]) -> dict[str, Any]:
    """A presentation-only change reuses every graph node and spends nothing."""
    return invalidation_plan(graph, graph)


def window_signature(
    material: Mapping[str, Any],
    window: Mapping[str, Any],
    *,
    blocks: Sequence[Mapping[str, Any]],
    model_fingerprint: str,
    strategy: str,
    max_output_tokens: int,
    subject_id: str | None = None,
) -> str:
    """Convenience wrapper returning the exact checkpoint signature."""
    block_nodes = {
        str(block.get("id") or ""): block_unit(
            material,
            block,
            subject_id=subject_id,
        )
        for block in blocks
    }
    return str(
        window_unit(
            material,
            window,
            blocks=blocks,
            block_nodes=block_nodes,
            model_fingerprint=model_fingerprint,
            strategy=strategy,
            max_output_tokens=max_output_tokens,
            subject_id=subject_id,
        )["signature"]
    )


__all__ = [
    "ARTIFACT_KINDS",
    "DEPENDENCY_VERSION",
    "EMBEDDING_ALGORITHM",
    "INDEX_ALGORITHM",
    "MODEL_WORK_KINDS",
    "SCHEMA_VERSION",
    "WINDOW_ALGORITHM",
    "block_unit",
    "build_work_graph",
    "canonical_json",
    "content_hash",
    "display_change_plan",
    "embedding_unit",
    "index_artifact_unit",
    "invalidation_plan",
    "parent_unit",
    "question_unit",
    "relation_unit",
    "signature",
    "stable_id",
    "window_signature",
    "window_unit",
]
