"""Shared C03 unit-quality policy.

The recognition pipeline, the legacy material projection and future retrieval
consumers must not independently reinterpret the same page.  This module is a
pure adapter: it maps already-measured processing state, deterministic issues,
review and validity into the four independent C03 dimensions.

It deliberately performs no IO and never rewrites a source block.  A quality
verdict is an admission gate, not an accuracy claim; in particular ``pass``
means only that the current deterministic rules found no issue.
"""

from __future__ import annotations

from typing import Any, Iterable, Mapping, Sequence

from . import contracts

RULE_VERSION = "unit-quality-v2"

PROCESSING_VALUES = ("pending", "processed", "failed", "unsupported")
RISK_VALUES = ("pass", "warning", "error", "unknown")
REVIEW_VALUES = ("unreviewed", "accepted", "rejected")
VALIDITY_VALUES = ("current", "stale", "deleted", "unavailable")

_RECOGNITION_PROCESSING = {
    "recognized": "processed",
    "needs_review": "processed",
    "empty_confirmed": "processed",
    "failed": "failed",
    "unsupported": "unsupported",
    "unprocessed": "pending",
}

_LEGACY_PROCESSING = {
    "complete": "processed",
    "warning": "processed",
    "needs_review": "processed",
    "empty": "processed",
    "unreadable": "failed",
    "unknown": "pending",
}

_LEGACY_SEVERITY = {
    "replacement_characters": "error",
    "isolated_surrogate": "error",
    "control_character": "warning",
    "private_use_character": "warning",
    "private_use_characters": "warning",
    "symbol_font_suspected": "warning",
    "math_syntax_error": "warning",
    "formula_text_mixed": "warning",
    "formula_object_missing": "warning",
    "formula_object_unresolved": "warning",
    "formula_symbol_conflict": "warning",
    "replacement_characters_minor": "warning",
    "pdf_page_ocr_reprocessed": "warning",
    "artifact_needs_review": "warning",
    "quality_unmeasured": "warning",
    "unprocessed_visual": "warning",
    "empty_visual_page": "warning",
    "unsupported": "warning",
    "legacy_coverage_unknown": "info",
    "settings_outdated": "info",
}

_UNKNOWN_RISK_REASONS = {
    "quality_unmeasured",
    "legacy_coverage_unknown",
    "unsupported",
    "unreadable",
}


def _positive_int(value: Any) -> int | None:
    return value if type(value) is int and value >= 1 else None


def locator_for(page: int | None, slide: int | None) -> dict[str, Any]:
    """Return a C02 locator without inventing a physical position."""

    if page is not None:
        return {"kind": "page", "page": int(page)}
    if slide is not None:
        return {"kind": "slide", "slide": int(slide)}
    return {"kind": "unlocated"}


def _unit_key(page: int | None, slide: int | None) -> tuple[str, int]:
    if page is not None:
        return ("page", page)
    if slide is not None:
        return ("slide", slide)
    return ("unlocated", 0)


def _key_for_unit(unit: Mapping[str, Any]) -> tuple[str, int]:
    locator = unit.get("locator") or {}
    return _unit_key(
        _positive_int(locator.get("page")),
        _positive_int(locator.get("slide")),
    )


def _unit_id(page: int | None, slide: int | None) -> str:
    if page is not None:
        return f"page-{page}"
    if slide is not None:
        return f"slide-{slide}"
    return "unit-unlocated"


def _issue(
    code: Any,
    severity: Any,
    *,
    page: int | None,
    slide: int | None,
) -> dict[str, Any] | None:
    code_text = str(code or "").strip()
    if not code_text:
        return None
    severity_text = str(severity or "warning")
    if severity_text not in {"info", "warning", "error"}:
        severity_text = "warning"
    return {
        "code": code_text[:128],
        "severity": severity_text,
        "locator": locator_for(page, slide),
    }


def _normalize_issues(
    issues: Iterable[Mapping[str, Any]] | None,
    *,
    page: int | None,
    slide: int | None,
) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for raw in issues or ():
        if not isinstance(raw, Mapping):
            continue
        item = _issue(
            raw.get("code"),
            raw.get("severity"),
            page=page,
            slide=slide,
        )
        if item is not None:
            rows.append(item)
    return rows


