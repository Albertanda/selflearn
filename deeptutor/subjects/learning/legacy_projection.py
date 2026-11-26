"""Read-only projection of legacy subject data into the new domain shapes.

Nothing in this module writes, locks, repairs, migrates, parses, embeds or
calls a model.  Legacy files remain authoritative and untouched; the result is
a *view* with explicit ``legacy_id`` and mapping status.

Compatibility order (documented and fixed in :data:`READ_PRIORITY`):

1. the existing effective material-text resolver (manual revisions win over
   parser output through the established module);
2. the published study index (questions/anchors);
3. legacy knowledge-point names/ids;
4. legacy wrong-book ↔ question links.

A legacy name match is only a review candidate.  Two points named the same are
projected as two concepts; the candidate list never confirms equality.  A
question with no usable source anchor or a non-mappable material ID is retained
in ``legacy_unmapped`` rather than assigned a fabricated citation.  A source
answer/analysis becomes a new content part only when its exact text is present
in the source block; otherwise the raw value stays in legacy metadata and the
question is marked incomplete.
"""

from __future__ import annotations

import copy
import hashlib
import json
from typing import Any, Callable, Mapping, Sequence

from deeptutor.subjects.learning import contracts
from deeptutor.subjects.workbench_errors import WorkbenchError

SCHEMA_VERSION = 1
MAX_QUOTE = 20_000
READ_PRIORITY = (
    "material_text_effective_revision",
    "study_index_published_revision",
    "knowledge_points_legacy_names",
    "question_links_legacy_links",
)


def _canonical(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)


def _digest(value: Any) -> str:
    return hashlib.sha256(_canonical(value).encode("utf-8")).hexdigest()


def _stable_id(prefix: str, *parts: Any) -> str:
    return prefix + hashlib.sha256(_canonical(list(parts)).encode("utf-8")).hexdigest()[:28]


def _text(value: Any) -> str:
    return value if isinstance(value, str) else ""


def _unique_rows(rows: Sequence[dict]) -> list[dict]:
    seen: set[str] = set()
    out: list[dict] = []
    for row in rows:
        key = _canonical(row)
        if key in seen:
            continue
        seen.add(key)
        out.append(row)
    return out


def _locator(block: Mapping[str, Any]) -> dict[str, Any]:
    page = block.get("page")
    if isinstance(page, int) and not isinstance(page, bool) and page >= 1:
        return {"kind": "page", "page": page}
    slide = block.get("slide")
    if isinstance(slide, int) and not isinstance(slide, bool) and slide >= 1:
        return {"kind": "slide", "slide": slide}
    time_range = block.get("time_range")
    if isinstance(time_range, Mapping):
        start, end = time_range.get("start_ms"), time_range.get("end_ms")
        if (isinstance(start, int) and not isinstance(start, bool)
                and isinstance(end, int) and not isinstance(end, bool)
                and start >= 0 and end > start):
            return {"kind": "time_range", "start_ms": start, "end_ms": end}
    char_range = block.get("char_range")
    if isinstance(char_range, Mapping):
        start, end = char_range.get("start"), char_range.get("end")
        if (
            isinstance(start, int)
            and not isinstance(start, bool)
            and isinstance(end, int)
            and not isinstance(end, bool)
            and start >= 0
            and end > start
        ):
            return {"kind": "text_range", "start": start, "end": end}
    return {"kind": "unlocated"}


def _text_identity(text: Mapping[str, Any]) -> tuple[str, str] | None:
    material_revision = _text(text.get("material_revision"))
    source_sha = _text(text.get("source_sha256")).lower()
    if not material_revision or len(source_sha) != 64 or any(ch not in "0123456789abcdef" for ch in source_sha):
        return None
    return material_revision, source_sha


