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


def page_parts(page, filename, *, block_ids=None):
    """Split at paragraph boundaries; exact source text stays in the immutable sidecar."""
    text = page["text"]
    issues = page.get("semantic_issues", [])
    pending = [i for i in issues if i["status"] == "pending"]
    settled = [i for i in issues if i["status"] != "pending"]

    def bind(items, index):
        if block_ids is not None:
            for item in items:
                block_ids.setdefault(item["issue_id"], []).append(f"courseware_{page['page']}_{index}")

    if not pending:
        if text:
            bind(settled, 0)
            return [(text, False)]
        if page.get("status") == "blank" or not page.get("issues"):
            return []
        return [(_note({"reason": "此页尚无可靠正文。"}, filename, page["page"]), True)]
    spans = [_spans(text, issue) for issue in pending]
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
            if len(matches) == 1 and len(para.group()) < 1200:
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
