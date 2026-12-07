"""Origin-bound readings of a crop and explicit decisions on individual claims."""

from __future__ import annotations

import re

from deeptutor.subjects import courseware_figures as figures
from deeptutor.subjects import json_store
from deeptutor.subjects.courseware_drafts import _digest
from deeptutor.subjects.workbench_errors import WorkbenchCode, WorkbenchError


def _receipt(item):
    return {**(item.get("focus_receipt") or {}), **(item.get("recovered_receipt") or {})}


def _identity(item):
    receipt = _receipt(item)
    return _digest(
        [
            item["figure_id"],
            item["source_sha256"],
            item.get("slide_id"),
            item["page"],
            item["bbox"],
            item["image_sha256"],
            item["revision"],
            receipt.get("previous_revision"),
            receipt.get("cache_key"),
            receipt.get("raw_sha256"),
            item.get("review_question"),
            item.get("focus_review"),
            {
                k: item.get(k)
                for k in (
                    "objects",
                    "relations",
                    "values",
                    "legends",
                    "captions",
                    "unverified_relations",
                    "uncertainties",
                )
            },
        ]
    )


def _bound(parent, item):
    if not item or not all(
        parent.get(field) == item.get(field) for field in ("source_sha256", "page", "slide_id")
    ):
        return False
    if _receipt(item).get("previous_revision") != parent["revision"]:
        return False
    if parent["bbox"] == item.get("bbox"):
        return all(parent[key] == item.get(key) for key in ("figure_id", "image_sha256"))
    anchor = _receipt(item).get("parent_evidence") or {}
    if not all(parent[key] == anchor.get(key) for key in ("figure_id", "bbox", "image_sha256")):
        return False
    b, p = figures._box(item.get("bbox")), parent["bbox"]
    return bool(b and p[0] <= b[0] and p[1] <= b[1] and b[2] <= p[2] and b[3] <= p[3])


def _parent_path(root, parent):
    fid = parent["figure_id"]
    if not re.fullmatch(r"fig_[0-9a-f]{24}", fid) or not figures._HASH.fullmatch(
        parent["revision"]
    ):
        raise WorkbenchError(WorkbenchCode.INVALID_INPUT)
    return json_store.confined(root, root / "alternatives" / str(parent["page"]) / fid)


def save(sid, mid, parent, candidate):
    if not _bound(parent, candidate) or candidate.get("receipt_issue"):
        return {}
    root = figures._directory(sid, mid, parent["source_sha256"])
    folder = _parent_path(root, parent)
    with json_store.json_transaction(root) as txn:
        active = txn.read_object(root / f"{parent['page']}-{parent['figure_id']}.json", default={})
        if active.get("revision") != parent["revision"]:
            return {}
        path = folder / f"{parent['revision']}-{_identity(candidate)}.json"
        previous = txn.read_object(path, default={})
        if previous:
            return previous
        txn.write_object(path, candidate)
        return candidate


def current(sid, mid, parent):
    root = figures._directory(sid, mid, parent["source_sha256"])
    directory = _parent_path(root, parent)
    legacy = root / f"alternative-{parent['figure_id']}-{parent['revision']}.json"
    items = {}
    for p in [legacy, *sorted(directory.glob(f"{parent['revision']}-*.json"))]:
        candidate = json_store.read_object(json_store.confined(root, p), default={})
        if _bound(parent, candidate):
            cid = _identity(candidate)
            if p == legacy or p.name == f"{parent['revision']}-{cid}.json":
                items[cid] = candidate
    return list(items.values())


def focused(item):
    return bool(item.get("review_question") or item.get("focus_review"))


def _original_claims(item):
    labels = {r["id"]: r["label"] for r in item.get("objects", [])}
    for r in item.get("relations", []):
        text = f"{labels[r['from']]} / {labels[r['to']]} · {r['description']}"
        yield {"text": text, "evidence": [{"role": "relation", "bbox": r["bbox"]}]}
    for row in item.get("values", []):
        text = f"{row['label']} · {row['value']} {row['unit']}".rstrip()
        yield {"text": text, "evidence": [{"role": "value", "bbox": row.get("bbox")}]}
    for row in item.get("legends", []):
        text = " · ".join(row[k] for k in ("label", "style", "formula", "unit") if row.get(k))
        if text:
            yield {"text": text, "evidence": [{"role": "legend", "bbox": row.get("bbox")}]}


