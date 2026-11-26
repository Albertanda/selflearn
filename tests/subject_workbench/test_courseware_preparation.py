"""Exercise the normal upload worker, persistent offline replay and clean reference export."""

import asyncio
from pathlib import Path

import pymupdf

from deeptutor.subjects import (
    courseware_drafts,
    courseware_preparation as prep,
    document_auto_repair,
    document_visual,
    material_catalog,
    workbench_indexing,
    workbench_jobs,
)
from tests.subject_workbench.test_document_pairs import _upload


def test_upload_transcribes_once_and_offline_replays(wb_client, wb_subject, no_worker, monkeypatch):
    sid = wb_subject.subject_id
    ref = {"profile_id": "v", "model_id": "v", "fingerprint": "f" * 64}
    monkeypatch.setattr(document_auto_repair, "_model_ref", lambda: ref)
    monkeypatch.setattr(document_visual, "resolve_model_ref", lambda r: {"runtime": {}})
    calls = []

    async def wire(**kwargs):
        kwargs["on_wire_send"]()
        calls.append(kwargs["page"])
        return {
            "text": "Mathematics",
            "truncated": False,
            "actual_input_tokens": 10,
            "actual_output_tokens": 20,
            "usage_source": "provider_reported",
        }

    monkeypatch.setattr(document_visual, "_call_vision", wire)
    with pymupdf.open() as pdf:
        pdf.new_page().insert_text((72, 72), "Mathematics")
        pdf.new_page()
        body = pdf.tobytes()
    mid = _upload(wb_client, wb_subject, [("slides.pdf", body, "application/pdf")], kind="ppt")[0][
        "material_id"
    ]
    job = workbench_jobs.list_job_records(sid, kind="document_prepare")[0]
    assert job["metadata"]["courseware_material_ids"] == [mid]
    assert courseware_drafts._state(sid, mid)["total_pages"] == 0
    asyncio.run(workbench_indexing.run_index_job(sid, job["job_id"]))
    done = workbench_jobs.read_job(sid, job["job_id"])
    assert done["metadata"]["courseware_results"][0]["page_counts"] == {"success": 1, "blank": 1}, (
        done.get("error")
    )
    assert done["metadata"]["budget_summary"]["wire_calls"] == 1
    r = material_catalog.find_material(sid, mid)[0]
    replay = asyncio.run(
        prep.run_material(
            sid, r, ledger=None, job_id="offline", enabled=False, authorized_model_ref=ref
        )
    )
    assert replay["page_counts"] == {"cached": 1, "blank": 1} and calls == [1]
    assert not workbench_jobs.list_job_records(sid, kind="retrieval_index")


def test_export_reference_pdf_keeps_original_canvas_and_text(tmp_path):
    from deeptutor.services.parsing import pptx_page_preview as preview
    import pytest

    if not preview.tool_status()["available"]:
        pytest.skip("LibreOffice sandbox tools unavailable")
    source = Path(__file__).resolve().parents[2] / "web/e2e/fixtures/document-pairs/lecture.pptx"
    canonical = tmp_path / "clean.pdf"
    result = preview.export_reference_pdf(source, preview._sha256(source), canonical)
    assert len(result["slide_ids"]) == result["page_count"] == 3
    with pymupdf.open(canonical) as d:
        assert "Conditional probability" in d[0].get_text()
        assert all("SLPROOF" not in page.get_text() for page in d)


def test_shared_readings_never_cross_tenants_even_if_storage_root_is_identical(
    wb_runtime, tmp_path
):
    from deeptutor.multi_user.context import set_current_user, reset_current_user
    from deeptutor.multi_user.models import CurrentUser, UserScope
    from deeptutor.subjects import json_store

    scope = UserScope(kind="user", user_id="same-root", root=tmp_path / "shared-root")
    key = "a" * 64

    def as_user(uid):
        return set_current_user(CurrentUser(id=uid, username=uid, role="user", scope=scope))

    first = as_user("account-one")
    try:
        path = prep._reading_path(key)
        json_store.make_directory(path.parent)
        json_store.atomic_write_object(path, {"cache_key": key, "delivery": "unknown"})
        assert prep._cached_reading(prep._reading_path(key), key)[0] == "unknown_delivery"
    finally:
        reset_current_user(first)
    second = as_user("account-two")
    try:
        other = prep._reading_path(key)
        assert other != path and prep._cached_reading(other, key) is None
    finally:
        reset_current_user(second)


