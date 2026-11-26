"""DOC-R2 D2-03 status/candidate/adopt/asset and job API contracts."""

from __future__ import annotations

from copy import deepcopy
import hashlib
import io
import json
from pathlib import Path
import uuid

from PIL import Image
import pymupdf
import pytest

from deeptutor.services.parsing import recognition_contracts as contracts
from deeptutor.subjects import (
    document_recognition,
    document_state,
    json_store,
    material_reader,
    material_text,
    workbench_jobs,
)
from tests.subject_workbench.test_doc_recognition import (
    _candidate,
    _create,
    _fake_parse,
    _material_record,
    _run,
    _text_only_settings,
    _upload_one,
)
from tests.subject_workbench.test_doc_state import _tree


@pytest.fixture
def wb_client(wb_runtime):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from deeptutor.api.routers import document_recognition, subject_workbench, subjects

    app = FastAPI()
    app.include_router(subjects.router, prefix="/api/v1/subjects")
    app.include_router(subject_workbench.router, prefix="/api/v1/subjects")
    app.include_router(document_recognition.router, prefix="/api/v1/subjects")
    with TestClient(app) as client:
        yield client


def _pdf(text="ORIGINAL PDF"):
    document = pymupdf.open()
    page = document.new_page()
    page.insert_text((72, 72), text)
    body = document.tobytes()
    document.close()
    return body


def _tree_snapshot(root: Path) -> dict[str, str]:
    return _tree(root)


def _status(client, subject, mid) -> dict:
    response = client.get(
        f"/api/v1/subjects/{subject.subject_id}/materials/{mid}/document-status"
    )
    assert response.status_code == 200, response.text
    return response.json()


def _capabilities(client, subject) -> dict:
    response = client.get(
        f"/api/v1/subjects/{subject.subject_id}/document-capabilities"
    )
    assert response.status_code == 200, response.text
    return response.json()


def _create_http(client, subject, mid, *, request_id=None, scope="all", pages=None, force=True):
    status = _status(client, subject, mid)
    caps = _capabilities(client, subject)
    option = next(item for item in caps["options"] if item["option_id"] == "text_only")
    response = client.post(
        f"/api/v1/subjects/{subject.subject_id}/materials/{mid}/document-parse-jobs",
        json={
            "request_id": request_id or str(uuid.uuid4()),
            "expected_material_revision": status["material_revision"],
            "expected_effective_text_signature": status["effective_text_signature"],
            "engine_request": option["request"],
            "scope": scope,
            "pages": pages or [],
            "force": force,
            "allow_fallback": False,
            "max_pages": 200,
        },
    )
    return response, status


def test_status_and_capabilities_are_read_only(
    wb_client, wb_subject, no_worker
):
    _text_only_settings()
    mid = _upload_one(wb_client, wb_subject, name="status.pdf", body=_pdf())
    subject_dir = Path(wb_subject.root)
    from deeptutor.services.config.runtime_settings import get_runtime_settings_service

    settings_dir = get_runtime_settings_service().settings_dir
    before = _tree_snapshot(subject_dir)
    settings_before = _tree_snapshot(settings_dir)
    status = _status(wb_client, wb_subject, mid)
    caps = _capabilities(wb_client, wb_subject)
    after = _tree_snapshot(subject_dir)
    settings_after = _tree_snapshot(settings_dir)
    assert before == after
    assert settings_before == settings_after
    assert status["allowed_actions"] == ["start_parse"]
    assert status["document_state_revision"] == document_state.EMPTY_STATE_REVISION
    assert status["recent_candidates"] == []
    assert caps["max_pages"] is None
    assert caps["visual_remediation"]["available"] is False
    assert "api_token" not in json.dumps(caps)
    assert "local_cli_path" not in json.dumps(caps)