def _coverage_for(processing: str) -> dict[str, int | None]:
    # The denominator is the physical unit row itself, not "how many blocks a
    # parser emitted".  Document-level total remains authoritative and may be
    # null when the source page/slide count is unknown.
    if processing in {"processed", "failed", "unsupported", "pending"}:
        return {"numerator": 1 if processing == "processed" else 0, "denominator": 1}
    return {"numerator": None, "denominator": None}


def make_unit_quality(
    *,
    page: int | None = None,
    slide: int | None = None,
    processing: str,
    risk: str,
    review_state: str = "unreviewed",
    validity: str = "current",
    issues: Sequence[Mapping[str, Any]] = (),
    coverage: Mapping[str, Any] | None = None,
    unit_id: str | None = None,
) -> dict[str, Any]:
    """Build and validate one C03 unit.

    Invalid callers fail closed instead of silently producing an eligible unit.
    """

    if processing not in PROCESSING_VALUES:
        processing = "pending"
    if risk not in RISK_VALUES:
        risk = "unknown"
    if review_state not in REVIEW_VALUES:
        review_state = "unreviewed"
    if validity not in VALIDITY_VALUES:
        validity = "unavailable"
    page = _positive_int(page)
    slide = _positive_int(slide)
    if page is not None and slide is not None:
        slide = None
    if page is None and slide is None:
        coverage = coverage or {"numerator": None, "denominator": None}
    else:
        coverage = coverage or _coverage_for(processing)
    payload = {
        "unit_id": unit_id or _unit_id(page, slide),
        "locator": locator_for(page, slide),
        "processing": processing,
        "risk": risk,
        "review_state": review_state,
        "validity": validity,
        "rule_version": RULE_VERSION,
        "issues": _normalize_issues(issues, page=page, slide=slide),
        "coverage": dict(coverage),
    }
    return contracts.validate_unit_quality(payload)


def _risk_for_recognition(
    state: str,
    processing: str,
    issues: Sequence[Mapping[str, Any]],
) -> str:
    if processing != "processed":
        return "unknown"
    if any(str(row.get("severity")) == "error" for row in issues):
        return "error"
    if any(str(row.get("severity")) == "warning" for row in issues):
        return "warning"
    if state == "needs_review":
        return "warning"
    return "pass"


def from_recognition_unit(
    unit: Mapping[str, Any],
    *,
    issues: Sequence[Mapping[str, Any]] = (),
    review_state: str = "unreviewed",
    validity: str = "current",
) -> dict[str, Any]:
    """Map one strict recognition coverage row to C03 dimensions."""

    page = _positive_int(unit.get("page"))
    slide = _positive_int(unit.get("slide"))
    state = str(unit.get("state") or "")
    processing = _RECOGNITION_PROCESSING.get(state, "pending")
    matched = [
        dict(row)
        for row in issues
        if (page is not None and row.get("page") == page)
        or (slide is not None and row.get("slide") == slide)
        or (
            row.get("page") is None and row.get("slide") is None
            and row.get("code") != "legacy_coverage_unknown"
        )
    ]
    if state == "empty_confirmed":
        matched.append({"code": "empty_confirmed", "severity": "info"})
    risk = _risk_for_recognition(state, processing, matched)
    return make_unit_quality(
        page=page,
        slide=slide,
        processing=processing,
        risk=risk,
        review_state=review_state,
        validity=validity,
        issues=matched,
    )


