"""DL-02 actual worker gates: one ledger, retries, cancellation and publication."""
from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace

from fastapi import BackgroundTasks
import pytest

from deeptutor.subjects import lesson_emphasis as le, lesson_signals, lesson_signal_publication, lectures, lessons, workbench_jobs
from deeptutor.subjects.learning import budget_ledger
from deeptutor.subjects.workbench_errors import WorkbenchError
from tests.subject_workbench.test_lesson_snapshots import grouped
from tests.subject_workbench.test_lesson_commands import command, rid
from tests.subject_workbench.test_lesson_contracts import tree
from tests.subject_workbench.test_sd06_review import _budget
from tests.subject_workbench.test_study_jobs import _fake_model


def response(points):
    return SimpleNamespace(content=json.dumps({"points":points},ensure_ascii=False),finish_reason="stop",
        usage={"prompt_tokens":8,"completion_tokens":5}, raw_response={"usage":{"prompt_tokens":8,"completion_tokens":5}})


def points(window):
    out=[]
    for b in window["blocks"]:
        if "重点" in b["text"]:
            out.append({"topic":"知识点","content":"老师强调的内容","signal_kind":"emphasis","evidence":[{"block_id":b["id"]}],"year_basis":None})
    return out


@pytest.fixture
def detector(monkeypatch):
    _fake_model(monkeypatch)
    calls=[]
    async def request(window,*,max_tokens,on_send):
        on_send();calls.append(window["window_id"])
        return response(points(window))
    monkeypatch.setattr(le,"_request",request)
    return calls


def start(sid,lid,**kwargs):
    tasks=BackgroundTasks()
    detail=lessons.get_lesson_detail(sid,lid)
    made=le.create_job(sid,lid,request_id=rid(),expected_revision=detail["lesson"]["revision"],
        expected_collection_revision=detail["collection_revision"],background_tasks=tasks,**kwargs)
    asyncio.run(tasks())
    return le.get_job(sid,made["job"]["job_id"])


def resume(sid,result,**kwargs):
    tasks=BackgroundTasks()
    made=le.resume_job(sid,result["job"]["job_id"],request_id=rid(),expected_revision=result["job"]["revision"],
        background_tasks=tasks,**kwargs)
    asyncio.run(tasks())
    return le.get_job(sid,made["job"]["job_id"])


def test_three_members_share_two_calls_and_resume_empty_success(wb_subject,detector):
    sid=wb_subject.subject_id
    lesson,rows=grouped(wb_subject,["普通介绍，没有考试信息。","老师：这是重点。","老师：第三段也是重点。"])
    partial=start(sid,lesson["lesson_id"],budget=_budget(2))
    assert partial["coverage"]["state"]=="partial",partial
    assert partial["successful_windows"]==2 and len(detector)==2
    assert partial["budget"]["wire_calls"]==2
    assert partial["coverage"]["aggregate"]["empty_success"]==1
    assert lesson_signal_publication.get_publication(sid,lesson["lesson_id"])["active_publication"] is None
    final=resume(sid,partial,budget=_budget(5))
    assert final["job"]["status"]=="completed" and final["coverage"]["state"]=="complete",final
    assert final["successful_windows"]==3 and final["reused_windows"]==2
    assert final["budget"]["wire_calls"]==len(detector)==3
    assert len(set(detector))==3
    assert {e["lecture_id"] for p in final["signals"] for e in p["evidence"]}=={rows[1]["lecture_id"],rows[2]["lecture_id"]}
    assert all(j["kind"]==le.KIND for j in workbench_jobs.list_job_records(sid))
    before=tree(wb_subject.root)
    le.get_job(sid,final["job"]["job_id"]);le.latest(sid,lesson["lesson_id"])
    assert tree(wb_subject.root)==before


