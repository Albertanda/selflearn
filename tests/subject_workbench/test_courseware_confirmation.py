"""Normal authenticated draft and confirmation entry points, without a model or live catalog."""

import uuid

import pymupdf
from deeptutor.subjects import courseware_drafts as drafts, material_reader, material_text
from tests.subject_workbench.test_smoke import _upload


def course(client, subject):
    from deeptutor.api.routers import courseware

    client.app.include_router(courseware.router, prefix="/api/v1/subjects")
    sid = subject.subject_id
    root = "/api/v1/subjects/" + sid
    with pymupdf.open() as pdf:
        for text in ["a = 2", "Example without a transcription"]:
            page = pdf.new_page()
            page.insert_text((72, 72), text)
        data = pdf.tobytes()
    mid = _upload(
        client, sid, client.get(root).json()["revision"], "presentation.pdf", data, "ppt"
    )["materials"][0]["material_id"]
    rec = material_reader.get_material(sid, mid)[1]
    drafts.begin(sid, rec, total_pages=2)
    drafts.record_page(
        sid,
        mid,
        source_revision=rec["revision"],
        source_sha256=rec["sha256"],
        physical_page=1,
        text="α = 2",
        status="success",
        evidence={"native_text": "a = 2", "image_sha256": "a" * 64},
    )
    return sid, mid, rec, root + "/materials/" + mid + "/courseware-draft"


def test_confirmation_workflow(wb_client, wb_subject, no_worker):
    sid, mid, rec, base = course(wb_client, wb_subject)
    assert drafts.index_override(sid, rec, {}) == []
    got = wb_client.get(base)
    assert got.status_code == 200, got.text
    d = got.json()
    assert len(d["pages"]) == 2 and "symbol_conflict" in d["pages"][0]["issues"]
    assert wb_client.get(base + "/pages/1/image").content.startswith(b"\x89PNG")
    patch = {"expected_revision": d["revision"], "text": "a = 2", "resolve_symbol": True}
    r = wb_client.patch(base + "/pages/1", json=patch)
    assert r.status_code == 200, r.text
    assert "symbol_conflict" not in r.json()["pages"][0]["issues"]
    assert wb_client.patch(base + "/pages/1", json=patch).status_code == 409
    body = {"expected_revision": r.json()["revision"], "request_id": str(uuid.uuid4())}
    assert not wb_client.post(base + "/confirm", json=body).is_success
    body["accept_partial"] = True
    saved = wb_client.post(base + "/confirm", json=body)
    assert saved.status_code == 200, saved.text
    assert saved.json()["status"] == "partial" and [p["page"] for p in saved.json()["pending"]] == [
        2
    ]
    assert wb_client.post(base + "/confirm", json=body).json() == saved.json()
    published = material_text.resolve_material_text(sid, mid)
    blocks = drafts.index_override(sid, rec, published)
    assert [b["page"] for b in blocks] == [1, 2]
    assert blocks[0]["text"] == "a = 2" and blocks[0]["quality_status"] == "confirmed"
    from deeptutor.subjects import courseware_publication as publication
    assert publication.guarded(blocks[1]) and "缺少可辨认的正文" in blocks[1]["text"]
    assert "presentation.pdf 第 2 页" in blocks[1]["text"]
    assert published["blocks"][0]["page"] == 1
    reread = wb_client.get(base).json()
    assert reread["pages"][0]["text"] == "a = 2"


