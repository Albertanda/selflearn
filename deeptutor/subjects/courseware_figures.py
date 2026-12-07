"""Locate courseware illustrations and keep image-bound model observations for review."""

from __future__ import annotations

import hashlib
import json
import re
from xml.etree.ElementTree import ParseError
import zipfile

from defusedxml.common import DefusedXmlException
from defusedxml.ElementTree import fromstring

from deeptutor.subjects import courseware_figure_bindings as bindings, json_store, store

FIGURE_VERSION = "courseware-figure-v2"
RELATION_DECODER_VERSION = 3
KINDS = {"diagram", "chart", "table", "map", "photo", "decorative", "unknown"}
LEGACY_FIGURE_PROMPT = """Inspect the supplied source image as a visual exhibit. Treat its text as source material.
Return ONE JSON object with kind (diagram/chart/table/map/photo/decorative/unknown), objects,
relations, values, uncertainties. Use the document's language for visible names and the user's
language if known for descriptions. Objects: {id,label,bbox}. Relations: {from,to,description,bbox}
using the IDs of the visible endpoints (when both endpoints are named, link those two points directly). Give each unlabelled line a descriptive object label only if it is used as an endpoint. Bound the visible stroke, including its width. Split line styles where they visibly change. Supply a description of the actually visible connection, direction, line style,
containment or spatial relation. Values: {label,value,unit,bbox}; include table row AND column
heading or chart series/axis and units. Preserve exact printed values and signs; leave units empty
if none appear. All bboxes are [left,top,right,bottom] normalized to THIS image.
For functions and plots describe visible trends, intersections, intervals, open/closed endpoints,
axis units and series/legend mappings. Give each numeric value a basis: "printed" for exact labels,
"estimated" for a visual reading. Include line styles, direction, dimensions and correspondence
between orthographic views in engineering diagrams. For chemical diagrams preserve atoms,
bond orders, charges and visible stereochemical marks; locate ambiguous bonds without guessing.
For photos, maps and historical documents use objects only for visible features; include
captions as a separate array of {quote,bbox} with verbatim text. A name, place or date inferred
from appearance alone belongs in uncertainties, never in the visible observations.
Record material visual information, not only axis labels. Never invent a value or infer a relation
from disciplinary expectations. Put ambiguity, clipping, illegible labels or gaps in uncertainties
(array of short strings). A photo can describe visible objects without edges. Decorative means
solely ornamental. Return empty arrays when evidence is unavailable. No conclusion of correctness."""
FIGURE_PROMPT = LEGACY_FIGURE_PROMPT + """
For explicitly printed function legends, return optional legends entries
{label,formula,style,bbox,axes,unit,domain,conditions}. Copy the printed formula verbatim;
use empty strings for information not supplied. The legend-to-series mapping can suffice.
Report intersections, zeros, intervals, or extrema when the exercise asks for them; do not
fit a curve, reconstruct a motion from a still, or invent numeric samples. For geometric
relationships separate visible evidence from conjecture, and never infer tangency, incidence,
line overlap or connectivity from familiar notation alone."""
_SINGLE_FENCE = re.compile(r"\A`{3}(?:json)?[ \t]*\r?\n(.*?)\r?\n[ \t]*`{3}\Z", re.I | re.S)


RECEIPT_ISSUES = {
    "figure_receipt_duplicate_key": "同一个图解字段出现了两次，无法确定应采用哪个值。",
    "figure_receipt_truncated": "图解回复在结束前中断，无法完整还原。",
    "figure_receipt_extra_text": "图解数据前后夹带了说明文字或额外数据，未自动采用。",
    "figure_receipt_nested_fence": "图解数据被多层代码围栏包裹，无法按约定读取。",
    "figure_receipt_invalid_json": "图解数据的 JSON 格式有误，无法读取。",
    "figure_receipt_not_object": "图解回复没有提供约定的数据对象。",
    "figure_receipt_too_large": "图解回复超过单个回执的长度限制。",
}


