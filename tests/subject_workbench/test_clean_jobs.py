"""SUB-R2-03: persistent lecture_clean jobs, strict failures, cancel and recovery."""
from __future__ import annotations

import asyncio
from pathlib import Path
import uuid

import pytest

from deeptutor.subjects import lecture_cleaning, lectures, material_catalog, workbench_jobs
from deeptutor.subjects.errors import SubjectOutputTruncated
from deeptutor.subjects.workbench_contracts import coverage_view
from deeptutor.subjects.workbench_errors import WorkbenchCode, WorkbenchError

LECTURE_TEXT = (
    "老师：今天讲条件概率。P(A|B)=P(A∩B)/P(B)，其中 P(B)>0。这个必考。\n\n"
    "（电话铃响）喂，我晚点回你。\n\n"
    "学生：老师，这个去年考过但今年不考吗？\n\n"
    "老师：去年考过，但今年明确不考。重点还是条件概率。"
)


def _make_lecture(client, subject, text=LECTURE_TEXT, title="清洗课"):
    page = client.get(f"/api/v1/subjects/{subject.subject_id}/lectures").json()
    response = client.post(
        f"/api/v1/subjects/{subject.subject_id}/lectures",
        json={
            "request_id": str(uuid.uuid4()),
            "origin": "paste",
            "text": text,
            "title": title,
            "expected_revision": page["revision"],
        },
    )
    assert response.status_code == 201, response.text
    return response.json()


def _decision_for(text: str) -> dict:
    if "电话" in text or "静音" in text or "喂" in text:
        return {"decision": "drop", "reason": "irrelevant", "speaker_hint": "unknown"}
    if text.startswith("学生") or "说话人不明" in text:
        return {"decision": "review", "reason": "speaker_uncertain", "speaker_hint": "unknown"}
    if "必考" in text or "不考" in text:
        return {"decision": "keep", "reason": "exam_signal", "speaker_hint": "teacher"}
    return {"decision": "keep", "reason": "teaching", "speaker_hint": "teacher"}


def _fake_worker(monkeypatch):
    calls: list[list[str]] = []

    async def fake(window, *, max_tokens):
        assert 1024 <= max_tokens <= 4096
        calls.append([row["id"] for row in window["decisions"]])
        return [
            {"block_id": row["id"], **_decision_for(row["text"])}
            for row in window["decisions"]
        ]

    monkeypatch.setattr(lecture_cleaning, "_request_window", fake)
    return calls


def _record_schedule(monkeypatch):
    scheduled: list[str] = []
    monkeypatch.setattr(
        "deeptutor.subjects.lecture_cleaning._schedule",
        lambda _tasks, _subject, job_id: scheduled.append(job_id),
    )
    monkeypatch.setattr(
        lecture_cleaning,
        "model_identity",
        lambda: {"model": "fixture-model", "provider": "fixture", "fingerprint": "model_fp"},
    )
    return scheduled


def _create_job(client, subject, lecture, monkeypatch):
    scheduled = _record_schedule(monkeypatch)
    response = client.post(
        f"/api/v1/subjects/{subject.subject_id}/lectures/{lecture['lecture_id']}/clean-jobs",
        json={
            "request_id": str(uuid.uuid4()),
            "expected_revision": lecture["revision"],
            "raw_revision": lecture["raw_revision"],
        },
    )
    assert response.status_code == 202, response.text
    return response.json(), scheduled


def _run(subject, job_id):
    asyncio.run(lecture_cleaning.run_clean_job(subject.subject_id, job_id))


