"""DQ-03-05: cross-layer M3 regression through real isolated APIs."""

from __future__ import annotations

import uuid

from deeptutor.subjects import document_fusion_publication as publication, material_catalog, workbench_jobs
from tests.subject_workbench.test_dq03_publication import _selected


def test_m3_import_select_revoke_publish_refresh_and_manual_index_boundary(
    wb_client, wb_subject, no_worker, monkeypatch,
):
    document, fusion, candidate = _selected(wb_client, wb_subject, monkeypatch)
    base = f"/api/v1/subjects/{wb_subject.subject_id}/document-pairs/{document['document_id']}"
    jobs_before = workbench_jobs.list_job_records(wb_subject.subject_id)
    published = wb_client.post(base + "/fusion/publish", json={
        "request_id": str(uuid.uuid4()), "expected_fusion_revision": fusion["fusion_revision"],
        "expected_document_revision": fusion["document_revision"],
        "expected_alignment_revision": fusion["alignment_revision"], "accept_partial": True,
    })
    assert published.status_code == 201, published.text
    publication_id = published.json()["publication"]["publication_id"]
    effective = published.json()["publication"]["effective_material_id"]
    # Refresh is read-only and preserves both active pointer and quality warning.
    refreshed = wb_client.get(base + "/fusion")
    assert refreshed.status_code == 200
    assert refreshed.json()["publication_current"] is True
    choices = wb_client.get(f"/api/v1/subjects/{wb_subject.subject_id}/index-build-choices").json()["items"]
    pair_choice = next(row for row in choices if row.get("kind") == "document_pair")
    assert pair_choice["build_material_id"] == effective
    assert pair_choice["requires_partial_ack"] is True
    assert publication.active_publication(wb_subject.subject_id, document["document_id"]) is not None
    # No import/selection/publication/review path created an index job.
    jobs_after = workbench_jobs.list_job_records(wb_subject.subject_id)
    assert not [row for row in jobs_after if row.get("kind") in
                {"retrieval_index", "study_index", "manual_index_build"}]
    assert len([row for row in jobs_after if row.get("kind") == "document_quality_review"]) == \
        len([row for row in jobs_before if row.get("kind") == "document_quality_review"])


def test_m3_old_publication_view_is_retained_and_new_draft_does_not_replace_it(
    wb_client, wb_subject, no_worker, monkeypatch,
):
    document, fusion, _candidate = _selected(wb_client, wb_subject, monkeypatch)
    base = f"/api/v1/subjects/{wb_subject.subject_id}/document-pairs/{document['document_id']}"
    first = wb_client.post(base + "/fusion/publish", json={
        "request_id": str(uuid.uuid4()), "expected_fusion_revision": fusion["fusion_revision"],
        "expected_document_revision": fusion["document_revision"],
        "expected_alignment_revision": fusion["alignment_revision"], "accept_partial": True,
    })
    assert first.status_code == 201
    old_id = first.json()["publication"]["publication_id"]
    current = wb_client.get(base + "/fusion").json()
    segment = next(s for u in current["units"] for s in u["segments"] if s.get("selection"))
    revoked = wb_client.patch(base + "/fusion/selection", json={
        "request_id": str(uuid.uuid4()), "expected_fusion_revision": current["fusion_revision"],
        "expected_document_revision": current["document_revision"],
        "expected_alignment_revision": current["alignment_revision"],
        "logical_unit_id": segment["logical_unit_id"], "segment_id": segment["segment_id"], "action": "revoke",
    })
    assert revoked.status_code == 200
    after = wb_client.get(base + "/fusion").json()
    assert after["publication"]["publication_id"] == old_id
    assert any(row.get("publication_id") == old_id for row in after["publication_history"])
    assert any(row.get("event") == "selection_revoked" for row in after.get("selection_events", []))
