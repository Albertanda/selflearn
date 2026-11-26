"""SUB-R2-01: immutable lecture snapshots, ASR/legacy sources and raw edits."""
from __future__ import annotations

import json
from pathlib import Path
import uuid

import pytest

from deeptutor.services.asr import job_store
from deeptutor.subjects import lectures


def _legacy_source(subject, name: str = "旧课.m4a", text: str = "旧课堂原文：条件概率。") -> Path:
    directory = Path(subject.materials) / "lecture"
    directory.mkdir(parents=True, exist_ok=True)
    (directory / name).write_bytes(b"ID3-fake-audio")
    target = directory / f"{name}.transcript.txt"
    target.write_text(text, encoding="utf-8")
    return target


def _asr_source(subject, text: str = "ASR课堂：这个必考。", name: str = "新录音.wav") -> str:
    job_id = uuid.uuid4().hex
    directory = job_store.job_dir(subject.subject_id, job_id, create=True)
    transcript = Path(subject.materials) / "lecture" / f"{name}.transcript.txt"
    transcript.parent.mkdir(parents=True, exist_ok=True)
    transcript.write_text(text, encoding="utf-8")
    manifest = {
        "schema_version": 1,
        "job_id": job_id,
        "subject_id": subject.subject_id,
        "request_id": str(uuid.uuid4()),
        "request_signature": "x" * 64,
        "language": "zh",
        "config_fingerprint": "y" * 64,
        "status": "completed",
        "phase": "finished",
        "revision": 5,
        "created_at": "2026-10-26T00:00:00Z",
        "updated_at": "2026-10-26T00:00:00Z",
        "files": [{"file_index": 0, "name": name, "size_bytes": len(b"audio"), "sha256": "a" * 64}],
        "chunks": [{"chunk_id": "c1", "file_index": 0, "chunk_index": 0, "status": "success", "text_path": "text/c1.txt", "text_sha256": "b" * 64,
                    "start_sample": 0, "end_sample": 16000}],
        "progress": {},
        "error": None,
        "result": {"files": 1, "transcripts": 1},
        "worker": None,
        "cancel_requested": False,
    }
    job_store.write_manifest(subject.subject_id, job_id, manifest)
    chunk_maps = [[{"start_char": 0, "end_char": len(text), "start_ms": 0, "end_ms": 1000, "accuracy": "chunk"}]]
    job_store.write_result(subject.subject_id, job_id, {
        "operation": "transcribe",
        "job_id": job_id,
        "files": [name],
        "transcripts": [{"file": name, "text": text, "model": "stub"}],
        "chunk_maps": chunk_maps,
    })
    return job_id


def _page(client, subject):
    response = client.get(f"/api/v1/subjects/{subject.subject_id}/lectures")
    assert response.status_code == 200, response.text
    return response.json()


def _register(client, subject, body):
    return client.post(
        f"/api/v1/subjects/{subject.subject_id}/lectures",
        json={"request_id": str(uuid.uuid4()), **body},
    )


