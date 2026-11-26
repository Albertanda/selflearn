"""FR-02: PPTX OMML/OLE object inventory and local decoder dispatch."""

from __future__ import annotations

import io
from pathlib import Path
import zipfile

import pytest

from deeptutor.services.parsing import pptx_formula_objects

FIX = Path(__file__).resolve().parents[2] / "fixtures" / "fr02"


def _slide(extra: str = "") -> bytes:
    return f'''<?xml version="1.0" encoding="UTF-8"?>
<p:sld xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main"
 xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main"
 xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"
 xmlns:m="http://schemas.openxmlformats.org/officeDocument/2006/math">
 <p:cSld><p:spTree>
  <p:sp><p:txBody><a:p><a:r><a:t>normal paragraph</a:t></a:r></a:p></p:txBody></p:sp>
  {extra}
 </p:spTree></p:cSld>
</p:sld>'''.encode()


def _pptx(tmp_path: Path, *, v3: bool = False) -> Path:
    math = '''<p:sp><p:txBody><a:p><m:oMath><m:f><m:num><m:r><m:t>1</m:t></m:r></m:num><m:den><m:r><m:t>2</m:t></m:r></m:den></m:f></m:oMath></a:p></p:txBody></p:sp>'''
    ole = '<p:graphicFrame><a:graphic><a:graphicData><p:oleObj r:id="rId2"/></a:graphicData></a:graphic></p:graphicFrame>'
    payload = (FIX / ("mtef_v3.ole" if v3 else "mtef_v5.ole")).read_bytes()
    path = tmp_path / "formula.pptx"
    with zipfile.ZipFile(path, "w") as zf:
        zf.writestr("ppt/presentation.xml", '''<?xml version="1.0"?><p:presentation xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main" xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"><p:sldIdLst><p:sldId id="1" r:id="rId1"/><p:sldId id="2" r:id="rId2"/><p:sldId id="3" r:id="rId3"/></p:sldIdLst></p:presentation>''')
        zf.writestr("ppt/_rels/presentation.xml.rels", '''<?xml version="1.0"?><Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships"><Relationship Id="rId1" Target="slides/slide9.xml"/><Relationship Id="rId2" Target="slides/slide10.xml"/><Relationship Id="rId3" Target="slides/slide11.xml"/></Relationships>''')
        zf.writestr("ppt/slides/slide9.xml", _slide(math + ole))
        zf.writestr("ppt/slides/slide10.xml", _slide(ole))
        zf.writestr("ppt/slides/slide11.xml", _slide())
        zf.writestr("ppt/slides/_rels/slide9.xml.rels", '''<?xml version="1.0"?><Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships"><Relationship Id="rId2" Target="../embeddings/formula.bin"/></Relationships>''')
        zf.writestr("ppt/slides/_rels/slide10.xml.rels", '''<?xml version="1.0"?><Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships"><Relationship Id="rId2" Target="../embeddings/formula.bin"/></Relationships>''')
        zf.writestr("ppt/embeddings/formula.bin", payload)
    return path


def test_omml_and_mtef5_count_each_occurrence_once(tmp_path):
    result = pptx_formula_objects.collect_pptx_objects(_pptx(tmp_path))
    assert result["counts"]["expected"] == 3
    assert result["counts"]["resolved"] == 3
    assert [row["slide"] for row in result["objects"]] == [1, 1, 2]
    omml = next(row for row in result["objects"] if row["kind"] == "omml")
    assert "frac" in omml["render_text"] and omml["status"] == "verified"
    v5 = [row for row in result["objects"] if row["kind"] == "ole_formula"]
    assert len(v5) == 2
    assert all(row["mtef_version"] == 5 and row["status"] == "verified" for row in v5)
    # Same payload in two places has two distinct occurrence ids.
    assert v5[0]["occurrence_id"] != v5[1]["occurrence_id"]
    assert all("frac" in row["render_text"] for row in v5)
    assert result["slides"][2]["expected"] == 0
    assert not any(row["slide"] == 3 for row in result["objects"])