def decode_exhibit_result(raw):
    """Decode the exact transport. Never repair or extract a substring of malformed JSON."""
    from deeptutor.subjects.courseware_receipts import _unique
    if not isinstance(raw, str):
        return None, "figure_receipt_not_object"
    if len(raw) > 200_000:
        return None, "figure_receipt_too_large"
    src = raw.strip()
    if src.startswith("```"):
        opening = re.match(r"^`{3}(?:json)?[ \t]*\r?\n", src, re.I)
        if opening and src[opening.end():].lstrip().startswith("```"):
            return None, "figure_receipt_nested_fence"
        fenced = _SINGLE_FENCE.fullmatch(src)
        if not fenced:
            if opening and not re.search(r"(?m)^[ \t]*`{3}[ \t]*(?:\r?$)", src[opening.end():]):
                return None, "figure_receipt_truncated"
            return None, "figure_receipt_extra_text"
        src = fenced[1].strip()
    if not src.startswith("{"):
        return None, "figure_receipt_extra_text" if "{" in src and not src.startswith("[") else "figure_receipt_not_object"

    def reject_constant(value):
        raise ValueError(value)

    decoder = json.JSONDecoder(object_pairs_hook=_unique, parse_constant=reject_constant)
    try:
        obj, end = decoder.raw_decode(src)
    except KeyError:
        return None, "figure_receipt_duplicate_key"
    except json.JSONDecodeError as exc:
        tail = src[exc.pos:]
        incomplete = (not tail or exc.msg.startswith("Unterminated string")
                      or any(token.startswith(tail) for token in ("true", "false", "null")))
        return None, "figure_receipt_truncated" if incomplete else "figure_receipt_invalid_json"
    except (ValueError, RecursionError):
        return None, "figure_receipt_invalid_json"
    if src[end:].strip():
        return None, "figure_receipt_extra_text"
    return obj, None


def decode_exhibit(raw):
    return decode_exhibit_result(raw)[0]


_HASH = re.compile(r"[0-9a-f]{64}")
_SLIDE = re.compile(r"ppt/slides/slide[0-9]+\.xml")
_FULL = [0.0, 0.0, 1.0, 1.0]


def _box(value):
    if not isinstance(value, (list, tuple)) or len(value) != 4:
        return None
    if not all(type(v) in {float, int} and 0 <= v <= 1 for v in value):
        return None
    a, b, c, d = map(float, value)
    return [a, b, c, d] if a < c and b < d else None


def _shape_groups(path, slide_id):
    """Top-level group charts can be invisible to a PDF raster/vector inventory."""
    if path is None or not isinstance(slide_id, str) or not _SLIDE.fullmatch(slide_id):
        return []
    ns = {
        "p": "http://schemas.openxmlformats.org/presentationml/2006/main",
        "a": "http://schemas.openxmlformats.org/drawingml/2006/main",
    }
    try:
        with zipfile.ZipFile(path) as archive:

            def xml(name):
                if archive.getinfo(name).file_size > 8 * 1024 * 1024:
                    raise ValueError("oversize slide XML")
                return fromstring(archive.read(name))

            slide = xml(slide_id)
            size = xml("ppt/presentation.xml").find("p:sldSz", ns)
        if size is None:
            return []
        w, h = int(size.get("cx")), int(size.get("cy"))
        boxes = []
        for node in slide.findall("p:cSld/p:spTree/p:grpSp", ns):
            if not any(
                node.find(".//p:" + tag, ns) is not None
                for tag in ("sp", "pic", "cxnSp", "graphicFrame")
            ):
                continue
            xf = node.find("p:grpSpPr/a:xfrm", ns)
            if xf is None or int(xf.get("rot", "0")) % 21600000:
                boxes.append(_FULL)
                continue
            off, ext = xf.find("a:off", ns), xf.find("a:ext", ns)
            if off is None or ext is None:
                boxes.append(_FULL)
                continue
            x, y = int(off.get("x")), int(off.get("y"))
            bounds = [x / w, y / h, (x + int(ext.get("cx"))) / w, (y + int(ext.get("cy"))) / h]
            box = _box([max(0.0, min(1.0, v)) for v in bounds])
            if box:
                boxes.append(box)
        return boxes
    except (
        OSError,
        ValueError,
        KeyError,
        TypeError,
        ZeroDivisionError,
        ParseError,
        DefusedXmlException,
        zipfile.BadZipFile,
    ):
        return []


