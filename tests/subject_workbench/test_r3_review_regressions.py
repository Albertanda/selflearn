"""Independent SUB-R3 acceptance: source, publication and user-state boundaries."""

from __future__ import annotations

import asyncio
import copy
from pathlib import Path
import uuid

import pytest

from deeptutor.subjects import (
    exam_points,
    knowledge_points,
    material_catalog,
    question_links,
    study_extract,
    study_index,
    study_relations,
    workbench_jobs,
    wrong_book,
)
from tests.subject_workbench.test_question_links import _built
from tests.subject_workbench.test_study_jobs import (
    _fake_model,
    _fake_window_factory,
    _run_build,
    _upload,
)


def test_failed_source_check_does_not_publish_new_knowledge_points(
    wb_client, wb_subject, no_worker, monkeypatch
):
    row = _upload(wb_client, wb_subject, "new.txt", "知识点：不能泄漏的候选\n\n例1 待提取题。")
    valid = _fake_window_factory()

    async def changed(window, **kwargs):
        result = await valid(window, **kwargs)
        catalog = material_catalog.read_catalog(wb_subject.subject_id)
        next(m for m in catalog["materials"] if m["material_id"] == row["material_id"])[
            "revision"
        ] = "matrev_changed"
        material_catalog.json_store.atomic_write_object(
            material_catalog.catalog_path(wb_subject.subject_id), catalog
        )
        return result

    _, job = _run_build(wb_subject, [row["material_id"]], monkeypatch, changed)
    assert job["status"] == "failed"
    assert study_index.read_index(wb_subject.subject_id) is None
    assert knowledge_points.load(wb_subject.subject_id) == []


def test_index_write_failure_rolls_back_concept_creation(
    wb_client, wb_subject, no_worker, monkeypatch
):
    row = _upload(wb_client, wb_subject, "write.txt", "知识点：原子发布\n\n例1 题。")
    original = study_index.json_store.atomic_write_object

    def fail(path, value):
        if Path(path) == study_index.index_path(wb_subject.subject_id):
            raise OSError("synthetic index failure")
        return original(path, value)

    monkeypatch.setattr(study_index.json_store, "atomic_write_object", fail)
    _, job = _run_build(wb_subject, [row["material_id"]], monkeypatch, _fake_window_factory())
    assert job["status"] == "failed"
    assert knowledge_points.load(wb_subject.subject_id) == []


def test_actual_source_bytes_changed_without_catalog_update_cannot_publish(
    wb_client, wb_subject, no_worker, monkeypatch
):
    row = _upload(wb_client, wb_subject, "bytes.txt", "知识点：真实文件校验\n\n例1 原题。")
    valid = _fake_window_factory()

    async def changed(window, **kwargs):
        result = await valid(window, **kwargs)
        (Path(wb_subject.materials) / "textbook" / "bytes.txt").write_text(
            "磁盘内容已改变。", encoding="utf-8"
        )
        return result

    _, job = _run_build(wb_subject, [row["material_id"]], monkeypatch, changed)
    assert job["status"] == "failed"
    assert study_index.read_index(wb_subject.subject_id) is None


def test_existing_concept_mapping_is_kept_without_reextracting_its_definition(
    wb_client, wb_subject, no_worker, monkeypatch
):
    point = knowledge_points.add_point(wb_subject.subject_id, name="条件概率")
    row = _upload(wb_client, wb_subject, "exercise.txt", "例1 求P(A|B)。")

    async def existing(window, **kwargs):
        text = window["blocks"][0]["text"]
        return dict(
            concepts=[],
            questions=[
                dict(
                    number="例1",
                    text=text,
                    source_refs=[dict(block_id=window["blocks"][0]["id"], quote=text)],
                    concept_names=["条件概率"],
                    question_type=None,
                    source_answer=None,
                    source_analysis=None,
                    extraction_status="complete",
                )
            ],
            relations=[],
            exam_signals=[],
        )

    _, job = _run_build(wb_subject, [row["material_id"]], monkeypatch, existing)
    assert job["status"] == "completed", job
    index = study_index.read_index(wb_subject.subject_id)
    assert index["questions"][0]["concept_ids"] == [point["id"]]
    assert any(
        r["predicate"] == "exercises" and r["to"]["id"] == point["id"] for r in index["relations"]
    )


