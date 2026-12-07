"""Source-bound, independently authorized figure rereadings for unresolved teaching content."""

import asyncio
import hashlib
import re

import pymupdf

from deeptutor.subjects import courseware_drafts as drafts
from deeptutor.subjects import courseware_figure_recovery, document_visual, json_store, store
from deeptutor.subjects import courseware_figures as figures
from deeptutor.subjects import courseware_focus_evidence as evidence
from deeptutor.subjects import courseware_focus_prose as prose
from deeptutor.subjects import courseware_focus_protocol as protocol
from deeptutor.subjects import courseware_preparation as prep
from deeptutor.subjects.workbench_errors import WorkbenchCode, WorkbenchError

ASSESSMENT_REVISION = "focused-local-receipt-v5"

QUESTIONS = {
    "feature_trace": (
        "Trace the visible course of one linear feature within this panel and its relation to the surrounding outline. Keep uncertain endpoints unresolved.",
        "在同一图区追踪可见线状地物及其周围轮廓；注明辨不清的位置。",
    ),
    "cell_grid": (
        "Which labeled row, interval and legend entry belong together? Read both endpoints from the visible scale.",
        "时间轴或色块图缺少对应关系。核对行名、图例和区间两端。",
    ),
    "series_order": (
        "Trace each visible labeled curve separately. Describe the order of observable peaks; distinguish the curves from other panels or signals.",
        "多条曲线的端点或重叠仍有歧义。核对各曲线、标记与峰值顺序。",
    ),
    "map_labels": (
        "Read only individually locatable map labels and give their bounding boxes. Describe visible relative positions against the landforms and orientation marker. Distinguish position on the page from confirmed geographic direction; omit illegible labels.",
        "核对地图中能指认的地名、地物位置和方向标记。",
    ),
    "image_comparison": (
        "Locate the panel captions, dates and visible differences between the images. Report only changes you can point to.",
        "对照影像的时间或可见变化仍不清楚。核对图注与前后影像。",
    ),
}


def _page_box(fig, box):
    x, y, r, b = fig["bbox"]
    return [x + box[0] * (r - x), y + box[1] * (b - y), x + box[2] * (r - x), y + box[3] * (b - y)]


def _review_goals(fig, page_text=""):
    legend_sufficient = bool(fig.get("legends")) and not re.search(
        r"(?:find|determine|compare|identify|estimate|calculate|read off|where|when|求|比较|确定|判断|指出|估算|读取).{0,60}(?:peaks?|maxim|minim|intersect|crossing|zero|monoton|极值|零点|交点|峰值|峰序|单调|读数)",
        page_text or "",
        re.I,
    )
    previous = fig.get("review_question")
    if (
        previous in evidence.SPECS
        and fig.get("status") != "decorative"
        and not (previous == "series_order" and legend_sufficient)
    ):
        yield previous, fig["bbox"]
    notes = " ".join(fig.get("uncertainties") or [])
    if fig.get("status") != "partial" or fig.get("kind") == "decorative":
        return None
    objects = fig.get("objects") or []
    if fig.get("kind") == "map" and re.search(r"illegible|unreadable|难以辨认|不清", notes, re.I):
        # Bound the rereading to the cluster that has locatable marks, not a
        # second open-ended transcription of the same entire map.
        boxes = [
            o["bbox"]
            for o in objects
            if o.get("bbox")
            and (o["bbox"][2] - o["bbox"][0]) * (o["bbox"][3] - o["bbox"][1]) < 0.035
        ]
        if not boxes:
            boxes = [fig["bbox"]]
        cells = [[] for _ in range(4)]
        for b in boxes:
            cells[int(b[0] + b[2] >= 1) + 2 * int(b[1] + b[3] >= 1)].append(b)
        group = max(cells, key=len)
        # An orientation marker may be outside the densest cluster. Keep the
        # entire map panel when interpreting directions across that frame.
        orientation = any(
            re.search(r"\bcompass\b|north arrow|指北|指南针", o["label"], re.I) for o in objects
        )
        if orientation or len(boxes) == 1 and boxes[0] == fig["bbox"]:
            yield "map_labels", fig["bbox"]
        else:
            area = [
                max(0, min(b[0] for b in group) - 0.08),
                max(0, min(b[1] for b in group) - 0.08),
                min(1, max(b[2] for b in group) + 0.08),
                min(1, max(b[3] for b in group) + 0.08),
            ]
            yield "map_labels", _page_box(fig, area)
    curves = [o for o in objects if re.search(r"\bcurve\b|曲线", o["label"], re.I)]
    if (
        not legend_sufficient
        and len(curves) >= 3
        and re.search(r"overlap|arrow tips|重合|箭头", notes, re.I)
    ):
        yield "series_order", fig["bbox"]
    if fig.get("kind") in {"photo", "diagram", "chart"} and re.search(
        r"线状|走向|轨迹|路径|河道|\b(?:linear feature|trace|trajectory|channel)\b", notes, re.I
    ):
        yield "feature_trace", fig["bbox"]
    if (
        fig.get("kind") == "photo"
        and re.search(r"imagery|satellite|卫星|遥感|left and right", notes, re.I)
        and not (fig.get("reading_evidence") or {}).get("layout")
    ):
        yield "image_comparison", fig["bbox"]


def _overlap(a, b):
    return max(a[0], b[0]) < min(a[2], b[2]) and max(a[1], b[1]) < min(a[3], b[3])


