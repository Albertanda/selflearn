"""Deterministic coverage checks; neither OCR accuracy nor model self-rating."""
from __future__ import annotations

import copy
import re
import unicodedata
from typing import Any, Mapping, Sequence

from deeptutor.subjects import document_quality_contracts as contracts

POLICY_VERSION = contracts.POLICY_VERSION
_SHORTFALL_RATIO = 0.5
_SHORTFALL_MIN = 40


def _normal_map(text: str, kind: str) -> tuple[str, list[tuple[int, int]]]:
    """Comparison text plus offsets into the unchanged Unicode-codepoint text."""
    pieces, offsets = [], []
    for match in re.finditer(r"\r\n|[^\r][\u0300-\u036f]*|\r", text):
        value = unicodedata.normalize("NFC", match.group().replace("\r\n", "\n").replace("\r", "\n"))
        for char in value:
            if kind not in {"code", "table"} and char.isspace():
                if pieces and pieces[-1] == " ":
                    offsets[-1] = (offsets[-1][0], match.end())
                    continue
                char = " "
            pieces.append(char)
            offsets.append((match.start(), match.end()))
    return "".join(pieces), offsets


def _span(text: str, expected: str, kind: str, used: list[tuple[int, int]], *, prose_style=False) -> dict | None:
    if prose_style and kind in {"body", "text", "title", "caption", "header", "footer"}:
        from deeptutor.subjects.courseware_comparison import style_mask
        text, expected = style_mask(text), style_mask(expected)
        # Match the words of a prose sentence independently of its terminal
        # period/semicolon. Keep decimals, code, tables and math untouched.
        if len(expected.split()) >= 6 and not re.search(r"[$=^_<>±]", expected):
            expected = expected.rstrip().rstrip(";.。；")
    haystack, offsets = _normal_map(text, kind)
    needle = _normal_map(expected, kind)[0].strip("\n" if kind in {"code", "table"} else " ")
    if not needle:
        return None
    start = 0
    while (index := haystack.find(needle, start)) >= 0:
        first, last = offsets[index][0], offsets[index + len(needle) - 1][1]
        if not any(first < end and begin < last for begin, end in used):
            used.append((first, last))
            return {"start": first, "end": last, "unit": "codepoint"}
        start = index + 1
    return None


def _unit_entries(inventory: Mapping[str, Any]) -> dict[str, Mapping[str, Any]]:
    units = inventory.get("units")
    if isinstance(units, Sequence) and not isinstance(units, (str, bytes)):
        return {str(row["source_ref"]["unit_id"]): row for row in units if isinstance(row, Mapping)}
    ref = inventory.get("source_ref")
    return {str(ref["unit_id"]): inventory} if isinstance(ref, Mapping) and ref.get("unit_id") else {}


def _unreliable(text: str) -> bool:
    return bool(re.search(r"[\ufffd\ue000-\uf8ff]|\[UNREADABLE\]", text))


def _same_source(a: Mapping, b: Mapping) -> bool:
    return all(a.get(key) == b.get(key) for key in (
        "material_id", "source_sha256", "material_revision", "unit_kind", "unit_id", "physical_number"))