def test_moving_all_recordings_to_a_new_lesson_does_not_share_its_budget_or_signals(wb_subject, detector):
    from tests.subject_workbench.test_lesson_commands import create
    sid = wb_subject.subject_id
    original, rows = grouped(wb_subject, ["老师：第一段重点。", "老师：第二段重点。"])
    first = start(sid, original["lesson_id"], budget=_budget(1))
    assert first["coverage"]["state"] == "partial" and len(detector) == 1
    target = create(sid, "重新归组的课堂")["lesson"]
    for position, row in enumerate(rows):
        source_now = lessons.get_lesson_detail(sid, original["lesson_id"])
        target_now = lessons.get_lesson_detail(sid, target["lesson_id"])
        lessons.move_member(sid, request_id=rid(), expected_collection_revision=source_now["collection_revision"],
            from_lesson_id=original["lesson_id"], to_lesson_id=target["lesson_id"],
            expected_from_revision=source_now["lesson"]["revision"], expected_to_revision=target_now["lesson"]["revision"],
            lecture_id=row["lecture_id"], position=position)
    second = start(sid, target["lesson_id"], budget=_budget(2))
    first_meta = workbench_jobs.read_job(sid, first["job"]["job_id"])["metadata"]
    second_meta = workbench_jobs.read_job(sid, second["job"]["job_id"])["metadata"]
    assert second_meta["ledger_id"] != first_meta["ledger_id"]
    assert second["snapshot_hash"] != first["snapshot_hash"]
    assert second["reused_windows"] == 0 and second["budget"]["wire_calls"] == 2
    assert second["coverage"]["state"] == "complete" and len(detector) == 3
    assert {e["lesson_id"] for p in second["signals"] for e in p["evidence"]} == {target["lesson_id"]}
    assert not le.get_job(sid, first["job"]["job_id"])["current"]


def test_success_empty_is_complete_generation_not_a_failure(wb_subject,detector):
    sid=wb_subject.subject_id
    lesson,_=grouped(wb_subject,["普通内容。","没有其它考试信息。"])
    result=start(sid,lesson["lesson_id"])
    assert result["coverage"]["state"]=="empty",result
    assert result["job"]["status"]=="completed"
    assert result["coverage"]["aggregate"]["empty_success"]==2
    assert lesson_signals.get_generation(sid,lesson["lesson_id"])["state"]=="empty"


def test_failed_output_is_local_and_other_recordings_continue(wb_subject,detector,monkeypatch):
    sid=wb_subject.subject_id
    lesson,_=grouped(wb_subject,["老师：第1段重点。","老师：第2段重点。","老师：第3段重点。"])
    async def request(window,*,max_tokens,on_send):
        on_send();detector.append(window["window_id"])
        return response([{"topic":"x","content":"x","signal_kind":"emphasis","evidence":[{"block_id":"foreign"}]}]) if window["window_id"]=="w00001" else response(points(window))
    monkeypatch.setattr(le,"_request",request)
    result=start(sid,lesson["lesson_id"])
    assert len(detector)==3 and result["coverage"]["state"]=="partial",result
    assert [m["successful"] for m in result["coverage"]["members"]]==[1,0,1]
    assert result["coverage"]["members"][1]["failed"]==1
    assert result["stop_reason"]["code"]=="evidence_mismatch"


def test_unknown_delivery_is_never_automatically_resent(wb_subject,detector,monkeypatch):
    sid=wb_subject.subject_id
    lesson,_=grouped(wb_subject,["老师：这部分重点。"])
    async def request(window,*,max_tokens,on_send):
        on_send();detector.append(window["window_id"]);raise TimeoutError()
    monkeypatch.setattr(le,"_request",request)
    first=start(sid,lesson["lesson_id"])
    assert first["stop_reason"]["code"]=="sent_result_unknown"
    second=resume(sid,first,budget=_budget(4))
    assert second["stop_reason"]["code"]=="sent_result_unknown"
    assert len(detector)==1 and second["budget"]["wire_calls"]==1