def test_create_get_candidate_and_adopt_over_http(
    wb_client, wb_subject, no_worker, monkeypatch
):
    _text_only_settings()
    mid = _upload_one(wb_client, wb_subject, name="api.pdf", body=_pdf())
    _fake_parse(
        monkeypatch,
        [
            {"type": "text", "text": "FIRST BLOCK", "page_idx": 0},
            {"type": "table", "table_body": "<table><tr><td>A</td><td>B</td></tr></table>", "page_idx": 0},
        ],
    )
    response, before = _create_http(wb_client, wb_subject, mid)
    assert response.status_code == 202, response.text
    payload = response.json()
    assert payload["duplicate"] is False
    job = wb_client.get(
        f"/api/v1/subjects/{wb_subject.subject_id}/jobs/{payload['job']['job_id']}"
    ).json()["job"]
    assert job["kind"] == "document_parse"
    assert job["status"] == "completed", job
    parse_revision = job["document"]["candidate_parse_revision"]
    assert parse_revision.startswith("dprev_")

    candidate = wb_client.get(
        f"/api/v1/subjects/{wb_subject.subject_id}/materials/{mid}/document-parses/{parse_revision}?limit=1"
    )
    assert candidate.status_code == 200, candidate.text
    body = candidate.json()
    assert body["parse_revision"] == parse_revision
    assert body["total_blocks"] == 2
    assert len(body["blocks"]) == 1
    assert body["next_cursor"]
    assert body["adopted"] is False
    assert body["user_edited"] is False
    assert "| A | B |" in "".join(
        row["text"] for row in _candidate(wb_subject, workbench_jobs.read_job(wb_subject.subject_id, job["job_id"]))["blocks"]
    )

    adopted = wb_client.post(
        f"/api/v1/subjects/{wb_subject.subject_id}/materials/{mid}/document-parses/{parse_revision}/adopt",
        json={
            "request_id": str(uuid.uuid4()),
            "expected_material_revision": before["material_revision"],
            "expected_document_state_revision": before["document_state_revision"],
            "expected_text_revision": before["effective_text_revision"],
            "expected_effective_text_signature": before["effective_text_signature"],
            "preserve_manual": False,
            "replace_manual": False,
            "confirm_replace_manual": False,
        },
    )
    assert adopted.status_code == 200, adopted.text
    result = adopted.json()
    assert result["adopted"] is True
    assert result["parse_revision"] == parse_revision
    preview = wb_client.get(
        f"/api/v1/subjects/{wb_subject.subject_id}/materials/{mid}/text-preview"
    )
    assert preview.status_code == 200
    assert "FIRST BLOCK" in "".join(row["text"] for row in preview.json()["blocks"])


def test_cursor_bound_to_current_version_returns_409_after_adoption(
    wb_client, wb_subject, no_worker, monkeypatch
):
    _text_only_settings()
    mid = _upload_one(wb_client, wb_subject, name="cursor.pdf", body=_pdf())
    _fake_parse(
        monkeypatch,
        [
            {"type": "text", "text": "A", "page_idx": 0},
            {"type": "text", "text": "B", "page_idx": 0},
        ],
    )
    response, before = _create_http(wb_client, wb_subject, mid)
    job = wb_client.get(
        f"/api/v1/subjects/{wb_subject.subject_id}/jobs/{response.json()['job']['job_id']}"
    ).json()["job"]
    parse_revision = job["document"]["candidate_parse_revision"]
    first = wb_client.get(
        f"/api/v1/subjects/{wb_subject.subject_id}/materials/{mid}/document-parses/{parse_revision}?limit=1"
    ).json()
    cursor = first["next_cursor"]
    adopted = wb_client.post(
        f"/api/v1/subjects/{wb_subject.subject_id}/materials/{mid}/document-parses/{parse_revision}/adopt",
        json={
            "request_id": str(uuid.uuid4()),
            "expected_material_revision": before["material_revision"],
            "expected_document_state_revision": before["document_state_revision"],
            "expected_text_revision": before["effective_text_revision"],
            "expected_effective_text_signature": before["effective_text_signature"],
            "preserve_manual": False,
            "replace_manual": False,
            "confirm_replace_manual": False,
        },
    )
    assert adopted.status_code == 200, adopted.text
    stale = wb_client.get(
        f"/api/v1/subjects/{wb_subject.subject_id}/materials/{mid}/document-parses/{parse_revision}?limit=1&cursor={cursor}"
    )
    assert stale.status_code == 409
    assert stale.json()["error"]["code"] == "workbench_revision_conflict"


