"""Keep disputed readings and their qualifications together across study outputs."""

from __future__ import annotations

import re

PENDING = "courseware_semantic_pending"


def guarded(block):
    return block.get("quality_reason") == PENDING


def location(filename, page, issue):
    label = f"{filename} 第 {page} 页"
    box = issue.get("bbox")
    if (
        isinstance(box, (list, tuple))
        and len(box) == 4
        and all(type(v) in (int, float) for v in box)
    ):
        label += "（区域 " + ", ".join(f"{v:.3g}" for v in box) + "）"
    return label


def _note(issue, filename, page):
    read = str(issue.get("reading") or "")
    other = str(issue.get("alternative") or "")
    header = f"【待核对】{location(filename, page, issue)}。请展开原页对照完整读法。"
    parts = []
    if read:
        parts.append(f"{issue.get('reading_source') or '当前候选'}：{read}")
    if other and other != read:
        parts.append(f"{issue.get('alternative_source') or '另一候选'}：{other}")
    elif read:
        parts.append("目前只有一种候选读法，原件依据不足。")
    else:
        parts.append("此处缺少可辨认的正文，请查阅原页。")
    sources = list(
        dict.fromkeys(
            e.get("source")
            for e in issue.get("evidence", [])
            if isinstance(e, dict) and e.get("source")
        )
    )
    if sources:
        parts.append("依据：" + "、".join(sources))
    if issue.get("reason"):
        parts.append(str(issue["reason"]))
    return header + "\n" + " · ".join(parts)


def pointer(text):
    """A stand-alone exact citation for a bounded reader; never a single candidate."""
    return text.partition("\n")[0]


def _occurrences(text, literal):
    if not literal:
        return []
    pattern = re.escape(literal)
    if len(literal) == 1 and literal.isalpha():
        pattern = r"(?<!\w)" + pattern + r"(?!\w)"
    return [m.span() for m in re.finditer(pattern, text)]


def _spans(text, issue):
    # A later selection may show either of the stored readings.
    readings = [str(issue.get(k) or "") for k in ("reading", "alternative")]
    span = issue.get("span") or [issue.get("start"), issue.get("end")]
    if isinstance(span, dict):
        span = [span.get("start"), span.get("end")]
    if (
        isinstance(span, (tuple, list))
        and len(span) == 2
        and all(type(n) is int for n in span)
        and 0 <= span[0] < span[1] <= len(text)
        and text[slice(*span)] in readings
    ):
        return [tuple(span)]
    for literal in readings:
        found = _occurrences(text, literal)
        if found:
            return found
    return []


def _region_spans(page, region):
    text = page["text"]
    context = region.get("context") or ""
    region_text = context if isinstance(context, str) else ""
    if region_text and len(_occurrences(text, region_text)) == 1:
        return _occurrences(text, region_text)
    if " … " in region_text:
        anchors = [_occurrences(text, part) for part in region_text.split(" … ") if part]
        located = [spans[0] for spans in anchors if len(spans) == 1]
        if located:
            return located
    box = region.get("bbox")
    if box:
        spans = []
        for part in page.get("reading_regions", []):
            other = part.get("bbox")
            if (other and box[0] < other[2] and other[0] < box[2]
                    and box[1] < other[3] and other[1] < box[3]):
                spans.extend(_occurrences(text, part.get("text")))
        if spans:
            return spans
    # A missing condition without a unique location can qualify any answer on this page.
    return [(0, len(text))] if text and region.get("kind") in {"condition", "definition", "instruction"} else []