def test_clean_job_completes_with_complete_ordered_preview_and_immutable_raw(wb_client, wb_subject, monkeypatch):
    lecture = _make_lecture(wb_client, wb_subject)
    calls = _fake_worker(monkeypatch)
    _scheduled = _record_schedule(monkeypatch)
    response = wb_client.post(
        f"/api/v1/subjects/{wb_subject.subject_id}/lectures/{lecture['lecture_id']}/clean-jobs",
        json={
            "request_id": str(uuid.uuid4()),
            "expected_revision": lecture["revision"],
            "raw_revision": lecture["raw_revision"],
        },
    )
    assert response.status_code == 202, response.text
    job = response.json()["job"]
    assert job["kind"] == "lecture_clean"
    assert job["status"] == "queued"
    assert job["progress"]["unit"] == "windows"
    _run(wb_subject, job["job_id"])
    final = workbench_jobs.read_job(wb_subject.subject_id, job["job_id"])
    assert final["status"] == "completed", final
    assert final["coverage"]["state"] == "complete"
    assert final["coverage"]["processed"] == final["coverage"]["total"]
    assert calls
    preview = wb_client.get(
        f"/api/v1/subjects/{wb_subject.subject_id}/lectures/{lecture['lecture_id']}/clean-preview"
    )
    assert preview.status_code == 200, preview.text
    data = preview.json()
    assert [row["id"] for row in data["blocks"]] == sorted(
        [row["id"] for row in data["blocks"]],
        key=[row["id"] for row in data["blocks"]].index,
    )
    assert any(row["decision"] == "drop" for row in data["blocks"])
    assert any(row["decision"] == "review" for row in data["blocks"])
    assert all(row["speaker_verified"] is False for row in data["blocks"])
    assert all(row["id"] not in data["selected_block_ids"] for row in data["blocks"] if row["decision"] != "keep")
    assert "没有声纹" in " ".join(data["warnings"])
    raw = wb_client.get(
        f"/api/v1/subjects/{wb_subject.subject_id}/lectures/{lecture['lecture_id']}/text",
        params={"view": "raw"},
    ).json()
    assert "P(A|B)=P(A∩B)/P(B)" in "".join(row["text"] for row in raw["blocks"])
    detail = wb_client.get(
        f"/api/v1/subjects/{wb_subject.subject_id}/lectures/{lecture['lecture_id']}"
    ).json()
    assert detail["lecture"]["raw_revision"] == lecture["raw_revision"]
    assert detail["lecture"]["clean_revision"] == data["clean_revision"]
    assert detail["raw"]["time_accuracy"] is None


def test_duplicate_job_reuses_active_or_completed_result_without_second_model_call(wb_client, wb_subject, monkeypatch):
    lecture = _make_lecture(wb_client, wb_subject)
    calls = _fake_worker(monkeypatch)
    _record_schedule(monkeypatch)
    url = f"/api/v1/subjects/{wb_subject.subject_id}/lectures/{lecture['lecture_id']}/clean-jobs"
    payload = {
        "request_id": str(uuid.uuid4()),
        "expected_revision": lecture["revision"],
        "raw_revision": lecture["raw_revision"],
    }
    first = wb_client.post(url, json=payload)
    assert first.status_code == 202
    active = wb_client.post(url, json={**payload, "request_id": str(uuid.uuid4())})
    assert active.status_code == 202
    assert active.json()["job"]["job_id"] == first.json()["job"]["job_id"]
    _run(wb_subject, first.json()["job"]["job_id"])
    count = len(calls)
    repeated = wb_client.post(url, json={**payload, "request_id": str(uuid.uuid4())})
    assert repeated.status_code == 202
    assert repeated.json()["job"]["status"] == "completed"
    assert repeated.json()["clean_revision"]
    assert len(calls) == count