def test_interrupted_upload_resumes_same_budget_and_reuses_known_pages(
    wb_client, wb_subject, no_worker, monkeypatch
):
    from deeptutor.subjects import document_repair_recovery, document_policy
    from deeptutor.subjects.learning import budget_ledger
    from tests.subject_workbench.test_document_pairs import _pdf_bytes

    sid = wb_subject.subject_id
    ref = {"profile_id": "v", "model_id": "v", "fingerprint": "f" * 64}
    monkeypatch.setattr(document_auto_repair, "_model_ref", lambda: ref)
    monkeypatch.setattr(document_visual, "resolve_model_ref", lambda r: {"runtime": {}})
    wires = []

    async def wire(**kwargs):
        kwargs["on_wire_send"]()
        wires.append(kwargs["page"])
        return {
            "text": f"transcription {kwargs['page']}",
            "truncated": False,
            "usage_source": "provider_reported",
            "actual_input_tokens": 17,
            "actual_output_tokens": 24,
        }

    monkeypatch.setattr(document_visual, "_call_vision", wire)
    mid = _upload(
        wb_client,
        wb_subject,
        [("two.pdf", _pdf_bytes(["Page One", "Page Two"]), "application/pdf")],
        kind="ppt",
    )[0]["material_id"]
    job = workbench_jobs.list_job_records(sid, kind="document_prepare")[0]
    jid = job["job_id"]
    from deeptutor.subjects import repair_plan

    budget = repair_plan.default_budget(2, model_output_limit=4096)
    ledger = budget_ledger.BudgetLedger.open(sid, jid, budget=budget)
    rec = material_catalog.find_material(sid, mid)[0]
    asyncio.run(
        prep.run_material(
            sid,
            rec,
            ledger=ledger,
            job_id=jid,
            authorized_model_ref=ref,
            authorized_targets={(1, None)},
        )
    )
    assert wires == [1]

    def crash(j):
        return {
            **j,
            "status": "interrupted",
            "worker": None,
            "metadata": {**j["metadata"], "authorized_budget": budget},
        }

    workbench_jobs.update_job(sid, jid, mutate=crash)
    with monkeypatch.context() as m:
        m.setattr(document_policy, "snapshot", lambda _: {"enabled": False})
        asyncio.run(document_repair_recovery.recover_job(sid, workbench_jobs.read_job(sid, jid)))
        assert wires == [1]
    asyncio.run(document_repair_recovery.recover_job(sid, workbench_jobs.read_job(sid, jid)))
    after = workbench_jobs.read_job(sid, jid)
    assert after["status"] == "completed" and wires == [1, 2]
    assert after["metadata"]["budget_summary"]["wire_calls"] == 2
    assert after["metadata"]["budget_summary"]["actual_input_tokens"] == 34
    assert after["metadata"]["courseware_results"][0]["page_counts"] == {"cached": 1, "success": 1}
    asyncio.run(document_repair_recovery.recover_job(sid, after))
    assert wires == [1, 2]


def test_invalid_page_does_not_block_next_and_lost_response_protects_another_subject(
    wb_client, wb_subject, wb_subject_b, no_worker, monkeypatch
):
    from deeptutor.subjects import repair_plan
    from deeptutor.subjects.learning import budget_ledger
    from tests.subject_workbench.test_document_pairs import _pdf_bytes

    body = _pdf_bytes(["Page One", "Page Two"])
    refs = {"profile_id": "v", "model_id": "v", "fingerprint": "f" * 64}
    monkeypatch.setattr(document_auto_repair, "_model_ref", lambda: refs)
    monkeypatch.setattr(document_visual, "resolve_model_ref", lambda r: {"runtime": {}})
    render = document_visual._pdf_page_png

    def faulty(*args, **kw):
        if kw["page"] == 1:
            raise ValueError("failed to render")
        return render(*args, **kw)

    monkeypatch.setattr(document_visual, "_pdf_page_png", faulty)
    wires = []

    async def lose(**kwargs):
        kwargs["on_wire_send"]()
        wires.append(kwargs["page"])
        raise TimeoutError()

    monkeypatch.setattr(document_visual, "_call_vision", lose)
    for subject in (wb_subject, wb_subject_b):
        sid = subject.subject_id
        mid = _upload(wb_client, subject, [("slides.pdf", body, "application/pdf")], kind="ppt")[0][
            "material_id"
        ]
        jid = workbench_jobs.list_job_records(sid, kind="document_prepare")[0]["job_id"]
        ledger = budget_ledger.BudgetLedger.open(
            sid, jid, budget=repair_plan.default_budget(2, model_output_limit=4096)
        )
        rec = material_catalog.find_material(sid, mid)[0]
        res = asyncio.run(prep.run_material(sid, rec, ledger=ledger, job_id=jid))
        assert res["page_counts"] == {"unknown_delivery": 1, "failed": 1}
        assert (
            courseware_drafts._state(sid, mid)["pages"]["1"]["reason"]
            == "page_evidence_unavailable"
        )
    assert wires == [2]