def _prompt(target):
    # A saved v1 estimate must reconstruct the exact old prompt for accounting.
    if isinstance(target, dict) and target.get("prompt_version") == evidence.VERSION:
        return evidence.prompt(target["question"], target["questions"])
    goal = target["question"] if isinstance(target, dict) else target
    return figures.FIGURE_PROMPT + "\nIndependent reading of this crop. " + QUESTIONS[goal][0]


def _cache_key(rec, ref, target):
    return prep._digest(
        [
            rec["sha256"],
            ref["fingerprint"],
            target["image_sha256"],
            target["page"],
            target["bbox"],
            _prompt(target),
            "no-reasoning-v2",
            [target["pdf_sha256"], target["slide_id"]],
        ]
    )


def _whole_figure_override(state, page, figure_id):
    edit = state.get("edits", {}).get(str(page), {}).get("figures", {}).get(figure_id) or {}
    return edit.get("action") in {"edit", "exclude"} or bool(edit.get("text"))


def scope_id(rec, ref, target, base_questions):
    return prep._digest(
        [
            rec["sha256"],
            rec["revision"],
            rec["material_id"],
            ref["fingerprint"],
            target["page"],
            target["slide_id"],
            target["bbox"],
            target["image_sha256"],
            target.get("parent_revision"),
            target["question"],
            base_questions,
        ]
    )


def pending_delivery(rec, ref, target, base_questions, row, *, other_key=None):
    """A different subset may not bypass an unresolved bill for the same crop."""
    if any(
        r.get("delivery") == "unknown_delivery" and _overlap(r["bbox"], target["bbox"])
        for r in row.get("focus_reviews", {}).values()
    ):
        return True
    keys = {
        _cache_key(rec, ref, target),
        _cache_key(rec, ref, dict(target, questions=base_questions)),
        _cache_key(rec, ref, {k: v for k, v in target.items() if k != "prompt_version"}),
    }
    if other_key:
        keys.add(other_key)
    for key in keys:
        if row.get("focus_receipts", {}).get(key) == "unknown_delivery":
            return True
        cached = prep._cached_reading(prep._reading_path(key), key)
        if cached and cached[0] == "unknown_delivery":
            return True
    return False


def targets(sid, rec, state, snapshot, ref, *, scopes=None):
    if (
        not ref
        or not state.get("total_pages")
        or not any(
            row.get("evidence", {}).get("pdf_sha256") for row in state.get("pages", {}).values()
        )
    ):
        return [], 0
    path, info = prep.reference_pdf(sid, rec)
    pending, held = [], 0
    with pymupdf.open(path) as doc:
        for page in snapshot["pages"]:
            n = page["page"]
            row = state["pages"].get(str(n), {})
            ev = row.get("evidence", {})
            if (
                page.get("status") in {"blank", "unknown_delivery"}
                or n > len(doc)
                or ev.get("pdf_sha256") != info["pdf_sha256"]
                or page.get("slide_id") != info["slide_ids"][n - 1]
            ):
                continue
            found = page.get("figures", [])
            existing = {tuple(f["bbox"]): f for f in found}
            # Newly introduced vector-grid detector can discover a figure even
            # on a page whose old inventory contained nothing but a header.
            goals = []
            if ev.get("figure_inventory_version", 1) < 2:
                for b in figures.discover(doc[n - 1]):
                    if "cell_grid" in b["signals"] and tuple(b["bbox"]) not in existing:
                        goals.append(("cell_grid", b["bbox"], None))
            for f in found:
                if not _whole_figure_override(state, n, f["figure_id"]):
                    goals.extend((*goal, f) for goal in _review_goals(f, page.get("text", "")))
            seen = set()
            for question, box, parent in goals:
                if (question, tuple(box)) in seen or any(
                    f.get("delivery_status") == "unknown_delivery" and _overlap(f["bbox"], box)
                    for f in found
                ):
                    continue
                seen.add((question, tuple(box)))
                pixels = document_visual._pdf_page_png(path, page=n, bbox=box)[0]
                t = dict(
                    page=n,
                    bbox=box,
                    slide_id=page.get("slide_id"),
                    question=question,
                    questions=evidence.questions(question, parent, box),
                    source_revision=rec["revision"],
                    prompt_version=evidence.VERSION,
                    pdf_sha256=info["pdf_sha256"],
                    image_sha256=hashlib.sha256(pixels).hexdigest(),
                    parent_id=parent["figure_id"] if parent else None,
                    parent_revision=parent["revision"] if parent else None,
                )
                old_key = _cache_key(rec, ref, t)
                old_chosen = (scopes or {}).get(scope_id(rec, ref, t, t["questions"]))
                # A paid legacy receipt retains its original questions and cache key.
                # New prompts are prepared only for independently planned scopes.
                if (
                    not old_chosen
                    and old_key not in row.get("focus_receipts", {})
                    and not prep._cached_reading(prep._reading_path(old_key), old_key)
                ):
                    t["questions"] = evidence.questions(question, parent, box, atomic=True)
                base_questions = t["questions"]
                if scopes:
                    chosen = scopes.get(scope_id(rec, ref, t, t["questions"]))
                    if chosen:
                        t["questions"] = evidence.with_participants(t["questions"], chosen)
                        t["participant_selections"] = chosen
                key = _cache_key(rec, ref, t)
                recorded = row.get("focus_receipts", {}).get(key)
                cached = prep._cached_reading(prep._reading_path(key), key)
                if cached and cached[0] == "cached" and _can_restore(row, key, cached[1]):
                    pending.append(dict(t, cache_available=True, local_reassessment=True))
                elif pending_delivery(rec, ref, t, base_questions, row):
                    held += 1
                elif recorded not in {"success", "cached", "failed", "partial", "unanswered"}:
                    t["cache_available"] = bool(cached and cached[0] in {"cached", "failed"})
                    pending.append(t)
    return pending, held