def complete_selection(item, decision):
    """An entire focused figure is ready only when every asked question and its claims are settled."""
    if not focused(item) or not decision.get("claim_reviews"):
        return False
    option = project(item, applicable=True)
    questions = option["focus_review"].get("questions", [])
    chosen = decision["claim_reviews"]
    return bool(
        option["claims"]
        and questions
        and all(q["status"] == "answered" for q in questions)
        and all(
            c["location_status"] == "verified" and c["claim_id"] in chosen for c in option["claims"]
        )
    )


def _page_box(parent, local):
    x, y, right, bottom = parent
    return [
        x + local[0] * (right - x),
        y + local[1] * (bottom - y),
        x + local[2] * (right - x),
        y + local[3] * (bottom - y),
    ]


def project(item, *, applicable, review=None):
    cid = _identity(item)
    review = review or item.get("focus_review") or {}
    if item.get("review_question") and not review:
        from deeptutor.subjects.courseware_focus_evidence import assess_legacy

        review = assess_legacy(item, item["review_question"])
    if review:
        from deeptutor.subjects.courseware_focus_evidence import recheck_stored_scope

        review = recheck_stored_scope(review)
    questions = {q["id"]: q for q in review.get("questions", [])}
    rows = review.get("claims", []) if review else _original_claims(item)
    claims = {}
    for row in rows:
        text = row.get("text")
        if not isinstance(text, str) or not text.strip():
            continue
        q = questions.get(row.get("question_id"), {})
        status = "verified" if row.get("location_status") == "verified" else "coarse"
        evidence = row.get("evidence") or []
        claim_id = _digest([cid, row.get("claim_id"), row.get("question_id"), text, evidence])
        # A crop-local box addresses only that evidence, not another panel.
        boxes = [figures._box(e.get("bbox")) for e in evidence if e.get("verified")]
        precise = bool(
            status == "verified" and boxes and len(boxes) == len(evidence) and all(boxes)
        )
        page_box = None
        if precise:
            page_box = _page_box(
                item["bbox"],
                [
                    min(b[0] for b in boxes),
                    min(b[1] for b in boxes),
                    max(b[2] for b in boxes),
                    max(b[3] for b in boxes),
                ],
            )
        mode = row.get("adoption_mode", "direct" if precise else "review_source")
        if (
            mode not in {"direct", "review_source"}
            or not row.get("adoptable", True)
            or (
                not row.get("adoption_mode")
                and (
                    q.get("status") == "unanswered"
                    or not any(figures._box(e.get("bbox")) for e in evidence)
                )
            )
        ):
            mode = "blocked"
        elif mode == "direct" and not precise:
            mode = "review_source"
        local = figures._box(row.get("review_bbox"))
        scope, review_box = "crop", item["bbox"]
        if precise:
            scope, review_box = "exact", page_box
        elif local and row.get("evidence_scope") == "panel":
            scope, review_box = "panel", _page_box(item["bbox"], local)
        claims[claim_id] = {
            "claim_id": claim_id,
            "text": text,
            "question": q.get("text", ""),
            "question_id": row.get("question_id"),
            "coverage": q.get("status", "partial"),
            "location_status": "verified" if precise else "coarse",
            "evidence": evidence,
            "bbox": page_box,
            "adoption_mode": mode,
            "evidence_scope": scope,
            "review_bbox": review_box,
            "adoptable": bool(applicable and mode != "blocked"),
            **{
                k: row[k]
                for k in ("source_quote", "origin", "uncertainty", "reference", "review_instruction")
                if k in row
            },
        }
        if row.get("review_instruction") and row.get("question_id") == "land_water":
            direction = next((e["label"] for e in evidence if e["role"] == "direction"), "")
            claims[claim_id]["review_instruction_code"] = (
                "coast_compass" if direction.casefold() in {"north", "south", "east", "west"}
                else "coast_page_side"
            )
    return dict(
        item,
        candidate_id=cid,
        applicable=applicable,
        claims=list(claims.values()),
        focus_review=review,
        claim_source=_receipt(item),
    )