def test_cancel_inflight_waits_for_settlement_and_reuses_result(wb_subject,detector,monkeypatch):
    sid=wb_subject.subject_id
    lesson,_=grouped(wb_subject,["老师：这部分重点。","老师：另一部分重点。"])
    entered=asyncio.Event(); finish=asyncio.Event()
    async def request(window,*,max_tokens,on_send):
        on_send();detector.append(window["window_id"]);entered.set();await finish.wait()
        return response(points(window))
    monkeypatch.setattr(le,"_request",request)
    async def run():
        tasks=BackgroundTasks(); detail=lessons.get_lesson_detail(sid,lesson["lesson_id"])
        made=le.create_job(sid,lesson["lesson_id"],request_id=rid(),expected_revision=detail["lesson"]["revision"],background_tasks=tasks)
        jid=made["job"]["job_id"]
        worker=asyncio.create_task(tasks());await entered.wait()
        current=workbench_jobs.read_job(sid,jid)
        workbench_jobs.request_cancel(sid,jid,expected_revision=current["revision"])
        await asyncio.sleep(0)
        assert not worker.done() and workbench_jobs.read_job(sid,jid)["status"]=="running"
        from deeptutor.subjects import subject_operations
        assert le.KIND in subject_operations.active_lease_kinds(sid)
        with pytest.raises(Exception):
            subject_operations.acquire_activity(sid,mode=subject_operations.EXCLUSIVE,kind="test-delete")
        finish.set();await worker
        return le.get_job(sid,jid)
    cancelled=asyncio.run(run())
    assert cancelled["job"]["status"]=="cancelled" and cancelled["successful_windows"]==1
    assert cancelled["budget"]["active_concurrency"]==0
    from deeptutor.subjects import subject_operations
    assert le.KIND not in subject_operations.active_lease_kinds(sid)
    assert not lesson_signal_publication.get_publication(sid,lesson["lesson_id"])["active_publication"]
    final=resume(sid,cancelled)
    assert final["coverage"]["state"]=="complete" and len(detector)==2


def test_source_and_model_change_before_send_cost_nothing(wb_subject,detector,monkeypatch):
    sid=wb_subject.subject_id
    lesson,rows=grouped(wb_subject,["老师：原始重点。"])
    tasks=BackgroundTasks()
    made=le.create_job(sid,lesson["lesson_id"],request_id=rid(),expected_revision=lesson["revision"],background_tasks=tasks)
    row=lectures.get_lecture_detail(sid,rows[0]["lecture_id"])["lecture"]
    lectures.edit_raw(sid,row["lecture_id"],text="已修改的转写",expected_revision=row["revision"],request_id=rid())
    asyncio.run(tasks())
    result=le.get_job(sid,made["job"]["job_id"])
    assert not result["current"] and result["coverage"]["state"]=="stale" and not detector
    with pytest.raises(WorkbenchError):resume(sid,result)
    tasks=BackgroundTasks(); detail=lessons.get_lesson_detail(sid,lesson["lesson_id"])
    made=le.create_job(sid,lesson["lesson_id"],request_id=rid(),expected_revision=detail["lesson"]["revision"],background_tasks=tasks)
    monkeypatch.setattr(le.lecture_cleaning,"model_identity",lambda:{"model":"other","fingerprint":"other"})
    asyncio.run(tasks())
    assert le.get_job(sid,made["job"]["job_id"])["budget"]["wire_calls"]==0
    assert not detector


def test_v6_same_block_text_does_not_merge_audio_or_years(wb_subject):
    sid=wb_subject.subject_id
    text="老师：2024年考过。2025年也考过。"
    lesson,rows=grouped(wb_subject,[text,text])
    frozen=le.snapshot(sid,lesson["lesson_id"])
    windows,_=le._plan(frozen,{"output_limit":4096,"context_window":100000},{"max_single_output":4096})
    out=[]
    for window in windows:
        raw=json.dumps({"points":[{"topic":"同一主题","content":f"{year}年考过","signal_kind":"past_exam_recollection","evidence":[{"block_id":next(b["id"] for b in window["blocks"] if str(year) in b["text"])}],"year_basis":str(year)} for year in [2024,2025]]},ensure_ascii=False)
        out.extend(le._signals(raw,window,frozen))
    assert len(out)==4 and {s["exam_year"] for s in out}=={2024,2025}
    assert {e["lecture_id"] for s in out for e in s["evidence"]}=={r["lecture_id"] for r in rows}


@pytest.mark.parametrize("exception_name,code", [
    ("LLMAuthenticationError","provider_auth"),
    ("LLMRateLimitError","provider_rate_limit"),
    ("LLMModelNotFoundError","model_not_found"),
])
def test_known_provider_failures_are_named_and_explicitly_retryable(wb_subject,detector,monkeypatch,exception_name,code):
    from deeptutor.services.llm import exceptions
    sid=wb_subject.subject_id
    lesson,_=grouped(wb_subject,["老师：重点内容。"])
    async def failing(window,*,max_tokens,on_send):
        on_send();detector.append(window["window_id"]);raise getattr(exceptions,exception_name)()
    monkeypatch.setattr(le,"_request",failing)
    failed=start(sid,lesson["lesson_id"])
    assert failed["job"]["status"]=="failed" and failed["stop_reason"]["code"]==code
    assert failed["budget"]["attempts"][0]["status"]=="failed"
    async def working(window,*,max_tokens,on_send):
        on_send();detector.append(window["window_id"]);return response(points(window))
    monkeypatch.setattr(le,"_request",working)
    final=resume(sid,failed,budget=_budget(5))
    assert final["coverage"]["state"]=="complete" and final["budget"]["wire_calls"]==2