def _target_frame(sid, rec, t):
    if t.get("source_revision", rec["revision"]) != rec["revision"]:
        raise WorkbenchError(WorkbenchCode.DOC_SOURCE_CHANGED)
    path, info = prep.reference_pdf(sid, rec)
    n = t["page"]
    if (
        info["pdf_sha256"] != t["pdf_sha256"]
        or not 1 <= n <= info["page_count"]
        or info["slide_ids"][n - 1] != t["slide_id"]
    ):
        raise WorkbenchError(WorkbenchCode.DOC_SOURCE_CHANGED)
    pixels = document_visual._pdf_page_png(path, page=n, bbox=t["bbox"])[0]
    if hashlib.sha256(pixels).hexdigest() != t["image_sha256"]:
        raise WorkbenchError(WorkbenchCode.DOC_SOURCE_CHANGED)
    return pixels


def _active_page(sid, rec, t, state, *, allow_existing_edit=False):
    mid = rec["material_id"]
    if not drafts._match(rec, state):
        raise WorkbenchError(WorkbenchCode.DOC_SOURCE_CHANGED)
    row = state["pages"].get(str(t["page"]), {})
    if row.get("evidence", {}).get("pdf_sha256") != t["pdf_sha256"]:
        raise WorkbenchError(WorkbenchCode.DOC_SOURCE_CHANGED)
    if (
        not allow_existing_edit
        and t.get("parent_id")
        and _whole_figure_override(state, t["page"], t["parent_id"])
    ):
        raise WorkbenchError(WorkbenchCode.REVISION_CONFLICT)
    if t.get("parent_id") and not any(
        f["figure_id"] == t["parent_id"] and f["revision"] == t["parent_revision"]
        for f in drafts.current_figures(sid, mid, state)
    ):
        raise WorkbenchError(WorkbenchCode.REVISION_CONFLICT)
    return row


def _bound_legacy_review(item, target, page):
    """Legacy-shaped answers to scoped questions must respect the actual question inventory."""
    review = evidence.assess_legacy(item, target["question"], page)
    admitted = []
    questions = []
    crop = target["bbox"]
    context = evidence.PageEvidence(page, crop)
    for q in target["questions"]:
        key = q["id"]
        requested = {evidence._norm(n) for n in q.get("participants", [])}
        original = next((v for v in review["questions"] if v["id"] == key), {})
        kept = []
        for claim in review["claims"]:
            if claim["question_id"] != key:
                continue
            atoms = claim["evidence"]
            if key == "land_water" and q.get("reference_policy") == "same_landform":
                scoped, _, _ = evidence._assess_observation(q, atoms, context)
                if scoped:
                    kept.append(scoped)
                continue
            if key == "peak_order":
                region = q.get("source_panel") or [0, 0, 1, 1]
                if any(
                    (requested and evidence._norm(atom["label"]) not in requested)
                    or not pymupdf.Rect(region).contains(pymupdf.Rect(atom["bbox"]))
                    for atom in atoms
                    if atom["role"] == "peaks"
                ):
                    continue
            elif (
                key == "panel_dates" and evidence._panel_date_scope(q, atoms, context) == "mismatch"
            ):
                continue
            elif requested and key in {"row_interval", "land_water", "land_land"}:
                subjects = {
                    evidence._norm(a["label"])
                    for a in atoms
                    if a["role"] in {"row", "feature", "reference"}
                }
                if not requested.intersection(subjects):
                    continue
            kept.append(
                dict(
                    claim,
                    adoption_mode="review_source",
                    evidence_scope="panel" if q.get("source_panel") else "crop",
                    location_status="review",
                    review_bbox=q.get("source_panel") or [0, 0, 1, 1],
                )
            )
        admitted.extend(kept)
        questions.append(
            dict(
                q,
                status=(
                    "partial"
                    if kept and q.get("reference_policy") == "same_landform"
                    else original.get("status", "partial")
                    if kept
                    else "unanswered"
                ),
                detail="legacy_receipt_review",
            )
        )
    return dict(review, questions=questions, claims=admitted)


