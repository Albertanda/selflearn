"""Discover source-bound teaching figures before planning any local or model tools."""

from __future__ import annotations

from collections import defaultdict
from contextlib import ExitStack
import hashlib
from io import BytesIO
import json
import math
import re
import unicodedata
from zipfile import ZipFile

from PIL import Image, ImageOps
import pymupdf

from deeptutor.subjects import (
    courseware_figure_context,
    courseware_figures,
    document_visual,
    material_reader,
)
from deeptutor.subjects import teaching_figure_office as office

VERSION = "teaching-figure-inventory-v1"
FULL = [0.0, 0.0, 1.0, 1.0]
IMAGE_TYPES = {".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp", ".tif", ".tiff"}
_CAPTION = re.compile(
    r"^(?:图|表)\s*[0-9一二三四五六七八九十]|^(?:fig(?:ure)?[.�\s]+|table\s+)\d", re.I
)
_NOTE = re.compile(r"^(?:\(?[a-h]\)|（[a-h]）|注[：:]|note[.:]|source[.:]|来源[：:])", re.I)


def _digest(value):
    return hashlib.sha256(
        json.dumps(value, ensure_ascii=False, separators=(",", ":"), sort_keys=True).encode()
    ).hexdigest()


def verified_source_path(sid, record, source_sha256):
    from deeptutor.subjects.courseware_preparation import _checked_source

    if not source_sha256 or record.get("sha256") != source_sha256:
        raise ValueError("source_changed")
    return _checked_source(sid, record)


def _area(b):
    return max(0.0, b[2] - b[0]) * max(0.0, b[3] - b[1])


def _intersection(a, b):
    return _area([max(a[0], b[0]), max(a[1], b[1]), min(a[2], b[2]), min(a[3], b[3])])


def _union(a, b):
    return [min(a[0], b[0]), min(a[1], b[1]), max(a[2], b[2]), max(a[3], b[3])]


def _expand(b, mx=0.025, above=0.025, below=0.045):
    return [
        max(0.0, b[0] - mx),
        max(0.0, b[1] - above),
        min(1.0, b[2] + mx),
        min(1.0, b[3] + below),
    ]


def _box(raw, *, mineru=False):
    if not isinstance(raw, (list, tuple)) or len(raw) != 4:
        return None
    if not all(type(v) in (float, int) and math.isfinite(v) for v in raw):
        return None
    scale = 1000 if mineru and max(raw) > 1 else 1
    b = [round(v / scale, 7) for v in raw]
    return b if 0 <= b[0] < b[2] <= 1 and 0 <= b[1] < b[3] <= 1 else None


def _parser_panels(blocks, *, mineru):
    result = []
    for b in blocks:
        kind = str(b.get("type", "")).lower()
        if kind not in {"image", "chart", "figure", "table", "diagram", "graph", "photo", "map"}:
            continue
        box = _box(b.get("bbox"), mineru=mineru)
        if not box:
            continue
        caps = []
        for key in (kind + "_caption", "img_caption", kind + "_footnote", "caption", "footnote"):
            values = b.get(key, [])
            for text in values if isinstance(values, list) else [values]:
                if isinstance(text, str) and text.strip():
                    caps.append(text.strip())
        result.append(
            {
                "bbox": box,
                "kind": kind,
                "signals": ["parser_" + kind],
                "captions": list(dict.fromkeys(caps)),
            }
        )
    return result


def _merge_evidence(items, item, *, native=False):
    box = item["bbox"]
    overlaps = [(other, _intersection(other["bbox"], box)) for other in items]
    matches = [
        (r, inter)
        for r, inter in overlaps
        if inter
        and (
            inter / (_area(r["bbox"]) + _area(box) - inter) >= 0.68
            or (not native and inter / _area(r["bbox"]) >= 0.83 and inter / _area(box) >= 0.26)
        )
    ]
    if not native and not matches:
        covered = [(r, c) for r, c in overlaps if c / _area(r["bbox"]) >= 0.92]
        if len(covered) > 1 and sum(c for _, c in covered) / _area(box) >= 0.42:
            matches = covered
    if matches:
        # One coarse detector region can cover two real panels. Keep their identities and crops.
        for r, _ in matches:
            r["signals"] = sorted(set(r["signals"] + item["signals"]))
            if item.get("object_id") is not None:
                r.setdefault("object_ids", []).append(item["object_id"])
            if native and item["kind"] in {"chart", "table", "chemical"} and len(matches) == 1:
                r["kind"] = item["kind"]
            if item.get("captions"):
                r["captions"] = list(dict.fromkeys(r.get("captions", []) + item["captions"]))
        return
    item.setdefault("captions", [])
    if item.get("object_id") is not None:
        item["object_ids"] = [item.pop("object_id")]
    items.append(item)


