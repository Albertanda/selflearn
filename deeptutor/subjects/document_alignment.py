"""Deterministic content alignment for a PDF/PPTX pair.

For equal-length exports of the same version, propose physical page order
and flag weak or contradictory evidence. Other layouts score normalized text
overlap, then uses a small monotonic dynamic program that may skip inserted or
missing units.  A many-to-one/one-to-many group is only emitted when every
sub-region has a real PDF text-block bbox; otherwise the pages stay unresolved
and are surfaced as unmatched/ambiguous.

No model, renderer, parser cache or index job is touched here.
"""

from __future__ import annotations

from collections import Counter
import difflib
import re
from typing import Any, Mapping, Sequence
import unicodedata

from deeptutor.subjects import document_pair_contracts as contracts
from deeptutor.subjects import document_pair_sources, material_reader
from deeptutor.subjects.workbench_errors import WorkbenchCode, WorkbenchError

SCORE_THRESHOLD = 0.42
GROUP_THRESHOLD = 0.40
AMBIGUITY_GAP = 0.075
MAX_GROUP = 4
MAX_SCORE_PAIRS = 100_000


def _norm(value: Any) -> str:
    text = unicodedata.normalize("NFKC", str(value or "")).lower()
    text = re.sub(r"\s+", " ", text)
    return text.strip()


def _chars(value: str) -> str:
    return re.sub(r"\s+", "", _norm(value))


def _ngrams(value: str, size: int = 3) -> set[str]:
    text = _chars(value)
    if len(text) < size:
        return {text} if text else set()
    return {text[index : index + size] for index in range(len(text) - size + 1)}


def _title(value: str) -> str:
    for line in str(value or "").splitlines():
        text = _norm(line)
        if len(_chars(text)) >= 2:
            return text[:160]
    return ""


def _lcs_length(left: str, right: str) -> int:
    """Longest common substring length, bounded so huge pages stay cheap."""

    a = _chars(left)[:4000]
    b = _chars(right)[:4000]
    if not a or not b:
        return 0
    matcher = difflib.SequenceMatcher(None, a, b, autojunk=False)
    return int(matcher.find_longest_match(0, len(a), 0, len(b)).size)


def _overlap(left: str, right: str) -> tuple[float, float, float]:
    a = _ngrams(left)
    b = _ngrams(right)
    if not a or not b:
        return 0.0, 0.0, 0.0
    common = len(a & b)
    containment = common / max(1, min(len(a), len(b)))
    jaccard = common / max(1, len(a | b))
    return containment, jaccard, common / max(1, len(a))


def _unit_evidence_text(unit: Mapping[str, Any]) -> str:
    return str(unit.get("structural_text") or unit.get("adopted_text") or unit.get("candidate_text") or unit.get("text") or "")


def _score_pair(pdf: Mapping[str, Any], slide: Mapping[str, Any]) -> dict:
    ptext = _unit_evidence_text(pdf)
    stext = _unit_evidence_text(slide)
    containment, jaccard, p_coverage = _overlap(ptext, stext)
    ptitle = _title(ptext)
    stitle = _title(stext)
    title_score = 0.0
    title_kind = None
    if ptitle and stitle:
        if ptitle == stitle:
            title_score, title_kind = 1.0, "title_exact"
        elif ptitle in stitle or stitle in ptitle:
            title_score, title_kind = 0.72, "title_contains"
        else:
            title_score = float(
                difflib.SequenceMatcher(None, ptitle, stitle, autojunk=False).ratio()
            )
    lcs = _lcs_length(ptext, stext)
    score = 0.55 * containment + 0.20 * jaccard + 0.25 * title_score
    if lcs >= 16:
        score = max(score, 0.48)
    evidence = {
        "score": round(float(score), 4),
        "containment": round(float(containment), 4),
        "jaccard": round(float(jaccard), 4),
        "pdf_coverage": round(float(p_coverage), 4),
        "title": round(float(title_score), 4),
        "lcs": int(lcs),
        "title_kind": title_kind,
    }
    confident = (
        score >= SCORE_THRESHOLD
        and (
            containment >= 0.18
            or title_kind == "title_exact"
            or lcs >= 12
            or (p_coverage >= 0.45 and len(_chars(stext)) >= 8)
        )
    )
    return {"score": float(score), "evidence": evidence, "confident": bool(confident)}