def _assess_receipt(sid, rec, t, ref, key, status, raw, reason, image):
    delivery = status
    review = dict(
        version=evidence.VERSION,
        coordinate_space="crop",
        questions=[dict(q, status="unanswered", detail=reason or "") for q in t["questions"]],
        claims=[],
    )
    item = None
    if status in {"success", "cached"}:
        parsed, issue = figures.decode_exhibit_result(raw)
        kind = protocol.format_of(parsed, t["questions"])
        if prose.is_prose(raw, issue):
            kind, issue = "prose", None
        if not issue and kind in {"ambiguous", "unsupported"}:
            issue = (
                "conflicting_focus_envelopes"
                if kind == "ambiguous"
                else "unsupported_focus_envelope"
            )
        path, info = prep.reference_pdf(sid, rec)
        if (
            info["pdf_sha256"] != t["pdf_sha256"]
            or info["slide_ids"][t["page"] - 1] != t["slide_id"]
        ):
            raise WorkbenchError(WorkbenchCode.DOC_SOURCE_CHANGED)
        with pymupdf.open(path) as doc:
            page = doc[t["page"] - 1]
            base = dict(
                source_sha256=rec["sha256"],
                page=t["page"],
                slide_id=t["slide_id"],
                bbox=t["bbox"],
                image_sha256=image,
            )
            if issue:
                reason, status = issue, "failed"
                for q in review["questions"]:
                    q["detail"] = reason
            elif kind in {"questions", "prose"}:
                review = evidence.assess(raw, t["question"], page, t["bbox"], t["questions"])
                # The wire text is evidence only. Store exclusively the assessed
                # claim list, even when the original contained unsolicited explanations.
                item = figures.validate_reply(
                    {
                        "kind": "unknown",
                        "objects": [],
                        "values": [],
                        "relations": [],
                        "uncertainties": ["focused_reading_requires_review"],
                    },
                    **base,
                )
            else:
                item = figures.validate_reply(parsed, **base)
                review = _bound_legacy_review(item, t, page)
                if review["claims"]:
                    from deeptutor.subjects.courseware_focus_quotes import JsonAnchors

                    anchors = JsonAnchors(raw, parsed)
                    for old_claim in review["claims"]:
                        if source := anchors.for_legacy_claim(old_claim):
                            old_claim.update(origin="receipt_structured", source_quote=source)
                # Old unstructured replies remain available in the raw receipt. Only
                # questions with recovered answers may enter the claim selection path.
                item["relations"] = []
                item["values"] = []
                item["legends"] = []
                item["unverified_relations"] = []
                item["captions"] = []
                item["status"] = "partial"
                item["uncertainties"] = ["focused_reading_requires_review"]
        if item is not None:
            if all(q["status"] == "unanswered" for q in review["questions"]):
                status, reason = "unanswered", "focus_questions_unanswered"
            elif not all(q["status"] == "answered" for q in review["questions"]):
                status, reason = "partial", "focus_questions_partial"
            item.update(
                delivery_status=delivery, review_question=t["question"], focus_review=review
            )
            item["focus_receipt"] = {
                "cache_key": key,
                "raw_sha256": hashlib.sha256(raw.encode()).hexdigest(),
                "model_fingerprint": ref["fingerprint"],
                "model_id": ref.get("model_id"),
                "pdf_sha256": t["pdf_sha256"],
                "source_revision": rec["revision"],
                "prompt_version": evidence.VERSION,
            }
            item["revision"] = prep._digest([item["revision"], review, item["focus_receipt"]])
    return review, item, status, reason


def _save_reading(sid, mid, state, row, t, item, key, raw, *, preserve_existing=False):
    prior = next(
        (
            f
            for f in drafts.current_figures(sid, mid, state)
            if f["figure_id"] == (t.get("parent_id") or item["figure_id"])
        ),
        None,
    )
    if prior and (preserve_existing or prior["status"] != "pending"):
        item["recovered_receipt"] = {
            "previous_revision": prior["revision"],
            "cache_key": key,
            "raw_sha256": hashlib.sha256(raw.encode()).hexdigest(),
            "parent_evidence": {k: prior[k] for k in ("figure_id", "image_sha256", "bbox")},
        }
        if not courseware_figure_recovery.alternate(sid, mid, prior, save=item):
            raise WorkbenchError(WorkbenchCode.REVISION_CONFLICT)
    else:
        ids = row["evidence"].get("active_figure_ids")
        if ids is None:
            ids = [
                f["figure_id"]
                for f in drafts.current_figures(sid, mid, state)
                if f["page"] == t["page"]
            ]
            row["evidence"]["active_figure_ids"] = ids
        figures.write_result(sid, mid, item)
        if item["figure_id"] not in ids:
            ids.append(item["figure_id"])


