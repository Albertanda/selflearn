"""Use distinguishable original pixels and the public review contracts."""

import asyncio
from hashlib import sha256
from io import BytesIO
from pathlib import Path
import uuid

from PIL import Image
import pytest

from deeptutor.subjects import document_batch_repair, document_visual, source_preparation
from tests.subject_workbench.test_doc_visual import _model_ref
from tests.subject_workbench.test_doc_visual import visual_catalog as visual_catalog
from tests.subject_workbench.test_doc_visual_api import wb_client as wb_client
from tests.subject_workbench.test_source_preparation import _upload


@pytest.fixture
def deck(wb_client, wb_subject):
    file = Path(__file__).resolve().parents[2] / "web/e2e/fixtures/fr03-regions.pptx"
    row = _upload(
        wb_client,
        wb_subject,
        file.name,
        file.read_bytes(),
        "application/vnd.openxmlformats-officedocument.presentationml.presentation",
        "ppt",
    )
    sid, mid = wb_subject.subject_id, row["material_id"]
    asyncio.run(source_preparation.prepare_materials(sid, [mid], operation="upload"))
    return sid, mid, f"/api/v1/subjects/{sid}/materials/{mid}"


def _job(client, base, selection, *, expected_status=202, **options):
    status = client.get(base + "/document-status").json()
    response = client.post(
        base + "/document-visual-jobs",
        json={
            "request_id": str(uuid.uuid4()),
            "base_parse_revision": "material",
            "expected_material_revision": status["material_revision"],
            "expected_effective_text_signature": status["effective_text_signature"],
            "selection": selection,
            "model_ref": _model_ref(),
            **options,
        },
    )
    assert response.status_code == expected_status, response.text
    if expected_status != 202:
        return response.json()
    job = response.json()["job"]["job_id"]
    record = client.get(base.split("/materials/")[0] + "/jobs/" + job).json()["job"]
    assert record["status"] == "completed", record
    return record


def _adopt(client, base, preview, unit, result, action="adopt_region"):
    return client.post(
        base + "/pages/review",
        json={
            "request_id": str(uuid.uuid4()),
            "expected_material_revision": preview["material_revision"],
            "expected_source_sha256": preview["source_sha256"],
            "expected_parse_revision": preview["parse_revision"],
            "expected_effective_text_signature": preview["effective_text_signature"],
            "locator": {"slide": 1},
            "action": action,
            **(
                {
                    "candidate_id": result["candidate_id"],
                    "expected_page_review_revision": unit["review_revision"],
                }
                if action == "adopt_region"
                else {}
            ),
        },
    )


def test_region_pixels_cache_compare_and_guarded_adoption(
    deck, wb_client, monkeypatch, visual_catalog
):
    sid, mid, base = deck
    calls = []

    async def vision(**kwargs):
        pixels = kwargs["image_bytes"]
        calls.append(sha256(pixels).hexdigest())
        colour = Image.open(BytesIO(pixels)).getpixel((0, 0))
        return {
            "text": "$P(A)=1/4$" if colour[:3] == (255, 255, 255) else "$CO_2+H_2O$",
            "truncated": False,
            "actual_input_tokens": 10,
            "actual_output_tokens": 5,
            "usage_complete": True,
        }

    monkeypatch.setattr(document_visual, "_call_vision", vision)
    selection = {"mode": "all_problems"}
    first = _job(wb_client, base, selection)
    assert first["document"]["target_summary"]["succeeded"] == 2, first
    assert len(set(calls)) == 2
    second = _job(wb_client, base, selection)
    assert second["document"]["target_summary"]["cache_reused"] == 2 and len(calls) == 2
    preview = wb_client.get(base + "/document-preview").json()
    unit, other = preview["units"]
    results = unit["regional_candidates"]
    assert [r["text"] for r in results] == ["$P(A)=1/4$", "$CO_2+H_2O$"]
    for i, r in enumerate(results):
        response = wb_client.get(
            base + f"/document-visual-jobs/{r['job_id']}/regions/{r['target_id']}/image"
        )
        assert (
            response.status_code == 200
            and sha256(response.content).hexdigest() == calls[i] == r["input_sha256"]
        )
        assert r["locator"] == {"slide": 1}
    accepted = _adopt(wb_client, base, preview, unit, results[0])
    assert accepted.status_code == 200, accepted.text
    assert accepted.json()["fact_eligible"] is False
    assert _adopt(wb_client, base, preview, unit, results[1]).status_code == 409
    updated = wb_client.get(base + "/document-preview").json()
    changed = updated["units"][0]
    assert changed["text"].startswith(unit["text"]) and results[0]["text"] in changed["text"]
    assert results[1]["text"] not in changed["text"] and not changed["fact_eligible"]
    assert updated["units"][1]["text"] == other["text"] and len(calls) == 2
    assert _adopt(wb_client, base, updated, changed, None, "exclude").status_code == 200
    excluded = wb_client.get(base + "/document-preview").json()
    assert _adopt(wb_client, base, excluded, excluded["units"][0], results[1]).status_code == 409


