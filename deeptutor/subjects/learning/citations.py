"""Stable, revalidatable source citations for subject query results (SL-06-03).

A citation is a C02 ``SourceRef`` built from the current effective block, not
from a result-list position. Quotes are exact slices of that block; a stale or
deleted source is an error for the caller to filter, never a silently reused
old quote.
"""

from __future__ import annotations

import hashlib
from typing import Any, Mapping, Sequence

from deeptutor.subjects.learning import concepts

MAX_QUOTE = 20_000


def excerpt(text: str, max_chars: int = MAX_QUOTE) -> tuple[str, bool]:
    """Return an exact prefix and whether the block was truncated."""
    value = str(text or "")
    limit = max(1, min(MAX_QUOTE, int(max_chars)))
    if len(value) <= limit:
        return value, False
    return value[:limit], True


def source_ref_for_unit(
    subject_id: str,
    unit: Mapping[str, Any],
    *,
    quote: str | None = None,
) -> dict[str, Any]:
    """Build the one current citation for a snapshot unit, or raise."""
    text = str(unit.get("text") or "")
    chosen = text if quote is None else str(quote)
    if not chosen or chosen not in text:
        raise ValueError("citation quote is not an exact current block slice")
    spec: dict[str, Any] = {
        "material_id": str(unit.get("material_id") or ""),
        "block_id": str(unit.get("block_id") or ""),
        "quote": chosen,
        "material_revision": str(unit.get("material_revision") or ""),
        "source_sha256": str(unit.get("source_sha256") or ""),
        "text_revision": str(unit.get("text_revision") or ""),
        "content_hash": hashlib.sha256(chosen.encode("utf-8")).hexdigest(),
    }
    page, slide = unit.get("page"), unit.get("slide")
    if unit.get("mapping") == "user_edited_unlocated":
        spec["locator"] = {"kind": "unlocated"}
    elif isinstance(page, int) and page >= 1:
        spec["locator"] = {"kind": "page", "page": page}
    elif isinstance(slide, int) and slide >= 1:
        spec["locator"] = {"kind": "slide", "slide": slide}
    else:
        start = text.find(chosen)
        spec["locator"] = {"kind": "text_range", "start": start, "end": start + len(chosen)}
    return concepts.source_ref_from_spec(subject_id, spec)


def refresh_ref(subject_id: str, ref: Mapping[str, Any]) -> dict[str, Any]:
    """Re-resolve one already-validated C02 ref against the current source."""
    spec: dict[str, Any] = {
        "material_id": str(ref.get("material_id") or ""),
        "block_id": str(ref.get("block_id") or ""),
        "quote": ref.get("quote"),
        "material_revision": str(ref.get("material_revision") or ""),
        "source_sha256": str(ref.get("source_sha256") or ""),
        "text_revision": str(ref.get("text_revision") or ""),
        "locator": ref.get("locator"),
        "content_hash": str(ref.get("content_hash") or ""),
    }
    if ref.get("quote") is None and ref.get("asset_hash"):
        spec["asset_hash"] = str(ref["asset_hash"])
    return concepts.source_ref_from_spec(subject_id, spec)


def unique_refs(refs: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    seen: set[tuple[str, str, str, str]] = set()
    for ref in refs:
        key = (
            str(ref.get("material_id") or ""),
            str(ref.get("block_id") or ""),
            str(ref.get("content_hash") or ""),
            str(ref.get("quote") or ""),
        )
        if key in seen:
            continue
        seen.add(key)
        out.append(dict(ref))
    return out


__all__ = ["MAX_QUOTE", "excerpt", "refresh_ref", "source_ref_for_unit", "unique_refs"]
