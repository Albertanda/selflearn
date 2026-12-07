"""Native slide geometry and Word object anchors for the teaching figure inventory."""

import math
from pathlib import PurePosixPath
import posixpath
import re
from zipfile import ZipFile

from defusedxml.ElementTree import fromstring

NS = {
    "p": "http://schemas.openxmlformats.org/presentationml/2006/main",
    "a": "http://schemas.openxmlformats.org/drawingml/2006/main",
    "w": "http://schemas.openxmlformats.org/wordprocessingml/2006/main",
    "c": "http://schemas.openxmlformats.org/drawingml/2006/chart",
    "r": "http://schemas.openxmlformats.org/officeDocument/2006/relationships",
    "v": "urn:schemas-microsoft-com:vml",
}
RID = "{" + NS["r"] + "}"
CAPTION = re.compile(
    r"^(?:fig(?:ure)?s?[\s.�]+|table\s+|图\s*|表\s*)([\d一二三四五六七八九十]+(?:[.－–-]\d+)*)(?!\d)",
    re.I,
)
FULL = [0.0, 0.0, 1.0, 1.0]


def xml(archive, part):
    if archive.getinfo(part).file_size > 24 * 1024 * 1024:
        raise ValueError("office_xml_too_large")
    return fromstring(archive.read(part))


def _name(node):
    return node.tag.rsplit("}", 1)[-1]


def _embedded_kind(node):
    for child in node.iter():
        if _name(child).lower() in {"oleobj", "oleobject"}:
            progid = (child.get("progId") or child.get("ProgID") or "").lower()
            if progid.startswith("chemdraw.document"):
                return "chemical"
    return None


def _point(xf, x, y):
    """Map a group's child coordinates into its parent, including flips and rotation."""
    off, ext = xf.find("a:off", NS), xf.find("a:ext", NS)
    co, ce = xf.find("a:chOff", NS), xf.find("a:chExt", NS)
    left, top = float(off.get("x")), float(off.get("y"))
    width, height = float(ext.get("cx")), float(ext.get("cy"))
    if ce is not None and co is not None:
        x = left + (x - float(co.get("x"))) * width / float(ce.get("cx"))
        y = top + (y - float(co.get("y"))) * height / float(ce.get("cy"))
    cx, cy = left + width / 2, top + height / 2
    dx = (x - cx) * (-1 if xf.get("flipH") in {"1", "true"} else 1)
    dy = (y - cy) * (-1 if xf.get("flipV") in {"1", "true"} else 1)
    rad = math.radians(float(xf.get("rot", "0")) / 60000)
    return (
        cx + dx * math.cos(rad) - dy * math.sin(rad),
        cy + dx * math.sin(rad) + dy * math.cos(rad),
    )


def slide_objects(archive, slide_id, size):
    """Only named graphical objects. Reading order is not used to guess slide identity."""
    if not re.fullmatch(r"ppt/slides/slide\d+\.xml", slide_id or ""):
        return []
    result = []

    def walk(node, ancestors):
        for obj in node:
            name = _name(obj)
            if name == "grpSp":
                xf = obj.find("p:grpSpPr/a:xfrm", NS)
                if xf is not None:
                    walk(obj, [xf, *ancestors])
                continue
            if name not in {"graphicFrame", "pic"}:
                continue
            xf = obj.find("p:xfrm", NS) if name == "graphicFrame" else obj.find("p:spPr/a:xfrm", NS)
            if xf is None:
                continue
            o, e = xf.find("a:off", NS), xf.find("a:ext", NS)
            if o is None or e is None:
                continue
            try:
                x, y = float(o.get("x")), float(o.get("y"))
                w, h = float(e.get("cx")), float(e.get("cy"))
                points = [(x, y), (x + w, y), (x, y + h), (x + w, y + h)]
                for transform in [xf, *ancestors]:
                    points = [_point(transform, a, b) for a, b in points]
                xs, ys = zip(*points)
                box = [
                    max(0.0, min(xs) / size[0]),
                    max(0.0, min(ys) / size[1]),
                    min(1.0, max(xs) / size[0]),
                    min(1.0, max(ys) / size[1]),
                ]
            except (AttributeError, TypeError, ValueError, ZeroDivisionError):
                continue
            if box[2] <= box[0] or box[3] <= box[1]:
                continue
            kind = "image" if name == "pic" else "diagram"
            if obj.find(".//c:chart", NS) is not None:
                kind = "chart"
            elif obj.find(".//a:tbl", NS) is not None:
                kind = "table"
            kind = _embedded_kind(obj) or kind
            ident = obj.find(".//p:cNvPr", NS)
            result.append(
                {
                    "kind": kind,
                    "bbox": box,
                    "signals": ["pptx_" + kind],
                    "object_id": ident.get("id") if ident is not None else None,
                }
            )

    root = xml(archive, slide_id).find("p:cSld/p:spTree", NS)
    if root is not None:
        walk(root, [])
    return result