def page_parts(page, filename, *, block_ids=None):
    """Split at paragraph boundaries; exact source text stays in the immutable sidecar."""
    text = page["text"]
    issues = page.get("semantic_issues", [])
    withheld = [i for i in issues if i.get("quarantine") and i["status"] == "pending"]
    if withheld:
        # Even an explicitly selected raw reading is not evidence for an unlocated list.
        # Keep its immutable spans in the sidecar. Search receives only the source pointer.
        ranges = set()
        for issue in withheld:
            if issue.get("withheld"):
                continue
            start, end = issue.get("start"), issue.get("end")
            if (isinstance(start, int) and isinstance(end, int)
                    and 0 <= start < end <= len(text) and text[start:end] == issue["reading"]):
                ranges.add((start,end))
            else:
                # First protect every exact occurrence when coordinates are no longer unique.
                ranges.update(_occurrences(text, issue["reading"]))
        for start,end in sorted(ranges,reverse=True):
            # Keep codepoint offsets valid for other issues on this page.
            text = text[:start] + re.sub(r"[^\n]", " ", text[start:end]) + text[end:]
        safe_page = dict(page, text=text, semantic_issues=[i for i in issues if i not in withheld])
        parts = page_parts(safe_page, filename, block_ids=block_ids) if text.strip() else []
        index = len(parts)
        parts.append((f"【待核对】{filename} 第 {page['page']} 页。部分名称尚未在原图中定位，"
                      "请打开原页与原始照录核对。", True))
        if block_ids is not None:
            for issue in withheld:
                block_ids.setdefault(issue["issue_id"], []).append(f"courseware_{page['page']}_{index}")
        return parts
    pending = [i for i in issues if i["status"] == "pending"]
    settled = [i for i in issues if i["status"] != "pending"]
    region_spans = {}
    for region in page.get("coverage_regions", []):
        key = region["region_id"]
        label = region.get("expected", "")
        reasons = {"missing_required_region": "此段原文尚未能对应到当前正文。",
                   "overlapping_regions": "原件中的内容重叠，请对照该处的文字和公式。",
                   "embedded_content": "嵌入的图文尚未还原。", "formula_not_decoded": "此处公式尚未完整还原。",
                   "mixed_layout": "图文混排，阅读顺序待核。", "column_order_unverified": "分栏顺序待核。",
                   "position_unverified": "原页中的位置待核。", "damaged_text_layer": "文字层存在缺字。"}
        issue = {"issue_id": key, "bbox": region.get("bbox"), "coverage_gap": True,
                 "reason": reasons.get(region.get("reason"), "请核对原页的这处缺漏。"),
                 "reading": region.get("crop_text") or label,
                 "reading_source": "裁区照录，待核" if region.get("crop_text") else "原件文字线索"}
        if region.get("context") and region["context"] != label:
            issue["reason"] += " 邻近原文：" + str(region["context"])
        if region.get("source"):
            issue["evidence"] = [{"source": "原件" if region["source"] == "original" else region["source"]}]
        region_spans[key] = _region_spans(page, region)
        pending.append(issue)

    def bind(items, index):
        if block_ids is not None:
            for item in items:
                block_ids.setdefault(item["issue_id"], []).append(f"courseware_{page['page']}_{index}")

    ambiguous = page.get("receipt_ambiguity")
    if ambiguous:
        # A JSON example can contain arbitrary blank lines. Keep the complete
        # candidate and its source warning in one guarded unit for both indices.
        bind([ambiguous, *pending, *settled], 0)
        label = location(filename, page["page"], ambiguous)
        note = f"【待核对】{label}。这段 JSON 可能是课件中的代码示例，也可能是图像识别只返回了图解。请对照原页。"
        notes = [note, *(_note(i, filename, page["page"]) for i in pending), text]
        return [("\n".join(notes), True)]

    if not pending:
        if text:
            bind(settled, 0)
            return [(text, False)]
        if page.get("status") == "blank" or not page.get("issues"):
            return []
        return [(_note({"reason": "此页尚无可靠正文。"}, filename, page["page"]), True)]
    spans = [region_spans[i["issue_id"]] if i.get("coverage_gap") else _spans(text, i) for i in pending]
    paragraphs = list(re.finditer(r"\S[\s\S]*?(?=\n\s*\n|\Z)", text))
    parts = []
    attached = set()
    for para in paragraphs:
        if block_ids is not None:
            # The first block emitted for this paragraph retains its settled readings.
            bind((i for i in settled if isinstance(i.get("start"), int)
                  and para.start() <= i["start"] < para.end()), len(parts))
        matches = []
        for i, ranges in enumerate(spans):
            if any(start < para.end() and para.start() < end for start, end in ranges):
                matches.append(i)
        if matches:
            if any(pending[i].get("coverage_gap") for i in matches):
                bind([pending[i] for i in matches], len(parts))
                notes = [_note(pending[i], filename, page["page"]) for i in matches]
                parts.append(("\n".join(notes) + "\n待核对的原段：" + para.group(), True))
            elif len(matches) == 1 and len(para.group()) < 1200:
                bind([pending[matches[0]]], len(parts))
                note = _note(pending[matches[0]], filename, page["page"])
                parts.append((note + "\n待核对的原段：" + para.group(), True))
            else:
                # Preserve the surrounding lesson once, without presenting any disputed
                # reading on its own. Each occurrence has one independently searchable unit.
                safe = para.group()
                covered = sorted(
                    {
                        (max(a, para.start()), min(b, para.end()))
                        for i in matches
                        for a, b in spans[i]
                        if a < para.end() and para.start() < b
                    }
                )
                merged = []
                for a, b in covered:
                    if merged and a < merged[-1][1]:
                        merged[-1] = (merged[-1][0], max(b, merged[-1][1]))
                    else:
                        merged.append((a, b))
                for a, b in reversed(merged):
                    safe = (
                        safe[: a - para.start()] + "〔此处有待核对读法〕" + safe[b - para.start() :]
                    )
                parts.append((safe, False))
                for i in matches:
                    if i not in attached:
                        bind([pending[i]], len(parts))
                        parts.append((_note(pending[i], filename, page["page"]), True))
            attached.update(matches)
        else:
            parts.append((para.group(), False))
    for i, issue in enumerate(pending):
        if i not in attached:
            bind([issue], len(parts))
            parts.append((_note(issue, filename, page["page"]), True))
    return parts


