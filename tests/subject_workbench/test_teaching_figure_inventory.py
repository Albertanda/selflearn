"""Offline regressions for stable evidence identity across teaching material formats."""

from io import BytesIO
from zipfile import ZipFile

from PIL import Image
import pymupdf
import pytest

from deeptutor.subjects import courseware_preparation, document_visual
from deeptutor.subjects import teaching_figure_inventory as inventory
from deeptutor.subjects import teaching_figure_office as office

SHA = "d" * 64


def test_preserve_two_parser_panels_and_shared_caption_with_context(monkeypatch):
    blocks = [
        {"type": "chart", "bbox": [70, 700, 480, 900], "page_idx": 0},
        {
            "type": "chart",
            "bbox": [510, 700, 920, 900],
            "page_idx": 0,
            "chart_caption": ["Fig. 2 Temperature dependence"],
        },
        {"type": "text", "bbox": [30, 930, 960, 963], "page_idx": 0, "text": "(a) cold; (b) warm"},
        {
            "type": "text",
            "bbox": [511, 480, 927, 680],
            "page_idx": 0,
            "text": "Figure 2 shows changes in pressure.",
        },
    ]
    wide = {"bbox": [0.075, 0.715, 0.92, 0.905], "signals": ["vectors"]}
    monkeypatch.setattr(inventory.courseware_figures, "discover", lambda *a, **kw: [wide])
    with pymupdf.open() as pdf:
        pdf.new_page()
        rows = inventory.discover_pdf(pdf, blocks, source_sha256=SHA)
    assert len(rows) == 2 and rows[0]["id"] != rows[1]["id"]
    assert all(
        r["context_bbox"][0] <= 0.07
        and r["context_bbox"][2] >= 0.92
        and r["context_bbox"][3] >= 0.963
        for r in rows
    )
    assert all("Fig. 2 Temperature dependence" in r["context_captions"] for r in rows)
    assert not any("shows" in c for r in rows for c in r["captions"])
    assert [r["legacy_views"][0]["bbox"] for r in rows] == [wide["bbox"], wide["bbox"]]


def test_unknown_coordinate_basis_and_out_of_bounds_never_become_crops():
    blocks = [
        {"type": "chart", "bbox": [120, 90, 440, 330], "page_idx": 0},
        {"type": "table", "bbox": [-0.1, 0.2, 0.6, 0.7], "page_idx": 0},
        {"type": "chart", "bbox": [0.2, 0.3, 0.7, 0.8], "page_idx": 7},
        {"type": "table", "bbox": [0.1, 0.2, 0.3, 0.4], "page_idx": 0},
    ]
    with pymupdf.open() as d:
        d.new_page()
        rows = inventory.discover_pdf(d, blocks, source_sha256=SHA, parser_engine="other")
    assert [(r["kind"], r["page"]) for r in rows] == [("table", 1)]


def test_caption_continuation_links_require_reference():
    blocks = [
        {"type": "table", "bbox": [100, 100, 600, 800], "page_idx": n, "table_caption": [c]}
        for n, c in enumerate(["Table 2 Results", "Table 2 (continued)", "Table 3"])
    ]
    with pymupdf.open() as d:
        for _ in blocks:
            d.new_page()
        rows = inventory.discover_pdf(d, blocks, source_sha256=SHA)
    assert [r.get("related_pages") for r in rows] == [[2], [1], None]


def test_legacy_pixels_and_current_reference_match(tmp_path, monkeypatch):
    pdf = tmp_path / "source.pdf"
    with pymupdf.open() as d:
        p = d.new_page(width=200, height=200)
        p.draw_line((20, 20), (150, 150))
        d.save(pdf)
    record = {"material_id": "m", "sha256": SHA}
    monkeypatch.setattr(inventory, "verified_source_path", lambda *a: pdf)
    monkeypatch.setattr(
        courseware_preparation,
        "reference_pdf",
        lambda *a: (pdf, {"pdf_sha256": SHA, "page_count": 1, "slide_ids": [None]}),
    )
    with pymupdf.open(pdf) as d:
        row = inventory.discover_pdf(d, [], source_sha256=SHA, material_id="m")[0]
    row["reference_sha256"] = SHA
    expected = document_visual._pdf_page_png(pdf, page=1, bbox=row["bbox"])[0]
    assert inventory.render_view("s", record, row) == expected
    assert inventory.render_legacy_view("s", record, row, row["bbox"]) == expected
    assert inventory.render_view("s", record, row, "context") != expected
    with pytest.raises(ValueError, match="source_changed"):
        inventory.render_view("s", record, dict(row, page=2))
    with pytest.raises(ValueError, match="figure_reference_changed"):
        inventory.render_view("s", record, dict(row, reference_sha256="x"))
    with pytest.raises(ValueError, match="unknown_legacy"):
        inventory.render_legacy_view("s", record, row, [0, 0, 0.5, 0.5])


