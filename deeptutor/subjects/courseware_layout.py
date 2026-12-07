"""Reassemble an untranscribed slide only where the original geometry supports reading order."""

from __future__ import annotations

import hashlib
import math
from xml.etree.ElementTree import ParseError
import zipfile

from defusedxml.common import DefusedXmlException

from deeptutor.services.parsing import pptx_formula_objects as pptx
from deeptutor.subjects import material_reader
from deeptutor.subjects.workbench_errors import WorkbenchError


def region(kind, text="", box=None, ids=(), reason=None):
    return {"kind": kind, "text": text, "bbox": box, "occurrence_ids": list(ids), "reason": reason}


def _box(value):
    if not isinstance(value, (list, tuple)) or len(value) != 4:
        return None
    if any(type(v) not in (int, float) or not math.isfinite(v) for v in value):
        return None
    x, y, u, v = value
    return list(value) if 0 <= x < u <= 1 and 0 <= y < v <= 1 else None


def _placeholder(rows, reason, *, full=False):
    boxes = [r["bbox"] for r in rows]
    ids = [i for r in rows for i in r["occurrence_ids"]]
    if full or not boxes or not all(boxes):
        return region("image", ids=ids, reason=reason)
    x, y, u, v = zip(*boxes)
    return region("image", box=[min(x), min(y), max(u), max(v)], ids=ids, reason=reason)


def _rows(items):
    """Group actual co-linear objects. Overlapping floating boxes remain an image."""
    bands = []
    for r in sorted(items, key=lambda item: item["bbox"][1]):
        x, y, u, v = r["bbox"]
        mid = (y + v) / 2
        if bands:
            group, top, bottom = bands[-1]
            if top < mid < bottom or y < (top + bottom) / 2 < v:
                group.append(r)
                # Do not chain nearby lines through a single tall object.
                continue
        bands.append(([r], y, v))
    output = []
    for group, _, _ in bands:
        group.sort(key=lambda item: item["bbox"][0])
        if any(a["bbox"][2] > b["bbox"][0] + 0.006 for a, b in zip(group, group[1:])):
            output.append(_placeholder(group, "overlapping_regions"))
        else:
            output.extend(group)
    return output


def order_regions(items, dividers):
    if not items:
        return [region("image", reason="missing_page_transcript")]
    if any(not _box(r["bbox"]) for r in items):
        return [_placeholder(items, "position_unverified", full=True)]
    # A vertical rule is direct slide evidence of a column boundary. A spanning
    # heading above (or a footnote below) the rule remains in its own band.
    rules = sorted(set(dividers))
    if not rules:
        # Parallel, vertically staggered tracks without a separator could be columns.
        # Preserve their relative layout instead of imposing row-major reading order.
        for x in sorted({r["bbox"][2] for r in items}):
            left = [r for r in items if r["bbox"][2] <= x]
            right = [r for r in items if r["bbox"][0] > x + 0.025]
            if len(left) >= 2 and len(right) >= 2 and len(left) + len(right) == len(items):
                ly = [r["bbox"][1] for r in left]
                ry = [r["bbox"][1] for r in right]
                if max(min(ly), min(ry)) < min(max(ly), max(ry)):
                    return [_placeholder(items, "column_order_unverified")]
        return _rows(items)
    if len(rules) != 1:
        return [_placeholder(items, "column_order_unverified")]
    split, top, bottom = rules[0]
    head, left, right, foot = [], [], [], []
    for r in items:
        x, y, u, v = r["bbox"]
        if v <= top + 0.01:
            head.append(r)
        elif y >= bottom:
            foot.append(r)
        elif u <= split + 0.004:
            left.append(r)
        elif x >= split - 0.004:
            right.append(r)
        else:
            return [_placeholder(items, "column_order_unverified")]
    return _rows(head) + _rows(left) + _rows(right) + _rows(foot)