def _caption_text(text):
    if not isinstance(text, str) or len(text) > 220:
        return False
    # Typography varies by language and embedded font. Normalize only for recognizing labels.
    text = unicodedata.normalize("NFKC", text)
    if not (_CAPTION.match(text) or _NOTE.match(text)):
        return False
    # Prose frequently starts with a figure reference. Never publish that paragraph as its caption.
    return not re.match(
        r"^(?:图|表|figure|fig\.|table)\s*[\d.－–-]+\s*(?:给出|显示|表明|示出|可见|所示|shows?\b|displays?\b|presents?\b|compares?\b|illustrates?\b|describes?\b)",
        text,
        re.I,
    )


def _caption_lines(page, blocks, *, mineru):
    screen = page.rect
    lines = []
    for text, rect in courseware_figure_context.context_lines(page):
        if not _caption_text(text):
            continue
        box = (rect * page.rotation_matrix) & screen
        if not box.is_empty:
            lines.append(
                (
                    text,
                    [
                        box.x0 / screen.width,
                        box.y0 / screen.height,
                        box.x1 / screen.width,
                        box.y1 / screen.height,
                    ],
                )
            )
    for block in blocks:
        text = block.get("text")
        box = _box(block.get("bbox"), mineru=mineru)
        if box and box[3] - box[1] <= 0.065 and _caption_text(text):
            lines.append((text, box))
    return lines


def _caption_keys(captions):
    keys = set()
    for text in captions:
        norm = unicodedata.normalize("NFKC", text).strip().casefold()
        match = re.match(r"^(图|表|fig(?:ure)?|table)[.\s�]*([0-9]+(?:[.–-][0-9]+)*|[一二三四五六七八九十]+)", norm)
        if match and _caption_text(text):
            kind, number = match.groups()
            keys.add(("table" if kind in {"表", "table"} else "figure", number))
    return keys


def _neighbours(a, b):
    """Only adjacent, comparably aligned panels may share one context view."""
    for u, v in ((0, 1), (1, 0)):
        gap = max(a[u], b[u]) - min(a[u + 2], b[u + 2])
        overlap = min(a[v + 2], b[v + 2]) - max(a[v], b[v])
        widest = max(a[v + 2] - a[v], b[v + 2] - b[v])
        if -0.005 <= gap <= 0.075 and overlap >= 0.78 * widest:
            return True
    return False


