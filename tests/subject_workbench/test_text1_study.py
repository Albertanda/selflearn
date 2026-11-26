"""SUB-TEXT1 study-index/entity invalidation and explicit rebuild."""

from __future__ import annotations

import asyncio
from pathlib import Path
import uuid

from deeptutor.subjects import (
    material_text,
    study_extract,
    study_index,
    uploads,
    workbench_jobs,
)


def _release(subject, kb_name="textbook-kb"):
    uploads.reset_registry_for_tests()
    try:
        uploads.clear_reservation(Path(subject.knowledge_bases) / kb_name)
    except Exception:
        pass


def _upload(client, subject, text):
    revision = client.get(f"/api/v1/subjects/{subject.subject_id}").json()["revision"]
    response = client.post(
        f"/api/v1/subjects/{subject.subject_id}/materials/upload",
        files=[("files", ("study.md", text.encode(), "text/markdown"))],
        data={"kind": "textbook", "request_id": str(uuid.uuid4()), "expected_revision": revision},
    )
    assert response.status_code == 202, response.text
    _release(subject)
    rows = client.get(f"/api/v1/subjects/{subject.subject_id}/materials?limit=100").json()["items"]
    return next(item for item in rows if item["filename"] == "study.md")


def _fake_model(monkeypatch):
    monkeypatch.setattr(
        "deeptutor.subjects.lecture_cleaning.model_identity",
        lambda: {
            "model": "study-fixture",
            "fingerprint": "f" * 24,
            "provider": "local",
            "context_window": 65536,
            "output_limit": 4096,
        },
    )


def _fake_window():
    async def fake(window, *, max_tokens, subject_id):
        concepts = []
        questions = []
        for block in window["blocks"]:
            text = str(block["text"])
            if text.startswith("知识点："):
                concepts.append({"name": text.split("知识点：", 1)[1].strip(), "quote": text, "block_id": block["id"], "aliases": []})
            if text.startswith("例"):
                questions.append({
                    "number": text.split(" ", 1)[0],
                    "text": text,
                    "source_refs": [{"block_id": block["id"], "quote": text}],
                    "concept_names": [row["name"] for row in concepts],
                    "question_type": "计算题",
                    "source_answer": None,
                    "source_analysis": None,
                    "extraction_status": "complete",
                })
        return {"concepts": concepts, "questions": questions, "relations": [], "exam_signals": []}
    return fake


def _build(subject, monkeypatch, material_ids=None):
    _fake_model(monkeypatch)
    monkeypatch.setattr(study_extract, "_request_window", _fake_window())
    status = study_index.get_status(subject.subject_id)
    result = study_index.create_build_job(
        subject.subject_id,
        material_ids=material_ids,
        expected_revision=str(status["revision"]),
        request_id=str(uuid.uuid4()),
        background_tasks=None,
    )
    job_id = result["job"]["job_id"]
    asyncio.run(study_index.run_study_job(subject.subject_id, job_id))
    return job_id, workbench_jobs.read_job(subject.subject_id, job_id)


def _preview(client, subject, material_id):
    response = client.get(
        f"/api/v1/subjects/{subject.subject_id}/materials/{material_id}/text-preview?limit=100"
    )
    assert response.status_code == 200, response.text
    return response.json()


def _edit(client, subject, material_id, preview, text):
    blocks = [dict(row) for row in preview["blocks"]]
    target = next(index for index, row in enumerate(blocks) if row["text"].startswith("例"))
    blocks[target]["text"] = text
    response = client.put(
        f"/api/v1/subjects/{subject.subject_id}/materials/{material_id}/text-revisions",
        json={
            "request_id": str(uuid.uuid4()),
            "expected_text_revision": preview["text_revision"],
            "expected_material_revision": next(
                row["revision"]
                for row in client.get(f"/api/v1/subjects/{subject.subject_id}/materials?limit=100").json()["items"]
                if row["material_id"] == material_id
            ),
            "base_signature": preview["effective_text_signature"],
            "blocks": blocks,
        },
    )
    assert response.status_code == 200, response.text
    return response.json()


