"""Cross-consumer regression: an adopted parser candidate feeds SL-05 records.

The parser is deterministic; this does not measure OCR or model quality.
"""
import uuid

from deeptutor.subjects import material_catalog, material_text
from deeptutor.subjects.learning import concepts, questions
from tests.subject_workbench.conftest import _reset_uploads as _reset_uploads
from tests.subject_workbench.conftest import no_worker as no_worker
from tests.subject_workbench.conftest import wb_runtime as wb_runtime
from tests.subject_workbench.conftest import wb_subject as wb_subject
from tests.subject_workbench.test_doc_api import _create_http, _pdf
from tests.subject_workbench.test_doc_api import wb_client as wb_client
from tests.subject_workbench.test_doc_recognition import (
    _fake_parse,
    _text_only_settings,
    _upload_one,
)


def test_adopted_parse_supplies_current_concept_and_question_evidence(wb_client, wb_subject, no_worker, monkeypatch):
    _text_only_settings()
    sid = wb_subject.subject_id
    mid = _upload_one(wb_client, wb_subject, name="flow.pdf", body=_pdf())
    text = "Example 1: solve x + 1 = 2."
    calls = _fake_parse(monkeypatch, [{"type": "text", "text": text, "page_idx": 0},
                                  {"type": "text", "text": "条件概率必考", "page_idx": 0}])
    response, before = _create_http(wb_client, wb_subject, mid)
    assert response.status_code == 202, response.text
    job = wb_client.get(f"/api/v1/subjects/{sid}/jobs/{response.json()['job']['job_id']}").json()["job"]
    assert job["status"] == "completed"
    rev = job["document"]["candidate_parse_revision"]
    candidate = wb_client.get(f"/api/v1/subjects/{sid}/materials/{mid}/document-parses/{rev}")
    assert candidate.status_code == 200 and not candidate.json()["adopted"]
    adopted = wb_client.post(f"/api/v1/subjects/{sid}/materials/{mid}/document-parses/{rev}/adopt", json={
        "request_id": str(uuid.uuid4()), "expected_material_revision": before["material_revision"],
        "expected_document_state_revision": before["document_state_revision"],
        "expected_text_revision": before["effective_text_revision"],
        "expected_effective_text_signature": before["effective_text_signature"],
        "preserve_manual": False, "replace_manual": False, "confirm_replace_manual": False,
    })
    assert adopted.status_code == 200, adopted.text
    record, _, _ = material_catalog.find_material(sid, mid)
    effective = material_text.resolve_material_text(sid, mid, record=record)
    block = next(row for row in effective["blocks"] if text in row["text"])
    ref = {"material_id": mid, "block_id": block["id"], "quote": text}
    created = concepts.apply_commands(sid, request_id=str(uuid.uuid4()),
        expected_revision=concepts.read_concepts(sid)["revision"],
        commands=[{"action": "create", "display_name": "linear equation", "kind": "concept", "evidence": [ref]}])
    assert created["concepts"][0]["evidence"][0]["quote"] == text
    raw = {"material_id": mid, "source_number": "1", "source_refs": [ref],
           "statement_parts": [{"id": "p1", "kind": "text", "text": text, "source_refs": [ref], "completeness": "complete"}],
           "conditions": [], "subquestions": [], "source_answer": None, "source_analysis": None,
           "extraction_status": "complete", "missing_parts": []}
    result = questions.apply_commands(sid, request_id=str(uuid.uuid4()), expected_revision=created["revision"],
        commands=[{"action": "create", "question": raw}])
    question = result["results"][0]["question"]
    assert question["validity"] == "current" and question["extraction_status"] == "complete"
    assert question["statement_parts"][0]["text"] == text
    assert calls["count"] == 1


