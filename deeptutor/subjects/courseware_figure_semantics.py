"""Local, source-bound evidence for figure statements and embedded animations."""

from __future__ import annotations

from collections import Counter
from functools import lru_cache
import hashlib
import io
from pathlib import Path
import posixpath
import re
from xml.etree.ElementTree import ParseError
import zipfile

from PIL import Image

from deeptutor.services.parsing import pptx_formula_objects as pptx
from deeptutor.subjects import courseware_figure_bindings as bindings

_NS = pptx._NS


def _table_values(frame, canvas):
    """Bind a simple native table's values to BOTH headers and the actual cell rectangle."""
    table = frame.find("a:graphic/a:graphicData/a:tbl", _NS)
    box = pptx._bbox([frame], canvas)
    if table is None or box is None:
        return []
    rows = table.findall("a:tr", _NS)
    widths = [int(c.get("w", 0)) for c in table.findall("a:tblGrid/a:gridCol", _NS)]
    heights = [int(r.get("h", 0)) for r in rows]
    if len(widths) < 2 or len(rows) < 2 or min(widths + heights) <= 0:
        return []
    cells = [r.findall("a:tc", _NS) for r in rows]
    if any(len(row) != len(widths) for row in cells):
        return []
    if any(
        any(c.get(k) not in (None, "0", "false") for k in ("hMerge", "vMerge"))
        or any(c.get(k) not in (None, "1") for k in ("gridSpan", "rowSpan"))
        for row in cells
        for c in row
    ):
        return []
    text = [
        [
            " ".join(
                "".join(t.text or "" for t in p.findall(".//a:t", _NS))
                for p in c.findall("a:txBody/a:p", _NS)
            ).strip()
            for c in row
        ]
        for row in cells
    ]
    x, y, r, b = box
    xs, ys = [x], [y]
    for width in widths:
        xs.append(xs[-1] + width / sum(widths) * (r - x))
    for height in heights:
        ys.append(ys[-1] + height / sum(heights) * (b - y))
    values = []
    for i in range(1, len(rows)):
        for j in range(1, len(widths)):
            row, column, value = text[i][0], text[0][j], text[i][j]
            if row and column and value:
                values.append(([xs[j], ys[i], xs[j + 1], ys[i + 1]], row, column, value))
    return values


def _table_match(native, box, row):
    if not box:
        return False
    matches = []
    for b, heading, column, content in native.get("cells", []):
        if not (box[0] < (b[0] + b[2]) / 2 < box[2] and box[1] < (b[1] + b[3]) / 2 < box[3]):
            continue
        if row["label"] not in {
            f"{heading} / {column}",
            f"{column} / {heading}",
            f"{heading} · {column}",
            f"{column} · {heading}",
        }:
            continue
        unit = row.get("unit") or ""
        if (
            content == (row["value"] + " " + unit).strip()
            or content == row["value"] + unit
            or unit
            and content == row["value"]
            and column.endswith(("(" + unit + ")", "（" + unit + "）", "[" + unit + "]"))
        ):
            matches.append(b)
    return len(matches) == 1


_CHART_NS = dict(_NS, c="http://schemas.openxmlformats.org/drawingml/2006/chart")
_COLORS = {
    "ff0000": ("red", "红色"),
    "0000ff": ("blue", "蓝色"),
    "00ff00": ("lime", "亮绿色"),
    "000000": ("black", "黑色"),
}


