"""The single subject-wide query service shared by the workbench and chat (SL-06-04).

One request:
  authorized/current snapshot -> filters -> exact + BM25 + optional vector
  -> confirmed relation expansion -> RRF -> diversity -> context/citations
  -> revalidate -> page envelope.

The service never parses, indexes, extracts, calls an LLM, or falls back to the
internet/another subject. Its cache key contains the trusted owner, subject,
generation, query/filter/mode/risk policy; a cursor is bound to the same query
and generation and is therefore rejected after an edit or scope change.
"""

from __future__ import annotations

import asyncio
import base64
from collections import Counter, OrderedDict
from concurrent.futures import ThreadPoolExecutor
import contextvars
import copy
import hashlib
import json
import threading
import time
from typing import Any, Callable, Mapping, Sequence

from deeptutor.services.path_service import get_path_service
from deeptutor.subjects.learning import (
    contracts,
    pipeline_runs,
    query_intent,
    rerank_policy,
    retrieval_context,
    retrieval_fusion,
    retrieval_snapshot,
    retrieval_sources,
)
from deeptutor.subjects.workbench_errors import WorkbenchCode, WorkbenchError

MAX_CACHE = 64
MAX_CANDIDATES = 60
RAW_DEADLINE_SECONDS = 8.0
RAW_MAX_INFLIGHT = 4
_TRANSIENT_RAW = {"raw_retrieval_busy", "raw_retrieval_retryable"}
CURSOR_VERSION = 2
CURSOR_SECRET = b"subject-query-cursor-v1"

_CACHE: "OrderedDict[str, dict[str, Any]]" = OrderedDict()
_BASE_CACHE: "OrderedDict[str, dict[str, Any]]" = OrderedDict()
_CACHE_LOCK = threading.RLock()
_QUERY_LOCKS = tuple(threading.RLock() for _ in range(64))
_RAW_EXECUTOR = ThreadPoolExecutor(max_workers=RAW_MAX_INFLIGHT, thread_name_prefix="subject-query-raw")
_RAW_SLOTS = threading.BoundedSemaphore(RAW_MAX_INFLIGHT)


def _invalid(detail: str) -> WorkbenchError:
    return WorkbenchError(WorkbenchCode.INVALID_INPUT, detail=detail)


def _canonical(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), default=str)


def _digest(value: Any) -> str:
    return hashlib.sha256(_canonical(value).encode("utf-8")).hexdigest()


def query_digest(query: Mapping[str, Any]) -> str:
    return _digest(
        {
            "query": query.get("query"),
            "filters": query.get("filters"),
            "mode": query.get("mode"),
        }
    )


