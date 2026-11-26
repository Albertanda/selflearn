"""SL-05 extraction projection and versioned suggestion validation.

The existing study pipeline remains the execution authority.  This module does
not call a model, create a job or bypass the effective-text/source snapshot.
It consumes one *already published* study index and projects its evidence-bound
concepts/questions/relations into the canonical SL-05 store.

The projection is deterministic and idempotent for one published index
revision.  A legacy index produced with an older strategy is not relabelled as
new output; it is reported as ``legacy_schema`` and remains readable through the
old consumers/reference resolver.  New extraction output carries an explicit
schema/prompt version in the window strategy signature, so old checkpoints
cannot be reused as if they were new-schema results.
"""

from __future__ import annotations

import hashlib
import json
from typing import Any, Mapping, Sequence
import uuid

from deeptutor.subjects import study_extract, study_index
from deeptutor.subjects.learning import concepts, contracts, relations
from deeptutor.subjects.workbench_contracts import utc_now
from deeptutor.subjects.workbench_errors import WorkbenchCode, WorkbenchError

EXTRACTION_SCHEMA_VERSION = 2
PROMPT_VERSION = "study_extract_v2"
SUGGESTION_SCHEMA_VERSION = 1
MAX_SUGGESTIONS = 120


def _invalid(detail: str) -> WorkbenchError:
    return WorkbenchError(WorkbenchCode.INVALID_INPUT, detail=detail)


def _canonical(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), default=str)


def _hash(value: Any, length: int = 28) -> str:
    return hashlib.sha256(_canonical(value).encode("utf-8")).hexdigest()[:length]


def _deterministic_request_id(scope: str, revision: str) -> str:
    raw = bytearray(uuid.uuid5(uuid.NAMESPACE_URL, f"selflearn-sl05:{scope}:{revision}").bytes)
    raw[6] = (raw[6] & 0x0F) | 0x40
    raw[8] = (raw[8] & 0x3F) | 0x80
    return str(uuid.UUID(bytes=bytes(raw)))


def current_year(subject_id: str) -> int:
    from deeptutor.subjects import store

    record = store.get_subject(subject_id) or {}
    term = str(record.get("term") or "")
    if term[:4].isdigit():
        return int(term[:4])
    return 0


def window_signature(
    *,
    subject_id: str,
    source_refs: Sequence[Mapping[str, Any]],
    model_fingerprint: str,
    prompt_version: str = PROMPT_VERSION,
    schema_version: int = EXTRACTION_SCHEMA_VERSION,
) -> str:
    """Stable signature for one extraction window, including schema/prompt."""
    refs = [
        [str(item.get("material_id")), str(item.get("material_revision")), str(item.get("text_revision")), str(item.get("block_id"))]
        for item in source_refs
    ]
    seed = {
        "subject_id": subject_id,
        "refs": refs,
        "model_fingerprint": model_fingerprint,
        "prompt_version": prompt_version,
        "schema_version": schema_version,
        "strategy": study_extract.STRATEGY_VERSION,
    }
    return "sig_" + _hash(seed)


