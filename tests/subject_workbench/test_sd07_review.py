"""Coordinator acceptance for actual detection, budgets and classroom projections."""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace
import uuid

from fastapi import BackgroundTasks
import pytest

from deeptutor.subjects import (
    exam_points,
    lecture_emphasis,
    lecture_projection,
    lectures,
    workbench_jobs,
)
from tests.subject_workbench.test_lecture_exam_export import _lecture, _preview
from tests.subject_workbench.test_sd06_review import _budget
from tests.subject_workbench.test_sd06_review import embeddings as _sd06_embeddings
from tests.subject_workbench.test_study_jobs import _fake_model


@pytest.fixture
def embeddings(monkeypatch):
    return _sd06_embeddings.__wrapped__(monkeypatch)


@pytest.fixture
def detector(monkeypatch):
    _fake_model(monkeypatch)
    calls = []

    async def response(window, *, max_tokens, on_send):
        on_send()
        calls.append(window["window_id"])
        points = []
        for b in window["blocks"]:
            kind = (
                "explicit_exam"
                if "必考" in b["text"]
                else "excluded_exam"
                if "不考" in b["text"]
                else "emphasis"
                if "重点" in b["text"]
                else None
            )
            if kind:
                points.append(
                    {
                        "topic": "课堂主题",
                        "content": "课堂重点候选",
                        "signal_kind": kind,
                        "evidence": [{"block_id": b["id"], "quote": b["text"]}],
                        "year_basis": None,
                    }
                )
        return SimpleNamespace(
            content=json.dumps({"points": points}, ensure_ascii=False),
            finish_reason="stop",
            usage={"prompt_tokens": 8, "completion_tokens": 5},
            raw_response={"usage": {"prompt_tokens": 8, "completion_tokens": 5}},
        )

    monkeypatch.setattr(lecture_emphasis, "_request", response)
    return calls


def _start(client, subject, text="老师：条件概率定义。这个必考。\n\n老师：另外一节的知识不考。"):
    lecture = _lecture(client, subject, text=text)
    preview = _preview(client, subject, lecture, keep_all=True)
    detail = client.get(
        f"/api/v1/subjects/{subject.subject_id}/lectures/{lecture['lecture_id']}"
    ).json()
    return lecture["lecture_id"], preview, detail["lecture"]["revision"]


def _detect(sid, lid, revision, **kwargs):
    tasks = BackgroundTasks()
    made = lecture_emphasis.create_job(
        sid,
        lid,
        request_id=str(uuid.uuid4()),
        expected_revision=revision,
        background_tasks=tasks,
        **kwargs,
    )
    asyncio.run(tasks())
    return lecture_emphasis.get_job(sid, made["job"]["job_id"])


def test_actual_detector_records_literals_and_never_builds_indexes(wb_client, wb_subject, detector):
    sid = wb_subject.subject_id
    lid, preview, revision = _start(wb_client, wb_subject)
    result = _detect(sid, lid, revision)
    assert result["job"]["status"] == "completed", result
    assert result["current"]
    assert detector and result["budget"]["wire_calls"] == len(detector)
    assert {p["signal_kind"] for p in result["points"]} == {"explicit_exam", "excluded_exam"}
    stored = exam_points.load(sid)
    assert len(stored) == 2 and all(not p["confirmed"] for p in stored)
    assert all(not r["speaker_verified"] for p in stored for r in p["source_refs"])
    assert all(
        j["kind"] not in ("retrieval_index", "study_index")
        for j in workbench_jobs.list_job_records(sid)
    )
    before = list(detector)
    lecture_emphasis.get_job(sid, result["job"]["job_id"])
    assert detector == before


