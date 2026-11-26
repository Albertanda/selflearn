"""DQ-02-01: auditable real-pixel PDF/PPTX crops."""

from __future__ import annotations

import hashlib
from io import BytesIO
from pathlib import Path

from PIL import Image
import pymupdf
import pytest

from deeptutor.subjects import document_visual
from deeptutor.subjects.workbench_errors import WorkbenchError


def _pdf_source(path: Path, *, rotation: int = 0) -> bytes:
    document = pymupdf.open()
    page = document.new_page(width=400, height=300)
    page.draw_rect(pymupdf.Rect(40, 30, 220, 120), color=None, fill=(0.9, 0.1, 0.1))
    page.draw_rect(pymupdf.Rect(240, 160, 360, 260), color=None, fill=(0.1, 0.2, 0.9))
    page.insert_text((45, 20), "ORIGINAL REGION", fontsize=10)
    page.set_rotation(rotation)
    data = document.tobytes()
    document.close()
    path.write_bytes(data)
    return data


def _source_ref(data: bytes, *, material_id: str = "mat_pdf", kind: str = "page", number: int = 1) -> dict:
    return {"material_id": material_id, "source_sha256": hashlib.sha256(data).hexdigest(),
            "material_revision": "matrev_dq02", "unit_kind": kind, "physical_number": number}