def _encode_cursor(generation_id: str, digest: str, offset: int, order: str) -> str:
    data = _canonical({"v": CURSOR_VERSION, "g": generation_id, "q": digest, "o": int(offset), "r": order})
    checksum = hashlib.sha256(CURSOR_SECRET + b"\0" + data.encode("utf-8")).hexdigest()[:24]
    raw = json.dumps({"d": data, "s": checksum}, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def _decode_cursor(cursor: str, *, generation_id: str, digest: str) -> tuple[int, str]:
    if not isinstance(cursor, str) or not cursor or len(cursor) > 1024:
        raise _invalid("查询游标非法")
    try:
        padding = "=" * (-len(cursor) % 4)
        payload = json.loads(base64.urlsafe_b64decode(cursor + padding).decode("utf-8"))
        data = str(payload["d"])
        checksum = str(payload["s"])
    except Exception:
        raise _invalid("查询游标非法") from None
    expected = hashlib.sha256(CURSOR_SECRET + b"\0" + data.encode("utf-8")).hexdigest()[:24]
    if checksum != expected:
        raise _invalid("查询游标校验失败")
    try:
        value = json.loads(data)
    except Exception:
        raise _invalid("查询游标非法") from None
    if not isinstance(value, dict):
        raise _invalid("查询游标非法")
    if (
        value.get("v") != CURSOR_VERSION
        or value.get("g") != generation_id
        or value.get("q") != digest
        or not isinstance(value.get("o"), int)
        or isinstance(value.get("o"), bool)
        or not isinstance(value.get("r"), str)
        or value["o"] < 0
    ):
        if value.get("g") != generation_id:
            raise WorkbenchError(WorkbenchCode.REVISION_CONFLICT, detail="查询游标已过期")
        raise _invalid("查询游标与本次查询不一致")
    return int(value["o"]), value["r"]


def _owner_scope() -> str:
    try:
        return pipeline_runs.owner_scope_for(get_path_service())
    except Exception:
        return "unresolved"


def _filtered_units(snapshot: Mapping[str, Any], filters: Mapping[str, Any]) -> tuple[list[dict[str, Any]], list[str]]:
    materials = snapshot.get("materials") or {}
    selected = {
        "course_node_ids": set(filters.get("course_node_ids") or []),
        "material_ids": set(filters.get("material_ids") or []),
        "kinds": set(filters.get("kinds") or []),
        "roles": set(filters.get("roles") or []),
        "years": {int(value) for value in filters.get("years") or []},
        "terms": [str(value).casefold() for value in filters.get("terms") or []],
    }
    out: list[dict[str, Any]] = []
    for unit in snapshot.get("units") or []:
        material = materials.get(str(unit.get("material_id") or "")) or {}
        if selected["material_ids"] and str(unit.get("material_id")) not in selected["material_ids"]:
            continue
        if selected["kinds"] and str(material.get("kind") or "") not in selected["kinds"]:
            continue
        if selected["roles"] and str(material.get("role") or "unspecified") not in selected["roles"]:
            continue
        if selected["course_node_ids"] and not (selected["course_node_ids"] & set(unit.get("node_ids") or [])):
            continue
        if selected["years"]:
            raw_year = material.get("exam_year")
            if isinstance(raw_year, bool):
                continue
            try:
                year = int(raw_year)
            except (TypeError, ValueError):
                continue
            if year not in selected["years"]:
                continue
        haystack = str(unit.get("search_text") or "").casefold()
        if any(term not in haystack for term in selected["terms"]):
            continue
        out.append(unit)
    reasons: list[str] = []
    if (filters.get("material_ids") or filters.get("course_node_ids") or filters.get("kinds") or filters.get("roles") or filters.get("years") or filters.get("terms")) and not out:
        reasons.append("filter_no_match")
    return out, reasons


def _vector_candidates(
    snapshot: Mapping[str, Any],
    query: str,
    allowed_ids: set[str],
    provider: Callable[[Mapping[str, Any], str, Sequence[str], int], Sequence[str]] | None,
) -> tuple[list[str], list[str]]:
    if provider is None:
        return [], ["vector_unavailable"]
    try:
        raw = provider(snapshot, query, sorted(allowed_ids), 60)
    except Exception:
        return [], ["vector_unavailable"]
    if not isinstance(raw, Sequence) or isinstance(raw, (str, bytes)):
        return [], ["vector_unavailable"]
    rows: list[str] = []
    for item in raw:
        unit_id = str(item)
        if unit_id in allowed_ids and unit_id not in rows:
            rows.append(unit_id)
        if len(rows) >= 60:
            break
    return rows, [] if rows else ["vector_unavailable"]


def _raw_candidates(subject_id: str, snapshot: Mapping[str, Any], text: str, allowed_ids: set[str]) -> tuple[dict[str, list[str]], list[str], int | None]:
    refs = {str((snapshot.get("materials") or {}).get(str(unit.get("material_id")), {}).get("kb_ref") or "")
            for unit in snapshot.get("units") or [] if str(unit.get("unit_id")) in allowed_ids}
    refs.discard("")
    if not refs:
        return {"vector": [], "keyword": []}, ["vector_unavailable"], 0

    deadline = time.monotonic() + RAW_DEADLINE_SECONDS

    async def fetch() -> Mapping[str, Any]:
        # Each bridge worker uses at most one underlying retrieval worker;
        # together the bounded bridge therefore caps active retrievals at four.
        return await asyncio.wait_for(retrieval_sources.fetch_raw_candidates(subject_id, text, allowed_kb_refs=refs, concurrency=1, deadline_monotonic=deadline), timeout=RAW_DEADLINE_SECONDS)

    if not _RAW_SLOTS.acquire(blocking=False):
        return {"vector": [], "keyword": []}, ["vector_unavailable", "raw_retrieval_busy"], 0
    try:
        context = contextvars.copy_context()
        future = _RAW_EXECUTOR.submit(context.run, lambda: asyncio.run(fetch()))
    except BaseException:
        _RAW_SLOTS.release()
        raise
    future.add_done_callback(lambda _: _RAW_SLOTS.release())
    try:
        raw = future.result(timeout=RAW_DEADLINE_SECONDS)
        paths, reasons = retrieval_sources.map_raw_candidates(snapshot, raw.get("candidates") or [], allowed_ids)
        if raw.get("retryable_failure"):
            reasons.append("raw_retrieval_retryable")
        if raw.get("degraded_reasons"):
            reasons.append("raw_retrieval_degraded")
        if not paths.get("vector"):
            reasons.append("vector_unavailable")
        return paths, reasons, raw.get("wire_calls")
    except Exception:
        future.cancel()
        return {"vector": [], "keyword": []}, ["vector_unavailable", "raw_retrieval_degraded", "raw_retrieval_retryable"], None


def _full_result(
    subject_id: str,
    snapshot: Mapping[str, Any],
    query: Mapping[str, Any],
    *,
    risk_mode: bool,
    filters: Mapping[str, Any],
    units: list[dict[str, Any]],
    filter_reasons: list[str],
    vector_provider: Callable[[Mapping[str, Any], str, Sequence[str], int], Sequence[str]] | None,
    coverage_total: int | None = None,
    base_key: str | None = None,
    rerank_resolution: Any = None,
    rerank_reason: str | None = None,
    rerank_service: Any = None,
) -> tuple[dict[str, Any], int, dict[str, Any] | None]:
    text = str(query["query"])
    intent_data = query_intent.classify(text, mode=query["mode"])
    reasons = list(dict.fromkeys([*snapshot.get("degraded_reasons", []), *filter_reasons]))
    total_units = len(snapshot.get("units") or []) if coverage_total is None else coverage_total
    allowed_ids = {str(unit["unit_id"]) for unit in units}
    full_snapshot = snapshot
    # Ranking statistics, relation seeds and question expansion must only see
    # eligible units within this request's scope and filters.
    if len(units) != len(snapshot.get("units") or []):
        df: Counter[str] = Counter()
        for unit in units:
            df.update((unit.get("term_freq") or {}).keys())
        snapshot = {
            **snapshot, "units": units,
            "unit_by_id": {str(unit["unit_id"]): unit for unit in units},
            "df": dict(df),
            "avgdl": sum(int(unit.get("length") or 1) for unit in units) / len(units) if units else 0.0,
            "years": retrieval_snapshot.query_years(units),
        }
    years = set(snapshot.get("years") or [])
    empty_reason = query_intent.unanswerable_reason(text)
    missing_years = [year for year in intent_data["years"] if year not in years]
    if empty_reason is None and missing_years:
        empty_reason = "explicit_year_not_in_sources"
    result_rows: list[dict[str, Any]] = []
    wire_calls: int | None = 0
    rerank_diagnostics: dict[str, Any] | None = None
    if empty_reason is None:
        relation_basis: dict[str, str] = {}
        ranked: list[dict[str, Any]] = []
        base_state: dict[str, Any] | None = None
        if base_key:
            with _CACHE_LOCK:
                cached_base = _BASE_CACHE.get(base_key)
                if cached_base is not None:
                    _BASE_CACHE.move_to_end(base_key)
                    base_state = copy.deepcopy(cached_base)
        if base_state is not None:
            ranked = list(base_state.get("ranked") or [])
            relation_basis = dict(base_state.get("relation_basis") or {})
            # This request reused retrieval; prior calls are not current usage.
            wire_calls = 0
            reasons.extend(base_state.get("reasons") or [])
        else:
            exact_ids, ambiguous = ([], False)
            if intent_data["exact_groups"]:
                exact_ids, ambiguous = retrieval_snapshot.exact_rank(
                    snapshot, intent_data["exact_groups"], query=text
                )
                exact_ids = [unit_id for unit_id in exact_ids if unit_id in allowed_ids][:60]
                if ambiguous:
                    reasons.append("exact_ambiguous")
            keyword_ids = [
                unit_id
                for unit_id in retrieval_snapshot.bm25_rank(snapshot, text, limit=60)
                if unit_id in allowed_ids
            ]
            if vector_provider is None:
                raw_paths, vector_reasons, wire_calls = _raw_candidates(subject_id, full_snapshot, text, allowed_ids)
                vector_ids = raw_paths.get("vector", [])
                keyword_ids = list(dict.fromkeys([*keyword_ids, *raw_paths.get("keyword", [])]))[:60]
            else:
                vector_ids, vector_reasons = _vector_candidates(snapshot, text, allowed_ids, vector_provider)
            if _TRANSIENT_RAW.intersection(vector_reasons):
                reasons = [*vector_reasons, *reasons]
            else:
                reasons.extend(vector_reasons)
            relation_rows = retrieval_snapshot.relation_expansion(
                snapshot,
                (exact_ids or keyword_ids)[:8],
                max_new=12,
            )
            relation_ids = [
                str(row["unit_id"]) for row in relation_rows if str(row["unit_id"]) in allowed_ids
            ][:12]
            relation_basis = {
                str(row["unit_id"]): str(row.get("predicate") or "") for row in relation_rows
            }
            paths = {
                "exact": exact_ids,
                "keyword": keyword_ids,
                "vector": vector_ids,
                "relation": relation_ids,
            }
            fused = retrieval_fusion.rrf(
                paths,
                weights={"exact": 1.5, "keyword": 1.0, "vector": 0.9, "relation": 0.8},
            )[:MAX_CANDIDATES]
            roles = {
                str(unit["unit_id"]): str(unit.get("role") or "unspecified") for unit in units
            }
            for row in fused:
                row["material_id"] = snapshot["unit_by_id"][row["unit_id"]]["material_id"]
            fused = retrieval_fusion.role_tiebreak(fused, roles)
            ranked = retrieval_fusion.diversity_select(fused, limit=MAX_CANDIDATES, max_per_material=4)
            if base_key and not _TRANSIENT_RAW.intersection(vector_reasons):
                with _CACHE_LOCK:
                    _BASE_CACHE[base_key] = copy.deepcopy(
                        {
                            "ranked": ranked,
                            "relation_basis": relation_basis,
                            "wire_calls": wire_calls,
                            "reasons": list(dict.fromkeys(reasons)),
                        }
                    )
                    _BASE_CACHE.move_to_end(base_key)
                    while len(_BASE_CACHE) > MAX_CACHE:
                        _BASE_CACHE.popitem(last=False)
        if rerank_reason:
            reasons.append(rerank_reason)
        if rerank_resolution is not None:
            try:
                decision = rerank_policy.apply_rerank(
                    rerank_resolution,
                    query=text,
                    ranked=ranked,
                    units=snapshot["unit_by_id"],
                    service=rerank_service,
                )
            except Exception:
                # A rerank failure is a degradation, never a failed query.
                decision = None
                reasons.append("rerank_unavailable")
            if decision is not None:
                ranked = list(decision.ranked)
                rerank_diagnostics = dict(decision.diagnostics) if decision.diagnostics else None
                reasons.extend(decision.degraded_reasons)
                if decision.calls:
                    wire_calls = None if wire_calls is None else wire_calls + decision.calls
        if not ranked:
            reasons.append("no_matching_evidence")
        else:
            expanded, context_reasons, metrics = retrieval_context.expand_results(
                subject_id,
                snapshot,
                ranked,
                intent=str(intent_data["intent"]),
                relation_basis=relation_basis,
                allowed_unit_ids=allowed_ids,
            )
            reasons.extend(context_reasons)
            if intent_data["intent"] == "exam":
                exam_quotes = {}
                for relation in snapshot.get("relations") or []:
                    if relation["predicate"] == "exam_signal" and allowed_ids.issuperset(relation["units"]):
                        for ref in relation["source_refs"]:
                            if ref.get("quote"):
                                exam_quotes.setdefault((ref["material_id"], ref["block_id"]), []).append(ref["quote"])
                for row in expanded:
                    supported = any(
                        snapshot["materials"][ref["material_id"]].get("kind") == "past_exam"
                        or any(quote in (ref.get("quote") or "")
                               for quote in exam_quotes.get((ref["material_id"], ref["block_id"]), []))
                        for ref in row["citations"]
                    )
                    if not supported:
                        continue
                    row["matched_by"] = list(dict.fromkeys([*row.get("matched_by", []), "exam"]))[:8]
            result_rows = expanded
            if not result_rows:
                reasons.append("no_results_after_revalidation")
    else:
        reasons.append(empty_reason)
    coverage = (
        {"numerator": len(units), "denominator": total_units}
        if total_units
        else None
    )
    return {
        "generation_id": str(snapshot["generation_id"]),
        "intent": str(intent_data["intent"]),
        "results": result_rows,
        "coverage": coverage,
        "degraded_reasons": list(dict.fromkeys(reasons))[:20],
        "usage": {
            "wire_calls": wire_calls,
            "input_tokens": None,
            "output_tokens": None,
            "reused_units": 0,
        },
    }, len(units), rerank_diagnostics

def _query_locked(
    subject_id: str,
    *,
    query: Mapping[str, Any],
    risk_mode: bool = False,
    owner_scope: str | None = None,
    mounted_refs: Sequence[str] | None = None,
    vector_provider: Callable[[Mapping[str, Any], str, Sequence[str], int], Sequence[str]] | None = None,
) -> dict[str, Any]:
    """Execute one read-only, cached, generation-bound subject query."""
    validated = contracts.validate_subject_query(query)
    if not isinstance(risk_mode, bool):
        raise _invalid("risk_mode must be boolean")
    if mounted_refs is not None and (isinstance(mounted_refs, (str, bytes)) or any(not isinstance(ref, str) for ref in mounted_refs)):
        raise _invalid("mounted_refs must be a list of references")
    mounts = None if mounted_refs is None else frozenset(mounted_refs)
    if mounts == frozenset():
        snapshot = {"generation_id": retrieval_snapshot.generation_for(subject_id, include_risk=risk_mode),
                    "units": [], "unit_by_id": {}, "materials": {}, "degraded_reasons": ["no_mounted_kb"]}
    else:
        snapshot = retrieval_snapshot.get_snapshot(subject_id, include_risk=risk_mode)
    generation_id = str(snapshot["generation_id"])
    scope = owner_scope or _owner_scope()
    rerank_resolution, rerank_reason = rerank_policy.current_resolution()
    rerank_sig = _digest({"resolution": rerank_policy.rerank_signature(rerank_resolution), "reason": rerank_reason})
    # Base retrieval identity deliberately excludes the rerank configuration.
    # Changing/disableing rerank must reuse raw candidates and their embeddings.
    base_digest = _digest({"query": query_digest(validated), "owner": scope, "subject": subject_id, "risk": risk_mode,
                      "mounts": sorted(mounts) if mounts is not None else None})
    digest = _digest({"base": base_digest, "rerank": rerank_sig})
    offset, prior_order = _decode_cursor(validated["cursor"], generation_id=generation_id, digest=digest) if validated.get("cursor") else (0, None)
    key = _digest(
        {
            "owner": scope,
            "subject": subject_id,
            "generation": generation_id,
            "query": digest,
            "risk": bool(risk_mode),
            "vector": bool(vector_provider),
            "rerank": rerank_sig,
        }
    )
    base_key = None if vector_provider is not None else _digest(
        {"owner": scope, "subject": subject_id, "generation": generation_id, "base": base_digest}
    )
    cached = None
    with _CACHE_LOCK:
        cached = _CACHE.get(key) if vector_provider is None else None
        if cached is not None:
            _CACHE.move_to_end(key)
    reused = 0
    rerank_diagnostics: dict[str, Any] | None = None
    if cached is not None:
        full = copy.deepcopy(cached.get("result") or {})
        rerank_diagnostics = copy.deepcopy(cached.get("rerank"))
        reused = len(full.get("results") or [])
        if isinstance(rerank_diagnostics, dict):
            # Historical provider usage and latency are not this request's.
            rerank_diagnostics.update(calls=0, input_tokens=None, output_tokens=None,
                                      usage_source="unavailable", elapsed_ms=0)
    else:
        units, filter_reasons = _filtered_units(snapshot, validated["filters"])
        if mounts is not None:
            units = [unit for unit in units if (snapshot.get("materials") or {}).get(str(unit.get("material_id")), {}).get("kb_ref") in mounts]
            if not units:
                filter_reasons.append("no_mounted_kb")
        full, _filtered_count, rerank_diagnostics = _full_result(
            subject_id,
            snapshot,
            validated,
            risk_mode=risk_mode,
            filters=validated["filters"],
            units=units,
            filter_reasons=filter_reasons,
            vector_provider=vector_provider,
            coverage_total=(sum(1 for unit in snapshot.get("units") or [] if
                (snapshot.get("materials") or {}).get(str(unit.get("material_id")), {}).get("kb_ref") in mounts)
                if mounts is not None else None),
            base_key=base_key,
            rerank_resolution=rerank_resolution,
            rerank_reason=rerank_reason,
        )
        with _CACHE_LOCK:
            if (vector_provider is not None or rerank_reason is not None or
                    _TRANSIENT_RAW.intersection(full["degraded_reasons"]) or
                    (rerank_resolution is not None and
                     (rerank_diagnostics is None or rerank_diagnostics.get("status") != "ok"))):
                # Injectable providers do not have a stable cache identity.
                # A failed rerank is request-local: the next explicit query may
                # retry it while reusing the separately cached base retrieval.
                pass
            else:
                _CACHE[key] = {
                    "result": copy.deepcopy(full),
                    "rerank": copy.deepcopy(rerank_diagnostics),
                }
                _CACHE.move_to_end(key)
                while len(_CACHE) > MAX_CACHE:
                    _CACHE.popitem(last=False)
    # Recheck even cached results; mounts or source files may change without
    # changing the snapshot cache key between lookup and response.
    current = (snapshot if mounts == frozenset() else
               retrieval_snapshot.get_snapshot(subject_id, include_risk=risk_mode))
    if str(current["generation_id"]) != generation_id:
        raise WorkbenchError(WorkbenchCode.REVISION_CONFLICT, detail="查询期间来源版本已变化")
    checked, dropped, reasons = retrieval_context.revalidate_results(subject_id, current, full.get("results") or [], mounted_refs=mounts)
    full["results"] = checked
    if dropped:
        full["degraded_reasons"] = list(dict.fromkeys([*full["degraded_reasons"], *reasons]))[:20]
    order = _digest([row["result_id"] for row in checked])
    if prior_order is not None and prior_order != order:
        raise WorkbenchError(WorkbenchCode.REVISION_CONFLICT, detail="检索结果顺序已更新，请重新查询")
    total = len(checked)
    limit = int(validated["limit"])
    page_rows = (full.get("results") or [])[offset : offset + limit]
    page_result = {**copy.deepcopy(full), "results": page_rows}
    if cached is not None:
        page_result["usage"] = {**page_result["usage"], "wire_calls": 0, "reused_units": reused}
    next_cursor = (
        _encode_cursor(generation_id, digest, offset + len(page_rows), order)
        if offset + len(page_rows) < total
        else None
    )
    envelope = {
        "schema_version": 1,
        "query_result": page_result,
        "total": total,
        "next_cursor": next_cursor,
    }
    if rerank_diagnostics is not None:
        envelope["rerank"] = rerank_diagnostics
    try:
        return contracts.validate_query_page(envelope)
    except contracts.ContractViolation as exc:
        raise WorkbenchError(WorkbenchCode.STORAGE_ERROR, detail=f"query result contract failure ({exc.code})") from None


def query(subject_id: str, *, query: Mapping[str, Any], risk_mode: bool = False,
          owner_scope: str | None = None, mounted_refs: Sequence[str] | None = None,
          vector_provider: Callable[[Mapping[str, Any], str, Sequence[str], int], Sequence[str]] | None = None) -> dict[str, Any]:
    # Serialize identical base queries, including across rerank configurations,
    # so concurrent cache misses cannot duplicate retrieval or provider calls.
    identity = _digest({"subject": subject_id, "owner": owner_scope or _owner_scope(),
                        "query": query_digest(query), "risk": risk_mode,
                        "mounts": sorted(mounted_refs) if isinstance(mounted_refs, (list, tuple, set, frozenset)) and all(isinstance(ref, str) for ref in mounted_refs) else mounted_refs})
    lock = _QUERY_LOCKS[int(identity[:8], 16) % len(_QUERY_LOCKS)]
    with lock:
        return _query_locked(subject_id, query=query, risk_mode=risk_mode, owner_scope=owner_scope,
                             mounted_refs=mounted_refs, vector_provider=vector_provider)


def clear_cache() -> None:
    with _CACHE_LOCK:
        _CACHE.clear()
        _BASE_CACHE.clear()


__all__ = ["clear_cache", "query", "query_digest"]
