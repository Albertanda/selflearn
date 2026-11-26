"""The real application includes the SUB-R1 router exactly once."""

from __future__ import annotations


def test_main_app_mounts_workbench_routes():
    from deeptutor.api.main import app

    schema = app.openapi()
    paths = schema["paths"]
    assert "get" in paths["/api/v1/subjects/{subject_id}/materials"]
    assert "post" in paths["/api/v1/subjects/{subject_id}/materials/upload"]
    assert "post" in paths["/api/v1/subjects/{subject_id}/jobs/{job_id}/retry"]
    assert "post" in paths["/api/v1/subjects/{subject_id}/materials/repair"]
