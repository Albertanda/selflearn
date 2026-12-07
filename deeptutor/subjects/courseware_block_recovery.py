"""Offline readings of missing blocks, bound to a particular source and comparison export."""

from __future__ import annotations

from collections import defaultdict
import hashlib
import os
from pathlib import Path
import re
import tempfile

import pymupdf

from deeptutor.subjects import courseware_layout as layout
from deeptutor.subjects import json_store, source_ocr, store, uploads
from deeptutor.subjects.workbench_errors import WorkbenchCode, WorkbenchError


def _signature(page):
    import numpy as np
    from PIL import Image

    # Normalize page size and contrast. Blank pages and repeated templates do not
    # identify a slide. This signal only registers a page; it never validates words.
    pix = page.get_pixmap(
        matrix=pymupdf.Matrix(100 / page.rect.width, 80 / page.rect.height),
        colorspace=pymupdf.csGRAY,
        alpha=False,
    )
    image = Image.frombytes("L", (pix.width, pix.height), pix.samples)
    raster = np.asarray(image.resize((60, 48), Image.Resampling.BILINEAR), dtype=np.float32)
    v = (raster - raster.mean()).ravel()
    norm = np.linalg.norm(v)
    return v / norm if norm > 100 else v * 0


def _different_reading_pixels(a, b):
    # Compare at the actual PDF page OCR resolution in RGB with the same source
    # geometry. A thumbnail is enough to reject equality, never to grant it.
    # Refuse very large duplicate previews conservatively without allocating
    # unbounded rasters: None is inconclusive and cannot give an extra vote.
    if a.rect != b.rect:
        return True
    if 4 * a.rect.width * a.rect.height > 8_000_000:
        return None

    def digest(p):
        image = p.get_pixmap(matrix=pymupdf.Matrix(2, 2), colorspace=pymupdf.csRGB, alpha=False)
        return (image.width, image.height, hashlib.sha256(image.samples_mv).digest())

    return digest(a) != digest(b)


def _page_matches(a, b, *, distinct_pixels=None):
    import numpy as np

    if len(a) != len(b) or not len(a):
        raise WorkbenchError(WorkbenchCode.INVALID_INPUT, detail="参考 PDF 页数与原课件不同。")
    src = np.stack([_signature(page) for page in a])
    ref = np.stack([_signature(page) for page in b])
    # The two competing bests (row and column) exclude the proposed same-index
    # page. Compute them in blocks instead of materializing a deck-sized square.
    top_row = np.zeros(len(a))
    top_col = np.zeros(len(a))
    scores = np.empty(len(a))
    for start in range(0, len(a), 32):
        block = src[start : start + 32] @ ref.T
        local = np.arange(len(block))
        indices = start + local
        scores[indices] = block[local, indices]
        block[local, indices] = -1
        top_row[indices] = block.max(axis=1)
        top_col = np.maximum(top_col, block.max(axis=0))
    matches = []
    for i, score in enumerate(scores):
        if score >= 0.62 and score - max(0.0, top_row[i], top_col[i]) >= 0.055:
            matches.append(i + 1)
            if distinct_pixels is not None and (
                not np.array_equal(src[i], ref[i]) or _different_reading_pixels(a[i], b[i]) is True
            ):
                distinct_pixels.append(i + 1)
    return matches


