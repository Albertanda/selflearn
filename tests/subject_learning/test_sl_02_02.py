"""SL-02-02: content/capability parse plans and explicit blocked reasons."""

from __future__ import annotations

import json
from pathlib import Path

from docx import Document
from openpyxl import Workbook
from PIL import Image
from pptx import Presentation
from pptx.util import Inches
import pymupdf

from deeptutor.subjects.learning import parse_plan
from deeptutor.subjects.learning.contracts import validate_parse_plan

TEXT_FORMATS = [
    ".pdf", ".docx", ".pptx", ".xlsx", ".txt", ".md", ".csv", ".json",
    ".png", ".jpg", ".jpeg",
]


def _request(engine: str, mode: str, model: str | None, *, is_ocr: bool = False) -> dict:
    return {
        "engine": engine,
        "backend_mode": mode,
        "model_version": model,
        "language": "auto",
        "is_ocr": is_ocr,
        "enable_formula": True,
        "enable_table": True,
        "parser_signature": "a" * 64,
        "adapter_version": "adapter-v1",
        "normalizer_version": "normalizer-v1",
        "quality_version": "doc-quality-v1",
    }


def _capabilities(
    *,
    desired: dict | None = None,
    text_ready: bool = True,
    visual_ready: bool = True,
    include_cloud: bool = True,
) -> dict:
    text = {
        "option_id": "text_only",
        "request": _request("text_only", "builtin", None),
        "formats": list(TEXT_FORMATS),
        "available": text_ready,
        "reason": "" if text_ready else "not_configured",
    }
    cloud = {
        "option_id": "mineru_cloud_vlm",
        "request": _request("mineru", "cloud", "vlm", is_ocr=True)
        | {"api_key": "SHOULD_NOT_LEAK"},
        "formats": [".pdf", ".pptx"],
        "available": True,
        "reason": "",
    }
    local = {
        "option_id": "mineru_local_pipeline",
        "request": _request("mineru", "local", "pipeline"),
        "formats": [".pdf"],
        "available": True,
        "reason": "",
    }
    options = [text, local]
    if include_cloud:
        options.insert(1, cloud)
    if desired is None:
        desired = text["request"]
    return {
        "options": options,
        "desired_engine_request": desired,
        "visual_remediation": {
            "available": visual_ready,
            "reason": "" if visual_ready else "vision_not_configured",
            "models": [
                {
                    "model_name": "fixture-vlm",
                    "model": "fixture-vlm",
                    "availability": {"available": visual_ready, "reason": ""},
                }
            ]
            if visual_ready
            else [],
        },
    }


def _png(path: Path, color: tuple[int, int, int] = (40, 80, 120)) -> Path:
    Image.new("RGB", (64, 48), color).save(path)
    return path


def _pdf(path: Path, pages: int = 2, *, image_only: bool = False) -> Path:
    document = pymupdf.open()
    for index in range(pages):
        page = document.new_page()
        if not image_only:
            page.insert_text((72, 72), f"Native page {index + 1} with text layer.")
        pixmap = pymupdf.Pixmap(pymupdf.csRGB, pymupdf.IRect(0, 0, 8, 8))
        pixmap.clear_with(0x336699)
        page.insert_image(pymupdf.Rect(50, 120, 160, 200), stream=pixmap.tobytes("png"))
        pixmap = None
    document.save(path)
    document.close()
    return path


def _mixed_pdf(path: Path) -> Path:
    document = pymupdf.open()
    first = document.new_page()
    first.insert_text((72, 72), "A page with a real text layer.")
    first.insert_image(pymupdf.Rect(50, 120, 160, 200), stream=_png_bytes())
    second = document.new_page()
    second.insert_image(second.rect, stream=_png_bytes())
    document.save(path)
    document.close()
    return path