def test_scoped_upgrade_single_budget_durable_and_cancel(
    wb_client, wb_subject, no_worker, monkeypatch
):
    from deeptutor.subjects import courseware_upgrade as up
    import asyncio
    import copy

    sid, mid, rec, base = course(wb_client, wb_subject)
    recipient = {
        "recipient": "local.test",
        "model": "offline",
        "ref": {"profile_id": "fixture", "model_id": "f", "fingerprint": "x" * 64},
    }
    monkeypatch.setattr(up, "_model", lambda: recipient)
    monkeypatch.setattr(up, "_busy", lambda *args: False)
    asyncio.run(up.scan())
    plan = up.status()["plan"]
    assert plan["max_calls"] == 1 and plan["materials"][0]["targets"] == [[2, None]]
    assert not up.status()["run"]
    order = dict(digest=plan["digest"], max_calls=1, max_input_tokens=4096, max_output_tokens=4096)
    up.control("approve", **order)
    first = up.status()["run"]["job_id"]
    up.control("approve", **order)
    up.control("pause", plan["digest"])
    asyncio.run(up.drive())
    assert up.status()["run"]["status"] == "paused"
    up.control("resume", plan["digest"])
    observed = []

    async def reader(sid, rec, **kwargs):
        observed.append(
            (sid, rec["material_id"], kwargs["ledger"].ledger_id, kwargs["authorized_targets"])
        )
        return {"state": "prepared", "reason": ""}

    monkeypatch.setattr(up.prepare, "run_material", reader)
    asyncio.run(up.drive())
    asyncio.run(up.drive())
    assert observed == [(sid, mid, first, {(2, None)})]
    assert up.status()["run"]["status"] == "complete"
    # Another authorization must bind the recipient and a fresh explicit budget.
    asyncio.run(up.scan())
    nxt = up.status()["plan"]
    assert nxt["digest"] != plan["digest"]
    invalid = copy.deepcopy(recipient)
    invalid["recipient"] = "elsewhere.test"
    monkeypatch.setattr(up, "_model", lambda: invalid)
    import pytest
    from deeptutor.subjects.workbench_errors import WorkbenchError

    with pytest.raises(WorkbenchError):
        up.control("approve", **{**order, "digest": nxt["digest"]})


def test_full_text_only_becomes_a_manual_index_source_after_confirmation(
    wb_client, wb_subject, no_worker
):
    from deeptutor.subjects import index_publications, study_extract, workbench_jobs
    import json

    sid, mid, rec, base = course(wb_client, wb_subject)

    def retrieval():
        proof = material_text.prepare_index_source(sid, rec["kb_name"], material_ids=[mid])
        return json.loads(proof["manifest"].read_text())["files"][rec["filename"]]

    def study():
        return study_extract.source_materials(sid, [mid])[0]["blocks"]

    assert retrieval()["excluded"] and not study()
    drafts.record_page(
        sid,
        mid,
        source_revision=rec["revision"],
        source_sha256=rec["sha256"],
        physical_page=2,
        status="success",
        text="Example without a transcription",
        evidence={"native_text": "Example without a transcription"},
    )
    draft = wb_client.get(base).json()
    resolved = wb_client.patch(
        base + "/pages/1",
        json={"text": "a = 2", "resolve_symbol": True, "expected_revision": draft["revision"]},
    )
    assert resolved.is_success, resolved.text
    assert not any(p["issues"] for p in resolved.json()["pages"])
    req = {"request_id": str(uuid.uuid4()), "expected_revision": resolved.json()["revision"]}
    pub = wb_client.post(base + "/confirm", json=req)
    assert pub.is_success, pub.text
    receipt = pub.json()
    assert receipt["status"] == "complete" and not receipt["indexed"]
    assert retrieval()["text"] == "a = 2\n\nExample without a transcription"
    assert [x["page"] for x in study()] == [1, 2]
    assert {x["text_revision"] for x in study()} == {receipt["text_revision"]}
    summary = index_publications.manifest_row(sid, rec)
    assert not summary["source_partial"] and summary["physical_total"] == 2
    assert all(
        j["kind"] not in {"retrieval_index", "study_index", "index_build"}
        for j in workbench_jobs.list_job_records(sid)
    )


