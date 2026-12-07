"""Typed, per-reading evidence and conservative question completion."""

from deeptutor.subjects import teaching_figure_agent as agent, teaching_figure_bindings as guard
from deeptutor.subjects.teaching_figure_review import _block_content


def reading(
    kind="visible_relation",
    text="PK peaks later than PCa.",
    subject="PK",
    reference="PCa",
    **bindings,
):
    return {
        "kind": kind,
        "text": text,
        "subject": subject,
        "reference": reference,
        "support": "The labeled curves share the printed time axis.",
        "answer_scope": "direct",
        "bindings": bindings,
    }


def check(row, question="", captions=()):
    rejected = []
    accepted = agent.visual_observations([row], list(captions), rejected, question=question)
    return accepted, [r["reason"] for r in rejected]


def claim(row):
    return {"text": row["text"], "evidence": [{"basis": row["basis"], "tool_observation": row}]}


def test_partial_correct_peak_and_plateau_explanation_remain_separate():
    row = reading(
        text="PK peaks later than PCa, therefore both curves lie inside the plateau.",
        panel="upper",
        axis="time",
        legend="PK, PCa",
    )
    accepted, reasons = check(row)
    assert reasons == ["orientation_or_explanation_not_bound"]
    assert [r["text"] for r in accepted] == ["PK peaks later than PCa"]
    assert accepted[0]["raw_sentence"] == row["text"]
    assert (
        guard.question_coverage(
            "Compare the peak order of PNa, PCa and PK.", list(map(claim, accepted))
        )
        == "partial"
    )
    other = reading(
        text="The peak of PNa precedes the peak of PCa.",
        subject="PNa",
        panel="upper",
        axis="time",
        legend="PNa, PCa",
    )
    assert (
        guard.question_coverage(
            "Compare the peak order of PNa, PCa and PK.",
            list(map(claim, accepted + check(other)[0])),
        )
        == "answered"
    )


def test_questions_are_not_completed_by_unrelated_labels():
    row = reading("label", "Water", subject="Water", reference="")
    [item], _ = check(row)
    assert (
        guard.question_coverage(
            "Compare this month's river morphology with the prior panel.", [claim(item)]
        )
        == "partial"
    )
    assert (
        guard.question_coverage(agent.DEFAULT_QUESTION, [claim(item)], default_question=True)
        == "partial"
    )
    assert check(dict(row, answer_scope="unknown"))[1] == ["question_not_answered"]


def test_geographic_reference_and_qualifier():
    wrong = reading(
        "geographic_direction",
        "Sea A is east of the island.",
        subject="Sea A",
        reference="the island",
    )
    assert check(wrong, question="Use Italy as the reference", captions=[wrong["text"]])[1] == [
        "requested_reference_mismatch"
    ]
    assert check(wrong)[1] == ["orientation_or_explanation_not_bound"]
    direct = reading(
        "visible_relation",
        "The green feature approaches the pale edge.",
        subject="green feature",
        reference="pale edge",
        qualifier="Entry is not shown",
    )
    [observed], _ = check(direct)
    assert observed["bindings"]["qualifier"] == "Entry is not shown"


def test_chart_values_need_binding_and_keep_estimate_in_published_text():
    numbers = reading(
        "value",
        "The red points in panel B have x ≈ 4 s.",
        subject="red points",
        reference="",
        axis="x",
        legend="red points",
        value="4",
        unit="s",
        precision="printed",
        panel="B",
    )
    [accepted], reason = check(dict(numbers, support="The red vertex is between ticks."))
    assert not reason and accepted["bindings"]["precision"] == "estimated"
    obs = {}
    fig = {"figure_id": "f", "page": 8, "bbox": [0, 0, 1, 1]}
    agent._append(
        obs,
        {"observations": [accepted], "evidence_kind": "page_pixels"},
        figure=fig,
        source_hash="0" * 64,
        pixel_hash="1" * 64,
        name="visual_read",
        receipt_id="a",
    )
    result = agent._claims(list(obs), obs, fig, "Read the peak.")[0]
    assert "估读" in _block_content(result)[2]
    assert result["status"] == "needs_review" and result["evidence"][0]["pixel_sha256"] == "1" * 64
    assert check(dict(numbers, bindings={"value": "4", "precision": "printed"}))[1] == [
        "value_owner_missing"
    ]
    assert check(dict(numbers, bindings={**numbers["bindings"], "value": "5"}))[1] == [
        "value_binding_mismatch"
    ]
    assert check(dict(numbers, text="The red points have x exactly 4 s.", support="Between ticks"))[
        1
    ] == ["estimated_as_exact"]
    assert check(reading("label", "3.2%", subject="numbers"))[1] == ["value_owner_missing"]


def test_single_panel_cannot_borrow_neighbouring_axis_or_legend():
    detached = reading(subject_panel="A", reference_panel="B", legend="dashed red")
    assert check(dict(detached, support="The data have a dashed red line and label."))[1] == [
        "cross_panel_unbound"
    ]
    assert check(
        dict(detached, support="A line in panel A and a line in panel B use the dashed red legend.")
    )[0]
    assert check(reading(panel="C", subject_panel="A"))[1] == ["cross_panel_unbound"]
    # Panel B is right-to-left. Do not infer greater time from image right alone.
    item = reading(
        panel="B",
        axis="time",
        axis_direction="increases to the left",
        legend="solid and dotted; both black",
    )
    assert check(item)[0][0]["bindings"] == dict(item["bindings"], precision="unknown")


