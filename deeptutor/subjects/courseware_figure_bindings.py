"""Recover local, source-scoped layout associations without changing the original observation."""

from __future__ import annotations

from collections import Counter
import re


def object_geometry(box):
    """Model object bounds can describe a point or stroke. Crop rectangles cannot."""
    if not isinstance(box, (list, tuple)) or len(box) != 4:
        return None
    if any(type(v) not in (int, float) or not 0 <= v <= 1 for v in box):
        return None
    x, y, r, b = box
    if x > r or y > b:
        return None
    return "point" if x == r and y == b else "line" if x == r or y == b else "area"


_STROKE_NAME = re.compile(
    r"\b(?:axis|axes|line|baseline|stroke|segment|edge|arrow|tick)\b|线|轴|刻度|箭头|边", re.I
)
_POINT_NAME = re.compile(
    r"\b(?:point|mark|marker|dot|vertex|endpoint|intersection)\b|点|标记", re.I
)


def supported_object_geometry(row, label):
    geometry = object_geometry(row.get("bbox"))
    if geometry in (None, "area"):
        return geometry
    role = row.get("geometry") or row.get("kind")
    if role == geometry:
        return geometry
    pattern = _STROKE_NAME if geometry == "line" else _POINT_NAME
    return geometry if pattern.search(label) else None


def _contains(outer, inner):
    return (
        outer[0] <= inner[0]
        and outer[1] <= inner[1]
        and outer[2] >= inner[2]
        and outer[3] >= inner[3]
    )


def add_panel_context(figure):
    """A relation has a named parent only when both targets and its mark share one panel."""
    objects = {row["id"]: row for row in figure["objects"]}
    counts = Counter(row["label"] for row in objects.values())
    for rel in figure["relations"]:
        ends = [objects[k] for k in (rel["from"], rel["to"])]
        if not any(counts[row["label"]] > 1 for row in ends):
            continue
        boxes = [row["bbox"] for row in ends] + [rel["bbox"]]
        parents = [
            row
            for row in objects.values()
            if row not in ends
            and counts[row["label"]] == 1
            and all(_contains(row["bbox"], box) and box != row["bbox"] for box in boxes)
        ]
        if len(parents) == 1:
            rel["panel"] = parents[0]["label"]
            rel["panel_ref"] = parents[0]["id"]


_HEADER = re.compile(
    r"\b(?:(?:column|category)\s+head(?:er|ing)|column\s+category|column\s+(?:title|heading))\b|列标题|表头|列类别",
    re.I,
)


