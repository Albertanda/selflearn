"""One resolver for old ids, redirects and canonical ids (C01/C10/C15).

Old knowledge points and old study questions remain readable.  Resolution
never equates a name with an identity: a matching name yields candidates only,
an unmapped legacy record is explicitly ``legacy_unmapped``, a merged id follows
its bounded redirect, and a split id returns every choice instead of picking
one.  Deleted/stale source data carries a reason so the UI can show a broken
source rather than silently reconnecting to a same-named new object.
"""

from __future__ import annotations

import copy
from typing import Any, Mapping

from deeptutor.subjects import material_catalog, source_anchors, study_index
from deeptutor.subjects.learning import concepts, questions
from deeptutor.subjects.workbench_errors import WorkbenchCode, WorkbenchError


def _invalid(detail: str) -> WorkbenchError:
    return WorkbenchError(WorkbenchCode.INVALID_INPUT, detail=detail)


def _legacy_concept_candidates(state: Mapping[str, Any], name: str) -> list[str]:
    needle = str(name or "").strip().casefold()
    if not needle:
        return []
    found = []
    for concept_id, record in state["concepts"].items():
        if record["status"] != "active":
            continue
        payload = record["payload"]
        literals = [str(payload.get("display_name") or "")]
        literals.extend(str(alias.get("literal") or "") for alias in payload.get("aliases") or [])
        if any(literal.strip().casefold() == needle for literal in literals):
            found.append(concept_id)
    return sorted(set(found))


def _concept_view(subject_id: str, state: Mapping[str, Any], concept_id: str, resolution: Mapping[str, Any]) -> dict[str, Any]:
    canonical = resolution.get("canonical_id")
    record = state["concepts"].get(str(canonical)) if canonical else None
    if record is None:
        return {}
    return concepts._public_concept(subject_id, record, canonical_id=str(canonical))


def _question_view(subject_id: str, state: Mapping[str, Any], question_id: str) -> tuple[dict[str, Any] | None, str]:
    record = state["questions"].get(question_id)
    if record is None:
        return None, "not_found"
    view = questions._public_question(subject_id, record)
    return view, str(view.get("validity") or "stale")


