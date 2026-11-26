"""DL-02 raw-first snapshots, recording-local identity, coordinates and coverage."""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from deeptutor.subjects import lesson_emphasis as le, lectures, lessons
from deeptutor.subjects.workbench_errors import WorkbenchError
from tests.subject_workbench.test_lesson_commands import command, create, rid, ungroup_all
from tests.subject_workbench.test_lesson_contracts import register, tree
from tests.subject_workbench.test_lecture_exam_export import _preview


def grouped(subject, texts):
    rows = [register(subject, text=text, title=f"录音 {i+1}")[0] for i,text in enumerate(texts)]
    ungroup_all(subject.subject_id)
    lesson = create(subject.subject_id, "多段课堂", members=[{"lecture_id": r["lecture_id"]} for r in rows])["lesson"]
    return lesson, rows


def test_raw_default_has_scoped_reversible_ids_and_reads_do_not_write(wb_subject):
    sid = wb_subject.subject_id
    lesson, rows = grouped(wb_subject, ["同一段重点原文。", "同一段重点原文。"])
    before = tree(wb_subject.root)
    frozen = le.snapshot(sid, lesson["lesson_id"])
    assert frozen == le.snapshot(sid, lesson["lesson_id"])
    assert tree(wb_subject.root) == before
    one, two = frozen["members"]
    assert one["raw_revision"] == two["raw_revision"]
    assert one["selected_block_ids"] == two["selected_block_ids"]
    assert one["blocks"][0]["id"] != two["blocks"][0]["id"]
    for m in frozen["members"]:
        assert m["source_kind"] == "raw" and m["clean_revision"] is None
        for b in m["blocks"]:
            assert le.unscoped_block_id(b["id"]) == (m["lecture_id"],m["raw_revision"],None,m["selected_block_ids"][0])
            assert b["time_range"] is None and b["char_range"]["scope"] == "source_text"
    assert str(wb_subject.root) not in json.dumps(frozen)


def test_clean_is_explicit_and_edited_body_offsets_are_clean_local(wb_client, wb_subject):
    sid = wb_subject.subject_id
    lesson, rows = grouped(wb_subject, ["普通开场。\n\n老师：后半段是重点。", "这是第二段原文。"])
    preview = _preview(wb_client, wb_subject, rows[0], keep_all=True)
    raw_frozen = le.snapshot(sid, lesson["lesson_id"])
    assert raw_frozen["members"][0]["source_kind"] == "raw"
    current = lectures.get_lecture_detail(sid, rows[0]["lecture_id"])["lecture"]
    edited_text = "人工编辑的重点。\n\n😀第二段保留数学条件。"
    edited = lectures.save_selected_clean_revision(sid, rows[0]["lecture_id"],
        expected_revision=current["revision"], base_clean_revision=preview["clean_revision"],
        selected_block_ids=preview["selected_block_ids"], edited_text=edited_text, request_id=rid())
    frozen = le.snapshot(sid, lesson["lesson_id"], selections=[{"lecture_id":rows[0]["lecture_id"],"source_kind":"clean"}])
    first, second = frozen["members"]
    assert first["clean_revision"] == edited["clean_revision"] and second["source_kind"] == "raw"
    assert "".join(b["text"] for b in first["blocks"]) == edited_text
    for b in first["blocks"]:
        span = b["char_range"]
        assert edited_text[span["start"]:span["end"]] == b["text"]
        assert b["time_range"] is None
    assert raw_frozen["selection_digest"] == le.snapshot(sid, lesson["lesson_id"])["selection_digest"]


def test_display_labels_are_not_evidence_or_cache_input_but_order_and_edits_are(wb_subject):
    sid = wb_subject.subject_id
    lesson, rows = grouped(wb_subject, ["老师：这部分是重点。", "老师：后面的不考。"])
    original = le.snapshot(sid, lesson["lesson_id"])
    command(sid,lesson["lesson_id"],lessons.update_lesson,changes={"title":"改名","note":"用户写：全部必考"})
    command(sid,lesson["lesson_id"],lessons.update_member,lecture_id=rows[0]["lecture_id"],changes={"label":"用户标签","note":"用户备注"})
    renamed = le.snapshot(sid,lesson["lesson_id"])
    assert renamed["snapshot_hash"] == original["snapshot_hash"] and le.current(sid,original)
    assert "用户" not in json.dumps([b for m in renamed["members"] for b in m["blocks"]],ensure_ascii=False)
    command(sid,lesson["lesson_id"],lessons.reorder_members,lecture_ids=[r["lecture_id"] for r in reversed(rows)])
    assert not le.current(sid,original)