def _strong_group_candidate(score: Mapping[str, Any]) -> bool:
    evidence = score.get("evidence") or {}
    return bool(
        score.get("confident")
        and (
            float(evidence.get("containment") or 0.0) >= 0.6
            and (
                int(evidence.get("lcs") or 0) >= 18
                or evidence.get("title_kind") == "title_exact"
                or (
                    float(evidence.get("jaccard") or 0.0) >= 0.5
                    and float(evidence.get("pdf_coverage") or 0.0) >= 0.5
                )
            )
        )
    )


def _region_for_text(blocks: Sequence[Mapping[str, Any]], slide_text: str) -> dict | None:
    """Union real PDF text-block bboxes that carry this slide's text."""

    text = _chars(slide_text)
    if not text or not blocks:
        return None
    needles = [
        _chars(line)
        for line in str(slide_text or "").splitlines()
        if 6 <= len(_chars(line)) <= 180
    ]
    needles.sort(key=len, reverse=True)
    needles = needles[:12]
    matched: list[Mapping[str, Any]] = []
    matched_chars = 0
    for needle in needles:
        for block in blocks:
            block_text = _chars(block.get("text"))
            if not block_text:
                continue
            if needle in block_text or (len(block_text) >= 8 and block_text in text):
                if block not in matched:
                    matched.append(block)
                    matched_chars += min(len(needle), len(block_text))
    if not matched or matched_chars < max(8, min(24, len(_chars(slide_text)) // 5)):
        return None
    x0 = min(float(row["bbox"][0]) for row in matched)
    y0 = min(float(row["bbox"][1]) for row in matched)
    x1 = max(float(row["bbox"][2]) for row in matched)
    y1 = max(float(row["bbox"][3]) for row in matched)
    if x1 - x0 < 0.01 or y1 - y0 < 0.01:
        return None
    return [round(x0, 6), round(y0, 6), round(x1, 6), round(y1, 6)]


def _overlap_ratio(left: Sequence[float], right: Sequence[float]) -> float:
    x0 = max(left[0], right[0])
    y0 = max(left[1], right[1])
    x1 = min(left[2], right[2])
    y1 = min(left[3], right[3])
    if x1 <= x0 or y1 <= y0:
        return 0.0
    intersection = (x1 - x0) * (y1 - y0)
    smaller = min((left[2] - left[0]) * (left[3] - left[1]), (right[2] - right[0]) * (right[3] - right[1]))
    return intersection / smaller if smaller else 0.0


def _regions_for_page(
    pdf_page: Mapping[str, Any],
    slides: Sequence[Mapping[str, Any]],
    blocks: Sequence[Mapping[str, Any]],
) -> list[list[float]] | None:
    regions = []
    for slide in slides:
        region = _region_for_text(blocks, _unit_evidence_text(slide))
        if region is None:
            return None
        regions.append(region)
    for left_index in range(len(regions)):
        for right_index in range(left_index + 1, len(regions)):
            if _overlap_ratio(regions[left_index], regions[right_index]) > 0.35:
                return None
    return regions


def _unit_key(unit: Mapping[str, Any]) -> tuple[str, str]:
    return str(unit.get("variant_id")), str(unit.get("unit_id"))


def _public_source(unit: Mapping[str, Any], *, bbox: list[float] | None = None) -> dict:
    return {
        "variant_id": str(unit.get("variant_id") or ""),
        "material_id": str(unit.get("material_id") or ""),
        "material_revision": str(unit.get("material_revision") or ""),
        "source_sha256": str(unit.get("source_sha256") or ""),
        "unit_id": str(unit.get("unit_id") or ""),
        "physical_number": int(unit.get("physical_number") or 0),
        "unit_kind": str(unit.get("unit_kind") or ""),
        "parser_position": unit.get("parser_position"),
        "hidden": unit.get("hidden"),
        "parse_signature": str(unit.get("parse_signature") or ""),
        "text_signature": str(unit.get("text_signature") or ""),
        "text_revision": str(unit.get("text_revision") or ""),
        "bbox": bbox,
        "media_type": unit.get("media_type"),
        "text_basis": unit.get("text_basis"),
    }


def _logical(units: Sequence[Mapping[str, Any]], *, relation: str, status: str, evidence: list[dict], reasons: list[str]) -> dict:
    ordered = sorted(
        units,
        key=lambda row: (
            0 if row.get("unit_kind") == "page" else 1,
            int(row.get("physical_number") or 0),
        ),
    )
    return {
        "logical_unit_id": "lu_" + contracts.digest(
            "alignment-logical-unit",
            [[row.get("variant_id"), row.get("unit_id")] for row in ordered],
        )[:24],
        "unit_order": 0,
        "relation": relation,
        "status": status,
        "sources": ordered,
        "evidence": evidence,
        "reasons": reasons,
    }


def _distinct_bodies(units):
    lines = [[_norm(line) for line in _unit_evidence_text(unit).splitlines() if _norm(line)] for unit in units]
    frequency = Counter(line for page in lines for line in set(page))
    return ["\n".join(line for line in page if frequency[line] == 1) for page in lines]


def _sequence_proposal(document, source_views, pages, slides, blocks):
    variants = document.get("variants") or []
    if (len(pages) != len(slides) or len(variants) != 2
            or any(v.get("relationship") != "same_content" for v in variants)):
        return None
    pages = sorted(pages, key=lambda p: p["physical_number"])
    slides = sorted(slides, key=lambda p: p.get("slide_order") or p["physical_number"])
    if any(p["physical_number"] != n or s["physical_number"] != n
           for n, (p, s) in enumerate(zip(pages, slides), 1)):
        return None
    pbody, sbody = _distinct_bodies(pages), _distinct_bodies(slides)
    left, right = list(map(_ngrams, pbody)), list(map(_ngrams, sbody))
    units = []
    for i, page in enumerate(pages):
        scores = [len(left[i] & grams) / max(1, len(left[i] | grams)) for grams in right]
        ranked = sorted(range(len(scores)), key=scores.__getitem__, reverse=True)
        best = ranked[0]
        # Preserve a true handout/split with distinct, geometrically verified bodies.
        strong = [j for j, grams in enumerate(right) if len(grams) >= 12 and len(left[i] & grams) >= .80 * len(grams)]
        if len(strong) >= 2 and any(b == a + 1 and _regions_for_page(
                page, [slides[a], slides[b]], blocks.get(page["physical_number"], [])) for a,b in zip(strong,strong[1:])):
            return None
        strong_pages = [j for j, grams in enumerate(left) if len(grams) >= 12 and len(right[i] & grams) >= .80 * len(grams)]
        if any(b == a + 1 and all(_region_for_text(blocks.get(pages[j]["physical_number"], []), sbody[i])
                                   for j in (a,b)) for a,b in zip(strong_pages,strong_pages[1:])):
            return None
        alternative = (best != i and len(left[i] & right[best]) >= 12 and scores[best] >= .25
                       and scores[best] > scores[i] + .15 and (len(ranked) < 2 or scores[best] > scores[ranked[1]] + .075))
        supported = scores[i] >= .25 and len(left[i] & right[i]) >= 8
        reason = "possible_reorder" if alternative else "page_content_support" if supported else "page_order_only"
        evidence = {"kind": reason, "score": round(scores[i], 4)}
        if alternative:
            evidence["alternative_slide"] = slides[best]["physical_number"]
        unit = _logical([_public_source(page), _public_source(slides[i])], relation="one_to_one",
                        status="proposed" if supported and not alternative else "ambiguous",
                        reasons=[reason], evidence=[evidence])
        unit["unit_order"] = i
        units.append(unit)
    ambiguous = sum(u["status"] == "ambiguous" for u in units)
    return {"algorithm_version": "page-order-v1", "source_set_digest": source_views.get("source_set_digest"),
            "units": units, "summary": {"total": len(units), "one_to_one": len(units), "one_to_many": 0,
            "many_to_one": 0, "unmatched": 0, "proposed": len(units)-ambiguous,
            "ambiguous": ambiguous, "confirmed": 0, "physical_units": 2*len(units)}}


def plan_units(
    document: Mapping[str, Any],
    source_views: Mapping[str, Any],
    *,
    pdf_blocks: Mapping[int, Sequence[Mapping[str, Any]]] | None = None,
) -> dict:
    """Compute a proposal over every physical unit in both sources."""

    pdf_view = (source_views.get("sources") or {}).get("pdf")
    pptx_view = (source_views.get("sources") or {}).get("pptx")
    if not pdf_view or not pptx_view:
        raise WorkbenchError(
            WorkbenchCode.DOCUMENT_ALIGNMENT_INVALID, detail="配对必须同时包含 PDF 与 PPTX。"
        )
    if pdf_view.get("coverage") != "complete" or pptx_view.get("coverage") != "complete":
        raise WorkbenchError(
            WorkbenchCode.DOCUMENT_ALIGNMENT_INVALID,
            detail="无法确定完整物理页/幻灯片清单，请先补齐来源结构后再对齐；系统不会把未知当成未匹配。",
        )
    pdf_units = list(pdf_view.get("units") or [])
    slide_units = list(pptx_view.get("units") or [])
    if not pdf_units or not slide_units:
        raise WorkbenchError(
            WorkbenchCode.DOCUMENT_ALIGNMENT_INVALID, detail="来源没有可用于对齐的物理单元。"
        )
    if (len(pdf_units) + len(slide_units) > contracts.MAX_UNITS
            or len(pdf_units) * len(slide_units) > MAX_SCORE_PAIRS):
        raise WorkbenchError(WorkbenchCode.DOCUMENT_ALIGNMENT_INVALID,
                             detail="本次页面组合过多，超出自动对齐的处理范围。请拆分资料后重试；未截断或忽略任何页面。")
    sequence = _sequence_proposal(document, source_views, pdf_units, slide_units, pdf_blocks or {})
    if sequence is not None:
        return sequence
    scores: dict[tuple[int, int], dict] = {}
    pdf_bodies, slide_bodies = _distinct_bodies(pdf_units), _distinct_bodies(slide_units)
    anchors = []
    previous = document.get("alignment") or {}
    if previous.get("source_set_digest") == source_views.get("source_set_digest"):
        for unit in previous.get("units", []):
            if unit["status"] == "confirmed" and unit["relation"] == "one_to_one":
                anchors.append(tuple(next(ref["physical_number"] for ref in unit["sources"]
                                          if ref["unit_kind"] == kind) for kind in ("page", "slide")))
    for pdf_index, pdf in enumerate(pdf_units):
        number = pdf["physical_number"]
        lower = max((slide for page, slide in anchors if page < number), default=0)
        upper = min((slide for page, slide in anchors if page > number), default=len(slide_units) + 1)
        for slide_index, slide in enumerate(slide_units):
            # Crossing confirmed anchors indicate a manually reordered range. Do not infer inside it.
            if not lower < slide["physical_number"] < upper:
                score = {"score": 0.0, "confident": False, "evidence": {}}
            elif pdf_bodies[pdf_index] and slide_bodies[slide_index]:
                score = _score_pair({"text": pdf_bodies[pdf_index]}, {"text": slide_bodies[slide_index]})
            else:
                score = _score_pair(pdf, slide)
                score["confident"] = False
            scores[pdf_index, slide_index] = score

    # A slide can be genuinely split across consecutive PDF pages; a PDF page
    # can carry several slides.  Both groups require a real bbox per part.
    groups: list[dict] = []
    blocks = pdf_blocks or {}
    for pdf_index, pdf in enumerate(pdf_units):
        candidates = [
            slide_index
            for slide_index in range(len(slide_units))
            if _strong_group_candidate(scores[(pdf_index, slide_index)])
        ]
        if len(candidates) < 2:
            continue
        candidates.sort()
        for start in range(len(candidates)):
            run = []
            for value in candidates[start:]:
                if len(run) >= MAX_GROUP:
                    break
                if run and value != run[-1] + 1:
                    break
                run.append(value)
                if len(run) < 2:
                    continue
                page_blocks = blocks.get(int(pdf.get("physical_number") or 0)) or []
                regions = _regions_for_page(pdf, [slide_units[index] for index in run], page_blocks)
                if regions is None:
                    continue
                evidence = {
                    "kind": "pdf_region_group",
                    "score": round(
                        sum(scores[(pdf_index, index)]["score"] for index in run) / len(run), 4
                    ),
                    "regions": regions,
                    "reason": "每个子页都有可在 PDF 中定位的正文区域。",
                }
                groups.append(
                    {
                        "pdf": [pdf_index],
                        "slides": list(run),
                        "regions": regions,
                        "score": evidence["score"],
                        "evidence": evidence,
                        "kind": "many_to_one",
                    }
                )
    for slide_index, slide in enumerate(slide_units):
        candidates = [
            pdf_index
            for pdf_index in range(len(pdf_units))
            if _strong_group_candidate(scores[(pdf_index, slide_index)])
        ]
        if len(candidates) < 2:
            continue
        candidates.sort()
        for start in range(len(candidates)):
            run = []
            for value in candidates[start:]:
                if len(run) >= MAX_GROUP:
                    break
                if run and value != run[-1] + 1:
                    break
                run.append(value)
                if len(run) < 2:
                    continue
                regions = []
                for pdf_index in run:
                    page_blocks = blocks.get(int(pdf_units[pdf_index].get("physical_number") or 0)) or []
                    region = _region_for_text(page_blocks, _unit_evidence_text(slide))
                    if region is None:
                        regions = []
                        break
                    regions.append(region)
                if len(regions) != len(run):
                    continue
                groups.append(
                    {
                        "pdf": list(run),
                        "slides": [slide_index],
                        "regions": regions,
                        "score": sum(scores[(index, slide_index)]["score"] for index in run) / len(run),
                        "evidence": {
                            "kind": "pdf_split_group",
                            "score": round(
                                sum(scores[(index, slide_index)]["score"] for index in run) / len(run), 4
                            ),
                            "regions": regions,
                            "reason": "同一幻灯片的内容跨连续 PDF 页，并分别有正文区域。",
                        },
                        "kind": "one_to_many",
                    }
                )

    group_by_members = {
        (tuple(group["pdf"]), tuple(group["slides"])): group for group in groups
    }
    # Duplicate/ambiguous one-to-one candidates are excluded from automatic
    # confirmation.  The page and slide stay visible with an explanation.
    ambiguous_pairs: set[tuple[int, int]] = set()
    # A page carrying several strongly matching slides is a handout-style
    # group.  If no verified sub-region exists, choosing the highest-scoring
    # slide would silently hide the others; all candidates stay unresolved.
    for pdf_index in range(len(pdf_units)):
        strong = [
            slide_index
            for slide_index in range(len(slide_units))
            if _strong_group_candidate(scores[(pdf_index, slide_index)])
        ]
        if len(strong) >= 2:
            for slide_index in strong:
                ambiguous_pairs.add((pdf_index, slide_index))
    for slide_index in range(len(slide_units)):
        strong = [
            pdf_index
            for pdf_index in range(len(pdf_units))
            if _strong_group_candidate(scores[(pdf_index, slide_index)])
        ]
        if len(strong) >= 2:
            for pdf_index in strong:
                ambiguous_pairs.add((pdf_index, slide_index))
    for pdf_index in range(len(pdf_units)):
        ranked = sorted(
            (
                scores[(pdf_index, slide_index)]["score"],
                slide_index,
            )
            for slide_index in range(len(slide_units))
            if scores[(pdf_index, slide_index)]["score"] >= 0.30
        )
        if len(ranked) >= 2 and ranked[-1][0] - ranked[-2][0] < AMBIGUITY_GAP:
            for _score, slide_index in ranked[-2:]:
                ambiguous_pairs.add((pdf_index, slide_index))
    for slide_index in range(len(slide_units)):
        ranked = sorted(
            (
                scores[(pdf_index, slide_index)]["score"],
                pdf_index,
            )
            for pdf_index in range(len(pdf_units))
            if scores[(pdf_index, slide_index)]["score"] >= 0.30
        )
        if len(ranked) >= 2 and ranked[-1][0] - ranked[-2][0] < AMBIGUITY_GAP:
            for _score, pdf_index in ranked[-2:]:
                ambiguous_pairs.add((pdf_index, slide_index))

    # Dynamic program: skip either side, match 1:1, or consume a verified group.
    negative = -10**9
    dp = [[negative] * (len(slide_units) + 1) for _ in range(len(pdf_units) + 1)]
    back: dict[tuple[int, int], tuple[int, int, str, Any]] = {}
    dp[0][0] = 0.0
    groups_at: dict[tuple[int, int], list[dict]] = {}
    for group in groups:
        groups_at.setdefault((min(group["pdf"]), min(group["slides"])), []).append(group)
    for pdf_index in range(len(pdf_units) + 1):
        for slide_index in range(len(slide_units) + 1):
            current = dp[pdf_index][slide_index]
            if current == negative:
                continue
            if pdf_index < len(pdf_units) and current > dp[pdf_index + 1][slide_index]:
                dp[pdf_index + 1][slide_index] = current
                back[(pdf_index + 1, slide_index)] = (pdf_index, slide_index, "skip_pdf", None)
            if slide_index < len(slide_units) and current > dp[pdf_index][slide_index + 1]:
                dp[pdf_index][slide_index + 1] = current
                back[(pdf_index, slide_index + 1)] = (pdf_index, slide_index, "skip_slide", None)
            if pdf_index < len(pdf_units) and slide_index < len(slide_units):
                score = scores[(pdf_index, slide_index)]
                if (
                    score["confident"]
                    and (pdf_index, slide_index) not in ambiguous_pairs
                    and current + score["score"] * 10 > dp[pdf_index + 1][slide_index + 1]
                ):
                    dp[pdf_index + 1][slide_index + 1] = current + score["score"] * 10
                    back[(pdf_index + 1, slide_index + 1)] = (
                        pdf_index,
                        slide_index,
                        "match",
                        score,
                    )
            for group in groups_at.get((pdf_index, slide_index), []):
                pdf_run = group["pdf"]
                slide_run = group["slides"]
                if not pdf_run or pdf_run[0] != pdf_index or slide_run[0] != slide_index:
                    continue
                target_pdf = pdf_index + len(pdf_run)
                target_slide = slide_index + len(slide_run)
                if target_pdf > len(pdf_units) or target_slide > len(slide_units):
                    continue
                value = current + group["score"] * 10 + 3.0
                if value > dp[target_pdf][target_slide]:
                    dp[target_pdf][target_slide] = value
                    back[(target_pdf, target_slide)] = (
                        pdf_index,
                        slide_index,
                        "group",
                        group,
                    )

    # Backtrack from the best reachable end state.  Every skipped unit is
    # emitted as unmatched, so no physical page disappears.
    end_pdf, end_slide = len(pdf_units), len(slide_units)
    ops: list[tuple[str, Any, int, int]] = []
    cursor = (end_pdf, end_slide)
    while cursor != (0, 0) and cursor in back:
        previous = back[cursor]
        ops.append((previous[2], previous[3], cursor[0], cursor[1]))
        cursor = (previous[0], previous[1])
    ops.reverse()
    used_pdf: set[int] = set()
    used_slide: set[int] = set()
    logical: list[dict] = []
    for kind, detail, _dest_pdf, _dest_slide in ops:
        if kind == "match":
            start_pdf = _dest_pdf - 1
            start_slide = _dest_slide - 1
            used_pdf.add(start_pdf)
            used_slide.add(start_slide)
            evidence = {
                "kind": "content_overlap",
                "score": detail["evidence"]["score"],
                "title": detail["evidence"].get("title_kind"),
                "containment": detail["evidence"]["containment"],
                "lcs": detail["evidence"]["lcs"],
                "reason": "标题与正文内容存在可核对的重合。",
            }
            logical.append(
                _logical(
                    [
                        _public_source(pdf_units[start_pdf]),
                        _public_source(slide_units[start_slide]),
                    ],
                    relation="one_to_one",
                    status="proposed",
                    evidence=[evidence],
                    reasons=["content_evidence"],
                )
            )
        elif kind == "group":
            group = detail
            for index in group["pdf"]:
                used_pdf.add(index)
            for index in group["slides"]:
                used_slide.add(index)
            sources = []
            for offset, pdf_index in enumerate(group["pdf"]):
                sources.append(
                    _public_source(
                        pdf_units[pdf_index],
                        bbox=group["regions"][offset] if len(group["pdf"]) > 1 else None,
                    )
                )
            for slide_index in group["slides"]:
                sources.append(_public_source(slide_units[slide_index]))
            logical.append(
                _logical(
                    sources,
                    relation=group["kind"],
                    status="proposed",
                    evidence=[group["evidence"]],
                    reasons=["pdf_region_verified", "ordered_regions"],
                )
            )
            logical[-1]["region_links"] = [
                {"order": order,
                 "pdf_unit_id": pdf_units[pi]["unit_id"],
                 "pptx_unit_id": slide_units[si]["unit_id"],
                 "pdf_bbox": group["regions"][order]}
                for order, (pi, si) in enumerate(
                    [(group["pdf"][0], si) for si in group["slides"]]
                    if len(group["pdf"]) == 1 else
                    [(pi, group["slides"][0]) for pi in group["pdf"]]
                )
            ]
    # A monotonic path alone loses genuinely reordered pages. Recover only
    # mutual unique content matches among the remaining physical units.
    remaining = {(pi, si): score for (pi, si), score in scores.items()
                 if pi not in used_pdf and si not in used_slide and score["confident"]
                 and (pi, si) not in ambiguous_pairs}
    for (pi, si), score in sorted(remaining.items()):
        if (sum(p == pi for p, _s in remaining) != 1
                or sum(s == si for _p, s in remaining) != 1):
            continue
        used_pdf.add(pi); used_slide.add(si)
        logical.append(_logical([_public_source(pdf_units[pi]), _public_source(slide_units[si])],
                                relation="one_to_one", status="proposed",
                                evidence=[{"kind": "reordered_content", **score["evidence"]}],
                                reasons=["content_evidence", "reordered_content"]))
    for index, pdf in enumerate(pdf_units):
        if index in used_pdf:
            continue
        status = "ambiguous" if any((index, slide) in ambiguous_pairs for slide in range(len(slide_units))) else "proposed"
        reasons = ["ambiguous_candidates"] if status == "ambiguous" else ["no_content_match"]
        logical.append(
            _logical(
                [_public_source(pdf)],
                relation="unmatched",
                status=status,
                evidence=[],
                reasons=reasons,
            )
        )
    for index, slide in enumerate(slide_units):
        if index in used_slide:
            continue
        status = "ambiguous" if any((pdf, index) in ambiguous_pairs for pdf in range(len(pdf_units))) else "proposed"
        reasons = ["ambiguous_candidates"] if status == "ambiguous" else ["no_content_match"]
        logical.append(
            _logical(
                [_public_source(slide)],
                relation="unmatched",
                status=status,
                evidence=[],
                reasons=reasons,
            )
        )
    for order, unit in enumerate(logical):
        unit["unit_order"] = order
    summary = {
        "total": len(logical),
        "one_to_one": sum(1 for row in logical if row["relation"] == "one_to_one"),
        "one_to_many": sum(1 for row in logical if row["relation"] == "one_to_many"),
        "many_to_one": sum(1 for row in logical if row["relation"] == "many_to_one"),
        "unmatched": sum(1 for row in logical if row["relation"] == "unmatched"),
        "proposed": sum(1 for row in logical if row["status"] == "proposed"),
        "ambiguous": sum(1 for row in logical if row["status"] == "ambiguous"),
        "confirmed": 0,
        "physical_units": len(pdf_units) + len(slide_units),
    }
    return {
        "algorithm_version": contracts.ALGORITHM_VERSION,
        "source_set_digest": source_views.get("source_set_digest"),
        "units": logical,
        "summary": summary,
    }


def build_plan(subject_id: str, document: Mapping[str, Any]) -> dict:
    from deeptutor.subjects import material_reader

    source_views = document_pair_sources.pair_source_views(
        subject_id, document, for_alignment=True
    )
    if not source_views.get("source_set_digest"):
        raise WorkbenchError(
            WorkbenchCode.DOCUMENT_ALIGNMENT_INVALID,
            detail="无法确定完整物理单元或来源身份，不能生成可确认的对齐。",
        )
    pdf_blocks: dict[int, list[dict]] = {}
    for variant in document.get("variants") or []:
        if str(variant.get("format")) != "pdf":
            continue
        try:
            record, _revision, _legacy = material_catalog_record(subject_id, variant)
            path = material_reader.resolve_material_file(subject_id, record)
            pdf_blocks = document_pair_sources.pdf_page_blocks(path)
        except Exception:
            pdf_blocks = {}
    plan = plan_units(document, source_views, pdf_blocks=pdf_blocks)
    if not plan.get("source_set_digest"):
        raise WorkbenchError(
            WorkbenchCode.DOCUMENT_ALIGNMENT_INVALID, detail="来源身份未能冻结，请刷新后重试。"
        )
    plan["physical"] = {
        "pdf_units": len((source_views["sources"].get("pdf") or {}).get("units") or []),
        "pptx_units": len((source_views["sources"].get("pptx") or {}).get("units") or []),
    }
    return plan


def material_catalog_record(subject_id: str, variant: Mapping[str, Any]):
    from deeptutor.subjects import material_catalog

    return material_catalog.find_material(subject_id, str(variant["material_id"]))


def validate_saved_units(
    subject_id: str,
    document: Mapping[str, Any],
    raw_units: Sequence[Mapping[str, Any]],
    *,
    source_set_digest: str,
) -> list[dict]:
    """Rehydrate user edits against the current complete source view.

    The client may choose a mapping and a bbox, but it cannot supply material
    revisions, unit identities or source hashes.  Every physical unit must be
    covered exactly once. Each region explicitly identifies its counterpart.
    User-entered geometry is a manual assertion, including on scanned pages;
    it is never relabelled as machine-verified text or OCR correctness.
    """

    source_views = document_pair_sources.pair_source_views(
        subject_id, document, for_alignment=True
    )
    current = str(source_views.get("source_set_digest") or "")
    if not current or current != str(source_set_digest or ""):
        raise WorkbenchError(
            WorkbenchCode.DOCUMENT_ALIGNMENT_STALE,
            detail="来源已变化，旧对齐不能保存；请刷新后重新生成。",
        )
    by_id: dict[tuple[str, str], dict] = {}
    for fmt, view in (source_views.get("sources") or {}).items():
        for unit in view.get("units") or []:
            by_id[(str(unit["variant_id"]), str(unit["unit_id"]))] = unit
    parsed = contracts.validate_alignment_units(raw_units)
    seen: set[tuple[str, str]] = set()
    out: list[dict] = []
    for row in parsed:
        sources = []
        for source in row["sources"]:
            key = (str(source["variant_id"]), str(source["unit_id"]))
            unit = by_id.get(key)
            if unit is None:
                raise WorkbenchError(
                    WorkbenchCode.DOCUMENT_ALIGNMENT_STALE,
                    detail="对齐引用了不存在或已变化的物理单元，请刷新后重新生成。",
                )
            if key in seen:
                raise WorkbenchError(
                    WorkbenchCode.DOCUMENT_ALIGNMENT_INVALID,
                    detail="同一个物理单元不能重复出现在多个对齐项中。",
                )
            seen.add(key)
            bbox = source.get("bbox")
            sources.append(_public_source(unit, bbox=bbox))
        pages = [s for s in sources if s['unit_kind'] == 'page']
        slides = [s for s in sources if s['unit_kind'] == 'slide']
        cardinality_ok = {
            'one_to_one': len(pages) == len(slides) == 1,
            'many_to_one': len(pages) == 1 and len(slides) >= 2,
            'one_to_many': len(pages) >= 2 and len(slides) == 1,
            'unmatched': len(sources) == 1,
        }[row['relation']]
        if not cardinality_ok:
            raise WorkbenchError(WorkbenchCode.DOCUMENT_ALIGNMENT_INVALID,
                                 detail="对齐必须连接 PDF 与 PPTX；所选页数与 1:1、1:N 或 N:1 关系不符。")
        links = row['region_links']
        if contracts.is_region_relation(row['relation']):
            expected_links = {(p['unit_id'], s['unit_id']) for p in pages for s in slides}
            actual_links = [(link['pdf_unit_id'], link['pptx_unit_id']) for link in links]
            if len(actual_links) != len(expected_links) or set(actual_links) != expected_links:
                raise WorkbenchError(WorkbenchCode.DOCUMENT_ALIGNMENT_INVALID,
                                     detail="每个子区域都必须明确对应 PDF 页和 PPTX 页；请补齐对应关系或重新生成建议。")
            for i, link in enumerate(links):
                for other in links[i+1:]:
                    if (link['pdf_unit_id'] == other['pdf_unit_id']
                            and _overlap_ratio(link['pdf_bbox'], other['pdf_bbox']) > 0.35):
                        raise WorkbenchError(WorkbenchCode.DOCUMENT_ALIGNMENT_INVALID,
                                             detail="同一 PDF 页的子区域重叠过多，请分别定位后再保存。")
            for page in pages:
                boxes = [l['pdf_bbox'] for l in links if l['pdf_unit_id'] == page['unit_id']]
                page['bbox'] = boxes[0] if len(boxes) == 1 else None
        elif links:
            raise WorkbenchError(WorkbenchCode.DOCUMENT_ALIGNMENT_INVALID,
                                 detail="只有 1:N 或 N:1 对齐可以包含子区域对应关系。")
        out.append(
            {
                "logical_unit_id": row["logical_unit_id"],
                "unit_order": row["unit_order"],
                "relation": row["relation"],
                "status": row["status"],
                "sources": sources,
                "region_links": links,
                "evidence": [],
                "reasons": ["user_confirmed" if row["status"] == "confirmed" else "user_mapping"],
            }
        )
    if seen != set(by_id):
        missing = len(set(by_id) - seen)
        raise WorkbenchError(
            WorkbenchCode.DOCUMENT_ALIGNMENT_INVALID,
            detail=f"对齐没有覆盖全部 {missing} 个物理单元；未匹配页也必须明确列出。",
        )
    out.sort(key=lambda row: row["unit_order"])
    return out
