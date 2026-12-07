"""Bounded, offline checks against the *source* of a proposed figure relation."""

from __future__ import annotations

from functools import lru_cache
import io
import math
import re
import unicodedata

import pymupdf


def _centre(box):
    return (box.top_left + box.bottom_right) / 2


def _norm(text):
    return "".join(unicodedata.normalize("NFKC", text).casefold().split())


def _numeric(label):
    match = re.fullmatch(
        r"([+-]?\d+(?:[.,]\d+)?)\s*(?:[（(]?\s*([A-Za-zµμ%秒分时]+)\s*[)）]?)?",
        unicodedata.normalize("NFKC", label).strip(),
    )
    return (float(match[1].replace(",", ".")), (match[2] or "").casefold()) if match else None


def _tick_region(context, roles):
    readings = [_numeric(roles[k]["label"]) for k in ("start", "end")]
    if not all(readings) or readings[0][1] != readings[1][1]:
        return None
    ticks = [(v, r) for word, r in context.words if (v := _numeric(word))]
    requested_unit = readings[0][1]
    if (
        requested_unit
        and requested_unit not in {v[1] for v, _ in ticks}
        and not any(_norm(word.strip("()（）")) == requested_unit for word, _ in context.words)
    ):
        return None
    bound = []
    for value, _ in readings:
        matches = [r for (number, _), r in ticks if number == value]
        if len(matches) != 1:
            return None
        bound.append(matches[0])
    if abs(_centre(bound[0]).y - _centre(bound[1]).y) > max(r.height for r in bound) * 0.45:
        return None
    return bound


def valid_interval_labels(context, roles):
    readings = [_numeric(roles[k]["label"]) for k in ("start", "end")]
    if not all(readings) or readings[0][1] != readings[1][1]:
        return False
    for key in ("row", "swatch", "interval"):
        if key not in roles:
            continue
        e = roles[key]
        if e["verified"] or context.printed(e["label"], e["bbox"]):
            continue
        # Broken ToUnicode may require user confirmation of a compact label.
        # Never admit arbitrary narrative in the same field as that label.
        label = e["label"]
        if (
            not re.fullmatch(r"[\wΑ-ω\u3400-\u9fff][\wΑ-ω\u3400-\u9fff ''/()-]{0,28}", label)
            or len(label.split()) > 3
        ):
            return False
        if re.search(
            r"\b(?:because|cause[sd]?|since|therefore|hence|impli\w*|proves?|explains?|rises?|falls?|increases?|decreases?|earlier|later|during|means?|is|are)\b|由于|所以|因此|导致|说明|引起|意味着|从而",
            label,
            re.I,
        ):
            return False
    return True


def has_scale_units(context, roles):
    return _tick_region(context, roles) is not None


def comparable_date(text):
    """An unambiguous year-first caption date; skip ambiguous day/month orders."""
    m = re.fullmatch(
        r"(\d{4})(?:[-./年](\d{1,2})(?:[-./月](\d{1,2})日?)?月?|年)?",
        unicodedata.normalize("NFKC", text).strip(),
    )
    return tuple(map(int, filter(None, m.groups()))) if m else None


def date_or_printed_label(context, entry):
    text = entry["label"]
    if context.printed(text, entry["bbox"]):
        return True
    month = r"(?:Jan(?:uary)?|Feb(?:ruary)?|Mar(?:ch)?|Apr(?:il)?|May|Jun(?:e)?|Jul(?:y)?|Aug(?:ust)?|Sep(?:t(?:ember)?)?|Oct(?:ober)?|Nov(?:ember)?|Dec(?:ember)?)\.?"
    return bool(
        re.fullmatch(
            r"\d{4}(?:\s*年(?:\s*\d{1,2}\s*月(?:\s*\d{1,2}\s*日)?)?|[-/.]\d{1,2}(?:[-/.]\d{1,2})?)?"
            r"|\d{1,2}[-/.]\d{1,2}[-/.]\d{2,4}"
            rf"|(?:{month}\s+(?:\d{{1,2}},?\s+)?\d{{4}}|\d{{1,2}}\s+{month}\s+\d{{4}})",
            text,
            re.I,
        )
    )


