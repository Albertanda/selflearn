"""Narrow, source-bound local repairs for PDF glyph and figure relations.

The parser can emit a fraction as two textual lines and can use a private-use
glyph for a decimal point.  Both are local defects: the visual page still has
the original glyphs, bars, captions and figure.  This module assembles those
local relations and only replaces the affected characters.  It never writes a
material-text pointer and never publishes or indexes anything.

Automatic repair requires all of the following:

* the current material revision and source SHA;
* a physical page and a native glyph/bar (or native caption/value line);
* one independent layout/visual reading containing the same fraction or
  corrected numeric relation, with a shared context token;
* a unique parser span to replace, with no nearby conflicting reading.

Anything weaker is left as a candidate with its page warning.
"""
from __future__ import annotations

from collections import Counter, defaultdict
import hashlib
from pathlib import Path
import json
from itertools import product
import re
from typing import Any, Mapping, Sequence
import unicodedata

import pymupdf

FRACTION_REVISION = "p1a-local-fraction-v2"
RELATION_REVISION = "p1b-local-figure-relation-v2"
PUA = "\U001001b0"
_NUMBER = r"[+-]?(?:\d+(?:[.,]\d+)?|\.\d+)"
_UNIT = r"(?:k\s*J\s*/\s*mol|J\s*/\s*mol|M\s*Pa(?:\s*[−-]\s*1)?|s\s*[−-]\s*1|°\s*C|℃|%)"
_FIGURE = re.compile(r"(?:图|圖|fig(?:ure)?\.?)\s*([0-9]+)", re.I)
_PANEL = re.compile(r"\(([a-zａ-ｚ])\)|（([a-zａ-ｚ])）", re.I)
_DECIMAL_PUA = re.compile(rf"(?<=[0-9０-９]){re.escape(PUA)}(?=[0-9０-９])")
_FRACTION_MALFORMED = re.compile(r"(?<![0-9０-９])([0-9]{1,4})[ \t]*\n[ \t]*([0-9]{1,4})(?![0-9０-９])")
_STOP = {"the", "and", "for", "with", "that", "this", "from", "are", "was", "were",
         "case", "then", "when", "where", "have", "has", "into", "these", "those"}