def _png_bytes() -> bytes:
    from io import BytesIO

    buffer = BytesIO()
    Image.new("RGB", (32, 32), (10, 20, 30)).save(buffer, format="PNG")
    return buffer.getvalue()


def test_native_pdf_uses_configured_text_engine(tmp_path: Path) -> None:
    source = _pdf(tmp_path / "native.pdf", 3)
    decision = parse_plan.build_parse_plan(source, capabilities=_capabilities())
    assert decision["status"] == "ready", decision
    plan = validate_parse_plan(decision["plan"])
    assert plan["selected_engine"] == "text_only"
    assert plan["source_signature"]["suffix"] == ".pdf"
    assert plan["content_probe"] == {
        "text_layer": "present",
        "image_units": 3,
        "sampled_units": 3,
        "ocr_needed": False,
    }
    assert plan["estimated_units"] == 3
    assert plan["fallback_policy"] == "none"
    assert next(row for row in decision["candidates"] if row["selected"])["option_id"] == "text_only"


def test_scanned_pdf_blocks_without_ocr_and_never_chooses_paid_fallback(tmp_path: Path) -> None:
    source = _pdf(tmp_path / "scan.pdf", 2, image_only=True)
    decision = parse_plan.build_parse_plan(source, capabilities=_capabilities())
    assert decision["status"] == "blocked_configuration"
    assert decision["reason"] == "ocr_required"
    assert decision["plan"] is None
    cloud = next(row for row in decision["candidates"] if row["option_id"] == "mineru_cloud_vlm")
    assert cloud["available"] is True
    assert cloud["selected"] is False
    assert cloud["reason"] == "paid_fallback_disabled"
    assert "no paid or full-page visual fallback" in decision["message"]

    desired = _request("mineru", "cloud", "vlm", is_ocr=True)
    allowed = parse_plan.build_parse_plan(
        source, capabilities=_capabilities(desired=desired)
    )
    assert allowed["status"] == "ready", allowed
    assert allowed["plan"]["selected_engine"] == "mineru_cloud_vlm"
    assert allowed["probe"]["content_probe"]["ocr_needed"] is True
    assert "SHOULD_NOT_LEAK" not in json.dumps(allowed)
    assert "api_key" not in allowed["engine_request"]


def test_mixed_pdf_parses_text_and_reports_remaining_image_units(tmp_path: Path) -> None:
    source = _mixed_pdf(tmp_path / "mixed.pdf")
    decision = parse_plan.build_parse_plan(source, capabilities=_capabilities())
    assert decision["status"] == "ready", decision
    assert decision["plan"]["content_probe"]["text_layer"] == "mixed"
    assert decision["plan"]["content_probe"]["ocr_needed"] is True
    assert "image-only units remain unprocessed" in decision["message"]


def test_office_text_is_read_natively_and_desired_mineru_falls_back_locally(tmp_path: Path) -> None:
    docx_path = tmp_path / "notes.docx"
    document = Document()
    document.add_heading("Heading", level=1)
    document.add_paragraph("Office body with a table header: 年份 | 产量（t）")
    document.save(docx_path)
    desired = _request("mineru", "local", "pipeline")
    decision = parse_plan.build_parse_plan(
        docx_path, capabilities=_capabilities(desired=desired)
    )
    assert decision["status"] == "ready", decision
    assert decision["plan"]["selected_engine"] == "text_only"
    assert decision["plan"]["fallback_policy"] == "local_only"
    assert decision["plan"]["estimated_units"] is None

    pptx_path = tmp_path / "deck.pptx"
    presentation = Presentation()
    slide = presentation.slides.add_slide(presentation.slide_layouts[5])
    slide.shapes.title.text = "Native title"
    box = slide.shapes.add_textbox(Inches(1), Inches(2), Inches(4), Inches(1))
    box.text_frame.text = "Native slide body"
    presentation.save(pptx_path)
    deck = parse_plan.build_parse_plan(pptx_path, capabilities=_capabilities())
    assert deck["status"] == "ready", deck
    assert deck["plan"]["content_probe"]["text_layer"] == "present"
    assert deck["plan"]["estimated_units"] == 1

    xlsx_path = tmp_path / "sheet.xlsx"
    workbook = Workbook()
    sheet = workbook.active
    sheet["A1"] = "年份"
    sheet["B1"] = "产量（t）"
    sheet["A2"] = 2024
    sheet["B2"] = 12
    workbook.save(xlsx_path)
    sheet_plan = parse_plan.build_parse_plan(xlsx_path, capabilities=_capabilities())
    assert sheet_plan["status"] == "ready", sheet_plan
    assert sheet_plan["plan"]["content_probe"]["text_layer"] == "present"
    assert sheet_plan["plan"]["estimated_units"] is None


