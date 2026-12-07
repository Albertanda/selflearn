"""Shared, read-only subject retrieval snapshot (SL-06-02).

The snapshot is a bounded in-process projection of the *current effective text*
of authorized subject libraries, the canonical concept/question/relation
metadata and a real BM25 lexical index. It is rebuilt only when a cheap
generation signature changes; a warm query does not reparse materials, re-hash
the corpus, rebuild BM25 or start an extraction job.

No file is created here. The persistent RAG index remains the owner of vector
storage; this layer is the subject-wide lexical/exact projection that lets one
query rank across libraries without adding incomparable provider scores.
"""

from __future__ import annotations

from collections import Counter, OrderedDict
import copy
import hashlib
import json
import math
import re
import threading
import time
from typing import Any, Mapping

from deeptutor.subjects import (
    document_state,
    index_publications,
    material_catalog,
    material_text,
    store,
)
from deeptutor.subjects.learning import (
    concepts,
    contracts,
    course_tree,
    material_semantics,
    quality_policy,
    query_intent,
    retrieval_sources,
)
from deeptutor.subjects.workbench_errors import WorkbenchCode, WorkbenchError

SCHEMA_VERSION = 1
# A single accepted revision can legally contain this many blocks.
MAX_UNITS = material_text.MAX_BLOCKS
MAX_CACHE_SUBJECTS = 12
MAX_RELATIONS_FOR_INDEX = 500
MAX_CONTEXT_UNITS = 60
BM25_K1 = 1.2
BM25_B = 0.75
MIN_BM25_SCORE = 0.75
YEAR_RE = re.compile(r"(?<!\d)((?:19|20|21)\d{2})(?!\d)")
CODE_RE = re.compile(r"```|(?:^|\n)\s{2,}\S|\b(?:def|class|function|return|for|while|if)\b")
TABLE_RE = re.compile(r"(?:^|\n)\s*\|.+\|")
MATH_RE = re.compile(r"[=^∑∫√≤≥±×÷·]|\\[a-zA-Z]+|\b(?:sqrt|sin|cos|tan|log)\b", re.I)

_CACHE: "OrderedDict[str, dict[str, Any]]" = OrderedDict()
_CACHE_LOCK = threading.RLock()


def _canonical(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), default=str)


def _digest(value: Any) -> str:
    return hashlib.sha256(_canonical(value).encode("utf-8")).hexdigest()


def _invalid(detail: str) -> WorkbenchError:
    return WorkbenchError(WorkbenchCode.INVALID_INPUT, detail=detail)


def _valid_subject(subject_id: str) -> None:
    if not store.is_valid_subject_id(subject_id):
        raise store.InvalidSubjectIdError(subject_id)
    if store.get_subject(subject_id) is None:
        raise store.SubjectNotFoundError(subject_id)


def _exam_evidence_revision(subject_id: str, records: list[dict]) -> str:
    from deeptutor.subjects import exam_rows, material_page_evidence, material_pages

    try:
        reviews = material_pages.read_state(subject_id).get("materials") or {}
    except (WorkbenchError, OSError):
        return "unavailable"
    stamps = []
    for record in records:
        material_id = str(record.get("material_id") or "")
        if material_id not in reviews or not exam_rows.eligible(record):
            continue
        pages = (reviews[material_id] or {}).get("pages") or {}
        for key, entry in sorted(pages.items()):
            scope = entry.get("review_scope") or {}
            page = scope.get("page")
            if type(page) is not int or page < 1 or scope.get("source_sha256") != record.get("sha256"):
                continue
            for kind, root in (
                ("rows", exam_rows._root(subject_id, record["sha256"])),
                ("layouts", material_page_evidence._directory(subject_id, record)),
            ):
                for path in sorted((root / str(page)).glob("*.json")):
                    try:
                        info = path.stat()
                        stamps.append((material_id, key, kind, path.name, info.st_mtime_ns, info.st_size))
                    except FileNotFoundError:
                        continue
    return _digest(stamps)


