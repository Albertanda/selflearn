"""Source-bound courseware figures and raw-span comparisons, all offline."""

from __future__ import annotations

import zipfile

import pymupdf
import pytest

from deeptutor.subjects import courseware_figures as figures
from deeptutor.subjects import document_fidelity as fidelity

SOURCE = "1" * 64
PIXELS = "2" * 64
BOX = [0.1, 0.2, 0.8, 0.9]


def make_reading(reply, **source):
    return figures.validate_reply(
        reply,
        **(
            {
                "page": 7,
                "source_sha256": SOURCE,
                "image_sha256": PIXELS,
                "bbox": BOX,
                "slide_id": "ppt/slides/slide9.xml",
            }
            | source
        ),
    )


def diagram():
    return {
        "kind": "diagram",
        "objects": [
            {"id": "a", "label": "开关", "bbox": [0.1, 0.1, 0.2, 0.2]},
            {"id": "b", "label": "灯泡", "bbox": [0.6, 0.1, 0.7, 0.2]},
        ],
        "relations": [
            {"from": "a", "to": "b", "description": "接线有实心接点", "bbox": [0.2, 0.1, 0.6, 0.2]}
        ],
        "values": [],
        "uncertainties": [],
    }


def test_visual_discovery_uses_display_space_and_skips_pure_text():
    with pymupdf.open() as doc:
        page = doc.new_page(width=400, height=300)
        page.insert_text((20, 20), "A purely textual page.")
        assert figures.discover(page) == []
        page.draw_line((55, 80), (200, 160))
        page.draw_line((200, 160), (230, 90))
        before = figures.discover(page)
        assert len(before) == 1 and before[0]["signals"] == ["vectors"]
        page.set_rotation(90)
        x0, y0, x1, y1 = before[0]["bbox"]
        assert figures.discover(page)[0]["bbox"] == pytest.approx([1 - y1, x0, 1 - y0, x1])


def test_shape_group_and_raster_only_survive(tmp_path):
    deck = tmp_path / "slides.pptx"
    nsp = "http://schemas.openxmlformats.org/presentationml/2006/main"
    nsa = "http://schemas.openxmlformats.org/drawingml/2006/main"
    with zipfile.ZipFile(deck, "w") as z:
        z.writestr(
            "ppt/presentation.xml",
            f'<p:presentation xmlns:p="{nsp}"><p:sldSz cx="1000" cy="1000"/></p:presentation>',
        )
        z.writestr(
            "ppt/slides/slide9.xml",
            f'<p:sld xmlns:p="{nsp}" xmlns:a="{nsa}"><p:cSld><p:spTree><p:grpSp><p:grpSpPr><a:xfrm><a:off x="100" y="200"/><a:ext cx="300" cy="300"/></a:xfrm></p:grpSpPr><p:cxnSp/></p:grpSp></p:spTree></p:cSld></p:sld>',
        )
    with pymupdf.open() as doc:
        page = doc.new_page(width=100, height=100)
        assert figures.discover(page, pptx_path=deck, slide_id="ppt/slides/slide9.xml")[0][
            "bbox"
        ] == pytest.approx([0.075, 0.175, 0.425, 0.525])
        pix = page.get_pixmap()
        page.insert_image(page.rect, stream=pix.tobytes("png"))
        (region,) = figures.discover(page, pptx_path=deck, slide_id="ppt/slides/slide9.xml")
        assert region == {"bbox": [0.0, 0.0, 1.0, 1.0], "signals": ["raster", "slide_group"]}


