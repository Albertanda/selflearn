import pymupdf

from deeptutor.subjects import courseware_figure_semantics as sem
from deeptutor.subjects import courseware_figures as figs
from deeptutor.subjects import courseware_publication as pub
from tests.subject_workbench.test_courseware_figure_semantics import BOX, chart, validated


def test_missing_condition_qualifies_its_own_text_and_blocks():
    page = {
        "page": 7,
        "text": "Unrelated history.\n\nApply the equation.",
        "coverage_regions": [
            {
                "region_id": "r",
                "kind": "condition",
                "context": "Apply the equation.",
                "expected": "only if positive",
                "bbox": BOX,
                "source": "original",
                "reason": "missing_required_region",
            }
        ],
    }
    blocks = {}
    rows = pub.page_parts(page, "notes.pdf", block_ids=blocks)
    assert rows[0] == ("Unrelated history.", False)
    assert rows[1][1] and all(
        s in rows[1][0] for s in ("Apply the equation.", "only if positive", "notes.pdf 第 7 页")
    )
    assert blocks == {"r": ["courseware_7_1"]}


def test_printed_numbers_require_the_correct_label_region_and_unit(tmp_path):
    path = tmp_path / "chart.pdf"
    with pymupdf.open() as doc:
        page = doc.new_page(width=200, height=200)
        page.insert_text((20, 55), "Rate: -3 m/s")
        doc.save(path)
    from hashlib import sha256

    native = sem._cached_source(
        path,
        sha256(path.read_bytes()).hexdigest(),
        path.stat().st_ctime_ns,
        path.stat().st_size,
        (1,),
    )
    row = {"label": "Rate", "value": "-3", "unit": "m/s", "basis": "printed", "bbox": BOX}
    f = validated(
        chart(
            legends=[],
            values=[
                row,
                dict(row, value="3"),
                dict(row, unit="km/s"),
                dict(row, bbox=[0, 0.7, 1, 1]),
                dict(row, basis="estimated"),
            ],
        )
    )
    f["slide_id"] = None
    f["reading_evidence"] = sem.assess_readings(f, native)
    assert f["reading_evidence"]["values"] == ["printed"] + ["visual_inference"] * 4
    corrected = {
        "revision": f["revision"],
        "reading_reviews": {"values:1": {"action": "correct_reading", "text": "Rate: −3 m/s"}},
    }
    assert any(
        not pending and "人工核对" in t and "Rate: −3 m/s" in t
        for t, pending in figs.learning_parts(f, corrected)
    )
    assert any(pending and "km/s" in t for t, pending in figs.learning_parts(f, corrected))
    assert all(
        "人工核对" not in t for t, _ in figs.learning_parts(f, dict(corrected, revision="old"))
    )


def test_chart_series_evidence_is_scoped_to_style_formula_and_annotations():
    f = validated(chart(legends=[{"label": "f", "style": "red", "formula": "y=x²", "bbox": BOX}]))
    src = {f["slide_id"]: {"series": [(BOX, "f: y=x²", ["red"])]}}
    assert sem.assess_readings(f, src)["legends"] == ["native_structure"]
    for name, value in (
        ("axes", "time"),
        ("style", "blue"),
        ("formula", "y=x³"),
        ("conditions", "x>0"),
    ):
        other = dict(f, legends=[dict(f["legends"][0], **{name: value})])
        assert sem.assess_readings(other, src)["legends"] == ["visual_inference"]


def test_vector_legend_links_formula_and_line_style_without_sampling(tmp_path):
    path = tmp_path / "plot.pdf"
    with pymupdf.open() as doc:
        p = doc.new_page(width=400, height=300)
        p.draw_line((200, 50), (236, 50), color=(1, 0, 0), dashes="[5 3] 0")
        p.insert_text((241, 54), "y=x")
        doc.save(path)
    from hashlib import sha256

    evidence = sem._cached_source(
        path,
        sha256(path.read_bytes()).hexdigest(),
        path.stat().st_ctime_ns,
        path.stat().st_size,
        (1,),
    )
    fig = validated(
        chart(legends=[{"style": "red dashed", "label": "y=x", "formula": "y=x", "bbox": BOX}])
    )
    fig["slide_id"] = None
    assert sem.assess_readings(fig, evidence)["legends"] == ["native_structure"]
    for style in ("red solid", "blue dashed"):
        assert sem.assess_readings(
            dict(fig, legends=[dict(fig["legends"][0], style=style)]), evidence
        )["legends"] == ["visual_inference"]


def test_obscured_line_swatch_cannot_verify_the_visible_formula():
    with pymupdf.open() as doc:
        p = doc.new_page(width=400, height=300)
        p.draw_line((200, 50), (236, 50), color=(1, 0, 0))
        p.draw_rect(pymupdf.Rect(198, 47, 238, 53), fill=(1, 1, 1), color=None)
        p.insert_text((241, 54), "y=x")
        line = ([241 / 400, 42 / 300, 265 / 400, 56 / 300], "y=x")
        assert not sem._pdf_legend_series(p, [line])


def test_table_and_connector_use_locations_and_both_labels():
    cells = {"cells": [([0.4, 0.4, 0.6, 0.6], "Sample A", "Rate (m/s)", "-3")]}
    row = {"label": "Sample A / Rate (m/s)", "value": "-3", "unit": "m/s"}
    assert sem._table_match(cells, BOX, row)
    assert not sem._table_match(cells, [0, 0, 0.3, 0.3], row)
    assert not sem._table_match(cells, BOX, dict(row, label="Sample B / Rate (m/s)"))
    assert not sem._table_match(cells, BOX, dict(row, value="3"))
    assert not sem._table_match(cells, BOX, dict(row, unit="km/s"))
    positions = {"M": [0.1, 0.1, 0.2, 0.2], "O": [0.7, 0.1, 0.8, 0.2]}
    figure = {
        "slide_id": "s",
        "bbox": BOX,
        "objects": [{"id": k, "label": k, "bbox": b} for k, b in positions.items()],
        "relations": [{"from": "M", "to": "O", "description": "connected"}],
    }
    src = {"s": {"connections": {frozenset(("M", "O"))}, "positions": positions}}
    assert sem.assess_relations(figure, src)[0]["basis"] == "native_structure"
    figure["objects"][0]["bbox"] = [0.3, 0.7, 0.4, 0.8]
    assert sem.assess_relations(figure, src)[0]["basis"] == "visual_inference"


def test_hidden_pdf_text_is_not_printed_evidence(tmp_path):
    from hashlib import sha256

    path = tmp_path / "scan.pdf"
    with pymupdf.open() as doc:
        doc.new_page().insert_text((30, 40), "Rate: -3 m/s", render_mode=3)
        doc.save(path)
    assert not sem._cached_source(
        path,
        sha256(path.read_bytes()).hexdigest(),
        path.stat().st_ctime_ns,
        path.stat().st_size,
        (1,),
    )


def test_one_unavailable_region_inventory_does_not_stop_other_documents():
    import asyncio

    from deeptutor.subjects.courseware_preparation import finish_deferred

    steps = []

    async def fail():
        raise OSError("removed during preparation")

    async def regions():
        steps.append("regions")

    async def figures():
        steps.append("figures")

    first, second = {}, {}
    asyncio.run(
        finish_deferred(
            [
                {"regions": fail, "figures": figures, "result": first},
                {"regions": regions, "figures": figures, "result": second},
            ]
        )
    )
    assert steps == ["regions", "figures"]
    assert first == {"state": "partial", "reason": "region_inventory_unavailable"}
    assert not second
