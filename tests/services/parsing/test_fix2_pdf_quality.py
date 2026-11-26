"""SUB-FIX2: PDF page-level replacement-character quality gate."""

from __future__ import annotations

from pathlib import Path

import pymupdf

from deeptutor.services.parsing.engines.text_only.engine import (
    PDF_PAGE_QUALITY_STRATEGY,
    _pdf_page_quality,
)
from deeptutor.services.parsing.service import ParseService


def _pdf_with_blank_page(tmp_path: Path) -> Path:
    document = pymupdf.open()
    first = document.new_page()
    first.insert_text((72, 72), "normal first page", fontsize=11)
    document.new_page()  # real blank physical page
    third = document.new_page()
    third.insert_text((72, 72), "normal third page", fontsize=11)
    path = tmp_path / "quality.pdf"
    path.write_bytes(document.tobytes())
    document.close()
    return path


def test_thresholds_are_exact_and_blank_visual_is_not_complete():
    normal = _pdf_page_quality(
        "plain math P(A|B)", page_index=0, has_visual_content=False, parser_signature="sig"
    )
    assert normal["status"] == "complete" and normal["replacement_ratio"] == 0.0
    minor = _pdf_page_quality(
        "a\ufffdb", page_index=1, has_visual_content=False, parser_signature="sig"
    )
    assert minor["status"] == "warning"
    hard = _pdf_page_quality(
        "a\ufffd\ufffd\ufffd" + "b" * 10,
        page_index=2,
        has_visual_content=False,
        parser_signature="sig",
    )
    assert hard["status"] == "needs_review"
    assert hard["reason"] == "replacement_characters"
    blank = _pdf_page_quality(
        "", page_index=3, has_visual_content=False, parser_signature="sig"
    )
    assert blank["status"] == "empty" and blank["reason"] == "blank_page"
    visual = _pdf_page_quality(
        "", page_index=4, has_visual_content=True, parser_signature="sig"
    )
    assert visual["status"] == "unreadable" and visual["reason"] == "no_text_visual"


def test_parser_publishes_page_rows_and_keeps_blank_page_position(tmp_path: Path):
    source = _pdf_with_blank_page(tmp_path)
    parsed = ParseService(cache_root=tmp_path / "cache").parse(source, engine="text_only")
    quality_files = list(parsed.workdir.rglob("*_page_quality.json"))
    assert len(quality_files) == 1
    import json

    payload = json.loads(quality_files[0].read_text(encoding="utf-8"))
    assert payload["strategy"] == PDF_PAGE_QUALITY_STRATEGY
    assert payload["page_count"] == 3
    assert [row["page"] for row in payload["pages"]] == [1, 2, 3]
    by_page = {row["page"]: row for row in payload["pages"]}
    assert by_page[1]["status"] == "complete"
    assert by_page[2]["status"] == "empty"
    assert by_page[3]["status"] == "complete"
    assert parsed.blocks is not None
    assert [row.get("page_idx") for row in parsed.blocks] == [0, 2]
    # Blank page 2 is a gap; page 3 did not become block/page 2.
    assert by_page[2]["chars"] == 0


def test_unknown_pdf_glyphs_remain_detectable_instead_of_cid_text(tmp_path: Path):
    # This font maps absent Unicode to a valid-looking glyph CID under PyMuPDF's
    # default flags. Our extraction must preserve U+FFFD for the quality gate.
    source = Path(__file__).resolve().parents[3] / "web/e2e/fixtures/f04-unicode-1.pdf"
    with pymupdf.open(source) as document:
        default_text = document[0].get_text("text")
    assert "\ufffd" not in default_text
    parsed = ParseService(cache_root=tmp_path / "cache").parse(source, engine="text_only")
    assert "\ufffd" in parsed.markdown
    import json

    quality_file = next(parsed.workdir.rglob("*_page_quality.json"))
    report = json.loads(quality_file.read_text(encoding="utf-8"))
    assert report["pages"][0]["replacement_count"] >= 20
    assert report["pages"][0]["status"] == "needs_review"