def test_word_anchors_preserve_paragraphs_without_inventing_pages(tmp_path):
    path = tmp_path / "source.docx"
    ns = office.NS
    doc = f'''<w:document xmlns:w="{ns["w"]}" xmlns:a="{ns["a"]}" xmlns:c="{ns["c"]}" xmlns:r="{ns["r"]}">
    <w:body><w:p><w:r><w:drawing><a:blip r:embed="r1"/></w:drawing></w:r></w:p>
    <w:p><w:r><w:t>Figure 1 Coral</w:t></w:r></w:p>
    <w:p><w:r><w:drawing><c:chart r:id="r2"/></w:drawing></w:r></w:p>
    <w:p><w:r><w:drawing><a:blip r:embed="external"/></w:drawing></w:r></w:p>
    <w:tbl><w:tr><w:tc><w:p><w:r><w:t>A</w:t></w:r></w:p></w:tc></w:tr></w:tbl>
    </w:body></w:document>'''
    with ZipFile(path, "w") as z:
        z.writestr("word/document.xml", doc)
        z.writestr(
            "word/_rels/document.xml.rels",
            '<Relationships><Relationship Id="r1" Target="media/x.png"/><Relationship Id="r2" Target="charts/chart2.xml"/><Relationship Id="external" TargetMode="External" Target="https://invalid.test/a.png"/></Relationships>',
        )
        with BytesIO() as f:
            Image.new("RGB", (12, 18), "blue").save(f, format="PNG")
            z.writestr("word/media/x.png", f.getvalue())
        z.writestr("word/charts/chart2.xml", "<chart/>")
    rows = office.word_objects(path)
    assert [r["page"] for r in rows] == [None] * 4
    assert rows[0]["anchor"]["paragraph"] == 1 and rows[0]["captions"] == ["Figure 1 Coral"]
    assert office.word_image(path, rows[0]["anchor"]).size == (12, 18)
    assert rows[1]["anchor"]["part"] == "word/charts/chart2.xml"
    assert rows[2]["preview_status"] == "word_layout_required" and rows[2]["anchor"]["part"] is None
    assert rows[3]["anchor"]["kind"] == "word_table"


def test_slide_geometry_uses_identity_and_nested_group_transforms(tmp_path):
    path = tmp_path / "deck.pptx"
    p, a, c = office.NS["p"], office.NS["a"], office.NS["c"]
    with ZipFile(path, "w") as z:
        z.writestr(
            "ppt/presentation.xml",
            f'<p:presentation xmlns:p="{p}"><p:sldSz cx="1000" cy="1000"/></p:presentation>',
        )
        z.writestr(
            "ppt/slides/slide9.xml",
            f'''<p:sld xmlns:p="{p}" xmlns:a="{a}" xmlns:c="{c}"><p:cSld><p:spTree>
        <p:grpSp><p:grpSpPr><a:xfrm flipH="1"><a:off x="100" y="100"/><a:ext cx="400" cy="600"/>
        <a:chOff x="0" y="0"/><a:chExt cx="100" cy="100"/></a:xfrm></p:grpSpPr>
        <p:graphicFrame><p:nvGraphicFramePr><p:cNvPr id="42"/></p:nvGraphicFramePr>
        <p:xfrm><a:off x="10" y="20"/><a:ext cx="20" cy="30"/></p:xfrm>
        <a:graphic><a:graphicData><c:chart/></a:graphicData></a:graphic></p:graphicFrame>
        </p:grpSp></p:spTree></p:cSld></p:sld>''',
        )
    with pymupdf.open() as d:
        d.new_page()
        rows = inventory.discover_pdf(
            d, [], pptx_path=path, slide_ids=["ppt/slides/slide9.xml"], source_sha256=SHA
        )
    chart = next(r for r in rows if r["kind"] == "chart")
    assert chart["anchor"]["slide_id"] == "ppt/slides/slide9.xml"
    assert chart["anchor"]["object_ids"] == ["42"]
    assert chart["bbox"] == pytest.approx([0.38, 0.22, 0.46, 0.40])


