from deeptutor.subjects import courseware_comparison as compare
from deeptutor.subjects import courseware_figures as figures
from deeptutor.subjects.document_candidate_quality import _span


def row(formula, ident="obj-one"):
    return {
        "render_text": formula,
        "occurrence_id": ident,
        "status": "verified",
        "bbox": [0.2, 0.3, 0.4, 0.5],
    }


def test_confirmed_formula_and_distinct_wrong_function_on_same_page():
    equations = [row("Δu={u}_{xx}+{u}_{yy}=0"), row(r"{V}_{0}(r)=−\frac{1}{4πr}", "obj-two")]
    text = r"$$\Delta u=u_{xx}+u_{yy}=0$$" + "\n\n" + r"$\Phi(\mathbf{x})=-\frac{1}{4\pi r}$"
    (issue,) = compare.formula_checks(equations, text)
    assert issue["code"] == "native_formula_conflict" and issue["occurrence_id"] == "obj-two"
    assert issue["bbox"] == equations[1]["bbox"]
    span = issue["transcript_span"]
    assert (
        text[span["start"] : span["end"]]
        == issue["transcript_text"]
        == r"\Phi(\mathbf{x})=-\frac{1}{4\pi r}"
    )
    assert compare.formula_checks([row("|u(0,θ)|<+∞")], r"$|u(0,\theta)|<+\infty$") == []


def test_repeated_and_unlocated_objects_cannot_borrow_an_occurrence():
    rows = [row("x=7", "a"), row("x=7", "b")]
    result = compare.formula_checks(rows, "$x=7$")
    assert [x["code"] for x in result] == ["native_formula_unlocated"] * 2
    assert not any(x["transcript_text"] for x in result)
    region = {"kind": "formula", "text": "x=7", "bbox": [0, 0.2, 0.4, 0.5], "occurrence_ids": ["a"]}
    (b,) = compare.formula_checks(rows, "$x=7$", [region])
    assert b["occurrence_id"] == "b"


def test_prose_coverage_keeps_real_conditions_and_protected_literals():
    raw = "**constant-coefficient**\n**PDE**"
    assert _span(raw, "constant-coefficient PDE", "body", [], prose_style=True)
    assert not _span(raw, "nonconstant-coefficient PDE", "body", [], prose_style=True)
    assert not _span(raw, "constant-coefficient PDE", "code", [], prose_style=True)
    assert compare.style_mask(r"$x_i^{2+}$ " + chr(96) + "<em>" + chr(96)) == r"$x_i^{2+}$ " + chr(
        96
    ) + "<em>" + chr(96)
    assert compare.local_differences("<em>no</em> solution", "**no** solution", None) == []


def test_no_diagram_needs_corroboration_and_logo_cannot_hide_data():
    fig = dict(
        status="partial",
        image_sha256="a" * 64,
        kind="unknown",
        objects=[{"label": "Chapter title"}, {"label": "Example equation"}],
        uncertainties=["Only text and equations appear."],
    )
    assert figures.relevance(fig, "Chapter title\nExample equation") == "non_instructional"
    assert figures.relevance(fig, "different page") == "instructional_or_unknown"
    assert (
        figures.relevance(fig | {"uncertainties": []}, "Chapter title Example equation")
        == "instructional_or_unknown"
    )
    logo = fig | {"kind": "decorative", "objects": [{"label": "University logo"}]}
    assert figures.relevance(logo, "") == "non_instructional"
    assert (
        figures.relevance(logo | {"values": [{"label": "axis", "value": "3"}]}, "")
        == "instructional_or_unknown"
    )


def test_duplicate_equations_require_both_spatial_order_and_distinct_row_anchors():
    cells = [
        row("x=1", "a") | {"bbox": [0.1, 0.1, 0.3, 0.2]},
        row("z=2", "b") | {"bbox": [0.55, 0.1, 0.8, 0.2]},
        row("x=1", "c") | {"bbox": [0.1, 0.5, 0.3, 0.6]},
        row("k=3", "d") | {"bbox": [0.55, 0.5, 0.8, 0.6]},
    ]
    assert not compare.formula_checks(cells, "$x=1$\n$z=2$\n$x=1$\n$k=3$")
    assert compare.formula_checks(cells, "$x=1$\n$k=3$\n$x=1$\n$z=2$")
    assert compare.formula_checks([row("x=1")], "$x=10$")
    assert not compare.local_differences("\nρ\n=2", "α=2", None)


