"""SD02: physical source inventory and symbol-font quality evidence."""

from __future__ import annotations

from pathlib import Path

from PIL import Image, ImageDraw
from pptx import Presentation
from pptx.util import Inches
import pymupdf

from deeptutor.services.parsing.engines.text_only.engine import _pdf_page_quality
from deeptutor.services.parsing.recognition_normalize import normalize_blocks
from deeptutor.services.parsing.recognition_quality import (
    QUALITY_VERSION,
    analyze_document,
    source_units,
)
from deeptutor.subjects import document_auto_repair, document_state
from deeptutor.subjects.learning import quality_policy


def _pdf(path: Path, pages: int, text: str = "source text") -> Path:
    document = pymupdf.open()
    for index in range(pages):
        page = document.new_page()
        page.insert_text((72, 72), f"{text} {index + 1}")
    document.save(path)
    document.close()
    return path


def _blocks(rows: list[dict]):
    return normalize_blocks(rows, seed="dprev_" + "1" * 32, default_unit="page").blocks


def _png(path: Path) -> Path:
    image = Image.new("RGB", (32, 32), (30, 80, 160))
    ImageDraw.Draw(image).rectangle((4, 4, 28, 28), outline=(255, 255, 255))
    image.save(path)
    return path


def test_117_page_pdf_keeps_all_physical_units_when_only_57_have_blocks(tmp_path: Path):
    source = _pdf(tmp_path / "117.pdf", 117, "content")
    units = source_units(source)
    assert len(units) == 117
    assert [row["page"] for row in units] == list(range(1, 118))
    assert units[57]["page"] == 58
    assert units[57]["has_text"] is True
    assert units[116]["page"] == 117
    blocks = _blocks([
        {"type": "text", "text": f"content {page}", "page_idx": page - 1}
        for page in range(1, 58)
    ])
    analysis = analyze_document(source, blocks)
    assert analysis["coverage"]["total"] == 117
    assert len(analysis["coverage"]["units"]) == 117
    assert {row["page"] for row in analysis["coverage"]["units"]} == set(range(1, 118))
    assert analysis["coverage"]["units"][57]["page"] == 58
    assert analysis["coverage"]["units"][57]["state"] == "failed"
    assert analysis["coverage"]["units"][116]["page"] == 117
    assert analysis["coverage"]["units"][116]["state"] == "failed"
    assert analysis["quality_version"] == QUALITY_VERSION


def test_pdf_units_distinguish_text_image_vector_blank_and_decorative(tmp_path: Path):
    source = tmp_path / "mixed.pdf"
    document = pymupdf.open()
    first = document.new_page()
    first.insert_text((72, 72), "short title")
    second = document.new_page()
    second.insert_image(second.rect, stream=_png(tmp_path / "only.png").read_bytes())
    third = document.new_page()
    third.draw_line((10, 10), (200, 200))
    fourth = document.new_page()  # no text/image/vector
    fifth = document.new_page()
    fifth.insert_text((72, 72), "visible text")
    fifth.insert_image(pymupdf.Rect(72, 100, 160, 180), stream=_png(tmp_path / "inline.png").read_bytes())
    sixth = document.new_page()
    sixth.insert_text((72, 260), "17")
    document.save(source)
    document.close()
    units = source_units(source)
    assert [row["content_kind"] for row in units] == [
        "text", "image", "vector", "empty", "mixed", "decorative",
    ]
    assert units[3]["has_visible_content"] is False
    assert units[5]["has_visible_content"] is True
    analysis = analyze_document(source, _blocks([
        {"type": "text", "text": "short title", "page_idx": 0},
        {"type": "text", "text": "visible text", "page_idx": 4},
    ]))
    states = {row["page"]: row["state"] for row in analysis["coverage"]["units"]}
    assert states[1] == "recognized"
    assert states[2] == "unprocessed"
    assert states[3] == "unprocessed"
    assert states[4] == "empty_confirmed"
    assert states[5] == "needs_review"  # text + unread image
    assert states[6] == "empty_confirmed"  # isolated page number is decorative


def test_single_image_and_corrupt_input_are_explicit(tmp_path: Path):
    image = _png(tmp_path / "single.png")
    rows = source_units(image)
    assert len(rows) == 1
    assert rows[0]["page"] == 1
    assert rows[0]["content_kind"] == "image"
    assert rows[0]["has_visible_content"] is True
    assert source_units(tmp_path / "missing.pdf") == []
    broken = tmp_path / "broken.pdf"
    broken.write_bytes(b"%PDF-1.4\nnot a real pdf")
    assert source_units(broken) == []