def from_legacy_page(
    row: Mapping[str, Any],
    *,
    issues: Sequence[Mapping[str, Any]] = (),
    review_state: str | None = None,
    validity: str = "current",
    index: int = 0,
) -> dict[str, Any]:
    """Map a legacy page-quality row to the same C03 dimensions.

    The old row keeps its presentation keys.  Only admission semantics live
    here, so a legacy ``needs_review`` page cannot become eligible because a
    different reader calls it a warning.
    """

    page = _positive_int(row.get("page"))
    slide = _positive_int(row.get("slide"))
    status = str(row.get("status") or "unknown")
    processing = _LEGACY_PROCESSING.get(status, "pending")
    reasons = [str(value) for value in row.get("reasons") or () if str(value)]
    if not reasons and row.get("reason"):
        reasons = [str(row.get("reason"))]
    if not reasons and status == "needs_review":
        reasons = ["needs_review"]
    if not reasons and status == "unreadable":
        reasons = ["unreadable"]
    if status == "empty" or row.get("empty") is True:
        reasons.append("blank_page")
    has_image = row.get("has_image_content")
    if has_image is None:
        has_image = row.get("has_visual_content")
    if row.get("has_substantial_vector") is True:
        has_image = True
    if has_image and status not in {"unreadable", "unknown"}:
        # Native text does not prove that the accompanying raster diagram was
        # read. A vector line/footer is not enough evidence by itself.
        reasons.append("unprocessed_visual")
    matched = [
        dict(value)
        for value in issues
        if (page is not None and value.get("page") == page)
        or (slide is not None and value.get("slide") == slide)
    ]
    for code in reasons:
        matched.append(
            {
                "code": code,
                "severity": _LEGACY_SEVERITY.get(code, "warning"),
                "page": page,
                "slide": slide,
            }
        )
    if processing != "processed":
        risk = "unknown"
    elif any(str(value.get("severity")) == "error" for value in matched):
        risk = "error"
    elif any(
        value.get("code") in _UNKNOWN_RISK_REASONS for value in matched
    ) or status == "unknown":
        risk = "unknown"
    elif any(str(value.get("severity")) == "warning" for value in matched):
        risk = "warning"
    elif status == "warning":
        risk = "warning"
    else:
        risk = "pass"
    if review_state is None:
        candidate = str(row.get("review_state") or "unreviewed")
        review_state = candidate if candidate in REVIEW_VALUES else "unreviewed"
    if row.get("validity") in VALIDITY_VALUES:
        validity = str(row["validity"])
    return make_unit_quality(
        page=page,
        slide=slide,
        processing=processing,
        risk=risk,
        review_state=review_state,
        validity=validity,
        issues=matched,
        unit_id=None if page is not None or slide is not None else f"unit-unlocated-{index}",
    )


def from_coverage(
    units: Sequence[Mapping[str, Any]],
    issues: Sequence[Mapping[str, Any]] = (),
    *,
    review_state: str = "unreviewed",
    validity: str = "current",
) -> list[dict[str, Any]]:
    return [
        from_recognition_unit(
            row,
            issues=issues,
            review_state=review_state,
            validity=validity,
        )
        for row in units
        if isinstance(row, Mapping)
    ]


def recognition_issues(document: Mapping[str, Any]) -> list[dict[str, Any]]:
    """Read v1 text with current PUA rules without changing the sealed revision."""
    issues = [dict(row) for row in document.get("issues") or [] if isinstance(row, Mapping)]
    if (document.get("engine_request") or {}).get("quality_version") != "doc-quality-v1":
        return issues
    import unicodedata

    from deeptutor.services.parsing.recognition_quality import private_use_is_suspicious

    for block in document.get("blocks") or []:
        text = str(block.get("text") or "")
        if any(unicodedata.category(char) == "Co" for char in text) and private_use_is_suspicious(
            text, str(block.get("kind") or "text")
        ):
            issues.append({
                "code": "private_use_character", "severity": "warning",
                "page": block.get("page"), "slide": block.get("slide"),
                "block_ids": [block["block_id"]] if block.get("block_id") else [],
                "evidence_kind": "deterministic",
            })
    return issues


def from_document(document: Mapping[str, Any]) -> list[dict[str, Any]]:
    coverage = document.get("coverage") or {}
    return from_coverage(
        list(coverage.get("units") or []),
        recognition_issues(document),
        review_state=str(document.get("review") or "unreviewed"),
    )


def annotate_pages(
    pages: Sequence[Mapping[str, Any]],
    units: Sequence[Mapping[str, Any]],
) -> list[dict[str, Any]]:
    """Add C03 dimensions to legacy-shaped page rows without deleting keys."""

    by_key = {_key_for_unit(row): row for row in units}
    out: list[dict[str, Any]] = []
    for raw in pages:
        row = dict(raw) if isinstance(raw, Mapping) else {}
        key = _unit_key(_positive_int(row.get("page")), _positive_int(row.get("slide")))
        unit = by_key.get(key)
        if unit is None:
            continue
        row["unit_quality"] = unit
        row["processing"] = unit["processing"]
        row["risk"] = unit["risk"]
        row["review_state"] = unit["review_state"]
        row["validity"] = unit["validity"]
        row["fact_eligible"] = contracts.is_fact_eligible(unit)
        out.append(row)
    return out


