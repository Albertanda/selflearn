"""SD02-C: one page reason across state, auto plan, manual and fact gate."""

from __future__ import annotations

from pathlib import Path

import pymupdf

from deeptutor.services.parsing.recognition_quality import (
    QUALITY_VERSION,
    analyze_document,
    source_units,
)
from deeptutor.subjects import document_auto_repair, document_state, repair_plan
from deeptutor.subjects.learning import quality_policy


def _pdf(path: Path) -> Path:
    document = pymupdf.open()
    for index in range(3):
        page = document.new_page()
        page.insert_text((72, 72), f"page {index + 1}")
    document.save(path)
    document.close()
    return path


def _v2_document(text: str = "\ue000 x") -> dict:
    return {
        "engine_request": {"quality_version": QUALITY_VERSION},
        "blocks": [{"text": text, "page": 1}],
        "coverage": {"total": 3, "units": [
            {"page": 1, "slide": None, "state": "needs_review"},
            {"page": 2, "slide": None, "state": "recognized"},
            {"page": 3, "slide": None, "state": "empty_confirmed"},
        ]},
        "issues": [
            {"code": "private_use_character", "severity": "warning", "page": 1},
        ],
        "review": "unreviewed",
    }


def test_document_state_keeps_private_use_reason_and_version():
    pages = document_state.quality_pages(_v2_document())
    assert pages[0]["status"] == "needs_review"
    assert pages[0]["reason"] == "private_use_character"
    assert pages[0]["private_use_count"] == 1
    assert pages[0]["quality_version"] == QUALITY_VERSION
    assert pages[1]["status"] == "complete"
    assert pages[2]["status"] == "empty"


def test_same_pua_page_is_one_auto_target_and_healthy_page_is_not():
    document = _v2_document()
    targets = document_auto_repair.automatic_repair_targets(document, source_suffix=".pdf")
    assert [row["page"] for row in targets] == [1]
    assert targets[0]["reason"] in {"private_use_character", "private_use_characters"}
    problem = repair_plan.all_problem_targets(document, source_suffix=".pdf")
    assert [row["page"] for row in problem] == [1]


def test_pua_page_fails_fact_gate_but_healthy_page_passes():
    units = quality_policy.from_document(_v2_document())
    by_page = {row["locator"].get("page"): row for row in units}
    assert by_page[1]["risk"] == "warning"
    assert by_page[1]["processing"] == "processed"
    assert by_page[1]["review_state"] == "unreviewed"
    assert quality_policy.contracts.is_fact_eligible(by_page[1]) is False
    assert quality_policy.contracts.is_fact_eligible(by_page[2]) is True
    healthy = quality_policy.from_legacy_page({"page": 2, "status": "complete"})
    assert healthy["risk"] == "pass"
    assert healthy["processing"] == "processed"


def test_waiting_review_is_not_repeat_ocr_and_blank_is_not_ocr():
    document = _v2_document("normal waiting review")
    document["issues"] = [{"code": "formula_symbol_conflict", "severity": "warning", "page": 1}]
    targets = document_auto_repair.automatic_repair_targets(document, source_suffix=".pdf")
    assert targets == []
    blank = _v2_document("")
    blank["issues"] = []
    blank["coverage"]["units"][0] = {"page": 1, "slide": None, "state": "empty_confirmed"}
    assert document_auto_repair.automatic_repair_targets(blank, source_suffix=".pdf") == []


def test_source_inventory_is_read_only_and_keeps_physical_units(tmp_path: Path):
    source = _pdf(tmp_path / "readonly.pdf")
    before = sorted((p.relative_to(tmp_path), p.stat().st_mtime_ns) for p in tmp_path.rglob("*"))
    rows = source_units(source)
    after = sorted((p.relative_to(tmp_path), p.stat().st_mtime_ns) for p in tmp_path.rglob("*"))
    assert len(rows) == 3
    assert before == after
    assert [row["page"] for row in rows] == [1, 2, 3]
