import hashlib
import io
from zipfile import ZipFile

from PIL import Image
import pytest

from deeptutor.subjects.teaching_figure_native import NS
from deeptutor.subjects.teaching_figure_specialists import chart_cells
from deeptutor.subjects.teaching_figure_tools import run_tool

REL = "http://schemas.openxmlformats.org/package/2006/relationships"


def rels(**kw):
    return (
        '<Relationships xmlns="'
        + REL
        + '">'
        + "".join(f'<Relationship Id="{k}" Target="{v}"/>' for k, v in kw.items())
        + "</Relationships>"
    )


@pytest.fixture
def deck(tmp_path):
    p = tmp_path / "lecture.pptx"
    ns = " ".join(f'xmlns:{k}="{v}"' for k, v in NS.items())
    with ZipFile(p, "w") as z:
        z.writestr(
            "ppt/presentation.xml",
            f'<p:presentation {ns}><p:sldIdLst><p:sldId id="10" r:id="s"/></p:sldIdLst><p:sldSz cx="1000" cy="1000"/></p:presentation>',
        )
        z.writestr("ppt/_rels/presentation.xml.rels", rels(s="slides/slide2.xml"))
        z.writestr(
            "ppt/slides/slide2.xml",
            f"""<p:sld {ns}><p:cSld><p:spTree><p:grpSp>
          <p:grpSpPr><a:xfrm><a:off x="100" y="200"/><a:ext cx="500" cy="400"/><a:chOff x="0" y="0"/><a:chExt cx="100" cy="100"/></a:xfrm></p:grpSpPr>
          <p:sp><p:nvSpPr><p:cNvPr id="8"/></p:nvSpPr><p:spPr><a:xfrm><a:off x="20" y="25"/><a:ext cx="20" cy="50"/></a:xfrm></p:spPr>
          <p:txBody><a:p><a:r><a:t>cm</a:t></a:r><a:r><a:rPr baseline="30000"/><a:t>2</a:t></a:r></a:p></p:txBody></p:sp></p:grpSp>
          <p:sp><p:nvSpPr><p:cNvPr id="9"/></p:nvSpPr></p:sp>
          <p:cxnSp><p:nvCxnSpPr><p:cNvPr id="12"/><p:cNvCxnSpPr><a:stCxn id="8"/><a:endCxn id="9"/></p:cNvCxnSpPr></p:nvCxnSpPr></p:cxnSp>
          <p:graphicFrame><p:nvGraphicFramePr><p:cNvPr id="41"/></p:nvGraphicFramePr><a:graphic><a:graphicData><c:chart r:id="c"/></a:graphicData></a:graphic></p:graphicFrame>
          </p:spTree></p:cSld></p:sld>""",
        )
        z.writestr("ppt/slides/_rels/slide2.xml.rels", rels(c="../charts/chart1.xml"))
        z.writestr(
            "ppt/charts/chart1.xml",
            f"""<c:chartSpace {ns}><c:ser><c:idx val="4"/><c:tx><c:v>Participants</c:v></c:tx>
          <c:cat><c:strLit><c:pt idx="2"><c:v>Group A</c:v></c:pt><c:pt idx="6"><c:v>Group B</c:v></c:pt></c:strLit></c:cat>
          <c:val><c:numLit><c:pt idx="6"><c:v>2</c:v></c:pt><c:pt idx="3"><c:v>24</c:v></c:pt></c:numLit></c:val></c:ser></c:chartSpace>""",
        )
    return p


def test_grouped_bounds_and_superscript(deck):
    (row,) = run_tool("native_shapes", source_path=deck, page=1, bbox=[0.1, 0.2, 0.7, 0.8])[
        "observations"
    ]
    assert row["bbox"] == pytest.approx([0.2, 0.3, 0.3, 0.5])
    assert row["text"] == "cm^{2}" and row["runs"][-1]["baseline"] == 30000
    assert not run_tool("native_shapes", source_path=deck, page=2)["observations"]
    assert not run_tool("native_shapes", source_path=deck, page=1, bbox=[0.5, 0.5, 0.6, 0.6])[
        "observations"
    ]


def test_chart_join_only_shared_native_indices(deck):
    (row,) = run_tool("native_chart", source_path=deck, page=1)["observations"]
    assert (row["category"], row["value"], row["point_index"]) == ("Group B", "2", "6")


def test_geometry_preserves_connector_identity(deck):
    (row,) = run_tool("geometry_relations", source_path=deck, page=1)["observations"]
    assert row["endpoints"] == ["8", "9"] and row["direction"] == "unspecified"


