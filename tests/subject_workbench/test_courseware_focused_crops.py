"""Frozen upgrade crops preserve page identity, wire consent, and prior evidence."""

import asyncio
import hashlib
import json
import struct

import pymupdf
import pytest

from deeptutor.subjects import (
    courseware_chemistry as chemistry,
)
from deeptutor.subjects import (
    courseware_drafts as drafts,
)
from deeptutor.subjects import (
    courseware_figures as figures,
)
from deeptutor.subjects import (
    courseware_focus as focus,
)
from deeptutor.subjects import (
    courseware_preparation as prep,
)
from deeptutor.subjects import (
    courseware_upgrade as upgrade,
)
from deeptutor.subjects import (
    document_visual,
    json_store,
    material_reader,
)
from deeptutor.subjects.workbench_errors import WorkbenchError
from tests.subject_workbench.test_document_pairs import _upload

REF = {"profile_id": "fixture", "model_id": "fixture", "fingerprint": "3" * 64}


def _grid(page):
    for j in range(3):
        for i in range(5):
            x, y = 125 + 17 * i, 210 + 12 * j
            color = (0.1, 0.4, 0.6) if i % 2 else (0.4, 0.5, 0.6)
            page.draw_rect(pymupdf.Rect(x, y, x + 15, y + 10), color=None, fill=color)
    page.insert_text((126, 259), "Figure 1. Cycle intervals", fontsize=8)


def test_vector_cells_form_one_supported_panel():
    with pymupdf.open() as pdf:
        page = pdf.new_page()
        page.draw_rect((10, 30, 30, 40), color=None, fill=(0.5, 0.5, 0.5))
        assert not figures.discover(page)
        _grid(page)
        old_size = page.rect
        (grid,) = [r for r in figures.discover(page) if "cell_grid" in r["signals"]]
        assert grid["bbox"][3] * old_size.height > 259
        page.set_rotation(90)
        (rotated,) = [r for r in figures.discover(page) if "cell_grid" in r["signals"]]
        assert 0 < rotated["bbox"][0] < rotated["bbox"][2] < 1
        assert rotated["bbox"] != grid["bbox"]


@pytest.mark.parametrize("authorized_fixture", [False, True])
def test_frozen_crop_and_cached_recovery_without_wire(
    wb_client, wb_subject, no_worker, monkeypatch, authorized_fixture
):
    from deeptutor.api.routers import courseware

    wb_client.app.include_router(courseware.router, prefix="/api/v1/subjects")
    sid = wb_subject.subject_id
    with pymupdf.open() as pdf:
        _grid(pdf.new_page())
        data = pdf.tobytes()
    mid = _upload(wb_client, wb_subject, [("cycle.pdf", data, "application/pdf")], kind="ppt")[0][
        "material_id"
    ]
    rec = material_reader.get_material(sid, mid)[1]
    _, info = prep.reference_pdf(sid, rec)
    drafts.begin(sid, rec, total_pages=1)
    drafts.record_page(
        sid,
        mid,
        source_revision=rec["revision"],
        source_sha256=rec["sha256"],
        physical_page=1,
        text="Figure 1. Cycle intervals",
        status="success",
        slide_id=info["slide_ids"][0],
        evidence={"pdf_sha256": info["pdf_sha256"]},
    )

    def wire(*args, **kwargs):
        pytest.fail("offline plan, preview and cache recovery must not send")

    monkeypatch.setattr(document_visual, "_call_vision", wire)
    monkeypatch.setattr(
        upgrade, "_model", lambda: {"ref": REF, "model": "fixture", "recipient": "local.test"}
    )
    monkeypatch.setattr(upgrade, "_busy", lambda *args: False)
    asyncio.run(upgrade.scan())
    plan = upgrade.status()["plan"]
    (t,) = plan["materials"][0]["focus_targets"]
    assert t["question"] == "cell_grid" and plan["max_calls"] == 1
    url = "/api/v1/subjects/" + sid + "/courseware-upgrade/planned-image"
    params = dict(page=1, digest=plan["digest"], material_id=mid, image_sha256=t["image_sha256"])
    response = wb_client.get(url, params=params)
    assert (
        response.status_code == 200
        and hashlib.sha256(response.content).hexdigest() == t["image_sha256"]
    )
    assert wb_client.get(url, params={**params, "page": 2}).status_code != 200
    assert wb_client.get(url, params={**params, "digest": "f" * 64}).status_code != 200
    with pytest.raises(WorkbenchError):
        asyncio.run(
            focus.execute(
                sid, rec, {**t, "image_sha256": "4" * 64}, None, "offline", REF, lambda: False
            )
        )
    assert asyncio.run(focus.execute(sid, rec, t, None, "offline", REF, lambda: False)) == "pending"
    key = focus._cache_key(rec, REF, t)
    dest = prep._reading_path(key)
    json_store.make_directory(dest.parent)
    if authorized_fixture:
        from deeptutor.subjects import document_auto_repair
        from deeptutor.subjects.learning import budget_ledger

        calls = []

        async def respond(**args):
            args["on_wire_send"]()
            calls.append(args)
            return {
                "text": json.dumps(
                    {
                        "kind": "chart",
                        "objects": [{"id": "axis", "label": "Cycle", "bbox": [0.1, 0.1, 0.9, 0.2]}],
                    }
                ),
                "actual_input_tokens": 17,
                "actual_output_tokens": 29,
                "usage_source": "provider_reported",
            }

        monkeypatch.setattr(document_visual, "_call_vision", respond)
        monkeypatch.setattr(document_visual, "resolve_model_ref", lambda r: {"runtime": {}})
        monkeypatch.setattr(document_auto_repair, "_model_ref", lambda: REF)
        upgrade.control(
            "approve", plan["digest"], max_calls=1, max_input_tokens=4096, max_output_tokens=4096
        )
        asyncio.run(upgrade.drive())
        run = upgrade.status()["run"]
        assert run["status"] == "partial" and set(run["errors"].values()) == {"unanswered"}
        ledger = budget_ledger.open_for_job(sid, run["job_id"])
        assert len(calls) == 1 and ledger.summary()["wire_calls"] == 1
        assert hashlib.sha256(calls[0]["image_bytes"]).hexdigest() == t["image_sha256"]
        assert "both endpoints" in calls[0]["system_prompt_override"]
        record = drafts._state(sid, mid)["pages"]["1"]["focus_reviews"][
            focus._cache_key(rec, REF, t)
        ]
        assert record["delivery"] == "success" and record["usage"]["actual_input_tokens"] == 17
        assert {q["status"] for q in record["questions"]} == {"unanswered"}
        assert all(q["zh"] in calls[0]["system_prompt_override"] for q in t["questions"])
        assert (
            focus._cache_key(rec, REF, t) in drafts._state(sid, mid)["pages"]["1"]["focus_receipts"]
        )
        asyncio.run(upgrade.drive())
        assert len(calls) == 1
        return
    json_store.atomic_write_object(dest, {"cache_key": key, "delivery": "unknown"})
    asyncio.run(upgrade.scan())
    held = upgrade.status()["plan"]
    assert held["max_calls"] == 0 and held["materials"][0]["unknown_delivery"] == 1
    reply = json.dumps(
        {
            "kind": "chart",
            "objects": [{"id": "axis", "label": "Cycle", "bbox": [0.1, 0.1, 0.9, 0.2]}],
            "relations": [],
            "values": [],
            "uncertainties": ["interval endpoints are unclear"],
        }
    )
    json_store.atomic_write_object(
        dest, {"cache_key": key, "text": reply, "text_digest": prep._digest(reply)}
    )
    asyncio.run(upgrade.scan())
    assert upgrade.status()["plan"]["max_calls"] == 0
    (result,) = drafts.current_figures(sid, mid, drafts._state(sid, mid))
    assert result["objects"][0]["label"] == "Cycle"
    before = drafts.view(sid, mid)["revision"]
    asyncio.run(upgrade.scan())
    assert drafts.view(sid, mid)["revision"] == before


