"""Local, source-quoting fallback for completed natural-language figure readings.

Free prose is not a substitute for typed scale/legend/geographic evidence. Recognize
only attributable qualitative observations; keep other passages available for a human.
"""

from __future__ import annotations

import re

from deeptutor.subjects.courseware_focus_quotes import digest, quote


def is_prose(raw, decoder_issue):
    if decoder_issue != "figure_receipt_not_object" or not isinstance(raw, str):
        return False
    text = raw.strip()
    # Fail closed for damaged structured replies, mixtures, fences and unfinished text.
    return bool(
        8 <= len(raw) <= 16000
        and not re.search(
            r'[{}\[\]\x00-\x08\x0b\x0c\x0e-\x1f]|~~~|\x60\x60\x60|"(?:[^"\\]|\\.)*"\s*:', text
        )
        and not text.startswith(('"', "'", "<", "null", "true", "false"))
        and text[-1] in "。.!?！？"
        and not text.endswith(("...", "……"))
        and re.search(r"[A-Za-z\u3400-\u9fff]", text)
    )


# A source quote here refers to a stroke or shape. It does not classify the object
# as a chemical bond, a particular landform, a physiological structure, etc.
_ZNOUN = r"(?:主要线状地物|线状地物|线状结构|线条|线段|线带|曲线|折线|虚线|实线|点划线|深色带|浅色带|色带|轨迹|线)"
_ZPOS = r"(?:图(?:中|的)?|画面|面板)?(?:的)?(?:左|右|上|下|中|偏|近|侧|方|部|角){1,8}(?:区域|位置)?"
_ZMOD = r"(?:(?:可见|主要|深色|浅色|[深浅]?[红橙黄绿青蓝紫粉棕褐黑白灰]色?|实线|虚线)的?){0,4}"
_ZSUBJECT = rf"(?:(?:图中|画面中)(?:可辨认的|可见的)?)?(?:一条)?{_ZMOD}{_ZNOUN}"
_ZTRACE = re.compile(
    rf"(?P<subject>{_ZSUBJECT}|它|该线)"
    rf"(?P<path>(?:大致|大约|约)?(?:从|自){_ZPOS}(?:[（(](?:近|靠近)?(?:陆|水|左|右)侧[）)])?"
    rf"(?:开始|起)?[，, ]*(?:转)?向(?:左|右|上|下){{1,2}}(?:方|侧)?(?:弯曲|弯折)?"
    r"(?:延伸|弯伸|伸展))"
)
_ENNOUN = r"(?:linear feature|line|stroke|band|curve|trace)"
_ENPOS = r"(?:the )?(?:(?:upper|lower|central)[ -])?(?:left|right|top|bottom|centre|center)(?:[ -](?:hand|side|corner|part))?"
_ENMOD = (
    r"(?:main|visible|dark|pale|light|solid|dashed|dotted|red|orange|yellow|green|blue|purple|"
    r"pink|brown|black|white|gr[ae]y|cyan|magenta)"
)
_ENSUBJECT = rf"(?:the |a |an )?(?:{_ENMOD}[ -]){{0,4}}{_ENNOUN}"
_ENTRACE = re.compile(
    rf"(?P<subject>{_ENSUBJECT}|it)"
    rf"(?P<path> (?:roughly |approximately )?(?:extends|curves|runs|bends) from {_ENPOS} "
    rf"(?:to|toward|towards) {_ENPOS})",
    re.I,
)
_QUAL = re.compile(
    r"(?:未能|无法|不能)(?:清晰地|清楚地)?(?:继续)?追踪到(?:更远的(?:陆侧|水侧)|确切的?末端)"
    r"|(?:the )?(?:exact )?(?:endpoint|end point) (?:is (?:unclear|indistinct)|cannot be (?:seen|traced))"
    r"|(?:cannot|can(?:no|')t) be traced (?:any )?further",
    re.I,
)
_UNCERTAIN = re.compile(
    r"或许|也许|可能|假设|不一定|看似|若|并非|不是|(?:^|[，,])\s*(?:或(?:者|是)?|也可能|也许)"
    r"|\b(?:perhaps|or|could|maybe|might|may|apparently|seem\w*|if|rather than|uncertain|not)\b",
    re.I,
)
_SUBJECT_INTRO = re.compile(
    rf"(?:图中|画面中)(?:可辨认的|可见的)?(?P<zh>{_ZNOUN})(?:是|为)一条"
    rf"|(?:the|a) (?:visible |main )?(?P<en>{_ENNOUN}) (?:is|appears as) (?:a |one )",
    re.I,
)


