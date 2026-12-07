import json

import pytest

from deeptutor.subjects import courseware_focus_evidence as evidence
from deeptutor.subjects.courseware_focus_quotes import digest
from tests.subject_workbench import test_courseware_focused_crops as existing_focus_fixtures

receipt_sheet = existing_focus_fixtures.scope_sheet


def read(raw, goal="feature_trace", frozen=None):
    return evidence.assess(raw, goal, None, [0, 0, 1, 1], frozen or evidence.questions(goal))


def assert_anchor(raw, claim):
    quote = claim["source_quote"]
    assert quote["receipt_sha256"] == digest(raw)
    for span in quote["spans"]:
        assert raw[span["start"] : span["end"]] == span["text"]


def test_one_visible_path_can_be_reviewed_without_adopting_the_adjacent_inference():
    raw = (
        "图中可辨认的主要线状地物是一条深色的带状物。"
        "它大致从图的左中偏上区域（近陆侧）开始，向右下方延伸，在中部或呈分支，未能清晰地追踪到更远的水侧。"
        "有人推测这里是湾口。"
    )
    result = read(raw)
    (claim,) = result["claims"]
    assert_anchor(raw, claim)
    assert claim["text"] == "主要线状地物大致从图的左中偏上区域（近陆侧）开始，向右下方延伸"
    assert claim["uncertainty"] == ["未能清晰地追踪到更远的水侧"]
    assert (
        claim["adoption_mode"] == "review_source" and result["questions"][0]["status"] == "partial"
    )
    assert "分支" not in claim["text"] and "湾口" not in claim["text"]
    assert result["excerptable"][0]["source_quote"]["spans"][0]["text"] == raw
    assert result == read(raw)


@pytest.mark.parametrize(
    "raw",
    [
        "The dark trace runs from the upper left to the lower right.",
        "深色线段自左侧向右下方延伸。",
    ],
)
def test_direction_is_generic_and_language_independent(raw):
    (claim,) = read(raw)["claims"]
    assert_anchor(raw, claim)
    assert claim["evidence_scope"] == "crop"
    assert not read(raw, "series_order")["claims"]


@pytest.mark.parametrize(
    "raw",
    [
        "The dark line could run from the left to the right.",
        "The dark line runs from the left to the right, or perhaps toward the left.",
        "The dark line runs from the left to the right. However, that reading is uncertain.",
        "There are two lines. It runs from the left to the right.",
        "图中有两条路径。它大致从左侧向右下方延伸。",
        "该曲线并非从左侧向右下方延伸。",
        "深色线段自左侧向右下方延伸，或者可能向左上方延伸。",
        "The exact angle may be either 35 or 85 degrees.",
    ],
)
def test_ambiguous_prose_preserves_context_as_manual_only(raw):
    result = read(raw)
    assert not result["claims"] and result["excerptable"]
    assert_anchor(raw, result["excerptable"][0])


@pytest.mark.parametrize(
    "raw",
    [
        '{"answers":[],"answers":[]} extra.',
        '{"answers":[{"question_id":"trace_path","observations":[',
        'Reply: {"answers":[]} Explanation.',
        '\x60\x60\x60json\n{"answers":[]}\n\x60\x60\x60 Explanation.',
        '[{"feature":"It runs from left to right."}]',
        "The dark line runs from the left to the right...",
    ],
)
def test_malformed_transport_never_recovers_as_prose(raw):
    result = read(raw)
    assert not result.get("excerptable") and not result["claims"]


def test_json_anchors_identify_original_observations_even_with_utf8_and_escape_sequences():
    raw = json.dumps(
        {
            "answers": [
                {
                    "question_id": "trace_path",
                    "observations": [
                        {
                            "feature": {"label": "the dark line", "bbox": [0, 0, 0.5, 0.5]},
                            "course": {
                                "label": "runs from the left to the right",
                                "bbox": [0.1, 0.1, 1, 1],
                            },
                        }
                    ],
                    "uncertainty": "原图中 🧭 刻度不清",
                }
            ]
        },
        ensure_ascii=True,
    )
    result = read(raw)
    (c,) = result["claims"]
    assert_anchor(raw, c)
    assert c["origin"] == "receipt_structured"
    assert c["source_quote"]["context_json_paths"] == [
        "/answers/0/observations/0",
        "/answers/0/uncertainty",
    ]
    assert c["source_quote"]["spans"][0]["text"] == "the dark line"
    assert c["uncertainty"]


