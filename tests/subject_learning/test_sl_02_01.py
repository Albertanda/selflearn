"""SL-02-01: one C03 quality interpretation for recognition and legacy reads."""

from __future__ import annotations

from pathlib import Path

import pymupdf

from deeptutor.services.parsing.recognition_normalize import normalize_blocks
from deeptutor.services.parsing.recognition_quality import analyze_document
from deeptutor.subjects import material_reader
from deeptutor.subjects.learning import quality_policy
from deeptutor.subjects.learning.contracts import is_fact_eligible, validate_unit_quality


def _pdf(path: Path, pages: int = 2, *, image_page: int | None = None) -> Path:
    document = pymupdf.open()
    for index in range(pages):
        page = document.new_page()
        if index + 1 == image_page:
            pixmap = pymupdf.Pixmap(pymupdf.csRGB, pymupdf.IRect(0, 0, 4, 4))
            pixmap.clear_with(0x336699)
            page.insert_image(page.rect, stream=pixmap.tobytes("png"))
            pixmap = None
        else:
            page.insert_text((72, 72), f"clean page {index + 1}")
    document.save(path)
    document.close()
    return path


def _blocks(rows: list[dict]) -> list[dict]:
    return normalize_blocks(rows, seed="dprev_" + "1" * 32).blocks


def test_four_dimensions_are_independent_and_acceptance_keeps_risk() -> None:
    warning = quality_policy.make_unit_quality(
        page=1,
        processing="processed",
        risk="warning",
        review_state="accepted",
        issues=[{"code": "formula_text_mixed", "severity": "warning", "page": 1}],
    )
    assert warning["processing"] == "processed"
    assert warning["risk"] == "warning"
    assert warning["review_state"] == "accepted"
    assert warning["validity"] == "current"
    assert is_fact_eligible(warning) is True
    validate_unit_quality(warning)

    stale = dict(warning, validity="stale")
    assert is_fact_eligible(stale) is False
    rejected = dict(warning, review_state="rejected")
    assert is_fact_eligible(rejected) is False
    assert warning["rule_version"] == quality_policy.RULE_VERSION


def test_same_bad_page_has_same_eligibility_on_both_legacy_paths(tmp_path: Path) -> None:
    source = _pdf(tmp_path / "two-pages.pdf", 2)
    bad_text = "bad " + "\ufffd" * 4 + " " + "x" * 100
    blocks = _blocks(
        [
            {"type": "text", "text": bad_text, "page_idx": 0},
            {"type": "text", "text": "clean page 2", "page_idx": 1},
        ]
    )
    analysis = analyze_document(source, blocks)
    recognition_units = quality_policy.from_coverage(
        analysis["coverage"]["units"], analysis["issues"]
    )
    legacy_pages = material_reader._page_quality_from_legacy_blocks(
        [
            {"page": 1, "text": bad_text},
            {"page": 2, "text": "clean page 2"},
        ],
        parser_signature="fixture",
    )
    legacy_units = [quality_policy.from_legacy_page(row) for row in legacy_pages]

    by_page = {row["locator"]["page"]: row for row in recognition_units}
    legacy = {row["locator"]["page"]: row for row in legacy_units}
    assert by_page[1]["processing"] == legacy[1]["processing"] == "processed"
    assert by_page[1]["risk"] == legacy[1]["risk"] == "error"
    assert by_page[1]["validity"] == legacy[1]["validity"] == "current"
    assert by_page[1]["review_state"] == legacy[1]["review_state"] == "unreviewed"
    assert is_fact_eligible(by_page[1]) is False
    assert is_fact_eligible(legacy[1]) is False
    assert is_fact_eligible(by_page[2]) is True
    assert is_fact_eligible(legacy[2]) is True
    assert analysis["quality"] == "needs_review"


def test_material_reader_annotates_legacy_and_pinned_projections() -> None:
    legacy_pages = material_reader._page_quality_from_legacy_blocks(
        [
            {"page": 1, "text": "clean one"},
            {"page": 2, "text": "bad " + "\ufffd" * 4 + " " + "y" * 100},
        ],
        parser_signature="fixture",
    )
    _quality, _reason, annotated, _summary = material_reader._projection_quality(
        [{"page": 1, "text": "clean one"}],
        {"status": "ok"},
        page_quality=legacy_pages,
    )
    assert [row["fact_eligible"] for row in annotated] == [True, False]
    assert annotated[1]["unit_quality"]["risk"] == "error"

    document = {
        "parse_revision": "dprev_" + "1" * 32,
        "source_sha256": "a" * 64,
        "artifact_sha256": "b" * 64,
        "engine_request": {
            "engine": "text_only",
            "backend_mode": "builtin",
            "model_version": None,
            "parser_signature": "fixture",
            "requested_engine": "text_only",
            "requested_backend_mode": "builtin",
            "requested_model_version": None,
        },
        "blocks": [
            {"block_id": "b1", "page": 1, "slide": None, "kind": "text", "text": "clean one", "issues": []},
            {"block_id": "b2", "page": 2, "slide": None, "kind": "text", "text": "review me", "issues": []},
        ],
        "coverage": {
            "total": 2,
            "complete": True,
            "units": [
                {"page": 1, "slide": None, "state": "recognized"},
                {"page": 2, "slide": None, "state": "needs_review"},
            ],
        },
        "issues": [
            {
                "code": "formula_text_mixed",
                "severity": "warning",
                "page": 2,
                "slide": None,
                "block_ids": ["b2"],
                "evidence_kind": "heuristic",
            }
        ],
        "quality": "needs_review",
        "review": "unreviewed",
        "assets": [],
        "original_pages": [1, 2],
        "base_parse_revision": None,
    }
    projection = material_reader._pinned_projection(
        document,
        desired={
            "engine": "text_only",
            "backend_mode": "builtin",
            "model_version": None,
            "signature": "fixture",
        },
    )
    assert [row["fact_eligible"] for row in projection["quality_pages"]] == [True, False]
    assert projection["quality_pages"][1]["unit_quality"]["risk"] == "warning"