def _source_ref(
    *,
    text: Mapping[str, Any],
    block: Mapping[str, Any],
    quote: str,
) -> dict[str, Any] | None:
    identity = _text_identity(text)
    if identity is None:
        return None
    material_id = _text(text.get("material_id"))
    block_id = _text(block.get("id"))
    text_revision = _text(text.get("text_revision"))
    if not material_id.startswith("mat_") or not block_id or not text_revision or not quote:
        return None
    material_revision, source_sha = identity
    if len(quote) > MAX_QUOTE:
        quote = quote[:MAX_QUOTE]
    try:
        return contracts.validate_source_ref(
            {
                "material_id": material_id,
                "material_revision": material_revision,
                "source_sha256": source_sha,
                "text_revision": text_revision,
                "block_id": block_id,
                "locator": _locator(block),
                "quote": quote,
                "content_hash": hashlib.sha256(quote.encode("utf-8")).hexdigest(),
            }
        )
    except contracts.ContractViolation:
        return None


def _anchor_ref(anchor: Mapping[str, Any], texts: Mapping[str, Mapping[str, Any]]) -> dict[str, Any] | None:
    """Recheck legacy evidence against the effective text; never trust its label."""
    material_id = _text(anchor.get("material_id"))
    text = texts.get(material_id)
    if text is None or text.get("material_id") != material_id or text.get("status") != "available":
        return None
    identity = _text_identity(text)
    if identity is None:
        return None
    # Missing versions cannot be filled from today's text: that would silently
    # rebind an old citation after a manual edit or source replacement.
    if (not anchor.get("text_revision") or anchor.get("text_revision") != text.get("text_revision")
            or anchor.get("material_revision") != identity[0]):
        return None
    quote = anchor.get("quote")
    if not isinstance(quote, str) or not quote:
        return None
    for block in text.get("blocks") or []:
        if not isinstance(block, Mapping) or block.get("id") != anchor.get("block_id"):
            continue
        body = block.get("text")
        if isinstance(body, str) and quote in body:
            # The effective block is authoritative for location, too.
            return _source_ref(text=text, block=block, quote=quote)
    return None


def _anchor_validity(anchor: Mapping[str, Any]) -> str:
    state = _text(anchor.get("validity")) or "unknown"
    return state if state in ("current", "stale", "source_deleted", "unknown") else "unknown"


def _block_completeness(text: Mapping[str, Any], block: Mapping[str, Any]) -> str:
    status = _text(text.get("status"))
    if status != "available":
        return "unknown"
    quality = _text(text.get("quality")) or "unknown"
    block_quality = _text(block.get("quality_status")) or quality
    if block_quality in ("warning", "needs_review", "fail", "failed", "rejected"):
        return "partial"
    if quality == "pass" and block_quality == "pass":
        return "complete"
    if quality in ("warning", "needs_review"):
        return "partial"
    return "unknown"


def _block_quality(text: Mapping[str, Any], block: Mapping[str, Any]) -> dict[str, Any]:
    status = _text(text.get("status"))
    quality = _text(text.get("quality"))
    block_quality = _text(block.get("quality_status")) or quality
    risk = "pass" if quality == "pass" and block_quality == "pass" else "warning" if block_quality in ("warning", "needs_review", "fail", "failed", "rejected") or quality in ("warning", "needs_review") else "unknown"
    return {
        "unit_id": _text(block.get("id")),
        "locator": _locator(block),
        "processing": "processed" if status == "available" else "failed",
        "risk": risk,
        "review_state": "unreviewed",
        "validity": "current" if status == "available" else "unavailable",
        "rule_version": _text(text.get("quality_signature")) or "legacy_unknown",
        "issues": [],
        "coverage": {"numerator": None, "denominator": None},
    }


def _exact_answer_part(
    *,
    value: Any,
    text: Mapping[str, Any],
    part_id: str,
) -> tuple[dict[str, Any] | None, bool]:
    """Return a content part only when the complete legacy string is in a block."""
    if value is None or value == "":
        return None, True
    if not isinstance(value, str):
        return None, False
    for block in text.get("blocks") or []:
        body = block.get("text") if isinstance(block, Mapping) else None
        if not isinstance(body, str) or value not in body:
            continue
        ref = _source_ref(text=text, block=block, quote=value)
        if ref is None:
            continue
        try:
            return (
                contracts.validate_content_part(
                    {
                        "id": part_id,
                        "kind": "text",
                        "text": value,
                        "source_refs": [ref],
                        "completeness": "complete",
                    }
                ),
                True,
            )
        except contracts.ContractViolation:
            return None, False
    return None, False