def test_curve_mask_blocks_extrapolated_tail():
    img = Image.new("RGB", (31, 31), "white")
    for x in range(4, 21):
        img.putpixel((x, 12), (180, 12, 42))
    img.putpixel((25, 12), (180, 12, 42))  # same-colour annotation outside intrinsic mask
    buf = io.BytesIO()
    img.save(buf, "PNG")
    data = buf.getvalue()
    ticks = [{"pixel": x, "value": x} for x in [0, 15, 30]]
    calibration = dict(
        pixel_sha256=hashlib.sha256(data).hexdigest(),
        series_rgb=[180, 12, 42],
        x_ticks=ticks,
        y_ticks=ticks,
        series_mask=[[12, 4, 20]],
    )

    def run():
        return run_tool(
            "calibrated_curve",
            source_path="sample.pdf",
            page=1,
            image_bytes=data,
            params={"calibration": calibration, "x_values": [12, 25]},
        )

    (row,) = run()["observations"]
    assert row["x"] == 12 and row["y_interval"] == [11.5, 12.5]
    calibration["pixel_sha256"] = "a" * 64
    assert not run()["observations"]


def test_machine_table_requires_row_column_and_keeps_zero():
    assert chart_cells("x | group A | group B\n0 | 0 | 3")[0]["value"] == "0"
    with pytest.raises(ValueError):
        chart_cells("answer answer follow")
    with pytest.raises(ValueError):
        chart_cells("time | value | value\n1 | 2 | 3")


def test_missing_local_weights_not_ready(tmp_path, monkeypatch):
    monkeypatch.setenv("SELFLEARN_CAPTION_MODEL", str(tmp_path))
    row = run_tool("caption_ocr", source_path="doc.docx", page=None, image_bytes=b"")
    assert row["status"] == "unavailable"


def test_pixel_trace_domain_has_no_unprinted_axis_values(tmp_path):
    import fitz

    doc = fitz.open()
    page = doc.new_page(width=220, height=160)
    frame = fitz.Rect(40, 20, 180, 120)
    page.draw_rect(frame, color=(0, 0, 0))
    for x in (40, 80, 120, 160):
        page.draw_line((x, 120), (x, 117))
    for y in (40, 70, 100):
        page.draw_line((40, y), (43, y))
    page.draw_polyline([(52, 95), (80, 60), (105, 65), (150, 72)])
    path = tmp_path / "plot.pdf"
    doc.save(path)
    (row,) = run_tool("calibrated_curve", source_path=path, page=1, bbox=[0.13, 0.06, 0.88, 0.82])[
        "observations"
    ]
    assert row["basis"] == "continuous_pixel_trace" and "y_interval" not in row
    assert 0.7 < row["support_fraction"][1] < 0.85 and row["requires_review"]


def test_unrelated_docx_chart_cannot_lend_values(tmp_path):
    p = tmp_path / "reference.docx"
    ns = " ".join(f'xmlns:{k}="{v}"' for k, v in NS.items())
    with ZipFile(p, "w") as z:
        z.writestr("word/document.xml", f'<doc {ns}><c:chart r:id="selected"/></doc>')
        z.writestr(
            "word/_rels/document.xml.rels",
            rels(selected="charts/chart1.xml", other="charts/chart2.xml"),
        )
        z.writestr("word/charts/chart2.xml", f"<c:chart {ns}><c:ser/></c:chart>")
    res = run_tool(
        "native_chart", source_path=p, page=None, params={"part": "word/charts/chart2.xml"}
    )
    assert not res["observations"]


def test_molecule_keeps_charge_direction_and_taint_per_bond():
    from deeptutor.subjects.teaching_figure_tools import _molecular_observations

    sample = dict(
        text="two atoms",
        atoms=[dict(id=1, element="N", charge_code=0), dict(id=2, element="C", charge_code=0)],
        bonds=[dict(a=1, b=2, order=2, stereo=1)],
        properties=["M  CHG  1   1   1"],
    )
    summary, bond = _molecular_observations(sample, {"object_id": "s1"}, raster=True)
    assert summary["requires_review"] and bond["requires_review"]
    assert "N(+1)" in bond["text"] and "double bond, up" in bond["text"]


def test_word_table_shares_an_anchor_without_inventing_pages(tmp_path):
    path = tmp_path / "experiment.docx"

    def cell(text):
        return "<w:tc><w:p><w:r><w:t>" + text + "</w:t></w:r></w:p></w:tc>"

    with ZipFile(path, "w") as z:
        z.writestr(
            "word/document.xml",
            f'<w:document xmlns:w="{NS["w"]}"><w:body><w:tbl><w:tr>{cell("Sample")}{cell("Mass (g)")}</w:tr><w:tr>{cell("Control")}{cell("12.4")}</w:tr></w:tbl></w:body></w:document>',
        )
    anchor = {"kind": "word_table", "paragraph": 1, "object": 1}
    result = run_tool("native_shapes", source_path=path, page=None, params={"anchor": anchor})
    cell = result["observations"][-1]
    assert cell["text"] == "Control · Mass (g): 12.4" and cell["row"] == 2 and cell["column"] == 2
    anchor["paragraph"] = 2
    assert not run_tool("native_shapes", source_path=path, page=None, params={"anchor": anchor})[
        "observations"
    ]