def current_revisions(subject_id: str) -> dict[str, str]:
    """Cheap generation inputs; no material content is hashed here."""
    _valid_subject(subject_id)
    records, catalog_revision, _legacy = material_catalog.effective_materials(subject_id)
    text_state = material_text.read_state(subject_id)
    concept_state = concepts.read_state(subject_id)
    tree = course_tree.read_tree(subject_id)
    try:
        semantics_revision = material_semantics.read_revision(subject_id)
    except Exception:
        semantics_revision = "unavailable"
    lecture_stamps = []
    for filename in ("lectures.json", "exam_points.json"):
        path = store.subject_dir(subject_id) / filename
        try:
            info = path.stat()
            lecture_stamps.append((filename, info.st_mtime_ns, info.st_size))
        except FileNotFoundError:
            lecture_stamps.append((filename, None, None))
    return {
        "classroom": _digest(lecture_stamps),
        "catalog": str(catalog_revision),
        "recognition": document_state.read_state(subject_id)["revision"],
        "text": str(text_state.get("revision") or ""),
        "concepts": str(concept_state.get("revision") or ""),
        "course": str(tree.get("revision") or ""),
        "semantics": semantics_revision,
        "index_publications": index_publications.read_state(subject_id)['revision'],
        "exam_evidence": _exam_evidence_revision(subject_id, records),
    }


def generation_for(subject_id: str, *, include_risk: bool = False) -> str:
    from deeptutor.services.path_service import get_path_service
    from deeptutor.subjects.learning.pipeline_runs import owner_scope_for

    revisions = current_revisions(subject_id)
    listing = retrieval_sources.authorized_subject_kbs(subject_id, require_ready=False)
    scope = [(row.kb_ref, str(row.base_dir), row.provider) for row in listing["kbs"]]
    return "snap_" + _digest(
        {"owner": owner_scope_for(get_path_service()), "subject": subject_id,
         "revisions": revisions, "scope": scope, "registered": listing["registered_kb_count"],
         "excluded": listing["excluded"], "risk": bool(include_risk), "schema": SCHEMA_VERSION}
    )[:28]


def _block_quality(projection: Mapping[str, Any], block: Mapping[str, Any],
                   physical: Mapping | None = None) -> dict[str, Any]:
    if physical is None:
        physical = quality_policy.physical_quality_map(projection.get("quality_pages") or [])
    if physical:
        unit = physical.get(quality_policy.physical_unit_key(block), {})
    else:
        unit = quality_policy.logical_block_quality(str(projection.get("quality") or "unknown"), block)
    risk = unit.get("risk", "unknown")
    review = unit.get("review_state", "unreviewed")
    validity = unit.get("validity", "unavailable")
    processing = unit.get("processing", "pending")
    eligible = bool(contracts.is_fact_eligible(unit) or block.get("mapping") == "quality_region")
    from deeptutor.subjects import exam_rows
    if exam_rows.pending_block(block):
        eligible = False
        review = "unreviewed"
        status = "needs_review"
    else:
        status = {"pass": "complete", "warning": "warning", "error": "needs_review"}.get(risk, "unknown")
    coverage = None
    raw_coverage = projection.get("coverage")
    if isinstance(raw_coverage, Mapping):
        numerator = raw_coverage.get("numerator")
        denominator = raw_coverage.get("denominator")
        if (
            isinstance(numerator, int)
            and not isinstance(numerator, bool)
            and isinstance(denominator, int)
            and not isinstance(denominator, bool)
            and 0 <= numerator <= denominator
        ):
            coverage = {"numerator": numerator, "denominator": denominator}
    return {
        "risk": risk,
        "review_state": review,
        "validity": validity,
        "processing": processing,
        "fact_eligible": eligible,
        "status": status,
        "coverage": coverage,
    }


def _kind(text: str) -> str:
    if CODE_RE.search(text):
        return "code"
    if TABLE_RE.search(text):
        return "table"
    if MATH_RE.search(text):
        return "math"
    return "text"


def _unit_identity(subject_id: str, material_id: str, block_id: str, text_revision: str) -> str:
    return "unit_" + _digest(
        {"subject": subject_id, "material": material_id, "block": block_id, "text": text_revision}
    )[:28]


def _material_title(projection: Mapping[str, Any], record: Mapping[str, Any]) -> str:
    return str(projection.get("display_name") or record.get("filename") or record.get("material_id") or "")


