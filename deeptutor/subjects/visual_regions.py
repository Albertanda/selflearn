"""Identify PPTX visual targets from the same source and physical slide inventory."""

import hashlib
from io import BytesIO
import math
import zipfile

from deeptutor.services.parsing import pptx_formula_objects as objects
from deeptutor.subjects.workbench_errors import WorkbenchCode, WorkbenchError


def catalog_for(subject_id, record, revision=None):
    if revision and revision != "material":
        return objects.objects_for_revision(subject_id, record["material_id"], revision)
    return objects.objects_for_material(subject_id, record)


def _picture(archive, member, canvas):
    """A single, untransformed picture, exposed as a picture rather than a full slide."""
    ns = objects._NS
    root = objects.safe_xml(objects._read_member(archive, member))
    tree = root.find("p:cSld/p:spTree", ns)
    if tree is None:
        return None
    group = tree.find("p:grpSpPr/a:xfrm", ns)
    if group is not None:
        if group.attrib:
            return None
        for outer, inner in (("off", "chOff"), ("ext", "chExt")):
            left, right = group.find("a:" + outer, ns), group.find("a:" + inner, ns)
            if left is None or right is None or left.attrib != right.attrib:
                return None
    shapes = [n for n in tree if objects._local(n.tag) not in {"nvGrpSpPr", "grpSpPr"}]
    if len(shapes) != 1 or shapes[0].tag != "{%s}pic" % ns["p"]:
        return None
    pic = shapes[0]
    fill = pic.find("p:blipFill", ns)
    xf = pic.find("p:spPr/a:xfrm", ns)
    geom = pic.find("p:spPr/a:prstGeom", ns)
    if (
        fill is None
        or xf is None
        or not canvas
        or min(canvas) <= 0
        or geom is None
        or geom.get("prst") != "rect"
        or any(xf.get(k) not in (None, "0", "false") for k in ("rot", "flipH", "flipV"))
        or any(
            objects._local(n.tag)
            in {"srcRect", "tile", "effectLst", "effectDag", "custGeom", "scene3d", "sp3d"}
            for n in pic.iter()
        )
        or fill.find("a:stretch/a:fillRect", ns) is None
        or fill.find("a:stretch/a:fillRect", ns).attrib
    ):
        return None
    blip = fill.find("a:blip", ns)
    if blip is None or len(blip):
        return None
    off, ext = xf.find("a:off", ns), xf.find("a:ext", ns)
    if off is None or ext is None:
        return None
    x, y, w, h = (int(off.get("x")), int(off.get("y")), int(ext.get("cx")), int(ext.get("cy")))
    if w <= 0 or h <= 0:
        return None
    x0, y0 = max(0, x), max(0, y)
    x1, y1 = min(canvas[0], x + w), min(canvas[1], y + h)
    if x0 >= x1 or y0 >= y1:
        return None
    link = objects._rels(archive, member).get(blip.get("{%s}embed" % ns["r"]))
    ref = objects._related(member, link, "ppt/media", archive)
    if ref:
        return (
            ref,
            [x0 / canvas[0], y0 / canvas[1], x1 / canvas[0], y1 / canvas[1]],
            [(x0 - x) / w, (y0 - y) / h, (x1 - x) / w, (y1 - y) / h],
        )
    return None


def inventory(subject_id, record, document, source, revision=None):
    catalog = catalog_for(subject_id, record, revision)
    if not catalog:
        catalog = {"source_sha256": record["sha256"], "objects": []}
    return plan_from_catalog(catalog, document, source)