def test_sent_unknown_is_not_retried(deck, wb_client, monkeypatch, visual_catalog):
    _, _, base = deck
    calls = []

    async def vision(**kwargs):
        calls.append(kwargs["page"])
        raise TimeoutError()

    monkeypatch.setattr(document_visual, "_call_vision", vision)
    job = _job(wb_client, base, {"mode": "all_problems"})
    assert len(calls) == 2 and job["document"]["target_summary"]["unknown"] == 2
    error = _job(
        wb_client, base, {"mode": "failed", "prior_job_id": job["job_id"]}, expected_status=400
    )
    assert "没有可以安全重试" in error["detail"]
    later = _job(wb_client, base, {"mode": "all_problems"})
    assert (
        later["document"]["target_summary"]["unknown"] == 2
        and later["document"]["usage"]["model_calls"] == 0
    )
    assert len(calls) == 2


def test_batch_summary_preserves_occurrence_identity(deck, monkeypatch, visual_catalog):
    from deeptutor.subjects import document_auto_repair

    monkeypatch.setattr(document_auto_repair, "_model_ref", _model_ref)
    sid, mid, _ = deck
    targets = [r for r in document_batch_repair.summary(sid)["targets"] if r["material_id"] == mid]
    assert len(targets) == 2 and len({r["occurrence_id"] for r in targets}) == 2
    assert all(r["slide"] == 1 for r in targets)


def test_batch_two_objects_one_budget_resume(deck, wb_subject, monkeypatch, visual_catalog):
    from deeptutor.subjects import document_auto_repair, workbench_jobs
    from tests.subject_workbench.test_sd05_review import _budget, _create

    sid, _, _ = deck
    monkeypatch.setattr(document_auto_repair, "_model_ref", _model_ref)
    calls = []

    async def vision(**kwargs):
        calls.append(sha256(kwargs["image_bytes"]).hexdigest())
        return {"text": "read", "truncated": False}

    monkeypatch.setattr(document_visual, "_call_vision", vision)
    job = _create(wb_subject, _budget(1))
    asyncio.run(document_batch_repair.run_batch(sid, job))
    first = workbench_jobs.read_job(sid, job)
    assert first["metadata"]["counts"]["succeeded"] == 1, first
    next_job = document_batch_repair.resume_batch(
        sid, job, request_id=str(uuid.uuid4()), budget=_budget(2)
    )["job"]["job_id"]
    asyncio.run(document_batch_repair.run_batch(sid, next_job))
    second = workbench_jobs.read_job(sid, next_job)
    assert second["metadata"]["counts"]["succeeded"] == 2, second
    assert len(set(calls)) == len(calls) == 2