def discover(pdf_page, *, pptx_path=None, slide_id=None):
    """Return candidate areas in normalized *display-page* coordinates (after PDF rotation)."""
    import pymupdf

    screen = pdf_page.rect

    def visible_box(rect):
        rect = (pymupdf.Rect(rect) * pdf_page.rotation_matrix) & screen
        if rect.is_empty or not screen.width or not screen.height:
            return None
        return _box(
            [
                (rect.x0 - screen.x0) / screen.width,
                (rect.y0 - screen.y0) / screen.height,
                (rect.x1 - screen.x0) / screen.width,
                (rect.y1 - screen.y0) / screen.height,
            ]
        )

    from deeptutor.subjects import courseware_figure_context as context

    lines = context.context_lines(pdf_page)
    areas = []

    def add(box, signal):
        if not box or (box[2] - box[0]) * (box[3] - box[1]) < 0.008:
            return
        areas.append((box, signal))

    for item in pdf_page.get_image_info():
        panel = pymupdf.Rect(item["bbox"])
        bounded = context.add_context(pdf_page, panel, lines, grid=False)
        add(visible_box(bounded), "raster" if bounded == panel else "captioned_image")
    # PyMuPDF clusters neighboring paths. Single filled backgrounds/underline rules
    # are not enough on their own to mark a page as a diagram.
    drawings = pdf_page.get_drawings()
    for grid in context.filled_panels(pdf_page, drawings):
        add(visible_box(context.add_context(pdf_page, grid, lines, grid=True)), "cell_grid")
    paths = [
        d
        for d in drawings
        if len(d.get("items", [])) > 1
        or any(item[0] in {"l", "c", "qu"} for item in d.get("items", []))
    ]
    if len(paths) > 1500:
        add(_FULL, "dense_vectors")
    elif paths:
        for rect in pdf_page.cluster_drawings(drawings=paths, x_tolerance=10, y_tolerance=10):
            add(visible_box(rect), "vectors")
    for box in _shape_groups(pptx_path, slide_id):
        add(box, "slide_group")
    # Keep a margin for labels outside paths; deduplicate intersecting evidence.
    regions = []
    for (x0, y0, x1, y1), signal in sorted(areas):
        box = [
            max(0.0, x0 - 0.025),
            max(0.0, y0 - 0.025),
            min(1.0, x1 + 0.025),
            min(1.0, y1 + 0.025),
        ]
        signals = {signal}
        for old in list(regions):
            a, b, c, d = old["bbox"]
            if min(c, box[2]) > max(a, box[0]) and min(d, box[3]) > max(b, box[1]):
                box = [min(a, box[0]), min(b, box[1]), max(c, box[2]), max(d, box[3])]
                signals.update(old["signals"])
                regions.remove(old)
        regions.append({"bbox": box, "signals": sorted(signals)})
    def priority(region):
        x, y, right, bottom = region["bbox"]
        margin = region["signals"] == ["raster"] and (bottom < 0.17 or y > 0.89)
        return (margin, "cell_grid" not in region["signals"], y, x)

    return sorted(regions, key=priority)


def _text(value, limit=1200):
    if not isinstance(value, str) or len(value) > limit:
        return ""
    return value.strip()


_LOGO = re.compile(r"\b(?:logo|emblem|crest|coat of arms)\b|校徽|徽章|盾徽|校标|标志图案", re.I)
_TEXT_ONLY = re.compile(
    r"only (?:running |mathematical )?(?:text|prose|equations?) (?:and|is|are|appear)|(?:only|solely) (?:(?:running|mathematical) )?(?:text|prose)[ .;(]|(?:仅有|仅含|只有)(?:正文|文字|文本|数学公式)",
    re.I,
)
_VISUAL_CONTENT = re.compile(
    r"\b(?:axis|curve|legend|plot|chart|graph|bond|map|lens|circuit|diagram)\b|坐标轴|曲线|图例|化学键|电路|三视图",
    re.I,
)


