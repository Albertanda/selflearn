#!/usr/bin/env python3
"""Generate the physical format fixtures from the authored JSON corpus.

The committed artifacts are the small JSON sources and this generator.  Binary
PDF/PPTX/DOCX/JPG/PNG files are written only to an explicitly supplied
temporary output directory.  The corpus is original synthetic prose: no real
textbook, exam, recording, personal path or downloaded page is read.

Dependencies used only by tests/fixture generation (already available in the
development image): reportlab, pypdf, PyMuPDF, python-docx, python-pptx,
Pillow.  None is imported by product code or required to start the application.
"""

from __future__ import annotations

import argparse
import hashlib
import importlib
import io
import json
from pathlib import Path
import textwrap
from typing import Any, Mapping, Sequence

FORMATS = ("txt", "md", "native_pdf", "scanned_pdf", "pptx", "docx", "jpg", "png")


class FixtureFormatUnavailable(RuntimeError):
    """A fixture-only rendering dependency is not installed."""


def _require(module: str):
    try:
        return importlib.import_module(module)
    except Exception as exc:  # pragma: no cover - environment dependent
        raise FixtureFormatUnavailable(
            f"{module} is required only to generate physical fixtures; it is not a product dependency"
        ) from exc


def _wrap(text: str, width: int = 92) -> list[str]:
    lines: list[str] = []
    for paragraph in str(text).splitlines() or [""]:
        if not paragraph:
            lines.append("")
            continue
        lines.extend(textwrap.wrap(paragraph, width=width, break_long_words=True, replace_whitespace=False) or [""])
    return lines


def _group_by(blocks: Sequence[Mapping[str, Any]], key: str) -> list[tuple[int, str]]:
    groups: dict[int, list[str]] = {}
    for index, block in enumerate(blocks):
        number = block.get(key)
        if not isinstance(number, int) or number < 1:
            number = 1 if not any(isinstance(item.get(key), int) for item in blocks) else index + 1
        groups.setdefault(number, []).append(str(block.get("text") or ""))
    return [(number, "\n\n".join(parts)) for number, parts in sorted(groups.items())]


def _write_text(path: Path, document: Mapping[str, Any]) -> None:
    title = str(document.get("title") or "")
    body = "\n\n".join(str(block.get("text") or "") for block in document.get("blocks") or [])
    path.write_text(f"# {title}\n\n{body}\n", encoding="utf-8")


def _write_markdown(path: Path, document: Mapping[str, Any]) -> None:
    title = str(document.get("title") or "")
    lines = [f"# {title}", "", f"_Synthetic fixture · {document.get('license')} · original prose_", ""]
    for block in document.get("blocks") or []:
        lines.extend([f"## {block.get('block_id')}", "", str(block.get("text") or ""), ""])
    path.write_text("\n".join(lines).rstrip() + "\n", encoding="utf-8")


def _pdf_font() -> str:
    from reportlab.pdfbase import pdfmetrics
    from reportlab.pdfbase.cidfonts import UnicodeCIDFont

    try:
        pdfmetrics.registerFont(UnicodeCIDFont("STSong-Light"))
        return "STSong-Light"
    except Exception:  # pragma: no cover - fallback for a minimal install
        return "Helvetica"


def _write_native_pdf(path: Path, document: Mapping[str, Any]) -> None:
    from reportlab.lib.pagesizes import A4
    from reportlab.pdfgen import canvas

    pdf = canvas.Canvas(str(path), pagesize=A4, pageCompression=1)
    width, height = A4
    font = _pdf_font()
    for page_number, body in _group_by(document.get("blocks") or [], "page"):
        pdf.setFont(font, 10)
        y = height - 50
        pdf.drawString(45, y, f"{document.get('title')} — page {page_number}")
        y -= 22
        for line in _wrap(body, 96):
            if y < 45:
                pdf.showPage()
                pdf.setFont(font, 10)
                y = height - 45
            pdf.drawString(45, y, line)
            y -= 14
        pdf.showPage()
    pdf.save()


def _image_bytes(title: str, body: str, suffix: str) -> bytes:
    Image = _require("PIL.Image")
    ImageDraw = _require("PIL.ImageDraw")
    ImageFont = _require("PIL.ImageFont")
    font_path = Path("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf")
    if not font_path.exists():
        raise FixtureFormatUnavailable("DejaVuSans.ttf is required for the synthetic image fixtures")
    font = ImageFont.truetype(str(font_path), 20)
    title_font = ImageFont.truetype(str(font_path), 25)
    lines = _wrap(body, 70)
    line_height = 29
    height = max(480, 95 + line_height * len(lines) + 55)
    image = Image.new("RGB", (1100, height), "white")
    draw = ImageDraw.Draw(image)
    draw.text((35, 25), title, fill="black", font=title_font)
    y = 70
    for line in lines:
        draw.text((35, y), line, fill="black", font=font)
        y += line_height
    draw.text((35, height - 35), "Synthetic fixture — CC0-1.0", fill="gray", font=font)
    buffer = io.BytesIO()
    if suffix == "png":
        image.save(buffer, format="PNG", optimize=True)
    else:
        image.save(buffer, format="JPEG", quality=88, optimize=True)
    return buffer.getvalue()