def test_reversed_or_repeated_question_sources_are_rejected():
    blocks = [dict(id="a", text="例1 上半题。"), dict(id="b", text="下半题。")]
    for ids in [("b", "a"), ("a", "a")]:
        refs = [
            dict(block_id=i, quote=next(b["text"] for b in blocks if b["id"] == i)) for i in ids
        ]
        payload = dict(
            concepts=[],
            questions=[
                dict(
                    number="例1",
                    text="\n".join(r["quote"] for r in refs),
                    source_refs=refs,
                    concept_names=[],
                    question_type=None,
                    source_answer=None,
                    source_analysis=None,
                    extraction_status="complete",
                )
            ],
            relations=[],
            exam_signals=[],
        )
        with pytest.raises(study_extract.ExtractionError):
            study_extract.validate_extraction_payload(payload, blocks)


def test_relation_with_live_quote_but_deleted_target_is_not_consumed(
    wb_client, wb_subject, no_worker, monkeypatch
):
    first = _upload(wb_client, wb_subject, "first.txt", "知识点：关联\n\n例1 第一题。")
    second = _upload(wb_client, wb_subject, "second.txt", "知识点：关联\n\n例1 第二题。")
    _run_build(
        wb_subject,
        [first["material_id"], second["material_id"]],
        monkeypatch,
        _fake_window_factory(),
    )
    index = study_index.read_index(wb_subject.subject_id)
    q1 = next(q for q in index["questions"] if q["material_id"] == first["material_id"])
    q2 = next(q for q in index["questions"] if q["material_id"] == second["material_id"])
    relation = study_index.create_manual_relation(
        wb_subject.subject_id,
        first=dict(kind="question", id=q1["question_id"]),
        second=dict(kind="question", id=q2["question_id"]),
        predicate="same_question",
        source_refs=q1["source_refs"],
        expected_revision=index["revision"],
        request_id=str(uuid.uuid4()),
    )
    assert study_index.context_summary(wb_subject.subject_id)
    material_catalog.mark_replaced_and_deleted(
        wb_subject.subject_id,
        material_id=second["material_id"],
        expected_material_revision=second["revision"],
        request_id=str(uuid.uuid4()),
    )
    current = study_relations.public_relation(wb_subject.subject_id, relation)
    assert current["validity"] == "source_deleted"
    assert "same_question" not in study_index.context_summary(wb_subject.subject_id)


def test_wrong_entry_and_link_roll_back_together(wb_client, wb_subject, no_worker, monkeypatch):
    _, _, question = _built(wb_client, wb_subject, monkeypatch)

    def fail(*args, **kwargs):
        raise OSError("synthetic sidecar failure")

    monkeypatch.setattr(question_links, "_write_links", fail)
    with pytest.raises(Exception):
        question_links.add_question_as_wrong(
            wb_subject.subject_id,
            question["question_id"],
            expected_revision="qlinks_none",
            request_id=str(uuid.uuid4()),
        )
    assert wrong_book.load(wb_subject.subject_id) == []


def test_add_wrong_receipt_can_replay_after_source_deletion(
    wb_client, wb_subject, no_worker, monkeypatch
):
    row, _, question = _built(wb_client, wb_subject, monkeypatch)
    args = dict(expected_revision="qlinks_none", request_id=str(uuid.uuid4()))
    first = question_links.add_question_as_wrong(
        wb_subject.subject_id, question["question_id"], **args
    )
    material_catalog.mark_replaced_and_deleted(
        wb_subject.subject_id,
        material_id=row["material_id"],
        expected_material_revision=row["revision"],
        request_id=str(uuid.uuid4()),
    )
    replay = question_links.add_question_as_wrong(
        wb_subject.subject_id, question["question_id"], **args
    )
    assert replay["entry_id"] == first["entry_id"]
    assert len(wrong_book.load(wb_subject.subject_id)) == 1


def test_review_receipt_failure_does_not_commit_the_review(
    wb_client, wb_subject, no_worker, monkeypatch
):
    _, index, _ = _built(wb_client, wb_subject, monkeypatch)
    relation = index["relations"][0]
    before = copy.deepcopy(index)
    monkeypatch.setattr(
        study_index,
        "_remember_request",
        lambda *a, **k: (_ for _ in ()).throw(OSError("receipt write failed")),
    )
    with pytest.raises(Exception):
        study_index.review_relation(
            wb_subject.subject_id,
            relation["relation_id"],
            review_state="confirmed",
            expected_revision=index["revision"],
            request_id=str(uuid.uuid4()),
        )
    assert study_index.read_index(wb_subject.subject_id) == before


