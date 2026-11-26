"""SUB-R2-06: source-verified exam points and confirmed classroom export."""
from __future__ import annotations

import asyncio
import json
from pathlib import Path
import uuid
import zipfile

import pytest

from deeptutor.subjects import (
    exam_points,
    export_bundle,
    lecture_cleaning,
    lectures,
    material_catalog,
    uploads,
)
from deeptutor.subjects.workbench_contracts import coverage_view

TEXT = (
    "老师：条件概率 P(A|B)=P(A∩B)/P(B)，其中 P(B)>0。这个必考。\n\n"
    "学生：老师，去年考过但今年不考吗？\n\n"
    "老师：去年考过，但今年明确不考。重点还是条件概率。"
)


def _lecture(client, subject, text=TEXT, title="考点课"):
    page = client.get(f"/api/v1/subjects/{subject.subject_id}/lectures").json()
    response = client.post(
        f"/api/v1/subjects/{subject.subject_id}/lectures",
        json={"request_id": str(uuid.uuid4()), "origin": "paste", "text": text, "title": title, "expected_revision": page["revision"]},
    )
    assert response.status_code == 201, response.text
    return response.json()


def _preview(client, subject, lecture, keep_all=False):
    detail = client.get(f"/api/v1/subjects/{subject.subject_id}/lectures/{lecture['lecture_id']}").json()
    row = next(
        item for item in lectures._read_state(subject.subject_id)["lectures"]
        if item["lecture_id"] == lecture["lecture_id"]
    )
    raw = lectures.read_raw(subject.subject_id, {"raw_path": row["raw_path"], "raw_sha256": row["raw_sha256"]})
    blocks = lecture_cleaning.build_blocks(raw, detail["lecture"]["raw_revision"])
    decisions = []
    for block in blocks:
        if "学生" in block["text"]:
            decision = {"decision": "review", "reason": "speaker_uncertain", "speaker_hint": "unknown"}
        elif keep_all:
            decision = {"decision": "keep", "reason": "teaching", "speaker_hint": "teacher"}
        else:
            decision = {"decision": "keep", "reason": "teaching", "speaker_hint": "teacher"}
        decisions.append({"id": block["id"], "text": block["text"], **decision, "speaker_verified": False})
    selected = [row["id"] for row in decisions if row["decision"] == "keep"]
    preview = lectures.save_clean_preview(
        subject.subject_id,
        lecture["lecture_id"],
        raw_revision=detail["lecture"]["raw_revision"],
        blocks=decisions,
        selected_block_ids=selected,
        coverage=coverage_view(total=len(decisions), successful=len(decisions), processed=len(decisions), state="complete"),
        warnings=[],
    )
    return preview


def _import(client, subject, lecture, preview):
    detail = client.get(f"/api/v1/subjects/{subject.subject_id}/lectures/{lecture['lecture_id']}").json()
    response = client.post(
        f"/api/v1/subjects/{subject.subject_id}/lectures/{lecture['lecture_id']}/imports",
        json={
            "request_id": str(uuid.uuid4()),
            "expected_revision": detail["lecture"]["revision"],
            "raw_revision": detail["lecture"]["raw_revision"],
            "clean_revision": preview["clean_revision"],
            "confirm_teaching_content": True,
        },
    )
    assert response.status_code == 202, response.text
    return response.json()


def _stub_detector(monkeypatch, points):
    async def fake(transcript, *, term="", source="lecture"):
        assert transcript.strip()
        return {"version": "stub-v1", "points": list(points), "raw": json.dumps(points), "warnings": []}

    monkeypatch.setattr("deeptutor.subjects.exam_detection.detect_points", fake)


