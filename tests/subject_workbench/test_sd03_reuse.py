"""SD03-A: read-only cache/quality reuse decisions."""

from __future__ import annotations

from pathlib import Path

import pymupdf

from deeptutor.services.parsing.recognition_quality import QUALITY_VERSION, source_units
from deeptutor.subjects.material_reader import recognition_reuse_decision


def _pdf(path: Path, pages: int = 3) -> Path:
    document = pymupdf.open()
    for index in range(pages):
        page = document.new_page()
        page.insert_text((72, 72), f"visible page {index + 1}")
    document.save(path)
    document.close()
    return path


def _facts(path: Path):
    return source_units(path)


def _projection(*, total=3, pages=(1, 2, 3), quality="complete", settings=True,
                quality_current=True, status="available", complete=True,
                problem=None):
    quality_rows = [
        {"page": page, "status": "complete" if page not in (problem or []) else "needs_review",
         "reason": "" if page not in (problem or []) else "private_use_character"}
        for page in range(1, total + 1)
    ]
    return {
        "status": status,
        "source_file_sha256": "a" * 64,
        "actual_engine": "text_only",
        "desired_engine": "mineru" if not settings else "text_only",
        "actual_parser_signature": "sig-old" if not settings else "sig-current",
        "desired_parser_signature": "sig-current",
        "quality_version": QUALITY_VERSION if quality_current else "doc-quality-v1",
        "evaluated_quality_version": QUALITY_VERSION,
        "quality_version_current": quality_current,
        "settings_match": settings,
        "quality": quality,
        "quality_basis": "page-artifact",
        "blocks": [{"page": page, "text": f"visible page {page}"} for page in pages],
        "quality_pages": quality_rows,
        "coverage": {"total": total, "complete": complete, "units": []},
    }


def _record(path: Path):
    return {"material_id": "mat_a", "revision": "matrev_a", "sha256": "a" * 64,
            "filename": path.name}


def test_healthy_current_artifact_is_reusable_without_parse(tmp_path: Path):
    path = _pdf(tmp_path / "healthy.pdf")
    decision = recognition_reuse_decision("s", _record(path), _projection(), source_facts=_facts(path))
    assert decision["action"] == "reuse"
    assert decision["reason_code"] == "healthy_current_artifact"
    assert decision["can_reuse"] is True
    assert decision["requires_reparse"] is False
    assert decision["missing_pages"] == []
    assert decision["coverage_total"] == 3


def test_engine_or_quality_mismatch_has_distinct_actions(tmp_path: Path):
    path = _pdf(tmp_path / "mismatch.pdf")
    mismatch = recognition_reuse_decision("s", _record(path), _projection(settings=False), source_facts=_facts(path))
    assert mismatch["action"] == "reparse"
    assert mismatch["reason_code"] == "parser_or_mode_mismatch"
    assert mismatch["requires_reparse"] is True
    old_quality = recognition_reuse_decision(
        "s", _record(path), _projection(quality_current=False), source_facts=_facts(path)
    )
    assert old_quality["action"] == "re_evaluate"
    assert old_quality["reason_code"] == "quality_version_changed"
    assert old_quality["can_reuse"] is True
    assert old_quality["evaluated_quality_version"] == QUALITY_VERSION


def test_missing_nonempty_physical_page_is_not_reused_from_complete_table(tmp_path: Path):
    path = _pdf(tmp_path / "gap.pdf")
    projection = _projection(pages=(1, 3))
    decision = recognition_reuse_decision("s", _record(path), projection, source_facts=_facts(path))
    assert decision["action"] == "reparse"
    assert decision["missing_pages"] == [2]
    assert decision["can_reuse"] is False
    assert decision["coverage_complete"] is True  # table claim alone is not enough


def test_problem_pages_repair_and_pinned_manual_are_not_reparsed(tmp_path: Path):
    path = _pdf(tmp_path / "problem.pdf")
    problem = recognition_reuse_decision(
        "s", _record(path), _projection(problem=[2]), source_facts=_facts(path)
    )
    assert problem["action"] == "pages_repair"
    assert problem["problem_pages"] == [2]
    assert problem["requires_page_repair"] is True
    pinned = _projection()
    pinned["parse_selection"] = "pinned"
    assert recognition_reuse_decision("s", _record(path), pinned)["action"] == "reuse"
    assert recognition_reuse_decision("s", _record(path), _projection(), manual_text=True)["action"] == "reuse"


def test_ambiguous_and_unavailable_have_explicit_actions(tmp_path: Path):
    path = _pdf(tmp_path / "ambiguous.pdf")
    ambiguous = recognition_reuse_decision(
        "s", _record(path), _projection(status="ambiguous"), source_facts=_facts(path)
    )
    assert ambiguous["action"] == "ambiguous"
    unavailable = recognition_reuse_decision(
        "s", _record(path), {"status": "unavailable"}, source_facts=_facts(path)
    )
    assert unavailable["action"] == "reparse"
    assert unavailable["reason_code"] == "no_readable_artifact"


def test_decision_is_read_only(tmp_path: Path):
    path = _pdf(tmp_path / "readonly.pdf")
    before = sorted((p.relative_to(tmp_path), p.stat().st_mtime_ns) for p in tmp_path.rglob("*"))
    recognition_reuse_decision("s", _record(path), _projection(), source_facts=_facts(path))
    after = sorted((p.relative_to(tmp_path), p.stat().st_mtime_ns) for p in tmp_path.rglob("*"))
    assert before == after


def test_source_changed_and_unknown_evidence_are_explicit(tmp_path: Path):
    path = _pdf(tmp_path / "changed.pdf")
    changed = recognition_reuse_decision(
        "s", _record(path), _projection(status="error"), source_facts=_facts(path)
    )
    assert changed["action"] == "reparse"
    assert changed["reason_code"] in {"source_error", "source_read_failed"}
    unknown = _projection()
    unknown["quality_version_current"] = True
    unknown["quality_basis"] = ""
    unknown["quality_pages"] = []
    unknown["coverage"] = {"total": 3, "complete": False}
    decision = recognition_reuse_decision("s", _record(path), unknown, source_facts=_facts(path))
    assert decision["action"] == "reparse"
    assert not decision["can_reuse"]
    assert decision["reason_code"] in {"coverage_incomplete", "quality_evidence_missing"}