def test_truncated_output_not_cached_as_empty_and_explicit_retry_only_repeats_failed(wb_subject,detector,monkeypatch):
    sid=wb_subject.subject_id
    lesson,_=grouped(wb_subject,["老师：第一段重点。","老师：第二段重点。"])
    async def truncated(window,*,max_tokens,on_send):
        on_send();detector.append(window["window_id"])
        if window["window_id"]=="w00000":return SimpleNamespace(content='{"points":',finish_reason="length",usage={})
        return response(points(window))
    monkeypatch.setattr(le,"_request",truncated)
    partial=start(sid,lesson["lesson_id"])
    assert partial["stop_reason"]["code"]=="output_truncated"
    assert partial["coverage"]["aggregate"]["empty_success"]==0
    async def valid(window,*,max_tokens,on_send):
        on_send();detector.append(window["window_id"]);return response(points(window))
    monkeypatch.setattr(le,"_request",valid)
    result=resume(sid,partial)
    assert result["coverage"]["state"]=="complete" and result["reused_windows"]==1
    assert detector==["w00000","w00001","w00000"]


def test_job_create_and_resume_replay_request_without_dispatch(wb_subject,detector):
    sid=wb_subject.subject_id
    lesson,_=grouped(wb_subject,["老师：第一段重点。","老师：第二段重点。"])
    tasks=BackgroundTasks();request_id=rid()
    kwargs=dict(request_id=request_id,expected_revision=lesson["revision"],budget=_budget(1),background_tasks=tasks)
    first=le.create_job(sid,lesson["lesson_id"],**kwargs)
    again=le.create_job(sid,lesson["lesson_id"],**kwargs)
    assert first["job"]["job_id"]==again["job"]["job_id"] and again["duplicate"] and len(tasks.tasks)==1
    with pytest.raises(WorkbenchError):le.create_job(sid,lesson["lesson_id"],**{**kwargs,"budget":_budget(2)})
    asyncio.run(tasks())
    partial=le.get_job(sid,first["job"]["job_id"])
    tasks=BackgroundTasks();request_id=rid()
    kwargs=dict(request_id=request_id,expected_revision=partial["job"]["revision"],budget=_budget(5),background_tasks=tasks)
    resumed=le.resume_job(sid,first["job"]["job_id"],**kwargs)
    asyncio.run(tasks())
    # A display-only rename must not change the replay identity of a resume.
    command(sid,lesson["lesson_id"],lessons.update_lesson,changes={"title":"新显示名"})
    tasks=BackgroundTasks()
    again=le.resume_job(sid,first["job"]["job_id"],**{**kwargs,"background_tasks":tasks})
    assert again["duplicate"] and again["job"]["job_id"]==resumed["job"]["job_id"]
    assert not tasks.tasks and len(detector)==2


def test_task_cancellation_holds_lease_until_wire_result_is_settled(wb_subject,detector,monkeypatch):
    from deeptutor.subjects import subject_operations
    sid=wb_subject.subject_id
    lesson,_=grouped(wb_subject,["老师：重点内容。"])
    entered=asyncio.Event();release=asyncio.Event()
    async def waiting(window,*,max_tokens,on_send):
        on_send();detector.append(window["window_id"]);entered.set();await release.wait();return response(points(window))
    monkeypatch.setattr(le,"_request",waiting)
    async def scenario():
        tasks=BackgroundTasks()
        made=le.create_job(sid,lesson["lesson_id"],request_id=rid(),expected_revision=lesson["revision"],background_tasks=tasks)
        worker=asyncio.create_task(tasks());await entered.wait();worker.cancel();await asyncio.sleep(0)
        assert not worker.done() and le.KIND in subject_operations.active_lease_kinds(sid)
        release.set();await worker
        return le.get_job(sid,made["job"]["job_id"])
    result=asyncio.run(scenario())
    assert result["job"]["status"]=="interrupted" and result["successful_windows"]==1
    assert result["budget"]["active_concurrency"]==0 and le.KIND not in subject_operations.active_lease_kinds(sid)
    assert lesson_signal_publication.get_publication(sid,lesson["lesson_id"])["active_publication"] is None


