"""DL-01 coordinator acceptance: real HTTP contracts, isolation and source retention."""
from pathlib import Path
import hashlib
import uuid

import pytest

from deeptutor.subjects import lectures, workbench_jobs
from tests.subject_workbench.test_lecture_exam_export import _lecture


def _base(subject):
    return f"/api/v1/subjects/{subject.subject_id}"


def _get(client, url):
    response = client.get(url)
    assert response.status_code == 200, response.text
    return response.json()


def _write(client, method, url, payload, status=200):
    response = getattr(client, method)(url, json={"request_id": str(uuid.uuid4()), **payload})
    assert response.status_code == status, response.text
    return response.json()


def _hashes(root):
    return {str(p.relative_to(root)): hashlib.sha256(p.read_bytes()).hexdigest()
            for p in Path(root).rglob("*") if p.is_file()}


def test_read_projection_paginates_without_writes_and_first_edit_keeps_all_legacy(wb_client, wb_subject):
    rows = [_lecture(wb_client, wb_subject, text=f"共同讲课内容 {i}", title=f"第{i}段") for i in range(4)]
    base = _base(wb_subject)
    before = _hashes(Path(wb_subject.root))
    page = _get(wb_client, base + "/lessons?limit=2")
    assert page["projection_only"] and len(page["items"]) == 2
    second = _get(wb_client, base + "/lessons?limit=2&cursor=" + page["next_cursor"])
    old_ids = {x["lesson_id"] for x in page["items"] + second["items"]}
    assert len(old_ids) == 4
    assert not _get(wb_client, base + "/lesson-sources")["items"]
    assert len(_get(wb_client, base + "/lesson-sources?assigned=true")["items"]) == 4
    assert _hashes(Path(wb_subject.root)) == before
    target = page["items"][0]
    changed = _write(wb_client, "patch", base + "/lessons/" + target["lesson_id"], {
        "expected_revision": target["revision"], "expected_collection_revision": page["revision"],
        "title": "第一堂课", "date": "2026-11-15", "note": "分两节，课间休息。",
    })
    assert changed["lesson"]["title"] == "第一堂课"
    current = _get(wb_client, base + "/lessons")
    assert {x["lesson_id"] for x in current["items"]} == old_ids
    assert not current["projection_only"]
    assert workbench_jobs.list_job_records(wb_subject.subject_id) == []
    assert {r["lecture_id"] for r in lectures._read_state(wb_subject.subject_id)["lectures"]} == {r["lecture_id"] for r in rows}


