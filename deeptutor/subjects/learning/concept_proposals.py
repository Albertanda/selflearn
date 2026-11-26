"""Bounded alias/merge and concept-relation suggestions.

Suggestions are deterministic, evidence-linked candidates.  They are computed
from exact source mentions and a small token bucket index, so the service never
compares every concept with every other concept.  Nothing here writes a merge
or a confirmed relation: the caller must review the candidate through the
normal review API.

The intentionally hard cases (boundary vs initial condition, inheritance vs
implementation, valid vs revocable) remain separate unless an explicit alias or
human decision says otherwise.  A name-only similarity is not identity.
"""

from __future__ import annotations

import copy
import hashlib
import re
from typing import Any, Mapping, Sequence
import unicodedata

from deeptutor.subjects.learning import concepts
from deeptutor.subjects.workbench_errors import WorkbenchCode, WorkbenchError

MAX_CANDIDATES = 120
MAX_BUCKET_MEMBERS = 24
MAX_COMPARISONS = 2_048
MAX_HINTS = 200
_TOKEN_RE = re.compile(r"[a-z0-9]+|[\u4e00-\u9fff]{1,4}")


def _invalid(detail: str) -> WorkbenchError:
    return WorkbenchError(WorkbenchCode.INVALID_INPUT, detail=detail)


def _canonical(value: Any) -> str:
    import json

    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), default=str)


def _norm_literal(value: str) -> str:
    text = unicodedata.normalize("NFKC", value).casefold()
    return re.sub(r"[\s\W_]+", "", text, flags=re.UNICODE)


def _tokens(value: str) -> set[str]:
    text = unicodedata.normalize("NFKC", value).casefold()
    tokens = set(_TOKEN_RE.findall(text))
    # CJK compact words are not word-delimited; bigrams give a bounded,
    # language-neutral similarity signal.
    cjk = re.sub(r"[^\u4e00-\u9fff]", "", text)
    tokens.update(cjk[index : index + 2] for index in range(max(0, len(cjk) - 1)))
    return {item for item in tokens if item}


def _mentions(state: Mapping[str, Any]) -> list[dict[str, Any]]:
    out = []
    for concept_id, record in state["concepts"].items():
        if record["status"] != "active":
            continue
        payload = record["payload"]
        literals = [("display", payload["display_name"], [])]
        for alias in payload.get("aliases") or []:
            literals.append(("alias", alias["literal"], alias.get("evidence") or []))
        for index, (kind, literal, refs) in enumerate(literals):
            out.append(
                {
                    "concept_id": concept_id,
                    "kind": kind,
                    "literal": literal,
                    "norm": _norm_literal(literal),
                    "tokens": _tokens(literal),
                    "refs": refs,
                    "course_node_ids": payload.get("course_node_ids") or [],
                    "concept_kind": payload.get("kind"),
                }
            )
    return out


def _evidence_key(row: Mapping[str, Any]) -> set[str]:
    return {
        f"{ref.get('material_id')}|{ref.get('block_id')}"
        for ref in row.get("refs") or []
        if isinstance(ref, Mapping)
    }


def propose(subject_id: str, *, max_candidates: int = MAX_CANDIDATES) -> dict[str, Any]:
    """Return bounded alias/merge suggestions without any model or write."""
    state = concepts.read_state(subject_id)
    mentions = _mentions(state)
    # Bucket by the first token; do not build a global O(n^2) pair list.
    buckets: dict[str, list[dict[str, Any]]] = {}
    for mention in mentions:
        # Register a few short token buckets rather than one arbitrary first
        # token.  This keeps related CJK phrases comparable while the bucket
        # member/comparison caps still bound total work.
        keys = sorted(
            (token for token in mention["tokens"] if 2 <= len(token) <= 6),
            key=lambda item: (len(item), item),
        )[:6]
        if not keys and mention["tokens"]:
            keys = [sorted(mention["tokens"])[0]]
        for key in keys:
            buckets.setdefault(key, []).append(mention)
    candidates: list[dict[str, Any]] = []
    comparisons = 0
    seen: set[tuple[str, str]] = set()
    max_candidates = max(1, min(MAX_CANDIDATES, int(max_candidates)))
    for token in sorted(buckets):
        rows = sorted(buckets[token], key=lambda item: (item["concept_id"], item["literal"]))[:MAX_BUCKET_MEMBERS]
        for index, first in enumerate(rows):
            if len(candidates) >= max_candidates or comparisons >= MAX_COMPARISONS:
                break
            for second in rows[index + 1 :]:
                comparisons += 1
                if comparisons > MAX_COMPARISONS:
                    break
                if first["concept_id"] == second["concept_id"]:
                    continue
                pair = tuple(sorted((first["concept_id"], second["concept_id"])))
                if pair in seen:
                    continue
                if first["concept_kind"] != second["concept_kind"]:
                    continue
                exact = first["norm"] == second["norm"] and first["norm"]
                union = first["tokens"] | second["tokens"]
                jaccard = len(first["tokens"] & second["tokens"]) / len(union) if union else 0.0
                shared_source = bool(_evidence_key(first) & _evidence_key(second))
                shared_node = bool(set(first["course_node_ids"]) & set(second["course_node_ids"]))
                if not exact and jaccard < 0.60:
                    continue
                # Same normalized literal is the only safe high-confidence
                # candidate; all other similarities stay low-confidence.
                score = 0.95 if exact else round(0.45 + min(0.35, jaccard * 0.35), 3)
                high_risk = bool(first["kind"] == "alias" or second["kind"] == "alias") and not exact
                seen.add(pair)
                proposal_id = "prop_" + hashlib.sha256(
                    _canonical(["concept_alias", subject_id, pair, first["literal"], second["literal"]]).encode()
                ).hexdigest()[:24]
                candidates.append(
                    {
                        "id": proposal_id,
                        "kind": "alias",
                        "predicate": "alias_of",
                        "from_concept_id": first["concept_id"],
                        "to_concept_id": second["concept_id"],
                        "literals": [first["literal"], second["literal"]],
                        "reason": "exact_or_bounded_token_similarity",
                        "score": score,
                        "origin": "ai_inferred",
                        "review_state": "proposed",
                        "risk": high_risk,
                        "high_risk": high_risk,
                        "needs_explicit_choice": True,
                        "source_refs": [*copy.deepcopy(first["refs"])[:3], *copy.deepcopy(second["refs"])[:3]],
                    }
                )
                if len(candidates) >= max_candidates:
                    break
        if len(candidates) >= max_candidates or comparisons >= MAX_COMPARISONS:
            break
    candidates.sort(key=lambda item: (-float(item["score"]), item["id"]))
    return {
        "revision": state["revision"],
        "proposals": candidates,
        "items": candidates,
        "count": len(candidates),
        "bounded": {"max_candidates": max_candidates, "max_comparisons": MAX_COMPARISONS, "comparisons": comparisons},
        "note": "Candidates never change concept identity automatically.",
    }