def test_pptx_relationship_order_and_hidden_slide_keep_physical_positions(tmp_path: Path, monkeypatch):
    source = tmp_path / "order.pptx"
    presentation = Presentation()
    slides = []
    for title in ("A-first-authored", "B-second-authored", "C-third-authored"):
        slide = presentation.slides.add_slide(presentation.slide_layouts[5])
        slide.shapes.title.text = title
        slides.append(slide)
    # C, A, B relationship order; keep A hidden but in position 2.
    sld_ids = presentation.slides._sldIdLst
    ids = list(sld_ids)
    for node in ids:
        sld_ids.remove(node)
    for index in (2, 0, 1):
        sld_ids.append(ids[index])
    slides[0]._element.set("show", "0")
    presentation.save(source)
    rows = source_units(source)
    assert [row["slide"] for row in rows] == [1, 2, 3]
    assert [row["text_preview"] for row in rows] == [
        "C-third-authored", "A-first-authored", "B-second-authored",
    ]
    assert rows[1]["hidden"] is True
    assert all(row["facts_known"] for row in rows)
    import sys
    monkeypatch.setitem(sys.modules, "pptx", None)
    fallback = source_units(source)
    assert [(r["text_preview"], r["hidden"]) for r in fallback] == [
        (r["text_preview"], r["hidden"]) for r in rows
    ]


def test_private_use_without_replacement_is_flagged_but_legitimate_glyphs_are_not(tmp_path: Path):
    source = _pdf(tmp_path / "symbols.pdf", 2, "normal")
    private_blocks = _blocks([
        {"type": "equation", "text": "$x \ue000 + \ue001 = \ue002$", "page_idx": 0},
        {"type": "text", "text": "normal × □ ☑ 短标题 E=mc²", "page_idx": 1},
    ])
    analysis = analyze_document(source, private_blocks)
    pua = [issue for issue in analysis["issues"] if issue["code"] == "private_use_character"]
    assert pua and pua[0]["evidence_kind"] == "deterministic"
    assert analysis["metrics"]["private_use_count"] == 3
    assert analysis["coverage"]["units"][0]["state"] == "needs_review"
    assert analysis["coverage"]["units"][1]["state"] == "recognized"
    assert analysis["quality"] == "needs_review"
    # A standalone icon-font codepoint is observed in metrics but not claimed
    # as a corrupted word/formula when no text context exists.
    icon_block = _blocks([{"type": "text", "text": "\ue100", "page_idx": 1}])
    icon_analysis = analyze_document(source, icon_block)
    assert icon_analysis["metrics"]["private_use_count"] == 1
    assert not any(issue["code"] == "private_use_character" for issue in icon_analysis["issues"])


def test_text_engine_records_private_use_without_replacement(tmp_path: Path):
    row = _pdf_page_quality(
        "formula \ue000 \ue001",
        page_index=0,
        has_visual_content=True,
        parser_signature="sig",
    )
    assert row["private_use_count"] == 2
    assert row["replacement_count"] == 0
    assert row["status"] == "needs_review"
    assert "private_use_characters" in row["reasons"]


def test_quality_policy_keeps_pua_and_blank_apart(tmp_path: Path):
    pua = quality_policy.from_legacy_page({
        "page": 1, "status": "needs_review", "reason": "private_use_characters",
        "private_use_count": 2,
    })
    blank = quality_policy.from_legacy_page({"page": 2, "status": "empty"})
    assert pua["risk"] == "warning"
    assert pua["processing"] == "processed"
    assert not quality_policy.contracts.is_fact_eligible(pua)
    assert blank["risk"] in {"pass", "warning"}
    assert blank["processing"] == "processed"


def test_repeated_decorative_vector_footer_does_not_make_text_pages_suspect(tmp_path: Path):
    source = tmp_path / "footer.pdf"
    document = pymupdf.open()
    for index in range(5):
        page = document.new_page()
        page.insert_text((72, 72), f"teaching text {index + 1}")
        page.draw_line((40, 760), (240, 760))  # small decorative footer
    document.save(source)
    document.close()
    blocks = _blocks([
        {"type": "text", "text": f"teaching text {page}", "page_idx": page - 1}
        for page in range(1, 6)
    ])
    analysis = analyze_document(source, blocks)
    assert analysis["quality"] == "pass"
    assert all(row["state"] == "recognized" for row in analysis["coverage"]["units"])
    assert not any(issue["code"] == "unprocessed_visual" for issue in analysis["issues"])