def _sentences(raw):
    # Do not split decimal values or abbreviations in the middle of a clause; provenance
    # remains codepoint-indexed even when a preceding character is outside the BMP.
    pattern = r"(?:[。！？!?]+|(?<!\d)\.(?=\s|$)|\.(?!\d)(?=\s|$)|\n+|$)"
    start = 0
    for boundary in re.finditer(pattern, raw):
        end = boundary.end()
        pos = start
        while pos < end and raw[pos].isspace():
            pos += 1
        if pos < end:
            yield pos, end
        start = end


def _source_subject(raw, previous):
    if not previous:
        return None
    a, b = previous
    sentence = raw[a:b]
    match = _SUBJECT_INTRO.match(sentence)
    # A category alternative for ONE shape does not resolve competing geometric objects.
    if not match or re.search(
        r"另一|多条|两条|另有|以及|分别|第二条|和另一|\band\b|\banother\b|\bseveral\b",
        sentence,
        re.I,
    ):
        return None
    if re.search(r"未必|可能|无法确认|不确定|\b(?:perhaps|maybe|not|might)\b", sentence, re.I):
        return None
    i, j = match.span("zh" if match["zh"] else "en")
    return a + i, a + j


def _trace(raw, span, previous, question):
    a, b = span
    sentence = raw[a:b]
    match = _ZTRACE.match(sentence) or _ENTRACE.match(sentence)
    if not match:
        return None
    tail = sentence[match.end() :].lstrip(" ")
    if tail and (tail[0] not in "。.!?！？,，;；\n" or _UNCERTAIN.match(tail.lstrip(" ，,;；"))):
        return None
    # If the same sentence retracts or offers a different reading of the path, hand
    # it to the user in full. A clearly separate statement about branch counts does
    # not cancel the path observation.
    if re.search(
        r"(?:可能|或者|未必|不确定|并非|而非|也许).{0,18}(?:方向|延伸|向[左右上下])|"
        r"\b(?:or|maybe|perhaps|not|unclear whether)\b.{0,22}\b(?:toward|right|left|runs|direction)\b",
        tail,
        re.I,
    ):
        return None
    subject = match["subject"]
    intervals = [(a, a + match.end())]
    if subject.lower() in {"它", "该线", "it"}:
        noun = _source_subject(raw, previous)
        if not noun:
            return None
        intervals = [noun, (a + match.start("path"), a + match.end())]
        text = raw[slice(*noun)] + match["path"]
    else:
        text = match.group()
    qualifiers = []
    for limit in _QUAL.finditer(tail):
        if (
            tail[limit.end() :]
            .lstrip(" ,，")
            .lower()
            .startswith(("unless", "if ", "除非", "但可", "是错误"))
        ):
            return None
        qualifiers.append(limit.group())
        intervals.append((a + match.end() + limit.start(), a + match.end() + limit.end()))
    # Keep the adjacent sentences as inspection context, not as accepted assertions.
    source = quote(
        raw,
        intervals,
        raw[previous[0] if previous and subject.lower() in {"它", "该线", "it"} else a : b],
    )
    return dict(
        claim_id=digest(repr((source["receipt_sha256"], question, intervals))),
        question_id=question,
        origin="receipt_prose",
        text=text.strip(),
        uncertainty=qualifiers,
        source_quote=source,
        evidence=[],
        evidence_scope="crop",
        review_bbox=[0, 0, 1, 1],
        location_status="review",
        adoption_mode="review_source",
    )


_DATE = r"(?:[12]\d{3}(?:[-/.]\d{1,2}[-/.]\d{1,2}|年(?:\d{1,2}月(?:\d{1,2}日)?)?)?)"
_CAPTION = re.compile(
    rf"(?:the )?(?P<side>left|right) (?:panel|figure|image)(?: is)? (?:dated|labeled|labelled) (?P<en>{_DATE})"
    rf"|(?P<zhside>左|右)(?:图|幅图像|侧子图)(?:标注(?:为)?|日期为|显示的日期是)(?P<zh>{_DATE})",
    re.I,
)


