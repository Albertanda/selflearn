"""DQ-03-04: single-material quality projection and explicit adoption."""

from __future__ import annotations

import asyncio
import uuid

from deeptutor.subjects import material_text
from tests.subject_workbench.test_dq02_jobs import _setup, _make_job, _vision, _verifier


def test_single_material_quality_import_select_revoke_and_confirm(
    wb_client, wb_subject, no_worker, monkeypatch,
):
    mid, record, document, identity = _setup(wb_client, wb_subject, no_worker, monkeypatch)
    job, plan, _target = _make_job(wb_subject, mid, record, document, identity)
    finished = asyncio.run(__import__("deeptutor.subjects.document_quality_jobs", fromlist=["run_job"]).run_job(
        wb_subject.subject_id, job["job_id"], vision=_vision([]), verifier=_verifier(plan["plan_id"]),
    ))
    candidate = finished["quality_review"]["candidates"][0]
    root = f"/api/v1/subjects/{wb_subject.subject_id}"
    base = f"{root}/materials/{mid}/quality"
    from deeptutor.subjects import material_catalog
    record = material_catalog.find_material(wb_subject.subject_id, mid)[0]
    current = material_text.current_text_identity(wb_subject.subject_id, mid, record=record)
    imported = wb_client.post(base + "/candidates", json={
        "request_id": str(uuid.uuid4()), "expected_material_revision": record["revision"],
        "expected_text_revision": current["text_revision"], "quality_job_id": job["job_id"],
        "expected_job_revision": finished["revision"], "candidate_ids": [candidate["candidate_id"]],
    })
    assert imported.status_code == 201, imported.text
    view = wb_client.get(base + "/candidates").json()
    assert view["candidates"][0]["candidate_id"] == candidate["candidate_id"]
    selected = wb_client.post(base + "/selection", json={
        "request_id": str(uuid.uuid4()), "expected_material_revision": record["revision"],
        "expected_text_revision": current["text_revision"], "candidate_id": candidate["candidate_id"],
        "action": "select",
    })
    if selected.status_code != 200: print("DEBUG_SEL", selected.text)
    assert selected.status_code == 200, selected.text
    assert selected.json()["text_revision"] != current["text_revision"]
    preview = wb_client.get(root + f"/materials/{mid}/text-preview")
    assert preview.status_code == 200
    assert preview.json()["quality_review"]["candidates"]
    current2 = material_text.current_text_identity(wb_subject.subject_id, mid, record=record)
    revoked = wb_client.post(base + "/selection", json={
        "request_id": str(uuid.uuid4()), "expected_material_revision": record["revision"],
        "expected_text_revision": current2["text_revision"], "action": "revoke",
    })
    assert revoked.status_code == 200, revoked.text
    preview2 = wb_client.get(root + f"/materials/{mid}/text-preview").json()
    assert preview2["material_id"] == mid
    quality = wb_client.get(base + "/candidates").json()
    saved_candidate = quality["candidates"][0]
    assessment = saved_candidate["quality_assessment"]
    confirmed = wb_client.post(base + "/confirmations", json={
        "request_id": str(uuid.uuid4()), "expected_material_revision": record["revision"],
        "expected_text_revision": material_text.current_text_identity(
            wb_subject.subject_id, mid, record=record)["text_revision"],
        "candidate_id": candidate["candidate_id"], "text_hash": candidate["raw_text_sha256"],
        "assessment_id": assessment["assessment_id"], "image_hash": candidate["image_crop_hash"],
        "region_ids": [candidate.get("region_id") or "full_page:1"],
    })
    assert confirmed.status_code == 200, confirmed.text
    assert confirmed.json()["quality_assessment"]["assessed_by"] == "user"


def json_text(payload):
    import json
    return json.dumps(payload, ensure_ascii=False)


def test_plain_text_legacy_material_is_readable_with_unknown_quality(
    wb_client, wb_subject, no_worker,
):
    from tests.subject_workbench.test_smoke import _upload
    sid = wb_subject.subject_id
    revision = wb_client.get(f"/api/v1/subjects/{sid}").json()["revision"]
    created = _upload(wb_client, sid, revision, name="legacy-notes.txt", body=b"legacy readable text\n")
    mid = created["materials"][0]["material_id"]
    quality = wb_client.get(f"/api/v1/subjects/{sid}/materials/{mid}/quality/candidates")
    assert quality.status_code == 200
    assert quality.json()["candidates"] == []
    preview = wb_client.get(f"/api/v1/subjects/{sid}/materials/{mid}/text-preview")
    assert preview.status_code == 200
    assert preview.json()["material_id"] == mid