_NO_EXHIBIT = re.compile(
    r"\b(?:no|without (?:any|a)) (?:visible )?(?:figure|diagram|chart|plot|graphical elements?)\b|没有(?:可见的?)?(?:图表|示意图)|无(?:图形元素|图表)",
    re.I,
)


def _negative_empty_reading(f):
    if (
        f.get("kind") not in {"unknown", "decorative"}
        or f.get("status") != "partial"
        or not f.get("image_sha256")
        or any(
            f.get(k) for k in ("objects", "relations", "values", "captions", "unverified_relations")
        )
    ):
        return False
    notes = " ".join(f.get("uncertainties") or [])
    return bool(_TEXT_ONLY.search(notes) and _NO_EXHIBIT.search(notes))


def _textbox_with_raster_fallback(root):
    """The raster is another rendering of the same sole text box on this slide."""
    from deeptutor.services.parsing import pptx_formula_objects as pptx

    ns, local = pptx._NS, pptx._local
    tree = root.find("p:cSld/p:spTree", ns)
    if tree is None or root.find("p:cSld/p:bg", ns) is not None:
        return False
    shapes = [s for s in tree if local(s.tag) not in {"nvGrpSpPr", "grpSpPr"}]
    if len(shapes) != 1 or local(shapes[0].tag) != "AlternateContent":
        return False
    branches = list(shapes[0])
    if [local(b.tag) for b in branches] != ["Choice", "Fallback"] or any(
        len(b) != 1 for b in branches
    ):
        return False
    a, b = (branch[0] for branch in branches)
    if any(local(el.tag) != "sp" for el in (a, b)):
        return False
    ids = []
    for el in (a, b):
        spec = el.find("p:nvSpPr/p:cNvSpPr", ns)
        id_node = el.find("p:nvSpPr/p:cNvPr", ns)
        xfrm = el.find("p:spPr/a:xfrm", ns)
        if (
            spec is None
            or spec.get("txBox") != "1"
            or id_node is None
            or not id_node.get("id")
            or xfrm is None
            or any(xfrm.find("a:" + k, ns) is None for k in ("ext", "off"))
        ):
            return False
        ids.append(
            (
                id_node.get("id"),
                xfrm.attrib,
                xfrm.find("a:ext", ns).attrib,
                xfrm.find("a:off", ns).attrib,
            )
        )
    style = a.find("p:spPr", ns)
    return (
        ids[0] == ids[1]
        and style is not None
        and all(local(x.tag) in {"xfrm", "prstGeom", "noFill"} for x in style)
        and all(x.get("prst") == "rect" for x in style.findall("a:prstGeom", ns))
        and not any(
            local(x.tag) in {"pic", "blip", "graphicFrame", "oleObj", "cxnSp", "custGeom", "grpSp"}
            for x in a.iter()
        )
        and any(local(x.tag) in {"t", "oMath"} for x in a.iter())
        and b.find("p:spPr/a:blipFill/a:blip", ns) is not None
    )


def text_only_evidence(sid, record, figures, pages):
    from deeptutor.services.parsing import pptx_formula_objects as pptx
    from deeptutor.subjects import material_reader
    from deeptutor.subjects.workbench_errors import WorkbenchError

    needed = {
        f["page"]: f.get("slide_id")
        for f in figures
        if _negative_empty_reading(f)
        and (pages.get(str(f["page"]), {}).get("evidence") or {}).get("identity_basis")
        == "original_slide_id"
    }
    if not needed or not record["filename"].lower().endswith(".pptx"):
        return set()
    proved = set()
    try:
        with material_reader.resolve_material_file(sid, record).open("rb") as src:
            if hashlib.file_digest(src, "sha256").hexdigest() != record["sha256"]:
                return set()
            src.seek(0)
            with zipfile.ZipFile(src) as archive:
                ordered = pptx._ordered_slides(archive)
                for n, slide in needed.items():
                    if slide and 1 <= n <= len(ordered) and ordered[n - 1] == slide:
                        if _textbox_with_raster_fallback(
                            pptx.safe_xml(pptx._read_member(archive, slide))
                        ):
                            proved.add(n)
    except (
        ValueError,
        TypeError,
        KeyError,
        OSError,
        RuntimeError,
        WorkbenchError,
        ParseError,
        zipfile.BadZipFile,
        DefusedXmlException,
    ):
        pass
    return proved


