"""DQ-02 independent transcription, local verification and composition.

This module is deliberately pure: it does not read the catalog, send a model
request, touch an effective text, publish a result or create an index.  It
turns a transcription and a model review into auditable, local records.  A
successful comparison is evidence of agreement, never proof that a page is
complete or correct.
"""

from __future__ import annotations

from copy import deepcopy
import difflib
import hashlib
import json
import re
import unicodedata
from typing import Any, Mapping, Sequence

from deeptutor.subjects import document_quality_contracts as quality

SCHEMA_VERSION = 1
NORMALIZATION_VERSION = "courseware-token-spans-v5"
PROMPT_VERSION = "dq02-independent-transcribe-v1"
_READING_RANGE_RE = re.compile(r"^[^\x00-\x08\x0b\x0c\x0e-\x1f]{1,240}$")
_BLACKLIST_KEYS = {
    "candidate", "candidates", "candidate_text", "expected", "answer", "answers",
    "solution", "reference", "known_text", "previous_text", "adopted_text",
}
_UNREADABLE_RE = re.compile(r"\[(?:unreadable|illegible|无法识别)\]", re.I)
_GREEK = set("αβγδεζηθικλμνξοπρστυφχψωΑΒΓΔΕΖΗΘΙΚΛΜΝΞΟΠΡΣΤΥΦΧΨΩ")
_SUPERSCRIPT = set("⁰¹²³⁴⁵⁶⁷⁸⁹⁺⁻⁼⁽⁾")
_SUBSCRIPT = set("₀₁₂₃₄₅₆₇₈₉₊₋₌₍₎ᵢⱼₖₗₘₙₚₛₜ")
_NEGATIONS = re.compile(r"\b(?:not|no|never|none|without|cannot|can't|isn't|不|非|无|没有|未)\b|不|非|无|未", re.I)
_DATES = re.compile(r"\b(?:19|20)\d{2}[-/.]?\d{0,2}[-/.]?\d{0,2}\b")
_UNITS = re.compile(r"\b(?:mm|cm|m|km|mg|g|kg|mol|s|ms|min|h|Hz|V|A|W|Pa|J|K|°C|%)\b")