def _caption(raw, span, question, context):
    """Bind a quoted caption to a physical panel only when native source text agrees."""
    from deeptutor.subjects import courseware_focus_evidence as evidence

    panels = question.get("source_panels", [])
    if not context or not context.clip or len(panels) != 2 or panels[0][2] > panels[1][0]:
        return None
    a, b = span
    sentence = raw[a:b].rstrip("。.!?！？\n ")
    m = _CAPTION.fullmatch(sentence)
    if not m:
        return None
    label = m["en"] or m["zh"]
    side = 0 if (m["side"] or m["zhside"]).lower() in {"left", "左"} else 1
    areas = [context.box(area) for area in evidence._caption_areas(panels)]
    matches = [rect for name, rect in context.words if name == evidence._norm(label)]
    if (
        len(matches) != 1
        or not areas[side].contains(matches[0])
        or areas[1 - side].intersects(matches[0])
    ):
        return None
    rect = matches[0]
    clip = context.clip
    box = [
        (rect.x0 - clip.x0) / clip.width,
        (rect.y0 - clip.y0) / clip.height,
        (rect.x1 - clip.x0) / clip.width,
        (rect.y1 - clip.y0) / clip.height,
    ]
    return dict(
        claim_id=digest(repr((digest(raw), "panel_dates", a, b))),
        question_id="panel_dates",
        origin="receipt_prose",
        text=sentence,
        uncertainty=[],
        source_quote=quote(raw, [(a, a + len(sentence))], raw[a:b]),
        evidence=[
            dict(role="before" if not side else "after", label=label, bbox=box, verified=True)
        ],
        evidence_scope="panel",
        review_bbox=panels[side],
        location_status="review",
        adoption_mode="review_source",
    )


def assess(raw, frozen, *, version, scope_version, context=None):
    spans = list(_sentences(raw))
    question_ids = {q["id"] for q in frozen}
    claims = []
    for i, span in enumerate(spans):
        # A following sentence can retract the reading. Never detach the offered
        # path from a correction, hypothetical or contradictory interpretation.
        follow = raw[slice(*spans[i + 1])].strip() if i + 1 < len(spans) else ""
        if raw[slice(*span)].rstrip().endswith(("?", "？")):
            continue
        if re.match(
            r"(?:但是|然而|实际|更正|但此|但也|并非如此|上述.{0,9}(?:不确定|错误)|若|除非|"
            r"however|but\b|actually|instead|alternatively|correction|this (?:is|could be) (?:incorrect|wrong|uncertain)|unless\b)",
            follow,
            re.I,
        ):
            continue
        previous = raw[slice(*spans[i - 1])].strip() if i else ""
        if re.search(
            r"(?:仅为假设|以下.{0,12}(?:假设|猜测)|(?:hypothetical|unverified) (?:description|reading) follows)",
            previous,
            re.I,
        ):
            continue
        if re.search(
            r"(?:上述|该|这个|其)?方向.{0,8}(?:无法|不能|不明|难以|不确定)|(?:无法|不能|难以).{0,8}(?:判定|辨别|确认).{0,5}方向|"
            r"(?:that |this |its |the )?direction (?:is (?:not |un)(?:certain|clear|supported)|is unknown|cannot|can.t|could not)"
            r"|(?:this|that) (?:is|was) (?:only |just )?(?:a guess|a hypothesis)"
            r"|(?:这个|以上|这)(?:只是|仅为)(?:猜测|假设)",
            follow,
            re.I,
        ):
            continue
        date_q = next((q for q in frozen if q["id"] == "panel_dates"), None)
        if date_q:
            cap = _caption(raw, span, date_q, context)
            if cap:
                claims.append(cap)
        question = "trace_path" if "trace_path" in question_ids else "visible_change"
        if question in question_ids:
            claim = _trace(raw, span, spans[i - 1] if i else None, question)
            if claim:
                # An endpoint caveat in the following sentence still qualifies this
                # trace. Bind it to the original offsets without copying other prose.
                limit = re.fullmatch(
                    r"(?:(?:its|the|该|其) )?(?:exact )?(?:end ?point) (?:is (?:unclear|indistinct)|cannot be (?:seen|traced))"
                    r"|(?:它的|其|该线的)?(?:精确|具体)?(?:终点|末端)(?:仍|尚)?(?:不明|不清楚|无法辨清)",
                    follow.rstrip(".。!！"),
                    re.I,
                )
                if limit:
                    start = spans[i + 1][0]
                    end = start + len(limit.group())
                    claim["source_quote"]["spans"].append(
                        {"start": start, "end": end, "text": raw[start:end]}
                    )
                    claim["source_quote"]["context"] += raw[span[1] : spans[i + 1][1]]
                    claim["uncertainty"].append(raw[start:end])
                claims.append(claim)
    excerpts = []
    for group in re.finditer(r"[^\r\n]+", raw):
        first, last = group.span()
        if raw[first:last].strip() and last - first <= 4000:
            contexts = [(first, last)]
        else:
            contexts = [(a, b) for a, b in spans if first <= a < b <= last and b - a <= 4000]
        for a, b in contexts:
            src = quote(raw, [(a, b)], raw[a:b])
            excerpts.append(
                dict(
                    excerpt_id=digest(repr((src["receipt_sha256"], a, b))),
                    source_quote=src,
                    question_id=frozen[0]["id"] if len(frozen) == 1 else "",
                )
            )
    return dict(
        version=version,
        scope_version=scope_version,
        coordinate_space="crop",
        claims=claims,
        excerptable=excerpts,
        questions=[
            dict(
                q,
                status="partial"
                if any(c["question_id"] == q["id"] for c in claims)
                else "unanswered",
                detail="prose_requires_source_review",
            )
            for q in frozen
        ],
    )


