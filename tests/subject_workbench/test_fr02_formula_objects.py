"""FR-02: normal upload and preview carry PPTX formula-object evidence."""

from __future__ import annotations

import asyncio
from pathlib import Path
import zipfile

from lxml import etree as ET
from pptx import Presentation
import pytest

from deeptutor.services.parsing import pptx_formula_objects
from deeptutor.subjects import source_preparation
from tests.subject_workbench.test_source_preparation import _upload


def _pptx_with_omml(tmp_path: Path) -> Path:
    prs = Presentation()
    slide = prs.slides.add_slide(prs.slide_layouts[6])
    box = slide.shapes.add_textbox(100, 100, 400, 100)
    paragraph = box.text_frame.paragraphs[0]
    paragraph.add_run().text = "Normal text before formula"
    math = ET.fromstring('''<m:oMath xmlns:m="http://schemas.openxmlformats.org/officeDocument/2006/math"><m:f><m:num><m:r><m:t>1</m:t></m:r></m:num><m:den><m:r><m:t>2</m:t></m:r></m:den></m:f></m:oMath>''')
    paragraph._p.append(math)
    slide2 = prs.slides.add_slide(prs.slide_layouts[6])
    slide2.shapes.add_textbox(100, 100, 400, 100).text = "A humanities paragraph without formulas"
    path = tmp_path / "fr02-normal.pptx"
    prs.save(path)
    return path


def test_normal_upload_writes_object_sidecar_and_preview_api(wb_client, wb_subject, tmp_path):
    path = _pptx_with_omml(tmp_path)
    row = _upload(wb_client, wb_subject, path.name, path.read_bytes(),
                  "application/vnd.openxmlformats-officedocument.presentationml.presentation", "textbook")
    asyncio.run(source_preparation.prepare_materials(
        wb_subject.subject_id, [row["material_id"]], operation="upload"
    ))
    detail, record, _rev = __import__("deeptutor.subjects.material_reader", fromlist=["get_material"]).get_material(
        wb_subject.subject_id, row["material_id"]
    )
    catalog = pptx_formula_objects.objects_for_material(wb_subject.subject_id, record)
    assert catalog and catalog["counts"]["expected"] >= 1
    preview = wb_client.get(
        f"/api/v1/subjects/{wb_subject.subject_id}/materials/{row['material_id']}/document-preview?limit=10"
    )
    assert preview.status_code == 200, preview.text
    units = preview.json()["units"]
    first = next(unit for unit in units if unit["slide"] == 1)
    assert first["formula_objects"]["expected"] >= 1
    objects = wb_client.get(
        f"/api/v1/subjects/{wb_subject.subject_id}/materials/{row['material_id']}/formula-objects"
    )
    assert objects.status_code == 200, objects.text
    # A normal upload has no adopted parse revision; the material sidecar is
    # still explicitly readable and contains the OMML occurrence.
    assert objects.json()["available"] is True
    assert any(row["kind"] == "omml" for row in objects.json()["objects"])


def test_normal_upload_minimal_pptx_with_ole_exposes_source_object(wb_client, wb_subject, tmp_path):
    from tests.services.parsing.test_fr02_pptx_objects import _pptx

    path = _pptx(tmp_path)
    row = _upload(wb_client, wb_subject, path.name, path.read_bytes(),
                  "application/vnd.openxmlformats-officedocument.presentationml.presentation", "textbook")
    asyncio.run(source_preparation.prepare_materials(
        wb_subject.subject_id, [row["material_id"]], operation="upload"
    ))
    objects = wb_client.get(
        f"/api/v1/subjects/{wb_subject.subject_id}/materials/{row['material_id']}/formula-objects"
    )
    assert objects.status_code == 200, objects.text
    body = objects.json()
    assert body["available"] is True
    assert body["counts"]["expected"] == 3
    assert any(row["kind"] == "ole_formula" and row["mtef_version"] == 5 for row in body["objects"])
    preview = wb_client.get(
        f"/api/v1/subjects/{wb_subject.subject_id}/materials/{row['material_id']}/document-preview?limit=10"
    ).json()
    unit = next(u for u in preview["units"] if u.get("slide") == 1)
    assert unit["formula_objects"]["expected"] == 2
    assert any(o["alignment"] == "missing" for o in unit["formula_objects"]["objects"])
    assert unit["fact_eligible"] is False


def test_normal_upload_minimal_pptx_with_mtef3_is_readable(wb_client, wb_subject, tmp_path):
    from tests.services.parsing.test_fr02_pptx_objects import _pptx

    path = _pptx(tmp_path, v3=True)
    row = _upload(wb_client, wb_subject, path.name, path.read_bytes(),
                  "application/vnd.openxmlformats-officedocument.presentationml.presentation", "textbook")
    asyncio.run(source_preparation.prepare_materials(
        wb_subject.subject_id, [row["material_id"]], operation="upload"
    ))
    body = wb_client.get(
        f"/api/v1/subjects/{wb_subject.subject_id}/materials/{row['material_id']}/formula-objects"
    ).json()
    assert body["available"] is True
    three = [row for row in body["objects"] if row.get("kind") == "ole_formula"]
    assert three and all(row.get("mtef_version") == 3 for row in three)
    assert all(str(row.get("render_text") or "") for row in three)
    assert all(row.get("status") == "verified" for row in three)