def _material_projection(record: Mapping[str, Any], text: Mapping[str, Any] | None, index: int) -> dict[str, Any]:
    material_id = _text(record.get("material_id"))
    base = {
        "legacy_id": material_id,
        "legacy_filename": _text(record.get("filename")),
        "legacy_kind": _text(record.get("kind")),
        "legacy_material_revision": _text(record.get("revision")),
        "legacy_index": index,
    }
    if text is None:
        return {**base, "projection_status": "legacy_unmapped", "reason": "material_text_unavailable", "content_parts": []}
    if text.get("material_id") != material_id:
        return {**base, "projection_status": "legacy_unmapped", "reason": "material_identity_mismatch", "content_parts": []}
    if record.get("revision") != text.get("material_revision"):
        return {**base, "projection_status": "legacy_unmapped", "reason": "material_revision_mismatch", "content_parts": []}
    if _text_identity(text) is None:
        return {**base, "projection_status": "legacy_unmapped", "reason": "material_text_identity_missing", "content_parts": []}
    if not _text(text.get("text_revision")):
        return {**base, "projection_status": "legacy_unmapped", "reason": "text_revision_missing", "content_parts": []}
    parts: list[dict[str, Any]] = []
    omitted = 0
    for block in text.get("blocks") or []:
        if not isinstance(block, Mapping):
            omitted += 1
            continue
        body = block.get("text")
        if not isinstance(body, str) or not body:
            omitted += 1
            continue
        ref = _source_ref(text=text, block=block, quote=body)
        if ref is None:
            omitted += 1
            continue
        try:
            part = contracts.validate_content_part(
                {
                    "id": _text(block.get("id")) or _stable_id("part_", material_id, len(parts)),
                    "kind": "text",
                    "text": body,
                    "source_refs": [ref],
                    "completeness": _block_completeness(text, block),
                }
            )
        except contracts.ContractViolation:
            omitted += 1
            continue
        parts.append(part)
    status = _text(text.get("status"))
    return {
        **base,
        "projection_status": "mapped" if status == "available" and not omitted else "legacy_partial",
        "legacy_validity": "current" if status == "available" else "unavailable",
        "legacy_text": {
            "text_revision": _text(text.get("text_revision")),
            "origin": _text(text.get("origin")),
            "quality": _text(text.get("quality")),
            "stale_user_revision": bool(text.get("stale_user_revision")),
        },
        "content_parts": parts,
        "quality": [_block_quality(text, block) for block in text.get("blocks") or [] if isinstance(block, Mapping)],
        "omitted_blocks": omitted,
    }


def _concept_projection(
    point: Mapping[str, Any],
    texts: Mapping[str, Mapping[str, Any]],
    index: int,
    *,
    subject_id: str,
    occurrence: int,
) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
    legacy_id = _text(point.get("id"))
    name = _text(point.get("name"))
    if not legacy_id or not name.strip():
        return None, {
            "kind": "knowledge_point",
            "legacy_id": legacy_id or None,
            "reason": "missing_id_or_name",
            "index": index,
        }
    # Identity is derived only from subject + legacy id, never from a display
    # name or path.  A duplicated legacy id gets a deterministic suffix instead
    # of being merged with the first occurrence.
    concept_id = _stable_id("cpt_legacy_", subject_id, "knowledge_point", legacy_id)
    if occurrence > 1:
        concept_id = f"{concept_id}_{occurrence}"
    try:
        concept = contracts.validate_concept(
            {
                "id": concept_id,
                "display_name": name,
                "kind": "concept",
                "aliases": [],
                "course_node_ids": [],
                # Legacy names have no quote evidence; do not invent one.
                "descriptions": [],
                "evidence": [],
                "revision": "crev_legacy_" + _digest(point)[:20],
                "redirects": [],
            }
        )
    except contracts.ContractViolation as exc:
        return None, {
            "kind": "knowledge_point",
            "legacy_id": legacy_id,
            "reason": f"contract_{exc.code}",
            "index": index,
        }
    return (
        {
            "concept": concept,
            "legacy_id": legacy_id,
            "legacy_name": name,
            "legacy_path": _text(point.get("path")),
            "legacy_source": _text(point.get("source")),
            "legacy_review_state": "proposed",
            "mapping_status": "mapped_candidate",
        },
        None,
    )


