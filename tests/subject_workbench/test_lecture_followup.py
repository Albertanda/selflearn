"""Regressions from the real 10/21 classroom failure; isolated fixtures only."""
import asyncio
import json
from types import SimpleNamespace

import pytest

from deeptutor.subjects import exam_detection, exam_points, lecture_cleaning, lecture_emphasis, lectures
from deeptutor.subjects.learning.budget_ledger import BudgetLedger
from tests.subject_workbench.test_lectures import _asr_source, _page, _register
from tests.subject_workbench.test_sd07_review import _detect, _start
from tests.subject_workbench.test_study_jobs import _fake_model


def test_raw_asr_emphasis_retains_recording_identity_and_chunk_time(wb_client, wb_subject, monkeypatch):
    _fake_model(monkeypatch)
    job = _asr_source(wb_subject, text="老师：这个定理必考。", name="第一节.wav")
    row = _register(wb_client, wb_subject, {"origin": "asr", "asr_job_id": job,
        "file_index": 0, "title": "第六次课", "expected_revision": _page(wb_client, wb_subject)["revision"]}).json()
    sid, lid = wb_subject.subject_id, row["lecture_id"]
    frozen = lecture_emphasis.snapshot(sid, lid)
    assert frozen["blocks"][0]["time_range"] == {"start_ms": 0, "end_ms": 1000, "accuracy": "chunk"}

    async def response(window, *, max_tokens, on_send):
        on_send()
        b = window["blocks"][0]
        return SimpleNamespace(content=json.dumps({"points": [{"topic": "定理", "content": "老师说这个定理必考",
            "signal_kind": "explicit_exam", "evidence": [{"block_id": b["id"], "quote": b["text"]}]}]}),
            finish_reason="stop", usage={"prompt_tokens": 20, "completion_tokens": 30})
    monkeypatch.setattr(lecture_emphasis, "_request", response)
    result = _detect(sid, lid, row["revision"])
    assert result["job"]["phase"] == "completed"
    assert result["source_display"] == {"lecture_title": "第六次课", "recording_name": "第一节.wav"}
    point = exam_points.list_points(sid)[0]
    assert point["source_display"] == result["source_display"]
    assert point["source_refs"][0]["time_range"]["end_ms"] == 1000
    assert "source_display" not in exam_points.load(sid)[0]  # Read-only presentation.
    assert lectures.block_time_range({"user_edited": True, "time_chunks": [{"start_char": 0,
        "end_char": 100, "start_ms": 0, "end_ms": 1000}]}, 0, 4) is None


@pytest.mark.parametrize("finish,content,expected", [
    ("length", '{"points":[', "output_truncated"),
    ("length", "", "reasoning_budget_exhausted"),
    ("stop", "", "empty_model_output"),
    ("stop", "bad json", "invalid_model_output"),
    ("stop", "fake_quote", "evidence_mismatch"),
    ("stop", "false_claim", "unsupported_exam_claim"),
])
def test_failure_has_actionable_category_and_ledger_receipt(wb_client, wb_subject, monkeypatch, finish, content, expected):
    _fake_model(monkeypatch)
    lid, _, revision = _start(wb_client, wb_subject, text="老师：这个结论需要理解。")

    async def response(window, *, max_tokens, on_send):
        on_send()
        text = content
        if content in {"fake_quote", "false_claim"}:
            b = window["blocks"][0]
            text = json.dumps({"points": [{"topic": "结论", "content": "必考", "signal_kind": "explicit_exam",
                "evidence": [{"block_id": b["id"], "quote": "今年必考" if content == "fake_quote" else b["text"]}]}]})
        return SimpleNamespace(content=text, finish_reason=finish,
            usage={"prompt_tokens": 100, "completion_tokens": 42})
    monkeypatch.setattr(lecture_emphasis, "_request", response)
    result = _detect(wb_subject.subject_id, lid, revision)
    assert result["stop_reason"]["code"] == expected
    assert "第 1/" in result["stop_reason"]["message"]
    assert result["successful_windows"] == 0
    assert not exam_points.load(wb_subject.subject_id)
    assert result["budget"]["actual_output_tokens"] == 42
    ledger = BudgetLedger(wb_subject.subject_id, result["job"]["job_id"])
    assert ledger.read()["attempts"][0]["diagnostic_code"] == expected