def plan_from_catalog(catalog, document, source):
    targets = []
    sha = catalog["source_sha256"]
    slides = set()
    shapes = {}
    for row in catalog["objects"]:
        slides.add(row["slide"])
        if row["kind"] == "ole_object" or row["status"] == "verified":
            continue
        ref = row.get("preview_ref") if row.get("preview_scope") == "object" else None
        target = _target(
            sha, row["slide"], row["occurrence_id"], row.get("bbox"), ref, "embedded_object"
        )
        targets.append(target)
        if row.get("preview_scope") == "shape" and row.get("preview_ref"):
            shapes.setdefault(row["slide"], {})[row["shape_path"]] = (target, row["preview_ref"])
    units = document.get("quality_pages") or (document.get("coverage") or {}).get("units") or []
    problem = {
        u["slide"]
        for u in units
        if u.get("slide")
        and u["slide"] not in slides
        and (
            u.get("state") in {"unprocessed", "failed", "needs_review"}
            or u.get("status") in {"unprocessed", "failed", "needs_review", "warning", "unreadable"}
        )
    }
    with zipfile.ZipFile(source) as archive:
        ordered = objects._ordered_slides(archive)
        # Image-only slides can be absent from an otherwise complete legacy quality table.
        picture_pages = set()
        readable = set()
        for block in document.get("blocks") or []:
            slide = block.get("slide") or (block.get("locator") or {}).get("slide")
            text = str(block.get("text") or "").strip()
            if slide and text and "\ufffd" not in text and "[UNREADABLE]" not in text:
                readable.add(slide)
        for number, member in enumerate(ordered, 1):
            if not member or number in slides or number in readable:
                continue
            root = objects.safe_xml(objects._read_member(archive, member))
            tree = root.find("p:cSld/p:spTree", objects._NS)
            if tree is None or tree.find(".//p:pic", objects._NS) is None:
                continue
            if not any((node.text or "").strip() for node in tree.iter() if objects._local(node.tag) == "t"):
                picture_pages.add(number)
        problem.update(picture_pages)
        for slide, pending in shapes.items():
            member = ordered[slide - 1]
            try:
                root = objects.safe_xml(objects._read_member(archive, member))
                for node, path, _, alternate in objects._occurrences(root):
                    if path not in pending or alternate is None:
                        continue
                    choice = next(
                        (
                            b
                            for b in alternate
                            if objects._local(b.tag) == "Choice" and node in b.iter()
                        ),
                        None,
                    )
                    if choice is None or len(choice) != 1 or objects._local(choice[0].tag) != "sp":
                        continue
                    # A shape fallback is an object image only if this single equation
                    # is the entire visible choice. Do not attribute prose/other equations.
                    maths = {
                        n for n in choice.iter() if objects._local(n.tag) in {"oMath", "oMathPara"}
                    }
                    if (
                        not maths
                        or not maths.issubset(set(node.iter()))
                        or any(
                            (n.tag == "{%s}t" % objects._NS["a"] and (n.text or "").strip())
                            or objects._local(n.tag) in {"pic", "oleObj", "blip", "graphicFrame"}
                            for n in choice.iter()
                        )
                    ):
                        continue
                    target, ref = pending[path]
                    target.update(preview_ref=ref, render_source="embedded_equation_shape")
            except (KeyError, TypeError, ValueError, objects.ET.ParseError):
                continue
        pres = objects.safe_xml(objects._read_member(archive, "ppt/presentation.xml"))
        size = pres.find("p:sldSz", objects._NS)
        canvas = (int(size.get("cx")), int(size.get("cy"))) if size is not None else None
        for page in sorted(problem):
            try:
                picture = _picture(archive, ordered[page - 1], canvas)
            except (KeyError, IndexError, ValueError, TypeError, objects.ET.ParseError):
                picture = None
            if picture:
                ref, bbox, crop = picture
                targets.append(
                    {
                        **_target(
                            sha, page, f"picture_{page}", bbox, ref, "embedded_slide_picture"
                        ),
                        "image_crop": crop, "reason": "image_only" if page in picture_pages else "visual_gap",
                    }
                )
            elif page in picture_pages:
                targets.append({**_target(sha, page, f"slide_{page}", None, None, "original_slide"),
                                "reason": "image_only" if page in picture_pages else "visual_gap"})
    return targets


def _target(sha, page, occurrence, bbox, ref, renderer):
    target_id = "vtarget_" + hashlib.sha256(f"{sha}:{page}:{occurrence}".encode()).hexdigest()[:24]
    return {
        "page": page,
        "locator": {"slide": page},
        "asset_id": None,
        "bbox": bbox,
        "occurrence_id": occurrence,
        "target_id": target_id,
        "preview_ref": ref,
        "source_sha256": sha,
        "mode": "region",
        "render_source": renderer,
        "replaced_block_ids": [],
    }


def add_requested_slides(plan, source, sha, targets):
    """Supply whole-slide targets only for an explicit page, never substitute a crop."""
    known = {r["page"] for r in plan}
    wanted = {r.get("page") for r in targets if type(r.get("page")) is int and not r.get("bbox")
              and not r.get("asset_id") and r.get("occurrence_id") in (None, f"slide_{r.get('page')}")} - known
    if wanted:
        with zipfile.ZipFile(source) as archive:
            members = objects._ordered_slides(archive)
            for page in sorted(wanted):
                if 1 <= page <= len(members) and members[page-1]:
                    plan.append(_target(sha, page, f"slide_{page}", None, None, "original_slide"))
    return plan


def select(plan, selection):
    if selection["mode"] == "all_problems":
        return plan
    result = {}
    for query in selection["targets"]:
        matches = [
            r
            for r in plan
            if r["page"] == query["page"]
            and (not query.get("occurrence_id") or r["occurrence_id"] == query["occurrence_id"])
        ]
        if query.get("bbox") or query.get("asset_id") or not matches:
            raise WorkbenchError(
                WorkbenchCode.DOC_UNSUPPORTED,
                detail="此幻灯片没有与所选位置对应的待补读原图。请核对已有公式或打开原件。",
            )
        result.update({r["target_id"]: r for r in matches})
    return list(result.values())


def render(source, target):
    if target.get("render_source") == "original_slide":
        from deeptutor.subjects import document_visual
        try:
            return document_visual.render_region_evidence(
                source, source_ref={"source_sha256": target["source_sha256"]},
                page=target["page"], role="full_page")["image_bytes"]
        except WorkbenchError:
            return None
    ref = target.get("preview_ref")
    if not ref:
        return None
    pixels = objects.preview_png(source, {"sha256": target["source_sha256"]}, target)
    crop = target.get("image_crop")
    if not pixels or not crop or crop == [0, 0, 1, 1]:
        return pixels
    from PIL import Image

    with Image.open(BytesIO(pixels)) as im:
        box = (
            math.ceil(crop[0] * im.width),
            math.ceil(crop[1] * im.height),
            math.floor(crop[2] * im.width),
            math.floor(crop[3] * im.height),
        )
        if box[0] >= box[2] or box[1] >= box[3]:
            return None
        out = BytesIO()
        im.crop(box).save(out, format="PNG")
        return out.getvalue()
