"""Rule-only query intent and exact-locator extraction (SL-06-02).

There is deliberately no model call and no gold-label lookup here. The rules
recognise the locator forms C13 requires (question/exercise number, chapter,
article/clause, case id, quoted text and comparison operators) and otherwise
fall back to a broad intent. An ambiguous query is never forced into an exact
hit: exact groups are hints, and the retriever still has to find them.
"""

from __future__ import annotations

import re
from typing import Any, Iterable
import unicodedata

CJK_RE = re.compile(r"[\u3400-\u9fff\u3040-\u30ff\uac00-\ud7af]")
TOKEN_RE = re.compile(r"[^\W_]+", re.UNICODE)
QUOTE_RE = re.compile(r"「([^」]{1,200})」|『([^』]{1,200})』|“([^”]{1,200})”|«([^»]{1,200})»|\"([^\"]{1,200})\"|'([^']{1,200})'")
EXAMPLE_RE = re.compile(r"\bexample\s+([0-9]{1,4})\b", re.I)
PRACTICE_RE = re.compile(r"\bpractice\s+([0-9]{1,4})\b", re.I)
CHAPTER_RE = re.compile(r"\bchapter\s+([0-9]{1,4})\b", re.I)
QUESTION_RE = re.compile(r"\b(?:question|exercise|problem)\s+([0-9]{1,4}(?:\.[0-9]{1,4})*)\b", re.I)
CJK_QUESTION_RE = re.compile(r"(?:第\s*[0-9零〇一二两三四五六七八九十百千]+\s*题|(?:例题?|习题|练习题?)\s*[0-9零〇一二两三四五六七八九十百千]+(?:\.[0-9]+)*)")
CJK_CHAPTER_RE = re.compile(r"第\s*[0-9零〇一二两三四五六七八九十百千]+\s*[章节]")
ARTICLE_RE = re.compile(r"\b(?:article|art\.)\s*([0-9]{1,4}(?:\s*\([0-9]{1,4}\))?)", re.I)
CLAUSE_RE = re.compile(r"\b(?:clause|section)\s+([0-9]{1,4}(?:\.[0-9]{1,4})?)", re.I)
CASE_RE = re.compile(r"\bcase\s+([A-Z]{1,4}-[0-9]{1,5})\b", re.I)
PROPER_RE = re.compile(r"\b[A-Z][A-Za-z0-9]*(?:[’']s)?(?:\s+[A-Z][A-Za-z0-9]*){1,3}\b")
YEAR_RE = re.compile(r"(?<!\d)((?:19|20|21)\d{2})(?!\d)")
CJK_ARTICLE_RE = re.compile(r"第\s*([0-9一二三四五六七八九十百]{1,8})\s*(?:条|款|章|节)")
COMPARISON_RE = re.compile(r"<=|>=|==|!=|<|>")