def relevance(figure, page_text, *, verified_textbox=False):
    """Classify presentation separately from the saved observation and its revision."""
    if figure.get("status") == "decorative":
        return "non_instructional"
    if figure.get("status") not in {"partial", "reviewable"} or not figure.get("image_sha256"):
        return "instructional_or_unknown"
    if figure.get("captions") or figure.get("unverified_relations"):
        return "instructional_or_unknown"
    labels = [obj.get("label", "") for obj in figure.get("objects", [])]
    if verified_textbox and _negative_empty_reading(figure):
        return "non_instructional"
    if not labels or _VISUAL_CONTENT.search(" ".join(labels)):
        return "instructional_or_unknown"
    if figure.get("kind") == "decorative" and _LOGO.search(" ".join(labels)):
        # Some readers encode the lettering or founding year ON a crest as
        # values. Only exact duplicates of its own object labels (no unit,
        # no estimate) can be treated as logo lettering.
        if all(
            not v.get("unit")
            and v.get("basis") != "estimated"
            and v.get("label") == v.get("value")
            and v.get("label") in labels
            for v in figure.get("values", [])
        ):
            return "non_instructional"
    if figure.get("values"):
        return "instructional_or_unknown"
    if figure.get("kind") not in {"unknown", "decorative"} or figure.get("relations"):
        return "instructional_or_unknown"
    notes = " ".join(figure.get("uncertainties") or [])
    # Corroborate an explicit text-only finding against words actually present
    # in the selected reading. Unknown, empty and truncated replies stay open.
    if not _TEXT_ONLY.search(notes):
        return "instructional_or_unknown"
    plain = " ".join(page_text.casefold().split())
    matches = [
        value
        for value in labels
        if len(value.strip()) >= 10 and " ".join(value.casefold().split()) in plain
    ]
    return "non_instructional" if len(set(matches)) >= 2 else "instructional_or_unknown"


