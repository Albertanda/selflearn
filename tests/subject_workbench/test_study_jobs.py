"""SUB-R3-03: durable study_index publication, coverage and recovery."""

from __future__ import annotations

import asyncio
from pathlib import Path
import uuid

import pytest

from deeptutor.subjects import (
    knowledge_points,
    material_catalog,
    study_extract,
    study_index,
    uploads,
    workbench_jobs,
)


def _release(subject, kb_name: str = "textbook-kb") -> None:
    uploads.reset_registry_for_tests()
    try:
        uploads.clear_reservation(Path(subject.knowledge_bases) / kb_name)
    except Exception:
        pass


def _upload(client, subject, filename: str, text: str, kind: str = "textbook"):
    revision = client.get(f"/api/v1/subjects/{subject.subject_id}").json()["revision"]
    response = client.post(
        f"/api/v1/subjects/{subject.subject_id}/materials/upload",
        files=[("files", (filename, text.encode("utf-8"), "text/plain"))],
        data={"kind": kind, "request_id": str(uuid.uuid4()), "expected_revision": revision},
    )
    assert response.status_code == 202, response.text
    _release(subject)
    rows = client.get(
        f"/api/v1/subjects/{subject.subject_id}/materials?limit=100"
    ).json()["items"]
    return next(item for item in rows if item["filename"] == filename)


def _fake_model(monkeypatch):
    monkeypatch.setattr(
        "deeptutor.subjects.lecture_cleaning.model_identity",
        lambda: {"model": "study-fixture", "fingerprint": "f" * 24, "provider": "local", "context_window": 65536, "output_limit": 4096},
    )


def _fake_window_factory(question_relations: bool = False):
    async def _fake(window, *, max_tokens, subject_id):
        concepts = []
        questions = []
        signals = []
        for block in window["blocks"]:
            text = str(block["text"])
            if "知识点：" in text:
                name = text.split("知识点：", 1)[1].strip()
                concepts.append(
                    {"name": name, "quote": text, "block_id": block["id"], "aliases": []}
                )
            if "例" in text and text.startswith("例"):
                number = text.split(" ", 1)[0]
                questions.append(
                    {
                        "number": number,
                        "text": text,
                        "source_refs": [{"block_id": block["id"], "quote": text}],
                        "concept_names": [c["name"] for c in concepts],
                        "question_type": "计算题",
                        "source_answer": None,
                        "source_analysis": None,
                        "extraction_status": "incomplete" if "答案缺失" in text else "complete",
                    }
                )
            if "必考" in text:
                signals.append(
                    {
                        "claim": "required",
                        "quote": text,
                        "block_id": block["id"],
                        "term": "2026秋",
                        "exam_year": None,
                        "concept_names": [c["name"] for c in concepts],
                    }
                )
            if "不考" in text:
                signals.append(
                    {
                        "claim": "excluded",
                        "quote": text,
                        "block_id": block["id"],
                        "term": "2026秋",
                        "exam_year": None,
                        "concept_names": [c["name"] for c in concepts],
                    }
                )
        relations = []
        if question_relations and len(questions) >= 2:
            relations.append({"from_question": 0, "to_question": 1, "predicate": "similar_to"})
        return {
            "concepts": concepts,
            "questions": questions,
            "relations": relations,
            "exam_signals": signals,
        }

    return _fake


def _run_build(subject, material_ids, monkeypatch, fake_window=None):
    _fake_model(monkeypatch)
    if fake_window is not None:
        monkeypatch.setattr(study_extract, "_request_window", fake_window)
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