# These relations are offered verbatim. In particular, "near" says nothing
# about crossing a boundary, and a visually described stroke has no anatomical,
# chemical or hydrological identity merely because of its colour.
_EN_BOUNDARY = (
    rf"(?:the |a |an )?(?:(?:visible|blurred|indistinct|{_ENMOD})[ -]){{0,3}}"
    rf"(?:{_ENPOS} )?(?:land edge|shoreline|coastline|edge|outline|(?:panel )?boundary|"
    r"border|contour|line|band|region|panel)"
)
_ENDPOINT = re.compile(
    rf"(?:(?:(?:ending|ends|terminates|stops) (?:near|close to|at|inside|within)|"
    rf"(?:its |the )?(?:visible )?(?:end|endpoint) (?:is|lies) (?:near|close to|at|inside)|"
    rf"approaches|touches|crosses) {_EN_BOUNDARY})",
    re.I,
)
_ZBOUNDARY = (
    r"(?:模糊的?|可见的?)?(?:左|右|上|下){0,2}(?:侧|方|部|角)?(?:的)?"
    rf"{_ZMOD}(?:岸缘|岸线|陆地边缘|陆缘|边缘|边界|轮廓|线条|线段|色带|区域)"
)
_ZENDPOINT = re.compile(
    rf"(?:其|可见的?)?(?:末端|端点|终点)(?:(?:接近|靠近|接触|穿过|伸入){_ZBOUNDARY}"
    rf"|(?:位于|在){_ZBOUNDARY}(?:附近|内|上))"
)
# Qualify the selected observation with an actual, bounded readability statement.
# Other answer-level remarks can negate (or speculate about) the entire reading.
_LIMIT_EN = re.compile(
    r"(?:(?:the )?(?:image|crop|figure) is (?:heavily |partly |slightly )?"
    r"(?:blurred|blurry|indistinct)[.;,:] ?)?"
    r"(?:(?:the feature's |the |its )?(?:exact |precise )?end ?points?"
    r"(?: and whether it continues (?:beyond|outside) the (?:visible )?(?:image|crop))? "
    r"(?:is|are) (?:not (?:clear|legible|visible)|unclear|indistinct|illegible)"
    r"|(?:the )?(?:exact |precise )?end ?points? cannot be (?:seen|traced|determined)"
    r"|(?:it|the feature) cannot be traced (?:any )?further)[.!]?",
    re.I,
)
_LIMIT_ZH = re.compile(
    r"(?:图像(?:较|非常)?模糊[，；。])?(?:(?:其|该线的)?(?:精确|准确|具体)?"
    r"(?:终点|端点|末端)(?:位置)?(?:以及?是否延伸至图外)?(?:仍|尚)?"
    r"(?:不清楚|不清|不明|无法辨清|无法确定|难以分辨)"
    r"|(?:无法|未能)(?:清晰地?|清楚地?)?(?:继续)?追踪到更远的(?:陆侧|水侧))[。！]?"
)
# A separately worded end clause can be retained for excerpt while the
# independent path survives. Keep a bounded complement here too: an arbitrary
# tail can contain a retraction, a competing heading or another object's path.
_OTHER_ENDPOINT = re.compile(
    r"(?:ending|ends|stops) (?:near|at|by) (?:a |an |the )?"
    r"(?!(?:left|right|upper|lower|other|opposite|alternative|wrong)\b)"
    r"(?:[A-Za-z][\w-]{0,28})(?: [A-Za-z][\w-]{0,28}){0,2}"
    r"|(?:其|可见的?)?(?:末端|端点|终点)(?:仍|尚)?(?:模糊|不清楚|不清|无法确定|难以辨认)"
    r"|(?:its |the )?(?:exact )?end ?point is (?:unclear|indistinct|unreadable)",
    re.I,
)