def test_scoped_alternative_is_not_silently_positive():
    obs = {
        "feature": {"label": "a line", "bbox": [0, 0, 0.5, 0.5]},
        "course": {"label": "runs from left to right", "bbox": [0.1, 0.1, 1, 1]},
        "uncertainty": "A second reading of the direction is possible.",
    }
    result = read(json.dumps({"trace_path": {"observations": [obs]}}))
    assert result["questions"][0]["status"] == "partial"
    assert result["claims"][0]["adoption_mode"] == "blocked"


@pytest.mark.parametrize(
    "raw",
    [
        "The dark trace runs from the upper left to the lower right. That direction cannot be determined from this image.",
        "深色线段自左侧向右下方延伸。该方向仍无法确定。",
        "以下为假设。深色线段自左侧向右下方延伸。",
        "The line runs from the left to the right of a different panel.",
    ],
)
def test_context_does_not_turn_an_unconfirmed_direction_into_a_fact(raw):
    assert not read(raw)["claims"]


def test_prose_caption_requires_correct_native_panel_and_exact_year():
    import pymupdf

    with pymupdf.open() as file:
        p = file.new_page(width=240, height=200)
        p.insert_text((15, 140), "1990")
        p.insert_text((150, 140), "2010")
        question = dict(id="panel_dates", source_panels=[[0, 0, 0.43, 0.8], [0.55, 0, 1, 0.8]])

        def evaluate(raw):
            return evidence.assess(raw, "image_comparison", p, [0, 0, 1, 1], [question])["claims"]

        for raw in ["左图标注为1990。", "The left panel is dated 1990."]:
            (c,) = evaluate(raw)
            assert_anchor(raw, c)
            assert c["evidence"][0]["verified"] and c["evidence_scope"] == "panel"
        assert not evaluate("The right panel is dated 1990.")
        assert not evaluate("左图可能标注为1990。")


def test_malformed_siblings_do_not_hide_a_bound_answer_or_crash_quote_lookup():
    good = {
        "feature": {"label": "a line", "bbox": [0, 0, 0.5, 0.5]},
        "course": {"label": "runs from left to right", "bbox": [0.1, 0.1, 1, 1]},
    }
    raw = json.dumps(
        {
            "answers": [
                5,
                {"observations": False},
                {"question_id": "trace_path", "observations": [123, good]},
            ]
        }
    )
    result = read(raw)
    (c,) = result["claims"]
    assert_anchor(raw, c)
    assert c["source_quote"]["context_json_paths"] == ["/answers/2/observations/1"]
    assert result["questions"][0]["status"] == "partial"


def test_large_or_deep_extra_json_data_never_becomes_an_unbound_claim():
    row = {
        "observations": [
            {
                "feature": {"label": "a line", "bbox": [0, 0, 0.5, 0.5]},
                "course": {"label": "runs from left to right", "bbox": [0.1, 0.1, 1, 1]},
            }
        ]
    }
    extra = None
    for _ in range(150):
        extra = [extra]
    raw = json.dumps({"trace_path": row, "unrelated": extra})
    (c,) = read(raw)["claims"]
    assert_anchor(raw, c)
    row["uncertainty"] = "x" * 11000
    assert not read(json.dumps({"trace_path": row}))["claims"]


def test_neighbouring_endpoint_limitation_stays_with_the_reading():
    raw = "The dark line runs from the left to the right. Its exact endpoint is unclear."
    (c,) = read(raw)["claims"]
    assert_anchor(raw, c)
    assert c["uncertainty"] == ["Its exact endpoint is unclear"]
    assert c["source_quote"]["context"] == raw
    assert not read("The dark line runs from the left to the right?")["claims"]


def test_failed_legacy_plain_receipt_reassesses_once_with_manual_excerpt_and_no_wire(receipt_sheet):
    from deeptutor.subjects import courseware_drafts as drafts
    from deeptutor.subjects import courseware_figure_recovery, json_store
    from deeptutor.subjects import courseware_focus as focus
    from deeptutor.subjects import courseware_preparation as prep
    from tests.subject_workbench.test_courseware_focused_crops import REF

    sid, rec, parent, _, t, _ = receipt_sheet
    mid = rec["material_id"]
    # This replay was delivered before atomic questions existed. The request and
    # raw text retain the original identity even when a newer prompt is available.
    t = dict(t, questions=evidence.questions(t["question"], parent, t["bbox"]))
    key = focus._cache_key(rec, REF, t)
    raw = "I cannot reliably distinguish the order of the peaks in this panel."
    path = prep._reading_path(key)
    json_store.make_directory(path.parent)
    json_store.atomic_write_object(
        path, dict(cache_key=key, text=raw, text_digest=prep._digest(raw))
    )
    original = path.read_bytes()
    state = drafts._state(sid, mid)
    row = state["pages"]["1"]
    row.setdefault("focus_receipts", {})[key] = "failed"
    row.setdefault("focus_reviews", {})[key] = dict(
        cache_key=key,
        page=t["page"],
        bbox=t["bbox"],
        image_sha256=t["image_sha256"],
        question=t["question"],
        receipt_sha256=digest(raw),
        questions=t["questions"],
        delivery="success",
        wire_status="received",
        reason="figure_receipt_not_object",
        assessment_version="old",
    )
    drafts._save(sid, mid, state)
    found, _ = focus.targets(sid, rec, state, drafts.view(sid, mid), REF)
    (match,) = [a for a in found if a["question"] == t["question"]]
    assert match["questions"] == t["questions"] and match["local_reassessment"]
    result = focus.restore_recorded_response(sid, rec, match, REF, apply=True)
    assert result["changed"] and not result["claims"]
    opts = courseware_figure_recovery.alternatives(sid, mid, parent)
    (option,) = [x for x in opts if (x.get("focus_receipt") or {}).get("cache_key") == key]
    source = option["focus_review"]["excerptable"][0]
    assert_anchor(raw, source)
    assert not focus.restore_recorded_response(sid, rec, match, REF, apply=True)["changed"]
    assert path.read_bytes() == original