def test_pdf_two_physical_crops_independent(
    deck, wb_client, wb_subject, monkeypatch, visual_catalog
):
    import pymupdf

    from tests.subject_workbench.test_doc_recognition import _upload_one

    doc = pymupdf.open()
    pg = doc.new_page(width=320, height=220)
    pg.draw_rect((0, 0, 160, 220), color=None, fill=(1, 0, 0))
    pg.draw_rect((160, 0, 320, 220), color=None, fill=(0, 0, 1))
    pg.insert_text((10, 30), "LEFT and RIGHT bound to one source")
    mid = _upload_one(wb_client, wb_subject, name="regions.pdf", body=doc.tobytes())
    doc.close()
    asyncio.run(
        source_preparation.prepare_materials(wb_subject.subject_id, [mid], operation="upload")
    )
    colours = []

    async def vision(**kwargs):
        colour = Image.open(BytesIO(kwargs["image_bytes"])).getpixel((8, 8))[:3]
        colours.append(colour)
        return {"text": "LEFT" if colour[0] else "RIGHT", "truncated": False}

    monkeypatch.setattr(document_visual, "_call_vision", vision)
    base = f"/api/v1/subjects/{wb_subject.subject_id}/materials/{mid}"
    job = _job(
        wb_client,
        base,
        {
            "mode": "selected",
            "targets": [
                {"page": 1, "asset_id": None, "bbox": box}
                for box in ([0, 0, 0.5, 1], [0.5, 0, 1, 1])
            ],
        },
    )
    assert colours == [(255, 0, 0), (0, 0, 255)]
    assert len({row["target_id"] for row in job["document"]["targets"]}) == 2
    assert [
        r["text"]
        for r in wb_client.get(base + "/document-preview").json()["units"][0]["regional_candidates"]
    ] == ["LEFT", "RIGHT"]


def test_unavailable_pixels_never_sent(deck, wb_client, monkeypatch, visual_catalog):
    from deeptutor.subjects import visual_regions

    _, _, base = deck
    monkeypatch.setattr(visual_regions, "render", lambda *args: None)
    job = _job(wb_client, base, {"mode": "all_problems"})
    assert job["document"]["usage"]["model_calls"] == 0
    assert job["document"]["target_summary"]["unsupported"] == 2
    assert job["coverage"]["unsupported"] == 2


def test_picture_only_pptx_source_mapping_and_rotation(tmp_path):
    from zipfile import ZipFile

    from pptx import Presentation

    from deeptutor.subjects.visual_regions import _picture

    img = BytesIO()
    Image.new("RGB", (200, 150), "red").save(img, format="PNG")
    prs = Presentation()

    def add(rotation):
        slide = prs.slides.add_slide(prs.slide_layouts[6])
        picture = slide.shapes.add_picture(img, 0, 0, prs.slide_width, prs.slide_height)
        picture.rotation = rotation
        return slide

    add(0)
    add(30)
    mixed = add(0)
    mixed.shapes.add_textbox(0, 0, 50000, 50000).text = "overlay"
    clipped = add(0)
    clipped.shapes[0].top = prs.slide_height // 2
    path = tmp_path / "images.pptx"
    prs.save(path)
    with ZipFile(path) as archive:
        canvas = prs.slide_width, prs.slide_height
        assert _picture(archive, "ppt/slides/slide1.xml", canvas) == (
            "ppt/media/image1.png",
            [0.0, 0.0, 1.0, 1.0],
            [0.0, 0.0, 1.0, 1.0],
        )
        assert _picture(archive, "ppt/slides/slide2.xml", canvas) is None
        assert _picture(archive, "ppt/slides/slide3.xml", canvas) is None
        ref, bbox, crop = _picture(archive, "ppt/slides/slide4.xml", canvas)
        assert bbox == [0, 0.5, 1, 1] and crop == [0, 0, 1, 0.5]
        from deeptutor.subjects.visual_regions import render

        result = render(
            path,
            {
                "preview_ref": ref,
                "image_crop": crop,
                "source_sha256": sha256(path.read_bytes()).hexdigest(),
            },
        )
        assert Image.open(BytesIO(result)).size == (200, 75)


@pytest.fixture
def historical_prepare(wb_subject, wb_client, no_worker, tmp_path):
    """Replay an upload queued by the version before managed page drafts existed."""
    from deeptutor.subjects import courseware_drafts, workbench_indexing, workbench_jobs

    def upload(name, body):
        sid = wb_subject.subject_id
        row = _upload(
            wb_client,
            wb_subject,
            name,
            body,
            "application/vnd.openxmlformats-officedocument.presentationml.presentation",
            "ppt",
        )
        mid = row["material_id"]
        job = next(
            j
            for j in workbench_jobs.list_job_records(sid, kind="document_prepare")
            if j["source_set"][0]["material_id"] == mid
        )
        assert job["status"] == "queued" and job["metadata"]["courseware_material_ids"] == [mid]
        # This fixture sets only the persisted contract of the historical upload; the
        # production job dispatcher, shared ledger, regional renderer and HTTP reads all run.
        draft = courseware_drafts._state(sid, mid)
        assert not draft["pages"] and not draft["edits"]
        (courseware_drafts._root(sid, mid) / "draft.json").rename(tmp_path / (mid + ".json"))

        def old_schema(value):
            meta = dict(value["metadata"])
            meta.pop("courseware_material_ids")
            meta.pop("courseware_strategy")
            return {**value, "metadata": meta}

        workbench_jobs.update_job(sid, job["job_id"], mutate=old_schema)
        asyncio.run(workbench_indexing.run_index_job(sid, job["job_id"]))
        return row

    return upload