def test_legacy_transcript_without_asr_job_is_visible_and_registerable_without_get_migration(wb_client, wb_subject):
    transcript = _legacy_source(wb_subject)
    before = transcript.read_bytes()
    first = _page(wb_client, wb_subject)
    assert first["items"] == []
    assert first["revision"].startswith("lec0_")
    source = next(row for row in first["available_sources"] if row["origin"] == "legacy" and row["available"])
    assert source["asr_job_id"] is None
    assert source["registered_lecture_id"] is None
    assert not (Path(wb_subject.root) / "lectures.json").exists()
    assert transcript.read_bytes() == before

    response = _register(wb_client, wb_subject, {
        "origin": "legacy",
        "legacy_source_id": source["source_id"],
        "title": "旧课堂历史",
        "expected_revision": first["revision"],
    })
    assert response.status_code == 201, response.text
    lecture = response.json()
    assert set(lecture) == {
        "lecture_id", "subject_id", "revision", "title", "origin", "asr_job_id",
        "file_index", "raw_revision", "raw_sha256", "clean_revision",
        "import_state", "imported_material_id", "created_at", "updated_at",
        "legacy_source_id",
    }
    assert lecture["origin"] == "legacy"
    assert lecture["legacy_source_id"] == source["source_id"]
    assert lecture["import_state"] == "not_imported"
    detail = wb_client.get(
        f"/api/v1/subjects/{wb_subject.subject_id}/lectures/{lecture['lecture_id']}"
    ).json()
    assert detail["raw"]["time_accuracy"] is None
    assert detail["speaker_verified"] is False
    assert detail["source"]["available"] is True
    text = wb_client.get(
        f"/api/v1/subjects/{wb_subject.subject_id}/lectures/{lecture['lecture_id']}/text",
        params={"view": "raw"},
    ).json()
    assert "条件概率" in text["blocks"][0]["text"]
    assert transcript.read_bytes() == before


def test_asr_sources_are_per_file_and_keep_only_chunk_time(wb_client, wb_subject):
    first_job = _asr_source(wb_subject, "第一份转写：公式 P(A|B)。", "第一课.wav")
    second_job = _asr_source(wb_subject, "第二份转写：例题 1。", "第二课.wav")
    page = _page(wb_client, wb_subject)
    assert len(page["items"]) == 0
    asr = [row for row in page["available_sources"] if row["origin"] == "asr"]
    assert {row["asr_job_id"] for row in asr} == {first_job, second_job}
    assert len({row["source_id"] for row in asr}) == 2
    target = next(row for row in asr if row["asr_job_id"] == first_job)
    registered = _register(wb_client, wb_subject, {
        "origin": "asr",
        "asr_job_id": first_job,
        "file_index": 0,
        "title": "第一课",
        "expected_revision": page["revision"],
    })
    assert registered.status_code == 201, registered.text
    lecture = registered.json()
    detail = wb_client.get(
        f"/api/v1/subjects/{wb_subject.subject_id}/lectures/{lecture['lecture_id']}"
    ).json()
    assert detail["raw"]["time_accuracy"] == "chunk"
    assert detail["raw"]["time_chunks"][0]["accuracy"] == "chunk"
    assert detail["raw"]["time_chunks"][0]["end_ms"] == 1000
    # The second file is still a separate lecture, not merged into the first.
    sources = _page(wb_client, wb_subject)["available_sources"]
    assert all(item["asr_job_id"] != first_job or item["registered_lecture_id"] == lecture["lecture_id"] for item in sources)
    assert any(item["asr_job_id"] == second_job and item["registered_lecture_id"] is None for item in sources)


def test_paste_and_edit_are_new_snapshots_and_do_not_touch_asr_publication(wb_client, wb_subject):
    asr_job = _asr_source(wb_subject, "原始 ASR 转写不能被我改写。", "原始课.wav")
    published = Path(wb_subject.materials) / "lecture" / "原始课.wav.transcript.txt"
    before = published.read_bytes()
    page = _page(wb_client, wb_subject)
    source = next(row for row in page["available_sources"] if row["asr_job_id"] == asr_job)
    registered = _register(wb_client, wb_subject, {
        "origin": "asr", "asr_job_id": asr_job, "file_index": 0,
        "title": "原始课堂", "expected_revision": page["revision"],
    }).json()
    assert published.read_bytes() == before
    updated = wb_client.post(
        f"/api/v1/subjects/{wb_subject.subject_id}/lectures/{registered['lecture_id']}/raw-revisions",
        json={
            "request_id": str(uuid.uuid4()),
            "expected_revision": registered["revision"],
            "text": "人工编辑后的原文，时间定位应为空。",
        },
    )
    assert updated.status_code == 201, updated.text
    changed = updated.json()
    assert changed["raw_revision"] != registered["raw_revision"]
    assert published.read_bytes() == before
    detail = wb_client.get(
        f"/api/v1/subjects/{wb_subject.subject_id}/lectures/{changed['lecture_id']}"
    ).json()
    assert detail["raw"]["user_edited"] is True
    assert detail["raw"]["time_accuracy"] is None
    assert detail["raw"]["time_chunks"] == []
    assert detail["clean"] is None
    old = wb_client.get(
        f"/api/v1/subjects/{wb_subject.subject_id}/lectures/{changed['lecture_id']}/text",
        params={"view": "raw", "revision": registered["raw_revision"]},
    )
    assert old.status_code == 200, old.text
    assert "原始 ASR 转写不能被我改写。" in "".join(row["text"] for row in old.json()["blocks"])