def test_structured_relations_need_image_and_bindings():
    r = make_reading(diagram())
    assert r["status"] == "reviewable"
    assert "开关 / 灯泡 · 接线有实心接点" in figures.figure_text(r)
    assert make_reading(diagram() | {"relations": []})["uncertainties"] == ["relations_missing"]
    broken = diagram()
    broken["relations"][0]["from"] = "not-on-image"
    assert make_reading(broken)["status"] == "partial"
    assert "unsupported_relation" in make_reading(broken)["uncertainties"]
    with pytest.raises(ValueError):
        make_reading(diagram(), image_sha256=None)
    with pytest.raises(ValueError):
        make_reading(diagram(), bbox=[1, 0, 0, 1])
    assert make_reading(diagram(), page=8)["figure_id"] != r["figure_id"]
    changed = make_reading(diagram(), image_sha256="3" * 64)
    assert changed["figure_id"] == r["figure_id"] and changed["revision"] != r["revision"]


def test_table_photo_decorative_partial_and_pending():
    data = {
        "kind": "table",
        "objects": [],
        "relations": [],
        "values": [{"label": "样本B / 第3次", "value": "−0.25", "unit": "mV", "bbox": BOX}],
        "uncertainties": [],
    }
    assert figures.figure_text(make_reading(data)) == "样本B / 第3次 · −0.25 mV"
    assert make_reading(data | {"values": []})["status"] == "partial"
    assert make_reading(data | {"kind": "photo", "values": []})["status"] == "partial"
    assert make_reading(data | {"kind": "decorative", "values": []})["status"] == "decorative"
    assert make_reading(data | {"kind": "decorative"})["status"] == "partial"
    assert make_reading("{truncated")["status"] == "partial"
    assert make_reading(None, image_sha256=None)["status"] == "pending"
    assert make_reading("", image_sha256=None)["status"] == "pending"


def test_store_filters_source_and_never_loses_completed_to_same_pending(tmp_path, monkeypatch):
    monkeypatch.setattr(figures.store, "subject_dir", lambda sid: tmp_path)
    r = make_reading(diagram())
    figures.write_result("s", "mat_one", r)
    figures.write_result("s", "mat_one", make_reading(None))
    assert figures.read_results("s", "mat_one", SOURCE, 7) == [r]
    assert not figures.read_results("s", "mat_one", "9" * 64)
    assert not figures.read_results("s", "mat_two", SOURCE)
    assert not figures.read_results("s", "mat_one", SOURCE, 8)
    # A changed PDF renderer can produce a different set of pixels for the same
    # unchanged original file. An older successful reading cannot verify it.
    pending = make_reading(None, image_sha256="3" * 64)
    pending["delivery_status"] = "unknown_delivery"
    figures.write_result("s", "mat_one", pending)
    assert figures.read_results("s", "mat_one", SOURCE, 7) == [pending]
    figures.write_result("s", "mat_one", make_reading(None, image_sha256=None))
    assert figures.read_results("s", "mat_one", SOURCE, 7) == [pending]
    assert len(list(tmp_path.rglob(f"history-*-{r['revision']}.json"))) == 1
    assert figures.read_results("s", "mat_one", SOURCE) == [pending]


@pytest.mark.parametrize(
    ("a", "b", "char", "read"),
    [
        (r"😀 e^{ia\xi}", r"😀 e^{i\alpha\xi}", "a", r"\alpha"),
        ("for O:", "for 0:", "O", "0"),
        ("Ca²⁺", "Ca²⁻", "⁺", "⁻"),
        ("v < 3", "v ≤ 3", "<", "≤"),
    ],
)
def test_critical_differences_address_both_raw_strings(a, b, char, read):
    result = fidelity.compare_transcript(a, b, content_type="formula")
    issue = next(i for i in result["issues"] if i["code"] == "critical_symbol_difference")
    i, j = issue["candidate_span"], issue["transcript_span"]
    assert a[i["start"] : i["end"]] == issue["quoted_text"] == char
    assert b[j["start"] : j["end"]] == issue["transcript_text"] == read