def _allows_label(context, label, region):
    """A readable, contradictory native legend/row is stronger than a model label.

    A PDF with broken ToUnicode mappings may use unrelated scripts in that
    area. The user must then verify the label on the whole image.
    """
    if not re.fullmatch(r"[\wΑ-ω\u3400-\u9fff][\wΑ-ω\u3400-\u9fff .’'()/-]{0,55}", label):
        return False
    printed = [
        word
        for word, rect in context.words
        if region.contains(_centre(rect)) and any(c.isalpha() for c in word)
    ]
    if not printed:
        return False
    needle = _norm(label)
    if needle in printed or needle == "".join(printed):
        return True
    # Only treat known Latin or CJK letters as interpretable in this check.
    for script in (r"[a-z]", r"[\u3400-\u9fff]"):
        if re.search(script, needle) and any(re.search(script, w) for w in printed):
            return False
    return True


def supports_interval(context, roles, arrow):
    """Find both printed ticks and the entire native stroke or colour run.

    A coarse check allows for labels centered over a cell. Only a human looking
    at the row, legend and ticks can settle the exact boundary in that case.
    """
    if not context.clip:
        return False
    ticks = _tick_region(context, roles)
    if ticks is None:
        return False
    if arrow:
        if not _allows_label(
            context, roles["interval"]["label"], context.box(roles["interval"]["bbox"])
        ):
            return False
        for a, b in context.lines:
            if all(r.x0 - r.width <= x <= r.x1 + r.width for r, x in zip(ticks, (a.x, b.x))) and (
                abs(_centre(ticks[0]).y - a.y) <= ticks[0].height * 2
                and context.box(roles["interval"]["bbox"]).x0 < b.x
                and a.x < context.box(roles["interval"]["bbox"]).x1
            ):
                return True
        return False

    swatch = context.box(roles["swatch"]["bbox"])
    chips = [(box, color) for box, color in context.fills if swatch.contains(_centre(box))]
    if len(chips) != 1:
        return False
    chip, color = chips[0]
    row_box = context.box(roles["row"]["bbox"])
    legend_region = (
        pymupdf.Rect(
            chip.x0 - chip.width * 0.2,
            chip.y0 - chip.height * 0.2,
            chip.x1 + chip.width * 3,
            chip.y1 + chip.height * 0.2,
        )
        | swatch
    )
    if not (
        _allows_label(context, roles["row"]["label"], row_box)
        and _allows_label(context, roles["swatch"]["label"], legend_region)
    ):
        return False
    y = _centre(row_box).y
    cells = sorted(
        (
            r
            for r, c in context.fills
            if c == color and r.y0 < y < r.y1 and r.x0 >= _centre(row_box).x and r != chip
        ),
        key=lambda r: r.x0,
    )
    if not cells:
        return False
    runs = [[cells[0]]]
    for cell in cells[1:]:
        prev = runs[-1][-1]
        if not (
            abs(cell.y0 - prev.y0) <= 1
            and abs(cell.y1 - prev.y1) <= 1
            and -0.1 <= cell.x0 - prev.x1 <= max(1.5, prev.width * 0.10)
        ):
            runs.append([])
        runs[-1].append(cell)
    found = 0
    for run in runs:
        # Half-cell offsets are ambiguous, so they only support whole-figure review.
        # Widening an endpoint box must never turn part of a longer run into an interval.
        edges = (run[0].x0, run[-1].x1)
        tol = min(r.width for r in run) * 0.57 + 1

        # Ignore a unit suffix when locating the printed number.
        def aligned(tick, x):
            return tick.x0 - tol * 0.4 <= x <= tick.x1 + tol * 0.4

        if all(aligned(t, x) for t, x in zip(ticks, edges)):
            found += 1
    return found == 1


def _dist(a, b):
    return math.hypot(a.x - b.x, a.y - b.y)