def _wire_identity(receipt, raw_field):
    key, raw = receipt.get("cache_key"), receipt.get(raw_field)
    if all(isinstance(v, str) and figures._HASH.fullmatch(v) for v in (key, raw)):
        return key, raw
    return None


def options(sid, mid, parent, *, review=None, decisions=None, receipt_reviews=None):
    from deeptutor.subjects import courseware_drafts as drafts
    from deeptutor.subjects.courseware_focus import ASSESSMENT_REVISION
    from deeptutor.subjects.courseware_focus_evidence import SCOPE_VERSION

    items = current(sid, mid, parent)
    if focused(parent):
        items.insert(0, parent)
    if not items:
        return []
    if receipt_reviews is None:
        receipt_reviews = (
            drafts._state(sid, mid)
            .get("pages", {})
            .get(str(parent["page"]), {})
            .get("focus_reviews", {})
        )
    # Reassessment can reject every old claim, leaving a diagnostic and no new
    # alternative. Match the sent request AND response, never just the source image.
    # A newer release must not reactivate a candidate superseded by an earlier
    # local reassessment, even before the new assessor has processed its receipt.
    reassessed = {}
    for key, diagnostic in receipt_reviews.items():
        identity = _wire_identity(diagnostic, "receipt_sha256")
        version = diagnostic.get("assessment_version")
        if identity and key == diagnostic.get("cache_key") and version in (
            "focused-local-receipt-v4", ASSESSMENT_REVISION,
        ):
            reassessed[identity] = SCOPE_VERSION if version == ASSESSMENT_REVISION else 4
    for item in items:
        version = (item.get("focus_review") or {}).get("scope_version")
        identity = _wire_identity(_receipt(item), "raw_sha256")
        if identity and version in (4, SCOPE_VERSION):
            reassessed[identity] = max(version, reassessed.get(identity, 0))
    candidates = []
    for item in items:
        option = project(item, applicable=True, review=review if item is parent else None)
        candidates.append(option)
        latest = reassessed.get(_wire_identity(_receipt(item), "raw_sha256"), 0)
        version = (item.get("focus_review") or {}).get("scope_version")
        if latest > (version if type(version) is int else 0):
            option["superseded_assessment"] = True
            for claim in option["claims"]:
                claim.update(
                    adoptable=False,
                    adoption_mode="blocked",
                    location_status="coarse",
                    bbox=None,
                    evidence_scope="crop",
                    review_bbox=item["bbox"],
                )
        known = {c["claim_id"] for c in option["claims"]}
        for key, saved in (decisions or {}).items():
            if (
                key in known
                or saved.get("claim_id") != key
                or saved.get("candidate_id") != option["candidate_id"]
                or saved.get("parent_revision") != parent["revision"]
                or saved.get("candidate_revision") != option["revision"]
                or any(
                    saved.get(k) != option.get(k)
                    for k in ("source_sha256", "image_sha256", "page", "slide_id")
                )
            ):
                continue
            if saved.get("origin") == "manual_excerpt":
                # A human note belongs to its immutable receipt. It never contributes
                # an additional machine answer to the frozen question.
                option["claims"].append(
                    {
                        **saved,
                        "adoptable": False,
                        "adoption_mode": "blocked",
                        "location_status": "coarse",
                        "bbox": None,
                        "evidence_scope": "crop",
                    }
                )
                continue
            # Keep prior user decisions addressable when a newer assessor can no longer
            # establish the old reading. Their saved source and text stay immutable.
            option["claims"].append(
                {
                    **saved,
                    "text": saved.get("original_text") or saved["text"],
                    "adoptable": False,
                    "adoption_mode": "blocked",
                    "historical_decision": True,
                    "location_status": "coarse",
                    "bbox": None,
                    "review_bbox": option["bbox"],
                    "evidence_scope": "crop",
                }
            )
    return candidates


