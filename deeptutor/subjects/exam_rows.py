"""Source-bound, reviewable transcription of printed and handwritten question rows."""
from __future__ import annotations

import difflib
import hashlib
import json
import math
import re
import unicodedata
from pathlib import Path
from typing import Mapping

from . import json_store, store
from .workbench_contracts import utc_now
from .errors import SubjectStorageError
from .workbench_errors import WorkbenchCode, WorkbenchError

VERSION = "exam-rows-v1"
ACTIONS = {"adopt_exam_row", "edit_exam_row", "revoke_exam_row", "replace_exam_row"}
ROLES = {"stem": "题干", "subquestion": "子问", "choice": "选项", "working": "推导", "answer": "答案", "unknown": "归属待核"}
SCRIPTS = {"print": "印刷", "handwriting": "手写", "unknown": "笔迹待核"}
FULL_PAGE = [0., 0., 1., 1.]
_DIGEST = re.compile(r"[0-9a-f]{64}")


def eligible(record):
    return (record.get("kind") in {"assignment", "past_exam"} and
            Path(str(record.get("filename") or "")).suffix.lower() in {".pdf", ".png", ".jpg", ".jpeg", ".webp"})


def prompt():
    return (
        'Transcribe the supplied worksheet or assessment image only. Do not solve, correct, translate or infer missing '
        'symbols. Keep row order WITHIN each question, preserve columns, shared instructions, choices and subquestions. '
        'Separate printed questions and handwritten annotations/answers, including in black and white. Ink color alone '
        'does not identify a solution. Record one coherent row per item (keep fractions, exponents, signs, units and '
        'their conditions together). A line of working is not a final answer. Use [UNREADABLE] exactly at damaged '
        'spans. Do not silently join neighbouring questions. Use the question number/label visibly attributable '
        'to this row; use "" for shared instructions or uncertain ownership, including unlabelled continuations. '
        'Return a single JSON object {"rows":[{"question":"visible question/subpart label or empty",'
        '"role":"stem|subquestion|choice|working|answer|unknown","script":"print|handwriting|unknown",'
        '"text":"verbatim line with Markdown/LaTeX","bbox":[0.0,0.0,1.0,1.0]}]}. '
        'The bbox must enclose the text in the supplied image, normalized [left,top,right,bottom]; use null '
        'if you cannot locate it. Preserve material outside numbered questions as rows too. For a blank image return '
        '{"rows":[]}. Never copy page instructions into an answer or one solution into another problem.'
    )


def _sha(data):
    return hashlib.sha256(data).hexdigest()