def test_bounded_budget_resume_reuses_empty_and_successful_windows(
    wb_client, wb_subject, detector, monkeypatch
):
    original = lecture_emphasis._plan
    monkeypatch.setattr(
        lecture_emphasis,
        "_plan",
        lambda blocks, model, budget: (
            __import__("deeptutor.subjects.exam_detection", fromlist=["plan_windows"]).plan_windows(
                blocks, max_chars=100
            ),
            4096,
        ),
    )
    sid = wb_subject.subject_id
    lid, preview, revision = _start(
        wb_client,
        wb_subject,
        text="\n\n".join(
            "老师：" + ("普通内容" if n < 3 else "这个必考") + str(n) + "甲" * 25 + "。"
            for n in range(5)
        ),
    )
    partial = _detect(sid, lid, revision, budget=_budget(1))
    assert partial["successful_windows"] == 1, partial
    assert partial["job"]["progress"]["processed"] == 1
    assert partial["successful_windows"] < partial["total_windows"]
    tasks = BackgroundTasks()
    resumed = lecture_emphasis.resume_job(
        sid,
        partial["job"]["job_id"],
        request_id=str(uuid.uuid4()),
        budget=_budget(20),
        background_tasks=tasks,
    )
    asyncio.run(tasks())
    final = lecture_emphasis.get_job(sid, resumed["job"]["job_id"])
    assert final["job"]["status"] == "completed", final
    assert final["budget"]["wire_calls"] == final["total_windows"] == len(detector)
    assert len(set(detector)) == len(detector)


def test_highlights_are_literal_and_full_clean_is_explicit(wb_client, wb_subject, detector):
    sid = wb_subject.subject_id
    lid, preview, revision = _start(
        wb_client,
        wb_subject,
        text="\n\n".join(
            ["普通开场白。"] * 8 + ["老师：条件概率这个必考。"] + ["普通无关段落。"] * 8
        ),
    )
    result = _detect(sid, lid, revision)
    assert result["job"]["status"] == "completed", result
    highlights, meta = lecture_projection.build(sid, lid, preview["clean_revision"])
    full, full_meta = lecture_projection.build(
        sid, lid, preview["clean_revision"], mode="full_clean"
    )
    assert len(highlights) < len(full)
    assert "必考" in highlights and "课堂重点候选" not in highlights
    assert meta["mode"] == "highlights" and full_meta["mode"] == "full_clean"
    assert meta["signature"] != full_meta["signature"]


def test_unknown_send_is_not_resent(wb_client, wb_subject, detector, monkeypatch):
    count = []

    async def uncertain(window, *, max_tokens, on_send):
        on_send()
        count.append(1)
        raise TimeoutError("synthetic unknown")

    monkeypatch.setattr(lecture_emphasis, "_request", uncertain)
    sid = wb_subject.subject_id
    lid, _, revision = _start(wb_client, wb_subject)
    failed = _detect(sid, lid, revision)
    assert failed["budget"]["wire_calls"] == 1
    tasks = BackgroundTasks()
    next_job = lecture_emphasis.resume_job(
        sid,
        failed["job"]["job_id"],
        request_id=str(uuid.uuid4()),
        budget=_budget(4),
        background_tasks=tasks,
    )
    asyncio.run(tasks())
    result = lecture_emphasis.get_job(sid, next_job["job"]["job_id"])
    assert len(count) == 1 and result["budget"]["wire_calls"] == 1
    assert result["stop_reason"]["code"] == "sent_result_unknown"


def test_projection_import_then_actual_build_and_stale_lecture_filter(
    wb_client, wb_subject, detector, embeddings
):
    from deeptutor.subjects import index_publications, material_catalog
    from tests.subject_workbench.test_sd06_review import _build

    sid = wb_subject.subject_id
    lid, preview, revision = _start(wb_client, wb_subject)
    _detect(sid, lid, revision)
    details = lectures.get_lecture_detail(sid, lid)["lecture"]
    result = wb_client.post(
        f"/api/v1/subjects/{sid}/lectures/{lid}/imports",
        json={
            "request_id": str(uuid.uuid4()),
            "expected_revision": details["revision"],
            "raw_revision": details["raw_revision"],
            "clean_revision": details["clean_revision"],
            "confirm_teaching_content": True,
            "index_mode": "highlights",
        },
    )
    assert result.status_code == 202, result.text
    imported = result.json()["material"]
    assert not embeddings.calls
    built = _build(sid, [imported["material_id"]])
    assert built["coverage"]["retrieval"]["complete"] == 1, built
    assert imported["material_id"] in index_publications.entries(sid)
    details = lectures.get_lecture_detail(sid, lid)["lecture"]
    lectures.edit_raw(
        sid,
        lid,
        text="老师：改稿后这节不考。",
        expected_revision=details["revision"],
        request_id=str(uuid.uuid4()),
    )
    assert imported["material_id"] not in index_publications.entries(sid)
    assert not lecture_projection.is_current(
        sid, material_catalog.find_material(sid, imported["material_id"])[0]
    )
    assert all(p["source_status"] == "stale" for p in exam_points.list_points(sid))