def column_bindings(figure):
    """State column placement only for repeated aligned rows beneath explicit headers."""
    objects = {o["id"]: o for o in figure["objects"]}
    header_ids = {r["from"] for r in figure["relations"] if _HEADER.search(r["description"])}
    heads = sorted((objects[k] for k in header_ids), key=lambda o: o["bbox"][0])
    if not 2 <= len(heads) <= 12:
        return []
    if len({o["label"] for o in heads}) != len(heads):
        return []
    for a, b in zip(heads, heads[1:]):
        if a["bbox"][2] >= b["bbox"][0] or min(a["bbox"][3], b["bbox"][3]) <= max(
            a["bbox"][1], b["bbox"][1]
        ):
            return []
    bottom = max(h["bbox"][3] for h in heads)
    peers = [o for o in objects.values() if o["bbox"][1] > bottom and o["bbox"][3] > o["bbox"][1]]
    # A column is defined by its header centres and separation from the next one.
    mids = [(h["bbox"][0] + h["bbox"][2]) / 2 for h in heads]
    bounds = [
        max(0, mids[0] - (mids[1] - mids[0]) / 2),
        *[(a + b) / 2 for a, b in zip(mids, mids[1:])],
        min(1, mids[-1] + (mids[-1] - mids[-2]) / 2),
    ]

    def column(row):
        x, _, r, _ = row["bbox"]
        hits = [i for i in range(len(heads)) if bounds[i] <= x <= r <= bounds[i + 1]]
        return hits[0] if len(hits) == 1 else None

    explicit = {(r["from"], r["to"]) for r in figure["relations"] if r["from"] in header_ids}
    captions = {
        r["from"]: r["to"]
        for r in figure["relations"]
        if re.search(r"label(?:l)?ed by (?:a )?caption|图注|下方标签", r["description"], re.I)
        and objects[r["from"]]["bbox"][3] <= objects[r["to"]]["bbox"][1]
    }
    out = []
    for row in peers:
        i = column(row)
        if i is None or (heads[i]["id"], row["id"]) in explicit:
            continue
        if any(
            parent == heads[i]["id"] and captions.get(child) == row["id"]
            for parent, child in explicit
        ):
            continue
        top, bot = row["bbox"][1::2]
        center = (top + bot) / 2
        peers_at_y = [o for o in peers if o["bbox"][1] < center < o["bbox"][3]]
        # Include a complete row only. Overlaid labels, spanning cells and staggered
        # layouts do not prove a rectangular table.
        if len(peers_at_y) != len(heads) or {column(o) for o in peers_at_y} != set(
            range(len(heads))
        ):
            continue
        if any(
            max((bot - top), (o["bbox"][3] - o["bbox"][1]))
            > 2.5 * min((bot - top), (o["bbox"][3] - o["bbox"][1]))
            for o in peers_at_y
        ):
            continue
        caption = objects.get(captions.get(row["id"]))
        if (
            caption
            and column(caption) == i
            and any(o["id"] == caption["id"] and o["bbox"][1] < o["bbox"][3] for o in peers)
        ):
            # The linked caption in that column provides the readable label.
            row = caption
        if any(o["bbox"] == row["bbox"] and o["group"] == heads[i]["label"] for o in out):
            continue
        out.append(
            {
                "kind": "column",
                "group": heads[i]["label"],
                "label": row["label"],
                "bbox": row["bbox"],
                "heading_bbox": heads[i]["bbox"],
                "basis": "visual_layout",
            }
        )
    return out


_DATE = re.compile(r"(?:\d{4}\s*年\s*\d{1,2}\s*月\s*\d{1,2}\s*日|\d{4}[-/.]\d{1,2}[-/.]\d{1,2})")


def caption_bindings(figure, native):
    """Bind two independently placed image XObjects and their immediate dated captions."""
    pairs = sorted(
        (b for b in native.get("images", []) if _contains(figure["bbox"], b)), key=lambda b: b[0]
    )
    if len(pairs) != 2:
        return []
    a, b = pairs
    ah, bh = a[3] - a[1], b[3] - b[1]
    if (
        a[2] > b[0]
        or min(ah, bh) <= 0
        or min(a[3], b[3]) - max(a[1], b[1]) < 0.9 * max(ah, bh)
        or b[0] - a[2] > min(a[2] - a[0], b[2] - b[0]) / 2
    ):
        return []
    captions = []
    for box in pairs:
        candidates = [
            (rect, text.strip())
            for rect, text in native.get("support_lines", native.get("lines", []))
            if box[0] <= rect[0] < rect[2] <= box[2]
            and 0 <= rect[1] - box[3] <= 0.05
            and _DATE.fullmatch(text.strip())
        ]
        if len(candidates) != 1:
            return []
        captions.append(candidates[0])
    if abs(captions[0][0][1] - captions[1][0][1]) > 0.015:
        return []
    return [
        {
            "kind": "image_caption",
            "group": side,
            "label": text,
            "bbox": box,
            "caption_bbox": rect,
            "coordinates": "display_page",
            "basis": "native_layout",
        }
        for side, box, (rect, text) in zip(("left", "right"), pairs, captions)
    ]


def layout_text(row):
    if row["kind"] == "image_caption":
        return f"{'左图' if row['group'] == 'left' else '右图'}下方标注：{row['label']}"
    return f"{row['group']} 栏 · {row['label']}"