def test_native_plot_table_and_cache_keep_distinct_precision_and_bound_headers():
    b = guard.native_bindings(
        {
            "basis": "native_table_cell",
            "first_column_label": "steel A",
            "first_row_label": "Elasticity (Pa)",
            "cell_text": "21",
        }
    )
    assert b == {
        "row": "steel A",
        "column": "Elasticity (Pa)",
        "value": "21",
        "precision": "printed",
    }
    assert guard.native_bindings({"basis": "native_table_cell", "first_row_label": "2020"}) == {}
    assert (
        guard.native_bindings(
            {"basis": "calibrated_native_markers", "legend": "circles", "x": 2.55, "y": 3}
        )["precision"]
        == "estimated"
    )
    assert (
        guard.native_bindings(
            {"basis": "native_chart_cache", "series": "A", "category": "trial 1", "value": "3"}
        )["precision"]
        == "stored"
    )


def test_legend_only_question_can_finish_without_readings_and_captions_keep_original():
    row = reading(
        "label",
        "Solid red line: f(x) = sin(x)",
        subject="red",
        reference="",
        legend="f(x) = sin(x)",
        precision="qualitative",
    )
    assert (
        guard.question_coverage(
            "Identify the line styles in the legend.", [claim(check(row)[0][0])]
        )
        == "answered"
    )
    f = {
        "page": 7,
        "captions": ["x"],
        "context_captions": ["shared", "x"],
        "context_caption_evidence": [
            {"text": "shared", "page": 7, "bbox": [0, 0, 0.5, 0.5], "glyphs_unverified": True}
        ],
    }
    nearby = list(agent._nearby(f))
    assert (
        len(nearby) == 2
        and nearby[1]["unverified_glyphs"]
        and nearby[1]["caption_evidence"][0]["page"] == 7
    )


def test_terminal_punctuation_is_not_a_decimal_truncation_and_panel_names_can_have_aliases():
    tick = reading(
        "value",
        "The right endpoint has a printed tick of 7.",
        subject="right endpoint",
        reference="",
        axis="x",
        unit="s",
        precision="printed",
        value="7",
    )
    assert check(tick)[0]
    assert check(dict(tick, text="The tick reads 7.2."))[1] == ["value_binding_mismatch"]
    row = reading(
        "label",
        "Circles denote series R.",
        subject="circles",
        reference="",
        panel="lower",
        subject_panel="Pressure",
        reference_panel="legend",
        legend="Circles: R",
    )
    assert check(row)[0]


def test_endpoint_approach_does_not_authorize_entry():
    row = reading(
        text="The trace enters the shaded region.", subject="trace", reference="shaded region"
    )
    assert check(dict(row, support="Endpoint approaches the edge but becomes indistinct."))[1] == [
        "relation_exceeds_evidence"
    ]
    assert check(
        dict(
            row,
            text="The trace approaches the shaded edge.",
            support="Endpoint approaches the edge but becomes indistinct.",
        )
    )[0]


def test_requested_endpoints_cannot_be_marked_answered_by_axis_label():
    label = reading("label", "Time axis.", subject="time", reference="", axis="time")
    question = "Read the axis label and both end ticks."
    partial = [claim(check(label)[0][0])]
    assert guard.question_coverage(question, partial) == "partial"
    ends = reading(
        "value",
        "The left and right end ticks are 1 and 4.",
        subject="time",
        reference="",
        axis="time",
        value="1 and 4",
        precision="printed",
        unit="s",
    )
    assert guard.question_coverage(question, partial + [claim(check(ends)[0][0])]) == "answered"


def test_two_bearings_require_two_distinct_subjects_and_one_reference():
    a = reading("geographic_direction", "Area M is north of N.", subject="Area M", reference="N")
    b = reading("geographic_direction", "Area E is west of N.", subject="Area E", reference="N")
    question = "What is the geographic direction of both places relative to N?"
    rows = [claim(check(v, question=question, captions=[v["text"]])[0][0]) for v in (a, b)]
    assert guard.question_coverage(question, rows[:1]) == "partial"
    assert guard.question_coverage(question, rows) == "answered"


def test_visual_axis_label_surfaces_character_uncertainty_on_adoption():
    row = reading("label", "The horizontal axis reads q/Q.", subject="horizontal axis label",
                  reference="",axis="horizontal",precision="printed")
    [accepted], reasons = check(row)
    assert not reasons and "字符" in accepted["uncertainty"]
    obs = {}
    fig = {"figure_id":"axis","page":1,"bbox":[0,0,1,1]}
    agent._append(obs, {"observations":[accepted],"evidence_kind":"page_pixels"}, figure=fig,
                  source_hash="b"*64, pixel_hash="a"*64, name="visual_read", receipt_id="one")
    result = agent._claims(list(obs), obs, fig, "Read the axis label.")[0]
    assert result["status"] == "needs_review" and "字符" in _block_content(result)[2]

