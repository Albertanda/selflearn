"""Disputed evidence survives publication, manual indexing and review generation."""

import asyncio
import uuid

from deeptutor.subjects import (
    courseware_drafts,
    material_text,
    study_extract,
)
from deeptutor.subjects import (
    courseware_publication as pub,
)
from tests.subject_workbench.test_courseware_confirmation import course
from tests.subject_workbench.test_sd06_review import embeddings as embeddings


def issue(**updates):
    return {
        "issue_id": "symbol-1",
        "status": "pending",
        "kind": "symbol_conflict",
        "reading": "α",
        "alternative": "a",
        "reading_source": "页图识别",
        "alternative_source": "原生公式",
        "page": 1,
        "bbox": [0.1, 0.2, 0.3, 0.4],
        "reason": "指数中的字形需要核对",
        **updates,
    }


def test_disputed_part_and_missing_readings():
    page = {"page": 1, "text": "可靠的定义。\n\n指数为 α。", "semantic_issues": [issue()]}
    good, bad = pub.page_parts(page, "lecture.pptx")
    assert good == ("可靠的定义。", False)
    assert bad[1] and all(
        s in bad[0] for s in ("待核对", "页图识别：α", "原生公式：a", "第 1 页", "区域")
    )
    page.update(text="", semantic_issues=[issue(reading="", alternative="")])
    assert "缺少可辨认的正文" in pub.page_parts(page, "lecture.pptx")[0][0]
    page.update(text="甲", semantic_issues=[issue(reading="甲", alternative="")])
    assert "原件依据不足" in pub.page_parts(page, "lecture.pptx")[0][0]


def test_publication_dual_index_and_review(wb_client, wb_subject, no_worker, monkeypatch):
    from deeptutor.services.pdf import review_guide
    from deeptutor.subjects import study_index

    sid, mid, record, base = course(wb_client, wb_subject)
    orig = courseware_drafts._snapshot

    def fixture_snapshot(*args, **kwargs):
        snap = orig(*args, **kwargs)
        snap["pages"][0]["semantic_issues"] = [issue()]
        return snap

    monkeypatch.setattr(courseware_drafts, "_snapshot", fixture_snapshot)
    current = courseware_drafts._snapshot(sid, record, courseware_drafts._state(sid, mid))
    request = dict(
        expected_revision=current["revision"], request_id=str(uuid.uuid4()), accept_partial=True
    )
    saved = courseware_drafts.publish(sid, mid, **request)
    assert saved == courseware_drafts.publish(sid, mid, **request)
    assert saved["status"] == "partial" and saved["indexed"] is False
    blocks = material_text.read_revision(sid, mid, saved["text_revision"])["blocks"]
    guarded = [b for b in blocks if pub.guarded(b)]
    assert [b["page"] for b in guarded] == [1, 2]
    assert "缺少可辨认的正文" in guarded[1]["text"] and "第 2 页" in guarded[1]["text"]
    assert all(
        s in guarded[0]["text"] for s in ("α", "原生公式：a", "待核对")
    )
    manifest = material_text.prepare_index_source(sid, record["kb_name"], material_ids=[mid])
    file = material_text.read_index_source(
        manifest["manifest"].parent, subject_id=sid, kb_name=record["kb_name"]
    )["files"][record["filename"]]
    assert [u["block_id"] for u in file["source_units"]] == [b["id"] for b in guarded]
    assert all(u["semantic_pending"] for u in file["source_units"])
    src = study_extract.source_materials(sid, [mid])[0]
    window = study_extract.plan_material_windows(
        src["blocks"], context_window=None, max_tokens=2048
    )[0]
    ident = guarded[0]["id"]
    model_answer = {
        "questions": [
            {
                "text": "α",
                "source_refs": [{"block_id": ident, "quote": "α"}],
                "source_answer": "α",
                "extraction_status": "complete",
            }
        ],
        "concepts": [{"block_id": ident, "name": "α", "quote": "α"}],
    }
    for reply in (model_answer, {}):
        result = study_extract.build_material_result(sid, src, [window], {0: reply})
        cards = {q["source_refs"][0]["page"]: q for q in result["questions"]}
        from deeptutor.subjects import source_anchors
        for card in cards.values():
            link = source_anchors.resolve_anchor(sid, card["source_refs"][0])
            assert link["status"] == "current" and link["anchor"]["page"] in (1, 2)
            if link["anchor"]["page"] == 1:
                block = {**guarded[0], "text_revision": saved["text_revision"]}
                edited = source_anchors.build_anchor(sid, record, block, str(card["source_refs"][0]["quote"]), user_edited=True)
                assert source_anchors.resolve_anchor(sid, edited)["status"] == "current"
        assert set(cards) == {1, 2} and len(result["questions"]) == 2
        for block in guarded:
            card = cards[block["page"]]
            assert card["text"] == block["text"] and card["source_answer"] is None
            assert card["extraction_status"] == "incomplete"
        assert not result["concepts"]
    indexed = {"source_set": [{"material_id": mid, "text_revision": saved["text_revision"]}]}
    monkeypatch.setattr(study_index, "read_index", lambda sid: indexed)
    monkeypatch.setattr(
        review_guide,
        "_aggregate",
        lambda *args: {
            "exam_points": [],
            "wrong_entries": [],
            "knowledge_points": [],
            "study_relations": "confirmed",
        },
    )
    from types import SimpleNamespace

    monkeypatch.setattr(
        review_guide, "get_llm_config", lambda: SimpleNamespace(model="x", api_key="", base_url="")
    )

    async def ignore_warning(**_):
        return "# 科目复习"

    monkeypatch.setattr(review_guide, "complete_subject_text", ignore_warning)
    guide = asyncio.run(review_guide.generate_guide_markdown(sid))
    assert all(b["text"] in guide for b in guarded)
    indexed["source_set"][0]["text_revision"] = "old-revision"
    assert pub.review_notes(sid) == []