def test_http_group_add_reorder_member_edit_remove_move_and_dissolve(wb_client, wb_subject):
    base = _base(wb_subject)
    empty = _get(wb_client, base + "/lessons")
    created = _write(wb_client, "post", base + "/lessons", {
        "title": "第一次课", "expected_revision": empty["revision"],
    }, 201)
    lesson = created["lesson"]
    rows = [_lecture(wb_client, wb_subject, text="相同转写。", title="同名录音") for _ in range(3)]
    assert len({r["lecture_id"] for r in rows}) == 3
    assert len(_get(wb_client, base + "/lesson-sources")["items"]) == 3
    collection = _get(wb_client, base + "/lessons")
    ids = [r["lecture_id"] for r in rows]
    added = _write(wb_client, "post", base + f"/lessons/{lesson['lesson_id']}/members", {
        "expected_revision": lesson["revision"], "expected_collection_revision": collection["revision"],
        "members": [{"lecture_id": lid} for lid in ids],
    })
    body = {"expected_revision": added["lesson"]["revision"], "expected_collection_revision": added["collection_revision"],
            "lecture_ids": list(reversed(ids))}
    ordered = _write(wb_client, "put", base + f"/lessons/{lesson['lesson_id']}/member-order", body)
    assert [r["lecture_id"] for r in ordered["lesson"]["members"]] == list(reversed(ids))
    edited = _write(wb_client, "patch", base + f"/lessons/{lesson['lesson_id']}/members/{ids[1]}", {
        "expected_revision": ordered["lesson"]["revision"], "expected_collection_revision": ordered["collection_revision"],
        "label": "第二小节", "activity": "quiz", "note": "随堂测验",
    })
    assert next(r for r in edited["lesson"]["members"] if r["lecture_id"] == ids[1])["activity"] == "quiz"
    removed = _write(wb_client, "post", base + f"/lessons/{lesson['lesson_id']}/members/remove", {
        "expected_revision": edited["lesson"]["revision"], "expected_collection_revision": edited["collection_revision"],
        "lecture_ids": [ids[0]],
    })
    assert [r["lecture_id"] for r in _get(wb_client, base + "/lesson-sources")["items"]] == [ids[0]]
    target = _write(wb_client, "post", base + "/lessons", {
        "title": "第二次课", "expected_revision": removed["collection_revision"],
    }, 201)
    moved = _write(wb_client, "post", base + "/lessons/move-member", {
        "expected_collection_revision": target["collection_revision"],
        "from_lesson_id": lesson["lesson_id"], "to_lesson_id": target["lesson"]["lesson_id"],
        "expected_from_revision": removed["lesson"]["revision"], "expected_to_revision": target["lesson"]["revision"],
        "lecture_id": ids[1], "position": 0,
    })
    assert moved["to_lesson"]["members"][0]["lecture_id"] == ids[1]
    assert len(moved["from_lesson"]["members"]) == 1
    _write(wb_client, "post", base + f"/lessons/{target['lesson']['lesson_id']}/dissolve", {
        "expected_revision": moved["to_lesson"]["revision"], "expected_collection_revision": moved["collection_revision"],
    })
    assert len(_get(wb_client, base + "/lesson-sources")["items"]) == 2
    for row in rows:
        assert _get(wb_client, base + f"/lectures/{row['lecture_id']}")["raw"]["available"]
    assert workbench_jobs.list_job_records(wb_subject.subject_id) == []


def test_writes_are_idempotent_and_stale_or_cross_subject_requests_fail(wb_client, wb_subject, wb_subject_b):
    base = _base(wb_subject)
    old = _get(wb_client, base + "/lessons")
    body = {"title": "历史课", "expected_revision": old["revision"], "request_id": str(uuid.uuid4())}
    first = wb_client.post(base + "/lessons", json=body)
    assert first.status_code == 201
    replay = wb_client.post(base + "/lessons", json=body)
    assert replay.status_code == 201
    assert first.json()["lesson"] == replay.json()["lesson"]
    conflict = wb_client.post(base + "/lessons", json={**body, "title": "不同内容"})
    assert conflict.status_code == 409
    stale = wb_client.post(base + "/lessons", json={**body, "request_id": str(uuid.uuid4())})
    assert stale.status_code == 409
    current = _get(wb_client, base + "/lessons")
    foreign = _lecture(wb_client, wb_subject_b, title="另一个科目")
    row = current["items"][0]
    bad = wb_client.post(base + f"/lessons/{row['lesson_id']}/members", json={
        "request_id": str(uuid.uuid4()), "expected_revision": row["revision"],
        "expected_collection_revision": current["revision"], "members": [{"lecture_id": foreign["lecture_id"]}],
    })
    assert bad.status_code == 404
    assert _get(wb_client, base + "/lessons")["revision"] == current["revision"]
    assert wb_client.get(_base(wb_subject_b) + "/lessons/" + row["lesson_id"]).status_code == 404


def test_new_api_requires_auth_and_rejects_unknown_payload_fields(wb_client, wb_subject, monkeypatch):
    base = _base(wb_subject)
    revision = _get(wb_client, base + "/lessons")["revision"]
    bad = wb_client.post(base + "/lessons", json={"request_id": str(uuid.uuid4()),
        "expected_revision": revision, "title": "课时", "trigger_index": True})
    assert bad.status_code == 422
    monkeypatch.setattr("deeptutor.api.routers.auth.AUTH_ENABLED", True)
    assert wb_client.get(base + "/lessons").status_code == 401
    assert wb_client.get(base + "/lessons-migration/preview").status_code == 401
    assert wb_client.post(base + "/lessons", json={"request_id": str(uuid.uuid4()),
        "expected_revision": revision, "title": "课时"}).status_code == 401