def test_build_reuses_existing_knowledge_point_ids_and_keeps_two_example_ones(
    wb_client, wb_subject, no_worker, monkeypatch
):
    first = _upload(wb_client, wb_subject, "ch1.txt", "知识点：条件概率\n\n例1 设P(B)>0，写出定义。")
    second = _upload(wb_client, wb_subject, "ch2.txt", "知识点：条件概率\n\n例1 设X为骰子点数，求期望。")
    existing = knowledge_points.add_point(wb_subject.subject_id, name="条件概率")
    job_id, job = _run_build(
        wb_subject, [first["material_id"], second["material_id"]], monkeypatch, _fake_window_factory()
    )
    assert job["status"] == "completed", job
    index = study_index.read_index(wb_subject.subject_id)
    assert index is not None
    assert len(index["questions"]) == 2
    assert len({row["question_id"] for row in index["questions"]}) == 2
    assert index["concepts"][0]["concept_id"] == existing["id"]
    assert index["coverage"]["summary"]["state"] == "complete"
    assert workbench_jobs.read_job(wb_subject.subject_id, job_id)["coverage"]["state"] == "complete"


def test_all_windows_failing_keeps_previous_published_index(
    wb_client, wb_subject, no_worker, monkeypatch
):
    row = _upload(wb_client, wb_subject, "stable.txt", "知识点：稳定知识点\n\n例1 原题。")
    first_job, first = _run_build(
        wb_subject, [row["material_id"]], monkeypatch, _fake_window_factory()
    )
    assert first["status"] == "completed", first
    old = study_index.read_index(wb_subject.subject_id)
    assert old is not None
    other = _upload(wb_client, wb_subject, "other.txt", "知识点：另一个\n\n例1 另一道题。")

    async def fail(window, *, max_tokens, subject_id):
        raise RuntimeError("injected provider outage")

    second_job, second = _run_build(
        wb_subject, [other["material_id"]], monkeypatch, fail
    )
    assert second["status"] == "failed"
    current = study_index.read_index(wb_subject.subject_id)
    assert current is not None
    assert current["revision"] == old["revision"]
    assert current["questions"] == old["questions"]


def test_unsupported_material_is_visible_as_partial_coverage(
    wb_client, wb_subject, no_worker, monkeypatch
):
    row = _upload(wb_client, wb_subject, "good.txt", "知识点：可解析\n\n例1 可解析原题。")
    revision = wb_client.get(f"/api/v1/subjects/{wb_subject.subject_id}").json()["revision"]
    scan = wb_client.post(
        f"/api/v1/subjects/{wb_subject.subject_id}/materials/upload",
        files=[("files", ("scan.pdf", b"%PDF-1.4 no parse cache", "application/pdf"))],
        data={"kind": "textbook", "request_id": str(uuid.uuid4()), "expected_revision": revision},
    )
    assert scan.status_code == 202, scan.text
    materials = wb_client.get(
        f"/api/v1/subjects/{wb_subject.subject_id}/materials?limit=100"
    ).json()["items"]
    scan_row = next(item for item in materials if item["filename"] == "scan.pdf")
    _job, job = _run_build(
        wb_subject, [row["material_id"], scan_row["material_id"]], monkeypatch, _fake_window_factory()
    )
    assert job["status"] == "completed", job
    assert job["coverage"]["state"] == "partial"
    index = study_index.read_index(wb_subject.subject_id)
    assert index is not None
    coverage = {row["material_id"]: row for row in index["coverage"]["materials"]}
    assert coverage[scan_row["material_id"]]["state"] == "unsupported"
    assert coverage[row["material_id"]]["state"] == "complete"


def test_manual_relation_review_survives_identical_rebuild(
    wb_client, wb_subject, no_worker, monkeypatch
):
    row = _upload(
        wb_client,
        wb_subject,
        "two.txt",
        "知识点：条件概率\n\n例1 求P(A|B)。\n\n例2 求P(B|A)。",
    )
    _job, first = _run_build(
        wb_subject,
        [row["material_id"]],
        monkeypatch,
        _fake_window_factory(question_relations=True),
    )
    assert first["status"] == "completed", first
    index = study_index.read_index(wb_subject.subject_id)
    relation = next(item for item in index["relations"] if item["predicate"] == "similar_to")
    reviewed = study_index.review_relation(
        wb_subject.subject_id,
        relation["relation_id"],
        review_state="confirmed",
        expected_revision=index["revision"],
        request_id=str(uuid.uuid4()),
    )
    assert reviewed["review_state"] == "confirmed"
    question_ids = {row["question_id"] for row in index["questions"]}

    _job2, second = _run_build(
        wb_subject,
        [row["material_id"]],
        monkeypatch,
        _fake_window_factory(question_relations=True),
    )
    assert second["status"] == "completed", second
    rebuilt = study_index.read_index(wb_subject.subject_id)
    assert {row["question_id"] for row in rebuilt["questions"]} == question_ids
    kept = next(item for item in rebuilt["relations"] if item["relation_id"] == relation["relation_id"])
    assert kept["review_state"] == "confirmed"