def test_office_image_only_is_blocked_not_sent_to_full_page_vision(tmp_path: Path) -> None:
    path = tmp_path / "image-only.docx"
    document = Document()
    document.add_picture(str(_png(tmp_path / "only.png")))
    document.save(path)
    decision = parse_plan.build_parse_plan(path, capabilities=_capabilities())
    assert decision["status"] == "blocked_configuration"
    assert decision["reason"] == "office_requires_ocr"


def test_picture_slides_can_be_inventoried_locally_with_cloud_selected(tmp_path: Path) -> None:
    path = tmp_path / "pictures.pptx"
    presentation = Presentation()
    slide = presentation.slides.add_slide(presentation.slide_layouts[6])
    slide.shapes.add_picture(str(_png(tmp_path / "image.png")), 0, 0)
    presentation.save(path)
    cloud = _request("mineru", "cloud", "vlm", is_ocr=True)
    decision = parse_plan.build_parse_plan(path, capabilities=_capabilities(desired=cloud))
    assert decision["status"] == "ready"
    assert decision["engine_request"]["engine"] == "text_only"
    assert decision["plan"]["fallback_policy"] == "local_only"


def test_image_uses_configured_ocr_or_reports_missing_vision(tmp_path: Path) -> None:
    path = _png(tmp_path / "assignment.png")
    decision = parse_plan.build_parse_plan(path, capabilities=_capabilities())
    assert decision["status"] == "ready", decision
    plan = validate_parse_plan(decision["plan"])
    assert plan["selected_engine"] == "configured_ocr"
    assert plan["estimated_units"] == 1
    assert plan["content_probe"]["ocr_needed"] is True
    assert plan["capability_snapshot"]["vlm"] == "fixture-vlm"

    missing = parse_plan.build_parse_plan(
        path, capabilities=_capabilities(visual_ready=False)
    )
    assert missing["status"] == "blocked_configuration"
    assert missing["reason"] == "vision_unavailable"


def test_text_plan_and_invalid_spoofed_or_unsupported_sources(tmp_path: Path) -> None:
    text_path = tmp_path / "notes.md"
    text_path.write_text("# 标题\n\nNegative: NOT complete; 版本 v2.1。", encoding="utf-8")
    text_decision = parse_plan.build_parse_plan(
        text_path, capabilities=_capabilities()
    )
    assert text_decision["status"] == "ready", text_decision
    assert text_decision["plan"]["content_probe"]["text_layer"] == "present"
    assert text_decision["plan"]["estimated_units"] is None

    spoofed = tmp_path / "fake.pdf"
    spoofed.write_text("not a PDF at all", encoding="utf-8")
    assert parse_plan.build_parse_plan(
        spoofed, capabilities=_capabilities()
    )["reason"] == "invalid_source"

    corrupt = tmp_path / "corrupt.pdf"
    corrupt.write_bytes(b"%PDF-1.4\nthis is not a real pdf")
    assert parse_plan.build_parse_plan(
        corrupt, capabilities=_capabilities()
    )["status"] == "invalid_source"

    binary = tmp_path / "payload.bin"
    binary.write_bytes(b"\x00\x01\x02")
    unsupported = parse_plan.build_parse_plan(
        binary, capabilities=_capabilities()
    )
    assert unsupported["status"] == "unsupported_source"
    assert unsupported["plan"] is None


