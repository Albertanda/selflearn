"""Local source checks and navigation for server-confirmed PDF textbooks."""
from collections import defaultdict
import re

import pymupdf


_INTERVAL = re.compile(r"(?<![\d.])(-?\d+(?:\.\d+)?)([≤<])([A-Za-z])([≤<])(-?\d+(?:\.\d+)?)")


def _intervals(text):
    normalized = re.sub(r"\\(?:leqslant|leq|le)(?![A-Za-z])", "≤", text)
    normalized = re.sub(r"\\lt(?![A-Za-z])", "<", normalized)
    normalized = re.sub(r"\s+", "", normalized)
    return set(_INTERVAL.findall(normalized))


def inspect_pdf(path, blocks, page_count):
    """Flag a collapsed strict interval only when the native page disagrees.

    An intended empty interval, ambiguous native boundaries, or a scanned
    source supplies no proof of disagreement. The source is never rewritten.
    """
    starts = {}
    conflicts = {}
    suspects = defaultdict(list)
    for block in blocks:
        if not block.get("page") or "<" not in block["text"]:
            continue
        for row in _intervals(block["text"]):
            if row[0] == row[4] and "<" in (row[1], row[3]):
                suspects[block["page"]].append((block["id"], row))
    try:
        with pymupdf.open(path) as pdf:
            if page_count and len(pdf) != page_count:
                return [], {}
            page_count = len(pdf)
            for depth, title, page in pdf.get_toc():
                if depth == 1 and 1 <= page <= page_count and title.strip():
                    starts.setdefault(page, title.strip()[:250])
            for page, rows in suspects.items():
                if not 1 <= page <= page_count:
                    continue
                original = {row for line in pdf[page - 1].get_text().splitlines() for row in _intervals(line)}
                for block_id, row in rows:
                    matches = [r for r in original if r[:4] == row[:4]]
                    if len(matches) == 1 and matches[0] != row:
                        conflicts[block_id] = {"page": page, "code": "interval_source_mismatch",
                                               "read": "".join(row), "native": "".join(matches[0])}
    except (RuntimeError, ValueError, OSError):
        # Missing geometry/TOC cannot confer evidence on a candidate.
        return [], {}
    if not starts:
        starts = {page: "" for page in range(1, page_count + 1, 32)}
    starts.setdefault(1, "")
    ordered = sorted(starts)
    sections = [{"start": start, "end": end - 1, "title": starts[start]}
                for start, end in zip(ordered, [*ordered[1:], page_count + 1])]
    return sections, conflicts