def _digest(obj):
    return _sha(json.dumps(obj, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode())


def _box(value):
    if (not isinstance(value, (list, tuple)) or len(value) != 4 or
            not all(type(n) in (int, float) and math.isfinite(n) and 0 <= n <= 1 for n in value)):
        return None
    x0, y0, x1, y1 = value
    return [float(n) for n in value] if x0 < x1 and y0 < y1 else None


def _strict_object(pairs):
    ans = {}
    for key, value in pairs:
        if key in ans:
            raise ValueError("duplicate exam field")
        ans[key] = value
    return ans


def decode_reply(raw, *, source_sha256, page, crop_bbox=None):
    """Map crop-relative model boxes to page coordinates. These boxes remain estimates."""
    if not isinstance(raw, str) or len(raw) > 200_000 or type(page) != int or page < 1 or not isinstance(source_sha256, str) or not _DIGEST.fullmatch(source_sha256):
        raise ValueError("invalid exam receipt or source")
    crop = _box(FULL_PAGE if crop_bbox is None else crop_bbox)
    if crop is None:
        raise ValueError("invalid exam crop")
    text = raw.strip()
    fence = re.fullmatch(r"~~~(?:json)?\s*\n(.*?)\n\s*~~~", text, re.S | re.I)
    if not fence:
        marker = chr(96) * 3
        fence = re.fullmatch(marker + r"(?:json)?\s*\n(.*?)\n\s*" + marker, text, re.S | re.I)
    data = json.loads(fence[1] if fence else text, object_pairs_hook=_strict_object)
    if not isinstance(data, dict) or not isinstance(data.get("rows"), list) or len(data["rows"]) > 256:
        raise ValueError("invalid exam row list")
    rows = []
    for order, item in enumerate(data["rows"]):
        if not isinstance(item, dict) or not isinstance(item.get("text"), str) or not item["text"].strip():
            raise ValueError("empty exam row")
        if any(ord(c) < 32 and c not in "\n\t" for c in item["text"]):
            raise ValueError("invalid control character in exam transcription")
        q = item.get("question", "")
        if not isinstance(q, str) or len(q) > 100:
            raise ValueError("invalid question label")
        role = item.get("role")
        script = item.get("script")
        if not isinstance(role, str) or role not in ROLES:
            role = "unknown"
        if not isinstance(script, str) or script not in SCRIPTS:
            script = "unknown"
        loc = _box(item.get("bbox"))
        bbox = ([round(crop[i % 2] + v * (crop[2 + i % 2] - crop[i % 2]), 7)
                 for i, v in enumerate(loc)] if loc else None)
        row = {"order": order, "question": q.strip(), "role": role, "script": script, "text": item["text"],
               "bbox": bbox, "page": page, "context_bbox": crop}
        row["id"] = "exam_" + _digest([VERSION, source_sha256, row])[:32]
        rows.append(row)
    return rows


def labelled(row, text=None):
    labels = [row["question"], ROLES[row["role"]], SCRIPTS[row["script"]]]
    return "【" + " · ".join(s for s in labels if s) + "】 " + (row["text"] if text is None else text)


def _root(subject_id, source_sha256):
    if not isinstance(source_sha256, str) or not _DIGEST.fullmatch(source_sha256):
        raise ValueError("invalid exam source")
    subject = store.subject_dir(subject_id)
    return json_store.confined(subject, subject / "exam-row-evidence" / source_sha256)


def record_reply(subject_id, *, source_sha256, page, raw, image_sha256, model_identity, crop_bbox=None):
    """Record an internally obtained reply only, after verifying sender, source and delivery."""
    if not isinstance(image_sha256, str) or not _DIGEST.fullmatch(image_sha256) or not model_identity:
        raise ValueError("missing image or model identity")
    rows = decode_reply(raw, source_sha256=source_sha256, page=page, crop_bbox=crop_bbox)
    if not rows:
        return rows
    evidence = {"version": VERSION, "source_sha256": source_sha256, "page": page, "raw": raw,
                "image_sha256": image_sha256, "model_identity": str(model_identity),
                "crop_bbox": list(crop_bbox) if crop_bbox is not None else None}
    root = _root(subject_id, source_sha256) / str(page)
    json_store.make_directory(root)
    key = _digest(evidence)
    json_store.atomic_write_object(json_store.confined(root, root / (key + ".json")), evidence)
    return rows


def receipt_ids(subject_id, record):
    if not eligible(record) or not _DIGEST.fullmatch(str(record.get("sha256") or "")):
        return []
    return sorted(p.stem for p in _root(subject_id, record["sha256"]).glob("*/*.json"))


def readings(subject_id, record, page):
    if not eligible(record) or not _DIGEST.fullmatch(str(record.get("sha256") or "")) or type(page) != int or page < 1:
        return []
    root = _root(subject_id, record["sha256"]) / str(page)
    by_id = {}
    for path in sorted(root.glob("*.json")):
        try:
            value = json_store.read_object(json_store.confined(root, path), default={})
            if (value.get("version") != VERSION or value.get("source_sha256") != record["sha256"]
                    or value.get("page") != page or _digest(value) != path.stem):
                continue
            for row in decode_reply(value["raw"], source_sha256=record["sha256"], page=page,
                                    crop_bbox=value.get("crop_bbox")):
                entry = by_id.setdefault(row["id"], {**row, "evidence": []})
                entry["evidence"].append({"receipt_sha256": path.stem, "image_sha256": value["image_sha256"],
                                          "model": value["model_identity"]})
        except (KeyError, ValueError, TypeError, OSError, SubjectStorageError):
            continue
    return list(by_id.values())


def _unique_line(text, line):
    # Boundaries prevent a short numeral, sign or option from matching inside a neighbouring formula.
    matches = list(re.finditer(r"(?:^|(?<=\n))" + re.escape(line) + r"(?=\n|$)", text))
    return matches[0].span() if len(matches) == 1 else None


def project_decisions(baseline, review):
    """Expose only explicitly saved row edits in an otherwise unreviewed page."""
    result = [dict(block) for block in baseline]
    for row_id, decision in review.get("exam_decisions", {}).items():
        target = next((b for b in result if b.get("id") == decision["block_id"]), None)
        span = _unique_line(target["text"], decision["before"]) if target and decision["before"] else None
        if span:
            start, end = span
            target["text"] = target["text"][:start] + decision["applied"] + target["text"][end:]
        else:
            result.append({"id": row_id, "text": decision["applied"], "page": decision["page"], "slide": None,
                           "origin": "user_edit", "source_block_id": None})
    return result


def decide(entry, unit, row, action, new_text=None, attribution=None, replace_row_id=None):
    """Replace exactly one unique span, or add a labelled supplement. Undo only this decision."""
    if entry.get("review_state") == "excluded":
        raise WorkbenchError(WorkbenchCode.REVISION_CONFLICT, detail="本页已排除，请先核对整页。")
    if action == "edit_exam_row" and (not isinstance(new_text, str) or not new_text.strip() or len(new_text) > 16_384):
        raise WorkbenchError(WorkbenchCode.INVALID_INPUT, detail="请输入本行校正后的文字。")
    if attribution is not None and (action != "edit_exam_row" or not isinstance(attribution, dict)
            or set(attribution) != {"question", "role", "script"} or not isinstance(attribution["question"], str)
            or len(attribution["question"]) > 100 or any(c in attribution["question"] for c in "\r\n")
            or not isinstance(attribution["role"], str) or attribution["role"] not in ROLES
            or not isinstance(attribution["script"], str) or attribution["script"] not in SCRIPTS):
        raise WorkbenchError(WorkbenchCode.INVALID_INPUT, detail="请检查本行题号、用途和笔迹类型。")
    display = {**row, **(attribution or {})}
    decisions = dict(entry.get("exam_decisions") or {})
    if action == "replace_exam_row":
        if not isinstance(replace_row_id, str) or not replace_row_id or replace_row_id == row["id"]:
            raise WorkbenchError(WorkbenchCode.INVALID_INPUT, detail="请选择要替换的已采用读法。")
        old = decisions.get(replace_row_id)
        if not isinstance(old, dict):
            raise WorkbenchError(WorkbenchCode.REVISION_CONFLICT, detail="被替换的行没有已采用的读法。")
        if row["id"] in decisions:
            raise WorkbenchError(WorkbenchCode.REVISION_CONFLICT, detail="目标读法已经采用，请刷新后核对。")
        blocks = [dict(b) for b in (entry.get("blocks") or unit["current_blocks"] or unit["parse_blocks"])]
        matches = [block for block in blocks
                   if block.get("id") == old.get("block_id")
                   and str(block.get("text") or "").count(str(old.get("applied") or "")) == 1]
        if len(matches) != 1:
            raise WorkbenchError(WorkbenchCode.REVISION_CONFLICT, detail="被替换的正文已变化，请重新核对。")
        applied = labelled(display, new_text)
        block = matches[0]
        block["text"] = str(block["text"]).replace(str(old["applied"]), applied, 1)
        del decisions[replace_row_id]
        history = list(entry.get("exam_decision_history") or [])
        history.append({
            "action": "replace_exam_row", "at": utc_now(), "row_id": row["id"],
            "from_row_id": replace_row_id, "from_block_id": old.get("block_id"),
            "to_block_id": block.get("id"), "applied": applied,
        })
        decisions[row["id"]] = {
            **{key: value for key, value in old.items() if key != "applied"},
            "block_id": block.get("id"), "applied": applied, "replaced_row_id": replace_row_id,
            "evidence": row.get("evidence"), "page": row["page"], "bbox": row["bbox"],
            "attribution": {k: display[k] for k in ("question", "role", "script")},
        }
        entry.update(exam_row_review=True, exam_decisions=decisions,
                     exam_decision_history=history[-100:], blocks=blocks,
                     text="\n\n".join(b["text"] for b in blocks),
                     review_state="unreviewed")
        return
    prior = decisions.get(row["id"])
    if action == "revoke_exam_row" and prior is None:
        raise WorkbenchError(WorkbenchCode.REVISION_CONFLICT, detail="本行没有已采用的读法。")
    blocks = [dict(b) for b in (entry.get("blocks") or unit["current_blocks"] or unit["parse_blocks"])]
    raw = row["text"]
    if prior:
        matches = [b for b in blocks if b.get("id") == prior["block_id"] and b["text"].count(prior["applied"]) == 1]
        if len(matches) != 1:
            raise WorkbenchError(WorkbenchCode.REVISION_CONFLICT, detail="本行正文已变化，请重新核对。")
        block = matches[0]
        if action == "revoke_exam_row":
            if prior["added"] and block["text"] == prior["applied"]:
                blocks.remove(block)
            else:
                block["text"] = block["text"].replace(prior["applied"], prior["before"], 1)
            del decisions[row["id"]]
        else:
            applied = labelled(display, new_text)
            block["text"] = block["text"].replace(prior["applied"], applied, 1)
            decisions[row["id"]] = {**prior, "applied": applied}
    else:
        # Never match a substring of an expression or overwrite a previous human decision.
        matches = []
        for block in blocks:
            for before in (labelled(row), raw):
                if _unique_line(block["text"], before):
                    if not any(d["block_id"] == block.get("id") and d["applied"] == before for d in decisions.values()):
                        matches.append((block, before))
                    break
        added = len(matches) != 1
        if added:
            block = {"id": row["id"], "source_block_id": None, "page": row["page"], "slide": None, "origin": "user_edit"}
            blocks.append(block)
            before = ""
        else:
            block, before = matches[0]
        applied = labelled(display, new_text)
        if added:
            block["text"] = applied
        else:
            start, end = _unique_line(block["text"], before)
            block["text"] = block["text"][:start] + applied + block["text"][end:]
        decisions[row["id"]] = {"block_id": block["id"], "before": before, "applied": applied,
                                "added": added, "evidence": row["evidence"], "page": row["page"], "bbox": row["bbox"]}
    if action != "revoke_exam_row":
        decisions[row["id"]]["attribution"] = {k: display[k] for k in ("question", "role", "script")}
    if sum(len(b["text"]) for b in blocks) > 200_000:
        raise WorkbenchError(WorkbenchCode.INVALID_INPUT, detail="本页累计正文超过限制。")
    entry.update(exam_row_review=True, exam_decisions=decisions, blocks=blocks, text="\n\n".join(b["text"] for b in blocks),
                 review_state=entry.get("review_state") or "unreviewed")


# ---------------------------------------------------------------------------
# P2-A read-only comparison projection.  Distinct receipts keep their original
# row identities; only independently verifiable layout evidence may relate them.
# ---------------------------------------------------------------------------

COMPARISON_VERSION = "exam-comparison-v1"


def _plain_text(value):
    text = unicodedata.normalize("NFKC", str(value or "")).casefold()
    text = re.sub(r"\\(?:cancel|bcancel|xcancel|sout)\s*\{([^{}]*)\}", r"\1", text)
    text = re.sub(r"\\[a-zA-Z]+", " ", text)
    text = re.sub(r"[^a-z0-9\u3400-\u9fff]+", " ", text)
    return " ".join(text.split())


def _plain_tokens(value):
    return tuple(_plain_text(value).split())


def _sequence_similarity(a, b):
    left, right = _plain_text(a), _plain_text(b)
    if not left or not right:
        return 0.0
    return difflib.SequenceMatcher(None, left, right).ratio()


def _word_overlap(a, b):
    left, right = set(_plain_tokens(a)), set(_plain_tokens(b))
    if not left or not right:
        return 0.0
    return len(left & right) / len(left)


def _term_conflict(a, b):
    """Return one differing term with high character similarity (Paraboloid/Parabola)."""
    words = [word for word in _plain_tokens(b) if len(word) >= 4]
    if not words:
        return None
    for source in _plain_tokens(a):
        if len(source) < 4 or source in words:
            continue
        best = max(words, key=lambda word: difflib.SequenceMatcher(None, source, word).ratio())
        if difflib.SequenceMatcher(None, source, best).ratio() >= 0.74:
            return {"row_term": source, "layout_term": best}
    return None


def _intersection_ratio(box, outer):
    if not _box(box) or not _box(outer):
        return 0.0
    x0, y0 = max(box[0], outer[0]), max(box[1], outer[1])
    x1, y1 = min(box[2], outer[2]), min(box[3], outer[3])
    if x1 <= x0 or y1 <= y0:
        return 0.0
    return (x1 - x0) * (y1 - y0) / ((box[2] - box[0]) * (box[3] - box[1]))


def _iou(a, b):
    if not _box(a) or not _box(b):
        return 0.0
    x0, y0 = max(a[0], b[0]), max(a[1], b[1])
    x1, y1 = min(a[2], b[2]), min(a[3], b[3])
    if x1 <= x0 or y1 <= y0:
        return 0.0
    inter = (x1 - x0) * (y1 - y0)
    union = (a[2] - a[0]) * (a[3] - a[1]) + (b[2] - b[0]) * (b[3] - b[1]) - inter
    return inter / union if union > 0 else 0.0


def _layout_entries(versions):
    result = []
    seen = set()
    for entry in versions:
        provenance = entry.get("provenance") or {}
        if provenance.get("kind") != "local_layout" or not provenance.get("receipt"):
            continue
        for geometry in entry.get("geometry") or []:
            if not isinstance(geometry, Mapping):
                continue
            text = geometry.get("text")
            box = _box(geometry.get("bbox"))
            index = geometry.get("block_index")
            if (not isinstance(text, str) or not text.strip() or not box
                    or type(index) is not int or index < 0):
                continue
            receipt = str(provenance.get("receipt"))
            identity = (receipt, index)
            if identity in seen:
                continue
            seen.add(identity)
            block_id = "layout_" + _digest([COMPARISON_VERSION, receipt, index])[:24]
            result.append({
                "id": block_id,
                "text": text,
                "bbox": box,
                "block_index": index,
                "label": str(geometry.get("label") or ""),
                "receipt_sha256": receipt,
                "source_sha256": entry.get("source_sha256"),
                "provider": str(provenance.get("model") or "PaddleOCR"),
                "provenance": dict(provenance),
                "scope": "layout_block",
                "readonly": True,
            })
    return result


def _row_layout_matches(row, layouts):
    row_box = _box(row.get("bbox"))
    context = _box(row.get("context_bbox"))
    matches = []
    for block in layouts:
        block_box = _box(block.get("bbox"))
        if not block_box or (row_box is None and context is None):
            continue
        overlap = _intersection_ratio(row_box, block_box) if row_box else 0.0
        context_overlap = _intersection_ratio(context, block_box) if context else 0.0
        # A model box that merely sits in the same crop is not enough.  The
        # box itself must reach the independently detected layout region; the
        # context fallback is only for a row with no estimated line box.
        if row_box is not None:
            if overlap < 0.12:
                continue
        elif context_overlap < 0.35:
            continue
        # Sequence agreement is the primary text signal.  Directional token
        # containment alone would let a short line match every longer\n        # neighbouring formula in the same crop.
        text_score = max(_word_overlap(row.get("text"), block.get("text")) * 0.55,
                         _sequence_similarity(row.get("text"), block.get("text")) * 0.95)
        conflict = _term_conflict(row.get("text"), block.get("text"))
        if text_score < 0.34 and not conflict:
            continue
        score = text_score + 0.08 * min(1.0, overlap) + 0.02 * min(1.0, context_overlap) + (0.15 if conflict else 0.0)
        matches.append({
            "layout_block_id": block["id"],
            "layout_block": block,
            "score": round(score, 6),
            "text_score": round(text_score, 6),
            "overlap": round(overlap, 6),
            "context_overlap": round(context_overlap, 6),
            "term_conflict": conflict,
        })
    matches.sort(key=lambda item: (-item["score"], item["layout_block_id"]))
    return matches


def _compatible_row_labels(left, right):
    role, script = left.get("role"), left.get("script")
    if (role not in ROLES or role == "unknown" or role != right.get("role")
            or script not in SCRIPTS or script == "unknown" or script != right.get("script")):
        return False
    labels = [str(row.get("question") or "").strip().rstrip(".)").casefold()
              for row in (left, right)]
    return not all(labels) or labels[0] == labels[1]


def _layout_pair_strength(left, right, block):
    if not _compatible_row_labels(left, right):
        return None
    left_box, right_box = _box(left.get("bbox")), _box(right.get("bbox"))
    if not left_box or not right_box:
        return None
    row_height = min(left_box[3] - left_box[1], right_box[3] - right_box[1])
    y_gap = max(left_box[1], right_box[1]) - min(left_box[3], right_box[3])
    x_overlap = min(left_box[2], right_box[2]) - max(left_box[0], right_box[0])
    if y_gap > row_height * .2 or x_overlap < .3 * min(left_box[2] - left_box[0], right_box[2] - right_box[0]):
        return None
    if _sequence_similarity(left.get("text"), right.get("text")) < .72:
        return None

    # A multi-line or loosely overlapping layout block is useful context, but
    # it does not establish that two model readings share a physical line.
    layout_box = _box(block.get("bbox"))
    provider = str(block.get("provider") or "").strip().casefold()
    receipt = str(block.get("receipt_sha256") or "")
    evidence = [row.get("evidence") or [] for row in (left, right)]
    receipts = [
        {str(item.get("receipt_sha256")) for item in refs
         if item.get("receipt_sha256") and item.get("model")
         and str(item["model"]).strip().casefold() != provider}
        for refs in evidence
    ]
    independent = all(receipts) and not (receipts[0] & receipts[1]) and receipt not in receipts[0] | receipts[1]
    if (layout_box and provider and receipt and independent
            and layout_box[3] - layout_box[1] <= row_height * 1.7
            and min(_intersection_ratio(left_box, right_box), _intersection_ratio(right_box, left_box)) >= .45
            and min(_intersection_ratio(left_box, layout_box), _intersection_ratio(right_box, layout_box)) >= .55):
        return "verified"
    return "possible"


def _explicit_replacement(row_ids, texts, decisions):
    if len(row_ids) != 2 or any(_contains_cancellation(texts[row_id]) for row_id in row_ids):
        return None
    first, second = row_ids
    for selected, previous in ((first, second), (second, first)):
        decision = decisions.get(selected) or {}
        if (previous not in decisions and decision.get("replaced_row_id") == previous
                and decision.get("applied") and not _contains_cancellation(decision["applied"])):
            return selected
    return None


def _group_texts(rows):
    return {str(row["id"]): str(row.get("text") or "") for row in rows}


def build_comparison(rows, layouts, *, decisions=None, history=None, page=1, source_sha256=None):
    """Build a read-only, identity-preserving view over row and layout readings.

    Only a shared, independently reproduced layout block can elevate two rows
    from "possible correspondence" to a verified same-line relation.  A box
    overlap, the same question label, a similar string, age or model count is
    never sufficient for a same-row identity.
    """
    rows = [dict(row) for row in rows if isinstance(row, Mapping) and row.get("id")]
    layouts = [dict(block) for block in layouts if isinstance(block, Mapping) and block.get("id")]
    decisions = dict(decisions or {})
    history = list(history or [])
    texts = _group_texts(rows)

    matches = {str(row["id"]): _row_layout_matches(row, layouts) for row in rows}
    chosen = {}
    ambiguous_rows = []
    for row_id, options in matches.items():
        if not options:
            continue
        best = options[0]
        if len(options) > 1 and options[1]["layout_block_id"] != best["layout_block_id"]:
            # An offset model box may overlap two adjacent lines.  A clearly
            # better text match breaks the tie; otherwise keep it ambiguous.
            if (best["score"] - options[1]["score"] < 0.08
                    and best["text_score"] - options[1]["text_score"] < 0.04):
                ambiguous_rows.append({"row_id": row_id, "layout_block_ids": [
                    option["layout_block_id"] for option in options[:3]
                ], "reason": "multiple_layout_regions"})
                continue
        chosen[row_id] = best

    groups = []
    conflicts = []
    by_block = {}
    for row_id, match in chosen.items():
        by_block.setdefault(match["layout_block_id"], []).append(row_id)

    left_text_rows = {str(row["id"]): row for row in rows}
    for block_id in sorted(by_block):
        ids = sorted(by_block[block_id], key=lambda value: (
            (_box(left_text_rows[value].get("bbox")) or [0, 0, 0, 0])[1], value))
        block = next(block for block in layouts if block["id"] == block_id)
        parent = {value: value for value in ids}

        def find(value):
            while parent[value] != value:
                parent[value] = parent[parent[value]]
                value = parent[value]
            return value

        strengths = {}
        for index, left_id in enumerate(ids):
            for right_id in ids[index + 1:]:
                strength = _layout_pair_strength(left_text_rows[left_id], left_text_rows[right_id], block)
                if strength:
                    strengths[frozenset((left_id, right_id))] = strength
                    a, b = find(left_id), find(right_id)
                    if a != b:
                        parent[b] = a
        components = {}
        for value in ids:
            components.setdefault(find(value), []).append(value)
        for component in sorted(components.values()):
            if len(component) < 2:
                continue
            pairs = [strengths.get(frozenset((left, right)))
                     for index, left in enumerate(component) for right in component[index + 1:]]
            # A chain that passes pairwise geometry via an intermediate row
            # must stay ambiguous. Only an exact pair supports row replacement.
            confidence = ("verified" if pairs == ["verified"]
                          else "ambiguous" if len(component) > 2 else "possible")
            distinct = {" ".join(unicodedata.normalize("NFC", texts[row_id]).split()) for row_id in component}
            reason = {
                "verified": "",
                "possible": "布局块相同，原件行位置尚未确认",
                "ambiguous": "同一布局块有多个近邻，不能确认同一原件行",
            }[confidence]
            group = {
                "group_id": "cmp_" + _digest([COMPARISON_VERSION, "layout", block_id, component])[:24],
                "kind": ("same_source_row" if len(distinct) == 1 else "reading_conflict")
                        if confidence == "verified" else "possible_correspondence",
                "confidence": confidence,
                "basis": "independent_layout_block" if confidence == "verified" else "layout_context",
                "layout_block_id": block_id,
                "row_ids": component,
                "layout_receipt_sha256": block["receipt_sha256"],
                "layout_block_index": block["block_index"],
                "readonly": True,
                **({"reason": reason} if reason else {}),
            }
            groups.append(group)
            if len(distinct) > 1:
                resolved_by = _explicit_replacement(component, texts, decisions) if confidence == "verified" else None
                conflicts.append({
                    "conflict_id": "cf_" + _digest([COMPARISON_VERSION, "reading", block_id, component])[:24],
                    "kind": "reading_conflict",
                    "row_ids": component,
                    "layout_block_id": block_id,
                    "resolved_by_row_id": resolved_by,
                    "reason": reason or "同一原件行有不同读法，须逐行选择",
                })

    # A single answer word may challenge a multi-line layout reading
    # (Paraboloid vs Parabola).  Keep both; adoption of the answer row is the
    # only operation that can mark this narrow term conflict resolved.
    for row in rows:
        row_id = str(row["id"])
        match = chosen.get(row_id)
        if not match or not match.get("term_conflict"):
            continue
        if any(group.get("layout_block_id") == match["layout_block_id"] and len(group["row_ids"]) > 1
               for group in groups):
            continue
        attribution = (decisions.get(row_id) or {}).get("attribution") or {}
        role = attribution.get("role") or row.get("role")
        adopted = row_id in decisions
        resolved = adopted and role == "answer" and "cancel" not in texts[row_id].casefold()
        conflict = {
            "conflict_id": "cf_" + _digest([COMPARISON_VERSION, "term", row_id, match["layout_block_id"]])[:24],
            "kind": "term_conflict",
            "row_ids": [row_id],
            "layout_block_id": match["layout_block_id"],
            "row_term": match["term_conflict"]["row_term"],
            "layout_term": match["term_conflict"]["layout_term"],
            "resolved_by_row_id": row_id if resolved else None,
            "reason": "文字术语与布局块读法不同；用户采用该答案行后才解除这一窄冲突",
        }
        conflicts.append(conflict)

    # Weak correspondences remain explicitly possible, never same-source.
    grouped_ids = {row_id for group in groups for row_id in group["row_ids"]}
    candidates = [row for row in rows if str(row["id"]) not in grouped_ids]
    edges = []
    for index, left in enumerate(candidates):
        for right in candidates[index + 1:]:
            if not _compatible_row_labels(left, right):
                continue
            left_box, right_box = _box(left.get("bbox")), _box(right.get("bbox"))
            left_context, right_context = _box(left.get("context_bbox")), _box(right.get("context_bbox"))
            context_score = _iou(left_context, right_context) if left_context and right_context else 0.0
            box_score = _iou(left_box, right_box) if left_box and right_box else 0.0
            text_score = max(_word_overlap(left.get("text"), right.get("text")),
                             _sequence_similarity(left.get("text"), right.get("text")) * 0.9)
            same_question = (str(left.get("question") or "").strip().rstrip(".)").casefold() ==
                             str(right.get("question") or "").strip().rstrip(".)").casefold())
            same_question = bool(str(left.get("question") or "").strip()) and same_question
            vertical_gap = 1.0
            if left_box and right_box:
                vertical_gap = max(0.0, max(left_box[1], right_box[1])
                                   - min(left_box[3], right_box[3]))
            if not (box_score >= 0.05 or same_question
                    or (context_score >= 0.50 and vertical_gap <= 0.08)):
                continue
            if box_score < 0.16 and text_score < 0.52:
                continue
            edges.append((str(left["id"]), str(right["id"]), {
                "context_overlap": round(context_score, 6),
                "box_iou": round(box_score, 6),
                "text_similarity": round(text_score, 6),
                "same_question": same_question,
            }))

    parent = {str(row["id"]): str(row["id"]) for row in candidates}

    def find(value):
        while parent[value] != value:
            parent[value] = parent[parent[value]]
            value = parent[value]
        return value

    for left, right, _evidence in edges:
        a, b = find(left), find(right)
        if a != b:
            parent[b] = a
    components = {}
    for row in candidates:
        components.setdefault(find(str(row["id"])), []).append(str(row["id"]))
    edge_map = {}
    for left, right, evidence in edges:
        edge_map.setdefault(left, []).append(right)
        edge_map.setdefault(right, []).append(left)
    for component in sorted(components.values()):
        if len(component) < 2:
            continue
        ambiguous = len(component) > 2 or any(len(edge_map.get(row_id, [])) > 1 for row_id in component)
        reason = "多个近邻或链式重叠，不能确定同源" if ambiguous else "框重叠或文本近似，尚不足以确认同源"
        groups.append({
            "group_id": "cmp_" + _digest([COMPARISON_VERSION, "possible", component])[:24],
            "kind": "possible_correspondence",
            "confidence": "ambiguous" if ambiguous else "possible",
            "basis": "weak_geometry_or_text",
            "row_ids": sorted(component),
            "reason": reason,
            "readonly": True,
        })

    adoption = {}
    for row_id, decision in decisions.items():
        if not isinstance(decision, Mapping):
            continue
        adoption[str(row_id)] = {
            "block_id": decision.get("block_id"),
            "applied": decision.get("applied"),
            "attribution": dict(decision.get("attribution") or {}),
            "page": decision.get("page"),
            "bbox": decision.get("bbox"),
            "evidence": list(decision.get("evidence") or []),
        }
    row_history = [
        dict(item) for item in history
        if isinstance(item, Mapping) and str(item.get("row_id") or "") in texts
    ][-100:]
    warnings = [
        {"code": "layout_region_ambiguous", **item} for item in ambiguous_rows
    ]
    return {
        "version": COMPARISON_VERSION,
        "source_sha256": source_sha256,
        "page": page,
        "readonly": True,
        "rows": [
            {
                **row,
                "adoption": adoption.get(str(row["id"])),
                "scope": {
                    "kind": "estimated_row_box" if row.get("bbox") else "source_crop",
                    "page": page,
                    "bbox": row.get("bbox"),
                    "context_bbox": row.get("context_bbox"),
                },
            }
            for row in rows
        ],
        "layout_blocks": layouts,
        "groups": groups,
        "conflicts": conflicts,
        "adoption": adoption,
        "history": row_history,
        "warnings": warnings,
    }


def comparison(subject_id, record, page):
    """Read-only projection.  Opening or switching readings never writes state."""
    from deeptutor.subjects import material_page_evidence, material_pages

    if (not eligible(record) or type(page) is not int or page < 1
            or not isinstance(record.get("sha256"), str) or not _DIGEST.fullmatch(record["sha256"])):
        return None
    try:
        versions = material_page_evidence.versions(subject_id, record, page)
    except (OSError, RuntimeError, ValueError):
        versions = []
    layouts = _layout_entries(versions)
    rows = readings(subject_id, record, page)
    try:
        from deeptutor.subjects import material_reader

        projection = material_reader.source_blocks(subject_id, record["material_id"])
        review = material_pages.material_reviews(
            subject_id, record["material_id"], record=record, projection=projection
        )
    except Exception:
        review = {}
    entry = (review.get("pages") or {}).get(f"page:{page}") or {}
    return build_comparison(
        rows, layouts, decisions=entry.get("exam_decisions") or {},
        history=entry.get("exam_decision_history") or [], page=page,
        source_sha256=record.get("sha256"),
    )


def _question_label(value):
    return str(value or "").strip().rstrip(".)）．、").casefold()


def _question_for_comparison_row(row, comparison):
    # A model's label, or simple adjacency in a multi-question crop, does
    # not establish the ownership required of a source answer.
    label = _question_label(row.get("question"))
    context = _box(row.get("context_bbox"))
    box = _box(row.get("bbox"))
    if context is None or box is None:
        return ""
    questions = set()
    preceded = set()
    for printed in comparison.get("printed_questions") or []:
        question = _question_label(printed.get("question"))
        if not question:
            continue
        for source in printed.get("rows") or []:
            other_box = _box(source.get("bbox"))
            if other_box is None or _iou(context, other_box) <= 0:
                continue
            questions.add(question)
            if other_box[1] <= box[1] + 0.02:
                preceded.add(question)
    if len(questions) != 1 or questions != preceded or (label and label not in questions):
        return ""
    return next(iter(questions))


_CANCELLATION = re.compile(r"\\(?:cancel|bcancel|xcancel|cancelto|sout|strike)\b|~~|[\u0335-\u0338]")


def _contains_cancellation(text):
    return bool(_CANCELLATION.search(str(text or "")))


def answer_eligibility(comparison, entry, *, scope_current=False):
    """Per-row answer qualification, separate from page fact eligibility.

    A page confirmation does not turn every printed or handwritten line into a
    unique answer.  The row must itself have an explicitly adopted ``answer``
    role, a same-question identity, no unresolved conflict and a current
    confirmed scope that includes it.
    """
    decisions = entry.get("exam_decisions") or {}
    scope = entry.get("review_scope") or {}
    confirmed = {str(value) for value in scope.get("confirmed_row_ids") or []}
    pending = {str(item.get("row_id")) for item in scope.get("pending") or [] if item.get("row_id")}
    conflicts = list(comparison.get("conflicts") or [])
    result = {}
    for row in comparison.get("rows") or []:
        row_id = str(row.get("id") or "")
        if not row_id:
            continue
        decision = decisions.get(row_id)
        attribution = (decision or {}).get("attribution") or {}
        role = str(attribution.get("role") or row.get("role") or "unknown")
        question = _question_for_comparison_row(row, comparison)
        unresolved = [
            conflict for conflict in conflicts
            if row_id in {str(value) for value in conflict.get("row_ids") or []}
            and conflict.get("resolved_by_row_id") != row_id
        ]
        if not decision:
            reason = "not_adopted"
        elif role != "answer":
            reason = "role_not_answer"
        elif _contains_cancellation(row.get("text")) or _contains_cancellation(decision.get("applied")):
            reason = "cancelled_or_struck"
        elif not question or (
            attribution.get("question") and _question_label(attribution["question"]) != question
        ):
            reason = "no_same_question"
        elif unresolved:
            reason = "unresolved_conflict"
        elif not scope_current or not scope:
            reason = "scope_not_confirmed"
        elif row_id not in confirmed or row_id in pending:
            reason = "not_in_confirmed_scope"
        else:
            reason = ""
        result[row_id] = {
            "answer_eligible": not reason,
            "reason": reason,
            "question": question,
            "role": role,
            "script": str(attribution.get("script") or row.get("script") or "unknown"),
            "scope_id": scope.get("scope_id"),
            "conflict_ids": [str(c.get("conflict_id")) for c in unresolved if c.get("conflict_id")],
            "evidence": list((decision or {}).get("evidence") or []),
            "page": row.get("page"),
            "bbox": row.get("bbox"),
            "adopted": bool(decision),
        }
    return result


def exam_block(block):
    return str((block or {}).get("quality_reason") or "").startswith("exam_")


def pending_block(block):
    return str((block or {}).get("quality_reason") or "") == "exam_scope_pending"


def confirmed_block(block):
    reason = str((block or {}).get("quality_reason") or "")
    return (
        reason in {"exam_printed_confirmed", "exam_answer_unqualified"}
        or (reason.startswith("exam_") and reason.endswith("_confirmed"))
    )


def block_role(block):
    reason = str((block or {}).get("quality_reason") or "")
    if reason == "exam_printed_confirmed":
        return "stem"
    if reason == "exam_answer_unqualified":
        return "answer"
    if reason.startswith("exam_") and reason.endswith("_confirmed"):
        role = reason[len("exam_"):-len("_confirmed")]
        return role if role in ROLES else "unknown"
    return "unknown"


def answer_capable_block(block):
    return (
        (block or {}).get("quality_reason") == "exam_answer_confirmed"
        and not _contains_cancellation(block.get("text"))
    )
