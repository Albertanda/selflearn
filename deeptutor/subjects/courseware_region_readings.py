"""Source-bound text and geometry used to complete individual slide regions."""

from __future__ import annotations

import hashlib
import json
import re
import unicodedata

from deeptutor.subjects import courseware_layout, courseware_receipts


def _digest(data):
    payload = json.dumps(data, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(payload.encode()).hexdigest()


def _plain(value):
    return " ".join(value.replace("**", "").split())


def _contains(outer, inner):
    if not courseware_layout._box(outer) or not courseware_layout._box(inner):
        return False
    return all(
        a <= b + 0.000002
        for a, b in zip(
            (outer[0], outer[1], inner[2], inner[3]), (inner[0], inner[1], outer[2], outer[3])
        )
    )


def source_regions(unit):
    if not unit:
        return []
    return [
        (region, unit["region_texts"][region["region_id"]].strip())
        for region in unit.get("regions", [])
        if region.get("kind") in {"title", "body", "text", "paragraph", "caption"}
        and region.get("region_status") == "located"
        and unit.get("region_texts", {}).get(region["region_id"], "").strip()
    ]


def restore_labels(pieces, unit):
    """Retain the unresolved overlap, while recovering self-contained original labels."""
    rows = source_regions(unit)
    result = []
    already = {(tuple(p.get("bbox") or []), _plain(p["text"])) for p in pieces if p.get("text")}
    for piece in pieces:
        if piece.get("reason") == "overlapping_regions":
            matches = [(r, t) for r, t in rows if _contains(piece["bbox"], r.get("bbox"))]
            for r, label in matches:
                # Overlapping parents, duplicate labels or several unrelated native text
                # boxes do not establish which clause belongs at this position.
                if (
                    len(matches) == 1
                    and sum(
                        _contains(p.get("bbox"), r.get("bbox"))
                        for p in pieces
                        if p.get("reason") == "overlapping_regions"
                    )
                    == 1
                    and (tuple(r["bbox"]), _plain(label)) not in already
                ):
                    result.append(
                        dict(
                            courseware_layout.region("text", label, r["bbox"]),
                            source_region_id=r["region_id"],
                        )
                    )
                    already.add((tuple(r["bbox"]), _plain(label)))
        result.append(piece)
    return result


def _words(text):
    # Formatting and line breaks are irrelevant when testing for repeated prose;
    # math is never rewritten from this lexical representation.
    return re.findall(r"[\u3400-\u9fff]|[^\W_]+", text.casefold())


def prefer_native(native, pieces):
    """Keep a readable parser version unless source evidence shows a real omission."""
    body = courseware_layout.body(pieces)
    if _plain(native).strip("*") == _plain(body).strip("*"):
        return True
    if not any(p.get("native_math_sha256") for p in pieces):
        return False
    before, after = _words(native), _words(body)
    if not before:
        return False
    # A complete source-bound prefix followed by additional substantive prose
    # can repair a fragment safely. More markup alone proves nothing.
    return not (
        len(before) >= 3
        and after[: len(before)] == before
        and len({t for t in after[len(before) :] if len(t) >= 3 and t not in before}) >= 3
    )


def _join_inline(parts):
    output = []
    for part in parts:
        if output and output[-1].endswith("$") and part.startswith("$"):
            output.append(" ")
        output.append(part)
    return "".join(output)


def complete_lines(text, unit, witness):
    """Complete an anchored, uniquely matched prose line. Never replace a conflicting word."""
    rows = source_regions(unit)
    lines = text.splitlines(keepends=True)
    plain = [_plain(line) for line in lines]
    sources = [(r, _plain(t)) for r, t in rows]
    restored = []
    for index, fragment in enumerate(plain):
        cjk = len(re.findall(r"[\u3400-\u9fff]", fragment)) >= 8
        if (
            (not cjk and (len(fragment.split()) < 4 or len(fragment) < 16))
            or "$" in fragment
            or plain.count(fragment) != 1
        ):
            continue
        if index + 1 < len(lines) and plain[index + 1] and not plain[index + 1].startswith("$$"):
            continue
        matches = [
            (r, source)
            for r, source in sources
            if source.startswith(fragment + " ")
            or (cjk and len(source) > len(fragment) and source.startswith(fragment))
        ]
        if len(matches) != 1:
            continue
        region, source = matches[0]
        suffix = source[len(fragment) :]
        remainder = _words(" ".join(plain[index + 1 :]))
        new_words = _words(suffix)
        # If the next paragraphs already supply the suffix, a multiline source
        # textbox is not a truncated heading. Retain paragraph boundaries.
        if len(new_words) >= 3 and any(
            remainder[i : i + 3] == new_words[:3] for i in range(max(0, len(remainder) - 2))
        ):
            continue
        next_line = next((line for line in plain[index + 1 :] if line), "")
        if next_line and new_words == _words(next_line):
            continue
        # New prose comes directly from a single, located source text box. A short
        # mathematical operand additionally needs the complete phrase in the PDF text.
        short = len(suffix.split()) < 3 and len(re.findall(r"[\u3400-\u9fff]", suffix)) < 5
        if (short or re.search(r"[\d=+−\\α-ω]", suffix)) and source not in _plain(witness):
            continue
        if len(suffix) > 500 or any(mark in source for mark in ("�", "[UNREADABLE]", "$")):
            continue
        line = lines[index].rstrip("\r\n")
        lines[index] = line + suffix + lines[index][len(line) :]
        restored.append(region["region_id"])
    return "".join(lines), restored


def enrich(row, source, n, slide, ev, *, kind, reason, context):
    box = row.get("bbox")
    evidence = [
        source,
        n,
        slide,
        ev.get("image_sha256"),
        ev.get("pdf_sha256"),
        row["region_id"],
        box,
        row.get("expected", ""),
    ]
    return {
        **row,
        "source_proof": _digest(evidence),
        "kind": kind,
        "source": "original",
        "reason": reason,
        "context": context,
    }


def layout_gap(piece, n, source, slide, ev, pieces, index):
    reason = piece.get("reason")
    if piece.get("kind") != "image" or reason not in {
        "overlapping_regions",
        "formula_not_decoded",
        "mixed_layout",
        "column_order_unverified",
        "position_unverified",
        "missing_page_transcript",
        "damaged_text_layer",
        "embedded_content",
    }:
        return None
    ids = piece.get("occurrence_ids", [])
    rid = (
        "layout_"
        + _digest(
            [
                source,
                n,
                reason,
                piece.get("bbox"),
                ids,
                sum(
                    1
                    for p in pieces[:index]
                    if p.get("reason") == reason
                    and p.get("bbox") == piece.get("bbox")
                    and p.get("occurrence_ids", []) == ids
                ),
            ]
        )[:24]
    )
    before = next((p["text"] for p in reversed(pieces[:index]) if p.get("text")), "")
    after = next((p["text"] for p in pieces[index + 1 :] if p.get("text")), "")
    context = " … ".join(t for t in (before[-100:], after[:100]) if t)
    base = {"region_id": rid, "bbox": piece.get("bbox"), "expected": "", "occurrence_ids": ids}
    row = enrich(
        base,
        source,
        n,
        slide,
        ev,
        kind="formula" if ids else "region",
        reason=reason,
        context=context,
    )
    row["proof"] = row["source_proof"]
    return row


def matching_crop(gap, ev, n, slide, source):
    """A fresh crop must bind the source, actual page, target and current configuration."""
    expected = (gap["source_proof"], source, ev.get("pdf_sha256"), ev.get("model_fingerprint"))
    if not all(expected) or not courseware_layout._box(gap["bbox"]):
        return None
    matches = []
    unverified = False
    for row in ev.get("region_transcripts") or []:
        if not isinstance(row, dict) or row.get("status") not in {
            "success",
            "cached",
            "cache_reused",
            "needs_review",
        }:
            continue
        identity = (
            row.get("source_proof") or row.get("proof"),
            row.get("source_sha256"),
            row.get("pdf_sha256"),
            row.get("model_fingerprint"),
        )
        if (
            identity != expected
            or row.get("page") != n
            or row.get("slide_id") != slide
            or row.get("region_id") != gap["region_id"]
            or row.get("bbox") != gap["bbox"]
            or not re.fullmatch(r"[a-f0-9]{64}", str(row.get("image_sha256", "")))
        ):
            continue
        value = row.get("text")
        if (
            not isinstance(value, str)
            or not value.strip()
            or any(m in value for m in ("�", "[UNREADABLE]"))
        ):
            continue
        if courseware_receipts.decode_page(value, structured=False).kind != "plain":
            continue
        from deeptutor.subjects.courseware_preparation import verified_region_receipt

        if verified_region_receipt(row):
            if row.get("status") == "needs_review":
                gap["crop_text"] = value
                gap["crop_image_sha256"] = row["image_sha256"]
                gap["receipt_needs_review"] = True
            else:
                matches.append(row)
        else:
            unverified = True
    if unverified and not matches:
        gap["historical_crop_unverified"] = True
    return matches[0] if len({row["text"] for row in matches}) == 1 else None


def _slide_box(shape, canvas):
    """Visible part of an unrotated, top-level source shape in physical slide space."""
    ns = courseware_layout.pptx._NS
    xf = shape.find("p:spPr/a:xfrm", ns)
    if xf is None or any(xf.get(k) not in (None, "0", "false") for k in ("rot", "flipH", "flipV")):
        return None
    off, ext = xf.find("a:off", ns), xf.find("a:ext", ns)
    if off is None or ext is None:
        return None
    x, y = int(off.get("x")), int(off.get("y"))
    w, h = int(ext.get("cx")), int(ext.get("cy"))
    return courseware_layout._box(
        [
            max(0, x / canvas[0]),
            max(0, y / canvas[1]),
            min(1, (x + w) / canvas[0]),
            min(1, (y + h) / canvas[1]),
        ]
    )


def _mixed_math(node):
    """DrawingML sometimes stores entire prose paragraphs inside an OMML object."""
    pptx = courseware_layout.pptx
    math_parts = (
        list(node.iterfind("m:oMath", pptx._NS)) if pptx._local(node.tag) == "oMathPara" else [node]
    )
    if not math_parts:
        return None
    pieces = []
    for part in math_parts:
        for item in part:
            kind = pptx._local(item.tag)
            if kind.endswith("Pr"):
                continue
            if kind == "r":
                value = "".join(el.text or "" for el in item.findall("m:t", pptx._NS))
                # Normalize only typographic alphabet variants, preserving semantic
                # superscripts, charges, signs and distinctions between alphabets.
                value = "".join(
                    unicodedata.normalize("NFKC", ch)
                    if ("MATHEMATICAL " in unicodedata.name(ch, "") or ch == "ℎ")
                    else ch
                    for ch in value
                ).replace("\xa0", " ")
                pieces.append((value, False))
            else:
                rendered = pptx.office_math.render_omml(item)
                if not rendered.complete:
                    return None
                pieces.append((rendered.text, True))
        pieces.append(("\n\n", False))
    narrative = "".join(value if not math else " " for value, math in pieces)
    if len(re.findall(r"\b[A-Za-z]{3,}\b", narrative)) < 5:
        return None
    return _join_inline("$" + value + "$" if math else value for value, math in pieces).strip()


def mixed_slide(root, canvas, formulas):
    """Use verified source Math-in-Shape paragraphs and independent pictures."""
    pptx = courseware_layout.pptx
    ns = pptx._NS
    tree = root.find("p:cSld/p:spTree", ns)
    if tree is None or not any(pptx._local(z.tag) == "AlternateContent" for z in tree):
        return None
    if any(obj["kind"] != "omml" or obj["status"] != "verified" for obj in formulas):
        return None
    by_path = {r["shape_path"]: r for r in formulas}
    occurrences = {}
    for node, path, _, _ in pptx._occurrences(root):
        if path not in by_path:
            return None
        occurrences[node] = by_path[path]
    if len(occurrences) != len(formulas):
        return None
    rows = []
    for shape in tree:
        kind = pptx._local(shape.tag)
        if kind in {"nvGrpSpPr", "grpSpPr"}:
            continue
        if kind == "AlternateContent":
            choices = [
                branch
                for branch in shape
                if pptx._local(branch.tag) == "Choice"
                and any(node in occurrences for node in branch.iter())
            ]
            if len(choices) != 1 or len(choices[0]) != 1:
                return None
            shape = choices[0][0]
            kind = pptx._local(shape.tag)
        box = _slide_box(shape, canvas)
        if not box or kind not in {"pic", "sp"}:
            return None
        if kind == "pic":
            rows.append(courseware_layout.region("image", box=box, reason="embedded_content"))
            continue
        paragraphs = shape.findall("p:txBody/a:p", ns)
        if not paragraphs:
            return None
        texts, ids, source_math = [], [], {}
        for par in paragraphs:
            parts = []

            def visit(node):
                if node in occurrences:
                    obj = occurrences[node]
                    value = obj["render_text"]
                    leading = " " if value[:1].isspace() else ""
                    trailing = " " if value[-1:].isspace() else ""
                    parts.append(
                        _mixed_math(node) or (leading + "$" + value.strip() + "$" + trailing)
                    )
                    ids.append(obj["occurrence_id"])
                    source_math[obj["occurrence_id"]] = hashlib.sha256(value.encode()).hexdigest()
                elif node.tag == "{" + ns["a"] + "}t":
                    parts.append(node.text or "")
                elif pptx._local(node.tag) in {"br", "cr"}:
                    parts.append("\n")
                else:
                    for child in node:
                        visit(child)

            visit(par)
            joined = _join_inline(parts).strip()
            if joined:
                texts.append(joined)
        if texts:
            item = courseware_layout.region("text", "\n\n".join(texts), box, ids)
            if source_math:
                item["native_math_sha256"] = source_math
            if pptx._bbox([shape], canvas) is None:
                # _slide_box has already verified an unrotated valid transform.
                # The original box crosses the page edge. Retain its full source
                # text but expose that the rendered page may cut off some content.
                item["source_extent_clipped"] = True
            rows.append(item)
    if not rows:
        return None
    # Images retain their own locations, distinct from the native text. Their
    # relationship to neighboring text remains pending until the image is read.
    rows.sort(key=lambda r: (round(r["bbox"][1], 3), r["bbox"][0]))
    return rows
