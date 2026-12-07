"""Source-bound selection for locally recoverable warnings in ordinary PDFs."""
from __future__ import annotations

from collections import Counter, defaultdict
import hashlib
import json
from pathlib import Path
import re
from typing import Any, Mapping
import unicodedata

import pymupdf

POLICY_REVISION = "pdf-block-selection-v2"
_SELECTABLE = {"unprocessed_visual", "replacement_characters_minor"}
_LIGATURES = str.maketrans({"ﬀ": "ff", "ﬁ": "fi", "ﬂ": "fl", "ﬃ": "ffi", "ﬄ": "ffl"})
_EMPHASIS = re.compile(r"(?<!\*)\*\*([^*\n]+)\*\*(?!\*)|(?<!_)__([^_\n]+)__(?!_)")
_SIMPLE_INLINE_MATH = re.compile(r"(?<!\$)\$([A-Za-z]{1,3})\$(?!\$)")


def _digest(value: Any) -> str:
    return hashlib.sha256(
        json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()


def _words(text: str) -> str:
    return " ".join(unicodedata.normalize("NFC", text).translate(_LIGATURES).split())


def _candidate_words(text: str) -> str:
    # Presentation wrappers only. Keep word boundaries, signs, case, digits and
    # all other mathematical notation significant. The selected bytes come from the parser.
    plain = _EMPHASIS.sub(lambda match: match[1] or match[2], text)
    return _words(_SIMPLE_INLINE_MATH.sub(r"\1", plain))


def _has_text_defect(text: str) -> bool:
    return any(
        char == "\ufffd" or (unicodedata.category(char) in {"Co", "Cs", "Cc"} and char not in "\t\n\r")
        for char in text
    )


def _text_spans(text: str) -> tuple[str, dict[int, int], dict[int, int]]:
    parts = []
    starts, ends = {}, {}
    cursor = 0
    for word in re.finditer(r"\S+", text):
        token = _words(word[0])
        starts[cursor] = word.start()
        cursor += len(token)
        ends[cursor] = word.end()
        cursor += 1
        parts.append(token)
    return " ".join(parts), starts, ends


def _unique_match(blocks, phrase):
    matches = []
    for row, (normalized, starts, ends) in blocks:
        for match in re.finditer(r"(?<!\S)" + re.escape(phrase) + r"(?!\S)", normalized):
            if match.start() in starts and match.end() in ends:
                matches.append((row, starts[match.start()], ends[match.end()]))
                if len(matches) > 1:
                    return None
    return matches[0] if matches else None


def _native_groups(page: pymupdf.Page) -> list[str]:
    """Use the visible native text only, keeping graphics out of prose anchors."""
    graphics = [pymupdf.Rect(item["bbox"]) for item in page.get_image_info()]
    for drawing in page.get_drawings():
        box = drawing["rect"]
        # A graphic region needs area. Fraction bars and table rules are lines,
        # and a page background alone does not mark the entire document as a figure.
        if box.width > 8 and box.height > 8 and box.get_area() < page.rect.get_area() * .8:
            graphics.append(box)
    groups = []
    for block in page.get_text("dict", flags=pymupdf.TEXTFLAGS_TEXT)["blocks"]:
        kept = []
        for line in block.get("lines") or []:
            bbox = pymupdf.Rect(line["bbox"])
            spans = line.get("spans") or []
            if any(
                span.get("alpha", 255) == 0
                or (span.get("char_flags", 24) & 24) == 0
                for span in spans
            ) or any(
                (bbox & graphic).get_area() > .1 * bbox.get_area() for graphic in graphics
            ):
                if kept:
                    groups.append(_words(" ".join(kept)))
                kept = []
                groups.append("\ufffd")
                continue
            kept.append("".join(span["text"] for span in spans))
        if kept:
            groups.append(_words(" ".join(kept)))
    return [text if not _has_text_defect(text) else "\ufffd" for text in groups if text]


def _supports(versions):
    supported = defaultdict(set)
    for entry in versions:
        provenance = entry.get("provenance") or {}
        kind, receipt, model = (provenance.get(key) for key in ("kind", "receipt", "model"))
        if (kind not in {"layout", "local_layout", "page_image"} or not receipt or not model
                or provenance.get("independent") is False):
            continue
        for block in entry.get("blocks") or []:
            if isinstance(block, str) and not _has_text_defect(block):
                phrase = _candidate_words(block)
                if len(phrase) >= 8:
                    supported[phrase].add((kind, str(model).casefold(), receipt))
    return supported


def _independent(families):
    return any(
        kind != other_kind and model != other_model and receipt != other_receipt
        for kind, model, receipt in families
        for other_kind, other_model, other_receipt in families
    )


def _selected_block(row, start: int, end: int, page: int, reason: str) -> dict:
    source_id = row["id"]
    text = row["text"][start:end]
    return {
        "id": "sel_" + _digest([POLICY_REVISION, page, source_id, start, end, text, reason])[:24],
        "text": text,
        "source_block_id": source_id,
        "source_range": {"start": start, "end": end, "unit": "codepoint"},
        "page": page,
        "slide": None,
        "section": row.get("section"),
        "parser_position": row.get("parser_position"),
        "char_range": None,
        "quality_status": "needs_review",
        "quality_reason": reason,
        "mapping": "quality_region",
    }


def _select_page(page, reason, blocks, native_groups, versions):
    # Match within each parser block. Joining the entire page can give a
    # repeated or cross-column fragment the wrong anchor.
    sources = [(row, _text_spans(row["text"])) for row in blocks]
    support = _supports(versions)
    if reason == "replacement_characters_minor":
        native_counts = Counter(native_groups)
        phrases = [phrase for phrase, families in support.items()
                   if native_counts[phrase] == 1 and _independent(families)]
        mode = "corroborated_paragraphs"
    else:
        # A native paragraph supplies real placement. An existing text
        # observation must also agree, rather than merely exist on this page.
        native = " ".join(native_groups)
        phrases = [phrase for phrase in support
                   if len(re.findall(r"(?<!\S)" + re.escape(phrase) + r"(?!\S)", native)) == 1]
        mode = "native_prose"
    matches = []
    for phrase in phrases:
        match = _unique_match(sources, phrase)
        if match is None:
            continue
        row, start, end = match
        if not _has_text_defect(row["text"][start:end]):
            matches.append((row, start, end))
    ordinal = {row["id"]: i for i, row in enumerate(blocks)}
    selected = defaultdict(list)
    for row, start, end in sorted(matches, key=lambda entry: (
            ordinal[entry[0]["id"]], entry[1], -(entry[2] - entry[1]))):
        kept = selected[row["id"]]
        if not kept or start >= kept[-1]["source_range"]["end"]:
            kept.append(_selected_block(row, start, end, page, reason))
    chosen = [block for row in blocks for block in selected.get(row["id"], [])]
    if not chosen:
        return None
    return {
        "page": page,
        "mode": mode,
        "reason": reason,
        "blocks": chosen,
        "omitted": [{"code": reason, "source_block_ids": [row["id"] for row in blocks]}],
        "candidate": [],
        "revision": "sel_" + _digest([POLICY_REVISION, page, mode, reason, chosen])[:24],
    }


def _selection_reason(quality):
    reason = quality.get("reason")
    unit = quality.get("unit_quality") or {}
    if (not isinstance(reason, str) or reason not in _SELECTABLE
            or quality.get("status") not in {"warning", "needs_review"}
            or (unit.get("risk") or "warning") != "warning"
            or unit.get("review_state") == "excluded"
            or (unit.get("validity") or "current") != "current"):
        return None
    reasons = set(quality.get("reasons") or ())
    reasons.update(item.get("code") for item in unit.get("issues") or [] if isinstance(item, Mapping))
    return reason if reasons <= {reason} else None


def select(subject_id: str, record: Mapping[str, Any], projection: Mapping[str, Any]) -> dict[int, dict]:
    """Return warning-page selections plus narrow source-bound local repairs."""
    result = _select_warning_pages(subject_id, record, projection)
    try:
        from deeptutor.subjects import document_local_reading

        local = document_local_reading.select(subject_id, record, projection)
    except (OSError, RuntimeError, ValueError):
        local = {}
    for page, item in local.items():
        # Page-level warning selection is the broader contract and wins if a
        # future page ever has both kinds of evidence.
        result.setdefault(page, item)
    return result


def _select_warning_pages(subject_id: str, record: Mapping[str, Any], projection: Mapping[str, Any]) -> dict[int, dict]:
    """Return selected PDF prose with exact source ranges; leave other blocks under existing policy."""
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
    targets = {}
    for quality in projection.get("quality_pages") or []:
        if not isinstance(quality, Mapping):
            continue
        page = quality.get("page")
        reason = _selection_reason(quality)
        if type(page) is not int or page not in blocks or not reason or page in targets:
            continue
        versions = material_page_evidence.versions(subject_id, record, page)
        if versions:
            targets[page] = (reason, versions)
    if not targets:
        return {}

    result = {}
    try:
        source = material_page_evidence.verify_source(subject_id, record)
        with pymupdf.open(source) as pdf:
            for page, (reason, versions) in targets.items():
                if page <= len(pdf):
                    choice = _select_page(page, reason, blocks[page], _native_groups(pdf[page - 1]), versions)
                    if choice:
                        result[page] = choice
    except (OSError, RuntimeError, ValueError):
        return {}
    return result


def is_selected_prose(block: Mapping[str, Any]) -> bool:
    """Server-selected text retains a page warning and a verified source range."""
    span = block.get("source_range")
    return (
        block.get("mapping") == "quality_region"
        and block.get("quality_reason") in _SELECTABLE
        and isinstance(block.get("source_block_id"), str)
        and isinstance(span, Mapping)
        and span.get("unit") == "codepoint"
    )