def bind(sid, mid, stream, *, expected, confirmed_order):
    from deeptutor.subjects import (
        courseware_drafts as drafts,
    )
    from deeptutor.subjects import (
        courseware_preparation,
        courseware_reference,
    )

    rec = drafts._record(sid, mid)
    if not confirmed_order or Path(rec["filename"]).suffix.lower() not in {".pptx", ".ppt"}:
        raise WorkbenchError(
            WorkbenchCode.INVALID_INPUT, detail="请先确认参考 PDF 对应同一课件和演示顺序。"
        )
    state = drafts._state(sid, mid)
    if not state or not drafts._match(rec, state):
        raise WorkbenchError(WorkbenchCode.DOC_SOURCE_CHANGED)
    drafts._check(drafts.view(sid, mid), expected)
    root = drafts._root(sid, mid)
    with tempfile.TemporaryDirectory(dir=root) as temp:
        incoming = Path(temp) / "comparison.pdf"
        digest = hashlib.sha256()
        with incoming.open("wb") as out:
            while chunk := stream.read(1024 * 1024):
                if out.tell() + len(chunk) > uploads.max_file_size():
                    raise WorkbenchError(
                        WorkbenchCode.INVALID_INPUT, detail="参考 PDF 超出上传大小限制。"
                    )
                digest.update(chunk)
                out.write(chunk)
        sha = digest.hexdigest()
        source, info = courseware_preparation.reference_pdf(sid, rec)
        try:
            with pymupdf.open(source) as a, pymupdf.open(incoming) as b:
                if not b.is_pdf or b.needs_pass or len(b) != state["total_pages"]:
                    raise WorkbenchError(
                        WorkbenchCode.INVALID_INPUT, detail="请提供同一页数的未加密参考 PDF。"
                    )
                distinct_pixels = []
                matches = _page_matches(a, b, distinct_pixels=distinct_pixels)
        except (ValueError, RuntimeError) as exc:
            raise WorkbenchError(
                WorkbenchCode.INVALID_INPUT, detail="参考 PDF 无法读取或无法渲染。"
            ) from exc
        if not matches:
            raise WorkbenchError(
                WorkbenchCode.INVALID_INPUT, detail="未找到版面唯一对应的页，请检查文件和导出顺序。"
            )
        ref = {
            "source_sha256": rec["sha256"],
            "pdf_sha256": sha,
            "tested_pdf_sha256": info["pdf_sha256"],
            "total_pages": len(info["slide_ids"]),
            "slide_ids": info["slide_ids"],
            "matched_pages": matches,
            "distinct_raster_pages": distinct_pixels,
        }
        with json_store.json_transaction(store.subject_dir(sid)):
            live = drafts._state(sid, mid)
            drafts._check(drafts.view(sid, mid), expected)
            if not drafts._match(drafts._record(sid, mid), live):
                raise WorkbenchError(WorkbenchCode.DOC_SOURCE_CHANGED)
            os.replace(incoming, courseware_reference._asset(sid, mid, sha))
            live["comparison_reference"] = ref
            drafts._save(sid, mid, live)
    return {"pages": ref["total_pages"], "verified_pages": len(matches), "sha256": sha}


def unbind(sid, mid, *, expected):
    from deeptutor.subjects import courseware_drafts as drafts

    with json_store.json_transaction(store.subject_dir(sid)):
        live = drafts._state(sid, mid)
        drafts._check(drafts.view(sid, mid), expected)
        if live and "comparison_reference" in live:
            del live["comparison_reference"]
            drafts._save(sid, mid, live)
    return {"pages": 0, "verified_pages": 0, "sha256": None}


def reference_readings(sid, record, state, needed):
    from deeptutor.subjects import courseware_reference

    ref = state.get("comparison_reference") or {}
    if not needed or ref.get("source_sha256") != record["sha256"]:
        return {}
    try:
        sha = ref["pdf_sha256"]
        asset = courseware_reference._asset(sid, record["material_id"], sha)
        if source_ocr._sha(asset) != sha:
            return {}
    except (KeyError, OSError, WorkbenchError):
        return {}
    matched = set(ref["matched_pages"]) & set(needed)
    if not matched:
        return {}
    pages = defaultdict(list)
    for item in source_ocr.load_pdf_page_artifact_versions(asset, full_sha=sha):
        n = item["page"]
        if n not in matched or not 1 <= n <= len(ref["slide_ids"]):
            continue
        src = state["pages"].get(str(n), {})
        if (
            ref["slide_ids"][n - 1] != src.get("slide_id")
            or src.get("evidence", {}).get("pdf_sha256") != ref["tested_pdf_sha256"]
        ):
            continue
        value = item["text"].removeprefix(f"【PDF第{n}页派生OCR，需人工核对】").strip()
        if value:
            pages[n].append(
                {
                    "text": value,
                    "artifact_sha256": item["artifact_sha256"],
                    "independent_raster": (
                        sha != ref["tested_pdf_sha256"]
                        and n in ref.get("distinct_raster_pages", [])
                    ),
                    "pdf_sha256": sha,
                    "page": n,
                    "slide_id": src.get("slide_id"),
                }
            )
    return pages


