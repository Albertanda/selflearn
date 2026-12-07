"""Find instructional panels whose drawing primitives alone do not bound the whole diagram."""

from collections import Counter
import re

import pymupdf

_CAPTION = re.compile(
    r"^(?:图\s*[\d一二三四五六七八九十]|fig(?:ure)?[.\s]+\d|表\s*\d|table\s+\d)", re.I
)
_DATE = re.compile(r"(?:19|20)\d{2}[-./年]\s*\d{1,2}")


def filled_panels(page, drawings):
    """Cluster repeated colored cells before applying the minimum *panel* area."""
    cells = [
        path
        for path in drawings
        if path.get("fill") is not None
        and len(path["items"]) == 1
        and path["items"][0][0] == "re"
        and not path["rect"].is_empty
        and path["rect"].get_area() < 0.08 * page.rect.get_area()
    ]
    if not 4 <= len(cells) <= 1500:
        return []
    found = []
    for box in page.cluster_drawings(drawings=cells, x_tolerance=8, y_tolerance=8):
        group = [p for p in cells if box.contains(p["rect"])]
        if len(group) < 4 or len({tuple(p["fill"]) for p in group}) < 2:
            continue
        rows = Counter(round(p["rect"].y0 / 2) for p in group)
        cols = Counter(round(p["rect"].x0 / 2) for p in group)
        if max(rows.values()) >= 3 or max(cols.values()) >= 3:
            found.append(box)
    return found


def add_context(page, panel, lines, *, grid):
    """Prefer a bounded figure and caption over nearby full-width running prose."""
    bounds = pymupdf.Rect(panel)
    limit = min(64, max(15, panel.height * 0.55))
    for text, box in lines:
        if not text or len(text) > 120 or not (box.x0 < panel.x1 and box.x1 > panel.x0):
            continue
        if box.width > 1.65 * panel.width:
            continue
        distance = max(0, panel.y0 - box.y1, box.y0 - panel.y1)
        if not distance or distance > limit:
            continue
        # Rich text near a plot may be unrelated prose. Include short keys, ticks
        # and captions only when they are spatially anchored to this panel.
        caption = _CAPTION.match(text)
        dated = _DATE.search(text)
        local_key = grid and len(text) <= 32 and box.width <= panel.width
        if caption or dated or local_key:
            bounds |= box
    return bounds


def context_lines(page):
    return [
        ("".join(s["text"] for s in line["spans"]).strip(), pymupdf.Rect(line["bbox"]))
        for block in page.get_text("dict", flags=0)["blocks"]
        for line in block.get("lines", [])
    ]