def validate_normalization_suggestions(
    payload: Any,
    *,
    subject_id: str = "",
    source_refs: Sequence[Mapping[str, Any]] = (),
    max_suggestions: int = MAX_SUGGESTIONS,
) -> dict[str, Any]:
    """Validate model alias/name suggestions separately from source extraction.

    A suggested normalized name is ``ai_inferred``.  It may carry context refs,
    but it is never relabelled ``source_explicit`` and never becomes a concept
    alias by itself.
    """
    if payload is None:
        return {"schema_version": SUGGESTION_SCHEMA_VERSION, "suggestions": [], "rejected": []}
    if not isinstance(payload, list) or len(payload) > max_suggestions:
        raise _invalid("规范化建议必须是有限数组")
    allowed = {
        (str(ref.get("material_id")), str(ref.get("block_id")), str(ref.get("quote") or ""))
        for ref in source_refs
    }
    out = []
    rejected = []
    seen = set()
    for raw in payload:
        if not isinstance(raw, Mapping):
            rejected.append({"reason": "not_object"})
            continue
        literal = raw.get("literal") or raw.get("name") or raw.get("display_name")
        if not isinstance(literal, str) or not literal.strip() or len(literal) > 512:
            rejected.append({"reason": "invalid_literal"})
            continue
        language = raw.get("language") or "und"
        if not isinstance(language, str) or len(language) > 35:
            rejected.append({"reason": "invalid_language", "literal": literal[:64]})
            continue
        refs = raw.get("source_refs") or raw.get("evidence") or []
        if not isinstance(refs, list):
            rejected.append({"reason": "invalid_refs", "literal": literal[:64]})
            continue
        validated_refs = []
        for ref in refs:
            if not isinstance(ref, Mapping):
                continue
            key = (str(ref.get("material_id")), str(ref.get("block_id")), str(ref.get("quote") or ""))
            if allowed and key not in allowed:
                rejected.append({"reason": "quote_not_in_window", "literal": literal[:64]})
                break
            try:
                if not subject_id:
                    raise ValueError("subject required")
                validated_refs.append(concepts.source_ref_from_spec(subject_id, ref))
            except Exception:
                # A suggestion's refs are checked later against the current
                # subject by the review layer; here retain only exact-window refs.
                validated_refs.append(dict(ref))
        else:
            key = (language.casefold(), literal.strip().casefold())
            if key in seen:
                continue
            seen.add(key)
            out.append(
                {
                    "literal": literal.strip(),
                    "language": language,
                    "origin": "ai_inferred",
                    "review_state": "proposed",
                    "source_refs": validated_refs,
                    "source_explicit": False,
                }
            )
    return {
        "schema_version": SUGGESTION_SCHEMA_VERSION,
        "suggestions": out,
        "rejected": rejected[:50],
    }


def validate_relation_suggestions(
    payload: Any,
    *,
    max_suggestions: int = MAX_SUGGESTIONS,
) -> dict[str, Any]:
    if payload is None:
        return {"schema_version": SUGGESTION_SCHEMA_VERSION, "suggestions": [], "rejected": []}
    if not isinstance(payload, list) or len(payload) > max_suggestions:
        raise _invalid("关系建议必须是有限数组")
    out = []
    rejected = []
    for raw in payload:
        if not isinstance(raw, Mapping) or raw.get("predicate") not in ("requires", "applies_under"):
            rejected.append({"reason": "invalid_predicate"})
            continue
        first = raw.get("from") or raw.get("from_concept_id")
        second = raw.get("to") or raw.get("to_concept_id")
        if isinstance(first, Mapping):
            first = first.get("id")
        if isinstance(second, Mapping):
            second = second.get("id")
        if not isinstance(first, str) or not isinstance(second, str) or first == second:
            rejected.append({"reason": "invalid_endpoints"})
            continue
        refs = raw.get("source_refs")
        if not isinstance(refs, list) or not refs:
            rejected.append({"reason": "missing_evidence", "from": first, "to": second})
            continue
        out.append(
            {
                "from_concept_id": first,
                "to_concept_id": second,
                "predicate": raw["predicate"],
                "source_refs": [dict(ref) for ref in refs if isinstance(ref, Mapping)][:20],
                "origin": "ai_inferred",
                "review_state": "proposed",
                "source_explicit": False,
            }
        )
    return {"schema_version": SUGGESTION_SCHEMA_VERSION, "suggestions": out, "rejected": rejected[:50]}


def _canonical_concept_id(subject_id: str, old_id: str, name: str, refs: Sequence[Mapping[str, Any]]) -> str:
    return "con_" + _hash(
        {
            "subject_id": subject_id,
            "old_id": old_id,
            "name": name,
            "refs": [[r.get("material_id"), r.get("block_id"), r.get("quote")] for r in refs],
        }
    )


