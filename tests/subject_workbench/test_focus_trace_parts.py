"""Cross-discipline source fidelity for independently selectable trajectory parts."""

import json

import pytest

from deeptutor.subjects import courseware_focus_evidence as evidence
from deeptutor.subjects.courseware_focus_prose import structured_trace_parts


def observation(subject, course):
    return {
        "feature": {"label": subject, "bbox": [0.30, 0.42, 0.61, 0.71]},
        "course": {"label": course, "bbox": [0.30, 0.42, 0.61, 0.71]},
    }


def parts(subject, course, caveat=None):
    roles = [
        {"role": role, "verified": False, **entry}
        for role, entry in observation(subject, course).items()
    ]
    return structured_trace_parts({"id": "trace_path"}, roles, None, caveat)


@pytest.mark.parametrize(
    ("subject", "path", "endpoint", "limit"),
    [
        (
            "green linear feature",
            "runs from upper-left toward lower-right",
            "ending near the blurred lower-right land edge",
            "Image is heavily blurred; the feature's exact endpoints and whether it continues beyond the visible crop are not legible.",
        ),
        (
            "blue dashed line",
            "extends from left to right",
            "ending at the panel boundary",
            "The exact endpoint is unclear.",
        ),
        ("红色曲线", "自左侧向右上方延伸", "末端接近右侧边界", "其具体末端位置不清。"),
        ("浅蓝色线段", "从图中左部向下方延伸", "其末端在可见的色带附近", "无法追踪到更远的水侧。"),
    ],
)
def test_independent_clauses_preserve_relation_strength_original_limit_and_quotes(
    subject, path, endpoint, limit
):
    course = f"{path}, {endpoint}"
    raw = json.dumps(
        {"trace_path": {"observations": [observation(subject, course)], "uncertainty": limit}},
        ensure_ascii=True,
    )
    result = evidence.assess(
        raw, "feature_trace", None, [0, 0, 1, 1], evidence.questions("feature_trace")
    )
    claims = result["claims"]
    assert result["questions"][0]["status"] == "partial" and len(claims) == 2
    assert claims[0]["claim_id"] != claims[1]["claim_id"]
    for i, clause in enumerate((path, endpoint)):
        claim = claims[i]
        assert claim["text"] == subject + (" " if subject.isascii() else "") + clause
        assert claim["adoption_mode"] == "review_source"
        assert limit in claim["uncertainty"]
        assert claim["evidence"][-1]["label"] == clause
        used = claim["source_quote"]["spans"]
        # Escaped JSON and Unicode positions are retained as original wire slices.
        assert all(span["text"] == raw[span["start"] : span["end"]] for span in used)
        decoded = [json.loads('"' + span["text"] + '"') for span in used]
        assert subject in decoded and clause in decoded
        assert (endpoint if i == 0 else path) not in decoded
        assert "/trace_path/observations/0/course/label" in claim["source_quote"]["json_paths"]
        assert claim["review_bbox"] == [0, 0, 1, 1]


@pytest.mark.parametrize(
    "end",
    [
        "ending near the boundary",
        "touches the boundary",
        "crosses the boundary",
        "ends inside the region",
    ],
)
def test_each_relation_is_verbatim_without_topological_strengthening(end):
    (heading, _, _), (boundary, _, _) = parts(
        "orange dotted curve", "bends from left to right, " + end
    )
    assert heading["text"] == "orange dotted curve bends from left to right"
    assert boundary["text"] == "orange dotted curve " + end
    assert boundary["adoption_mode"] == "review_source"


@pytest.mark.parametrize(
    ("subject", "course"),
    [
        ("line that must be an artery", "runs from left to right"),
        ("green chemical bond", "runs from left to right"),
        ("dotted line", "runs from left to right, ending near the boundary..."),
        ("not a green line", "runs from left to right"),
        ("blue line", "possibly runs from left to right"),
        ("red line", "runs from left to right, or perhaps from right to left"),
        ("绿色线段", "从左侧向右方延伸，或者也可能从右向左"),
        (
            "green line",
            "runs from left to right; its endpoint is unclear but actually the direction is reversed",
        ),
        (
            "green line",
            "runs from left to right, ending near the boundary, but rather than from left to right it runs from right to left",
        ),
    ],
)
def test_unbound_object_direction_or_retraction_never_gets_a_positive_claim(subject, course):
    assert not any(
        c and c["adoption_mode"] == "review_source" for c, _, _ in parts(subject, course)
    )


def test_unresolved_end_does_not_enter_the_trajectory():
    (heading, _, _), (rejected, _, reason) = parts(
        "cyan band", "extends from left to right, ending near a vessel"
    )
    assert heading["text"] == "cyan band extends from left to right" and rejected is None
    assert reason == "trace_endpoint_needs_review"


@pytest.mark.parametrize(
    "caveat",
    [
        "Actually the direction may be reversed.",
        "如果它是端线，上述读法才成立。",
        "The endpoint is unclear, but the feature crosses a vessel.",
    ],
)
def test_unresolved_answer_level_scope_cannot_turn_into_an_unqualified_fact(caveat):
    items = parts("red band", "extends from left to right, ending near the edge", caveat)
    assert all(claim and claim["adoption_mode"] == "blocked" for claim, _, _ in items)
    assert not any(
        "crosses" in claim["text"] or caveat in claim["uncertainty"] for claim, _, _ in items
    )
