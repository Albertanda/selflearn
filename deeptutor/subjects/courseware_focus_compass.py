"""Locate a printed four-letter compass in a raster crop for manual map review."""

from functools import lru_cache
import io
import math

import numpy as np
from PIL import Image, ImageDraw, ImageFont
import pymupdf


def _components(ink):
    """Small connected ink bounding boxes. Limit work on dense scanned textures."""
    parent, bounds, prev = [], [], []

    def root(i):
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    for y, line in enumerate(ink):
        edges = np.flatnonzero(np.diff(line, prepend=False, append=False))
        current = []
        pos = 0
        for x0, x1 in edges.reshape(-1, 2).tolist():
            while pos < len(prev) and prev[pos][1] < x0:
                pos += 1
            owners = set()
            for j in range(pos, len(prev)):
                a, _, label = prev[j]
                if a > x1:
                    break
                owners.add(root(label))
            if not owners:
                if len(bounds) >= 50000:
                    return []
                index = len(bounds)
                parent.append(index)
                bounds.append([x0, y, x1, y + 1])
            else:
                index = owners.pop()
                b = bounds[index]
                b[0], b[2], b[3] = min(b[0], x0), max(b[2], x1), y + 1
                for other in owners:
                    c = bounds[other]
                    parent[other] = index
                    b[0], b[1], b[2] = min(b[0], c[0]), min(b[1], c[1]), max(b[2], c[2])
            current.append((x0, x1, index))
        prev = current
    return [b for i, b in enumerate(bounds) if parent[i] == i]


def _signature(image):
    data = np.asarray(image.resize((9, 11), Image.Resampling.BILINEAR), dtype=np.float32).ravel()
    data -= data.mean()
    return data / max(1e-6, np.linalg.norm(data))


@lru_cache(maxsize=1)
def _letter_templates():
    signatures, letters = [], []
    for name in ("tiro", "helv"):
        fontdata = pymupdf.Font(fontname=name).buffer
        for size in (9, 13, 18):
            font = ImageFont.truetype(io.BytesIO(fontdata), size)
            for letter in "NESW":
                img = Image.new("L", (28, 28))
                ImageDraw.Draw(img).text((1, 1), letter, fill=255, font=font)
                # Include low-resolution shapes on faint scanned maps.
                for cut in (65, 110):
                    mask = img.point(lambda p: 255 if p > cut else 0)
                    box = mask.getbbox()
                    if box and min(box[2] - box[0], box[3] - box[1]) >= 3:
                        signatures.append(_signature(mask.crop(box)))
                        letters.append(letter)
    return np.asarray(signatures), letters


def _cardinal_marks(ink):
    pixels = Image.fromarray(ink.astype("uint8") * 255)
    boxes = [
        box
        for box in _components(ink)
        if 5 <= box[3] - box[1] <= 28
        and 3 <= box[2] - box[0] <= 36
        and 0.4 <= (box[2] - box[0]) / (box[3] - box[1]) <= 1.65
    ]
    if not boxes or len(boxes) > 6000:
        return {}
    signatures = np.asarray([_signature(pixels.crop(b)) for b in boxes])
    templates, letters = _letter_templates()
    similarity = signatures @ templates.T
    result = {}
    for letter in "NESW":
        score = similarity[:, [i for i, c in enumerate(letters) if c == letter]].max(axis=1)
        for i in np.flatnonzero(score >= 0.69):
            x, y, r, b = boxes[i]
            result.setdefault(letter, []).append(((x + r) / 2, (y + b) / 2, b - y))
    return result


def _axes(marks):
    """Four different glyphs on the opposing arms of one orthogonal rose."""
    if not all(0 < len(marks.get(c, ())) <= 96 for c in "NESW"):
        return None
    best = None
    for nx, ny, h in marks["N"]:
        for sx, sy, sh in marks["S"]:
            north = pymupdf.Point(nx - sx, ny - sy)
            length = abs(north)
            if not 3.5 * h <= length <= min(h * 16, 180) or not 0.72 <= sh / h <= 1.4:
                continue
            cx, cy = (nx + sx) / 2, (ny + sy) / 2
            north = north / length
            for ex, ey, eh in marks["E"]:
                # E lies clockwise of N. Allow an asymmetric N arm.
                if (
                    not 0.72 <= eh / h <= 1.4
                    or math.hypot(ex - cx + north.y * length / 2, ey - cy - north.x * length / 2)
                    > 0.26 * length
                ):
                    continue
                for wx, wy, wh in marks["W"]:
                    if not 0.72 <= wh / h <= 1.4:
                        continue
                    east = pymupdf.Point(ex - wx, ey - wy)
                    if not 0.63 * length <= abs(east) <= 1.38 * length:
                        continue
                    east = east / abs(east)
                    mid = pymupdf.Point((ex + wx) / 2 - cx, (ey + wy) / 2 - cy)
                    if (
                        abs(mid) > 0.19 * length
                        or abs(mid * east) > 0.08 * length
                        or abs(north * east) > 0.14
                    ):
                        continue
                    if best and (
                        math.hypot(cx - best[0], cy - best[1]) > h or north * best[2] < 0.94
                    ):
                        return None
                    best = cx, cy, north, east
    return best[2:] if best else None


def compass_hint(page, frame):
    """Orientation hint for source review only; glyph matching cannot certify a coastline."""
    scale = min(2.0, 1200 / max(frame.width, frame.height))
    pix = page.get_pixmap(
        matrix=pymupdf.Matrix(scale, scale), clip=frame, colorspace=pymupdf.csGRAY, alpha=False
    )
    img = np.frombuffer(pix.samples, dtype=np.uint8).reshape(pix.height, pix.width)
    # Page rotation applies to glyphs as well as bearings; templates use upright letters.
    rotation = page.rotation // 90
    axes = _axes(_cardinal_marks(np.rot90(img < 180, rotation)))
    if not axes:
        return None
    transform = pymupdf.Matrix(page.rotation)
    return tuple(axis * transform for axis in axes)