def test_generated_formats_to_published_study_and_consumers(wb_client, wb_subject, no_worker, monkeypatch, tmp_path):
    """Exercise physical uploads through adoption and the bounded study pipeline.

    Parsing and model output are deterministic fixtures, so this verifies wiring,
    provenance and publication rather than extraction accuracy or OCR quality.
    """
    import asyncio

    from deeptutor.subjects import question_links, study_index, workbench_indexing
    from tests.subject_learning.fixtures.generate import generate_corpus
    from tests.subject_learning.test_sl_02_04 import _success_runner
    from tests.subject_workbench.test_study_jobs import _fake_window_factory, _release, _run_build

    formats = {"txt": "txt", "md": "md", "native_pdf": "pdf", "scanned_pdf": "pdf",
               "pptx": "pptx", "docx": "docx", "jpg": "jpg", "png": "png"}
    text = "例1 求P(A|B)。"
    docs = [{"material_id": fmt, "format": fmt, "filename": f"fixture-{fmt}.{ext}",
             "title": "Synthetic course", "license": "CC0-1.0",
             "blocks": [{"text": "知识点：条件概率", "page": 1, "slide": 1},
                        {"text": text, "page": 1, "slide": 1},
                        {"text": "条件概率必考", "page": 1, "slide": 1}]}
            for fmt, ext in formats.items()]
    generated = generate_corpus({"documents": docs}, tmp_path)
    assert set(generated["formats"]) == set(formats)
    _text_only_settings()
    sid = wb_subject.subject_id
    mids = []
    _success_runner(monkeypatch)
    for doc in docs[:6]:
        revision = wb_client.get(f"/api/v1/subjects/{sid}").json()["revision"]
        upload = wb_client.post(f"/api/v1/subjects/{sid}/materials/upload",
            files=[("files", (doc["filename"], (tmp_path / doc["filename"]).read_bytes(), "application/octet-stream"))],
            data={"kind": "textbook", "request_id": str(uuid.uuid4()), "expected_revision": revision})
        assert upload.status_code == 202, upload.text
        mid = upload.json()["materials"][0]["material_id"]
        asyncio.run(workbench_indexing.run_index_job(sid, upload.json()["job"]["job_id"]))
        _release(wb_subject)
        _fake_parse(monkeypatch, [{"type": "text", "text": "知识点：条件概率", "page_idx": 0},
                                  {"type": "text", "text": text, "page_idx": 0},
                                  {"type": "text", "text": "条件概率必考", "page_idx": 0}])
        response, before = _create_http(wb_client, wb_subject, mid)
        if doc["format"] in {"jpg", "png"}:
            assert response.status_code == 415 and response.json()["error"]["code"] == "workbench_doc_unsupported"
            continue
        assert response.status_code == 202, (doc["format"], response.text)
        job = wb_client.get(f"/api/v1/subjects/{sid}/jobs/{response.json()['job']['job_id']}").json()["job"]
        assert job["status"] == "completed", (doc["format"], job)
        rev = job["document"]["candidate_parse_revision"]
        adopted = wb_client.post(f"/api/v1/subjects/{sid}/materials/{mid}/document-parses/{rev}/adopt", json={
            "request_id": str(uuid.uuid4()), "expected_material_revision": before["material_revision"],
            "expected_document_state_revision": before["document_state_revision"],
            "expected_text_revision": before["effective_text_revision"],
            "expected_effective_text_signature": before["effective_text_signature"],
            "preserve_manual": False, "replace_manual": False, "confirm_replace_manual": False,
        })
        assert adopted.status_code == 200, (doc["format"], adopted.text)
        update = adopted.json().get("update") or {}
        if update.get("job_id"):
            asyncio.run(workbench_indexing.run_index_job(sid, update["job_id"]))
            from deeptutor.subjects import workbench_jobs
            indexed = workbench_jobs.read_job(sid, update["job_id"])
            assert indexed["status"] == "completed", indexed
        record, _, _ = material_catalog.find_material(sid, mid)
        assert any(text in block["text"] for block in material_text.resolve_material_text(sid, mid, record=record)["blocks"])
        if doc["format"] == "pptx":
            from deeptutor.subjects import courseware_drafts
            # Original fixture has one physical slide. Freeze the local transcription at
            # the normal OCR boundary, then confirm it as the user would in the courseware UI.
            courseware_drafts.begin(sid, record, total_pages=1)
            from pptx import Presentation

            slide = Presentation(str(tmp_path / doc["filename"])).slides[0]
            paragraphs = [
                paragraph.text for shape in slide.shapes if shape.has_text_frame
                for paragraph in shape.text_frame.paragraphs if paragraph.text.strip()
            ]
            assert paragraphs == [f"{doc['title']} — 1", *(row["text"] for row in doc["blocks"])]
            words = "\n\n".join(paragraphs)
            partial_words = "\n\n".join(paragraphs[1:])
            courseware_drafts.record_page(
                sid, mid, source_revision=record["revision"], source_sha256=record["sha256"],
                physical_page=1, status="success", text=partial_words,
                evidence={"native_text": words},
            )
            draft = courseware_drafts.view(sid, mid)
            missing_title = courseware_drafts.edit_page(
                sid, mid, 1, expected_revision=draft["revision"], text=partial_words, resolve_symbol=True,
            )
            incomplete = courseware_drafts.publish(
                sid, mid, expected_revision=missing_title["revision"], request_id=str(uuid.uuid4()),
                accept_partial=True,
            )
            assert not incomplete["indexed"]
            partial_blocks = material_text.read_revision(sid, mid, incomplete["text_revision"])["blocks"]
            assert [(b["id"], b["slide"], b["text"]) for b in partial_blocks[:-1]] == [
                (f"courseware_1_{i}", 1, paragraph) for i, paragraph in enumerate(paragraphs[1:])
            ]
            gap = partial_blocks[-1]
            assert gap["id"] == "courseware_1_3" and gap["slide"] == 1
            assert gap["quality_reason"] == "courseware_semantic_pending"
            assert "原件文字线索：" + paragraphs[0] in gap["text"]

            # Correct the actual omitted title. The two paragraph spacings of P(A|B)
            # must agree with native text and must never generate a table-content gap.
            refreshed = courseware_drafts.view(sid, mid)
            complete = courseware_drafts.edit_page(
                sid, mid, 1, expected_revision=refreshed["revision"], text=words, resolve_symbol=True,
            )
            assert not complete["pages"][0]["coverage_regions"]
            published = courseware_drafts.publish(
                sid, mid, expected_revision=complete["revision"], request_id=str(uuid.uuid4()),
                accept_partial=False,
            )
            assert not published["indexed"] and published["text_revision"] != incomplete["text_revision"]
            blocks = material_text.read_revision(sid, mid, published["text_revision"])["blocks"]
            assert all(b["slide"] == 1 and not b["quality_reason"] for b in blocks)
            assert [(b["id"], b["source_block_id"]) for b in blocks] == [
                (f"courseware_1_{i}", f"courseware_1_{i}") for i in range(len(blocks))
            ]
            assert [paragraph for b in blocks for paragraph in b["text"].split("\n\n")] == paragraphs
            assert "\n\n".join(b["text"] for b in blocks) == words
            assert material_text.read_revision(sid, mid, incomplete["text_revision"])["blocks"] == partial_blocks
        mids.append(mid)

    # Adoption is deliberately separate from indexing. The no-worker fixture
    # leaves automatic follow-up disabled; explicitly execute the real rebuild.
    from deeptutor.subjects import material_mutations, workbench_jobs
    rebuilt = asyncio.run(material_mutations.rebuild_index(
        sid, kb_name="textbook-kb", request_id=str(uuid.uuid4()),
        request_digest="sl08-final-rebuild", background_tasks=None,
        mode="rebuild", failed_job_id=None,
    ))
    if rebuilt["job"]:
        asyncio.run(workbench_indexing.run_index_job(sid, rebuilt["job"]["job_id"]))
        assert workbench_jobs.read_job(sid, rebuilt["job"]["job_id"])["status"] == "completed"

    fixture_extractor = _fake_window_factory()

    async def extract_fixture(window, **options):
        # A clean published slide may retain its whole-page anchor. Return each
        # authored observation against its real source block and exact quote.
        paragraphs = [
            {**block, "text": paragraph}
            for block in window["blocks"]
            for paragraph in block["text"].split("\n\n")
        ]
        return await fixture_extractor({**window, "blocks": paragraphs}, **options)

    _, job = _run_build(wb_subject, mids, monkeypatch, extract_fixture)
    assert job["status"] == "completed", job
    index = study_index.read_index(sid)
    assert {q["material_id"] for q in index["questions"]} == set(mids) - {mids[3]}
    assert index["coverage"]["summary"]["unprocessed"] == 1
    import asyncio

    from deeptutor.subjects.learning import chat_context, query_service
    from deeptutor.tools import rag_tool
    from tests.subject_learning.test_sl_06_04 import _query

    canonical = questions.read_questions(sid)["questions"]
    assert canonical
    page = query_service.query(sid, query=_query("条件概率"))
    import json

    from deeptutor.subjects.learning import retrieval_sources
    assert page["query_result"]["results"], json.dumps({"page": page, "auth": str(retrieval_sources.authorized_subject_kbs(sid))}, ensure_ascii=False)
    for hit in page["query_result"]["results"]:
        assert hit["citations"]
        for ref in hit["citations"]:
            assert ref["material_id"] in set(mids) - {mids[3]}
            assert ref["quote"] and ref["block_id"]
    chat = asyncio.run(rag_tool.rag_search("条件概率", chat_context.SUBJECT_KB_SENTINEL, subject_id=sid))
    assert chat["provider"] == "subject-query"
    assert chat["sources"], chat
    assert any(mid in str(source.get("source")) for source in chat["sources"] for mid in mids)
    base = f"/api/v1/subjects/{sid}"
    response = wb_client.get(f"{base}/study-index/questions")
    assert response.status_code == 200 and len(response.json()["items"]) == len(mids) - 1
    # Every format must retain a current source anchor after explicit confirmation.
    for row in index["questions"]:
        ident = row["source_refs"][0]["anchor_id"]
        result = wb_client.get(f"{base}/sources/{ident}")
        assert result.status_code == 200 and result.json()["status"] == "current", (row["material_id"], row["source_refs"], result.json())
    question = index["questions"][0]
    anchor = question["source_refs"][0]["anchor_id"]
    source = wb_client.get(f"{base}/sources/{anchor}")
    assert source.status_code == 200 and source.json()["status"] == "current"
    added = wb_client.post(f"{base}/study-index/questions/{question['question_id']}/wrong-entry", json={
        "request_id": str(uuid.uuid4()), "expected_revision": question_links.read_links(sid)["revision"],
    })
    assert added.status_code == 201, added.text
    assert added.json()["attempts_added"] == 0