_EXAM_RE = re.compile(
    r"\b(?:exam|exams|examination|examinations)\b|syllabus|scope|required|tested|考|期末|真题|大纲|范围|必考|重点",
    re.I,
)
_QUESTION_RE = re.compile(
    r"\b(?:write|compute|calculate|solve|translate|implement|prove|derive|determine|find its|find the|complete the)\b"
    r"|请(?:写|计算|求解|翻译|实现|证明|推导|判断|求)|求(?:出|解)?",
    re.I,
)
_RELATION_RE = re.compile(
    r"\b(?:connect|compare|relationship|relate|work together|support or limit|distinguish|contrast)\b"
    r"|联系|关系|对比|比较|区别|异同",
    re.I,
)
_EXACT_RE = re.compile(
    r"\b(?:example|practice|chapter|article|clause|section|case)\s+[A-Za-z0-9]"
    r"|第\s*[0-9一二三四五六七八九十百]+\s*(?:条|款|章|节)"
    r"|where does the text|题号|条款|§",
    re.I,
)
_PERSONAL_RE = re.compile(
    r"\b(?:personally|personal)\s+(?:think|thought|believe|opinion|feel)|what\s+do\s+you\s+think",
    re.I,
)
_LEGAL_GUARANTEE_RE = re.compile(
    r"\bwill\s+(?:a|the)\s+court\s+(?:definitely|surely|certainly|always)?\s*(?:rule|decide)"
    r"|\bguarantee(?:d)?\s+(?:outcome|win|result)|\bdefinitely\s+(?:liable|guilty|win)",
    re.I,
)
_UNSPECIFIED_RE = re.compile(
    r"\bunspecified\s+(?:gpu|device|hardware|model|machine|environment)|\bany\s+unspecified\b",
    re.I,
)
_ABSOLUTE_RE = re.compile(
    r"\bonly\s+correct\s+(?:answer|translation|solution)|\bonly\s+one\s+(?:answer|translation)",
    re.I,
)
_CONCEPT_RE = re.compile(
    r"\b(?:explain|definition|define|what is|what does|what are|why|how|meaning|mean|concept|method|principle)\b"
    r"|解释|定义|是什么|什么是|为什么|怎么|如何|概念|方法|原理",
    re.I,
)


def tokenize(text: str) -> list[str]:
    """NFKC/casefold tokens preserving accents; CJK gets char + bigram terms.

    Comparison operators are kept as tokens because ``<`` and ``<=`` are a
    required source distinction that a generic word tokenizer erases.
    """
    normalized = unicodedata.normalize("NFKC", str(text or "")).casefold()
    tokens: list[str] = []
    for match in COMPARISON_RE.finditer(normalized):
        tokens.append(match.group(0))
    for token in TOKEN_RE.findall(normalized):
        tokens.append(token)
        # A small, language-agnostic plural fold keeps "mean"/"means" and
        # "mark"/"marks" comparable without a stemming dependency. It does not
        # touch accents, CJK terms or comparison operators.
        if len(token) > 4 and token.endswith("s") and not token.endswith("ss"):
            tokens.append(token[:-1])
        if CJK_RE.search(token):
            tokens.extend(list(token))
            tokens.extend(token[i : i + 2] for i in range(len(token) - 1))
    return [token for token in tokens if token]


def query_terms(query: str) -> list[str]:
    """Unique query terms in first-seen order (bounded by caller validation)."""
    seen: set[str] = set()
    out: list[str] = []
    for token in tokenize(query):
        if token in seen:
            continue
        seen.add(token)
        out.append(token)
    return out


def _quoted(query: str) -> list[str]:
    out: list[str] = []
    for match in QUOTE_RE.finditer(query):
        value = next((group for group in match.groups() if group), "")
        value = value.strip()
        if value and value not in out:
            out.append(value)
    return out[:8]


def _chapter_after(query: str, position: int) -> str | None:
    # A single chapter scopes the locator whether it is written before or
    # after the question number. Multiple chapters use the nearest hint.
    matches = list(CHAPTER_RE.finditer(query))
    match = min(matches, key=lambda item: min(abs(item.start()-position), abs(item.end()-position))) if matches else None
    return match.group(1) if match else None


