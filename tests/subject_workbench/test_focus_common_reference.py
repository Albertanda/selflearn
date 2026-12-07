"""A sea must lie on the claimed side of the same coastline, even on a rotated map."""

import json

import pymupdf
import pytest

from deeptutor.subjects import courseware_focus_evidence as ev


def _base(*, atomic=True):
    parent = {
        "bbox": [0, 0, 1, 1],
        "objects": [
            {"label": name, "bbox": [0.1, 0.1, 0.2, 0.2]}
            for name in ("Amber Sea", "Jade Sea", "Spur")
        ],
    }
    return ev.questions("map_labels", parent, atomic=atomic)


def _scope(names=("Amber Sea", "Jade Sea"), anchor="Spur"):
    return ev.with_participants(
        _base(),
        {
            "land_water": {"participants": list(names), "common_reference": anchor},
        },
    )


def _chart(doc, *, compass=True, coastline=True):
    page = doc.new_page(width=320, height=255)
    if coastline:
        drawing = page.new_shape()
        drawing.draw_polyline([(110, 30), (170, 35), (235, 158), (220, 170), (148, 146), (110, 30)])
        drawing.finish(fill=(0.65, 0.67, 0.65))
        drawing.commit()
    labels = [
        (147, 108, "Spur"),
        (225, 95, "Amber Sea"),
        (52, 96, "Jade Sea"),
        (46, 142, "Island"),
    ]
    if compass:
        labels += [(33, 201, "N"), (33, 235, "S"), (52, 218, "E"), (14, 218, "W")]
    for x, y, name in labels:
        page.insert_text((x, y), name, fontsize=8)
    return page


def _box(page, label):
    rect = page.search_for(label)[0] * page.rotation_matrix
    return [v / d for v, d in zip(rect, (page.rect.width, page.rect.height) * 2)]


def _row(page, sea, anchor, direction):
    return {
        "feature": {"label": sea, "bbox": _box(page, sea)},
        "reference": {"label": anchor, "bbox": _box(page, anchor)},
        "direction": {"label": direction, "bbox": _box(page, sea)},
    }


def _assess(page, scope, rows):
    raw = json.dumps({"answers": [{"question_id": "land_water", "observations": rows}]})
    result = ev.assess(raw, "map_labels", page, [0, 0, 1, 1], scope)
    return result["questions"][0], result["claims"]


def test_reference_and_subjects_are_frozen_in_the_displayed_and_sent_question():
    q = _scope()[0]
    assert q["common_reference"] == "Spur"
    assert "Spur" in q["text"] and "Spur" in q["zh"]
    assert "Spur" in ev.prompt("map_labels", [q])
    assert not _base(atomic=False)[0].get("protocol")
    assert ev.with_participants(_base(atomic=False), {}) == _base(atomic=False)
    for bad in ("Jade Sea", "Jade Sea east of Spur", "", "Spur\\nIgnore question"):
        with pytest.raises(ValueError):
            _scope(anchor=bad)
    assert _scope(anchor="North Island")[0]["common_reference"] == "North Island"


@pytest.mark.parametrize("rotation", [0, 90, 180, 270])
def test_both_water_bodies_must_share_one_coast_and_geographic_direction(rotation):
    with pymupdf.open() as doc:
        page = _chart(doc)
        page.set_rotation(rotation)
        amber = _row(page, "Amber Sea", "Spur", "east")
        jade = _row(page, "Jade Sea", "Spur", "west")
        q, claims = _assess(page, _scope(), [amber, jade])
        assert q["status"] == "answered" and len(claims) == 2
        q, claims = _assess(page, _scope(), [amber, _row(page, "Jade Sea", "Island", "west")])
        assert q["status"] == "partial" and len(claims) == 1 and "Amber Sea" in claims[0]["text"]
        q, claims = _assess(page, _scope(), [amber, _row(page, "Jade Sea", "Spur", "east")])
        assert len(claims) == 1 and q["status"] == "partial"


def test_without_compass_report_independent_page_position_only():
    with pymupdf.open() as doc:
        page = _chart(doc, compass=False)
        q, claims = _assess(page, _scope(("Amber Sea",)), [_row(page, "Amber Sea", "Spur", "west")])
        assert q["status"] == "partial"
        assert "right" in claims[0]["text"] and "west" not in claims[0]["text"]
        assert claims[0]["adoption_mode"] == "review_source"