def test_startup_recovery_marks_abandoned_study_job_interrupted(
    wb_client, wb_subject, no_worker, monkeypatch
):
    _fake_model(monkeypatch)
    row = _upload(wb_client, wb_subject, "queued.txt", "知识点：排队\n\n例1 题。")
    result = study_index.create_build_job(
        wb_subject.subject_id,
        material_ids=[row["material_id"]],
        expected_revision=str(study_index.get_status(wb_subject.subject_id)["revision"]),
        request_id=str(uuid.uuid4()),
        background_tasks=None,
    )
    job_id = result["job"]["job_id"]
    # Simulate a worker birth that is no longer alive.
    workbench_jobs.update_job(
        wb_subject.subject_id,
        job_id,
        mutate=lambda record: {**record, "worker": {"pid": 999999, "start_ticks": 0, "boot_id": "gone"}},
    )
    recovered = workbench_jobs.recover_interrupted_jobs(wb_subject.subject_id)
    assert job_id in recovered
    assert workbench_jobs.read_job(wb_subject.subject_id, job_id)["status"] == "interrupted"


def test_classroom_import_waits_for_retrieval_then_runs_study_job(
    wb_client, wb_subject, no_worker, monkeypatch
):
    from tests.subject_workbench.test_lecture_imports import (
        ToggleEmbedding,
        _make_lecture,
        _patch_embedding,
        _preview,
    )

    fake_embedding = ToggleEmbedding()
    _patch_embedding(monkeypatch, fake_embedding)
    _fake_model(monkeypatch)
    monkeypatch.setattr(study_extract, "_request_window", _fake_window_factory())
    lecture = _make_lecture(wb_client, wb_subject)
    preview, _decisions, _selected = _preview(wb_client, wb_subject, lecture)
    detail = wb_client.get(
        f"/api/v1/subjects/{wb_subject.subject_id}/lectures/{lecture['lecture_id']}"
    ).json()
    response = wb_client.post(
        f"/api/v1/subjects/{wb_subject.subject_id}/lectures/{lecture['lecture_id']}/imports",
        json={
            "request_id": str(uuid.uuid4()),
            "expected_revision": detail["lecture"]["revision"],
            "raw_revision": detail["lecture"]["raw_revision"],
            "clean_revision": preview["clean_revision"],
            "confirm_teaching_content": True,
            "study_index": {"enabled": True, "association_material_ids": []},
        },
    )
    assert response.status_code == 202, response.text
    payload = response.json()
    assert payload['study_job'] is None
    assert not workbench_jobs.list_job_records(wb_subject.subject_id, kind='study_index')
    from deeptutor.subjects import workbench_indexing
    from tests.subject_workbench.test_sd06_review import _build
    asyncio.run(workbench_indexing.run_index_job(wb_subject.subject_id, payload['retrieval_job']['job_id']))
    built = _build(wb_subject.subject_id, [payload['material']['material_id']], types=['retrieval','study'])
    assert built['job']['status'] == 'completed', built
    assert built['coverage']['study']['complete'] == 1
    assert study_index.read_index(wb_subject.subject_id)['source_set'][0]['material_id'] == payload['material']['material_id']