def test_incomplete_responses_keep_provider_usage_and_original_diagnostics(
    wb_client, wb_subject, no_worker, monkeypatch
):
    from deeptutor.subjects import repair_plan
    from deeptutor.subjects.learning import budget_ledger
    from tests.subject_workbench.test_document_pairs import _pdf_bytes

    sid = wb_subject.subject_id
    ref = {"profile_id": "v", "model_id": "v", "fingerprint": "test-output-accounting"}
    monkeypatch.setattr(document_auto_repair, "_model_ref", lambda: ref)
    monkeypatch.setattr(document_visual, "resolve_model_ref", lambda r: {"runtime": {}})

    async def wire(**kwargs):
        kwargs["on_wire_send"]()
        if kwargs["page"] == 1:
            return {
                "text": "",
                "truncated": False,
                "usage_source": "provider_reported",
                "actual_input_tokens": 210,
                "actual_output_tokens": 0,
            }
        return {
            "text": "truncated",
            "truncated": True,
            "usage_source": "provider_reported",
            "actual_input_tokens": 222,
            "actual_output_tokens": 4096,
        }

    monkeypatch.setattr(document_visual, "_call_vision", wire)
    mid = _upload(
        wb_client,
        wb_subject,
        [("two.pdf", _pdf_bytes(["one", "two"]), "application/pdf")],
        kind="ppt",
    )[0]["material_id"]
    jid = workbench_jobs.list_job_records(sid, kind="document_prepare")[0]["job_id"]
    ledger = budget_ledger.BudgetLedger.open(
        sid, jid, budget=repair_plan.default_budget(2, model_output_limit=4096)
    )
    rec = material_catalog.find_material(sid, mid)[0]
    report = asyncio.run(prep.run_material(sid, rec, ledger=ledger, job_id=jid))
    assert report["page_counts"] == {"failed": 2}
    summary = ledger.summary()
    assert (
        summary["wire_calls"] == 2
        and summary["actual_input_tokens"] == 432
        and summary["actual_output_tokens"] == 4096
    )
    pages = courseware_drafts._state(sid, mid)["pages"]
    assert [pages[str(n)]["reason"] for n in (1, 2)] == ["empty_response", "truncated"]


def test_font_audit_marks_substitution_on_an_actual_text_run(tmp_path):
    from pptx import Presentation
    from pptx.util import Inches
    from deeptutor.services.parsing.pptx_page_preview import font_audit

    deck = Presentation()
    slide = deck.slides.add_slide(deck.slide_layouts[6])
    box = slide.shapes.add_textbox(Inches(1), Inches(1), Inches(4), Inches(1))
    run = box.text_frame.paragraphs[0].add_run()
    run.text = "text on slide"
    run.font.name = "Selflearn Uninstalled Test Font"
    source = tmp_path / "font-test.pptx"
    deck.save(source)
    result = font_audit(source, ["ppt/slides/slide1.xml"])["slides"]["ppt/slides/slide1.xml"]
    assert result["explicit"] == ["Selflearn Uninstalled Test Font"]
    assert result["status"] in {"unverified", "missing_explicit_fonts"}


import pytest


