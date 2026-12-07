from copy import deepcopy

from deeptutor.subjects import courseware_figure_bindings as bindings
from deeptutor.subjects import courseware_figure_recovery as recovery
from deeptutor.subjects import courseware_figure_semantics as sem
from deeptutor.subjects import courseware_figures as figs
from tests.subject_workbench.test_courseware_figure_semantics import chart, validated


def obj(key, name, box):
    return {"id": key, "label": name, "bbox": box}


def edge(start, end, text, box):
    return {"from": start, "to": end, "description": text, "bbox": box}


def local_plot():
    return chart(
        objects=[
            obj("h", "Trial C", [0.1, 0.1, 0.45, 0.8]),
            obj("a", "curve", [0.12, 0.16, 0.42, 0.72]),
            obj("b", "baseline", [0.12, 0.44, 0.42, 0.44]),
            obj("c", "curve", [0.6, 0.16, 0.87, 0.72]),
            obj("d", "baseline", [0.6, 0.44, 0.87, 0.44]),
            obj("spot", "mark", [0.22, 0.44, 0.22, 0.44]),
        ],
        relations=[edge("a", "b", "crosses at two marks", [0.18, 0.42, 0.23, 0.46])],
    )


def test_lines_points_and_unique_local_panel_survive():
    raw = local_plot()
    result = validated(raw)
    r = result["relations"][0]
    assert r["panel"] == "Trial C" and result["objects"][-1]["geometry"] == "point"
    assert any(
        "Trial C · curve / baseline · crosses at two marks" in t and pending
        for t, pending in figs.learning_parts(result, {})
    )
    assert figs._box([0.1, 0.2, 0.5, 0.2]) is None
    raw["objects"].append(obj("inner", "Other panel", [0.11, 0.12, 0.44, 0.78]))
    assert "panel" not in validated(raw)["relations"][0]


def test_invalid_endpoint_retains_valid_side_without_crossing_scope():
    raw = local_plot()
    raw["objects"].append(obj("b", "other line", [0.6, 0.4, 0.8, 0.4]))
    r = validated(raw)
    assert not r["relations"]
    lost = r["unverified_relations"][0]
    assert lost["from_label"] == "curve" and "to" not in lost
    assert any(p and "curve · crosses at two marks" in t for t, p in figs.learning_parts(r, {}))
    legacy = dict(r, delivery_status="success")
    assert not recovery._discarded(legacy)
    legacy.pop("decoder_version")
    assert recovery._discarded(legacy)
    assert not recovery._discarded(dict(legacy, delivery_status="unknown_delivery"))


def test_column_layout_requires_header_row_and_unambiguous_aligned_cells():
    raw = chart(
        kind="diagram",
        objects=[
            obj("a", "One", [0.1, 0.1, 0.4, 0.2]),
            obj("b", "Two", [0.6, 0.1, 0.9, 0.2]),
            obj("k", "Top left", [0.1, 0.3, 0.4, 0.4]),
            obj("l", "Top right", [0.6, 0.3, 0.9, 0.4]),
            obj("m", "Bottom left", [0.1, 0.7, 0.4, 0.8]),
            obj("n", "Bottom right", [0.6, 0.7, 0.9, 0.8]),
        ],
        relations=[
            edge("a", "k", "column heading", [0.1, 0.1, 0.4, 0.4]),
            edge("b", "l", "column heading", [0.6, 0.1, 0.9, 0.4]),
        ],
    )
    fig = validated(raw)
    fig["reading_evidence"] = sem.assess_readings(fig, {})
    assert any("Two 栏 · Bottom right" in s and p for s, p in figs.learning_parts(fig, {}))
    raw["objects"][4]["bbox"] = [0.1, 0.7, 0.75, 0.8]
    assert not any(
        row["label"].startswith("Bottom") for row in bindings.column_bindings(validated(raw))
    )
    raw["relations"] = []
    assert not bindings.column_bindings(validated(raw))


def test_native_captions_must_bind_to_distinct_images_on_same_page():
    fig = validated(chart(kind="photo"))
    fig["slide_id"] = None
    pictures = [[0.1, 0.1, 0.48, 0.65], [0.5, 0.11, 0.88, 0.65]]
    native = {
        "images": pictures,
        "support_lines": [
            ([0.14, 0.67, 0.26, 0.70], "2001-08-11"),
            ([0.56, 0.67, 0.7, 0.7], "2020-07-13"),
        ],
    }
    assert not sem.assess_readings(fig, {2: native}).get("layout")
    fig["reading_evidence"] = sem.assess_readings(fig, {1: native})
    assert [s for s, p in figs.learning_parts(fig, {}) if not p and "下方标注" in s] == [
        "第 1 页图解（原件排版）· 左图下方标注：2001-08-11",
        "第 1 页图解（原件排版）· 右图下方标注：2020-07-13",
    ]
    ambiguous = deepcopy(native)
    ambiguous["support_lines"].append(([0.17, 0.67, 0.25, 0.70], "2002-03-14"))
    assert not bindings.caption_bindings(fig, ambiguous)


def test_structure_disagreement_stays_on_observation_and_relationship():
    fig = validated(local_plot())
    fig["structure_evidence"] = [
        {"text": "the native path differs", "object_id": "a", "uncertain": True}
    ]
    parts = figs.learning_parts(fig, {})
    assert any("模型读法与原生结构有冲突" in s and s.endswith("· curve") and p for s, p in parts)
    assert any(
        "模型读法与原生结构有冲突" in s and "crosses at two marks" in s and p for s, p in parts
    )
    assert any("the native path differs" in s and p for s, p in parts)


def test_partial_replay_refuses_two_distinct_unattributed_receipts(tmp_path, monkeypatch):
    import json

    from tests.subject_workbench.test_courseware_figure_semantics import BOX, PIXELS, SLIDE, SOURCE

    old = validated(local_plot())
    old.pop("decoder_version")
    row = {
        "slide_id": SLIDE,
        "evidence": {
            "pdf_sha256": SOURCE,
            "artifact_sha256": SOURCE,
            "physical_page": 1,
            "model_fingerprint": "fp",
            "active_figure_ids": [old["figure_id"]],
        },
    }
    monkeypatch.setattr(recovery.prep, "_reading_path", lambda key: tmp_path / key)
    for prompt, caption in [
        (figs.FIGURE_PROMPT, "New label"),
        (figs.LEGACY_FIGURE_PROMPT, "Old label"),
    ]:
        key = recovery.prep._digest([SOURCE, "fp", PIXELS, 1, BOX, prompt, "no-reasoning-v2"])
        payload = local_plot()
        payload["objects"][0]["label"] = caption
        raw = json.dumps(payload)
        (tmp_path / key).write_text(
            json.dumps({"cache_key": key, "text": raw, "text_digest": recovery.prep._digest(raw)})
        )
    assert recovery._replacement(SOURCE, row, {SOURCE: [SLIDE]}, old) == (
        None,
        "multiple_receipts_require_review",
    )
    # An opaque or out-of-scope degenerate rectangular object cannot be treated as an axis.
    assert bindings.supported_object_geometry({"bbox": [0, 0, 0, 0]}, "photo") is None
