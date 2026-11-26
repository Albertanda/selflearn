"""SUB-R1-01: frozen DTOs, revisions, cursors and safe error projection."""

from __future__ import annotations

import uuid

import pytest

from deeptutor.subjects.workbench_contracts import (
    decode_cursor,
    encode_cursor,
    job_view,
    paginate,
    require_page,
    require_revision,
    require_uuid4,
    validate_public_material,
)
from deeptutor.subjects.workbench_errors import WorkbenchCode, WorkbenchError


def _material(**overrides):
    row = {
        "material_id": "mat_0123456789abcdef",
        "subject_id": "s1",
        "revision": "matrev_1",
        "filename": "chapter.pdf",
        "kind": "textbook",
        "representation": "document",
        "sha256": "a" * 64,
        "size_bytes": 12,
        "mime_type": "application/pdf",
        "kb_name": "textbook-kb",
        "lecture_id": None,
        "origin_material_id": None,
        "index_state": "queued",
        "active_job_id": "swj_1",
        "deleted": False,
        "exam_year": None,
        "term": None,
        "created_at": "2026-10-26T00:00:00Z",
        "updated_at": "2026-10-26T00:00:00Z",
    }
    row.update(overrides)
    return row


def test_material_projection_requires_the_exact_schema_fields():
    assert validate_public_material(_material())["filename"] == "chapter.pdf"
    with pytest.raises((ValueError, WorkbenchError)):
        validate_public_material({**_material(), "storage_path": "/etc/passwd"})
    with pytest.raises(ValueError):
        validate_public_material(_material(kind="not-a-kind"))
    with pytest.raises(ValueError):
        validate_public_material(_material(index_state="ready-ish"))


def test_uuid4_and_revision_inputs_are_strict():
    value = str(uuid.uuid4())
    assert require_uuid4(value) == value
    for bad in ("not-a-uuid", "00000000-0000-0000-0000-000000000000", value.upper() + "x"):
        with pytest.raises(WorkbenchError) as exc:
            require_uuid4(bad)
        assert exc.value.code == WorkbenchCode.INVALID_INPUT
    assert require_revision("cat_abc") == "cat_abc"
    with pytest.raises(WorkbenchError):
        require_revision("")


def test_pagination_is_opaque_scoped_and_bounded():
    rows = [{"n": index} for index in range(4)]
    page = paginate(rows, limit=2, cursor=None, scope="materials:s1:*", revision="cat_1")
    assert [row["n"] for row in page["items"]] == [0, 1]
    assert page["revision"] == "cat_1"
    offset = decode_cursor(page["next_cursor"], "materials:s1:*")
    assert offset == 2
    with pytest.raises(WorkbenchError):
        decode_cursor(page["next_cursor"], "other-scope")
    assert require_page(10_000) == 100
    with pytest.raises(WorkbenchError):
        require_page(0)


def test_job_view_strips_internal_paths_and_task_token():
    record = {
        "job_id": "swj_abc",
        "subject_id": "s1",
        "revision": "jrev_1",
        "kind": "retrieval_index",
        "status": "failed",
        "phase": "failed",
        "progress": {"processed": 0, "total": 2, "unit": "files"},
        "source_revision": "cat_1",
        "source_set": [],
        "error": {"code": "workbench_storage_error", "message": "失败", "retryable": True},
        "retryable": True,
        "attempt": 1,
        "created_at": "2026-10-26T00:00:00Z",
        "updated_at": "2026-10-26T00:00:00Z",
        "materials_dir": "/home/albert/private/materials",
        "task_id": "workbench_index_123",
        "kb_name": "textbook-kb",
    }
    view = job_view(record)
    assert view["can_retry"] is True
    assert view["can_cancel"] is False
    assert view["coverage"] is None
    assert "/home/" not in str(view)
    assert "task_id" not in view
    assert set(view) == {
        "job_id", "subject_id", "revision", "kind", "status", "phase", "progress",
        "source_revision", "source_set", "error", "retryable", "can_retry",
        "can_cancel", "cancel_requested", "attempt", "created_at", "updated_at",
        "coverage", "diagnostics", "diagnostics_overflow", "stop_reason", "budget",
    }
    assert view["diagnostics"] == []
    assert view["diagnostics_overflow"] == 0
    assert view["stop_reason"] is None


def test_safe_error_never_echoes_paths_headers_or_provider_text():
    error = WorkbenchError(
        WorkbenchCode.STORAGE_ERROR,
        cause=RuntimeError("/home/albert/secret key=sk-live Authorization: Bearer x"),
    )
    payload = error.public()
    assert payload["error"]["code"] == "workbench_storage_error"
    assert payload["error"]["message"] == "本地资料读写失败，请重试。"
    assert "/home/" not in str(payload)
    assert "sk-live" not in str(payload)
    assert "Authorization" not in str(payload)


def test_cursor_scope_and_unknown_material_error_codes():
    with pytest.raises(WorkbenchError) as exc:
        decode_cursor(encode_cursor("a", 3), "b")
    assert exc.value.public()["error"]["code"] == "workbench_invalid_input"
    assert WorkbenchError(WorkbenchCode.MATERIAL_NOT_FOUND).status_code == 404
    assert WorkbenchError(WorkbenchCode.IDEMPOTENCY_CONFLICT).status_code == 409


def test_all_plan_examples_validate_against_the_declared_sub_schemas():
    import json
    from pathlib import Path
    import jsonschema

    plan = Path(__file__).resolve().parents[2] / "plans" / "subject-workbench"
    schemas = json.loads((plan / "schemas.json").read_text(encoding="utf-8"))
    examples = json.loads((plan / "EXAMPLES.json").read_text(encoding="utf-8"))["examples"]
    assert {"Material", "MaterialItem", "MaterialTextPreview", "ItemTextPreview",
            "JobView", "SourceAnchor", "Lecture", "CleanDecisionOutput", "CleanPreview",
            "Question", "Relation", "ExamSignal", "QuestionLink", "WriteRequest"} <= {item["schema"] for item in examples}
    for example in examples:
        name = example["schema"]
        root = {"$defs": schemas["$defs"], "$ref": f"#/$defs/{name}"}
        jsonschema.Draft202012Validator(root).validate(example["value"])


def test_job_view_output_matches_the_plan_job_schema():
    import json
    from pathlib import Path
    import jsonschema

    plan = Path(__file__).resolve().parents[2] / "plans" / "subject-workbench"
    schemas = json.loads((plan / "schemas.json").read_text(encoding="utf-8"))
    root = {"$defs": schemas["$defs"], "$ref": "#/$defs/JobView"}
    view = job_view(
        {
            "job_id": "swj_0123456789abcdef",
            "subject_id": "s1",
            "revision": "jrev_1",
            "kind": "retrieval_index",
            "status": "queued",
            "phase": "queued",
            "progress": {"processed": 0, "total": 1, "unit": "files"},
            "source_revision": "cat_1",
            "source_set": [],
            "error": None,
            "retryable": True,
            "attempt": 1,
            "created_at": "2026-10-26T00:00:00Z",
            "updated_at": "2026-10-26T00:00:00Z",
            "materials_dir": "/home/private",
        }
    )
    jsonschema.Draft202012Validator(root).validate(view)
