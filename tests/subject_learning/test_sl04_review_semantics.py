"""Regressions for binding ranges and staged tree edits."""
import pytest

from deeptutor.subjects.learning import material_semantics as semantics
from deeptutor.subjects.workbench_errors import WorkbenchError


def test_range_must_resolve_to_current_source(monkeypatch):
    monkeypatch.setattr(semantics.material_text, "resolve_material_text", lambda *a, **kw: {
        "status": "available", "blocks": [{"id": "b", "text": "abc", "page": 1, "slide": None}]
    })
    record = {"subject_id": "s", "material_id": "m"}
    semantics._validate_range(record, {"kind": "range", "locator": {"kind": "page", "page": 1}})
    for locator in ({"kind": "page", "page": 999}, {"kind": "text_range", "start": 0, "end": 4}, {"kind": "time_range", "start_ms": 0, "end_ms": 99}):
        with pytest.raises(WorkbenchError):
            semantics._validate_range(record, {"kind": "range", "locator": locator})


def test_invalid_idempotent_command_is_rejected_before_lookup(monkeypatch):
    monkeypatch.setattr(semantics, "_request_lookup", lambda *args: {"revision": "old"})
    with pytest.raises(WorkbenchError):
        semantics.apply_commands("s", request_id="12345678-1234-4234-8234-123456789abc", expected_revision="new", commands=[{"action": "set_role"}, 7])


def test_corrupt_binding_fails_closed(monkeypatch):
    monkeypatch.setattr(semantics.course_tree, "_assert_no_pending", lambda _subject: None)
    monkeypatch.setattr(semantics, "_path", lambda _subject: None)
    monkeypatch.setattr(semantics.json_store, "_read_text", lambda _path: '{"schema_version":1,"revision":"r","files":{"m":{"bindings":[{}]}},"projects":{},"requests":{}}')
    with pytest.raises(WorkbenchError):
        semantics._load("s")


def test_text_binding_projection_is_block_scoped_and_image_rejected(monkeypatch):
    monkeypatch.setattr(semantics.material_text, "resolve_material_text", lambda *a, **kw: {
        "status": "available", "text_revision": "t", "effective_text_signature": "sig", "blocks": [{"id": "block-1", "text": "abc", "image_id": "img"}]
    })
    record = {"subject_id": "s", "material_id": "m", "revision": "r"}
    binding = {"id": "b", "source_revision": "r@t@sig", "validity": "current", "source_scope": {"kind": "range", "locator": {"kind": "text_range", "start": 0, "end": 2}}}
    assert semantics._binding_locator_projection(record, binding) == {"block_id": "block-1"}
    binding["validity"] = "stale"
    assert semantics._binding_locator_projection(record, binding) is None
    with pytest.raises(WorkbenchError):
        semantics._validate_range(record, {"kind": "range", "locator": {"kind": "image_region", "image_id": "img", "x": 0, "y": 0, "width": 1, "height": 1}})


def test_binding_limit_rejects_101_before_write(monkeypatch):
    monkeypatch.setattr(semantics.course_tree, "tree_node_ids", lambda _: {"n"})
    monkeypatch.setattr(semantics, "_presentation_items", lambda _: {})
    monkeypatch.setattr(semantics, "_validate_material", lambda *_: {"subject_id": "s", "material_id": "m"})
    with pytest.raises(WorkbenchError):
        semantics._validate_commands("s", [{"action": "set_bindings", "material_id": "m", "bindings": [{}] * 101}], semantics._empty())