def test_one_live_llm_derived_job_per_subject(wb_client, wb_subject, monkeypatch):
    first = _make_lecture(wb_client, wb_subject, "第一课：这个必考。", "第一课")
    second = _make_lecture(wb_client, wb_subject, "第二课：例题 2。", "第二课")
    _fake_worker(monkeypatch)
    _record_schedule(monkeypatch)
    first_job = wb_client.post(
        f"/api/v1/subjects/{wb_subject.subject_id}/lectures/{first['lecture_id']}/clean-jobs",
        json={"request_id": str(uuid.uuid4()), "expected_revision": first["revision"], "raw_revision": first["raw_revision"]},
    )
    assert first_job.status_code == 202
    blocked = wb_client.post(
        f"/api/v1/subjects/{wb_subject.subject_id}/lectures/{second['lecture_id']}/clean-jobs",
        json={"request_id": str(uuid.uuid4()), "expected_revision": second["revision"], "raw_revision": second["raw_revision"]},
    )
    assert blocked.status_code == 409
    assert blocked.json()["error"]["code"] == "workbench_job_busy"


@pytest.mark.parametrize("failure", ["empty", "truncated", "invalid_json"])
def test_model_empty_truncated_or_invalid_json_never_publishes_empty_success(
    wb_client, wb_subject, monkeypatch, failure
):
    lecture = _make_lecture(wb_client, wb_subject)
    _record_schedule(monkeypatch)
    job = wb_client.post(
        f"/api/v1/subjects/{wb_subject.subject_id}/lectures/{lecture['lecture_id']}/clean-jobs",
        json={"request_id": str(uuid.uuid4()), "expected_revision": lecture["revision"], "raw_revision": lecture["raw_revision"]},
    ).json()["job"]

    async def broken(window, *, max_tokens):
        if failure == "empty":
            raise lecture_cleaning.CleanDecisionError("empty model output")
        if failure == "truncated":
            raise SubjectOutputTruncated(diagnostics={"finish_reason": "length"})
        raise lecture_cleaning.CleanDecisionError("invalid json: trailing_content")

    monkeypatch.setattr(lecture_cleaning, "_request_window", broken)
    lecture_cleaning.reset_call_stats_for_tests()
    _run(wb_subject, job["job_id"])
    final = workbench_jobs.read_job(wb_subject.subject_id, job["job_id"])
    assert final["status"] == "failed"
    assert final["error"]["code"] in {
        "workbench_empty_model_output", "workbench_output_truncated", "workbench_invalid_model_output"
    }
    assert lecture_cleaning.call_stats()["attempts"] == 2  # exactly one retry
    preview = wb_client.get(
        f"/api/v1/subjects/{wb_subject.subject_id}/lectures/{lecture['lecture_id']}/clean-preview"
    )
    assert preview.status_code == 409
    detail = wb_client.get(
        f"/api/v1/subjects/{wb_subject.subject_id}/lectures/{lecture['lecture_id']}"
    ).json()
    assert detail["lecture"]["clean_revision"] is None


def test_source_changed_after_queue_does_not_publish(wb_client, wb_subject, monkeypatch):
    lecture = _make_lecture(wb_client, wb_subject)
    _fake_worker(monkeypatch)
    _record_schedule(monkeypatch)
    job = wb_client.post(
        f"/api/v1/subjects/{wb_subject.subject_id}/lectures/{lecture['lecture_id']}/clean-jobs",
        json={"request_id": str(uuid.uuid4()), "expected_revision": lecture["revision"], "raw_revision": lecture["raw_revision"]},
    ).json()["job"]
    edited = wb_client.post(
        f"/api/v1/subjects/{wb_subject.subject_id}/lectures/{lecture['lecture_id']}/raw-revisions",
        json={"request_id": str(uuid.uuid4()), "expected_revision": lecture["revision"], "text": "晚到的原文变化。"},
    )
    assert edited.status_code == 201
    _run(wb_subject, job["job_id"])
    final = workbench_jobs.read_job(wb_subject.subject_id, job["job_id"])
    assert final["status"] == "failed"
    assert final["error"]["code"] == "workbench_source_changed"
    detail = wb_client.get(
        f"/api/v1/subjects/{wb_subject.subject_id}/lectures/{lecture['lecture_id']}"
    ).json()
    assert detail["lecture"]["clean_revision"] is None


