"""DL-01 CAS, ownership, single-file commits and recoverable initialization."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import uuid

import pytest

from deeptutor.subjects import json_store, lectures, lessons
from deeptutor.subjects.workbench_errors import WorkbenchError
from tests.subject_workbench.test_lesson_contracts import register, tree


def rid():
    return str(uuid.uuid4())


def command(subject_id, lesson_id, fn, **kwargs):
    detail = lessons.get_lesson_detail(subject_id, lesson_id)
    return fn(subject_id, lesson_id, request_id=rid(),
              expected_revision=detail["lesson"]["revision"],
              expected_collection_revision=detail["collection_revision"], **kwargs)


def create(subject_id, title="新课时", **kwargs):
    return lessons.create_lesson(subject_id, request_id=rid(),
                                 expected_revision=lessons.collection_revision(subject_id), title=title, **kwargs)


def ungroup_all(subject_id):
    for item in lessons.list_lessons_page(subject_id)["items"]:
        command(subject_id, item["lesson_id"], lessons.dissolve_lesson)


def test_first_edit_materializes_all_four_and_replays_original_receipt(wb_subject):
    recordings = register(wb_subject, 4)
    subject_id = wb_subject.subject_id
    before = lessons.list_lessons_page(subject_id)
    first = before["items"][0]
    original_sources = {row["lecture_id"]: row for row in lectures._read_state(subject_id)["lectures"]}
    request = {"request_id": rid(), "expected_revision": first["revision"],
               "expected_collection_revision": before["revision"], "changes": {"title": " 改名后 "}}
    result = lessons.update_lesson(subject_id, first["lesson_id"], **request)
    after = lessons.list_lessons_page(subject_id)
    assert not after["projection_only"]
    assert {row["lesson_id"] for row in after["items"]} == {row["lesson_id"] for row in before["items"]}
    assert len(after["items"]) == 4
    assert result["lesson"]["title"] == "改名后"
    assert {row["lecture_id"]: row for row in lectures._read_state(subject_id)["lectures"]} == original_sources
    command(subject_id, first["lesson_id"], lessons.update_lesson, changes={"title": "再次改名"})
    assert lessons.update_lesson(subject_id, first["lesson_id"], **request) == result
    with pytest.raises(WorkbenchError) as caught:
        lessons.update_lesson(subject_id, first["lesson_id"], **{**request, "changes": {"title": "不同内容"}})
    assert caught.value.code.value == "idempotency_conflict"
    # Equivalent normalized payload replays even if whitespace differs.
    assert lessons.update_lesson(subject_id, first["lesson_id"], **{**request, "changes": {"title": "改名后"}}) == result
    assert len(recordings) == 4
    new_recording = register(wb_subject)[0]
    assert len(lessons.list_lessons_page(subject_id)["items"]) == 4
    assert [row["lecture_id"] for row in lessons.list_lesson_sources_page(subject_id)["items"]] == [new_recording["lecture_id"]]


def test_initial_write_checks_whole_legacy_baseline(wb_subject):
    register(wb_subject)
    before = lessons.list_lessons_page(wb_subject.subject_id)
    register(wb_subject)
    item = before["items"][0]
    with pytest.raises(WorkbenchError) as caught:
        lessons.update_lesson(wb_subject.subject_id, item["lesson_id"], request_id=rid(),
                              expected_revision=item["revision"], expected_collection_revision=before["revision"],
                              changes={"title": "不得丢失新来源"})
    assert caught.value.code.value == "revision_conflict"
    assert not lessons.state_path(wb_subject.subject_id).exists()
    assert len(lessons.list_lessons_page(wb_subject.subject_id)["items"]) == 2


def test_create_order_move_remove_dissolve_preserve_sources_and_history(wb_subject):
    subject_id = wb_subject.subject_id
    recordings = register(wb_subject, 3)
    ids = [row["lecture_id"] for row in recordings]
    source_bytes = (Path(wb_subject.root) / "lectures.json").read_bytes()
    ungroup_all(subject_id)
    first = create(subject_id, "第一节", members=[{"lecture_id": item} for item in ids])["lesson"]
    second = create(subject_id, "第二节")["lesson"]
    command(subject_id, first["lesson_id"], lessons.reorder_members, lecture_ids=list(reversed(ids)))
    metadata = command(subject_id, first["lesson_id"], lessons.update_member,
                       lecture_id=ids[1], changes={"label": "中段", "note": "用户备注", "activity": "quiz"})
    assert metadata["lesson"]["members"][1]["activity"] == "quiz"
    first_now = lessons.get_lesson_detail(subject_id, first["lesson_id"])
    second_now = lessons.get_lesson_detail(subject_id, second["lesson_id"])
    moved = lessons.move_member(subject_id, request_id=rid(), expected_collection_revision=first_now["collection_revision"],
                                 from_lesson_id=first["lesson_id"], to_lesson_id=second["lesson_id"],
                                 expected_from_revision=first_now["lesson"]["revision"],
                                 expected_to_revision=second_now["lesson"]["revision"], lecture_id=ids[1], position=0)
    assert [row["lecture_id"] for row in moved["from_lesson"]["members"]] == [ids[2], ids[0]]
    assert moved["to_lesson"]["members"][0]["note"] == "用户备注"
    assert moved["to_lesson"]["revision"] != second_now["lesson"]["revision"]
    command(subject_id, first["lesson_id"], lessons.remove_members, lecture_ids=[ids[0]])
    command(subject_id, first["lesson_id"], lessons.dissolve_lesson)
    historical = lessons.get_lesson_detail(subject_id, first["lesson_id"])
    assert historical["lesson"]["dissolved_at"] is not None
    assert historical["lesson"]["members"][0]["lecture_id"] == ids[2]
    assert historical["sources"][0]["assigned_lesson_id"] is None
    assert {row["lecture_id"] for row in lessons.list_lesson_sources_page(subject_id)["items"]} == {ids[0], ids[2]}
    assert (Path(wb_subject.root) / "lectures.json").read_bytes() == source_bytes
    for row in lectures._read_state(subject_id)["lectures"]:
        assert lectures.read_raw(subject_id, row) == "相同的课堂文字。"


def test_cross_subject_duplicate_and_incomplete_order_rejected(wb_subject, wb_subject_b):
    subject_id = wb_subject.subject_id
    own = register(wb_subject, 2)
    foreign = register(wb_subject_b)[0]
    empty = create(subject_id)["lesson"]
    before = lessons.state_path(subject_id).read_bytes()
    with pytest.raises(WorkbenchError) as caught:
        command(subject_id, empty["lesson_id"], lessons.add_members, members=[{"lecture_id": foreign["lecture_id"]}])
    assert caught.value.code.value == "lecture_not_found"
    with pytest.raises(WorkbenchError) as caught:
        command(subject_id, empty["lesson_id"], lessons.add_members, members=[{"lecture_id": own[0]["lecture_id"]}])
    assert caught.value.code.value == "lesson_membership_conflict"
    assert lessons.state_path(subject_id).read_bytes() == before
    owner = next(row for row in lessons.list_lessons_page(subject_id)["items"] if row["members"])
    with pytest.raises(WorkbenchError):
        command(subject_id, owner["lesson_id"], lessons.reorder_members, lecture_ids=[])
    with pytest.raises(WorkbenchError):
        command(subject_id, empty["lesson_id"], lessons.add_members,
                members=[{"lecture_id": own[0]["lecture_id"]}, {"lecture_id": own[0]["lecture_id"]}])
    assert lessons.state_path(subject_id).read_bytes() == before


def test_atomic_commit_failure_preserves_collection_and_receipt(wb_subject, monkeypatch):
    register(wb_subject, 2)
    subject_id = wb_subject.subject_id
    current = lessons.list_lessons_page(subject_id)
    item = current["items"][0]
    request = {"request_id": rid(), "expected_revision": item["revision"],
               "expected_collection_revision": current["revision"], "changes": {"title": "原子编辑"}}
    original = json_store.atomic_write_object

    def fail(path, payload):
        if path.name == lessons.LESSONS_NAME:
            raise OSError("injected before replacement")
        return original(path, payload)

    with monkeypatch.context() as patch:
        patch.setattr(json_store, "atomic_write_object", fail)
        with pytest.raises(OSError):
            lessons.update_lesson(subject_id, item["lesson_id"], **request)
    assert not lessons.state_path(subject_id).exists()
    assert lessons.list_lessons_page(subject_id) == current
    result = lessons.update_lesson(subject_id, item["lesson_id"], **request)
    assert lessons.update_lesson(subject_id, item["lesson_id"], **request) == result
    persisted = lessons.state_path(subject_id).read_bytes()
    current = lessons.get_lesson_detail(subject_id, item["lesson_id"])
    with monkeypatch.context() as patch:
        patch.setattr(json_store, "atomic_write_object", fail)
        with pytest.raises(OSError):
            command(subject_id, item["lesson_id"], lessons.dissolve_lesson)
    assert lessons.state_path(subject_id).read_bytes() == persisted


def test_two_concurrent_moves_cas_both_lessons_and_collection(wb_subject):
    subject_id = wb_subject.subject_id
    recording = register(wb_subject)[0]
    original = lessons.list_lessons_page(subject_id)["items"][0]
    target_a = create(subject_id, "目标A")["lesson"]
    target_b = create(subject_id, "目标B")["lesson"]
    revision = lessons.collection_revision(subject_id)

    def move(target):
        try:
            return lessons.move_member(subject_id, request_id=rid(), expected_collection_revision=revision,
                                       from_lesson_id=original["lesson_id"], to_lesson_id=target["lesson_id"],
                                       expected_from_revision=original["revision"], expected_to_revision=target["revision"],
                                       lecture_id=recording["lecture_id"], position=0)
        except WorkbenchError as exc:
            return exc

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(move, [target_a, target_b]))
    assert sum(isinstance(result, dict) for result in results) == 1
    assert sum(isinstance(result, WorkbenchError) and result.code.value == "revision_conflict" for result in results) == 1
    owners = [row["lesson_id"] for row in lessons.list_lessons_page(subject_id)["items"]
              if any(member["lecture_id"] == recording["lecture_id"] for member in row["members"])]
    assert len(owners) == 1 and owners[0] in {target_a["lesson_id"], target_b["lesson_id"]}
    current = lessons.get_lesson_detail(subject_id, owners[0])
    other = target_b if owners[0] == target_a["lesson_id"] else target_a
    with pytest.raises(WorkbenchError) as caught:
        lessons.move_member(subject_id, request_id=rid(), expected_collection_revision=current["collection_revision"],
                            from_lesson_id=owners[0], to_lesson_id=other["lesson_id"],
                            expected_from_revision=current["lesson"]["revision"], expected_to_revision="stale-target",
                            lecture_id=recording["lecture_id"], position=0)
    assert caught.value.code.value == "revision_conflict"


def test_apply_rollback_and_replay_survive_reopening_and_refuse_edits(wb_subject):
    subject_id = wb_subject.subject_id
    register(wb_subject, 4)
    original = (Path(wb_subject.root) / "lectures.json").read_bytes()
    preview = lessons.migration_preview(subject_id)
    request = {"request_id": rid(), "expected_revision": preview["revision"]}
    result = lessons.apply_migration(subject_id, **request)
    assert len(result["lessons"]) == 4
    assert lessons.apply_migration(subject_id, **request) == result
    assert lessons.migration_preview(subject_id)["can_rollback"]
    rollback = {"request_id": rid(), "expected_revision": result["collection_revision"],
                "migration_id": result["migration_receipt"]["migration_id"]}
    reverted = lessons.rollback_migration(subject_id, **rollback)
    assert lessons.collection_revision(subject_id) == reverted["collection_revision"]
    assert lessons.list_lessons_page(subject_id)["projection_only"]
    assert len(lessons.list_lessons_page(subject_id)["items"]) == 4
    assert lessons.rollback_migration(subject_id, **rollback) == reverted
    # An old apply replay returns the saved response and cannot apply again.
    assert lessons.apply_migration(subject_id, **request) == result
    assert lessons.list_lessons_page(subject_id)["projection_only"]
    result2 = lessons.apply_migration(subject_id, request_id=rid(), expected_revision=reverted["collection_revision"])
    assert result2["migration_receipt"]["migration_id"] != result["migration_receipt"]["migration_id"]
    first = result2["lessons"][0]
    command(subject_id, first["lesson_id"], lessons.update_lesson, changes={"note": "迁移后人工编辑"})
    conflict_preview = lessons.migration_preview(subject_id)
    assert conflict_preview["rollback_conflicts"] == [first["lesson_id"]]
    assert not conflict_preview["can_rollback"]
    with pytest.raises(WorkbenchError) as caught:
        lessons.rollback_migration(subject_id, request_id=rid(), expected_revision=conflict_preview["revision"],
                                    migration_id=result2["migration_receipt"]["migration_id"])
    assert caught.value.code.value == "lesson_migration_conflict"
    assert caught.value.public()["rollback_conflicts"] == [first["lesson_id"]]
    assert (Path(wb_subject.root) / "lectures.json").read_bytes() == original


def test_missing_registered_record_remains_visible_and_export_is_private(wb_subject):
    subject_id = wb_subject.subject_id
    recording = register(wb_subject)[0]
    migrated = lessons.apply_migration(subject_id, request_id=rid(), expected_revision=lessons.collection_revision(subject_id))
    lesson_id = migrated["lessons"][0]["lesson_id"]
    lectures._write_state(subject_id, [])
    detail = lessons.get_lesson_detail(subject_id, lesson_id)
    assert detail["lesson"]["members"][0]["lecture_id"] == recording["lecture_id"]
    source = detail["sources"][0]
    assert not source["record_available"] and source["source_reason"] == "lecture_missing"
    assert not source["raw_available"]
    assert lessons.migration_preview(subject_id)["missing_sources"][0]["lecture_id"] == recording["lecture_id"]
    exported = lessons.export_projection(subject_id)
    assert exported["lessons"][0]["members"][0]["lecture_id"] == recording["lecture_id"]
    assert exported["sources"][0]["lecture_id"] == recording["lecture_id"]
    assert exported["sources"][0]["audio_archive_path"] is None
    assert "requests" not in exported


def test_migration_stale_preview_and_failed_rollback_leave_receipts_intact(wb_subject, monkeypatch):
    subject_id = wb_subject.subject_id
    register(wb_subject)
    preview = lessons.migration_preview(subject_id)
    register(wb_subject)
    with pytest.raises(WorkbenchError) as caught:
        lessons.apply_migration(subject_id, request_id=rid(), expected_revision=preview["revision"])
    assert caught.value.code.value == "revision_conflict"
    assert not lessons.state_path(subject_id).exists()
    result = lessons.apply_migration(subject_id, request_id=rid(), expected_revision=lessons.collection_revision(subject_id))
    request = {"request_id": rid(), "expected_revision": result["collection_revision"],
               "migration_id": result["migration_receipt"]["migration_id"]}
    before = lessons.state_path(subject_id).read_bytes()

    def fail(*args, **kwargs):
        raise OSError("injected rollback replacement failure")

    with monkeypatch.context() as patch:
        patch.setattr(json_store, "atomic_write_object", fail)
        with pytest.raises(OSError):
            lessons.rollback_migration(subject_id, **request)
    assert lessons.state_path(subject_id).read_bytes() == before
    assert lessons.migration_preview(subject_id)["can_rollback"]
    rollback = lessons.rollback_migration(subject_id, **request)
    assert rollback["rolled_back"]
    assert lessons.rollback_migration(subject_id, **request) == rollback


def test_failed_move_has_no_half_ownership_or_receipt(wb_subject, monkeypatch):
    subject_id = wb_subject.subject_id
    recording = register(wb_subject)[0]
    source = lessons.list_lessons_page(subject_id)["items"][0]
    target = create(subject_id)["lesson"]
    request = {
        "request_id": rid(), "expected_collection_revision": lessons.collection_revision(subject_id),
        "from_lesson_id": source["lesson_id"], "to_lesson_id": target["lesson_id"],
        "expected_from_revision": source["revision"], "expected_to_revision": target["revision"],
        "lecture_id": recording["lecture_id"], "position": 0,
    }
    before = lessons.state_path(subject_id).read_bytes()

    def fail(*args, **kwargs):
        raise OSError("injected move replacement failure")

    with monkeypatch.context() as patch:
        patch.setattr(json_store, "atomic_write_object", fail)
        with pytest.raises(OSError):
            lessons.move_member(subject_id, **request)
    assert lessons.state_path(subject_id).read_bytes() == before
    assert lessons.get_lesson_detail(subject_id, source["lesson_id"])["lesson"]["members"]
    assert lessons.get_lesson_detail(subject_id, target["lesson_id"])["lesson"]["members"] == []
    result = lessons.move_member(subject_id, **request)
    assert lessons.move_member(subject_id, **request) == result


def test_rollback_keeps_sources_registered_after_initialization_ungrouped(wb_subject):
    subject_id = wb_subject.subject_id
    old = register(wb_subject, 2)
    result = lessons.apply_migration(subject_id, request_id=rid(), expected_revision=lessons.collection_revision(subject_id))
    new = register(wb_subject)[0]
    rollback = lessons.rollback_migration(subject_id, request_id=rid(), expected_revision=result["collection_revision"],
                                          migration_id=result["migration_receipt"]["migration_id"])
    assert lessons.collection_revision(subject_id) == rollback["collection_revision"]
    after_rollback = register(wb_subject)[0]
    page = lessons.list_lessons_page(subject_id)
    assert page["projection_only"] and len(page["items"]) == 2
    assert {member["lecture_id"] for row in page["items"] for member in row["members"]} == {row["lecture_id"] for row in old}
    assert {row["lecture_id"] for row in lessons.list_lesson_sources_page(subject_id)["items"]} == {
        new["lecture_id"], after_rollback["lecture_id"],
    }
    reapplied = lessons.apply_migration(subject_id, request_id=rid(), expected_revision=page["revision"])
    assert len(reapplied["lessons"]) == 2
    assert len(lessons.list_lesson_sources_page(subject_id)["items"]) == 2
    lessons.rollback_migration(subject_id, request_id=rid(), expected_revision=reapplied["collection_revision"],
                               migration_id=reapplied["migration_receipt"]["migration_id"])
    command(subject_id, page["items"][0]["lesson_id"], lessons.update_lesson, changes={"title": "再次显式编辑"})
    assert len(lessons.list_lessons_page(subject_id)["items"]) == 2
    assert len(lessons.list_lesson_sources_page(subject_id)["items"]) == 2