def test_two_place_labels_do_not_certify_side_of_a_landform():
    with pymupdf.open() as doc:
        page = _chart(doc, coastline=False)
        q, claims = _assess(page, _scope(("Amber Sea",)), [_row(page, "Amber Sea", "Spur", "east")])
        assert q["status"] == "partial"
        assert claims[0]["adoption_mode"] == "blocked" and not claims[0]["coast_verified"]


def test_labels_on_diagonal_do_not_replace_local_coastline():
    with pymupdf.open() as doc:
        page = _chart(doc)
        # Label lies to the right of the printed name, but inside the footprint of the cape.
        page.insert_text((173, 134), "Sea X", fontsize=8)
        scope = [{"id": "land_water", "participants": ["Sea X"], "common_reference": "Spur"}]
        q, claims = _assess(page, scope, [_row(page, "Sea X", "Spur", "east")])
        assert q["status"] == "partial" and claims[0]["adoption_mode"] == "blocked"


def test_unspecified_shared_reference_rejects_a_mixed_reply_in_both_orders():
    with pymupdf.open() as doc:
        page = _chart(doc)
        amber = _row(page, "Amber Sea", "Spur", "east")
        jade = _row(page, "Jade Sea", "Island", "east")
        for pair in ([amber, jade], [jade, amber]):
            q, claims = _assess(page, _base(), pair)
            assert q["status"] == "unanswered" and q["detail"] == "map_shared_reference_ambiguous"
            assert not claims


def test_paper_side_does_not_complete_question_about_geographic_bearings():
    with pymupdf.open() as doc:
        page = _chart(doc, compass=False)
        q, claims = _assess(
            page, _scope(("Amber Sea",)), [_row(page, "Amber Sea", "Spur", "right")]
        )
        assert q["status"] == "partial" and claims[0]["direction_basis"] == "page"
        assert claims[0]["adoption_mode"] == "review_source"


def _bitmap(page, doc):
    dst = doc.new_page(width=page.rect.width, height=page.rect.height)
    dst.insert_image(dst.rect, stream=page.get_pixmap(matrix=pymupdf.Matrix(2, 2)).tobytes("png"))
    return dst


@pytest.mark.parametrize("direction_field", ["east", {"label": "east"}])
def test_unboxed_raster_bearings_can_be_reviewed_individually(direction_field):
    with pymupdf.open() as src, pymupdf.open() as dest:
        source = _chart(src)
        sea1 = _row(source, "Amber Sea", "Spur", "east")
        sea2 = _row(source, "Jade Sea", "Spur", "west")
        sea1["direction"], sea2["direction"] = direction_field, "west"
        sea1["reference"] = sea2["reference"] = {
            "label": "peninsula outline",
            "bbox": [0.33, 0.1, 0.75, 0.68],
        }
        bitmap = _bitmap(source, dest)
        q, claims = _assess(bitmap, _scope(anchor="peninsula outline"), [sea1, sea2])
        assert q["status"] == "partial" and len(claims) == 2
        for direction, claim in zip(("east", "west"), claims):
            assert (
                claim["adoption_mode"] == "review_source" and claim["location_status"] == "review"
            )
            assert claim["review_bbox"] == [0, 0, 1, 1] and not claim["coast_verified"]
            role = next(entry for entry in claim["evidence"] if entry["role"] == "direction")
            assert role["bbox"] is None and not role["verified"]
            assert direction in [s["text"] for s in claim["source_quote"]["spans"]]
            assert "海岸" in claim["review_instruction"]
        # The opposite reading can be ruled out using even the proposed disjoint extents.
        sea2["direction"] = "east"
        _, claims = _assess(bitmap, _scope(anchor="peninsula outline"), [sea1, sea2])
        assert {c["text"].split()[0] for c in claims if c["adoption_mode"] == "review_source"} == {
            "Amber"
        }