def test_cancel_waits_for_current_model_call_and_never_publishes(wb_client, wb_subject, monkeypatch):
    lecture = _make_lecture(wb_client, wb_subject)
    _record_schedule(monkeypatch)
    job = wb_client.post(
        f"/api/v1/subjects/{wb_subject.subject_id}/lectures/{lecture['lecture_id']}/clean-jobs",
        json={"request_id": str(uuid.uuid4()), "expected_revision": lecture["revision"], "raw_revision": lecture["raw_revision"]},
    ).json()["job"]
    started = None
    release = None

    async def scenario():
        nonlocal started, release
        started = asyncio.Event()
        release = asyncio.Event()

        async def slow(window, *, max_tokens):
            started.set()
            await release.wait()
            return [{"block_id": row["id"], **_decision_for(row["text"])} for row in window["decisions"]]

        monkeypatch.setattr(lecture_cleaning, "_request_window", slow)
        task = asyncio.create_task(lecture_cleaning.run_clean_job(wb_subject.subject_id, job["job_id"]))
        await asyncio.wait_for(started.wait(), 5)
        current = workbench_jobs.read_job(wb_subject.subject_id, job["job_id"])
        workbench_jobs.request_cancel(wb_subject.subject_id, job["job_id"], expected_revision=current["revision"])
        lecture_cleaning.cancel_event_for_tests(wb_subject.subject_id, job["job_id"]).set()
        assert not task.done()
        release.set()
        await task

    asyncio.run(scenario())
    final = workbench_jobs.read_job(wb_subject.subject_id, job["job_id"])
    assert final["status"] == "cancelled"
    assert final["cancel_requested"] is True
    detail = wb_client.get(
        f"/api/v1/subjects/{wb_subject.subject_id}/lectures/{lecture['lecture_id']}"
    ).json()
    assert detail["lecture"]["clean_revision"] is None


def test_restart_marks_abandoned_clean_job_interrupted_not_completed(wb_client, wb_subject, monkeypatch):
    lecture = _make_lecture(wb_client, wb_subject)
    _fake_worker(monkeypatch)
    _record_schedule(monkeypatch)
    job = wb_client.post(
        f"/api/v1/subjects/{wb_subject.subject_id}/lectures/{lecture['lecture_id']}/clean-jobs",
        json={"request_id": str(uuid.uuid4()), "expected_revision": lecture["revision"], "raw_revision": lecture["raw_revision"]},
    ).json()["job"]
    workbench_jobs.claim_job(wb_subject.subject_id, job["job_id"])
    # Simulate a lost process without claiming a live worker.
    workbench_jobs.update_job(
        wb_subject.subject_id,
        job["job_id"],
        mutate=lambda row: {**row, "worker": {"pid": 999999, "start_ticks": 1, "boot_id": "gone"}},
    )
    recovered = workbench_jobs.recover_interrupted_jobs(wb_subject.subject_id)
    assert job["job_id"] in recovered
    assert workbench_jobs.read_job(wb_subject.subject_id, job["job_id"])["status"] == "interrupted"


def test_window_budget_caps_and_128_window_limit(monkeypatch):
    per64, total64 = lecture_cleaning._budget_for_windows(64)
    assert per64 <= 4096 and total64 <= 262144
    per, total = lecture_cleaning._budget_for_windows(128)
    assert per >= 1024 and per <= 4096 and total <= 262144
    blocks = [
        {"id": f"lb_{index:06d}", "text": "x" * 100, "char_start": index * 100, "char_end": index * 100 + 100}
        for index in range(129 * 48 + 1)
    ]
    with pytest.raises(WorkbenchError) as exc:
        lecture_cleaning.build_window_plan(blocks)
    assert exc.value.code == WorkbenchCode.INVALID_INPUT


