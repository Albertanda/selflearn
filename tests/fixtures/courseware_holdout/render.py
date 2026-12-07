"""Render a frozen, synthetic eight-deck corpus. Does not read the answer key."""

from __future__ import annotations

import argparse
import hashlib
import io
import json
from pathlib import Path

from PIL import Image, ImageFilter
import pymupdf

SOURCE = Path(__file__).with_name("sources.json")
FONT = Path("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf")
INK = (0.10, 0.12, 0.17)
BLUE = (0.12, 0.30, 0.70)
ORANGE = (0.72, 0.30, 0.04)


def label(page, point, value, size=17, color=INK):
    font = "china-s" if any(0x3000 <= ord(c) <= 0x9FFF for c in value) else "FixtureFont"
    if font == "FixtureFont":
        page.insert_font(fontname=font, fontfile=str(FONT))
    page.insert_text(point, value, fontsize=size, fontname=font, color=color)


def adorn(page, item):
    kind = item.get("kind")
    if kind == "table":
        rows = item["rows"]
        for row, cells in enumerate(rows):
            for col, value in enumerate(cells):
                x, y = 56 + 172 * col, 183 + 40 * row
                page.draw_rect((x, y, x + 172, y + 40), color=INK, width=0.6)
                label(page, (x + 8, y + 26), value, 16)
    elif kind == "graph":
        page.draw_line((90, 318), (90, 181), color=INK)
        page.draw_line((90, 318), (360, 318), color=INK)
        page.draw_line((92, 316), (325, 205), color=BLUE, width=2)
        page.draw_bezier(
            (92, 316), (190, 314), (240, 290), (325, 200), color=ORANGE, width=2, dashes="[6 3] 0"
        )
        for y, value, col, dash in zip(
            (218, 255), item["labels"], (BLUE, ORANGE), (None, "[6 3] 0")
        ):
            page.draw_line((400, y), (448, y), color=col, width=2, dashes=dash)
            label(page, (458, y + 6), value)
    elif kind == "bonds":
        for x, text in zip((95, 215, 345), item["labels"]):
            label(page, (x, 246), text, 28)
        page.draw_line((123, 238), (201, 238), color=INK, width=2)
        for y in (233, 242):
            page.draw_line((242, y), (332, y), color=INK, width=2)
    elif kind == "views":
        for x, width, ht, heading, dim in zip(
            (75, 340), (150, 150), (75, 35), item["labels"], item["dim"]
        ):
            label(page, (x, 193), heading)
            page.draw_rect((x, 215, x + width, 215 + ht), color=INK, width=1.5)
            if heading == "Front":
                page.draw_line((x, 307), (x + width, 307), color=INK)
                label(page, (x + 40, 331), dim)
            else:
                page.draw_line((x + width + 12, 215), (x + width + 12, 215 + ht), color=INK)
                label(page, (x + width + 20, 239), dim)


def render_deck(pages, filename):
    with pymupdf.open() as doc:
        for title, lines, *options in pages:
            opts = options[0] if options else {}
            with pymupdf.open() as src:
                page = src.new_page(width=740, height=380)
                label(page, (45, 56), title, 27, BLUE)
                for n, line in enumerate(lines):
                    label(page, (52, 105 + n * 32), line, 17)
                adorn(page, opts)
                if opts.get("kind") == "raster":
                    img = page.get_pixmap(
                        matrix=pymupdf.Matrix(1.75, 1.75), alpha=False
                    ).pil_image()
                    img = img.rotate(0.35, resample=Image.Resampling.BICUBIC, fillcolor="white")
                    img = img.filter(ImageFilter.GaussianBlur(0.25))
                    stream = io.BytesIO()
                    img.save(stream, "JPEG", quality=83, optimize=False, progressive=False)
                    identity = doc.new_page(width=740, height=380)
                    identity.insert_image(identity.rect, stream=stream.getvalue())
                else:
                    doc.insert_pdf(src)
        doc.save(filename, garbage=4, deflate=True, no_new_id=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("out", type=Path)
    args = parser.parse_args()
    args.out.mkdir(parents=True, exist_ok=True)
    source = SOURCE.read_bytes()
    source_hash = hashlib.sha256(source).hexdigest()
    if source_hash != "6fd9ccf0250f3269966556c093403ca28ca635c3593cc70353b327c35bcafacb":
        raise ValueError("frozen source changed")
    decks = json.loads(source)
    files = {}
    for deck, pages in decks.items():
        filename = args.out / f"{deck}.pdf"
        render_deck(pages, filename)
        files[filename.name] = hashlib.sha256(filename.read_bytes()).hexdigest()
    print(
        json.dumps(
            {
                "decks": files,
                "source_definitions_sha256": source_hash,
                "pages": sum(map(len, decks.values())),
                "pymupdf": pymupdf.VersionBind,
                "font_sha256": hashlib.sha256(FONT.read_bytes()).hexdigest(),
            },
            indent=2,
        )
    )


if __name__ == "__main__":
    main()