def _digest(value: Any) -> str:
    return hashlib.sha256(
        json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()


def _nfc(value: str) -> str:
    return unicodedata.normalize("NFKC", str(value or ""))


def _flat(value: str) -> str:
    return re.sub(r"\s+", " ", _nfc(value)).strip()


def _compact(value: str) -> str:
    return re.sub(r"\s+", "", _nfc(value))


def _box(value: Any) -> list[float] | None:
    if not isinstance(value, (list, tuple)) or len(value) != 4:
        return None
    if not all(type(v) in (int, float) for v in value):
        return None
    return [round(float(v), 3) for v in value]


def _norm_box(box: Sequence[float], page: pymupdf.Page) -> list[float]:
    return [round(float(box[0]) / page.rect.width, 6), round(float(box[1]) / page.rect.height, 6),
            round(float(box[2]) / page.rect.width, 6), round(float(box[3]) / page.rect.height, 6)]


def _source_path(subject_id: str, record: Mapping[str, Any]) -> Path | None:
    from deeptutor.subjects import material_page_evidence

    try:
        source = material_page_evidence.verify_source(subject_id, record)
    except (OSError, RuntimeError, ValueError):
        return None
    return source if source.suffix.lower() == ".pdf" else None

def _native_lines(page: pymupdf.Page) -> list[dict[str, Any]]:
    lines = []
    for block in page.get_text("dict", flags=pymupdf.TEXTFLAGS_TEXT).get("blocks") or []:
        if block.get("type") != 0:
            continue
        for line in block.get("lines") or []:
            spans = line.get("spans") or []
            text = "".join(span.get("text") or "" for span in spans).strip()
            baselines = Counter()
            for span in spans:
                if span.get("origin"):
                    baselines[round(span["origin"][1], 2)] += len(span.get("text") or "")
            if text:
                baseline = baselines.most_common(1)[0][0] if baselines else None
                lines.append({"text": text, "bbox": _box(line.get("bbox")), "baseline": baseline})
    lines.sort(key=lambda row: (row["bbox"][1], row["bbox"][0]))
    return lines


def _native_chars(page: pymupdf.Page) -> list[dict[str, Any]]:
    result = []
    for block in page.get_text("rawdict", flags=pymupdf.TEXTFLAGS_TEXT).get("blocks") or []:
        if block.get("type") != 0:
            continue
        for line in block.get("lines") or []:
            for span in line.get("spans") or []:
                size = float(span.get("size") or 0)
                for char in span.get("chars") or []:
                    text = char.get("c") or ""
                    box = _box(char.get("bbox"))
                    if text.strip() and box:
                        result.append({"c": text, "bbox": box, "size": size})
    return result


def _bars(page: pymupdf.Page) -> list[list[float]]:
    result = []
    for drawing in page.get_drawings():
        box = drawing.get("rect")
        if box is None:
            continue
        width = box.x1 - box.x0
        height = box.y1 - box.y0
        if 2 <= width <= 90 and height <= 1.5 and box.y0 > 1 and box.y1 < page.rect.height - 1:
            result.append([float(box.x0), float(box.y0), float(box.x1), float(box.y1)])
    return result


def _side_chars(chars, bar, *, above: bool):
    mid = (bar[1] + bar[3]) / 2
    candidates = []
    for char in chars:
        box = char["bbox"]
        center = (box[1] + box[3]) / 2
        xmid = (box[0] + box[2]) / 2
        if not (bar[0] - 1.5 <= xmid <= bar[2] + 1.5 and 5 <= box[3] - box[1] <= 24):
            continue
        if above and center < mid and box[3] >= mid - 4:
            candidates.append(char)
        if not above and center > mid and box[1] <= mid + 4:
            candidates.append(char)
    if not candidates:
        return None
    # Keep one typographic line; a superscript/exponent in another line is not a numerator.
    groups = []
    for char in sorted(candidates, key=lambda c: (c["bbox"][1], c["bbox"][0])):
        center = (char["bbox"][1] + char["bbox"][3]) / 2
        for group in groups:
            if abs(group["center"] - center) <= 2.2:
                group["chars"].append(char)
                break
        else:
            groups.append({"center": center, "chars": [char]})
    if len(groups) != 1:
        return None
    chars = sorted(groups[0]["chars"], key=lambda c: c["bbox"][0])
    if not chars or any(c["bbox"][2] < bar[0] - 2 or c["bbox"][0] > bar[2] + 2 for c in chars):
        return None
    return chars


def _native_fractions(page: pymupdf.Page) -> list[dict[str, Any]]:
    chars = _native_chars(page)
    result = []
    for bar in _bars(page):
        above = _side_chars(chars, bar, above=True)
        below = _side_chars(chars, bar, above=False)
        if not above or not below:
            continue
        numerator = "".join(c["c"] for c in above)
        denominator = "".join(c["c"] for c in below)
        if not re.fullmatch(r"\d{1,4}", numerator) or not re.fullmatch(r"\d{1,4}", denominator):
            continue
        if not int(denominator):
            continue
        # Both glyph groups must straddle the bar rather than merely touch a page rule.
        if not (above[0]["bbox"][3] >= bar[1] - 3 and below[0]["bbox"][1] <= bar[1] + 3):
            continue
        result.append({
            "numerator": numerator,
            "denominator": denominator,
            "bar_bbox": _box(bar),
            "numerator_bbox": [min(c["bbox"][0] for c in above), min(c["bbox"][1] for c in above),
                              max(c["bbox"][2] for c in above), max(c["bbox"][3] for c in above)],
            "denominator_bbox": [min(c["bbox"][0] for c in below), min(c["bbox"][1] for c in below),
                                max(c["bbox"][2] for c in below), max(c["bbox"][3] for c in below)],
        })
    return result


def _evidence_families(versions: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    result = []
    seen = set()
    for entry in versions:
        if not isinstance(entry, Mapping):
            continue
        provenance = entry.get("provenance") or {}
        if provenance.get("kind") not in {"layout", "local_layout", "page_image"}:
            continue
        if not provenance.get("receipt") or not provenance.get("model") or provenance.get("independent") is False:
            continue
        family = (provenance.get("kind"), str(provenance.get("model")).casefold(), provenance.get("receipt"))
        if family in seen:
            continue
        seen.add(family)
        text = "\n".join(str(row) for row in entry.get("blocks") or [] if isinstance(row, str))
        if text.strip():
            result.append({"text": text, "provenance": dict(provenance), "family": family})
    return result


_FRACTION_CHARACTERS = str.maketrans("０１２３４５６７８９／＋－−", "0123456789/+--")
_SIMPLE_FRACTION = re.compile(
    r"(?:(?P<sign>[+-])\s*)?\\(?:d|t)?frac\s*\{\s*(?P<tex_num>[+-]?[0-9]{1,4})\s*\}"
    r"\s*\{\s*(?P<tex_den>[+-]?[0-9]{1,4})\s*\}"
    r"|(?<![0-9./^_+-])(?P<num>[+-]?[0-9]{1,4})\s*/\s*(?P<den>[+-]?[0-9]{1,4})(?![0-9./^_])"
)


def _context_words(value):
    value = re.sub(r"\\[A-Za-z]+", " ", _nfc(value))
    value = re.sub(r"\b(case|question|part)\s*\(\s*(\d+)\s*\)", r"\1\2", value, flags=re.I)
    return re.findall(r"[A-Za-z][A-Za-z0-9]*|[\u3400-\u9fff]+", value.casefold())


def _suffix_length(left, right):
    matched = 0
    for a, b in zip(reversed(left), reversed(right)):
        if a != b:
            break
        matched += 1
    return matched


def _native_fraction_context(lines, fraction):
    bar = fraction["bar_bbox"]
    y = (bar[1] + bar[3]) / 2
    prior = [
        row for row in lines
        if row["bbox"][0] < bar[0] - 12 and row["bbox"][2] <= bar[2] + 3
        and row["bbox"][1] <= y <= row["bbox"][3] + 1
        and len(_context_words(row["text"])) >= 3
    ]
    if not prior:
        return []
    line = max(prior, key=lambda row: row["bbox"][2])
    # Only look back up the same column. Native line order can interleave columns.
    lead = [
        row["text"] for row in lines
        if abs(row["bbox"][0] - line["bbox"][0]) <= 18
        and line["bbox"][1] - 38 <= row["bbox"][1] < line["bbox"][1]
    ]
    return _context_words(" ".join([*lead[-2:], line["text"]]))[-18:]


def _fraction_readings(text, context):
    grouped = []
    # The full numeric token is matched here. An unrelated equal fraction or a
    # different last denominator is never treated as support by value alone.
    normalized = text.translate(_FRACTION_CHARACTERS)
    normalized = re.sub(r"\\[,;! ]", " ", normalized)
    normalized = re.sub(r"(?<=[0-9])\s+(?=[0-9])", "", normalized)
    for match in _SIMPLE_FRACTION.finditer(normalized):
        letters = _context_words(normalized[max(0, match.start() - 240):match.start()])
        common = _suffix_length(context, letters)
        has_specific_context = any(word not in _STOP | {"answer", "is", "probability"} for word in letters[-common:]) if common else False
        if common >= 4 or (common >= 3 and has_specific_context):
            numerator = match["num"] or ((match["sign"] or "") + match["tex_num"])
            grouped.append((common, (numerator, match["den"] or match["tex_den"])))
    if not grouped:
        return set()
    best = max(score for score, _ in grouped)
    return {value for score, value in grouped if score == best}


def _fraction_page_body(native, record, page, blocks, versions):
    fractions = _native_fractions(native)
    if not fractions:
        return None
    families = _evidence_families(versions)
    if not families:
        return None
    repairs = []
    by_block = defaultdict(list)
    counts = Counter((fraction["numerator"], fraction["denominator"]) for fraction in fractions)
    native_lines = _native_lines(native)
    for fraction in fractions:
        numerator, denominator = fraction["numerator"], fraction["denominator"]
        target = (numerator, denominator)
        if counts[target] != 1:
            continue
        original_context = _native_fraction_context(native_lines, fraction)
        if not original_context:
            continue
        needle = re.compile(rf"(?<![0-9０-９]){re.escape(numerator)}[ \t]*\n[ \t]*{re.escape(denominator)}(?![0-9０-９])")
        candidates = [
            (block, match) for block in blocks for match in needle.finditer(str(block.get("text") or ""))
            if _suffix_length(original_context, _context_words(str(block.get("text") or "")[max(0, match.start() - 240):match.start()])) >= 3
        ]
        for block, match in candidates if len(candidates) == 1 else ():
            text = str(block.get("text") or "")
            context = text[max(0, match.start() - 150):min(len(text), match.end() + 28)]
            # Use the common native/parser lead-in so equally plausible values
            # in two independent outputs surface as conflicts.
            lead = _context_words(text[max(0, match.start() - 240):match.start()])
            shared = _suffix_length(original_context, lead)
            words = original_context[-shared:]
            supporting = []
            conflicting = False
            for family in families:
                values = _fraction_readings(family["text"], words)
                if values - {target}:
                    conflicting = True
                    break
                if target in values:
                    supporting.append(family)
            if conflicting or not supporting:
                continue
            old_text = text[match.start():match.end()]
            new_text = f"{numerator}/{denominator}"
            repair = {
                "kind": "fraction",
                "old": old_text,
                "new": new_text,
                "old_sha256": hashlib.sha256(old_text.encode()).hexdigest(),
                "new_sha256": hashlib.sha256(new_text.encode()).hexdigest(),
                "source_block_id": str(block.get("id") or ""),
                "source_block_sha256": hashlib.sha256(text.encode()).hexdigest(),
                "normalization": FRACTION_REVISION,
                "start": match.start(),
                "end": match.end(),
                "numerator": numerator,
                "denominator": denominator,
                "bar_bbox": fraction["bar_bbox"],
                "numerator_bbox": fraction["numerator_bbox"],
                "denominator_bbox": fraction["denominator_bbox"],
                "bar_bbox_normalized": _norm_box(fraction["bar_bbox"], native),
                "context": context,
                "evidence": [
                    {"kind": row["provenance"].get("kind"), "model": row["provenance"].get("model"),
                     "receipt": row["provenance"].get("receipt"), "independent": True}
                    for row in supporting
                ],
            }
            repairs.append(repair)
            by_block[block.get("id")].append((block, match.start(), match.end(), f"{numerator}/{denominator}"))
            break
    if not repairs:
        return None
    chosen = []
    for block in blocks:
        edits = by_block.get(block.get("id"), [])
        if not edits:
            chosen.append(dict(block))
            continue
        text = str(block.get("text") or "")
        for _, start, end, replacement in sorted(edits, key=lambda row: row[1], reverse=True):
            text = text[:start] + replacement + text[end:]
        chosen.append(_selected_block(block, text, page, "local_fraction_repair", repairs))
    return {
        "page": page,
        "mode": "local_fraction_repair",
        "reason": "local_fraction_repair",
        "blocks": chosen,
        "omitted": [{"code": "local_fraction_repair", "source_block_ids": list(by_block)}],
        "candidate": [],
        "repairs": repairs,
        "revision": "sel_" + _digest([FRACTION_REVISION, record.get("sha256"), page, repairs, [b["text"] for b in chosen]])[:24],
    }


def _selected_block(block: Mapping[str, Any], text: str, page: int, reason: str, repairs: Sequence[Mapping[str, Any]]) -> dict:
    return {
        "id": "sel_" + _digest([FRACTION_REVISION, page, block.get("id"), text, [r.get("old") for r in repairs]])[:24],
        "text": text,
        "source_block_id": str(block.get("id") or ""),
        "source_range": None,
        "page": page,
        "slide": None,
        "section": block.get("section"),
        "parser_position": block.get("parser_position"),
        "char_range": None,
        "quality_status": "needs_review",
        "quality_reason": reason,
        "mapping": "quality_region",
    }


def _figure_region(native: pymupdf.Page, number: str) -> dict[str, Any] | None:
    lines = _native_lines(native)
    def is_caption(line):
        text = _flat(line["text"])
        if not re.match(rf"^\s*(?:图|圖|fig(?:ure)?\.?\s*){re.escape(number)}(?![0-9])", text, re.I):
            return False
        return not re.search(r"(?:给出|顯示|显示|表明|示出|可见|shows?|displays?|presents?|illustrates?|describes?)", text, re.I)

    captions = [line for line in lines if is_caption(line)]
    if len(captions) != 1:
        return None
    caption = captions[0]
    left, top, right, _ = caption["bbox"]
    above = [
        box for box in _large_regions(native)
        if 0 <= top - box[3] + 4 <= 85 and min(right, box[2]) > max(left, box[0])
    ]
    if not above:
        return None
    y1 = max(box[3] for box in above)
    near = [box for box in above if box[3] >= y1 - 30]
    region = [min(box[0] for box in near), min(box[1] for box in near),
              max(box[2] for box in near), max(box[3] for box in near)]
    panels = sorted(near, key=lambda box: box[0])
    return {
        "number": str(number),
        "caption": caption["text"],
        "caption_bbox": caption["bbox"],
        "caption_bbox_normalized": _norm_box(caption["bbox"], native),
        "region_bbox": region,
        "region_bbox_normalized": _norm_box(region, native),
        "panel_bboxes": panels if len(panels) > 1 else [],
    }


def _large_regions(page: pymupdf.Page) -> list[list[float]]:
    result = []
    for info in page.get_image_info():
        box = _box(info.get("bbox"))
        if box and (box[2] - box[0]) * (box[3] - box[1]) >= 1500:
            result.append(box)
    for drawing in page.get_drawings():
        box = drawing.get("rect")
        if box is not None and box.width >= 45 and box.height >= 30 and box.get_area() >= 1500:
            result.append([float(box.x0), float(box.y0), float(box.x1), float(box.y1)])
    # Keep only top-level regions.  A chart is often drawn as nested boxes;
    # those are one panel, while two side-by-side plots remain two panels.
    unique = []
    for box in sorted(result, key=lambda b: (b[0], b[1], b[2], b[3])):
        if any(abs(box[0] - old[0]) < 1 and abs(box[1] - old[1]) < 1
               and abs(box[2] - old[2]) < 1 and abs(box[3] - old[3]) < 1 for old in unique):
            continue
        unique.append(box)
    def area(b):
        return max(0.0, b[2] - b[0]) * max(0.0, b[3] - b[1])
    def contained(box, outer):
        inter = max(0.0, min(box[2], outer[2]) - max(box[0], outer[0])) * max(0.0, min(box[3], outer[3]) - max(box[1], outer[1]))
        return area(box) > 0 and inter / area(box) >= 0.90
    return [box for box in unique if not any(other is not box and contained(box, other) for other in unique)]


def _normalize_unit_spacing(text: str) -> str:
    # The source font inserts a thin gap after the slash; the semantic unit is
    # kJ/mol.  Normalize only this unit spelling on the exact relation line.
    return re.sub(r"(?i)(?:k|ｋ)\s*(?:j|ｊ)\s*/\s*(?:m|ｍ)[oOｏＯ](?:l|ｌ)", "kJ/mol", text)


def _unit_in(text: str) -> str:
    match = re.search(_UNIT, _nfc(text), re.I)
    return match.group(0) if match else ""


def _quantity_matches(text: str):
    pattern = re.compile(rf"(?<![0-9./^+-])({_NUMBER})\s*({_UNIT})(?![a-zA-Z0-9/^])", re.I)
    for match in pattern.finditer(text):
        # A suffix of an invalid spaced number is not an independent value.
        if not re.search(r"[0-9]\s+$", text[max(0, match.start() - 12):match.start()]):
            yield match


def _numbers_with_units(text: str) -> list[dict[str, str]]:
    return [{"value": match[1], "unit": match[2]} for match in _quantity_matches(_nfc(text))]


def _value_assignments(text: str) -> list[dict[str, str]]:
    normalized = _nfc(text)
    matches = list(_quantity_matches(normalized))
    result = []
    for index, match in enumerate(matches):
        before = normalized[matches[index - 1].end() if index else 0: match.start()]
        result.append({
            "value": match[1],
            "unit": match[2],
            "context": re.sub(r"\s+", " ", before).strip(" ,，.。;；:："),
        })
    return result


def _line_relations(text: str, native_line: Mapping[str, Any] | None) -> list[dict[str, Any]]:
    """Identify only semantic relation lines, not every decimal in a page."""
    normalized = _flat(text)
    if not native_line:
        return []
    if _PANEL.search(normalized) and _unit_in(normalized):
        panels = list(_PANEL.finditer(normalized))
        relations = []
        for index, panel in enumerate(panels):
            end = panels[index + 1].start() if index + 1 < len(panels) else len(normalized)
            segment = normalized[panel.end():end]
            values = _numbers_with_units(segment)
            if values:
                relations.append({
                    "role": "figure_panel",
                    "panel": _nfc(panel.group(1) or panel.group(2)).lower(),
                    "values": values,
                    "context": segment.strip(" ;；,，.。"),
                })
        if relations:
            return relations
    figure = _FIGURE.search(normalized)
    if figure and _unit_in(normalized):
        return [{
            "role": "figure_body",
            "figure": figure.group(1),
            "values": _numbers_with_units(normalized),
            "context": normalized,
        }]
    if "kj/mol" in normalized.casefold().replace(" ", ""):
        return [{
            "role": "material_property",
            "values": _numbers_with_units(normalized),
            "context": normalized,
        }]
    return []


def _quantity_text(text):
    text = _nfc(text)
    text = re.sub(r"\^\s*(?:\{\s*)?\\circ\s*\}?", "°", text)
    text = re.sub(r"\\(?:mathsf|mathrm|text)\s*\{([^{}]*)\}", r"\1", text)
    text = re.sub(r"\^\s*\{\s*([−-]\s*1)\s*\}", r"\1", text)
    text = re.sub(r"\\[,;! ]|[$~]", " ", text)
    text = text.replace(r"\%", "%").replace("−", "-")
    text = re.sub(r"(?<=\d)\s*\.\s*(?=\d)", ".", text)
    text = re.sub(rf"[0-9]+\s*[�{PUA}]\s*[0-9]+", "[UNREADABLE]", text)
    return re.sub(rf"(?<![\d.])([1-9]\d{{0,2}}(?: +\d{{3}})+)(?=\s*{_UNIT})",
                  lambda match: match[1].replace(" ", ""), text, flags=re.I)


def _quantity_signature(values):
    return [(value["value"], _compact(value["unit"]).lower().replace("−", "-")) for value in values]


def _property_roles(text):
    # Restrict the owner to the same local clause, taking words from the
    # retained source rather than inferring a scientific relationship.
    text = re.sub(r"\\[A-Za-z]+", "", _quantity_text(text))
    return "".join(re.findall(r"[A-Za-z\u3400-\u9fff]", text)).casefold()


def _receipt_relations(text, relation):
    text = _quantity_text(text)
    role = relation["role"]
    if role == "figure_panel":
        figures = list(_FIGURE.finditer(text))
        for index, marker in enumerate(figures):
            if marker[1] != relation["figure"]:
                continue
            end = figures[index + 1].start() if index + 1 < len(figures) else len(text)
            local = text[marker.end():min(end, marker.end() + 240)]
            panels = list(_PANEL.finditer(local))
            for i, panel in enumerate(panels):
                if _nfc(panel.group(1) or panel.group(2)).lower() != relation["panel"]:
                    continue
                boundary = panels[i + 1].start() if i + 1 < len(panels) else panel.end() + 96
                segment = re.split(r"[;；ꎻ。]|\n", local[panel.end():boundary], maxsplit=1)[0]
                values = _numbers_with_units(segment)
                if len(values) == len(relation["values"]):
                    yield _quantity_signature(values)
    elif role == "figure_body":
        expected = _compact(relation["context"])
        head = re.split(r"(?=[+-]?\d+(?:\.\d+)?\s*(?:°[a-zA-Z]|%))", expected, maxsplit=1)[0]
        if len(head) <= 3:
            return
        lead_in = r"\s*".join(re.escape(char) for char in head)
        for match in re.finditer(lead_in, text, flags=re.I):
            local = match.string[match.end():match.end() + 160]
            clause = re.split(r"[。;；ꎻ\n]|\.(?!\d)", local, maxsplit=1)[0]
            values = _numbers_with_units(clause)
            if len(values) >= len(relation["values"]):
                yield _quantity_signature(values[:len(relation["values"])])
    else:
        expected = [(_property_roles(item["context"])[-16:], item) for item in relation["assignments"]]
        found = defaultdict(set)
        for item in _value_assignments(text):
            context = _property_roles(item["context"])
            for index, (owner, _) in enumerate(expected):
                if len(owner) >= 6 and context.endswith(owner):
                    found[index].update(_quantity_signature([item]))
        if len(found) == len(expected):
            yield from (list(items) for items in product(*(sorted(found[index]) for index in range(len(expected)))))


def _native_decimal_boxes(native, line, trace):
    """Return actual low, small ink marks in the digit gaps of a source line."""
    if line["baseline"] is None or native.rotation:
        return []
    boxes = []
    x0, _, x1, _ = line["bbox"]
    for span in trace:
        size = span["size"]
        if not 2 <= size <= 28:
            continue
        for code, _, (x, y), glyph in span["chars"]:
            if code != ord(PUA) or x < x0 - 0.2 or x > x1 or abs(y - line["baseline"]) > 0.8:
                continue
            clip = pymupdf.Rect(glyph[0] + 0.05 * size, y - 0.55 * size,
                                glyph[2] - 0.03 * size, y + 0.10 * size)
            pix = native.get_pixmap(matrix=pymupdf.Matrix(5, 5), clip=clip, colorspace=pymupdf.csGRAY)
            ink = [(i % pix.width, i // pix.width) for i, gray in enumerate(pix.samples) if gray < 100]
            if not ink:
                continue
            left, right = min(pt[0] for pt in ink), max(pt[0] for pt in ink)
            top, bottom = min(pt[1] for pt in ink), max(pt[1] for pt in ink)
            unit = size * 5
            if (0.06 <= (right - left + 1) / unit <= 0.20
                    and 0.06 <= (bottom - top + 1) / unit <= 0.20
                    and -0.20 <= (pix.y + top - 5 * y) / unit <= -0.04):
                boxes.append([(pix.x + left) / 5, (pix.y + top) / 5,
                              (pix.x + right + 1) / 5, (pix.y + bottom + 1) / 5])
    expected_count = len(list(_DECIMAL_PUA.finditer(line["text"])))
    return sorted(boxes) if expected_count == len(boxes) else []


def _native_panel_owner(lines, line):
    target_y = line["bbox"][1]
    other = [
        match[1]
        for item in lines
        if 0 < target_y - item["bbox"][1] <= 38
        and min(item["bbox"][2], line["bbox"][2]) > max(item["bbox"][0], line["bbox"][0])
        and (match := _FIGURE.match(_flat(item["text"]).replace(PUA, ".")))
    ]
    return other[0] if len(set(other)) == 1 else None


def _source_relation_edits(native, record, page, blocks, versions):
    native_lines = _native_lines(native)
    families = _evidence_families(versions)
    if not families:
        return {}, [], []
    trace = native.get_texttrace()
    by_line = defaultdict(list)
    for line in native_lines:
        by_line[_flat(line["text"])].append(line)
    by_block = defaultdict(list)
    repairs = []
    relations = []
    for block in blocks:
        text = str(block.get("text") or "")
        parser_lines = list(re.finditer(r"[^\r\n]+", text))
        matches = Counter(_flat(match[0]) for match in parser_lines)
        for index, match in enumerate(parser_lines):
            line = match[0]
            if not _DECIMAL_PUA.search(line):
                continue
            key = _flat(line)
            if matches[key] != 1 or len(by_line[key]) != 1:
                continue
            native_line = by_line[key][0]
            boxes = _native_decimal_boxes(native, native_line, trace)
            if not boxes:
                continue
            corrected = _DECIMAL_PUA.sub(".", line)
            relation_rows = _line_relations(_normalize_unit_spacing(corrected), native_line)
            if not relation_rows:
                continue
            role = relation_rows[0]["role"]
            continuation = []
            if role == "figure_panel":
                owner = _native_panel_owner(native_lines, native_line)
                if not owner or not (region := _figure_region(native, owner)):
                    continue
                for relation in relation_rows:
                    relation.update(figure=owner, figure_region=region)
            elif role == "figure_body":
                if not (region := _figure_region(native, relation_rows[0]["figure"])):
                    continue
                relation_rows[0]["figure_region"] = region
            else:
                # Wrapped prose may keep a unit on the next physical line.
                # Join only adjacent same-column native/parser lines.
                column = native_line["bbox"][0]
                y = native_line["baseline"]
                lead = ""
                if index > 0:
                    previous = by_line[_flat(parser_lines[index - 1][0])]
                    if (len(previous) == 1 and abs(previous[0]["bbox"][0] - column) < 8
                            and previous[0]["baseline"] is not None and 0 < y - previous[0]["baseline"] < 24):
                        lead = previous[0]["text"] + " "
                for adjacent in parser_lines[index + 1:index + 3]:
                    nearby = by_line[_flat(adjacent[0])]
                    if (len(nearby) != 1 or abs(nearby[0]["bbox"][0] - column) >= 8
                            or nearby[0]["baseline"] is None or not 0 < nearby[0]["baseline"] - y < 25):
                        break
                    continuation.append(adjacent)
                    y = nearby[0]["baseline"]
                combined = lead + " ".join([corrected, *(adjacent[0] for adjacent in continuation)])
                relation_rows[0].update(context=combined, values=_numbers_with_units(combined),
                                        assignments=_value_assignments(combined))
            # Each segment must be supported by an independent receipt at its
            # own owner, role and full signed quantity/unit. Native and receipt
            # mismatches from a different reading are retained, never voted on.
            accepted = []
            for relation in relation_rows:
                expected = _quantity_signature(relation["values"])
                if not expected:
                    continue
                supporting, conflicts = [], []
                unresolved = False
                for family in families:
                    matches_receipt = list(_receipt_relations(family["text"], relation))
                    evidence = {key: family["provenance"].get(key) for key in ("kind", "model", "receipt")}
                    if expected in matches_receipt:
                        supporting.append(evidence)
                    for found in matches_receipt:
                        if found == expected:
                            continue
                        # An explicit original unit disambiguates an OCR-only
                        # unit substitution once an independent read agrees.
                        unit_only = len(found) == len(expected) and all(
                            read[0] == wanted[0] and (read[1] == wanted[1] or
                            (read[1] == "%" and wanted[1] == "°c" and "°C" in _nfc(native_line["text"])))
                            for read, wanted in zip(found, expected)
                        )
                        unresolved |= not unit_only
                        conflicts.append(dict(evidence, values=found, code="native_unit_disambiguated" if unit_only else "quantity_conflict"))
                if supporting and not unresolved:
                    accepted.append(dict(
                        relation, page=page, source_sha256=record.get("sha256"), source_block_id=block.get("id"),
                        normalization=RELATION_REVISION, evidence=supporting, conflicts=conflicts,
                        source_line_bbox=native_line["bbox"],
                        source_line_bbox_normalized=_norm_box(native_line["bbox"], native),
                    ))
            if not accepted:
                continue
            verified_ranges = []
            if role == "figure_panel":
                markers = list(_PANEL.finditer(line))
                for i, panel in enumerate(markers):
                    label = _nfc(panel.group(1) or panel.group(2)).lower()
                    for row in accepted:
                        if row["panel"] == label:
                            stop = markers[i + 1].start() if i + 1 < len(markers) else len(line)
                            verified_ranges.append((panel.end(), stop, row))
            else:
                verified_ranges = [(0, len(line), accepted[0])]
            for decimal, rect in zip(_DECIMAL_PUA.finditer(line), boxes):
                affected = []
                for begin, end, relation in verified_ranges:
                    if not begin <= decimal.start() < end:
                        continue
                    lead = re.search(r"[+−-]?[0-9０-９]+$", line[begin:decimal.start()])
                    if lead is None:
                        continue
                    quantity = next(_quantity_matches(_nfc(corrected[begin + lead.start():end])), None)
                    if quantity and quantity.start() == 0:
                        value = {"value": quantity[1], "unit": quantity[2]}
                        if _quantity_signature([value])[0] in _quantity_signature(relation["values"]):
                            affected.append(relation)
                if len(affected) != 1:
                    continue
                start = match.start() + decimal.start()
                by_block[block["id"]].append((start, start + len(decimal[0]), "."))
                repairs.append(_relation_repair(block, start, decimal[0], ".", "decimal", rect, native, affected))
            if role == "material_property":
                for current in [match, *continuation]:
                    for unit in re.finditer(r"(?i)(?:k|ｋ)\s*(?:j|ｊ)\s*/\s*(?:m|ｍ)[oOｏＯ](?:l|ｌ)", current[0]):
                        if unit[0] == "kJ/mol":
                            continue
                        start = current.start() + unit.start()
                        by_block[block["id"]].append((start, start + len(unit[0]), "kJ/mol"))
                        rect = by_line[_flat(current[0])][0]["bbox"]
                        repairs.append(_relation_repair(block, start, unit[0], "kJ/mol", "unit_spacing", rect, native, accepted))
            relations.extend(accepted)
    return by_block, repairs, relations


def _relation_repair(block, start, old, new, kind, bbox, native, relations):
    return {
        "kind": kind, "old": old, "new": new, "start": start, "end": start + len(old),
        "old_sha256": hashlib.sha256(old.encode()).hexdigest(),
        "new_sha256": hashlib.sha256(new.encode()).hexdigest(),
        "source_block_id": block["id"],
        "source_block_sha256": hashlib.sha256(block["text"].encode()).hexdigest(),
        "normalization": RELATION_REVISION,
        "source_bbox": bbox, "source_bbox_normalized": _norm_box(bbox, native),
        "evidence": list({item["receipt"]: item for row in relations for item in row["evidence"]}.values()),
    }


def _relation_page_body(native, record, page, blocks, versions):
    by_block, repairs, relations = _source_relation_edits(native, record, page, blocks, versions)
    if not repairs:
        return None
    chosen = []
    for block in blocks:
        changes = by_block.get(block.get("id"))
        if not changes:
            chosen.append(dict(block))
            continue
        text = block["text"]
        for start, end, corrected in sorted(set(changes), reverse=True):
            text = text[:start] + corrected + text[end:]
        chosen.append(_selected_block(block, text, page, "local_figure_relation", repairs))
    return {
        "page": page,
        "mode": "local_figure_relation",
        "reason": "local_figure_relation",
        "blocks": chosen,
        "omitted": [{"code": "local_figure_relation", "source_block_ids": list(by_block)}],
        "candidate": [],
        "relations": relations,
        "repairs": repairs,
        "revision": "sel_" + _digest([RELATION_REVISION, record.get("sha256"), page, repairs, relations, [b["text"] for b in chosen]])[:24],
    }


def select(subject_id: str, record: Mapping[str, Any], projection: Mapping[str, Any]) -> dict[int, dict]:
    """Return local page drafts; all-or-nothing per physical page."""
    if Path(str(record.get("filename") or "")).suffix.lower() != ".pdf":
        return {}
    if projection.get("status") != "available":
        return {}
    from deeptutor.subjects import material_page_evidence

    blocks = defaultdict(list)
    for row in projection.get("blocks") or []:
        if (isinstance(row, Mapping) and type(row.get("page")) is int and row["page"] >= 1
                and isinstance(row.get("id"), str) and isinstance(row.get("text"), str)):
            blocks[row["page"]].append(row)
    candidates = {}
    for page, rows in blocks.items():
        text = "\n".join(str(row.get("text") or "") for row in rows)
        fractionish = bool(_FRACTION_MALFORMED.search(text))
        relationish = bool(_DECIMAL_PUA.search(text))
        if fractionish or relationish:
            candidates[page] = rows
    if not candidates:
        return {}
    targets = {}
    for page, rows in candidates.items():
        try:
            versions = material_page_evidence.versions(subject_id, record, page)
        except (OSError, RuntimeError, ValueError):
            continue
        # Preview can scan a long chapter. Verify/read the source only for
        # pages with archived evidence, then share the verified PDF handle.
        if versions:
            targets[page] = (rows, versions)
    if not targets or (source := _source_path(subject_id, record)) is None:
        return {}
    result = {}
    try:
        with pymupdf.open(source) as pdf:
            for page, (rows, versions) in targets.items():
                if page > len(pdf):
                    continue
                native = pdf.load_page(page - 1)
                if native.rotation:
                    continue
                text = "\n".join(str(row.get("text") or "") for row in rows)
                choice = _fraction_page_body(native, record, page, rows, versions) if _FRACTION_MALFORMED.search(text) else None
                if choice is None and _DECIMAL_PUA.search(text):
                    choice = _relation_page_body(native, record, page, rows, versions)
                if choice:
                    result[page] = choice
    except (OSError, RuntimeError, ValueError):
        return {}
    return result


__all__ = ["select", "FRACTION_REVISION", "RELATION_REVISION"]