def test_cdx_checks_valence_fragment_and_terminal_hydrogens():
    def obj(tag, oid, body=b""):
        return struct.pack("<HI", tag, oid) + body + b"\0\0"

    def prop(tag, value):
        return struct.pack("<HHI", tag, 4, value)

    def graph(h):
        atoms = b"".join(
            obj(0x8004, i, prop(0x042B, h) if i == 1 else b"") for i in (1, 2, 3, 4, 5)
        )
        bonds = b"".join(
            obj(0x8005, 10 + i, prop(0x0604, a) + prop(0x0605, b) + prop(0x0600, k))
            for i, (a, b, k) in enumerate([(1, 2, 1), (2, 3, 2), (2, 4, 1), (4, 5, 2)])
        )
        return (
            b"VjCD0100\x04\x03\x02\x01" + bytes(16) + obj(0x8003, 99, atoms + bonds) + bytes(1024)
        )

    assert "甲基" in chemistry.describe(graph(3))[0]
    assert chemistry.describe(graph(2)) is None
    assert chemistry.describe(graph(3)[:-8] + b"stray") is None


def test_question_contract_and_reading_separate_dates_shapes_and_positions():
    from deeptutor.subjects import courseware_focus_evidence as evidence

    qs = evidence.questions(
        "image_comparison",
        {
            "objects": [
                {"label": "panel A", "bbox": [0.01, 0.1, 0.49, 0.7]},
                {"label": "panel B", "bbox": [0.5, 0.1, 0.99, 0.7]},
            ]
        },
    )
    with pymupdf.open() as doc:
        page = doc.new_page(width=400, height=200)
        page.insert_text((20, 100), "1998")
        page.insert_text((265, 100), "2018")

        def entry(label, shift=0):
            box = page.search_for(label)[0]
            return {
                "label": label,
                "bbox": [box.x0 / 400, box.y0 / 200 - shift, box.x1 / 400, box.y1 / 200 - shift],
            }

        reading = {
            "question_id": "panel_dates",
            "observations": [{"before": entry("1998"), "after": entry("2018", 0.06)}],
        }
        raw = {
            "answers": [
                reading,
                {
                    "question_id": "visible_change",
                    "observations": [{"before_shape": entry("1998"), "after_shape": entry("2018")}],
                },
            ],
            "relations": [{"description": "invented because of dates"}],
        }
        review = evidence.assess(json.dumps(raw), "image_comparison", page, [0, 0, 1, 1], qs)
        assert [q["status"] for q in review["questions"]] == ["answered", "unanswered"]
        assert len(review["claims"]) == 1 and review["claims"][0]["location_status"] == "review"
        assert [e["verified"] for e in review["claims"][0]["evidence"]] == [True, False]
        sent = evidence.prompt("image_comparison", qs)
        assert all(q["zh"] in sent and q["text"] in sent for q in qs)
        assert "1998" not in sent and "2018" not in sent