def history(sid, mid, source, page, visible_ids):
    root = figures._directory(sid, mid, source)
    found = {}
    # Source versions of the same material have separate directories. Never
    # rebind their pixels to this page or expose a write token for stale claims.
    for archive in sorted(root.parent.glob("*")):
        if not figures._HASH.fullmatch(archive.name):
            continue
        files = list((archive / "alternatives" / str(page)).glob("fig_*/*.json"))
        files.extend(archive.glob("alternative-fig_*.json"))
        # Active focused records with no prior parent remain auditable even after
        # the underlying page or figure is replaced.
        active_files = set(archive.glob(f"{page}-fig_*.json")) if archive != root else set()
        active_files.update(archive.glob("history-fig_*.json"))
        for path in [*files, *sorted(active_files)]:
            item = json_store.read_object(json_store.confined(root.parent, path), default={})
            if item.get("page") != page or item.get("source_sha256") != archive.name:
                continue
            if path in active_files and not focused(item):
                continue
            cid = _identity(item)
            if cid not in visible_ids:
                found[cid] = project(item, applicable=False)
    return list(found.values())


def _question_snapshot(option):
    return [
        {
            **{k: q[k] for k in ("id", "text", "zh", "status") if k in q},
            "claim_ids": [
                c["claim_id"]
                for c in option["claims"]
                if c["question_id"] == q["id"] and c.get("origin") != "manual_excerpt"
            ],
        }
        for q in option["focus_review"].get("questions", [])
    ]


def _open_questions(questions, chosen):
    # A receipt can answer both halves even when the user adopted only one.
    return list(
        dict.fromkeys(
            q.get("zh") or q["text"]
            for q in questions
            if q["status"] != "answered"
            or not q.get("claim_ids")
            or not set(q["claim_ids"]).issubset(chosen)
        )
    )


def pending_questions(parent, claims):
    by_candidate = {}
    if focused(parent):
        option = project(parent, applicable=True)
        by_candidate[option["candidate_id"]] = _question_snapshot(option)
    chosen = {c["claim_id"] for c in claims}
    for c in claims:
        if c.get("candidate_questions"):
            by_candidate.setdefault(c["candidate_id"], c["candidate_questions"])
    return list(
        dict.fromkeys(
            label for qs in by_candidate.values() for label in _open_questions(qs, chosen)
        )
    )


def claim_questions(sid, mid, parent, claims):
    """Attach outstanding parts of the same receipt to its selected readings."""
    chosen = {claim["claim_id"] for claim in claims}
    previous = {}
    if any(
        not c.get("candidate_questions")
        or any("claim_ids" not in q for q in c["candidate_questions"])
        for c in claims
    ):
        previous = {o["candidate_id"]: _question_snapshot(o) for o in options(sid, mid, parent)}
    return {
        c["claim_id"]: _open_questions(
            previous.get(c["candidate_id"], c.get("candidate_questions", [])), chosen
        )
        for c in claims
    }


def _manual_excerpt(candidate, decision):
    if candidate.get("superseded_assessment") or not candidate["applicable"]:
        raise WorkbenchError(WorkbenchCode.REVISION_CONFLICT, detail="原图或回执版本已变化。")
    if decision.get("source_reviewed") is not True:
        raise WorkbenchError(WorkbenchCode.INVALID_INPUT, detail="请先对照原图，再填写核实的观察。")
    excerpt = next(
        (
            e
            for e in candidate["focus_review"].get("excerptable", [])
            if e["excerpt_id"] == decision.get("excerpt_id")
        ),
        None,
    )
    if not excerpt:
        raise WorkbenchError(WorkbenchCode.REVISION_CONFLICT, detail="这段原句已变化。")
    quote = excerpt["source_quote"]
    spans = quote["spans"]
    if len(spans) != 1 or quote["receipt_sha256"] != _receipt(candidate).get("raw_sha256"):
        raise WorkbenchError(WorkbenchCode.DOC_SOURCE_CHANGED)
    paragraph = spans[0]
    start, end = decision.get("start"), decision.get("end")
    if not (
        type(start) is int
        and type(end) is int
        and paragraph["start"] <= start < end <= paragraph["end"]
        and paragraph["end"] - paragraph["start"] == len(paragraph["text"])
    ):
        raise WorkbenchError(WorkbenchCode.INVALID_INPUT, detail="摘录范围与原句不符。")
    selected = paragraph["text"][start - paragraph["start"] : end - paragraph["start"]]
    if not selected.strip() or not (decision.get("text") or "").strip() or decision.get("claim_id"):
        raise WorkbenchError(
            WorkbenchCode.INVALID_INPUT, detail="请从原句选择文字并填写核图后的观察。"
        )
    qid = excerpt.get("question_id", "")
    q = next((q for q in candidate["focus_review"]["questions"] if q["id"] == qid), {})
    return {
        "claim_id": _digest([candidate["candidate_id"], excerpt["excerpt_id"], start, end]),
        "origin": "manual_excerpt",
        "text": selected,
        "question": q.get("text", ""),
        "question_id": qid,
        "coverage": "partial",
        "location_status": "coarse",
        "evidence_scope": "crop",
        "review_bbox": candidate["bbox"],
        "evidence": [],
        "source_quote": {**quote, "spans": [{"start": start, "end": end, "text": selected}]},
    }