def test_manual_clean_revision_preserves_edited_text_and_marks_unlocated(wb_client, wb_subject):
    lecture = _make_lecture(wb_client, wb_subject)
    detail = wb_client.get(
        f"/api/v1/subjects/{wb_subject.subject_id}/lectures/{lecture['lecture_id']}"
    ).json()
    row = next(
        item for item in lectures._read_state(wb_subject.subject_id)["lectures"]
        if item["lecture_id"] == lecture["lecture_id"]
    )
    raw = lectures.read_raw(wb_subject.subject_id, {"raw_path": row["raw_path"], "raw_sha256": row["raw_sha256"]})
    blocks = lecture_cleaning.build_blocks(raw, detail["lecture"]["raw_revision"])
    decisions = [
        {"id": block["id"], "text": block["text"], **_decision_for(block["text"]), "speaker_verified": False}
        for block in blocks
    ]
    selected = [row["id"] for row in decisions if row["decision"] == "keep"]
    preview = lectures.save_clean_preview(
        wb_subject.subject_id,
        lecture["lecture_id"],
        raw_revision=detail["lecture"]["raw_revision"],
        blocks=decisions,
        selected_block_ids=selected,
        coverage=coverage_view(total=len(decisions), successful=len(decisions), processed=len(decisions), state="complete"),
        warnings=[],
    )
    detail = wb_client.get(
        f"/api/v1/subjects/{wb_subject.subject_id}/lectures/{lecture['lecture_id']}"
    ).json()
    current = detail["lecture"]["revision"]
    text = "\\n\\n".join(row["text"] for row in decisions if row["id"] in set(selected))
    edited = text + "\\n\\n人工补充：这段内容无法对齐到原始课堂块。"
    response = wb_client.post(
        f"/api/v1/subjects/{wb_subject.subject_id}/lectures/{lecture['lecture_id']}/clean-revisions",
        json={
            "request_id": str(uuid.uuid4()),
            "expected_revision": current,
            "base_clean_revision": preview["clean_revision"],
            "selected_block_ids": selected,
            "edited_text": edited,
        },
    )
    assert response.status_code == 201, response.text
    body = response.json()
    assert body["user_edited"] is True
    assert body["unlocated_blocks"] >= 1
    assert any("人工编辑" in warning for warning in body["warnings"])
    clean = wb_client.get(
        f"/api/v1/subjects/{wb_subject.subject_id}/lectures/{lecture['lecture_id']}/text",
        params={"view": "clean", "revision": body["clean_revision"]},
    ).json()
    assert clean["time_chunks"] == []
    assert clean["time_accuracy"] is None
    assert "人工补充" in "".join(row["text"] for row in clean["blocks"])
    preview_after = wb_client.get(
        f"/api/v1/subjects/{wb_subject.subject_id}/lectures/{lecture['lecture_id']}/clean-preview"
    ).json()
    assert any("人工编辑" in warning for warning in preview_after["warnings"])
    stale = wb_client.post(
        f"/api/v1/subjects/{wb_subject.subject_id}/lectures/{lecture['lecture_id']}/clean-revisions",
        json={
            "request_id": str(uuid.uuid4()),
            "expected_revision": current,
            "base_clean_revision": preview["clean_revision"],
            "selected_block_ids": selected,
        },
    )
    assert stale.status_code == 409


