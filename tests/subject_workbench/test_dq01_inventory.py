"""DQ-01-02: read-only content inventories from original PDF/PPTX facts."""

from __future__ import annotations

import hashlib
from pathlib import Path

import pymupdf
from pptx import Presentation
from pptx.util import Inches

from deeptutor.subjects import document_candidate_quality, document_content_inventory


def _record(path: Path, material_id="mat_" + "1" * 32, fmt="pdf"):
    return {"material_id": material_id, "filename": path.name, "format": fmt,
            "revision": "rev1", "sha256": hashlib.sha256(path.read_bytes()).hexdigest()}


def test_pdf_inventory_keeps_title_table_formula_footer_and_body(tmp_path):
    path = tmp_path / "sample.pdf"
    doc = pymupdf.open()
    page = doc.new_page()
    page.insert_text((72, 50), "Chapter 1: Conditional probability", fontsize=18)
    page.insert_text((72, 140), "A definition with two events and a sample space.", fontsize=11)
    page.insert_text((72, 220), "x | y\n1 | 2", fontsize=11)
    page.insert_text((72, 300), "$x_0^2 + y_0^2 = 1$", fontsize=11)
    page.insert_text((72, 790), "page 1", fontsize=8)
    doc.save(path)
    doc.close()
    record = _record(path)
    projection = {"blocks": [], "parse_revision": "p1", "text_revision": "t1"}
    inv = document_content_inventory.material_inventory("s", record["material_id"], record, projection, path=path)
    kinds = {row["kind"] for row in inv["regions"]}
    assert {"title", "body", "table", "formula", "footer"} <= kinds
    assert inv["scope_state"] in {"complete", "partial"}
    footer = [row for row in inv["regions"] if row["kind"] == "footer"]
    assert footer and footer[0]["required"] is False
    assess = document_candidate_quality.assess(
        candidate_id="c1", text="Chapter 1: Conditional probability", inventory=inv,
        source_refs=[inv["regions"][0]["source_ref"]],
    )
    assert assess["coverage_state"] == "definite_gap"
    assert any(issue["code"] == "missing_required_region" for issue in assess["issues"])


def test_pptx_inventory_records_large_picture_as_uncovered_source_fact(tmp_path):
    path = tmp_path / "sample.pptx"
    prs = Presentation()
    slide = prs.slides.add_slide(prs.slide_layouts[6])
    title = slide.shapes.add_textbox(Inches(0.5), Inches(0.4), Inches(6), Inches(0.8))
    title.text_frame.text = "Photosynthesis overview"
    # A large picture stands in for an image-only original object.
    from PIL import Image
    image_path = tmp_path / "image.png"
    Image.new("RGB", (32, 32), "white").save(image_path)
    try:
        slide.shapes.add_picture(str(image_path), Inches(0.5), Inches(2), width=Inches(8), height=Inches(4))
    except Exception:
        # The geometry can still be tested with a picture shape only when the
        # tiny synthetic PNG is accepted by python-pptx.
        pass
    prs.save(path)
    record = _record(path, fmt="pptx")
    projection = {"blocks": [], "parse_revision": "p1", "text_revision": "t1"}
    inv = document_content_inventory.material_inventory("s", record["material_id"], record, projection, path=path)
    figure = [row for row in inv["regions"] if row["kind"] == "figure"]
    assert figure and figure[0]["required"] is True
    assess = document_candidate_quality.assess(
        candidate_id="c2", text="Photosynthesis overview", inventory=inv,
        source_refs=[inv["regions"][0]["source_ref"]],
    )
    assert assess["coverage_state"] != "covered"


def test_inventory_read_does_not_modify_source(tmp_path):
    path = tmp_path / "sample.pdf"
    doc = pymupdf.open(); page = doc.new_page(); page.insert_text((72, 72), "body"); doc.save(path); doc.close()
    before = hashlib.sha256(path.read_bytes()).hexdigest()
    record = _record(path)
    document_content_inventory.material_inventory("s", record["material_id"], record,
        {"blocks": [], "parse_revision": "p", "text_revision": "t"}, path=path)
    assert hashlib.sha256(path.read_bytes()).hexdigest() == before



def test_conditional_probability_and_norms_do_not_make_prose_a_table():
    from deeptutor.subjects import document_content_inventory as inventory

    for text in ("概率 P(A|B) 非零", "Determine P(A | B).", "At equilibrium, |x| is constant."):
        assert inventory._kind_for_text(text, None, False) != "table"
    for text in ("X | Y", "X\tY", "|X|P(A|B)|", "X|Y\n1|2"):
        assert inventory._kind_for_text(text, None, False) == "table"
