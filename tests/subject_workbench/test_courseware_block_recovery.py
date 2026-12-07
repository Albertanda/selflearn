from copy import deepcopy
import hashlib
from io import BytesIO

import pymupdf
import pytest

from deeptutor.subjects import courseware_block_recovery as recovery, courseware_drafts as drafts
from deeptutor.subjects import courseware_preparation, material_reader
from deeptutor.subjects.workbench_errors import WorkbenchError
from tests.subject_workbench.test_courseware_reference_priority import deck
from tests.subject_workbench.test_smoke import _upload


def pages(labels):
    doc = pymupdf.open()
    for number in labels:
        page = doc.new_page(width=300, height=200)
        page.draw_rect((10 + number * 75, 20, 70 + number * 75, 100), fill=(0, 0, 0))
        page.insert_text((10, 135), f"CASE {number}")
    return doc


def test_page_numbers_do_not_validate_reordered_duplicate_or_blank_pages():
    with pages([0, 1, 2]) as src, pages([1, 0, 2]) as ref:
        assert recovery._page_matches(src, ref) == [3]
    with pages([0, 0, 2]) as src, pages([0, 0, 2]) as ref:
        assert recovery._page_matches(src, ref) == [3]
    with pymupdf.open() as src, pymupdf.open() as ref:
        src.new_page()
        ref.new_page()
        assert not recovery._page_matches(src, ref)


def test_comparison_binding_preserves_previous_work_and_does_not_reuse_stale_revisions(
    wb_client, wb_subject, no_worker, monkeypatch, tmp_path
):
    sid = wb_subject.subject_id
    uri = f"/api/v1/subjects/{sid}"
    mid = _upload(
        wb_client, sid, wb_client.get(uri).json()["revision"], "signals.pptx", deck(True), "ppt"
    )["materials"][0]["material_id"]
    rec = material_reader.get_material(sid, mid)[1]
    drafts.begin(sid, rec, total_pages=1)
    drafts.record_page(
        sid,
        mid,
        source_revision=rec["revision"],
        source_sha256=rec["sha256"],
        physical_page=1,
        slide_id="ppt/slides/slide1.xml",
        text="Edited source",
        status="native",
    )
    with pages([1]) as pdf:
        data = pdf.tobytes()
    file = tmp_path / "derived.pdf"
    file.write_bytes(data)
    sha = hashlib.sha256(data).hexdigest()
    monkeypatch.setattr(
        courseware_preparation,
        "reference_pdf",
        lambda *_: (file, {"slide_ids": ["ppt/slides/slide1.xml"], "pdf_sha256": sha}),
    )
    before = deepcopy(drafts._state(sid, mid))
    first = drafts.view(sid, mid)["revision"]
    assert (
        recovery.bind(sid, mid, BytesIO(data), expected=first, confirmed_order=True)[
            "verified_pages"
        ]
        == 1
    )
    assert drafts._state(sid, mid)["pages"] == before["pages"]
    with pytest.raises(WorkbenchError):
        recovery.unbind(sid, mid, expected=first)
    recovery.unbind(sid, mid, expected=drafts.view(sid, mid)["revision"])
    after = drafts._state(sid, mid)
    assert after["pages"] == before["pages"] and after["edits"] == before["edits"]


def test_local_formula_and_bound_reference_must_agree_in_the_correct_region():
    rect = [0.2, 0.2, 0.7, 0.5]
    pieces = [dict(kind="image", reason="formula_not_decoded", bbox=rect)]
    obj = dict(
        kind="ole_formula", status="partial", render_text="q=b-c", bbox=rect, occurrence_id="occ_1"
    )

    def ref(value):
        return [{"text": value, "pdf_sha256": "a" * 64, "artifact_sha256": "b" * 64}]

    assert (
        recovery.matched_readings({}, "c" * 64, 1, pieces, ref("q=b-c"), [obj])[0][0]["text"]
        == "q=b-c"
    )
    for bad in ["q=b+c", "q=b-c+c", "first q=b-c; again q=b-c"]:
        assert not recovery.matched_readings({}, "c" * 64, 1, pieces, ref(bad), [obj])
    assert not recovery.matched_readings(
        {}, "c" * 64, 1, pieces, ref("q=b-c"), [dict(obj, bbox=[0, 0, 0.1, 0.1])]
    )
    assert not recovery.matched_readings({}, "c" * 64, 1, pieces, [], [obj])


def test_distinct_repeated_instances_are_not_merged():
    p = dict(kind="image", reason="formula_not_decoded", bbox=[0, 0, 1, 1])
    f = dict(
        kind="ole_formula",
        status="partial",
        render_text="q=b-c",
        bbox=[0, 0, 0.4, 0.3],
        occurrence_id="first",
    )
    g = dict(f, bbox=[0.55, 0.5, 0.95, 0.7], occurrence_id="second")
    assert not recovery.matched_readings(
        {}, "d" * 64, 1, [p], [dict(text="q=b-c", pdf_sha256="a", artifact_sha256="b")], [f, g]
    )