def _image_candidate(subject, mid):
    record = _material_record(subject, mid)
    image = Image.new("RGB", (4, 4), (0x33, 0x66, 0x99))
    raw = io.BytesIO()
    image.save(raw, format="PNG")
    data = raw.getvalue()
    asset_id = "asset_" + hashlib.sha256(data).hexdigest()
    parse_revision = "dprev_" + hashlib.sha256(uuid.uuid4().bytes).hexdigest()[:32]
    block = {
        "block_id": "doc_image",
        "order": 0,
        "kind": "image",
        "text": "CONTROLLED PAGE",
        "page": 1,
        "slide": None,
        "bbox": None,
        "source_block_ids": ["src_image"],
        "asset_ids": [asset_id],
        "formula_source": "none",
        "issues": [],
        "review": "unreviewed",
    }
    document = {
        "schema_version": 1,
        "parse_revision": parse_revision,
        "material_id": mid,
        "material_revision": record["revision"],
        "source_sha256": record["sha256"],
        "engine_request": {
            "engine": "text_only",
            "backend_mode": "builtin",
            "model_version": None,
            "language": "auto",
            "is_ocr": False,
            "enable_formula": False,
            "enable_table": False,
            "parser_signature": "builtin-v5",
            "adapter_version": "doc-adapter-v1",
            "normalizer_version": "doc-normalize-v1",
            "quality_version": "doc-quality-v1",
        },
        "base_parse_revision": None,
        "original_pages": [],
        "blocks": [block],
        "coverage": {
            "total": 1,
            "units": [{"page": 1, "slide": None, "state": "recognized"}],
            "complete": True,
        },
        "quality": "needs_review",
        "issues": [],
        "review": "unreviewed",
        "assets": [
            {
                "asset_id": asset_id,
                "sha256": hashlib.sha256(data).hexdigest(),
                "mime_type": "image/png",
                "bytes": len(data),
            }
        ],
        "created_at": "2026-11-01T00:00:00Z",
        "artifact_sha256": "0" * 64,
    }
    document["artifact_sha256"] = contracts.artifact_digest(document)
    document = contracts.validate_parse_revision(document)
    revision = document_state.revision_dir(
        subject.subject_id, mid, parse_revision
    )
    assets = revision / document_state.ASSETS_DIR
    assets.mkdir(parents=True, exist_ok=True)
    (assets / asset_id).write_bytes(data)
    json_store.atomic_write_object(revision / document_state.DOCUMENT_NAME, document)
    json_store.atomic_write_object(
        revision / "page_assets.json",
        {
            "schema_version": 1,
            "material_id": mid,
            "parse_revision": parse_revision,
            "source_sha256": record["sha256"],
            "renderer": "image",
            "pages": [{"page": 1, "asset_id": asset_id}],
        },
    )
    json_store.atomic_write_object(
        revision / document_state.MANIFEST_NAME,
        document_state.seal_manifest(document),
    )
    return document, asset_id


def test_asset_is_subject_scoped_and_cross_subject_is_404(
    wb_client, wb_subject, wb_subject_b, no_worker
):
    _text_only_settings()
    mid = _upload_one(wb_client, wb_subject, name="asset.pdf", body=_pdf())
    document, asset_id = _image_candidate(wb_subject, mid)
    route = (
        f"/api/v1/subjects/{wb_subject.subject_id}/materials/{mid}"
        f"/document-parses/{document['parse_revision']}/assets/{asset_id}"
    )
    response = wb_client.get(route)
    assert response.status_code == 200
    assert response.headers["content-type"] == "image/png"
    assert response.headers["x-content-type-options"] == "nosniff"
    assert response.content.startswith(b"\x89PNG")
    bad = wb_client.get(route.replace(asset_id, "asset_" + "0" * 64))
    assert bad.status_code == 404
    traversal = wb_client.get(route.replace(asset_id, "..%2F..%2Fsubject.json"))
    assert traversal.status_code == 404
    cross = wb_client.get(
        route.replace(wb_subject.subject_id, wb_subject_b.subject_id)
    )
    assert cross.status_code == 404
    candidate = wb_client.get(
        f"/api/v1/subjects/{wb_subject.subject_id}/materials/{mid}"
        f"/document-parses/{document['parse_revision']}"
    )
    assert candidate.status_code == 200
    body = candidate.json()
    assert body["source_units"][0]["asset_id"] == asset_id
    assert "materials" not in json.dumps(body)
    assert str(Path(wb_subject.root)) not in json.dumps(body)