def test_duplicate_registration_and_changed_legacy_source_are_explicit(wb_client, wb_subject):
    transcript = _legacy_source(wb_subject)
    page = _page(wb_client, wb_subject)
    source = next(row for row in page["available_sources"] if row["available"])
    request_id = str(uuid.uuid4())
    payload = {
        "request_id": request_id,
        "origin": "legacy",
        "legacy_source_id": source["source_id"],
        "title": "旧课",
        "expected_revision": page["revision"],
    }
    first = wb_client.post(f"/api/v1/subjects/{wb_subject.subject_id}/lectures", json=payload)
    assert first.status_code == 201
    # Same request replays the same result even though the collection revision advanced.
    replay = wb_client.post(f"/api/v1/subjects/{wb_subject.subject_id}/lectures", json=payload)
    assert replay.status_code == 201
    assert replay.json() == first.json()
    transcript.write_text("来源已经变化", encoding="utf-8")
    second = _page(wb_client, wb_subject)
    changed = next(row for row in second["available_sources"] if row["source_id"] == source["source_id"])
    assert changed["available"] is False
    assert changed["reason"] == "source_changed"
    rejected = _register(wb_client, wb_subject, {
        "origin": "legacy",
        "legacy_source_id": source["source_id"],
        "title": "旧课",
        "expected_revision": second["revision"],
    })
    assert rejected.status_code == 409


def test_paste_text_is_bounded_and_get_does_not_migrate(wb_client, wb_subject):
    page = _page(wb_client, wb_subject)
    body = {
        "request_id": str(uuid.uuid4()),
        "origin": "paste",
        "text": "x" * 512001,
        "title": "超长",
        "expected_revision": page["revision"],
    }
    response = wb_client.post(f"/api/v1/subjects/{wb_subject.subject_id}/lectures", json=body)
    assert response.status_code == 400
    assert not (Path(wb_subject.root) / "lectures.json").exists()
    again = _page(wb_client, wb_subject)
    assert again["items"] == []
    assert not (Path(wb_subject.root) / "lectures.json").exists()


def test_registered_lectures_and_available_sources_have_independent_pagination(wb_client, wb_subject):
    for index in range(3):
        _legacy_source(wb_subject, f"分页{index}.m4a", f"第 {index} 课：条件概率。")
    first = wb_client.get(f"/api/v1/subjects/{wb_subject.subject_id}/lectures?limit=1").json()
    assert len(first["items"]) == 0
    assert len(first["available_sources"]) == 1
    assert first["sources_next_cursor"]
    assert first["next_cursor"] is None
    source_page = wb_client.get(
        f"/api/v1/subjects/{wb_subject.subject_id}/lectures?limit=1&sources_cursor={first['sources_next_cursor']}"
    ).json()
    assert source_page["available_sources"][0]["source_id"] != first["available_sources"][0]["source_id"]
    all_sources = wb_client.get(f"/api/v1/subjects/{wb_subject.subject_id}/lectures?limit=100").json()["available_sources"]
    for source in all_sources:
        page = wb_client.get(f"/api/v1/subjects/{wb_subject.subject_id}/lectures").json()
        assert wb_client.post(
            f"/api/v1/subjects/{wb_subject.subject_id}/lectures",
            json={
                "request_id": str(uuid.uuid4()), "origin": "legacy",
                "legacy_source_id": source["source_id"], "title": source["title"],
                "expected_revision": page["revision"],
            },
        ).status_code == 201
    items = wb_client.get(f"/api/v1/subjects/{wb_subject.subject_id}/lectures?limit=2").json()
    assert len(items["items"]) == 2
    assert items["next_cursor"] and items["sources_next_cursor"]
    second = wb_client.get(
        f"/api/v1/subjects/{wb_subject.subject_id}/lectures?limit=2&cursor={items['next_cursor']}"
        f"&sources_cursor={items['sources_next_cursor']}"
    ).json()
    assert len(second["items"]) == 1
    assert second["next_cursor"] is None
    all_ids = {row["lecture_id"] for row in items["items"]} | {row["lecture_id"] for row in second["items"]}
    assert len(all_ids) == 3