def test_peak_order_is_question_scoped_and_confined_to_one_panel():
    from deeptutor.subjects import courseware_focus_evidence as evidence

    panel = {"label": "Top", "bbox": [0.1, 0.1, 0.8, 0.4]}
    peaks = [
        {"label": "S" + str(i), "bbox": [x, 0.15, x + 0.02, 0.2]}
        for i, x in enumerate((0.2, 0.4, 0.6))
    ]

    parents = {
        "objects": [
            {"label": "Upper panel", "bbox": panel["bbox"]},
            *[{"label": p["label"] + " curve", "bbox": p["bbox"]} for p in peaks],
        ]
    }
    targets = evidence.questions("series_order", parents)

    def review(peaks):
        raw = {
            "answers": [
                {
                    "question_id": "peak_order",
                    "observations": [{"panel": panel, "peaks": peaks}],
                    "conclusion": "another unrelated curve stays inside the other panel's plateau",
                }
            ]
        }
        return evidence.assess(json.dumps(raw), "series_order", None, [0, 0, 1, 1], targets)

    result = review(peaks)
    assert result["questions"][0]["status"] == "answered" and len(result["claims"]) == 1
    assert (
        "plateau" not in str(result["claims"])
        and result["claims"][0]["location_status"] == "review"
    )
    assert review(peaks[:2])["questions"][0]["status"] == "partial"
    assert review(list(reversed(peaks)))["questions"][0]["status"] == "unanswered"
    filtered = review(peaks + [{"label": "other", "bbox": [0.7, 0.8, 0.8, 0.9]}])
    assert filtered["questions"][0]["status"] == "partial"
    claim, = filtered["claims"]
    quote = claim.pop("source_quote")
    assert "other" in quote["context"] and "other" not in str(quote["spans"])
    assert claim["text"] == "S0 → S1 → S2" and "other" not in str(claim)


def test_map_without_compass_only_permits_page_direction():
    from deeptutor.subjects import courseware_focus_evidence as evidence

    def read(direction):
        a = {"label": "A", "bbox": [0.1, 0.3, 0.2, 0.4]}
        b = {"label": "B", "bbox": [0.7, 0.3, 0.8, 0.4]}
        raw = {
            "answers": [
                {
                    "question_id": "land_land",
                    "observations": [
                        {
                            "feature": a,
                            "reference": b,
                            "direction": {"label": direction, "bbox": [0.1, 0.3, 0.8, 0.4]},
                        }
                    ],
                }
            ]
        }
        return evidence.assess(
            json.dumps(raw), "map_labels", None, [0, 0, 1, 1], evidence.questions("map_labels")
        )

    assert len(read("left")["claims"]) == 1
    assert not read("west")["claims"] and not read("right")["claims"]
    assert not evidence.assess(
        '{"answers":[', "map_labels", None, [0, 0, 1, 1], evidence.questions("map_labels")
    )["claims"]


def test_arrow_must_match_two_scale_values_and_one_line():
    from deeptutor.subjects import courseware_focus_evidence as evidence

    with pymupdf.open() as doc:
        page = doc.new_page(width=200, height=100)
        page.draw_line((40, 40), (140, 40))
        page.insert_text((32, 55), "0.4")
        page.insert_text((132, 55), "0.8")
        a = {"label": "0.4 s", "bbox": [0.175, 0.38, 0.225, 0.43]}
        b = {"label": "0.8 s", "bbox": [0.675, 0.38, 0.725, 0.43]}
        ctx = evidence.PageEvidence(page, [0, 0, 1, 1])
        assert ctx.arrow(a, b)
        assert not ctx.arrow({**a, "bbox": [0.12, 0.38, 0.17, 0.43]}, b)
        assert not ctx.arrow({**a, "label": "0.3 s"}, b)


def test_grid_needs_exact_row_legend_fills_and_ticks():
    from deeptutor.subjects import courseware_focus_evidence as evidence

    with pymupdf.open() as doc:
        page = doc.new_page(width=200, height=100)
        page.insert_text((8, 47), "Alpha", fontsize=9)
        page.insert_text((141, 88), "Open", fontsize=9)
        page.insert_text((57, 23), "10", fontsize=8)
        page.insert_text((97, 23), "20", fontsize=8)
        for x in (60, 80):
            page.draw_rect((x, 36, x + 20, 50), color=None, fill=(0.3, 0.3, 0.3))
        page.draw_rect((128, 81, 138, 88), color=None, fill=(0.3, 0.3, 0.3))
        labels = {
            "row": {"label": "Alpha", "bbox": [0.035, 0.33, 0.18, 0.51]},
            "swatch": {"label": "Open", "bbox": [0.62, 0.76, 0.9, 0.94]},
            "start": {"label": "10", "bbox": [0.28, 0.35, 0.32, 0.51]},
            "end": {"label": "20", "bbox": [0.48, 0.35, 0.52, 0.51]},
        }
        qs = evidence.questions("cell_grid")

        def check():
            raw = json.dumps(
                {"answers": [{"question_id": "row_interval", "observations": [labels]}]}
            )
            return evidence.assess(raw, "cell_grid", page, [0, 0, 1, 1], qs)["claims"][0]

        assert check()["location_status"] == "verified"
        labels["swatch"]["label"] = "Closed"
        assert check()["location_status"] == "review"


def test_photo_palette_and_dates_do_not_answer_visible_morphology():
    from deeptutor.subjects import courseware_focus_evidence as evidence

    for left, right in [
        ("blue", "red"),
        ("February 1989", "June 2009"),
        ("left image", "right panel"),
    ]:
        row = {
            "before_shape": {"label": left, "bbox": [0.01, 0.1, 0.4, 0.5]},
            "after_shape": {"label": right, "bbox": [0.52, 0.1, 0.92, 0.5]},
        }
        raw = json.dumps({"answers": [{"question_id": "visible_change", "observations": [row]}]})
        review = evidence.assess(
            raw, "image_comparison", None, [0, 0, 1, 1], evidence.questions("image_comparison")
        )
        assert review["claims"] == [] and review["questions"][1]["status"] == "unanswered"


