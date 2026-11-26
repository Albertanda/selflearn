"""Compare evidence for the selected courseware reading, without changing its text."""

from collections import Counter
import re

from deeptutor.subjects import document_fidelity as fidelity

MATH_SPAN = re.compile(
    r"(?<!\\)\$\$(.+?)(?<!\\)\$\$|(?<![\\$])\$(?!\$)(.+?)(?<!\\)\$(?!\$)|\\\((.+?)\\\)|\\\[(.+?)\\\]",
    re.S,
)
_CODE = re.compile(r"(?P<ticks>\x60{1,})(?!\x60).*?(?P=ticks)(?!\x60)", re.S)
_EMPHASIS = re.compile(
    r"(?<![\w\\])(?P<m>\*{1,3}|_{1,3})(?=\S)(?P<body>.+?)(?<=\S)(?P=m)(?![\w*_])", re.S
)
_TAG = re.compile(r"</?(?:em|strong)>", re.I)


def style_mask(text):
    """Mask only presentation markup in prose; indices still address the raw text."""
    protected = sorted(
        [m.span() for m in _CODE.finditer(text)] + [m.span() for m in MATH_SPAN.finditer(text)]
    )
    chars = list(text)
    left = 0
    for right, end in protected + [(len(text), len(text))]:
        if right > left:
            for match in _TAG.finditer(text, left, right):
                chars[match.start() : match.end()] = [" "] * len(match[0])
            for match in _EMPHASIS.finditer(text, left, right):
                size = len(match["m"])
                chars[match.start() : match.start() + size] = [" "] * size
                chars[match.end() - size : match.end()] = [" "] * size
        left = max(left, end)
    return "".join(chars)


def _equation_sides(tokens):
    if tokens.count("=") != 1:
        return (), ()
    equals = tokens.index("=")

    # Only for *locating* a disputed equation by its other side. These are
    # insufficient to prove that all tokens agree (ln vs l times n).
    def anchor(part):
        return tuple(
            t
            for token in part
            for t in (
                token[1:]
                if token
                in {
                    r"\ln",
                    r"\sin",
                    r"\cos",
                    r"\log",
                    r"\tan",
                }
                else (token,)
            )
        )

    return anchor(tokens[:equals]), anchor(tokens[equals + 1 :])


def _all_formula_slots_located(verified, keys, spans):
    # Resolve repeated equations only when the entire sequence of independent
    # formula slots fits the original spatial rows and each row is anchored.
    if len(keys) != len(spans) or len(set(keys)) == len(keys):
        return False
    cells = []
    for row, key in zip(verified, keys):
        box = row.get("bbox")
        if (
            not box
            or len(box) != 4
            or not all(type(v) in {int, float} for v in box)
            or not (0 <= box[0] < box[2] <= 1 and 0 <= box[1] < box[3] <= 1)
        ):
            return False
        cells.append((box, key))
    bands = []
    for box, key in sorted(cells, key=lambda cell: cell[0][1]):
        if not bands or box[1] >= max(c[0][3] for c in bands[-1]):
            bands.append([])
        elif abs(box[1] - bands[-1][0][0][1]) > 0.015:
            return False
        bands[-1].append((box, key))
    counts = Counter(keys)
    ordered = []
    for band in bands:
        band.sort(key=lambda cell: cell[0][0])
        if not any(counts[key] == 1 for _, key in band) or any(
            a[0][2] > b[0][0] for a, b in zip(band, band[1:])
        ):
            return False
        ordered.extend(key for _, key in band)
    return ordered == [tokens for _, _, tokens in spans]


