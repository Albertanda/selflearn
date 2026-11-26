"""Regression tests for tree and binding transaction boundaries."""
import uuid

import pytest

from deeptutor.subjects.learning import course_tree, material_semantics
from deeptutor.subjects.workbench_errors import WorkbenchError
from tests.phase1 import helpers


def test_invalid_batch_does_not_change_bindings(tmp_path):
    with helpers.isolated_runtime(tmp_path) as root:
        subject = helpers.make_subject(root, "tree atomicity")
        sid = subject.subject_id
        tree = course_tree.apply_commands(sid, request_id=str(uuid.uuid4()), expected_revision="new", commands=[{"action": "create", "title": "A", "node_kind": "chapter"}])
        node = tree["nodes"][0]["id"]
        meta = material_semantics._empty()
        meta["files"] = {"mat_synthetic": {"bindings": [{"id": "bind_synthetic", "material_id": "mat_synthetic", "course_node_id": node, "source_scope": {"kind": "whole"}, "source_revision": "rev_test", "validity": "current"}]}}
        material_semantics._save(sid, meta)
        with pytest.raises(WorkbenchError):
            course_tree.apply_commands(sid, request_id=str(uuid.uuid4()), expected_revision=tree["revision"], commands=[{"action": "delete", "node_id": node, "binding_action": "unbind"}, {"action": "invalid"}])
        assert material_semantics._load(sid) == meta
        assert course_tree.read_tree(sid)["revision"] == tree["revision"]


def test_interrupted_pair_recovers_on_read_and_replays(tmp_path, monkeypatch):
    with helpers.isolated_runtime(tmp_path) as root:
        subject = helpers.make_subject(root, "tree recovery")
        sid = subject.subject_id
        tree = course_tree.apply_commands(sid, request_id=str(uuid.uuid4()), expected_revision="new", commands=[{"action": "create", "title": "A", "node_kind": "chapter"}])
        node = tree["nodes"][0]["id"]
        meta = material_semantics._empty()
        meta["files"] = {"mat_synthetic": {"bindings": [{"id": "bind_synthetic", "material_id": "mat_synthetic", "course_node_id": node, "source_scope": {"kind": "whole"}, "source_revision": "rev_test", "validity": "current"}]}}
        material_semantics._save(sid, meta)
        request = str(uuid.uuid4())
        command = [{"action": "delete", "node_id": node, "binding_action": "unbind"}]
        save = course_tree._save
        def fail_once(subject_id, payload):
            monkeypatch.setattr(course_tree, "_save", save)
            raise OSError("simulated interruption")
        monkeypatch.setattr(course_tree, "_save", fail_once)
        with pytest.raises(OSError):
            course_tree.apply_commands(sid, request_id=request, expected_revision=tree["revision"], commands=command)
        with pytest.raises(WorkbenchError):
            course_tree.read_tree(sid)
        with pytest.raises(WorkbenchError):
            material_semantics._load(sid)
        replay = course_tree.apply_commands(sid, request_id=request, expected_revision=tree["revision"], commands=command)
        assert replay["duplicate"] and replay["count"] == 0
        assert course_tree.read_tree(sid)["count"] == 0
        assert material_semantics._load(sid)["files"]["mat_synthetic"]["bindings"] == []


def test_reparent_children_preserves_sibling_order(tmp_path):
    with helpers.isolated_runtime(tmp_path) as root:
        subject = helpers.make_subject(root, "tree order")
        sid = subject.subject_id
        def create(title, parent=None):
            return course_tree.apply_commands(sid, request_id=str(uuid.uuid4()), expected_revision=course_tree.read_tree(sid)["revision"], commands=[{"action": "create", "title": title, "node_kind": "chapter", "parent_id": parent}])
        create("before")
        tree = create("parent")
        parent = next(n["id"] for n in tree["nodes"] if n["title"] == "parent")
        create("after")
        create("child1", parent)
        tree = create("child2", parent)
        result = course_tree.apply_commands(sid, request_id=str(uuid.uuid4()), expected_revision=tree["revision"], commands=[{"action": "delete", "node_id": parent, "child_action": "reparent"}])
        assert [n["title"] for n in result["roots"]] == ["before", "child1", "child2", "after"]