def test_restores_only_bound_archived_failure_without_resending(
    wb_client, wb_subject, no_worker, tmp_path
):
    sid = wb_subject.subject_id
    with pymupdf.open() as doc:
        _grid(doc.new_page())
        original = doc.tobytes()
    mid = _upload(
        wb_client, wb_subject, [("archive.pdf", original, "application/pdf")], kind="ppt"
    )[0]["material_id"]
    rec = material_reader.get_material(sid, mid)[1]
    path, info = prep.reference_pdf(sid, rec)
    drafts.begin(sid, rec, total_pages=1)
    drafts.record_page(
        sid,
        mid,
        source_revision=rec["revision"],
        source_sha256=rec["sha256"],
        physical_page=1,
        text="archive",
        status="success",
        slide_id=None,
        evidence={"pdf_sha256": info["pdf_sha256"]},
    )
    image = hashlib.sha256(
        document_visual._pdf_page_png(path, page=1, bbox=[0, 0, 1, 1])[0]
    ).hexdigest()
    t = dict(
        file="archive.pdf",
        page=1,
        source_page=1,
        slide_id=None,
        bbox=[0, 0, 1, 1],
        pdf_sha256=info["pdf_sha256"],
        image_sha256=image,
        question="cell_grid",
        tested_source_sha256=rec["sha256"],
    )
    prompt = focus._prompt(t)
    req = dict(
        source="archive.pdf",
        page=1,
        bbox=t["bbox"],
        image_sha256=image,
        question="cell_grid",
        original_sha256=rec["sha256"],
        system_prompt=prompt,
        system_prompt_sha256=hashlib.sha256(prompt.encode()).hexdigest(),
        user_prompt="Describe the visible figure from page 1.",
    )
    manifest = tmp_path / "archive-manifest.json"
    responses = tmp_path / "archive-responses.json"
    manifest.write_text(json.dumps({"requests": [req]}))
    responses.write_text(
        json.dumps(
            [
                {
                    "source": "archive.pdf",
                    "page": 1,
                    "image_sha256": image,
                    "text": '{"answers":',
                    "truncated": True,
                    "actual_output_tokens": 100,
                    "usage_source": "provider_reported",
                }
            ]
        )
    )

    def digest(path):
        return hashlib.sha256(path.read_bytes()).hexdigest()

    kwargs = dict(
        manifest_path=manifest,
        manifest_sha256=digest(manifest),
        responses_path=responses,
        responses_sha256=digest(responses),
        original_path=path,
    )
    state = drafts._state(sid, mid)
    key = focus._cache_key(rec, REF, t)
    with pytest.raises(WorkbenchError):
        focus.restore_archived_receipt(sid, rec, t, REF, **kwargs, apply=True)
    state["pages"]["1"]["focus_receipts"] = {key: "failed"}
    drafts._save(sid, mid, state)
    dry = focus.restore_archived_receipt(sid, rec, t, REF, **kwargs)
    assert dry["reason"] == "truncated" and dry["claims"] == [] and not dry["changed"]
    assert "focus_reviews" not in drafts._state(sid, mid)["pages"]["1"]
    assert focus.restore_archived_receipt(sid, rec, t, REF, **kwargs, apply=True)["changed"]
    assert not focus.restore_archived_receipt(sid, rec, t, REF, **kwargs, apply=True)["changed"]
    old = drafts._state(sid, mid)
    saved = old["pages"]["1"]["focus_reviews"][key]
    saved.pop("assessment_origin")
    saved.pop("wire_prompt")
    saved["questions"] = [{"id": "arrow_interval", "status": "partial"}]
    drafts._save(sid, mid, old)
    migrated = focus.restore_archived_receipt(sid, rec, t, REF, **kwargs, apply=True)
    assert migrated["changed"] and migrated["wire_prompt"]["system"] == prompt
    assert not focus.restore_archived_receipt(sid, rec, t, REF, **kwargs, apply=True)["changed"]
    updated = drafts._state(sid, mid)
    assert list(updated["pages"]["1"]["archived_question_history"][key].values()) == [
        [{"id": "arrow_interval", "status": "partial"}]
    ]
    updated["pages"]["1"]["focus_reviews"][key]["receipt_sha256"] = "b" * 64
    drafts._save(sid, mid, updated)
    with pytest.raises(WorkbenchError):
        focus.restore_archived_receipt(sid, rec, t, REF, **kwargs, apply=True)

    with pytest.raises(WorkbenchError):
        focus.restore_archived_receipt(
            sid, rec, {**t, "file": "unrelated.pdf"}, REF, **kwargs, apply=True
        )
    responses.write_text("[]")
    with pytest.raises(WorkbenchError):
        focus.restore_archived_receipt(sid, rec, t, REF, **kwargs, apply=True)