def _tokens(text):
    # Drop only layout commands, retaining math groups, operators, signs, case
    # and distinct Greek letters. Do not equate ungrouped division or exponents.
    text = re.sub(r"\\(?:left|right|bigg?[lr]?|Bigg?[lr]?|qquad|quad|[,;! ])(?![a-zA-Z])", "", text)
    text = re.sub(r"\\text\{[\s\u2000-\u200b]*\}", "", text)
    text = re.sub(r"\\(?:begin|end)\{(?:aligned|align\*?|cases|matrix|gathered)\}", r" \\\\ ", text)
    # Unicode script digits and named mathematical operators have unambiguous
    # typesetting equivalents. Preserve the exact character sequence and sign.
    for digits, marker in (("⁰¹²³⁴⁵⁶⁷⁸⁹", "^"), ("₀₁₂₃₄₅₆₇₈₉", "_")):
        table = str.maketrans(digits, "0123456789")
        text = re.sub(f"[{digits}]+", lambda m: marker + "{" + m[0].translate(table) + "}", text)
    text = text.replace("&", "").replace("−", "-").replace("′", "'").replace("\\prime", "'")
    for glyph, cmd in (
        ("π", "pi"),
        ("λ", "lambda"),
        ("Δ", "Delta"),
        ("Ω", "Omega"),
        ("∂", "partial"),
        ("∈", "in"),
        ("∞", "infty"),
        ("≤", "le"),
        ("≥", "ge"),
        ("ψ", "psi"),
        ("∑", "sum"),
    ):
        text = text.replace(glyph, "\\" + cmd + " ")
    text = re.sub(r"\\(le|ge)q\b", r"\\\1", text)
    text = re.sub(r"\\(?:mathrm|mathit|boxed)\{([A-Za-z0-9,()]+)\}", r"\1", text)
    tok = re.findall(r"\\\\|\\[A-Za-z]+|[A-Za-z]|\d+(?:\.\d+)?|[^\s]", text)
    # Assign explicit script groups even for a single glyph. Other single
    # glyph groups carry no grouping information, except macro arguments.
    out = []
    for i, t in enumerate(tok):
        if t in ("_", "^") and i + 1 < len(tok) and tok[i + 1] != "{":
            out.extend((t, "{", tok[i + 1], "}"))
        elif i and tok[i - 1] in ("_", "^") and t != "{":
            continue
        elif (
            t == "{"
            and i + 2 < len(tok)
            and tok[i + 2] == "}"
            and (i == 0 or tok[i - 1] not in ("_", "^", "}", "\\frac", "\\sqrt"))
        ):
            continue
        elif (
            t == "}"
            and i >= 2
            and tok[i - 2] == "{"
            and (i == 2 or tok[i - 3] not in ("_", "^", "}", "\\frac", "\\sqrt"))
        ):
            continue
        else:
            out.append(t)
    return out


def _positions(haystack, needle):
    if not needle:
        return []
    return [
        i
        for i in range(len(haystack) - len(needle) + 1)
        if haystack[i] == needle[0] and haystack[i : i + len(needle)] == needle
    ]


def _whole_span(words, tokens):
    hits = _positions(words, tokens)
    if len(hits) != 1:
        return None
    pos = hits[0]
    end = pos + len(tokens)
    if pos and words[pos - 1].isalnum() and tokens[0].isalnum():
        return None
    if end < len(words) and words[end].isalnum() and tokens[-1].isalnum():
        return None
    # An algebraic prefix is not a complete formula. Alignments, punctuation
    # and new TeX environments may delimit rows; operators cannot.
    if end < len(words) and words[end] in {
        "+",
        "-",
        "=",
        "^",
        "_",
        "/",
        "*",
        "<",
        ">",
        "\\le",
        "\\ge",
    }:
        return None
    if pos and words[pos - 1] in {"+", "-", "^", "_", "/", "*"} and tokens[0] != "=":
        return None
    return pos