def structured_trace_parts(q, entries, context, answer_uncertainty=None):
    """Return independently reviewable source substrings from one structured path."""
    roles = {e["role"]: e for e in entries}
    if set(roles) != {"feature", "course"}:
        return [(None, True, "missing_bound_evidence")]
    subject, course = roles["feature"]["label"], roles["course"]["label"]
    english = re.fullmatch(_ENSUBJECT, subject, re.I)
    if not english and not re.fullmatch(_ZSUBJECT, subject):
        return [(None, True, "trace_feature_needs_review")]
    combined = subject + (" " if english else "") + course
    match = (_ENTRACE if english else _ZTRACE).match(combined)
    if not match:
        return [(None, True, "trace_course_needs_review")]
    path = match["path"].lstrip()
    remaining = course[len(path) :].strip()
    if course.endswith(("...", "……")):
        return [(None, True, "trace_course_needs_review")]
    parts = [path]
    manual_tail = False
    if remaining.rstrip(".。"):
        delimiter = re.match(r"^[,;，；]\s*", remaining)
        if not delimiter:
            return [(None, True, "trace_course_needs_review")]
        end = remaining[delimiter.end() :].rstrip(".。").strip()
        if (_ENDPOINT if english else _ZENDPOINT).fullmatch(end):
            parts.append(end)
        elif _OTHER_ENDPOINT.fullmatch(end) and not _UNCERTAIN.search(end):
            manual_tail = True
        else:
            return [(None, True, "trace_course_needs_review")]

    limitation = answer_uncertainty.strip() if isinstance(answer_uncertainty, str) else None
    bound_limit = limitation and (
        _LIMIT_EN.fullmatch(limitation)
        or _LIMIT_ZH.fullmatch(limitation)
        or position_caveat(limitation)
    )
    results = []
    for part in parts:
        field = {**roles["course"], "label": part}
        evidence = [roles["feature"], field]
        claim = dict(
            claim_id=digest(repr((q["id"], subject, part, evidence))),
            question_id=q["id"],
            text=subject + (" " if english else "") + part,
            evidence=evidence,
            evidence_scope="crop",
            review_bbox=[0, 0, 1, 1],
            location_status="review",
            adoption_mode="review_source",
        )
        if bound_limit:
            claim["uncertainty"] = [limitation]
        elif answer_uncertainty:
            claim["adoption_mode"] = "blocked"
            claim["uncertainty"] = ["原回执带有尚未核实的限定，请对照原句与原图。"]
        results.append((claim, True, "prose_requires_source_review"))
    if manual_tail:
        results.append((None, True, "trace_endpoint_needs_review"))
    return results


def structured_trace(q, entries, context):
    """Single-observation compatibility for the existing assessor."""
    return structured_trace_parts(q, entries, context)[0]


def position_caveat(value):
    """A narrow location disclaimer can follow a reading without ratifying its content."""
    if not isinstance(value, str) or len(value) > 96:
        return None
    short = value.strip()
    if re.fullmatch(
        r"(?:the )?(?:exact |precise )?(?:bbox|bounding box|position|location) (?:is |may be )?"
        r"(?:approximate|uncertain|imprecise|unclear|not exact)[.!]?"
        r"|(?:框选位置|位置框|位置|边界框|定位)(?:仅为|只是|可能|尚)?(?:估计|近似|不准|不精确|不够准确|不太准确|不清楚)[。！]?"
        r"|(?:精确|准确)(?:框选)?位置(?:待核对|不明|不确定|无法确定)[。！]?",
        short,
        re.I,
    ):
        return short
    return None