def test_retrieval_keeps_entire_guarded_unit(monkeypatch):
    from llama_index.core import Settings
    from llama_index.core.embeddings import MockEmbedding

    from deeptutor.services.rag.pipelines.llamaindex import ingestion
    from deeptutor.services.rag.pipelines.llamaindex.document_loader import LlamaIndexDocumentLoader

    text = "【待核对】第 5 页 · 页图候选：α · 原生候选：a · 合并校验 " * 9
    manifest = {
        "skip_parse": True,
        "text": text,
        "source_units": [
            {"block_id": "courseware_5_0", "semantic_pending": True, "text": text, "slide": 5}
        ],
    }
    docs = asyncio.run(
        LlamaIndexDocumentLoader().load(["example.ppt"], effective_texts={"example.ppt": manifest})
    )
    monkeypatch.setattr(Settings, "_embed_model", MockEmbedding(embed_dim=8))
    nodes = ingestion.documents_to_nodes(docs, show_progress=False)
    assert len(nodes) == 1 and nodes[0].text == text
    assert nodes[0].metadata["block_id"] == "courseware_5_0"


def test_real_courseware_api_conflict_to_index_plan(wb_client, wb_subject, no_worker):
    sid, mid, record, url = course(wb_client, wb_subject)
    draft = wb_client.get(url).json()
    pending = [i for i in draft["pages"][0]["semantic_issues"] if i["status"] == "pending"]
    assert pending, draft["pages"][0]["differences"]
    api_request = {"request_id": str(uuid.uuid4()), "expected_revision": draft["revision"]}
    assert not wb_client.post(url + "/confirm", json=api_request).is_success
    api_request.update(accept_partial=True)
    response = wb_client.post(url + "/confirm", json=api_request)
    assert response.is_success, response.text
    old = response.json()["text_revision"]
    plan = study_extract.plan_jobs(sid, material_ids=[mid], model={"context_window": 128000})
    (source,) = plan["sources"]
    guards = [b for w in source["windows"] for b in w["blocks"] if pub.guarded(b)]
    assert guards and all(
        any(
            (not i.get("reading") or i["reading"] in b["text"])
            and (not i.get("alternative") or i["alternative"] in b["text"])
            for b in guards
        )
        for i in pending
    )
    from deeptutor.subjects import index_publications
    from deeptutor.subjects.learning import retrieval_context, retrieval_snapshot

    index_publications.publish(
        sid, "retrieval", [index_publications.manifest_row(sid, record)], generation="local-test"
    )
    snapshot = retrieval_snapshot.build_snapshot(sid)
    units = [u for u in snapshot["units"] if u.get("semantic_pending")]
    assert units and not units[0]["quality"]["fact_eligible"]
    ranked = [{"unit_id": units[0]["unit_id"], "matched_by": ["keyword"]}]
    results, _, _ = retrieval_context.expand_results(sid, snapshot, ranked, intent="explain")
    assert results and results[0]["content_parts"][0]["text"] == units[0]["text"]
    import pytest

    from deeptutor.subjects.learning import concepts
    from deeptutor.subjects.workbench_errors import WorkbenchError

    with pytest.raises(WorkbenchError):
        concepts.source_ref_from_spec(
            sid, {"material_id": mid, "block_id": units[0]["block_id"], "quote": "α"}
        )

    truncated, reasons, _ = retrieval_context.expand_results(
        sid, snapshot, ranked, intent="explain", token_budget=2
    )
    assert not truncated and "context_truncated" in reasons
    new = wb_client.get(url).json()
    patched = wb_client.patch(
        url + "/pages/1",
        json={
            "expected_revision": new["revision"],
            "text": "Checked against the original: a = 2.",
            "resolve_symbol": True,
        },
    )
    assert patched.is_success
    assert old == material_text.read_state(sid)["materials"][mid]["text_revision"]
    assert any(pub.guarded(b) for b in material_text.read_revision(sid, mid, old)["blocks"])