def query_years(units: list[dict[str, Any]]) -> set[int]:
    out: set[int] = set()
    for unit in units:
        out.update(int(value) for value in YEAR_RE.findall(str(unit.get("search_text") or "")))
    return out


def _collect_entities(
    subject_id: str,
    state: Mapping[str, Any],
    unit_by_block: Mapping[tuple[str, str], str],
) -> tuple[dict[str, dict[str, Any]], dict[str, list[str]], list[dict[str, Any]]]:
    questions: dict[str, dict[str, Any]] = {}
    entity_units: dict[str, list[str]] = {}
    for question_id, record in (state.get("questions") or {}).items():
        payload = copy.deepcopy(record.get("payload") or {})
        units = []
        for ref in payload.get("source_refs") or []:
            if concepts._current_ref(subject_id, ref).get('validity') != 'current':
                continue
            unit_id = unit_by_block.get((str(ref.get("material_id") or ""), str(ref.get("block_id") or "")))
            if unit_id and unit_id not in units:
                units.append(unit_id)
        if not units:
            continue
        questions[str(question_id)] = payload
        entity_units[f"question:{question_id}"] = units

    concept_rows: dict[str, dict[str, Any]] = {}
    for concept_id, record in (state.get("concepts") or {}).items():
        if record.get("status") != "active":
            continue
        payload = copy.deepcopy(record.get("payload") or {})
        units: list[str] = []
        for ref in [*(payload.get("evidence") or []), *[
            evidence
            for alias in payload.get("aliases") or []
            for evidence in alias.get("evidence") or []
        ]]:
            if concepts._current_ref(subject_id, ref).get('validity') != 'current':
                continue
            unit_id = unit_by_block.get((str(ref.get("material_id") or ""), str(ref.get("block_id") or "")))
            if unit_id and unit_id not in units:
                units.append(unit_id)
        concept_rows[str(concept_id)] = payload
        if units:
            entity_units[f"concept:{concept_id}"] = units

    from deeptutor.subjects.learning import relations as relation_store

    relations: list[dict[str, Any]] = []
    for relation_id in sorted((state.get("relations") or {}))[:MAX_RELATIONS_FOR_INDEX]:
        record = state["relations"][relation_id]
        if record["payload"].get("review_state") != "confirmed":
            continue
        payload = relation_store._public_relation(subject_id, record, state)
        if payload["validity"] != "current":
            continue
        refs = payload.get("source_refs") or []
        keys = [(ref["material_id"], ref["block_id"]) for ref in refs]
        if not keys or any(key not in unit_by_block for key in keys):
            continue
        relation_units = list(dict.fromkeys(unit_by_block[key] for key in keys))
        relations.append(
            {
                "id": str(payload.get("id") or relation_id),
                "predicate": str(payload.get("predicate") or ""),
                "from": payload.get("from") or {},
                "to": payload.get("to") or {},
                "origin": str(payload.get("origin") or ""),
                "review_state": "confirmed",
                "units": relation_units,
                "source_refs": refs if payload.get("predicate") == "exam_signal" else [],
            }
        )
    return questions, entity_units, relations


def _block_nodes(bindings: list[Any], block: Mapping[str, Any], block_count: int) -> tuple[list[str], bool]:
    """Grant a chapter only when its current binding covers the whole block."""
    nodes: set[str] = set()
    partial = False
    for binding in bindings:
        if not isinstance(binding, Mapping) or binding.get("validity") != "current":
            continue
        scope = binding.get("source_scope") or {}
        node = str(binding.get("course_node_id") or "")
        if not node:
            continue
        covered = scope.get("kind") == "whole"
        if scope.get("kind") == "range":
            loc = scope.get("locator") or {}
            kind = loc.get("kind")
            if kind in ("page", "slide"):
                covered = block.get(kind) is not None and block.get(kind) == loc.get(kind)
            elif kind == "text_range" and block_count == 1:
                covered = loc.get("start") == 0 and loc.get("end") == len(str(block.get("text") or ""))
                partial |= not covered
            elif kind == "time_range":
                span = block.get("time_range") or {}
                covered = bool(span) and loc.get("start_ms", -1) <= span.get("start_ms", -1) and loc.get("end_ms", -1) >= span.get("end_ms", -1)
                partial |= bool(span) and not covered
        if covered:
            nodes.add(node)
    return sorted(nodes), partial