def _archived_entries(src, source, n):
    from deeptutor.subjects import courseware_drafts as drafts
    from deeptutor.subjects import courseware_figures

    audit = src.get("receipt_recovery") or {}
    ev = src.get("evidence") or {}
    if audit.get("classification") != "figure_only" or ev.get("physical_page") != n:
        return []
    raw_hash = audit.get("raw_sha256")
    for key, mark in src.get("receipt_archive", {}).items():
        opt = src.get("versions", {}).get(key) or {}
        evidence = opt.get("evidence") or {}
        raw = opt.get("text") or ""
        if not (
            mark.get("cache_key") == audit.get("cache_key")
            and mark.get("raw_sha256") == raw_hash
            and raw_hash == hashlib.sha256(raw.encode()).hexdigest()
            and drafts._digest(
                [
                    opt.get("method"),
                    raw,
                    evidence.get("image_sha256"),
                    evidence.get("model_fingerprint"),
                    source,
                    n,
                ]
            )
            == key
            and evidence.get("image_sha256") == ev.get("image_sha256")
            and ev.get("image_sha256")
            and evidence.get("pdf_sha256") == ev.get("pdf_sha256")
            and ev.get("pdf_sha256")
        ):
            continue
        exhibit, error = courseware_figures.decode_exhibit_result(raw)
        if error or not exhibit:
            continue
        entries = []
        for group, field in (("objects", "label"), ("values", "value")):
            for r in exhibit.get(group, []) if isinstance(exhibit.get(group), list) else []:
                if not isinstance(r, dict) or not layout._box(r.get("bbox")):
                    continue
                value = r.get(field)
                if (
                    not isinstance(value, str)
                    or not 3 <= len(value) <= 4096
                    or not re.search(r"[=<>]|\\(?:frac|partial|int|sum|begin)", value)
                    or re.search(r"\.{3}|…|�|\[UNREADABLE\]", value)
                ):
                    continue
                entries.append(
                    {
                        "text": value,
                        "bbox": r["bbox"],
                        "receipt_sha256": raw_hash,
                        "image_sha256": ev["image_sha256"],
                        "field": group,
                    }
                )
        return entries
    return []


def _overlap(a, b):
    if not layout._box(a) or not layout._box(b):
        return 0.0
    # Spelling out a multi-line formula can make its estimated width imprecise;
    # the center and overlap must still identify the same original source shape.
    x, y = (a[0] + a[2]) / 2, (a[1] + a[3]) / 2
    if not (b[0] - 0.025 <= x <= b[2] + 0.025 and b[1] - 0.015 <= y <= b[3] + 0.015):
        return 0.0
    return (
        max(0, min(a[2], b[2]) - max(a[0], b[0]))
        * max(0, min(a[3], b[3]) - max(a[1], b[1]))
        / ((a[2] - a[0]) * (a[3] - a[1]))
    )


def _native_fragments(objects):
    for obj in objects:
        if obj.get("kind") != "ole_formula" or obj.get("status") not in {"verified", "partial"}:
            continue
        box = layout._box(obj.get("bbox"))
        expr = obj.get("render_text", "")
        if not box or not expr or "=" not in expr:
            continue
        lines = [expr]
        if r"\begin{matrix}" in expr:
            # A single original object may contain multiple cases. Retain the
            # row breaks without guessing the order of separate column groups.
            inner = (
                expr.removeprefix(r"\{")
                .removeprefix(r"\begin{matrix}")
                .removesuffix(r"\end{matrix}")
            )
            lines = inner.split(r"\\")
        for v in lines:
            v = v.strip().rstrip(",.;")
            if (
                not v
                or "=" not in v
                or any(x in v for x in ("⟦", "⟧", "…", "�", r"\sqrt{}", r"\frac{}"))
                or v.count("{") != v.count("}")
                or v.count(r"\begin{") != v.count(r"\end{")
                or re.search(r"\\(?:d?frac)\{[^{}]*\}\{\s*\}", v)
            ):
                continue
            yield {
                "text": v,
                "bbox": box,
                "field": "original_formula",
                "occurrence_id": obj["occurrence_id"],
                "original_status": obj["status"],
            }


