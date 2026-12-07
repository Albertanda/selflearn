"""Check selected OCR against the same physical page in the reverse direction."""

from __future__ import annotations

from collections import defaultdict
from decimal import Decimal, InvalidOperation
import re
import unicodedata

from deeptutor.subjects.courseware_figure_semantics import _page_box
from deeptutor.subjects.courseware_semantics import digest

_NUMBER = re.compile(r"[+−-]?(?:\d+(?:\.\d*)?|\.\d+)")
# A continuous column of short labels is distinct from sentences, citations and program text.
_LABEL = re.compile(r"[^\W\d_]+(?:[ '\u2019.-][^\W\d_]+){0,5}", re.UNICODE)
_PROTECTED = re.compile(r"^\s*(?:\x60{3,}|~{3,})")


def _key(s):
    return " ".join(unicodedata.normalize("NFC", s).split()).casefold()


def _rows(text):
    rows = []
    fence = None
    block_end = None
    for line in re.finditer(r"[^\r\n]+|\r?\n", text):
        value = line.group()
        if value in ("\n", "\r\n"):
            continue
        stripped = value.strip()
        marker = _PROTECTED.match(value)
        was_fenced = fence is not None
        if marker:
            token = marker.group().strip()
            if fence is None:
                fence = token
            elif token[0] == fence[0] and len(token) >= len(fence):
                fence = None
        protected = was_fenced or bool(marker) or value.startswith(("    ", "\t"))
        if not protected:
            if block_end:
                protected = True
                if block_end in value:
                    block_end = None
            else:
                # Literal quotations and multiline math/code are allowed to contain
                # runs of unpunctuated words, variable names or numeric literals.
                for opening, closing in (
                    ("$$", "$$"),
                    (r"\[", r"\]"),
                    ("“", "”"),
                    ("「", "」"),
                    ("<pre", "</pre>"),
                    ("<code", "</code>"),
                ):
                    if stripped.startswith(opening):
                        protected = True
                        if closing not in stripped[len(opening) :]:
                            block_end = closing
                        break
        start = line.start() + len(value) - len(value.lstrip())
        rows.append((start, start + len(stripped), stripped, protected))
    return rows


def _label_exhibits(figures):
    located = []
    for f in figures:
        objects = [o for o in f.get("objects", ()) if o.get("bbox") and o.get("label")]
        if not objects:
            continue
        if f.get("kind") in {"map", "table"}:
            located.append(f)
        elif f.get("kind") in {"chart", "diagram"}:
            # Require labels in multiple distinct columns and rows in the crop.
            # A prose passage with an illustration is not a table of names.
            boxes = [o["bbox"] for o in objects]
            xs = {(round((b[0] + b[2]) / 2, 1)) for b in boxes}
            ys = {(round((b[1] + b[3]) / 2, 1)) for b in boxes}
            if len(xs) >= 2 and len(ys) >= 2:
                located.append(f)
    return located


def _label_gaps(text, rows, exhibits, native_lines):
    if not exhibits:
        return []
    supported = {_key(v) for box, v in native_lines if box and v.strip()}
    for f in exhibits:
        supported.update(_key(o["label"]) for o in f["objects"] if o.get("bbox") and o.get("label"))
    gaps = []
    i = 0
    while i < len(rows):
        j = i
        while j < len(rows):
            a, b, s, protected = rows[j]
            if (
                protected
                or not _LABEL.fullmatch(s)
                or (j > i and text[rows[j - 1][1] : a].count("\n") > 1)
            ):
                break
            j += 1
        # Require actual cartographic evidence plus a label column, never an isolated word.
        # On a mixed layout also require the column to include a source-mapped
        # anchor. This excludes unrelated bullet points and ordinary wrapped prose.
        if j - i >= 4 and any(_key(r[2]) in supported for r in rows[i:j]):
            missing = None
            for k in range(i, j + 1):
                if k != j and _key(rows[k][2]) not in supported:
                    if missing is None:
                        missing = rows[k][0]
                elif missing is not None:
                    gaps.append((missing, rows[k - 1][1]))
                    missing = None
        i = max(j, i + 1)
    return gaps


def _numeric_value(s):
    if not _NUMBER.fullmatch(s):
        return None
    try:
        return Decimal(s.replace("−", "-"))
    except InvalidOperation:
        return None


def _intersects(a, b):
    return bool(a and b and a[0] < b[2] and b[0] < a[2] and a[1] < b[3] and b[1] < a[3])