def slide_size(archive):
    size = xml(archive, "ppt/presentation.xml").find("p:sldSz", NS)
    if size is None:
        raise ValueError("slide_size_missing")
    return float(size.get("cx")), float(size.get("cy"))


def _word_rels(archive):
    try:
        rels = xml(archive, "word/_rels/document.xml.rels")
    except KeyError:
        return {}
    paths = {}
    members = set(archive.namelist())
    for rel in rels:
        target = rel.get("Target", "")
        if not target or rel.get("TargetMode", "").lower() == "external":
            continue
        path = posixpath.normpath(posixpath.join("word", target))
        if path.startswith(("word/media/", "word/charts/", "word/diagrams/")) and path in members:
            paths[rel.get("Id")] = path
    return paths


def _word_transform(drawing):
    """Retain visible image coordinates; complex fills need a verified Word layout."""
    bounds = drawing.findall(".//a:srcRect", NS)
    pictures = drawing.findall(".//a:blip", NS)
    for legacy in drawing.iter():
        if _name(legacy) == "imagedata" and any(
            k in legacy.attrib for k in ("cropleft", "croptop", "cropright", "cropbottom")
        ):
            return None
        if _name(legacy) == "shape" and re.search(
            r"(?:^|;)\s*(?:rotation|flip)\s*:", legacy.get("style", ""), re.I
        ):
            return None
    if (
        len(bounds) > 1
        or len(pictures) > 1
        or any(
            _name(child) != "extLst" or any(_name(desc) == "svgBlip" for desc in child.iter())
            for pic in pictures
            for child in pic
        )
    ):
        return None
    if any(prop.get("prst") not in {"rect", None} for prop in drawing.findall(".//a:prstGeom", NS)):
        return None
    try:
        margins = [
            float(bounds[0].get(k, "0")) / 100000 if bounds else 0.0 for k in ("l", "t", "r", "b")
        ]
        if (
            any(not 0 <= v < 1 for v in margins)
            or margins[0] + margins[2] >= 1
            or margins[1] + margins[3] >= 1
        ):
            return None
        rotations = drawing.findall(".//a:xfrm", NS)
        if len(rotations) > 1:
            return None
        xf = rotations[0].attrib if rotations else {}
        angle = float(xf.get("rot", 0)) / 60000
        if not math.isfinite(angle):
            return None
        return {
            "crop": [margins[0], margins[1], 1 - margins[2], 1 - margins[3]],
            "clockwise": angle % 360,
            "flip_h": xf.get("flipH") in {"1", "true"},
            "flip_v": xf.get("flipV") in {"1", "true"},
        }
    except (ValueError, TypeError, OverflowError):
        return None


def texts_in_cell(cell):
    return any((node.text or "").strip() for node in cell.iter("{" + NS["w"] + "}t"))