def test_mtef3_binary_fixture_decodes_and_bad_ole_is_not_formula(tmp_path):
    result = pptx_formula_objects.collect_pptx_objects(_pptx(tmp_path, v3=True))
    three = next(row for row in result["objects"] if row["kind"] == "ole_formula")
    assert three["mtef_version"] == 3
    assert three["status"] == "verified"
    assert three["decoder_version"].startswith("document-equation-migration")
    # A non-OLE embedding must be diagnosed, not counted as a formula.
    path = _pptx(tmp_path)
    with zipfile.ZipFile(path, "a") as zf:
        zf.writestr("ppt/embeddings/formula.bin", b"not an OLE")
    result = pptx_formula_objects.collect_pptx_objects(path)
    assert any(row.get("status") == "failed" for row in result["objects"])


def test_text_page_with_embedded_formula_is_not_reported_recognized(tmp_path):
    from deeptutor.services.parsing import recognition_quality

    path = _pptx(tmp_path)
    report = recognition_quality.analyze_document(path, [{"text": "normal paragraph", "slide": 1}])
    codes = {row.get("code") for row in report.get("issues") or []}
    assert "formula_object_missing" in codes or "formula_object_unresolved" in codes
    slide_one = next(row for row in report["coverage"]["units"] if row.get("slide") == 1)
    assert slide_one["state"] in {"needs_review", "unprocessed"}


def _placements(tmp_path):
    from PIL import Image
    image = io.BytesIO()
    Image.new("RGB", (19, 13), "blue").save(image, format="PNG")
    path = _pptx(tmp_path)
    with zipfile.ZipFile(path) as z:
        members = {i.filename: z.read(i) for i in z.infolist()}
    frame = '''<p:graphicFrame><mc:AlternateContent xmlns:mc="http://schemas.openxmlformats.org/markup-compatibility/2006"><mc:Choice><p:oleObj r:id="rId2"/></mc:Choice><mc:Fallback><p:oleObj r:id="rId2"><p:pic><a:blip r:embed="rId3"/></p:pic></p:oleObj></mc:Fallback></mc:AlternateContent></p:graphicFrame>'''
    members["ppt/slides/slide9.xml"] = _slide(frame + "<p:grpSp>" + frame + "</p:grpSp>")
    rels = "ppt/slides/_rels/slide9.xml.rels"
    members[rels] = members[rels].replace(b"</Relationships>", b'<Relationship Id="rId3" Target="../media/preview.png"/></Relationships>')
    members["ppt/media/preview.png"] = image.getvalue()
    with zipfile.ZipFile(path, "w") as z:
        for name, data in members.items():
            z.writestr(name, data)
    return path


def test_alternate_preview_and_same_relationship_placements(tmp_path):
    from PIL import Image
    path = _placements(tmp_path)
    catalog = pptx_formula_objects.collect_pptx_objects(path)
    rows = catalog["objects"][:2]
    assert catalog["slides"][0]["expected"] == 2
    assert len({o["occurrence_id"] for o in rows}) == 2
    assert rows[0]["payload_digest"] == rows[1]["payload_digest"]
    assert [o["order"] for o in rows] == [1, 2]
    assert rows[1]["bbox"] is None and "grpSp" in rows[1]["shape_path"]
    for o in rows:
        assert o["preview_ref"] == "ppt/media/preview.png"
        img = pptx_formula_objects.preview_png(path, {"sha256": catalog["source_sha256"]}, o)
        assert Image.open(io.BytesIO(img)).getpixel((0, 0)) == (0, 0, 255, 255)
    align = pptx_formula_objects.align_slide
    block = {"block_id": "b1", "text": "A $"+rows[0]["render_text"]+"$ then B"}
    assert [o["alignment"] for o in align(rows, [block])] == ["ambiguous"] * 2
    assert align(rows[:1], [block])[0]["source_block_ids"] == ["b1"]
    assert align([{**rows[0], "render_text": "x"}], [{"text": "example $xy$"}])[0]["alignment"] == "missing"