def test_two_wrong_left_sides_remain_separately_located():
    left = r"$\Phi(\mathbf{x})=-\frac{1}{4\pi r}$, $\Phi(\mathbf{x})=-\frac{1}{2\pi}\ln\frac{1}{r}$"
    rows = [
        row(r"{V}_{0}(r)=−\frac{1}{4πr}", "a"),
        row(r"{V}_{0}(r)=−\frac{1}{2π}ln\frac{1}{r}", "b"),
    ]
    matches = compare.formula_checks(rows, left)
    assert [(m["occurrence_id"], m["code"]) for m in matches] == [
        ("a", "native_formula_conflict"),
        ("b", "native_formula_conflict"),
    ]
    assert matches[0]["transcript_span"]["end"] < matches[1]["transcript_span"]["start"]


def test_sentence_period_can_move_across_math_delimiter_but_must_be_present():
    equation = row("dq/dt=kdS.")
    assert not compare.formula_checks([equation], "by $dq/dt=kdS$.")
    assert compare.formula_checks([equation], "by $dq/dt=kdS$")
    assert compare.formula_checks([equation], "by $dq/dt=-kdS$.")
    assert compare.formula_checks([row("u=0.5")], "$u=05$.")


def test_unicode_scripts_preserve_real_signs_variables_and_groups():
    from deeptutor.subjects.document_fidelity import formula_tokens as tokens

    assert tokens("a₁₁uₓₓ+u⁻²") == tokens("a_{11}u_{xx}+u^{-2}")
    assert tokens("Ca²⁺") == tokens("Ca^{2+}") != tokens("Ca^{2-}")
    assert tokens("x¹²") != tokens("x^1 2")
    assert tokens("yᵧ") != tokens("y_y")  # Unicode subscript GAMMA is not Latin y.
    assert compare.local_differences("a_{11}u_{xx}", "a₁₁uₓₓ", None) == []


def test_empty_figure_requires_source_choice_and_same_shape_fallback():
    from xml.etree.ElementTree import fromstring

    ns = "http://schemas.openxmlformats.org/presentationml/2006/main"
    da = "http://schemas.openxmlformats.org/drawingml/2006/main"

    def shape(fill):
        return f'<p:sp><p:nvSpPr><p:cNvPr id="4"/><p:cNvSpPr txBox="1"/></p:nvSpPr><p:spPr><a:xfrm><a:off x="0" y="0"/><a:ext cx="40" cy="50"/></a:xfrm>{fill}</p:spPr><p:txBody><a:p><a:r><a:t>prose</a:t></a:r></a:p></p:txBody></p:sp>'

    xml = f'<p:sld xmlns:p="{ns}" xmlns:a="{da}" xmlns:mc="urn:mc"><p:cSld><p:spTree><mc:AlternateContent><mc:Choice>{shape("<a:noFill/>")}</mc:Choice><mc:Fallback>{shape("<a:blipFill><a:blip/></a:blipFill>")}</mc:Fallback></mc:AlternateContent></p:spTree></p:cSld></p:sld>'
    assert figures._textbox_with_raster_fallback(fromstring(xml))
    assert not figures._textbox_with_raster_fallback(
        fromstring(xml.replace("</p:spTree>", "<p:pic/></p:spTree>"))
    )
    assert not figures._textbox_with_raster_fallback(
        fromstring(xml.replace("<a:noFill/>", "<a:ln/>"))
    )
    only = {
        "kind": "decorative",
        "status": "partial",
        "image_sha256": "a" * 64,
        "uncertainties": [
            "The page contains only running text and displayed equations, with no diagram or chart."
        ],
    }
    assert figures.relevance(only, "prose", verified_textbox=True) == "non_instructional"
    assert figures.relevance(only, "prose") == "instructional_or_unknown"
    for changed in (
        {"uncertainties": []},
        {"relations": [{"description": "edge"}]},
        {"values": [{"value": "-3"}]},
    ):
        assert (
            figures.relevance(only | changed, "prose", verified_textbox=True)
            == "instructional_or_unknown"
        )