def _pdf_legend_series(page, lines):
    """Associate an isolated horizontal swatch with a printed label on the same baseline."""
    swatches = []
    paints = page.get_bboxlog()
    width, height = page.rect.width, page.rect.height
    for draw in page.get_drawings():
        items = draw.get("items", [])
        if (
            draw.get("type") != "s"
            or draw.get("stroke_opacity", 1) < 0.9
            or len(items) != 1
            or items[0][0] != "l"
        ):
            continue
        _, a, b = items[0]
        half_width = max(float(draw.get("width") or 1), 1) / 2
        bounds = (
            min(a.x, b.x) - half_width,
            min(a.y, b.y) - half_width,
            max(a.x, b.x) + half_width,
            max(a.y, b.y) + half_width,
        )
        # A visible formula can sit beside a swatch hidden by a later paint operation.
        if any(
            kind != "ignore-text"
            and bounds[0] < box[2]
            and box[0] < bounds[2]
            and bounds[1] < box[3]
            and box[1] < bounds[3]
            for kind, box in paints[draw["seqno"] + 1 :]
        ):
            continue
        a, b = a * page.rotation_matrix, b * page.rotation_matrix
        left, right = sorted((a.x / width, b.x / width))
        if abs(a.y - b.y) > 1 or not 0.012 < right - left < 0.15:
            continue
        color = draw.get("color")
        colors = []
        if color and len(color) == 3:
            rgb = "".join(f"{round(max(0, min(v, 1)) * 255):02x}" for v in color)
            colors = ["#" + rgb, *_COLORS.get(rgb, ())]
        dashes = str(draw.get("dashes", "")).partition("]")[0].replace("[", "").strip()
        pattern = dashes.split()
        styles = []
        if not pattern:
            styles = ["solid", "solid line", "实线"]
        elif len(pattern) in (1, 2) and all(
            re.fullmatch(r"[0-9]+(?:\.[0-9]+)?", v) for v in pattern
        ):
            stroke_width = draw.get("width") or 1
            if float(pattern[0]) > 2 * stroke_width:
                styles = ["dashed", "dashed line", "虚线"]
            elif float(pattern[0]) <= stroke_width:
                styles = ["dotted", "dotted line", "点线"]
        swatches.append(
            (
                left,
                right,
                a.y / height,
                colors + styles + [color + " " + style for color in colors for style in styles],
            )
        )
    candidates = []
    for box, label in lines:
        matching = [
            (x0, y, styles)
            for x0, x1, y, styles in swatches
            if 0 < box[0] - x1 <= 0.025 and box[1] <= y <= box[3]
        ]
        if len(matching) == 1:
            x0, y, styles = matching[0]
            candidates.append((x0, y, [x0, box[1], box[2], box[3]], label, styles))
    counts = Counter((x, y) for x, y, *_ in candidates)
    return [(b, label, styles) for x, y, b, label, styles in candidates if counts[(x, y)] == 1]


def _chart_series(archive, slide, frame, canvas, rels):
    box = pptx._bbox([frame], canvas)
    chart = frame.find("a:graphic/a:graphicData/c:chart", _CHART_NS)
    if not box or chart is None:
        return []
    target = pptx._related(
        slide, rels.get(chart.get("{" + _NS["r"] + "}id")), "ppt/charts", archive
    )
    if not target:
        return []
    root = pptx.safe_xml(pptx._read_member(archive, target))
    if root.find("c:chart/c:legend", _CHART_NS) is None or any(
        e.get("val", "1") not in {"0", "false"}
        for e in root.findall("c:chart/c:legend/c:legendEntry/c:delete", _CHART_NS)
    ):
        return []
    result = []
    for series in root.findall(".//c:ser", _CHART_NS):
        label = series.find("c:tx/c:v", _CHART_NS)
        if label is None:
            label = series.find("c:tx/c:strRef/c:strCache/c:pt/c:v", _CHART_NS)
        color = series.find("c:spPr/a:ln/a:solidFill/a:srgbClr", _CHART_NS)
        if label is not None and label.text and color is not None and not len(color):
            hex_value = (color.get("val") or "").lower()
            if re.fullmatch("[0-9a-f]{6}", hex_value):
                result.append(
                    (box, label.text.strip(), ["#" + hex_value, *_COLORS.get(hex_value, ())])
                )
    return result


def _series_match(native, figure, row):
    if any(row.get(k) for k in ("axes", "unit", "domain", "conditions")):
        return False  # Those annotations need evidence beyond the series label.
    target = _page_box(figure, row)
    if not target:
        return False
    formula = row.get("formula")
    names = (
        {formula}
        if row.get("label") in ("", None, formula)
        else {row["label"] + ": " + formula, row["label"] + " · " + formula}
    )
    same_style = [
        name
        for box, name, styles in native.get("series", [])
        if max(box[0], target[0]) < min(box[2], target[2])
        and max(box[1], target[1]) < min(box[3], target[3])
        and row.get("style", "").casefold() in styles
    ]
    return len(same_style) == 1 and same_style[0] in names