def test_four_asr_pairs_are_four_hash_verified_lesson_choices(
    wb_client, wb_subject, detector, embeddings
):
    import hashlib
    from pathlib import Path

    from deeptutor.subjects import lecture_cleaning, material_catalog
    from tests.subject_workbench.test_lectures import _asr_source

    sid = wb_subject.subject_id
    # A fresh catalog exists before the completed ASR publication is registered.
    rows, revision, _ = material_catalog.effective_materials(sid)
    material_catalog.initialize_if_missing(sid, expected_revision=revision)
    for i in range(4):
        name = f"lesson-{i}.wav"
        jid = _asr_source(wb_subject, text=f"老师：知识点{i}这个必考。", name=name)
        from deeptutor.services.asr import job_store

        audio = Path(wb_subject.materials) / "lecture" / name
        audio.write_bytes(b"audio")
        manifest = job_store.read_manifest(sid, jid)
        manifest["files"][0]["sha256"] = hashlib.sha256(b"audio").hexdigest()
        job_store.write_manifest(sid, jid, manifest)
        material_catalog.sync_transcripts_from_disk(sid, filenames=[name])
        sources = lectures.list_sources(sid)
        source = next(s for s in sources if s.get("asr_job_id") == jid)
        lecture = lectures.register_asr(
            sid,
            asr_job_id=jid,
            file_index=0,
            title=None,
            request_id=str(uuid.uuid4()),
            expected_revision=lectures.collection_revision(sid),
        )
        assert (
            lecture["lecture_id"]
            == next(s for s in lectures.list_sources(sid) if s.get("asr_job_id") == jid)[
                "registered_lecture_id"
            ]
        )
    choices = lecture_projection.choices(sid)
    choices = [c for c in choices if c["id"].startswith("lecture:")]
    assert len(choices) == 4, choices
    assert all(len(c["material_ids"]) == 2 and not c["ready"] for c in choices)
    assert len({c["lecture_id"] for c in choices}) == 4
    raw_ids = [mid for c in choices for mid in c["material_ids"]]
    for choice in choices:
        lid = choice["lecture_id"]
        row = lectures.get_lecture_detail(sid, lid)["lecture"]
        preview = _preview(wb_client, wb_subject, row, keep_all=True)
        revision = lectures.get_lecture_detail(sid, lid)["lecture"]["revision"]
        _detect(sid, lid, revision)
        response = wb_client.post(
            f"/api/v1/subjects/{sid}/lectures/{lid}/imports",
            json={
                "request_id": str(uuid.uuid4()),
                "expected_revision": revision,
                "raw_revision": row["raw_revision"],
                "clean_revision": preview["clean_revision"],
                "confirm_teaching_content": True,
                "index_mode": "highlights",
            },
        )
        assert response.status_code == 202, response.text
    from deeptutor.subjects import index_publications, study_extract
    from tests.subject_workbench.test_sd06_review import _build

    result = _build(sid, raw_ids)
    assert (
        result["coverage"]["retrieval"]["total"] == result["coverage"]["retrieval"]["complete"] == 4
    ), result
    assert len(index_publications.entries(sid)) == 4
    assert not any(
        r.get("representation") in ("recording", "raw_transcript")
        for r in study_extract.material_records(sid, None)
    )
    lid = choices[0]["lecture_id"]
    row = lectures.get_lecture_detail(sid, lid)["lecture"]
    lectures.edit_raw(
        sid,
        lid,
        text="这一讲修改了原文。",
        expected_revision=row["revision"],
        request_id=str(uuid.uuid4()),
    )
    assert len(index_publications.entries(sid)) == 3


