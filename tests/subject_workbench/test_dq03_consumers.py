"""DQ-03-02 consumers: one effective source, quality metadata and manual index."""

from __future__ import annotations

import json
import uuid

import pytest

from deeptutor.subjects import document_fusion_publication as publication, material_catalog, material_text
from deeptutor.subjects.workbench_errors import WorkbenchError
from tests.subject_workbench.test_dq03_selection import _quality_candidate


def _published(wb_client, wb_subject, monkeypatch):
    document, result, job, _plan = _quality_candidate(wb_client, wb_subject, monkeypatch)
    candidate = job["quality_review"]["candidates"][0]
    root = f"/api/v1/subjects/{wb_subject.subject_id}"
    base = f"{root}/document-pairs/{document['document_id']}"
    imp = wb_client.post(base + "/fusion/quality-candidates", json={
        "request_id": str(uuid.uuid4()), "expected_fusion_revision": result["fusion_revision"],
        "expected_document_revision": result["document_revision"],
        "expected_alignment_revision": result["alignment_revision"],
        "quality_job_id": job["job_id"], "expected_job_revision": job["revision"],
        "candidate_ids": [candidate["candidate_id"]],
    })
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
    published = wb_client.post(base + "/fusion/publish", json={
        "request_id": str(uuid.uuid4()), "expected_fusion_revision": selected.json()["fusion_revision"],
        "expected_document_revision": fusion["document_revision"],
        "expected_alignment_revision": fusion["alignment_revision"], "accept_partial": True,
    })
    assert published.status_code == 201, published.text
    return document, published.json()["publication"]


def test_loader_uses_only_effective_fused_body_and_quality_metadata(wb_client, wb_subject, no_worker, monkeypatch):
    document, pub = _published(wb_client, wb_subject, monkeypatch)
    record = material_catalog.find_material(wb_subject.subject_id, pub["effective_material_id"])[0]
    prepared = material_text.prepare_index_source(
        wb_subject.subject_id, record["kb_name"], material_ids=[pub["effective_material_id"]],
    )
    manifest = json.loads(prepared["manifest"].read_text(encoding="utf-8"))
    effective_rows = [row for row in manifest["files"].values() if row.get("excluded") is False]
    assert [row["material_id"] for row in effective_rows] == [pub["effective_material_id"]]
    assert document["variants"][0]["material_id"] not in {
        row.get("material_id") for row in manifest["files"].values() if not row.get("excluded")
    }
    body = material_text.resolve_material_text(wb_subject.subject_id, pub["effective_material_id"])
    assert "待核对" not in str(body.get("text") or "")
    sidecar = publication.provenance(wb_subject.subject_id, document["document_id"])["sidecar"]
    assert sidecar["quality_pending"]
    assert sidecar["quality_pending"]