def test_classroom_retrieval_failure_blocks_study_without_running_it(
    wb_client, wb_subject, no_worker, monkeypatch
):
    from tests.subject_workbench.test_lecture_imports import (
        ToggleEmbedding,
        _make_lecture,
        _patch_embedding,
        _preview,
    )

    fake_embedding = ToggleEmbedding()
    fake_embedding.fail = True
    _patch_embedding(monkeypatch, fake_embedding)
    _fake_model(monkeypatch)
    monkeypatch.setattr(study_extract, "_request_window", _fake_window_factory())
    lecture = _make_lecture(wb_client, wb_subject)
    preview, _decisions, _selected = _preview(wb_client, wb_subject, lecture)
    detail = wb_client.get(
        f"/api/v1/subjects/{wb_subject.subject_id}/lectures/{lecture['lecture_id']}"
    ).json()
    response = wb_client.post(
        f"/api/v1/subjects/{wb_subject.subject_id}/lectures/{lecture['lecture_id']}/imports",
        json={
            "request_id": str(uuid.uuid4()),
            "expected_revision": detail["lecture"]["revision"],
            "raw_revision": detail["lecture"]["raw_revision"],
            "clean_revision": preview["clean_revision"],
            "confirm_teaching_content": True,
            "study_index": {"enabled": True, "association_material_ids": []},
        },
    )
    assert response.status_code == 202, response.text
    payload = response.json()
    assert payload['study_job'] is None
    from deeptutor.subjects import workbench_indexing
    asyncio.run(workbench_indexing.run_index_job(wb_subject.subject_id, payload['retrieval_job']['job_id']))
    from tests.subject_workbench.test_sd06_review import _build
    built = _build(wb_subject.subject_id, [payload['material']['material_id']], types=['retrieval','study'])
    assert built['coverage']['retrieval']['failed'] == 1
    assert built['coverage']['study']['complete'] == 1


def test_upload_does_not_start_a_study_build(wb_client, wb_subject, no_worker):
    _upload(wb_client, wb_subject, "idle.txt", "知识点：空闲\n\n例1 题。")
    assert workbench_jobs.list_job_records(wb_subject.subject_id, kind="study_index") == []
    assert study_index.read_index(wb_subject.subject_id) is None


def test_failed_study_job_retries_without_recleaning_or_uploading(
    wb_client, wb_subject, no_worker, monkeypatch
):
    row = _upload(wb_client, wb_subject, "retry.txt", "知识点：条件概率\n\n例1 求P(A|B)。")
    job_id, failed = _run_build(
        wb_subject,
        [row["material_id"]],
        monkeypatch,
        lambda: (_ for _ in ()).throw(RuntimeError("provider down")),
    )
    assert failed["status"] == "failed"
    manifest_before = Path(wb_subject.materials, "textbook", "retry.txt").read_bytes()
    _fake_model(monkeypatch)
    monkeypatch.setattr(study_extract, "_request_window", _fake_window_factory())
    result = study_index.retry_build_job(
        wb_subject.subject_id,
        job_id,
        expected_revision=failed["revision"],
        request_id=str(uuid.uuid4()),
        background_tasks=None,
    )
    retried_id = result["job"]["job_id"]
    assert result["job"]["attempt"] == 2
    asyncio.run(study_index.run_study_job(wb_subject.subject_id, retried_id))
    final = workbench_jobs.read_job(wb_subject.subject_id, retried_id)
    assert final["status"] == "completed", final
    assert study_index.read_index(wb_subject.subject_id) is not None
    assert Path(wb_subject.materials, "textbook", "retry.txt").read_bytes() == manifest_before
    # No second raw material or upload was created by retrying extraction.
    assert len([row for row in material_catalog.effective_materials(wb_subject.subject_id)[0] if row["filename"] == "retry.txt"]) == 1