def _shared_context(items, declared):
    # Neighbourhood is a search hint only. Group it when one caption identifies
    # its panels; independently numbered figures remain distinct.
    pending = set(range(len(items)))
    while pending:
        first = min(pending)
        pending.remove(first)
        members = [first]
        for i in members:
            for j in sorted(pending):
                if _neighbours(items[i]["bbox"], items[j]["bbox"]):
                    a = _caption_keys(declared[i])
                    b = _caption_keys(declared[j])
                    if a and b and a.isdisjoint(b):
                        continue
                    pending.remove(j)
                    members.append(j)
        if len(members) < 2:
            continue
        group = [items[i] for i in sorted(members)]
        keys = [_caption_keys(r["captions"]) for r in group]
        all_keys = set.union(*keys)
        if len(all_keys) != 1:
            continue
        anchors = []
        for row in group:
            for ref in row.get("caption_evidence", []):
                if ref not in anchors:
                    anchors.append(ref)
        named_by_parser = all(_caption_keys(declared[i]) == all_keys for i in members)
        markers = set()
        for ref in anchors:
            normalized = unicodedata.normalize("NFKC", ref["text"]).casefold()
            markers.update(re.findall(r"(?<![a-z0-9])\(([a-z]|[0-9]{1,2}|[甲乙丙丁戊己庚辛壬癸])\)", normalized))
        count = len(group)
        sequences = ("abcdefghijklmnopqrstuvwxyz", "甲乙丙丁戊己庚辛壬癸", [str(i) for i in range(1, count + 1)])
        panel_marks = any(len(seq) >= count and set(seq[:count]) <= markers for seq in sequences)
        # A caption below a horizontal row which spans the panel centres is also
        # physical evidence. A caption under one stacked neighbour alone is not.
        span_caption = any(
            _caption_keys([ref["text"]]) == all_keys and
            all(ref["bbox"][0] <= (r["bbox"][0] + r["bbox"][2]) / 2 <= ref["bbox"][2] and
                0 <= ref["bbox"][1] - r["bbox"][3] <= 0.068 for r in group)
            for ref in anchors
        )
        if not (named_by_parser or panel_marks or span_caption):
            continue
        view = group[0]["context_bbox"]
        for row in group:
            view = _union(view, row["context_bbox"])
        view = _expand(view, mx=0.0, above=0.0, below=0.045)
        captions = list(dict.fromkeys(t for row in group for t in row["captions"]))
        # Some parser-attached captions have no text rectangle. Retain the true
        # parent and keep the caption's own position explicitly unknown.
        links = [{"text": text, "bbox": None, "parent_bbox": items[i]["bbox"], "page": None,
                  "source": "parser_caption"} for i in members for text in declared[i]
                 if text in captions and not any(ref["text"] == text for ref in anchors)]
        for row in group:
            row.update(context_bbox=view[:], related_panel_boxes=[r["bbox"][:] for r in group],
                       context_status="shared_caption_context", context_captions=captions[:],
                       context_caption_evidence=[dict(ref) for ref in anchors] + [dict(ref) for ref in links])


def _attach_context(items, lines):
    declared = [list(row["captions"]) for row in items]
    for row in items:
        b = row["bbox"]
        context = _expand(b)
        nearby = []
        for text, c in lines:
            gap = max(0.0, c[1] - b[3], b[1] - c[3])
            if gap > 0.068 or min(b[2], c[2]) <= max(b[0], c[0]):
                continue
            # Only lines outside the tight crop bind it to a neighboring caption.
            if c[1] < b[3] - 0.01 and c[3] > b[1] + 0.01:
                continue
            nearby.append((gap, text, c))
        nearby.sort(key=lambda v: v[0])
        for _, text, rect in nearby:
            if text not in row["captions"]:
                row["captions"].append(text)
            glyph_issue = any(ch == "\ufffd" or unicodedata.category(ch) == "Co" for ch in text)
            locator = {"text": text, "bbox": rect, "page": None, "glyphs_unverified": glyph_issue}
            rows = row.setdefault("caption_evidence", [])
            if locator not in rows:
                rows.append(locator)
            context = _union(context, _expand(rect, 0.01, 0.005, 0.014))
        row["context_bbox"] = context
    _shared_context(items, declared)


def _identified(row, sha, mid):
    row.update(source_sha256=sha, material_id=mid)
    row["bbox"] = list(map(float, row["bbox"]))
    row["context_bbox"] = [round(v, 7) for v in row["context_bbox"]]
    row.setdefault("context_status", "same_page")
    row.setdefault("preview_status", "available")
    row["id"] = row["figure_id"] = _digest(
        [VERSION, mid, sha, row["page"], row["anchor"], row["bbox"]]
    )
    return row