def build_snapshot(subject_id: str, *, include_risk: bool = False) -> dict[str, Any]:
    """Build one complete read-only projection; no persistent write occurs."""
    _valid_subject(subject_id)
    from deeptutor.services.path_service import get_path_service
    from deeptutor.subjects.learning.pipeline_runs import owner_scope_for

    started = time.perf_counter()
    listing = retrieval_sources.authorized_subject_kbs(subject_id, require_ready=False)
    authorized = {row.name: row for row in listing["kbs"]}
    degraded: list[str] = list(listing["degraded_reasons"])
    rows, catalog_revision, legacy = material_catalog.effective_materials(subject_id)
    try:
        semantics = material_semantics.effective_material_map(
            subject_id,
            materials={str(row["material_id"]): row for row in rows},
        )
    except Exception:
        semantics = {}
        degraded.append("material_semantics_unavailable")

    tree = course_tree.read_tree(subject_id)
    tree_nodes = {str(row["id"]): row for row in tree.get("nodes") or []}
    raw_locator_blocks: list[dict[str, str]] = []
    units: list[dict[str, Any]] = []
    materials: dict[str, dict[str, Any]] = {}
    excluded_materials: list[str] = []
    omitted_blocks = 0
    omitted_units = 0
    for record in rows:
        material_id = str(record.get("material_id") or "")
        kb_name = str(record.get("kb_name") or "")
        if record.get("deleted"):
            excluded_materials.append(material_id)
            continue
        if not kb_name or kb_name not in authorized:
            excluded_materials.append(material_id)
            continue
        published = index_publications.current_entry(subject_id, record, 'retrieval') or index_publications.current_entry(subject_id, record, 'study')
        if not published:
            excluded_materials.append(material_id)
            continue
        try:
            projection = material_text.resolve_material_text(subject_id, material_id, record=record)
        except Exception:
            excluded_materials.append(material_id)
            degraded.append("material_text_unavailable")
            continue
        if projection.get("status") != "available":
            excluded_materials.append(material_id)
            degraded.append("material_text_unavailable")
            continue
        semantics_row = semantics.get(material_id) or {}
        role = str(semantics_row.get("role") or "unspecified")
        title = _material_title(projection, record)
        node_ids = sorted(
            {
                str(binding.get("course_node_id"))
                for binding in semantics_row.get("bindings") or []
                if binding.get("validity") == "current" and binding.get("course_node_id")
            }
        )
        materials[material_id] = {
            "material_id": material_id,
            "filename": str(record.get("filename") or ""),
            "title": title,
            "kb_name": kb_name,
            "kb_ref": authorized[kb_name].kb_ref,
            "role": role,
            "kind": str(record.get("kind") or ""),
            "material_revision": str(record.get("revision") or ""),
            "source_sha256": str(record.get("sha256") or ""),
            "text_revision": str(projection.get("text_revision") or ""),
            "effective_text_signature": str(projection.get("effective_text_signature") or ""),
            "node_ids": node_ids,
            "exam_year": record.get("exam_year"),
            "term": record.get("term"),
        }
        allowed_blocks = set(published.get('indexed_block_ids', [str(b.get('id')) for b in published.get('blocks', [])]))
        blocks = [b for b in projection.get('blocks') or [] if str(b.get('id')) in allowed_blocks]
        physical = quality_policy.physical_quality_map(projection.get("quality_pages") or [])
        for block in blocks:
            if len(units) >= MAX_UNITS:
                omitted_blocks += 1
                continue
            text = str(block.get("text") or "")
            if not text.strip():
                continue
            block_id = str(block.get("id") or "")
            if not block_id:
                omitted_blocks += 1
                continue
            raw_locator_blocks.append({"material_id": material_id, "block_id": block_id, "text": text})
            block_nodes, partial_binding = _block_nodes(semantics_row.get("bindings") or [], block, len(blocks))
            if partial_binding:
                degraded.append("partial_chapter_binding_omitted")
            expanded_nodes = set(block_nodes)
            for node_id in block_nodes:
                parent = tree_nodes.get(node_id, {}).get("parent_id")
                while parent and parent not in expanded_nodes and parent in tree_nodes:
                    expanded_nodes.add(parent)
                    parent = tree_nodes[parent].get("parent_id")
            block_nodes = sorted(expanded_nodes)
            quality = _block_quality(projection, block, physical)
            from deeptutor.subjects import courseware_publication, exam_rows
            pending_reading = bool(
                courseware_publication.guarded(block) or exam_rows.pending_block(block)
            )
            if pending_reading:
                quality.update(fact_eligible=False, review_state="unreviewed")
            if not quality["fact_eligible"] and not include_risk and not pending_reading:
                omitted_units += 1
                continue
            text_revision = str(projection.get("text_revision") or "")
            unit_id = _unit_identity(subject_id, material_id, block_id, text_revision)
            search_text = "\n".join(
                part
                for part in (title, str(record.get("filename") or ""), str(record.get("exam_year") or ""), str(block.get("section") or ""), *(str(tree_nodes[node].get("title") or "") for node in block_nodes if node in tree_nodes), text)
                if part
            )
            tokens = query_intent.tokenize(search_text)
            units.append(
                {
                    "unit_id": unit_id,
                    "material_id": material_id,
                    "block_id": block_id,
                    "node_ids": block_nodes,
                    "text": text,
                    "search_text": search_text,
                    "kind": _kind(text),
                    "semantic_pending": pending_reading,
                    "exam_pending": exam_rows.pending_block(block),
                    "exam_role": exam_rows.block_role(block) if exam_rows.confirmed_block(block) else None,
                    "exam_answer_eligible": exam_rows.answer_capable_block(block),
                    "pending_precision": "page" if exam_rows.pending_block(block) else None,
                    "page": block.get("page"),
                    "slide": block.get("slide"),
                    "section": block.get("section"),
                    "mapping": str(block.get("mapping") or "exact"),
                    "material_revision": str(record.get("revision") or ""),
                    "source_sha256": str(record.get("sha256") or ""),
                    "text_revision": text_revision,
                    "effective_text_signature": str(projection.get("effective_text_signature") or ""),
                    "role": role,
                    "title": title,
                    "filename": str(record.get("filename") or ""),
                    "quality": quality,
                    "tokens": tokens,
                    "term_freq": dict(Counter(tokens)),
                    "length": max(1, len(tokens)),
                }
            )
    if not include_risk:
        # A risk-only projection is intentionally separate; default factual
        # queries never receive error/unknown units merely because they exist.
        pass
    if omitted_blocks:
        degraded.append(f"unit_limit:{MAX_UNITS}")
    if legacy:
        degraded.append("legacy_material_projection")

    unit_by_block = {
        (str(unit["material_id"]), str(unit["block_id"])): str(unit["unit_id"]) for unit in units
    }
    state = concepts.read_state(subject_id)
    questions, entity_units, relation_rows = _collect_entities(subject_id, state, unit_by_block)
    for material_id in materials:
        entity_units[f"material:{material_id}"] = [
            str(unit["unit_id"]) for unit in units if unit["material_id"] == material_id
        ]
    df: Counter[str] = Counter()
    total_length = 0
    for unit in units:
        df.update(unit["term_freq"].keys())
        total_length += int(unit["length"])
    avgdl = (total_length / len(units)) if units else 0.0
    years = query_years(units)
    revisions = {
        "catalog": str(catalog_revision),
        "recognition": document_state.read_state(subject_id)["revision"],
        "text": str(material_text.read_state(subject_id).get("revision") or ""),
        "concepts": str(state.get("revision") or ""),
        "course": str(course_tree.read_tree(subject_id).get("revision") or ""),
        "semantics": str(material_semantics.read_revision(subject_id) if semantics else "unavailable"),
    }
    generation = "snap_" + _digest(
        {
            "subject": subject_id,
            "revisions": revisions,
            "risk": bool(include_risk),
            "units": [[unit["unit_id"], unit["source_sha256"], unit["text_revision"]] for unit in units],
            "schema": SCHEMA_VERSION,
        }
    )[:28]
    if not units:
        degraded.append("no_eligible_units")
    elapsed_ms = round((time.perf_counter() - started) * 1000, 3)
    return {
        "schema_version": SCHEMA_VERSION,
        "subject_id": subject_id,
        "owner_scope": owner_scope_for(get_path_service()),
        "generation_id": generation,
        "include_risk": bool(include_risk),
        "revisions": revisions,
        "authorized_kbs": [row.public() for row in listing["kbs"]],
        "registered_kb_count": listing["registered_kb_count"],
        "authorized_kb_count": listing["authorized_kb_count"],
        "materials": materials,
        "units": units,
        "raw_locator_blocks": raw_locator_blocks,
        "raw_locator_complete": not bool(omitted_blocks),
        "unit_by_id": {str(unit["unit_id"]): unit for unit in units},
        "questions": questions,
        "entity_units": entity_units,
        "relations": relation_rows,
        "df": dict(df),
        "avgdl": avgdl,
        "years": sorted(years),
        "coverage": {
            "numerator": len(units),
            "denominator": len(units) + omitted_units + omitted_blocks,
        },
        "excluded_material_ids": excluded_materials,
        "degraded_reasons": list(dict.fromkeys(degraded))[:20],
        "build_ms": elapsed_ms,
        "source_unit_count": len(units),
    }