def test_visual_job_request_is_strict_and_needs_frozen_budget(
    wb_client, wb_subject, no_worker
):
    _text_only_settings()
    mid = _upload_one(wb_client, wb_subject)
    status = _status(wb_client, wb_subject, mid)
    base = {
        "request_id": str(uuid.uuid4()),
        "expected_material_revision": status["material_revision"],
        "expected_effective_text_signature": status["effective_text_signature"],
        "base_parse_revision": "dprev_" + "0" * 32,
        "model_ref": {
            "profile_id": "fixture-profile",
            "model_id": "fixture-model",
            "fingerprint": "0" * 64,
        },
        "targets": [{"page": 1, "asset_id": None, "bbox": None}],
        "max_calls": 1,
        "max_output_tokens_per_call": 100,
        "max_reserved_output_tokens": 100,
    }
    missing = {
        key: value for key, value in base.items()
        if key not in {"max_reserved_output_tokens", "expected_effective_text_signature"}
    }
    response = wb_client.post(
        f"/api/v1/subjects/{wb_subject.subject_id}/materials/{mid}/document-visual-jobs",
        json=missing,
    )
    assert response.status_code == 422
    extra = {**base, "unexpected": True}
    response = wb_client.post(
        f"/api/v1/subjects/{wb_subject.subject_id}/materials/{mid}/document-visual-jobs",
        json=extra,
    )
    assert response.status_code == 422


def test_retry_document_job_uses_new_attempt(
    wb_client, wb_subject, no_worker, monkeypatch
):
    _text_only_settings()
    mid = _upload_one(wb_client, wb_subject, name="retry.pdf", body=_pdf())

    def fail(*_args, **_kwargs):
        raise RuntimeError("fixture parser failed")

    monkeypatch.setattr(document_recognition, "_parse_once", fail)
    job = _run(wb_subject, _create(wb_subject, mid)["job"]["job_id"])
    assert job["status"] == "failed"
    _fake_parse(monkeypatch, [{"type": "text", "text": "RETRIED", "page_idx": 0}])
    response = wb_client.post(
        f"/api/v1/subjects/{wb_subject.subject_id}/jobs/{job['job_id']}/retry",
        json={"request_id": str(uuid.uuid4()), "expected_revision": job["revision"]},
    )
    assert response.status_code == 202, response.text
    new_job = response.json()["job"]
    assert new_job["job_id"] != job["job_id"]
    assert new_job["attempt"] == 2
    if new_job["status"] in {"queued", "running"}:
        new_job = _run(wb_subject, new_job["job_id"])
    assert new_job["status"] == "completed", new_job
    public = document_recognition.public_document_job(new_job)
    assert public["document"]["candidate_parse_revision"].startswith("dprev_")


def test_cancel_queued_document_job_over_http(
    wb_client, wb_subject, no_worker
):
    _text_only_settings()
    mid = _upload_one(wb_client, wb_subject)
    created = _create(wb_subject, mid)
    job = created["job"]
    response = wb_client.post(
        f"/api/v1/subjects/{wb_subject.subject_id}/jobs/{job['job_id']}/cancel",
        json={"request_id": str(uuid.uuid4()), "expected_revision": job["revision"]},
    )
    assert response.status_code == 202, response.text
    assert response.json()["job"]["status"] == "cancelled"
    listed = wb_client.get(
        f"/api/v1/subjects/{wb_subject.subject_id}/jobs?kind=document_parse&limit=100"
    )
    assert listed.status_code == 200
    assert any(
        item["job_id"] == job["job_id"] and item["kind"] == "document_parse"
        for item in listed.json()["items"]
    )


