"""DOC-R1 D1-03: deterministic quality, physical coverage and formula diff."""

from __future__ import annotations

import json
from pathlib import Path

import pymupdf

from deeptutor.services.parsing.engines.text_only.engine import (
    TextOnlyParser,
    _pdf_page_quality,
)
from deeptutor.services.parsing.recognition_normalize import normalize_blocks
from deeptutor.services.parsing.recognition_quality import (
    analyze_document,
    formula_symbol_conflicts,
)


def _valid_png() -> bytes:
    pixmap = pymupdf.Pixmap(pymupdf.csRGB, pymupdf.IRect(0, 0, 4, 4))
    pixmap.clear_with(0x336699)
    data = pixmap.tobytes("png")
    pixmap = None
    return data


def _pdf(path: Path, pages: int = 1, text: str = "source text") -> Path:
    document = pymupdf.open()
    for index in range(pages):
        page = document.new_page()
        page.insert_text((72, 72), f"{text} {index + 1}")
    document.save(path)
    document.close()
    return path


def _bad_tounicode_pdf(path: Path) -> Path:
    """Render 'AAAA' but map A through a surrogate ToUnicode entry.

    PyMuPDF renders the glyphs normally yet extracts U+FFFD for each character,
    which is the text-layer-defect shape documented in the diagnosis.
    """

    objects: list[bytes] = []

    def add(value: str | bytes) -> None:
        objects.append(value if isinstance(value, bytes) else value.encode("latin-1"))

    add("<< /Type /Catalog /Pages 2 0 R >>")
    add("<< /Type /Pages /Kids [3 0 R] /Count 1 >>")
    add(
        "<< /Type /Page /Parent 2 0 R /MediaBox [0 0 300 200] "
        "/Resources << /Font << /F1 4 0 R >> >> /Contents 5 0 R >>"
    )
    add(
        "<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica "
        "/Encoding /WinAnsiEncoding /ToUnicode 6 0 R >>"
    )
    content = b"BT /F1 24 Tf 72 100 Td (AAAA) Tj ET"
    add(f"<< /Length {len(content)} >>\nstream\n".encode() + content + b"\nendstream")
    cmap = b"""/CIDInit /ProcSet findresource begin
12 dict begin
begincmap
/CIDSystemInfo << /Registry (Adobe) /Ordering (UCS) /Supplement 0 >> def
/CMapName /Adobe-Identity-UCS def
/CMapType 2 def
1 begincodespacerange
<00> <FF>
endcodespacerange
1 beginbfchar
<41> <D800>
endbfchar
endcmap
CMapName currentdict /CMap defineresource pop
end
end
"""
    add(f"<< /Length {len(cmap)} >>\nstream\n".encode() + cmap + b"\nendstream")

    output = bytearray(b"%PDF-1.4\n")
    offsets = [0]
    for number, obj in enumerate(objects, 1):
        offsets.append(len(output))
        output += f"{number} 0 obj\n".encode() + obj + b"\nendobj\n"
    xref = len(output)
    output += f"xref\n0 {len(objects) + 1}\n".encode()
    output += b"0000000000 65535 f \n"
    for offset in offsets[1:]:
        output += f"{offset:010d} 00000 n \n".encode()
    output += (
        f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\n"
        f"startxref\n{xref}\n%%EOF\n"
    ).encode()
    path.write_bytes(output)
    return path


def _blocks(blocks: list[dict]):
    return normalize_blocks(
        blocks,
        seed="dprev_" + "1" * 32,
        default_unit="page",
    ).blocks


def test_replacement_surrogate_control_and_math_are_separate_findings(
    tmp_path: Path,
) -> None:
    source = _pdf(tmp_path / "one.pdf")
    text = "bad " + "\ufffd" * 4 + " " + "x" * 100 + "\x01" + "\ud800" + r" $a^{2$"
    analysis = analyze_document(source, _blocks([{"type": "text", "text": text, "page_idx": 0}]))
    codes = {issue["code"] for issue in analysis["issues"]}
    assert {
        "replacement_character",
        "isolated_surrogate",
        "control_character",
    } <= codes
    replacement = next(
        issue for issue in analysis["issues"] if issue["code"] == "replacement_character"
    )
    assert replacement["severity"] == "error"
    assert analysis["metrics"]["replacement_count"] == 4
    assert analysis["metrics"]["isolated_surrogate_count"] == 1
    assert analysis["quality"] != "pass"


def test_formula_syntax_and_symbol_difference_trigger_review_without_rewrite(
    tmp_path: Path,
) -> None:
    source = _pdf(tmp_path / "formula.pdf")
    formula = r"$u_t+u u_x-\alpha u_{xx}=0$"
    blocks = _blocks([{"type": "equation", "text": formula, "page_idx": 0}])
    assert blocks[0]["text"] == formula
    analysis = analyze_document(
        source,
        blocks,
        comparisons=[
            {
                "base": formula,
                "candidate": r"$u_t+u u_x-a u_{xx}=0$",
                "page": 1,
                "block_id": blocks[0]["block_id"],
            }
        ],
    )
    conflict = next(
        issue for issue in analysis["issues"] if issue["code"] == "formula_symbol_conflict"
    )
    assert conflict["evidence_kind"] == "comparison"
    assert conflict["severity"] == "warning"
    # The candidate is not substituted into the artifact.
    assert blocks[0]["text"] == formula
    assert analysis["quality"] == "needs_review"