@pytest.mark.parametrize("cached", [False, True])
def test_pptx_candidate_seal_alignment_and_hot_cache(wb_client, wb_subject, no_worker, tmp_path, monkeypatch, cached):
    from deeptutor.services.parsing.engines.text_only.engine import TextOnlyParser
    from deeptutor.services.parsing.service import ParseService
    from deeptutor.subjects import document_state, material_reader, material_text
    from tests.services.parsing.test_fr02_pptx_objects import _placements
    from tests.subject_workbench.test_doc_recognition import _candidate, _create, _run, _upload_one
    from tests.subject_workbench.test_doc_state import (
        _material_record,
        _text_only_settings,
        _write_cache,
    )

    _text_only_settings()
    mid = _upload_one(wb_client, wb_subject, "review.pptx", _placements(tmp_path).read_bytes(),
                      "application/vnd.openxmlformats-officedocument.presentationml.presentation")
    sid = wb_subject.subject_id
    record = _material_record(wb_subject, mid)
    if cached:
        path = material_reader.resolve_material_file(sid, record)
        _write_cache(wb_subject, path, signature=TextOnlyParser().signature({}).hash(),
                     text="Cached paragraphs", blocks=[{"type": "text", "text": f"Cached paragraph {i}", "slide_idx": i} for i in range(3)])
        def forbidden(*args, **kwargs):
            pytest.fail("exact cache must not reparse")
        monkeypatch.setattr(ParseService, "parse_into", forbidden)
    # Keep a material sidecar to ensure explicit invalid revision requests never fall back.
    pptx_formula_objects.write_material_objects(sid, record)
    signature = material_text.current_text_identity(sid, mid)["effective_text_signature"]
    job = _run(wb_subject, _create(wb_subject, mid, force=not cached)["job"]["job_id"])
    assert job["status"] == "completed", job
    if cached:
        assert job["metadata"]["usage"]["parse_calls"] == 0
    candidate = _candidate(wb_subject, job)
    assert "formula_object_missing" in {r["code"] for r in candidate["issues"]}
    route = f"/api/v1/subjects/{sid}/materials/{mid}/formula-objects"
    rev = candidate["parse_revision"]
    body = wb_client.get(route, params={"parse_revision": rev}).json()
    assert body["available"] and candidate["formula_objects_sha256"]
    assert body["slides"][0]["expected"] == 2
    assert body["objects"][0]["alignment"] == "missing" and body["objects"][0]["source_block_ids"] == []
    occurrence = body["objects"][0]["occurrence_id"]
    pixels = wb_client.get(f"{route}/{occurrence}/preview", params={"parse_revision": rev})
    assert pixels.headers["content-type"] == "image/png"
    assert wb_client.get(route, params={"parse_revision": "dprev_" + "0"*32}).json()["available"] is False
    sidecar = document_state.revision_dir(sid, mid, rev) / "formula_objects.json"
    sidecar.write_text(sidecar.read_text().replace("ppt/media/preview.png", "ppt/media/swapped.png"))
    assert not wb_client.get(route, params={"parse_revision": rev}).json()["available"]
    assert material_text.current_text_identity(sid, mid)["effective_text_signature"] == signature


def test_archived_catalog_digest_and_corrupt_active_generation(wb_client, wb_subject, no_worker, tmp_path):
    import json
    from deeptutor.subjects import json_store, material_reader, store

    source = _pptx_with_omml(tmp_path)
    sid = wb_subject.subject_id
    row = _upload(wb_client, wb_subject, source.name, source.read_bytes(),
                  "application/vnd.openxmlformats-officedocument.presentationml.presentation", "textbook")
    _, record, _ = material_reader.get_material(sid, row["material_id"])
    parsed = pptx_formula_objects.collect_pptx_objects(source)
    legacy = {**parsed, "extractor_version": pptx_formula_objects.LEGACY_EXTRACTOR_VERSION}
    digest = pptx_formula_objects.catalog_digest(legacy)
    root = store.subject_dir(sid) / "formula_objects"
    root.mkdir(exist_ok=True)
    old_file = root / f"{record['material_id']}.json"
    json_store.atomic_write_object(old_file, {**legacy, "catalog_sha256": digest})
    before_bytes = old_file.read_bytes()
    # The upload handler may already have prepared a current catalog.
    assert pptx_formula_objects.objects_for_material(sid, record, catalog_sha256=digest) == legacy
    pptx_formula_objects.write_material_objects(sid, record, {**parsed, "previous_catalog_sha256": digest})
    now = pptx_formula_objects.objects_for_material(sid, record)
    assert now["extractor_version"] == pptx_formula_objects.EXTRACTOR_VERSION
    endpoint = f"/api/v1/subjects/{sid}/materials/{record['material_id']}/formula-objects"
    body = wb_client.get(endpoint, params={"catalog_sha256": digest}).json()
    assert body["available"] and body["extractor_version"] == legacy["extractor_version"]
    assert body["objects"] == legacy["objects"]
    other_digest = "0" * 64
    assert not wb_client.get(endpoint, params={"catalog_sha256": other_digest}).json()["available"]
    active_file = next((root / pptx_formula_objects.EXTRACTOR_VERSION).glob("*.json"))
    damaged = json.loads(active_file.read_text())
    damaged["objects"] = []
    json_store.atomic_write_object(active_file, damaged)
    assert pptx_formula_objects.objects_for_material(sid, record) is None
    assert pptx_formula_objects.objects_for_material(sid, record, catalog_sha256=digest) == legacy
    assert old_file.read_bytes() == before_bytes
