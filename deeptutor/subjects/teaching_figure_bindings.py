"""Project untrusted visual observations onto a question and its original plot/diagram.

Reported panel names and an in-bounds crop are context, never independent verification.
"""

from __future__ import annotations

import re

_FIELDS = (
    "panel",
    "subject_panel",
    "reference_panel",
    "axis",
    "axis_direction",
    "legend",
    "row",
    "column",
    "value",
    "unit",
    "precision",
    "orientation_basis",
    "qualifier",
)
_MISSING = {
    "",
    "unknown",
    "n/a",
    "not visible",
    "unreadable",
    "not applicable",
    "未见",
    "无法判断",
    "不明",
    "未标注",
}
_FACETS = {
    "axis": r"\b(?:axis|axes|abscissa|ordinate)\b|横轴|纵轴|坐标轴|座標軸",
    "legend": r"\b(?:legend|line style|line styles|marker shapes?)\b|图例|圖例|线型|点型|点列|点形",
    "peak": r"\b(?:peak|peaks|maximum|maxima)\b|最高点|峰[值序位顶]|峰值?位置|峰",
    "value": r"\b(?:readings?|numeric|numerical|rate|rates|measurement|measurements|units?)\b|读数|数值|速率|单位",
    "end_ticks": r"\bend\s+ticks?\b|\b(?:first and last|endpoints? of (?:the )?axis)\b|两端刻度|两端的刻度",
    "unit": r"\bunits?\b|单位",
    "bearing": r"\b(?:bearing|geographic direction|cardinal direction)\b|方位|地理方向",
    "compare": r"\b(?:compare|comparison|compared|versus|relative to|difference)\b|比较|对比|相比|相对于|比較",
    "qualifier": r"\b(?:qualifier|qualifiers|conditional|uncertainty|conditionality)\b|限定|是否确定|不确定性",
}


def _text(value):
    if isinstance(value, str) or type(value) in (int, float):
        text = str(value).strip()
        return text if len(text) <= 240 and text.casefold() not in _MISSING else ""
    return ""


def bindings(value):
    raw = value.get("bindings")
    if not isinstance(raw, dict):
        raw = {}
    return {key: text for key in _FIELDS if (text := _text(raw.get(key)))}


def clauses(text):
    """Retain verbatim the visible part of a compound assertion when a causal addendum follows."""
    split = re.search(
        r"[,;；，。]\s*(?=(?:therefore\b|hence\b|which implies\b|this means\b|so it must\b|因此|由此可知|这说明|故可推断))",
        text,
        re.I,
    )
    if split:
        return [text[: split.start()].strip(), text[split.end() :].strip()]
    return [text]


def _mentions(text, label):
    token = re.escape(label.strip())
    pattern = rf"(?<![A-Za-z0-9]){token}(?![A-Za-z0-9])" if label.isascii() else token
    return bool(re.search(pattern, text, re.I))


def _panel_position(text):
    """Only reject mutually exclusive *identifiers*. A title and a position may name the same panel."""
    match = re.fullmatch(r"\s*(?:panel\s+|子图\s*|图\s*)?\(?([a-z]|\d+)\)?\s*", text, re.I)
    if match:
        return "index:" + match[1].casefold()
    choices = [
        ("left", "right"),
        ("upper", "lower"),
        ("top", "bottom"),
        ("upper left", "upper right", "lower left", "lower right"),
        ("左", "右"),
        ("上", "下"),
    ]
    term = text.strip().casefold().removesuffix(" panel").removesuffix("图")
    for i, group in enumerate(choices):
        if term in group:
            return f"{i}:{term}"
    return ""


def _reference(question):
    for expression in (
        r"(?:with|using|use)\s+([^,;?]{1,55}?)\s+as\s+(?:the\s+)?(?:common\s+|same\s+)?referen(?:ce|t)",
        r"relative to (?:the )?([^,;?.]{1,50})[?.,;]?$",
        r"以([^，。？]{1,35}?)为(?:同一|共同)?参照",
    ):
        match = re.search(expression, question, re.I)
        if match:
            return match[1].strip(" '\"“”")
    return ""


def _requested_series(question):
    # Only explicit, case-sensitive series labels. Common words, units and prose
    # are not implicit extra targets.
    labels = re.findall(r"\b(?:[A-Z][a-z]?[A-Z][a-z]{0,2}|[A-Za-z]+\d+)\b", question)
    return set(labels) if len(set(labels)) >= 2 else set()