def test_historical_upload_auto_child_with_shared_ledger(
    wb_subject, wb_client, monkeypatch, visual_catalog, historical_prepare
):
    from deeptutor.subjects import document_auto_repair, workbench_jobs
    from deeptutor.subjects.learning.budget_ledger import BudgetLedger

    monkeypatch.setattr(document_auto_repair, "_model_ref", _model_ref)
    calls = []

    async def wire(**kwargs):
        calls.append(sha256(kwargs["image_bytes"]).hexdigest())
        return {"text": "sample", "truncated": False}

    monkeypatch.setattr(document_visual, "_call_vision", wire)
    file = Path(__file__).resolve().parents[2] / "web/e2e/fixtures/fr03-regions.pptx"
    record = historical_prepare(file.name, file.read_bytes())
    sid = wb_subject.subject_id
    parent = next(
        j
        for j in workbench_jobs.list_job_records(sid, kind="document_prepare")
        if j["source_set"][0]["material_id"] == record["material_id"]
    )
    auto = parent["metadata"]["auto_repair"]
    assert auto["succeeded"] == 2, auto
    assert len(calls) == len(set(calls)) == 2
    assert BudgetLedger(sid, parent["job_id"]).summary()["wire_calls"] == 2


def test_regional_candidates_preserve_manual_text(deck, wb_client, monkeypatch, visual_catalog):
    _, _, base = deck

    async def vision(**kwargs):
        return {"text": "regional addition", "truncated": False}

    monkeypatch.setattr(document_visual, "_call_vision", vision)
    _job(wb_client, base, {"mode": "all_problems"})
    before = wb_client.get(base + "/document-preview").json()
    response = wb_client.post(
        base + "/pages/review",
        json={
            "request_id": str(uuid.uuid4()),
            "expected_material_revision": before["material_revision"],
            "expected_source_sha256": before["source_sha256"],
            "expected_parse_revision": before["parse_revision"],
            "expected_effective_text_signature": before["effective_text_signature"],
            "locator": {"slide": 1},
            "action": "edit_and_confirm",
            "blocks": [{"text": "My saved manual page"}],
        },
    )
    assert response.status_code == 200, response.text
    manual = wb_client.get(base + "/document-preview").json()
    unit = manual["units"][0]
    assert _adopt(wb_client, base, manual, unit, unit["regional_candidates"][0]).status_code == 200
    saved = wb_client.get(base + "/document-preview").json()["units"][0]
    assert saved["text"] == "My saved manual page\n\nregional addition"