def _crop_entries(figures, src, source, n):
    ev = src.get("evidence") or {}
    active = ev.get("active_figure_ids") or []
    for f in figures:
        outer = layout._box(f.get("bbox"))
        if (
            not outer
            or f.get("page") != n
            or f.get("source_sha256") != source
            or f.get("figure_id") not in active
            or f.get("slide_id") != src.get("slide_id")
            or not re.fullmatch(r"[a-f0-9]{64}", str(f.get("image_sha256", "")))
        ):
            continue
        x, y, x1, y1 = outer
        for o in f.get("objects", []):
            b = layout._box(o.get("bbox"))
            v = o.get("label") or ""
            if b and 3 <= len(v) <= 4096 and "=" in v and not re.search(r"…|\.{3}|�", v):
                yield {
                    "text": v,
                    "bbox": [
                        x + (x1 - x) * b[0],
                        y + (y1 - y) * b[1],
                        x + (x1 - x) * b[2],
                        y + (y1 - y) * b[3],
                    ],
                    "image_sha256": f["image_sha256"],
                    "figure_id": f["figure_id"],
                    "field": "crop_object",
                }


def source_suggestions(src, source, n, pieces, figures):
    readings = _archived_entries(src, source, n) + list(_crop_entries(figures, src, source, n))
    result = defaultdict(list)
    for r in readings:
        locations = [
            j
            for j, p in enumerate(pieces)
            if p["kind"] == "image" and _overlap(r["bbox"], p.get("bbox")) >= 0.55
        ]
        if len(locations) == 1 and not any(x["text"] == r["text"] for x in result[locations[0]]):
            result[locations[0]].append(r)
    return result


def _local_matches(src, source, n, pieces, objects, figures):
    result = defaultdict(list)
    native = list(_native_fragments(objects))
    for slot, rows in source_suggestions(src, source, n, pieces, figures).items():
        for reading in rows:
            tokens = _tokens(reading["text"])
            hits = [
                o
                for o in native
                if len(tokens) >= 5
                and (
                    _overlap(reading["bbox"], o["bbox"]) >= 0.5
                    or _overlap(o["bbox"], reading["bbox"]) >= 0.5
                )
                and _whole_span(_tokens(o["text"]), tokens) is not None
            ]
            if len(hits) != 1:
                continue
            source_obj = hits[0]
            if any(_tokens(k["text"]) == tokens for k in result[slot]):
                continue
            result[slot].append(
                dict(
                    reading,
                    occurrence_id=source_obj["occurrence_id"],
                    source_box=pieces[slot]["bbox"],
                    support="original_object",
                )
            )
        if slot in result:
            result[slot].sort(key=lambda r: (round(r["bbox"][1], 2), r["bbox"][0]))
    return dict(result)


