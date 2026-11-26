"""SUB-R3 API registration: read, review, source and wrong-book routes."""

from __future__ import annotations

import uuid

from deeptutor.subjects import question_links, study_index, wrong_book
from tests.subject_workbench.test_study_jobs import (
    _fake_window_factory,
    _run_build,
    _upload,
)


def _index(wb_client, wb_subject, monkeypatch):
    row = _upload(
        wb_client,
        wb_subject,
        "two.txt",
        "知识点：条件概率\n\n例1 求P(A|B)。\n\n例2 求P(B|A)。",
    )
    _job, job = _run_build(
        wb_subject,
        [row["material_id"]],
        monkeypatch,
        _fake_window_factory(question_relations=True),
    )
    assert job["status"] == "completed", job
    return row, study_index.read_index(wb_subject.subject_id)


def test_status_concepts_questions_and_sources_are_subject_scoped(
    wb_client, wb_subject, wb_subject_b, no_worker, monkeypatch
):
    row, index = _index(wb_client, wb_subject, monkeypatch)
    base = f"/api/v1/subjects/{wb_subject.subject_id}"
    status = wb_client.get(f"{base}/study-index/status")
    assert status.status_code == 200, status.text
    assert status.json()["published"] is True
    assert status.json()["counts"]["questions"] == 2

    concepts = wb_client.get(f"{base}/study-index/concepts").json()
    assert concepts["items"]
    concept_id = concepts["items"][0]["concept_id"]
    detail = wb_client.get(f"{base}/study-index/concepts/{concept_id}")
    assert detail.status_code == 200, detail.text
    assert detail.json()["questions"]["proposed"]

    questions = wb_client.get(f"{base}/study-index/questions", params={"concept_id": concept_id}).json()
    assert len(questions["items"]) == 2
    question_id = questions["items"][0]["question_id"]
    question = wb_client.get(f"{base}/study-index/questions/{question_id}")
    assert question.status_code == 200, question.text
    anchor_id = question.json()["question"]["source_refs"][0]["anchor_id"]
    source = wb_client.get(f"{base}/sources/{anchor_id}")
    assert source.status_code == 200, source.text
    assert source.json()["status"] == "current"
    assert source.json()["url"].startswith(f"/api/v1/subjects/{wb_subject.subject_id}/materials/{row['material_id']}/file")
    assert "#block=" in source.json()["url"]

    assert wb_client.get(f"/api/v1/subjects/{wb_subject_b.subject_id}/sources/{anchor_id}").status_code == 404


def test_relation_review_and_wrong_link_routes(
    wb_client, wb_subject, no_worker, monkeypatch
):
    _row, index = _index(wb_client, wb_subject, monkeypatch)
    base = f"/api/v1/subjects/{wb_subject.subject_id}"
    relation = next(item for item in index["relations"] if item["predicate"] == "similar_to")
    response = wb_client.patch(
        f"{base}/study-index/relations/{relation['relation_id']}",
        json={
            "request_id": str(uuid.uuid4()),
            "expected_revision": index["revision"],
            "review_state": "confirmed",
        },
    )
    assert response.status_code == 200, response.text
    assert response.json()["review_state"] == "confirmed"

    entry = wrong_book.add_entry(wb_subject.subject_id, question="手工错题", kp="条件概率")
    links_rev = question_links.read_links(wb_subject.subject_id)["revision"]
    question_id = index["questions"][0]["question_id"]
    linked = wb_client.put(
        f"{base}/wrong-book/{entry['id']}/links",
        json={
            "request_id": str(uuid.uuid4()),
            "expected_revision": links_rev,
            "question_id": question_id,
            "concept_ids": [index["concepts"][0]["concept_id"]],
        },
    )
    assert linked.status_code == 200, linked.text
    assert linked.json()["link"]["question_id"] == question_id
    current = wb_client.get(f"{base}/wrong-book/{entry['id']}/links")
    assert current.status_code == 200
    assert current.json()["attempts"] == 0

    # Add the other source question to the wrong book as an explicitly
    # untracked entry.
    links_rev = current.json()["revision"]
    added = wb_client.post(
        f"{base}/study-index/questions/{index['questions'][1]['question_id']}/wrong-entry",
        json={
            "request_id": str(uuid.uuid4()),
            "expected_revision": links_rev,
        },
    )
    assert added.status_code == 201, added.text
    assert added.json()["attempts_added"] == 0
    assert added.json()["entry"]["attempts"] == []


def test_study_build_post_returns_estimate_and_queued_job(
    wb_client, wb_subject, no_worker, monkeypatch
):
    from deeptutor.subjects import lecture_cleaning, workbench_jobs

    monkeypatch.setattr(
        lecture_cleaning,
        "model_identity",
        lambda: {"model": "study-fixture", "fingerprint": "f" * 24, "context_window": 65536, "output_limit": 4096},
    )
    row = _upload(wb_client, wb_subject, "queued.txt", "知识点：排队\n\n例1 题。")
    status = wb_client.get(f"/api/v1/subjects/{wb_subject.subject_id}/study-index/status").json()
    response = wb_client.post(
        f"/api/v1/subjects/{wb_subject.subject_id}/study-index/jobs",
        json={
            "request_id": str(uuid.uuid4()),
            "expected_revision": status["revision"],
            "material_ids": [row["material_id"]],
            "mode": "build",
        },
    )
    assert response.status_code == 202, response.text
    payload = response.json()
    assert payload["job"]["kind"] == "study_index"
    assert payload["job"]["status"] in ("queued", "completed")
    assert payload["estimate"]["material_count"] == 1
    assert payload["estimate"]["window_count"] >= 1
    assert payload["estimate"]["output_budget"] <= 262144