def test_missing_cross_subject_candidate_is_404(
    wb_client, wb_subject, wb_subject_b, no_worker, monkeypatch
):
    _text_only_settings()
    mid = _upload_one(wb_client, wb_subject, name="cross.pdf", body=_pdf())
    _fake_parse(monkeypatch, [{"type": "text", "text": "TEXT", "page_idx": 0}])
    job = _run(wb_subject, _create(wb_subject, mid)["job"]["job_id"])
    parse_revision = job["metadata"]["candidate_parse_revision"]
    response = wb_client.get(
        f"/api/v1/subjects/{wb_subject_b.subject_id}/materials/{mid}"
        f"/document-parses/{parse_revision}"
    )
    assert response.status_code == 404
    assert response.json()["error"]["code"] == "workbench_doc_not_found"


def test_export_includes_adopted_candidate_assets_only(
    wb_client, wb_subject, no_worker
):
    import zipfile

    from deeptutor.subjects import export_bundle, uploads

    _text_only_settings()
    mid = _upload_one(wb_client, wb_subject, name="export-asset.pdf", body=_pdf())
    document, asset_id = _image_candidate(wb_subject, mid)
    record = _material_record(wb_subject, mid)
    document_state.write_state(
        wb_subject.subject_id,
        {
            mid: {
                "material_revision": record["revision"],
                "source_sha256": record["sha256"],
                "parse_revision": document["parse_revision"],
                "artifact_sha256": document["artifact_sha256"],
                "adoption_request_id": str(uuid.uuid4()),
            }
        },
    )
    uploads.reset_registry_for_tests()
    result = export_bundle.export_subject_bundle(wb_subject.subject_id)
    with zipfile.ZipFile(result["zip_path"]) as archive:
        names = set(archive.namelist())
        payload = json.loads(
            archive.read("learning/document_parse_revisions.json")
        )
        assert [row["parse_revision"] for row in payload["revisions"]] == [
            document["parse_revision"]
        ]
        asset_name = (
            "learning/document_parse_assets/"
            f"{mid}/{document['parse_revision']}/{asset_id}.png"
        )
        assert asset_name in names
        assert archive.read(asset_name).startswith(b"\x89PNG")


def test_status_keeps_manual_text_readable_when_source_is_missing(
    wb_client, wb_subject, no_worker
):
    _text_only_settings()
    mid = _upload_one(
        wb_client, wb_subject, name="manual-missing.md", body=b"ORIGINAL MANUAL SOURCE"
    )
    record = _material_record(wb_subject, mid)
    base = material_text.resolve_material_text(wb_subject.subject_id, mid, record=record)
    saved = material_text.save_material_text(
        wb_subject.subject_id,
        mid,
        request_id=str(uuid.uuid4()),
        expected_text_revision=base["text_revision"],
        expected_material_revision=record["revision"],
        base_signature=base["effective_text_signature"],
        blocks=[{"id": base["blocks"][0]["id"], "text": "MANUAL SURVIVES"}],
    )
    material_reader.resolve_material_file(wb_subject.subject_id, record).unlink()
    status = _status(wb_client, wb_subject, mid)
    assert status["has_manual_text"] is True
    assert status["manual_text_revision"] == saved["text_revision"]
    assert status["effective_text_revision"] == saved["text_revision"]
    assert status["source_suffix"] == ".md"
    assert status["allowed_actions"]
    preview = wb_client.get(
        f"/api/v1/subjects/{wb_subject.subject_id}/materials/{mid}/text-preview"
    )
    assert preview.status_code == 200
    assert "MANUAL SURVIVES" in "".join(
        row["text"] for row in preview.json()["blocks"]
    )