def test_missing_source_stays_visible_without_losing_remaining_tail(wb_subject):
    sid = wb_subject.subject_id
    text = "甲" * 20000 + "最后一段也必须完整覆盖。"
    lesson, rows = grouped(wb_subject,["将丢失的一段", text])
    internal = lectures._read_state(sid)["lectures"]
    missing = next(r for r in internal if r["lecture_id"]==rows[0]["lecture_id"])
    (Path(wb_subject.root)/missing["raw_path"]).unlink()
    frozen = le.snapshot(sid,lesson["lesson_id"])
    assert not frozen["members"][0]["source_available"]
    assert frozen["members"][1]["source_available"]
    model={"output_limit":4096,"context_window":100000}
    windows, cap = le._plan(frozen,model,{"max_single_output":4096})
    assert "".join(b["text"] for w in windows for b in w["blocks"]) == text
    assert all(w["lecture_id"]==rows[1]["lecture_id"] for w in windows)
    coverage=le._coverage(sid,{"snapshot":frozen,"windows":windows}, {i:[] for i in range(len(windows))})
    assert coverage["state"]=="partial" and coverage["aggregate"]["unavailable_members"]==1


@pytest.mark.parametrize("selection", [
    [{"lecture_id":"foreign","source_kind":"raw"}],
    [{"source_kind":"raw"}],
    [{"lecture_id":"SELF","source_kind":"invalid"}],
    [{"lecture_id":"SELF","source_kind":"raw","selected_block_ids":[]}],
    [{"lecture_id":"SELF","source_kind":"clean"}],
])
def test_invalid_source_selection_is_rejected(wb_subject,selection):
    lesson, rows=grouped(wb_subject,["原文"])
    selection=[{**row,"lecture_id":rows[0]["lecture_id"] if row.get("lecture_id")=="SELF" else row.get("lecture_id")} for row in selection]
    with pytest.raises(WorkbenchError):le.snapshot(wb_subject.subject_id,lesson["lesson_id"],selections=selection)


def test_missing_audio_does_not_block_transcript_and_times_remain_recording_local(wb_subject):
    from tests.subject_workbench.test_lectures import _asr_source
    sid=wb_subject.subject_id
    recordings=[]
    for name in ["第一小节.wav","第二小节.wav"]:
        job=_asr_source(wb_subject,text="老师：这是重点。",name=name)
        recordings.append(lectures.register_asr(sid,asr_job_id=job,file_index=0,title=None,
            expected_revision=lectures.collection_revision(sid),request_id=rid()))
    ungroup_all(sid)
    lesson=create(sid,members=[{"lecture_id":r["lecture_id"]} for r in recordings])["lesson"]
    frozen=le.snapshot(sid,lesson["lesson_id"])
    assert all(m["source_available"] for m in frozen["members"])
    assert all(not s["audio_available"] for s in lessons.get_lesson_detail(sid,lesson["lesson_id"])["sources"])
    assert [m["display_context"]["recording_name"] for m in frozen["members"]]==["第一小节.wav","第二小节.wav"]
    assert [m["blocks"][0]["time_range"] for m in frozen["members"]]==[
        {"start_ms":0,"end_ms":1000,"accuracy":"chunk"},
        {"start_ms":0,"end_ms":1000,"accuracy":"chunk"},
    ]
    assert frozen["members"][0]["blocks"][0]["id"]!=frozen["members"][1]["blocks"][0]["id"]


def test_coverage_currentness_is_per_recording_and_aggregate(wb_subject):
    sid=wb_subject.subject_id
    lesson,recordings=grouped(wb_subject,["老师：第一段重点。","老师：第二段重点。"])
    frozen=le.snapshot(sid,lesson["lesson_id"])
    windows,_=le._plan(frozen,{"output_limit":4096,"context_window":100000},{"max_single_output":4096})
    row=lectures.get_lecture_detail(sid,recordings[0]["lecture_id"])["lecture"]
    lectures.edit_raw(sid,row["lecture_id"],text="修改了第一段",expected_revision=row["revision"],request_id=rid())
    coverage=le._coverage(sid,{"snapshot":frozen,"windows":windows},{i:[] for i in range(len(windows))})
    assert coverage["state"]=="stale"
    assert [m["current"] for m in coverage["members"]]==[False,True]
    assert all(m["source_available"] for m in coverage["members"])


def test_saved_clean_body_remains_available_when_raw_bytes_are_missing(wb_client,wb_subject):
    sid=wb_subject.subject_id
    lesson,rows=grouped(wb_subject,["老师：这是重点。"])
    preview=_preview(wb_client,wb_subject,rows[0],keep_all=True)
    row=lectures._read_state(sid)["lectures"][0]
    (Path(wb_subject.root)/row["raw_path"]).unlink()
    frozen=le.snapshot(sid,lesson["lesson_id"],default_source_kind="clean")
    assert frozen["members"][0]["source_available"] and frozen["members"][0]["clean_revision"]==preview["clean_revision"]
    assert all(b["time_range"] is None for b in frozen["members"][0]["blocks"])
    assert not le.snapshot(sid,lesson["lesson_id"])["members"][0]["source_available"]