def exact_groups(query: str) -> list[dict[str, Any]]:
    """Locator hints with a stable, explainable shape.

    ``terms`` must all match one source unit for a pair/locator group. A lone
    year is intentionally weak and never becomes an exact group by itself.
    """
    groups: list[dict[str, Any]] = []
    # A year plus an exam-paper label can directly locate an uploaded paper
    # even when the scanned body omits its cover and every block shares a year.
    exam_paper = re.fullmatch(
        r"\s*((?:19|20|21)\d{2})\s*(?:exam(?:ination)?(?: papers?)?|年?\s*(?:期末|期中)?(?:考试|试卷|真题|考卷))\s*[?？]?\s*",
        query, re.I,
    )
    if exam_paper:
        groups.append({"kind": "exam_year", "terms": [exam_paper[1]], "label": query.strip(), "strong": True})
    for match in EXAMPLE_RE.finditer(query):
        number = match.group(1)
        chapter = _chapter_after(query, match.end())
        if chapter:
            groups.append(
                {
                    "kind": "example_chapter",
                    "terms": [f"example {number}", f"chapter {chapter}"],
                    "label": f"Example {number} / Chapter {chapter}",
                    "strong": True,
                }
            )
        else:
            groups.append(
                {
                    "kind": "example",
                    "terms": [f"example {number}"],
                    "label": f"Example {number}",
                    "strong": True,
                }
            )
    for match in PRACTICE_RE.finditer(query):
        groups.append(
            {
                "kind": "practice",
                "terms": [f"practice {match.group(1)}"],
                "label": f"Practice {match.group(1)}",
                "strong": True,
            }
        )
    for match in QUESTION_RE.finditer(query):
        terms = [match.group(0)]
        chapter = _chapter_after(query, match.end())
        if chapter:
            terms.append(f"chapter {chapter}")
        groups.append({"kind": "question", "terms": terms, "label": match.group(0), "strong": True})
    chapters = list(CJK_CHAPTER_RE.finditer(query))
    for match in CJK_QUESTION_RE.finditer(query):
        terms = [match.group(0)]
        if chapters:
            chapter = min(chapters, key=lambda item: min(abs(item.start()-match.end()), abs(item.end()-match.start())))
            terms.append(chapter.group(0))
        groups.append({"kind": "cjk_question", "terms": terms, "label": " / ".join(terms), "strong": True})
    for regex, kind, label in (
        (ARTICLE_RE, "article", "Article"),
        (CLAUSE_RE, "clause", "Clause"),
        (CASE_RE, "case", "Case"),
    ):
        for match in regex.finditer(query):
            term = match.group(0).strip().casefold()
            term = re.sub(r"\s+", " ", term)
            groups.append(
                {"kind": kind, "terms": [term], "label": f"{label} {match.group(1)}", "strong": True}
            )
    for match in CJK_ARTICLE_RE.finditer(query):
        groups.append(
            {
                "kind": "cjk_locator",
                "terms": [match.group(0).strip()],
                "label": match.group(0).strip(),
                "strong": True,
            }
        )
    for value in _quoted(query):
        groups.append(
            {"kind": "quote", "terms": [value], "label": value[:80], "strong": True}
        )
    symbols = list(dict.fromkeys(match.group(0) for match in COMPARISON_RE.finditer(query)))
    if symbols:
        groups.append(
            {"kind": "comparison", "terms": symbols, "label": " ".join(symbols), "strong": True}
        )
    years = list(dict.fromkeys(int(group) for group in YEAR_RE.findall(query)))
    if years:
        stop = {
            "what", "which", "where", "when", "why", "how", "who", "who's",
            "the", "this", "that", "these", "those", "is", "are", "was", "were",
            "did", "does", "do", "find", "explain", "connect", "using", "compute",
            "write", "translate", "determine", "analyse", "analyze", "compare",
        }
        for match in PROPER_RE.finditer(query):
            raw = match.group(0).replace("’s", "").replace("'s", "").strip()
            words = raw.split()
            if len(words) < 2 or words[0].casefold() in stop:
                continue
            if any(word.casefold() in ("chapter", "article", "example", "practice", "clause", "section", "case") for word in words):
                continue
            # A named entity plus a year is a useful locator when the name is
            # not merely the first capitalized word of a question.
            groups.append(
                {
                    "kind": "name_year",
                    "terms": [raw.casefold(), str(years[0])],
                    "label": f"{raw} / {years[0]}",
                    "strong": True,
                }
            )
            break
    # Deduplicate by normalized term tuple.
    seen: set[tuple[str, ...]] = set()
    out: list[dict[str, Any]] = []
    for group in groups:
        key = tuple(str(item).casefold() for item in group["terms"])
        if not key or key in seen:
            continue
        seen.add(key)
        out.append(group)
    return out[:12]