def native_bindings(item):
    basis = item.get("basis")
    if (
        basis == "native_table_cell"
        and item.get("first_row_label")
        and item.get("first_column_label")
        and item.get("cell_text") is not None
    ):
        return {
            "row": item["first_column_label"],
            "column": item["first_row_label"],
            "value": item["cell_text"],
            "precision": "printed",
        }
    if (
        basis == "native_chart_cache"
        and item.get("category") is not None
        and item.get("value") is not None
    ):
        return {
            "legend": item.get("series") or "",
            "column": str(item["category"]),
            "value": str(item["value"]),
            "precision": "stored",
        }
    if basis == "calibrated_native_markers" and all(
        type(item.get(k)) in (int, float) for k in ("x", "y")
    ):
        return {
            "legend": item.get("legend") or "",
            "axis": "x, y",
            "value": f"x ≈ {item['x']:.3g}, y ≈ {item['y']:.3g}",
            "precision": "estimated",
        }
    return {}


def normalize(value, *, kind, text, reference, support, captions, question=""):
    b = bindings(value)
    category = str(value.get("answer_scope") or "").strip().lower()
    normalized_scope = category if category in {"direct", "partial", "unknown"} else "unknown"
    if category == "unknown":
        return None, "question_not_answered"
    if kind in {"geographic_direction", "explanation"} or re.search(
        r"\b(?:north|south|east|west)(?:ward|wards|ern)?\b|\b(?:because|caused by|therefore|hence|implies|must be)\b|(?:东|南|西|北)(?:侧|方|边|面|部)|因为|引起|导致|据此可知|这说明|因此|故可推断",
        text,
        re.I,
    ):
        if not any(text in c for c in captions):
            return None, "orientation_or_explanation_not_bound"
    if kind == "visible_relation" and re.search(
        r"\b(?:enters?|cross(?:es|ed)|is tangent to|penetrates?)\b|(?:伸入|穿过|穿越|相切|进入)",
        text,
        re.I,
    ):
        # A nearby endpoint cannot establish entry, crossing, or tangency.
        limited = r"\b(?:near|approach(?:es|ing)?|unclear|unresolved|cannot (?:see|determine)|indistinct)\b|接近|靠近|无法判断|边缘不清|末端模糊"
        if re.search(
            limited,
            support + " " + str(value.get("uncertainty") or "") + " " + b.get("qualifier", ""),
            re.I,
        ) and not any(text in c for c in captions):
            return None, "relation_exceeds_evidence"
    if kind in {"visible_relation", "geographic_direction"}:
        if (
            not reference
            or reference.casefold() == str(value.get("subject") or "").strip().casefold()
        ):
            return None, "reference_missing"
        asked_reference = _reference(question)
        if asked_reference and not (
            _mentions(reference, asked_reference) or _mentions(asked_reference, reference)
        ):
            return None, "requested_reference_mismatch"
    panels = (b.get("subject_panel"), b.get("reference_panel"))
    if (
        kind in {"value", "visible_relation", "geographic_direction"}
        and panels[0]
        and panels[1]
        and panels[0].casefold() != panels[1].casefold()
    ):
        if not (
            all(_mentions(support, panel) for panel in panels)
            and (b.get("axis") or b.get("row") or b.get("legend"))
        ):
            return None, "cross_panel_unbound"
    group_box = _panel_position(b.get("panel", ""))
    member_box = _panel_position(b.get("subject_panel", ""))
    if (
        group_box
        and member_box
        and group_box.split(":")[0] == member_box.split(":")[0]
        and group_box != member_box
    ):
        return None, "cross_panel_unbound"
    if kind == "label" and re.fullmatch(r"[~≈+−–-]?\s*\d+(?:[,.]\d+)?\s*%?", text):
        return None, "value_owner_missing"
    precision = b.get("precision", "").casefold()
    if precision not in {"printed", "estimated", "qualitative", "unknown"}:
        precision = "unknown"
    b["precision"] = precision
    if kind == "value":
        if not b.get("value") or not (
            b.get("axis") or b.get("legend") or b.get("row") and b.get("column")
        ):
            return None, "value_owner_missing"
        numbers = re.findall(r"[+−-]?\d+(?:[.,]\d+)?", b["value"])
        if numbers and not all(
            re.search(r"(?<![\d.])" + re.escape(n) + r"(?!\d|\.\d)", text) for n in numbers
        ):
            return None, "value_binding_mismatch"
        if precision not in {"printed", "estimated"}:
            return None, "measurement_basis_missing"
        if precision == "printed" and re.search(
            r"\b(?:interpolat\w*|roughly|approximately|visually estimated|between ticks)\b|插值|估读|估算|介于刻度",
            support,
            re.I,
        ):
            b["precision"] = "estimated"
    if kind == "label" and category == "direct" and not b.get("axis") and not b.get("legend"):
        normalized_scope = "partial"
    if b["precision"] == "estimated" and re.search(
        r"\bexact(?:ly)?\b|精确(?:为|等于)|精確(?:為|等於)", text, re.I
    ):
        return None, "estimated_as_exact"
    warning = ""
    if b["precision"] == "estimated":
        warning = "读数为按刻度估读，精度受图像影响。"
    if kind == "label" and b.get("axis"):
        warning += "轴标签的字符与大小写来自图像照录，采用前请核对原图。"
    if kind == "value" and not b.get("unit"):
        warning += "原图未能核实单位。"
        normalized_scope = "partial"
    if b.get("qualifier") and b["qualifier"] not in text:
        warning = " · ".join(filter(None, [warning, b["qualifier"]]))
    return {"bindings": b, "answer_scope": normalized_scope, "binding_warning": warning}, ""