async def execute(sid, rec, t, ledger, jid, ref, cancel, *, allow_send=True):
    if cancel():
        return "pending"
    if t.get("prompt_version") != evidence.VERSION:
        # Historical authorized sheets cannot send a question that the user never approved.
        return "plan_changed"
    mid = rec["material_id"]
    pixels = await asyncio.to_thread(_target_frame, sid, rec, t)
    key = _cache_key(rec, ref, t)

    row = _active_page(sid, rec, t, drafts._state(sid, mid))
    parent = next(
        (
            f
            for f in drafts.current_figures(sid, mid, drafts._state(sid, mid))
            if t.get("parent_id") and f["figure_id"] == t["parent_id"]
        ),
        None,
    )
    try:
        base = evidence.base_for_target(t, parent)
        expected = evidence.with_participants(base, t.get("participant_selections", {}))
    except ValueError:
        return "plan_changed"
    if t.get("questions") != expected:
        return "plan_changed"
    previous = row.get("focus_receipts", {}).get(key)
    if _can_restore(row, key):
        cached = prep._cached_reading(prep._reading_path(key), key)
        if cached and cached[0] == "cached" and _can_restore(row, key, cached[1]):
            return restore_recorded_response(sid, rec, t, ref, apply=True)["status"]
    if pending_delivery(rec, ref, t, base, row):
        return "unknown_delivery"
    if previous in {"success", "cached", "unknown_delivery", "failed", "partial", "unanswered"}:
        return previous
    status, raw, reason, image = await prep._call(
        sid,
        rec,
        ledger,
        jid,
        ref,
        pixels,
        t["page"],
        t["bbox"],
        _prompt(t),
        cancel,
        allow_send=allow_send,
        scope=[t["pdf_sha256"], t["slide_id"]],
    )
    delivery = status
    review, item, status, reason = _assess_receipt(
        sid, rec, t, ref, key, status, raw, reason, image
    )
    if status not in {"success", "cached", "failed", "partial", "unanswered", "unknown_delivery"}:
        return status
    wire = {} if reason == "cache_corrupt" else prep.focus_metadata(key)
    with json_store.json_transaction(store.subject_dir(sid)):
        state = drafts._state(sid, mid)
        row = _active_page(sid, rec, t, state)
        if item is not None:
            _save_reading(sid, mid, state, row, t, item, key, raw)
        row.setdefault("focus_receipts", {})[key] = status
        row.setdefault("focus_reviews", {})[key] = dict(
            cache_key=key,
            page=t["page"],
            bbox=t["bbox"],
            image_sha256=image,
            question=t["question"],
            assessment_version=ASSESSMENT_REVISION,
            questions=review["questions"],
            **(
                {"protocol_issue": review["protocol_issue"]} if review.get("protocol_issue") else {}
            ),
            delivery=delivery,
            wire_status=(
                "received"
                if delivery in {"success", "cached"} or reason in {"truncated", "empty_response"}
                else delivery
            ),
            reason=reason,
            usage=wire.get("usage"),
            attempt=wire.get("attempt"),
            **(
                {"incomplete_sha256": wire["incomplete_sha256"]}
                if wire.get("incomplete_sha256")
                else {}
            ),
            receipt_sha256=hashlib.sha256(raw.encode()).hexdigest() if raw else None,
        )
        drafts._save(sid, mid, state)
    return status


def _can_restore(row, key, raw=None):
    receipt = row.get("focus_reviews", {}).get(key) or {}
    return bool(
        receipt.get("assessment_version") != ASSESSMENT_REVISION
        and receipt.get("delivery") in {"success", "cached"}
        and receipt.get("wire_status") == "received"
        and receipt.get("receipt_sha256")
        and (raw is None or hashlib.sha256(raw.encode()).hexdigest() == receipt["receipt_sha256"])
    )


def _archived_raw_binding(sid, mid, source_sha256, record):
    keys = ("cache_key", "receipt_sha256", "image_sha256")
    if not all(isinstance(record.get(k), str) and figures._HASH.fullmatch(record[k]) for k in keys):
        return None, None
    if (
        not isinstance(source_sha256, str)
        or not figures._HASH.fullmatch(source_sha256)
        or type(record.get("page")) is not int
        or record["page"] < 1
        or not figures._box(record.get("bbox"))
        or not isinstance(record.get("question"), str)
        or record["question"] not in QUESTIONS
    ):
        return None, None
    directory = figures._directory(sid, mid, source_sha256)
    path = json_store.confined(
        directory,
        directory / "focus_receipts" / f"{record['cache_key']}-{record['receipt_sha256']}.json",
    )
    identity = dict(
        material_id=mid,
        source_sha256=source_sha256,
        **{k: record[k] for k in (*keys, "page", "bbox", "question")},
    )
    return path, identity


def archived_raw_text(sid, mid, source_sha256, record):
    """Read the original wire text only for the caller's registered and bound receipt."""
    path, identity = _archived_raw_binding(sid, mid, source_sha256, record)
    if path is None:
        return None
    payload = json_store.read_object(path, default={})
    text = payload.get("text")
    if (
        payload.get("identity") == identity
        and isinstance(text, str)
        and hashlib.sha256(text.encode()).hexdigest() == record["receipt_sha256"]
    ):
        return text
    return None


def _store_archived_raw(txn, sid, mid, source_sha256, record, raw):
    path, identity = _archived_raw_binding(sid, mid, source_sha256, record)
    if path is None or hashlib.sha256(raw.encode()).hexdigest() != record["receipt_sha256"]:
        raise WorkbenchError(WorkbenchCode.DOC_SOURCE_CHANGED)
    payload = {"identity": identity, "text": raw}
    if path.exists():
        if txn.read_object(path, default={}) != payload:
            raise WorkbenchError(
                WorkbenchCode.REVISION_CONFLICT, detail="已保存的原始回执与此次来源不一致。"
            )
        return False
    txn.write_object(path, payload)
    return True