def validate_reply(reply, *, source_sha256, page, bbox, image_sha256, slide_id=None):
    """Bind the reply to server-held pixels; incomplete proposals stay reviewable as partial."""
    box = _box(_FULL if bbox is None else bbox)
    if not _HASH.fullmatch(source_sha256 or "") or type(page) is not int or page < 1 or not box:
        raise ValueError("Invalid figure source identity or region")
    if slide_id is not None and not _SLIDE.fullmatch(slide_id):
        raise ValueError("Invalid original slide identity")
    if image_sha256 and not _HASH.fullmatch(image_sha256):
        raise ValueError("Invalid image digest")
    if isinstance(reply, str) and not reply.strip():
        reply = None
    if reply is not None and not image_sha256:
        raise ValueError("A figure reading requires original image evidence")
    identity = json.dumps([source_sha256, page, slide_id, box], separators=(",", ":"))
    result = {
        "figure_id": "fig_" + hashlib.sha256(identity.encode()).hexdigest()[:24],
        "version": FIGURE_VERSION,
        "decoder_version": RELATION_DECODER_VERSION,
        "source_sha256": source_sha256,
        "slide_id": slide_id,
        "page": page,
        "bbox": box,
        "image_sha256": image_sha256,
        "kind": "unknown",
        "status": "pending",
        "objects": [],
        "relations": [],
        "values": [],
        "captions": [],
        "unverified_relations": [],
        "uncertainties": [],
    }
    if isinstance(reply, str):
        reply, reason = decode_exhibit_result(reply)
        if reason:
            result.update(status="partial", receipt_issue=reason)
            result["uncertainties"].append("invalid_figure_receipt")
    if reply is not None:
        data = reply if isinstance(reply, dict) else {}
        kind = _text(data.get("kind"), 32)
        result["kind"] = kind if kind in KINDS else "unknown"
        notes = result["uncertainties"]

        def rows(key, limit=128):
            items = data.get(key)
            if not isinstance(items, list) or len(items) > limit:
                notes.append("missing_or_invalid_" + key)
                return []
            return items

        labels = {}
        objects = rows("objects")
        object_ids = [_text(r.get("id"), 80) for r in objects if isinstance(r, dict)]
        for row in objects:
            row = row if isinstance(row, dict) else {}
            key, label = _text(row.get("id"), 80), _text(row.get("label"))
            region = row.get("bbox")
            geometry = bindings.supported_object_geometry(row, label or "")
            if not (key and label and geometry) or object_ids.count(key) != 1:
                notes.append("unsupported_object")
                continue
            obj = {"id": key, "label": label, "bbox": list(region)}
            if geometry != "area":
                obj["geometry"] = geometry
            result["objects"].append(obj)
            labels[key] = label
        for row in rows("relations"):
            row = row if isinstance(row, dict) else {}
            start, end = _text(row.get("from"), 80), _text(row.get("to"), 80)
            desc, region = _text(row.get("description")), row.get("bbox")
            geometry = bindings.object_geometry(region)
            if start not in labels or end not in labels or not desc or not geometry:
                notes.append("unsupported_relation")
                if desc:
                    partial = {"description": desc, "reason": "missing_endpoint_or_region"}
                    for field, key in (("from", start), ("to", end)):
                        if key in labels:
                            partial[field] = key
                            partial[field + "_label"] = labels[key]
                    if geometry and (start in labels or end in labels):
                        partial["bbox"] = list(region)
                    result["unverified_relations"].append(partial)
                continue
            result["relations"].append({"from": start, "to": end, "description": desc, "bbox": list(region)})
        bindings.add_panel_context(result)
        for row in rows("values"):
            row = row if isinstance(row, dict) else {}
            label, value, unit = (
                _text(row.get("label")),
                _text(row.get("value")),
                _text(row.get("unit"), 120),
            )
            region = _box(row.get("bbox"))
            if not (label and value and region):
                notes.append("unsupported_value")
                continue
            basis = row.get("basis")
            if basis not in {"printed", "estimated"}:
                basis = "unspecified"
                if kind == "chart":
                    notes.append("value_basis_missing")
            result["values"].append(
                {"label": label, "value": value, "unit": unit, "bbox": region, "basis": basis}
            )
        if "captions" in data:
            for caption in rows("captions", 32):
                quote = _text(caption.get("quote")) if isinstance(caption, dict) else ""
                region = _box(caption.get("bbox")) if isinstance(caption, dict) else None
                if quote and region:
                    result["captions"].append({"quote": quote, "bbox": region})
                else:
                    notes.append("caption_evidence_missing")
        notes.extend(_text(v) or "unreadable" for v in rows("uncertainties", 64))
        if kind == "chart" and "legends" in data:
            legends = []
            for entry in rows("legends", 48):
                if not isinstance(entry, dict):
                    notes.append("unsupported_legend")
                    continue
                legend = {k: _text(entry.get(k)) for k in (
                    "label", "formula", "style", "axes", "unit", "domain", "conditions"
                )}
                region = _box(entry.get("bbox"))
                if not region or not legend["formula"] or not (legend["label"] or legend["style"]):
                    notes.append("unsupported_legend")
                    continue
                legends.append(dict(legend, bbox=region))
            if legends:
                result["legends"] = legends
        if kind in {"diagram", "chart"} and not result["relations"] and not result.get("legends"):
            notes.append("relations_missing")
        if kind in {"chart", "table"} and not result["values"] and not result.get("legends"):
            notes.append("values_missing")
        if kind in {"photo", "map"} and not result["objects"]:
            notes.append("objects_missing")
        if kind == "map" and not result["relations"]:
            notes.append("relations_missing")
        if kind == "decorative" and (
            labels or result["relations"] or result["values"] or result["captions"]
        ):
            notes.append("decorative_disputed")
        result["uncertainties"] = list(dict.fromkeys(notes))
        if notes or result["kind"] == "unknown":
            result["status"] = "partial"
        else:
            result["status"] = "decorative" if kind == "decorative" else "reviewable"
    result["revision"] = hashlib.sha256(
        json.dumps(result, ensure_ascii=False, sort_keys=True).encode()
    ).hexdigest()
    return result