def _question_projection(
    row: Mapping[str, Any],
    texts: Mapping[str, Mapping[str, Any]],
    projected_id: str,
    index: int,
) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
    legacy_id = _text(row.get("question_id")) or _text(row.get("id"))
    material_id = _text(row.get("material_id"))
    body = row.get("text")
    if not legacy_id or not isinstance(body, str) or not body.strip():
        return None, {"kind": "question", "legacy_id": legacy_id or None, "reason": "missing_id_or_text", "index": index}
    text = texts.get(material_id)
    anchors = row.get("source_refs")
    if text is None or not isinstance(anchors, list) or not anchors:
        return None, {
            "kind": "question",
            "legacy_id": legacy_id,
            "material_id": material_id,
            "reason": "no_source_reference" if not anchors else "material_text_unavailable",
            "index": index,
        }
    refs: list[dict[str, Any]] = []
    anchor_ids: list[str] = []
    validities: list[str] = []
    for anchor in anchors:
        if not isinstance(anchor, Mapping):
            continue
        ref = _anchor_ref(anchor, texts)
        if ref is None:
            continue
        refs.append(ref)
        anchor_ids.append(_text(anchor.get("anchor_id")))
        validities.append(_anchor_validity(anchor))
    if not refs:
        return None, {"kind": "question", "legacy_id": legacy_id, "material_id": material_id, "reason": "invalid_source_reference", "index": index}
    refs = _unique_rows(refs)
    missing: list[str] = []
    if len(validities) != len(anchors):
        missing.append("legacy_source_reference_unmapped")
    source_bodies = [
        _text(block.get("text"))
        for ref in refs
        for block in texts[ref["material_id"]].get("blocks") or []
        if isinstance(block, Mapping) and block.get("id") == ref["block_id"]
    ]
    if not any(body in source for source in source_bodies) and body not in "\n".join(source_bodies):
        missing.append("legacy_statement_not_anchored")
    status = _text(row.get("extraction_status")) or "incomplete"
    if status not in ("complete", "incomplete", "unknown"):
        status = "unknown"
    answer_part, answer_matched = _exact_answer_part(value=row.get("source_answer"), text=text, part_id=_stable_id("part_answer_", legacy_id))
    analysis_part, analysis_matched = _exact_answer_part(value=row.get("source_analysis"), text=text, part_id=_stable_id("part_analysis_", legacy_id))
    if row.get("source_answer") not in (None, "") and not answer_matched:
        missing.append("legacy_source_answer_not_anchored")
    if row.get("source_analysis") not in (None, "") and not analysis_matched:
        missing.append("legacy_source_analysis_not_anchored")
    if status != "complete" and not missing:
        missing.append("legacy_extraction_incomplete")
    if missing:
        status = "incomplete"
    try:
        statement = contracts.validate_content_part(
            {
                "id": _stable_id("part_statement_", legacy_id),
                "kind": "text",
                "text": body,
                "source_refs": refs,
                "completeness": "complete" if status == "complete" else "partial" if status == "incomplete" else "unknown",
            }
        )
    except contracts.ContractViolation:
        return None, {"kind": "question", "legacy_id": legacy_id, "material_id": material_id, "reason": "invalid_statement", "index": index}
    number = row.get("number")
    source_number = str(number) if isinstance(number, (str, int)) and not isinstance(number, bool) and str(number) else None
    try:
        question = contracts.validate_question(
            {
                "id": projected_id,
                "material_id": material_id,
                "source_number": source_number,
                "course_node_ids": [],
                "statement_parts": [statement],
                "conditions": [],
                "subquestions": [],
                "source_answer": [answer_part] if answer_part is not None else None,
                "source_analysis": [analysis_part] if analysis_part is not None else None,
                "source_refs": refs,
                "extraction_status": status,
                "missing_parts": missing,
                "revision": "qrev_legacy_" + _digest(row)[:20],
            }
        )
    except contracts.ContractViolation as exc:
        return None, {"kind": "question", "legacy_id": legacy_id, "material_id": material_id, "reason": f"contract_{exc.code}", "index": index}
    validity = "current" if validities and all(item == "current" for item in validities) else "stale"
    if "source_deleted" in validities:
        validity = "deleted"
    return (
        {
            "question": question,
            "legacy_id": legacy_id,
            "legacy_question_type": _text(row.get("question_type")) or None,
            "legacy_concept_ids": [str(item) for item in row.get("concept_ids") or []],
            "legacy_anchor_ids": anchor_ids,
            "legacy_source_answer": row.get("source_answer"),
            "legacy_source_analysis": row.get("source_analysis"),
            "legacy_validity": validity,
            "mapping_status": "mapped_current" if validity == "current" else "mapped_stale",
        },
        None,
    )


