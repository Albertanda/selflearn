from copy import deepcopy
import json

from deeptutor.subjects import courseware_layout as layout
from deeptutor.subjects import courseware_region_readings as regions


def inventory(texts):
    return {
        "regions": [
            {"region_id": rid, "kind": "body", "region_status": "located", "bbox": box}
            for rid, (_, box) in texts.items()
        ],
        "region_texts": {rid: text for rid, (text, _) in texts.items()},
    }


BOX = [0.2, 0.3, 0.8, 0.4]


def test_located_suffix_preserves_the_rest_of_the_page_and_requires_evidence_for_operands():
    u = inventory({"t": ("Take the Fourier transform in x", BOX)})
    raw = "# Title\n\nTake the Fourier transform in\n\n$$z=2$$\n"
    assert regions.complete_lines(raw, u, "") == (raw, [])
    assert regions.complete_lines(raw, u, "Take the Fourier transform in \nx") == (
        raw.replace("transform in\n", "transform in x\n"),
        ["t"],
    )
    changed = raw.replace("transform in", "transform of")
    assert regions.complete_lines(changed, u, "Take the Fourier transform in x")[0] == changed
    assert regions.complete_lines(raw + raw, u, "Take the Fourier transform in x")[1] == []
    duplicate = inventory(
        {
            "t": ("Take the Fourier transform in x", BOX),
            "other": ("Take the Fourier transform in y", [0.1, 0.1, 0.2, 0.2]),
        }
    )
    assert regions.complete_lines(raw, duplicate, "Take the Fourier transform in x")[1] == []


def test_source_prose_completes_chinese_and_english_but_does_not_rewrite_a_formula():
    for head, tail in (
        ("Metals can be divided into", " several common families"),
        ("不同年代的器物可以区分为", "多个不同类别。"),
    ):
        u = inventory({"t": (head + tail, BOX)})
        value, matches = regions.complete_lines(head + "\n\n$$H_2O$$", u, "")
        assert value == head + tail + "\n\n$$H_2O$$" and matches == ["t"]
    assert (
        regions.complete_lines("$$a = 2$$", inventory({"q": ("$$a = 2$$ y z", BOX)}), "")[1] == []
    )


def test_anchored_overlap_recovery_retains_both_equal_labels_at_different_positions():
    second = [0.2, 0.7, 0.8, 0.8]
    unit = inventory({"a": ("Conditions", BOX), "b": ("Conditions", second)})
    pieces = [
        layout.region("image", box=b, ids=[i], reason="overlapping_regions")
        for i, b in (("one", BOX), ("two", second))
    ]
    got = regions.restore_labels(pieces, unit)
    assert [r["source_region_id"] for r in got if r["kind"] == "text"] == ["a", "b"]
    assert [r for r in got if r["kind"] == "image"] == pieces
    ambiguous = inventory({"a": ("Left", BOX), "b": ("Right", BOX)})
    assert regions.restore_labels(pieces, ambiguous) == pieces


def test_local_crop_requires_exact_page_pixels_origin_configuration_bounds_and_success(
    tmp_path, monkeypatch
):
    import hashlib

    from deeptutor.subjects import courseware_preparation as prep

    monkeypatch.setattr(prep, "_reading_path", lambda key: tmp_path / (key + ".json"))
    pixels = b"fixture crop bytes"
    ev = {"image_sha256": "a" * 64, "pdf_sha256": "b" * 64, "model_fingerprint": "M"}
    raw = [layout.region("image", box=BOX, ids=["eq"], reason="formula_not_decoded")]
    obj = regions.layout_gap(raw[0], 2, "source", "slide2", ev, raw, 0)
    crop = dict(
        region_id=obj["region_id"],
        source_proof=obj["source_proof"],
        bbox=BOX,
        page=2,
        slide_id="slide2",
        source_sha256="source",
        pdf_sha256=ev["pdf_sha256"],
        model_fingerprint="M",
        status="success",
        image_sha256=hashlib.sha256(pixels).hexdigest(),
        text="x=2",
    )

    def match(*rows):
        return regions.matching_crop(obj, dict(ev, region_transcripts=rows), 2, "slide2", "source")

    assert match(crop) is None and obj["historical_crop_unverified"]
    key = prep._region_receipt_identity(crop)

    def cache(value):
        prep._reading_path(key).write_text(
            json.dumps({"cache_key": key, "text": value, "text_digest": prep._digest(value)})
        )

    cache(crop["text"])
    assert not prep.bind_region_pixels(crop, b"other crop")
    assert prep.bind_region_pixels(crop, pixels)
    assert match(crop) == crop
    assert match(dict(crop, image_sha256="0" * 64)) is None
    assert (
        match(dict(crop, text="different", text_sha256=hashlib.sha256(b"different").hexdigest()))
        is None
    )
    cache("modified independent receipt")
    assert match(crop) is None
    cache(crop["text"])
    for key, value in dict(
        page=1,
        source_sha256="other",
        slide_id="slide3",
        bbox=[0, 0, 1, 1],
        source_proof="stale",
        pdf_sha256="old",
        model_fingerprint="old",
        status="failed",
        image_sha256="invalid",
        text="[UNREADABLE]",
    ).items():
        assert match(dict(crop, **{key: value})) is None
    envelope = json.dumps({"courseware-page-figures-v1": {"transcript": "x", "figures": []}})
    assert match(dict(crop, text=envelope)) is None
    assert match(dict(crop, text="x=-2")) is None
    assert match(crop, dict(crop, text="x=-2")) == crop
    assert match(crop, deepcopy(crop)) == crop