def classify(query: str, *, mode: str = "factual") -> dict[str, Any]:
    """Return one C13 intent plus locator hints; never a fabricated answer."""
    text = str(query or "").strip()
    groups = exact_groups(text)
    if _EXAM_RE.search(text):
        intent = "exam"
    elif _EXACT_RE.search(text) or any(group["strong"] for group in groups):
        intent = "exact"
    elif _RELATION_RE.search(text):
        intent = "relation"
    elif _QUESTION_RE.search(text):
        intent = "question"
    elif _CONCEPT_RE.search(text):
        intent = "concept"
    elif mode == "exploratory":
        intent = "exploratory"
    else:
        intent = "unknown"
    years = list(dict.fromkeys(int(group) for group in YEAR_RE.findall(text)))[:8]
    return {
        "intent": intent,
        "exact_groups": groups,
        "quoted": _quoted(text),
        "years": years,
        "comparison_symbols": list(
            dict.fromkeys(match.group(0) for match in COMPARISON_RE.finditer(text))
        ),
        "ambiguous": len(groups) > 1 and len({group["kind"] for group in groups}) > 1,
    }


def unanswerable_reason(query: str) -> str | None:
    """A conservative capability gate for questions sources cannot settle.

    These are not benchmark labels: they describe evidence that a document
    corpus cannot supply (private opinion, a guaranteed legal outcome, an
    unspecified device, or an absolute "only correct" claim).
    """
    text = str(query or "")
    if _PERSONAL_RE.search(text):
        return "personal_opinion_not_in_sources"
    if _LEGAL_GUARANTEE_RE.search(text):
        return "legal_outcome_requires_advice"
    if _UNSPECIFIED_RE.search(text):
        return "unspecified_input"
    if _ABSOLUTE_RE.search(text):
        return "absolute_answer_not_supported"
    return None


def _locator_text(text: str) -> str:
    value = re.sub(r"\s+", " ", unicodedata.normalize("NFKC", str(text)).casefold())
    digits = dict(zip("零〇一二两三四五六七八九", [0, 0, 1, 2, 2, 3, 4, 5, 6, 7, 8, 9]))

    def number(match: re.Match[str]) -> str:
        raw = match.group(1)
        if raw.isascii() and raw.isdigit():
            return str(int(raw))
        if not any(char in raw for char in "十百千"):
            return str(int("".join(str(digits.get(char, char)) for char in raw)))
        total = current = 0
        for char in raw:
            if char in digits:
                current = digits[char]
            elif char in "十百千":
                total += (current or 1) * {"十": 10, "百": 100, "千": 1000}[char]
                current = 0
        return str(total + current)

    value = re.sub(r"(?<=[第例题习练])\s*([0-9零〇一二两三四五六七八九十百千]+)", number, value)
    value = re.sub(r"(第\d+)\s*([章节条题款问])", r"\1\2", value)
    return value


def contains_all(text: str, terms: Iterable[str]) -> bool:
    """Literal locator conjunction with numeric/identifier boundaries."""
    haystack = _locator_text(text)
    for term in terms:
        needle = _locator_text(str(term))
        if not needle:
            return False
        left = r"(?<![\w])" if needle[0].isascii() and needle[0].isalnum() else ""
        right = r"(?![\w])" if needle[-1].isascii() and needle[-1].isalnum() else ""
        if needle[-1].isdigit():
            right = r"(?!\d|\.\d)" if CJK_RE.search(needle) else r"(?!\w|\.\d)"
        if re.search(left + re.escape(needle) + right, haystack) is None:
            return False
    return True


__all__ = [
    "classify",
    "contains_all",
    "exact_groups",
    "query_terms",
    "tokenize",
    "unanswerable_reason",
]