def _sha(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def transcription_request(*, image_ref: str, reading_range: str, source_ref: Mapping[str, Any] | None = None,
                          order_hint: str = "", **extra: Any) -> dict[str, Any]:
    """Build the only accepted transcription input: image identity + range.

    No candidate, answer, solution, expected formula or prior adopted text is
    allowed.  The returned prompt is not a model call.
    """

    if extra:
        raise quality._invalid("转录输入包含未支持字段：" + ",".join(sorted(str(key) for key in extra)))
    if not isinstance(image_ref, str) or not image_ref or len(image_ref) > 256:
        raise quality._invalid("image_ref 无效。")
    if not isinstance(reading_range, str) or not _READING_RANGE_RE.fullmatch(reading_range):
        raise quality._invalid("reading_range 无效。")
    public = {
        "schema_version": SCHEMA_VERSION,
        "prompt_version": PROMPT_VERSION,
        "normalization_version": NORMALIZATION_VERSION,
        "image_ref": image_ref,
        "reading_range": reading_range,
        "order_hint": str(order_hint or "")[:240],
        "source_ref": quality.source_ref(source_ref or {
            "material_id": "unknown", "source_sha256": "0" * 64,
            "material_revision": "unknown", "unit_kind": "page", "unit_id": "page:1",
            "physical_number": 1,
        }),
    }
    assert_independent_input(public)
    public["prompt"] = (
        "Read only the supplied original image. Transcribe visible content in reading order, "
        f"within {reading_range}. Do not use any previous transcript, answer, solution, "
        "expected formula or general knowledge. Preserve every symbol, superscript, subscript, "
        "negation, date, unit, table cell and code indentation exactly as visible. Use "
        "[UNREADABLE] at the smallest uncertain piece instead of guessing. Output only the transcript."
    )
    return public


def assert_independent_input(value: Mapping[str, Any]) -> None:
    """Reject accidental candidate/answer leakage into a transcription input."""

    bad = {key for key in value if str(key).lower() in _BLACKLIST_KEYS}
    if bad:
        raise quality._invalid("转录输入包含候选/答案字段：" + ",".join(sorted(bad)))
    text = json.dumps(value, ensure_ascii=False).lower()
    if '"candidate' in text or '"expected' in text or '"answer' in text:
        raise quality._invalid("转录输入包含候选/答案数据。")


def _issue(code: str, *, candidate_span=None, transcript_span=None, candidate_text="",
           transcript_text="", region_id=None, difference: str, certainty: str = "observed",
           evidence: Sequence[str] = (), requires_review: bool = True) -> dict:
    issue = quality.issue({
        "code": code,
        "region_id": region_id,
        "candidate_span": ({"start": int(candidate_span["start"]), "end": int(candidate_span["end"]),
                            "unit": "codepoint"} if isinstance(candidate_span, Mapping)
                           and "start" in candidate_span and "end" in candidate_span else candidate_span),
        "quoted_text": candidate_text if candidate_span is not None else None,
        "observed_difference": difference,
        "certainty": certainty,
        "evidence_refs": list(evidence),
        "requires_review": requires_review,
    })
    if transcript_span is not None:
        issue["transcript_span"] = {**transcript_span, "unit":"codepoint"}
        issue["transcript_text"] = transcript_text
    return issue


_TEX_SYMBOLS = dict(zip(
    ("alpha beta gamma delta epsilon zeta eta theta iota kappa lambda mu nu xi omicron pi rho sigma tau upsilon phi chi psi omega").split(),
    "αβγδεζηθικλμνξοπρστυφχψω",
))
_TEX_SYMBOLS.update({k.capitalize(): v.upper() for k,v in _TEX_SYMBOLS.items() if k in
                     {"gamma","delta","theta","lambda","xi","pi","sigma","upsilon","phi","psi","omega"}})
_TEX_SYMBOLS.update({"le":"≤","leq":"≤","ge":"≥","geq":"≥","neq":"≠","ne":"≠","pm":"±","times":"×","cdot":"⋅",
                     "infty":"∞","partial":"∂","nabla":"∇","ldots":"…","cdots":"⋯","in":"∈",
                     "dfrac":r"\frac","tfrac":r"\frac","varphi":"ϕ","varepsilon":"ϵ","varrho":"ϱ","vartheta":"ϑ","varpi":"ϖ","varsigma":"ς"})
_TOKEN_RE = re.compile(r"\\[a-zA-Z]+|\\[^\w\s]|!=|==|<=|>=|[^\s]")
_CRITICAL = _GREEK | _SUPERSCRIPT | _SUBSCRIPT | set("ϕϵϱϑϖς^_+-−±≤≥≠<>=") | {
    "!=", "==", "<=", ">=", "prime", "script{", "}script",
}
_LOOKALIKE = (set("aα"), set("lI1|"), set("O0"), set("uμµ"), set("vν"), set("pρ"), set("xχ×"))
_MATH_LAYOUT = {
    r"\left", r"\right", r"\!", r"\,", r"\:", r"\;", r"\quad", r"\qquad", r"\displaystyle",
    r"\textstyle", r"\(", r"\)", r"\[", r"\]", "$",
}
_PRIMES = {r"\prime": 1, "′": 1, "″": 2, "‴": 3, "'": 1, "’": 1}


def _token_spans(text, *, math, canonical_scripts=True):
    raw = list(_TOKEN_RE.finditer(text))
    if not math:
        return [(m[0], m.start(), m.end()) for m in raw]
    values = [m[0] for m in raw]
    # Balanced command/group boundaries are solved without recursion. A damaged
    # group stays literal so the result can still warn about it.
    stack, ends = [], {}
    for i, value in enumerate(values):
        if value == "{":
            stack.append(i)
        elif value == "}" and stack:
            ends[stack.pop()] = i
    skip = set()
    for i, value in enumerate(values):
        if value in _MATH_LAYOUT:
            skip.add(i)
            if value in {r"\left", r"\right"} and values[i + 1:i + 2] == ["."]:
                skip.add(i + 1)
        if value in {r"\mathit", r"\mathnormal"} and i + 1 in ends:
            skip.add(i)
            # Unwrap the typeface, keeping multi-character script boundaries.
            if i == 0 or values[i - 1] not in {"^", "_"}:
                skip.update((i + 1, ends[i + 1]))
    # Ignore grouping around a single script base ({x}^2 vs x^2), but
    # keep arguments to commands, which change their parse if unwrapped.
    arguments = set()
    for i, token in enumerate(values):
        if token.startswith("\\\\") and token[1:].isalpha() and token not in _MATH_LAYOUT:
            j = i + 1
            while j in ends:
                arguments.add(j)
                j = ends[j] + 1
    for left, end in ends.items():
        if left in arguments or end != left + 2 or values[end + 1:end + 2] not in (["_"], ["^"]):
            continue
        atom = values[left + 1]
        if atom.isalnum() or atom in {"∂", "∇", "∞"} or atom.lstrip("\\\\") in _TEX_SYMBOLS:
            skip.update((left, end))
    visible = [i for i in range(len(raw)) if i not in skip]
    position = {idx: pos for pos, idx in enumerate(visible)}
    script_boundaries = {}
    for pos, i in enumerate(visible[:-1]):
        if values[i] not in {"^", "_"}:
            continue
        j = visible[pos + 1]
        if j in ends:
            end = ends[j]
            inner = [values[k] for k in visible[pos + 2:position[end]]]
            if values[i] == "^" and inner and all(val in _PRIMES for val in inner):
                skip.update((i, j, end))
            elif len(inner) == 1:
                skip.update((j, end))
            else:
                script_boundaries.update({j: "script{", end: "}script"})
        elif values[i] == "^" and values[j] in _PRIMES:
            skip.add(i)

    # Printed Unicode scripts carry the same grouping as one TeX script:
    # x₁₂ is x_{12}, never x_1 followed by a baseline 2. Keep raw glyph spans.
    def unicode_script(value):
        if len(value) != 1:
            return None
        if value in _SUPERSCRIPT or value in {"ⁱ", "ⁿ"}:
            return "^"
        if value in _SUBSCRIPT or "SUBSCRIPT" in unicodedata.name(value, ""):
            return "_"
        return None

    result = []
    script_end = 0
    for i in visible:
        if i < script_end:
            continue
        role = unicode_script(values[i]) if canonical_scripts else None
        if role:
            script_end = i + 1
            while (script_end < len(raw) and raw[script_end-1].end() == raw[script_end].start()
                   and unicode_script(values[script_end]) == role):
                script_end += 1
            result.append((role, raw[i].start(), raw[i].end()))
            if script_end-i > 1:
                result.append(("script{", raw[i].start(), raw[i].end()))
            for glyph in raw[i:script_end]:
                char = unicodedata.normalize("NFKC", glyph[0]).replace("−", "-")
                result.append((char, glyph.start(), glyph.end()))
            if script_end-i > 1:
                result.append(("}script", raw[script_end-1].start(), raw[script_end-1].end()))
            continue
        if i in skip:
            continue
        m, value = raw[i], script_boundaries.get(i, values[i])
        if value in _PRIMES:
            if value in {"'", "’"} and i > 1 and values[i - 1].isalpha() and values[i - 2].isalpha() and raw[i - 2].end() == raw[i - 1].start():
                # Contractions and possessives in the prose around an equation.
                result.append((value, m.start(), m.end()))
            else:
                result.extend([("prime", m.start(), m.end())] * _PRIMES[value])
            continue
        if len(value) == 1 and (unicodedata.name(value, "").startswith("MATHEMATICAL ITALIC ") or value == "ℎ"):
            value = unicodedata.normalize("NFKC", value)
        if value == "−":
            value = "-"
        elif value.startswith("\\"):
            value = _TEX_SYMBOLS.get(value[1:], value)
        result.append((value, m.start(), m.end()))
    return result


def formula_tokens(text):
    """Comparison-only math tokens; editable and published text remain untouched."""
    return [value for value, _, _ in _token_spans(text, math=True)]


def _symbol_issues(candidate, transcript, content_type, region_id, *, canonical_scripts=False):
    # Align TeX commands as tokens before classifying individual differences.
    # Positions always index the raw Python string, including astral codepoints.
    math = content_type in {"formula", "equation", "math", "chemistry"}
    aa = _token_spans(candidate, math=math, canonical_scripts=canonical_scripts)
    bb = _token_spans(transcript, math=math, canonical_scripts=canonical_scripts)
    left, right = [t[0] for t in aa], [t[0] for t in bb]
    issues = []
    matcher = difflib.SequenceMatcher(a=left, b=right, autojunk=len(left)+len(right)>4096)
    for change, a, z, b, y in matcher.get_opcodes():
        if change == "equal":
            continue
        lset, rset = set(left[a:z]), set(right[b:y])
        if not ((lset | rset) & _CRITICAL or any(g & lset and g & rset for g in _LOOKALIKE)):
            continue
        ca = (aa[a][1], aa[z-1][2]) if a < z else None
        cb = (bb[b][1], bb[y-1][2]) if b < y else None
        old = candidate[slice(*ca)] if ca else ""
        new = transcript[slice(*cb)] if cb else ""
        issue = _issue("critical_symbol_difference", candidate_span=dict(zip(("start","end"),ca)) if ca else None,
                       transcript_span=dict(zip(("start","end"),cb)) if cb else None,
                       candidate_text=old, transcript_text=new, region_id=region_id,
                       difference=f"需核对原件中的符号：{old[:80]!r} / {new[:80]!r}。")
        issues.append(issue)
    return issues


def _kind_issues(candidate: str, transcript: str, *, content_type: str, region_id: str | None, canonical_scripts=False) -> list[dict]:
    issues = _symbol_issues(candidate, transcript, content_type, region_id, canonical_scripts=canonical_scripts)
    for label, pattern in (("negation", _NEGATIONS), ("date", _DATES), ("unit", _UNITS)):
        cvals, tvals = pattern.findall(candidate), pattern.findall(transcript)
        if cvals != tvals:
            issues.append(_issue(f"{label}_difference", region_id=region_id,
                                 difference=f"{label} 标记不同：候选={cvals[:8]!r}，独立转录={tvals[:8]!r}。"))
    if content_type in {"code", "table"}:
        c_lines, t_lines = candidate.splitlines(), transcript.splitlines()
        for index in range(max(len(c_lines), len(t_lines))):
            cline = c_lines[index] if index < len(c_lines) else ""
            tline = t_lines[index] if index < len(t_lines) else ""
            if cline == tline:
                continue
            indent_changed = len(cline) - len(cline.lstrip(" \t")) != len(tline) - len(tline.lstrip(" \t"))
            if indent_changed:
                issues.append(_issue("code_indentation_difference", region_id=region_id,
                                     difference=f"第 {index + 1} 行缩进不同；不进行通用空白归一化。"))
            if content_type == "table":
                cells_c, cells_t = [cell.strip() for cell in cline.split("|")], [cell.strip() for cell in tline.split("|")]
                if cells_c != cells_t:
                    issues.append(_issue("table_cell_difference", region_id=region_id,
                                         difference=f"第 {index + 1} 行表格单元格不同。"))
    return issues


def courseware_math_issues(candidate, transcript):
    """Compare draft math readings across equivalent typesetting conventions.

    Independent transcription receipts still record literal glyph changes.
    """
    return _kind_issues(candidate, transcript, content_type="formula", region_id=None, canonical_scripts=True)


def compare_transcript(candidate_text: str, transcript_text: str, *, candidate_id: str = "",
                       content_type: str = "text", region_id: str | None = None,
                       image_sha256: str = "") -> dict:
    """Compare raw candidate with an independent transcript.

    The result is a review record. ``coverage_result='match'`` only means these
    two texts agree; it cannot clear a known inventory gap.
    """

    if not isinstance(candidate_text, str) or not isinstance(transcript_text, str):
        raise quality._invalid("候选和独立转录必须是文本。")
    if len(candidate_text) > 2_000_000 or len(transcript_text) > 2_000_000:
        raise quality._invalid("比较文本超过上限。")
    issues: list[dict] = []
    if not candidate_text and transcript_text:
        issues.append(_issue("missing_content", transcript_text=transcript_text,
                             difference="候选为空但独立转录有内容。"))
    if not transcript_text:
        issues.append(_issue("independent_transcript_empty", region_id=region_id,
                             difference="独立转录为空，不能证明候选正确。", certainty="uncertain"))
    if _UNREADABLE_RE.search(transcript_text):
        issues.append(_issue("unreadable_glyph", region_id=region_id,
                             difference="独立转录包含无法识别的局部字符，保留待核对。", certainty="uncertain"))
    if candidate_text != transcript_text:
        issues.extend(_kind_issues(candidate_text, transcript_text, content_type=content_type, region_id=region_id))
    matcher = difflib.SequenceMatcher(a=candidate_text, b=transcript_text, autojunk=len(candidate_text)+len(transcript_text)>4096)
    for tag, i1, i2, j1, j2 in matcher.get_opcodes():
        if tag == "equal":
            continue
        code = "extra_text" if tag == "delete" else "missing_text" if tag == "insert" else "text_difference"
        if any(issue["code"] == code and issue.get("candidate_span") == {"start": i1, "end": i2, "unit":"codepoint"} for issue in issues if i2 > i1):
            continue
        issues.append(_issue(code, candidate_span={"start": i1, "end": i2} if i2 > i1 else None,
                             transcript_span={"start": j1, "end": j2} if j2 > j1 else None,
                             candidate_text=candidate_text[i1:i2], transcript_text=transcript_text[j1:j2],
                             region_id=region_id,
                             difference=f"{tag}: 候选[{i1}:{i2}] 与独立转录[{j1}:{j2}] 不同。"))
    # Deduplicate identical evidence while preserving distinct positions.
    unique, seen = [], set()
    for issue in issues:
        key = (issue.get("code"), issue.get("region_id"), json.dumps(issue.get("candidate_span"), sort_keys=True),
               json.dumps(issue.get("transcript_span"), sort_keys=True), issue.get("quoted_text"), issue.get("observed_difference"))
        if key not in seen:
            seen.add(key); unique.append(issue)
    match = bool(transcript_text.strip()) and candidate_text == transcript_text and not _UNREADABLE_RE.search(transcript_text)
    return {
        "schema_version": SCHEMA_VERSION,
        "review_kind": "independent_transcript_comparison",
        "candidate_id": str(candidate_id or "")[:256],
        "candidate_text_sha256": _sha(candidate_text),
        "transcript_sha256": _sha(transcript_text),
        "image_sha256": str(image_sha256 or ""),
        "content_type": content_type if content_type in {"text", "formula", "code", "table"} else "text",
        "normalization_version": NORMALIZATION_VERSION,
        "coverage_result": "complete" if match else ("partial" if candidate_text else "unknown"),
        "fidelity_result": "match" if match else "mismatch",
        "issues": unique,
        "raw_candidate": candidate_text,
        "raw_transcript": transcript_text,
        "machine_reviewed": True,
        "user_confirmed": False,
        "note": "Agreement is not correctness or completeness; known inventory gaps remain.",
    }


_VERIFICATION_CODES = {
    "missing_required_region", "unreadable_glyph", "critical_symbol_difference",
    "negation_difference", "date_difference", "unit_difference", "table_cell_difference",
    "code_indentation_difference", "text_difference", "missing_text", "extra_text",
    "unknown_inventory", "cross_source_shortfall", "source_suspected_error",
}


def validate_verification(payload: Any, *, candidate: Mapping[str, Any], image_evidence: Sequence[Mapping[str, Any]] = (),
                          inventory_digest: str = "", expected_revision: str = "",
                          known_gap: bool = False) -> dict:
    """Validate a model review locally; invalid/always-pass output stays unresolved.

    ``payload`` may be a dict or JSON text. A review is accepted only if every
    cited candidate span/quoted text and image hash can be checked against the
    frozen candidate/evidence. The returned record is machine_reviewed only.
    """

    if isinstance(image_evidence, Mapping):
        image_evidence = [image_evidence]
    errors: list[str] = []
    if isinstance(payload, str):
        try:
            parsed = json.loads(payload)
        except (ValueError, TypeError):
            errors.append("review_json_invalid"); parsed = None
    elif isinstance(payload, Mapping):
        parsed = payload
    else:
        errors.append("review_not_object"); parsed = None
    if not isinstance(parsed, Mapping):
        return _invalid_verification(errors, candidate, image_evidence)
    expected_keys = {"review_id", "candidate_id", "candidate_text_sha256", "inventory_digest",
                     "image_refs", "reviewed_regions", "coverage_result", "fidelity_result", "issues"}
    if not isinstance(parsed, Mapping) or not expected_keys <= set(parsed):
        errors.append("review_fields_invalid")
    if not isinstance(parsed.get("review_id"), str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,128}", parsed["review_id"]):
        errors.append("review_id_invalid")
    candidate_text = str(candidate.get("text") or "")
    candidate_id = str(candidate.get("candidate_id") or candidate.get("id") or "")
    if str(parsed.get("candidate_id") or "") != candidate_id:
        errors.append("candidate_id_mismatch")
    if str(parsed.get("candidate_text_sha256") or "") != _sha(candidate_text):
        errors.append("candidate_text_hash_mismatch")
    if str(parsed.get("inventory_digest") or "") != str(inventory_digest):
        errors.append("inventory_digest_mismatch")
    regions = {str(row.get("region_id") or "") for row in image_evidence}
    images = {str(row.get("crop_hash") or row.get("full_image_hash") or "") for row in image_evidence}
    raw_images = parsed.get("image_refs")
    if not isinstance(raw_images, list) or not raw_images:
        errors.append("image_refs_missing")
    else:
        for ref in raw_images:
            if not isinstance(ref, Mapping) or not any(
                ref.get("crop_hash") == row.get("crop_hash")
                and ref.get("full_image_hash") == row.get("full_image_hash")
                and bool(row.get("crop_hash")) for row in image_evidence
            ):
                errors.append("image_reference_invalid")
    raw_regions = parsed.get("reviewed_regions")
    if not isinstance(raw_regions, list) or not raw_regions:
        errors.append("regions_missing")
    else:
        for region in raw_regions:
            if (not isinstance(region, Mapping) or not isinstance(region.get("region_id"), str)
                    or region.get("region_id") not in regions):
                errors.append("region_reference_invalid")
    issues = parsed.get("issues")
    if not isinstance(issues, list):
        errors.append("issues_invalid"); issues = []
    checked_issues = []
    for row in issues:
        if not isinstance(row, Mapping):
            errors.append("issue_invalid"); continue
        code = str(row.get("code") or "")
        if code not in _VERIFICATION_CODES:
            errors.append("issue_code_invalid"); continue
        span = row.get("candidate_span")
        quoted = row.get("quoted_text")
        if span is not None:
            if (not isinstance(span, Mapping) or span.get("unit") != "codepoint"
                    or type(span.get("start")) is not int or type(span.get("end")) is not int
                    or span["start"] < 0 or span["end"] <= span["start"] or span["end"] > len(candidate_text)):
                errors.append("issue_span_invalid"); continue
            if quoted != candidate_text[span["start"]:span["end"]]:
                errors.append("issue_quote_mismatch"); continue
        elif quoted is not None and quoted != "":
            errors.append("issue_quote_without_span"); continue
        region_id = row.get("region_id")
        if region_id is not None and str(region_id) not in regions:
            errors.append("issue_region_invalid"); continue
        if row.get("certainty", "uncertain") not in quality.ISSUE_CERTAINTY:
            errors.append("issue_certainty_invalid"); continue
        evidence_refs = row.get("evidence_refs", [])
        if not isinstance(evidence_refs, list) or not all(isinstance(r, str) for r in evidence_refs):
            errors.append("issue_evidence_invalid"); continue
        checked_issues.append({
            "issue_id": quality.issue({
                "code": code, "region_id": region_id,
                "candidate_span": None if span is None else {"start": span["start"], "end": span["end"], "unit": "codepoint"},
                "quoted_text": quoted, "observed_difference": str(row.get("observed_difference") or "")[:2000],
                "certainty": str(row.get("certainty") or "uncertain"),
                "evidence_refs": [str(ref) for ref in row.get("evidence_refs") or []][:20],
                "requires_review": True,
            })["issue_id"],
            "code": code, "region_id": region_id,
            "candidate_span": None if span is None else {"start": span["start"], "end": span["end"], "unit": "codepoint"},
            "quoted_text": quoted, "observed_difference": str(row.get("observed_difference") or "")[:2000],
            "certainty": str(row.get("certainty") or "uncertain"),
        })
    coverage = str(parsed.get("coverage_result") or "")
    fidelity = str(parsed.get("fidelity_result") or "")
    if coverage not in {"complete", "partial", "unknown"}:
        errors.append("coverage_result_invalid")
    if fidelity not in {"match", "mismatch", "unchecked"}:
        errors.append("fidelity_result_invalid")
    if coverage == "complete" and fidelity == "match" and (checked_issues or not candidate_text.strip()):
        errors.append("review_contradicts_content_or_issues")
    if fidelity == "mismatch" and not checked_issues:
        errors.append("mismatch_without_evidence")
    # An always-pass response without concrete positive evidence is not a
    # verified result. A known gap cannot be cleared by any pass.
    if known_gap and coverage == "complete":
        errors.append("known_gap_cannot_be_cleared_by_review")
    if coverage == "complete" and fidelity == "match" and not checked_issues:
        if not raw_regions or not raw_images:
            errors.append("pass_without_region_evidence")
    if errors:
        return _invalid_verification(errors, candidate, image_evidence)
    return {
        "schema_version": SCHEMA_VERSION,
        "review_kind": "verification",
        "review_id": str(parsed["review_id"])[:256],
        "candidate_id": candidate_id,
        "candidate_text_sha256": _sha(candidate_text),
        "inventory_digest": str(inventory_digest),
        "image_refs": [{"crop_hash": row.get("crop_hash"), "full_image_hash": row.get("full_image_hash")}
                       for row in deepcopy(list(raw_images))],
        "reviewed_regions": [str(row.get("region_id")) for row in raw_regions],
        "coverage_result": coverage,
        "fidelity_result": fidelity,
        "issues": checked_issues,
        "actor": "model",
        "machine_reviewed": True,
        "user_confirmed": False,
        "model_ref_fingerprint": str(parsed.get("model_ref_fingerprint") or "")[:128],
        "usage_ref": str(parsed.get("usage_ref") or "")[:256],
        "created_at": str(parsed.get("created_at") or "")[:80],
        "prompt_version": str(parsed.get("prompt_version") or PROMPT_VERSION)[:80],
        "normalization_version": NORMALIZATION_VERSION,
        "expected_revision": str(expected_revision or ""),
        "status": "reviewed",
        "note": "Structural validation only; model agreement is not an independent gold standard.",
    }


def _invalid_verification(errors: Sequence[str], candidate: Mapping[str, Any],
                           image_evidence: Sequence[Mapping[str, Any]]) -> dict:
    return {
        "schema_version": SCHEMA_VERSION,
        "review_kind": "verification",
        "status": "unresolved",
        "errors": list(dict.fromkeys(str(error) for error in errors))[:40],
        "candidate_id": str(candidate.get("candidate_id") or candidate.get("id") or ""),
        "candidate_text_sha256": _sha(str(candidate.get("text") or "")),
        "image_refs": [{"crop_hash": row.get("crop_hash"), "full_image_hash": row.get("full_image_hash")}
                       for row in image_evidence],
        "machine_reviewed": False,
        "user_confirmed": False,
        "issues": [],
    }


def compose_candidate(parts: Sequence[Mapping[str, Any]], *, owner: str) -> dict:
    """Compose located parts in source reading order without adopting them.

    Each part is ``{candidate_id,text,source_ref,synthetic? ,regions:[...],
    atomic_group_id, status}``. Only current revision parts are accepted. Pending
    parts remain separate and are not replaced by inferred textbook prose.
    """

    if owner not in {"material", "pair"}:
        raise quality._invalid("组合 owner 无效。")
    if not parts:
        raise quality._invalid("没有可组合的区域。")
    source_versions: dict[str, tuple[str, str]] = {}
    normalized = []
    for index, raw in enumerate(parts):
        if not isinstance(raw, Mapping):
            raise quality._invalid("组合部分必须是对象。")
        source_ref = raw.get("source_ref") or {}
        revision = str(source_ref.get("material_revision") or raw.get("material_revision") or "")
        material_id = str(source_ref.get("material_id") or "")
        identity = (revision, str(source_ref.get("source_sha256") or ""))
        previous = source_versions.get(material_id)
        if previous is not None and previous != identity:
            raise quality._invalid("同一来源出现不同修订版，禁止混合组合。")
        source_versions[material_id] = identity
        text = raw.get("text")
        regions = raw.get("regions") if isinstance(raw.get("regions"), list) else []
        row = {
            "part_id": "part_" + hashlib.sha256(f"{index}:{raw.get('candidate_id')}:{text}".encode()).hexdigest()[:20],
            "candidate_id": str(raw.get("candidate_id") or "")[:256],
            "text": text if isinstance(text, str) else "",
            "source_ref": quality.source_ref(source_ref),
            "regions": [
                {
                    "region_id": str(region.get("region_id") or ""),
                    "order": region.get("order") if type(region.get("order")) is int else None,
                }
                for region in regions if isinstance(region, Mapping)
            ],
            "atomic_group_id": str(raw.get("atomic_group_id") or "")[:256] or None,
            "status": str(raw.get("status") or "located"),
            "revision": revision,
        }
        normalized.append(row)
    for row in normalized:
        if not row["text"].strip() or not any(r["order"] is not None for r in row["regions"]):
            row["status"] = "pending"
    pending = [row for row in normalized if row["status"] in {"pending", "unlocated", "unresolved"}]
    located = [row for row in normalized if row not in pending]
    # A partially unresolved atomic group is not silently split.
    pending_groups = {row["atomic_group_id"] for row in pending if row["atomic_group_id"]}
    blocked = [row for row in located if row["atomic_group_id"] in pending_groups]
    pending.extend({**row, "status": "pending"} for row in blocked)
    located = [row for row in located if row not in blocked]
    # Reading order is authoritative only when present; do not infer page order
    # from text length or file names.
    for row in located:
        orders = [region["order"] for region in row["regions"] if region["order"] is not None]
        row["_order"] = min(orders) if orders else None
    located.sort(key=lambda row: (row["_order"] is None, row["_order"] if row["_order"] is not None else 0))
    seen_regions = set()
    kept, output_parts = [], []
    for row in located:
        scope = quality.canonical({key: row["source_ref"].get(key) for key in (
            "material_id", "material_revision", "source_sha256", "unit_id", "physical_number")})
        region_ids = [(scope, region["region_id"]) for region in row["regions"] if region["region_id"]]
        box = row["source_ref"].get("bbox")
        overlaps = False
        if box:
            for prev in kept:
                other = prev["source_ref"].get("bbox")
                same_unit = all(row["source_ref"].get(k) == prev["source_ref"].get(k)
                    for k in ("material_id", "material_revision", "source_sha256", "unit_id", "physical_number"))
                if other and same_unit and min(box[2], other[2]) > max(box[0], other[0]) and min(box[3], other[3]) > max(box[1], other[1]):
                    overlaps = True
        if region_ids and any(region_id in seen_regions for region_id in region_ids):
            # Keep competing/partially overlapping content visible. Only an
            # identical candidate occurrence is safe to discard.
            if not any(prev["candidate_id"] == row["candidate_id"] and prev["text"] == row["text"]
                       and prev["source_ref"] == row["source_ref"] and prev["regions"] == row["regions"] for prev in kept):
                pending.append({**row, "status": "overlap_unresolved"})
            continue
        if overlaps:
            pending.append({**row, "status": "overlap_unresolved"})
            continue
        if row["text"]:
            offset = sum(len(part["text"]) for part in output_parts)
            output_parts.append({
                "candidate_id": row["candidate_id"], "text": row["text"],
                "source_ref": row["source_ref"], "regions": row["regions"],
                "atomic_group_id": row["atomic_group_id"],
                "span": {"start": offset, "end": offset + len(row["text"]), "unit": "codepoint"},
                "_offset": offset,
            })
        seen_regions.update(region_ids)
        kept.append(row)
    text = "".join(part["text"] for part in output_parts)
    return {
        "schema_version": SCHEMA_VERSION,
        "candidate_id": "qc_" + quality.digest("composition", {"owner": owner, "parts": normalized})[:24],
        "owner": owner,
        "kind": "composed_candidate",
        "text": text,
        "source_refs": [row["source_ref"] for row in kept],
        "segments": [{key: value for key, value in part.items() if not key.startswith("_")}
                     for part in output_parts],
        "pending": [{"part_id": row["part_id"], "candidate_id": row["candidate_id"],
                     "source_ref": row["source_ref"], "regions": row["regions"],
                     "atomic_group_id": row["atomic_group_id"], "status": row["status"]}
                    for row in pending],
        "status": "candidate" if output_parts else "pending",
        "machine_reviewed": False,
        "user_confirmed": False,
        "note": "Candidate only; not adopted, published or indexed.",
    }


__all__ = ["transcription_request", "assert_independent_input", "compare_transcript",
           "validate_verification", "compose_candidate", "PROMPT_VERSION", "NORMALIZATION_VERSION"]
