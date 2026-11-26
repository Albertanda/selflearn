"""Source geometry governs where formulae may appear in a repaired draft."""

from deeptutor.subjects import courseware_layout as layout


def box(name, xy, kind="formula"):
    return layout.region(kind, name, xy, [name])


def test_columns_preceded_by_shared_problem_and_duplicate_objects():
    header = box("problem", [0.15, 0.03, 0.85, 0.18], "text")
    left1 = box("L1", [0.10, 0.23, 0.42, 0.31])
    left2 = box("L2", [0.10, 0.52, 0.40, 0.62])
    right1 = box("R1", [0.58, 0.26, 0.90, 0.34])
    right2 = box("R2", [0.60, 0.56, 0.88, 0.66])
    left2["text"] = right1["text"] = "x^2"
    items = [right1, right2, left2, header, left1]
    got = layout.order_regions(items, [(0.50, 0.21, 0.85)])
    assert got == [header, left1, left2, right1, right2]
    assert layout.body(got).count("x^2") == 2
    assert layout.order_regions(items[0:3] + [left1], [])[0]["reason"] == "column_order_unverified"


def test_overlapping_regions_keep_evidence_and_never_index_a_placeholder():
    heading = box("Conditions", [0.1, 0.05, 0.7, 0.18], "text")
    formula = box("f", [0.2, 0.4, 0.65, 0.55])
    picture = box("?", [0.3, 0.42, 0.58, 0.59], "image")
    got = layout.order_regions([picture, formula, heading], [])
    assert got[0] == heading
    r = got[1]
    assert r["kind"] == "image" and set(r["occurrence_ids"]) == {"f", "?"}
    assert r["bbox"] == [0.2, 0.4, 0.65, 0.59]
    assert layout.body(got) == "Conditions"


def test_missing_geometry_and_cross_column_object_keep_whole_area_for_review():
    a = box("a", [0.01, 0.1, 0.5, 0.3])
    b = box("b", None)
    assert layout.order_regions([a, b], [])[0]["bbox"] is None
    assert (
        layout.order_regions([a, box("wide", [0.2, 0.52, 0.8, 0.7])], [(0.5, 0.2, 0.9)])[0]["kind"]
        == "image"
    )


def test_short_ocr_can_be_supplemented_only_when_original_labels_match():
    pieces = [box("Case 2", [0.1, 0.1, 0.4, 0.2], "text"), box("a^2", [0.2, 0.3, 0.6, 0.5])]
    assert layout.matches_labels("Case   2", pieces)
    for value in ("Case 1", "Case 2:", "a^2", "Case 2 a"):
        assert not layout.matches_labels(value, pieces)
    assert not layout.matches_labels("Case 2", pieces[:1])


def test_empty_transparent_shape_is_invisible_but_drawn_ruler_has_pixels():
    from io import BytesIO
    from zipfile import ZipFile

    ns = layout.pptx._NS

    def shape(preset, fill, line, x, y, w, h):
        return (
            f'<p:sp><p:spPr><a:xfrm><a:off x="{x}" y="{y}"/>'
            f'<a:ext cx="{w}" cy="{h}"/></a:xfrm><a:prstGeom prst="{preset}"/>'
            f'{fill}<a:ln w="1">{line}</a:ln></p:spPr></p:sp>'
        )

    # The invisible placeholder overlaps a real formula. Only painted elements
    # should be allowed to interrupt its reading order.
    xml = (
        f'<p:sld xmlns:p="{ns["p"]}" xmlns:a="{ns["a"]}"><p:cSld><p:spTree>'
        + shape("rect", "<a:noFill/>", "<a:noFill/>", 10, 10, 30, 10)
        + shape("line", "<a:noFill/>", "<a:solidFill/>", 0, 30, 70, 0)
        + "</p:spTree></p:cSld></p:sld>"
    )
    obj = {
        "status": "verified",
        "render_text": "x",
        "bbox": [0.1, 0.1, 0.4, 0.2],
        "occurrence_id": "first",
    }
    with ZipFile(BytesIO(), "w") as archive:
        archive.writestr("slide.xml", xml)
        rows = layout._slide(archive, "slide.xml", (100, 100), [obj])
    assert [row["kind"] for row in rows] == ["formula", "image"]
    assert rows[1]["reason"] == "source_line" and rows[1]["bbox"] == [0.0, 0.295, 0.7, 0.305]
    assert layout.body(rows) == "$$\nx\n$$"