def test_unknown_zero_tail_truncation_partial_and_unknown_version(tmp_path):
    import olefile
    path = tmp_path / "equation.ole"
    path.write_bytes((FIX / "mtef_v3.ole").read_bytes())
    with olefile.OleFileIO(str(path), write_mode=True) as ole:
        data = bytearray(ole.openstream("Equation Native").read())
        data[:28] = bytes(28)
        ole.write_stream("Equation Native", bytes(data))
    row = pptx_formula_objects._decode_ole(path.read_bytes())
    assert (row["status"], row["reason"]) == ("partial", "mtef_unconsumed")
    with olefile.OleFileIO(str(path), write_mode=True) as ole:
        data[28] = 7
        ole.write_stream("Equation Native", bytes(data))
    assert pptx_formula_objects._decode_ole(path.read_bytes())["reason"] == "mtef_version_unknown"
    with olefile.OleFileIO(str(path), write_mode=True) as ole:
        data[:2] = (28).to_bytes(2, "little")
        data[8:12] = (999).to_bytes(4, "little")
        ole.write_stream("Equation Native", bytes(data))
    assert pptx_formula_objects._decode_ole(path.read_bytes())["reason"] == "mtef_truncated"


@pytest.mark.parametrize(("body", "latex", "complete"), [
    ("<mroot><mi>α</mi><mn>3</mn></mroot>", r"\sqrt[3]{α}", True),
    ("<msub><mi>H</mi><mn>2</mn></msub><mi>O</mi>", "{H}_{2}O", True),
    ("<munderover><mo>∑</mo><mi>k</mi><mi>n</mi></munderover>", r"\overset{n}{\underset{k}{∑}}", True),
    ('<mfenced open="[" close="]"><mtable><mtr><mtd><mi>a</mi></mtd><mtd><mi>b</mi></mtd></mtr><mtr><mtd><mi>c</mi></mtd><mtd><mi>d</mi></mtd></mtr></mtable></mfenced>',
     r"[\begin{matrix}a & b \\ c & d\end{matrix}]", True),
    ("<mfrac><mi>x</mi></mfrac>", "⟦x⟧", False),
    ("<menclose><mi>x</mi></menclose>", "⟦x⟧", False),
])
def test_display_structure(body, latex, complete):
    assert pptx_formula_objects._mathml_to_text("<math>" + body + "</math>") == (latex, complete)


def test_omml_literal_backslash_and_wide_fences():
    from xml.etree import ElementTree as ET

    from deeptutor.services.parsing.office_math import render_omml
    xml = r'<oMath><d><dPr><begChr val="（"/><endChr val="）"/></dPr><e><r><t>A\B</t></r></e></d></oMath>'
    rendered = render_omml(ET.fromstring(xml))
    assert rendered.complete and rendered.text == r"\left(A\backslash{}B\right)"



def test_math_alphabet_preserves_variant_phi_and_literal_control_characters():
    from deeptutor.services.parsing.office_math import math_token_text
    assert math_token_text("𝜙𝜑") == r"\mathit{ϕ}\mathit{φ}"
    assert math_token_text("𝓕") == r"\boldsymbol{\mathcal{F}}"
    assert math_token_text("~^") == r'{\char"7E}{\char"5E}'



def test_unavailable_relationship_and_limit_are_not_zero_success(tmp_path, monkeypatch):
    path = _placements(tmp_path)
    with zipfile.ZipFile(path) as z:
        members = {i.filename: z.read(i) for i in z.infolist()}
    rel = "ppt/slides/_rels/slide9.xml.rels"
    members[rel] = members[rel].replace(b'Target="../embeddings/formula.bin"',
                                       b'TargetMode="External" Target="https://invalid.local/formula.bin"')
    with zipfile.ZipFile(path, "w") as z:
        for name, data in members.items():
            z.writestr(name, data)
    monkeypatch.setattr(pptx_formula_objects, "MAX_OBJECTS", 1)
    catalog = pptx_formula_objects.collect_pptx_objects(path)
    assert len(catalog["objects"]) == 1
    assert catalog["objects"][0]["reason"] == "ole_relation_missing"
    assert catalog["slides"][0]["inventory_complete"] is False
    assert catalog["slides"][1]["inventory_complete"] is False
    assert catalog["slides"][2]["inventory_complete"] is True

def test_embedded_preview_safely_declines_oversized_pixels(tmp_path, monkeypatch):
    from PIL import Image
    path = _placements(tmp_path)
    catalog = pptx_formula_objects.collect_pptx_objects(path)
    monkeypatch.setattr(Image, "MAX_IMAGE_PIXELS", 10)
    assert pptx_formula_objects.preview_png(path, {"sha256": catalog["source_sha256"]}, catalog["objects"][0]) is None
