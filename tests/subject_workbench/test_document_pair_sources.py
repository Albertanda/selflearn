"""DL-03-02 read-only source views preserve every physical unit."""

from __future__ import annotations

import io
import json
from pathlib import Path
import uuid

from PIL import Image
from pptx import Presentation
from pptx.util import Inches
import pymupdf

from deeptutor.subjects import material_reader, material_text, store, uploads
from tests.subject_workbench.test_document_pairs import (
    _materials,
    _pair,
    _pdf_bytes,
    _pptx_bytes,
    _release,
    _rev,
    _upload,
)


def _png() -> bytes:
    stream = io.BytesIO()
    Image.new("RGB", (64, 48), (30, 120, 210)).save(stream, format="PNG")
    return stream.getvalue()


def _image_pdf() -> bytes:
    document = pymupdf.open()
    first = document.new_page()
    first.insert_text((72, 72), "FIRST PAGE WITH TEXT")
    document.new_page()
    third = document.new_page()
    third.insert_image(pymupdf.Rect(72, 72, 240, 200), stream=_png())
    fourth = document.new_page()
    fourth.insert_text((72, 72), "FOURTH PAGE WITH TEXT")
    data = document.tobytes()
    document.close()
    return data


def _image_pptx() -> bytes:
    presentation = Presentation()
    first = presentation.slides.add_slide(presentation.slide_layouts[6])
    first.shapes.add_textbox(Inches(0.5), Inches(0.5), Inches(8), Inches(1)).text_frame.text = "SLIDE TEXT"
    second = presentation.slides.add_slide(presentation.slide_layouts[6])
    second.shapes.add_picture(io.BytesIO(_png()), Inches(1), Inches(1), width=Inches(2))
    third = presentation.slides.add_slide(presentation.slide_layouts[6])
    third.shapes.add_textbox(Inches(0.5), Inches(0.5), Inches(8), Inches(1)).text_frame.text = "HIDDEN SLIDE"
    third._element.set("show", "0")
    stream = io.BytesIO()
    presentation.save(stream)
    return stream.getvalue()


def _pair_image_sources(client, subject):
    rows = _upload(
        client,
        subject,
        [
            ("source.pdf", _image_pdf(), "application/pdf"),
            (
                "source.pptx",
                _image_pptx(),
                "application/vnd.openxmlformats-officedocument.presentationml.presentation",
            ),
        ],
    )
    by_name = {row["filename"]: row for row in _materials(client, subject)}
    _release(subject)
    pair = _pair(client, subject, by_name["source.pdf"]["material_id"], by_name["source.pptx"]["material_id"])
    assert pair.status_code == 201, pair.text
    return by_name, pair.json()


def test_source_views_keep_blank_image_hidden_and_missing_cache(wb_client, wb_subject, no_worker):
    by_name, document = _pair_image_sources(wb_client, wb_subject)
    jobs_before = wb_client.get(f"/api/v1/subjects/{wb_subject.subject_id}/jobs?limit=100").json()["items"]
    state_path = store.subject_data_path(wb_subject.subject_id, "document_pairs.json")
    before = state_path.read_bytes()
    response = wb_client.get(
        f"/api/v1/subjects/{wb_subject.subject_id}/document-pairs/{document['document_id']}/sources"
    )
    assert response.status_code == 200, response.text
    views = response.json()["sources"]
    pdf, pptx = views["pdf"], views["pptx"]
    assert pdf["total"] == 4 and pdf["unit_count"] == 4
    assert [row["physical_number"] for row in pdf["units"]] == [1, 2, 3, 4]
    assert [row["status"] for row in pdf["units"]] == [
        "not_recognized",
        "empty",
        "unprocessed",
        "not_recognized",
    ]
    assert pdf["units"][2]["source_facts"]["has_visual"] is True
    assert pdf["units"][0]["text_basis"] == "none"
    assert pdf["coverage"] == "complete"
    assert pptx["total"] == 3 and pptx["unit_count"] == 3
    assert [row["slide_order"] for row in pptx["units"]] == [1, 2, 3]
    assert pptx["units"][2]["hidden"] is True
    assert pptx["units"][0]["hidden"] is False
    assert all(row["unit_kind"] == "slide" for row in pptx["units"])
    assert len({row["unit_id"] for row in pdf["units"]} | {row["unit_id"] for row in pptx["units"]}) == 7
    assert state_path.read_bytes() == before
    jobs_after = wb_client.get(f"/api/v1/subjects/{wb_subject.subject_id}/jobs?limit=100").json()["items"]
    assert [row["job_id"] for row in jobs_after] == [row["job_id"] for row in jobs_before]

    # The full physical list is independent for the two sources: a PDF page
    # number is not used as a PPTX slide number or vice versa.
    assert {row["unit_kind"] for row in pdf["units"]} == {"page"}
    assert pdf["units"][0]["unit_id"].endswith("|page:1")
    assert pptx["units"][0]["unit_id"].endswith("|slide:ppt/slides/slide1.xml")


def test_candidate_and_adopted_text_are_separate(
    wb_client, wb_subject, no_worker, monkeypatch
):
    by_name, document = _pair_image_sources(wb_client, wb_subject)
    pdf_id = by_name["source.pdf"]["material_id"]
    _detail, record, _revision = material_reader.get_material(wb_subject.subject_id, pdf_id)
    projection = {
        "status": "available",
        "parser_signature": "test-parser-v1",
        "parse_revision": "parse_test",
        "quality_pages": [],
        "coverage": {"total": 4, "complete": True},
        "blocks": [
            {"id": "b1", "text": "CANDIDATE FIRST", "page": 1, "slide": None},
        ],
    }
    effective = {
        "status": "available",
        "text_revision": "txtrev_test",
        "effective_text_signature": "sig_test",
        "origin": "user_edit",
        "user_edited": True,
        "blocks": [
            {"id": "b1", "text": "ADOPTED FIRST", "page": 1, "slide": None},
        ],
    }

    monkeypatch.setattr(material_reader, "source_blocks", lambda *_a, **_k: projection)
    monkeypatch.setattr(material_text, "resolve_material_text", lambda *_a, **_k: effective)
    response = wb_client.get(
        f"/api/v1/subjects/{wb_subject.subject_id}/document-pairs/{document['document_id']}/sources"
    )
    assert response.status_code == 200, response.text
    first = response.json()["sources"]["pdf"]["units"][0]
    assert first["candidate_text"] == "CANDIDATE FIRST"
    assert first["adopted_text"] == "ADOPTED FIRST"
    assert first["text"] == "ADOPTED FIRST"
    assert first["text_basis"] == "adopted"
    assert first["status"] == "recognized"
    assert first["parse_revision"] == "parse_test"
    assert first["text_revision"] == "txtrev_test"


def test_source_change_invalidates_old_source_view(wb_client, wb_subject, no_worker):
    by_name, document = _pair_image_sources(wb_client, wb_subject)
    _detail, record, _revision = material_reader.get_material(
        wb_subject.subject_id, by_name["source.pdf"]["material_id"]
    )
    path = material_reader.resolve_material_file(wb_subject.subject_id, record)
    path.write_bytes(path.read_bytes() + b"\n% changed after pairing\n")
    response = wb_client.get(
        f"/api/v1/subjects/{wb_subject.subject_id}/document-pairs/{document['document_id']}/sources"
    )
    assert response.status_code == 200, response.text
    pdf = response.json()["sources"]["pdf"]
    assert pdf["available"] is False
    assert pdf["availability_reason"] == "source_changed"
    assert pdf["units"] == []
    # The second source remains independently readable.
    assert response.json()["sources"]["pptx"]["available"] is True