@pytest.mark.parametrize("caveat", ["Precise position is uncertain.", "位置仅为估计。"])
def test_location_only_qualifier_allows_inspect_and_preserves_verbatim_limit(caveat):
    obs = {
        "feature": {"label": "a line", "bbox": [0, 0, 0.5, 0.5]},
        "course": {"label": "runs from left to right", "bbox": [0.1, 0.1, 1, 1]},
        "uncertainty": caveat,
    }
    result = read(json.dumps({"trace_path": {"observations": [obs]}}))
    (c,) = result["claims"]
    assert c["adoption_mode"] == "review_source" and c["uncertainty"] == [caveat]


def test_upgrade_recovers_a_paid_custom_crop_outside_the_current_plan(receipt_sheet, monkeypatch):
    import asyncio
    import hashlib

    from deeptutor.subjects import courseware_drafts as drafts
    from deeptutor.subjects import courseware_figure_candidates as candidates
    from deeptutor.subjects import courseware_focus as focus
    from deeptutor.subjects import courseware_preparation as prep
    from deeptutor.subjects import courseware_upgrade as upgrade
    from deeptutor.subjects import document_visual, json_store
    from tests.subject_workbench.test_courseware_focused_crops import REF

    sid, rec, parent, _, template, _ = receipt_sheet
    mid = rec["material_id"]
    box = [0.1, 0.1, 0.9, 0.7]
    pdf, _ = prep.reference_pdf(sid, rec)
    pixels = document_visual._pdf_page_png(pdf, page=1, bbox=box)[0]
    target = dict(
        template,
        question="feature_trace",
        bbox=box,
        image_sha256=hashlib.sha256(pixels).hexdigest(),
        questions=evidence.questions("feature_trace", parent, box, atomic=True),
    )
    raw = json.dumps(
        {
            "trace_path": {
                "observations": [
                    {
                        "feature": {"label": "green line", "bbox": [0, 0, 0.5, 0.5]},
                        "course": {
                            "label": "runs from left to right, ending near the edge",
                            "bbox": [0, 0, 1, 1],
                        },
                    }
                ]
            }
        }
    )
    key = focus._cache_key(rec, REF, target)
    path = prep._reading_path(key)
    json_store.make_directory(path.parent)
    json_store.atomic_write_object(
        path, {"cache_key": key, "text": raw, "text_digest": prep._digest(raw)}
    )
    cache_bytes = path.read_bytes()
    with monkeypatch.context() as older:
        older.setattr(focus, "ASSESSMENT_REVISION", "focused-local-receipt-v4")
        older.setattr(evidence, "SCOPE_VERSION", 4)
        older.setattr(evidence, "_entries", lambda *args: [])
        assert (
            asyncio.run(
                focus.execute(
                    sid, rec, target, None, "offline", REF, lambda: False, allow_send=False
                )
            )
            == "unanswered"
        )

    def current():
        return [
            o
            for o in candidates.options(sid, mid, parent)
            if o["claim_source"].get("cache_key") == key and not o.get("superseded_assessment")
        ]

    assert len(current()) == 1 and not current()[0]["claims"]
    monkeypatch.setattr(prep, "_call", lambda *a, **kw: pytest.fail("must use paid receipt"))
    for _ in range(2):
        asyncio.run(upgrade.scan())
        (option,) = current()
        assert len(option["claims"]) == 2 and all(c["adoptable"] for c in option["claims"])
    assert path.read_bytes() == cache_bytes
    assert not focus.reassess_cached_relations(sid, rec, drafts._state(sid, mid))