def test_edit_marks_old_question_and_anchor_stale_then_rebuild_is_current(
    wb_client, wb_subject, no_worker, monkeypatch
):
    material = _upload(
        wb_client,
        wb_subject,
        "知识点：条件概率\n\n例1 原题 $x^2$",
    )
    _job_id, job = _build(wb_subject, monkeypatch, [material["material_id"]])
    assert job["status"] == "completed", job
    old_index = study_index.read_index(wb_subject.subject_id)
    old_question = old_index["questions"][0]
    old_anchor = old_question["source_refs"][0]
    assert old_anchor["validity"] == "current"
    assert old_anchor["text_revision"] == material_text.current_text_identity(
        wb_subject.subject_id, material["material_id"]
    )["text_revision"]
    old_detail = study_index.get_question_detail(wb_subject.subject_id, old_question["question_id"])
    assert old_detail["question"]["source_refs"][0]["validity"] == "current"

    base = _preview(wb_client, wb_subject, material["material_id"])
    saved = _edit(
        wb_client,
        wb_subject,
        material["material_id"],
        base,
        "例1 修订题 $x^3$",
    )
    status = study_index.get_status(wb_subject.subject_id)
    assert status["study_needs_rebuild"] is True
    current_row = next(
        row for row in status["current_coverage"]["materials"] if row["material_id"] == material["material_id"]
    )
    assert current_row["state"] == "not_started"
    assert current_row["scope_reason"] == "text_changed"
    assert current_row["text_revision"] == saved["text_revision"]
    # Published history remains readable, but its old question cannot claim to
    # be current.
    assert study_index.read_index(wb_subject.subject_id)["revision"] == old_index["revision"]
    stale_detail = study_index.get_question_detail(
        wb_subject.subject_id, old_question["question_id"]
    )
    assert stale_detail["question"]["source_refs"][0]["validity"] == "stale"
    # A legacy anchor without a text revision cannot silently follow the edit.
    legacy = dict(old_anchor)
    legacy.pop("text_revision", None)
    legacy.pop("mapping", None)
    from deeptutor.subjects import source_anchors

    assert source_anchors.refresh_anchor(wb_subject.subject_id, legacy)["validity"] == "stale"

    # Explicit rebuild consumes the edited text and produces a new question id.
    new_job_id, rebuilt = _build(wb_subject, monkeypatch, [material["material_id"]])
    assert rebuilt["status"] == "completed", rebuilt
    new_index = study_index.read_index(wb_subject.subject_id)
    assert new_index["revision"] != old_index["revision"]
    new_question = new_index["questions"][0]
    assert new_question["question_id"] != old_question["question_id"]
    assert "修订题" in new_question["text"]
    assert new_question["text_revision"] == saved["text_revision"]
    assert new_question["source_refs"][0]["validity"] == "current"
    assert new_question["source_refs"][0]["text_revision"] == saved["text_revision"]
    detail = study_index.get_question_detail(wb_subject.subject_id, new_question["question_id"])
    assert detail["question"]["source_refs"][0]["validity"] == "current"
    assert "修订题" in detail["question"]["text"]
    assert new_index["text_set_digest"] == status["text_set_digest"]


def test_edit_is_rejected_while_an_index_or_study_job_is_active(
    wb_client, wb_subject, no_worker, monkeypatch
):
    material = _upload(wb_client, wb_subject, "知识点：极限\n\n例1 原题")
    base = _preview(wb_client, wb_subject, material["material_id"])
    _fake_model(monkeypatch)
    status = study_index.get_status(wb_subject.subject_id)
    result = study_index.create_build_job(
        wb_subject.subject_id,
        material_ids=[material["material_id"]],
        expected_revision=str(status["revision"]),
        request_id=str(uuid.uuid4()),
        background_tasks=None,
        start_worker=False,
    )
    assert result["job"]["status"] == "queued"
    blocks = [dict(row) for row in base["blocks"]]
    blocks[0]["text"] = "知识点：极限（改）"
    response = wb_client.put(
        f"/api/v1/subjects/{wb_subject.subject_id}/materials/{material['material_id']}/text-revisions",
        json={
            "request_id": str(uuid.uuid4()),
            "expected_text_revision": base["text_revision"],
            "expected_material_revision": material["revision"],
            "base_signature": base["effective_text_signature"],
            "blocks": blocks,
        },
    )
    assert response.status_code == 409, response.text
    assert _preview(wb_client, wb_subject, material["material_id"])["text_revision"] == base["text_revision"]
