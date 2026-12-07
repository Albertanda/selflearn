"""Read only original Office objects or PDF geometry. Coordinates are normalized xyxy."""

from __future__ import annotations

import io
import math
from pathlib import Path
from zipfile import ZipFile

from defusedxml.ElementTree import fromstring

from deeptutor.services.parsing.pptx_formula_objects import (
    _ordered_slides,
    _read_member,
    _related,
    _rels,
)

NS = {
    "w": "http://schemas.openxmlformats.org/wordprocessingml/2006/main",
    "p": "http://schemas.openxmlformats.org/presentationml/2006/main",
    "a": "http://schemas.openxmlformats.org/drawingml/2006/main",
    "c": "http://schemas.openxmlformats.org/drawingml/2006/chart",
    "r": "http://schemas.openxmlformats.org/officeDocument/2006/relationships",
}
RID = "{%s}id" % NS["r"]
MAX_ROWS = 512


def bounds(value):
    if not isinstance(value, (tuple, list)) or len(value) != 4:
        raise ValueError("invalid_region")
    x, y, r, b = map(float, value)
    if not (0 <= x < r <= 1 and 0 <= y < b <= 1):
        raise ValueError("invalid_region")
    return [x, y, r, b]


def _meets(box, target):
    if target is None:
        return True
    return (
        box
        and min(box[2], target[2]) > max(box[0], target[0])
        and min(box[3], target[3]) > max(box[1], target[1])
    )


def _pos(xf, group=False):
    if xf is None:
        return None

    def pair(tag, x, y):
        node = xf.find("a:" + tag, NS)
        return float(node.attrib[x]), float(node.attrib[y])

    try:
        x, y = pair("off", "x", "y")
        w, h = pair("ext", "cx", "cy")
        ox, oy = pair("chOff", "x", "y") if group else (0, 0)
        cw, ch = pair("chExt", "cx", "cy") if group else (1, 1)
        angle = math.radians(float(xf.get("rot", 0)) / 60000)
        cos, sin = math.cos(angle), math.sin(angle)
        sx = w / cw * (-1 if xf.get("flipH") in ("true", "1") else 1)
        sy = h / ch * (-1 if xf.get("flipV") in ("true", "1") else 1)
    except (KeyError, AttributeError, TypeError, ValueError, ZeroDivisionError):
        return None

    def transform(px, py):
        dx, dy = (px - ox - cw / 2) * sx, (py - oy - ch / 2) * sy
        return x + w / 2 + dx * cos - dy * sin, y + h / 2 + dx * sin + dy * cos

    return transform


def _shape_rows(tree, canvas, target, parents=(), depth=0):
    if depth > 36:
        return
    for sh in tree:
        tag = sh.tag.split("}")[-1]
        marker = sh.find("*/p:cNvPr", NS)
        if marker is not None and marker.get("hidden") in ("1", "true"):
            continue
        if tag == "grpSp":
            xf = _pos(sh.find("p:grpSpPr/a:xfrm", NS), True)
            yield from _shape_rows(sh, canvas, target, parents + (xf,), depth + 1)
            continue
        if tag not in {"sp", "pic", "cxnSp", "graphicFrame"}:
            continue
        xp = "p:xfrm" if tag == "graphicFrame" else "p:spPr/a:xfrm"
        xf = _pos(sh.find(xp, NS))
        box = None
        if xf and all(parents):
            pts = [xf(x, y) for x, y in ((0, 0), (1, 0), (1, 1), (0, 1))]
            for parent in reversed(parents):
                pts = [parent(x, y) for x, y in pts]
            xs = [x / canvas[0] for x, _ in pts]
            ys = [y / canvas[1] for _, y in pts]
            lx, ly, rx, by = max(0, min(xs)), max(0, min(ys)), min(1, max(xs)), min(1, max(ys))
            if lx <= rx and ly <= by:
                box = [lx, ly, rx, by]
        if target is not None and (
            not box
            or box[2] < target[0]
            or box[0] > target[2]
            or box[3] < target[1]
            or box[1] > target[3]
        ):
            continue
        prop = sh.find("*/p:cNvPr", NS)
        identity = prop.get("id") if prop is not None else None
        if identity:
            yield sh, identity, box


