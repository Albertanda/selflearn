"""DL-02 immutable generations, exact reviews, and read-only source projections."""
from copy import deepcopy
import uuid

import pytest

from deeptutor.subjects import lesson_emphasis, lesson_signals as signals, lesson_signal_publication as publication, lessons
from deeptutor.subjects.workbench_errors import WorkbenchError
from tests.subject_workbench.test_lesson_contracts import register, tree


def fixture(subject, *, text="老师：2024年考过这个知识点；今年不考，也可能涉及另一题。\n\n公式 $x_0^2$。"):
    register(subject, text=text)
    sid = subject.subject_id
    lid = lessons.list_lessons_page(sid)["items"][0]["lesson_id"]
    return sid, lid, lesson_emphasis.snapshot(sid, lid)


def signal(frozen, *, kind="emphasis", description="该知识点需掌握", year=None):
    member = frozen["members"][0]
    block = member["blocks"][0]
    _, _, _, block_id = lesson_emphasis.unscoped_block_id(block["id"])
    return {"topic": "课堂主题", "description": description, "signal_kind": kind, "term": None,
            "exam_year": year, "evidence": [{"lesson_id": frozen["lesson_id"], "lecture_id": member["lecture_id"],
            "source_kind": member["source_kind"], "raw_revision": member["raw_revision"],
            "clean_revision": member["clean_revision"], "source_revision": member["source_revision"],
            "block_id": block_id, "quote": block["text"], "char_range": block["char_range"],
            "time_range": block["time_range"], "recording_name_at_extraction": "第一段录音", "speaker_verified": False}]}


def generation(sid, lid, frozen, items=None, *, state="complete", job_id=None):
    return signals.record_generation(sid, lid, snapshot=frozen, job_id=job_id or "swj_"+str(uuid.uuid4()),
        signals=[signal(frozen)] if items is None else items,
        coverage={"members": [{"lecture_id": frozen["members"][0]["lecture_id"], "total_windows": 2,
            "successful": 1 if state == "partial" else 2, "empty_success": 0, "failed": 1 if state == "partial" else 0,
            "unprocessed": 0, "current": True, "source_available": True}],
            "aggregate": {"total_windows": 2, "successful": 1 if state == "partial" else 2}, "state": state}, state=state)


def review(sid, lid, item, *, state, generation_id=None, request_id=None):
    page = signals.get_signals(sid, lid, generation_id)
    return signals.review_signal(sid, lid, item["signal_id"], request_id=request_id or str(uuid.uuid4()),
        expected_revision=page["revision"], state=state, generation_id=generation_id,
        expected_statement_digest=item["statement_digest"], expected_evidence_digest=item["evidence_digest"])


def test_five_categories_keep_denials_years_and_unverified_sources(wb_subject):
    sid, lid, frozen = fixture(wb_subject)
    items = [signal(frozen, kind=k, year=2024 if k == "past_exam_recollection" else None) for k in sorted(signals.KINDS)]
    original = generation(sid, lid, frozen, items)
    before = tree(wb_subject.root)
    page = signals.get_signals(sid, lid)
    assert len(page["items"]) == 5
    assert {r["signal_kind"] for r in page["items"]} == signals.KINDS
    assert all(r["exam_year"] is None for r in page["items"] if r["signal_kind"] != "past_exam_recollection")
    assert all(r["evidence"][0]["speaker_verified"] is False and r["evidence"][0]["time_range"] is None for r in page["items"])
    assert original == signals.get_generation(sid, lid)
    publication.get_publication(sid, lid)
    assert tree(wb_subject.root) == before


def test_reviews_survive_identical_late_generation_but_not_changed_content(wb_subject):
    sid, lid, frozen = fixture(wb_subject)
    first = generation(sid, lid, frozen)
    original = deepcopy(first)
    item = signals.get_signals(sid, lid)["items"][0]
    review(sid, lid, item, state="rejected")
    second = generation(sid, lid, frozen)
    assert signals.get_signals(sid, lid)["items"][0]["review_state"] == "rejected"
    assert signals.get_signals(sid, lid)["state"] == "empty"
    assert signals.get_generation(sid, lid, first["generation_id"]) == original
    generation(sid, lid, frozen, [signal(frozen, description="概括已改变")])
    assert signals.get_signals(sid, lid)["items"][0]["review_state"] == "proposed"
    assert second["generation_id"] != first["generation_id"]


def test_review_confirmed_digest_changes_on_different_evidence(wb_subject):
    sid, lid, frozen = fixture(wb_subject)
    generation(sid, lid, frozen)
    item = signals.get_signals(sid, lid)["items"][0]
    review(sid, lid, item, state="confirmed")
    generation(sid, lid, frozen)
    assert signals.get_signals(sid, lid)["items"][0]["review_state"] == "confirmed"
    changed = signal(frozen)
    changed["evidence"][0]["quote"] = changed["evidence"][0]["quote"][:-1]
    changed["evidence"][0]["char_range"]["end"] -= 1
    generation(sid, lid, frozen, [changed])
    assert signals.get_signals(sid, lid)["items"][0]["review_state"] == "proposed"


def test_out_of_snapshot_quote_or_recording_is_rejected(wb_subject):
    sid, lid, frozen = fixture(wb_subject)
    bad = signal(frozen)
    bad["evidence"][0]["quote"] = "教师没有说过的话。"
    with pytest.raises(WorkbenchError):
        generation(sid, lid, frozen, [bad])
    bad = signal(frozen)
    bad["evidence"][0]["lecture_id"] = "lec_not_this_recording"
    with pytest.raises(WorkbenchError):
        generation(sid, lid, frozen, [bad])
    assert signals.get_signals(sid, lid)["items"] == []


def test_complete_empty_replaces_current_and_partial_retains_complete(wb_subject):
    sid, lid, frozen = fixture(wb_subject)
    first = generation(sid, lid, frozen)
    partial = generation(sid, lid, frozen, [signal(frozen, description="部分候选")], state="partial")
    page = signals.get_signals(sid, lid)
    assert page["generation_id"] == first["generation_id"]
    assert page["working_generation_id"] == partial["generation_id"]
    empty = generation(sid, lid, frozen, [], state="empty")
    page = signals.get_signals(sid, lid)
    assert page["state"] == "empty" and page["items"] == [] and page["generation_id"] == empty["generation_id"]
    assert signals.get_generation(sid, lid, first["generation_id"])["signals"]


def test_review_cas_idempotency_and_history_cannot_replace_current(wb_subject):
    sid, lid, frozen = fixture(wb_subject)
    first = generation(sid, lid, frozen)
    publication.publish_generation(sid, lid, first["generation_id"])
    second = generation(sid, lid, frozen, [signal(frozen, description="新的完整结果")])
    publication.publish_generation(sid, lid, second["generation_id"])
    old_item = signals.get_signals(sid, lid, first["generation_id"])["items"][0]
    page = signals.get_signals(sid, lid, first["generation_id"])
    args = dict(request_id=str(uuid.uuid4()), expected_revision=page["revision"], state="rejected", generation_id=first["generation_id"])
    result = signals.review_signal(sid, lid, old_item["signal_id"], **args)
    assert publication.get_publication(sid, lid)["active_publication"]["generation_id"] == second["generation_id"]
    assert signals.review_signal(sid, lid, old_item["signal_id"], **args) == result
    with pytest.raises(WorkbenchError):
        signals.review_signal(sid, lid, old_item["signal_id"], **{**args, "state": "confirmed"})