def assess(*, candidate_id: str, text: str, inventory: Mapping[str, Any],
           source_refs: Sequence[Mapping[str, Any]] | None = None, assessed_by: str = "rule",
           fidelity_state: str = "unchecked", confirmation_state: str = "unconfirmed",
           prose_style: bool = False) -> dict:
    refs = [contracts.source_ref(row) for row in source_refs or []]
    units = _unit_entries(inventory)
    issues, reviewed, matches, used = [], [], [], []
    scopes = []
    missing = unknown = 0

    def problem(code, message, region_id=None, evidence=(), certainty="uncertain"):
        issues.append(contracts.issue({"code": code, "region_id": region_id,
            "observed_difference": message, "evidence_refs": list(evidence),
            "certainty": certainty, "requires_review": True}))

    if not refs:
        unknown += 1
        problem("unknown_inventory", "候选未绑定可核对的物理来源。")
    for ref in refs:
        unit = units.get(ref["unit_id"])
        if unit is None or not _same_source(ref, unit["source_ref"]):
            unknown += 1
            problem("source_identity_mismatch" if unit else "unknown_inventory",
                    "来源单元或版本没有对应的内容清单。", evidence=[ref["unit_id"]])
            continue
        scopes.append(unit.get("scope_state", "unknown"))
        texts = unit.get("region_texts") or {}
        crop = ref.get("bbox")
        for region in unit.get("regions") or []:
            if region.get("required") is False:
                continue
            rid = str(region.get("region_id") or "")
            box = region.get("bbox")
            if crop and box:
                if box[2] <= crop[0] or crop[2] <= box[0] or box[3] <= crop[1] or crop[3] <= box[1]:
                    continue
                if not (crop[0] <= box[0] and crop[1] <= box[1] and box[2] <= crop[2] and box[3] <= crop[3]):
                    unknown += 1
                    problem("partial_region", "裁切只包含该区域的一部分，需要定位或扩大范围。", rid, [ref["unit_id"], rid])
                    continue
            expected, kind = str(texts.get(rid) or ""), str(region.get("kind") or "unknown")
            match = None
            if region.get("required") is None or (crop and not box):
                unknown += 1
                problem("unlocated_region", "区域范围或是否属于正文尚未确认。", rid, [ref["unit_id"], rid])
            elif _unreliable(expected):
                unknown += 1
                problem("source_text_unreliable", "原生文本层含乱码，不能把它当作正确原文证明候选缺漏。", rid, [rid])
            elif expected:
                match = _span(text, expected, kind, used, prose_style=prose_style)
                if match:
                    reviewed.append(rid)
                else:
                    missing += 1
                    problem("missing_required_region", f"候选未映射已知必需区域（{kind}），请对照原件核对。", rid,
                            [ref["unit_id"], rid], "observed")
            else:
                unknown += 1
                problem("source_visual_unreviewed" if kind in {"figure", "formula"} else "unlocated_region",
                        "该区域尚无可靠文本映射，需要原图核对。", rid, [ref["unit_id"], rid])
            matches.append(contracts.region_match({"region_id": rid, "candidate_span": match,
                "match_kind": "direct" if match else "unmapped", "mapping_evidence": [ref["unit_id"], rid]}))
    if not scopes or any(scope != "complete" for scope in scopes):
        unknown += 1
        problem("unknown_inventory", "清单范围不完整，不能宣称整个核对范围已覆盖。")
    if _unreliable(text):
        unknown += 1
        problem("unreadable_text", "候选仍含无法识别的字符。")
    coverage = "definite_gap" if missing else "unknown" if unknown else "covered"
    return contracts.assessment({
        "policy_version": POLICY_VERSION, "candidate_id": candidate_id,
        "inventory_digest": str(inventory.get("inventory_digest") or contracts.digest("candidate-inventory", inventory)),
        "candidate_digest": contracts.digest("candidate-text", text),
        "coverage_state": coverage, "fidelity_state": fidelity_state,
        "confirmation_state": confirmation_state, "reviewed_scope": reviewed,
        "region_matches": matches, "issues": issues, "stale": False, "assessed_by": assessed_by,
    })


def apply_shortfall(candidates: Sequence[Mapping[str, Any]]) -> list[dict]:
    """Shared product/replay signal; unknown inventories do not suppress shortfall."""
    rows = copy.deepcopy(list(candidates))
    lengths = [len(str(row.get("text") or "").strip()) for row in rows]
    largest = max(lengths, default=0)
    for row, size in zip(rows, lengths):
        assessment = row.get("quality_assessment")
        if not isinstance(assessment, Mapping) or largest < _SHORTFALL_MIN or size / largest >= _SHORTFALL_RATIO:
            continue
        if assessment.get("coverage_state") == "definite_gap":
            continue
        issue = contracts.issue({"code": "cross_source_shortfall", "certainty": "uncertain",
            "observed_difference": f"同一对齐范围的候选长度为{size}，另一候选为{largest}；需核对是否遗漏，长文本不因此被判正确。",
            "evidence_refs": [str(row.get("candidate_id") or "")], "requires_review": True})
        row["quality_assessment"] = contracts.assessment({
            **{k: v for k, v in assessment.items() if k != "assessment_id"},
            "coverage_state": "suspected_gap", "issues": [*(assessment.get("issues") or []), issue],
        })
    return rows


def assess_pair(*, left_id: str, left_text: str, right_id: str, right_text: str,
                inventory: Mapping[str, Any], source_refs: Sequence[Mapping[str, Any]] | None = None) -> tuple[dict, dict]:
    rows = apply_shortfall([{"candidate_id": cid, "text": text, "quality_assessment":
        assess(candidate_id=cid, text=text, inventory=inventory, source_refs=source_refs)}
        for cid, text in ((left_id, left_text), (right_id, right_text))])
    return rows[0]["quality_assessment"], rows[1]["quality_assessment"]


def page_risks(inventory: Mapping[str, Any], *, page_text: Mapping[int, str] | None = None) -> list[dict]:
    risks = []
    for uid, unit in _unit_entries(inventory).items():
        ref = unit["source_ref"]
        result = assess(candidate_id="single:" + uid, text=(page_text or {}).get(ref["physical_number"], ""),
                        inventory=unit, source_refs=[ref])
        if not contracts.is_clear(result):
            risks.append({"unit_id": uid, "page": ref["physical_number"] if ref["unit_kind"] == "page" else None,
                "slide": ref["physical_number"] if ref["unit_kind"] == "slide" else None,
                "coverage_state": result["coverage_state"], "issues": result["issues"], "assessment": result})
    return risks