def _link_projection(
    link: Mapping[str, Any],
    question_map: Mapping[tuple[str, str], str],
    mapped_question_ids: set[str],
    ambiguous_legacy_ids: set[str],
    index: int,
) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
    wrong_id = _text(link.get("wrong_entry_id"))
    question_id = _text(link.get("question_id"))
    if not wrong_id or not question_id:
        return None, {"kind": "question_link", "legacy_id": wrong_id or None, "reason": "missing_link_identity", "index": index}
    matches = [value for (legacy, _material), value in question_map.items() if legacy == question_id]
    if question_id in ambiguous_legacy_ids or len(matches) != 1 or matches[0] not in mapped_question_ids:
        return None, {
            "kind": "question_link",
            "legacy_id": wrong_id,
            "question_legacy_id": question_id,
            "reason": "question_legacy_ambiguous" if (len(matches) > 1 or question_id in ambiguous_legacy_ids) else "question_legacy_unmapped",
            "index": index,
        }
    new_question_id = matches[0]
    return (
        {
            "legacy_wrong_entry_id": wrong_id,
            "legacy_question_id": question_id,
            "question_id": new_question_id,
            "legacy_concept_ids": [str(item) for item in link.get("concept_ids") or []],
            "legacy_anchor_ids": [str(item.get("anchor_id") or "") for item in link.get("source_refs") or [] if isinstance(item, Mapping)],
            "review_state": _text(link.get("review_state")) or "proposed",
            "validity": _text(link.get("validity")) or "unknown",
        },
        None,
    )


def _name_candidates(concepts: Sequence[dict[str, Any]]) -> list[dict[str, Any]]:
    groups: dict[str, list[dict[str, Any]]] = {}
    for row in concepts:
        key = row["legacy_name"].strip().casefold()
        if key:
            groups.setdefault(key, []).append(row)
    out: list[dict[str, Any]] = []
    for key, rows in sorted(groups.items()):
        if len(rows) < 2:
            continue
        for left in range(len(rows)):
            for right in range(left + 1, len(rows)):
                a, b = rows[left], rows[right]
                if a["concept"]["id"] == b["concept"]["id"]:
                    continue
                out.append(
                    {
                        "reason": "same_legacy_name_requires_review",
                        "name": a["legacy_name"],
                        "left_legacy_id": a["legacy_id"],
                        "right_legacy_id": b["legacy_id"],
                        "left_concept_id": a["concept"]["id"],
                        "right_concept_id": b["concept"]["id"],
                        "left_path": a["legacy_path"],
                        "right_path": b["legacy_path"],
                    }
                )
    return out


