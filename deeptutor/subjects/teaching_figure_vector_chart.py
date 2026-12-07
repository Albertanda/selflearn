"""Calibrated summaries of repeated, labelled vector markers on two linear axes."""

from __future__ import annotations

from collections import defaultdict
import math
import re

NUMBER = re.compile(r"[-+−]?(?:\d+(?:\.\d*)?|\.\d+)")


def _tick_scale(words, axis):
    # Group numeric labels on the same text baseline/edge. Accept exactly one
    # linear scale, to avoid combining multiple panels or right-hand ordinates.
    groups = []
    for row in words:
        if not NUMBER.fullmatch(row[4]):
            continue
        x0, y0, x1, y1, label = row[:5]
        at, along = (y0, (x0 + x1) / 2) if axis == "x" else (x1, (y0 + y1) / 2)
        bucket = next((v for v in groups if abs(at - v[0]) < 1.2), None)
        if bucket is None:
            bucket = [at, []]
            groups.append(bucket)
        bucket[1].append((along, float(label.replace("−", "-"))))
    accepted = []
    for at, pts in groups:
        pts.sort()
        if len(pts) < 3:
            continue
        p0, v0 = pts[0]
        p1, v1 = pts[-1]
        if p1 - p0 < 16 or not math.isfinite(v1 - v0) or v1 == v0:
            continue
        slope = (v1 - v0) / (p1 - p0)
        if all(abs((v - v0) / slope + p0 - p) < 1.0 for p, v in pts):
            accepted.append((p0, v0, p1, slope, at))
    return accepted[0] if len(accepted) == 1 else None


def marker_observations(page, target):
    import fitz

    if page.rotation or target is None:
        return
    w, h = page.rect.width, page.rect.height
    clip = fitz.Rect(*(a * b for a, b in zip(target, (w, h, w, h))))
    words = page.get_text("words", clip=clip)
    xs = _tick_scale(words, "x")
    ys = _tick_scale(words, "y")
    if not xs or not ys:
        return
    left, x0, right, kx, bottom_label = xs
    top, y0, bottom, ky, left_label = ys
    if not (left_label <= left + 1 and bottom_label >= bottom - 1):
        return
    groups = defaultdict(list)
    paints = page.get_bboxlog()
    if len(paints) > 12000:
        return
    for d in page.get_drawings():
        colour = d.get("color")
        r = d["rect"]
        ops = d["items"]
        if not colour or len(colour) != 3 or max(colour) - min(colour) < 0.12 or not ops:
            continue
        if d.get("stroke_opacity", 1) < 0.95 or not clip.contains(r):
            continue
        if max(r.width, r.height) > min(10, (right - left) * 0.06) or max(r.width, r.height) < 0.25:
            continue
        if not (len(ops) == 1 and ops[0][0] == "l" and r.height < 0.03 or 2 <= len(ops) <= 8):
            continue
        if any(
            kind in {"fill-image", "fill-path"}
            and fitz.Rect(b).contains(r)
            and fitz.Rect(b).get_area() > max(1, r.get_area() * 4)
            for kind, b in paints[d["seqno"] + 1 :]
        ):
            continue
        key = (
            tuple(round(c, 3) for c in colour),
            tuple(item[0] for item in ops),
            round(r.width, 1),
            round(r.height, 1),
        )
        groups[key].append(((r.x0 + r.x1) / 2, (r.y0 + r.y1) / 2, r, d["seqno"]))
    for (colour, _, _, _), items in groups.items():
        if not 5 <= len(items) <= 500:
            continue
        # A label printed beside a matching legend glyph binds the colour to
        # the named series. Do not borrow a close caption from a different row.
        labelled = []
        for point in items:
            px, py, r, _ = point
            labels = [
                word
                for word in words
                if not NUMBER.fullmatch(word[4])
                and r.x1 <= word[0] <= r.x1 + 14
                and abs((word[1] + word[3]) / 2 - py) <= 2.5
            ]
            if len(labels) == 1:
                labelled.append((point, labels[0][4]))
        if len(labelled) != 1:
            continue
        legend, label = labelled[0]
        data = sorted(
            (
                point
                for point in items
                if point != legend
                and left - 1 <= point[0] <= right + 1
                and top - (bottom - top) * 0.075 <= point[1] <= bottom + 1
            ),
            key=lambda v: v[0],
        )
        if len(data) < 4 or any(b[0] - a[0] < 1 for a, b in zip(data, data[1:])):
            continue
        peak = min(data, key=lambda p: p[1]) if ky < 0 else max(data, key=lambda p: p[1])
        if sum(abs(p[1] - peak[1]) < 0.2 for p in data) != 1:
            continue
        px, py, r, idx = peak
        x = x0 + (px - left) * kx
        y = y0 + (py - top) * ky
        yield dict(
            text=f"{label}: highest of the {len(data)} plotted markers at x ≈ {x:.3g}, y ≈ {y:.3g}.",
            basis="calibrated_native_markers",
            object_id=f"pdf/{page.number + 1}/path/{idx}",
            bbox=[
                max(0, (r.x0 - 0.5) / w),
                max(0, (r.y0 - 0.5) / h),
                min(1, (r.x1 + 0.5) / w),
                min(1, (r.y1 + 0.5) / h),
            ],
            legend=label,
            colour=colour,
            x=x,
            y=y,
            marker_count=len(data),
            x_range=[x0 + (data[0][0] - left) * kx, x0 + (data[-1][0] - left) * kx],
            precision="read_from_axes",
            requires_review=True,
        )