def test_publication_retry_reuses_saved_generation_without_new_wire_call(wb_subject,detector,monkeypatch):
    sid=wb_subject.subject_id
    lesson,_=grouped(wb_subject,["老师：重点内容。"])
    original=lesson_signal_publication.publish_generation
    def failing(*args,**kwargs):raise OSError("injected publication failure")
    monkeypatch.setattr(lesson_signal_publication,"publish_generation",failing)
    result=start(sid,lesson["lesson_id"])
    assert result["coverage"]["state"]=="complete" and result["generation_id"]
    assert result["publication_error"]["code"]=="publication_failed"
    monkeypatch.setattr(lesson_signal_publication,"publish_generation",original)
    original(sid,lesson["lesson_id"],result["generation_id"])
    assert len(detector)==1
    assert lesson_signal_publication.get_publication(sid,lesson["lesson_id"])["active_publication"] is not None
    assert le.get_job(sid,result["job"]["job_id"])["publication_error"] is None
    assert workbench_jobs.read_job(sid,result["job"]["job_id"])["metadata"]["publication_error"] is not None


def test_ledger_initialization_failure_is_terminal_and_can_resume_without_send(wb_subject,detector,monkeypatch):
    sid=wb_subject.subject_id
    lesson,_=grouped(wb_subject,["老师：重点内容。"])
    original=budget_ledger.open_for_job
    def fail(*args,**kwargs):raise OSError("injected ledger create failure")
    monkeypatch.setattr(budget_ledger,"open_for_job",fail)
    result=start(sid,lesson["lesson_id"])
    assert result["job"]["status"]=="failed" and result["stop_reason"]["code"]=="ledger_initialization_failed"
    assert result["budget"] is None and result["budget_error"]["code"]=="missing_ledger" and not detector
    monkeypatch.setattr(budget_ledger,"open_for_job",original)
    final=resume(sid,result)
    assert final["coverage"]["state"]=="complete" and len(detector)==1


def test_job_get_is_readonly_even_when_budget_lock_is_not_allowed(wb_subject,detector,monkeypatch):
    from deeptutor.subjects import json_store
    sid=wb_subject.subject_id
    lesson,_=grouped(wb_subject,["老师：重点内容。"])
    result=start(sid,lesson["lesson_id"])
    before=tree(wb_subject.root)
    def forbidden(*args,**kwargs):raise AssertionError("GET may not create a lock or write")
    monkeypatch.setattr(json_store,"json_transaction",forbidden)
    def existing_only(path,**kwargs):
        assert path.is_dir(), "GET attempted to create a directory"
    monkeypatch.setattr(json_store,"make_directory",existing_only)
    monkeypatch.setattr(json_store,"atomic_write_object",forbidden)
    assert le.get_job(sid,result["job"]["job_id"])["budget"]["wire_calls"]==1
    assert le.latest(sid,lesson["lesson_id"])["job"]["job_id"]==result["job"]["job_id"]
    assert tree(wb_subject.root)==before