def discover_pdf(
    document,
    parser_blocks,
    *,
    source_sha256,
    material_id="",
    pptx_path=None,
    slide_ids=None,
    pages=None,
    parser_engine="mineru",
):
    """Combine parser layout, native slide shapes and rendered PDF geometry; page numbers are 1-based."""
    mineru = "mineru" in str(parser_engine or "").lower()
    by_page = defaultdict(list)
    for block in parser_blocks or []:
        if not isinstance(block, dict):
            continue
        idx = block.get("page_idx", block.get("slide_idx"))
        page = idx + 1 if type(idx) is int else block.get("page", block.get("slide"))
        if type(page) is int and 1 <= page <= len(document):
            by_page[page].append(block)

    result = []
    orphan_captions = []
    with ExitStack() as stack:
        archive = stack.enter_context(ZipFile(pptx_path)) if pptx_path is not None else None
        size = office.slide_size(archive) if archive is not None else None
        for page_no in range(1, len(document) + 1) if pages is None else pages:
            page = document[page_no - 1]
            sid = slide_ids[page_no - 1] if slide_ids and len(slide_ids) == len(document) else None
            items = []
            for candidate in _parser_panels(by_page[page_no], mineru=mineru):
                _merge_evidence(items, candidate, native=True)
            if archive is not None and sid:
                for candidate in office.slide_objects(archive, sid, size):
                    _merge_evidence(items, candidate, native=True)
            for candidate in courseware_figures.discover(page, pptx_path=pptx_path, slide_id=sid):
                legacy = {"bbox": candidate["bbox"][:], "signals": list(candidate["signals"])}
                _merge_evidence(items, dict(candidate, kind="unknown"))
                # Keep historical precise crops available, even when a tighter parser region wins.
                for row in items:
                    if _intersection(row["bbox"], candidate["bbox"]) / _area(row["bbox"]) >= 0.68:
                        row.setdefault("legacy_views", []).append(legacy)
            lines = _caption_lines(page, by_page[page_no], mineru=mineru)
            _attach_context(items, lines)
            attached = {caption for item in items for caption in item["captions"]}
            orphan_captions.extend(
                (page_no, text, box)
                for text, box in lines
                if box[1] <= 0.16 and _CAPTION.match(text) and text not in attached
            )
            for row in items:
                row["page"] = page_no
                for caption in [*row.get("caption_evidence", []), *row.get("context_caption_evidence", [])]:
                    caption["page"] = page_no
                row["slide_id"] = sid
                row["anchor"] = {"kind": "slide" if sid else "pdf_page", "page": page_no}
                if sid:
                    row["anchor"]["slide_id"] = sid
                if row.get("object_ids"):
                    row["anchor"]["object_ids"] = sorted(set(row["object_ids"]))
                result.append(_identified(row, source_sha256, material_id))
    _cross_page_links(result)
    for page, text, box in orphan_captions:
        # A caption at the start of the next page is a reference suggestion, never copy its
        # pixels or asserted values into a different physical page.
        for row in result:
            if row["page"] == page - 1 and row["bbox"][3] >= 0.78:
                ref = {"page": page, "bbox": box, "text": text, "status": "needs_review"}
                refs = row.setdefault("caption_references", [])
                if ref not in refs:
                    refs.append(ref)
    return result


def _cross_page_links(rows):
    # Continuation labels identify candidates; never span unrelated physical pages in one crop.
    labels = defaultdict(list)
    for row in rows:
        for text in row["captions"]:
            m = re.match(r"^(fig(?:ure)?[\s.�]+|table\s+|图\s*|表\s*)(\d+(?:[-.]\d+)*)", text, re.I)
            if m:
                kind = "table" if m[1].strip().lower() in {"table", "表"} else "figure"
                labels[(kind, m[2], row["page"])].append(row)
    for (kind, num, page), group in labels.items():
        continuations = labels.get((kind, num, page + 1), [])
        if not continuations:
            continue
        for nxt in continuations:
            continued = any(
                re.search(r"continued|cont[’'.]?d|续[图表]?|接上", c, re.I) for c in nxt["captions"]
            )
            if continued:
                nxt["related_pages"] = sorted(set(nxt.get("related_pages", []) + [page]))
                nxt["continuation_status"] = "caption_reference" if len(group) == 1 else "ambiguous"
                for prev in group:
                    prev["related_pages"] = sorted(set(prev.get("related_pages", []) + [page + 1]))