def formula_checks(rows, text, reading_regions=()):
    """A different reading requires an identified expression. A missing match is separate."""
    verified = [r for r in rows if r.get("status") == "verified" and r.get("render_text")]
    if not verified:
        return []
    geometries = {
        occ: r
        for r in reading_regions
        if r.get("kind") == "formula"
        for occ in r.get("occurrence_ids", [])
    }
    source_spans = []
    punctuation_after_math = {}
    for match in MATH_SPAN.finditer(text):
        group = next(i for i in range(1, 5) if match[i] is not None)
        start, end = match.span(group)
        after = text[match.end() : match.end() + 1]
        if after in {".", ",", ";", "。", "，", "；"}:
            punctuation_after_math[start, end] = after
        source_spans.append((start, end, tuple(fidelity.formula_tokens(text[start:end]))))
    if not source_spans:
        source_spans.append((0, len(text), tuple(fidelity.formula_tokens(text))))
    keys = [tuple(fidelity.formula_tokens(r["render_text"])) for r in verified]
    if _all_formula_slots_located(verified, keys, source_spans):
        return []
    counts = Counter(keys)
    sides = [_equation_sides(key) for key in keys]
    left_counts = Counter(left for left, _ in sides)
    right_counts = Counter(right for _, right in sides)
    issues = []
    for row, key, (lhs, rhs) in zip(verified, keys, sides):
        if not key:
            continue
        local = geometries.get(row.get("occurrence_id"))
        if local and key == tuple(fidelity.formula_tokens(local.get("text") or "")):
            continue
        exact = []
        for start, end, tokens in source_spans:
            # A punctuation mark can appear inside the source equation object
            # but immediately outside the transcript delimiter. Require it in both.
            if key[-1] == punctuation_after_math.get((start, end)) and tokens[-1:] != key[-1:]:
                tokens = (*tokens, key[-1])
            if len(tokens) < len(key):
                continue
            # Native objects can be fragments of a display, e.g. the second
            # equality on a line. Never borrow the same occurrence twice.
            for i, first in enumerate(tokens):
                end_token = i + len(key)
                # A prefix such as x=1 inside x=10 is not the same equation.
                delimiters = {"=", ",", ";", "&", r"\\\\"}
                start_ok = i == 0 or tokens[i - 1] in delimiters
                end_ok = end_token == len(tokens) or (
                    end_token < len(tokens) and tokens[end_token] in delimiters
                )
                if start_ok and end_ok and first == key[0] and tokens[i:end_token] == key:
                    exact.append((start, i))
                    if len(exact) > 1:
                        break
            if len(exact) > 1:
                break
        if len(exact) == 1 and counts[key] == 1:
            continue

        # Identify a single whole equation by an unchanged, distinctive side.
        # Candidates with ambiguous anchors stay unlocated. No majority vote.
        candidates = []
        if not exact and lhs and rhs and counts[key] == 1:
            for start, end, tokens in source_spans:
                left, right = _equation_sides(tokens)
                # Some OMML objects contain a whole sentence and its final equation.
                # A matching right-hand side does not make the sentence a rival LHS.
                def comparable(first, second):
                    return max(len(first), len(second)) <= 3 * min(len(first), len(second)) + 12

                if (len(rhs) >= 4 and right_counts[rhs] == 1 and right == rhs and left != lhs and comparable(left, lhs)) or (
                    len(lhs) >= 4 and left_counts[lhs] == 1 and left == lhs and right != rhs and comparable(right, rhs)
                ):
                    candidates.append((start, end))
        issue = {
            "source": "native_formula",
            "quoted_text": row["render_text"],
            "occurrence_id": row.get("occurrence_id"),
            "bbox": row.get("bbox"),
            "code": "native_formula_unlocated",
            "transcript_text": None,
        }
        if len(candidates) == 1:
            a, b = candidates[0]
            issue.update(
                code="native_formula_conflict",
                transcript_text=text[a:b],
                transcript_span={"start": a, "end": b, "unit": "codepoint"},
            )
        issues.append(issue)
    return issues


def local_differences(native, text, unit):
    """Only anchored short edits are symbol conflicts; structural omissions use coverage."""
    if not native or not text or native == text or re.search(r"[\ufffd\ue000-\uf8ff]", native):
        return []
    left, right = style_mask(native), style_mask(text)
    if left.split() == right.split():
        return []
    diffs = []
    for issue in fidelity.courseware_math_issues(left, right):
        if issue["code"] not in {
            "critical_symbol_difference",
            "negation_difference",
            "unit_difference",
            "date_difference",
        }:
            continue
        a, b = issue.get("candidate_span"), issue.get("transcript_span")
        if a and b:
            orig = native[a["start"] : a["end"]]
            read = text[b["start"] : b["end"]]
            # Long substitutions and lost blocks cannot pinpoint a symbol.
            if len(orig.strip()) > 20 or len(read.strip()) > 20:
                continue
        else:
            # Determine the actual changed span for sign insertion/deletion or
            # changes in a date, unit or condition. The full pair must differ
            # only at a small, locally anchored edit to infer the other offset.
            prefix = 0
            while prefix < min(len(left), len(right)) and left[prefix] == right[prefix]:
                prefix += 1
            suffix = 0
            while (
                suffix < min(len(left), len(right)) - prefix
                and left[-suffix - 1] == right[-suffix - 1]
            ):
                suffix += 1
            ea, eb = len(left) - suffix, len(right) - suffix
            if max(ea - prefix, eb - prefix) > 20 or prefix + suffix < 2:
                continue
            a = {"start": prefix, "end": ea, "unit": "codepoint"}
            b = {"start": prefix, "end": eb, "unit": "codepoint"}
            orig, read = native[prefix:ea], text[prefix:eb]
        if not (left[a["start"] : a["end"]].strip() or right[b["start"] : b["end"]].strip()):
            continue
        # Identical quoted glyphs alone provide no evidence of a different
        # reading. A changed sign, exponent or scope is reported at its own span.
        if orig == read and issue["code"] == "critical_symbol_difference":
            continue
        issue = dict(
            issue, candidate_span=a, transcript_span=b, quoted_text=orig, transcript_text=read
        )
        if unit:
            context = native[max(0, a["start"] - 12) : a["end"] + 12].strip()
            matches = [
                r["bbox"]
                for r in unit["regions"]
                if r.get("bbox")
                and context
                and context in unit.get("region_texts", {}).get(r["region_id"], "")
            ]
            if len(matches) == 1:
                issue["bbox"] = matches[0]
        diffs.append(issue)
    return diffs