def _gap(point, rect):
    return math.hypot(
        max(rect.x0 - point.x, point.x - rect.x1, 0), max(rect.y0 - point.y, point.y - rect.y1, 0)
    )


def _peak_path(points, label, proposal, leaders):
    """Match a printed label's leader and the proposed peak to one polyline."""
    top = min(p.y for p in points)
    apex = [p for p in points if p.y <= top + 1.0]
    if not any(proposal.contains(p) for p in apex):
        return None
    for a, b in leaders:
        if _gap(a, label) > _gap(b, label):
            a, b = b, a
        if _gap(a, label) > max(4, label.height * 0.6) or _gap(b, label) <= _gap(a, label) + 2:
            continue
        # The tip of a separate arrow head may be a short distance beyond the shaft.
        dx, dy = b.x - a.x, b.y - a.y
        length = math.hypot(dx, dy)
        advance = min(label.height * 0.4, length * 0.5)
        tip = pymupdf.Point(b.x + advance * dx / length, b.y + advance * dy / length)
        if min(_dist(tip, p) for p in points) <= max(3, label.height * 0.45):
            return min(p.x for p in apex), max(p.x for p in apex)
    return None


def native_peak_order(context, q, entries):
    """Read x ranges of actual maxima, independently of overlapping proposal rectangles."""
    if not context.clip or not entries:
        return None
    proposed = {e["role"]: e for e in entries}
    if "panel" not in proposed:
        return None
    panel = context.box(proposed["panel"]["bbox"])
    if q.get("source_panel"):
        panel &= context.box(q["source_panel"])
    if panel.is_empty:
        return None
    peaks = [e for e in entries if e["role"] == "peaks"]
    asked = {_norm(n) for n in q.get("participants", [])}
    if asked and any(_norm(p["label"]) not in asked for p in peaks):
        return None
    if len(peaks) < 2 or len({_norm(p["label"]) for p in peaks}) != len(peaks):
        return None
    labels = []
    for peak in peaks:
        candidates = [
            r for s, r in context.words if s == _norm(peak["label"]) and panel.contains(_centre(r))
        ]
        if len(candidates) != 1:
            return None
        labels.append(candidates[0])
    # Prefer the chart's own bounded frame. Each label must be inside the SAME
    # frame and it must substantially coincide with the user's requested panel.
    frames = [
        r & context.clip
        for r in context.plot_frames
        if all(r.contains(_centre(label)) for label in labels)
    ]
    frames = [r for r in frames if (r & panel).get_area() >= 0.7 * r.get_area()]
    if len(frames) != 1:
        return None
    frame = frames[0]
    curves = [path for path in context.curves if all(frame.contains(p) for p in path)]
    leaders = [(a, b) for a, b in context.leaders if frame.contains(a) and frame.contains(b)]
    # Dense CAD drawings and traces with hundreds of strokes need a more
    # specific plot inventory. Never bind to the first path in a truncated list.
    if len(curves) > 128 or len(leaders) > 256:
        return None
    ranked = []
    for peak, label in zip(peaks, labels):
        matches = []
        for path in curves:
            result = _peak_path(path, label, context.box(peak["bbox"]) & panel, leaders)
            if result:
                matches.append(result)
        if len(matches) != 1:
            return None
        ranked.append(matches[0])
    if any(a[1] >= b[0] for a, b in zip(ranked, ranked[1:])):
        return None
    return [
        (r - b) / n
        for r, b, n in zip(
            frame,
            (context.clip.x0, context.clip.y0) * 2,
            (context.clip.width, context.clip.height) * 2,
        )
    ]


@lru_cache(maxsize=4)
def _font_bytes(name):
    return pymupdf.Font(fontname=name).buffer


