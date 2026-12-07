from deeptutor.subjects import courseware_body_evidence as body
from deeptutor.subjects import courseware_publication as publication
from deeptutor.subjects import courseware_semantics as semantics

SOURCE = "1" * 64
CROP = "2" * 64
PAGE = "3" * 64
BOX = [0.0, 0.0, 1.0, 1.0]
LABELS = "Northgate\nOld Dock\nRivercrest\nHilltop\nEastbank\nLong Bay"


def figure(kind="map", **kw):
    return dict(kind=kind, page=2, source_sha256=SOURCE, image_sha256=CROP, bbox=BOX, **kw)


def check(text, figures, original=None):
    return body.check(
        text=text,
        source=SOURCE,
        page=2,
        slide=None,
        evidence={"image_sha256": PAGE},
        figures=figures,
        original=original or {},
        candidate_id="raw-id",
    )


def apply(text, checks, *, automatic=True, decisions=None):
    return semantics.assess(
        source=SOURCE,
        page=2,
        slide=None,
        text=text,
        parser={},
        differences=[],
        objects=[],
        previews=None,
        evidence={},
        decisions=decisions or {},
        automatic=automatic,
        support_issues=checks,
    )


def test_labels_quarantine_only_in_map_list_and_keep_original():
    f = figure(objects=[dict(label="Northgate", bbox=BOX)])
    text = "Map of the valley.\n\n" + LABELS + "\n\nCheck the coast on the original."
    issues = check(text, [f], {"lines": [(BOX, "Eastbank")]})
    result, audit = apply(text, issues)
    assert "Northgate" in result and "Eastbank" in result and "Check the coast" in result
    assert not any(label in result for label in ("Old Dock", "Hilltop", "Long Bay"))
    assert len(audit) == 2
    assert all(i["status"] == "pending" and i["withheld"] for i in audit)
    for x in audit:
        a, b = x["source_span"]
        assert text[a:b] == x["reading"]
    assert not check(text, [dict(f, source_sha256="x" * 64)])
    assert not check(text, [dict(f, page=3)])
    # Same pixels returned again do not localize these names independently.
    assert not check(text, [dict(f, image_sha256=PAGE)])
    first = audit[0]["issue_id"]
    approved, kept = apply(
        text, check(text, [f], {"lines": [(BOX, "Eastbank")]}), decisions={first: "keep"}
    )
    assert "Old Dock" in approved and "Long Bay" not in approved
    assert next(i for i in kept if i["issue_id"] == first)["status"] == "resolved"


def test_real_long_names_lists_fences_prose_and_unrelated_images_are_retained():
    original = {"lines": [(BOX, s) for s in LABELS.splitlines()]}
    map_fig = figure(objects=[dict(label="Northgate", bbox=BOX)])
    assert not check(LABELS, [map_fig], original)
    assert not check("\x60\x60\x60text\n" + LABELS + "\n\x60\x60\x60", [map_fig])
    assert not check("    Alpha\n    Beta\n    Gamma\n    Delta", [map_fig])
    assert not check(
        "“North Gate\nSouth Dock\nWest Bank”\n\n$y=x^2$\n\nNo date can be identified from this scan.",
        [map_fig],
    )
    assert not check(
        "Page heading\n\n" + LABELS, [figure(kind="photo", objects=map_fig["objects"])]
    )
    assert not check("Even when scanned this paragraph stands on the original page.", [])


def test_ticks_use_two_independent_paths_and_a_unique_contiguous_run():
    coords = [[x, 0.4, x + 0.06, 0.45] for x in (0.1, 0.2, 0.3, 0.4)]
    ticks = list(zip(coords, ("1.25", "1.65", "2.00", "2.25")))
    original = {"support_lines": ticks, "numeric_layout": ticks}
    chart = figure("chart", values=[dict(value="1.25", bbox=coords[0])])
    raw = "Here .25 is correct in prose.\n.25\n1.65\n2.00\n2.25"
    items = check(raw, [chart], original)
    fixed, issues = apply(raw, items)
    assert fixed == raw.replace("\n.25\n", "\n1.25\n")
    assert (
        len(issues) == 1
        and issues[0]["status"] == "auto_corrected"
        and len(issues[0]["evidence"]) == 2
    )
    assert not check(raw + "\n" + raw, [chart], original)
    assert not check(raw, [chart], dict(original, support_lines=ticks[1:]))
    _, one = apply(
        raw, check(raw, [dict(chart, values=[dict(value="0.25", bbox=coords[0])])], original)
    )
    assert one[0]["status"] == "pending"
    assert not check("\x60\x60\x60\n" + raw + "\n\x60\x60\x60", [chart], original)
    # An untrusted original label still occupies its physical slot. Never shift
    # all subsequent labels left just because that glyph is occluded.
    partial = dict(original, support_lines=[ticks[0], *ticks[2:]])
    assert apply(raw, check(raw, [chart], partial))[0] == fixed


def test_partial_publication_does_not_index_unlocated_explicit_raw_labels():
    f = figure(objects=[dict(label="Northgate", bbox=BOX)])
    for auto in (False, True):
        selected, issues = apply(LABELS, check(LABELS, [f]), automatic=auto)
        page = dict(text=selected, page=2, semantic_issues=issues, issues=["unlocated_labels"])
        ids = {}
        parts = publication.page_parts(page, "maps.pdf", block_ids=ids)
        assert any("Northgate" in s for s, _ in parts)
        assert any(guard and "第 2 页" in s for s, guard in parts)
        assert all("Eastbank" not in s and "Long Bay" not in s for s, _ in parts)
        assert ids[issues[0]["issue_id"]]


def test_occluded_text_remains_unusable_and_visible_nearby_line_is_admitted():
    import pymupdf

    with pymupdf.open() as doc:
        pg = doc.new_page(width=240, height=180)
        pg.insert_text((20, 25), "COVERED")
        pg.draw_rect((10, 8, 110, 35), color=None, fill=(1, 1, 1))
        pg.insert_text((20, 90), "VISIBLE")
        pg.insert_text((20, 120), "HIDDEN", render_mode=3)
        check_line = body.visible_pdf_line(pg)
        statuses = {}
        for b in pg.get_text("rawdict")["blocks"]:
            for line in b.get("lines", []):
                txt = "".join(c["c"] for s in line["spans"] for c in s["chars"]).strip()
                statuses[txt] = check_line(line)
        assert statuses == {"COVERED": False, "VISIBLE": True, "HIDDEN": False}

def test_cited_author_requires_unique_original_and_preserves_both_readings():
    native = "参考资料：《统计图解》林予安，杨明等著"
    ocr = "《统计图解》 林子安，杨明等著"
    lines = {"lines": [(BOX, native)]}
    text, issues = apply(ocr, check(ocr, [], lines))
    assert "〔署名待核：林子安 / 林予安〕" in text
    issue = issues[0]
    assert issue["status"] == "pending" and issue["evidence"][0]["quote"] in native
    assert not issue.get("applied") and issue["bbox"] == BOX
    assert apply(ocr, check(ocr, [], lines), decisions={issue["issue_id"]: "adopt"})[0] == ocr.replace("林子安","林予安")
    assert apply(ocr, check(ocr, [], lines), decisions={issue["issue_id"]: "keep"})[0] == ocr
    assert apply(ocr, check(ocr, [], lines), automatic=False)[0] == ocr
    assert not check(ocr, [], {"lines": [(BOX, native), (BOX, native)]})
    assert not check(ocr + "\n" + ocr, [], lines)
    assert not check(ocr, [], {"lines": [(BOX, native.replace("统计图解", "地图图解"))]})