def _axis_ticks(rows, native_lines, figures, slot_lines):
    """Locate a reading within one printed row, using two agreeing nearby tick labels."""
    numeric = [
        (b, s.strip()) for b, s in native_lines if b and _numeric_value(s.strip()) is not None
    ]
    if not numeric:
        return []
    slots = [(b, s.strip()) for b, s in slot_lines if b and _numeric_value(s.strip()) is not None]
    visible = {(tuple(b), s) for b, s in numeric}
    candidates = defaultdict(list)
    vals = [_numeric_value(s) if not protected else None for _, _, s, protected in rows]
    for f in figures:
        if f.get("kind") != "chart":
            continue
        for row in f.get("values", []):
            box = _page_box(f, row)
            value = row.get("value")
            if not isinstance(value, str) or not box or _numeric_value(value) is None:
                continue
            occupied = [
                (b, s)
                for b, s in numeric
                if box[0] <= (b[0] + b[2]) / 2 <= box[2] and box[1] <= (b[1] + b[3]) / 2 <= box[3]
            ]
            if len(occupied) != 1:
                continue
            orig_box, printed = occupied[0]
            # Match within the same horizontal/vertical baseline of the original chart.
            for axis in (0, 1):
                cross = 1 - axis
                band = sorted(
                    (
                        (b, s)
                        for b, s in slots
                        if _intersects(b, f["bbox"])
                        and abs((b[cross] + b[cross + 2]) - (orig_box[cross] + orig_box[cross + 2]))
                        <= 0.4 * min(b[cross + 2] - b[cross], orig_box[cross + 2] - orig_box[cross])
                    ),
                    key=lambda z: z[0][axis],
                )
                if len(band) < 3:
                    continue
                slot = band.index((orig_box, printed))
                near = sorted(
                    (j for j, (b, s) in enumerate(band) if j != slot and (tuple(b), s) in visible),
                    key=lambda j: abs(j - slot),
                )[:2]
                if len({_numeric_value(band[j][1]) for j in near}) != 2:
                    continue
                hits = []
                for i, val in enumerate(vals):
                    if val is None:
                        continue
                    if all(
                        0 <= i + j - slot < len(rows)
                        and vals[i + j - slot] == _numeric_value(band[j][1])
                        for j in near
                    ):
                        hits.append(i)
                if len(hits) != 1:
                    continue
                i = hits[0]
                if vals[i] == _numeric_value(printed):
                    continue
                # If other digits changed as well, the row might have been linearized
                # in a different order. This comparison only corrects a single glyph.
                seen = rows[i][2]
                left = 0
                while left < min(len(seen), len(printed)) and seen[left] == printed[left]:
                    left += 1
                tail_seen, tail_printed = seen[left:], printed[left:]
                while tail_seen and tail_printed and tail_seen[-1] == tail_printed[-1]:
                    tail_seen, tail_printed = tail_seen[:-1], tail_printed[:-1]
                if max(len(tail_seen), len(tail_printed)) != 1:
                    continue
                # The crop must be separate pixels; shared model output is not a second witness.
                candidates[i].append((printed, orig_box, value, f["image_sha256"]))
    return [(i, v) for i, v in candidates.items()]


_CITED_AUTHOR = re.compile(
    r"《(?P<title>[^《》\r\n]{2,100})》[ \t]*(?P<author>[\u3400-\u9fff]{2,4}?)(?=\s*[,，、;；]|(?:等)?[著编譯译])"
)


def cited_title(text):
    return _CITED_AUTHOR.search(text) is not None


def _citation_conflicts(text, lines):
    printed = defaultdict(list)
    for box, line in lines:
        if box:
            for match in _CITED_AUTHOR.finditer(line):
                printed[_key(match["title"])].append((box, match["author"], match.group()))
    found = list(_CITED_AUTHOR.finditer(text))
    for match in found:
        key = _key(match["title"])
        entries = printed[key]
        if len(entries) != 1 or sum(_key(m["title"]) == key for m in found) != 1:
            continue
        box, other, original = entries[0]
        seen = match["author"]
        if len(seen) == len(other) and sum(a != b for a, b in zip(seen, other)) == 1:
            yield (*match.span("author"), other, box, original)