def test_decorative_footer_pages_do_not_enter_automatic_ocr(tmp_path: Path):
    source = tmp_path / "footer-auto.pdf"
    document = pymupdf.open()
    for index in range(5):
        page = document.new_page()
        page.insert_text((72, 72), f"teaching text {index + 1}")
        page.draw_line((40, 760), (240, 760))
    document.save(source)
    document.close()
    blocks = _blocks([
        {"type": "text", "text": f"teaching text {page}", "page_idx": page - 1}
        for page in range(1, 6)
    ])
    analysis = analyze_document(source, blocks)
    document = {"coverage": analysis["coverage"], "blocks": blocks, "issues": analysis["issues"]}
    targets = document_auto_repair.automatic_repair_targets(document, source_suffix=".pdf")
    assert targets == []
    assert all(row["status"] == "complete" for row in document_state.quality_pages(document))


def test_emit_sd02_page_matrix_for_evidence(tmp_path: Path, monkeypatch):
    import json
    import os

    target = os.environ.get("SL01_EVIDENCE_DIR")
    if not target:
        return
    source = _pdf(tmp_path / "matrix-117.pdf", 117, "matrix content")
    blocks = _blocks([
        {"type": "text", "text": f"matrix content {page}", "page_idx": page - 1}
        for page in range(1, 58)
    ])
    analysis = analyze_document(source, blocks)
    states = {row["page"]: row for row in analysis["coverage"]["units"]}
    issues = {}
    for issue in analysis["issues"]:
        if type(issue.get("page")) is int:
            issues.setdefault(issue["page"], issue["code"])
    rows = []
    for fact in analysis["source_units"]:
        page = fact["page"]
        rows.append({
            "page": page,
            "has_text": fact.get("has_text"),
            "has_visual": fact.get("has_visual"),
            "has_image": fact.get("has_image"),
            "has_substantial_vector": fact.get("has_substantial_vector"),
            "has_visible_content": fact.get("has_visible_content"),
            "content_kind": fact.get("content_kind"),
            "state": states[page]["state"],
            "reason": issues.get(page, ""),
        })
    payload = {
        "fixture": "matrix-117.pdf",
        "physical_pages": 117,
        "blocks_supplied": 57,
        "quality_version": QUALITY_VERSION,
        "rows": rows,
    }
    Path(target).mkdir(parents=True, exist_ok=True)
    (Path(target) / "sd02-page-matrix.json").write_text(
        json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )


def test_symbol_damage_is_subject_independent_two_disciplines(tmp_path: Path):
    for name, text in (("math.pdf", "x = \ue000"), ("history.pdf", "朝代 \ue001")):
        source = _pdf(tmp_path / name, 1, "lesson")
        blocks = _blocks([{"type": "text", "text": text, "page_idx": 0}])
        analysis = analyze_document(source, blocks)
        assert analysis["coverage"]["units"][0]["state"] == "needs_review"
        assert any(issue["code"] == "private_use_character" for issue in analysis["issues"])


def test_image_only_tail_matches_actual_slide_distribution(tmp_path):
    source = tmp_path / "course.pdf"
    image = _png(tmp_path / "diagram.png").read_bytes()
    with pymupdf.open() as pdf:
        for index in range(117):
            page = pdf.new_page()
            if index < 57:
                page.insert_text((72, 72), "Lesson")
            else:
                page.insert_image(page.rect, stream=image)
        pdf.save(source)
    blocks = _blocks([{"type": "text", "text": "Lesson", "page_idx": i} for i in range(57)])
    result = analyze_document(source, blocks)
    targets = document_auto_repair.automatic_repair_targets(result, source_suffix=".pdf")
    assert [target["page"] for target in targets] == list(range(58, 118))
    assert all(row["content_kind"] == "image" for row in result["source_units"][57:])


def test_unused_image_and_visible_footer_do_not_trigger_repair(tmp_path):
    source = tmp_path / "placements.pdf"
    image = _png(tmp_path / "logo.png").read_bytes()
    with pymupdf.open() as pdf:
        page = pdf.new_page()
        page.insert_image(page.rect, stream=image)
        pdf.update_stream(page.get_contents()[0], b" ")
        page = pdf.new_page()
        page.insert_text((72, 72), "lesson")
        page.insert_image(pymupdf.Rect(20, 800, 30, 810), stream=image)
        pdf.save(source)
    blocks = _blocks([{"type": "text", "text": "lesson", "page_idx": 1}])
    result = analyze_document(source, blocks)
    assert [r["state"] for r in result["coverage"]["units"]] == ["empty_confirmed", "recognized"]
    assert not document_auto_repair.automatic_repair_targets(result, source_suffix=".pdf")