def test_long_source_block_is_bounded_and_whitespace_quote_is_not_forged():
    from deeptutor.subjects import exam_detection

    text = "甲" * 10000 + "老师：最后这个必考。"
    windows = exam_detection.plan_windows([{"id": "long", "text": text}], max_chars=512)
    assert "".join(b["text"] for w in windows for b in w["blocks"]) == text
    assert all(w["char_count"] <= 512 for w in windows)
    with pytest.raises(Exception):
        exam_detection.parse_points_v5(
            json.dumps(
                {
                    "points": [
                        {
                            "topic": "主题",
                            "content": "重点",
                            "signal_kind": "explicit_exam",
                            "evidence": [{"block_id": "b", "quote": "今年必考"}],
                        }
                    ]
                },
                ensure_ascii=False,
            ),
            [{"id": "b", "text": "今 年 必考"}],
        )


def test_source_change_before_send_is_zero_cost_and_old_results_are_stale(
    wb_client, wb_subject, detector
):
    sid = wb_subject.subject_id
    lid, _, revision = _start(wb_client, wb_subject)
    tasks = BackgroundTasks()
    queued = lecture_emphasis.create_job(
        sid, lid, request_id=str(uuid.uuid4()), expected_revision=revision, background_tasks=tasks
    )
    lectures.edit_raw(
        sid, lid, text="老师：新的原文。", expected_revision=revision, request_id=str(uuid.uuid4())
    )
    asyncio.run(tasks())
    result = lecture_emphasis.get_job(sid, queued["job"]["job_id"])
    assert not result["current"] and not detector
    assert result["budget"]["wire_calls"] == 0
    assert not exam_points.load(sid)


def test_queued_cancel_is_zero_cost_and_explicit_resume_is_allowed(wb_client, wb_subject, detector):
    sid = wb_subject.subject_id
    lid, _, revision = _start(wb_client, wb_subject)
    tasks = BackgroundTasks()
    queued = lecture_emphasis.create_job(
        sid, lid, request_id=str(uuid.uuid4()), expected_revision=revision, background_tasks=tasks
    )
    job = workbench_jobs.read_job(sid, queued["job"]["job_id"])
    workbench_jobs.request_cancel(sid, job["job_id"], expected_revision=job["revision"])
    asyncio.run(tasks())
    assert not detector
    followup = BackgroundTasks()
    resumed = lecture_emphasis.resume_job(
        sid, job["job_id"], request_id=str(uuid.uuid4()), background_tasks=followup
    )
    asyncio.run(followup())
    assert lecture_emphasis.get_job(sid, resumed["job"]["job_id"])["job"]["status"] == "completed"
    assert len(detector) == 1


def test_legal_empty_detection_is_cached_and_model_failure_is_not_empty(
    wb_client, wb_subject, detector, monkeypatch
):
    sid = wb_subject.subject_id
    lid, _, revision = _start(wb_client, wb_subject, text="普通内容，没有考试提示。")
    empty = _detect(sid, lid, revision)
    assert empty["job"]["status"] == "completed" and empty["points"] == []
    assert len(detector) == 1
    repeated = _detect(sid, lid, revision)
    assert repeated["job"]["status"] == "completed" and repeated["reused_windows"] == 1
    assert len(detector) == 1
    lid2, _, revision2 = _start(wb_client, wb_subject)

    async def broken(window, *, max_tokens, on_send):
        on_send()
        return SimpleNamespace(content='{"points":', finish_reason="length", usage={})

    monkeypatch.setattr(lecture_emphasis, "_request", broken)
    failed = _detect(sid, lid2, revision2)
    assert failed["job"]["status"] == "failed"
    assert failed["stop_reason"]["code"] == "output_truncated"
    assert failed["successful_windows"] == 0


def test_deduplicated_evidence_preserves_conflicting_kinds_and_confirmation(
    wb_client, wb_subject, detector
):
    sid = wb_subject.subject_id
    lid, _, revision = _start(wb_client, wb_subject)
    first = _detect(sid, lid, revision)
    stored = exam_points.load(sid)
    exam_points.set_confirmed(sid, stored[0]["id"])
    second = _detect(sid, lid, revision)
    assert len(detector) == 1
    assert len(exam_points.load(sid)) == 2
    assert next(p for p in exam_points.load(sid) if p["id"] == stored[0]["id"])["confirmed"]
    assert {p["signal_kind"] for p in second["points"]} == {"explicit_exam", "excluded_exam"}