def get_snapshot(subject_id: str, *, include_risk: bool = False, force: bool = False) -> dict[str, Any]:
    """Return the current snapshot, rebuilding only when its signature moved."""
    _valid_subject(subject_id)
    signature = generation_for(subject_id, include_risk=include_risk)
    key = f"{subject_id}\0{int(include_risk)}"
    with _CACHE_LOCK:
        cached = _CACHE.get(key)
        if not force and cached is not None and cached.get("generation_id") == signature:
            _CACHE.move_to_end(key)
            return cached
    snapshot = build_snapshot(subject_id, include_risk=include_risk)
    if generation_for(subject_id, include_risk=include_risk) != signature:
        raise WorkbenchError(WorkbenchCode.STORAGE_ERROR, detail="retrieval snapshot changed during build")
    snapshot["generation_id"] = signature
    with _CACHE_LOCK:
        _CACHE[key] = snapshot
        _CACHE.move_to_end(key)
        while len(_CACHE) > MAX_CACHE_SUBJECTS:
            _CACHE.popitem(last=False)
    return snapshot


def clear_cache(subject_id: str | None = None) -> None:
    with _CACHE_LOCK:
        if subject_id is None:
            _CACHE.clear()
            return
        for key in [key for key in _CACHE if key.startswith(f"{subject_id}\0")]:
            _CACHE.pop(key, None)