def test_missing_or_unknown_configured_engine_is_explicit(tmp_path: Path) -> None:
    source = _pdf(tmp_path / "text.pdf", 1)
    unavailable = parse_plan.build_parse_plan(
        source, capabilities=_capabilities(text_ready=False)
    )
    assert unavailable["status"] == "blocked_configuration"
    assert unavailable["reason"] == "engine_unavailable"

    foreign = _request("docling", "local", None)
    unknown = parse_plan.build_parse_plan(
        source, capabilities=_capabilities(desired=foreign)
    )
    assert unknown["status"] == "blocked_configuration"
    assert unknown["reason"] == "configured_engine_unsupported"


def test_source_hash_is_reused_without_a_second_full_read(
    tmp_path: Path, monkeypatch
) -> None:
    source = _pdf(tmp_path / "hash.pdf", 1)
    digest = parse_plan._sha256(source)
    monkeypatch.setattr(
        parse_plan,
        "_sha256",
        lambda _path: (_ for _ in ()).throw(AssertionError("full hash re-read")),
    )
    decision = parse_plan.build_parse_plan(
        source,
        capabilities=_capabilities(),
        source_sha256=digest,
    )
    assert decision["status"] == "ready", decision
    assert decision["probe"]["hash_reused"] is True
    assert decision["plan"]["source_signature"]["sha256"] == digest


def test_planning_never_constructs_a_parser(tmp_path: Path, monkeypatch) -> None:
    source = _pdf(tmp_path / "no-parse.pdf", 1)

    def fail(_name):
        raise AssertionError("planning constructed a parser")

    monkeypatch.setattr("deeptutor.services.parsing.engines.factory.get_parser", fail)
    assert parse_plan.build_parse_plan(
        source, capabilities=_capabilities()
    )["status"] == "ready"


def test_configured_capabilities_are_readonly_in_isolated_home(
    sl01_runtime: Path, tmp_path: Path
) -> None:
    import hashlib

    def snapshot() -> dict[str, str]:
        return {
            path.relative_to(sl01_runtime).as_posix(): hashlib.sha256(path.read_bytes()).hexdigest()
            for path in sl01_runtime.rglob("*")
            if path.is_file()
        }

    before = snapshot()
    capabilities = parse_plan.configured_capabilities()
    assert capabilities["active_engine"] in {"text_only", "mineru"}
    assert any(row["option_id"] == "text_only" for row in capabilities["options"])
    source = tmp_path / "readonly.txt"
    source.write_text("planning must not write settings", encoding="utf-8")
    decision = parse_plan.build_parse_plan(source, capabilities=capabilities)
    assert decision["status"] == "ready", decision
    assert snapshot() == before


def test_source_preparation_wrapper_returns_plan_and_reuses_upload_hash(
    tmp_path: Path, monkeypatch
) -> None:
    from deeptutor.subjects import source_preparation

    path = tmp_path / "material.txt"
    path.write_text("ready text", encoding="utf-8")
    record = {
        "material_id": "mat_fixture",
        "revision": "mrev_1",
        "sha256": parse_plan._sha256(path),
        "filename": "material.txt",
    }
    monkeypatch.setattr(source_preparation, "_verify_unchanged", lambda _sid, _row: path)
    monkeypatch.setattr(
        parse_plan, "configured_capabilities", lambda: _capabilities()
    )
    decision = source_preparation.plan_material("subject_fixture", record)
    assert decision["status"] == "ready", decision
    assert decision["probe"]["hash_reused"] is True
    assert decision["material_id"] == "mat_fixture"
    assert decision["plan"]["selected_engine"] == "text_only"