def test_legacy_revision_reassessment_is_read_only_and_agrees_with_gate():
    import copy

    blocks = _blocks([{"type": "text", "text": "x = \ue000", "page_idx": 0}])
    doc = {"engine_request": {"quality_version": "doc-quality-v1"}, "blocks": blocks,
           "coverage": {"units": [{"page": 1, "slide": None, "state": "recognized"}]}, "issues": []}
    before = copy.deepcopy(doc)
    page = quality_policy.annotate_recognition_pages(document_state.quality_pages(doc), doc)[0]
    assert page["quality_version"] == "doc-quality-v1"
    assert page["evaluated_quality_version"] == QUALITY_VERSION
    assert not page["fact_eligible"] and page["reason"] == "private_use_character"
    assert [r["page"] for r in document_auto_repair.automatic_repair_targets(doc, source_suffix=".pdf")] == [1]
    from deeptutor.subjects import repair_plan
    assert [r["page"] for r in repair_plan.all_problem_targets(doc, source_suffix=".pdf")] == [1]
    assert before == doc


def test_encrypted_pdf_retains_known_page_numbers(tmp_path):
    path = tmp_path / "encrypted.pdf"
    with pymupdf.open() as pdf:
        pdf.new_page()
        pdf.new_page()
        pdf.save(path, encryption=pymupdf.PDF_ENCRYPT_AES_256, owner_pw="owner", user_pw="reader")
    rows = source_units(path)
    assert [r["page"] for r in rows] == [1, 2]
    assert all(not r["facts_known"] and r["reason"] == "encrypted_pdf" for r in rows)
    analysis = analyze_document(path, [])
    assert analysis["coverage"]["total"] == 2 and not analysis["coverage"]["complete"]
    assert document_auto_repair.automatic_repair_targets(analysis, source_suffix=".pdf") == []


def test_icon_only_on_separate_line_consistent_across_readers():
    from deeptutor.subjects.material_reader import _page_quality_from_legacy_blocks
    text = "A lesson\n\ue010"
    native = _pdf_page_quality(text, page_index=0, has_visual_content=False, parser_signature="test")
    assert native["status"] == "complete"
    legacy = _page_quality_from_legacy_blocks([{"page": 1, "text": text}], parser_signature="test")
    assert legacy[0]["status"] == "complete"


def test_ppt_export_white_canvas_is_neither_a_figure_nor_an_ocr_target(tmp_path):
    from deeptutor.subjects.learning.parse_plan import _pdf_probe

    source = tmp_path / "canvas.pdf"
    with pymupdf.open() as pdf:
        for _ in range(2):
            page = pdf.new_page()
            page.draw_rect(page.rect, color=None, fill=(1, 1, 1))
        page.insert_text((72, 72), "Lesson")
        pdf.save(source)
    result = analyze_document(source, _blocks([{"type": "text", "text": "Lesson", "page_idx": 1}]))
    assert [row["state"] for row in result["coverage"]["units"]] == ["empty_confirmed", "recognized"]
    assert _pdf_probe(source)["image_units"] == 0


def test_ooxml_fallback_preserves_missing_slide_position(tmp_path):
    import zipfile

    from deeptutor.utils.document_images import _extract_pptx_rich_ooxml

    deck = Presentation()
    for title in ("A", "B", "C"):
        slide = deck.slides.add_slide(deck.slide_layouts[5])
        slide.shapes.title.text = title
    ids = deck.slides._sldIdLst
    ids.insert(0, ids[-1])  # displayed order C, A, B
    original = tmp_path / "source.pptx"
    broken = tmp_path / "damaged.pptx"
    deck.save(original)
    with zipfile.ZipFile(original) as src, zipfile.ZipFile(broken, "w") as dest:
        for name in src.namelist():
            if name != "ppt/slides/slide1.xml":
                dest.writestr(name, src.read(name))
    facts = source_units(broken)
    assert [r["text_preview"] for r in facts] == ["C", "", "B"]
    assert not facts[1]["facts_known"]
    assert _extract_pptx_rich_ooxml(broken.read_bytes()).slides == ("C", "", "B")