def test_caption_only_next_page_is_a_reference_not_a_stitched_crop():
    blocks = [
        {"type": "image", "bbox": [100, 650, 930, 980], "page_idx": 0},
        {
            "type": "text",
            "text": "Figure 2. Fossil layers",
            "bbox": [100, 50, 920, 80],
            "page_idx": 1,
        },
    ]
    with pymupdf.open() as pdf:
        pdf.new_page()
        pdf.new_page()
        rows = inventory.discover_pdf(pdf, blocks, source_sha256=SHA)
    assert len(rows) == 1
    row = rows[0]
    assert row["page"] == 1 and row["captions"] == []
    assert [(r["page"], r["status"]) for r in row["caption_references"]] == [(2, "needs_review")]


def test_word_crop_applies_viewport_flip_and_rotation(tmp_path):
    path = tmp_path / "image.docx"
    with ZipFile(path, "w") as z, BytesIO() as buf:
        image = Image.new("RGB", (40, 20), "red")
        image.paste("blue", (20, 0, 40, 20))
        image.save(buf, "PNG")
        z.writestr("word/media/img.png", buf.getvalue())
    anchor = {
        "preview_part": "word/media/img.png",
        "transform": {"crop": [0.5, 0, 1, 1], "clockwise": 90, "flip_h": True, "flip_v": False},
    }
    visible = office.word_image(path, anchor)
    assert visible.size == (20, 20) and visible.getpixel((5, 5)) == (0, 0, 255)


def test_fullwidth_panel_caption_retains_private_glyph_and_original_location():
    raw = "(ａ) ０\U001001b0１ｓ－１；(ｂ) ０\U001001b0２ｓ－１"
    blocks = [
        {
            "type": "chart",
            "bbox": [100, 600, 900, 800],
            "page_idx": 0,
            "chart_caption": ["图2 曲线"],
        },
        {"type": "text", "page_idx": 0, "text": raw, "bbox": [200, 815, 600, 860]},
    ]
    with pymupdf.open() as pdf:
        pdf.new_page()
        row = inventory.discover_pdf(pdf, blocks, source_sha256=SHA)[0]
    assert row["caption_evidence"] == [
        {"text": raw, "bbox": [0.2, 0.815, 0.6, 0.86], "page": 1, "glyphs_unverified": True}
    ]
    assert "0.1" not in row["captions"]

def test_vertical_three_panel_caption_uses_real_anchors_without_extending_detail():
    boxes = [[130,100,850,250], [130,281,850,431], [130,459,850,609]]
    blocks = [{"type":"chart", "page_idx":0, "bbox":b} for b in boxes]
    blocks[-1]["chart_caption"] = ["Fig. 8 Phase shifts"]
    blocks += [{"type":"text","bbox":[140,624,845,655],"page_idx":0,"text":"(a) baseline (b) heated (c) cooled"}]
    with pymupdf.open() as pdf:
        pdf.new_page()
        rows = inventory.discover_pdf(pdf, blocks, source_sha256=SHA)
    assert len(rows) == 3 and len({r["id"] for r in rows}) == 3
    for row in rows:
        assert row["context_status"] == "shared_caption_context" and len(row["related_panel_boxes"]) == 3
        assert row["context_bbox"][1] < .10 and row["context_bbox"][3] > .655
        anchored, unlocated = row["context_caption_evidence"]
        assert anchored["bbox"] == [.14,.624,.845,.655] and anchored["page"] == 1
        assert unlocated["bbox"] is None and unlocated["parent_bbox"] == [.13,.459,.85,.609]
        assert row["bbox"] in [[v/1000 for v in b] for b in boxes]


@pytest.mark.parametrize("captions", [
    ([], []),
    ([], ["Figure 4. Bottom frame"]),
    (["Figure 3. Upper measurement"], ["Figure 4. Lower measurement"]),
])
def test_stacked_unrelated_panels_are_not_grouped_by_proximity(captions):
    blocks = [{"type":"chart","page_idx":0,"bbox":[100,y,830,y+130],"chart_caption":caption}
              for y,caption in zip([100,250],captions)]
    with pymupdf.open() as pdf:
        pdf.new_page()
        rows=inventory.discover_pdf(pdf, blocks, source_sha256=SHA)
    assert all("related_panel_boxes" not in r for r in rows)
