"""Local, source-bound readings for a single slide. Raw candidates are never rewritten."""

from __future__ import annotations

import hashlib
import json
import re
import struct
import unicodedata
import zipfile
from functools import cached_property

from deeptutor.subjects import courseware_comparison, document_fidelity as fidelity


def digest(value):
    return hashlib.sha256(
        json.dumps(value, ensure_ascii=False, sort_keys=True).encode()
    ).hexdigest()


def damaged_text(text):
    """Keep isolated custom-font glyphs. Reject unmapped runs and shattered font streams."""
    visible = [c for c in text if not c.isspace()]
    damaged = sum(unicodedata.category(c) == "Co" or c == "\ufffd" for c in visible)
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    fragmented = len(lines) >= 12 and sum(len(s) <= 2 for s in lines) >= 0.70 * len(lines)
    return damaged >= 4 and (fragmented or damaged >= 0.15 * len(visible))


def wmf_lhs(raw):
    """Read a narrowly defined label from original WMF text runs, without executing the metafile."""
    if len(raw) < 40 or raw[:4] != b"\xd7\xcd\xc6\x9a" or raw[24:26] != b"\x09\x00":
        return None
    slots, selected, runs = {}, None, []
    pos = 40
    while pos + 6 <= len(raw):
        size, op = struct.unpack_from("<IH", raw, pos)
        end = pos + 2 * size
        if size < 3 or end > len(raw):
            return None
        args = raw[pos + 6 : end]
        pos = end
        if op == 0:
            break
        if op in {0x02FA, 0x02FB}:  # pen/font in the WMF handle table
            slot = next((i for i in range(64) if i not in slots), None)
            if slot is None:
                return None
            slots[slot] = (
                (args[13], args[18:].split(b"\0")[0]) if op == 0x02FB and len(args) >= 20 else None
            )
        elif op in {0x012D, 0x01F0} and len(args) == 2:
            slot = int.from_bytes(args, "little")
            if op == 0x01F0:
                slots.pop(slot, None)
            else:
                selected = slots.get(slot)
        elif op == 0x0A32:
            if len(args) < 8 or not selected:
                return None
            y, x, count, flags = struct.unpack_from("<hhHH", args)
            if flags or count > len(args) - 8 or not count:
                return None
            chars = args[8 : 8 + count]
            if not chars.isascii():
                return None
            charset, font = selected
            literal = charset == 0 and font in {
                b"Times New Roman",
                b"Arial",
                b"Cambria",
                b"Cambria Math",
            }
            if not literal and not (charset == 2 and font == b"Symbol" and chars == b"="):
                runs.append((x, y, "?"))
            else:
                runs.append((x, y, chars.decode("ascii")))
        elif op not in {0x0209, 0x0102, 0x0201, 0x012E, 0x020B, 0x020C, 0x0626, 0x0214, 0x0213}:
            return None
    else:
        return None
    eq = [r for r in runs if r[2] == "="]
    if len(eq) != 1:
        return None
    xeq, baseline, _ = eq[0]
    lhs = sorted(r for r in runs if r[0] < xeq)
    if len(lhs) != 5 or len({x for x, _, _ in lhs}) != 5:
        return None
    fn, sub, left, var, right = lhs
    if not (
        re.fullmatch("[A-Za-z]", fn[2])
        and sub[2].isdigit()
        and left[2] == "("
        and re.fullmatch("[A-Za-z]", var[2])
        and right[2] == ")"
        and sub[1] > baseline
        and all(r[1] == baseline for r in (fn, left, var, right))
    ):
        return None
    return f"{fn[2]}_{{{sub[2]}}}({var[2]})"


class OriginalPreviews:
    def __init__(self, path, source_hash):
        self.path, self.source_hash = path, source_hash

    @cached_property
    def matches(self):
        with self.path.open("rb") as stream:
            return hashlib.file_digest(stream, "sha256").hexdigest() == self.source_hash

    def lhs(self, row):
        from deeptutor.services.parsing import pptx_formula_objects as pptx

        ref = row.get("preview_ref") or ""
        if (
            row.get("preview_scope") != "object"
            or row.get("source_sha256") != self.source_hash
            or not re.fullmatch(r"ppt/media/[^/\\]+\.wmf", ref, re.I)
        ):
            return None
        try:
            if self.matches:
                with zipfile.ZipFile(self.path) as archive:
                    raw = pptx._read_member(archive, ref)
                label = wmf_lhs(raw)
                if label:
                    return label, hashlib.sha256(raw).hexdigest()
        except (OSError, KeyError, zipfile.BadZipFile, ValueError, RuntimeError):
            pass
        return None