def _series(root, obj, box):
    for s in root.findall(".//c:ser", NS):
        title = s.findtext("c:tx/c:v", namespaces=NS) or s.findtext(
            "c:tx/c:strRef/c:strCache/c:pt/c:v", namespaces=NS
        )

        def points(role):
            return {
                n.get("idx"): n.findtext("c:v", namespaces=NS)
                for n in s.findall("c:" + role + "//c:pt", NS)
                if n.get("idx") is not None
            }

        xs = points("cat") or points("xVal")
        ys = points("val") or points("yVal")
        series_id = s.find("c:idx", NS)
        sid = series_id.get("val") if series_id is not None else ""
        for i, y in ys.items():
            if i not in xs or y is None or xs[i] is None:
                continue
            yield dict(
                text=f"{title or 'Series ' + sid}: {xs[i]} = {y}",
                basis="native_chart_cache",
                object_id=f"{obj}/series/{sid}/point/{i}",
                bbox=box,
                series=title,
                category=xs[i],
                value=y,
                point_index=i,
                precision="stored_value",
            )


def _word_cell_text(tc):
    return "\n".join(
        "".join(t.text or "" for t in p.findall(".//w:t", NS)) for p in tc.findall("w:p", NS)
    ).strip()


def _word_records(name, z, params):
    main = "word/document.xml"
    root = fromstring(_read_member(z, main))
    anchor = params.get("anchor") or {}
    para = anchor.get("paragraph")
    ordinal = anchor.get("object")
    scope = root
    if para is not None:
        paragraphs = root.findall(".//w:body//w:p", NS)
        if type(para) is not int or not 1 <= para <= len(paragraphs):
            return
        paragraph = paragraphs[para - 1]
        if anchor.get("kind") == "word_table":
            tables = root.findall(".//w:body//w:tbl", NS)
            if (
                name != "native_shapes"
                or type(ordinal) is not int
                or not 1 <= ordinal <= len(tables)
            ):
                return
            table = tables[ordinal - 1]
            if table.find(".//w:p", NS) is not paragraph:
                return
            native_rows = table.findall("w:tr", NS)
            first_row = (
                [_word_cell_text(tc) for tc in native_rows[0].findall("w:tc", NS)]
                if native_rows
                else []
            )
            simple = (
                len(native_rows) > 1
                and len(first_row) > 1
                and len(first_row) == len(set(first_row))
                and all(first_row[1:])
                and all(len(tr.findall("w:tc", NS)) == len(first_row) for tr in native_rows)
                and not any(
                    table.find(".//w:" + tag, NS) is not None
                    for tag in ("vMerge", "gridSpan", "gridBefore", "gridAfter", "tbl")
                )
            )
            for ri, tr in enumerate(native_rows, 1):
                first_cell = tr.find("w:tc", NS)
                same_row = _word_cell_text(first_cell) if first_cell is not None else None
                before = tr.find("w:trPr/w:gridBefore", NS)
                col = 1 + int(before.get("{%s}val" % NS["w"], 0)) if before is not None else 1
                for tc in tr.findall("w:tc", NS):
                    span = tc.find("w:tcPr/w:gridSpan", NS)
                    width = int(span.get("{%s}val" % NS["w"], 1)) if span is not None else 1
                    merge = tc.find("w:tcPr/w:vMerge", NS)
                    text = _word_cell_text(tc)
                    if text:
                        row = dict(
                            text=text,
                            basis="native_table_cell",
                            bbox=None,
                            row=ri,
                            column=col,
                            grid_span=width,
                            vertical_merge=merge.get("{%s}val" % NS["w"], "continue")
                            if merge is not None
                            else None,
                            object_id=f"word/table/{ordinal}/row/{ri}/column/{col}",
                        )
                        if simple and ri > 1 and col > 1 and same_row:
                            row.update(
                                text=f"{same_row} · {first_row[col - 1]}: {text}",
                                cell_text=text,
                                first_row_label=first_row[col - 1],
                                first_column_label=same_row,
                            )
                        yield row
                    col += width
            return
        drawings = [
            n for n in paragraph.iter() if n.tag.split("}")[-1] in {"drawing", "pict", "object"}
        ]
        if type(ordinal) is not int or not 1 <= ordinal <= len(drawings):
            return
        scope = drawings[ordinal - 1]
    if name == "native_chart":
        rid = params.get("relationship_id")
        desired = params.get("part") or anchor.get("part")
        rels = _rels(z, main)
        for chart in scope.iter("{%s}chart" % NS["c"]):
            reference = chart.get(RID)
            part = _related(main, rels.get(reference), "word/charts", z)
            if (
                part
                and (not rid or rid == reference)
                and (not desired or desired == part)
                and (desired or rid or scope is not root)
            ):
                yield from _series(fromstring(_read_member(z, part)), part, None)
    if name == "chemical_structure" and scope is not root:
        for ole in scope.iter():
            if ole.tag.split("}")[-1] != "OLEObject" or not ole.get(
                "ProgID", ""
            ).lower().startswith("chemdraw.document"):
                continue
            part = _related(main, _rels(z, main).get(ole.get(RID)), "word/embeddings", z)
            if part:
                data = _native_cdx(z, part)
                if data:
                    yield dict(
                        native_cdx=data,
                        object_id=f"word/paragraph/{para}/object/{ordinal}",
                        bbox=None,
                    )


