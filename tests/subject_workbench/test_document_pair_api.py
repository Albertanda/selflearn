"""DL-03-04 HTTP boundary: auth, subject isolation, validation and CAS."""

from __future__ import annotations

import uuid

from tests.subject_workbench.test_document_pairs import _pair, _pdf_bytes, _pptx_bytes, _seed


def _base(subject):
    return f"/api/v1/subjects/{subject.subject_id}"


def test_document_pair_routes_require_auth_and_reject_unknown_fields(wb_client, wb_subject, no_worker, monkeypatch):
    base = _base(wb_subject)
    bad = wb_client.post(base + "/document-pairs", json={
        "request_id": str(uuid.uuid4()), "expected_revision": "dp_empty",
        "pdf_material_id": "mat_x", "pptx_material_id": "mat_y",
        "primary_material_id": "mat_x", "trigger_index": True,
    })
    assert bad.status_code == 400
    monkeypatch.setattr("deeptutor.api.routers.auth.AUTH_ENABLED", True)
    assert wb_client.get(base + "/document-pairs").status_code == 401
    assert wb_client.get(base + "/document-pairs/doc_" + "0" * 8).status_code == 401


def test_document_pair_is_subject_scoped(wb_client, wb_subject, wb_subject_b, no_worker):
    pdf, pptx = _seed(wb_client, wb_subject)
    paired = _pair(wb_client, wb_subject, pdf["material_id"], pptx["material_id"]).json()
    foreign = wb_client.get(_base(wb_subject_b) + f"/document-pairs/{paired['document_id']}")
    assert foreign.status_code == 404
    assert foreign.json()["error"]["code"] == "workbench_document_pair_not_found"
    # A foreign subject cannot borrow the pair id for a write either.
    foreign_revision = wb_client.get(_base(wb_subject_b) + "/document-pairs").json()["revision"]
    write = wb_client.post(_base(wb_subject_b) + f"/document-pairs/{paired['document_id']}/dissolve", json={
        "request_id": str(uuid.uuid4()), "expected_revision": foreign_revision,
        "expected_document_revision": paired["revision"],
    })
    assert write.status_code == 404


def test_primary_change_uses_entity_revision_cas(wb_client, wb_subject, no_worker):
    pdf, pptx = _seed(wb_client, wb_subject)
    paired = _pair(wb_client, wb_subject, pdf["material_id"], pptx["material_id"]).json()
    target = next(row["variant_id"] for row in paired["variants"] if row["format"] == "pptx")
    body = {
        "request_id": str(uuid.uuid4()),
        "expected_revision": paired["collection_revision"],
        "expected_document_revision": paired["revision"],
        "primary_variant_id": target,
    }
    first = wb_client.post(_base(wb_subject) + f"/document-pairs/{paired['document_id']}/primary", json=body)
    assert first.status_code == 200, first.text
    second = wb_client.post(_base(wb_subject) + f"/document-pairs/{paired['document_id']}/primary", json={
        **body, "request_id": str(uuid.uuid4()),
    })
    assert second.status_code == 409
    assert second.json()["error"]["code"] == "workbench_revision_conflict"