@pytest.mark.parametrize(
    "kind, additional",
    [("grounded", 0), ("wrong_pixels", 1), ("labels_only", 1), ("plain_text", 1)],
)
def test_full_page_diagram_requires_exact_source_crop_and_grounded_relations(
    wb_subject, wb_client, no_worker, monkeypatch, kind, additional
):
    import json
    from deeptutor.subjects import courseware_figures, repair_plan
    from deeptutor.subjects.learning import budget_ledger
    from tests.subject_workbench.test_courseware_figures import diagram
    from tests.subject_workbench.test_document_pairs import _pdf_bytes

    sid = wb_subject.subject_id
    ref = {"profile_id": "v", "model_id": "v", "fingerprint": "polygon"}
    monkeypatch.setattr(document_auto_repair, "_model_ref", lambda: ref)
    monkeypatch.setattr(document_visual, "resolve_model_ref", lambda r: {"runtime": {}})
    monkeypatch.setattr(
        courseware_figures, "discover", lambda *a, **k: [{"bbox": [0.1, 0.1, 0.5, 0.5]}]
    )
    calls = []

    async def wire(**kwargs):
        kwargs["on_wire_send"]()
        calls.append(kwargs["bbox"])
        exhibit = diagram()
        if kwargs["bbox"] is not None:
            text = json.dumps(exhibit)
        elif kind == "plain_text":
            text = "Only source words"
        else:
            target = json.loads(kwargs["system_prompt_override"].split("Frozen regions: ")[1])[0]
            if kind == "wrong_pixels":
                target["image_sha256"] = "0" * 64
            if kind == "labels_only":
                exhibit["relations"] = []
            text = json.dumps(
                {
                    "schema": "courseware-page-figures-v1",
                    "transcript": "Only source words",
                    "figures": [{**target, "exhibit": exhibit}],
                }
            )
        return {
            "text": text,
            "usage_source": "provider_reported",
            "actual_input_tokens": 105,
            "actual_output_tokens": 120,
        }

    monkeypatch.setattr(document_visual, "_call_vision", wire)
    mid = _upload(
        wb_client,
        wb_subject,
        [("diagram.pdf", _pdf_bytes(["Diagram"]), "application/pdf")],
        kind="ppt",
    )[0]["material_id"]
    rec = material_catalog.find_material(sid, mid)[0]
    jid = workbench_jobs.list_job_records(sid, kind="document_prepare")[0]["job_id"]
    ledger = budget_ledger.BudgetLedger.open(
        sid, jid, budget=repair_plan.default_budget(2, model_output_limit=4096)
    )
    asyncio.run(prep.run_material(sid, rec, ledger=ledger, job_id=jid))
    assert len(calls) == 1 + additional
    row = courseware_drafts._state(sid, mid)["pages"]["1"]
    assert row["versions"][row["latest"]]["text"] == "Only source words"
    figure = courseware_figures.read_results(sid, mid, rec["sha256"], 1)[0]
    assert (
        figure["status"] == "reviewable"
        and figure["relations"]
        and figure["delivery_status"] == ("success" if additional else "page_reading")
    )


@pytest.mark.parametrize("damage", ["json", "digest", "key"])
def test_corrupt_precise_receipt_holds_dispatch_on_restart_and_other_pages_continue(
    wb_client, wb_subject, no_worker, monkeypatch, damage
):
    import json
    from deeptutor.subjects import repair_plan
    from deeptutor.subjects.learning import budget_ledger
    from tests.subject_workbench.test_document_pairs import _pdf_bytes

    sid = wb_subject.subject_id
    ref = {"profile_id": "v", "model_id": "v", "fingerprint": "integrity"}
    monkeypatch.setattr(document_auto_repair, "_model_ref", lambda: ref)
    monkeypatch.setattr(document_visual, "resolve_model_ref", lambda r: {"runtime": {}})
    wires = []

    async def wire(**kwargs):
        kwargs["on_wire_send"]()
        wires.append(kwargs["page"])
        return {"text": "known", "truncated": False}

    monkeypatch.setattr(document_visual, "_call_vision", wire)
    mid = _upload(
        wb_client,
        wb_subject,
        [("two.pdf", _pdf_bytes(["one", "two"]), "application/pdf")],
        kind="ppt",
    )[0]["material_id"]
    jid = workbench_jobs.list_job_records(sid, kind="document_prepare")[0]["job_id"]
    rec = material_catalog.find_material(sid, mid)[0]
    ledger = budget_ledger.BudgetLedger.open(
        sid, jid, budget=repair_plan.default_budget(3, model_output_limit=4096)
    )
    asyncio.run(
        prep.run_material(sid, rec, ledger=ledger, job_id=jid, authorized_targets={(1, None)})
    )
    [receipt] = list(prep._reading_path("a" * 64).parent.glob("*.json"))
    data = json.loads(receipt.read_text())
    if damage == "json":
        receipt.write_text("{")
    else:
        data["text_digest" if damage == "digest" else "cache_key"] = "0" * 64
        receipt.write_text(json.dumps(data))
    after = asyncio.run(
        prep.run_material(
            sid, rec, ledger=ledger, job_id="another-authorized-job", authorized_model_ref=ref
        )
    )
    assert after["page_counts"] == {"unknown_delivery": 1, "success": 1} and wires == [1, 2]
    assert courseware_drafts._state(sid, mid)["pages"]["1"]["reason"] == "cache_corrupt"