def _visible_reference_text(page):
    """Admit the page-wide glyph stream only when later paint cannot mask its characters."""
    spans = page.get_texttrace()
    if not spans or any(
        s.get("type") not in (0, 1) or s.get("opacity", 1) < 0.9
        or "glyphless" in s.get("font", "").lower() for s in spans
    ):
        return ""

    def intersect(a, b):
        return a[0] < b[2] and b[0] < a[2] and a[1] < b[3] and b[1] < a[3]

    # The text and bbox logs share display-list sequence numbers. In particular,
    # a white rectangle painted after a formula leaves its hidden text extractable.
    paints = page.get_bboxlog()
    # Index potential occluders by page-space cells. The bins only narrow the
    # search; glyph intersection and paint order decide whether a region is usable.
    step = max(1, max(page.rect.width, page.rect.height) / 32)

    def cells(box):
        x0, y0, x1, y1 = (max(0, min(32, int(v // step))) for v in box)
        return ((x, y) for x in range(x0, x1 + 1) for y in range(y0, y1 + 1))

    bins = {}
    for pos, (kind, box) in enumerate(paints):
        if kind != "ignore-text":
            for cell in cells(box):
                bins.setdefault(cell, []).append(pos)
    for span in spans:
        indices = {pos for cell in cells(span["bbox"]) for pos in bins.get(cell, ())
                   if pos > span["seqno"]}
        for pos in indices:
            box = paints[pos][1]
            if intersect(span["bbox"], box) and any(
                not chr(code).isspace() and intersect(char_box, box)
                for code, _, _, char_box in span["chars"]
            ):
                return ""
    return page.get_text(sort=True)


def reference_glyphs(sid, record, state):
    """Only separately bound, visible PDF glyphs may support a source-object reading."""
    import pymupdf
    from deeptutor.subjects import courseware_reference

    if not state.get("layout_reference"):
        return {}
    from deeptutor.subjects.workbench_errors import WorkbenchError

    try:
        binding = courseware_reference.bound(sid, record)
        if not binding:
            return {}
        asset, ref = binding
        if ref["source_sha256"] != record["sha256"]:
            return {}
        document = pymupdf.open(asset)
    except (OSError, ValueError, RuntimeError, WorkbenchError):
        # The reference is supplementary. Losing it invalidates its votes,
        # while the rest of the draft and its independent evidence remain readable.
        return {}
    result = {}
    with document as pdf:
        if len(pdf) != len(ref["slide_ids"]):
            return {}
        for key, row in state["pages"].items():
            n = int(key)
            ev = row.get("evidence") or {}
            if not 1 <= n <= len(pdf) or ref["slide_ids"][n - 1] != row.get("slide_id"):
                continue
            if ev.get("pdf_sha256") != ref["pdf_sha256"] or ev.get("physical_page") != n:
                continue
            try:
                value = _visible_reference_text(pdf[n - 1])
            except (OSError, ValueError, RuntimeError):
                continue
            if value.strip() and len(value) <= 100000 and not damaged_text(value):
                result[n] = {
                    "engine": "bound_pdf_glyphs",
                    "physical_number": n,
                    "source_sha256": record["sha256"],
                    "text": value,
                    "pdf_sha256": ref["pdf_sha256"],
                    "artifact_sha256": digest([ref["pdf_sha256"], n, value]),
                }
    return result


def reference_differences(reference, parser, text, unit):
    """Compare to the visible reference first. A separate parser may dispute, never duplicate, its vote."""
    primary = courseware_comparison.local_differences(reference["text"], text, unit)
    if not (parser.get("text") and parser.get("engine") == "mineru"
            and parser.get("source_sha256") == reference["source_sha256"]
            and parser.get("physical_number") == reference["physical_number"]
            and parser.get("artifact_sha256")):
        return primary
    if parser["text"].strip() == reference["text"].strip():
        return primary

    disagreements = courseware_comparison.local_differences(parser["text"], reference["text"], None)
    for diff in primary:
        span = diff["candidate_span"]
        for conflict in disagreements:
            contrary = conflict["transcript_span"]
            if max(span["start"], contrary["start"]) < min(span["end"], contrary["end"]) or span == contrary:
                diff["conflicting_artifact"] = parser["artifact_sha256"]
                break

    def reading_key(diff):
        span = diff["transcript_span"]
        return (span["start"], span["end"], diff.get("quoted_text"), diff.get("code"))

    seen = {reading_key(diff) for diff in primary}
    for diff in courseware_comparison.local_differences(parser["text"], text, unit):
        if reading_key(diff) not in seen:
            # A reading absent from the reference can be considered by the reviewer.
            # Its parser hash must never be presented as a vote from the bound PDF.
            diff["parser_only_artifact"] = parser["artifact_sha256"]
            diff["conflicting_artifact"] = reference["artifact_sha256"]
            primary.append(diff)
    return primary


def _math_signature(text):
    return fidelity.formula_tokens(re.sub(r"\\mathit\{([^{}]+)\}", r"\1", text))


def _count(stream, needle):
    return sum(stream[i : i + len(needle)] == needle for i in range(len(stream) - len(needle) + 1))


def _native_witness(parser, difference, objects, reading, reading_tokens):
    old = difference.get("transcript_text") or ""
    new = difference.get("quoted_text") or ""

    # Structural changes, script levels and TeX commands taking arguments cannot be
    # applied as a single-character replacement. Preserve them for human comparison.
    def glyph(token):
        if re.fullmatch(r"\\[A-Za-z]+", token):
            token = fidelity._TEX_SYMBOLS.get(token[1:], "")
        return (
            len(token) == 1
            and (token.isascii() or "GREEK" in unicodedata.name(token, ""))
            and token.isalnum()
        )

    if not glyph(old) or not glyph(new):
        return None
    span = difference.get("transcript_span") or {}
    positions = [
        i
        for i, (_, a, b) in enumerate(reading_tokens)
        if (a, b) == (span.get("start"), span.get("end"))
    ]
    if len(positions) != 1 or reading[span["start"] : span["end"]] != old:
        return None
    j = positions[0]
    if new.startswith("\\") and not any(
        m.start() <= span["start"] < m.end()
        for m in courseware_comparison.MATH_SPAN.finditer(reading)
    ):
        return None
    observed = [v for v, _, _ in reading_tokens]

    span = difference.get("candidate_span") or {}
    raw = parser.get("text", "")
    if raw[span.get("start") : span.get("end")] != new:
        return None
    tokens = fidelity._token_spans(raw, math=True)
    positions = [
        i
        for i, (_, start, end) in enumerate(tokens)
        if (start, end) == (span.get("start"), span.get("end"))
    ]
    if len(positions) != 1:
        return None
    i = positions[0]
    stream = [t[0] for t in tokens]
    for left, right in ((4, 6), (3, 7), (5, 5)):
        if i < left or i + right >= len(stream):
            continue
        needle = stream[i - left : i + right + 1]
        wrong = observed[j - left : j + right + 1] if j >= left else []
        if (
            len(wrong) != len(needle)
            or wrong[:left] != needle[:left]
            or wrong[left + 1 :] != needle[left + 1 :]
            or _count(observed, wrong) != 1
            or _count(stream, needle) != 1
        ):
            continue
        matches = [obj for obj, sig in objects if _count(sig, needle) == 1]
        if len(matches) == 1 and sum(_count(sig, needle) for _, sig in objects) == 1:
            return matches[0]
    return None


# Match written triangle names only in an explicit pair. Preserve subscript vs baseline digits.
_vertex = r"(?:[A-Z]|[₀-₉]|_[0-9]|_\{[0-9]+\})"
_pair = re.compile(
    r"(?:△|∆|Δ|𝛥|\\triangle\s*|\\Delta\s*)\s*("
    + _vertex
    + r"+)\s*(?:~|∼|\\sim\b|\\textasciitilde\b)\s*(?:△|∆|Δ|𝛥|\\triangle\s*|\\Delta\s*)\s*("
    + _vertex
    + r"+)(?![\w{_^])"
)


def _triangles(text):
    return list(_pair.finditer(text))


def _vertices(value):
    return re.sub(
        r"_\{(\d+)\}",
        r"_\1",
        value.translate({ord(c): "_" + str(i) for i, c in enumerate("₀₁₂₃₄₅₆₇₈₉")}),
    )


def _triangle_object(text):
    text = re.sub(r"\\mathit\{([^{}]+)\}", r"\1", text)
    text = re.sub(r"\{([A-Z])\}", r"\1", text)
    return text.replace(r'{\char"7E}', "~")


def assess(
    *,
    source,
    page,
    slide,
    text,
    parser,
    differences,
    objects,
    previews,
    evidence,
    decisions,
    automatic,
    peer_parser=None,
    support_issues=(),
):
    """Return draft text, per-occurrence decisions and changed source spans."""
    material = parser.get("source_sha256") == source and parser.get("physical_number") == page
    # A parser receipt without an independently identified document-reading engine cannot vote.
    independent = (
        material
        and parser.get("engine") in {"mineru", "bound_pdf_glyphs"}
        and bool(parser.get("artifact_sha256"))
    )
    bound_reference = independent and parser["engine"] == "bound_pdf_glyphs"
    peer = peer_parser or {}
    peer_text = peer.get("text", "") if (
        bound_reference and peer.get("engine") == "mineru"
        and peer.get("physical_number") == page and peer.get("source_sha256") == source
        and peer.get("artifact_sha256")
    ) else ""
    source_objects = [
        o
        for o in objects
        if o.get("source_sha256") == source
        and o.get("payload_digest")
        and o.get("slide", page) == page
    ]
    indexed = (
        [
            (o, _math_signature(o["render_text"]))
            for o in source_objects
            if o.get("render_text") and o.get("status") in {"verified", "partial"}
        ]
        if independent and differences
        else []
    )
    reading_tokens = fidelity._token_spans(text, math=True) if indexed else []
    items = list(support_issues)
    for diff in differences:
        code = diff["code"]
        other = diff.get("quoted_text") or ""
        read = diff.get("transcript_text") or ""
        span = diff.get("transcript_span") or {}
        a, b = span.get("start"), span.get("end")
        located = (
            type(a) is int and type(b) is int and 0 <= a <= b <= len(text) and text[a:b] == read
        )
        obj = next(
            (o for o in source_objects if o["occurrence_id"] == diff.get("occurrence_id")), None
        )
        label = (
            "原生公式"
            if obj
            else parser.get("source_label")
            or (
                "版式参考文字层"
                if parser.get("engine") == "bound_pdf_glyphs"
                else "文档解析"
                if material
                else "原生文字层"
            )
        )
        proofs = (
            [obj["payload_digest"]]
            if obj
            else [parser.get("artifact_sha256") or digest(evidence.get("native_text", ""))]
        )
        disputed = diff.get("conflicting_artifact")
        if diff.get("parser_only_artifact"):
            label, proofs = "文档解析", [diff["parser_only_artifact"]]
        corroborator = None
        if independent and not disputed and located and not obj and other and code == "critical_symbol_difference":
            witness = _native_witness(parser, diff, indexed, text, reading_tokens)
            if witness and witness["payload_digest"] != parser["artifact_sha256"]:
                corroborator = ("原生公式对象", witness["payload_digest"])
        if (
            located
            and obj
            and code == "native_formula_conflict"
            and previews
            and other.count("=") == read.count("=") == 1
        ):
            lhs = other.partition("=")[0]
            # Change only the disputed left side; keep the OCR right side exactly as written.
            check = previews.lhs(obj)
            other_rhs = courseware_comparison._equation_sides(_math_signature(other))[1]
            read_rhs = courseware_comparison._equation_sides(_math_signature(read))[1]
            if (
                check
                and other_rhs
                and other_rhs == read_rhs
                and _math_signature(check[0]) == _math_signature(lhs)
                and _math_signature(lhs) != _math_signature(read.partition("=")[0])
            ):
                other, read = check[0], read.partition("=")[0]
                b = a + len(read)
                corroborator = ("原件内嵌公式预览", check[1])
                if bound_reference:
                    reference_tokens = _math_signature(parser["text"])
                    whole = _math_signature(diff["quoted_text"])
                    original = _math_signature(diff["transcript_text"])
                    if (_count(reference_tokens, whole) == 1 and not _count(reference_tokens, original)
                            and not (peer_text and _count(_math_signature(peer_text), original))):
                        corroborator = ("版式参考文字层", parser["artifact_sha256"])
                    else:
                        disputed, corroborator = parser["artifact_sha256"], None
        if code == "native_formula_unlocated":
            parsed = _triangles(_triangle_object(other))
            if not parsed:
                continue  # An unlocated object alone is not a claim of a wrong reading.
            t = parsed[0]
            copies = [m for m in _triangles(text) if _vertices(m[1]) == _vertices(t[1])]
            if len(parsed) == 1 and len(copies) == 1:
                m = copies[0]
                if _vertices(m[2]) == _vertices(t[2]):
                    continue
                read, other = m[2], t[2]
                a, b = m.span(2)
                located = True
                parser_pairs = [
                    p
                    for p in _triangles(parser["text"] if independent else "")
                    if _vertices(p[1]) == _vertices(t[1])
                ]
                if len(parser_pairs) == 1 and _vertices(parser_pairs[0][2]) == _vertices(other):
                    # Preserve plain text typography when the OCR line is outside math delimiters.
                    if not any(
                        mo.start() <= a < mo.end()
                        for mo in courseware_comparison.MATH_SPAN.finditer(text)
                    ):
                        other = re.sub(
                            r"_\{(\d+)\}|_(\d)",
                            lambda m: (m[1] or m[2]).translate(
                                str.maketrans("0123456789", "₀₁₂₃₄₅₆₇₈₉")
                            ),
                            other,
                        )
                    corroborator = (
                        "版式参考文字层"
                        if parser.get("engine") == "bound_pdf_glyphs"
                        else "文档解析",
                        parser["artifact_sha256"],
                    )
                    peers = [p for p in _triangles(peer_text) if _vertices(p[1]) == _vertices(t[1])]
                    if peers and (len(peers) != 1 or _vertices(peers[0][2]) != _vertices(other)):
                        disputed, corroborator = peer["artifact_sha256"], None
            else:
                read = "对应位置尚未确定"
        if not other and not read:
            continue
        uid = digest(
            [
                source,
                page,
                slide,
                code,
                obj and obj["occurrence_id"],
                other,
                read,
                text[max(0, a - 32) : b + 32] if located else None,
                proofs,
                corroborator,
                evidence.get("image_sha256"),
            ] + ([disputed] if disputed else [])
        )
        # Identical page passages can legitimately repeat. Never alias their decisions.
        item = dict(
            issue_id=uid,
            kind=code,
            page=page,
            slide_id=slide,
            bbox=diff.get("bbox"),
            source_sha256=source,
            start=a if located else None,
            end=b if located else None,
            reading=read,
            alternative=other,
            reading_source="当前草稿",
            alternative_source=label,
            evidence=[{"source": label, "sha256": proofs[0]}],
            reason="局部读法存在差异" if located else "尚不能唯一定位原生公式",
        )
        if disputed:
            item.update(reason="版式参考与文档解析未共同支持此处读法，请对照原页。",
                        conflicting_artifact=disputed)
        if corroborator:
            item["evidence"].append({"source": corroborator[0], "sha256": corroborator[1]})
        items.append(item)
    ids = {}
    for item in items:
        uid = item["issue_id"]
        ids[uid] = ids.get(uid, 0) + 1
    for item in items:
        if ids[item["issue_id"]] > 1:
            item["issue_id"] = digest([item["issue_id"], item["start"]])
        action = decisions.get(item["issue_id"])
        item["status"] = "pending"
        if action == "keep":
            item["status"] = "resolved"
        elif item.get("display_alternatives") and not action and automatic:
            item["show_both"] = True
            item["replace"] = True
        elif item.get("quarantine") and action != "adopt":
            if automatic:
                item["replace"] = True
        elif item["start"] is not None and (
            action == "adopt" or (not action and automatic and len(item["evidence"]) == 2)
        ):
            item["status"] = "resolved" if action == "adopt" else "auto_corrected"
            item["replace"] = True
    # Do not silently choose between competing replacements on overlapping source characters.
    ordered = sorted((i for i in items if i["start"] is not None), key=lambda i: (i["start"], i["end"]))
    # Check immutable input coordinates before translating either endpoint to the output.
    # Equal-start insertions compete for the same anchor, including two zero-length edits.
    furthest_end = -1
    previous_start = None
    for idx, item in enumerate(ordered):
        a, b = item["start"], item["end"]
        next_start = ordered[idx + 1]["start"] if idx + 1 < len(ordered) else None
        overlap = (furthest_end > a or previous_start == a or
                   (next_start is not None and (next_start == a or next_start < b)))
        if item.get("replace") and overlap:
            item.pop("replace")
            item["status"] = "pending"
        furthest_end = max(furthest_end, b)
        previous_start = a
    out = []
    cursor = 0
    delta = 0
    for item in ordered:
        a, b = item["start"], item["end"]
        item["source_span"] = [a, b]
        item["start"], item["end"] = a + delta, b + delta
        if item.pop("replace", False):
            show_both = item.pop("show_both", False)
            replacement = (f"〔署名待核：{item['reading']} / {item['alternative']}〕"
                           if show_both else item["alternative"])
            if re.search(r"\\[a-zA-Z]+$", replacement) and re.match(r"[a-zA-Z]", text[b : b + 1]):
                replacement += " "
            out.extend((text[cursor:a], replacement))
            cursor = b
            delta += len(replacement) - len(item["reading"])
            item["end"] = b + delta
            if show_both:
                item["displayed_alternatives"] = True
            elif item.get("quarantine"):
                item["withheld"] = True
            else:
                item["applied"] = True
    return "".join(out) + text[cursor:], items