def test_extraction_only_disables_reasoning_for_known_official_connection():
    for provider, base, expected in [
        ("deepseek", "https://api.deepseek.com", {"reasoning_effort": "none"}),
        ("deepseek", "https://unknown.example/v1", {}),
        ("custom-college", "https://college.example/v1", {}),
    ]:
        cfg = SimpleNamespace(provider_name=provider, model="deepseek-flash", base_url=base)
        assert lecture_cleaning.extraction_call_options(cfg) == expected


def test_dense_classification_plan_reserves_enough_answer_space():
    blocks = lecture_cleaning.build_blocks("\n".join(f"第{i}条授课内容。" for i in range(144)), "raw")
    windows, cap, total = lecture_cleaning.plan_for_model(blocks, {"output_limit": 4096, "context_window": 100000})
    assert cap == 4096
    assert max(len(w["decisions"]) for w in windows) == 30
    assert [b["id"] for w in windows for b in w["decisions"]] == [b["id"] for b in blocks]
    assert total <= lecture_cleaning.TOTAL_OUTPUT_BUDGET


def test_both_workers_pass_task_level_override_without_changing_config(monkeypatch):
    cfg = SimpleNamespace(provider_name="deepseek", model="deepseek-flash", base_url="https://api.deepseek.com",
                          api_key="test-only", reasoning_effort="high")
    monkeypatch.setattr("deeptutor.services.llm.config.get_llm_config", lambda: cfg)
    calls = []
    blocks = lecture_cleaning.build_blocks("授课内容。", "raw")
    async def response(**kwargs):
        calls.append(kwargs)
        if "LECTURE_CLEAN_V1" in kwargs["system_prompt"]:
            content = json.dumps({"decisions": [{"block_id": blocks[0]["id"], "decision": "keep",
                "reason": "teaching", "speaker_hint": "teacher"}]})
        else:
            content = '{"points":[]}'
        return SimpleNamespace(content=content, finish_reason="stop", usage={})
    monkeypatch.setattr("deeptutor.services.llm.factory.complete_response", response)
    asyncio.run(lecture_cleaning._request_window({"decisions": blocks, "context": []}, max_tokens=4096))
    asyncio.run(lecture_emphasis._request(exam_detection.plan_windows(blocks)[0], max_tokens=4096, on_send=lambda: None))
    assert all(c["reasoning_effort"] == "none" and c["max_retries"] == 0 for c in calls)
    assert cfg.reasoning_effort == "high"


def test_block_selection_copies_exact_original_and_still_rejects_wrong_claim():
    blocks = [{"id": "b1", "text": "那剩完以后，这个结论重点理解。"},
              {"id": "b2", "text": "这个结论去年考过，但今年不考。"}]
    item = {"topic": "结论", "content": "重点理解", "signal_kind": "emphasis", "evidence": [{"block_id": "b1"}]}
    parsed = exam_detection.parse_block_points_v6(json.dumps({"points": [item]}), blocks)
    assert parsed[0]["evidence"][0]["quote"] == blocks[0]["text"]
    item["evidence"] = [{"block_id": "b1", "quote": "那剩以后"}]
    with pytest.raises(Exception):
        exam_detection.parse_block_points_v6(json.dumps({"points": [item]}), blocks)
    item.update(signal_kind="explicit_exam", evidence=[{"block_id": "b2"}])
    with pytest.raises(Exception):
        exam_detection.parse_block_points_v6(json.dumps({"points": [item]}), blocks)


def test_old_job_remains_readable_but_new_protocol_requires_explicit_restart(wb_client, wb_subject, monkeypatch):
    from deeptutor.subjects import workbench_jobs
    _fake_model(monkeypatch)
    lid, _, revision = _start(wb_client, wb_subject)
    async def empty(window, *, max_tokens, on_send):
        on_send()
        return SimpleNamespace(content='{"points":[]}', finish_reason="stop", usage={})
    monkeypatch.setattr(lecture_emphasis, "_request", empty)
    result = _detect(wb_subject.subject_id, lid, revision)
    jid = result["job"]["job_id"]
    workbench_jobs.update_job(wb_subject.subject_id, jid, mutate=lambda j: {
        **j, "metadata": {**j["metadata"], "extraction_version": "old"}})
    old = lecture_emphasis.get_job(wb_subject.subject_id, jid)
    assert old["restart_required"] and not old["job"]["can_retry"]
    assert old["successful_windows"] == result["successful_windows"]