def test_explicit_dual_build_retains_guard_in_indexes_and_review(
    wb_client, wb_subject, no_worker, embeddings, monkeypatch
):
    from fastapi import BackgroundTasks

    from deeptutor.services.pdf import review_guide
    from deeptutor.subjects import manual_index_build, material_catalog, study_index, workbench_jobs
    from tests.subject_workbench.test_study_jobs import _fake_model, _fake_window_factory, _release

    sid, mid, record, url = course(wb_client, wb_subject)
    draft = wb_client.get(url).json()
    saved = wb_client.post(
        url + "/confirm",
        json={
            "expected_revision": draft["revision"],
            "request_id": str(uuid.uuid4()),
            "accept_partial": True,
        },
    )
    assert saved.is_success, saved.text
    _release(wb_subject, record["kb_name"])
    _fake_model(monkeypatch)
    monkeypatch.setattr(study_extract, "_request_window", _fake_window_factory())
    tasks = BackgroundTasks()
    build = manual_index_build.create_build(
        sid,
        request_id=str(uuid.uuid4()),
        expected_catalog_revision=material_catalog.read_catalog(sid)["revision"],
        material_ids=[mid],
        index_types=["retrieval", "study"],
        allow_partial_material_ids=[mid],
        background_tasks=tasks,
    )
    asyncio.run(tasks())
    parent = workbench_jobs.read_job(sid, build["build_id"])
    children = parent["metadata"]["children"]
    assert set(children) == {"retrieval:" + record["kb_name"], "study"}, parent["metadata"]
    for job_id in children.values():
        job = workbench_jobs.read_job(sid, job_id)
        assert job["status"] in ("completed", "partial"), (
            job["kind"],
            job["status"],
            job.get("error_message"),
        )
    study = study_index.read_index(sid)
    assert study and any(
        "待核对" in q["text"] and q["source_answer"] is None for q in study["questions"]
    )
    notes = pub.review_notes(sid)
    assert any("第 1 页" in n and "α" in n and "a" in n for n in notes)
    assert any("第 2 页" in n and "缺少可辨认的正文" in n for n in notes)
    packs = asyncio.run(review_guide.generate_guide_markdown(sid))
    assert all(n in packs for n in notes)
    chunks = wb_client.get(f"/api/v1/subjects/{sid}/materials/{mid}/retrieval-chunks").json()
    assert any("待核对" in str(c) and "α" in str(c) for c in chunks["items"]), chunks

