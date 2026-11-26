"""The normal draft API may combine a separately bound PDF with a unique PPTX formula."""

import hashlib
from io import BytesIO

import pymupdf
import pytest
from lxml import etree as ET
from pptx import Presentation

from deeptutor.api.routers import courseware
from deeptutor.services.parsing import pptx_formula_objects
from deeptutor.subjects import courseware_drafts as drafts, courseware_reference, courseware_upgrade, material_reader
from tests.subject_workbench.test_smoke import _upload

FORMULA = "T=1+2+a+3+4+5"
VISION = r"$T=1+2+\alpha+3+4+5$"


def deck(has_formula):
    doc = Presentation()
    slide = doc.slides.add_slide(doc.slide_layouts[6])
    para = slide.shapes.add_textbox(1000, 1000, 900000, 90000).text_frame.paragraphs[0]
    para.add_run().text = "Example"
    if has_formula:
        xml = ET.fromstring(f'<m:oMath xmlns:m="http://schemas.openxmlformats.org/officeDocument/2006/math">'
                            f'<m:r><m:t>{FORMULA}</m:t></m:r></m:oMath>')
        para._p.append(xml)
    buf = BytesIO()
    doc.save(buf)
    return buf.getvalue()


@pytest.mark.parametrize("mode", ["native-derived", "parser-empty", "contradicts", "duplicate-location",
                                  "one-source", "covered", "same-reading"])
def test_reference_enters_real_draft_api(wb_client, wb_subject, no_worker, monkeypatch, mode):
    sid = wb_subject.subject_id
    wb_client.app.include_router(courseware.router, prefix="/api/v1/subjects")
    root = f"/api/v1/subjects/{sid}"
    mid = _upload(wb_client, sid, wb_client.get(root).json()["revision"], "signals.pptx",
                  deck(mode != "one-source"), "ppt")["materials"][0]["material_id"]
    rec = material_reader.get_material(sid, mid)[1]
    pptx_formula_objects.write_material_objects(sid, rec)
    drafts.begin(sid, rec, total_pages=1)
    url = root+"/materials/"+mid+"/courseware-draft"

    # Simulate the external parser artifact only. The bound PDF, original OMML,
    # slide identities, OCR receipt, edit and preview endpoints are all real.
    parser_text = "" if mode == "parser-empty" else VISION if mode == "contradicts" else FORMULA
    parser = {1: dict(source_sha256=rec["sha256"], physical_number=1, engine=(
        "mineru" if mode in {"parser-empty", "contradicts", "same-reading"} else "text_only"),
        text=parser_text, artifact_sha256=hashlib.sha256(parser_text.encode()).hexdigest())}
    monkeypatch.setattr(material_reader, "original_parser_pages", lambda *_: parser)
    with pymupdf.open() as pdf:
        pg = pdf.new_page(width=400, height=200)
        pg.insert_text((22, 40), FORMULA)
        if mode == "duplicate-location":
            pg.insert_text((22, 80), FORMULA)
        if mode == "covered":
            pg.draw_rect(pg.rect, fill=(1,1,1), color=(1,1,1))
        data = pdf.tobytes()
    # The upload worker is disabled in this isolated API fixture.
    monkeypatch.setattr(courseware_upgrade, "_busy", lambda *args: False)
    version = wb_client.get(url).json()["revision"]
    courseware_reference.attach(sid, mid, BytesIO(data), version, True)
    ref = drafts._state(sid, mid)["layout_reference"]
    drafts.record_page(sid, mid, source_revision=rec["revision"], source_sha256=rec["sha256"],
                       physical_page=1, slide_id=ref["slide_ids"][0], status="success", text=VISION,
                       evidence={"physical_page":1, "pdf_sha256":ref["pdf_sha256"], "image_sha256":"c"*64})
    got = wb_client.get(url)
    assert got.status_code == 200, got.text
    result = got.json()
    page = result["pages"][0]
    items = page["semantic_issues"]
    if mode in {"native-derived", "parser-empty", "same-reading"}:
        assert page["text"] == "$"+FORMULA+"$"
        chosen = [i for i in items if i["status"] == "auto_corrected"]
        assert len(chosen) == 1
        assert [e["source"] for e in chosen[0]["evidence"]] == ["版式参考文字层", "原生公式对象"]
        assert len({e["sha256"] for e in chosen[0]["evidence"]}) == 2
        selected = next(k for k,v in page["candidates"].items() if v["method"] == "page_ocr")
        saved = wb_client.patch(url+"/pages/1", json={"expected_revision":result["revision"],"candidate_id":selected})
        assert saved.status_code == 200, saved.text
        assert wb_client.get(url).json()["pages"][0]["text"] == VISION
    else:
        assert page["text"] == VISION
        assert not any(i["status"] == "auto_corrected" for i in items)
        if mode == "contradicts":
            assert any(i.get("conflicting_artifact") and i["status"] == "pending" for i in items)