@pytest.mark.parametrize(
    ("a", "b"), [("I:α=3", " I:α=3"), ("x_a + α", "x_{a} + α"), (r"e^{i\alpha\xi}", "e^{iαξ}")]
)
def test_harmless_spacing_and_equivalent_glyphs_do_not_raise_critical_issues(a, b):
    result = fidelity.compare_transcript(a, b, content_type="formula")
    assert result["raw_candidate"] == a and result["raw_transcript"] == b
    assert not any(i["code"] == "critical_symbol_difference" for i in result["issues"])


def test_literal_code_keeps_command_text_and_indentation():
    r = fidelity.compare_transcript(
        'if O != 0:\n    print(r"\\alpha")', 'if O == 0:\n  print("α")', content_type="code"
    )
    assert {"code_indentation_difference", "critical_symbol_difference"} <= {
        i["code"] for i in r["issues"]
    }


@pytest.mark.parametrize(
    ("left", "right"),
    [
        (r"\left(X^{\prime\prime}−\mathit{a}\right)", "(X''-𝑎)"),
        (r"y^{\prime}+f^{\prime\prime}", "y′+f″"),
        (r"x_{\mathit{k}}^{2} \,\leq 1", "x_k^2 ≤ 1"),
        (r"A^{2+}", "A^{2+}"),
    ],
)
def test_formula_presentation_does_not_change_the_native_check(left, right):
    from deeptutor.subjects.courseware_drafts import _native_formula_checks

    args = [{"status": "verified", "render_text": left, "occurrence_id": "check"}]
    assert _native_formula_checks(args, right) == []
    result = fidelity.compare_transcript(left, right, content_type="formula")
    assert result["raw_candidate"] == left and result["raw_transcript"] == right
    assert not any(i["code"] == "critical_symbol_difference" for i in result["issues"])


@pytest.mark.parametrize(
    ("left", "right"),
    [
        ("x′", "x″"),
        ("𝑎", "α"),
        (r"\psi", r"\varphi"),
        ("I_1", "l_l"),
        ("A^{2+}", "A^{2-}"),
        ("A^{2+}", "A^2+"),
        ("y=-t", "y=t"),
        ("x_a", "xa"),
        (r"x^{n+1}", "x^n+1"),
    ],
)
def test_formula_group_and_semantic_signs_remain_distinguishable(left, right):
    assert fidelity.formula_tokens(left) != fidelity.formula_tokens(right)
    r = fidelity.compare_transcript(left, right, content_type="formula")
    assert r["fidelity_result"] == "mismatch"
    assert any(i["code"] == "critical_symbol_difference" for i in r["issues"])


def test_figure_numbers_and_captions_preserve_the_observation_basis():
    chart = diagram() | {
        "kind": "chart",
        "values": [
            {"label": "t=2", "value": "3.2", "unit": "s", "bbox": BOX, "basis": "estimated"}
        ],
    }
    row = make_reading(chart)
    assert row["status"] == "reviewable" and "≈ 3.2" in figures.figure_text(row)
    assert (
        "value_basis_missing"
        in make_reading(chart | {"values": [{"label": "x", "value": "3", "bbox": BOX}]})[
            "uncertainties"
        ]
    )
    photo = diagram() | {
        "kind": "photo",
        "relations": [],
        "captions": [{"quote": "Museum catalogue 1920", "bbox": BOX}],
        "uncertainties": ["Identity cannot be verified from this photograph"],
    }
    row = make_reading(photo)
    assert row["captions"][0]["quote"] in figures.figure_text(row)
    assert "Identity cannot" not in figures.figure_text(row)


def test_unlocated_relations_are_visible_for_comparison_and_excluded_from_text():
    candidate = diagram()
    candidate["relations"] = [
        {"from": "unknown", "to": "point-not-in-image", "bbox": BOX, "description": "Disputed edge"}
    ]
    row = make_reading(candidate)
    assert row["status"] == "partial"
    assert row["unverified_relations"] == [
        {"description": "Disputed edge", "reason": "missing_endpoint_or_region"}
    ]
    assert not row["relations"] and "Disputed edge" not in figures.figure_text(row)