def test_concurrent_delete_and_move_conflict(tmp_path):
    from concurrent.futures import ThreadPoolExecutor
    from deeptutor.subjects.learning.repository import RepositoryRevisionConflict

    with helpers.isolated_runtime(tmp_path) as root:
        subject = helpers.make_subject(root, "tree concurrency")
        sid = subject.subject_id
        tree = course_tree.apply_commands(sid, request_id=str(uuid.uuid4()), expected_revision="new", commands=[{"action": "create", "title": "A", "node_kind": "chapter"}, {"action": "create", "title": "B", "node_kind": "chapter"}])
        node = tree["nodes"][0]["id"]
        def run(command):
            try:
                course_tree.apply_commands(sid, request_id=str(uuid.uuid4()), expected_revision=tree["revision"], commands=[command])
                return "success"
            except RepositoryRevisionConflict:
                return "conflict"
        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(run, [{"action": "delete", "node_id": node}, {"action": "move", "node_id": node, "order": 1}]))
        assert sorted(results) == ["conflict", "success"]


def test_corrupt_journal_is_never_written_to_targets(tmp_path):
    import json
    with helpers.isolated_runtime(tmp_path) as root:
        subject = helpers.make_subject(root, "bad journal")
        sid = subject.subject_id
        course_tree.apply_commands(sid, request_id=str(uuid.uuid4()), expected_revision="new", commands=[{"action": "create", "title": "A", "node_kind": "chapter"}])
        meta = material_semantics._empty()
        material_semantics._save(sid, meta)
        before_tree = course_tree._path(sid).read_bytes()
        before_meta = material_semantics._path(sid).read_bytes()
        payload = {"tree": course_tree._load(sid), "semantics": meta}
        journal = subject.root / course_tree.JOURNAL_FILE
        for intent in (
            {**payload, "digest": "bad"},
            {"tree": {**payload["tree"], "nodes": [{"id": "bad"}]}, "semantics": meta},
            {"tree": payload["tree"], "semantics": {**meta, "files": {"mat_synthetic": {"bindings": [{"id": "bind_synthetic", "material_id": "mat_synthetic", "course_node_id": "cnd_missing", "source_scope": {"kind": "whole"}, "source_revision": "rev_test", "validity": "current"}]}}}},
        ):
            if "digest" not in intent:
                intent["digest"] = course_tree._digest(intent)
            journal.write_text(json.dumps(intent), encoding="utf-8")
            with pytest.raises(WorkbenchError):
                course_tree.recover_pending(sid)
            assert course_tree._path(sid).read_bytes() == before_tree
            assert material_semantics._path(sid).read_bytes() == before_meta


def test_startup_recovers_only_pending_subject_and_get_does_not_write(tmp_path):
    import json
    with helpers.isolated_runtime(tmp_path) as root:
        pending = helpers.make_subject(root, "pending")
        normal = helpers.make_subject(root, "normal")
        payload = {"tree": course_tree._empty(), "semantics": material_semantics._empty()}
        journal = pending.root / course_tree.JOURNAL_FILE
        journal.parent.mkdir(parents=True, exist_ok=True)
        journal.write_text(json.dumps({**payload, "digest": course_tree._digest(payload)}), encoding="utf-8")
        def snapshot(subject):
            return {p.relative_to(subject.root).as_posix(): p.read_bytes() for p in subject.root.rglob("*") if p.is_file()}
        before = snapshot(pending)
        normal_before = snapshot(normal)
        with pytest.raises(WorkbenchError):
            course_tree.read_tree(pending.subject_id)
        with pytest.raises(WorkbenchError):
            material_semantics._load(pending.subject_id)
        assert snapshot(pending) == before
        assert course_tree.recover_all_visible_workspaces() == 1
        assert snapshot(normal) == normal_before
        assert not journal.exists()
        assert course_tree.read_tree(pending.subject_id)["nodes"] == []
