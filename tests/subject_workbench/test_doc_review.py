"""Independent DOC-R1 content, coverage and selection boundary regressions."""

from copy import deepcopy
import json
from pathlib import Path
import uuid

from pptx import Presentation
from pptx.util import Inches
import pymupdf
import pytest

from deeptutor.services.parsing import recognition_contracts as c
from deeptutor.services.parsing.recognition_normalize import normalize_blocks, table_text
from deeptutor.services.parsing.recognition_quality import (
    analyze_document,
    formula_symbol_conflicts,
)
from deeptutor.subjects import material_reader, material_text
from tests.subject_workbench.test_doc_state import (
    _engine_request,
    _material_record,
    _mineru_settings,
    _pdf_body,
    _text_only_settings,
    _write_cache,
    _write_pin,
)
from tests.subject_workbench.test_mat1_presentation import _release, _upload

EXAMPLES = json.loads(
    (
        Path(__file__).resolve().parents[2] / "plans/document-recognition-r1/examples.json"
    ).read_text()
)


def _upload_one(client, subject, kind, name, body):
    mime = "application/pdf" if name.endswith(".pdf") else "text/plain"
    result = _upload(client, subject, [(name, body, mime)], kind=kind)
    assert result.status_code == 202, result.text
    return result.json()["materials"][0]["material_id"]


def test_oversized_normalization_is_rejected_without_silent_truncation():
    with pytest.raises(c.RecognitionContractError):
        normalize_blocks([{"type": "text", "text": "x" * 2_000_001}], seed="test")


def test_ragged_table_preserves_short_rows():
    text, complete = table_text("<table><tr><td>A</td><td>B</td></tr><tr><td>C</td></tr></table>")
    assert complete
    assert "| C |  |" in text


def test_coverage_cannot_claim_complete_for_unprocessed_units():
    doc = deepcopy(EXAMPLES["ParseRevision"])
    doc["coverage"]["complete"] = True
    doc["artifact_sha256"] = c.artifact_digest(doc)
    with pytest.raises(c.RecognitionContractError, match="coverage"):
        c.validate_parse_revision(doc)


def test_blocks_cannot_reference_units_outside_declared_coverage():
    doc = deepcopy(EXAMPLES["ParseRevision"])
    doc["blocks"][0]["page"] = 999
    doc["artifact_sha256"] = c.artifact_digest(doc)
    with pytest.raises(c.RecognitionContractError):
        c.validate_parse_revision(doc)


def test_revision_total_text_limit_applies_across_blocks():
    doc = deepcopy(EXAMPLES["ParseRevision"])
    doc["blocks"][0]["text"] = "x" * 1_000_001
    more = deepcopy(doc["blocks"][0])
    more.update(block_id="second", order=1)
    doc["blocks"].append(more)
    doc["artifact_sha256"] = c.artifact_digest(doc)
    with pytest.raises(c.RecognitionContractError):
        c.validate_parse_revision(doc)


def test_unpaired_surrogate_has_controlled_persistence_error():
    doc = deepcopy(EXAMPLES["ParseRevision"])
    doc["blocks"][0]["text"] = "bad \ud800"
    with pytest.raises(c.RecognitionContractError):
        c.artifact_digest(doc)


def test_pinned_projection_rechecks_original_bytes(wb_client, wb_subject, no_worker):
    _text_only_settings()
    mid = _upload_one(wb_client, wb_subject, "textbook", "source.txt", b"OLD")
    _release(wb_subject)
    row = _material_record(wb_subject, mid)
    _write_pin(wb_subject, row, text="PINNED")
    material_reader.resolve_material_file(wb_subject.subject_id, row).write_text("EXTERNAL CHANGE")
    projection = material_reader.source_blocks(wb_subject.subject_id, mid)
    assert projection["status"] == "error"
    assert projection["selection_error"] == "workbench_doc_source_changed"


def test_incomplete_revision_without_seal_is_not_current(wb_client, wb_subject, no_worker):
    _text_only_settings()
    mid = _upload_one(wb_client, wb_subject, "textbook", "a.txt", b"A")
    _release(wb_subject)
    row = _material_record(wb_subject, mid)
    doc = _write_pin(wb_subject, row)
    from deeptutor.subjects import document_state

    (
        document_state.revision_dir(wb_subject.subject_id, mid, doc["parse_revision"])
        / "manifest.json"
    ).unlink(missing_ok=True)
    assert material_reader.source_blocks(wb_subject.subject_id, mid)["status"] == "error"


def test_manual_basis_does_not_follow_new_engine_cache(wb_client, wb_subject, no_worker):
    _text_only_settings()
    mid = _upload_one(wb_client, wb_subject, "ppt", "a.pdf", _pdf_body("ORIGINAL"))
    _release(wb_subject)
    row = _material_record(wb_subject, mid)
    source = material_reader.resolve_material_file(wb_subject.subject_id, row)
    _write_cache(
        wb_subject,
        source,
        signature=_engine_request()["parser_signature"],
        text="ORIGINAL",
        blocks=[{"type": "text", "text": "ORIGINAL", "page_idx": 0}],
    )
    base = material_text.resolve_material_text(wb_subject.subject_id, mid)
    material_text.save_material_text(
        wb_subject.subject_id,
        mid,
        request_id=str(uuid.uuid4()),
        expected_text_revision=base["text_revision"],
        expected_material_revision=row["revision"],
        base_signature=base["effective_text_signature"],
        blocks=[{"id": base["blocks"][0]["id"], "text": "MANUAL"}],
    )
    before = material_text.resolve_material_text(wb_subject.subject_id, mid)
    _mineru_settings()
    desired = material_reader._desired_parse()
    _write_cache(
        wb_subject,
        source,
        signature=desired["signature"],
        text="DIFFERENT CACHE \ufffd\ufffd\ufffd",
        blocks=[{"type": "text", "text": "DIFFERENT CACHE \ufffd\ufffd\ufffd", "page_idx": 0}],
        engine="mineru",
    )
    after = material_text.resolve_material_text(wb_subject.subject_id, mid)
    assert after["effective_text_signature"] == before["effective_text_signature"]
    assert after["document_recognition"]["actual_engine"] == "text_only"