def guarded_output(output, window, block_by_id):
    """Reattach server-owned uncertainty even if the model dropped it or emitted no question."""
    guards = {b["id"]: block_by_id[b["id"]] for b in window.get("blocks", []) if guarded(b)}
    if not guards:
        return output

    def references(value):
        if isinstance(value, dict):
            if value.get("block_id") in guards:
                yield value["block_id"]
            for v in value.values():
                yield from references(v)
        elif isinstance(value, (list, tuple)):
            for v in value:
                yield from references(v)

    def review_card(ids, row=None):
        refs = [r for r in (row or {}).get("source_refs", []) if r["block_id"] not in guards]
        for ident in ids:
            # The anchor binds the exact formal block; the full warning stays in the statement.
            refs.append({"block_id": ident, "quote": guards[ident]["text"] if len(guards[ident]["text"]) <= 4000 else pointer(guards[ident]["text"])})
        safe = "\n".join(r["quote"] for r in refs if r["block_id"] not in guards)
        return {
            "text": "\n".join(filter(None, [safe, *(guards[i]["text"] for i in ids)])),
            "number": (row or {}).get("number"),
            "question_type": None,
            "source_refs": refs,
            "extraction_status": "incomplete",
            "missing_parts": ["请核对原件，当前读法不能用作唯一标准答案。"],
            "concept_names": [],
            "source_answer": None,
            "source_analysis": None,
        }

    questions = []
    touched, covered = set(), set()
    for idx, row in enumerate(output.get("questions", [])):
        ids = list(dict.fromkeys(references(row)))
        if ids:
            touched.add(idx)
            covered.update(ids)
            questions.append(review_card(ids, row))
        else:
            questions.append(row)
    questions.extend(review_card([ident]) for ident in guards if ident not in covered)
    return {
        **output,
        "questions": questions,
        "concepts": [c for c in output.get("concepts", []) if not list(references(c))],
        "exam_signals": [c for c in output.get("exam_signals", []) if not list(references(c))],
        "relations": [
            r
            for r in output.get("relations", [])
            if r["from_question"] not in touched and r["to_question"] not in touched
        ],
    }


def review_notes(subject_id, term=None):
    """Only cite current, manually indexed formal revisions in the requested subject/term."""
    from deeptutor.subjects import material_reader, material_text, study_index

    index = study_index.read_index(subject_id) or {}
    if not index.get("source_set"):
        return []
    notes = []
    pointers = material_text.read_state(subject_id)["materials"]
    for source in index.get("source_set", []):
        mid, rev = source["material_id"], source.get("text_revision")
        pointer = pointers.get(mid, {})
        if not rev or rev != pointer.get("text_revision"):
            continue
        record = material_reader.get_material(subject_id, mid)[1]
        if (term and record.get("term") != term) or not material_text._pointer_matches(
            pointer, record
        ):
            continue
        blocks = material_text.read_revision(subject_id, mid, rev)["blocks"]
        notes.extend(b["text"] for b in blocks if guarded(b))
    return list(dict.fromkeys(notes))