def source_evidence(path, slides):
    """Only explicit PowerPoint endpoints prove connectivity. They prove no other property."""
    if not path or Path(path).suffix.lower() != ".pptx" or not slides:
        return {}
    evidence = {}
    try:
        with zipfile.ZipFile(path) as archive:
            canvas = None
            if "ppt/presentation.xml" in archive.NameToInfo:
                deck = pptx.safe_xml(pptx._read_member(archive, "ppt/presentation.xml"))
                size = deck.find("p:sldSz", _NS)
                if size is not None:
                    canvas = (int(size.get("cx", 0)), int(size.get("cy", 0)))
            for slide in slides:
                if not slide or slide not in archive.NameToInfo:
                    continue
                root = pptx.safe_xml(pptx._read_member(archive, slide))
                shapes = {}
                lines = []
                positions = {}
                parents = {child: parent for parent in root.iter() for child in parent}

                for sp in root.findall(".//p:sp", _NS):
                    id_node = sp.find("p:nvSpPr/p:cNvPr", _NS)
                    if id_node is not None and id_node.get("hidden") not in {"1", "true"}:
                        label = "".join(t.text or "" for t in sp.findall(".//a:t", _NS)).strip()
                        if label:
                            shapes[id_node.get("id")] = label
                        ancestry = [sp]
                        while ancestry[-1] in parents:
                            ancestry.append(parents[ancestry[-1]])
                        box = pptx._bbox(ancestry[::-1], canvas)
                        if box:
                            positions[id_node.get("id")] = box
                            for para in sp.findall("p:txBody/a:p", _NS):
                                line = "".join(
                                    t.text or "" for t in para.findall(".//a:t", _NS)
                                ).strip()
                                if line:
                                    lines.append((box, line))
                unique = {name for name, count in Counter(shapes.values()).items() if count == 1}
                pairs = set()
                for connector in root.findall(".//p:cxnSp/p:nvCxnSpPr/p:cNvCxnSpPr", _NS):
                    a, b = connector.find("a:stCxn", _NS), connector.find("a:endCxn", _NS)
                    if a is not None and b is not None:
                        ends = (shapes.get(a.get("id")), shapes.get(b.get("id")))
                        if ends[0] != ends[1] and all(label in unique for label in ends):
                            pairs.add(frozenset(ends))
                # Direct children only: grouped shapes require an ancestor transform.
                frames = [
                    f
                    for f in root.findall("p:cSld/p:spTree/p:graphicFrame", _NS)
                    if all(
                        n.get("hidden") not in {"1", "true"} for n in f.findall(".//p:cNvPr", _NS)
                    )
                ]
                cells = [v for frame in frames for v in _table_values(frame, canvas)]
                rels = pptx._rels(archive, slide) if frames else {}
                series = [
                    v
                    for frame in frames
                    for v in _chart_series(archive, slide, frame, canvas, rels)
                ]
                from deeptutor.subjects import courseware_chemistry
                evidence[slide] = {
                    "structures": courseware_chemistry.from_frames(archive, slide, frames, canvas, rels),
                    "printed_labels": {
                        "".join(t.text or "" for t in para.findall(".//a:t", _NS)).strip()
                        for sp in root.findall("p:cSld/p:spTree/p:sp", _NS)
                        if all(n.get("hidden") not in {"1", "true"} for n in sp.findall(".//p:cNvPr", _NS))
                        for para in sp.findall("p:txBody/a:p", _NS)
                    },
                    "connections": pairs,
                    "lines": lines,
                    "cells": cells,
                    "series": series,
                    "positions": {
                        shapes[k]: box for k, box in positions.items() if shapes.get(k) in unique
                    },
                }
    except (OSError, zipfile.BadZipFile, ValueError, KeyError, ParseError):
        return {}
    return evidence


