"""Independent DL-02 lifecycle review: actual completion/resume interleavings."""
import asyncio

from fastapi import BackgroundTasks

from deeptutor.subjects import lesson_emphasis as le, lesson_signal_publication as publication, lessons, workbench_jobs
from tests.subject_workbench.test_lesson_commands import rid
from tests.subject_workbench.test_lesson_jobs import detector, points, response, start
from tests.subject_workbench.test_lesson_snapshots import grouped
from tests.subject_workbench.test_sd06_review import _budget


def test_resume_admitted_at_terminal_transition_keeps_its_reauthorized_ledger(wb_subject, detector, monkeypatch):
    sid = wb_subject.subject_id
    lesson, _ = grouped(wb_subject, ["老师：第一个重点。", "老师：第二个重点。"])
    next_tasks = BackgroundTasks()
    admitted = []
    complete = workbench_jobs.complete_job
    def admit_resume_after_visible_terminal(s, jid, **kwargs):
        terminal = complete(s, jid, **kwargs)
        if kwargs.get("phase") == "completed_partial" and not admitted:
            made = le.resume_job(s, jid, request_id=rid(), expected_revision=terminal["revision"],
                budget=_budget(4), background_tasks=next_tasks)
            admitted.append(made["job"]["job_id"])
        return terminal
    monkeypatch.setattr(workbench_jobs, "complete_job", admit_resume_after_visible_terminal)
    first = start(sid, lesson["lesson_id"], budget=_budget(1))
    assert first["successful_windows"] == 1 and len(admitted) == 1
    asyncio.run(next_tasks())
    result = le.get_job(sid, admitted[0])
    assert result["coverage"]["state"] == "complete", result["stop_reason"]
    assert result["budget"]["wire_calls"] == 2 and result["reused_windows"] == 1


def test_user_cancel_between_reserve_and_wire_is_cancelled_not_interrupted(wb_subject, detector, monkeypatch):
    sid = wb_subject.subject_id
    lesson, _ = grouped(wb_subject, ["老师：重点。"])
    async def request(window, *, max_tokens, on_send):
        job = next(j for j in workbench_jobs.list_job_records(sid, kind=le.KIND) if j["status"] == "running")
        workbench_jobs.request_cancel(sid, job["job_id"], expected_revision=job["revision"])
        on_send()
        raise AssertionError("cancelled call must not send")
    monkeypatch.setattr(le, "_request", request)
    result = start(sid, lesson["lesson_id"])
    assert result["job"]["status"] == "cancelled"
    assert result["budget"]["wire_calls"] == 0 and result["budget"]["active_concurrency"] == 0


def test_job_surfaces_returned_publication_failure_separately_from_extraction(wb_subject, detector, monkeypatch):
    sid = wb_subject.subject_id
    lesson, _ = grouped(wb_subject, ["老师：重点。"])
    install = publication._install
    failed = False
    def fail_once(s, path, value):
        nonlocal failed
        if path == "materials_catalog.json" and not failed:
            failed = True
            raise OSError("test save failure")
        return install(s, path, value)
    monkeypatch.setattr(publication, "_install", fail_once)
    result = start(sid, lesson["lesson_id"])
    assert result["coverage"]["state"] == "complete" and result["job"]["status"] == "completed"
    assert result["publication_error"] is not None
    assert result["publication_error"]["code"] == "publication_failed"
    assert len(detector) == 1


def test_unreadable_checkpoint_finalization_does_not_leave_live_job_locked(wb_subject, detector, monkeypatch):
    sid = wb_subject.subject_id
    lesson, _ = grouped(wb_subject, ["老师：重点。"])
    tasks = BackgroundTasks()
    made = le.create_job(sid, lesson["lesson_id"], request_id=rid(), expected_revision=lesson["revision"], background_tasks=tasks)
    read_results = le._read_results
    def unreadable_during_worker(s, meta):
        if any(j["status"] == "running" for j in workbench_jobs.list_job_records(s, kind=le.KIND)):
            raise OSError("injected unreadable checkpoint")
        return read_results(s, meta)
    monkeypatch.setattr(le, "_read_results", unreadable_during_worker)
    failure = None
    try:
        asyncio.run(tasks())
    except Exception as exc:
        failure = exc
    job = workbench_jobs.read_job(sid, made["job"]["job_id"])
    assert job["status"] in {"failed", "interrupted"}, (job["status"], str(failure))
    assert workbench_jobs.active_llm_job(sid) is None
    assert len(detector) == 1