def test_point_label_conflict_never_corrects_a_different_location():
    text = "Q_{2}=Q_{2}(x_{0},y_{0},z_{0})"
    fig = dict(
        source_sha256="S",
        slide_id="slide",
        figure_id="f",
        image_sha256="I",
        bbox=[0, 0, 1, 1],
        objects=[dict(label="Q2(x0,y0,-z0)")],
    )
    data = recovery.caption_conflicts(
        text, text, [fig], source="S", slide="slide", page=1, candidate="c", decisions={}
    )
    assert len(data) == 1 and data[0]["status"] == "pending" and data[0]["start"] is None
    assert data[0]["reading"] == "Q_{2}(x_{0},y_{0},z_{0})"
    assert data[0]["alternative"] == "Q2(x0,y0,-z0)"
    assert not recovery.caption_conflicts(
        text,
        text,
        [dict(fig, source_sha256="other")],
        source="S",
        slide="slide",
        page=1,
        candidate="c",
        decisions={},
    )


def test_whole_formula_boundaries_and_equivalent_typesetting():
    eq = recovery._tokens("q=b-c")
    for wrong in ["vq=b-c", "q=b-cd", "q=b-c + d", "q=b-c=d", "q=b-c<d"]:
        assert recovery._whole_span(recovery._tokens(wrong), eq) is None
    assert recovery._tokens("a¹²") == recovery._tokens("a^{12}")
    assert recovery._tokens("a₂₁") == recovery._tokens("a_{21}")
    assert recovery._tokens("a⁻²") != recovery._tokens("a²")


def test_two_copies_of_the_same_pixels_are_one_ocr_witness(monkeypatch):
    source = "c" * 64
    rect = [0.1, 0.1, 0.6, 0.6]
    p = dict(kind="image", reason="formula_not_decoded", bbox=rect)
    archive = dict(text="q=b-c", field="objects", bbox=rect)
    ref = dict(text="q=b-c", pdf_sha256="a", artifact_sha256="b", independent_raster=False)
    monkeypatch.setattr(recovery, "_archived_entries", lambda *_: [archive])
    assert not recovery.matched_readings({}, source, 1, [p], [ref], [])
    native = dict(
        kind="ole_formula", status="partial", render_text="q=b-c", bbox=rect, occurrence_id="occ_1"
    )
    assert (
        recovery.matched_readings({}, source, 1, [p], [ref], [native])[0][0]["field"]
        == "original_formula"
    )
    with pages([0, 1]) as one, pages([0, 1]) as two:
        distinct = []
        assert recovery._page_matches(one, two, distinct_pixels=distinct) == [1, 2]
        assert distinct == []


def test_two_columns_keep_original_caption_formula_ownership():
    intro = dict(kind="text", text="Root\n\nRight child\n\nLeft child\n\nResult", bbox=None)
    source_text = [
        dict(kind="text", text=t, bbox=b)
        for t, b in [
            ("Root", [0.02, 0.01, 0.55, 0.09]),
            ("Left child", [0.03, 0.12, 0.62, 0.18]),
            ("Right child", [0.53, 0.12, 0.99, 0.18]),
            ("Result", [0.06, 0.58, 0.94, 0.64]),
        ]
    ]

    def formula(text, bbox, pos):
        return dict(
            kind="formula",
            text=text,
            bbox=bbox,
            recovery_evidence={"source_box": bbox, "reference_order": pos},
        )

    left = formula("L=2", [0.04, 0.19, 0.45, 0.45], 3)
    right = formula("R=5", [0.54, 0.20, 0.94, 0.46], 12)
    total = formula("C=L+R", [0.15, 0.69, 0.77, 0.9], 25)
    ref = [{"text": "Root. Left child Right child. L=2; R=5. Result; C=L+R."}]
    actual = recovery.order_recovered([intro, right, left, total], ref, source_text)
    assert [r["text"] for r in actual] == [
        "Root",
        "Left child",
        "L=2",
        "Right child",
        "R=5",
        "Result",
        "C=L+R",
    ]


def test_identical_registration_thumbnail_is_not_exact_reading_evidence(monkeypatch):
    # A changed tiny colored mark can disappear from the grayscale registration
    # thumbnail and still alter what the learner sees at reading resolution.
    with pages([1]) as src, pages([1]) as ref:
        thumbnail = recovery._signature(src[0])
        ref[0].draw_rect((125, 55, 126, 56), color=(1, 0, 0), fill=(1, 0, 0))
        monkeypatch.setattr(recovery, "_signature", lambda _: thumbnail)
        distinct = []
        assert recovery._page_matches(src, ref, distinct_pixels=distinct) == [1]
        assert distinct == [1]
