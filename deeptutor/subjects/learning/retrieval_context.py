"""Parent/whole-question context and return-time citation revalidation (SL-06-03).

The retriever ranks source units; this module turns the ranked evidence into the
C13 result shape. A canonical question is expanded as the whole question
(stem, conditions, subquestions, source answer/analysis) and never silently
drops its conditions. If that whole context cannot fit the configured budget,
the result explicitly becomes an excerpt and the client can open the full
authorized source.

Before returning, every citation is re-resolved against the *current* source
and the current authorized KB set. A deletion, text edit or revoked mount
removes the affected part/result instead of resurfacing an old quotation.
"""

from __future__ import annotations

import hashlib
import math
from typing import Any, Mapping, Sequence

from deeptutor.subjects import material_catalog
from deeptutor.subjects.learning import citations, contracts, question_assets, retrieval_sources

MAX_TOKENS = 6_000
MAX_RESULTS = 20
MAX_ASSETS = 8
CHARS_PER_TOKEN = 3
_RISK_ORDER = {"pass": 0, "warning": 1, "error": 2, "unknown": 3}


def estimate_tokens(text: str) -> int:
    """Conservative estimate: three code points per token, rounded up."""
    return max(1, math.ceil(len(str(text or "")) / CHARS_PER_TOKEN))


def _part_id(prefix: str, seed: str) -> str:
    return f"{prefix}_{hashlib.sha256(seed.encode('utf-8')).hexdigest()[:24]}"