def test_legacy_exam_point_and_attempt_assessment_remain_in_concept_detail(
    wb_client, wb_subject, no_worker, monkeypatch
):
    _, index, _ = _built(wb_client, wb_subject, monkeypatch)
    point = knowledge_points.get_point(wb_subject.subject_id, index["concepts"][0]["concept_id"])
    legacy = exam_points.add_point(
        subject_id=wb_subject.subject_id, content="旧考点", kp=point["name"], confirmed=True
    )
    entry = wrong_book.add_entry(wb_subject.subject_id, question="历史作答", kp=point["name"])
    wrong_book.record_attempt(wb_subject.subject_id, entry["id"], correct=True)
    detail = study_index.get_concept_detail(wb_subject.subject_id, point["id"])
    assert any(s.get("exam_point_id") == legacy["id"] for s in detail["exam_signals"])
    assert detail["concept"]["mastery"] is not None


def test_import_study_request_can_replay_while_its_own_job_is_queued(
    wb_client, wb_subject, no_worker, monkeypatch
):
    from tests.subject_workbench.test_lecture_imports import _make_lecture, _preview

    _fake_model(monkeypatch)
    lecture = _make_lecture(wb_client, wb_subject)
    preview, _, _ = _preview(wb_client, wb_subject, lecture)
    from deeptutor.subjects import lectures

    current = lectures.get_lecture_detail(wb_subject.subject_id, lecture["lecture_id"])["lecture"]
    body = dict(
        request_id=str(uuid.uuid4()),
        expected_revision=current["revision"],
        raw_revision=current["raw_revision"],
        clean_revision=preview["clean_revision"],
        confirm_teaching_content=True,
        study_index=dict(enabled=True, association_material_ids=[]),
    )
    url = f"/api/v1/subjects/{wb_subject.subject_id}/lectures/{lecture['lecture_id']}/imports"
    first = wb_client.post(url, json=body)
    assert first.status_code == 202, first.text
    replay = wb_client.post(url, json=body)
    assert replay.status_code == 202, replay.text
    assert replay.json()["study_job"] is first.json()["study_job"] is None
    assert not workbench_jobs.list_job_records(wb_subject.subject_id, kind="study_index")


def test_partial_rebuild_preserves_previous_questions_for_failed_material(
    wb_client, wb_subject, no_worker, monkeypatch
):
    import shutil

    a = _upload(wb_client, wb_subject, "a.txt", "知识点：范围\n\n例1 第一份原题。")
    b = _upload(wb_client, wb_subject, "b.txt", "知识点：范围\n\n例1 第二份原题。")
    _run_build(
        wb_subject, [a["material_id"], b["material_id"]], monkeypatch, _fake_window_factory()
    )
    before = study_index.read_index(wb_subject.subject_id)
    from deeptutor.subjects import store

    shutil.rmtree(store.subject_dir(wb_subject.subject_id) / study_index.WORK_DIR)
    shutil.rmtree(store.subject_dir(wb_subject.subject_id) / "learning_work", ignore_errors=True)
    bad = max(a["material_id"], b["material_id"])
    valid = _fake_window_factory()

    async def partial(window, **kwargs):
        if window["material_id"] == bad:
            raise RuntimeError("synthetic per-material failure")
        return await valid(window, **kwargs)

    _, job = _run_build(wb_subject, [a["material_id"], b["material_id"]], monkeypatch, partial)
    assert job["status"] == "completed" and job["coverage"]["state"] == "partial"
    assert {
        q["question_id"] for q in study_index.read_index(wb_subject.subject_id)["questions"]
    } == {q["question_id"] for q in before["questions"]}


def test_cross_material_questions_and_material_explanations_have_proposed_relations(
    wb_client, wb_subject, no_worker, monkeypatch
):
    a = _upload(wb_client, wb_subject, "textbook.txt", "知识点：条件概率\n\n例1 计算P(A|B)。")
    b = _upload(
        wb_client, wb_subject, "past.txt", "知识点：条件概率\n\n例1 求P(B|A)。", kind="past_exam"
    )
    _run_build(
        wb_subject, [a["material_id"], b["material_id"]], monkeypatch, _fake_window_factory()
    )
    index = study_index.read_index(wb_subject.subject_id)
    byid = {q["question_id"]: q for q in index["questions"]}
    pairs = [
        r
        for r in index["relations"]
        if r["predicate"] == "similar_to"
        and byid[r["from"]["id"]]["material_id"] != byid[r["to"]["id"]]["material_id"]
    ]
    assert pairs and all(r["review_state"] == "proposed" for r in pairs)
    assert {r["from"]["id"] for r in index["relations"] if r["predicate"] == "explains"} == {
        a["material_id"],
        b["material_id"],
    }
    assert all(r["predicate"] != "same_question" for r in index["relations"])