def test_formula_diff_ignores_whitespace_and_ignores_ordinary_punctuation() -> None:
    assert formula_symbol_conflicts(r"$a + b = c$", "$a+b=c$") == []
    assert formula_symbol_conflicts("中文句号。", "中文句号。") == []
    assert formula_symbol_conflicts(r"$\rho u_t$", "$p u_t$")[0]["kind"] == "rho_vs_p"
    assert formula_symbol_conflicts(r"$a-b$", "$a+b$")[0]["kind"] in {
        "minus_presence",
        "plus_vs_minus",
    }


def test_73_physical_pages_with_one_image_page_keep_all_coverage_rows(
    tmp_path: Path,
) -> None:
    source = tmp_path / "seventy-three.pdf"
    document = pymupdf.open()
    for index in range(73):
        page = document.new_page()
        if index != 13:
            page.insert_text((72, 72), f"page {index + 1}")
        else:
            page.insert_image(page.rect, stream=_valid_png())
    document.save(source)
    document.close()

    input_blocks = [
        {"type": "text", "text": f"page {number}", "page_idx": number - 1}
        for number in range(1, 74)
        if number != 14
    ]
    assert len(input_blocks) == 72
    analysis = analyze_document(source, _blocks(input_blocks))
    assert analysis["coverage"]["total"] == 73
    assert len(analysis["coverage"]["units"]) == 73
    assert len({row["page"] for row in analysis["coverage"]["units"]}) == 73
    assert analysis["coverage"]["units"][13]["state"] == "unprocessed"
    assert analysis["coverage"]["complete"] is False
    assert any(issue["code"] == "empty_visual_page" for issue in analysis["issues"])
    assert analysis["quality"] == "needs_review"


def test_missing_text_page_is_not_called_complete(tmp_path: Path) -> None:
    source = _pdf(tmp_path / "missing.pdf", pages=3)
    blocks = _blocks(
        [
            {"type": "text", "text": "one", "page_idx": 0},
            {"type": "text", "text": "three", "page_idx": 2},
        ]
    )
    analysis = analyze_document(source, blocks)
    assert analysis["coverage"]["total"] == 3
    assert analysis["coverage"]["units"][1]["state"] == "failed"
    assert any(issue["code"] == "missing_page" for issue in analysis["issues"])
    assert analysis["coverage"]["complete"] is False


def test_chinese_punctuation_and_clean_page_can_pass_but_not_guarantee_accuracy(
    tmp_path: Path,
) -> None:
    source = _pdf(tmp_path / "clean.pdf")
    analysis = analyze_document(
        source, _blocks([{"type": "text", "text": "中文句号。正常文本", "page_idx": 0}])
    )
    assert analysis["quality"] == "pass"
    assert analysis["coverage"]["complete"] is True
    assert analysis["metrics"]["control_character_count"] == 0
    assert analysis["metrics"]["replacement_count"] == 0


def test_text_only_page_quality_detects_surrogate_without_hiding_it() -> None:
    row = _pdf_page_quality(
        "visible \ud800 text",
        page_index=4,
        has_visual_content=True,
        parser_signature="sig",
    )
    assert row["page"] == 5
    assert row["status"] == "needs_review"
    assert row["reason"] == "isolated_surrogate"
    assert row["isolated_surrogate_count"] == 1
    assert "isolated_surrogate" in row["reasons"]


def test_unknown_coverage_is_unknown_not_max_index_plus_one() -> None:
    blocks = _blocks(
        [
            {"type": "text", "text": "a", "page_idx": 0},
            {"type": "text", "text": "b", "page_idx": 9},
        ]
    )
    analysis = analyze_document(None, blocks, legacy_coverage_unknown=True)
    assert analysis["coverage"]["total"] is None
    assert analysis["quality"] == "unknown"
    assert any(
        issue["code"] == "legacy_coverage_unknown" for issue in analysis["issues"]
    )


def test_broken_tounicode_renders_but_page_quality_flags_the_text_layer(tmp_path: Path) -> None:
    source = _bad_tounicode_pdf(tmp_path / "broken.pdf")
    workdir = tmp_path / "parsed"
    workdir.mkdir()
    TextOnlyParser().parse(source, workdir, config={})
    quality = json.loads((workdir / "broken_page_quality.json").read_text(encoding="utf-8"))
    row = quality["pages"][0]
    assert row["replacement_count"] >= 3
    assert row["status"] == "needs_review"
    assert row["reason"] == "replacement_characters"
    # The page itself is still a rendered page with visible glyphs; the defect
    # is in extracted text, not in physical-page coverage.
    assert row["empty"] is False


def test_text_page_with_unprocessed_visual_is_not_marked_pass(tmp_path: Path) -> None:
    source = tmp_path / "mixed.pdf"
    document = pymupdf.open()
    page = document.new_page()
    page.insert_text((72, 72), "text plus a figure")
    page.insert_image(pymupdf.Rect(72, 100, 160, 180), stream=_valid_png())
    document.save(source)
    document.close()
    blocks = _blocks(
        [
            {"type": "text", "text": "text plus a figure", "page_idx": 0},
            {"type": "image", "img_path": "missing.png", "page_idx": 0},
        ]
    )
    analysis = analyze_document(source, blocks)
    assert analysis["coverage"]["units"][0]["state"] == "needs_review"
    assert analysis["coverage"]["complete"] is True
    assert analysis["quality"] == "needs_review"
    assert any(
        issue["code"] in {"unprocessed_visual", "unsupported_asset"}
        for issue in analysis["issues"]
    )
