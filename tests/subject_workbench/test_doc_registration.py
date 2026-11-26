"""DOC-R2 routes are mounted by the real application exactly once."""

from __future__ import annotations


def test_main_app_mounts_document_recognition_routes():
    from deeptutor.api.main import app

    paths = app.openapi()["paths"]
    assert "get" in paths[
        "/api/v1/subjects/{subject_id}/materials/{material_id}/document-status"
    ]
    assert "get" in paths["/api/v1/subjects/{subject_id}/document-capabilities"]
    assert "post" in paths[
        "/api/v1/subjects/{subject_id}/materials/{material_id}/document-parse-jobs"
    ]
    assert "get" in paths[
        "/api/v1/subjects/{subject_id}/materials/{material_id}/document-parses/{parse_revision}"
    ]
    assert "post" in paths[
        "/api/v1/subjects/{subject_id}/materials/{material_id}/document-parses/{parse_revision}/adopt"
    ]
    assert "get" in paths[
        "/api/v1/subjects/{subject_id}/materials/{material_id}/document-parses/{parse_revision}/assets/{asset_id}"
    ]
    assert "post" in paths[
        "/api/v1/subjects/{subject_id}/materials/{material_id}/document-visual-jobs"
    ]
    assert "post" in paths[
        "/api/v1/subjects/{subject_id}/materials/{material_id}/document-parses/{parse_revision}/visual-edits"
    ]
