"""Local correction coordinates and verified source glyphs are independent of output layout."""

import pytest

from deeptutor.subjects import courseware_reference
from deeptutor.subjects import courseware_semantics as semantics


def adopt_readings(text, changes):
    options = dict(
        source="source", page=1, slide="slide1", text=text, parser={}, objects=[],
        previews=None, evidence={}, automatic=False,
        differences=[
            dict(code="critical_symbol_difference", transcript_text=text[a:b], quoted_text=replacement,
                 transcript_span={"start": a, "end": b}) for a, b, replacement in changes
        ],
    )
    _, issues = semantics.assess(**options, decisions={})
    return semantics.assess(**options, decisions={i["issue_id"]: "adopt" for i in issues})


def test_neighboring_expansions_and_contractions_use_original_coordinates():
    out, issues = adopt_readings("$a+b+c$", [(1, 2, r"\alpha"), (3, 4, r"\beta"), (5, 6, "C")])
    assert out == r"$\alpha+\beta+C$"
    assert all(i["applied"] and i["status"] == "resolved" for i in issues)
    for item in issues:
        assert out[item["start"]:item["end"]] == item["alternative"]
        assert "$a+b+c$"[slice(*item["source_span"])] == item["reading"]
    out, issues = adopt_readings(r"$\alpha+b$", [(1, 7, "a"), (8, 9, r"\beta")])
    assert out == r"$a+\beta$"
    assert all(i["applied"] for i in issues)


@pytest.mark.parametrize("changes", [[(1, 3, "A"), (2, 4, "B")], [(1, 1, "A"), (1, 1, "B")]])
def test_competing_positions_remain_pending(changes):
    out, issues = adopt_readings("$123$", changes)
    assert out == "$123$" and all(i["status"] == "pending" for i in issues)


def test_reference_glyph_evidence_respects_paint_order(tmp_path, monkeypatch):
    import pymupdf

    asset = tmp_path / "reference.pdf"
    with pymupdf.open() as document:
        for mode in ["covered", "partially covered", "different area", "background", "picture"]:
            page = document.new_page(width=280, height=110)
            if mode == "background":
                page.draw_rect(page.rect, fill=(1, 1, 1))
            page.insert_text((24, 49), "U(t) = f(x)")
            if mode == "covered":
                page.draw_rect(page.rect, fill=(1, 1, 1), color=(1, 1, 1))
            if mode == "partially covered":
                page.draw_rect(pymupdf.Rect(24, 44, 28, 47), fill=(1, 1, 1))
            if mode == "different area":
                page.draw_rect(pymupdf.Rect(150, 70, 200, 80), fill=(1, 1, 1))
            if mode == "picture":
                pix = pymupdf.Pixmap(pymupdf.csRGB, pymupdf.IRect(0, 0, 20, 20), False)
                pix.clear_with(255)
                page.insert_image(page.rect, pixmap=pix, keep_proportion=False)
        document.save(asset)
    with pymupdf.open(asset) as check:
        assert set(check[0].get_pixmap().samples) == {255} and "U(t)" in check[0].get_text()

    ref = {"source_sha256":"source", "pdf_sha256":"pdf", "slide_ids":list("abcde")}
    monkeypatch.setattr(courseware_reference, "bound", lambda *_: (asset, ref))
    state = {"layout_reference":ref, "pages":{
        str(n):{"slide_id":s, "evidence":{"physical_page":n,"pdf_sha256":"pdf"}}
        for n,s in enumerate(ref["slide_ids"], 1)
    }}
    source = {"sha256":"source"}
    picked = semantics.reference_glyphs("s", source, state)
    assert set(picked) == {3,4}
    assert all("U(t)" in page["text"] for page in picked.values())
    monkeypatch.setattr(courseware_reference, "bound", lambda *_: (tmp_path/"missing.pdf", ref))
    assert not semantics.reference_glyphs("s", source, state)
    monkeypatch.setattr(courseware_reference, "bound", lambda *_: None)
    assert not semantics.reference_glyphs("s", source, state)