def _source_refs_from_anchors(subject_id: str, anchors: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    out = []
    for anchor in anchors:
        try:
            out.append(
                concepts.source_ref_from_spec(
                    subject_id,
                    {
                        "material_id": anchor.get("material_id"),
                        "block_id": anchor.get("block_id"),
                        "quote": anchor.get("quote"),
                        "material_revision": anchor.get("material_revision"),
                        "source_sha256": anchor.get("artifact_sha256"),
                        "text_revision": anchor.get("text_revision"),
                        "locator": anchor.get("locator"),
                    },
                )
            )
        except Exception:
            continue
    return out


def _concept_payload(
    subject_id: str,
    old: Mapping[str, Any],
    refs: Sequence[Mapping[str, Any]],
    *,
    existing_id: str | None = None,
) -> dict[str, Any]:
    name = str(old.get("name") or "").strip()
    if not name:
        raise _invalid("提取概念缺少名称")
    ident = existing_id or _canonical_concept_id(subject_id, str(old.get("concept_id") or ""), name, refs)
    aliases = []
    joined = "\n".join(str(ref.get("quote") or "") for ref in refs)
    if name in joined:
        aliases.append(
            {
                "language": "und",
                "literal": name,
                "origin": "source_explicit",
                "evidence": [dict(ref) for ref in refs if name in str(ref.get("quote") or "")][:20],
                "review_state": "confirmed",
            }
        )
    for alias in old.get("aliases") or []:
        if not isinstance(alias, str) or alias == name:
            continue
        if alias in joined:
            aliases.append(
                {
                    "language": "und",
                    "literal": alias,
                    "origin": "source_explicit",
                    "evidence": [dict(ref) for ref in refs if alias in str(ref.get("quote") or "")][:20],
                    "review_state": "proposed",
                }
            )
        else:
            aliases.append(
                {
                    "language": "und",
                    "literal": alias,
                    "origin": "ai_inferred",
                    "evidence": [],
                    "review_state": "proposed",
                }
            )
    payload = {
        "id": ident,
        "display_name": name,
        "kind": "concept",
        "aliases": aliases[:100],
        "course_node_ids": [],
        "descriptions": [],
        "evidence": [dict(ref) for ref in refs][:200],
        "revision": "crev_" + _hash({"id": ident, "nonce": utc_now()}),
        "redirects": [],
    }
    try:
        return contracts.validate_concept(payload)
    except contracts.ContractViolation:
        # A concept that cannot preserve its evidence is not published; the
        # caller records the rejection rather than silently dropping it.
        raise


def _refresh_projected_concept(subject_id: str, record: dict[str, Any], name: str, refs: Sequence[Mapping[str, Any]]) -> bool:
    """Refresh evidence only when the new source proves the same identity."""
    payload = record["payload"]
    names = {str(payload.get("display_name") or "").strip().casefold()}
    names.update(
        str(alias.get("literal") or "").strip().casefold()
        for alias in payload.get("aliases") or []
        if alias.get("origin") == "source_explicit" and alias.get("review_state") != "rejected"
    )
    name = name.strip()
    if not name or name.casefold() not in names or not any(name in str(ref.get("quote") or "") for ref in refs):
        return False

    def refresh(old_refs: Sequence[Mapping[str, Any]], new_refs: Sequence[Mapping[str, Any]], limit: int) -> list[dict[str, Any]]:
        materials = {str(ref.get("material_id")) for ref in new_refs}
        retained = [dict(ref) for ref in old_refs if str(ref.get("material_id")) not in materials or concepts._current_ref(subject_id, ref)["validity"] != "stale"]
        seen = {_canonical(ref) for ref in retained}
        for ref in new_refs:
            if len(retained) >= limit:
                break
            if _canonical(ref) not in seen:
                retained.append(dict(ref))
                seen.add(_canonical(ref))
        return retained

    before = _canonical(payload)
    payload["evidence"] = refresh(payload.get("evidence") or [], refs, 200)
    for alias in payload.get("aliases") or []:
        if alias.get("origin") != "source_explicit":
            continue
        literal = str(alias.get("literal") or "")
        alias_refs = [ref for ref in refs if literal and literal in str(ref.get("quote") or "")]
        if alias_refs:
            alias["evidence"] = refresh(alias.get("evidence") or [], alias_refs, 64)
    if _canonical(payload) != before:
        concepts._touch(record)
    return True


def _question_raw(subject_id: str, old: Mapping[str, Any]) -> dict[str, Any] | None:
    refs = _source_refs_from_anchors(subject_id, list(old.get("source_refs") or []))
    if not refs:
        return None
    text = str(old.get("text") or "")
    if not text:
        return None
    status = str(old.get("extraction_status") or "incomplete")
    extra_refs: list[dict[str, Any]] = []

    def _part(ident: str, ref_specs: Any) -> dict[str, Any] | None:
        if not isinstance(ref_specs, list) or not ref_specs:
            return None
        built = []
        for spec in ref_specs:
            if not isinstance(spec, Mapping):
                continue
            try:
                ref = concepts.source_ref_from_spec(
                    subject_id,
                    {
                        **dict(spec),
                        "material_id": spec.get("material_id") or old.get("material_id"),
                    },
                )
            except Exception:
                continue
            built.append(ref)
            if all(_canonical(ref) != _canonical(item) for item in refs):
                extra_refs.append(ref)
        if not built:
            return None
        return {
            "id": ident,
            "kind": "text",
            "text": "\n".join(str(item.get("quote") or "") for item in built),
            "source_refs": built,
            "completeness": "complete",
        }

    conditions = []
    for index, ref_spec in enumerate(old.get("conditions") or []):
        part = _part(f"condition_{index + 1}", [ref_spec])
        if part is not None:
            conditions.append(part)
    subquestions = []
    for index, child in enumerate(old.get("subquestions") or []):
        if not isinstance(child, Mapping):
            continue
        part = _part(f"subquestion_{index + 1}", child.get("source_refs") or [child])
        if part is not None:
            subquestions.append(
                {
                    "id": f"sub_{index + 1}",
                    "label": str(child.get("label") or str(index + 1)),
                    "statement_parts": [part],
                }
            )
    raw = {
        "material_id": str(old.get("material_id") or refs[0]["material_id"]),
        "source_number": old.get("number"),
        "course_node_ids": [],
        "statement_parts": [
            {
                "id": "stmt_1",
                "kind": "text",
                "text": text,
                "source_refs": refs,
                "completeness": "complete",
            }
        ],
        "conditions": conditions,
        "subquestions": subquestions,
        "source_answer": old.get("source_answer"),
        "source_analysis": old.get("source_analysis"),
        "source_refs": [*refs, *extra_refs],
        "extraction_status": status,
        "missing_parts": list(old.get("missing_parts") or (["来源未提供完整题干或条件"] if status != "complete" else [])),
    }
    return raw


def publish_index(subject_id: str, index: Mapping[str, Any] | None = None) -> dict[str, Any]:
    """Project one published study index into canonical entities, idempotently."""
    index = index if index is not None else study_index.read_index(subject_id)
    if index is None:
        return {"status": "no_index", "concepts": 0, "questions": 0, "relations": 0}
    if str(index.get("strategy") or "") != study_extract.STRATEGY_VERSION:
        return {
            "status": "legacy_schema",
            "index_revision": str(index.get("revision") or ""),
            "strategy": str(index.get("strategy") or ""),
            "concepts": 0,
            "questions": 0,
            "relations": 0,
        }
    state = concepts.read_state(subject_id)
    revision = str(index.get("revision") or "")
    publication = state.get("source_publication") or {}
    if publication.get("index_revision") == revision:
        return {
            "status": "duplicate",
            "index_revision": revision,
            "concepts": int(publication.get("concepts") or 0),
            "questions": int(publication.get("questions") or 0),
            "relations": int(publication.get("relations") or 0),
        }

    @concepts.publication_source_scope()
    def mutate(state: dict[str, Any]) -> dict[str, Any]:
        old = state.get("source_publication") or {}
        concept_map: dict[str, str] = dict(old.get("concept_map") or {})
        question_map: dict[str, str] = dict(old.get("question_map") or {})
        skipped = []
        concept_count = 0
        question_count = 0
        relation_count = 0
        # Concepts first.
        for row in index.get("concepts") or []:
            old_id = str(row.get("concept_id") or "")
            refs = _source_refs_from_anchors(subject_id, list(row.get("source_refs") or []))
            if not refs:
                skipped.append({"kind": "concept", "id": old_id, "reason": "stale_or_missing_source"})
                continue
            try:
                payload = _concept_payload(subject_id, row, refs)
            except Exception:
                skipped.append({"kind": "concept", "id": old_id, "reason": "contract_rejected"})
                continue
            # The original projection identity is the anchor for later manual
            # merge and split decisions. A changed extraction hash must not
            # create a new active concept or discard a split's choices.
            if old_id in concept_map:
                resolution = concepts.resolve_concept(state, concept_map[old_id])
                if resolution.get("status") == "resolved":
                    target = state["concepts"][resolution["canonical_id"]]
                    if not _refresh_projected_concept(subject_id, target, str(row.get("name") or ""), refs):
                        skipped.append({"kind": "concept", "id": old_id, "reason": "identity_not_confirmed"})
                else:
                    skipped.append({"kind": "concept", "id": old_id, "reason": "identity_" + str(resolution.get("status") or "unresolved")})
                continue
            existing = state["concepts"].get(payload["id"])
            if existing is None:
                state["concepts"][payload["id"]] = {
                    "payload": payload,
                    "status": "active",
                    "merged_into": None,
                    "split_into": [],
                    "legacy_ids": [],
                    "created_at": utc_now(),
                    "updated_at": utc_now(),
                }
                concept_count += 1
            concept_map[old_id] = str(payload["id"])
        # Questions.
        for row in index.get("questions") or []:
            old_id = str(row.get("question_id") or "")
            raw = _question_raw(subject_id, row)
            if raw is None:
                skipped.append({"kind": "question", "id": old_id, "reason": "stale_or_missing_source"})
                continue
            try:
                # Import lazily to avoid a questions <-> extraction cycle.
                from deeptutor.subjects.learning import questions

                payload, units = questions.normalize_question_input(
                    subject_id,
                    raw,
                    question_id="qst_" + _hash({"subject_id": subject_id, "old_id": old_id, "refs": raw["source_refs"]}),
                )
            except Exception:
                skipped.append({"kind": "question", "id": old_id, "reason": "contract_rejected"})
                continue
            existing = state["questions"].get(payload["id"])
            if existing is None:
                state["questions"][payload["id"]] = {
                    "payload": payload,
                    "source_units": units,
                    "legacy_ids": [old_id],
                    "created_at": utc_now(),
                    "updated_at": utc_now(),
                }
                question_count += 1
            else:
                if old_id not in existing.setdefault("legacy_ids", []):
                    existing["legacy_ids"].append(old_id)
            question_map[old_id] = payload["id"]
            state["legacy"][f"question:{old_id}"] = {
                "status": "mapped",
                "concept_id": payload["id"],
                "candidate_ids": [],
                "name": str(row.get("number") or ""),
                "reason": "published_study_index",
            }
        # Exam signals become proposed/old-reviewed signal entities plus one
        # exam_signal relation per mapped concept.  The negated sentence and its
        # term/year stay in the signal row.
        signal_count = 0
        for signal in index.get("exam_signals") or []:
            refs = _source_refs_from_anchors(subject_id, list(signal.get("source_refs") or []))
            if not refs:
                skipped.append({"kind": "signal", "id": signal.get("signal_id"), "reason": "stale_source"})
                continue
            concept_ids = [str(item) for item in signal.get("concept_ids") or [] if str(item) in concept_map]
            if not concept_ids:
                skipped.append({"kind": "signal", "id": signal.get("signal_id"), "reason": "unmapped_concept"})
                continue
            for old_concept_id in concept_ids:
                raw = {
                    "predicate": "exam_signal",
                    "from": {"kind": "exam_signal", "id": "sig_pending_" + _hash(str(signal.get("signal_id") or ""))[:24]},
                    "to": {"kind": "concept", "id": concept_map[old_concept_id]},
                    "source_refs": refs,
                    "origin": "user_asserted" if signal.get("speaker_verified") else "ai_inferred",
                    "review_state": str(signal.get("review_state") or "proposed"),
                    "exam_signal": {
                        "claim": str(signal.get("claim") or "uncertain"),
                        "quote": str(signal.get("quote") or ""),
                        "term": signal.get("term"),
                        "exam_year": signal.get("exam_year"),
                    },
                }
                try:
                    result = relations.create_relation(
                        state,
                        subject_id,
                        raw,
                        request_id="ingest",
                        current_year=current_year(subject_id),
                        allow_reviewed_import=True,
                    )
                    relation = result.get("relation") or {}
                    signal_row = result.get("signal") or {}
                    signal_id = str(signal_row.get("signal_id") or (relation.get("from") or {}).get("id") or "")
                    if signal_id and signal_id in state["signals"]:
                        state["signals"][signal_id]["review_state"] = str(signal.get("review_state") or "proposed")
                        if signal.get("signal_kind"):
                            state["signals"][signal_id]["signal_kind"] = signal["signal_kind"]
                    if result.get("created"):
                        signal_count += 1
                except Exception:
                    skipped.append({"kind": "signal", "id": signal.get("signal_id"), "reason": "relation_rejected"})
        # Relations, only after both endpoint maps exist.
        for row in index.get("relations") or []:
            old_from = row.get("from") or {}
            old_to = row.get("to") or {}
            first = _map_endpoint(old_from, concept_map, question_map)
            second = _map_endpoint(old_to, concept_map, question_map)
            if first is None or second is None:
                skipped.append({"kind": "relation", "id": row.get("relation_id"), "reason": "unmapped_endpoint"})
                continue
            refs = _source_refs_from_anchors(subject_id, list(row.get("source_refs") or []))
            if not refs:
                skipped.append({"kind": "relation", "id": row.get("relation_id"), "reason": "stale_source"})
                continue
            review_state = str(row.get("review_state") or "proposed")
            if review_state not in ("proposed", "confirmed", "rejected"):
                review_state = "proposed"
            raw = {
                "predicate": row.get("predicate"),
                "from": first,
                "to": second,
                "source_refs": refs,
                "origin": "user_asserted" if row.get("created_by") == "user" else "ai_inferred",
                "review_state": review_state,
            }
            try:
                result = relations.create_relation(
                    state,
                    subject_id,
                    raw,
                    request_id="ingest",
                    current_year=current_year(subject_id),
                    allow_reviewed_import=True,
                )
                if result.get("created"):
                    relation_count += 1
            except Exception:
                skipped.append({"kind": "relation", "id": row.get("relation_id"), "reason": "relation_rejected"})
        state["source_publication"] = {
            "index_revision": revision,
            "strategy": str(index.get("strategy") or ""),
            "schema_version": EXTRACTION_SCHEMA_VERSION,
            "prompt_version": PROMPT_VERSION,
            "published_at": utc_now(),
            "concept_map": concept_map,
            "question_map": question_map,
            "concepts": concept_count,
            "questions": question_count,
            "relations": relation_count,
            "skipped": skipped[:200],
        }
        return {
            "status": "published",
            "index_revision": revision,
            "concepts": concept_count,
            "questions": question_count,
            "relations": relation_count,
            "skipped": skipped[:200],
        }

    return concepts.run_command(
        subject_id,
        request_id=_deterministic_request_id("ingest", revision),
        expected_revision=state["revision"],
        action="ingest_study_index",
        payload={"index_revision": revision, "strategy": index.get("strategy")},
        mutate=mutate,
    )


def _map_endpoint(endpoint: Mapping[str, Any], concept_map: Mapping[str, str], question_map: Mapping[str, str]) -> dict[str, str] | None:
    kind = str(endpoint.get("kind") or "")
    ident = str(endpoint.get("id") or "")
    if kind == "concept":
        target = concept_map.get(ident)
        return {"kind": "concept", "id": target} if target else None
    if kind == "question":
        target = question_map.get(ident)
        return {"kind": "question", "id": target} if target else None
    if kind in ("material", "exam_signal", "wrong_entry", "course_node"):
        return {"kind": kind, "id": ident}
    return None


__all__ = [
    "EXTRACTION_SCHEMA_VERSION",
    "PROMPT_VERSION",
    "SUGGESTION_SCHEMA_VERSION",
    "publish_index",
    "validate_normalization_suggestions",
    "validate_relation_suggestions",
    "window_signature",
]