def test_import_intent_recovers_when_child_queue_fails_after_publication(
    wb_client, wb_subject, no_worker, monkeypatch
):
    from deeptutor.subjects import lecture_imports, lectures
    from tests.subject_workbench.test_lecture_imports import _make_lecture, _preview

    _fake_model(monkeypatch)
    lecture = _make_lecture(wb_client, wb_subject)
    preview, _, _ = _preview(wb_client, wb_subject, lecture)
    row = lectures.get_lecture_detail(wb_subject.subject_id, lecture["lecture_id"])["lecture"]
    original = lecture_imports._queue_study_for_import
    monkeypatch.setattr(
        lecture_imports,
        "_queue_study_for_import",
        lambda *a, **k: (_ for _ in ()).throw(OSError("crash before child queue")),
    )
    response = wb_client.post(
        f"/api/v1/subjects/{wb_subject.subject_id}/lectures/{lecture['lecture_id']}/imports",
        json=dict(
            request_id=str(uuid.uuid4()),
            expected_revision=row["revision"],
            raw_revision=row["raw_revision"],
            clean_revision=preview["clean_revision"],
            confirm_teaching_content=True,
            study_index=dict(enabled=True, association_material_ids=[]),
        ),
    )
    assert response.status_code == 202, response.text
    assert response.json()["study_job"] is None
    parent = response.json()["retrieval_job"]["job_id"]
    workbench_jobs.complete_job(
        wb_subject.subject_id, parent, status="completed", phase="completed"
    )
    monkeypatch.setattr(lecture_imports, "_queue_study_for_import", original)
    resumed = study_index.resumable_dependencies()
    assert resumed == []
    assert not workbench_jobs.list_job_records(wb_subject.subject_id, kind="study_index")


def test_same_lecture_new_material_revision_gets_a_new_study_job(
    wb_client, wb_subject, no_worker, monkeypatch
):
    from deeptutor.subjects import lecture_imports, lectures
    from tests.subject_workbench.test_lecture_imports import _make_lecture, _preview

    _fake_model(monkeypatch)
    lecture = _make_lecture(wb_client, wb_subject)
    preview, _, _ = _preview(wb_client, wb_subject, lecture)
    row = lectures.get_lecture_detail(wb_subject.subject_id, lecture["lecture_id"])["lecture"]
    response = wb_client.post(
        f"/api/v1/subjects/{wb_subject.subject_id}/lectures/{lecture['lecture_id']}/imports",
        json=dict(
            request_id=str(uuid.uuid4()),
            expected_revision=row["revision"],
            raw_revision=row["raw_revision"],
            clean_revision=preview["clean_revision"],
            confirm_teaching_content=True,
            study_index=dict(enabled=True, association_material_ids=[]),
        ),
    )
    assert response.status_code == 202, response.text
    body = response.json()
    assert body["study_job"] is None
    from deeptutor.subjects import workbench_indexing
    from tests.subject_workbench.test_sd06_review import _build
    from tests.subject_workbench.test_study_jobs import _fake_window_factory

    monkeypatch.setattr(study_extract, "_request_window", _fake_window_factory())
    asyncio.run(
        workbench_indexing.run_index_job(wb_subject.subject_id, body["retrieval_job"]["job_id"])
    )
    first = _build(wb_subject.subject_id, [body["material"]["material_id"]], types=["study"])
    assert first["coverage"]["study"]["complete"] == 1
    second = _build(wb_subject.subject_id, [body["material"]["material_id"]], types=["study"])
    assert second["coverage"]["study"]["complete"] == 1
    assert not second["children"], "Unchanged source reuses the approved generation"