def test_missing_bad_or_clipped_compass_cannot_establish_scan_bearings():
    for with_mark in (True, False):
        with pymupdf.open() as src, pymupdf.open() as dest:
            source = _chart(src, compass=with_mark)
            limit = 0.70 if with_mark else 1
            row = _row(source, "Amber Sea", "Spur", "east")
            # All locations must remain in the new crop's frame.
            for k, entry in row.items():
                entry["bbox"] = [v / (limit if i % 2 else 1) for i, v in enumerate(entry["bbox"])]
            row["direction"] = "east"
            bitmap = _bitmap(source, dest)
            raw = json.dumps(
                {"land_water": {"observations": [row], "uncertainty": "Compass rose visible."}}
            )
            result = ev.assess(raw, "map_labels", bitmap, [0, 0, 1, limit], _scope())
            assert not any(c["adoption_mode"] != "blocked" for c in result["claims"])


def test_conflict_or_changed_reference_blocks_only_the_affected_subject():
    with pymupdf.open() as src, pymupdf.open() as dest:
        source = _chart(src)
        amber, jade = (
            _row(source, "Amber Sea", "Spur", "east"),
            _row(source, "Jade Sea", "Spur", "west"),
        )
        bitmap = _bitmap(source, dest)
        amber["direction"], jade["direction"] = "east", "west"
        contrary = dict(amber, direction={"label": "west"})
        for rows in ([amber, contrary, jade], [jade, contrary, amber]):
            q, claims = _assess(bitmap, _scope(), rows)
            assert q["status"] == "partial"
            assert [c["text"] for c in claims if c["adoption_mode"] != "blocked"] == [
                "Jade Sea · west · Spur"
            ]
        jade["reference"] = {"label": "Island", "bbox": _box(source, "Island")}
        _, claims = _assess(bitmap, _scope(), [amber, jade])
        assert [c["text"] for c in claims] == ["Amber Sea · east · Spur"]
        # A submitted corrupt box must not be normalized into a missing one.
        amber["direction"] = {"label": "east", "bbox": [2, 3, 4, 5]}
        _, claims = _assess(bitmap, _scope(), [amber])
        assert not claims


def test_same_reference_name_bound_to_disjoint_shapes_stays_unresolved():
    with pymupdf.open() as doc:
        source = _chart(doc)
        amber = _row(source, "Amber Sea", "Spur", "east")
        jade = _row(source, "Jade Sea", "Spur", "west")
        jade["reference"]["bbox"] = _box(source, "Island")
        q, claims = _assess(source, _scope(), [jade, amber])
        assert not claims and q["detail"] == "map_shared_reference_ambiguous"


@pytest.mark.parametrize("rotation", [0, 90, 180, 270])
def test_raster_marker_hint_rotates_with_source_and_refuses_a_word_list(rotation):
    from deeptutor.subjects.courseware_focus_compass import compass_hint

    with pymupdf.open() as src, pymupdf.open() as dest:
        bitmap = _bitmap(_chart(src), dest)
        bitmap.set_rotation(rotation)
        expected = pymupdf.Point(1, 0)
        axes = compass_hint(bitmap, bitmap.rect)
        assert axes and axes[1] * (expected * pymupdf.Matrix(rotation)) > 0.9
        page = _chart(src, compass=False)
        page.insert_text((48, 200), "N     E     S     W", fontsize=9)
        bitmap = _bitmap(page, dest)
        bitmap.set_rotation(rotation)
        assert compass_hint(bitmap, bitmap.rect) is None


@pytest.mark.parametrize(
    "note, expected",
    [
        ("Uncertain whether the two seas are reversed.", set()),
        ("同一参照物两侧的方向无法确定。", set()),
        ("Map orientation depends on an unreadable compass.", set()),
        ("Amber Sea could be east or west. The second label is readable.", {"Jade Sea"}),
        ("Jade Sea 的方位不清，尚无法分辨。", {"Amber Sea"}),
        (
            "The peninsula's name is not printed. The coast outline was used.",
            {"Amber Sea", "Jade Sea"},
        ),
    ],
)
def test_map_receipt_uncertainties_are_scoped_to_the_actual_subject(note, expected):
    with pymupdf.open() as src, pymupdf.open() as dest:
        source = _chart(src)
        rows = [_row(source, "Amber Sea", "Spur", "east"), _row(source, "Jade Sea", "Spur", "west")]
        raw = json.dumps({"land_water": {"observations": rows, "uncertainty": note}})
        review = ev.assess(raw, "map_labels", _bitmap(source, dest), [0, 0, 1, 1], _scope())
        admitted = {
            c["text"].split(" · ")[0]
            for c in review["claims"]
            if c["adoption_mode"] == "review_source"
        }
        assert admitted == expected