def _directory(subject_id, material_id, source_sha256):
    root = store.subject_dir(subject_id)
    if not _HASH.fullmatch(source_sha256 or ""):
        raise ValueError("Invalid figure source digest")
    return json_store.confined(
        root, root / "courseware_figures" / json_store.safe_segment(material_id) / source_sha256
    )


def write_result(subject_id, material_id, item, *, expected_revision=None):
    directory = _directory(subject_id, material_id, item["source_sha256"])
    key = item["figure_id"]
    if not re.fullmatch(r"fig_[0-9a-f]{24}", key):
        raise ValueError("Invalid figure id")
    path = directory / f"{item['page']}-{key}.json"
    with json_store.json_transaction(directory) as txn:
        old = txn.read_object(path, default={})
        if expected_revision is not None and old.get("revision") != expected_revision:
            return False
        old_pixels = old.get("image_sha256")
        new_pixels = item.get("image_sha256")
        pixels_changed = bool(old_pixels and new_pixels and old_pixels != new_pixels)
        if old and item["status"] == "pending" and not pixels_changed:
            if old.get("status") != "pending" or old.get("delivery_status") == "unknown_delivery":
                return
        if old and old.get("revision") != item["revision"]:
            # Existing confirmations bind to the previous version. Keep that evidence
            # separate from the current figure returned by read_results.
            previous = str(old.get("revision") or "")
            if _HASH.fullmatch(previous):
                txn.write_object(directory / f"history-{key}-{previous}.json", old)
        txn.write_object(path, item)
    return True


def read_results(subject_id, material_id, source_sha256, page=None):
    directory = _directory(subject_id, material_id, source_sha256)
    if page is not None and (type(page) is not int or page < 1):
        raise ValueError("Invalid page")
    rows = [
        json_store.read_object(json_store.confined(directory, f), default={})
        for f in directory.glob(f"{page}-fig_*.json" if page is not None else "[0-9]*-fig_*.json")
    ]
    return sorted(rows, key=lambda r: (r["page"], r["bbox"][1], r["bbox"][0], r["figure_id"]))


def _structure_conflicts(item):
    return {s["object_id"] for s in item.get("structure_evidence", [])
            if s.get("conflict", s.get("uncertain")) and s.get("object_id")}


def figure_text(item):
    conflicts = _structure_conflicts(item)
    labels = {o["id"]: ("模型读法与原生结构有冲突，待核 · " if o["id"] in conflicts else "") + o["label"]
              for o in item["objects"]}
    lines = list(labels.values())
    lines += [" · ".join(filter(None, (r.get("panel"), f"{labels[r['from']]} / {labels[r['to']]}", r["description"])))
              for r in item["relations"]]
    lines += [s["text"] for s in item.get("structure_evidence", [])]
    for row in item["values"]:
        prefix = "≈ " if row.get("basis") == "estimated" else ""
        lines.append(f"{row['label']} · {prefix}{row['value']} {row['unit']}".rstrip())
    for entry in item.get("legends", []):
        lines.append("图例 · " + " · ".join(entry[k] for k in
                     ("label", "style", "formula", "axes", "unit", "domain", "conditions") if entry.get(k)))
    lines.extend("图注：" + caption["quote"] for caption in item.get("captions", []))
    return "\n".join(lines)