def reassess_cached_relations(sid, rec, state):
    """Recover paid scopes and user crops even when today's planner would not propose them."""
    outdated = {
        key: receipt
        for row in state.get("pages", {}).values()
        for key, receipt in row.get("focus_reviews", {}).items()
        if receipt.get("question") in {"feature_trace", "map_labels"} and _can_restore(row, key)
    }
    if not outdated:
        return False
    mid = rec["material_id"]
    changed = False
    for parent in drafts.current_figures(sid, mid, state):
        if not any(r.get("page") == parent["page"] for r in outdated.values()):
            continue
        for item in (parent, *courseware_figure_recovery.alternatives(sid, mid, parent)):
            origin = item.get("focus_receipt") or {}
            key = origin.get("cache_key")
            receipt = outdated.get(key)
            if not receipt or origin.get("raw_sha256") != receipt["receipt_sha256"]:
                continue
            frozen = [
                {
                    k: v
                    for k, v in q.items()
                    if k not in {"status", "detail", "unbound_observations"}
                }
                for q in receipt.get("questions", [])
            ]
            selections = {}
            for q in frozen:
                if q.get("participant_options"):
                    selected = q["participants"]
                    if q.get("common_reference"):
                        selected = {
                            "participants": selected,
                            "common_reference": q["common_reference"],
                        }
                    selections[q["id"]] = selected
            target = {
                **{k: item[k] for k in ("page", "bbox", "image_sha256", "slide_id")},
                **{k: origin.get(k) for k in ("pdf_sha256", "prompt_version", "source_revision")},
                "parent_id": parent["figure_id"],
                "parent_revision": parent["revision"],
                "question": receipt["question"],
                "questions": frozen,
                "participant_selections": selections,
            }
            ref = {
                "fingerprint": origin.get("model_fingerprint"),
                "model_id": origin.get("model_id"),
            }
            if target["prompt_version"] != evidence.VERSION or _cache_key(rec, ref, target) != key:
                continue
            cached = prep._cached_reading(prep._reading_path(key), key)
            raw = (
                cached[1]
                if cached and cached[0] == "cached"
                else archived_raw_text(sid, mid, rec["sha256"], receipt)
            )
            if not raw or hashlib.sha256(raw.encode()).hexdigest() != receipt["receipt_sha256"]:
                continue
            try:
                result = restore_recorded_response(sid, rec, target, ref, apply=True)
            except WorkbenchError as exc:
                if exc.code != WorkbenchCode.DOC_SOURCE_CHANGED:
                    raise
                continue
            outdated.pop(key)
            changed |= result["changed"]
    return changed


def restore_recorded_response(
    sid, rec, target, ref, *, raw=None, expected_raw_sha256=None, apply=False
):
    """Reassess a received v2 attempt from its local cache or an exact archived response.

    This operation has no transport or ledger. The original cache key binds source,
    model, complete frozen questions, crop/frame, physical page, slide, and pixels;
    receipt_sha256 in the independently recorded attempt pins the response bytes.
    """

    def require(condition):
        if not condition:
            raise WorkbenchError(
                WorkbenchCode.DOC_SOURCE_CHANGED,
                detail="原件、图像、请求问题或原始回执与已有记录不一致。",
            )

    require(target.get("prompt_version") == evidence.VERSION)
    mid = rec["material_id"]
    key = _cache_key(rec, ref, target)
    _target_frame(sid, rec, target)

    def receipt_for(row):
        receipt = row.get("focus_reviews", {}).get(key) or {}
        require(
            row.get("focus_receipts", {}).get(key)
            in {"success", "cached", "failed", "partial", "unanswered"}
            and receipt.get("cache_key") == key
            and receipt.get("delivery") in {"success", "cached"}
            and receipt.get("wire_status") == "received"
            and all(
                receipt.get(k) == target[k] for k in ("question", "page", "bbox", "image_sha256")
            )
            and receipt.get("receipt_sha256")
        )
        # Derive scope from the original parent, not from the old assessment:
        # the very legacy misclassification being repaired lost its participants.
        # The request key above includes every sent scope field.
        return receipt

    state = drafts._state(sid, mid)
    row = _active_page(sid, rec, target, state, allow_existing_edit=True)
    receipt = receipt_for(row)
    # The old crop manifest can predate creation of its parent figure. Recover
    # the actual parent from immutable saved candidate bindings, never by bbox alone.
    anchors = []
    for figure in drafts.current_figures(sid, mid, state):
        if figure["page"] != target["page"]:
            continue
        options = [figure, *courseware_figure_recovery.alternatives(sid, mid, figure)]
        bound = [
            f
            for f in options
            if (f.get("focus_receipt") or {}).get("cache_key") == key
            and f["focus_receipt"].get("raw_sha256") == receipt["receipt_sha256"]
        ]
        if bound:
            anchors.append((figure, bound[0]))
    require(len(anchors) <= 1)
    parent = None
    if not anchors and target.get("parent_id"):
        require(row.get("focus_receipts", {}).get(key) == "failed")
        parents = [
            f
            for f in drafts.current_figures(sid, mid, state)
            if f["page"] == target["page"]
            and pymupdf.Rect(f["bbox"]).contains(pymupdf.Rect(target["bbox"]))
        ]
        require(
            len(parents) == 1
            and parents[0]["figure_id"] == target["parent_id"]
            and parents[0]["revision"] == target["parent_revision"]
        )
        parent = parents[0]
    if anchors:
        owner, old = anchors[0]
        require(not target.get("parent_id") or target["parent_id"] == owner["figure_id"])
        require(
            old["source_sha256"] == rec["sha256"]
            and old["bbox"] == target["bbox"]
            and old["focus_receipt"].get("source_revision") == rec["revision"]
            and old["focus_receipt"].get("model_fingerprint") == ref["fingerprint"]
        )
        ref = dict(ref, model_id=old["focus_receipt"].get("model_id"))
        if old is not owner or target.get("parent_id"):
            parent = owner
        target = dict(target, parent_id=owner["figure_id"], parent_revision=owner["revision"])
        _active_page(sid, rec, target, state, allow_existing_edit=True)
    base = evidence.base_for_target(target, parent)
    expected = evidence.with_participants(base, target.get("participant_selections", {}))
    require(target["questions"] == expected)
    cached = prep._cached_reading(prep._reading_path(key), key)
    external = raw is not None
    if raw is None:
        if cached is None:
            raw = archived_raw_text(sid, mid, rec["sha256"], receipt)
            require(raw is not None)
        else:
            require(cached[0] == "cached")
            raw = cached[1]
    else:
        require(expected_raw_sha256 == receipt["receipt_sha256"])
        require(cached is None or cached[0] == "cached" and cached[1] == raw)
    require(
        isinstance(raw, str)
        and hashlib.sha256(raw.encode()).hexdigest() == receipt["receipt_sha256"]
    )
    previous = receipt["delivery"]
    review, item, status, reason = _assess_receipt(
        sid, rec, target, ref, key, previous, raw, None, target["image_sha256"]
    )
    changed = False
    if apply:
        with json_store.json_transaction(store.subject_dir(sid)) as txn:
            state = drafts._state(sid, mid)
            row = _active_page(sid, rec, target, state, allow_existing_edit=True)
            current = receipt_for(row)
            require(current["receipt_sha256"] == receipt["receipt_sha256"])
            if external and cached is None:
                changed = _store_archived_raw(txn, sid, mid, rec["sha256"], current, raw)
            if current.get("assessment_version") != ASSESSMENT_REVISION:
                # Keep the old candidate, its ID and all human decisions addressable;
                # store a new interpretation as an alternative to the same parent.
                if item is not None and (review["claims"] or review.get("excerptable")):
                    _save_reading(
                        sid, mid, state, row, target, item, key, raw, preserve_existing=True
                    )
                history = row.setdefault("archived_question_history", {}).setdefault(key, {})
                history.setdefault(drafts._digest(current["questions"]), current["questions"])
                row["focus_reviews"][key] = dict(
                    current,
                    assessment_version=ASSESSMENT_REVISION,
                    questions=review["questions"],
                    **(
                        {"protocol_issue": review["protocol_issue"]}
                        if review.get("protocol_issue")
                        else {}
                    ),
                    reason=reason,
                )
                row["focus_receipts"][key] = status
                drafts._save(sid, mid, state)
                changed = True
    return dict(
        status=status,
        questions=review["questions"],
        claims=review["claims"],
        changed=changed,
        reason=reason,
        cache_key=key,
        receipt_sha256=receipt["receipt_sha256"],
    )