def question_coverage(question, claims, *, default_question=False, prior_complete=False):
    if not claims:
        return "unanswered"
    if prior_complete and default_question:
        return "answered"
    requested = {facet for facet, pattern in _FACETS.items() if re.search(pattern, question, re.I)}
    if default_question:
        requested = set()  # Units and uncertainties are conditional on the content of the figure.
    supplied = set()
    bearings = set()
    specific = False
    for claim in claims:
        evidence = claim["evidence"][0]
        detail = evidence.get("tool_observation") or {}
        b = detail.get("bindings") or {}
        kind = detail.get("kind")
        basis = evidence["basis"]
        if basis == "calibrated_native_markers":
            specific = True
            supplied.update({"axis", "peak", "value", "legend"})
        if basis in {
            "native_chart_cache",
            "native_connector_endpoints",
            "calibrated_pixel_estimate",
            "native_cdx",
        }:
            specific = True
            if basis == "native_chart_cache":
                if detail.get("series") or detail.get("series_name"):
                    supplied.add("legend")
                if detail.get("category") is not None and detail.get("value") is not None:
                    supplied.add("value")
            if basis == "calibrated_pixel_estimate":
                supplied.add("value")
        if (
            kind == "value"
            and b.get("axis")
            and b.get("precision") == "printed"
            and re.search(
                r"end ticks?|both ends|left.*right|bottom.*top|两端|左端.*右端|下端.*上端",
                claim["text"],
                re.I,
            )
            and len(re.findall(r"[−–-]?\d+(?:\.\d+)?", b.get("value", ""))) >= 2
        ):
            supplied.add("end_ticks")
        if detail.get("answer_scope") != "direct":
            continue
        specific = specific or kind in {"value", "visible_relation", "geographic_direction"}
        if b.get("axis"):
            supplied.add("axis")
        if b.get("legend"):
            supplied.add("legend")
        if b.get("unit") and not re.search(
            r"no units?|not (?:labeled|shown|stated)|未(?:标|见)|不能核实", b["unit"], re.I
        ):
            supplied.add("unit")
        if kind == "value" and b.get("value"):
            supplied.add("value")
            if re.search(_FACETS["peak"], claim["text"], re.I):
                supplied.add("peak")
        if kind == "visible_relation" and detail.get("reference"):
            supplied.add("compare")
            if re.search(_FACETS["peak"], claim["text"], re.I):
                supplied.add("peak")
        if kind == "geographic_direction" and detail.get("reference"):
            supplied.update({"bearing", "compare"})
            bearings.add((detail.get("object_id", "").casefold(), detail["reference"].casefold()))
        if b.get("qualifier"):
            supplied.add("qualifier")
    if "bearing" in requested and re.search(r"\b(?:two|both)\b|两个|两处|二者", question, re.I):
        objects = {pair[0] for pair in bearings}
        references = {pair[1] for pair in bearings}
        if len(objects) < 2 or len(references) != 1:
            return "partial"
    if "peak" in requested:
        series = _requested_series(question)
        peak_evidence = " ".join(
            claim["text"] for claim in claims if re.search(_FACETS["peak"], claim["text"], re.I)
        )
        if series and not all(_mentions(peak_evidence, label) for label in series):
            return "partial"
    if requested:
        return "answered" if requested.issubset(supplied) else "partial"
    # An open question has no finite checklist to mark complete unless the stored
    # general-purpose result has already passed its own coverage check.
    return "answered" if specific and default_question else "partial"