def word_objects(path):
    """Keep Word paragraph/object identity. DOCX does not define stable physical page numbers."""
    with ZipFile(path) as archive:
        doc = xml(archive, "word/document.xml")
        rels = _word_rels(archive)
        paras = doc.findall(".//w:body//w:p", NS)
        texts = ["".join(n.text or "" for n in p.iter("{" + NS["w"] + "}t")).strip() for p in paras]
        objects = []
        seen_drawings = set()
        for index, para in enumerate(paras):
            drawings = [n for n in para.iter() if _name(n) in {"drawing", "pict", "object"}]
            for ordinal, drawing in enumerate(drawings, 1):
                if drawing in seen_drawings:
                    continue
                seen_drawings.add(drawing)
                transform = _word_transform(drawing)
                refs = []
                for obj in drawing.iter():
                    name = _name(obj)
                    if name not in {"chart", "blip", "imagedata", "relIds"}:
                        continue
                    for attr in ("id", "embed", "dm"):
                        part = rels.get(obj.get(RID + attr))
                        if part:
                            refs.append((name, part))
                # A chart with an embedded fallback picture remains a single object.
                kind, primary = next(
                    (r for r in refs if r[0] == "chart"), refs[0] if refs else ("unknown", None)
                )
                preview = next((p for n, p in refs if p.startswith("word/media/")), None)
                nearby = [
                    texts[i]
                    for i in (index - 1, index, index + 1)
                    if 0 <= i < len(texts) and CAPTION.match(texts[i])
                ]
                objects.append(
                    {
                        "kind": _embedded_kind(drawing)
                        or {"chart": "chart", "blip": "image", "imagedata": "image"}.get(
                            kind, "diagram"
                        ),
                        "bbox": FULL,
                        "context_bbox": FULL,
                        "signals": ["word_object"],
                        "page": None,
                        "anchor": {
                            "kind": "word_object",
                            "paragraph": index + 1,
                            "object": ordinal,
                            "part": primary,
                            "preview_part": preview,
                            "transform": transform,
                        },
                        "captions": nearby,
                        "context_status": "object_and_paragraph_anchor",
                        "preview_status": "available"
                        if preview and transform is not None
                        else "word_layout_required",
                    }
                )
        for ordinal, table in enumerate(doc.findall(".//w:body//w:tbl", NS), 1):
            cells = table.findall("w:tr/w:tc", NS)
            if len(cells) == 1 and not texts_in_cell(cells[0]):
                # Word often wraps a picture in a 1-cell positioning table. An entirely empty
                # explicitly borderless cell has no independent graphical content either.
                borders = table.findall("w:tblPr/w:tblBorders/*", NS)
                hidden_grid = borders and all(
                    edge.get("{" + NS["w"] + "}val") in {"nil", "none"} for edge in borders
                )
                contains_picture = any(
                    _name(n) in {"pict", "drawing", "object"} for n in cells[0].iter()
                )
                if contains_picture or (
                    hidden_grid and cells[0].find("w:tcPr/w:tcBorders", NS) is None
                ):
                    continue
            first = table.find(".//w:p", NS)
            if first is None or first not in paras:
                continue
            index = paras.index(first)
            caption = table.find("w:tblPr/w:tblCaption", NS)
            caps = [caption.get("{" + NS["w"] + "}val")] if caption is not None else []
            if index and CAPTION.match(texts[index - 1]):
                caps.append(texts[index - 1])
            objects.append(
                {
                    "kind": "table",
                    "bbox": FULL,
                    "context_bbox": FULL,
                    "page": None,
                    "signals": ["word_table"],
                    "captions": [c for c in caps if c],
                    "anchor": {"kind": "word_table", "paragraph": index + 1, "object": ordinal},
                    "context_status": "object_and_paragraph_anchor",
                    "preview_status": "word_layout_required",
                }
            )
        return objects


def word_image(path, anchor):
    from io import BytesIO

    from PIL import Image, ImageOps

    part = anchor.get("preview_part")
    if not part or PurePosixPath(part).parent.as_posix() != "word/media":
        raise ValueError("word_layout_required")
    transform = anchor.get("transform")
    if not transform:
        raise ValueError("word_layout_required")
    with ZipFile(path) as archive:
        if archive.getinfo(part).file_size > 50 * 1024 * 1024:
            raise ValueError("image_too_large")
        data = archive.read(part)
        ext = PurePosixPath(part).suffix.lower()
        if ext in {".wmf", ".emf"}:
            from deeptutor.services.parsing.formula_vector_preview import rasterize

            data = rasterize(data, ext)
            if data is None:
                raise ValueError("word_vector_preview_unavailable")
        with Image.open(BytesIO(data)) as image:
            visible = ImageOps.exif_transpose(image).convert("RGB")
        w, h = visible.size
        box = tuple(round(v * s) for v, s in zip(transform["crop"], (w, h, w, h)))
        if box[2] <= box[0] or box[3] <= box[1]:
            raise ValueError("empty_word_image_crop")
        visible = visible.crop(box)
        visible.thumbnail((2200, 2200))
        if transform["flip_h"]:
            visible = ImageOps.mirror(visible)
        if transform["flip_v"]:
            visible = ImageOps.flip(visible)
        if transform["clockwise"]:
            visible = visible.rotate(-transform["clockwise"], expand=True, fillcolor="white")
        return visible
