"""Local, source-bound evidence for figure statements and embedded animations."""

from __future__ import annotations

from collections import Counter
import hashlib
import io
import posixpath
import zipfile
from functools import lru_cache
from xml.etree.ElementTree import ParseError
from pathlib import Path

from PIL import Image
from deeptutor.services.parsing import pptx_formula_objects as pptx

_NS = pptx._NS


def source_evidence(path, slides):
    """Only explicit PowerPoint endpoints prove connectivity. They prove no other property."""
    if not path or Path(path).suffix.lower() != ".pptx" or not slides:
        return {}
    evidence = {}
    try:
        with zipfile.ZipFile(path) as archive:
            for slide in slides:
                if not slide or slide not in archive.NameToInfo:
                    continue
                root = pptx.safe_xml(pptx._read_member(archive, slide))
                shapes = {}
                for sp in root.findall(".//p:sp", _NS):
                    id_node = sp.find("p:nvSpPr/p:cNvPr", _NS)
                    if id_node is not None:
                        label = "".join(t.text or "" for t in sp.findall(".//a:t", _NS)).strip()
                        if label:
                            shapes[id_node.get("id")] = label
                unique = {name for name, count in Counter(shapes.values()).items() if count == 1}
                pairs = set()
                for connector in root.findall(".//p:cxnSp/p:nvCxnSpPr/p:cNvCxnSpPr", _NS):
                    a, b = connector.find("a:stCxn", _NS), connector.find("a:endCxn", _NS)
                    if a is not None and b is not None:
                        ends = (shapes.get(a.get("id")), shapes.get(b.get("id")))
                        if ends[0] != ends[1] and all(label in unique for label in ends):
                            pairs.add(frozenset(ends))
                evidence[slide] = {"connections": pairs, "literal_shapes": unique}
    except (OSError, zipfile.BadZipFile, ValueError, KeyError, ParseError):
        return {}
    return evidence


def assess_relations(figure, source):
    """Source evidence can corroborate exact statements; an endpoint cannot prove tangency."""
    native = source.get(figure.get("slide_id"), {})
    labels = {item["id"]: item["label"] for item in figure.get("objects", [])}
    facts = []
    for r in figure.get("relations", []):
        a, b, desc = labels.get(r["from"], ""), labels.get(r["to"], ""), r["description"].strip()
        # An explicit native connector proves the undirected A—B attachment only,
        # even when the same endpoints occur in a much more elaborate model claim.
        pair = frozenset((a, b))
        connected = pair in native.get("connections", ())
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
        if desc in native.get("literal_shapes", ()) and a in desc and b in desc:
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


def for_material(sid, record, figures):
    from deeptutor.subjects import material_reader
    from deeptutor.subjects.workbench_errors import WorkbenchError

    try:
        path = material_reader.resolve_material_file(sid, record)
        stat = path.stat()
        slides = tuple(
            sorted({f["slide_id"] for f in figures if f.get("relations") and f.get("slide_id")})
        )
        return _cached_source(path, record["sha256"], stat.st_ctime_ns, stat.st_size, slides)
    except (OSError, WorkbenchError):
        return {}


@lru_cache(maxsize=24)
def _cached_source(path, digest, change_stamp, size, slides):
    with path.open("rb") as stream:
        if hashlib.file_digest(stream, "sha256").hexdigest() != digest:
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