def test_focus_failed_receipt_keeps_usage_reason_and_never_resends(
    wb_client, wb_subject, no_worker, monkeypatch
):
    sid = wb_subject.subject_id
    with pymupdf.open() as doc:
        _grid(doc.new_page())
        original = doc.tobytes()
    mid = _upload(wb_client, wb_subject, [("focus.pdf", original, "application/pdf")], kind="ppt")[
        0
    ]["material_id"]
    rec = material_reader.get_material(sid, mid)[1]
    _, info = prep.reference_pdf(sid, rec)
    drafts.begin(sid, rec, total_pages=1)
    drafts.record_page(
        sid,
        mid,
        source_revision=rec["revision"],
        source_sha256=rec["sha256"],
        physical_page=1,
        text="Figure 1. Cycle intervals",
        status="success",
        slide_id=None,
        evidence={"pdf_sha256": info["pdf_sha256"]},
    )
    monkeypatch.setattr(
        upgrade, "_model", lambda: {"ref": REF, "recipient": "local.test", "model": "fixture"}
    )
    monkeypatch.setattr(upgrade, "_busy", lambda *args: False)
    from deeptutor.subjects import document_auto_repair

    monkeypatch.setattr(document_auto_repair, "_model_ref", lambda: REF)
    monkeypatch.setattr(document_visual, "resolve_model_ref", lambda r: {"runtime": {}})
    sent = []

    async def truncate(**kwargs):
        kwargs["on_wire_send"]()
        sent.append(1)
        return {
            "text": '{"answers":[',
            "truncated": True,
            "actual_input_tokens": 16,
            "actual_output_tokens": 31,
            "usage_source": "provider_reported",
        }

    monkeypatch.setattr(document_visual, "_call_vision", truncate)
    asyncio.run(upgrade.scan())
    plan = upgrade.status()["plan"]
    t = plan["materials"][0]["focus_targets"][0]
    upgrade.control(
        "approve", plan["digest"], max_calls=1, max_input_tokens=4096, max_output_tokens=4096
    )
    asyncio.run(upgrade.drive())
    row = drafts._state(sid, mid)["pages"]["1"]
    key = focus._cache_key(rec, REF, t)
    assert "focus_reviews" in row, (
        sent,
        upgrade.status()["run"].get("status"),
        upgrade.status()["run"].get("errors"),
        len(plan["materials"][0]["targets"]),
        plan["max_calls"],
    )
    assert row["focus_reviews"][key]["wire_status"] == "received"
    assert row["focus_reviews"][key]["usage"]["actual_output_tokens"] == 31
    assert row["focus_reviews"][key]["reason"] == "truncated"
    assert prep._cached_reading(prep._reading_path(key), key) == ("failed", "", "truncated")
    from deeptutor.subjects.courseware_receipt_recovery import focus_diagnostics

    inspected = focus_diagnostics(sid, mid, 1, key)
    assert inspected["status"] == "truncated" and inspected["raw"] == '{"answers":['
    assert inspected["raw_sha256"] == row["focus_reviews"][key]["incomplete_sha256"]
    assert not drafts.current_figures(sid, mid, drafts._state(sid, mid))
    asyncio.run(upgrade.scan())
    assert upgrade.status()["plan"]["max_calls"] == 0 and sent == [1]


def test_partial_human_figure_decision_preserves_remaining_reread(wb_client, wb_subject, no_worker):
    sid = wb_subject.subject_id
    with pymupdf.open() as doc:
        _grid(doc.new_page())
        original = doc.tobytes()
    mid = _upload(
        wb_client, wb_subject, [("selected.pdf", original, "application/pdf")], kind="ppt"
    )[0]["material_id"]
    rec = material_reader.get_material(sid, mid)[1]
    path, info = prep.reference_pdf(sid, rec)
    drafts.begin(sid, rec, total_pages=1)
    drafts.record_page(
        sid,
        mid,
        source_revision=rec["revision"],
        source_sha256=rec["sha256"],
        physical_page=1,
        text="Figure 1. Cycle intervals",
        status="success",
        slide_id=None,
        evidence={"pdf_sha256": info["pdf_sha256"]},
    )
    bbox = [0, 0, 1, 1]
    pix = hashlib.sha256(document_visual._pdf_page_png(path, page=1, bbox=bbox)[0]).hexdigest()
    parent = figures.validate_reply(
        {
            "kind": "chart",
            "uncertainties": ["intervals unclear"],
            "objects": [],
            "values": [],
            "relations": [],
        },
        source_sha256=rec["sha256"],
        page=1,
        bbox=bbox,
        image_sha256=pix,
    )
    parent["review_question"] = "cell_grid"
    figures.write_result(sid, mid, parent)
    state = drafts._state(sid, mid)
    fid = parent["figure_id"]
    saved = {
        "revision": parent["revision"],
        "claim_reviews": {"other-claim": {"text": "Human reading", "action": "adopt_claim"}},
    }
    state["edits"] = {"1": {"figures": {fid: saved}}}
    drafts._save(sid, mid, state)
    pending, _ = focus.targets(sid, rec, state, {"pages": [{"page": 1, "figures": [parent]}]}, REF)
    t = next(t for t in pending if t["parent_id"] == fid)
    key = focus._cache_key(rec, REF, t)
    raw = json.dumps(
        {
            "answers": [
                {
                    "question_id": "row_interval",
                    "observations": [],
                    "uncertainty": "colour is clipped",
                }
            ]
        }
    )
    dest = prep._reading_path(key)
    json_store.make_directory(dest.parent)
    json_store.atomic_write_object(
        dest, {"cache_key": key, "text": raw, "text_digest": prep._digest(raw)}
    )
    assert (
        asyncio.run(
            focus.execute(sid, rec, t, None, "offline", REF, lambda: False, allow_send=False)
        )
        == "unanswered"
    )
    after = drafts._state(sid, mid)
    assert after["edits"]["1"]["figures"][fid] == saved
    assert drafts.current_figures(sid, mid, after)[0]["revision"] == parent["revision"]
    from deeptutor.subjects import courseware_figure_recovery

    assert len(courseware_figure_recovery.alternatives(sid, mid, parent)) == 1
    assert (
        asyncio.run(
            focus.execute(sid, rec, t, None, "offline", REF, lambda: False, allow_send=False)
        )
        == "unanswered"
    )
    assert len(courseware_figure_recovery.alternatives(sid, mid, parent)) == 1


