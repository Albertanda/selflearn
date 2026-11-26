"""DL-01 compatibility projection, source identity and GET safety."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
import uuid

import pytest

from deeptutor.subjects import lectures, lessons, lesson_contracts
from deeptutor.subjects.workbench_errors import WorkbenchError


def register(subject, count=1, *, text="相同的课堂文字。", title="同名录音"):
    return [lectures.register_paste(
        subject.subject_id, text=text, title=title,
        expected_revision=lectures.collection_revision(subject.subject_id),
        request_id=str(uuid.uuid4()),
    ) for _ in range(count)]


def tree(root):
    root = Path(root)
    return {str(path.relative_to(root)): hashlib.sha256(path.read_bytes()).hexdigest()
            if path.is_file() else "directory" for path in root.rglob("*")}


def test_empty_and_legacy_gets_are_read_only_with_stable_distinct_ids(wb_subject, monkeypatch):
    subject_id = wb_subject.subject_id
    before = tree(wb_subject.root)
    first = lessons.list_lessons_page(subject_id)
    assert first == lessons.list_lessons_page(subject_id)
    assert first["items"] == [] and first["projection_only"]
    assert tree(wb_subject.root) == before
    recordings = register(wb_subject, 4)
    before = tree(wb_subject.root)

    def forbidden(*args, **kwargs):
        raise AssertionError("GET attempted a lock or mutation")

    monkeypatch.setattr(lessons, "_transaction", forbidden)
    monkeypatch.setattr(lessons, "_write", forbidden)
    monkeypatch.setattr("deeptutor.subjects.workbench_indexing.queue_job", forbidden)
    page = lessons.list_lessons_page(subject_id)
    assert len(page["items"]) == 4
    assert len({item["lesson_id"] for item in page["items"]}) == 4
    assert len({item["raw_revision"] for item in recordings}) == 1
    assert {item["members"][0]["lecture_id"] for item in page["items"]} == {
        item["lecture_id"] for item in recordings
    }
    for row in page["items"]:
        assert lesson_contracts.validate_public_lesson(row) == row
        assert row["lesson_id"] == lesson_contracts.stable_lesson_id(subject_id, row["members"][0]["lecture_id"])
        detail = lessons.get_lesson_detail(subject_id, row["lesson_id"])
        assert detail["sources"][0]["lecture_id"] == row["members"][0]["lecture_id"]
        assert detail["sources"][0]["raw_available"]
        assert not detail["sources"][0]["audio_available"]
        assert detail["sources"][0]["audio_reason"] == "not_recorded"
    assert lessons.list_lesson_sources_page(subject_id)["items"] == []
    assert len(lessons.list_lesson_sources_page(subject_id, assigned=True)["items"]) == 4
    assert len(lessons.migration_preview(subject_id)["lessons"]) == 4
    exported = lessons.export_projection(subject_id)
    assert len(exported["sources"]) == 4
    assert str(wb_subject.root) not in json.dumps(exported)
    assert tree(wb_subject.root) == before
    assert not lessons.state_path(subject_id).exists()


@pytest.mark.parametrize("changes", [
    {"title": "x" * 201}, {"title": ""}, {"title": "bad\x00title"},
    {"note": "x" * 4001}, {"note": "bad\rnote"}, {"date": "2026-02-30"},
    {"date": "20261115"}, {"unexpected": True},
])
def test_metadata_limits_are_explicit_and_never_truncate(changes):
    with pytest.raises(WorkbenchError) as caught:
        lesson_contracts.lesson_changes(changes)
    assert caught.value.code.value == "invalid_input"
    assert "请" in caught.value.public()["error"]["message"]


def test_valid_notes_dates_and_member_metadata():
    assert lesson_contracts.lesson_changes({"note": "课堂备注\n第二行\t缩进", "date": "2024-02-29"}) == {
        "note": "课堂备注\n第二行\t缩进", "date": "2024-02-29",
    }
    recording = "lec_" + str(uuid.uuid4())
    row = lesson_contracts.member({"lecture_id": recording, "label": " 第 1 段 ", "activity": "break"}, order=0)
    assert row == {"lecture_id": recording, "order": 0, "label": "第 1 段", "note": "", "activity": "break"}
    with pytest.raises(WorkbenchError):
        lesson_contracts.members([{**row, "order": 1}])
    with pytest.raises(WorkbenchError):
        lesson_contracts.members([{"lecture_id": recording}, {"lecture_id": recording}])


def test_audio_original_and_snapshot_availability_are_independent(wb_subject):
    from tests.subject_workbench.test_lectures import _legacy_source

    transcript = _legacy_source(wb_subject)
    source = lectures.list_sources(wb_subject.subject_id)[0]
    recording = lectures.register_legacy(
        wb_subject.subject_id, legacy_source_id=source["source_id"], title="独立来源",
        expected_revision=lectures.collection_revision(wb_subject.subject_id), request_id=str(uuid.uuid4()),
    )
    lesson_id = lesson_contracts.stable_lesson_id(wb_subject.subject_id, recording["lecture_id"])

    def source_view():
        return lessons.get_lesson_detail(wb_subject.subject_id, lesson_id)["sources"][0]

    assert source_view()["audio_available"] and source_view()["raw_available"]
    exported = lessons.export_projection(wb_subject.subject_id)["sources"][0]
    assert exported["audio_included"]
    assert exported["audio_archive_path"] == "learning/materials/lecture/旧课.m4a"
    audio = transcript.with_name(transcript.name.removesuffix(".transcript.txt"))
    audio.unlink()
    state = source_view()
    assert not state["audio_available"]
    assert state["audio_reason"] == "audio_missing"
    assert state["raw_available"] and state["source_available"]
    exported = lessons.export_projection(wb_subject.subject_id)["sources"][0]
    assert not exported["audio_included"] and exported["audio_archive_path"] is None
    transcript.unlink()
    state = source_view()
    assert not state["source_available"] and state["source_reason"] == "source_missing"
    assert state["raw_available"]
    row = lectures._read_state(wb_subject.subject_id)["lectures"][0]
    (Path(wb_subject.root) / row["raw_path"]).unlink()
    assert not source_view()["raw_available"]
    assert len(lessons.migration_preview(wb_subject.subject_id)["missing_sources"]) == 1


def test_asr_audio_resolution_uses_job_and_file_not_identical_text(wb_subject, monkeypatch):
    from deeptutor.services.asr import job_store
    from tests.subject_workbench.test_lectures import _asr_source

    ids = []
    for name in ("第一份.wav", "第二份.wav"):
        job_id = _asr_source(wb_subject, text="完全相同的文字", name=name)
        audio = Path(wb_subject.materials) / "lecture" / name
        audio.write_bytes(name.encode())
        manifest = job_store.read_manifest(wb_subject.subject_id, job_id)
        manifest["files"][0]["input_path"] = "input/f0000.wav"
        manifest["files"][0]["sha256"] = hashlib.sha256(name.encode()).hexdigest()
        job_store.write_manifest(wb_subject.subject_id, job_id, manifest)
        row = lectures.register_asr(
            wb_subject.subject_id, asr_job_id=job_id, file_index=0, title="同名课时",
            expected_revision=lectures.collection_revision(wb_subject.subject_id), request_id=str(uuid.uuid4()),
        )
        ids.append((job_id, row["lecture_id"]))
    lessons._verified_audio_digest.cache_clear()
    original_hash = lectures._sha_file
    calls = []

    def counted_hash(path):
        calls.append(path.name)
        return original_hash(path)

    monkeypatch.setattr(lectures, "_sha_file", counted_hash)
    # Registered recordings must remain readable even when the candidate
    # projection's capped ASR discovery no longer includes these jobs.
    monkeypatch.setattr(lectures, "list_sources", lambda _subject_id: [])
    first_page = lessons.list_lesson_sources_page(wb_subject.subject_id, assigned=True, limit=1)
    assert first_page["items"][0]["source_available"]
    assert len(calls) == 1  # Availability reads only the requested page.
    lessons.list_lesson_sources_page(wb_subject.subject_id, assigned=True, limit=1)
    assert len(calls) == 1  # Unchanged audio is not repeatedly scanned.
    lessons.list_lesson_sources_page(wb_subject.subject_id, assigned=True, limit=1, cursor=first_page["next_cursor"])
    assert len(calls) == 2
    first_audio = Path(wb_subject.materials) / "lecture" / "第一份.wav"
    first_audio.unlink()
    sources = {row["lecture_id"]: row for row in lessons.list_lesson_sources_page(wb_subject.subject_id, assigned=True)["items"]}
    assert not sources[ids[0][1]]["audio_available"]
    assert sources[ids[1][1]]["audio_available"]
    assert all(row["raw_available"] for row in sources.values())
    (Path(wb_subject.materials) / "lecture" / "第二份.wav").write_bytes(b"replacement audio")
    sources = lessons.list_lesson_sources_page(wb_subject.subject_id, assigned=None)["items"]
    second = next(row for row in sources if row["lecture_id"] == ids[1][1])
    assert not second["audio_available"] and second["audio_reason"] == "audio_changed"
    assert len(calls) == 3  # File replacement invalidates the cached identity.


def test_pagination_is_bound_to_content_and_does_not_repeat_members(wb_subject):
    register(wb_subject, 4)
    first = lessons.list_lessons_page(wb_subject.subject_id, limit=2)
    second = lessons.list_lessons_page(wb_subject.subject_id, limit=2, cursor=first["next_cursor"])
    assert len(first["items"] + second["items"]) == 4
    assert len({row["lesson_id"] for row in first["items"] + second["items"]}) == 4
    assert second["next_cursor"] is None
    register(wb_subject)
    with pytest.raises(WorkbenchError) as caught:
        lessons.list_lessons_page(wb_subject.subject_id, limit=2, cursor=first["next_cursor"])
    assert caught.value.status_code == 409
