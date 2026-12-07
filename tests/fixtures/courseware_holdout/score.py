"""Score source-located questions separately for selected text and available readings.

This is a deterministic answer-evidence benchmark, not a general semantic grader. Dimensions,
table keys, control flow, inequalities and line legends require their source relationship.
"""

import argparse
import hashlib
import html
import json
from pathlib import Path
import re
import unicodedata

QUESTION_HASH = "d3da05861d02fa787f61d455d7ba6ad4cbb818a9f6270c3266e9deeca482b4cf"


def compact(text):
    value = html.unescape(text)
    # Formatting containers and crop links carry no source labels or numeric values.
    value = re.sub(r"<(?:/?div|img)\b[^>]*>", " ", value, flags=re.I)
    value = re.sub(r"(?m)^\s*_{3,}\s*$", " ", value)
    value = re.sub(
        r"<(?:/?(?:table|tbody|thead|tr|th|td|sub|sup|b|i|strong|em))(?:\s[^>]+)?>",
        " ",
        value,
        flags=re.I,
    )
    return re.sub(r"[\s|$`*{}]+", "", unicodedata.normalize("NFKC", value))


def exact_fact(fact, text):
    expected = compact(fact)
    pattern = re.escape(expected)
    if expected[0].isdigit():
        pattern = r"(?<![.0-9+−-])" + pattern
    if expected[-1].isdigit():
        pattern += r"(?![0-9]|\.[0-9])"
    return bool(re.search(pattern, text))


def facts_supported(key, expected, text):
    flat = compact(text).replace(r"\leq", "≤").replace(r"\le", "≤").replace("<=", "≤")
    if key == "calculus-2":
        return [exact_fact("0<h", flat), exact_fact("h≤0.25", flat)]
    if key == "computing-1":
        guard = re.search(r"if\s+attempts\s*(?:>=|≥)\s*3\s*:", text)
        return [
            bool(guard),
            bool(guard and re.match(r"(?:[ \t]+|\r?\n[ \t]+)return\s+WAIT\b", text[guard.end() :])),
        ]
    if key in {"calculus-3", "statistics-3"}:
        label = r"B\(t\)=(?:t\^?2)(?![0-9])" if key == "calculus-3" else "Treatment"
        line = re.compile(
            r"(?:(?i:dashed(?:line|curve|series)?(?:represents|marks|is|=|:)?)|[-—–一]{2,})" + label
        )
        return [bool(line.search(flat))]
    if key == "chemistry-2":
        return [bool(re.search(r"(?:central)?C(?:=|doublebond(?:ed)?to)O|O=C", flat))]
    if key == "mechanics-1":
        return [
            bool(re.search(pattern, flat))
            for pattern in (r"(?i:front(?:view)?)[:=]?40mm", r"(?i:top(?:view)?)[:=]?12mm")
        ]
    return [exact_fact(fact, flat) for fact in expected]


def score(arm, gold):
    records = json.loads(arm.read_bytes())["pages"]
    seen = set()
    out = []
    for row in records:
        deck, page = row["deck"], row["source_page"]
        expected = gold[deck][page - 1]
        key = f"{deck}-{page}"
        if key in seen or key != row["id"] or page != expected["source_page"]:
            raise ValueError("duplicate or mismatched source")
        seen.add(key)
        selected = facts_supported(key, expected["facts"], row["text"])
        candidates = {
            cid: facts_supported(key, expected["facts"], item["text"])
            for cid, item in row.get("candidates", {}).items()
        }
        out.append(
            dict(
                id=key,
                source_sha256=row["source_sha256"],
                image_sha256=row["image_sha256"],
                question=expected["question"],
                required=expected["facts"],
                supported=selected,
                passed=all(selected),
                candidate_support=candidates,
                any_reading=any(all(v) for v in candidates.values()) or all(selected),
                issues=row.get("issues", []),
            )
        )
    if len(out) != sum(len(rows) for rows in gold.values()):
        raise ValueError("missing answer pages")
    return dict(
        source_located_questions=len(out),
        passed=sum(r["passed"] for r in out),
        key_facts_supported=sum(sum(r["supported"]) for r in out),
        key_facts_total=sum(len(r["supported"]) for r in out),
        candidate_questions=sum(r["any_reading"] for r in out),
        rows=out,
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("arm", type=Path)
    parser.add_argument("out", type=Path)
    args = parser.parse_args()
    gold = Path(__file__).with_name("questions.json").read_bytes()
    if hashlib.sha256(gold).hexdigest() != QUESTION_HASH:
        raise ValueError("question labels changed")
    result = score(args.arm, json.loads(gold))
    args.out.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n")
    print({k: v for k, v in result.items() if k != "rows"})