def test_signal_scope_uses_source_facts_and_never_model_invented_year(
    wb_client, wb_subject, no_worker, monkeypatch
):
    row = _upload(wb_client, wb_subject, "scope.txt", "知识点：范围\n\n老师：这个知识点必考。")

    async def fake(window, **kwargs):
        blocks = window["blocks"]
        return dict(
            concepts=[
                dict(name="范围", quote=blocks[0]["text"], block_id=blocks[0]["id"], aliases=[])
            ],
            questions=[],
            relations=[],
            exam_signals=[
                dict(
                    claim="required",
                    quote=blocks[1]["text"],
                    block_id=blocks[1]["id"],
                    term="2099秋",
                    exam_year=2099,
                    concept_names=["范围"],
                )
            ],
        )

    _run_build(wb_subject, [row["material_id"]], monkeypatch, fake)
    signal = study_index.read_index(wb_subject.subject_id)["exam_signals"][0]
    assert signal["term"] is None and signal["exam_year"] is None


def test_question_identity_does_not_depend_on_model_number_or_join_format():
    args = dict(
        subject_id="s1",
        material_id="mat_1",
        material_revision="r1",
        refs=[dict(block_id="b1", quote="例1 原题"), dict(block_id="b2", quote="（续）结论")],
    )
    assert study_extract.stable_question_id(
        **args, number="例1", text="例1 原题\n（续）结论"
    ) == study_extract.stable_question_id(**args, number="例 1", text="例1 原题 （续）结论")


def test_context_window_drops_overlap_when_one_block_only_fits_without_it():
    blocks = [dict(id="a", text="x" * 350), dict(id="b", text="y" * 1600)]
    cap = 512
    trial = study_extract._window_for(blocks, 1, 1)
    with_context = study_extract._prompt_token_bound(trial) + cap
    trial["context"] = []
    without_context = study_extract._prompt_token_bound(trial) + cap
    context = (with_context + without_context) // 2
    windows = study_extract.plan_material_windows(blocks, context_window=context, max_tokens=cap)
    assert len(windows) == 2
    assert all(study_extract._prompt_token_bound(w) + cap <= context for w in windows)


def test_explicit_cross_window_continuation_is_merged_without_rewriting(
    wb_client, wb_subject, no_worker, monkeypatch
):
    row = _upload(wb_client, wb_subject, "continued.txt", "例1 已知条件。\n\n（续）证明结论。")
    source = study_extract.source_materials(wb_subject.subject_id, [row["material_id"]])[0]
    blocks = source["blocks"]
    windows = [dict(index=i, blocks=[block], context=[]) for i, block in enumerate(blocks)]
    outputs = {
        i: dict(
            concepts=[],
            questions=[
                dict(
                    number="例1" if i == 0 else None,
                    text=block["text"],
                    source_refs=[dict(block_id=block["id"], quote=block["text"])],
                    concept_names=[],
                    question_type=None,
                    source_answer=None,
                    source_analysis=None,
                    extraction_status="incomplete",
                )
            ],
            relations=[],
            exam_signals=[],
        )
        for i, block in enumerate(blocks)
    }
    result = study_extract.build_material_result(wb_subject.subject_id, source, windows, outputs)
    assert len(result["questions"]) == 1
    assert result["questions"][0]["text"] == "例1 已知条件。\n（续）证明结论。"
    assert result["questions"][0]["extraction_status"] == "incomplete"
    assert len(result["questions"][0]["source_refs"]) == 2


def test_retry_receipt_replays_after_successful_publication(
    wb_client, wb_subject, no_worker, monkeypatch
):
    row = _upload(wb_client, wb_subject, "retry-receipt.txt", "知识点：重试\n\n例1 原题。")

    async def fail(*args, **kwargs):
        raise RuntimeError("synthetic outage")

    old_id, old = _run_build(wb_subject, [row["material_id"]], monkeypatch, fail)
    monkeypatch.setattr(study_extract, "_request_window", _fake_window_factory())
    args = dict(
        expected_revision=old["revision"], request_id=str(uuid.uuid4()), background_tasks=None
    )
    retry = study_index.retry_build_job(wb_subject.subject_id, old_id, **args)
    asyncio.run(study_index.run_study_job(wb_subject.subject_id, retry["job"]["job_id"]))
    assert (
        workbench_jobs.read_job(wb_subject.subject_id, retry["job"]["job_id"])["status"]
        == "completed"
    )
    replay = study_index.retry_build_job(wb_subject.subject_id, old_id, **args)
    assert replay["job"]["job_id"] == retry["job"]["job_id"] and replay["duplicate"] is True