def test_one_asr_job_with_multiple_files_registers_each_file_independently(wb_client, wb_subject):
    job_id = uuid.uuid4().hex
    job_store.job_dir(wb_subject.subject_id, job_id, create=True)
    names = ["第一段.wav", "第二段.wav"]
    texts = ["第一个音频：条件概率。", "第二个音频：全概率公式。"]
    directory = Path(wb_subject.materials) / "lecture"
    directory.mkdir(parents=True, exist_ok=True)
    for name, text in zip(names, texts):
        (directory / f"{name}.transcript.txt").write_text(text, encoding="utf-8")
    manifest = {
        "schema_version": 1,
        "job_id": job_id,
        "subject_id": wb_subject.subject_id,
        "request_id": str(uuid.uuid4()),
        "request_signature": "m" * 64,
        "language": "zh",
        "config_fingerprint": "n" * 64,
        "status": "completed",
        "phase": "finished",
        "revision": 4,
        "created_at": "2026-10-26T00:00:00Z",
        "updated_at": "2026-10-26T00:00:00Z",
        "files": [
            {"file_index": index, "name": name, "size_bytes": 10, "sha256": str(index) * 64}
            for index, name in enumerate(names)
        ],
        "chunks": [],
        "progress": {},
        "error": None,
        "result": {"files": 2, "transcripts": 2},
    }
    job_store.write_manifest(wb_subject.subject_id, job_id, manifest)
    job_store.write_result(wb_subject.subject_id, job_id, {
        "operation": "transcribe", "job_id": job_id, "files": names,
        "transcripts": [{"file": name, "text": text, "model": "stub"} for name, text in zip(names, texts)],
        "chunk_maps": [[], []],
    })
    page = _page(wb_client, wb_subject)
    sources = [row for row in page["available_sources"] if row["asr_job_id"] == job_id]
    assert {row["file_index"] for row in sources} == {0, 1}
    first = _register(wb_client, wb_subject, {
        "origin": "asr", "asr_job_id": job_id, "file_index": 0,
        "title": "第一段", "expected_revision": page["revision"],
    })
    assert first.status_code == 201, first.text
    page2 = _page(wb_client, wb_subject)
    second = _register(wb_client, wb_subject, {
        "origin": "asr", "asr_job_id": job_id, "file_index": 1,
        "title": "第二段", "expected_revision": page2["revision"],
    })
    assert second.status_code == 201, second.text
    assert first.json()["raw_sha256"] != second.json()["raw_sha256"]
    one = wb_client.get(
        f"/api/v1/subjects/{wb_subject.subject_id}/lectures/{first.json()['lecture_id']}/text"
    ).json()
    two = wb_client.get(
        f"/api/v1/subjects/{wb_subject.subject_id}/lectures/{second.json()['lecture_id']}/text"
    ).json()
    assert "条件概率" in "".join(row["text"] for row in one["blocks"])
    assert "全概率公式" in "".join(row["text"] for row in two["blocks"])
    assert "全概率公式" not in "".join(row["text"] for row in one["blocks"])