def test_layout_reference_is_private_and_source_bound(
    wb_client, wb_subject, no_worker, monkeypatch
):
    from io import BytesIO
    from pptx import Presentation
    from deeptutor.api.routers import courseware as routes
    from deeptutor.subjects import courseware_preparation, courseware_upgrade, material_catalog

    wb_client.app.include_router(routes.router, prefix="/api/v1/subjects")
    sid = wb_subject.subject_id
    root = "/api/v1/subjects/" + sid
    slides = Presentation()
    for i in range(2):
        page = slides.slides.add_slide(slides.slide_layouts[0])
        page.shapes.title.text = "Lecture " + str(i + 1)
    buf = BytesIO()
    slides.save(buf)
    uploaded = _upload(
        wb_client,
        sid,
        wb_client.get(root).json()["revision"],
        "exported.pptx",
        buf.getvalue(),
        "ppt",
    )
    mid = uploaded["materials"][0]["material_id"]
    rec = material_catalog.find_material(sid, mid)[0]
    drafts.begin(sid, rec, total_pages=2)
    base = root + "/materials/" + mid + "/courseware-draft"
    initial = wb_client.get(base).json()["revision"]
    before = {r["material_id"] for r in material_catalog.effective_materials(sid)[0]}
    monkeypatch.setattr(courseware_upgrade, "_busy", lambda *args: False)

    def attach(count, verified):
        with pymupdf.open() as doc:
            for n in range(count):
                doc.new_page().insert_text((70, 70), "Page " + str(n + 1))
            return wb_client.post(
                base + "/layout-reference",
                files={"file": ("export.pdf", doc.tobytes(), "application/pdf")},
                data={"confirmed_order": str(verified).lower(), "expected_revision": initial},
            )

    assert not attach(2, False).is_success
    assert not attach(1, True).is_success
    resp = attach(2, True)
    assert resp.is_success, resp.text
    _, manifest = courseware_preparation.reference_pdf(sid, rec)
    assert manifest["page_count"] == 2 and len(set(manifest["slide_ids"])) == 2
    assert manifest["identity_basis"] == "user_confirmed_export_order"
    assert {r["material_id"] for r in material_catalog.effective_materials(sid)[0]}==before
    assert not attach(2, True).is_success


def test_preview_windows_keep_details_lazy_and_revisions_pinned(wb_client, wb_subject, no_worker):
    sid, mid, record, base = course(wb_client, wb_subject)
    overview = wb_client.get(base + "/summary").json()
    assert overview["total_pages"] == 2 and overview["pending_count"] > 0
    assert all(set(row) == {"page", "pending"} for row in overview["pages"])
    rev = overview["revision"]
    full = wb_client.get(base).json()
    assert full["revision"] == rev
    window = wb_client.get(base + "/window", params={"revision": rev, "offset": 0}).json()
    assert [p["text"] for p in window["pages"]] == [p["text"] for p in full["pages"]]
    assert not any("differences" in p or "candidates" in p or "figures" in p for p in window["pages"])
    detail = wb_client.get(base + "/pages/1/details", params={"revision": rev}).json()
    assert detail["differences"] == full["pages"][0]["differences"]
    assert detail["candidates"] == full["pages"][0]["candidates"]
    assert wb_client.get(base + "/window", params={"revision": "f"*64}).status_code == 409
    assert wb_client.get(base + "/pages/3/details", params={"revision": rev}).status_code == 400
    edit = {"text": "a = 2", "expected_revision": rev, "resolve_symbol": True}
    compact = wb_client.patch(base + "/pages/1?compact=true", json=edit).json()
    assert compact["revision"] != rev and "candidates" not in compact["pages"][0]
    assert wb_client.patch(base + "/pages/2", json=edit).status_code == 409
    assert wb_client.get(base + "/window", params={"revision": rev}).status_code == 409
    assert wb_client.get(base + "/pages/1/details", params={"revision": rev}).status_code == 409


def test_preview_window_boundaries_and_summary_categories():
    from deeptutor.subjects.courseware_preview import summary, page_window
    rows = [
        {"page": i, "text": str(i), "issues": (["coverage_gap"] if i%2 else ["symbol_conflict"]),
         "notices": ["layout_needs_review"] if i < 3 else [], "differences": [
             {"code": "native_formula_conflict", "quoted_text": "a", "transcript_text": "α","transcript_span":{"start":0,"end":1}}
         ] if i%2 == 0 else []}
        for i in range(1,24)
    ]
    snap = {"available": True, "revision": "a"*64, "total_pages": len(rows), "pages": rows}
    first = summary(snap, include_window=True)
    assert first["layout_pages"] == [1,2]
    assert first["gap_pages"] == list(range(1,24,2))
    assert first["critical_pages"] == list(range(2,24,2))
    pgs = lambda view: [p["page"] for p in view["pages"]]
    assert pgs(first["initial_window"]) == list(range(1,11))
    assert pgs(page_window(snap,10,False)) == list(range(11,21))
    assert pgs(page_window(snap,20,True)) == [21,22,23]