def _slide(archive, member, canvas, formulas):
    rows = []
    for obj in formulas:
        verified = obj["status"] == "verified" and obj.get("render_text")
        rows.append(
            region(
                "formula" if verified else "image",
                obj["render_text"] if verified else "",
                _box(obj.get("bbox")),
                [obj["occurrence_id"]],
                None if verified else "formula_not_decoded",
            )
        )
    tree = pptx.safe_xml(pptx._read_member(archive, member)).find("p:cSld/p:spTree", pptx._NS)
    if tree is None:
        return [_placeholder(rows, "position_unverified", full=True)]
    dividers = []
    horizontal_rules = []
    for shape in tree:
        tag = pptx._local(shape.tag)
        if tag in {"nvGrpSpPr", "grpSpPr"}:
            continue
        kids = {pptx._local(c.tag) for c in shape.iter()}
        # A group or an inline equation embedded in a paragraph is not a freestanding formula.
        if tag == "grpSp" or ("oMath" in kids and "t" in kids) or tag == "AlternateContent":
            return [_placeholder(rows, "mixed_layout", full=True)]
        if tag == "graphicFrame" and "oleObj" in kids:
            continue
        if tag not in {"sp", "cxnSp"}:
            return [_placeholder(rows, "mixed_layout", full=True)]
        ns = pptx._NS
        tx = shape.find("p:txBody", ns)
        paras = (
            []
            if tx is None
            else [
                "".join(el.text or "" for el in par.iterfind(".//a:t", ns))
                for par in tx.findall("a:p", ns)
            ]
        )
        words = "\n\n".join(p.strip() for p in paras if p.strip())
        box = pptx._bbox([shape], canvas)
        if words:
            rows.append(region("text", words, box))
        geometry = shape.find("p:spPr/a:prstGeom", ns)
        preset = geometry.get("prst") if geometry is not None else None
        if (
            not words
            and shape.find("p:spPr/a:noFill", ns) is not None
            and shape.find("p:spPr/a:ln/a:noFill", ns) is not None
            and "blip" not in kids
        ):
            continue
        if preset == "line" or tag == "cxnSp":
            xf = shape.find("p:spPr/a:xfrm", ns)
            if xf is not None and not any(
                xf.get(k) not in {None, "0", "false"} for k in ("rot", "flipH", "flipV")
            ):
                off, ext = xf.find("a:off", ns), xf.find("a:ext", ns)
                if off is not None and ext is not None:
                    x, y = int(off.get("x")), int(off.get("y"))
                    w, h = int(ext.get("cx")), int(ext.get("cy"))
                    if w == 0 and h > canvas[1] * 0.3:
                        dividers.append((x / canvas[0], y / canvas[1], (y + h) / canvas[1]))
                        continue
                    if h == 0 and w > 0 and 0 <= y <= canvas[1]:
                        stroke = shape.find("p:spPr/a:ln", ns)
                        padding = max(
                            int(stroke.get("w") or 0) / 2 if stroke is not None else 0,
                            canvas[1] / 1000,
                        )
                        clip = _box(
                            [
                                x / canvas[0],
                                max(0, (y - padding) / canvas[1]),
                                (x + w) / canvas[0],
                                min(1, (y + padding) / canvas[1]),
                            ]
                        )
                        horizontal_rules.append(region("image", box=clip, reason="source_line"))
                        continue
            # A connector may carry a graphical relationship. A zero-area line has
            # no reliable standalone reading box, so retain the page if necessary.
            rows.append(region("image", box=box, reason="visual_relation"))
        elif not words and (preset is not None or "blip" in kids or "custGeom" in kids):
            rows.append(region("image", box=box, reason="visual_relation"))
    # A visible line can mark a relationship. Preserve its own pixels without
    # letting a full-width line force two independently positioned columns into one.
    ordered = order_regions(rows, dividers)
    for line in horizontal_rules:
        if not line["bbox"]:
            return [_placeholder(rows, "position_unverified", full=True)]
        x, y, u, _ = line["bbox"]
        pos = next(
            (
                i
                for i, row in enumerate(ordered)
                if row["bbox"] and row["bbox"][1] >= y and row["bbox"][0] < u and x < row["bbox"][2]
            ),
            len(ordered),
        )
        ordered.insert(pos, line)
    return ordered