def test_long_readings_remain_complete_when_a_bounded_reader_needs_a_short_anchor():
    first, second = "公式甲" * 1600, "公式乙" * 1750
    page = {"page": 7, "text": "", "semantic_issues": [issue(reading=first, alternative=second)]}
    [(note, pending)] = pub.page_parts(page, "lecture.pptx")
    assert pending and first in note and second in note
    assert "待核对" in pub.pointer(note) and first[:10] not in pub.pointer(note)
    block = {"id": "b", "text": note, "quality_reason": pub.PENDING, "slide": 7}
    [window] = study_extract.plan_material_windows([block], context_window=8192, max_tokens=512)
    assert window["blocks"][0]["text"] == pub.pointer(note)
    [card] = pub.guarded_output({}, window, {"b": block})["questions"]
    assert card["text"] == note and card["source_refs"][0]["quote"] == pub.pointer(note)
    assert not card["source_answer"]

def test_courseware_publication_capacity_is_separate_and_atomic(wb_client, wb_subject, no_worker, monkeypatch):
    import pytest
    from deeptutor.subjects.errors import StorageCorruptError
    from deeptutor.subjects.workbench_errors import WorkbenchCode, WorkbenchError

    sid, mid, rec, url = course(wb_client, wb_subject)
    page = courseware_drafts.view(sid, mid)
    text = "课件段正文" * (material_text.MAX_CODEPOINTS // 5 + 1)
    page["pages"][0].update(text=text, semantic_issues=[])
    monkeypatch.setattr(courseware_drafts, "_snapshot", lambda *a, **kw: page)
    saved = courseware_drafts.publish(sid, mid, expected_revision=page["revision"],
                                      request_id=str(uuid.uuid4()),accept_partial=True)
    rev = material_text.read_revision(sid, mid, saved["text_revision"])
    assert rev["blocks"][0]["text"] == text
    assert rev["parser_signature"] == material_text.COURSEWARE_PUBLICATION_SIGNATURE
    with pytest.raises(StorageCorruptError):
        material_text._validate_revision({**rev, "parser_signature":"legacy"})
    monkeypatch.setattr(material_text, "MAX_COURSEWARE_CODEPOINTS", len(text)-1)
    with pytest.raises(WorkbenchError) as exc:
        courseware_drafts.publish(sid, mid, expected_revision=page["revision"],
                                  request_id=str(uuid.uuid4()),accept_partial=True)
    assert exc.value.code == WorkbenchCode.DOC_LIMIT_EXCEEDED
    assert material_text.read_state(sid)["materials"][mid]["text_revision"] == saved["text_revision"]


def test_repeated_readings_link_to_their_own_formal_blocks():
    text = "指数 α。系数 α。\n\n结论 β。"
    def at(key, char, pos, status):
        return issue(issue_id=key, reading=char, alternative="a", start=pos, end=pos+1, status=status)
    page = {"page": 19, "text": text, "semantic_issues": [
        at("first", "α", text.index("α"), "pending"),
        at("second", "α", text.rindex("α"), "pending"),
        at("resolved", "β", text.index("β"), "resolved"),
    ]}
    links = {}
    parts = pub.page_parts(page, "课件.pptx", block_ids=links)
    assert links == {"first": ["courseware_19_1"], "second": ["courseware_19_2"],
                     "resolved": ["courseware_19_3"]}
    assert [protected for _, protected in parts] == [False, True, True, False]


def test_locked_publication_snapshot_reuses_sources_then_reads_current_version(monkeypatch):
    from deeptutor.subjects.learning import concepts

    revisions = ["v1", "v2"]
    reads = []

    def resolve(subject_id, material_id, record):
        revision = revisions[len(reads)]
        reads.append((subject_id, material_id))
        return {"text_revision": revision, "status": "available", "blocks": [{"id": "B", "text": revision}]}

    monkeypatch.setattr(concepts.material_catalog, "find_material", lambda *_: ({}, None, False))
    monkeypatch.setattr(concepts.material_text, "resolve_material_text", resolve)
    with concepts.publication_source_scope():
        assert concepts._current_block("A", "M", "B")[2]["text"] == "v1"
        assert concepts.source_projection("A", "M")[1]["text_revision"] == "v1"
    with concepts.publication_source_scope():
        assert concepts._current_block("A", "M", "B")[2]["text"] == "v2"
    assert reads == [("A", "M"), ("A", "M")]


def test_partial_publication_keeps_only_selected_unreviewed_receipt_guarded(
    wb_client, wb_subject, no_worker,
):
    sid, mid, rec, _ = course(wb_client, wb_subject)
    raw = '{\n  "transcript": "chapter",\n\n  "figures": []\n}'
    code = "literal_or_figure_receipt"
    courseware_drafts.record_page(
        sid, mid, source_revision=rec["revision"], source_sha256=rec["sha256"],
        physical_page=1, text=raw, status="success",
        evidence={"native_text": "a = 2", "image_sha256": "b" * 64, "issues": [code],
                  "page_receipt_key": "c" * 64},
    )
    snap = courseware_drafts.view(sid, mid)
    options = snap["pages"][0]["candidates"]
    suspect = next(k for k, v in options.items() if v["text"] == raw)
    native = next(k for k, v in options.items() if v["text"] == "a = 2")

    def edit(snapshot, **fields):
        return courseware_drafts.edit_page(sid, mid, 1, expected_revision=snapshot["revision"], **fields)

    snap = edit(snap, candidate_id=native)
    page = snap["pages"][0]
    assert code not in page["issues"] and "receipt_ambiguity" not in page
    snap = edit(snap, candidate_id=suspect)
    page = snap["pages"][0]
    assert code in page["issues"] and page["receipt_ambiguity"]["candidate_id"] == suspect
    saved = courseware_drafts.publish(
        sid, mid, expected_revision=snap["revision"], request_id=str(uuid.uuid4()), accept_partial=True
    )
    blocks = material_text.read_revision(sid, mid, saved["text_revision"])["blocks"]
    first, = [b for b in blocks if b["page"] == 1]
    assert pub.guarded(first) and raw in first["text"]
    assert "presentation.pdf" in first["text"] and "代码示例" in first["text"]
    source = study_extract.source_materials(sid, [mid])[0]
    windows = study_extract.plan_material_windows(source["blocks"], context_window=None, max_tokens=2048)
    reply = {"questions": [{"text": "chapter", "source_refs": [{"block_id": first["id"], "quote": "chapter"}],
                            "source_answer": "chapter", "extraction_status": "complete"}]}
    result = study_extract.build_material_result(sid, source, windows, {0: reply})
    disputed = [q for q in result["questions"] if q["source_refs"][0]["page"] == 1]
    assert disputed and all(not q.get("source_answer") for q in disputed)

    snap = edit(courseware_drafts.view(sid, mid), candidate_id=suspect, resolve_symbol=True)
    confirmed = snap["pages"][0]
    assert confirmed["text"] == raw and code not in confirmed["issues"]
    assert "receipt_ambiguity" not in confirmed
    snap = edit(snap, text=raw, resolve_symbol=True)
    manual = snap["pages"][0]
    assert manual["text"] == raw and code not in manual["issues"] and "receipt_ambiguity" not in manual