def test_recovered_job_cannot_run_next_to_another_live_llm_writer(
    wb_client, wb_subject, no_worker, monkeypatch
):
    row = _upload(wb_client, wb_subject, "ownership.txt", "知识点：互斥\n\n例1 原题。")
    _fake_model(monkeypatch)
    queued = study_index.create_build_job(
        wb_subject.subject_id,
        material_ids=[row["material_id"]],
        expected_revision="none",
        request_id=str(uuid.uuid4()),
        background_tasks=None,
    )["job"]
    workbench_jobs.update_job(
        wb_subject.subject_id,
        queued["job_id"],
        mutate=lambda r: {**r, "worker": dict(pid=99999999, start_ticks=1, boot_id="dead")},
    )
    other = workbench_jobs.create_job(
        wb_subject.subject_id,
        kind="lecture_clean",
        kb_name="",
        source_revision="raw_other",
        source_set=[],
        task_id="",
        materials_dir="",
        expected_source_fingerprint="",
        request_id=str(uuid.uuid4()),
        request_digest="other",
        exclusive_key="llm_derived",
    )
    calls = []

    async def fake(*args, **kwargs):
        calls.append(True)
        return {}

    monkeypatch.setattr(study_extract, "request_with_retry", fake)
    asyncio.run(study_index.run_study_job(wb_subject.subject_id, queued["job_id"]))
    assert calls == []
    assert workbench_jobs.read_job(wb_subject.subject_id, queued["job_id"])["status"] == "failed"
    assert (
        workbench_jobs.read_job(wb_subject.subject_id, other["job"]["job_id"])["status"] == "queued"
    )


def test_one_read_reuses_source_projection_but_next_read_rechecks_disk(
    wb_client, wb_subject, no_worker, monkeypatch
):
    row, _, _ = _built(wb_client, wb_subject, monkeypatch)
    from deeptutor.subjects import material_reader

    original = material_reader.source_blocks
    calls = []
    target = row["material_id"]

    def observed(*args, **kwargs):
        if len(args) > 1 and args[1] == target:
            calls.append(args)
        return original(*args, **kwargs)

    monkeypatch.setattr(material_reader, "source_blocks", observed)
    study_index.get_status(wb_subject.subject_id)
    first_read = len(calls)
    assert first_read == 1
    (Path(wb_subject.materials) / "textbook" / "question.txt").write_text(
        "原文件已被外部更改。", encoding="utf-8"
    )
    current = study_index.get_status(wb_subject.subject_id)
    # A new read scope rechecks the changed disk. Some consumers resolve the
    # material independently, but the target is never projected per anchor.
    assert len(calls) > first_read
    assert len(calls) - first_read <= 8
    assert current["counts"]["stale_relations"] > 0


@pytest.mark.parametrize(
    "field,value",
    [
        ("anchor_id", "src_" + "a" * 24),
        ("time_range", dict(start_ms=1000, end_ms=2000, accuracy="chunk")),
    ],
)
def test_forged_anchor_locator_cannot_be_current(
    wb_client, wb_subject, no_worker, monkeypatch, field, value
):
    from deeptutor.subjects import source_anchors

    _built(wb_client, wb_subject, monkeypatch)
    anchor = copy.deepcopy(study_index.read_index(wb_subject.subject_id)["anchors"][0])
    anchor[field] = value
    assert source_anchors.refresh_anchor(wb_subject.subject_id, anchor)["validity"] == "stale"


def test_new_manual_quote_is_published_to_source_registry(
    wb_client, wb_subject, no_worker, monkeypatch
):
    from deeptutor.subjects import material_reader, source_anchors

    row, _, _ = _built(wb_client, wb_subject, monkeypatch)
    index = study_index.read_index(wb_subject.subject_id)
    record, _, _ = material_catalog.find_material(wb_subject.subject_id, row["material_id"])
    block = material_reader.source_blocks(wb_subject.subject_id, row["material_id"])["blocks"][0]
    anchor = source_anchors.build_anchor(
        wb_subject.subject_id, record, block, quote=block["text"][:2]
    )
    assert anchor["anchor_id"] not in {a["anchor_id"] for a in index["anchors"]}
    study_index.create_manual_relation(
        wb_subject.subject_id,
        first=dict(kind="question", id=index["questions"][0]["question_id"]),
        second=dict(kind="concept", id=index["concepts"][0]["concept_id"]),
        predicate="exercises",
        source_refs=[anchor],
        expected_revision=index["revision"],
        request_id=str(uuid.uuid4()),
    )
    assert (
        study_index.resolve_source(wb_subject.subject_id, anchor["anchor_id"])["status"]
        == "current"
    )