def project_snapshot(snapshot: Mapping[str, Any]) -> dict[str, Any]:
    """Project a raw legacy snapshot; the input object is never mutated."""
    source = copy.deepcopy(snapshot)
    subject_id = _text(source.get("subject_id"))
    raw_materials = source.get("materials") if isinstance(source.get("materials"), list) else []
    raw_texts = source.get("texts") if isinstance(source.get("texts"), dict) else {}
    raw_points = source.get("knowledge_points") if isinstance(source.get("knowledge_points"), list) else []
    index = source.get("study_index") if isinstance(source.get("study_index"), dict) else None
    raw_questions = index.get("questions") if index and isinstance(index.get("questions"), list) else []
    raw_links = source.get("question_links") if isinstance(source.get("question_links"), dict) else {}
    links = raw_links.get("links") if isinstance(raw_links.get("links"), list) else []

    texts: dict[str, Mapping[str, Any]] = {}
    catalog = {
        row.get("material_id"): row for row in raw_materials
        if isinstance(row, Mapping) and isinstance(row.get("material_id"), str)
    }
    for material_id, text in raw_texts.items():
        if isinstance(material_id, str) and isinstance(text, Mapping):
            record = catalog.get(material_id)
            if record is not None and record.get("revision") == text.get("material_revision"):
                texts[material_id] = text
    materials = [
        _material_projection(row, texts.get(_text(row.get("material_id"))), idx)
        for idx, row in enumerate(raw_materials)
        if isinstance(row, Mapping)
    ]

    unmapped: list[dict[str, Any]] = []
    concepts: list[dict[str, Any]] = []
    concept_occurrences: dict[str, int] = {}
    for idx, point in enumerate(raw_points):
        if not isinstance(point, Mapping):
            unmapped.append({"kind": "knowledge_point", "legacy_id": None, "reason": "not_an_object", "index": idx})
            continue
        legacy_point_id = _text(point.get("id"))
        concept_occurrences[legacy_point_id] = concept_occurrences.get(legacy_point_id, 0) + 1
        projected, failure = _concept_projection(
            point,
            texts,
            idx,
            subject_id=subject_id,
            occurrence=concept_occurrences[legacy_point_id],
        )
        if projected is not None:
            concepts.append(projected)
        if failure is not None:
            unmapped.append(failure)

    question_ids: dict[tuple[str, str], str] = {}
    question_ids_by_index: list[str] = []
    counts: dict[str, int] = {}
    ambiguous_question_keys: set[tuple[str, str]] = set()
    for row in raw_questions:
        if not isinstance(row, Mapping):
            question_ids_by_index.append("")
            continue
        legacy_id = _text(row.get("question_id")) or _text(row.get("id"))
        material_id = _text(row.get("material_id"))
        key = (legacy_id, material_id)
        composite = f"{legacy_id}|{material_id}"
        counts[composite] = counts.get(composite, 0) + 1
        base = _stable_id("qst_legacy_", subject_id, legacy_id, material_id)
        assigned = base if counts[composite] == 1 else f"{base}_{counts[composite]}"
        question_ids_by_index.append(assigned)
        if key in question_ids:
            ambiguous_question_keys.add(key)
        else:
            question_ids[key] = assigned

    questions: list[dict[str, Any]] = []
    for idx, row in enumerate(raw_questions):
        if not isinstance(row, Mapping):
            unmapped.append({"kind": "question", "legacy_id": None, "reason": "not_an_object", "index": idx})
            continue
        anchors = row.get("source_refs") or []
        if (row.get("subject_id", subject_id) != subject_id
                or any(isinstance(anchor, Mapping) and anchor.get("subject_id", subject_id) != subject_id
                       for anchor in anchors)):
            projected, failure = None, {"kind": "question", "legacy_id": row.get("question_id") or row.get("id"),
                                       "reason": "subject_identity_mismatch", "index": idx}
        else:
            projected, failure = _question_projection(row, texts, question_ids_by_index[idx], idx)
        if projected is not None:
            questions.append(projected)
        if failure is not None:
            # Preserve historical content without fabricating a new citation.
            failure["legacy_record"] = copy.deepcopy(row)
            unmapped.append(failure)

    mapped_question_ids = {row["question"]["id"] for row in questions}
    ambiguous_legacy_ids = {legacy_id for legacy_id, _material_id in ambiguous_question_keys}
    link_rows: list[dict[str, Any]] = []
    for idx, link in enumerate(links):
        if not isinstance(link, Mapping):
            unmapped.append({"kind": "question_link", "legacy_id": None, "reason": "not_an_object", "index": idx})
            continue
        projected, failure = _link_projection(link, question_ids, mapped_question_ids, ambiguous_legacy_ids, idx)
        if projected is not None:
            link_rows.append(projected)
        if failure is not None:
            unmapped.append(failure)

    result: dict[str, Any] = {
        "schema_version": SCHEMA_VERSION,
        "subject_id": subject_id,
        "read_only": True,
        "legacy_snapshot_sha256": _digest(source),
        "read_priority": list(READ_PRIORITY),
        "legacy_versions": source.get("legacy_versions") if isinstance(source.get("legacy_versions"), dict) else {},
        "materials": materials,
        "concepts": concepts,
        "questions": questions,
        "question_links": link_rows,
        "name_match_candidates": _name_candidates(concepts),
        "legacy_unmapped": unmapped,
    }
    result["projection_revision"] = "legp_" + _digest(result)[:28]
    return result