def restore_archived_receipt(
    sid,
    rec,
    target,
    ref,
    *,
    manifest_path,
    manifest_sha256,
    responses_path,
    responses_sha256,
    original_path,
    apply=False,
):
    """Replay a locally frozen crop bundle against an existing attempt, without sending.

    The caller supplies trusted file digests from its frozen inventory. Old bundles
    restore their diagnostic. A question-scoped v2 bundle also derives inspectable
    candidates. Neither path can send a request or change a past decision.
    """
    import json
    from pathlib import Path

    def require(condition):
        if not condition:
            raise WorkbenchError(
                WorkbenchCode.DOC_SOURCE_CHANGED,
                detail="历史回执、原件、裁区或已登记的请求无法一一对应。",
            )

    def load(path, expected):
        source = Path(path).read_bytes()
        require(hashlib.sha256(source).hexdigest() == expected)
        return json.loads(source)

    manifest = load(manifest_path, manifest_sha256)
    responses = load(responses_path, responses_sha256)
    image = target["image_sha256"]
    prompt_sha = hashlib.sha256(_prompt(target).encode()).hexdigest()
    if target.get("prompt_version") == evidence.VERSION and isinstance(manifest.get("items"), list):
        # New frozen batches store the exact question records plus the wire
        # prompt digest. The raw files each hold one provider response.
        require(manifest.get("model") == ref.get("model_id"))
        planned = [
            p
            for p in manifest["items"]
            if p.get("image_sha256") == image
            and p.get("source") == target["file"]
            and p.get("source_page") == target["source_page"]
            and p.get("questions") == target["questions"]
            and p.get("bbox") == target["bbox"]
            and p.get("prompt_sha256") == prompt_sha
        ]
        records = responses if isinstance(responses, list) else [responses]
        matches = [
            r
            for r in records
            if isinstance(r, dict)
            and r.get("source") == target["file"]
            and r.get("page") == target["source_page"]
            and r.get("image_sha256") == image
            and r.get("prompt_sha256") == prompt_sha
        ]
        require(len(planned) == len(matches) == 1)
        plan, receipt = planned[0], matches[0]
        require(
            rec["sha256"] == target["tested_source_sha256"]
            and hashlib.sha256(Path(original_path).read_bytes()).hexdigest()
            == plan["source_sha256"]
        )
        original = document_visual._pdf_page_png(
            Path(original_path), page=target["source_page"], bbox=target["bbox"]
        )[0]
        require(hashlib.sha256(original).hexdigest() == image)
        raw = receipt.get("text")
        require(
            isinstance(raw, str)
            and raw.strip()
            and not receipt.get("truncated")
            and receipt.get("finish_reason") != "length"
        )
        return restore_recorded_response(
            sid,
            rec,
            target,
            ref,
            raw=raw,
            expected_raw_sha256=hashlib.sha256(raw.encode()).hexdigest(),
            apply=apply,
        )
    planned = [
        p
        for p in manifest["requests"]
        if p["image_sha256"] == image
        and p.get("source") == target["file"]
        and p.get("page") == target["source_page"]
        and p.get("question") == target["question"]
        and p.get("system_prompt_sha256") == prompt_sha
    ]
    matches = [
        r
        for r in responses
        if r["image_sha256"] == image
        and r.get("source") == target["file"]
        and r.get("page") == target["source_page"]
        and r.get("prompt_sha256", prompt_sha) == prompt_sha
    ]
    if matches and any("prompt_sha256" not in r for r in matches):
        # An old response without a prompt identity cannot distinguish multiple
        # requests for the same source, physical page and pixels.
        require(
            sum(
                p["image_sha256"] == image
                and p["source"] == target["file"]
                and p["page"] == target["source_page"]
                for p in manifest["requests"]
            )
            == 1
        )
    require(len(planned) == len(matches) == 1)
    item, receipt = planned[0], matches[0]
    require(
        rec["sha256"] == target["tested_source_sha256"]
        and item["source"] == receipt["source"] == target["file"]
        and item["page"] == receipt["page"] == target["source_page"]
        and item["bbox"] == target["bbox"]
        and item["question"] == target["question"]
        and item["system_prompt"] == _prompt(target)
        and hashlib.sha256(item["system_prompt"].encode()).hexdigest()
        == item["system_prompt_sha256"]
        and item["user_prompt"] == f"Describe the visible figure from page {target['page']}."
        and hashlib.sha256(Path(original_path).read_bytes()).hexdigest() == item["original_sha256"]
    )
    original, _w, _h = document_visual._pdf_page_png(
        Path(original_path), page=item["page"], bbox=item["bbox"]
    )
    require(hashlib.sha256(original).hexdigest() == image)
    _target_frame(sid, rec, target)
    key = _cache_key(rec, ref, target)
    state = drafts._state(sid, rec["material_id"])

    def bound_row(current):
        require(drafts._match(rec, current))
        row = current["pages"][str(target["page"])]
        require(
            row.get("focus_receipts", {}).get(key)
            in {"failed", "success", "cached", "partial", "unanswered"}
        )
        require(row["evidence"]["pdf_sha256"] == target["pdf_sha256"])
        return row

    row = bound_row(state)
    raw = receipt["text"]
    raw_sha = hashlib.sha256(raw.encode()).hexdigest()
    recorded = row["focus_receipts"][key]
    bad = bool(
        receipt.get("truncated") or receipt.get("finish_reason") == "length" or not raw.strip()
    )
    require(
        (recorded == "failed") == bad
        or recorded == "failed"
        and figures.decode_exhibit_result(raw)[1]
    )
    if bad:
        reason = "truncated" if raw.strip() else "empty_response"
        review = dict(
            version=evidence.VERSION,
            coordinate_space="crop",
            questions=[
                dict(q, status="unanswered", detail=reason)
                for q in evidence.questions(target["question"])
            ],
            claims=[],
        )
    else:
        cached = prep._cached_reading(prep._reading_path(key), key)
        if cached and cached[0] == "cached":
            require(hashlib.sha256(cached[1].encode()).hexdigest() == raw_sha)
        decoded = figures.validate_reply(
            raw,
            source_sha256=rec["sha256"],
            page=target["page"],
            slide_id=target.get("slide_id"),
            image_sha256=image,
            bbox=target["bbox"],
        )
        reason = decoded.get("receipt_issue")
        with pymupdf.open(original_path) as doc:
            review = evidence.assess_legacy(decoded, target["question"], doc[item["page"] - 1])
    diagnostic = dict(
        cache_key=key,
        page=target["page"],
        bbox=target["bbox"],
        image_sha256=image,
        question=target["question"],
        questions=review["questions"],
        delivery=recorded,
        wire_status="received",
        reason=reason,
        usage={
            k: receipt.get(k)
            for k in ("actual_input_tokens", "actual_output_tokens", "usage_source")
        },
        receipt_sha256=raw_sha,
        manifest_sha256=manifest_sha256,
        responses_sha256=responses_sha256,
        assessment_origin="archived_receipt",
        wire_prompt={"system": item["system_prompt"], "user": item["user_prompt"]},
    )
    changed = False
    if apply:
        with json_store.json_transaction(store.subject_dir(sid)) as txn:
            current = drafts._state(sid, rec["material_id"])
            row = bound_row(current)
            summaries = row.setdefault("focus_reviews", {})
            previous = summaries.get(key)
            if previous is not None and previous != diagnostic:
                # Assessment rules can change without changing the original request or reply.
                # Only migrate a receipt whose immutable evidence still matches the archive.
                for field, value in diagnostic.items():
                    if field in {"questions", "assessment_origin", "wire_prompt"}:
                        continue
                    require(field in previous and previous[field] == value)
                if "wire_prompt" in previous:
                    require(previous["wire_prompt"] == diagnostic["wire_prompt"])
                old_questions = previous.get("questions", [])
                if old_questions != diagnostic["questions"]:
                    history = row.setdefault("archived_question_history", {}).setdefault(key, {})
                    history.setdefault(drafts._digest(old_questions), old_questions)
            changed = _store_archived_raw(
                txn, sid, rec["material_id"], rec["sha256"], diagnostic, raw
            )
            if previous != diagnostic:
                summaries[key] = diagnostic
                drafts._save(sid, rec["material_id"], current)
                changed = True
    return dict(**diagnostic, claims=review["claims"], changed=changed)