def single_trace_support(page, target):
    """Bound the support of one continuous ink trace inside a native rectangular plot."""
    from statistics import median

    import fitz
    import numpy as np

    if page.rotation or target is None:
        return
    w, h = page.rect.width, page.rect.height
    clip = fitz.Rect(*(a * b for a, b in zip(target, (w, h, w, h))))
    drawings = page.get_drawings()
    frames = [
        d["rect"]
        for d in drawings
        if d["type"] == "s"
        and len(d["items"]) == 1
        and d["items"][0][0] == "re"
        and clip.contains(d["rect"])
        and d["rect"].width >= clip.width * 0.45
        and d["rect"].height >= clip.height * 0.35
    ]
    if len(frames) != 1:
        return
    frame = frames[0]
    # Require short tick marks terminating at both orthogonal sides of the frame.
    xt = set()
    yt = set()
    for d in drawings:
        if len(d["items"]) != 1 or d["items"][0][0] != "l":
            continue
        r = d["rect"]
        if not frame.contains(r):
            continue
        if r.width < 0.1 and abs(r.y1 - frame.y1) < 1.0 and 0.3 <= r.height <= 0.07 * frame.height:
            xt.add(round(r.x0))
        if r.height < 0.1 and abs(r.x0 - frame.x0) < 1.0 and 0.3 <= r.width <= 0.07 * frame.width:
            yt.add(round(r.y0))
    if len(xt) < 3 or len(yt) < 2:
        return
    scale = min(5, 1000 / frame.width, 850 / frame.height)
    if scale <= 0:
        return
    pix = page.get_pixmap(
        matrix=fitz.Matrix(scale, scale), clip=frame, colorspace=fitz.csGRAY, alpha=False
    )
    ink = np.frombuffer(pix.samples, np.uint8).reshape(pix.height, pix.width) < 150
    height, width = ink.shape
    mx = max(3, round(width * 0.021))
    my = max(3, round(height * 0.023))
    ink[:my, :] = False
    ink[-my:, :] = False
    ink[:, :mx] = False
    ink[:, -mx:] = False
    # Components use 8-connectivity. A tick outside the curve, annotation or
    # legend cannot extend the supported interval through a blank run.
    parent = []

    def root(i):
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    prior = []
    runs = []
    for x in range(mx, width - mx):
        v = np.concatenate(([0], ink[:, x].view(np.uint8), [0]))
        edges = np.flatnonzero(v[1:] != v[:-1])
        now = []
        for ai, bi in zip(edges[::2], edges[1::2]):
            a, b = int(ai), int(bi) - 1
            touching = [i for p, q, i in prior if p <= b + 1 and q >= a - 1]
            if touching:
                i = root(touching[0])
                for j in touching[1:]:
                    parent[root(j)] = i
            else:
                i = len(parent)
                parent.append(i)
            now.append((a, b, i))
            runs.append((x, a, b, i))
            if len(runs) > 130000:
                return
        prior = now
    components = defaultdict(list)
    for x, a, b, i in runs:
        components[root(i)].append((x, a, b))
    traces = []
    for component in components.values():
        left, right = component[0][0], component[-1][0]
        if right - left < 0.42 * width:
            continue
        if len(component) > (right - left + 1) * 1.08:
            continue
        if median(b - a for _, a, b in component) > height * 0.04:
            continue
        traces.append(component)
    if len(traces) != 1:
        return
    trace = traces[0]

    def gx(px):
        return (pix.x + px + 0.5) / scale

    def gy(py):
        return (pix.y + py + 0.5) / scale

    extent = [
        gx(trace[0][0]) / w,
        gy(min(a for _, a, _ in trace)) / h,
        gx(trace[-1][0]) / w,
        gy(max(b for _, _, b in trace)) / h,
    ]
    frac = [(extent[0] * w - frame.x0) / frame.width, (extent[2] * w - frame.x0) / frame.width]
    msg = "A continuous plotted trace is visible within the marked interval."
    yield dict(
        text=msg,
        basis="continuous_pixel_trace",
        object_id=f"pdf/{page.number + 1}/plot/trace",
        bbox=extent,
        support_fraction=frac,
        precision="observed_ink_only",
        requires_review=True,
        uncertainty="No numeric axis calibration. Values outside the visible trace cannot be determined.",
    )