def _page_box(figure, row):
    outer, inner = figure.get("bbox"), row.get("bbox")
    if not outer or not inner:
        return None
    x, y, right, bottom = outer
    return [
        x + inner[0] * (right - x),
        y + inner[1] * (bottom - y),
        x + inner[2] * (right - x),
        y + inner[3] * (bottom - y),
    ]


def _printed_line(lines, box, words):
    """Require one complete original label inside the claimed region; keep signs, case and units."""
    if not box or not words:
        return False
    words = [" ".join(w.split()) for w in words if w]
    if not words:
        return False
    pattern = re.escape(words[0])
    for index, (previous, current) in enumerate(zip(words, words[1:])):
        # A numeric label suffix cannot run into the next number (A1 + 20 vs A + 120).
        require_break = (
            previous[-1].isalnum()
            and current[0].isalnum()
            and (index == 0 or not (previous[-1].isdigit() and current[0].isalpha()))
        )
        separator = r"[\s:：,，;；·|]+" if require_break else r"[\s:：,，;；·|]*"
        pattern += separator + re.escape(current)
    expr = re.compile(pattern)
    matches = [
        s
        for b, s in lines
        if box[0] - 0.002 <= b[0]
        and box[1] - 0.002 <= b[1]
        and b[2] <= box[2] + 0.002
        and b[3] <= box[3] + 0.002
        and expr.fullmatch(" ".join(s.split()))
    ]
    return len(matches) == 1


def assess_readings(figure, source):
    native = source.get(figure.get("slide_id") or figure.get("page"), {})
    lines = native.get("lines", [])
    verified = {}
    for name, fields in (
        ("values", ("label", "value", "unit")),
        ("legends", ("label", "style", "formula", "axes", "unit", "domain", "conditions")),
    ):
        supported = []
        for row in figure.get(name, []):
            grounded = _printed_line(
                lines, _page_box(figure, row), [row.get(k, "") for k in fields]
            )
            if name == "values":
                grounded = row.get("basis") == "printed" and (
                    grounded or _table_match(native, _page_box(figure, row), row)
                )
            if name == "legends" and not grounded and _series_match(native, figure, row):
                supported.append("native_structure")
            else:
                supported.append("printed" if grounded else "visual_inference")
        verified[name] = supported
    layout = bindings.column_bindings(figure) + bindings.caption_bindings(figure, native)
    if layout:
        verified["layout"] = layout
    return verified


def assess_relations(figure, source):
    """Source evidence can corroborate exact statements; an endpoint cannot prove tangency."""
    native = source.get(figure.get("slide_id") or figure.get("page"), {})
    labels = {item["id"]: item["label"] for item in figure.get("objects", [])}
    objects = {o["id"]: o for o in figure.get("objects", [])}
    facts = []
    for r in figure.get("relations", []):
        a, b, desc = labels.get(r["from"], ""), labels.get(r["to"], ""), r["description"].strip()
        # An explicit native connector proves the undirected A—B attachment only,
        # even when the same endpoints occur in a much more elaborate model claim.
        pair = frozenset((a, b))
        connected = pair in native.get("connections", ())
        if connected and figure.get("bbox"):
            # A diagram crop can repeat a label printed elsewhere on the slide.
            # Connecting the right native nodes is meaningful only at these positions.
            for ident in (r["from"], r["to"]):
                observed = _page_box(figure, objects.get(ident, {}))
                actual = native.get("positions", {}).get(labels.get(ident))
                if (
                    not observed
                    or not actual
                    or max(observed[0], actual[0]) >= min(observed[2], actual[2])
                    or max(observed[1], actual[1]) >= min(observed[3], actual[3])
                ):
                    connected = False
                    break
        simple = desc.casefold() in {
            "connected",
            "connected by a line",
            "joined by a line",
            "两点相连",
            "两点有连线",
            "有连线",
            "连接",
        }
        basis = "visual_inference"
        if (
            a
            and b
            and a in desc
            and b in desc
            and _printed_line(native.get("lines", []), _page_box(figure, r), [desc])
        ):
            basis = "printed"
        elif connected and simple:
            basis = "native_structure"
        facts.append({"basis": basis, "native_connection": connected})
    return facts