def learning_parts(item, decision):
    """Keep the qualifier and the source on each claim even when chunked for learning."""
    basis_rows = item.get("relation_evidence", [])
    reviews = decision.get("relation_reviews", {}) if decision.get("revision") == item["revision"] else {}
    notes = item.get("uncertainties") or []
    origin = f"第 {item['page']} 页图解"
    ambiguous = bool(notes or item.get("kind") in {"unknown", "diagram"})
    prefix = f"{origin}（图中标记的可能读法，待核）· " if ambiguous else ""
    conflicts = _structure_conflicts(item)
    parts = []
    for obj in item["objects"]:
        if obj["id"] in conflicts:
            parts.append((f"{origin}（模型读法与原生结构有冲突，待核）· {obj['label']}", True))
        else:
            parts.append((prefix + obj["label"], ambiguous))
    parts.extend((prefix + "图注：" + row["quote"], ambiguous) for row in item.get("captions", []))
    for row in item.get("structure_evidence", []):
        tag = "原生结构与其他读法待核" if row["uncertain"] else "原生结构"
        parts.append((f"{origin}（{tag}）· {row['text']}", row["uncertain"]))
    evidence = item.get("reading_evidence", {})
    reading_reviews = decision.get("reading_reviews", {}) if decision.get("revision") == item["revision"] else {}
    for i, entry in enumerate(item.get("legends", [])):
        grounded = i < len(evidence.get("legends", [])) and evidence["legends"][i] in {"printed", "native_structure"}
        qualifier = "原件明确标注" if grounded else "可能读法，图例对应待核"
        label = " · ".join(entry[k] for k in
            ("label", "style", "formula", "axes", "unit", "domain", "conditions") if entry.get(k))
        if grounded and evidence["legends"][i] == "native_structure":
            qualifier = "原生图表序列已核实"
        review = reading_reviews.get(f"legends:{i}")
        if review:
            label = review.get("text") or label
            qualifier = "人工核对"
        parts.append((f"{origin}（{qualifier}）· 图例 · {label}", not (grounded or review)))
    for i, value in enumerate(item["values"]):
        grounded = i < len(evidence.get("values", [])) and evidence["values"][i] == "printed"
        tag = "原件明确标注" if grounded else (
            "读图估值，待核" if value.get("basis") == "estimated" else "数值与标签、单位的对应待核")
        reading = f"{value['label']}：{value['value']} {value['unit']}".rstrip()
        review = reading_reviews.get(f"values:{i}")
        if review:
            reading = review.get("text") or reading
            tag = "人工核对"
        parts.append((f"{origin}（{tag}）· {reading}", not (grounded or review)))
    labels = {o["id"]: o["label"] for o in item["objects"]}
    for i, relation in enumerate(item["relations"]):
        review = reviews.get(str(i), {})
        description = review.get("text") or relation["description"]
        basis = basis_rows[i]["basis"] if i < len(basis_rows) else "visual_inference"
        if review.get("action") in ("confirm", "correct"):
            basis = "human"
        qualifier = {"human": "人工核对", "printed": "原件明确标注",
                     "native_structure": "原生图形连接已验证"}.get(basis, "视觉推测，待核对")
        if {relation["from"], relation["to"]} & conflicts:
            qualifier += "；模型读法与原生结构有冲突，待核"
            basis = "visual_inference"
        panel = relation.get("panel")
        where = f"{panel} · " if panel else ""
        claim = f"{origin}（{qualifier}）· {where}{labels[relation['from']]} / {labels[relation['to']]} · {description}"
        parts.append((claim, basis == "visual_inference"))
    for unsupported in item.get("unverified_relations", []):
        known = " / ".join(unsupported[k] for k in ("from_label", "to_label") if unsupported.get(k))
        text = f"{known} · {unsupported['description']}" if known else unsupported['description']
        parts.append((f"{origin}（端点或位置未核实，可能读法）· {text}", True))
    for link in evidence.get("layout", []):
        native = link["basis"] == "native_layout"
        qualifier = "原件排版" if native else "按图区位置对应，待核"
        parts.append((f"{origin}（{qualifier}）· {bindings.layout_text(link)}", not native))
    for gap in item.get("exercise_gaps", []):
        names = {"intersections": "交点", "zeros": "零点", "monotonic_intervals": "单调区间"}
        parts.append((f"{origin}（待核）· 题目所问的{names[gap]}尚未从图中核实。", True))
    for note in notes:
        if note == "invalid_figure_receipt":
            note = RECEIPT_ISSUES.get(item.get("receipt_issue"), "图解回执格式有误，需核对原图。")
        parts.append((f"{origin}（待核依据）· {note}", True))
    return parts