def test_interrupted_sent_attempt_is_not_replayed(deck, wb_client, monkeypatch, visual_catalog):
    from deeptutor.subjects import document_recognition, workbench_jobs
    from deeptutor.subjects.learning import budget_ledger

    class Deferred:
        def add_task(self, *args):
            pass

    sid, mid, base = deck
    status = wb_client.get(base + "/document-status").json()
    first = document_visual.create_visual_job(
        sid,
        mid,
        request_id=str(uuid.uuid4()),
        expected_material_revision=status["material_revision"],
        expected_effective_text_signature=status["effective_text_signature"],
        base_parse_revision="material",
        model_ref=_model_ref(),
        selection={"mode": "all_problems"},
        background_tasks=Deferred(),
    )
    jid = first["job"]["job_id"]
    meta = workbench_jobs.claim_job(sid, jid)["metadata"]
    ledger = budget_ledger.open_for_job(sid, jid, budget=meta["budget"])
    attempt = document_visual._attempt_id(jid, 0) + "-a1"
    ledger.reserve(input_tokens=50, output_tokens=128, model_id="test", units=1, attempt_id=attempt)
    ledger.mark_sent(attempt)
    workbench_jobs.complete_job(sid, jid, status="interrupted", phase="interrupted")
    recovered = workbench_jobs.read_job(sid, jid)
    retried = document_recognition.retry_parse_job(
        sid,
        jid,
        request_id=str(uuid.uuid4()),
        expected_revision=recovered["revision"],
        background_tasks=Deferred(),
    )["job"]["job_id"]
    rows = document_visual._read_visual_targets(
        sid, retried, workbench_jobs.read_job(sid, retried)["metadata"]
    )
    orig = document_visual._read_visual_targets(sid, jid, meta)
    assert [r["target_id"] for r in rows] == [orig[1]["target_id"]]
    cancelled = workbench_jobs.read_job(sid, retried)
    workbench_jobs.request_cancel(sid, retried, expected_revision=cancelled["revision"])
    asyncio.run(document_visual.run_document_visual_job(sid, retried))
    assert workbench_jobs.read_job(sid, retried)["status"] == "cancelled"
    assert ledger.summary()["wire_calls"] == 1


def test_vector_fails_closed_when_required_tools_absent(monkeypatch):
    from deeptutor.services.parsing import formula_vector_preview as adapter

    monkeypatch.setattr(adapter.shutil, "which", lambda *a, **kw: None)
    monkeypatch.setattr(
        adapter.subprocess,
        "run",
        lambda *a, **kw: pytest.fail("started executable without sandbox"),
    )
    assert adapter.rasterize(b"example", ".wmf") is None


def _colored_deck():
    from pptx import Presentation

    prs = Presentation()
    for i in range(1, 18):
        slide = prs.slides.add_slide(prs.slide_layouts[6])
        buf = BytesIO()
        Image.new("RGB", (64, 48), (i, 20, 200)).save(buf, format="PNG")
        slide.shapes.add_picture(buf, 0, 0, prs.slide_width, prs.slide_height)
    data = BytesIO()
    prs.save(data)
    return data.getvalue()


def test_seventeen_historical_slides_in_physical_order(
    wb_subject, wb_client, monkeypatch, visual_catalog, historical_prepare
):
    from deeptutor.subjects import document_auto_repair, workbench_jobs

    monkeypatch.setattr(document_auto_repair, "_model_ref", _model_ref)
    calls = []

    async def wire(**kwargs):
        calls.append(
            (kwargs["page"], Image.open(BytesIO(kwargs["image_bytes"])).getpixel((0, 0))[0])
        )
        return {"text": "source labels", "truncated": False}

    monkeypatch.setattr(document_visual, "_call_vision", wire)
    row = historical_prepare("image-slides.pptx", _colored_deck())
    parent = next(
        j
        for j in workbench_jobs.list_job_records(wb_subject.subject_id, kind="document_prepare")
        if j["source_set"][0]["material_id"] == row["material_id"]
    )
    assert calls == [(i, i) for i in range(1, 18)], parent["metadata"]["auto_repair"]
    assert parent["metadata"]["auto_repair"]["succeeded"] == 17
    base = f"/api/v1/subjects/{wb_subject.subject_id}/materials/{row['material_id']}"
    units = wb_client.get(base + "/document-preview").json()["units"]
    assert [page["slide"] for page in units] == list(range(1, 18))
    located = wb_client.get(base + "/document-preview?page=16&limit=1")
    assert located.status_code == 200
    assert [unit["slide"] for unit in located.json()["units"]] == [16]
    for page in units:
        assert not page["text"]
        assert page["regional_candidates"][0]["text"] == "source labels"