def test_generated_image_uses_ocr_preparation_for_published_question(wb_client, wb_subject, no_worker, monkeypatch, tmp_path):
    from deeptutor.subjects import material_reader, source_ocr, source_preparation, study_index
    from tests.subject_learning.fixtures.generate import generate_corpus
    from tests.subject_learning.test_sl_02_02 import _capabilities
    from tests.subject_workbench.test_source_preparation import (
        _build,
        _fake_window,
        _run_parent,
        _upload,
    )

    document = {"material_id": "image", "format": "jpg", "filename": "exercise.jpg",
                "title": "Synthetic exercise", "license": "CC0-1.0",
                "blocks": [{"text": "Example1 EXERCISE_Q_FULL_TEXT compute the result."}]}
    generate_corpus({"documents": [document]}, tmp_path)
    monkeypatch.setattr(source_preparation.parse_plan, "configured_capabilities", _capabilities)

    async def fake_ocr(path, *, source_file):
        return source_ocr.OcrResult(status="complete", text=document["blocks"][0]["text"], quality="complete")

    monkeypatch.setattr(source_ocr, "transcribe_image", fake_ocr)
    row = _upload(wb_client, wb_subject, "exercise.jpg", (tmp_path / "exercise.jpg").read_bytes(), "image/jpeg", "assignment")
    async def unexpected_model(*args, **kwargs):
        raise AssertionError("unreviewed OCR must not start learning extraction")

    pending = _build(wb_subject, row["material_id"], monkeypatch, unexpected_model)
    withheld = _run_parent(wb_subject, pending["job"]["job_id"])
    assert withheld["status"] == "failed" and withheld["error"]["code"] == "workbench_quality_review_required"
    result = _build(wb_subject, row["material_id"], monkeypatch, _fake_window("EXERCISE_Q_FULL_TEXT"), allow_quality_review=True)
    final = _run_parent(wb_subject, result["job"]["job_id"])
    assert final["status"] == "completed", final
    projection = material_reader.source_blocks(wb_subject.subject_id, row["material_id"])
    assert projection["derived"] and projection["quality"] == "needs_review"
    assert projection["blocks"][0]["derived_from"]["kind"] == "image_ocr"
    question = study_index.read_index(wb_subject.subject_id)["questions"][0]
    assert "EXERCISE_Q_FULL_TEXT" in question["text"]
    detail = study_index.get_question_detail(wb_subject.subject_id, question["question_id"])
    assert detail["source_material"]["derived_source"] and detail["source_links"][0]["status"] == "current"