def raster_word_hint(page, frame, label, box):
    """Locate a proposed *horizontal* word for human review. Never certifies spelling.

    Use a small, fixed set of built-in glyph templates. A match is only a
    navigation/legibility hint; similar spellings can have similar pixels.
    """
    if re.fullmatch(r"[A-Za-z]{4,24}(?: [A-Za-z]{2,12})?", label):
        fonts = ("tiro", "helv")
    elif re.fullmatch(r"[\u3400-\u9fff]{2,10}", label):
        fonts = ("cjk",)
    else:
        return None
    import numpy as np
    from PIL import Image, ImageDraw, ImageFont

    scale = min(2.0, 1200 / max(frame.width, frame.height))
    room = 18 / scale
    clip = (box + (-room, -room, room, room)) & frame
    if clip.is_empty or clip.width * scale > 380 or clip.height * scale > 320:
        return None
    pix = page.get_pixmap(
        matrix=pymupdf.Matrix(scale, scale), clip=clip, colorspace=pymupdf.csGRAY, alpha=False
    )
    if min(pix.width, pix.height) < 12:
        return None
    arr = (
        np.frombuffer(pix.samples, dtype=np.uint8).reshape(pix.height, pix.width).astype(float)
        / 255
    )
    integral = [
        np.pad(np.cumsum(np.cumsum(v, axis=0), axis=1), ((1, 0), (1, 0))) for v in (arr, arr**2)
    ]
    shape = tuple(1 << (d - 1).bit_length() for d in arr.shape)
    spectrum = np.fft.rfft2(arr, s=shape, axes=(0, 1))
    best = 0.0
    hit = None
    for name in fonts:
        for size in range(9, 21):
            font = ImageFont.truetype(io.BytesIO(_font_bytes(name)), size)
            x0, y0, x1, y1 = font.getbbox(label)
            im = Image.new("L", (x1 - x0 + 2, y1 - y0 + 2), 255)
            ImageDraw.Draw(im).text((1 - x0, 1 - y0), label, font=font, fill=0)
            w, h = im.size
            if w >= pix.width or h >= pix.height:
                continue
            template = np.asarray(im).astype(float) / 255
            template -= template.mean()
            area_sum, area_sq = [
                v[h:, w:] - v[:-h, w:] - v[h:, :-w] + v[:-h, :-w] for v in integral
            ]
            energy = np.maximum(area_sq - area_sum**2 / (h * w), 0.1)
            kt = np.fft.rfft2(template, s=shape, axes=(0, 1))
            corr = np.fft.irfft2(spectrum * kt.conjugate(), s=shape, axes=(0, 1))[
                : pix.height - h + 1, : pix.width - w + 1
            ]
            scores = corr / np.sqrt(energy * np.sum(template**2))
            y, x = np.unravel_index(scores.argmax(), scores.shape)
            if scores[y, x] > max(best, 0.54):
                best = float(scores[y, x])
                hit = pymupdf.Rect(
                    (pix.x + x) / scale,
                    (pix.y + y) / scale,
                    (pix.x + x + w) / scale,
                    (pix.y + y + h) / scale,
                )
    return hit


PAGE_DIRECTIONS = {"left": (-1, 0), "right": (1, 0), "above": (0, -1), "below": (0, 1)}
CARDINALS = {"north": (0, -1), "south": (0, 1), "east": (1, 0), "west": (-1, 0)}
MAP_DIRECTIONS = {*PAGE_DIRECTIONS, *CARDINALS}


def safe_map_names(roles):
    labels = [roles[k]["label"] for k in ("feature", "reference")]
    return _norm(labels[0]) != _norm(labels[1]) and all(
        re.fullmatch(r"[\wÀ-žΑ-ω\u3400-\u9fff][\wÀ-žΑ-ω\u3400-\u9fff ’'().-]{0,58}", text)
        for text in labels
    )


def _crossings(outline, point, axis):
    """Signed distances to the shoreline on the line through the feature, not its label centre."""
    normal = pymupdf.Point(-axis.y, axis.x)
    along = []
    for a, b in zip(outline, outline[1:]):
        av = (a - point) * normal
        bv = (b - point) * normal
        if (av > 0) == (bv > 0):
            continue
        hit = a + (b - a) * (av / (av - bv))
        along.append((hit - point) * axis)
    return along