def test_bounded_map_names_are_questions_not_expected_directions():
    from deeptutor.subjects import courseware_focus_evidence as evidence

    names = [
        "Gold Sea",
        "Pink Island",
        "Teal Lake",
        "Place east of lake",
        "Compass",
        "North Town",
        *["Town " + str(i) for i in range(35)],
    ]
    parent = {
        "bbox": [0, 0, 1, 1],
        "objects": [
            {"label": name, "id": "obj" + str(i), "bbox": [0.1, 0.1, 0.4, 0.2]}
            for i, name in enumerate(names)
        ],
    }
    water, land = evidence.questions("map_labels", parent)
    assert water["participants"] == ["Gold Sea", "Teal Lake"] and len(land["participants"]) <= 4
    assert "east of lake" not in str(water) + str(land)
    assert all(n in water["text"] and n in water["zh"] for n in water["participants"])


def test_printed_function_legend_only_requests_peak_comparison_when_asked():
    fig = {
        "kind": "chart",
        "status": "partial",
        "bbox": [0, 0, 1, 1],
        "uncertainties": ["curves overlap"],
        "legends": [{"label": "solid", "formula": "sin(x)"}],
        "objects": [{"label": f"Curve {n}"} for n in range(3)],
    }
    assert not list(focus._review_goals(fig, "The solid line represents the printed function."))
    assert list(focus._review_goals(fig, "Compare the peak order on this plot.")) == [
        ("series_order", fig["bbox"])
    ]


def test_date_roles_do_not_equate_panel_order_with_time_or_swap_captions():
    from deeptutor.subjects import courseware_focus_evidence as evidence

    with pymupdf.open() as doc:
        page = doc.new_page(width=400, height=200)
        for x, year in [(20, "2020"), (80, "2002"), (260, "1990")]:
            page.insert_text((x, 100), year)
        qs = evidence.questions(
            "image_comparison",
            {
                "objects": [
                    {"label": "Panel A", "bbox": [0.01, 0.1, 0.48, 0.8]},
                    {"label": "Panel B", "bbox": [0.51, 0.1, 0.99, 0.8]},
                ]
            },
        )

        def role(year, box_for=None):
            rect = page.search_for(box_for or year)[0]
            return {
                "label": year,
                "bbox": [rect.x0 / 400, rect.y0 / 200, rect.x1 / 400, rect.y1 / 200],
            }

        def records(a, b):
            raw = json.dumps(
                {
                    "answers": [
                        {"question_id": "panel_dates", "observations": [{"before": a, "after": b}]}
                    ]
                }
            )
            return evidence.assess(raw, "image_comparison", page, [0, 0, 1, 1], qs)

        correct = records(role("2020"), role("1990"))
        assert correct["questions"][0]["status"] == "answered"
        assert (
            correct["claims"][0]["text"] == "① 2020 · ② 1990"
            and correct["claims"][0]["location_status"] == "review"
        )
        assert records(role("1990"), role("2020"))["claims"] == []
        assert records(role("2020"), role("2002"))["claims"] == []
        assert records(role("1990", "2020"), role("2020", "1990"))["claims"] == []


def test_frozen_panel_scope_checked_per_observation_and_on_old_candidate_projection():
    from deeptutor.subjects import courseware_focus_evidence as ev
    from deeptutor.subjects.courseware_figure_candidates import project

    question = {
        **ev.questions("series_order")[0],
        "participants": ["A", "B", "C"],
        "source_panel": [0, 0, 1, 0.4],
    }

    def result(y, names):
        p = {"label": "Panel", "bbox": [0, y, 1, y + 0.4]}
        peaks = [
            {"label": n, "bbox": [0.1 + i * 0.2, y + 0.05, 0.15 + i * 0.2, y + 0.1]}
            for i, n in enumerate(names)
        ]
        obs = {"panel": p, "peaks": peaks}
        return ev.assess(
            json.dumps({"answers": [{"question_id": "peak_order", "observations": [obs]}]}),
            "series_order",
            None,
            [0, 0, 1, 1],
            [question],
        ), obs

    wrong, obs = result(0.55, ["B", "C"])
    assert wrong["claims"] == [] and wrong["questions"][0]["status"] == "unanswered"
    extra, valid_obs = result(0.0, ["X", "B", "C"])
    assert extra["questions"][0]["status"] == "partial"
    assert [c["text"] for c in extra["claims"]] == ["B → C"]
    assert [a["label"] for a in extra["claims"][0]["evidence"]] == ["Panel", "B", "C"]
    assert result(0.0, ["A", "B", "C"])[0]["questions"][0]["status"] == "answered"
    partial = result(0.0, ["B", "C"])[0]
    assert partial["questions"][0]["status"] == "partial" and len(partial["claims"]) == 1
    oldrows = []
    for raw in [obs, valid_obs]:
        atoms = ev._entries(raw, ("panel", "peaks"), ev.PageEvidence(None, [0, 0, 1, 1]))
        oldrows.append(ev._claim("peak_order", ev._statement("peak_order", atoms, None), atoms))
    old = dict(version=ev.VERSION, questions=[dict(question, status="partial")], claims=oldrows)
    source = figures.validate_reply(
        None, source_sha256="1" * 64, page=1, bbox=[0, 0, 1, 1], image_sha256="2" * 64
    )
    projected = project(dict(source, focus_review=old), applicable=True)
    assert [c["text"] for c in projected["claims"]] == ["B → C"]
    assert len(old["claims"]) == 2 and "scope_version" not in old
    assert ev.recheck_stored_scope(partial) == partial


