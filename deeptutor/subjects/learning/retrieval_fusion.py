"""Rank-only fusion for subject retrieval (SL-06-02).

Different retrievers expose scores on incompatible scales (cosine similarity,
BM25, exact-locator scores). They are therefore never added. Each path is
converted to a rank list and combined with reciprocal-rank fusion (RRF).
Role is only a bounded tie-break, never a reason to promote a weaker source.
"""

from __future__ import annotations

from typing import Any, Iterable, Mapping, Sequence

RRF_K = 60.0


def rrf(
    paths: Mapping[str, Sequence[str]],
    *,
    k: float = RRF_K,
    weights: Mapping[str, float] | None = None,
) -> list[dict[str, Any]]:
    """Fuse path rank lists without using their raw scores.

    ``paths`` keys are the public ``matched_by`` labels (``exact``,
    ``keyword``, ``vector``, ``relation``). A unit appearing in several paths
    accumulates one RRF contribution per path, which is still rank-only.
    """
    if not isinstance(paths, Mapping):
        return []
    k = max(1.0, float(k))
    weights = dict(weights or {})
    score: dict[str, float] = {}
    matched: dict[str, list[str]] = {}
    for label, rows in paths.items():
        if not isinstance(rows, Sequence) or isinstance(rows, (str, bytes)):
            continue
        seen: set[str] = set()
        rank = 0
        for row in rows:
            unit_id = str(row)
            if not unit_id or unit_id in seen:
                continue
            seen.add(unit_id)
            rank += 1
            weight = max(0.0, min(4.0, float(weights.get(label, 1.0))))
            if weight == 0:
                continue
            score[unit_id] = score.get(unit_id, 0.0) + weight / (k + rank)
            matched.setdefault(unit_id, []).append(str(label))
    ordered = sorted(score, key=lambda unit_id: (-score[unit_id], unit_id))
    return [
        {
            "unit_id": unit_id,
            "score": round(score[unit_id], 12),
            "matched_by": matched[unit_id],
        }
        for unit_id in ordered
    ]


def role_tiebreak(
    rows: Sequence[Mapping[str, Any]],
    roles: Mapping[str, str],
    *,
    epsilon: float = 1e-12,
) -> list[dict[str, Any]]:
    """Apply a bounded role preference only when rank scores are equal."""
    order = {"primary": 0, "reference": 1, "practice": 2, "assessment": 3, "lecture": 4, "unspecified": 5}
    indexed = list(enumerate(rows))
    indexed.sort(
        key=lambda item: (
            -float(item[1].get("score") or 0.0),
            order.get(str(roles.get(str(item[1].get("unit_id")), "unspecified")), 5),
            item[0],
        )
    )
    return [dict(row) for _index, row in indexed]


def diversity_select(
    rows: Sequence[Mapping[str, Any]],
    *,
    limit: int = 20,
    max_per_material: int = 4,
) -> list[dict[str, Any]]:
    """Bound repetition without dropping all evidence from one strong source.

    The result is still deterministic: the original rank order is preserved and
    overflow rows are appended only if the primary pass could not fill the
    requested limit. The caller reports the result count; it does not pretend
    that a diversified list contains every candidate.
    """
    limit = max(0, int(limit))
    max_per_material = max(1, int(max_per_material))
    primary: list[dict[str, Any]] = []
    overflow: list[dict[str, Any]] = []
    counts: dict[str, int] = {}
    for row in rows:
        material_id = str(row.get("material_id") or "")
        if counts.get(material_id, 0) >= max_per_material:
            overflow.append(dict(row))
            continue
        counts[material_id] = counts.get(material_id, 0) + 1
        primary.append(dict(row))
        if len(primary) >= limit:
            break
    if len(primary) < limit:
        primary.extend(overflow[: limit - len(primary)])
    return primary[:limit]


def unique_ids(rows: Iterable[Any]) -> list[str]:
    seen: set[str] = set()
    out: list[str] = []
    for row in rows:
        value = str(row)
        if value and value not in seen:
            seen.add(value)
            out.append(value)
    return out


__all__ = ["RRF_K", "diversity_select", "role_tiebreak", "rrf", "unique_ids"]