def bm25_scores(snapshot: Mapping[str, Any], query: str) -> list[tuple[str, float]]:
    terms = query_intent.query_terms(query)
    if not terms:
        return []
    units = snapshot.get("units") or []
    df = snapshot.get("df") or {}
    avgdl = float(snapshot.get("avgdl") or 0.0) or 1.0
    total = len(units)
    if total == 0:
        return []
    scored: list[tuple[str, float]] = []
    for unit in units:
        tf = unit.get("term_freq") or {}
        length = max(1, int(unit.get("length") or 1))
        score = 0.0
        for term in terms:
            freq = int(tf.get(term) or 0)
            if freq <= 0:
                continue
            document_frequency = int(df.get(term) or 0)
            idf = math.log(1.0 + (total - document_frequency + 0.5) / (document_frequency + 0.5))
            denominator = freq + BM25_K1 * (1.0 - BM25_B + BM25_B * length / avgdl)
            score += idf * (freq * (BM25_K1 + 1.0)) / denominator
        if score > 0:
            scored.append((str(unit["unit_id"]), score))
    scored.sort(key=lambda item: (-item[1], item[0]))
    return scored


def bm25_rank(snapshot: Mapping[str, Any], query: str, *, limit: int = MAX_CONTEXT_UNITS) -> list[str]:
    scored = bm25_scores(snapshot, query)
    if not scored:
        return []
    best = scored[0][1]
    if best < MIN_BM25_SCORE:
        return []
    # A very weak tail is not evidence; keep at least one strong hit and a
    # bounded relative floor so a single incidental word cannot fill 20 rows.
    floor = max(MIN_BM25_SCORE, best * 0.12)
    return [unit_id for unit_id, score in scored[: max(1, int(limit))] if score >= floor]


