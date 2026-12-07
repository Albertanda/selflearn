"""Atomic evidence regressions for scoped figure readings. No external models."""

import json

import pymupdf

from deeptutor.subjects import courseware_focus_evidence as evidence


def _row(question, roles):
    return {"answers": [{"question_id": question, "observations": [roles]}]}


def _label(page, text):
    rect = page.search_for(text)[0] * page.rotation_matrix
    return {
        "label": text,
        "bbox": [v / d for v, d in zip(rect, (page.rect.width, page.rect.height) * 2)],
    }


def test_native_compass_can_point_right_and_turns_with_page():
    with pymupdf.open() as doc:
        page = doc.new_page(width=300, height=300)
        for x, y, word in [
            (150, 70, "Alpha"),
            (40, 70, "Beta"),
            (65, 230, "N"),
            (25, 230, "S"),
            (45, 250, "E"),
            (45, 210, "W"),
        ]:
            page.insert_text((x, y), word, fontsize=9)
        for rotation in [0, 90, 180, 270]:
            page.set_rotation(rotation)
            roles = {
                "feature": _label(page, "Alpha"),
                "reference": _label(page, "Beta"),
                "direction": {"label": "north", "bbox": [0, 0, 1, 1]},
            }

            def read():
                return evidence.assess(
                    json.dumps(_row("land_land", roles)),
                    "map_labels",
                    page,
                    [0, 0, 1, 1],
                    evidence.questions("map_labels"),
                )["claims"]

            rows = read()
            assert len(rows) == 1 and "north" in rows[0]["text"]
            roles["direction"]["label"] = "south"
            assert not read()


def test_an_orientation_label_alone_cannot_invert_a_map_relation():
    with pymupdf.open() as doc:
        page = doc.new_page(width=200, height=200)
        page.insert_text((80, 30), "Aster")
        page.insert_text((80, 100), "Beryl")
        roles = {
            "feature": _label(page, "Aster"),
            "reference": _label(page, "Beryl"),
            "direction": {"label": "south", "bbox": [0, 0, 0.1, 0.1]},
            "orientation": {"label": "south at top", "bbox": [0, 0, 0.1, 0.1]},
        }

        def assess():
            return evidence.assess(
                json.dumps(_row("land_land", roles)),
                "map_labels",
                page,
                [0, 0, 1, 1],
                evidence.questions("map_labels"),
            )["claims"]

        assert not assess()
        roles["direction"]["label"] = "north"
        (claim,) = assess()
        assert "above" in claim["text"] and "若方向标" in claim["text"]
        assert claim["adoption_mode"] == "review_source" and claim["evidence_scope"] == "crop"
        roles["feature"]["label"] = "Absent"
        assert not assess()


def test_wrong_curve_names_do_not_activate_overlapping_box_recovery():
    with pymupdf.open() as doc:
        page = doc.new_page(width=300, height=100)
        page.insert_text((25, 30), "Alpha")
        page.insert_text((135, 30), "Beta")
        roles = {
            "panel": {"label": "Chart", "bbox": [0, 0, 1, 1]},
            "peaks": [
                {"label": "Alpha", "bbox": [0.1, 0.35, 0.6, 0.85]},
                {"label": "Beta", "bbox": [0.5, 0.35, 1, 0.85]},
            ],
        }
        result = evidence.assess(
            json.dumps(_row("peak_order", roles)),
            "series_order",
            page,
            [0, 0, 1, 1],
            evidence.questions("series_order"),
        )
        assert not result["claims"]


def test_missing_part_of_photo_comparison_and_inference_remain_outside_claim():
    qs = evidence.questions(
        "image_comparison",
        {
            "objects": [
                {"label": "left", "bbox": [0, 0, 0.45, 1]},
                {"label": "right", "bbox": [0.55, 0, 1, 1]},
            ]
        },
    )

    def read(second):
        roles = {
            "before_shape": {"label": "deposited sand", "bbox": [0.1, 0.2, 0.3, 0.7]},
            "after_shape": {"label": second, "bbox": [0.6, 0.2, 0.9, 0.8]},
        }
        return evidence.assess(
            json.dumps(_row("visible_change", roles)), "image_comparison", None, [0, 0, 1, 1], qs
        )

    result = read("expanded sediment fan with lobed seaward edge")
    (claim,) = result["claims"]
    assert claim["text"] == "图② lobed seaward edge" and "sediment" not in str(claim["evidence"])
    assert claim["review_bbox"] == qs[1]["source_panels"][1]
    assert result["questions"][1]["status"] == "partial"
    assert not read("no lobed seaward edge")["claims"]