def read_legacy_snapshot(
    subject_id: str,
    *,
    material_loader: Callable[[str], tuple[list[dict], str]] | None = None,
    text_loader: Callable[[str, str], dict] | None = None,
    knowledge_loader: Callable[[str], list[dict]] | None = None,
    index_loader: Callable[[str], dict | None] | None = None,
    link_loader: Callable[[str], dict] | None = None,
) -> dict[str, Any]:
    """Read legacy collections through the established read APIs.

    All callables are read-only by contract.  The default path imports the
    existing modules lazily, so importing this module never touches a real
    home or settings tree.
    """
    from deeptutor.subjects import (
        knowledge_points,
        material_catalog,
        material_text,
        question_links,
        study_index,
    )

    material_loader = material_loader or material_catalog.list_materials
    text_loader = text_loader or (lambda sid, mid: material_text.resolve_material_text(sid, mid))
    knowledge_loader = knowledge_loader or knowledge_points.load
    index_loader = index_loader or study_index.read_index
    link_loader = link_loader or question_links.read_links

    rows, catalog_revision = material_loader(subject_id)
    texts: dict[str, dict] = {}
    text_errors: dict[str, str] = {}
    for row in rows:
        if not isinstance(row, Mapping):
            continue
        material_id = _text(row.get("material_id"))
        if not material_id:
            continue
        try:
            texts[material_id] = text_loader(subject_id, material_id)
        except WorkbenchError as exc:
            text_errors[material_id] = f"workbench_{exc.code.value}"
    points = knowledge_loader(subject_id)
    index = index_loader(subject_id)
    links = link_loader(subject_id)
    return {
        "schema_version": SCHEMA_VERSION,
        "subject_id": subject_id,
        "materials": [dict(row) for row in rows if isinstance(row, Mapping)],
        "texts": texts,
        "text_errors": text_errors,
        "knowledge_points": list(points),
        "study_index": index,
        "question_links": links,
        "legacy_versions": {
            "catalog_revision": catalog_revision,
            "study_index_revision": (index or {}).get("revision"),
            "question_links_revision": links.get("revision"),
            "text_revisions": {mid: text.get("text_revision") for mid, text in texts.items()},
        },
    }


def project_subject(subject_id: str) -> dict[str, Any]:
    """Convenience read-only path: read once, project once."""
    return project_snapshot(read_legacy_snapshot(subject_id))


__all__ = [
    "READ_PRIORITY",
    "project_snapshot",
    "project_subject",
    "read_legacy_snapshot",
]