def _native_cdx(archive, part):
    import olefile

    with olefile.OleFileIO(io.BytesIO(_read_member(archive, part))) as storage:
        if storage.exists("CONTENTS") and storage.get_size("CONTENTS") <= 1024 * 1024:
            raw = storage.openstream("CONTENTS").read()
            if raw.startswith(b"VjCD0100"):
                return raw
    return None


def _office(name, path, page, target, params):
    with ZipFile(path) as z:
        if len(z.infolist()) > 60000:
            raise ValueError("too_many_office_parts")
        if path.suffix.lower() == ".docx":
            yield from _word_records(name, z, params)
            return
        main = fromstring(_read_member(z, "ppt/presentation.xml"))
        size = main.find("p:sldSz", NS)
        if size is None:
            return
        canvas = int(size.attrib["cx"]), int(size.attrib["cy"])
        slides = _ordered_slides(z)
        if min(canvas) <= 0 or not 0 < page <= len(slides) or not slides[page - 1]:
            return
        part = slides[page - 1]
        slide = fromstring(_read_member(z, part))
        tree = slide.find("p:cSld/p:spTree", NS)
        if tree is None:
            return
        rels = _rels(z, part)
        identities = (
            {identity for _, identity, _ in _shape_rows(tree, canvas, None)}
            if name == "geometry_relations"
            else set()
        )
        for sh, sid, box in _shape_rows(tree, canvas, target):
            obj = f"{part}#{sid}"
            if name == "native_chart":
                for chart in sh.findall(".//c:chart", NS):
                    chart_part = _related(part, rels.get(chart.get(RID)), "ppt/charts", z)
                    if chart_part:
                        yield from _series(fromstring(_read_member(z, chart_part)), obj, box)
            elif name == "geometry_relations":
                start = sh.find(".//a:stCxn", NS)
                end = sh.find(".//a:endCxn", NS)
                if (
                    start is not None
                    and end is not None
                    and start.get("id") in identities
                    and end.get("id") in identities
                ):
                    yield dict(
                        text=f"Connector {sid} joins shape {start.get('id')} and shape {end.get('id')}.",
                        basis="native_connector_endpoints",
                        object_id=obj,
                        bbox=box,
                        endpoints=[start.get("id"), end.get("id")],
                        direction="unspecified",
                    )
            elif name == "native_shapes":
                for ip, p in enumerate(sh.findall("p:txBody/a:p", NS)):
                    runs = []
                    for run in p:
                        t = run.find("a:t", NS)
                        if t is None or not t.text:
                            continue
                        props = run.find("a:rPr", NS)
                        bl = int(props.get("baseline", 0)) if props is not None else 0
                        runs.append(dict(text=t.text, baseline=bl))
                    if runs:
                        text = "".join(
                            (
                                "^{" + r["text"] + "}"
                                if r["baseline"] > 0
                                else "_{" + r["text"] + "}"
                            )
                            if r["baseline"]
                            else r["text"]
                            for r in runs
                        )
                        yield dict(
                            text=text,
                            basis="native_text_runs",
                            object_id=f"{obj}/paragraph/{ip}",
                            bbox=box,
                            runs=runs,
                            position_precision="shape_envelope" if box else "unavailable",
                        )
            elif name == "chemical_structure":
                for ole in sh.findall(".//p:oleObj", NS):
                    if not ole.get("progId", "").lower().startswith("chemdraw.document"):
                        continue
                    embed = _related(part, rels.get(ole.get(RID)), "ppt/embeddings", z)
                    if not embed:
                        continue
                    cdx = _native_cdx(z, embed)
                    if cdx:
                        yield dict(native_cdx=cdx, object_id=obj, bbox=box)


