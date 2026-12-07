"""Project independently corroborated printed question stems for review."""
from __future__ import annotations

import hashlib
import json
import re
import unicodedata
from pathlib import Path
from typing import Any, Mapping, Sequence

VERSION = "exam-print-draft-v2"
_LABEL = re.compile(r"^\s*([0-9]+)[.)]\s+")
_TOKEN = re.compile(r"\\[A-Za-z]+|[^\W\d_]+|\d+|[^\s]", re.UNICODE)
_WRAPPERS = re.compile(r"\\(?:left|right)(?![A-Za-z])|\\[()[\],;!]|\\(?:quad|qquad)(?![A-Za-z])")
_FRACTIONS = re.compile(r"\\[dt]frac(?![A-Za-z])")


def _digest(value: Any) -> str:
    return hashlib.sha256(
        json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()


def _tokens(value: str) -> tuple[str, ...]:
    """Ignore layout syntax while preserving operator, order and identifier case."""
    text = unicodedata.normalize("NFC", value).replace("\u2212", "-").replace("$", "")
    text = _WRAPPERS.sub("", text)
    text = _FRACTIONS.sub(r"\\frac", text)
    return tuple(_TOKEN.findall(text))


def _layout_blocks(versions: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    from .exam_rows import _box

    result = []
    seen = set()
    for entry in versions:
        provenance = entry.get("provenance") or {}
        if provenance.get("kind") != "local_layout" or not provenance.get("receipt"):
            continue
        texts = entry.get("blocks") or []
        for geometry in entry.get("geometry") or []:
            if not isinstance(geometry, Mapping):
                continue
            text = geometry.get("text")
            box = _box(geometry.get("bbox"))
            label = str(geometry.get("label") or "").strip().lower()
            if (not isinstance(text, str) or not text.strip() or not box
                    or label not in {"text", "paragraph", "list"} or "[UNREADABLE]" in text.upper()):
                continue
            index = geometry.get("block_index")
            if index is None:
                # Legacy geometry had no position key. Reject ambiguous repeated text.
                matches = [i for i, raw in enumerate(texts) if raw == text]
                if len(matches) != 1:
                    continue
                index = matches[0]
            if type(index) is not int or not 0 <= index < len(texts) or texts[index] != text:
                continue
            identity = (_tokens(text), tuple(box))
            if identity in seen:
                continue
            seen.add(identity)
            result.append({"text": text.strip(), "index": index, "bbox": box,
                           "label": label, "provenance": dict(provenance)})
    return result


def _overlap(row_box, block_box) -> float:
    from .exam_rows import _box

    row_box = _box(row_box)
    if row_box is None:
        return 0.0
    x0, y0 = max(row_box[0], block_box[0]), max(row_box[1], block_box[1])
    x1, y1 = min(row_box[2], block_box[2]), min(row_box[3], block_box[3])
    if x1 <= x0 or y1 <= y0:
        return 0.0
    return ((x1 - x0) * (y1 - y0)
            / ((row_box[2] - row_box[0]) * (row_box[3] - row_box[1])))


def _same_crop(prior, row):
    previous = {ref.get("receipt_sha256") for ref in prior.get("evidence", [])}
    current = {ref.get("receipt_sha256") for ref in row.get("evidence", [])}
    return bool(previous & current) and prior.get("context_bbox") == row.get("context_bbox")


def _same_column(prior, row):
    """Do not chain an unlabelled continuation across a column/region boundary."""
    left, right = prior.get("bbox"), row.get("bbox")
    if not isinstance(left, (list, tuple)) or not isinstance(right, (list, tuple)):
        return True
    if len(left) != 4 or len(right) != 4:
        return True
    left_center = (left[0] + left[2]) / 2
    right_center = (right[0] + right[2]) / 2
    if abs(left_center - right_center) <= 0.25:
        return True
    # A wide printed line that overlaps vertically may legitimately span the
    # page; otherwise different columns are separate questions.
    vertical = min(left[3], right[3]) - max(left[1], right[1])
    horizontal = min(left[2], right[2]) - max(left[0], right[0])
    return vertical > 0 and horizontal > 0.05


def _group_rows(rows: Sequence[Mapping[str, Any]]) -> tuple[list[dict[str, Any]], list[dict]]:
    groups: list[dict[str, Any]] = []
    warnings = []

    def location(item):
        box = item.get("bbox") or item.get("context_bbox") or [0, 0, 0, 0]
        return (box[1], box[0], int(item.get("order") or 0), str(item.get("id") or ""))

    for row in sorted(rows, key=location):
        if row.get("script") != "print" or row.get("role") != "stem":
            continue
        question = str(row.get("question") or "").strip().rstrip(".)")
        last = groups[-1] if groups else None
        if (last and (not question or last["question"] == question)
                and _same_crop(last["rows"][-1], row)
                and _same_column(last["rows"][-1], row)):
            last["rows"].append(row)
        elif question:
            groups.append({"question": question, "rows": [row]})
        else:
            warnings.append({"code": "printed_question_unbound", "row_id": row.get("id")})
    if len({group["question"] for group in groups}) != len(groups):
        warnings.append({"code": "duplicate_printed_question_label"})
    return groups, warnings


def _row_matches(row, question: str, blocks):
    row_text = str(row.get("text") or "")
    row_label = _LABEL.match(row_text)
    if row_label and row_label[1] != question:
        return []
    row_tokens = _tokens(row_text[row_label.end():] if row_label else row_text)
    if not row_tokens:
        return []
    matches = []
    for block in blocks:
        if _overlap(row.get("bbox"), block["bbox"]) < 0.25:
            continue
        label = _LABEL.match(block["text"])
        if label and label[1] != question:
            continue
        tokens = _tokens(block["text"][label.end():] if label else block["text"])
        for i in range(len(tokens) - len(row_tokens) + 1):
            if tokens[i:i + len(row_tokens)] == row_tokens:
                matches.append((block, bool(label), i, i + len(row_tokens), len(tokens)))
    return matches


def _reconcile_question(group, blocks):
    """Accept only whole layout blocks covered exactly by ordered, in-crop stem rows."""
    matched = {}
    warnings = []
    question = group["question"]
    for row in group["rows"]:
        matches = _row_matches(row, question, blocks)
        if len(matches) != 1:
            warnings.append({"code": "printed_block_missing" if not matches else "printed_block_ambiguous",
                             "question": question, "row_id": row.get("id")})
            continue
        block, labelled, start, end, count = matches[0]
        key = (block["provenance"]["receipt"], block["index"])
        entry = matched.setdefault(key, {"block": block, "labelled": labelled, "ranges": [],
                                         "rows": [], "count": count})
        entry["ranges"].append((start, end))
        entry["rows"].append({
            "row_id": row.get("id"), "text": row.get("text"), "block_index": block["index"],
            "bbox": row.get("bbox"), "context_bbox": row.get("context_bbox"),
            "evidence": row.get("evidence") or [],
        })

    if not matched or not next(iter(matched.values()))["labelled"]:
        warnings.append({"code": "printed_question_label_unverified", "question": question})
        return [], warnings

    selected = []
    for entry in matched.values():
        cursor = 0
        for start, end in entry["ranges"]:
            if start != cursor:
                break
            cursor = end
        if cursor == entry["count"]:
            selected.append(entry)
        else:
            warnings.append({"code": "printed_block_has_unverified_text", "question": question,
                             "block_index": entry["block"]["index"]})
    return selected, warnings


def printed_draft(subject_id: str, record: Mapping[str, Any], page: int) -> dict[str, Any] | None:
    from . import exam_rows, material_page_evidence

    if (type(page) is not int or page < 1 or not exam_rows.eligible(record)
            or not record.get("sha256") or Path(str(record.get("filename") or "")).suffix.lower() != ".pdf"):
        return None
    rows = exam_rows.readings(subject_id, record, page)
    groups, warnings = _group_rows(rows)
    if not groups:
        return None
    try:
        material_page_evidence.verify_source(subject_id, record)
        versions = material_page_evidence.versions(subject_id, record, page)
    except (OSError, RuntimeError, ValueError):
        return None

    layout_blocks = _layout_blocks(versions)
    question_rows = []
    blocks_out = []
    for group in groups:
        selected, problems = _reconcile_question(group, layout_blocks)
        warnings.extend(problems)
        if not problems:
            question_rows.append({
                "question": group["question"],
                "block_indexes": [entry["block"]["index"] for entry in selected],
                "rows": [row for entry in selected for row in entry["rows"]],
            })
        for entry in selected:
            block = entry["block"]
            receipt = block["provenance"]["receipt"]
            blocks_out.append({
                "id": "printed_" + _digest([VERSION, record["sha256"], page, receipt, block["index"]])[:24],
                "text": block["text"], "page": page, "slide": None, "bbox": block["bbox"],
                "paddle_label": block["label"], "source_block_id": f"paddle_layout:{receipt}:{block['index']}",
                "source_range": None, "mapping": "quality_region", "quality_status": "needs_review",
                "quality_reason": "exam_print_draft", "source_refs": entry["rows"],
                "paddle_provenance": block["provenance"],
            })
    if not blocks_out:
        return None

    # Any overlap across differently attributed questions is kept in the evidence view.
    ids = [block["id"] for block in blocks_out]
    if len(set(ids)) != len(ids):
        return None
    revision_identity = [VERSION, record["sha256"], record.get("revision"), page, blocks_out, warnings]
    return {
        "version": VERSION, "status": "needs_review", "complete": not warnings,
        "source_sha256": record["sha256"], "material_id": record.get("material_id"), "page": page,
        "blocks": blocks_out, "questions": question_rows, "warnings": warnings,
        "text": "\n\n".join(block["text"] for block in blocks_out),
        "revision": "prd_" + _digest(revision_identity)[:24],
        "note": "印刷题设草稿。手写行仍须逐行核对采用，未进入此草稿。",
    }