def test_interval_cannot_identify_only_a_slice_of_a_longer_colour_run():
    with pymupdf.open() as doc:
        page = doc.new_page(width=200, height=100)
        page.insert_text((5, 50), "Gauge", fontsize=8)
        for x, n in [(60, "10"), (80, "20"), (100, "30"), (120, "40")]:
            page.insert_text((x - 4, 25), n, fontsize=8)
        for x in [60, 80, 100]:
            page.draw_rect((x, 35, x + 20, 55), color=None, fill=(0.3, 0.3, 0.3))
        page.insert_text((145, 86), "On", fontsize=8)
        page.draw_rect((126, 78, 136, 88), color=None, fill=(0.3, 0.3, 0.3))
        roles = {
            "row": _label(page, "Gauge"),
            "swatch": {"label": "On", "bbox": [0.61, 0.74, 0.85, 0.91]},
            "start": {"label": "10", "bbox": [0.28, 0.35, 0.31, 0.55]},
            "end": {"label": "30", "bbox": [0.49, 0.35, 0.51, 0.55]},
        }
        raw = json.dumps(_row("row_interval", roles))
        (row,) = evidence.assess(
            raw, "cell_grid", page, [0, 0, 1, 1], evidence.questions("cell_grid")
        )["claims"]
        assert row["adoption_mode"] == "blocked"


def test_curve_order_does_not_copy_unsourced_plateau_explanation_from_panel_label():
    question = {
        **evidence.questions("series_order")[0],
        "participants": ["X", "Y", "Z"],
        "source_panel": [0, 0, 1, 0.6],
    }
    peaks = [
        {"label": name, "bbox": [x, 0.1, x + 0.04, 0.2]}
        for name, x in zip(["X", "Y", "Z"], [0.2, 0.4, 0.6])
    ]
    roles = {
        "panel": {
            "label": "Top panel: both rise and fall during the red plateau",
            "bbox": [0, 0, 1, 0.6],
        },
        "peaks": peaks,
    }
    (claim,) = evidence.assess(
        json.dumps(_row("peak_order", roles)), "series_order", None, [0, 0, 1, 1], [question]
    )["claims"]
    quote = claim.pop("source_quote")
    assert "plateau" in quote["context"]
    assert "plateau" not in str(quote["spans"])
    assert {s["text"] for s in quote["spans"]} == {"X","Y","Z"}
    assert claim["text"] == "子图 · X → Y → Z" and "plateau" not in str(claim)


def test_correct_dates_do_not_carry_unprinted_caption_explanation():
    rows = {
        "before": {"label": "2012", "bbox": [0, 0, 0.3, 0.1]},
        "after": {"label": "2024 because of erosion", "bbox": [0.5, 0, 0.8, 0.1]},
    }
    result = evidence.assess(
        json.dumps(_row("panel_dates", rows)),
        "image_comparison",
        None,
        [0, 0, 1, 1],
        evidence.questions("image_comparison"),
    )
    assert not result["claims"]


def test_duplicate_panel_observations_keep_directions_as_unpaired_diagnostics():
    q = evidence.questions("image_comparison")
    responses = [
        {"before": {"label": s, "bbox": [0.1, 0.3, 0.2, 0.4], "other": "extra explanation"}}
        for s in ["1990", "2001"]
    ]
    result = evidence.assess(
        json.dumps({"answers": [{"question_id": "panel_dates", "observations": responses}]}),
        "image_comparison",
        None,
        [0, 0, 1, 1],
        q,
    )
    assert not result["claims"]
    assert result["questions"][0]["unbound_observations"] == [
        {"label": s, "bbox": [0.1, 0.3, 0.2, 0.4], "role": "before"} for s in ["1990", "2001"]
    ]
    assert "extra explanation" not in str(result)


def test_plausible_year_contradicted_by_printed_panel_caption_is_not_adoptable():
    with pymupdf.open() as doc:
        page = doc.new_page(width=200, height=100)
        for x, year in [(15, "1990"), (140, "2004")]:
            page.insert_text((x, 80), year, fontsize=10)
        q = evidence.questions(
            "image_comparison",
            {
                "objects": [
                    {"label": "left", "bbox": [0, 0, 0.45, 0.8]},
                    {"label": "right", "bbox": [0.55, 0, 1, 0.8]},
                ]
            },
        )
        roles = {"before": _label(page, "1990"), "after": {**_label(page, "2004"), "label": "2008"}}
        result = evidence.assess(
            json.dumps(_row("panel_dates", roles)), "image_comparison", page, [0, 0, 1, 1], q
        )
        assert not result["claims"]