def _coast_outlines(page, clip):
    # A small, closed, filled native polygon can independently locate a mapped
    # region. Compound, open, cropped and curved paths go back to visual review.
    outlines = []
    for path in page.get_drawings():
        items = path["items"]
        if not path.get("fill") or not 3 <= len(items) <= 4096:
            continue
        if not all(i[0] == "l" for i in items):
            continue
        if not all(a[2] == b[1] for a, b in zip(items, items[1:])):
            continue
        points = [items[0][1], *(i[2] for i in items)]
        if points[0] != points[-1]:
            if not path.get("closePath"):
                continue
            points.append(points[0])
        if clip.contains(path["rect"] * page.rotation_matrix):
            outlines.append([pt * page.rotation_matrix for pt in points])
    return outlines


def raster_coast_reviewable(context, roles, direction):
    """Can the user inspect a named feature, its reference and the requested bearing together?"""
    sea, land = (context.box(roles[key]["bbox"]) for key in ("feature", "reference"))
    if sea == land or not any(
        all((frame & box).get_area() >= 0.8 * box.get_area() for box in (sea, land))
        for frame in context.frames
    ):
        return False
    if direction in PAGE_DIRECTIONS:
        axis = pymupdf.Point(*PAGE_DIRECTIONS[direction])
    else:
        if not hasattr(context, "_raster_map_axes"):
            from deeptutor.subjects.courseware_focus_compass import compass_hint

            context._raster_map_axes = context.compass_axes() or compass_hint(
                context.page, context.clip
            )
        if not context._raster_map_axes:
            return False
        north, east = context._raster_map_axes
        axis = {"north": north, "east": east, "south": -north, "west": -east}[direction]
    # Disjoint proposed extents in the opposite direction are inconsistent.
    # Overlap supplies no coastline evidence; it merely leaves a reading to inspect.
    return max(p * axis for p in (sea.tl, sea.tr, sea.bl, sea.br)) > min(
        p * axis for p in (land.tl, land.tr, land.bl, land.br)
    )


def coastal_side(context, roles):
    """Require a named region and the side of its boundary at the sea's position.

    A native text search establishes a label, not the extent of the region.
    An approximate raster match or a model's large label box cannot supply a coastline.
    """
    direction = roles["direction"]["label"].casefold().strip()
    if direction not in MAP_DIRECTIONS:
        return None, None
    # Fail closed on bitmaps and on ambiguous/duplicated native labels.
    names = [roles[k] for k in ("feature", "reference")]
    if not context.words:
        return None, None
    native_words = {t for t, _ in context.words}
    if not all(all(_norm(t) in native_words for t in role["label"].split()) for role in names):
        return None, None
    labels = [context.map_word(entry) for entry in names]
    if any(box is None for box in labels) or labels[0].intersects(labels[1]):
        return None, None
    water, land = map(_centre, labels)
    if not hasattr(context, "_coast_outlines"):
        context._coast_outlines = _coast_outlines(context.page, context.clip)
    horizontal = pymupdf.Point(1, 0)
    enclosing = [
        poly
        for poly in context._coast_outlines
        if sum(d > 0 for d in _crossings(poly, land, horizontal)) % 2 == 1
    ]
    if len(enclosing) != 1:
        return None, None
    basis = "page"
    side = direction
    if direction in CARDINALS:
        compass = context.compass_axes()
        if compass:
            north, east = compass
            axis = {"north": north, "east": east, "south": -north, "west": -east}[direction]
            basis = "geographic"
        else:
            # Never infer the page orientation from the proposed bearing. The
            # review can only show a paper position independently read below.
            tests = []
            for side, vector in PAGE_DIRECTIONS.items():
                crossings = _crossings(enclosing[0], water, pymupdf.Point(*vector))
                if len(crossings) >= 2 and max(crossings) < -1:
                    tests.append(side)
            return (tests[0], "page_only") if len(tests) == 1 else (None, None)
    else:
        axis = pymupdf.Point(*PAGE_DIRECTIONS[direction])
    crossings = _crossings(enclosing[0], water, axis)
    if len(crossings) < 2:
        return None, None
    if max(crossings) < -1:
        return side, basis
    if min(crossings) > 1:
        return None, "contradicted"
    return None, None