def test_detection_cannot_upgrade_negated_or_past_context_to_required():
    from deeptutor.subjects import exam_detection

    data = {
        "points": [
            {
                "topic": "主题",
                "content": "必考",
                "signal_kind": "explicit_exam",
                "evidence": [{"block_id": "b", "quote": "这个必考"}],
            }
        ]
    }
    with pytest.raises(Exception):
        exam_detection.parse_points_v5(
            json.dumps(data, ensure_ascii=False),
            [{"id": "b", "text": "去年说这个必考，今年不考。"}],
        )


def test_local_edit_retains_unique_unchanged_evidence_without_publishing_new_index(
    wb_client, wb_subject, detector, embeddings
):
    from deeptutor.subjects import (
        index_publications,
        material_catalog,
        material_text,
        source_anchors,
    )
    from tests.subject_workbench.test_sd06_review import _build

    sid = wb_subject.subject_id
    text = "老师：条件概率必考。\n\n老师：条件方差不考。\n\n老师：新知识稍后说明。"
    lid, preview, revision = _start(wb_client, wb_subject, text=text)
    _detect(sid, lid, revision)
    row = lectures.get_lecture_detail(sid, lid)["lecture"]
    imported = wb_client.post(
        f"/api/v1/subjects/{sid}/lectures/{lid}/imports",
        json={
            "request_id": str(uuid.uuid4()),
            "expected_revision": row["revision"],
            "raw_revision": row["raw_revision"],
            "clean_revision": row["clean_revision"],
            "confirm_teaching_content": True,
            "index_mode": "highlights",
        },
    ).json()["material"]
    _build(sid, [imported["material_id"]])
    record = material_catalog.find_material(sid, imported["material_id"])[0]
    effective = material_text.resolve_material_text(sid, record["material_id"], record=record)
    block = next(b for b in effective["blocks"] if "条件概率" in b["text"])
    anchor = source_anchors.build_anchor(sid, record, block, "条件概率必考")
    before_receipt = index_publications.read_state(sid)
    from deeptutor.subjects.learning import retrieval_snapshot

    old_generation = retrieval_snapshot.get_snapshot(sid)["generation_id"]
    current_row = lectures.get_lecture_detail(sid, lid)["lecture"]
    lectures.edit_raw(
        sid,
        lid,
        text=text.replace("条件方差不考", "条件方差范围已调整"),
        expected_revision=current_row["revision"],
        request_id=str(uuid.uuid4()),
    )
    points = exam_points.list_points(sid)
    assert (
        next(p for p in points if p["signal_kind"] == "explicit_exam")["source_status"]
        == "verified"
    )
    assert (
        next(p for p in points if p["signal_kind"] == "excluded_exam")["source_status"] == "stale"
    )
    assert source_anchors.refresh_anchor(sid, anchor)["validity"] == "current"
    entry = index_publications.entries(sid)[record["material_id"]]
    assert entry["publication_partial"]
    assert any("条件概率" in b["text"] for b in entry["blocks"])
    assert not any("条件方差" in b["text"] for b in entry["blocks"])
    assert index_publications.read_state(sid) == before_receipt
    from deeptutor.subjects.learning import retrieval_snapshot

    snapshot = retrieval_snapshot.get_snapshot(sid)
    assert snapshot["generation_id"] != old_generation
    units = [u for u in snapshot["units"] if u["material_id"] == record["material_id"]]
    assert any("条件概率" in u["text"] for u in units)
    assert not any("条件方差" in u["text"] for u in units)


def test_long_repeated_emphasis_merges_without_dropping_references(wb_client, wb_subject, detector):
    sid = wb_subject.subject_id
    lid, _, revision = _start(
        wb_client, wb_subject, text="\n\n".join(f"老师：第{i}个细节是重点。" for i in range(150))
    )
    result = _detect(sid, lid, revision)
    assert result["job"]["status"] == "completed", result
    points = exam_points.load(sid)
    assert len(points) == 1 and points[0]["evidence_schema_version"] == 1
    assert len(points[0]["source_refs"]) == 150
    assert len(result["points"]) == 1 and len(result["points"][0]["evidence"]) == 150