def build_inventory(sid, record):
    path = verified_source_path(sid, record, record.get("sha256"))
    sha, mid = record["sha256"], record["material_id"]
    suffix = path.suffix.lower()
    inventory = {
        "version": VERSION,
        "material_id": mid,
        "source_sha256": sha,
        "revision": record.get("revision"),
        "figures": [],
        "warnings": [],
    }
    if suffix in {".pdf", ".pptx", ".ppt"}:
        from deeptutor.subjects.courseware_preparation import reference_pdf

        pdf, meta = reference_pdf(sid, record)
        ir = material_reader.original_parser_ir(sid, record)
        blocks = ir.blocks if ir else []
        with pymupdf.open(pdf) as doc:
            rows = discover_pdf(
                doc,
                blocks,
                source_sha256=sha,
                material_id=mid,
                pptx_path=path if suffix == ".pptx" else None,
                slide_ids=meta.get("slide_ids"),
                parser_engine=ir.manifest.get("engine") if ir else None,
            )
        for row in rows:
            row["reference_sha256"] = meta["pdf_sha256"]
    elif suffix == ".docx":
        rows = [_identified(row, sha, mid) for row in office.word_objects(path)]
    elif suffix in IMAGE_TYPES:
        with Image.open(path) as image:
            frames = getattr(image, "n_frames", 1)
            count = frames if suffix in {".tif", ".tiff"} else 1
        animated = frames > 1 and count == 1
        rows = [
            _identified(
                {
                    "page": i,
                    "kind": "image",
                    "bbox": FULL,
                    "context_bbox": FULL,
                    "anchor": {"kind": "source_image", "frame": i - 1},
                    "signals": ["source_image", "animation_still"]
                    if animated
                    else ["source_image"],
                    "context_status": "first_animation_frame_only" if animated else "same_image",
                    "captions": [],
                },
                sha,
                mid,
            )
            for i in range(1, count + 1)
        ]
    else:
        inventory["warnings"].append("unsupported_source_format")
        rows = []
    inventory["figures"] = rows
    return inventory


def render_view(sid, record, figure, view="detail"):
    """Render from the current original or its verified layout reference, never from parser thumbnails."""
    path = verified_source_path(sid, record, figure.get("source_sha256"))
    if (
        figure.get("material_id") != record["material_id"]
        or view not in {"detail", "context", "page"}
        or figure.get("figure_id")
        != _digest(
            [
                VERSION,
                record["material_id"],
                record["sha256"],
                figure["page"],
                figure["anchor"],
                figure["bbox"],
            ]
        )
    ):
        raise ValueError("figure_source_changed")
    box = FULL if view == "page" else figure["context_bbox" if view == "context" else "bbox"]
    if courseware_figures._box(box) is None:
        raise ValueError("invalid_figure_bbox")
    if path.suffix.lower() in {".pdf", ".ppt", ".pptx"}:
        from deeptutor.subjects.courseware_preparation import reference_pdf

        pdf, meta = reference_pdf(sid, record)
        if meta.get("pdf_sha256") != figure.get("reference_sha256"):
            raise ValueError("figure_reference_changed")
        page_no = figure["page"]
        if type(page_no) is not int or not 1 <= page_no <= meta["page_count"]:
            raise ValueError("figure_page_missing")
        if meta["slide_ids"][page_no - 1] != figure["anchor"].get("slide_id"):
            raise ValueError("figure_slide_changed")
        return document_visual._pdf_page_png(pdf, page=page_no, bbox=None if box == FULL else box)[
            0
        ]
    if path.suffix.lower() == ".docx":
        image = office.word_image(path, figure["anchor"])
    else:
        with Image.open(path) as source:
            source.seek(figure["anchor"].get("frame", 0))
            source.thumbnail((2200, 2200))
            image = ImageOps.exif_transpose(source).convert("RGB")
    with BytesIO() as output:
        image.save(output, format="PNG")
        return output.getvalue()


def render_legacy_view(sid, record, figure, bbox):
    """Recover the exact historical PDF crop; its scope may exceed this teaching figure."""
    if not any(v["bbox"] == bbox for v in figure.get("legacy_views", [])):
        raise ValueError("unknown_legacy_figure_view")
    return render_view(sid, record, dict(figure, context_bbox=bbox), "context")