def test_physical_shapes_must_belong_to_two_requested_panels():
    from deeptutor.subjects import courseware_focus_evidence as ev

    qs = ev.questions(
        "image_comparison",
        {
            "objects": [
                {"label": "panel 1", "bbox": [0, 0, 0.45, 1]},
                {"label": "panel 2", "bbox": [0.55, 0, 1, 1]},
            ]
        },
    )

    def read(a, b, qs):
        row = {
            "before_shape": {"label": "narrow boundary", "bbox": a},
            "after_shape": {"label": "widened boundary", "bbox": b},
        }
        return ev.assess(
            json.dumps({"answers": [{"question_id": "visible_change", "observations": [row]}]}),
            "image_comparison",
            None,
            [0, 0, 1, 1],
            qs,
        )

    left, right = [0.03, 0.1, 0.13, 0.2], [0.7, 0.1, 0.8, 0.2]
    for a, b in [(right, left), (left, [0.24, 0.1, 0.34, 0.2]), (left, [0.42, 0.1, 0.6, 0.25])]:
        result = read(a, b, qs)
        assert result["claims"] == [] and result["questions"][1]["status"] == "unanswered"
    result = read(left, right, qs)
    assert (
        result["questions"][1]["status"] == "answered"
        and result["claims"][0]["location_status"] == "review"
    )
    unknown = read(left, right, ev.questions("image_comparison"))
    assert unknown["questions"][1]["status"] == "partial" and len(unknown["claims"]) == 1


@pytest.fixture
def scope_sheet(wb_client, wb_subject, no_worker, monkeypatch):
    from deeptutor.api.routers import courseware
    from deeptutor.subjects import document_auto_repair

    sid = wb_subject.subject_id
    wb_client.app.include_router(courseware.router, prefix="/api/v1/subjects")
    caption = "Compare the peak order of these curves."
    with pymupdf.open() as doc:
        page = doc.new_page()
        page.insert_text((45, 45), caption)
        pdf = doc.tobytes()
    mid = _upload(wb_client, wb_subject, [("compare.pdf", pdf, "application/pdf")], kind="ppt")[0][
        "material_id"
    ]
    rec = material_reader.get_material(sid, mid)[1]
    path, info = prep.reference_pdf(sid, rec)
    drafts.begin(sid, rec, total_pages=1)
    drafts.record_page(
        sid,
        mid,
        source_revision=rec["revision"],
        source_sha256=rec["sha256"],
        physical_page=1,
        text=caption,
        status="success",
        slide_id=None,
        evidence={"pdf_sha256": info["pdf_sha256"], "figure_inventory_version": 2},
    )
    frame = [0, 0, 1, 1]
    pix = hashlib.sha256(document_visual._pdf_page_png(path, page=1, bbox=frame)[0]).hexdigest()
    parent = figures.validate_reply(
        {
            "kind": "chart",
            "uncertainties": ["overlapping curves"],
            "objects": [
                {"id": "panel", "label": "Upper panel", "bbox": [0, 0, 1, 0.8]},
                *[
                    {
                        "id": n.lower(),
                        "label": n + " curve",
                        "bbox": [0.05 + i * 0.3, 0.2, 0.25 + i * 0.3, 0.4],
                    }
                    for i, n in enumerate(["A", "B", "C"])
                ],
            ],
        },
        source_sha256=rec["sha256"],
        page=1,
        bbox=frame,
        image_sha256=pix,
    )
    parent["review_question"] = "series_order"
    figures.write_result(sid, mid, parent)
    monkeypatch.setattr(
        upgrade, "_model", lambda: {"ref": REF, "model": "fixture", "recipient": "local.test"}
    )
    monkeypatch.setattr(document_visual, "resolve_model_ref", lambda r: {"runtime": {}})
    monkeypatch.setattr(document_auto_repair, "_model_ref", lambda: REF)
    monkeypatch.setattr(upgrade, "_busy", lambda *args: False)
    monkeypatch.setattr(
        document_visual, "_call_vision", lambda **kw: pytest.fail("unauthorized send")
    )
    asyncio.run(upgrade.scan())
    plan = upgrade.status()["plan"]
    (target,) = plan["materials"][0]["focus_targets"]
    assert target["questions"][0]["participants"] == ["A", "B", "C"]
    assert plan["max_calls"] == 1

    def change(digest, names, **more):
        body = dict(
            digest=digest,
            material_subject_id=sid,
            material_id=mid,
            page=1,
            image_sha256=pix,
            question="series_order",
            question_id="peak_order",
            participants=names,
        )
        return wb_client.post(
            f"/api/v1/subjects/{sid}/courseware-upgrade/focus-scope", json={**body, **more}
        )

    return sid, rec, parent, plan, target, change


