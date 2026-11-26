"""Independent content-probe regressions using only generated local files."""

import asyncio
import hashlib
from pathlib import Path

from PIL import Image
import pymupdf

from deeptutor.subjects import material_catalog, material_reader, source_ocr, source_preparation
from deeptutor.subjects.learning import parse_plan
from tests.subject_learning.test_sl_02_04 import (
    _reset_uploads as _reset_uploads,
)
from tests.subject_learning.test_sl_02_04 import (
    _upload,
)
from tests.subject_learning.test_sl_02_04 import (
    client as client,
)
from tests.subject_learning.test_sl_02_04 import (
    no_worker as no_worker,
)
from tests.subject_learning.test_sl_02_04 import (
    runtime as runtime,
)
from tests.subject_learning.test_sl_02_04 import (
    subject as subject,
)


def _text_capabilities() -> dict:
    request = {"engine": "text_only", "backend_mode": "builtin", "model_version": None}
    return {
        "desired_engine_request": request,
        "options": [{"option_id": "text_only", "request": request, "formats": [".txt", ".pdf"], "available": True}],
        "visual_remediation": {"available": False, "models": []},
    }


def test_vector_only_pdf_requires_configured_ocr(tmp_path: Path) -> None:
    path = tmp_path / "vector.pdf"
    with pymupdf.open() as document:
        page = document.new_page()
        page.draw_rect(pymupdf.Rect(50, 50, 250, 250))
        document.save(path)
    decision = parse_plan.build_parse_plan(path, capabilities=_text_capabilities())
    assert decision["status"] == "blocked_configuration", decision
    assert decision["reason"] == "ocr_required"


def test_utf16_bom_is_valid_unicode_text(tmp_path: Path) -> None:
    path = tmp_path / "unicode.txt"
    path.write_bytes("Café 不适用，除非 x <= 2".encode("utf-16"))
    decision = parse_plan.build_parse_plan(path, capabilities=_text_capabilities())
    assert decision["status"] == "ready", decision
    assert decision["probe"]["content_probe"]["text_layer"] == "present"


def test_pdf_with_spoofed_text_suffix_is_not_native_text(tmp_path: Path) -> None:
    path = tmp_path / "not-text.txt"
    with pymupdf.open() as document:
        page = document.new_page()
        page.insert_text((72, 72), "A real PDF, not a text source")
        path.write_bytes(document.tobytes())
    decision = parse_plan.build_parse_plan(path, capabilities=_text_capabilities())
    assert decision["status"] == "invalid_source", decision


def test_sample_does_not_hide_unsampled_scan_page(tmp_path: Path) -> None:
    path = tmp_path / "unsampled.pdf"
    image = tmp_path / "scan.png"
    Image.new("RGB", (16, 16), (50, 90, 130)).save(image)
    with pymupdf.open() as document:
        for index in range(5):
            page = document.new_page()
            if index == 1:
                page.insert_image(page.rect, filename=str(image))
            else:
                page.insert_text((72, 72), "Native content with sufficient text")
        document.save(path)
    probe = parse_plan.probe_source(path)
    assert probe.text_layer == "mixed", probe
    assert probe.ocr_needed is True


def test_probe_limit_preserves_unknown_visual_coverage(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr(parse_plan, "MAX_PROBE_PAGES", 3)
    path = tmp_path / "bounded.pdf"
    with pymupdf.open() as document:
        for _index in range(9):
            page = document.new_page()
            page.insert_text((72, 72), "Native text in the inspected units")
        document.save(path)
    probe = parse_plan.probe_source(path)
    assert probe.estimated_units == 9
    assert probe.sampled_units < probe.estimated_units
    assert probe.text_layer != "present"
    assert probe.image_units is None
    assert probe.ocr_needed is True


def test_invalid_image_never_calls_ocr_before_plan(tmp_path: Path, monkeypatch) -> None:
    source = tmp_path / "broken.png"
    source.write_bytes(b"this is not an image")
    record = {"material_id": "mat_review", "filename": source.name, "revision": "r1",
              "sha256": hashlib.sha256(source.read_bytes()).hexdigest()}
    monkeypatch.setattr(source_preparation, "_verify_unchanged", lambda *_: source)
    monkeypatch.setattr(parse_plan, "configured_capabilities", _text_capabilities)
    calls = []
    async def forbidden(*args, **kwargs):
        calls.append(True)
        raise AssertionError("invalid bytes must be rejected before model invocation")
    monkeypatch.setattr(source_ocr, "ensure_ocr_artifact", forbidden)
    result = asyncio.run(source_preparation._prepare_one("review-subject", record))
    assert result["state"] == "failed"
    assert result["reason"] == "invalid_source"
    assert calls == []


def test_utf16_preview_and_preparation_use_same_readonly_text(client, subject, no_worker):
    text = "Café 不适用，除非 x <= 2\nUnicode 原文应保留"
    upload = _upload(client, subject, body=text.encode("utf-16"), name="review-unicode.txt")
    material_id = upload["materials"][0]["material_id"]
    projection = material_reader.source_blocks(subject.subject_id, material_id)
    assert projection["status"] == "available"
    assert text in "\n".join(block["text"] for block in projection["blocks"])
    record = material_catalog.find_material(subject.subject_id, material_id)[0]
    result = asyncio.run(source_preparation._prepare_one(subject.subject_id, record))
    assert result["state"] == "ready", result
    preview = client.get(f"/api/v1/subjects/{subject.subject_id}/materials/{material_id}/text-preview")
    assert preview.status_code == 200
    assert "Café" in preview.text and "不适用" in preview.text