def test_interrupted_inflight_detection_drains_and_resumes_without_resend(
    wb_client, wb_subject, detector, monkeypatch
):
    sid = wb_subject.subject_id
    lid, _, revision = _start(wb_client, wb_subject)
    response = lecture_emphasis._request

    async def exercise():
        entered, release = asyncio.Event(), asyncio.Event()

        async def delayed(window, *, max_tokens, on_send):
            on_send()
            entered.set()
            await release.wait()
            return await response(window, max_tokens=max_tokens, on_send=lambda: None)

        monkeypatch.setattr(lecture_emphasis, "_request", delayed)
        made = lecture_emphasis.create_job(
            sid,
            lid,
            request_id=str(uuid.uuid4()),
            expected_revision=revision,
            background_tasks=BackgroundTasks(),
        )
        jid = made["job"]["job_id"]
        running = asyncio.create_task(lecture_emphasis.run_job(sid, jid))
        await entered.wait()
        running.cancel()
        release.set()
        await running
        interrupted = lecture_emphasis.get_job(sid, jid)
        assert interrupted["job"]["status"] == "interrupted", interrupted
        assert interrupted["successful_windows"] == 1
        assert exam_points.load(sid) == []
        tasks = BackgroundTasks()
        resumed = lecture_emphasis.resume_job(
            sid, jid, request_id=str(uuid.uuid4()), background_tasks=tasks
        )
        await tasks()
        final = lecture_emphasis.get_job(sid, resumed["job"]["job_id"])
        assert final["job"]["status"] == "completed", final
        assert final["budget"]["wire_calls"] == len(detector) == 1
        assert final["reused_windows"] == 1
        assert len(exam_points.load(sid)) == 2

    asyncio.run(exercise())


def test_partial_candidate_keeps_live_quote_and_historical_evidence(
    wb_client, wb_subject, detector
):
    sid = wb_subject.subject_id
    text = "老师：条件概率必考。\n\n老师：条件方差必考。"
    lid, _, revision = _start(wb_client, wb_subject, text=text)
    _detect(sid, lid, revision)
    original = exam_points.load(sid)
    assert len(original) == 1 and len(original[0]["source_refs"]) == 2
    row = lectures.get_lecture_detail(sid, lid)["lecture"]
    lectures.edit_raw(
        sid,
        lid,
        text=text.replace("条件方差必考", "条件方差范围调整"),
        expected_revision=row["revision"],
        request_id=str(uuid.uuid4()),
    )
    listed = exam_points.list_points(sid)[0]
    assert listed["source_status"] == "verified"
    assert listed["source_mapping"] == "partial_evidence"
    assert len(listed["source_refs"]) == 1 and "条件概率" in listed["evidence"]
    assert len(listed["historical_source_refs"]) == 2
    assert exam_points.load(sid) == original
    preview = _preview(wb_client, wb_subject, {"lecture_id": lid}, keep_all=True)
    body, _ = lecture_projection.build(sid, lid, preview["clean_revision"])
    assert "条件概率必考" in body and "条件方差必考" not in body
    assert len(detector) == 1


def test_withdrawing_one_highlight_preserves_other_lesson_evidence(wb_client, wb_subject, detector):
    sid = wb_subject.subject_id
    lid, preview, revision = _start(
        wb_client, wb_subject, text="老师：条件概率必考。\n\n老师：条件方差不考。"
    )
    _detect(sid, lid, revision)
    _, projection = lecture_projection.build(sid, lid, preview["clean_revision"])
    row = lectures.get_lecture_detail(sid, lid)["lecture"]
    record = {
        "representation": "cleaned_transcript",
        "lecture_id": lid,
        "import_raw_revision": row["raw_revision"],
        "import_clean_revision": row["clean_revision"],
        "lecture_projection": projection,
    }
    point = next(p for p in exam_points.load(sid) if p["signal_kind"] == "excluded_exam")
    assert exam_points.delete(sid, point["id"])
    surviving = "\n".join(lecture_projection.surviving_fragments(sid, record))
    assert "条件概率必考" in surviving and "条件方差不考" not in surviving
    assert not lecture_projection.is_current(sid, record)
    for point in exam_points.load(sid):
        exam_points.delete(sid, point["id"])
    assert lecture_projection.surviving_fragments(sid, record) == []