def test_figure_only_upgrade_requires_new_page_only_consent_and_retains_exhibits(
    wb_client, wb_subject, no_worker, monkeypatch
):
    import hashlib
    import json

    from deeptutor.subjects import courseware_figures as figures, courseware_upgrade as up
    from tests.subject_workbench.test_document_pairs import _pdf_bytes

    sid = wb_subject.subject_id
    mid = _upload(
        wb_client,
        wb_subject,
        [("slides.pdf", _pdf_bytes(["visible slide"]), "application/pdf")],
        kind="ppt",
    )[0]["material_id"]
    rec = material_catalog.find_material(sid, mid)[0]
    path, info = prep.reference_pdf(sid, rec)
    courseware_drafts.begin(sid, rec, total_pages=1)
    pixels, *_ = document_visual._pdf_page_png(path, page=1, bbox=None)
    ref = {"profile_id": "v", "model_id": "v", "fingerprint": "f" * 64}
    fix = {
        "kind": "diagram",
        "objects": [],
        "relations": [],
        "values": [],
        "uncertainties": ["line not readable"],
    }
    # Also keep a pending crop. A text-only repair may not request that crop.
    saved = [
        figures.validate_reply(
            raw, source_sha256=rec["sha256"], page=1, bbox=box, image_sha256=sha * 64
        )
        for raw, box, sha in [(fix, [0.1, 0.1, 0.4, 0.4], "a"), (None, [0.6, 0.6, 0.9, 0.9], "b")]
    ]
    for figure in saved:
        figures.write_result(sid, mid, figure)
    ids = [f["figure_id"] for f in saved]
    ev = {
        "pdf_sha256": info["pdf_sha256"],
        "artifact_sha256": info["pdf_sha256"],
        "physical_page": 1,
        "image_sha256": hashlib.sha256(pixels).hexdigest(),
        "active_figure_ids": ids,
        "model_fingerprint": ref["fingerprint"],
    }
    courseware_drafts.record_page(
        sid,
        mid,
        source_sha256=rec["sha256"],
        source_revision=rec["revision"],
        physical_page=1,
        status="cached",
        text=json.dumps(fix),
        evidence=ev,
    )

    def before():
        return courseware_drafts._state(sid, mid)

    original = before()
    held = before()
    held["pages"]["1"]["status"] = "unknown_delivery"
    held_item = up._item(sid, rec, held, None)
    assert held_item["unknown_delivery"] == 1 and held_item["targets"] == []
    assert held_item["transcript_only_pages"] == []
    initial = figures.read_results(sid, mid, rec["sha256"])
    monkeypatch.setattr(up, "_busy", lambda *args: False)
    monkeypatch.setattr(up, "_model", lambda: {"ref": ref, "recipient": "local.test", "model": "v"})
    monkeypatch.setattr(document_auto_repair, "_model_ref", lambda: ref)
    monkeypatch.setattr(document_visual, "resolve_model_ref", lambda _: {"runtime": {}})
    requests = []

    async def wire(**kwargs):
        kwargs["on_wire_send"]()
        requests.append((kwargs["page"], kwargs["bbox"], kwargs["system_prompt_override"]))
        return {
            "text": "visible slide",
            "usage_source": "provider_reported",
            "actual_input_tokens": 13,
            "actual_output_tokens": 4,
        }

    monkeypatch.setattr(document_visual, "_call_vision", wire)
    # The previous combined job, a background cache scan, and old approvals
    # with only a page number cannot silently buy the new prompt.
    for args in ({}, {"enabled": False}, {"authorized_targets": {(1, None)}}):
        asyncio.run(prep.run_material(sid, rec, ledger=object(), job_id="old", **args))
    asyncio.run(up.scan())
    asyncio.run(up.drive())
    plan = up.status()["plan"]
    assert plan["max_calls"] == 1
    assert plan["materials"][0]["targets"] == [[1, None]]
    assert plan["materials"][0]["transcript_only_pages"] == [1]
    assert not requests and before() == original

    up.control(
        "approve",
        plan["digest"],
        max_calls=1,
        max_input_tokens=plan["max_input_tokens"],
        max_output_tokens=plan["max_output_tokens"],
    )
    asyncio.run(up.drive())
    assert requests == [(1, None, prep.TRANSCRIPT_ONLY_PROMPT)]
    page = before()["pages"]["1"]
    assert page["versions"][page["latest"]]["text"] == "visible slide"
    assert set(original["pages"]["1"]["versions"]) <= set(page["versions"])
    assert page["evidence"]["active_figure_ids"] == ids
    assert figures.read_results(sid, mid, rec["sha256"]) == initial
    assert up.status()["run"]["status"] == "complete"
    assert up.status()["usage"]["wire_calls"] == 1
    # Replay the authorisation and scan cache-only, without scanning/writing that figure again.
    asyncio.run(up.drive())
    asyncio.run(prep.run_material(sid, rec, ledger=None, job_id="offline", enabled=False))
    assert len(requests) == 1 and page == before()["pages"]["1"]