def test_scope_change_is_local_and_only_the_new_scope_can_be_authorized(scope_sheet, monkeypatch):
    sid, rec, parent, initial, target, change = scope_sheet
    original = initial["digest"]
    mid = rec["material_id"]
    before = drafts.view(sid, mid)["revision"]
    for names, extra in [
        (["A"], {}),
        (["A", "A"], {}),
        (["A", "unlisted"], {}),
        (["A", "B"], {"image_sha256": "1" * 64}),
        (["A", "B"], {"question_id": "row_interval"}),
    ]:
        assert change(original, names, **extra).status_code >= 400
    assert upgrade.status()["plan"]["digest"] == original
    first = change(original, ["C", "A"])
    assert first.status_code == 200, first.text
    narrowed = first.json()["plan"]
    t = narrowed["materials"][0]["focus_targets"][0]
    (q,) = t["questions"]
    assert q["participants"] == ["A", "C"] and q["participant_options"] == ["A", "B", "C"]
    assert "A, C" in q["text"] and "A, C" in q["zh"]
    assert focus._cache_key(rec, REF, t) != focus._cache_key(rec, REF, target)
    assert change(narrowed["digest"], ["C", "A"]).json()["plan"]["digest"] == narrowed["digest"]
    asyncio.run(upgrade.scan())
    assert upgrade.status()["plan"]["digest"] == narrowed["digest"]
    full = change(narrowed["digest"], ["A", "C", "B"]).json()["plan"]
    assert full["digest"] not in {narrowed["digest"], original}
    assert full["materials"][0]["focus_targets"][0]["questions"] == target["questions"]
    plan = change(full["digest"], ["B", "C"]).json()["plan"]
    assert all(
        plan[k] == initial[k] for k in ["max_calls", "max_input_tokens", "max_output_tokens"]
    )
    for old in [original, narrowed["digest"], full["digest"]]:
        with pytest.raises(WorkbenchError):
            upgrade.control("approve", old)
    assert drafts.view(sid, mid)["revision"] == before and not upgrade.status()["run"]
    calls = []

    async def reply(**args):
        args["on_wire_send"]()
        calls.append(args)
        return {
            "text": json.dumps(
                {
                    "answers": [
                        {
                            "question_id": "peak_order",
                            "observations": [],
                            "uncertainty": "not legible",
                        }
                    ]
                }
            ),
            "actual_input_tokens": 11,
            "actual_output_tokens": 21,
            "usage_source": "provider_reported",
        }

    monkeypatch.setattr(document_visual, "_call_vision", reply)
    upgrade.control(
        "approve",
        plan["digest"],
        max_calls=1,
        max_input_tokens=prep.RESERVED_INPUT,
        max_output_tokens=prep.MAX_SINGLE_OUTPUT,
    )
    assert change(plan["digest"], ["A", "B"]).status_code == 409
    asyncio.run(upgrade.drive())
    asyncio.run(upgrade.drive())
    assert len(calls) == 1
    (actual,) = json.loads(calls[0]["system_prompt_override"].rsplit("\n", 1)[1])
    expected = plan["materials"][0]["focus_targets"][0]["questions"][0]
    assert actual["participants"] == ["B", "C"] and "participant_options" not in actual
    assert actual["text"] == expected["text"] and actual["zh"] == expected["zh"]
    assert upgrade.status()["usage"]["wire_calls"] == 1


@pytest.mark.parametrize("mode", ["cache", "unknown", "source_changed", "manual"])
def test_scope_change_verifies_exact_cache_unknown_and_edit(scope_sheet, mode):
    sid, rec, parent, initial, t, change = scope_sheet
    mid = rec["material_id"]
    if mode in {"unknown", "cache"}:
        other = dict(
            t,
            questions=focus.evidence.with_participants(t["questions"], {"peak_order": ["B", "C"]}),
        )
        key = focus._cache_key(rec, REF, t if mode == "unknown" else other)
        dest = prep._reading_path(key)
        json_store.make_directory(dest.parent)
        payload = {"cache_key": key}
        if mode == "unknown":
            payload["delivery"] = "unknown"
        else:
            raw = json.dumps(
                {
                    "answers": [
                        {
                            "question_id": "peak_order",
                            "observations": [],
                            "uncertainty": "not legible",
                        }
                    ]
                }
            )
            payload.update(text=raw, text_digest=prep._digest(raw))
        json_store.atomic_write_object(dest, payload)
    else:
        state = drafts._state(sid, mid)
        if mode == "manual":
            state["edits"] = {"1": {"figures": {parent["figure_id"]: {"action": "exclude"}}}}
        else:
            state["source_revision"] += "-updated"
        drafts._save(sid, mid, state)
    answer = change(initial["digest"], ["B", "C"])
    if mode != "cache":
        assert answer.status_code >= 400 and upgrade.status()["plan"]["digest"] == initial["digest"]
        return
    changed = answer.json()["plan"]
    assert changed["max_calls"] == changed["max_input_tokens"] == changed["max_output_tokens"] == 0
    assert changed["historical_estimate"]["figure"]["targets"] == 0
    asyncio.run(upgrade.scan())
    assert key in drafts._state(sid, mid)["pages"]["1"]["focus_reviews"]
    assert upgrade.status()["plan"]["max_calls"] == 0 and not upgrade.status()["run"]


@pytest.mark.parametrize(
    "goal,object_ids,names,question_id,selected",
    [
        (
            "cell_grid",
            ["row_first", "row_second"],
            ["Ventricular", "Atrial"],
            "row_interval",
            "Ventricular",
        ),
        ("map_labels", ["a", "b"], ["Coral Sea", "Tasman Sea"], "land_water", "Tasman Sea"),
    ],
)
def test_focused_row_and_map_subsets_remain_local_until_authorization(
    goal, object_ids, names, question_id, selected
):
    ev = focus.evidence
    source = {
        "bbox": [0, 0, 1, 1],
        "objects": [
            {"id": key, "label": name, "bbox": [0, 0, 0.4, 0.4]}
            for key, name in zip(object_ids, names)
        ],
    }
    base = ev.questions(goal, source)
    scoped = ev.with_participants(base, {question_id: [selected]})
    q = next(v for v in scoped if v["id"] == question_id)
    assert q["participants"] == [selected] and sorted(q["participant_options"]) == sorted(names)
    excluded = next(n for n in names if n != selected)
    assert all(selected in q[k] and excluded not in q[k] for k in ("text", "zh"))
    wire = json.loads(ev.prompt(goal, scoped).rsplit("\n", 1)[1])
    assert next(v for v in wire if v["id"] == question_id)["participants"] == [selected]
    assert excluded not in ev.prompt(goal, scoped)
    assert next(v for v in base if v["id"] == question_id)["participants"] == sorted(names)