def _write_image(path: Path, document: Mapping[str, Any], suffix: str) -> None:
    body = "\n\n".join(str(block.get("text") or "") for block in document.get("blocks") or [])
    path.write_bytes(_image_bytes(str(document.get("title") or ""), body, suffix))


def _write_scanned_pdf(path: Path, document: Mapping[str, Any]) -> None:
    fitz = _require("fitz")
    pages = _group_by(document.get("blocks") or [], "page")
    output = fitz.open()
    for page_number, body in pages:
        image_bytes = _image_bytes(f"{document.get('title')} — page {page_number}", body, "png")
        page = output.new_page(width=612, height=792)
        page.insert_image(fitz.Rect(20, 20, 592, 772), stream=image_bytes)
    output.save(str(path), garbage=4, deflate=True)
    output.close()


def _write_pptx(path: Path, document: Mapping[str, Any]) -> None:
    pptx = _require("pptx")
    slides = _group_by(document.get("blocks") or [], "slide")
    presentation = pptx.Presentation()
    for number, body in slides:
        slide = presentation.slides.add_slide(presentation.slide_layouts[1])
        slide.shapes.title.text = f"{document.get('title')} — {number}"
        frame = slide.placeholders[1].text_frame
        frame.clear()
        chunks = [chunk for chunk in body.split("\n\n") if chunk]
        for index, chunk in enumerate(chunks):
            paragraph = frame.paragraphs[0] if index == 0 else frame.add_paragraph()
            paragraph.text = chunk
            paragraph.level = 0
    presentation.save(str(path))


def _write_docx(path: Path, document: Mapping[str, Any]) -> None:
    docx = _require("docx")
    output = docx.Document()
    output.add_heading(str(document.get("title") or "Synthetic fixture"), level=1)
    output.add_paragraph(f"Synthetic original prose · license {document.get('license')}")
    for block in document.get("blocks") or []:
        output.add_paragraph(str(block.get("text") or ""))
    output.save(str(path))


def _safe_target(out_dir: Path, filename: str) -> Path:
    if not isinstance(filename, str) or not filename or Path(filename).name != filename:
        raise ValueError("fixture filename must be a single path segment")
    path = out_dir / filename
    if path.parent.resolve() != out_dir.resolve():
        raise ValueError("fixture path escaped the output directory")
    return path


def generate_corpus(corpus: Mapping[str, Any], out_dir: Path) -> dict[str, Any]:
    """Render every corpus document into *out_dir* and return actual hashes."""
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    documents = corpus.get("documents")
    if not isinstance(documents, list) or not documents:
        raise ValueError("corpus has no documents")
    generated: list[dict[str, Any]] = []
    for document in documents:
        if not isinstance(document, Mapping):
            raise ValueError("corpus document is not an object")
        fmt = document.get("format")
        if fmt not in FORMATS:
            raise ValueError(f"unsupported fixture format: {fmt}")
        path = _safe_target(out_dir, str(document.get("filename") or ""))
        if fmt == "txt":
            _write_text(path, document)
        elif fmt == "md":
            _write_markdown(path, document)
        elif fmt == "native_pdf":
            _write_native_pdf(path, document)
        elif fmt == "scanned_pdf":
            _write_scanned_pdf(path, document)
        elif fmt == "pptx":
            _write_pptx(path, document)
        elif fmt == "docx":
            _write_docx(path, document)
        elif fmt in ("jpg", "png"):
            _write_image(path, document, fmt)
        body = path.read_bytes()
        if not body:
            raise RuntimeError(f"generated fixture is empty: {path.name}")
        generated.append(
            {
                "material_id": document.get("material_id"),
                "discipline": document.get("discipline"),
                "format": fmt,
                "filename": path.name,
                "size_bytes": len(body),
                "sha256": hashlib.sha256(body).hexdigest(),
            }
        )
    return {
        "schema_version": 1,
        "count": len(generated),
        "formats": sorted({row["format"] for row in generated}),
        "files": generated,
    }


def load_corpus(path: Path) -> dict[str, Any]:
    value = json.loads(Path(path).read_text(encoding="utf-8"))
    if not isinstance(value, dict):
        raise ValueError("corpus root is not an object")
    return value


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", required=True, help="temporary directory for binary fixtures")
    parser.add_argument("--corpus", default=str(Path(__file__).with_name("corpus.json")))
    args = parser.parse_args(argv)
    result = generate_corpus(load_corpus(Path(args.corpus)), Path(args.out))
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
