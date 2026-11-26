"""Final-stage skip/zero-send behaviour through actual parent workers."""
from __future__ import annotations

import asyncio
from io import BytesIO

import pytest

from deeptutor.subjects import document_auto_repair as auto
from deeptutor.subjects import document_recognition, document_state, workbench_jobs
from tests.subject_workbench.test_doc_recognition import _fake_parse, _text_only_settings
from tests.subject_workbench.test_doc_visual import _pdf_pages, _upload_one
from tests.subject_workbench.test_f04_policy import wb_client as _client_fixture
from tests.subject_workbench.test_f04_review import _create


@pytest.fixture
def wb_client(request):
    return request.getfixturevalue("_client_fixture")


@pytest.mark.parametrize("broken,expected", [(True, "skipped"), (False, "not_needed")])
def test_parent_without_vision_keeps_primary_and_creates_no_child(
    wb_client, wb_subject, no_worker, monkeypatch, broken, expected
):
    _text_only_settings()
    monkeypatch.setattr(auto, "_model_ref", lambda: None)
    mid = _upload_one(wb_client, wb_subject, name="biology.pdf", body=_pdf_pages(1), mime="application/pdf")
    # The clean parse must cover the actual source page as well as contain valid glyphs.
    text = "Cell division \ufffd" if broken else "PAGE 1 ORIGINAL"
    _fake_parse(monkeypatch, [{"type": "text", "text": text, "page_idx": 0}])
    made = _create(wb_subject, mid, enabled=True)
    asyncio.run(document_recognition.run_document_parse_job(wb_subject.subject_id, made["job"]["job_id"]))
    parent = workbench_jobs.read_job(wb_subject.subject_id, made["job"]["job_id"])
    dto = parent["metadata"]["auto_repair"]
    assert parent["status"] == "completed"
    assert dto["status"] == expected
    assert dto["reason"] == ("vision_model_unavailable" if broken else "no_repairable_problem_pages")
    primary = document_state.read_parse_revision(wb_subject.subject_id, mid, dto["primary_parse_revision"])
    assert any(text in row["text"] for row in primary["blocks"])
    assert not workbench_jobs.list_job_records(wb_subject.subject_id, kind="document_visual")
    assert dto["repair_job_id"] is None


def test_pptx_parent_keeps_text_and_skips_unavailable_page_renderer(
    wb_client, wb_subject, no_worker, monkeypatch
):
    from pptx import Presentation
    from pptx.util import Inches

    _text_only_settings()
    p = Presentation()
    slide = p.slides.add_slide(p.slide_layouts[6])
    slide.shapes.add_textbox(Inches(1), Inches(1), Inches(6), Inches(1)).text = "Accounting: assets \ufffd"
    buf = BytesIO()
    p.save(buf)
    mid = _upload_one(wb_client, wb_subject, name="accounting.pptx", body=buf.getvalue(),
                      mime="application/vnd.openxmlformats-officedocument.presentationml.presentation")
    _fake_parse(monkeypatch, [{"type": "text", "text": "Accounting: assets \ufffd", "page_idx": 0}])
    made = _create(wb_subject, mid, enabled=True)
    asyncio.run(document_recognition.run_document_parse_job(wb_subject.subject_id, made["job"]["job_id"]))
    parent = workbench_jobs.read_job(wb_subject.subject_id, made["job"]["job_id"])
    dto = parent["metadata"]["auto_repair"]
    assert parent["status"] == "completed"
    assert dto["status"] == "skipped"
    assert dto["reason"] == "original_page_renderer_unavailable"
    primary = document_state.read_parse_revision(wb_subject.subject_id, mid, dto["primary_parse_revision"])
    assert any("Accounting: assets" in row["text"] for row in primary["blocks"])
    assert not workbench_jobs.list_job_records(wb_subject.subject_id, kind="document_visual")