def animations(path, slide, *, chosen=None):
    """Serve only images embedded on this slide. Names never come from the request."""
    if Path(path).suffix.lower() != ".pptx" or not slide:
        return []
    found, seen = [], set()
    media_bytes = 0
    try:
        with zipfile.ZipFile(path) as z:
            root = pptx.safe_xml(pptx._read_member(z, slide))
            rels = pptx._rels(z, slide)
            for node in root.findall(".//p:pic/p:blipFill/a:blip", _NS):
                target = rels.get(node.get("{" + _NS["r"] + "}embed"))
                if not target:
                    continue
                member = pptx._safe_member(posixpath.join(posixpath.dirname(slide), target))
                if not member or not member.startswith("ppt/media/") or member in seen:
                    continue
                seen.add(member)
                if not member.lower().endswith(".gif") or len(found) >= 32:
                    continue
                media_bytes += z.getinfo(member).file_size
                if media_bytes > 32 * 1024 * 1024:
                    break
                b = pptx._read_member(z, member)
                if b[:6] not in (b"GIF87a", b"GIF89a"):
                    continue
                with Image.open(io.BytesIO(b)) as image:
                    if image.format != "GIF" or image.width * image.height > 12_000_000:
                        continue
                    if not image.is_animated:
                        continue
                    digest = hashlib.sha256(b).hexdigest()
                    if digest == chosen:
                        return b
                    found.append({"id": digest, "width": image.width, "height": image.height})
    except (
        OSError,
        ValueError,
        KeyError,
        Image.DecompressionBombError,
        zipfile.BadZipFile,
        ParseError,
        EOFError,
    ):
        return []
    return found


def for_material(sid, record, figures, *, text_slides=()):
    from deeptutor.subjects import material_reader
    from deeptutor.subjects.workbench_errors import WorkbenchError

    try:
        path = material_reader.resolve_material_file(sid, record)
        stat = path.stat()
        slides = tuple(
            sorted(
                {
                    f.get("slide_id") or f["page"]
                    for f in figures
                    if f.get("objects") or f.get("relations") or f.get("values") or f.get("legends")
                }.union(text_slides),
                key=str,
            )
        )
        return _cached_source(path, record["sha256"], stat.st_ctime_ns, stat.st_size, slides)
    except (OSError, WorkbenchError):
        return {}


@lru_cache(maxsize=24)
def _cached_source(path, digest, change_stamp, size, slides):
    with path.open("rb") as stream:
        if hashlib.file_digest(stream, "sha256").hexdigest() != digest:
            return {}
    if path.suffix.lower() == ".pdf":
        import fitz

        from deeptutor.subjects.courseware_semantics import _visible_reference_text

        result = {}
        try:
            with fitz.open(path) as pdf:
                for n in slides:
                    if type(n) is not int or not 1 <= n <= len(pdf):
                        continue
                    page = pdf[n - 1]
                    from deeptutor.subjects.courseware_body_evidence import visible_pdf_line
                    whole_page_visible = bool(_visible_reference_text(page))
                    line_visible = None if whole_page_visible else visible_pdf_line(page)
                    lines = []
                    support_lines = []
                    numeric_layout = []
                    for block in page.get_text(
                        "rawdict", flags=fitz.TEXTFLAGS_RAWDICT & ~fitz.TEXT_PRESERVE_IMAGES
                    ).get("blocks", []):
                        for line in block.get("lines", []):
                            b = fitz.Rect(line["bbox"]) * page.rotation_matrix
                            w, h = page.rect.width, page.rect.height
                            if w and h:
                                text = "".join(c["c"] for s in line["spans"] for c in s["chars"])
                                entry = ([b.x0 / w, b.y0 / h, b.x1 / w, b.y1 / h], text)
                                if re.fullmatch(r"[+−-]?(?:\d+(?:\.\d*)?|\.\d+)",text.strip()):
                                    numeric_layout.append(entry)
                                if whole_page_visible:
                                    lines.append(entry)
                                if whole_page_visible or line_visible(line):
                                    support_lines.append(entry)
                    images = []
                    for info in page.get_image_info():
                        box = fitz.Rect(info["bbox"]) * page.rotation_matrix
                        if page.rect.width and page.rect.height and not box.is_empty:
                            images.append([box.x0 / page.rect.width, box.y0 / page.rect.height,
                                           box.x1 / page.rect.width, box.y1 / page.rect.height])
                    if lines or support_lines or images:
                        result[n] = {"lines": lines, "support_lines": support_lines, "numeric_layout": numeric_layout, "series": _pdf_legend_series(page, lines), "images": images}
            return result
        except (OSError, ValueError, RuntimeError):
            return {}
    return source_evidence(path, slides)


