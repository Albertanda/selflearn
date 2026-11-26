"""DL-02 coordinator gates for HTTP, managed provenance and explicit indexing."""
import asyncio
import json

from fastapi import BackgroundTasks
import pytest

from deeptutor.subjects import (
    index_publications, lesson_emphasis, lesson_signal_publication as publication,
    lesson_signals, lessons, lecture_projection, manual_index_build, material_catalog,
    material_reader, material_text, source_anchors, study_extract, study_index, uploads, workbench_jobs,
)
from deeptutor.subjects.workbench_errors import WorkbenchError
from tests.subject_workbench.test_lesson_commands import create, command, rid
from tests.subject_workbench.test_lesson_contracts import register, tree
from tests.subject_workbench.test_lesson_snapshots import grouped
from tests.subject_workbench.test_lesson_jobs import detector, start
from tests.subject_workbench.test_sd06_review import embeddings, _budget


def build(sid, ids, **kwargs):
    tasks = BackgroundTasks()
    result = manual_index_build.create_build(sid, request_id=rid(),
        expected_catalog_revision=material_catalog.effective_materials(sid)[1],
        material_ids=ids, index_types=["retrieval", "study"], background_tasks=tasks, **kwargs)
    asyncio.run(tasks())
    return manual_index_build.read_build(sid, result["build_id"])


def test_http_lesson_extract_publish_review_and_read_only_preview(wb_client, wb_subject, detector):
    sid = wb_subject.subject_id
    lesson, rows = grouped(wb_subject, ["老师：人文课程的史料辨析是重点。", "老师：请注意史料出处，这也是重点。"])
    base = f"/api/v1/subjects/{sid}"
    before = tree(wb_subject.root)
    assert wb_client.get(base + f"/lessons/{lesson['lesson_id']}/emphasis").json() == {"result": None}
    assert wb_client.get(base + f"/lessons/{lesson['lesson_id']}/signals").json()["items"] == []
    assert tree(wb_subject.root) == before
    detail = lessons.get_lesson_detail(sid, lesson["lesson_id"])
    payload = {"request_id": rid(), "expected_revision": lesson["revision"],
               "expected_collection_revision": detail["collection_revision"], "default_source_kind": "raw"}
    created = wb_client.post(base + f"/lessons/{lesson['lesson_id']}/emphasis-jobs", json=payload)
    assert created.status_code == 202, created.text
    jid = created.json()["job"]["job_id"]
    result = wb_client.get(base + f"/lesson-emphasis-jobs/{jid}").json()
    assert result["coverage"]["state"] == "complete", result
    assert len(detector) == 2
    assert wb_client.post(base + f"/lessons/{lesson['lesson_id']}/emphasis-jobs", json=payload).status_code == 202
    assert len(detector) == 2
    active = publication.get_publication(sid, lesson["lesson_id"])["active_publication"]
    assert active and active["status"] == "complete"
    record = material_catalog.find_material(sid, active["material_id"])[0]
    from deeptutor.subjects.workbench_contracts import validate_public_material
    validate_public_material(material_catalog.public_material(record))
    text = material_text.resolve_material_text(sid, record["material_id"], record=record)
    assert text["status"] == "available" and not text["edit_available"]
    assert material_reader.project_material(record)["index_state"] == "not_indexed"
    assert all(j["kind"] == "lesson_emphasis" for j in workbench_jobs.list_job_records(sid))
    view = wb_client.get(base + f"/lessons/{lesson['lesson_id']}/signals").json()
    item = view["items"][0]
    old_block = next(b for b in text["blocks"] if item["evidence"][0]["quote"] in b["text"])
    old_anchor = source_anchors.build_anchor(sid, record,
        {**old_block, "text_revision": text["text_revision"]}, item["evidence"][0]["quote"])
    reviewed = wb_client.patch(base + f"/lessons/{lesson['lesson_id']}/signals/{item['signal_id']}/review", json={
        "request_id": rid(), "expected_revision": view["revision"], "generation_id": view["generation_id"],
        "expected_statement_digest": item["statement_digest"], "expected_evidence_digest": item["evidence_digest"],
        "state": "rejected"})
    assert reviewed.status_code == 200, reviewed.text
    assert len(detector) == 2
    fresh = material_catalog.find_material(sid, record["material_id"])[0]
    assert fresh["material_id"] == record["material_id"] and fresh["revision"] != record["revision"]
    assert item["evidence"][0]["quote"] not in publication.material_text(sid, fresh)[0]
    historical = source_anchors.resolve_anchor(sid, old_anchor)
    assert historical["status"] == "stale"
    assert historical["lesson_sources"][0]["quote"] == item["evidence"][0]["quote"]
    assert not historical["lesson_sources"][0]["current"]