def _has_comparison(text: str, symbol: str) -> bool:
    if symbol == "<":
        return re.search(r"(?<![<>=!])<(?!=)", text) is not None
    if symbol == ">":
        return re.search(r"(?<![<>=!])>(?!=)", text) is not None
    return symbol in text


def exact_rank(
    snapshot: Mapping[str, Any],
    groups: list[Mapping[str, Any]],
    *,
    query: str | None = None,
) -> tuple[list[str], bool]:
    units = snapshot.get("units") or []
    query_terms = set(query_intent.query_terms(query or ""))
    scored: list[tuple[str, int, int, int, tuple[int, ...]]] = []
    group_matches: dict[int, list[str]] = {}
    for unit in units:
        haystack = str(unit.get("search_text") or "").casefold()
        matched_groups: list[int] = []
        for index, group in enumerate(groups):
            terms = [str(term).casefold() for term in group.get("terms") or []]
            if not terms:
                continue
            if group.get("kind") == "exam_year":
                material = (snapshot.get("materials") or {}).get(unit.get("material_id")) or {}
                ok = material.get("kind") == "past_exam" and str(material.get("exam_year")) in terms
            elif group.get("kind") == "comparison":
                ok = all(_has_comparison(haystack, term) for term in terms)
            else:
                ok = query_intent.contains_all(haystack, terms)
            if ok:
                matched_groups.append(index)
        if matched_groups:
            unit_id = str(unit["unit_id"])
            coverage = len(query_terms & set(unit.get("tokens") or []))
            scored.append(
                (
                    unit_id,
                    len(matched_groups),
                    coverage,
                    sum(len(str(groups[index].get("terms") or [])) for index in matched_groups),
                    tuple(matched_groups),
                )
            )
            for index in matched_groups:
                group_matches.setdefault(index, []).append(unit_id)
    scored.sort(key=lambda item: (-item[1], -item[2], -item[3], item[0]))
    if not scored:
        return [], False
    top_group_count = scored[0][1]
    top = [row for row in scored if row[1] == top_group_count]
    # A query that explicitly asks for two different examples is not ambiguous
    # merely because two targets exist. Ambiguity is one locator group matching
    # several equally ranked units.
    ambiguous = any(len(set(group_matches.get(index, []))) > 1 for index in range(len(groups)))
    return [row[0] for row in top], ambiguous


def relation_expansion(
    snapshot: Mapping[str, Any],
    seed_unit_ids: list[str],
    *,
    max_new: int = 12,
) -> list[dict[str, Any]]:
    """Return bounded confirmed-relation units adjacent to the seeds."""
    units = snapshot.get("unit_by_id") or {}
    relations = snapshot.get("relations") or []
    seed_set = set(seed_unit_ids)
    entity_lookup: dict[str, set[str]] = {}
    for entity, related_units in (snapshot.get("entity_units") or {}).items():
        entity_lookup[entity] = set(related_units)
    out: list[dict[str, Any]] = []
    seen: set[str] = set()
    for relation in relations:
        if relation.get("predicate") in ("same_question", "exam_signal"):
            # High-risk classes are not auto-promoted into a fact answer.
            continue
        related = list(relation.get("units") or [])
        if not set(related).issubset(units) or not set(related) & seed_set:
            continue
        for unit_id in related:
            if unit_id in seed_set or unit_id in seen or unit_id not in units:
                continue
            seen.add(unit_id)
            out.append(
                {
                    "unit_id": unit_id,
                    "predicate": relation.get("predicate"),
                    "relation_id": relation.get("id"),
                    "origin": relation.get("origin"),
                }
            )
            if len(out) >= max_new:
                return out
    return out


def exact_units_for_groups(snapshot: Mapping[str, Any], groups: list[Mapping[str, Any]]) -> list[str]:
    return exact_rank(snapshot, groups)[0]


__all__ = [
    "BM25_K1",
    "BM25_B",
    "MAX_UNITS",
    "MIN_BM25_SCORE",
    "bm25_rank",
    "bm25_scores",
    "build_snapshot",
    "clear_cache",
    "current_revisions",
    "exact_rank",
    "exact_units_for_groups",
    "generation_for",
    "get_snapshot",
    "relation_expansion",
]