def matched_readings(src, source, n, pieces, reference, objects=(), figures=()):
    """Only recover bounded literal spans with a unique independent reading."""
    if not reference:
        return _local_matches(src, source, n, pieces, objects, figures)
    refs = [(_tokens(item["text"]), item) for item in reference]
    chosen = defaultdict(list)
    whole = any(p["kind"] == "image" and not p.get("bbox") for p in pieces)
    evidence = (
        _archived_entries(src, source, n)
        + list(_native_fragments(objects))
        + list(_crop_entries(figures, src, source, n))
    )
    for entry in evidence:
        tokens = _tokens(entry["text"])
        if len(tokens) < 5:
            continue
        found = []
        for words, item in refs:
            if entry["field"] != "original_formula" and not item.get("independent_raster", True):
                break
            pos = _whole_span(words, tokens)
            if pos is None:
                break
            found.append((pos, item))
        if len(found) != len(refs):
            continue
        slots = [
            i
            for i, p in enumerate(pieces)
            if p["kind"] == "image"
            and p.get("reason")
            in {"formula_not_decoded", "overlapping_regions", "embedded_content"}
            and _overlap(entry["bbox"], p["bbox"]) >= 0.55
        ]
        if not slots and whole and entry.get("occurrence_id"):
            slots = [
                i
                for i, p in enumerate(pieces)
                if p["kind"] == "image"
                and not p.get("bbox")
                and entry["occurrence_id"] in p.get("occurrence_ids", ())
            ]
        if len(slots) == 1:
            i = slots[0]
            chosen[i].append(
                dict(
                    entry,
                    source_box=pieces[i]["bbox"] or entry["bbox"],
                    reference_order=found[0][0],
                    reference_pdf=found[0][1]["pdf_sha256"],
                    reference_artifacts=[f["artifact_sha256"] for _, f in found],
                )
            )
    result = {}
    for i, entries in chosen.items():
        entries.sort(key=lambda r: (r["reference_order"], -len(_tokens(r["text"]))))
        distinct = []
        for r in entries:
            if distinct:
                last = distinct[-1]
                last_tokens = _tokens(last["text"])
                offset = r["reference_order"] - last["reference_order"]
                tokens = _tokens(r["text"])
                if offset < len(last_tokens):
                    # Two sources can report the whole equation list and its
                    # clauses. Prefer the longer corroborated span only where
                    # both its contents and its original position overlap.
                    if (
                        last_tokens[offset : offset + len(tokens)] == tokens
                        and max(
                            _overlap(r["bbox"], last["bbox"]), _overlap(last["bbox"], r["bbox"])
                        )
                        >= 0.35
                    ):
                        continue
                    # Distinct nearby objects with a shared reference occurrence
                    # must not be deduplicated by string.
                    distinct = []
                    break
            distinct.append(r)
        if distinct and not any(
            b["bbox"][3] < a["bbox"][1] - 0.015 for a, b in zip(distinct, distinct[1:])
        ):
            result[i] = distinct
    return result


# Named coordinate points, keeping letter case, subscripts and signs distinct.
_NAME = r"[A-Za-z](?:_?\{\d+\}|_?\d+)?"
_COORD = rf"[+−-]?{_NAME}"
_TUPLE = re.compile(
    rf"(?<![A-Za-z])(?P<id>{_NAME})\s*\((?P<coords>{_COORD}(?:\s*,\s*{_COORD}){{1,3}})\)"
)


def caption_conflicts(native, text, figures, *, source, slide, page, candidate, decisions):
    """The same point may be labelled differently in prose and in the illustration."""
    from deeptutor.subjects.courseware_drafts import _digest

    def names(value):
        return (
            value.replace("{", "")
            .replace("}", "")
            .replace("_", "")
            .replace("−", "-")
            .replace(" ", "")
        )

    readings = []
    for f in figures:
        if f.get("source_sha256") != source or f.get("slide_id") != slide:
            continue
        for obj in f.get("objects", []):
            for mark in _TUPLE.finditer(obj.get("label", "")):
                readings.append((f, obj, mark))
    results = []
    for m in _TUPLE.finditer(text):
        literal = m.group(0)
        if literal not in native or text.count(literal) != 1:
            continue
        same = [(f, o, k) for f, o, k in readings if names(k["id"]) == names(m["id"])]
        if not same or len({names(k["coords"]) for _, _, k in same}) != 1:
            continue
        f, o, label = same[0]
        first = names(m["coords"]).split(",")
        second = names(label["coords"]).split(",")
        if (
            len(first) != len(second)
            or first == second
            or any(a.lstrip("+-") != b.lstrip("+-") for a, b in zip(first, second))
        ):
            continue
        uid = _digest(
            [
                source,
                slide,
                page,
                literal,
                m.start(),
                f["figure_id"],
                f.get("image_sha256"),
                label.group(0),
            ]
        )
        results.append(
            {
                "issue_id": uid,
                "kind": "source_caption_difference",
                "page": page,
                "slide_id": slide,
                "source_sha256": source,
                "bbox": f["bbox"],
                "start": None,
                "end": None,
                "reading": literal,
                "alternative": label.group(0),
                "reading_source": "原件正文",
                "alternative_source": "原页图中标注（图解读法）",
                "candidate_id": candidate,
                "reason": "图中标注与正文的坐标符号不同，请按原件分别保留并核对。",
                "evidence": [
                    {"source": "本页原生文字", "sha256": source},
                    {"source": "同页图解", "sha256": f.get("image_sha256")},
                ],
                "status": "resolved" if decisions.get(uid) == "keep" else "pending",
            }
        )
    return results


