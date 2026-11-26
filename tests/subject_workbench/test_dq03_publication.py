"""DQ-03-02: atomic quality publication and pending/sidecar boundaries."""

from __future__ import annotations

import uuid

from deeptutor.subjects import document_fusion_publication as publication, material_catalog, material_text, workbench_jobs
from tests.subject_workbench.test_dq03_selection import _quality_candidate


def _selected(wb_client, wb_subject, monkeypatch):
    document, result, job, _plan = _quality_candidate(wb_client, wb_subject, monkeypatch)
    candidate = job["quality_review"]["candidates"][0]
    root = f"/api/v1/subjects/{wb_subject.subject_id}"
    base = f"{root}/document-pairs/{document['document_id']}"
    imported = wb_client.post(base + "/fusion/quality-candidates", json={
        "request_id": str(uuid.uuid4()), "expected_fusion_revision": result["fusion_revision"],
        "expected_document_revision": result["document_revision"],
        "expected_alignment_revision": result["alignment_revision"],
        "quality_job_id": job["job_id"], "expected_job_revision": job["revision"],
        "candidate_ids": [candidate["candidate_id"]],
    })
    assert imported.status_code == 201, imported.text
    fusion = wb_client.get(base + "/fusion").json()
    segment = next(s for u in fusion["units"] for s in u["segments"]
                   if any(c["candidate_id"] == candidate["candidate_id"] for c in s["candidates"]))
    selected = wb_client.patch(base + "/fusion/selection", json={
        "request_id": str(uuid.uuid4()), "expected_fusion_revision": fusion["fusion_revision"],
        "expected_document_revision": fusion["document_revision"],
        "expected_alignment_revision": fusion["alignment_revision"],
        "logical_unit_id": segment["logical_unit_id"], "segment_id": segment["segment_id"],
        "candidate_id": candidate["candidate_id"], "action": "select",
    })
    assert selected.status_code == 200, selected.text
    return document, selected.json(), candidate


def test_known_quality_gap_requires_explicit_partial_and_keeps_pending_out_of_body(
    wb_client, wb_subject, no_worker, monkeypatch,
):
    document, fusion, candidate = _selected(wb_client, wb_subject, monkeypatch)
    root = f"/api/v1/subjects/{wb_subject.subject_id}"
    base = f"{root}/document-pairs/{document['document_id']}"
    common = {"expected_fusion_revision": fusion["fusion_revision"],
              "expected_document_revision": fusion["document_revision"],
              "expected_alignment_revision": fusion["alignment_revision"]}
    rejected = wb_client.post(base + "/fusion/publish", json={"request_id": str(uuid.uuid4()), **common})
    assert rejected.status_code == 409, rejected.text
    published = wb_client.post(base + "/fusion/publish", json={
        "request_id": str(uuid.uuid4()), **common, "accept_partial": True,
    })
    assert published.status_code == 201, published.text
    pub = published.json()["publication"]
    assert pub["status"] == "partial"
    assert pub["quality_summary"]["definite_gap"] + pub["quality_summary"]["suspected_gap"] >= 1
    assert pub["quality_pending"]
    sidecar = publication.provenance(wb_subject.subject_id, document["document_id"])["sidecar"]
    assert sidecar["quality_summary"] == pub["quality_summary"]
    assert sidecar["quality_pending"]
    body = (publication.store.subject_dir(wb_subject.subject_id) / "document_fusion_versions" /
            pub["publication_id"] / "body.md").read_text(encoding="utf-8")
    assert "缺少" not in body
    assert "待核对" not in body
    jobs = workbench_jobs.list_job_records(wb_subject.subject_id)
    assert not any(row.get("kind") in {"retrieval_index", "study_index", "manual_index_build"} for row in jobs)


def test_publication_history_survives_revoke_and_import_is_not_publish(wb_client, wb_subject, no_worker, monkeypatch):
    document, fusion, _candidate = _selected(wb_client, wb_subject, monkeypatch)
    base = f"/api/v1/subjects/{wb_subject.subject_id}/document-pairs/{document['document_id']}"
    published = wb_client.post(base + "/fusion/publish", json={
        "request_id": str(uuid.uuid4()), "expected_fusion_revision": fusion["fusion_revision"],
        "expected_document_revision": fusion["document_revision"],
        "expected_alignment_revision": fusion["alignment_revision"], "accept_partial": True,
    })
    assert published.status_code == 201, published.text
    publication_id = published.json()["publication"]["publication_id"]
    current = wb_client.get(base + "/fusion").json()
    segment = next(s for u in current["units"] for s in u["segments"] if s.get("selection"))
    revoked = wb_client.patch(base + "/fusion/selection", json={
        "request_id": str(uuid.uuid4()), "expected_fusion_revision": current["fusion_revision"],
        "expected_document_revision": current["document_revision"],
        "expected_alignment_revision": current["alignment_revision"],
        "logical_unit_id": segment["logical_unit_id"], "segment_id": segment["segment_id"],
        "action": "revoke",
    })
    assert revoked.status_code == 200, revoked.text
    after = wb_client.get(base + "/fusion").json()
    assert any(row.get("publication_id") == publication_id for row in after.get("publication_history") or [])
    assert publication.active_publication(wb_subject.subject_id, document["document_id"]) is not None
