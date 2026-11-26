"""Independent TEXT1 first-build, edited-image and commit-boundary regressions."""
import asyncio
import json
import uuid

import pymupdf
import pytest

from deeptutor.subjects import (
    material_manifest,
    material_text,
    store,
    workbench_indexing,
    workbench_jobs,
)
from deeptutor.subjects.errors import StorageCorruptError
from deeptutor.subjects.workbench_errors import WorkbenchCode, WorkbenchError
from tests.phase1.helpers import FakeEmbeddingClient
from tests.subject_workbench.test_text1_retrieval import _install_embedding
from tests.subject_workbench.test_text1_revisions import _preview, _release, _upload


def _save(subject, row, preview, text):
    return material_text.save_material_text(subject.subject_id, row["material_id"],
        request_id=str(uuid.uuid4()), expected_text_revision=preview["text_revision"],
        expected_material_revision=row["revision"], base_signature=preview["effective_text_signature"],
        blocks=[{"id": preview["blocks"][0]["id"], "text": text}])


def test_edited_jpg_loader_never_uses_vision(wb_runtime, tmp_path, monkeypatch):
    from deeptutor.services.rag.pipelines.llamaindex.document_loader import LlamaIndexDocumentLoader
    image = tmp_path / "homework.jpg"
    image.write_bytes(b"no-image-decode-needed")
    async def forbidden(*args, **kwargs):
        pytest.fail("edited JPG must bypass original-image OCR")
    monkeypatch.setattr(LlamaIndexDocumentLoader, "_index_images", forbidden)
    docs = asyncio.run(LlamaIndexDocumentLoader().load([str(image)], effective_texts={
        image.name: {"skip_parse": True, "edited": True, "text": "USER CORRECTED FORMULA",
                     "material_id": "mat_test", "text_revision": "txtrev_test"}}))
    assert len(docs) == 1
    assert docs[0].text == "USER CORRECTED FORMULA"
    assert docs[0].metadata["text_revision"] == "txtrev_test"


def test_first_pdf_index_succeeds_without_preexisting_parse_cache(wb_client, wb_subject, no_worker, monkeypatch):
    _install_embedding(monkeypatch, FakeEmbeddingClient(dimensions=8))
    doc = pymupdf.open()
    page = doc.new_page()
    page.insert_text((72, 72), "FRESH PDF FORMULA")
    rows = _upload(wb_client, wb_subject, [("fresh.pdf", doc.tobytes(), "application/pdf")])
    doc.close()
    from tests.subject_workbench.sd06_helpers import queue_retrieval
    prepared = workbench_jobs.list_job_records(wb_subject.subject_id, kind='document_prepare')[0]
    job = queue_retrieval(wb_subject.subject_id, {'job':prepared})['job']
    asyncio.run(workbench_indexing.run_index_job(wb_subject.subject_id, job["job_id"]))
    final = workbench_jobs.read_job(wb_subject.subject_id, job["job_id"])
    assert final["status"] == "completed", final


def test_receipt_failure_does_not_commit_text_pointer(wb_client, wb_subject, no_worker, monkeypatch):
    row = _upload(wb_client, wb_subject, [("a.txt", b"OLD", "text/plain")])[0]
    _release(wb_subject)
    base = _preview(wb_client, wb_subject, row["material_id"])
    def fail(*args, **kwargs):
        raise OSError("synthetic receipt failure")
    monkeypatch.setattr(material_text, "_remember", fail)
    with pytest.raises(OSError):
        _save(wb_subject, row, base, "NEW")
    current = _preview(wb_client, wb_subject, row["material_id"])
    assert current["text_revision"] == base["text_revision"]
    assert current["blocks"][0]["text"] == "OLD"


