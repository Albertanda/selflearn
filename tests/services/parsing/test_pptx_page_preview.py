"""DL-04-03 sandboxed PPTX preview boundary tests."""

from __future__ import annotations

import hashlib
from pathlib import Path
import shutil

import pytest

from deeptutor.services.parsing import pptx_page_preview as preview

FIXTURE = Path(__file__).resolve().parents[3] / "web/e2e/fixtures/document-pairs/lecture.pptx"


def test_order_checker_rejects_swaps_and_ambiguity():
    a, b = "SLPROOF" + "A"*32, "SLPROOF" + "B"*32
    preview._verify_export_markers([a,b],["image caption " + a,b])
    for pages in ([b,a],[a,a],[a], [a+b,b]):
        with pytest.raises(preview.PptxPreviewError):
            preview._verify_export_markers([a,b],pages)


def test_hash_mismatch_is_rejected_before_any_render(tmp_path):
    with pytest.raises(preview.PptxPreviewError) as exc:
        preview.render_slides(FIXTURE, expected_sha256="0" * 64, output_root=tmp_path)
    assert exc.value.code == "source_changed"


def test_missing_sandbox_is_a_typed_refusal(monkeypatch, tmp_path):
    monkeypatch.setattr(preview.shutil, "which", lambda name: None)
    with pytest.raises(preview.PptxPreviewError) as exc:
        preview.render_slides(FIXTURE, expected_sha256=hashlib.sha256(FIXTURE.read_bytes()).hexdigest(),
                              output_root=tmp_path)
    assert exc.value.code == "sandbox_unavailable"


def test_sandbox_success_checks_count_order_and_pixels(tmp_path):
    if not preview.tool_status()["available"]:
        pytest.skip("sandboxed renderer tools are not installed")
    result = preview.render_slides(
        FIXTURE, expected_sha256=hashlib.sha256(FIXTURE.read_bytes()).hexdigest(), output_root=tmp_path,
    )
    assert result["slide_count"] >= 2
    assert result["order_verified"] is True
    assert len(result["slides"]) == result["slide_count"]
    assert all(len(image) > 100 for image in result["slides"])
    assert result["pdf_sha256"]
    assert not any(tmp_path.iterdir())


def test_image_only_and_hidden_slides_have_verifiable_order_and_unchanged_source(tmp_path):
    from pptx import Presentation
    from PIL import Image
    from io import BytesIO
    image=tmp_path/"source.png"; Image.new("RGB",(320,180),(40,80,130)).save(image)
    deck=Presentation()
    for _ in range(2):
        slide=deck.slides.add_slide(deck.slide_layouts[6])
        slide.shapes.add_picture(str(image),0,0,width=deck.slide_width,height=deck.slide_height)
    deck.slides[1]._element.set("show","0")
    path=tmp_path/"pictures.pptx";deck.save(path);sha=hashlib.sha256(path.read_bytes()).hexdigest()
    result=preview.render_slides(path,expected_sha256=sha,output_root=tmp_path/"preview")
    assert result["order_verified"] and len(result["slides"])==2
    assert len(set(result["slide_ids"]))==2
    assert hashlib.sha256(path.read_bytes()).hexdigest()==sha
    for data in result["slides"]:
        rendered=Image.open(BytesIO(data)).convert("RGB")
        assert abs(rendered.width/rendered.height - deck.slide_width/deck.slide_height)<0.01
        # The proof strip is absent: the source picture fills the exported canvas.
        assert all(abs(a-b)<8 for a,b in zip(rendered.getpixel((rendered.width//2,rendered.height-3)),(40,80,130)))