@pytest.mark.parametrize("corrupt_during_worker", [True, False])
def test_corrupt_checkpoint_get_is_readable_readonly_and_keeps_charged_usage(wb_client, wb_subject, detector, monkeypatch, corrupt_during_worker):
    from deeptutor.subjects import json_store
    sid = wb_subject.subject_id
    lesson, _ = grouped(wb_subject, ["老师：重点内容。"])
    tasks = BackgroundTasks()
    made = le.create_job(sid, lesson["lesson_id"], request_id=rid(), expected_revision=lesson["revision"], background_tasks=tasks)
    jid = made["job"]["job_id"]
    meta = workbench_jobs.read_job(sid, jid)["metadata"]
    checkpoint = le._cache_path(sid, meta["ledger_id"], 0)
    read_results = le._read_results
    if corrupt_during_worker:
        def corrupt_once(s, frozen):
            if checkpoint.exists():
                checkpoint.write_text("{", encoding="utf-8")
            return read_results(s, frozen)
        monkeypatch.setattr(le, "_read_results", corrupt_once)
    asyncio.run(tasks())
    monkeypatch.setattr(le, "_read_results", read_results)
    if not corrupt_during_worker:
        checkpoint.write_text("{", encoding="utf-8")
    durable = workbench_jobs.read_job(sid, jid)
    assert durable["status"] == ("failed" if corrupt_during_worker else "completed")
    assert workbench_jobs.active_llm_job(sid) is None
    before = tree(wb_subject.root)
    def forbidden(*args, **kwargs):
        raise AssertionError("GET may not write, delete or acquire a write lock")
    def existing_only(path, **kwargs):
        assert path.is_dir(), "GET attempted to create a directory"
    monkeypatch.setattr(json_store, "json_transaction", forbidden)
    monkeypatch.setattr(json_store, "atomic_write_object", forbidden)
    monkeypatch.setattr(json_store, "make_directory", existing_only)
    base = f"/api/v1/subjects/{sid}"
    for url, nested in [(f"{base}/lesson-emphasis-jobs/{jid}", False), (f"{base}/lessons/{lesson['lesson_id']}/emphasis", True)]:
        response = wb_client.get(url)
        assert response.status_code == 200, response.text
        result = response.json()["result"] if nested else response.json()
        assert result["job"]["status"] == "failed" and result["coverage"]["state"] == "failed"
        assert result["signals"] == [] and result["stop_reason"]["code"] == "checkpoint_read_failed"
        assert result["budget"]["wire_calls"] == 1 and result["budget"]["active_concurrency"] == 0
    assert len(detector) == 1 and tree(wb_subject.root) == before
    assert workbench_jobs.read_job(sid, jid) == durable


@pytest.mark.parametrize("wire_sent",[False,True])
def test_restart_marks_reserved_or_sent_attempt_without_guessing_delivery(wb_subject,detector,monkeypatch,wire_sent):
    sid=wb_subject.subject_id
    lesson,_=grouped(wb_subject,["老师：重点内容。"])
    tasks=BackgroundTasks()
    made=le.create_job(sid,lesson["lesson_id"],request_id=rid(),expected_revision=lesson["revision"],background_tasks=tasks)
    jid=made["job"]["job_id"]
    job=workbench_jobs.claim_job(sid,jid);meta=job["metadata"]
    ledger=budget_ledger.BudgetLedger(sid,meta["ledger_id"])
    attempt=ledger.reserve(input_tokens=2000,output_tokens=4096,model_id=meta["model"]["model"],provider_profile_id="test")
    le._attempt_bindings(sid,meta,index=0,attempt_id=attempt["attempt_id"])
    if wire_sent:ledger.mark_sent(attempt["attempt_id"])
    with monkeypatch.context() as context:
        context.setattr(workbench_jobs,"owner_is_alive",lambda row:False)
        assert workbench_jobs.recover_interrupted_jobs(sid)==[jid]
    interrupted=le.get_job(sid,jid)
    result=resume(sid,interrupted)
    if wire_sent:
        assert not detector and result["stop_reason"]["code"]=="sent_result_unknown"
        assert result["budget"]["attempts"][0]["status"]=="unknown"
    else:
        assert len(detector)==1 and result["coverage"]["state"]=="complete"
        assert result["budget"]["attempts"][0]["released"]


def test_explicit_empty_clean_body_publishes_empty_without_model_call(wb_subject,detector):
    from deeptutor.subjects import lecture_cleaning
    from deeptutor.subjects.workbench_contracts import coverage_view
    sid=wb_subject.subject_id
    lesson,rows=grouped(wb_subject,["无关闲聊。"])
    blocks=lecture_cleaning.build_blocks("无关闲聊。",rows[0]["raw_revision"])
    decisions=[{"id":b["id"],"text":b["text"],"decision":"keep","reason":"teaching","speaker_hint":"unknown","speaker_verified":False} for b in blocks]
    lectures.save_clean_preview(sid,rows[0]["lecture_id"],raw_revision=rows[0]["raw_revision"],blocks=decisions,
        selected_block_ids=[],coverage=coverage_view(total=len(blocks),successful=len(blocks),state="complete"),warnings=[])
    result=start(sid,lesson["lesson_id"],default_source_kind="clean")
    assert result["job"]["status"]=="completed" and result["coverage"]["state"]=="empty",result
    assert result["total_windows"]==0 and result["budget"]["wire_calls"]==0 and not detector
    assert lesson_signals.get_generation(sid,lesson["lesson_id"])["state"]=="empty"