def resolve(subject_id: str, kind: str, entity_id: str) -> dict[str, Any]:
    """Resolve ``concept``/``question``/``exam_signal``/``wrong_entry`` ids."""
    if kind not in ("concept", "question", "exam_signal", "wrong_entry"):
        raise _invalid("引用类型非法")
    if not isinstance(entity_id, str) or not entity_id:
        raise _invalid("引用 id 非法")
    state = concepts.read_state(subject_id)
    if kind == "concept":
        resolution = concepts.resolve_concept(state, entity_id)
        if resolution["status"] == "resolved":
            concept = _concept_view(subject_id, state, entity_id, resolution)
            validity = str(concept.get("validity") or "stale")
            return {
                "kind": kind,
                "requested_id": entity_id,
                "status": "resolved" if validity == "current" else ("source_deleted" if validity == "source_deleted" else "stale"),
                "canonical_id": resolution["canonical_id"],
                "concept": concept,
                "redirect_path": resolution["path"],
                "choices": [],
                "reason": "redirect" if len(resolution["path"]) > 1 else "canonical",
            }
        if resolution["status"] == "ambiguous":
            choices = []
            for choice in resolution.get("choices") or []:
                sub = concepts.resolve_concept(state, str(choice))
                if sub["status"] == "resolved":
                    choices.append(_concept_view(subject_id, state, str(choice), sub))
            return {
                "kind": kind,
                "requested_id": entity_id,
                "status": "ambiguous",
                "canonical_id": None,
                "concept": None,
                "choices": choices,
                "reason": "split_requires_choice",
            }
        publication = state.get("source_publication") or {}
        mapped = (publication.get("concept_map") or {}).get(entity_id)
        if mapped:
            sub = concepts.resolve_concept(state, str(mapped))
            if sub["status"] == "resolved":
                concept = _concept_view(subject_id, state, str(mapped), sub)
                validity = str(concept.get("validity") or "stale")
                return {
                    "kind": kind,
                    "requested_id": entity_id,
                    "status": "resolved" if validity == "current" else ("source_deleted" if validity == "source_deleted" else "stale"),
                    "canonical_id": sub["canonical_id"],
                    "concept": concept,
                    "redirect_path": sub["path"],
                    "choices": [],
                    "reason": "legacy_map",
                }
            if sub["status"] == "ambiguous":
                choices = [
                    _concept_view(subject_id, state, str(choice), concepts.resolve_concept(state, str(choice)))
                    for choice in sub.get("choices") or []
                ]
                return {
                    "kind": kind,
                    "requested_id": entity_id,
                    "status": "ambiguous",
                    "canonical_id": None,
                    "concept": None,
                    "choices": [item for item in choices if item],
                    "reason": "split_requires_choice",
                }
        legacy = state["legacy"].get(entity_id)
        if legacy is not None:
            if legacy.get("status") == "mapped" and legacy.get("concept_id"):
                sub = concepts.resolve_concept(state, str(legacy["concept_id"]))
                if sub["status"] == "resolved":
                    concept = _concept_view(subject_id, state, str(legacy["concept_id"]), sub)
                    validity = str(concept.get("validity") or "stale")
                    return {
                        "kind": kind,
                        "requested_id": entity_id,
                        "status": "resolved" if validity == "current" else ("source_deleted" if validity == "source_deleted" else "stale"),
                        "canonical_id": sub["canonical_id"],
                        "concept": concept,
                        "redirect_path": sub["path"],
                        "choices": [],
                        "reason": "legacy_explicit_map",
                    }
                if sub["status"] == "ambiguous":
                    return {
                        "kind": kind, "requested_id": entity_id, "status": "ambiguous",
                        "canonical_id": None, "concept": None,
                        "choices": [_concept_view(subject_id, state, choice, concepts.resolve_concept(state, choice)) for choice in sub["choices"]],
                        "reason": "split_requires_choice",
                    }
            if legacy.get("status") == "candidate":
                choices = [_concept_view(subject_id, state, cid, concepts.resolve_concept(state, cid)) for cid in legacy.get("candidate_ids") or []]
                return {
                    "kind": kind,
                    "requested_id": entity_id,
                    "status": "candidate",
                    "canonical_id": None,
                    "concept": None,
                    "choices": [item for item in choices if item],
                    "reason": "name_match_requires_confirmation",
                }
            return {
                "kind": kind,
                "requested_id": entity_id,
                "status": "legacy_unmapped",
                "canonical_id": None,
                "concept": None,
                "choices": [],
                "reason": str(legacy.get("reason") or "legacy_unmapped"),
            }
        # A raw old concept id can still be projected from the old read index,
        # but not as a canonical fact.
        index = study_index.read_index(subject_id)
        old = next((row for row in (index or {}).get("concepts") or [] if str(row.get("concept_id")) == entity_id), None)
        if old is not None:
            candidates = _legacy_concept_candidates(state, str(old.get("name") or ""))
            return {
                "kind": kind,
                "requested_id": entity_id,
                "status": "legacy_unmapped",
                "canonical_id": None,
                "concept": None,
                "legacy_projection": copy.deepcopy(dict(old)),
                "choices": [
                    _concept_view(subject_id, state, cid, concepts.resolve_concept(state, cid))
                    for cid in candidates
                ],
                "reason": "legacy_index_not_promoted",
            }
        return {"kind": kind, "requested_id": entity_id, "status": "not_found", "canonical_id": None, "concept": None, "choices": [], "reason": "not_found"}

    if kind == "question":
        publication = state.get("source_publication") or {}
        mapped = (publication.get("question_map") or {}).get(entity_id)
        if mapped:
            view, validity = _question_view(subject_id, state, str(mapped))
            if view is None:
                return {"kind": kind, "requested_id": entity_id, "status": "legacy_unmapped", "canonical_id": None, "question": None, "choices": [], "reason": "mapping_target_missing"}
            if validity == "current":
                return {"kind": kind, "requested_id": entity_id, "status": "resolved", "canonical_id": str(mapped), "question": view, "choices": [], "reason": "legacy_map"}
            if validity == "source_deleted":
                return {"kind": kind, "requested_id": entity_id, "status": "source_deleted", "canonical_id": str(mapped), "question": view, "choices": [], "reason": "source_deleted"}
            return {"kind": kind, "requested_id": entity_id, "status": "stale", "canonical_id": str(mapped), "question": view, "choices": [], "reason": "source_changed"}
        view, validity = _question_view(subject_id, state, entity_id)
        if view is not None:
            if validity == "current":
                return {"kind": kind, "requested_id": entity_id, "status": "resolved", "canonical_id": entity_id, "question": view, "choices": [], "reason": "canonical"}
            return {
                "kind": kind,
                "requested_id": entity_id,
                "status": "stale" if validity != "source_deleted" else "source_deleted",
                "canonical_id": entity_id,
                "question": view,
                "choices": [],
                "reason": "source_changed" if validity != "source_deleted" else "source_deleted",
            }
        index = study_index.read_index(subject_id)
        old = next((row for row in (index or {}).get("questions") or [] if str(row.get("question_id")) == entity_id), None)
        if old is not None:
            return {
                "kind": kind,
                "requested_id": entity_id,
                "status": "legacy_unmapped",
                "canonical_id": None,
                "question": copy.deepcopy(dict(old)),
                "legacy_projection": True,
                "choices": [],
                "reason": "legacy_index_not_promoted",
            }
        return {"kind": kind, "requested_id": entity_id, "status": "not_found", "canonical_id": None, "question": None, "choices": [], "reason": "not_found"}

    if kind == "exam_signal":
        signal = state["signals"].get(entity_id)
        if signal is None:
            return {"kind": kind, "requested_id": entity_id, "status": "not_found", "canonical_id": None, "choices": [], "reason": "not_found"}
        from deeptutor.subjects.learning import relations
        view = relations._public_signal(subject_id, signal, state)
        validity = view["validity"]
        return {
            "kind": kind,
            "requested_id": entity_id,
            "status": "resolved" if validity == "current" else "stale",
            "canonical_id": entity_id,
            "signal": view,
            "choices": [],
            "reason": "current" if validity == "current" else "source_changed",
        }

    # wrong_entry has no redirect; existence is the authority.
    from deeptutor.subjects import wrong_book

    entry = next((row for row in wrong_book.load(subject_id) if str(row.get("id")) == entity_id), None)
    if entry is None:
        return {"kind": kind, "requested_id": entity_id, "status": "not_found", "canonical_id": None, "choices": [], "reason": "not_found"}
    return {"kind": kind, "requested_id": entity_id, "status": "resolved", "canonical_id": entity_id, "choices": [], "reason": "attempt_history_is_authority"}