def decide(sid, mid, parent, old, decision, *, receipt_reviews=None):
    candidates = options(
        sid, mid, parent, decisions=old.get("claim_reviews"), receipt_reviews=receipt_reviews
    )
    cid, key = decision.get("candidate_id"), decision.get("claim_id")
    candidate = next((c for c in candidates if c["candidate_id"] == cid), None)
    row = (
        next((c for c in candidate["claims"] if c["claim_id"] == key), None) if candidate else None
    )
    action = decision["action"]
    if action == "excerpt_claim" and candidate:
        row = _manual_excerpt(candidate, decision)
        key = row["claim_id"]
    elif any(decision.get(k) is not None for k in ("excerpt_id", "start", "end")):
        raise WorkbenchError(WorkbenchCode.INVALID_INPUT, detail="原句范围仅适用于人工摘录。")
    if not row:
        raise WorkbenchError(
            WorkbenchCode.REVISION_CONFLICT, detail="图解候选或这条读法已发生变化，请重新核对。"
        )
    reviews = dict(old.get("claim_reviews", {}))
    if action == "revoke_claim":
        reviews.pop(key, None)
    else:
        text = row["text"]
        if action == "adopt_claim" and not row["adoptable"]:
            raise WorkbenchError(
                WorkbenchCode.INVALID_INPUT,
                detail="这条读法缺少对应原图依据，请对照原图并填写更正。",
            )
        if row.get("adoption_mode") != "direct" and decision.get("source_reviewed") is not True:
            raise WorkbenchError(
                WorkbenchCode.INVALID_INPUT, detail="请先对照原图，再采用或更正这条读法。"
            )
        if action in {"correct_claim", "excerpt_claim"}:
            text = (decision.get("text") or "").strip()
            if not text:
                raise WorkbenchError(WorkbenchCode.INVALID_INPUT, detail="请填写核对后的读法。")
            if (
                action == "correct_claim"
                and row.get("adoption_mode") == "blocked"
                and " ".join(text.split()) == " ".join(row["text"].split())
            ):
                raise WorkbenchError(
                    WorkbenchCode.INVALID_INPUT,
                    detail="原图未支持这条读法，请填写您从原图核实的更正。",
                )
        reviews[key] = {
            **row,
            "candidate_id": cid,
            "action": action,
            "text": text,
            "original_text": row.get("original_text", row["text"]),
            "source_sha256": candidate["source_sha256"],
            "page": candidate["page"],
            "slide_id": candidate["slide_id"],
            "bbox": row["review_bbox"],
            "source_reviewed": decision.get("source_reviewed") is True,
            "crop_bbox": candidate["bbox"],
            "image_sha256": candidate["image_sha256"],
            "receipt": _receipt(candidate),
            "candidate_questions": _question_snapshot(candidate),
            "candidate_revision": candidate["revision"],
            "parent_revision": parent["revision"],
        }
    return dict(
        old,
        figure_id=parent["figure_id"],
        revision=parent["revision"],
        action=old.get("action", "review"),
        claim_reviews=reviews,
    )