def test_project_limit_is_for_whole_request(wb_client, wb_subject, no_worker, monkeypatch):
    from tests.subject_workbench.test_mat1_presentation import _create_item
    rows = _upload(wb_client, wb_subject, [("a.txt", b"A", "text/plain"), ("b.txt", b"B", "text/plain")])
    _release(wb_subject)
    created = _create_item(wb_client, wb_subject, kind="textbook", title="group", note="",
                           ids=[row["material_id"] for row in rows]).json()["item"]
    from deeptutor.subjects import material_preview
    preview = material_preview.full_item_preview(wb_subject.subject_id, created["item_id"])
    monkeypatch.setattr(material_text, "MAX_CODEPOINTS", 20)
    members = []
    for row, section in zip(rows, preview["sections"]):
        members.append({"material_id": row["material_id"], "expected_material_revision": row["revision"],
            "expected_text_revision": section["text_revision"], "base_signature": section["effective_text_signature"],
            "blocks": [{"id": section["blocks"][0]["id"], "text": "Z" * 15}]})
    with pytest.raises(WorkbenchError) as caught:
        material_text.save_item_text(wb_subject.subject_id, created["item_id"],
            request_id=str(uuid.uuid4()), expected_item_revision=created["revision"],
            expected_preview_revision=preview["preview_revision"], members=members)
    assert caught.value.code == WorkbenchCode.INVALID_INPUT
    assert material_text.read_state(wb_subject.subject_id)["materials"] == {}


def test_corrupt_text_state_cannot_authorize_legacy_vectors(wb_client, wb_subject, no_worker):
    from deeptutor.services.rag.service import RAGService
    row = _upload(wb_client, wb_subject, [("a.txt", b"A", "text/plain")])[0]
    _release(wb_subject)
    kb = store.subject_dir(wb_subject.subject_id) / "knowledge_bases" / "textbook-kb"
    state = material_manifest.load_index_state(kb, subject_id=wb_subject.subject_id, kb_name="textbook-kb")
    state = dict(state or {})
    state.update(status="ready")
    state.pop("text_set_digest", None)
    material_manifest.save_index_state(kb, state)
    material_text.state_path(wb_subject.subject_id).write_text("{broken")
    assert RAGService(kb_base_dir=str(kb.parent))._subject_text_stale("textbook-kb") is not None


def test_long_edited_blocks_still_have_bounded_study_windows():
    from deeptutor.subjects import study_extract
    blocks = [{"id": "edit_a", "text": "x" * 18000, "page": None}]
    windows = study_extract.plan_material_windows(blocks, context_window=1_000_000, max_tokens=4096)
    assert all(window["source_chars"] <= study_extract.MAX_WINDOW_CHARS for window in windows)
    assert "".join(b["text"] for w in windows for b in w["blocks"]) == blocks[0]["text"]


def test_revision_document_must_match_requested_identity(wb_client, wb_subject, no_worker):
    row = _upload(wb_client, wb_subject, [("a.txt", b"A", "text/plain")])[0]
    _release(wb_subject)
    base = _preview(wb_client, wb_subject, row["material_id"])
    saved = _save(wb_subject, row, base, "NEW")
    source = material_text._revision_path(wb_subject.subject_id, row["material_id"], saved["text_revision"])
    wrong = material_text._revision_path(wb_subject.subject_id, row["material_id"], "txtrev_other")
    wrong.write_bytes(source.read_bytes())
    with pytest.raises(StorageCorruptError, match="正文版本与请求身份不一致"):
        material_text.read_revision(wb_subject.subject_id, row["material_id"], "txtrev_other")


def test_current_user_revision_remains_editable_without_parse_cache(wb_client, wb_subject, no_worker, monkeypatch):
    row = _upload(wb_client, wb_subject, [("a.txt", b"A", "text/plain")])[0]
    _release(wb_subject)
    base = _preview(wb_client, wb_subject, row["material_id"])
    _save(wb_subject, row, base, "FIRST")
    original = material_text._auto_text
    def unavailable(*args, **kwargs):
        auto = original(*args, **kwargs)
        return {**auto, "status": "unavailable", "blocks": [], "text": "", "quality": "unavailable"}
    monkeypatch.setattr(material_text, "_auto_text", unavailable)
    current = _preview(wb_client, wb_subject, row["material_id"])
    assert current["edit_available"]
    saved = _save(wb_subject, row, current, "SECOND")
    assert saved["user_edited"]
    assert _preview(wb_client, wb_subject, row["material_id"])["blocks"][0]["text"] == "SECOND"