def test_layout_gap_identity_survives_inserting_a_neighbor_but_not_a_changed_location():
    ev = {"image_sha256": "new", "pdf_sha256": "pdf"}
    p = layout.region("image", box=BOX, ids=["eq"], reason="formula_not_decoded")

    def row(pieces):
        return regions.layout_gap(pieces[-1], 1, "source", "slide", ev, pieces, len(pieces) - 1)

    assert (
        row([p])["source_proof"] == row([layout.region("text", "Other section"), p])["source_proof"]
    )
    assert row([dict(p, bbox=[0.1, 0.2, 0.3, 0.4])])["source_proof"] != row([p])["source_proof"]


def test_native_math_in_prose_accepts_only_its_exact_source_object():
    import hashlib

    from deeptutor.subjects.courseware_drafts import _native_formula_checks

    raw = r"\mathit{F}\mathit{o}\mathit{r}~~x^3"
    obj = {"occurrence_id": "one", "render_text": raw, "status": "verified"}
    output = "For this exercise"
    piece = layout.region("text", output, BOX, ["one"])
    assert _native_formula_checks([obj], output, [piece])
    piece["native_math_sha256"] = {"one": hashlib.sha256(raw.encode()).hexdigest()}
    assert _native_formula_checks([obj], output, [piece]) == []
    assert _native_formula_checks([dict(obj, render_text="y^4")], output, [piece])


def test_mixed_original_has_traceable_inline_content_and_separate_picture():
    pptx = layout.pptx
    ns = pptx._NS
    slide = pptx.safe_xml(
        f'''<p:sld xmlns:p="{ns["p"]}" xmlns:a="{ns["a"]}"
        xmlns:m="{ns["m"]}" xmlns:mc="compat"><p:cSld><p:spTree>
        <mc:AlternateContent><mc:Choice><p:sp><p:spPr><a:xfrm><a:off x="10" y="20"/>
        <a:ext cx="95" cy="30"/></a:xfrm></p:spPr><p:txBody><a:p><a:r><a:t>Condition </a:t>
        </a:r><m:oMath><m:r><m:t> x </m:t></m:r></m:oMath><a:r><a:t>is given</a:t>
        </a:r></a:p></p:txBody></p:sp></mc:Choice>
        <mc:Fallback><p:pic/></mc:Fallback></mc:AlternateContent>
        <p:pic><p:spPr><a:xfrm><a:off x="5" y="55"/><a:ext cx="26" cy="25"/>
        </a:xfrm></p:spPr></p:pic></p:spTree></p:cSld></p:sld>'''.encode()
    )
    ((node, path, _, _),) = pptx._occurrences(slide)
    obj = dict(
        kind="omml",
        status="verified",
        occurrence_id="one",
        shape_path=path,
        render_text=pptx.office_math.render_omml(node).text,
    )
    text, picture = regions.mixed_slide(slide, (100, 100), [obj])
    assert "Condition" in text["text"] and "is given" in text["text"] and "x" in text["text"]
    assert text["bbox"] == [0.1, 0.2, 1, 0.5] and text["source_extent_clipped"]
    assert text["occurrence_ids"] == ["one"] and text["native_math_sha256"]["one"]
    assert picture["reason"] == "embedded_content" and picture["bbox"] == [0.05, 0.55, 0.31, 0.8]
    assert regions.mixed_slide(slide, (100, 100), [dict(obj, status="partial")]) is None


def test_multiline_textbox_does_not_duplicate_content_already_in_next_paragraphs():
    text = (
        "**Properties of a successful experiment**\n\n"
        "*Repeatability* should hold.\n\n*Accuracy* must be measured."
    )
    original = "Properties of a successful experiment Repeatability should hold. Accuracy must be measured."
    assert regions.complete_lines(text, inventory({"q": (original, BOX)}), original) == (text, [])


def test_native_version_is_preserved_unless_its_complete_reading_is_a_proven_fragment():
    text = "For a wire with varying density"
    p = dict(
        layout.region("text", text + " measure the linear tension and record the strain.", BOX),
        native_math_sha256={"occ": "sha"},
    )
    assert not regions.prefer_native(text, [p])
    assert regions.prefer_native("1. " + text, [p])
    assert regions.prefer_native("**Method 1.**", [layout.region("text", "Method 1.", BOX)])
    assert regions._join_inline(["$x$", "$y$"]) == "$x$ $y$"