def _center_pixel(data: bytes) -> tuple[int, int, int]:
    with Image.open(BytesIO(data)) as image:
        return image.convert("RGB").getpixel((image.width // 2, image.height // 2))


def test_pdf_crop_is_real_pixels_and_records_requested_actual_transform(tmp_path):
    source = tmp_path / "source.pdf"; data = _pdf_source(source)
    evidence = document_visual.render_region_evidence(
        source, source_ref=_source_ref(data), page=1, bbox=[0.10, 0.10, 0.55, 0.40],
        padding=0.01, role="suggested_region", include_full_context=True,
    )
    assert evidence["image_bytes"]
    assert evidence["requested_bbox"] == [0.10, 0.10, 0.55, 0.40]
    assert all(abs(a - b) < 1e-9 for a, b in zip(evidence["actual_bbox"], [0.09, 0.09, 0.56, 0.41]))
    assert evidence["source_ref"]["source_sha256"] == hashlib.sha256(data).hexdigest()
    assert evidence["full_image_hash"] == hashlib.sha256(evidence["full_image_bytes"]).hexdigest()
    assert evidence["crop_hash"] == hashlib.sha256(evidence["image_bytes"]).hexdigest()
    assert evidence["transform"]["kind"] == "pdf_page_clip"
    assert evidence["role"] == "suggested_region"
    red, green, blue = _center_pixel(evidence["image_bytes"])
    assert red > 150 and green < 90 and blue < 90


def test_pdf_rotated_page_keeps_source_rotation_and_pixel_evidence(tmp_path):
    source = tmp_path / "rotated.pdf"; data = _pdf_source(source, rotation=90)
    evidence = document_visual.render_region_evidence(
        source, source_ref=_source_ref(data), page=1, bbox=[0.1, 0.1, 0.9, 0.9],
        include_full_context=True,
    )
    assert evidence["transform"]["page_rotation"] == 90
    assert evidence["pixel_dimensions"]["width"] > 0
    assert evidence["full_image_hash"] == hashlib.sha256(evidence["full_image_bytes"]).hexdigest()
    assert evidence["crop_hash"] != evidence["full_image_hash"]


def _pptx_source(path: Path) -> bytes:
    from pptx import Presentation
    from pptx.dml.color import RGBColor
    deck = Presentation()
    colors = [RGBColor(220, 30, 30), RGBColor(20, 40, 210)]
    for index, color in enumerate(colors):
        slide = deck.slides.add_slide(deck.slide_layouts[6])
        fill = slide.background.fill; fill.solid(); fill.fore_color.rgb = RGBColor(245, 245, 240)
        shape = slide.shapes.add_shape(1, int(deck.slide_width * 0.15), int(deck.slide_height * 0.2),
                                       int(deck.slide_width * 0.4), int(deck.slide_height * 0.3))
        shape.fill.solid(); shape.fill.fore_color.rgb = color
        shape.line.fill.background()
    deck.slides[1]._element.set("show", "0")
    deck.save(path)
    return path.read_bytes()


def test_pptx_crop_is_cropped_after_sandboxed_full_slide_render(tmp_path):
    from deeptutor.services.parsing import pptx_page_preview
    if not pptx_page_preview.tool_status()["available"]:
        pytest.skip("sandboxed PPTX renderer unavailable")
    source = tmp_path / "source.pptx"; data = _pptx_source(source)
    evidence = document_visual.render_region_evidence(
        source, source_ref=_source_ref(data, material_id="mat_slide", kind="slide", number=1),
        page=1, bbox=[0.10, 0.15, 0.60, 0.55], padding=0.02, include_full_context=True,
    )
    assert evidence["transform"]["kind"] == "pptx_full_slide_crop"
    assert evidence["transform"]["crop_pixels"][2] > evidence["transform"]["crop_pixels"][0]
    assert evidence["full_image_hash"] == hashlib.sha256(evidence["full_image_bytes"]).hexdigest()
    assert evidence["crop_hash"] == hashlib.sha256(evidence["image_bytes"]).hexdigest()
    assert evidence["requested_bbox"] != evidence["actual_bbox"]
    red, green, blue = _center_pixel(evidence["image_bytes"])
    assert red > 120 and blue < 120
    assert evidence["role"] == "region"


def test_pptx_hidden_slide_order_and_slide_identity_are_preserved(tmp_path):
    from deeptutor.services.parsing import pptx_page_preview
    if not pptx_page_preview.tool_status()["available"]:
        pytest.skip("sandboxed PPTX renderer unavailable")
    source = tmp_path / "hidden.pptx"; data = _pptx_source(source)
    first = document_visual.render_region_evidence(
        source, source_ref=_source_ref(data, material_id="mat_slide", kind="slide", number=1),
        page=1, bbox=[0, 0, 1, 1], role="full_page",
    )
    second = document_visual.render_region_evidence(
        source, source_ref=_source_ref(data, material_id="mat_slide", kind="slide", number=2),
        page=2, bbox=[0.1, 0.15, 0.6, 0.55],
    )
    assert first["slide_id"] != second["slide_id"]
    assert second["transform"]["slide_order"] == 2
    assert second["transform"]["slide_hidden"] is True
    assert second["source_ref"]["slide_id"] == second["slide_id"]


def test_unavailable_sandbox_returns_typed_refusal_and_no_pixels(tmp_path, monkeypatch):
    from deeptutor.services.parsing import pptx_page_preview
    source = tmp_path / "refused.pptx"; data = _pptx_source(source)

    def refuse(*args, **kwargs):
        raise pptx_page_preview.PptxPreviewError("sandbox_unavailable", "no bwrap")
    monkeypatch.setattr(pptx_page_preview, "render_slides", refuse)
    with pytest.raises(WorkbenchError) as exc:
        document_visual.render_region_evidence(
            source, source_ref=_source_ref(data, material_id="mat_slide", kind="slide", number=1),
            page=1, bbox=[0.1, 0.1, 0.5, 0.5],
        )
    assert exc.value.code.value.endswith("parser_unavailable")


def test_crop_rejects_out_of_bounds_and_tiny_regions(tmp_path):
    source = tmp_path / "source.pdf"; data = _pdf_source(source)
    for bbox in ([0, 0, 1.1, 1], [0.5, 0.5, 0.5001, 0.5002], [0.5, 0.5, 0.4, 0.6]):
        with pytest.raises(WorkbenchError):
            document_visual.render_region_evidence(
                source, source_ref=_source_ref(data), page=1, bbox=bbox,
            )