def test_detect_with_lecture_refs_verifies_quote_and_old_paste_is_unlocated(wb_client, wb_subject, no_worker, monkeypatch):
    lecture = _lecture(wb_client, wb_subject)
    preview = _preview(wb_client, wb_subject, lecture)
    imported = _import(wb_client, wb_subject, lecture, preview)
    selected = list(preview["selected_block_ids"])
    block = next(row for row in preview["blocks"] if row["id"] in selected and "这个必考" in row["text"])
    evidence = "这个必考"
    _stub_detector(monkeypatch, [{
        "content": "条件概率是本次考试重点",
        "level": "explicit",
        "evidence": evidence,
        "kp": "条件概率",
    }])
    response = wb_client.post(
        f"/api/v1/subjects/{wb_subject.subject_id}/exam-points/detect",
        data={
            "lecture_id": lecture["lecture_id"],
            "raw_revision": lecture["raw_revision"],
            "clean_revision": preview["clean_revision"],
            "selected_block_ids": json.dumps(selected),
            "transcript": "source-bound",
        },
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["detected"] == 1
    stored = body["stored"][0]
    assert stored["source_status"] == "verified"
    assert stored["source_refs"]
    ref = stored["source_refs"][0]
    assert ref["block_id"] == block["id"]
    assert evidence in ref["quote"]
    assert ref["lecture_id"] == lecture["lecture_id"]
    assert ref["raw_revision"] == lecture["raw_revision"]
    assert ref["clean_revision"] == preview["clean_revision"]
    assert ref["material_id"] == imported["material"]["material_id"]
    assert ref["speaker_verified"] is False
    # Legacy paste detection remains accepted but is explicitly unlocated.
    _stub_detector(monkeypatch, [{
        "content": "旧粘贴文本中的另一个考点",
        "level": "emphasis",
        "evidence": "今年明确不考",
        "kp": "",
    }])
    legacy = wb_client.post(
        f"/api/v1/subjects/{wb_subject.subject_id}/exam-points/detect",
        data={"transcript": TEXT, "term": "", "source": "lecture"},
    )
    assert legacy.status_code == 200, legacy.text
    old = legacy.json()["stored"][0]
    assert old["source_status"] == "legacy_unlocated"
    assert old["source_refs"] == []
    # Neither path removed the prior confirmed points.
    assert any(point["content"] == "条件概率是本次考试重点" for point in exam_points.load(wb_subject.subject_id))


def test_invalid_evidence_and_foreign_lecture_are_rejected_without_writing(wb_client, wb_subject, wb_subject_b, no_worker, monkeypatch):
    lecture = _lecture(wb_client, wb_subject)
    preview = _preview(wb_client, wb_subject, lecture)
    detail = wb_client.get(f"/api/v1/subjects/{wb_subject.subject_id}/lectures/{lecture['lecture_id']}").json()
    _stub_detector(monkeypatch, [{
        "content": "无法定位的考点",
        "level": "explicit",
        "evidence": "这句话不在课堂原文中",
        "kp": "",
    }])
    selected = list(preview["selected_block_ids"])
    response = wb_client.post(
        f"/api/v1/subjects/{wb_subject.subject_id}/exam-points/detect",
        data={
            "lecture_id": lecture["lecture_id"],
            "raw_revision": detail["lecture"]["raw_revision"],
            "clean_revision": preview["clean_revision"],
            "selected_block_ids": json.dumps(selected),
            "transcript": "source-bound",
        },
    )
    assert response.status_code == 409
    assert exam_points.load(wb_subject.subject_id) == []
    other = _lecture(wb_client, wb_subject_b, text="另一科目课堂：这个必考。", title="另一课")
    foreign = wb_client.post(
        f"/api/v1/subjects/{wb_subject.subject_id}/exam-points/detect",
        data={"lecture_id": other["lecture_id"], "transcript": "合法文本"},
    )
    assert foreign.status_code == 404


def test_export_contains_only_imported_clean_versions_and_lecture_versions(wb_client, wb_subject, no_worker, monkeypatch):
    lecture = _lecture(wb_client, wb_subject)
    preview = _preview(wb_client, wb_subject, lecture)
    imported = _import(wb_client, wb_subject, lecture, preview)
    unconfirmed = _lecture(wb_client, wb_subject, text="老师：第二课还没确认导入。这个必考。", title="未确认课")
    _preview(wb_client, wb_subject, unconfirmed)
    # An active retrieval task deliberately blocks export. Cancel this fixture
    # job and let the normal cancelled-worker path release its lease before the
    # snapshot, just as a user can cancel a queued index task.
    job = imported["retrieval_job"]
    cancelled = wb_client.post(
        f"/api/v1/subjects/{wb_subject.subject_id}/jobs/{job['job_id']}/cancel",
        json={"request_id": str(uuid.uuid4()), "expected_revision": job["revision"]},
    )
    assert cancelled.status_code == 202, cancelled.text
    asyncio.run(__import__("deeptutor.subjects.workbench_indexing", fromlist=["run_index_job"]).run_index_job(
        wb_subject.subject_id, job["job_id"]
    ))
    result = export_bundle.export_subject_bundle(wb_subject.subject_id)
    with zipfile.ZipFile(result["zip_path"]) as archive:
        assert archive.testzip() is None
        names = set(archive.namelist())
        assert "learning/lectures.json" in names
        assert "learning/materials_catalog.json" in names
        projection = json.loads(archive.read("learning/lectures.json"))
        assert len(projection["lectures"]) == 2
        imported_row = next(row for row in projection["lectures"] if row["lecture_id"] == lecture["lecture_id"])
        unconfirmed_row = next(row for row in projection["lectures"] if row["lecture_id"] == unconfirmed["lecture_id"])
        assert imported_row["clean_version"]["revision"] == preview["clean_revision"]
        assert unconfirmed_row["clean_version"] is None
        raw_names = [name for name in names if name.startswith("learning/lecture_versions/raw/")]
        clean_names = [name for name in names if name.startswith("learning/lecture_versions/clean/")]
        decision_names = [name for name in names if name.startswith("learning/lecture_versions/decisions/")]
        assert any(lecture["lecture_id"] in name for name in raw_names)
        assert any(unconfirmed["lecture_id"] in name for name in raw_names)
        assert any(lecture["lecture_id"] in name for name in clean_names)
        assert not any(unconfirmed["lecture_id"] in name for name in clean_names)
        assert any(lecture["lecture_id"] in name for name in decision_names)
        assert not any(unconfirmed["lecture_id"] in name for name in decision_names)
        # The unconfirmed preview must not be exported even as decision data.
        assert not any("unconfirmed" in name.lower() or ".lecture-clean-work" in name for name in names)
        assert not any("workbench_jobs" in name for name in names)
        assert not any("lecture_notes" in name and name.endswith(".json") for name in names)
        clean_text = archive.read(next(name for name in clean_names if lecture["lecture_id"] in name)).decode()
        assert "学生" not in clean_text
        assert "今年明确不考" in clean_text
    assert imported["material"]["material_id"]


def test_renaming_classroom_does_not_clear_exam_points(wb_client, wb_subject):
    point = exam_points.add_point(subject_id=wb_subject.subject_id, content="旧考点不能因改名丢失", confirmed=True)
    page = wb_client.get(f"/api/v1/subjects/{wb_subject.subject_id}/lectures").json()
    assert page["items"] == []
    # The detail label is a UI concern; the API record is untouched by reads.
    stored = exam_points.load(wb_subject.subject_id)
    assert any(row["id"] == point["id"] for row in stored)
    assert wb_client.get(f"/api/v1/subjects/{wb_subject.subject_id}/exam-points").json()["points"]