def test_running_study_job_cancels_after_the_current_model_call_ends(
    wb_client, wb_subject, no_worker, monkeypatch
):
    row = _upload(wb_client, wb_subject, "cancel.txt", "知识点：取消\n\n例1 题。")
    _fake_model(monkeypatch)
    valid = _fake_window_factory()

    async def slow(window, *, max_tokens, subject_id):
        await asyncio.sleep(0.2)
        return await valid(window, max_tokens=max_tokens, subject_id=subject_id)

    monkeypatch.setattr(study_extract, "_request_window", slow)
    result = study_index.create_build_job(
        wb_subject.subject_id,
        material_ids=[row["material_id"]],
        expected_revision=str(study_index.get_status(wb_subject.subject_id)["revision"]),
        request_id=str(uuid.uuid4()),
        background_tasks=None,
    )
    job_id = result["job"]["job_id"]

    async def run_and_cancel():
        task = asyncio.create_task(study_index.run_study_job(wb_subject.subject_id, job_id))
        await asyncio.sleep(0.05)
        study_index.cancel_event_for_tests(wb_subject.subject_id, job_id).set()
        await task

    asyncio.run(run_and_cancel())
    final = workbench_jobs.read_job(wb_subject.subject_id, job_id)
    assert final["status"] == "cancelled"
    assert study_index.read_index(wb_subject.subject_id) is None


def test_source_change_during_extraction_prevents_publication(
    wb_client, wb_subject, no_worker, monkeypatch
):
    row = _upload(wb_client, wb_subject, "moving.txt", "知识点：变化\n\n例1 题。")
    _fake_model(monkeypatch)

    async def mutate_then_validate(window, *, max_tokens, subject_id):
        catalog = material_catalog.read_catalog(wb_subject.subject_id)
        target = next(item for item in catalog["materials"] if item["material_id"] == row["material_id"])
        target["revision"] = "matrev_moved_during_build"
        material_catalog.json_store.atomic_write_object(
            material_catalog.catalog_path(wb_subject.subject_id), catalog
        )
        return await _fake_window_factory()(window, max_tokens=max_tokens, subject_id=subject_id)

    monkeypatch.setattr(study_extract, "_request_window", mutate_then_validate)
    _job, job = _run_build(wb_subject, [row["material_id"]], monkeypatch)
    assert job["status"] == "failed"
    assert job["error"]["code"] == "workbench_source_changed"
    assert study_index.read_index(wb_subject.subject_id) is None


def test_study_failure_mapping_distinguishes_truncation_from_outage():
    from deeptutor.services.llm.exceptions import LLMReasoningBudgetExhausted

    code, message = study_index._safe_failure(LLMReasoningBudgetExhausted("fixture exhausted"))
    assert code == "workbench_output_truncated"
    assert "预算" in message
    code2, _ = study_index._safe_failure(RuntimeError("network down"))
    # An unclassified exception is not silently renamed a provider outage.
    assert code2 == "workbench_internal_error"


def test_successful_build_replay_returns_receipt_even_after_source_removal(
    wb_client, wb_subject, no_worker, monkeypatch
):
    _fake_model(monkeypatch)
    monkeypatch.setattr(study_extract, "_request_window", _fake_window_factory())
    row = _upload(wb_client, wb_subject, "replay.txt", "知识点：重放\n\n例1 题。")
    request_id = str(uuid.uuid4())
    first = study_index.create_build_job(
        wb_subject.subject_id,
        material_ids=[row["material_id"]],
        expected_revision="none",
        request_id=request_id,
        background_tasks=None,
    )
    asyncio.run(study_index.run_study_job(wb_subject.subject_id, first["job"]["job_id"]))
    material_catalog.mark_replaced_and_deleted(
        wb_subject.subject_id,
        material_id=row["material_id"],
        expected_material_revision=row["revision"],
        request_id=str(uuid.uuid4()),
    )
    replay = study_index.create_build_job(
        wb_subject.subject_id,
        material_ids=[row["material_id"]],
        expected_revision="none",
        request_id=request_id,
        background_tasks=None,
    )
    assert replay["duplicate"] is True
    assert replay["job"]["job_id"] == first["job"]["job_id"]