def test_unknown_denominator_and_image_page_never_claim_complete(tmp_path: Path) -> None:
    unknown_blocks = _blocks(
        [{"type": "text", "text": "page one", "page_idx": 0}]
    )
    unknown = analyze_document(
        None, unknown_blocks, legacy_coverage_unknown=True
    )
    units = quality_policy.from_coverage(unknown["coverage"]["units"], unknown["issues"])
    summary = quality_policy.policy_summary(
        units,
        total=unknown["coverage"]["total"],
        coverage_complete=unknown["coverage"]["complete"],
    )
    assert unknown["coverage"]["total"] is None
    assert unknown["quality"] == "unknown"
    assert summary["complete"] is False
    assert summary["quality"] == "unknown"

    source = _pdf(tmp_path / "image.pdf", 3, image_page=2)
    image_analysis = analyze_document(
        source,
        _blocks(
            [
                {"type": "text", "text": "clean page 1", "page_idx": 0},
                {"type": "text", "text": "clean page 3", "page_idx": 2},
            ]
        ),
    )
    image_units = quality_policy.from_coverage(
        image_analysis["coverage"]["units"], image_analysis["issues"]
    )
    by_page = {row["locator"]["page"]: row for row in image_units}
    assert image_analysis["coverage"]["total"] == 3
    assert image_analysis["coverage"]["complete"] is False
    assert by_page[2]["processing"] == "pending"
    assert by_page[2]["risk"] == "unknown"
    assert is_fact_eligible(by_page[2]) is False
    assert is_fact_eligible(by_page[1]) is True
    assert quality_policy.policy_summary(
        image_units,
        total=3,
        coverage_complete=False,
    )["quality"] == "needs_review"


def test_symbols_code_table_headers_negation_and_unicode_survive() -> None:
    rows = [
        {
            "type": "text",
            "text": (
                "Science: ∫₀^∞ e^{-x²} dx = √π/2; "
                "Humanities: 不采用加热，除非温度低于 -20 °C；"
                "Law: 第12条不适用于例外情形；"
                "Business: 2024 年产量（t）同比上升 3.5%。"
            ),
            "page_idx": 0,
        },
        {
            "type": "code",
            "text": "def f(x):\n    if x <= 2 and x != -1:\n        return {'a': 1}\n",
            "page_idx": 1,
        },
        {
            "type": "table",
            "text": "| 年份 | 产量（t） | 备注 |\n|---|---|---|\n| 2024 | 12 | 除特殊情况外 |",
            "page_idx": 2,
        },
        {
            "type": "equation",
            "text": r"\rho u_t + \nabla p = 0",
            "page_idx": 3,
        },
        {
            "type": "text",
            "text": "Café naïve résumé — 中文标点。日本語の文章。",
            "page_idx": 4,
        },
    ]
    normalized = normalize_blocks(rows, seed="dprev_" + "2" * 32)
    code = normalized.blocks[1]
    # Leading indentation and final line endings are part of the source code.
    assert code["text"] == rows[1]["text"]
    assert code["kind"] == "unknown"
    assert any(issue["code"] == "unknown_block" for issue in code["issues"])
    table = normalized.blocks[2]
    assert table["kind"] == "table"
    assert "| 年份 | 产量（t） | 备注 |" in table["text"]
    assert "| 2024 | 12 | 除特殊情况外 |" in table["text"]
    assert normalized.blocks[3]["text"] == rows[3]["text"]
    assert normalized.blocks[4]["text"] == rows[4]["text"]
    analysis = analyze_document(None, normalized.blocks, legacy_coverage_unknown=True)
    joined = "".join(str(row["text"]) for row in normalized.blocks)
    assert joined == "".join(
        str(row["text"]) if row.get("type") == "code" else str(row["text"]).strip()
        for row in rows
    )
    for marker in (
        "Science:",
        "Humanities:",
        "Law:",
        "Business:",
        "def f(x):",
        "Café naïve résumé",
    ):
        assert marker in joined
    assert "NOT" in joined or "不采用" in joined
    assert "\ufffd" not in analysis.__repr__()


def test_policy_summary_does_not_turn_pass_into_an_accuracy_claim() -> None:
    unit = quality_policy.make_unit_quality(
        page=1,
        processing="processed",
        risk="pass",
    )
    summary = quality_policy.policy_summary([unit], total=1, coverage_complete=True)
    assert summary["quality"] == "pass"
    assert summary["complete"] is True
    assert "accuracy" not in summary
    assert summary["risk_counts"]["pass"] == 1
    assert summary["rule_version"] == quality_policy.RULE_VERSION