def test_selected_lesson_only_feeds_both_indexes_and_resolves_audio_identity(
    wb_subject, detector, embeddings, monkeypatch,
):
    sid = wb_subject.subject_id
    lesson_a, _rows = grouped(wb_subject, ["老师：条件概率 A_UNIQUE 是重点。"])
    start(sid, lesson_a["lesson_id"])
    row_b = register(wb_subject, text="老师：史料比较 B_EXCLUDED 是重点。", title="另堂录音")[0]
    lesson_b = create(sid, "另一课", members=[{"lecture_id": row_b["lecture_id"]}])["lesson"]
    start(sid, lesson_b["lesson_id"])
    pa = publication.get_publication(sid, lesson_a["lesson_id"])["active_publication"]
    pb = publication.get_publication(sid, lesson_b["lesson_id"])["active_publication"]
    assert not embeddings.calls
    view = lesson_signals.get_signals(sid, lesson_a["lesson_id"])
    item = view["items"][0]
    lesson_signals.review_signal(sid, lesson_a["lesson_id"], item["signal_id"], request_id=rid(),
        expected_revision=view["revision"], state="confirmed", generation_id=view["generation_id"],
        expected_statement_digest=item["statement_digest"], expected_evidence_digest=item["evidence_digest"])
    model_windows = []
    async def extract(window, **kwargs):
        model_windows.extend(block["text"] for block in window["blocks"])
        supported = [block for block in window["blocks"] if "条件概率" in block["text"]]
        return {"concepts": [{"name": "条件概率", "aliases": [], "block_id": block["id"], "quote": "条件概率"}
                             for block in supported[:1]], "questions": [], "relations": [], "exam_signals": []}
    monkeypatch.setattr(study_extract, "_request_window", extract)
    result = build(sid, [pa["material_id"]])
    assert result["job"]["status"] == "completed", result
    assert all(child["status"] == "completed" for child in result["children"].values()), json.dumps(result["children"], ensure_ascii=False)
    assert model_windows and all("B_EXCLUDED" not in text for text in model_windows)
    kb = uploads.kb_paths(sid, uploads.LECTURE_NOTES_KB, create=False)[0]
    manifest = material_text.read_index_source(kb, subject_id=sid, kb_name=uploads.LECTURE_NOTES_KB)
    included = [r for r in manifest["files"].values() if not r.get("excluded")]
    assert {r["material_id"] for r in included} == {pa["material_id"]}
    b_record = material_catalog.find_material(sid, pb["material_id"])[0]
    assert manifest["files"][b_record["filename"]]["excluded"]
    index = study_index.read_index(sid)
    assert {r["material_id"] for r in index["source_set"]} == {pa["material_id"]}
    assert index["exam_signals"] and all(r["signal_kind"] == "emphasis" for r in index["exam_signals"])
    assert all(r["review_state"] == "confirmed" for r in index["exam_signals"])
    from deeptutor.subjects.learning import concepts as canonical_concepts
    canonical = canonical_concepts.read_concepts(sid)
    assert any(c["display_name"] == "条件概率" and c["validity"] == "current"
               for c in canonical["concepts"]), canonical
    anchor = index["exam_signals"][0]["source_refs"][0]
    resolved = source_anchors.resolve_anchor(sid, anchor)
    assert resolved["status"] == "current" and len(resolved["lesson_sources"]) == 1
    evidence = resolved["lesson_sources"][0]
    assert evidence["lesson_id"] == lesson_a["lesson_id"] and evidence["time_range"] is None
    assert not evidence["audio_available"] and evidence["snapshot_available"]
    assert "lecture=" in evidence["url"] and "lesson=" in evidence["url"]
    record = material_catalog.find_material(sid, pa["material_id"])[0]
    assert index_publications.current_entry(sid, record)
    command(sid, lesson_a["lesson_id"], lessons.dissolve_lesson)
    assert index_publications.current_entry(sid, record) is None
    assert source_anchors.refresh_anchor(sid, anchor)["validity"] == "stale"


def test_partial_publication_still_requires_independent_index_ack(wb_subject, detector, embeddings, monkeypatch):
    sid = wb_subject.subject_id
    lesson, _ = grouped(wb_subject, ["老师：第一段重点。", "老师：第二段重点。"])
    result = start(sid, lesson["lesson_id"], budget=_budget(1))
    view = publication.get_publication(sid, lesson["lesson_id"])
    publication.publish_generation(sid, lesson["lesson_id"], result["generation_id"], request_id=rid(),
        expected_revision=view["revision"], expected_review_set_digest=view["review_set_digest"],
        accept_partial=True, expected_active_publication_id=None, confirm_replace_active=True)
    active = publication.get_publication(sid, lesson["lesson_id"])["active_publication"]
    mid = active["material_id"]
    choices = lecture_projection.choices(sid)
    assert next(c for c in choices if c.get("build_material_id") == mid)["requires_partial_ack"]
    before = len(workbench_jobs.list_job_records(sid))
    with pytest.raises(WorkbenchError):
        manual_index_build.create_build(sid, request_id=rid(),
            expected_catalog_revision=material_catalog.effective_materials(sid)[1],
            material_ids=[mid], index_types=["retrieval"], background_tasks=BackgroundTasks())
    assert len(workbench_jobs.list_job_records(sid)) == before
    with pytest.raises(WorkbenchError):
        study_index.create_build_job(sid, material_ids=[mid], expected_revision=study_index.get_status(sid)["revision"],
            request_id=rid(), background_tasks=BackgroundTasks())
    async def extract(window, **kwargs):
        return {"concepts": [], "questions": [], "relations": [], "exam_signals": []}
    monkeypatch.setattr(study_extract, "_request_window", extract)
    tasks = BackgroundTasks()
    made = manual_index_build.create_build(sid, request_id=rid(),
        expected_catalog_revision=material_catalog.effective_materials(sid)[1], material_ids=[mid],
        index_types=["retrieval", "study"], allow_partial_material_ids=[mid], background_tasks=tasks)
    job = workbench_jobs.read_job(sid, made["build_id"])
    assert job["metadata"]["allow_partial_material_ids"] == [mid]
    asyncio.run(tasks())
    final = manual_index_build.read_build(sid, made["build_id"])
    assert all(j["status"] == "completed" for j in final["children"].values()), json.dumps(final, ensure_ascii=False)
    assert final["coverage"]["retrieval"]["partial"] == final["coverage"]["study"]["partial"] == 1