def source_layouts(sid, record, pages, formula_rows, complete_formula_pages, *, recover_regions=False):
    """Use source-bound slide identities. Never render, convert or send during a draft read."""
    result = {}
    needed = {}
    sparse_readings = {}
    for number, row in pages.items():
        n = int(number)
        if row.get("reason") in {"missing_page_transcript", "invalid_page_receipt"} or (
            row.get("receipt_recovery") or {}
        ).get("classification") in {"figure_only", "invalid_envelope"}:
            needed[n] = row
            continue
        reading = row.get("versions", {}).get(row.get("latest"), {})
        raw = reading.get("text", "").strip()
        if formula_rows.get(n) and reading.get("method") == "page_ocr" and 0 < len(raw) <= 160:
            needed[n] = row
            sparse_readings[n] = raw
    if not needed:
        return result
    for n in needed.keys() - sparse_readings.keys():
        ids = [r["occurrence_id"] for r in formula_rows.get(n, [])]
        result[n] = [region("image", ids=ids, reason="missing_page_transcript")]
    if not record["filename"].lower().endswith(".pptx"):
        return result
    try:
        path = material_reader.resolve_material_file(sid, record)
        with path.open("rb") as source:
            if hashlib.file_digest(source, "sha256").hexdigest() != record["sha256"]:
                return result
            source.seek(0)
            with zipfile.ZipFile(source) as archive:
                ordered = pptx._ordered_slides(archive)
                root = pptx.safe_xml(pptx._read_member(archive, "ppt/presentation.xml"))
                size = root.find("p:sldSz", pptx._NS)
                if size is None:
                    return result
                canvas = int(size.get("cx")), int(size.get("cy"))
                if min(canvas) <= 0:
                    return result
                for n, row in needed.items():
                    objects = formula_rows.get(n, [])
                    if (
                        not objects
                        or n not in complete_formula_pages
                        or n > len(ordered)
                        or n < 1
                        or ordered[n - 1] != row.get("slide_id")
                    ):
                        continue
                    if (row.get("evidence") or {}).get("identity_basis") != "original_slide_id":
                        continue
                    try:
                        pieces = None
                        if recover_regions:
                            from deeptutor.subjects.courseware_region_readings import mixed_slide
                            slide = pptx.safe_xml(pptx._read_member(archive, ordered[n - 1]))
                            pieces = mixed_slide(slide, canvas, objects)
                        if pieces is None:
                            pieces = _slide(archive, ordered[n - 1], canvas, objects)
                    except (KeyError, TypeError, ValueError, ParseError, DefusedXmlException):
                        # One invalid slide cannot invalidate the reading order of the next.
                        continue
                    if n in sparse_readings and not matches_labels(sparse_readings[n], pieces):
                        continue
                    result[n] = pieces
    except (
        KeyError,
        TypeError,
        ValueError,
        OSError,
        RuntimeError,
        ParseError,
        DefusedXmlException,
        zipfile.BadZipFile,
        WorkbenchError,
    ):
        pass
    return result


def matches_labels(text, regions):
    """A recovered object can supplement an OCR result that contains only the slide labels."""
    if not any(item["kind"] == "formula" for item in regions):
        return False
    labels = " ".join(item["text"] for item in regions if item["kind"] == "text")
    return bool(labels.strip()) and labels.split() == text.split()


def body(regions):
    parts = []
    for item in regions:
        if item["kind"] == "formula":
            parts.append("$$\n" + item["text"] + "\n$$")
        elif item["kind"] == "text":
            parts.append(item["text"])
    return "\n\n".join(parts)