def check(*, text, source, page, slide, evidence, figures, original, candidate_id):
    page_pixels = evidence.get("image_sha256")
    rows = _rows(text)
    lines = original.get("support_lines", original.get("lines", []))
    bound = [
        f
        for f in figures
        if f.get("source_sha256") == source
        and f.get("page") == page
        and f.get("slide_id") == slide
        and f.get("image_sha256")
        and f.get("image_sha256") != page_pixels
    ]
    issues = []

    def add(kind, a, b, other, box, proofs, reason, **flags):
        issues.append(
            dict(
                issue_id=digest(
                    [kind, source, page, slide, candidate_id, page_pixels, a, b, proofs]
                ),
                kind=kind,
                page=page,
                slide_id=slide,
                source_sha256=source,
                bbox=box,
                start=a,
                end=b,
                reading=text[a:b],
                alternative=other,
                reading_source="当前草稿",
                alternative_source="原件可见字符",
                evidence=proofs,
                reason=reason,
                **flags,
            )
        )

    for a, b, author, box, original_line in _citation_conflicts(text, lines):
        add("citation_author_conflict", a, b, author, box,
            [{"source": "原件同页同书名的署名", "sha256": source, "quote": original_line}],
            "书名在本页唯一，署名有两种读法，请对照原页。", display_alternatives=True)

    exhibits = _label_exhibits(bound)
    for a, b in _label_gaps(text, rows, exhibits, lines):
        proofs = [{"source": "原件图表裁区", "sha256": f["image_sha256"]} for f in exhibits]
        add(
            "unlocated_labels",
            a,
            b,
            "",
            exhibits[0]["bbox"] if len(exhibits) == 1 else None,
            proofs,
            "这组名称只出现在整页照录中，尚未定位到原件。请对照原图核实。",
            quarantine=True,
        )
    for i, v in _axis_ticks(rows, lines, bound, original.get("numeric_layout", lines)):
        if len({s for s, _, _, _ in v}) != 1 or len({tuple(b) for _, b, _, _ in v}) != 1:
            continue
        printed, box, _, _ = v[0]
        supporting = all(_numeric_value(s) == _numeric_value(printed) for _, _, s, _ in v)
        proof = [{"source": "同位置原生刻度与相邻刻度", "sha256": source}]
        if supporting:
            proof.append({"source": "独立裁区照录", "sha256": v[0][3]})
        a, b, _, _ = rows[i]
        add(
            "axis_tick_conflict",
            a,
            b,
            printed,
            box,
            proof,
            "该刻度有不同读法，已按同一轴的相邻刻度定位。",
        )
    return issues


def visible_pdf_line(page):
    """Check a rawdict line against painted glyphs, including later occluders on that line."""
    strokes = {
        d["seqno"]: d
        for d in page.get_drawings()
        if d.get("type") == "s" and len(d.get("items", [])) == 1 and d["items"][0][0] == "l"
    }

    def stroke_misses(idx, box):
        # The bbox log includes unused corners of a diagonal stroke's enclosing rectangle.
        # Test the actual segment against a glyph rectangle expanded by the pen radius.
        drawing = strokes.get(idx)
        if not drawing or not drawing.get("width"):
            return False
        radius = drawing["width"] / 2
        if any(cap == 2 for cap in drawing.get("lineCap", ())):
            radius *= 1.415  # upper bound for a square cap
        _, start, end = drawing["items"][0]
        low, high = 0.0, 1.0
        for axis in (0, 1):
            delta = end[axis] - start[axis]
            mn, mx = box[axis] - radius, box[axis + 2] + radius
            if delta == 0:
                if not mn <= start[axis] <= mx:
                    return True
                continue
            first, last = sorted(((mn - start[axis]) / delta, (mx - start[axis]) / delta))
            low, high = max(low, first), min(high, last)
            if low > high:
                return True
        return False

    spans = page.get_texttrace()
    paints = page.get_bboxlog()
    by_seq = defaultdict(list)
    glyphs = defaultdict(list)
    step = max(1, max(page.rect.width, page.rect.height) / 32)
    bins = defaultdict(set)

    def cells(b):
        x, y, r, d = (max(0, min(32, int(v // step))) for v in b)
        return ((i, j) for i in range(x, r + 1) for j in range(y, d + 1))

    for seq, (kind, box) in enumerate(paints):
        if kind != "ignore-text":
            for cell in cells(box):
                bins[cell].add(seq)

    def key(c, origin):
        return (c, round(origin[0], 2), round(origin[1], 2))

    for sp in spans:
        by_seq[sp["seqno"]].append(sp)
        if sp["type"] not in (0, 1) or sp["opacity"] < 0.9 or "glyphless" in sp["font"].lower():
            continue
        for code, _, origin, box in sp["chars"]:
            glyphs[key(chr(code), origin)].append((sp["seqno"], box))

    def readable(glyph):
        choices = glyphs.get(key(glyph["c"], glyph["origin"]))
        if not choices:
            return False
        # The last matching glyph includes fill-and-stroke fonts painted twice at one position.
        seq, box = choices[-1]
        later = {
            i
            for cell in cells(box)
            for i in bins[cell]
            if i > seq and _intersects(paints[i][1], box)
        }
        translucent = 0
        for idx in later:
            if not by_seq[idx]:
                if stroke_misses(idx, box):
                    continue
                return False
            for sp in by_seq[idx]:
                if not any(
                    not chr(c).isspace()
                    and min(b[2], box[2]) - max(b[0], box[0]) > 0.05
                    and min(b[3], box[3]) - max(b[1], box[1]) > 0.05
                    for c, _, _, b in sp["chars"]
                ):
                    continue
                # A single light text watermark leaves the underlying solid characters visible.
                if sp["opacity"] > 0.15 or translucent:
                    return False
                translucent += 1
        return True

    def line_visible(line):
        chars = [c for s in line["spans"] for c in s.get("chars", ()) if c["c"].strip()]
        return bool(chars) and all(readable(c) for c in chars)

    return line_visible