def test_partial_index_consent_survives_preparing_another_document(
    wb_client, wb_subject, no_worker, detector, monkeypatch,
):
    from tests.subject_workbench.test_source_preparation import _upload, _pdf_bytes

    sid = wb_subject.subject_id
    lesson, _ = grouped(wb_subject, ["老师：第一段重点。", "老师：第二段重点。"])
    result = start(sid, lesson["lesson_id"], budget=_budget(1))
    view = publication.get_publication(sid, lesson["lesson_id"])
    publication.publish_generation(sid, lesson["lesson_id"], result["generation_id"], request_id=rid(),
        expected_revision=view["revision"], expected_review_set_digest=view["review_set_digest"],
        accept_partial=True, expected_active_publication_id=None, confirm_replace_active=True)
    mid = publication.get_publication(sid, lesson["lesson_id"])["active_publication"]["material_id"]
    pdf = _upload(wb_client, wb_subject, "other.pdf", _pdf_bytes(), "application/pdf", "textbook")
    async def extract(window, **kwargs):
        return {"concepts": [], "questions": [], "relations": [], "exam_signals": []}
    monkeypatch.setattr(study_extract, "_request_window", extract)
    created = study_index.create_build_job(sid, material_ids=[mid, pdf["material_id"]],
        expected_revision=study_index.get_status(sid)["revision"], request_id=rid(),
        background_tasks=None, allow_partial_material_ids=[mid])
    jid = created["job"]["job_id"]
    assert workbench_jobs.read_job(sid, jid)["metadata"]["preparation_parent"]
    asyncio.run(study_index.run_study_job(sid, jid))
    parent = workbench_jobs.read_job(sid, jid)
    assert parent["status"] == "completed", parent
    child = workbench_jobs.read_job(sid, parent["metadata"]["child_job_id"])
    assert child["status"] == "completed", child
    assert child["metadata"]["allow_partial_material_ids"] == [mid]
    assert {r["material_id"] for r in study_index.read_index(sid)["source_set"]} == {mid, pdf["material_id"]}


def test_lesson_emphasis_http_auth_scope_and_strict_requests(wb_client, wb_subject, wb_subject_b, detector, monkeypatch):
    sid = wb_subject.subject_id
    lesson, _ = grouped(wb_subject, ["老师：历史文献的年代是重点。"])
    lid = lesson["lesson_id"]
    base = f"/api/v1/subjects/{sid}"
    other = f"/api/v1/subjects/{wb_subject_b.subject_id}"
    body = {"request_id": rid(), "expected_revision": lesson["revision"]}
    assert wb_client.post(base + f"/lessons/{lid}/emphasis-jobs", json={**body, "auto_index": True}).status_code == 422
    assert wb_client.post(other + f"/lessons/{lid}/emphasis-jobs", json=body).status_code == 404
    result = wb_client.post(base + f"/lessons/{lid}/emphasis-jobs", json=body)
    assert result.status_code == 202
    jid = result.json()["job"]["job_id"]
    assert wb_client.get(other + f"/lesson-emphasis-jobs/{jid}").status_code == 404
    assert wb_client.get(other + f"/lessons/{lid}/signals").status_code == 404
    assert wb_client.get(other + f"/lessons/{lid}/signal-publication").status_code == 404
    sent = len(detector)
    monkeypatch.setattr("deeptutor.api.routers.auth.AUTH_ENABLED", True)
    for path in (f"/lesson-emphasis-jobs/{jid}", f"/lessons/{lid}/signals", f"/lessons/{lid}/signal-publication"):
        assert wb_client.get(base + path).status_code == 401
    assert wb_client.post(base + f"/lessons/{lid}/emphasis-jobs", json={**body, "request_id": rid()}).status_code == 401
    assert len(detector) == sent