def annotate_legacy_pages(
    pages: Sequence[Mapping[str, Any]],
    *,
    review_state: str | None = None,
    validity: str = "current",
) -> list[dict[str, Any]]:
    units = [
        from_legacy_page(
            row,
            review_state=review_state,
            validity=validity,
            index=index,
        )
        for index, row in enumerate(pages)
        if isinstance(row, Mapping)
    ]
    return annotate_pages(pages, units)


def annotate_recognition_pages(
    pages: Sequence[Mapping[str, Any]],
    document: Mapping[str, Any],
) -> list[dict[str, Any]]:
    return annotate_pages(pages, from_document(document))


def logical_block_quality(overall: str, block: Mapping[str, Any]) -> Mapping[str, Any]:
    """Use the more restrictive status when an older source has no physical report."""
    block_status = block.get("quality_status")
    severity = {"complete": 0, "warning": 1, "needs_review": 2, "unknown": 3,
                "unreadable": 4, "empty": 4, "failed": 4, "error": 4}
    status = "complete" if overall == "pass" else overall
    if block_status in severity and severity[block_status] > severity.get(status, 3):
        status = block_status
    return from_legacy_page({"status": status, "reason": block.get("quality_reason")})


def physical_unit_key(row: Mapping[str, Any]) -> tuple[str, int]:
    return _unit_key(_positive_int(row.get("page")), _positive_int(row.get("slide")))


def physical_quality_map(pages: Sequence[Mapping[str, Any]]) -> dict[tuple[str, int], Mapping[str, Any]]:
    """Index current recognition evidence once, keeping ambiguous locators ineligible."""
    out = {}
    for page in pages:
        key = physical_unit_key(page)
        quality = page.get("unit_quality")
        if not isinstance(quality, Mapping):
            quality = from_legacy_page(page)
        if key in out or key == ("unlocated", 0) or _key_for_unit(quality) != key:
            quality = {}  # conflicting or missing physical identity
        out[key] = quality
    return out


def aggregate_quality(units: Sequence[Mapping[str, Any]], total: int | None) -> str:
    """Return the legacy aggregate quality from canonical unit dimensions.

    This is intentionally conservative: an accepted warning remains a warning
    in the quality record; acceptance only makes that unit eligible for facts.
    """

    if total is None:
        return "unknown"
    if len(units) != total:
        return "needs_review"
    for unit in units:
        if unit.get("validity") != "current":
            return "needs_review"
        if unit.get("processing") != "processed":
            return "needs_review"
        if unit.get("risk") in {"warning", "error", "unknown"}:
            return "needs_review"
    return "pass"


def policy_summary(
    units: Sequence[Mapping[str, Any]],
    *,
    total: int | None,
    coverage_complete: bool | None = None,
) -> dict[str, Any]:
    processing_counts = {key: 0 for key in PROCESSING_VALUES}
    risk_counts = {key: 0 for key in RISK_VALUES}
    eligible: list[str] = []
    for unit in units:
        processing = str(unit.get("processing") or "pending")
        risk = str(unit.get("risk") or "unknown")
        processing_counts[processing] = processing_counts.get(processing, 0) + 1
        risk_counts[risk] = risk_counts.get(risk, 0) + 1
        if contracts.is_fact_eligible(unit):
            eligible.append(str(unit.get("unit_id") or ""))
    complete = bool(
        coverage_complete
        if coverage_complete is not None
        else (
            total is not None
            and len(units) == total
            and all(row.get("processing") == "processed" for row in units)
        )
    )
    return {
        "rule_version": RULE_VERSION,
        "quality": aggregate_quality(units, total),
        "total": total,
        "unit_count": len(units),
        "complete": complete,
        "fact_eligible_units": eligible,
        "processing_counts": processing_counts,
        "risk_counts": risk_counts,
    }


__all__ = [
    "RULE_VERSION",
    "aggregate_quality",
    "annotate_legacy_pages",
    "annotate_pages",
    "annotate_recognition_pages",
    "from_coverage",
    "from_document",
    "from_legacy_page",
    "from_recognition_unit",
    "locator_for",
    "make_unit_quality",
    "policy_summary",
]