_CHART_FEATURES = {
    "intersections": r"交点|intersect(?:ions?|s)?|crossings?",
    "zeros": r"零点|函数的根|zeros?|roots?",
    "monotonic_intervals": r"单调区间|增区间|减区间|monoton\w*|intervals? of (?:increase|decrease)|increasing or decreasing",
}


def exercise_gaps(figure, text):
    """Require a plot reading only when an actual question asks for that feature."""
    import re

    if figure.get("kind") != "chart":
        return []
    statements = " ".join(row.get("description", "") for row in figure.get("relations", []))
    values = " ".join(row.get("label", "") for row in figure.get("values", []))
    gaps = []
    for key, pattern in _CHART_FEATURES.items():
        if not re.search(
            r"(?:求|找出|读出|指出|确定|写出|find\b|determine\b|identify\b|read (?:off|the)\b)"
            r"[^。.!?\n]{0,65}(?:" + pattern + r")",
            text,
            flags=re.I,
        ):
            continue
        if not re.search(pattern, statements + " " + values, flags=re.I):
            gaps.append(key)
    return gaps


def _claim_set(figure):
    labels = {row["id"]: row["label"] for row in figure.get("objects", [])}
    claims = {
        " · ".join((labels.get(r["from"], ""), labels.get(r["to"], ""), r["description"]))
        for r in figure.get("relations", [])
    }
    for rows, fields in (
        ("legends", ("label", "style", "formula", "axes", "unit", "domain", "conditions")),
        ("values", ("label", "value", "unit", "basis")),
    ):
        claims.update(
            " · ".join(str(row[k]) for k in fields if row.get(k)) for row in figure.get(rows, [])
        )
    return claims - {""}


def compare_same_crop(sid, mid, requested):
    """An exact image may recur in different lessons. Expose alternative readings on demand."""
    from deeptutor.subjects import courseware_drafts as drafts
    from deeptutor.subjects import material_catalog

    crops = {f.get("image_sha256") for f in requested if _claim_set(f)} - {None, ""}
    if not crops:
        return {}
    by_pixels = {}
    for record in material_catalog.effective_materials(sid)[0]:
        if not drafts.eligible(record):
            continue
        material = record["material_id"]
        state = drafts._state(sid, material)
        if not drafts._match(record, state):
            continue
        for fig in drafts.current_figures(sid, material, state):
            pixels = fig.get("image_sha256")
            if pixels in crops and fig.get("source_sha256") == record["sha256"]:
                claims = _claim_set(fig)
                if claims:
                    by_pixels.setdefault(pixels, []).append(
                        (material, record["filename"], fig, claims)
                    )
    result = {}
    for f in requested:
        own = _claim_set(f)
        others = []
        for material, filename, peer, claims in by_pixels.get(f.get("image_sha256"), []):
            if (material, peer["figure_id"]) == (mid, f["figure_id"]) or claims == own:
                continue
            others.append(
                {
                    "material_id": material,
                    "filename": filename,
                    "page": peer["page"],
                    "source_sha256": peer["source_sha256"],
                    "revision": peer["revision"],
                    "figure_id": peer["figure_id"],
                    "bbox": peer["bbox"],
                    "other_readings": sorted(claims - own),
                    "this_readings": sorted(own - claims),
                }
            )
        if others:
            result[f["figure_id"]] = others
    return result