def source_links(subject_id: str, question_id: str) -> list[dict[str, Any]]:
    state = concepts.read_state(subject_id)
    record = state["questions"].get(question_id)
    if record is None:
        return []
    out = []
    for ref in record["payload"].get("source_refs") or []:
        anchor = concepts.anchor_for_ref(subject_id, ref)
        if anchor is None:
            out.append({"status": "stale", "validity": "stale", "reason": "source_changed", "block_id": ref.get("block_id"), "quote": ref.get("quote")})
            continue
        try:
            resolved = source_anchors.resolve_anchor(subject_id, anchor)
        except Exception:
            resolved = {"status": "stale", "url": None, "block_text": None, "anchor": anchor}
        out.append(
            {
                "anchor": anchor,
                "status": resolved.get("status"),
                "url": resolved.get("url"),
                "block_text": resolved.get("block_text"),
                "material_id": anchor["material_id"],
                "block_id": anchor["block_id"],
                "page": anchor.get("page"),
                "slide": anchor.get("slide"),
                "quote": anchor.get("quote"),
            }
        )
    return out[:20]


def question_view(subject_id: str, question_id: str) -> dict[str, Any]:
    """Resolve a wrongbook question link without changing attempts/mastery."""
    resolved = resolve(subject_id, "question", question_id)
    if resolved.get("status") == "ambiguous":
        return resolved
    canonical = str(resolved.get("canonical_id") or "")
    if not canonical:
        return resolved
    state = concepts.read_state(subject_id)
    record = state["questions"].get(canonical)
    if record is None:
        return resolved
    concepts_for_question = []
    for relation in state["relations"].values():
        payload = relation["payload"]
        if payload.get("predicate") != "exercises" or payload.get("review_state") != "confirmed":
            continue
        if (payload.get("from") or {}).get("id") != canonical:
            continue
        concept_id = (payload.get("to") or {}).get("id")
        concept = state["concepts"].get(str(concept_id))
        if concept is not None and concept["status"] == "active":
            concepts_for_question.append(
                {
                    "concept_id": concept_id,
                    "display_name": concept["payload"]["display_name"],
                }
            )
    material_name = None
    try:
        material, _revision, _legacy = material_catalog.find_material(subject_id, str(record["payload"]["material_id"]))
        material_name = str(material.get("filename") or "") or None
    except Exception:
        pass
    return {
        **resolved,
        "material_name": material_name,
        "concepts": concepts_for_question,
        "source_links": source_links(subject_id, canonical),
        "question_links_revision": "canonical",
    }


__all__ = ["question_view", "resolve", "source_links"]