def order_recovered(pieces, reference, original_layout=()):
    """Insert supported readings among unlocated native paragraphs only at unique anchors."""
    # Never reorder located native regions, native paragraphs or original image gaps.
    originals = [r for r in pieces if r["kind"] != "image" and not r.get("recovery_evidence")]
    if len(originals) != 1 or originals[0]["kind"] != "text" or originals[0].get("bbox"):
        return pieces
    src = originals[0]
    paras = [t for t in re.split(r"\n\s*\n", src["text"]) if t.strip()]
    located = [r for r in original_layout if r["kind"] == "text" and r.get("bbox")]

    # Source-proven inline math and the parser may use different markup for
    # the same paragraph. Reuse the *source* textboxes only when all prose
    # and math, including distinct Greek spellings, are accounted for.
    def profile(text):
        value = re.sub(r"\\mathit\{([^{}]+)\}", r"\1", text).replace("*", "")
        for glyph, command in zip(
            "αβγδεζηθικλμνξπρστ υχψω".replace(" ", ""),
            "alpha beta gamma delta epsilon zeta eta theta iota kappa lambda mu nu xi pi rho sigma tau upsilon chi psi omega".split(),
        ):
            value = value.replace(glyph, chr(92) + command + " ")
        return tuple(_tokens(value))

    if len(located) == len(paras) > 1 and sorted(profile(r["text"]) for r in located) == sorted(
        profile(t) for t in paras
    ):
        bound = defaultdict(list)
        extras = [r for r in pieces if r.get("recovery_evidence")]
        for row in extras:
            x, y, w, z = row["recovery_evidence"].get("source_box") or row["bbox"]
            owners = []
            for k, r in enumerate(located):
                a, b, c, d = r["bbox"]
                if (
                    d <= y + 0.04
                    and y - d < 0.19
                    and min(c, w) - max(a, x) >= 0.45 * min(c - a, w - x)
                ):
                    owners.append((abs((a + c - x - w) / 2) + 2 * abs(y - d), k))
            owners.sort()
            if not owners or (len(owners) > 1 and owners[1][0] - owners[0][0] < 0.06):
                break
            bound[owners[0][1]].append(row)
        else:
            result = []
            for j, r in enumerate(located):
                result.append(r)
                result.extend(
                    sorted(bound[j], key=lambda row: row["recovery_evidence"]["reference_order"])
                )
            return result + [r for r in pieces if r["kind"] == "image"]

    ref = reference[0]["text"]
    anchors = []
    for j, para in enumerate(paras):
        words = re.findall(r"[A-Za-z]+|\d+|[\u3400-\u9fff]", para)
        for length in range(min(8, len(words)), 1, -1):
            matches = []
            for start in range(len(words) - length + 1):
                key = (
                    r"(?<!\w)"
                    + r"[^\w{}$]*".join(map(re.escape, words[start : start + length]))
                    + r"(?!\w)"
                )
                spans = list(re.finditer(key, ref))
                if len(spans) == 1:
                    matches.append(len(_tokens(ref[: spans[0].start()])))
            if matches:
                anchors.append((j, min(matches)))
                break
    if not anchors or any(y <= x for (_, x), (_, y) in zip(anchors, anchors[1:])):
        return pieces
    extras = [r for r in pieces if r.get("recovery_evidence")]
    at = defaultdict(list)
    for row in extras:
        pos = row["recovery_evidence"]["reference_order"]
        prior = [j for j, k in anchors if k <= pos]
        at[prior[-1] if prior else -1].append(row)

    def additions(index):
        return sorted(at[index], key=lambda r: r["recovery_evidence"]["reference_order"])

    result = list(additions(-1))
    for j, t in enumerate(paras):
        result.append(dict(src, text=t))
        result.extend(additions(j))
    return result + [r for r in pieces if r["kind"] == "image"]
