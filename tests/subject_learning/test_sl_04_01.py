"""SL-04-01: course tree isolation, depth, cycles, moves and delete conflicts."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import uuid

import pytest

from deeptutor.subjects.learning import course_tree
from deeptutor.subjects.learning.repository import (
    RepositoryIdempotencyConflict,
    RepositoryRevisionConflict,
)
from deeptutor.subjects.workbench_errors import WorkbenchCode, WorkbenchError
from tests.phase1 import helpers


@pytest.fixture
def runtime(tmp_path: Path):
    with helpers.isolated_runtime(tmp_path) as root:
        yield root


@pytest.fixture
def subject(runtime: Path):
    return helpers.make_subject(runtime, "SL04目录科目")


@pytest.fixture
def subject_b(runtime: Path):
    return helpers.make_subject(runtime, "SL04目录科目B")


def _tree(subject):
    return course_tree.read_tree(subject.subject_id)


def _create(subject, title, *, parent=None, kind="chapter", expected=None, request_id=None):
    return course_tree.apply_commands(
        subject.subject_id,
        request_id=request_id or str(uuid.uuid4()),
        expected_revision=expected or _tree(subject)["revision"],
        commands=[
            {
                "action": "create",
                "parent_id": parent,
                "title": title,
                "node_kind": kind,
            }
        ],
    )


def test_no_tree_is_a_non_persistent_empty_projection(subject):
    path = Path("learning/course_structure.json")
    assert not (subject.root / path).exists()
    before = sorted(p.relative_to(subject.root).as_posix() for p in subject.root.rglob("*") if p.is_file())
    first = _tree(subject)
    second = _tree(subject)
    after = sorted(p.relative_to(subject.root).as_posix() for p in subject.root.rglob("*") if p.is_file())
    assert first == second
    assert first["revision"] == course_tree.EMPTY_REVISION
    assert first["nodes"] == [] and first["roots"] == []
    assert not (subject.root / path).exists()
    assert before == after


def test_create_edit_move_delete_reparent_and_request_replay(subject):
    created = _create(subject, "第一章")
    root_id = created["nodes"][0]["id"]
    child = _create(subject, "1.1 小节", parent=root_id, kind="section")
    child_id = next(node["id"] for node in child["nodes"] if node["parent_id"] == root_id)
    assert [node["title"] for node in child["roots"][0]["children"]] == ["1.1 小节"]

    updated = course_tree.apply_commands(
        subject.subject_id,
        request_id=str(uuid.uuid4()),
        expected_revision=child["revision"],
        commands=[
            {"action": "update", "node_id": child_id, "title": "1.1 改名"},
            {"action": "move", "node_id": child_id, "parent_id": None, "order": 0},
        ],
    )
    assert [node["id"] for node in updated["roots"]] == [child_id, root_id]
    assert next(row["title"] for row in updated["nodes"] if row["id"] == child_id) == "1.1 改名"

    replay_id = str(uuid.uuid4())
    before_replay = _tree(subject)["revision"]
    replay = _create(subject, "重放节点", expected=before_replay, request_id=replay_id)
    duplicate = course_tree.apply_commands(
        subject.subject_id,
        request_id=replay_id,
        expected_revision=before_replay,
        commands=[
            {
                "action": "create",
                "parent_id": None,
                "title": "重放节点",
                "node_kind": "chapter",
            }
        ],
    )
    assert duplicate["duplicate"] is True
    assert [node["id"] for node in duplicate["nodes"]] == [node["id"] for node in replay["nodes"]]


def test_same_request_id_different_payload_conflicts(subject):
    request_id = str(uuid.uuid4())
    _create(subject, "甲", request_id=request_id)
    with pytest.raises(RepositoryIdempotencyConflict):
        course_tree.apply_commands(
            subject.subject_id,
            request_id=request_id,
            expected_revision=course_tree.EMPTY_REVISION,
            commands=[
                {"action": "create", "parent_id": None, "title": "乙", "node_kind": "chapter"}
            ],
        )


def test_depth_eight_allowed_and_nine_rejected(subject):
    current = _tree(subject)["revision"]
    parent = None
    for index in range(8):
        result = _create(subject, f"层{index}", parent=parent, expected=current)
        parent = next(node["id"] for node in result["nodes"] if node["parent_id"] == parent)
        current = result["revision"]
    # The eighth node is at depth 8; a child would be depth 9.
    with pytest.raises(WorkbenchError):
        _create(subject, "层8", parent=parent, expected=current)


def test_cycle_and_self_move_are_rejected_without_writing(subject):
    a = _create(subject, "A")
    a_id = a["nodes"][0]["id"]
    b = _create(subject, "B", parent=a_id)
    b_id = next(node["id"] for node in b["nodes"] if node["parent_id"] == a_id)
    before = _tree(subject)
    with pytest.raises(WorkbenchError):
        course_tree.apply_commands(
            subject.subject_id,
            request_id=str(uuid.uuid4()),
            expected_revision=before["revision"],
            commands=[{"action": "move", "node_id": a_id, "parent_id": b_id}],
        )
    with pytest.raises(WorkbenchError):
        course_tree.apply_commands(
            subject.subject_id,
            request_id=str(uuid.uuid4()),
            expected_revision=before["revision"],
            commands=[{"action": "move", "node_id": a_id, "parent_id": a_id}],
        )
    assert _tree(subject) == before


def test_delete_with_children_requires_explicit_reparent_and_never_deletes_them(subject):
    parent = _create(subject, "父")["nodes"][0]["id"]
    child = _create(subject, "子", parent=parent)
    child_id = next(node["id"] for node in child["nodes"] if node["parent_id"] == parent)
    before = _tree(subject)
    with pytest.raises(WorkbenchError) as error:
        course_tree.apply_commands(
            subject.subject_id,
            request_id=str(uuid.uuid4()),
            expected_revision=before["revision"],
            commands=[{"action": "delete", "node_id": parent}],
        )
    assert error.value.code == WorkbenchCode.COURSE_CONFLICT
    assert _tree(subject) == before

    deleted = course_tree.apply_commands(
        subject.subject_id,
        request_id=str(uuid.uuid4()),
        expected_revision=before["revision"],
        commands=[{"action": "delete", "node_id": parent, "child_action": "reparent", "reparent_to": None}],
    )
    assert deleted["count"] == 1
    assert deleted["nodes"][0]["id"] == child_id
    assert deleted["nodes"][0]["parent_id"] is None


def test_cross_subject_same_names_are_isolated_and_chinese_english_titles_coexist(subject, subject_b):
    a = _create(subject, "Chapter / 第一章")
    b = _create(subject_b, "Chapter / 第一章")
    assert a["nodes"][0]["id"] != b["nodes"][0]["id"]
    assert _tree(subject)["count"] == 1
    assert _tree(subject_b)["count"] == 1
    both = _create(subject, "第一章", expected=a["revision"])
    assert both["count"] == 2
    assert {row["title"] for row in both["nodes"]} == {"Chapter / 第一章", "第一章"}


def test_concurrent_moves_one_wins_and_one_revision_conflict(subject):
    parent_a = next(row["id"] for row in _create(subject, "A")["nodes"] if row["title"] == "A")
    parent_b = next(row["id"] for row in _create(subject, "B", expected=_tree(subject)["revision"])["nodes"] if row["title"] == "B")
    node = next(row["id"] for row in _create(subject, "C", expected=_tree(subject)["revision"])["nodes"] if row["title"] == "C")
    before = _tree(subject)
    results: list[str] = []

    def move(parent: str) -> None:
        try:
            course_tree.apply_commands(
                subject.subject_id,
                request_id=str(uuid.uuid4()),
                expected_revision=before["revision"],
                commands=[{"action": "move", "node_id": node, "parent_id": parent, "order": 0}],
            )
            results.append(parent)
        except RepositoryRevisionConflict:
            results.append("conflict")

    with ThreadPoolExecutor(max_workers=2) as pool:
        list(pool.map(move, [parent_a, parent_b]))
    assert results.count("conflict") == 1
    assert len(results) == 2
    final = _tree(subject)
    assert final["nodes"][-1]["id"] == node or any(row["id"] == node for row in final["nodes"])


def test_2000_node_boundary_and_compact_tree_projection(subject):
    commands = [
        {"action": "create", "parent_id": None, "title": f"节点{index}", "node_kind": "chapter"}
        for index in range(2000)
    ]
    created = course_tree.apply_commands(
        subject.subject_id,
        request_id=str(uuid.uuid4()),
        expected_revision=course_tree.EMPTY_REVISION,
        commands=commands,
    )
    assert created["count"] == 2000
    assert len(created["roots"]) == 2000
    with pytest.raises(WorkbenchError):
        _create(subject, "第2001个", expected=created["revision"])


def test_same_labels_in_two_workspaces_never_share_node_ids(tmp_path):
    with helpers.isolated_runtime(tmp_path / "user-a") as root_a:
        subject_a = helpers.make_subject(root_a, "同名用户科目")
        created_a = _create(subject_a, "共享章")
        id_a = created_a["nodes"][0]["id"]
    with helpers.isolated_runtime(tmp_path / "user-b") as root_b:
        subject_b = helpers.make_subject(root_b, "同名用户科目")
        assert _tree(subject_b)["nodes"] == []
        created_b = _create(subject_b, "共享章")
        id_b = created_b["nodes"][0]["id"]
        assert id_a != id_b
        assert created_b["count"] == 1
