"""Independent SL-02 review regressions; synthetic sources only."""

from pathlib import Path

import pymupdf
import pytest

from deeptutor.services.parsing.recognition_normalize import normalize_blocks
from deeptutor.services.parsing.recognition_quality import analyze_document
from deeptutor.subjects.learning import quality_policy
from deeptutor.subjects.learning.contracts import is_fact_eligible


@pytest.mark.parametrize("legacy", [False, True])
def test_unknown_physical_coverage_does_not_claim_completeness(legacy: bool) -> None:
    blocks = normalize_blocks(
        [{"type": "text", "text": "Only the emitted page is known", "page_idx": 0}],
        seed="review-unknown",
    ).blocks
    report = analyze_document(None, blocks, legacy_coverage_unknown=legacy)
    units = quality_policy.from_coverage(report["coverage"]["units"], report["issues"])
    assert report["coverage"]["total"] is None
    summary = quality_policy.policy_summary(units, total=None)
    assert summary["quality"] == "unknown"
    assert summary["complete"] is False
    # An unknown document denominator does not invalidate independently
    # located clean text; it does prevent claiming document completeness.
    assert is_fact_eligible(units[0])


def test_global_quality_error_is_not_lost_at_page_adapter() -> None:
    unit = quality_policy.from_recognition_unit(
        {"page": 1, "slide": None, "state": "recognized"},
        issues=[{"code": "isolated_surrogate", "severity": "error", "page": None, "slide": None}],
    )
    assert not is_fact_eligible(unit)


def test_rejected_clean_unit_is_not_fact_eligible() -> None:
    unit = quality_policy.make_unit_quality(
        page=1, processing="processed", risk="pass", review_state="rejected"
    )
    assert not is_fact_eligible(unit)


def test_unprocessed_visual_cannot_become_fact_by_accepting_document(tmp_path: Path) -> None:
    path = tmp_path / "mixed.pdf"
    with pymupdf.open() as document:
        page = document.new_page()
        page.insert_text((72, 72), "Native text beside an unprocessed diagram")
        page.draw_rect(pymupdf.Rect(60, 100, 200, 200))
        document.save(path)
    blocks = normalize_blocks(
        [{"type": "text", "text": "Native text beside an unprocessed diagram", "page_idx": 0}],
        seed="review-visual",
    ).blocks
    report = analyze_document(path, blocks)
    unit = quality_policy.from_recognition_unit(
        report["coverage"]["units"][0], issues=report["issues"], review_state="accepted"
    )
    assert any(issue["code"] == "unprocessed_visual" for issue in report["issues"])
    assert not is_fact_eligible(unit), unit


def test_confirmed_blank_page_is_processed_but_not_a_fact(tmp_path: Path) -> None:
    path = tmp_path / "blank.pdf"
    with pymupdf.open() as document:
        document.new_page()
        document.save(path)
    report = analyze_document(path, [])
    unit = quality_policy.from_coverage(report["coverage"]["units"], report["issues"])[0]
    assert unit["processing"] == "processed"
    assert not is_fact_eligible(unit), unit


def test_code_normalization_preserves_leading_indentation() -> None:
    source = "    if x <= 2 and x != -1:\n        return 'Café 不适用'\n"
    block = normalize_blocks(
        [{"type": "code", "text": source, "page_idx": 0}], seed="review-code"
    ).blocks[0]
    assert block["text"] == source