def propose_relations(
    subject_id: str,
    hints: Sequence[Mapping[str, Any]] | None = None,
    *,
    max_candidates: int = MAX_CANDIDATES,
) -> dict[str, Any]:
    """Turn bounded model hints into proposed concepts relations.

    A hint must point at two existing concepts and carry an exact source
    reference.  No relation is persisted here; the review service is the only
    writer.
    """
    state = concepts.read_state(subject_id)
    if hints is None:
        hints = []
    if not isinstance(hints, Sequence) or isinstance(hints, (str, bytes)) or len(hints) > MAX_HINTS:
        raise _invalid("关系建议必须是有限数组")
    candidates: list[dict[str, Any]] = []
    max_candidates = max(1, min(MAX_CANDIDATES, int(max_candidates)))
    for raw in hints:
        if len(candidates) >= max_candidates:
            break
        if not isinstance(raw, Mapping):
            continue
        predicate = raw.get("predicate")
        if predicate not in ("requires", "applies_under"):
            continue
        first = raw.get("from_concept_id") or raw.get("from")
        second = raw.get("to_concept_id") or raw.get("to")
        if not isinstance(first, str) or not isinstance(second, str):
            continue
        resolved_first = concepts.resolve_concept(state, first)
        resolved_second = concepts.resolve_concept(state, second)
        if resolved_first["status"] != "resolved" or resolved_second["status"] != "resolved":
            continue
        if resolved_first["canonical_id"] == resolved_second["canonical_id"]:
            continue
        refs = raw.get("source_refs")
        try:
            built = [concepts.source_ref_from_spec(subject_id, ref) for ref in refs] if isinstance(refs, list) else []
        except WorkbenchError:
            continue
        if not built:
            continue
        quote = str(raw.get("quote") or (built[0].get("quote") if built else ""))
        if quote and quote not in "\n".join(str(ref.get("quote") or "") for ref in built):
            continue
        proposal_id = "prop_" + hashlib.sha256(
            _canonical([predicate, resolved_first["canonical_id"], resolved_second["canonical_id"], built]).encode()
        ).hexdigest()[:24]
        candidates.append(
            {
                "id": proposal_id,
                "kind": "relation",
                "predicate": predicate,
                "from": {"kind": "concept", "id": resolved_first["canonical_id"]},
                "to": {"kind": "concept", "id": resolved_second["canonical_id"]},
                "source_refs": built,
                "origin": "ai_inferred",
                "review_state": "proposed",
                "risk": predicate == "requires",
                "high_risk": False,
                "needs_explicit_choice": True,
                "reason": "bounded_explicit_hint",
            }
        )
    return {
        "revision": state["revision"],
        "proposals": candidates,
        "items": candidates,
        "count": len(candidates),
        "note": "Model suggestions are never confirmed automatically.",
    }


# Stable aliases for callers that used an earlier draft name.
def generate(subject_id: str, **kwargs: Any) -> dict[str, Any]:
    return propose(subject_id, **kwargs)


def list_proposals(subject_id: str, **kwargs: Any) -> dict[str, Any]:
    return propose(subject_id, **kwargs)


__all__ = ["generate", "list_proposals", "propose", "propose_relations"]