def test_grouped_pptx_content_is_not_a_blank_slide(tmp_path):
    p = Presentation()
    slide = p.slides.add_slide(p.slide_layouts[6])
    group = slide.shapes.add_group_shape()
    shape = group.shapes.add_textbox(Inches(1), Inches(1), Inches(2), Inches(1))
    shape.text = "SOURCE TEXT"
    path = tmp_path / "group.pptx"
    p.save(path)
    report = analyze_document(path, [])
    assert report["coverage"]["units"][0]["state"] == "failed"
    assert not report["coverage"]["complete"]


def test_missing_pdf_visual_content_requires_review(tmp_path):
    p = pymupdf.open()
    page = p.new_page()
    page.insert_text((72, 72), "Readable text")
    pix = pymupdf.Pixmap(pymupdf.csRGB, pymupdf.IRect(0, 0, 4, 4))
    pix.clear_with(0x336699)
    page.insert_image(pymupdf.Rect(72, 100, 200, 200), stream=pix.tobytes("png"))
    path = tmp_path / "image.pdf"
    p.save(path)
    p.close()
    blocks = normalize_blocks(
        [{"type": "text", "text": "Readable text", "page_idx": 0}], seed="test"
    ).blocks
    report = analyze_document(path, blocks)
    assert report["quality"] == "needs_review"
    assert any(i["code"] == "unprocessed_visual" for i in report["issues"])


@pytest.mark.parametrize(("base", "candidate"), [("$αu_t$", "$a u_t$"), ("$a-b+c$", "$a+b-c$")])
def test_native_greek_and_sign_position_conflicts_are_reported(base, candidate):
    assert formula_symbol_conflicts(base, candidate)


def test_equivalent_script_bracing_is_not_a_formula_conflict():
    assert formula_symbol_conflicts("$u_t + u^2$", "$u_{t}+u^{2}$") == []


def test_mineru_pptx_page_idx_is_a_slide():
    row = normalize_blocks(
        [{"type": "text", "text": "slide", "page_idx": 2}], seed="test", default_unit="slide"
    ).blocks[0]
    assert (row["page"], row["slide"]) == (None, 3)


def test_manual_status_remains_readable_when_original_is_missing(wb_client, wb_subject, no_worker):
    _text_only_settings()
    mid = _upload_one(wb_client, wb_subject, "textbook", "a.txt", b"ORIGINAL")
    _release(wb_subject)
    row = _material_record(wb_subject, mid)
    base = material_text.resolve_material_text(wb_subject.subject_id, mid)
    material_text.save_material_text(
        wb_subject.subject_id,
        mid,
        request_id=str(uuid.uuid4()),
        expected_text_revision=base["text_revision"],
        expected_material_revision=row["revision"],
        base_signature=base["effective_text_signature"],
        blocks=[{"id": base["blocks"][0]["id"], "text": "MANUAL"}],
    )
    material_reader.resolve_material_file(wb_subject.subject_id, row).unlink()
    status = material_reader.document_status(wb_subject.subject_id, mid)
    assert status["has_manual_text"]
    assert status["status"] == "error"


def test_inconsistent_engine_backend_is_rejected():
    request = deepcopy(EXAMPLES["EngineRequest"])
    request["engine"] = "text_only"
    with pytest.raises(c.RecognitionContractError):
        c.validate_engine_request(request)


def test_wide_table_is_rejected_without_discarding_columns():
    raw = "<table><tr>" + "".join(f"<td>{n}</td>" for n in range(201)) + "</tr></table>"
    with pytest.raises(c.RecognitionContractError):
        table_text(raw)


def test_frozen_mineru_signature_mismatch_is_rejected(monkeypatch):
    from deeptutor.services.parsing.engines.mineru import engine
    from deeptutor.services.parsing.engines.mineru.config import MinerUConfig
    from deeptutor.services.parsing.types import ParserError

    monkeypatch.setattr(
        engine, "resolve_mineru_config_readonly", lambda: MinerUConfig(mode="cloud")
    )
    with pytest.raises(ParserError, match="configuration has changed"):
        engine.MinerUParser().resolve_config_override(EXAMPLES["EngineRequest"])


def test_capabilities_missing_settings_are_read_only(wb_runtime, monkeypatch):
    from deeptutor.services.config import runtime_settings
    from deeptutor.services.parsing import service

    path = runtime_settings.get_runtime_settings_service().path_for(
        runtime_settings.DOCUMENT_PARSING_SETTINGS_NAME
    )
    path.unlink(missing_ok=True)

    def forbidden():
        pytest.fail("capability GET must not create or migrate settings")

    monkeypatch.setattr(service, "load_document_parsing_settings", forbidden)
    result = service.ParseService().document_capabilities()
    assert result["engine"] == "text_only"
    assert not path.exists()