def test_startup_scan_resumes_study_job_whose_retrieval_completed(
    wb_client, wb_subject, no_worker
):
    parent_request = str(uuid.uuid4())
    parent = workbench_jobs.create_job(
        wb_subject.subject_id,
        kind="retrieval_index",
        kb_name="",
        source_revision="cat_1",
        source_set=[],
        task_id="",
        materials_dir="",
        expected_source_fingerprint="fp",
        request_id=parent_request,
        request_digest="d" * 64,
    )["job"]
    workbench_jobs.complete_job(
        wb_subject.subject_id, parent["job_id"], status="completed", phase="completed"
    )
    study = workbench_jobs.create_job(
        wb_subject.subject_id,
        kind="study_index",
        kb_name="",
        source_revision="cat_1",
        source_set=[],
        task_id="",
        materials_dir="",
        expected_source_fingerprint="plan",
        request_id=str(uuid.uuid4()),
        request_digest="e" * 64,
        metadata={"dependency_job_id": parent["job_id"], "window_count": 0},
        exclusive_key="llm_derived",
    )["job"]
    resumed = study_index.resumable_dependencies()
    assert (wb_subject.subject_id, study["job_id"]) in resumed
    # Recovery must not mark a durable, already-satisfied dependency as lost.
    workbench_jobs.recover_interrupted_jobs(wb_subject.subject_id)
    current = workbench_jobs.read_job(wb_subject.subject_id, study["job_id"])
    assert current["status"] == "queued"
    assert current["metadata"]["dependency_satisfied"] is True


def test_shutdown_waits_for_the_model_call_and_marks_the_job_interrupted(
    wb_client, wb_subject, no_worker, monkeypatch
):
    row = _upload(wb_client, wb_subject, "shutdown.txt", "知识点：关闭\n\n例1 题。")
    _fake_model(monkeypatch)
    valid = _fake_window_factory()

    async def slow(window, *, max_tokens, subject_id):
        await asyncio.sleep(0.2)
        return await valid(window, max_tokens=max_tokens, subject_id=subject_id)

    monkeypatch.setattr(study_extract, "_request_window", slow)
    result = study_index.create_build_job(
        wb_subject.subject_id,
        material_ids=[row["material_id"]],
        expected_revision=str(study_index.get_status(wb_subject.subject_id)["revision"]),
        request_id=str(uuid.uuid4()),
        background_tasks=None,
    )
    job_id = result["job"]["job_id"]

    async def run_and_stop():
        task = asyncio.create_task(study_index.run_study_job(wb_subject.subject_id, job_id))
        await asyncio.sleep(0.05)
        stopped = await study_index.shutdown_study_workers()
        await asyncio.gather(task, return_exceptions=True)
        return stopped

    assert asyncio.run(run_and_stop()) >= 1
    final = workbench_jobs.read_job(wb_subject.subject_id, job_id)
    assert final["status"] == "interrupted"


def test_old_import_without_study_option_stays_retrieval_only(
    wb_client, wb_subject, no_worker
):
    from tests.subject_workbench.test_lecture_imports import _make_lecture, _preview

    lecture = _make_lecture(wb_client, wb_subject)
    preview, _decisions, _selected = _preview(wb_client, wb_subject, lecture)
    detail = wb_client.get(
        f"/api/v1/subjects/{wb_subject.subject_id}/lectures/{lecture['lecture_id']}"
    ).json()
    response = wb_client.post(
        f"/api/v1/subjects/{wb_subject.subject_id}/lectures/{lecture['lecture_id']}/imports",
        json={
            "request_id": str(uuid.uuid4()),
            "expected_revision": detail["lecture"]["revision"],
            "raw_revision": detail["lecture"]["raw_revision"],
            "clean_revision": preview["clean_revision"],
            "confirm_teaching_content": True,
        },
    )
    assert response.status_code == 202, response.text
    payload = response.json()
    assert payload["study_job"] is None
    assert workbench_jobs.list_job_records(wb_subject.subject_id, kind="study_index") == []
    assert study_index.read_index(wb_subject.subject_id) is None