def test_empty_live_text_set_blocks_ready_vectors(wb_runtime, tmp_path, monkeypatch):
    from deeptutor.services.rag.service import RAGService
    kb = tmp_path / "some-subject" / "knowledge_bases" / "kb"
    kb.mkdir(parents=True)
    (kb / "subject_index_state.json").write_text("{}")
    monkeypatch.setattr(material_manifest, "load_index_state", lambda *a, **k:
        {"subject_id": "some-subject", "status": "ready", "text_set_digest": "old"})
    monkeypatch.setattr(material_text, "text_set_digest_for_kb", lambda *a: None)
    assert RAGService(kb_base_dir=str(kb.parent))._subject_text_stale("kb") is not None


def test_noop_save_does_not_create_orphan_revisions(wb_client, wb_subject, no_worker):
    row = _upload(wb_client, wb_subject, [("a.txt", b"OLD", "text/plain")])[0]
    _release(wb_subject)
    base = _preview(wb_client, wb_subject, row["material_id"])
    _save(wb_subject, row, base, "OLD")
    assert not list(material_text.revisions_root(wb_subject.subject_id).rglob("*.json"))


def test_long_edited_window_anchors_preserve_absolute_offsets(wb_client, wb_subject, no_worker, monkeypatch):
    from deeptutor.subjects import study_extract, study_index
    from tests.subject_workbench.test_text1_study import _fake_model
    row = _upload(wb_client, wb_subject, [("a.txt", b"A", "text/plain")])[0]
    _release(wb_subject)
    base = _preview(wb_client, wb_subject, row["material_id"])
    text = "same Q" + "x" * 7993 + "same Q" + "y" * 1000
    _save(wb_subject, row, base, text)
    _fake_model(monkeypatch)
    async def fake(window, **kwargs):
        assert window["source_chars"] <= study_extract.MAX_WINDOW_CHARS
        block = window["blocks"][0]
        questions = []
        if "same Q" in block["text"]:
            questions = [{"number": "1", "text": "same Q",
                "source_refs": [{"block_id": block["id"], "quote": "same Q"}],
                "concept_names": [], "question_type": None, "source_answer": None,
                "source_analysis": None, "extraction_status": "complete"}]
        return {"concepts": [], "questions": questions, "relations": [], "exam_signals": []}
    monkeypatch.setattr(study_extract, "_request_window", fake)
    created = study_index.create_build_job(wb_subject.subject_id, material_ids=[row["material_id"]],
        expected_revision=study_index.get_status(wb_subject.subject_id)["revision"],
        request_id=str(uuid.uuid4()), background_tasks=None)
    asyncio.run(study_index.run_study_job(wb_subject.subject_id, created["job"]["job_id"]))
    index = study_index.read_index(wb_subject.subject_id)
    assert len(index["questions"]) == 2
    assert sorted(q["source_refs"][0]["char_range"]["start"] for q in index["questions"]) == [0, 7999]


def test_long_edited_block_drops_context_that_would_exceed_window():
    from deeptutor.subjects.study_extract import MAX_WINDOW_CHARS, plan_material_windows

    blocks = [
        {"id": "short", "text": "preceding context"},
        {"id": "long", "text": "x" * (MAX_WINDOW_CHARS + 123)},
    ]
    windows = plan_material_windows(blocks, context_window=None, max_tokens=4096)
    assert all(window["source_chars"] <= MAX_WINDOW_CHARS for window in windows)
    assert "".join(block["text"] for window in windows for block in window["blocks"]) == "".join(block["text"] for block in blocks)
