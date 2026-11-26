from copy import deepcopy

import pymupdf

from deeptutor.services.parsing.recognition_normalize import normalize_blocks
from deeptutor.services.parsing.recognition_quality import analyze_document
from deeptutor.subjects.document_state import text_blocks


def test_analyzed_formula_issue_reaches_only_the_affected_source_block(tmp_path):
    source = tmp_path / "synthetic.pdf"
    pdf = pymupdf.open()
    page = pdf.new_page()
    page.insert_text((72, 72), "Two synthetic formulas")
    pdf.save(source)
    pdf.close()

    texts = [r"\frac{1", r"x + 1"]
    blocks = normalize_blocks(
        [{"type": "formula", "text": value, "page_idx": 0} for value in texts],
        seed="synthetic",
    ).blocks
    report = analyze_document(source, blocks)
    syntax_issues = [issue for issue in report["issues"] if issue["code"] == "math_syntax_error"]
    assert len(syntax_issues) == 1
    assert syntax_issues[0]["block_ids"] == [blocks[0]["block_id"]]
    assert report["coverage"]["total"] == 1

    # Page-only and unlocated issues must not contaminate unrelated blocks.
    page_issue = {"code": "unprocessed_visual", "severity": "warning", "page": 1,
                  "slide": None, "block_ids": [], "evidence_kind": "deterministic"}
    unlocated_issue = {"code": "legacy_coverage_unknown", "severity": "warning", "page": None,
                       "slide": None, "block_ids": [], "evidence_kind": "deterministic"}
    document = {"blocks": blocks, "issues": [*report["issues"], page_issue, unlocated_issue]}
    original = deepcopy(document)
    projected = text_blocks(document)
    assert [row["text"] for row in projected] == texts
    assert document == original
    assert projected[0].get("formula_status") == "needs_review"
    assert projected[0].get("quality_status") == "needs_review"
    assert projected[1].get("formula_status") != "needs_review"
    assert projected[1].get("quality_status") != "needs_review"