def test_retry_reuses_already_validated_windows_and_processes_only_remaining(wb_client, wb_subject, monkeypatch):
    long_text = "\n".join(f"第{i}句：条件概率的定义、例题与考试提醒。" for i in range(500))
    lecture = _make_lecture(wb_client, wb_subject, long_text, "长课堂")
    _record_schedule(monkeypatch)
    calls: list[list[str]] = []
    fail_second = True

    async def flaky(window, *, max_tokens):
        nonlocal fail_second
        ids = [row["id"] for row in window["decisions"]]
        calls.append(ids)
        if fail_second and len(calls) >= 2:
            raise lecture_cleaning.CleanDecisionError("invalid json: second window")
        return [
            {"block_id": row["id"], "decision": "keep", "reason": "teaching", "speaker_hint": "teacher"}
            for row in window["decisions"]
        ]

    monkeypatch.setattr(lecture_cleaning, "_request_window", flaky)
    job = wb_client.post(
        f"/api/v1/subjects/{wb_subject.subject_id}/lectures/{lecture['lecture_id']}/clean-jobs",
        json={"request_id": str(uuid.uuid4()), "expected_revision": lecture["revision"], "raw_revision": lecture["raw_revision"]},
    ).json()["job"]
    _run(wb_subject, job["job_id"])
    failed = workbench_jobs.read_job(wb_subject.subject_id, job["job_id"])
    assert failed["status"] == "failed"
    assert failed["coverage"]["successful"] > 0
    first_window = calls[0]
    assert first_window
    calls.clear()
    fail_second = False
    retried = wb_client.post(
        f"/api/v1/subjects/{wb_subject.subject_id}/jobs/{job['job_id']}/retry",
        json={"request_id": str(uuid.uuid4()), "expected_revision": failed["revision"]},
    )
    assert retried.status_code == 202, retried.text
    new_job = retried.json()["job"]
    _run(wb_subject, new_job["job_id"])
    assert workbench_jobs.read_job(wb_subject.subject_id, new_job["job_id"])["status"] == "completed"
    # The already validated first window was loaded from the per-source cache,
    # never sent to the model again.
    assert all(ids != first_window for ids in calls)
    assert calls


def test_all_chat_and_silence_produces_no_teaching_content_and_no_empty_material(wb_client, wb_subject, monkeypatch):
    lecture = _make_lecture(
        wb_client, wb_subject,
        "喂，你好。\n\n今天中午吃什么？\n\n……静音……",
        "全闲聊",
    )
    calls = _fake_worker(monkeypatch)
    # Force every block to drop, including anything the heuristic would keep.
    async def all_drop(window, *, max_tokens):
        calls.append([row["id"] for row in window["decisions"]])
        return [
            {"block_id": row["id"], "decision": "drop", "reason": "irrelevant", "speaker_hint": "unknown"}
            for row in window["decisions"]
        ]

    monkeypatch.setattr(lecture_cleaning, "_request_window", all_drop)
    _record_schedule(monkeypatch)
    job = wb_client.post(
        f"/api/v1/subjects/{wb_subject.subject_id}/lectures/{lecture['lecture_id']}/clean-jobs",
        json={"request_id": str(uuid.uuid4()), "expected_revision": lecture["revision"], "raw_revision": lecture["raw_revision"]},
    ).json()["job"]
    _run(wb_subject, job["job_id"])
    assert workbench_jobs.read_job(wb_subject.subject_id, job["job_id"])["status"] == "completed"
    preview = wb_client.get(
        f"/api/v1/subjects/{wb_subject.subject_id}/lectures/{lecture['lecture_id']}/clean-preview"
    ).json()
    assert preview["selected_block_ids"] == []
    assert preview["coverage"]["successful"] == preview["coverage"]["total"]
    assert any("未检测到" in warning for warning in preview["warnings"])
    detail = wb_client.get(
        f"/api/v1/subjects/{wb_subject.subject_id}/lectures/{lecture['lecture_id']}"
    ).json()
    rejected = wb_client.post(
        f"/api/v1/subjects/{wb_subject.subject_id}/lectures/{lecture['lecture_id']}/imports",
        json={
            "request_id": str(uuid.uuid4()),
            "expected_revision": detail["lecture"]["revision"],
            "raw_revision": detail["lecture"]["raw_revision"],
            "clean_revision": preview["clean_revision"],
            "confirm_teaching_content": True,
        },
    )
    assert rejected.status_code == 400, rejected.text
    notes = Path(wb_subject.materials) / "lecture_notes"
    assert not notes.exists() or not any(path.is_file() for path in notes.iterdir())
    assert not any(
        row.get("representation") == "cleaned_transcript"
        for row in (material_catalog.read_catalog(wb_subject.subject_id) or {"materials": []})["materials"]
    )