def _pdf(name, path, page, target):
    import fitz

    with fitz.open(path) as doc:
        if not 0 < page <= len(doc):
            return
        p = doc[page - 1]
        rect = p.rect

        def normal(b):
            r = fitz.Rect(b) * p.rotation_matrix
            return [r.x0 / rect.width, r.y0 / rect.height, r.x1 / rect.width, r.y1 / rect.height]

        if name == "native_chart":
            from .teaching_figure_vector_chart import marker_observations

            yield from marker_observations(p, target)
        if name == "native_shapes":
            for bi, block in enumerate(
                p.get_text("dict", flags=fitz.TEXTFLAGS_DICT & ~fitz.TEXT_PRESERVE_IMAGES)["blocks"]
            ):
                for li, line in enumerate(block.get("lines", [])):
                    for si, span in enumerate(line["spans"]):
                        box = normal(span["bbox"])
                        if _meets(box, target) and span["text"].strip():
                            yield dict(
                                text=span["text"],
                                basis="pdf_text_mapping",
                                bbox=box,
                                object_id=f"pdf/{page}/{bi}/{li}/{si}",
                                font=span["font"],
                                superscript=bool(span["flags"] & 1),
                            )
        if name == "geometry_relations":
            for di, draw in enumerate(p.get_drawings()):
                previous = None
                for i, item in enumerate(draw["items"]):
                    if item[0] != "l":
                        previous = None
                        continue
                    pts = [pt * p.rotation_matrix for pt in item[1:3]]
                    a, b = [[pt.x / rect.width, pt.y / rect.height] for pt in pts]
                    box = [min(a[0], b[0]), min(a[1], b[1]), max(a[0], b[0]), max(a[1], b[1])]
                    if target and (
                        target[0] > box[2]
                        or target[2] < box[0]
                        or target[1] > box[3]
                        or target[3] < box[1]
                    ):
                        continue
                    half = max(float(draw.get("width") or 0.5), 0.5) / 2
                    box = [
                        max(0, box[0] - half / rect.width),
                        max(0, box[1] - half / rect.height),
                        min(1, box[2] + half / rect.width),
                        min(1, box[3] + half / rect.height),
                    ]
                    if previous is not None and previous[1] == a and previous[0] == i - 1:
                        yield dict(
                            text=f"Segments {i - 1} and {i} share the same endpoint in this vector path.",
                            endpoints=[a],
                            basis="native_path_endpoint",
                            object_id=f"pdf/{page}/path/{di}/join/{i}",
                            bbox=box,
                            uncertainty="The path does not specify tangency, direction or an object label.",
                        )
                    previous = (i, b)
                    yield dict(
                        text="Vector line segment.",
                        endpoints=[a, b],
                        basis="pdf_vector_path",
                        object_id=f"pdf/{page}/path/{di}/{i}",
                        bbox=box,
                        role="unlabelled_segment",
                    )


def native_records(name, path, page, target, params):
    from itertools import islice

    path = Path(path)
    ext = path.suffix.lower()
    rows = (
        _office(name, path, page, target, params)
        if ext in {".docx", ".pptx"}
        else (_pdf(name, path, page, target) if ext == ".pdf" else ())
    )
    return list(islice(rows, MAX_ROWS))