def test_new_upload_missing_canvas_keeps_actionable_draft(
    wb_subject, wb_client, monkeypatch, visual_catalog
):
    from deeptutor.api.routers import courseware
    from deeptutor.subjects import document_auto_repair, workbench_jobs

    wb_client.app.include_router(courseware.router, prefix="/api/v1/subjects")
    monkeypatch.setattr(document_auto_repair, "_model_ref", _model_ref)

    async def no_pixels(**_):
        pytest.fail("missing canvas cannot dispatch whole-page reads")

    monkeypatch.setattr(document_visual, "_call_vision", no_pixels)
    file = Path(__file__).resolve().parents[2] / "web/e2e/fixtures/fr03-regions.pptx"
    row = _upload(
        wb_client,
        wb_subject,
        file.name,
        file.read_bytes(),
        "application/vnd.openxmlformats-officedocument.presentationml.presentation",
        "ppt",
    )
    sid, mid = wb_subject.subject_id, row["material_id"]
    job = next(
        j
        for j in workbench_jobs.list_job_records(sid, kind="document_prepare")
        if mid in j["metadata"].get("courseware_material_ids", [])
    )
    assert job["metadata"]["courseware_results"][0]["reason"] == "missing_slide_canvas"
    catalog = wb_client.get(f"/api/v1/subjects/{sid}/materials/{mid}/formula-objects").json()
    assert catalog["available"] and [obj["kind"] for obj in catalog["objects"]] == [
        "omml",
        "ole_formula",
        "ole_formula",
    ]
    assert {obj["preview_ref"] for obj in catalog["objects"] if obj.get("preview_ref")} == {
        "ppt/media/preview.png",
        "ppt/media/second.png",
    }
    response = wb_client.get(f"/api/v1/subjects/{sid}/materials/{mid}/courseware-draft")
    assert response.is_success and response.json()["preparation_error"] == "missing_slide_canvas"


def test_managed_picture_slides_share_page_and_exhibit_receipt(
    wb_subject, wb_client, monkeypatch, visual_catalog
):
    import json
    from deeptutor.api.routers import courseware
    from deeptutor.subjects import document_auto_repair, workbench_jobs
    from deeptutor.subjects.learning.budget_ledger import BudgetLedger

    wb_client.app.include_router(courseware.router, prefix="/api/v1/subjects")
    monkeypatch.setattr(document_auto_repair, "_model_ref", _model_ref)
    calls = []

    async def combined(**kwargs):
        kwargs["on_wire_send"]()
        page = kwargs["page"]
        value = Image.open(BytesIO(kwargs["image_bytes"])).getpixel((0, 0))[0]
        calls.append((page, value))
        assert kwargs["bbox"] is None
        frozen = json.loads(kwargs["system_prompt_override"].split("Frozen regions: ")[1])
        assert len(frozen) == 1
        assert frozen[0]["bbox"] == [0, 0, 1, 1]
        assert frozen[0]["image_sha256"] == sha256(kwargs["image_bytes"]).hexdigest()
        exhibit = {
            "kind": "photo",
            "objects": [{"id": "field", "label": "Uniform colour swatch", "bbox": [0, 0, 1, 1]}],
            "relations": [],
            "values": [],
            "uncertainties": [],
        }
        raw = json.dumps(
            {
                "schema": "courseware-page-figures-v1",
                "transcript": f"Test swatch {page}",
                "figures": [{**frozen[0], "exhibit": exhibit}],
            }
        )
        return {
            "text": raw,
            "truncated": False,
            "actual_input_tokens": 10,
            "actual_output_tokens": 15,
            "usage_source": "provider_reported",
        }

    monkeypatch.setattr(document_visual, "_call_vision", combined)
    sid = wb_subject.subject_id
    row = _upload(
        wb_client,
        wb_subject,
        "image-slides.pptx",
        _colored_deck(),
        "application/vnd.openxmlformats-officedocument.presentationml.presentation",
        "ppt",
    )
    mid = row["material_id"]
    job = next(
        j
        for j in workbench_jobs.list_job_records(sid, kind="document_prepare")
        if mid in j["metadata"].get("courseware_material_ids", [])
    )
    assert calls == [(n, n) for n in range(1, 18)]
    assert job["metadata"]["auto_repair"]["succeeded"] == 17
    assert BudgetLedger(sid, job["job_id"]).summary()["wire_calls"] == 17
    response = wb_client.get(f"/api/v1/subjects/{sid}/materials/{mid}/courseware-draft")
    assert response.is_success
    pages = response.json()["pages"]
    assert [(p["page"], p["text"]) for p in pages] == [
        (n, f"Test swatch {n}") for n in range(1, 18)
    ]
    assert all(p["figures"][0]["delivery_status"] == "page_reading" for p in pages)