def map_reading(context, roles):
    directions = PAGE_DIRECTIONS
    cardinals = CARDINALS
    direction = roles["direction"]["label"].casefold().strip()
    if direction not in directions and direction not in cardinals:
        return None
    first, second = roles["feature"], roles["reference"]
    if _norm(first["label"]) == _norm(second["label"]):
        return None
    if not all(
        re.fullmatch(r"[\wÀ-žΑ-ω\u3400-\u9fff][\wÀ-žΑ-ω\u3400-\u9fff ’'().-]{0,58}", e["label"])
        for e in (first, second)
    ):
        return None
    if context is None or not context.clip:
        boxes = [pymupdf.Rect(e["bbox"]) for e in (first, second)]
    else:
        boxes = []
        for entry in (first, second):
            box = context.map_word(entry)
            if box is None:
                return None
            boxes.append(box)
    a, b = boxes
    if a.intersects(b):
        return None
    delta = _centre(a) - _centre(b)
    compass = context.compass_axes() if context and context.clip else None
    if direction in directions:
        vx, vy = directions[direction]
    elif compass:
        north, east = compass
        axis = {"north": north, "south": -north, "east": east, "west": -east}[direction]
        vx, vy = axis.x, axis.y
    else:
        if not context or not context.clip:
            return None
        vx, vy = cardinals[direction]
    if (delta.x * vx + delta.y * vy) / max(0.01, abs(delta)) < 0.86:
        return None
    if direction in directions or compass:
        return f"{first['label']} · {direction} · {second['label']}"
    relative = {"north": "above", "south": "below", "east": "right", "west": "left"}[direction]
    return f"{first['label']} · {relative} · {second['label']}（若方向标指向图上方，地理方位为 {direction}；请核实两处地名与方向标）"


def morphology(entries):
    """Only quote an observable form. Do not copy the surrounding material or causal interpretation."""
    pure = re.compile(
        r"(?:(?:narrow(?:ed)?|wid(?:e|ened)|broad|straight|curved|lobed|irregular|seaward|"
        r"prominent|pale|dark|branched|rounded|angular|protruding)\s+)*(?:boundary|edge|outline|"
        r"contour|branch|channel|lobe|protrusion)|(?:曲折|圆形|分叉|向海|叶瓣状|较窄|较宽|突出的)*(?:边缘|轮廓|河道|突出部)",
        re.I,
    )
    complete = all(pure.fullmatch(e["label"]) for e in entries)
    if complete:
        return f"{entries[0]['label']} → {entries[1]['label']}", entries, False
    # Recover independent, positively stated wording even inside a longer label.
    # Exclude comparisons: size, cause and material require their own evidence.
    tail = re.compile(
        r"[a-z -]{1,64} with ((?:lobed|straight|curved|branched|rounded|angular|protruding) (?:seaward |outer |inner )?(?:edge|outline|contour|boundary))"
        r"|[\u3400-\u9fff]{1,24}(?:呈|可见)((?:向海)?(?:叶瓣状|分叉|弯曲)的?(?:边缘|轮廓))",
        re.I,
    )
    results = []
    for entry in entries:
        label = entry["label"]
        if pure.fullmatch(label):
            results.append(entry)
            continue
        if re.search(
            r"\b(?:not|no|without|perhaps|if|maybe|unclear|uncertain|possibly|might|could|cannot|like|unlike|similar|appears?|may|lacks?|absent|unlikely)\b|未见|没有|不明|可能|无法|好像",
            label,
            re.I,
        ):
            continue
        match = tail.fullmatch(label)
        if match:
            results.append(dict(entry, label=match[1] or match[2]))
    if not results:
        return None
    text = " · ".join(
        ("图① " if e["role"] == "before_shape" else "图② ") + e["label"] for e in results
    )
    return text, results, True