def _worst_quality(units: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    rows = [unit.get("quality") or {} for unit in units]
    risk = max((str(row.get("risk") or "unknown") for row in rows), key=lambda value: _RISK_ORDER.get(value, 3), default="unknown")
    review = "rejected" if any(row.get("review_state") == "rejected" for row in rows) else (
        "accepted" if rows and all(row.get("review_state") == "accepted" for row in rows) else "unreviewed"
    )
    validity = "current" if rows and all(row.get("validity") == "current" for row in rows) else "stale"
    quality: dict[str, Any] = {"risk": risk, "review_state": review, "validity": validity}
    coverage = next((row.get("coverage") for row in rows if isinstance(row.get("coverage"), Mapping)), None)
    if coverage is not None:
        quality["coverage"] = {"numerator": coverage.get("numerator"), "denominator": coverage.get("denominator")}
    return quality


def _source_revision(unit: Mapping[str, Any]) -> str:
    material_revision = str(unit.get("material_revision") or "")
    text_revision = str(unit.get("text_revision") or "")
    return f"{material_revision}@{text_revision}"


def _block_result(
    subject_id: str,
    snapshot: Mapping[str, Any],
    unit: Mapping[str, Any],
    *,
    max_chars: int,
    matched_by: Sequence[str],
    relation_basis: str | None = None,
) -> tuple[dict[str, Any], int, bool]:
    text = str(unit.get("text") or "")
    chosen, truncated = citations.excerpt(text, max_chars)
    if truncated and unit.get("semantic_pending"):
        from deeptutor.subjects.courseware_publication import pointer
        chosen = pointer(text)
    ref = citations.source_ref_for_unit(subject_id, unit, quote=chosen)
    quality = dict(unit.get("quality") or {})
    result = {
        "result_id": _part_id("res", f"{unit.get('unit_id')}:{chosen[:80]}"),
        "entity_ref": {"kind": "material", "id": str(unit.get("material_id") or "")},
        "content_parts": [
            {
                "id": _part_id("part", str(unit.get("unit_id") or "")),
                "kind": str(unit.get("kind") or "text"),
                "text": chosen,
                "source_refs": [ref],
                "completeness": "partial" if truncated or not bool(quality.get("fact_eligible", True)) else "complete",
            }
        ],
        "citations": [ref],
        "completeness": "partial" if truncated or not bool(quality.get("fact_eligible", True)) else "complete",
        "source_revision": _source_revision(unit),
        "quality": {
            "risk": str(quality.get("risk") or "unknown"),
            "review_state": str(quality.get("review_state") or "unreviewed"),
            "validity": str(quality.get("validity") or "current"),
            **({"coverage": quality["coverage"]} if quality.get("coverage") else {}),
        },
        "matched_by": list(dict.fromkeys(str(item) for item in matched_by))[:8] or ["keyword"],
        "semantic_pending": bool(unit.get("semantic_pending")),
        "exam_pending": bool(unit.get("exam_pending")),
        "exam_role": unit.get("exam_role"),
        "exam_answer_eligible": bool(unit.get("exam_answer_eligible")),
        "pending_precision": unit.get("pending_precision"),
    }
    if relation_basis:
        result["relation_basis"] = relation_basis
    return result, estimate_tokens(chosen), truncated


def _question_for_unit(snapshot: Mapping[str, Any], unit_id: str) -> tuple[str, dict[str, Any]] | None:
    for entity, unit_ids in (snapshot.get("entity_units") or {}).items():
        if not entity.startswith("question:") or unit_id not in unit_ids:
            continue
        question_id = entity.split(":", 1)[1]
        question = (snapshot.get("questions") or {}).get(question_id)
        if question is not None:
            return question_id, question
    return None


def _question_units(snapshot: Mapping[str, Any], question: Mapping[str, Any]) -> list[dict[str, Any]]:
    units = []
    seen = set()
    for ref in question.get("source_refs") or []:
        for unit in snapshot.get("units") or []:
            if unit.get("material_id") == ref.get("material_id") and unit.get("block_id") == ref.get("block_id"):
                if unit["unit_id"] not in seen:
                    seen.add(unit["unit_id"])
                    units.append(unit)
    return units


def _question_result(
    subject_id: str,
    snapshot: Mapping[str, Any],
    question_id: str,
    question: Mapping[str, Any],
    units: Sequence[Mapping[str, Any]],
    *,
    matched_by: Sequence[str],
    relation_basis: str | None = None,
    allowed_unit_ids: set[str] | None = None,
) -> dict[str, Any] | None:
    allowed_materials = set((snapshot.get("materials") or {}).keys())
    if any(str(ref.get("material_id") or "") not in allowed_materials for ref in question.get("source_refs") or []):
        return None
    parts: list[dict[str, Any]] = []
    for field in ("statement_parts", "conditions"):
        parts.extend(question.get(field) or [])
    for child in question.get("subquestions") or []:
        parts.extend(child.get("statement_parts") or [])
    for field in ("source_answer", "source_analysis"):
        if question.get(field):
            parts.extend(question[field] or [])
    if not parts:
        return None
    all_refs = [ref for part in parts for ref in part.get("source_refs") or []]
    allowed = allowed_unit_ids if allowed_unit_ids is not None else {
        str(unit.get("unit_id")) for unit in snapshot.get("units") or []
    }
    allowed_blocks = {
        (str(unit.get("material_id")), str(unit.get("block_id")))
        for unit in snapshot.get("units") or [] if str(unit.get("unit_id")) in allowed
    }
    # Both the aggregate refs and every part must resolve to eligible units
    # within the caller's filters. A question can span materials or blocks.
    refs = [*(question.get("source_refs") or []), *all_refs]
    if not refs or any((str(ref.get("material_id")), str(ref.get("block_id"))) not in allowed_blocks for ref in refs):
        return None
    status = str(question.get("extraction_status") or "unknown")
    completeness = "complete" if status == "complete" else ("partial" if status == "incomplete" else "incomplete")
    if any(part.get("completeness") not in (None, "complete") for part in parts):
        completeness = "partial"
    result = {
        "result_id": _part_id("res", f"question:{question_id}:{question.get('revision')}"),
        "entity_ref": {"kind": "question", "id": question_id},
        "content_parts": [dict(part) for part in parts],
        "citations": citations.unique_refs(all_refs),
        "completeness": completeness,
        "source_revision": str(question.get("revision") or ""),
        "quality": _worst_quality(units),
        "matched_by": list(dict.fromkeys(str(item) for item in matched_by))[:8] or ["keyword"],
        "semantic_pending": any(bool(item.get("semantic_pending")) for item in units),
        "exam_pending": any(bool(item.get("exam_pending")) for item in units),
        "exam_role": next((item.get("exam_role") for item in units if item.get("exam_role")), None),
        "exam_answer_eligible": bool(question.get("source_answer"))
        and any(bool(item.get("exam_answer_eligible")) for item in units)
        and not any(bool(item.get("exam_pending")) for item in units),
        "pending_precision": next((item.get("pending_precision") for item in units if item.get("pending_precision")), None),
    }
    if relation_basis:
        result["relation_basis"] = relation_basis
    return result


def expand_results(
    subject_id: str,
    snapshot: Mapping[str, Any],
    ranked: Sequence[Mapping[str, Any]],
    *,
    intent: str,
    token_budget: int = MAX_TOKENS,
    max_results: int = MAX_RESULTS,
    relation_basis: Mapping[str, str] | None = None,
    allowed_unit_ids: set[str] | None = None,
) -> tuple[list[dict[str, Any]], list[str], dict[str, int]]:
    """Expand ranked units into bounded C13 results and revalidate them."""
    budget = max(1, min(MAX_TOKENS, int(token_budget)))
    max_results = max(1, min(MAX_RESULTS, int(max_results)))
    used = 0
    used_assets = 0
    results: list[dict[str, Any]] = []
    reasons: list[str] = []
    metrics = {"units": 0, "questions": 0, "truncated": 0, "stale_filtered": 0}
    seen_entities: set[str] = set()
    for row in ranked:
        if len(results) >= max_results or used >= budget:
            break
        unit_id = str(row.get("unit_id") or "")
        unit = (snapshot.get("unit_by_id") or {}).get(unit_id)
        if unit is None:
            continue
        matched_by = list(row.get("matched_by") or ["keyword"])
        relation = (relation_basis or {}).get(unit_id)
        qrow = _question_for_unit(snapshot, unit_id) if intent in ("question", "exact") else None
        question_truncated = False
        if qrow is not None:
            question_id, question = qrow
            entity_key = f"question:{question_id}"
            if entity_key in seen_entities:
                continue
            qunits = _question_units(snapshot, question)
            qresult = _question_result(
                subject_id, snapshot, question_id, question, qunits or [unit],
                matched_by=matched_by, relation_basis=relation,
                allowed_unit_ids=allowed_unit_ids,
            )
            if qresult is not None:
                q_tokens = sum(estimate_tokens(str(part.get("text") or "")) for part in qresult["content_parts"])
                q_assets = sum(1 for part in qresult["content_parts"] if part.get("asset_ref"))
                if used + q_tokens <= budget and used_assets + q_assets <= MAX_ASSETS:
                    seen_entities.add(entity_key)
                    results.append(qresult)
                    used += q_tokens
                    used_assets += q_assets
                    metrics["questions"] += 1
                    metrics["units"] += len(qunits or [unit])
                    continue
                reasons.append("context_truncated")
                question_truncated = True
        remaining_chars = max(1, (budget - used) * CHARS_PER_TOKEN)
        if unit.get("semantic_pending"):
            from deeptutor.subjects.courseware_publication import pointer
            guarded_quote = unit["text"] if unit.get("exam_pending") else pointer(unit["text"])
            if len(guarded_quote) > min(remaining_chars, citations.MAX_QUOTE):
                reasons.append("context_truncated")
                continue
        result, tokens, truncated = _block_result(
            subject_id, snapshot, unit,
            max_chars=min(20_000, remaining_chars),
            matched_by=matched_by,
            relation_basis=relation,
        )
        if question_truncated:
            result["completeness"] = "partial"
            result["content_parts"][0]["completeness"] = "partial"
        if result["result_id"] in seen_entities:
            continue
        if used + tokens > budget:
            reasons.append("context_truncated")
            break
        seen_entities.add(result["result_id"])
        results.append(result)
        used += tokens
        metrics["units"] += 1
        if truncated:
            metrics["truncated"] += 1
            reasons.append("context_truncated")
    revalidated, dropped, stale_reasons = revalidate_results(subject_id, snapshot, results)
    metrics["stale_filtered"] = dropped
    reasons.extend(stale_reasons)
    if dropped and not revalidated:
        reasons.append("all_sources_stale")
    return revalidated, list(dict.fromkeys(reasons))[:20], metrics


def _authorized_names(subject_id: str) -> set[str]:
    try:
        listing = retrieval_sources.authorized_subject_kbs(subject_id)
        return {str(row.name) for row in listing["kbs"]}
    except Exception:
        return set()


def _refresh_ref(subject_id: str, ref: Mapping[str, Any]) -> dict[str, Any] | None:
    try:
        record, _revision, _legacy = material_catalog.find_material(
            subject_id, str(ref.get("material_id") or "")
        )
        if record.get("deleted"):
            return None
        return citations.refresh_ref(subject_id, ref)
    except Exception:
        return None


def revalidate_results(
    subject_id: str,
    snapshot: Mapping[str, Any],
    results: Sequence[Mapping[str, Any]],
    *,
    mounted_refs: set[str] | frozenset[str] | None = None,
) -> tuple[list[dict[str, Any]], int, list[str]]:
    """Re-resolve every citation against current scope/version before return."""
    authorized = _authorized_names(subject_id)
    materials = snapshot.get("materials") or {}
    kept: list[dict[str, Any]] = []
    dropped = 0
    reasons: list[str] = []
    for raw in results:
        result = dict(raw)
        parts = []
        failed = False
        for part in result.get("content_parts") or []:
            refs = []
            for ref in part.get("source_refs") or []:
                material_id = str(ref.get("material_id") or "")
                record = materials.get(material_id)
                if (record is None or str(record.get("kb_name") or "") not in authorized
                    or (mounted_refs is not None and record.get("kb_ref") not in mounted_refs)):
                    failed = True
                    break
                refreshed = _refresh_ref(subject_id, ref)
                if refreshed is None:
                    failed = True
                    break
                refs.append(refreshed)
            if failed:
                break
            if not refs:
                failed = True
                break
            if part.get("asset_ref") is not None:
                try:
                    _, _, asset_hash = question_assets.resolve_part(subject_id, {**part, "source_refs": refs})
                    if any(ref.get("quote") is None and ref.get("asset_hash") != asset_hash for ref in refs):
                        failed = True
                        break
                except Exception:
                    failed = True
                    break
            try:
                normalized = contracts.validate_content_part({**part, "source_refs": refs})
            except contracts.ContractViolation:
                failed = True
                break
            parts.append(normalized)
        if failed or not parts:
            dropped += 1
            reasons.append("source_stale_filtered")
            continue
        result["content_parts"] = parts
        result["citations"] = citations.unique_refs(
            [ref for part in parts for ref in part.get("source_refs") or []]
        )
        if not result["citations"]:
            dropped += 1
            reasons.append("source_stale_filtered")
            continue
        kept.append(result)
    return kept, dropped, list(dict.fromkeys(reasons))[:20]


__all__ = [
    "MAX_RESULTS",
    "MAX_TOKENS",
    "CHARS_PER_TOKEN",
    "estimate_tokens",
    "expand_results",
    "revalidate_results",
]
