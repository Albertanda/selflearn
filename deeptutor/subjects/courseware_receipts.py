"""Decode model transport envelopes without changing literal source text or inventing a transcript."""

from __future__ import annotations

from dataclasses import dataclass
import json
import re

SCHEMA = "courseware-page-figures-v1"
_FENCE = chr(96) * 3
_FENCED = re.compile(
    rf"^{_FENCE}(?:json)?[ \t]*\r?\n(?P<body>.*?)\r?\n?[ \t]*{_FENCE}\s*(?:</details>\s*)?$",
    re.I | re.S,
)
_KINDS = {"diagram", "chart", "table", "map", "photo", "decorative", "unknown"}
_EXHIBIT = {"objects", "relations", "values", "uncertainties"}
_PARTIAL = re.compile(
    r'^\{\s*(?:"courseware-page-figures-v1"\s*:\s*\{\s*)?'
    r'(?:(?:"schema"|"kind")\s*:\s*"courseware-page-figures-v1"\s*,\s*)?'
    r'"transcript"\s*:\s*'
)
_END_TRANSCRIPT = re.compile(r'^\s*,\s*"figures"\s*:\s*\[')
_MARKER = re.compile(r'^"?(?:courseware-page-figures-v\d+)"?$')


@dataclass(frozen=True)
class PageReceipt:
    kind: str
    transcript: str
    figures: tuple = ()
    issue: str | None = None


def _unique(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise KeyError(key)
        result[key] = value
    return result


def _valid_text(value):
    if not isinstance(value, str) or not value.strip():
        return False
    try:
        value.encode("utf-8")
    except UnicodeEncodeError:
        return False
    return True


def _incomplete(src):
    # Only the first complete transcript at the prescribed path is recoverable.
    start = _PARTIAL.match(src)
    if start:
        try:
            value, end = json.JSONDecoder().raw_decode(src, start.end())
            rest = src[end:]
            if _valid_text(value) and _END_TRANSCRIPT.match(rest) and '"transcript"' not in rest:
                return PageReceipt("partial_envelope", value, issue="receipt_structure_incomplete")
        except (ValueError, RecursionError):
            pass
    return PageReceipt("invalid_envelope", "", issue="invalid_page_receipt")


def decode_page(raw, *, structured):
    """Plain/code-only transcripts pass verbatim. Generic legacy shapes require a structured job."""
    if not isinstance(raw, str):
        return PageReceipt("invalid_envelope", "", issue="invalid_page_receipt")
    src = raw.strip()
    for _ in range(3):
        wrapped = _FENCED.fullmatch(src)
        if not wrapped:
            break
        src = wrapped["body"].strip()
    # A truncated response can lack its closing fence. Still recognize reserved transport.
    open_fence = re.match(rf"^{_FENCE}(?:json)?[ \t]*\r?\n(?=\s*\{{)", src, re.I)
    if open_fence:
        src = src[open_fence.end() :].strip()
    if not src.startswith("{"):
        return PageReceipt("plain", raw)
    # A full-page ordinary transcript may legitimately be a JSON code example.
    # Only the reserved protocol discriminator identifies an envelope in that mode.
    protocol = bool(
        re.match(
            r'^\{\s*(?:"courseware-page-figures-v\d+"\s*:|"(?:schema|kind)"\s*:\s*"courseware-page-figures-v\d+")',
            src,
        )
    )
    try:
        obj = json.loads(src, object_pairs_hook=_unique)
    except (ValueError, RecursionError, KeyError) as exc:
        if not protocol and not (
            structured
            and re.match(r'^\{\s*"(?:transcript|figures|kind|schema|objects|relations)"\s*:', src)
        ):
            return PageReceipt("plain", raw)
        if isinstance(exc, KeyError):
            return PageReceipt("invalid_envelope", "", issue="invalid_page_receipt")
        return _incomplete(src)
    if not isinstance(obj, dict):
        return PageReceipt("plain", raw)
    nested = [k for k in obj if _MARKER.fullmatch(k)]
    if nested:
        if nested != [SCHEMA] or len(obj) != 1 or not isinstance(obj[SCHEMA], dict):
            return PageReceipt("invalid_envelope", "", issue="invalid_page_receipt")
        obj = obj[SCHEMA]
        protocol = True
    schema = obj.get("schema", obj.get("kind"))
    protocol = protocol or (isinstance(schema, str) and bool(_MARKER.fullmatch(schema)))
    exhibit = (
        isinstance(obj.get("kind"), str)
        and obj["kind"] in _KINDS
        and len(_EXHIBIT.intersection(obj)) >= 2
    )
    if not structured and not protocol:
        # A slide can quite literally teach JSON. In a text-only request the key
        # names alone do not establish a transport envelope. Preserve every byte.
        ambiguous = "schema" not in obj and (exhibit or
            (set(obj) == {"figures"} and isinstance(obj["figures"], list)) or
            (set(obj) == {"transcript", "figures"} and isinstance(obj["figures"], list)))
        return PageReceipt("plain", raw, issue="literal_or_figure_receipt" if ambiguous else None)
    envelope = protocol or ("transcript" in obj and "figures" in obj)
    if envelope and (
        ("schema" in obj and obj["schema"] != SCHEMA)
        or (isinstance(schema, str) and _MARKER.fullmatch(schema) and schema != SCHEMA)
    ):
        return PageReceipt("invalid_envelope", "", issue="invalid_page_receipt")
    if envelope:
        value = obj.get("transcript")
        figures = obj.get("figures")
        if _valid_text(value):
            if not isinstance(figures, list):
                return PageReceipt("partial_envelope", value, issue="receipt_structure_incomplete")
            return PageReceipt("envelope", value, tuple(figures))
        issue = "missing_page_transcript"
        return PageReceipt(
            "figure_only" if exhibit or isinstance(figures, list) else "invalid_envelope",
            "",
            issue=issue,
        )
    if exhibit or (structured and set(obj) == {"figures"} and isinstance(obj["figures"], list)):
        return PageReceipt("figure_only", "", issue="missing_page_transcript")
    return PageReceipt("plain", raw)


def bound_exhibits(decoded, frozen):
    refs = {(tuple(item["bbox"]), item["image_sha256"]) for item in frozen}
    accepted = {}
    repeated = set()
    for item in decoded.figures if len(decoded.figures) <= len(refs) else ():
        if not isinstance(item, dict):
            continue
        bbox, sha = item.get("bbox"), item.get("image_sha256")
        if not isinstance(sha, str) or not isinstance(bbox, list) or len(bbox) != 4:
            continue
        if not all(type(coord) in (int, float) for coord in bbox):
            continue
        key = tuple(bbox), sha
        if key not in refs:
            continue
        if key in accepted:
            repeated.add(key)
        accepted[key] = item.get("exhibit")
    return {key: value for key, value in accepted.items() if key not in repeated}
