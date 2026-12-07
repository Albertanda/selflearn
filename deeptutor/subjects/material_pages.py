"""Physical-page review state and complete original-page projection.

The review state is deliberately separate from ``material_text`` pointers.  A
pointer describes the current effective text used by old consumers; a page
review describes one user decision about one physical unit.  A page edit is a
page-local override, so submitting only the loaded page can never truncate the
rest of the file or another item member.
"""

from __future__ import annotations

from contextlib import contextmanager
import copy
import hashlib
import re

from . import exam_rows
import json
from pathlib import Path
from typing import Any, Mapping, Sequence

from deeptutor.services.parsing import pptx_formula_objects
from deeptutor.subjects import (
    json_store,
    material_reader,
    material_text,
    pdf_page_candidates,
    store,
)
from deeptutor.subjects.workbench_contracts import decode_bound_cursor, encode_bound_cursor, utc_now
from deeptutor.subjects.workbench_errors import WorkbenchCode, WorkbenchError

REVIEWS_NAME = "material_pages.json"
REQUESTS_KIND = "page_review"
REVIEW_SCHEMA = 1


def reviews_path(subject_id: str) -> Path:
    directory = store.subject_dir(subject_id)
    return json_store.confined(directory, directory / REVIEWS_NAME)


def _empty() -> dict[str, Any]:
    return {"schema_version": REVIEW_SCHEMA, "revision": "pgrev_empty", "materials": {}}


def read_state(subject_id: str) -> dict[str, Any]:
    from deeptutor.subjects.learning.publication_transactions import assert_readable

    assert_readable(subject_id)
    path = reviews_path(subject_id)
    text = json_store._read_text(path)
    if text is None:
        return _empty()
    payload = json_store._strict_loads(text, source=path)
    if not isinstance(payload, dict) or payload.get("schema_version") != REVIEW_SCHEMA:
        raise WorkbenchError(WorkbenchCode.STORAGE_ERROR, detail="页复核状态版本非法")
    if not isinstance(payload.get("materials"), dict) or not isinstance(
        payload.get("revision"), str
    ):
        raise WorkbenchError(WorkbenchCode.STORAGE_ERROR, detail="页复核状态字段非法")
    return payload


def _parse_identity(projection: Mapping[str, Any]) -> str:
    if not any(
        projection.get(key)
        for key in ("parse_revision", "actual_parser_signature", "parser_signature")
    ):
        return _digest("source-without-parse", projection.get("source_file_sha256"))
    return str(
        projection.get("parse_revision")
        or _digest(
            projection.get("actual_parser_signature"),
            projection.get("artifact_sha256"),
            projection.get("source_file_sha256"),
            projection.get("quality_signature"),
        )
    )


def _review_base(projection):
    if projection.get("parse_revision") or not projection.get("base_artifact_sha256"):
        return _parse_identity(projection)
    return _digest(projection.get("actual_parser_signature"), projection["base_artifact_sha256"],
                   projection.get("source_file_sha256"))


def material_reviews(
    subject_id: str, material_id: str, *, record=None, projection=None
) -> dict[str, Any]:
    row = read_state(subject_id)["materials"].get(str(material_id))
    if not isinstance(row, dict):
        return {"revision": "pgrev_empty", "pages": {}}
    if record is not None and projection is not None:
        pointer = material_text.read_state(subject_id)["materials"].get(material_id) or {}
        if (
            row.get("source_sha256") != record.get("sha256")
            or row.get("material_revision") != record.get("revision")
            or (row.get("parse_identity") != _parse_identity(projection)
                and row.get("review_base") != _review_base(projection))
            or row.get("text_revision") != pointer.get("text_revision")
        ):
            legacy = (
                (not row.get("parse_identity")
                 or (not row.get("review_base") and projection.get("base_artifact_sha256")
                     and row.get("text_revision") == pointer.get("text_revision")))
                and row.get("source_sha256") == record.get("sha256")
                and row.get("material_revision") == record.get("revision")
                and row.get("parse_revision") == projection.get("parse_revision")
            )
            return {
                "revision": "pgrev_empty",
                "pages": {},
                "stale": True,
                "legacy_pages": copy.deepcopy(row.get("pages") or {}) if legacy else {},
            }
    result = copy.deepcopy(row)
    result["revision"] = "pgrev_" + _digest(row)[:24]
    for key, entry in result.get("pages", {}).items():
        if entry.get("origin") != "adopted_candidate" or not key.startswith("page:"):
            continue
        page = int(key.split(":")[1])
        for block in entry.get("blocks") or []:
            if block.get("page") is None and block.get("page_idx") == page - 1:
                block["page"] = page
    return result


@contextmanager
def _transaction(subject_id):
    from deeptutor.subjects.learning import publication_transactions

    with material_text._transaction(subject_id):
        with publication_transactions.transaction(subject_id):
            yield


def _write_state(subject_id: str, state: dict[str, Any]) -> dict[str, Any]:
    state = copy.deepcopy(state)
    body = json.dumps(state, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    state["revision"] = "pgrev_" + hashlib.sha256(body.encode("utf-8")).hexdigest()[:24]
    json_store.atomic_write_object(reviews_path(subject_id), state)
    return state


def _digest(*parts: Any) -> str:
    return material_text._digest(REQUESTS_KIND, parts[0] if len(parts) == 1 else list(parts))


def _locator(row: Mapping[str, Any]) -> tuple[int | None, int | None]:
    page = row.get("page")
    slide = row.get("slide")
    if page is not None and type(page) is not int:
        page = None
    if slide is not None and type(slide) is not int:
        slide = None
    if page is not None and page >= 1:
        return page, None
    if slide is not None and slide >= 1:
        return None, slide
    return None, None


def _key(page: int | None, slide: int | None) -> str:
    if page is not None:
        return f"page:{page}"
    if slide is not None:
        return f"slide:{slide}"
    return "text"


def _versioned_block(row):
    if material_text._BLOCK_KEYS.issubset(row):
        block = {key: copy.deepcopy(row[key]) for key in material_text._BLOCK_KEYS}
        if block["mapping"] == "exact" and not block["source_block_id"]:
            block["source_block_id"] = block["id"]
        return block
    return material_text._auto_block(row)


def _validated_blocks(raw: Any, *, page: int | None, slide: int | None) -> list[dict[str, Any]]:
    if not isinstance(raw, list) or not raw:
        raise WorkbenchError(WorkbenchCode.INVALID_INPUT, detail="请提供这一页的正文")
    out: list[dict[str, Any]] = []
    total = 0
    for index, row in enumerate(raw):
        if not isinstance(row, Mapping) or set(row) - {"id", "text", "source_block_id"}:
            raise WorkbenchError(WorkbenchCode.INVALID_INPUT, detail="页正文块字段非法")
        text = row.get("text")
        if not isinstance(text, str) or not text.strip():
            raise WorkbenchError(WorkbenchCode.INVALID_INPUT, detail="页正文不能为空")
        total += len(text)
        out.append(
            {
                "id": f"page_{page or slide}_"
                + hashlib.sha256((str(index) + text).encode()).hexdigest()[:20],
                "text": text,
                "source_block_id": str(row.get("source_block_id") or row.get("id") or "") or None,
                "page": page,
                "slide": slide,
                "origin": "user_edit",
            }
        )
    if total > material_text.MAX_CODEPOINTS:
        raise WorkbenchError(WorkbenchCode.INVALID_INPUT, detail="页正文超过长度限制")
    return out


def _source_facts(subject_id: str, record: Mapping[str, Any]) -> list[dict[str, Any]]:
    try:
        path = material_reader.resolve_material_file(subject_id, record)
        return material_reader._source_unit_facts(path, material_reader._sha(path))
    except Exception:
        return []


def _quality_map(projection: Mapping[str, Any]) -> dict[tuple[str, int], dict[str, Any]]:
    result: dict[tuple[str, int], dict[str, Any]] = {}
    for row in projection.get("quality_pages") or []:
        if not isinstance(row, Mapping):
            continue
        page, slide = _locator(row)
        if page is not None:
            result[("page", page)] = dict(row)
        elif slide is not None:
            result[("slide", slide)] = dict(row)
    return result



EXAM_SCOPE_VERSION = "exam-scope-v1"
EXAM_PENDING_REASON = "exam_scope_pending"
EXAM_RELEVANCE_ACTIONS = {"ignore_exam_row", "restore_exam_row"}
EXAM_ROW_ACTIONS = exam_rows.ACTIONS | EXAM_RELEVANCE_ACTIONS
_EXAM_DECORATIVE = re.compile(r"^\s*(?:page\s*)?[0-9]{1,4}\s*(?:of|/)\s*[0-9]{1,4}\s*$", re.I)


def _exam_decorative(row: Mapping[str, Any]) -> bool:
    text = str(row.get("text") or "")
    box = exam_rows._box(row.get("bbox"))
    return bool(
        _EXAM_DECORATIVE.fullmatch(text) and box is not None and box[1] >= 0.90
        and not row.get("question") and row.get("role") == "unknown"
        and row.get("script") != "handwriting"
    )


def _exam_question(row: Mapping[str, Any], comparison: Mapping[str, Any]) -> str:
    label = str(row.get("question") or "").strip().rstrip(".)")
    if label:
        return label
    context = exam_rows._box(row.get("context_bbox"))
    box = exam_rows._box(row.get("bbox"))
    questions = set()
    for printed in comparison.get("printed_questions") or []:
        question = str(printed.get("question") or "").strip().rstrip(".)")
        if not question:
            continue
        for source in printed.get("rows") or []:
            if row.get("id") and source.get("row_id") == row["id"]:
                questions.add(question)
                continue
            other = exam_rows._box(source.get("bbox"))
            crop = exam_rows._box(source.get("context_bbox"))
            if box and other and context and crop == context and exam_rows._iou(box, other) >= 0.01:
                questions.add(question)
    return next(iter(questions)) if len(questions) == 1 else ""


def _exam_scope_evidence_digest(rows, layouts, decisions, history, printed, page):
    evidence_rows = [
        {
            "id": row.get("id"),
            "question": row.get("question"),
            "role": row.get("role"),
            "script": row.get("script"),
            "text": row.get("text"),
            "bbox": row.get("bbox"),
            "evidence": row.get("evidence"),
        }
        for row in rows
    ]
    return _digest(
        EXAM_SCOPE_VERSION,
        {
            "row_evidence": evidence_rows,
            "decisions": decisions,
            "history": history,
            "layout_blocks": [row.get("id") for row in layouts],
            "printed_revision": (printed or {}).get("revision"),
            "printed_complete": bool((printed or {}).get("complete")),
            "page": page,
        },
    )


def _current_exam_evidence_digest(comparison, printed, entry, page):
    digest = _exam_scope_evidence_digest(
        comparison.get("rows") or [], comparison.get("layout_blocks") or [],
        entry.get("exam_decisions") or {}, entry.get("exam_decision_history") or [],
        printed, page,
    )
    ignored = entry.get("exam_ignored_row_ids") or []
    return _digest("exam-manual-exclusion", digest, sorted(ignored)) if ignored else digest


def _unit_review_revision(entry, evidence_digest):
    stored = str(entry.get("review_revision") or "")
    if evidence_digest is None:
        return stored
    return "pgrev_" + _digest("exam-page-review", stored, evidence_digest)[:24]


def _printed_row_questions(printed):
    labels: dict[str, set[str]] = {}
    for question in printed.get("questions") or []:
        label = str(question.get("question") or "").strip().rstrip(".)")
        if label:
            for ref in question.get("rows") or []:
                if ref.get("row_id"):
                    labels.setdefault(str(ref["row_id"]), set()).add(label)
    return {row_id: next(iter(values)) for row_id, values in labels.items() if len(values) == 1}


def _exam_scope(
    subject_id: str,
    record: Mapping[str, Any],
    page: int,
    unit: Mapping[str, Any],
    entry: Mapping[str, Any],
    *,
    accept_partial: bool,
) -> dict[str, Any]:
    """Construct the server-side confirmation range from current evidence.

    The client can only ask for a partial confirmation; it cannot submit the
    range, row ids or a "verified" flag.
    """
    comparison = dict(unit.get("exam_comparison") or {})
    printed = unit.get("printed_draft") or {}
    decisions = entry.get("exam_decisions") or {}
    rows = [dict(row) for row in comparison.get("rows") or []]
    printed_complete = bool(printed.get("complete"))
    printed_rows = _printed_row_questions(printed)
    pending: list[dict[str, Any]] = []
    confirmed: list[str] = []
    excluded: list[str] = []
    ignored = set(entry.get("exam_ignored_row_ids") or [])
    conflicts = [dict(item) for item in comparison.get("conflicts") or []]
    conflict_by_row: dict[str, list[dict[str, Any]]] = {}
    for conflict in conflicts:
        resolved = str(conflict.get("resolved_by_row_id") or "")
        for row_id in conflict.get("row_ids") or []:
            row_id = str(row_id)
            if resolved and row_id != resolved:
                ignored.add(row_id)
            else:
                conflict_by_row.setdefault(row_id, []).append(conflict)
    for row in rows:
        row_id = str(row.get("id") or "")
        if not row_id:
            continue
        if row_id in ignored or _exam_decorative(row):
            excluded.append(row_id)
            continue
        role = str((decisions.get(row_id) or {}).get("attribution", {}).get("role")
                   or row.get("role") or "unknown")
        script = str((decisions.get(row_id) or {}).get("attribution", {}).get("script")
                     or row.get("script") or "unknown")
        if row_id in decisions or row_id in printed_rows:
            confirmed.append(row_id)
            continue
        related = [conflict for conflict in conflict_by_row.get(row_id, [])
                   if conflict.get("resolved_by_row_id") != row_id]
        reason = ("reading_conflict" if related else
                  "printed_draft_incomplete" if row.get("script") == "print" and not printed_complete else
                  "handwriting_unadopted" if script == "handwriting" else
                  "row_unadopted")
        layout_id = next((c.get("layout_block_id") for c in related if c.get("layout_block_id")), None)
        layout_block = next((b for b in comparison.get("layout_blocks") or []
                             if b.get("id") == layout_id), None)
        item = {
            "row_id": row_id,
            "layout_block_id": layout_id,
            "layout_receipt_sha256": (layout_block or {}).get("receipt_sha256"),
            "layout_text": str((layout_block or {}).get("text") or "")[:800],
            "question": _exam_question(row, comparison),
            "role": role,
            "script": script,
            "text": str(row.get("text") or "")[:500],
            "page": page,
            "bbox": row.get("bbox"),
            "context_bbox": row.get("context_bbox"),
            "precision": "row" if row.get("bbox") else "page",
            "reason": reason,
            "conflict_ids": [str(c.get("conflict_id")) for c in related if c.get("conflict_id")],
        }
        pending.append(item)
    # A layout-only conflict (for example Paddle's Parabola in a multi-line
    # block) has no independent row box; keep the block and receipt as a
    # page-level pending reference rather than manufacturing a row.
    for conflict in conflicts:
        if conflict.get("resolved_by_row_id"):
            continue
        original_row_ids = [str(value) for value in conflict.get("row_ids") or []]
        row_ids = [value for value in original_row_ids if value not in ignored]
        if original_row_ids and not row_ids:
            continue
        if row_ids and all(any(item["row_id"] == value for item in pending) for value in row_ids):
            continue
        layout_id = conflict.get("layout_block_id")
        block = next((row for row in comparison.get("layout_blocks") or []
                      if row.get("id") == layout_id), None)
        pending.append({
            "row_id": None,
            "layout_block_id": layout_id,
            "layout_receipt_sha256": (block or {}).get("receipt_sha256"),
            "layout_text": str((block or {}).get("text") or "")[:800],
            "question": "",
            "role": "unknown",
            "script": "unknown",
            "text": str((block or {}).get("text") or "")[:500],
            "page": page,
            "bbox": (block or {}).get("bbox"),
            "context_bbox": None,
            "precision": "page",
            "reason": str(conflict.get("kind") or "layout_reading_unadopted"),
            "conflict_ids": [str(conflict.get("conflict_id"))] if conflict.get("conflict_id") else [],
        })
    if pending and not accept_partial:
        raise WorkbenchError(
            WorkbenchCode.REVISION_CONFLICT,
            detail=(
                f"本页仍有 {len(pending)} 条未决试卷行；请继续逐行核对，或明确选择“部分确认”后保存。"
                "原状态未更改。"
            ),
        )
    evidence_digest = _current_exam_evidence_digest(comparison, printed, entry, page)
    scope = {
        "version": EXAM_SCOPE_VERSION,
        "scope_id": "scope_" + evidence_digest[:24],
        "kind": "exam_page",
        "page": page,
        "source_sha256": record.get("sha256"),
        "material_revision": record.get("revision"),
        "parse_revision": unit.get("parse_revision"),
        "text_revision": unit.get("text_revision"),
        "evidence_digest": evidence_digest,
        "page_review_revision": unit.get("review_revision") or "",
        "confirmed_row_ids": sorted(set(confirmed)),
        "excluded_row_ids": sorted(set(excluded)),
        "pending": pending[:200],
        "coverage": "partial" if pending else "complete",
        "partial": bool(pending),
        "confirmed_at": utc_now(),
    }
    return scope


def exam_scope_is_current(
    subject_id: str,
    record: Mapping[str, Any],
    page: int,
    entry: Mapping[str, Any],
    *,
    projection: Mapping[str, Any] | None = None,
    effective: Mapping[str, Any] | None = None,
    evidence_digest: str | None = None,
) -> bool:
    scope = entry.get("review_scope")
    if not isinstance(scope, Mapping) or scope.get("version") != EXAM_SCOPE_VERSION:
        return False
    if entry.get("review_state") != "confirmed" or scope.get("page") != page:
        return False
    if scope.get("source_sha256") != record.get("sha256"):
        return False
    if scope.get("material_revision") != record.get("revision"):
        return False
    try:
        if projection is None:
            from deeptutor.subjects import material_reader
            projection = material_reader.source_blocks(subject_id, str(record["material_id"]))
        if scope.get("parse_revision") != projection.get("parse_revision"):
            return False
        if effective is None:
            effective = material_text.resolve_material_text(
                subject_id, str(record["material_id"]), record=record
            )
        if scope.get("text_revision") != effective.get("text_revision"):
            return False
        if evidence_digest is None:
            from deeptutor.subjects import exam_print
            current_printed = exam_print.printed_draft(subject_id, record, page) or {}
            current_comparison = exam_rows.comparison(subject_id, record, page) or {}
            evidence_digest = _current_exam_evidence_digest(current_comparison, current_printed, entry, page)
        if scope.get("evidence_digest") != evidence_digest:
            return False
    except Exception:
        return False
    return True


def _exam_formal_blocks(page, unit, entry, scope):
    blocks: list[dict[str, Any]] = []
    block_questions = {}
    printed = unit.get("printed_draft") or {}
    confirmed_row_ids = set(scope.get("confirmed_row_ids") or [])
    printed_questions = {
        row_id: label for row_id, label in _printed_row_questions(printed).items()
        if row_id in confirmed_row_ids
    }
    for block in printed.get("blocks") or []:
        refs = {str(ref.get("row_id") or "") for ref in block.get("source_refs") or []}
        if not refs or not refs <= printed_questions.keys():
            continue
        questions = {printed_questions[row_id] for row_id in refs}
        if len(questions) != 1:
            continue
        block_id = str(block["id"])
        block_questions[block_id] = next(iter(questions))
        blocks.append({
            "id": block_id,
            "text": str(block.get("text") or ""),
            "page": page,
            "slide": None,
            "source_block_id": str(block.get("source_block_id") or block_id),
            "source_range": None,
            "char_range": None,
            "parser_position": None,
            "quality_status": "confirmed",
            "quality_reason": "exam_printed_confirmed",
            "mapping": "quality_region",
        })

    decisions = entry.get("exam_decisions") or {}
    comparison = unit.get("exam_comparison") or {}
    rows = {str(row.get("id")): row for row in comparison.get("rows") or []}
    eligibility = exam_rows.answer_eligibility(comparison, {**entry, "review_scope": scope}, scope_current=True)
    for row_id in scope.get("confirmed_row_ids") or []:
        decision = decisions.get(row_id)
        if not isinstance(decision, Mapping):
            continue
        applied = str(decision.get("applied") or "")
        if not applied:
            continue
        attribution = decision.get("attribution") or {}
        role = str(attribution.get("role") or (rows.get(row_id) or {}).get("role") or "unknown")
        block_id = str(row_id)
        decision_eligibility = eligibility.get(row_id) or {}
        question = decision_eligibility.get("question")
        if question:
            block_questions[block_id] = question
        reason = "exam_" + role + "_confirmed"
        if role == "answer" and not decision_eligibility.get("answer_eligible"):
            reason = "exam_answer_unqualified"
        blocks.append({
            "id": block_id,
            "text": applied,
            "page": page,
            "slide": None,
            "source_block_id": str(row_id),
            "source_range": None,
            "char_range": None,
            "parser_position": None,
            "quality_status": "confirmed",
            "quality_reason": reason,
            "mapping": "quality_region",
        })
    scope["block_questions"] = block_questions
    return blocks


def _exam_pending_blocks(page, scope):
    labels = {
        "handwriting_unadopted": "手写行未采用",
        "reading_conflict": "读法冲突未决",
        "printed_draft_incomplete": "印刷题设无法唯一核对",
        "row_unadopted": "行未采用",
        "term_conflict": "术语读法冲突未决",
        "layout_reading_unadopted": "布局块旧读法未采用",
    }
    blocks = []
    for item in scope.get("pending") or []:
        reason = str(item.get("reason") or "row_unadopted")
        label = labels.get(reason, reason)
        text = str(item.get("text") or "").strip()
        excerpt = text if len(text) <= 420 else text[:400] + "…"
        layout_excerpt = str(item.get("layout_text") or "").strip()
        if layout_excerpt:
            layout_excerpt = layout_excerpt if len(layout_excerpt) <= 420 else layout_excerpt[:400] + "…"
            excerpt += f"【布局块旧读法】{layout_excerpt}"
        pending_id = "exam_pending_" + hashlib.sha256(
            (str(item.get("row_id") or item.get("layout_block_id") or "") + str(page) + excerpt).encode()
        ).hexdigest()[:24]
        blocks.append({
            "id": pending_id,
            "text": f"【试卷待核 · 第 {page} 页 · {label}】{excerpt}（原页可核对，不作为唯一答案）",
            "page": page,
            "slide": None,
            "source_block_id": str(item.get("row_id") or item.get("layout_block_id") or ""),
            "source_range": None,
            "char_range": None,
            "parser_position": None,
            "quality_status": "needs_review",
            "quality_reason": EXAM_PENDING_REASON,
            "mapping": "quality_region",
        })
    return blocks


def _units(
    subject_id: str,
    record: Mapping[str, Any],
    *,
    projection: Mapping[str, Any],
    effective: Mapping[str, Any],
) -> list[dict[str, Any]]:
    facts = _source_facts(subject_id, record)
    parse_by: dict[tuple[str, int], list[dict[str, Any]]] = {}
    for block in projection.get("blocks") or []:
        if not isinstance(block, Mapping):
            continue
        page, slide = _locator(block)
        key = (
            ("page", page)
            if page is not None
            else (("slide", slide) if slide is not None else None)
        )
        if key:
            parse_by.setdefault(key, []).append(dict(block))
    effective_by: dict[tuple[str, int], list[dict[str, Any]]] = {}
    for block in effective.get("blocks") or []:
        if not isinstance(block, Mapping):
            continue
        page, slide = _locator(block)
        key = (
            ("page", page)
            if page is not None
            else (("slide", slide) if slide is not None else None)
        )
        if key:
            effective_by.setdefault(key, []).append(dict(block))
    reviews = material_reviews(
        subject_id, str(record["material_id"]), record=record, projection=projection
    )
    reviewed = reviews.get("pages") if isinstance(reviews.get("pages"), dict) else {}
    pointer = material_text.read_state(subject_id)["materials"].get(str(record["material_id"])) or {}
    has_published_text = material_text._pointer_matches(pointer, record) or projection.get("parse_selection") == "pinned"
    legacy_pages = reviews.get("legacy_pages") or {}
    reviewed = reviewed or legacy_pages
    stale_review = bool(reviews.get("stale")) and material_reviews(
        subject_id, str(record["material_id"])
    ).get("text_revision") == effective.get("text_revision")
    if stale_review:
        effective_by = {}
    qualities = _quality_map(projection)
    effective_qualities = _quality_map(effective)
    keys: list[tuple[str, int]] = []
    for fact in facts:
        page, slide = _locator(fact)
        key = (
            ("page", page)
            if page is not None
            else (("slide", slide) if slide is not None else None)
        )
        if key and key not in keys:
            keys.append(key)
    for key in (
        list(parse_by)
        + list(effective_by)
        + [
            (
                ("page", int(k.split(":")[1]))
                if k.startswith("page:")
                else ("slide", int(k.split(":")[1]))
            )
            for k in reviewed
        ]
    ):
        if key not in keys and not facts:
            keys.append(key)
    keys.sort(key=lambda item: (item[0] != "page", item[1]))
    from deeptutor.subjects import document_repair_marks

    active_marks, _stale_marks = document_repair_marks.active_marks(subject_id, record, projection)
    units: list[dict[str, Any]] = []
    for key in keys:
        page = key[1] if key[0] == "page" else None
        slide = key[1] if key[0] == "slide" else None
        fact = next((row for row in facts if _locator(row) == (page, slide)), None) or {}
        review = (
            reviewed.get(_key(page, slide))
            if isinstance(reviewed.get(_key(page, slide)), Mapping)
            else None
        )
        review = dict(review) if review else {}
        parse_blocks = [material_text.public_block(row) for row in parse_by.get(key, [])]
        effective_blocks = [material_text.public_block(row) for row in effective_by.get(key, [])]
        review_blocks = [
            dict(row) for row in review.get("blocks") or [] if isinstance(row, Mapping)
        ]
        quality = (effective_qualities.get(key) if effective_blocks else None) or qualities.get(key, {})
        text = (
            "\n\n".join(str(row.get("text") or "") for row in review_blocks)
            if review_blocks
            else (
                "\n\n".join(str(row.get("text") or "") for row in effective_blocks)
                or "\n\n".join(str(row.get("text") or "") for row in parse_blocks)
            )
        )
        printed_draft = None
        exam_comparison = None
        if page is not None and exam_rows.eligible(record):
            from deeptutor.subjects import exam_print

            printed_draft = exam_print.printed_draft(subject_id, record, page)
            try:
                exam_comparison = exam_rows.comparison(subject_id, record, page)
            except (OSError, RuntimeError, ValueError):
                exam_comparison = None
            if exam_comparison is not None:
                exam_comparison["printed_questions"] = (printed_draft or {}).get("questions") or []
        review_state = (
            "unreviewed" if legacy_pages else str(review.get("review_state") or "unreviewed")
        )
        exam_evidence_digest = (
            _current_exam_evidence_digest(exam_comparison or {}, printed_draft or {}, review, page)
            if page is not None and (
                review.get("review_scope") or (exam_comparison or {}).get("rows") or printed_draft
            ) else None
        )
        scope_current = bool(
            review.get("review_scope")
            and exam_scope_is_current(
                subject_id, record, page, review, projection=projection, effective=effective,
                evidence_digest=exam_evidence_digest,
            )
        ) if page is not None else True
        eligibility = (
            exam_rows.answer_eligibility(
                exam_comparison, review, scope_current=scope_current
            ) if exam_comparison is not None else {}
        )
        source_visible = bool(fact.get("has_visible_content")) if fact else None
        if review_state == "excluded":
            status = "excluded"
        elif review_state == "confirmed":
            status = "confirmed"
        elif (
            not text
            and source_visible is True
            and fact.get("content_kind") in {"image", "vector", "mixed"}
        ):
            status = "unprocessed"
        elif not text and source_visible is False:
            status = "empty"
        elif not text and source_visible is None:
            status = "unknown"
        elif not text:
            status = "missing"
        elif quality.get("status") in {"needs_review", "unreadable", "unknown"}:
            status = "needs_review"
        else:
            status = "recognized"
        units.append(
            {
                "locator": {"kind": key[0], "page": page, "slide": slide},
                "page": page,
                "slide": slide,
                "unit_id": f"{record['material_id']}|{key[0]}:{key[1]}",
                "source_facts": {
                    "has_text": fact.get("has_text"),
                    "has_visual": fact.get("has_visual"),
                    "has_visible_content": fact.get("has_visible_content"),
                    "content_kind": fact.get("content_kind") or "unknown",
                    "source_known": fact.get("facts_known"),
                },
                "parse_revision": projection.get("parse_revision"),
                "text_revision": effective.get("text_revision"),
                "effective_text_signature": effective.get("effective_text_signature"),
                "current_version": pdf_page_candidates._current_version({
                    "origin": review.get("origin") or (
                        "user_edit" if effective.get("user_edited") else effective.get("origin") or ""
                    ),
                    "published": bool(effective_blocks) and has_published_text, "review_state": review_state,
                    "parse_revision": projection.get("parse_revision"), "text": text,
                    "current_blocks": effective_blocks, "parse_blocks": parse_blocks, "review_blocks": review_blocks,
                }),
                "recovery_manual_body": bool(reviews.get("baseline_user_edited",effective.get("user_edited"))),
                "candidate_summary": None,
                "candidate_reversible": review.get("origin") == "adopted_candidate" and "before_page_adoption" in review,
                "selected_candidate_id": review.get("candidate_id"),
                "exam_attributions": {key: value["attribution"] for key, value in (review.get("exam_decisions") or {}).items() if value.get("attribution")},
                "exam_decisions": {key: value["applied"] for key, value in (review.get("exam_decisions") or {}).items()},
                "exam_decision_history": list(review.get("exam_decision_history") or []),
                "exam_ignored_row_ids": list(review.get("exam_ignored_row_ids") or []),
                "printed_draft": printed_draft,
                "exam_comparison": exam_comparison,
                "review_scope": copy.deepcopy(review.get("review_scope")),
                "scope_coverage": (review.get("review_scope") or {}).get("coverage"),
                "scope_pending": copy.deepcopy((review.get("review_scope") or {}).get("pending") or []),
                "scope_current": scope_current,
                "exam_answer_eligibility": eligibility,
                "exam_confirmed_blocks": copy.deepcopy(review.get("exam_confirmed_blocks") or []),
                "exam_pending_blocks": copy.deepcopy(review.get("exam_pending_blocks") or []),
                "confirmed_text": "\n\n".join(
                    str(row.get("text") or "") for row in review.get("exam_confirmed_blocks") or []
                ),
                "parse_blocks": parse_blocks,
                "current_blocks": effective_blocks,
                "review_blocks": review_blocks,
                "text": text,
                "status": status,
                "repair_marked": _key(page, slide) in active_marks,
                "review_state": review_state,
                "legacy_review": bool(legacy_pages.get(_key(page, slide))),
                "review_revision": _unit_review_revision(review, exam_evidence_digest),
                "origin": str(
                    review.get("origin")
                    or (
                        "user_edit"
                        if effective.get("user_edited")
                        else effective.get("origin") or ""
                    )
                ),
                "auto_quality": {
                    "status": quality.get("status"),
                    "reason": quality.get("reason"),
                    "risk": quality.get("risk"),
                    "review_state": quality.get("review_state"),
                },
                "published": bool(effective_blocks),
                "fact_eligible": not stale_review
                and not legacy_pages.get(_key(page, slide))
                and (
                    review_state == "confirmed"
                    or (
                        review_state != "excluded" and not review.get("adopted_targets")
                        and bool(effective_qualities.get(key, quality).get("fact_eligible"))
                    )
                )
                and (
                    not review.get("review_scope")
                    or (scope_current and bool(review.get("exam_confirmed_blocks")))
                ),
                "index_status": (
                    "confirmed_pending_update"
                    if review_state == "confirmed"
                    else "excluded"
                    if review_state == "excluded"
                    else "published"
                    if effective_blocks
                    else "not_published"
                ),
            }
        )
    return units


def _formula_revision(subject_id: str, record: Mapping[str, Any]) -> str | None:
    from deeptutor.subjects import formula_review

    return formula_review.revision_for_material(subject_id, record)


def document_preview(
    subject_id: str,
    material_id: str,
    *,
    limit: int | None = None,
    cursor: str | None = None,
    page_number: int | None = None,
    include_candidate: bool = False,
    _all_item_units: bool = False,
) -> dict[str, Any]:
    detail, record, _revision = material_reader.get_material(subject_id, material_id)
    if record.get("deleted"):
        raise WorkbenchError(WorkbenchCode.SOURCE_UNAVAILABLE)
    projection = material_reader.source_blocks(subject_id, material_id)
    effective = material_text.resolve_material_text(
        subject_id, material_id, record=record, detail=detail
    )
    reviews = material_reviews(subject_id, material_id, record=record, projection=projection)
    units = _units(subject_id, record, projection=projection, effective=effective)
    from deeptutor.subjects import document_block_selection
    selection = document_block_selection.select(subject_id, record, projection)
    math_catalog = None
    if Path(str(record.get("filename") or "")).suffix.lower() == ".pptx":
        parse_rev = str(projection.get("parse_revision") or "")
        if parse_rev:
            math_catalog = pptx_formula_objects.objects_for_revision(subject_id, material_id, parse_rev)
        else:
            math_catalog = pptx_formula_objects.objects_for_material(subject_id, record)
        if math_catalog:
            by_slide = pptx_formula_objects.objects_by_slide(math_catalog)
            summaries = {row["slide"]: row for row in math_catalog["slides"]}
            for unit in units:
                number = unit.get("slide")
                if number not in summaries:
                    continue
                visible_blocks = unit["review_blocks"] or unit["current_blocks"] or unit["parse_blocks"]
                objects = pptx_formula_objects.align_slide(by_slide.get(number, []), visible_blocks)
                unit["formula_objects"] = {
                    **summaries[number], "matched": sum(o["alignment"] == "matched" for o in objects),
                    "objects": [{k: v for k, v in o.items() if k != "mathml"} for o in objects],
                    "extractor_version": math_catalog["extractor_version"],
                }
    from deeptutor.subjects import document_visual
    regional = {}
    if Path(str(record.get("filename") or "")).suffix.lower() in {".pptx", ".pdf"}:
        for result in document_visual.regional_results(subject_id, record, projection):
            loc = result["locator"]
            regional.setdefault(_key(loc.get("page"), loc.get("slide")), []).append(result)
    for unit in units:
        key = _key(unit["page"], unit["slide"])
        if key in regional:
            used = (reviews.get("pages", {}).get(key) or {}).get("adopted_targets") or []
            unit["regional_candidates"] = [{**r, "adopted": r["target_id"] in used} for r in regional[key]]
    from deeptutor.subjects import material_page_evidence
    candidate_rows = pdf_page_candidates.candidates_for_units(subject_id, record, units, include_versions=True)
    evidence_index = material_page_evidence.index(subject_id, record)
    for unit in units:
        page = unit.get("page")
        row = candidate_rows.get(page) if type(page) is int else None
        if row is None:
            continue
        if row.get("unavailable"):
            unit["candidate_unavailable"] = True
        candidate = row.get("candidate")
        if candidate is not None:
            summary = {
                "candidate_id": candidate["candidate_id"],
                "source_kind": candidate["source_kind"],
                "quality": candidate["quality"],
                "review_required": candidate["review_required"],
                "source_status": candidate["source_status"],
                "ambiguous": bool(row.get("ambiguous")),
                "expected_page_review_revision": unit["review_revision"],
                "risk": candidate["risk"],
                "document_review": candidate["document_review"],
            }
            unit["candidate_summary"] = summary
            if include_candidate and page_number == page:
                unit["candidate"] = {**candidate, **summary}
    version = _digest(
        "document-preview",
        {
            "material_revision": record.get("revision"),
            "source_sha256": record.get("sha256"),
            "parse_revision": projection.get("parse_revision"),
            "effective_signature": effective.get("effective_text_signature"),
            "review_revision": reviews.get("revision"),
            "formula_catalog": pptx_formula_objects.catalog_digest(math_catalog) if math_catalog else None,
            "region_candidates": sorted(r["candidate_id"] for group in regional.values() for r in group),
            "candidates": [(row.get("candidate_summary"), bool(row.get("candidate_unavailable"))) for row in units],
            "exam_receipts": exam_rows.receipt_ids(subject_id, record),
            "printed_drafts": [(unit.get("page"), (unit.get("printed_draft") or {}).get("revision"))
                               for unit in units if unit.get("printed_draft")],
            "archived_readings": evidence_index,
            "page_version_ids": {page: [r["candidate_id"] for r in group.get("versions", [])]
                                 for page, group in candidate_rows.items() if group.get("versions")},
            "marks": [row["page"] for row in units if row.get("repair_marked")],
        },
    )
    page_size = max(1, min(int(limit or 30), 200))
    offset = (
        decode_bound_cursor(cursor, f"document-preview:{material_id}", version) if cursor else 0
    )
    if page_number is not None:
        if cursor or type(page_number) is not int or page_number < 1:
            raise WorkbenchError(WorkbenchCode.INVALID_INPUT, detail="页定位请求非法")
        locator = "slide" if Path(str(record.get("filename") or "")).suffix.lower() == ".pptx" else "page"
        offset = next((index for index, unit in enumerate(units) if unit.get(locator) == page_number), -1)
        if offset < 0:
            raise WorkbenchError(WorkbenchCode.INVALID_INPUT, detail="原件没有这一页")
    page = units if _all_item_units else units[offset : offset + page_size]
    if exam_rows.eligible(record):
        for unit in page:
            unit["exam_rows"] = exam_rows.readings(subject_id, record, unit["page"])
    for unit in page:
        unit_page = unit.get("page")
        unit["formal_published"] = bool(effective.get("formal_published") and unit.get("published"))
        unit["draft_visible"] = bool(unit.get("text") and not unit["formal_published"])
        selected = selection.get(unit_page)
        if selected:
            unit["selection"] = {
                "revision": selected.get("revision"),
                "mode": selected.get("mode"),
                "reason": selected.get("reason"),
                "block_ids": [row.get("id") for row in selected.get("blocks") or []],
                "omitted": selected.get("omitted") or [],
                "candidate_count": len(selected.get("candidate") or []),
                "relations": selected.get("relations") or [],
                "repairs": selected.get("repairs") or [],
            }
        if type(unit_page) is int:
            from deeptutor.subjects import formula_review
            fpage = formula_review.page(subject_id, record, unit_page)
            if fpage:
                unit["formula_review"] = {
                    "page": fpage.get("page"),
                    "formula_review_revision": fpage.get("formula_review_revision"),
                    "line_count": fpage.get("line_count"),
                    "jump_count": fpage.get("jump_count"),
                    "unresolved_count": fpage.get("unresolved_count"),
                    "lines": fpage.get("lines"),
                    "provenance": fpage.get("provenance"),
                }
        live = candidate_rows.get(unit_page, {}).get("versions", [])
        if unit_page in evidence_index or live:
            result = material_page_evidence.for_preview(subject_id, record, unit, live)
            if result:
                unit["recovered_readings"] = result
    next_offset = offset + len(page)
    known = [int(row["page"]) for row in units if row.get("page") is not None]
    facts = _source_facts(subject_id, record)
    total = len(facts) if facts else projection.get("coverage", {}).get("total")
    return {
        "material_id": material_id,
        "filename": record.get("filename"),
        "display_name": (detail.get("presentation") or {}).get("display_name"),
        "material_revision": record.get("revision"),
        "source_sha256": record.get("sha256"),
        "parse_revision": projection.get("parse_revision"),
        "parse_identity": _parse_identity(projection),
        "effective_text_revision": effective.get("text_revision"),
        "effective_text_signature": effective.get("effective_text_signature"),
        "formal_published": bool(effective.get("formal_published")),
        "draft_visible": bool(effective.get("draft_visible")),
        "formula_review_revision": _formula_revision(subject_id, record),
        "review_revision": reviews.get("revision"),
        "origin": effective.get("origin"),
        "user_edited": bool(effective.get("user_edited")),
        "total": total,
        "known_pages": known,
        "preview_version": version,
        "units": page,
        "next_cursor": encode_bound_cursor(f"document-preview:{material_id}", next_offset, version)
        if next_offset < len(units)
        else None,
        "total_units": len(units),
        "limit": page_size,
        "coverage_complete": bool(projection.get("coverage", {}).get("complete")),
        "quality": projection.get("quality"),
        "quality_reason": projection.get("quality_reason"),
        "page_reviews_revision": reviews.get("revision"),
        **({"formula_objects": {
            "available": bool(math_catalog), "extractor_version": (math_catalog or {}).get("extractor_version"),
            "counts": (math_catalog or {}).get("counts") or {},
            "slides": (math_catalog or {}).get("slides") or [],
        }} if Path(str(record.get("filename") or "")).suffix.lower() == ".pptx" else {}),
    }


def _preserve_exam_decisions(
    entry: dict, blocks: Sequence[Mapping[str, Any]], action: str, *, scoped: bool = False,
) -> None:
    """Keep per-row choices across a whole-page operation only when their text
    still has one exact line in the proposed page.  Otherwise fail before any
    state is written, naming the rows that need a per-row decision first.
    """
    decisions = entry.get("exam_decisions") or {}
    if not decisions:
        return
    rebound: dict[str, dict[str, Any]] = {}
    conflicts: list[str] = []
    history = list(entry.get("exam_decision_history") or [])
    at = utc_now()
    for row_id in sorted(decisions):
        decision = dict(decisions[row_id] or {})
        applied = str(decision.get("applied") or "")
        matches = []
        if applied:
            for block in blocks:
                if scoped and block.get("source_block_id") != row_id:
                    continue
                if exam_rows._unique_line(str(block.get("text") or ""), applied):
                    matches.append(block)
        if len(matches) != 1:
            conflicts.append(str(row_id))
            continue
        prior_block_id = decision.get("block_id")
        decision["block_id"] = str(matches[0].get("id") or "")
        rebound[str(row_id)] = decision
        if decision["block_id"] != prior_block_id:
            history.append({
                "action": action,
                "at": at,
                "row_id": str(row_id),
                "from_block_id": prior_block_id,
                "to_block_id": decision["block_id"],
                "applied": applied,
            })
    if conflicts:
        shown = "、".join(conflicts[:5])
        suffix = "等" if len(conflicts) > 5 else ""
        raise WorkbenchError(
            WorkbenchCode.REVISION_CONFLICT,
            detail=f"整页操作无法安全保留第 {shown} 行的决定{suffix}；请先逐行撤销或保留对应文字，原状态未更改。",
        )
    entry["exam_decisions"] = rebound
    if history:
        entry["exam_decision_history"] = history[-100:]


def _check_exam_revoke_snapshot(entry: Mapping[str, Any], previous: Mapping[str, Any] | None) -> None:
    # Rebinding during page adoption only changes a decision's host block.
    # A later row edit or removal is an independent user action.
    def decisions(value):
        return {
            row_id: {key: item for key, item in row.items() if key != "block_id"}
            for row_id, row in ((value or {}).get("exam_decisions") or {}).items()
        }

    if (decisions(entry) != decisions(previous)
            or (entry.get("exam_ignored_row_ids") or []) != ((previous or {}).get("exam_ignored_row_ids") or [])):
        raise WorkbenchError(
            WorkbenchCode.REVISION_CONFLICT,
            detail="整页操作无法安全保留采用候选后修改的试卷行。请先处理这些行，原状态未更改。",
        )


def review_page(
    subject_id: str,
    material_id: str,
    *,
    request_id: str,
    expected_material_revision: str,
    expected_source_sha256: str,
    expected_parse_revision: str | None,
    expected_effective_text_signature: str,
    locator: Mapping[str, Any],
    action: str,
    blocks: Sequence[Mapping[str, Any]] | None = None,
    candidate_id: str | None = None,
    expected_page_review_revision: str | None = None,
    exam_text: str | None = None,
    exam_attribution: dict | None = None,
    replace_row_id: str | None = None,
    accept_partial: bool = False,
) -> dict[str, Any]:
    from deeptutor.subjects.workbench_contracts import require_uuid4

    request_id = require_uuid4(request_id)
    digest = _digest(
        "review_page",
        {
            "material_id": material_id,
            "material_revision": expected_material_revision,
            "source_sha256": expected_source_sha256,
            "parse_revision": expected_parse_revision,
            "effective": expected_effective_text_signature,
            "locator": dict(locator),
            "action": action,
            "blocks": [dict(row) for row in blocks or []],
            "accept_partial": bool(accept_partial),
            **({"exam_text": exam_text} if exam_text is not None else {}),
            **({"exam_attribution": exam_attribution} if exam_attribution is not None else {}),
            **({"replace_row_id": replace_row_id} if replace_row_id is not None else {}),
            **({"candidate_id": candidate_id} if candidate_id is not None else {}),
            **({"expected_page_review_revision": expected_page_review_revision}
               if candidate_id is not None or expected_page_review_revision is not None else {}),
        },
    )
    if (exam_text is not None or exam_attribution is not None) and action != "edit_exam_row":
        raise WorkbenchError(WorkbenchCode.INVALID_INPUT, detail="本动作不接受替换文字。")
    if action == "adopt_region" or action in EXAM_ROW_ACTIONS:
        if not candidate_id or not isinstance(expected_page_review_revision, str) or blocks:
            raise WorkbenchError(WorkbenchCode.INVALID_INPUT, detail="请重新打开区域候选并核对当前正文。")
        if action == "replace_exam_row" and (not isinstance(replace_row_id, str) or not replace_row_id):
            raise WorkbenchError(WorkbenchCode.INVALID_INPUT, detail="请选择要替换的已采用读法。")
        if action != "replace_exam_row" and replace_row_id is not None:
            raise WorkbenchError(WorkbenchCode.INVALID_INPUT, detail="本动作不接受替换行。")
    elif action == "confirm" and expected_page_review_revision is not None:
        # P2-B: an exam page may confirm against its current page-review
        # version without pretending that version belongs to a page candidate.
        if candidate_id is not None or not isinstance(expected_page_review_revision, str):
            raise WorkbenchError(WorkbenchCode.INVALID_INPUT, detail="页复核版本或候选信息非法")
    elif action in {"adopt_candidate","revoke_candidate"} or candidate_id is not None or expected_page_review_revision is not None:
        if (action not in {"adopt_candidate", "revoke_candidate", "edit_and_confirm"} or not candidate_id
                or not isinstance(expected_page_review_revision, str)
                or set(locator) != {"page"} or type(locator["page"]) is not int):
            raise WorkbenchError(WorkbenchCode.INVALID_INPUT, detail="请打开该页的识别结果，再核对并保存")
    prior = material_text._lookup(subject_id, request_id, digest)
    if prior is not None:
        return {**prior, "duplicate": True}
    if action not in {"confirm", "edit_and_confirm", "exclude", "adopt_candidate", "adopt_region", "revoke_candidate"} | EXAM_ROW_ACTIONS:
        raise WorkbenchError(WorkbenchCode.INVALID_INPUT, detail="未知的页复核动作")
    page = locator.get("page")
    slide = locator.get("slide")
    if type(page) is not int and type(slide) is not int:
        raise WorkbenchError(WorkbenchCode.INVALID_INPUT, detail="页定位必须是物理页码")
    if type(page) is int and type(slide) is int:
        raise WorkbenchError(WorkbenchCode.INVALID_INPUT, detail="页和幻灯片不能同时定位")
    with _transaction(subject_id):
        inside = material_text._lookup(subject_id, request_id, digest)
        if inside is not None:
            return {**inside, "duplicate": True}
        _detail, record, _rev = material_reader.get_material(subject_id, material_id)
        if record.get("deleted"):
            raise WorkbenchError(WorkbenchCode.MATERIAL_NOT_FOUND)
        if str(record.get("revision") or "") != expected_material_revision:
            raise WorkbenchError(WorkbenchCode.REVISION_CONFLICT)
        if str(record.get("sha256") or "") != expected_source_sha256:
            raise WorkbenchError(WorkbenchCode.SOURCE_CHANGED)
        projection = material_reader.source_blocks(subject_id, material_id)
        if projection.get("parse_revision") != expected_parse_revision:
            raise WorkbenchError(WorkbenchCode.REVISION_CONFLICT)
        effective = material_text.resolve_material_text(subject_id, material_id, record=record)
        if (
            str(effective.get("effective_text_signature") or "")
            != expected_effective_text_signature
        ):
            raise WorkbenchError(WorkbenchCode.REVISION_CONFLICT)
        from deeptutor.subjects import formula_review

        if formula_review.requires_guard(subject_id, record):
            raise WorkbenchError(WorkbenchCode.FORMULA_REVIEW_REQUIRED)
        current_units = _units(subject_id, record, projection=projection, effective=effective)
        unit = next(
            (row for row in current_units if row["page"] == page and row["slide"] == slide), None
        )
        if unit is None:
            raise WorkbenchError(WorkbenchCode.INVALID_INPUT, detail="页码不在原件的物理页范围")
        facts = unit["source_facts"]
        if facts.get("source_known") is not True:
            raise WorkbenchError(
                WorkbenchCode.INVALID_INPUT, detail="原件页内容无法核验，请检查原件后重试"
            )
        candidate_row = None
        candidate_bundle: dict[str, Any] = {}
        if action != "adopt_region" and action not in EXAM_ROW_ACTIONS and action != "revoke_candidate" and (candidate_id is not None or action == "adopt_candidate"):
            if not candidate_id:
                raise WorkbenchError(WorkbenchCode.INVALID_INPUT, detail="采用候选需要 candidate_id")
            candidate_map = pdf_page_candidates.candidates_for_units(subject_id, record, current_units, include_versions=True)
            candidate_bundle = candidate_map.get(page) or {}
            candidate_row = candidate_bundle.get("candidate")
            from deeptutor.subjects import material_page_evidence
            if str(candidate_id).startswith("supplement:"):
                material_page_evidence.verify_source(subject_id, record)
                candidate_row = material_page_evidence.adopt_supplement(subject_id, record, unit,
                                               candidate_bundle.get("versions", []), candidate_id)
            elif str(candidate_id).startswith("archive:"):
                material_page_evidence.verify_source(subject_id, record)
                candidate_row = material_page_evidence.adoptable(subject_id, record, page, candidate_id)
            elif candidate_row is None or candidate_row["candidate_id"] != candidate_id:
                candidate_row = next((row for row in candidate_bundle.get("versions", [])
                                      if row["candidate_id"] == candidate_id), None)
            if candidate_bundle.get("ambiguous") and candidate_row and candidate_row.get("candidate_id") == (candidate_bundle.get("candidate") or {}).get("candidate_id"):
                raise WorkbenchError(WorkbenchCode.REVISION_CONFLICT, detail="这一页有多个无法排序的识别候选，请刷新核对")
            if candidate_row is None or str(candidate_row.get("candidate_id")) != str(candidate_id):
                raise WorkbenchError(WorkbenchCode.REVISION_CONFLICT, detail="识别候选已变化，请刷新后重试")
            if candidate_row["document_review"]:
                raise WorkbenchError(WorkbenchCode.INVALID_INPUT, detail="请在文档识别面板核对整份资料的警告")
            if action == "adopt_candidate" and candidate_row.get("risk") == "error":
                raise WorkbenchError(WorkbenchCode.INVALID_INPUT, detail="候选仍有阻断级识别错误，请编辑后确认")
        old_state = read_state(subject_id)
        active = material_reviews(subject_id, material_id, record=record, projection=projection)
        pointer = material_text.read_state(subject_id)["materials"].get(material_id)
        if active.get("pages"):
            material_row = active
        else:
            from deeptutor.subjects.learning.initial_publication import _eligible

            baseline = (
                effective["blocks"]
                if pointer and material_text._pointer_matches(pointer, record)
                else _eligible(material_id, projection, subject_id=subject_id, record=record)[0]
            )
            material_row = {
                "pages": {
                    key: {**value, "review_state": "unreviewed"}
                    for key, value in active.get("legacy_pages", {}).items()
                },
                "baseline_blocks": [_versioned_block(row) for row in baseline],
                "baseline_user_edited": bool(active.get("baseline_user_edited",effective.get("user_edited"))),
            }
        pages = dict(material_row.get("pages") or {})
        entry = dict(pages.get(_key(page, slide)) or {})
        if expected_page_review_revision is not None:
            if unit["review_revision"] != expected_page_review_revision:
                raise WorkbenchError(WorkbenchCode.REVISION_CONFLICT, detail="页复核版本已变化，请刷新后重试")
        comparison = unit.get("exam_comparison") or {}
        scoped_exam = page is not None and exam_rows.eligible(record) and bool(
            comparison.get("rows") or unit.get("printed_draft") or entry.get("review_scope")
        )
        current_text = str(unit.get("text") or "")
        if action == "confirm":
            if not current_text.strip() or unit.get("status") in {
                "empty",
                "unprocessed",
                "missing",
                "unknown",
            }:
                raise WorkbenchError(
                    WorkbenchCode.INVALID_INPUT, detail="这一页没有可确认的识别正文"
                )
            if unit.get("auto_quality", {}).get("risk") == "error" and not entry.get("blocks"):
                raise WorkbenchError(
                    WorkbenchCode.INVALID_INPUT, detail="这一页仍有文字识别错误，请修改后确认"
                )
            entry.update(
                {
                    "review_state": "confirmed",
                    "text": current_text,
                    "origin": entry.get("origin") or unit.get("origin") or "parser",
                    "blocks": entry.get("blocks")
                    or unit["review_blocks"]
                    or unit["current_blocks"]
                    or unit["parse_blocks"],
                }
            )
        elif action == "exclude":
            entry.update(
                {
                    "review_state": "excluded",
                    "text": current_text,
                    "origin": entry.get("origin") or unit.get("origin") or "parser",
                    "blocks": entry.get("blocks")
                    or unit["review_blocks"]
                    or unit["current_blocks"]
                    or unit["parse_blocks"],
                }
            )
        elif action in EXAM_ROW_ACTIONS:
            from deeptutor.subjects import document_recognition
            document_recognition._verify_source(subject_id, record)
            chosen = next((r for r in exam_rows.readings(subject_id, record, page) if r["id"] == candidate_id), None)
            if not chosen:
                raise WorkbenchError(WorkbenchCode.REVISION_CONFLICT, detail="本行依据已变化，请重新打开原页。")
            decisions = entry.get("exam_decisions") or {}
            ignored = set(entry.get("exam_ignored_row_ids") or [])
            if action not in EXAM_RELEVANCE_ACTIONS and chosen["id"] in ignored:
                raise WorkbenchError(
                    WorkbenchCode.REVISION_CONFLICT,
                    detail="这条试卷行已标记为不采用，请先恢复待核状态。",
                )
            verified_peers = {
                value for group in comparison.get("groups") or []
                if group.get("confidence") == "verified" and chosen["id"] in group.get("row_ids", [])
                for value in group["row_ids"] if value != chosen["id"]
            }
            adopted_peers = verified_peers & decisions.keys()
            if action == "replace_exam_row":
                if adopted_peers != {replace_row_id}:
                    raise WorkbenchError(
                        WorkbenchCode.REVISION_CONFLICT,
                        detail="无法唯一替换这条已采用的试卷读法；请分别核对后再替换。",
                    )
            elif action in {"adopt_exam_row", "edit_exam_row"} and adopted_peers and chosen["id"] not in decisions:
                raise WorkbenchError(
                    WorkbenchCode.REVISION_CONFLICT,
                    detail="这条试卷行已有采用的读法，请使用替换操作。"
                )
            if entry.get("review_scope"):
                entry["blocks"] = [
                    row for row in entry.get("blocks") or [] if not exam_rows.pending_block(row)
                ]
                unit = {
                    **unit,
                    "current_blocks": [row for row in unit["current_blocks"] if not exam_rows.pending_block(row)],
                }
            if action in EXAM_RELEVANCE_ACTIONS:
                if action == "ignore_exam_row":
                    if chosen["id"] in decisions or chosen["id"] in ignored:
                        raise WorkbenchError(
                            WorkbenchCode.REVISION_CONFLICT,
                            detail="这条试卷行已采用或已排除；请检查当前行决定。",
                        )
                    ignored.add(chosen["id"])
                else:
                    if chosen["id"] not in ignored:
                        raise WorkbenchError(WorkbenchCode.REVISION_CONFLICT)
                    ignored.remove(chosen["id"])
                retained = entry.get("blocks") or unit["current_blocks"] or unit["parse_blocks"]
                entry.update(
                    exam_row_review=True, exam_ignored_row_ids=sorted(ignored),
                    blocks=retained, text="\n\n".join(str(row.get("text") or "") for row in retained),
                )
            else:
                exam_rows.decide(entry, unit, chosen, action, exam_text, exam_attribution,
                                 replace_row_id=replace_row_id)
            # A saved row decision is not a page confirmation.  Any range that
            # included the old evidence is no longer current.
            entry["review_scope"] = None
            entry.pop("exam_confirmed_blocks", None)
            entry.pop("exam_pending_blocks", None)
            entry["review_state"] = "unreviewed"
        elif action == "adopt_region":
            if scoped_exam:
                raise WorkbenchError(
                    WorkbenchCode.REVISION_CONFLICT,
                    detail="本页有逐行试卷证据，请逐行核对区域读法后确认。",
                )
            from deeptutor.subjects import document_visual
            choices = document_visual.regional_results(subject_id, record, projection)
            chosen = next((r for r in choices if r["candidate_id"] == candidate_id and r["locator"] == locator), None)
            if (not chosen or chosen["status"] != "success" or not chosen["text"]
                    or entry.get("review_state") == "excluded" or chosen["target_id"] in entry.get("adopted_targets", [])):
                raise WorkbenchError(WorkbenchCode.REVISION_CONFLICT, detail="此区域已采用、已变化或所在页已排除。")
            document_visual._result_image(subject_id, chosen["job_id"], chosen)
            if sum(len(b["text"]) for b in (entry.get("blocks") or unit["current_blocks"] or unit["parse_blocks"])) + len(chosen["text"]) > material_text.MAX_CODEPOINTS:
                raise WorkbenchError(WorkbenchCode.INVALID_INPUT, detail="本页累计正文已达到长度上限。")
            page_blocks = list(entry.get("blocks") or unit["current_blocks"] or unit["parse_blocks"])
            extra = _validated_blocks([{"text": chosen["text"]}], page=page, slide=slide)[0]
            extra["id"] = chosen["target_id"]
            # Only replace blocks where identity AND text are still exact. Separate
            # supplementary text keeps ambiguous geometry and prior manual edits intact.
            ids = set(chosen["replaced_block_ids"] or [])
            base = document_visual._base_document(subject_id, material_id, chosen["base_parse_revision"], record)
            if base["artifact_sha256"] != chosen["base_artifact_sha256"]:
                raise WorkbenchError(WorkbenchCode.REVISION_CONFLICT)
            matches = set()
            if ids and not entry.get("blocks") and not effective.get("user_edited"):
                for block in base["blocks"]:
                    if block["block_id"] not in ids:
                        continue
                    aliases = {block["block_id"], *block.get("source_block_ids", [])}
                    positions = [i for i, b in enumerate(page_blocks)
                                 if b.get("id") in aliases and b["text"] == block["text"]]
                    if len(positions) != 1 or positions[0] in matches:
                        matches.clear()
                        break
                    matches.add(positions[0])
            if ids and len(matches) == len(ids):
                first = min(matches)
                page_blocks = [b for i,b in enumerate(page_blocks) if i not in matches]
                page_blocks.insert(first, extra)
            else:
                page_blocks.append(extra)
            entry.update(text="\n\n".join(b["text"] for b in page_blocks), blocks=page_blocks,
                         adopted_targets=[*entry.get("adopted_targets", []), chosen["target_id"]],
                         review_state="confirmed" if entry.get("review_state") == "confirmed" else "unreviewed",
                         origin="region_review")
        elif action == "revoke_candidate":
            if (entry.get("origin") != "adopted_candidate" or entry.get("candidate_id") != candidate_id
                    or "before_page_adoption" not in entry):
                raise WorkbenchError(WorkbenchCode.REVISION_CONFLICT, detail="此页已更改，请刷新后核对。")
            previous_decision = entry["before_page_adoption"]
            _check_exam_revoke_snapshot(entry, previous_decision)
            entry = copy.deepcopy(previous_decision or {"review_state":"unreviewed","text":""})
            restored_scope = entry.get("review_scope")
            if restored_scope and exam_scope_is_current(
                subject_id, record, page, entry, projection=projection,
                effective={**effective, "text_revision": restored_scope["text_revision"]},
            ):
                # The restored, verified scope was sealed against the pre-adoption
                # text revision. Admit its content when composing the undo revision.
                restored_scope["text_revision"] = effective.get("text_revision")
        elif action == "adopt_candidate":
            previous_decision = {k:v for k,v in entry.items() if k != "before_page_adoption"}
            entry["before_page_adoption"] = previous_decision
            if blocks:
                raise WorkbenchError(WorkbenchCode.INVALID_INPUT, detail="采用候选不接受客户端正文")
            page_blocks = [dict(row) for row in candidate_row.get("blocks") or []]
            if not page_blocks:
                raise WorkbenchError(WorkbenchCode.INVALID_INPUT, detail="识别候选没有可采用的正文")
            if not scoped_exam:
                _preserve_exam_decisions(entry, page_blocks, action)
            entry.update({
                "review_state": "confirmed",
                "text": str(candidate_row.get("text") or "\n\n".join(str(row.get("text") or "") for row in page_blocks)),
                "origin": "adopted_candidate",
                "blocks": page_blocks,
                "candidate_id": str(candidate_row["candidate_id"]),
                "candidate_source_kind": str(candidate_row.get("source_kind") or ""),
                "candidate_generation": str(candidate_row.get("generation") or ""),
                "candidate_source_sha256": str(candidate_row.get("source_sha256") or ""),
                "candidate_blocks_sha256": str(candidate_row.get("blocks_sha256") or ""),
            })
        else:
            page_blocks = _validated_blocks(blocks, page=page, slide=slide)
            if not scoped_exam:
                _preserve_exam_decisions(entry, page_blocks, action)
            entry.update(
                {
                    "review_state": "confirmed",
                    "text": "\n\n".join(row["text"] for row in page_blocks),
                    "origin": "user_edit",
                    "blocks": page_blocks,
                }
            )
            if candidate_row is not None:
                entry.update({
                    "candidate_id": str(candidate_row["candidate_id"]),
                    "candidate_source_kind": str(candidate_row.get("source_kind") or ""),
                    "candidate_generation": str(candidate_row.get("generation") or ""),
                    "candidate_source_sha256": str(candidate_row.get("source_sha256") or ""),
                    "candidate_blocks_sha256": str(candidate_row.get("blocks_sha256") or ""),
                })
        if action == "adopt_candidate" and candidate_row.get("supported_spans"):
            entry.update(review_state="unreviewed", supplement_evidence=candidate_row["supported_spans"],
                         adopted_targets=[*entry.get("adopted_targets", []), candidate_id])
        if scoped_exam and action in {"confirm", "edit_and_confirm", "adopt_candidate"}:
            scope = _exam_scope(
                subject_id, record, page, unit, entry, accept_partial=bool(accept_partial)
            )
            formal = _exam_formal_blocks(page, unit, entry, scope)
            pending_blocks = _exam_pending_blocks(page, scope)
            if action != "confirm":
                # An entire-page operation may regroup verified prose, but must not
                # import unverified OCR or pasted handwriting as confirmed content.
                def body_text(rows):
                    return " ".join(" ".join(row["text"] for row in rows).split())

                proposed = body_text(page_blocks)
                old_pending = unit.get("exam_pending_blocks") or []
                allowed_texts = {body_text(formal)}
                if old_pending and unit.get("scope_current"):
                    allowed_texts.add(body_text(formal + old_pending))
                if proposed not in allowed_texts:
                    raise WorkbenchError(
                        WorkbenchCode.REVISION_CONFLICT,
                        detail=(
                            "整页操作无法安全保留已核实的试卷正文，可能包含未经逐行核对的内容。"
                            "请逐行采用或修改后再确认，原状态未更改。"
                        ),
                    )
            _preserve_exam_decisions(entry, formal, action, scoped=True)
            scope["evidence_digest"] = _current_exam_evidence_digest(
                comparison, unit.get("printed_draft") or {}, entry, page,
            )
            entry["review_scope"] = scope
            entry["exam_confirmed_blocks"] = formal
            entry["exam_pending_blocks"] = pending_blocks
            entry["blocks"] = formal + pending_blocks
            entry["text"] = "\n\n".join(str(row.get("text") or "") for row in entry["blocks"])
            entry["review_state"] = "confirmed"
            if entry.get("origin") != "adopted_candidate":
                entry["origin"] = "exam_scope"
        if entry.get("review_state") == "excluded":
            entry["review_scope"] = None
            entry.pop("exam_confirmed_blocks", None)
            entry.pop("exam_pending_blocks", None)
        entry["review_revision"] = (
            "pgrev_"
            + hashlib.sha256(
                json.dumps(
                    {**entry, "material_id": material_id}, ensure_ascii=False, sort_keys=True
                ).encode()
            ).hexdigest()[:24]
        )
        entry["updated_at"] = utc_now()
        if action == "revoke_candidate" and not previous_decision:
            pages.pop(_key(page, slide),None)
        else:
            pages[_key(page, slide)] = entry
        material_row.update(
            {
                "source_sha256": record.get("sha256"),
                "material_revision": record.get("revision"),
                "parse_revision": projection.get("parse_revision"),
                "parse_identity": _parse_identity(projection),
                "review_base": _review_base(projection),
                "pages": pages,
                "text_revision": effective.get("text_revision"),
            }
        )
        chosen = _review_blocks(material_row, projection=projection, effective=effective,
                                include_supplements=True, subject_id=subject_id, record=record)
        normalized = []
        for row in chosen:
            block = _versioned_block(row)
            if row.get("origin") == "user_edit":
                block.update(
                    mapping="user_edited_unlocated", quality_status="user_edited", quality_reason=""
                )
            normalized.append(block)
        stored = material_text._new_user_revision(
            subject_id=subject_id, record=record, auto=effective, base=effective, blocks=normalized
        )
        if not material_text.TEXT_REVISION_RE.fullmatch(
            str(stored.get("base_text_revision") or "")
        ):
            stored["base_text_revision"] = None
        material_text._write_revision(subject_id, stored)
        # The scope binds the new immutable text revision, not the revision
        # that was current while the user was reviewing the page.
        for page_entry in pages.values():
            if not isinstance(page_entry, dict):
                continue
            scope = page_entry.get("review_scope")
            if not isinstance(scope, dict) or page_entry.get("review_state") != "confirmed":
                continue
            # A new immutable revision is written for the whole material.  It
            # keeps every unaffected confirmed page, so carry those page
            # scopes onto the new revision rather than staling them.
            scope["text_revision"] = stored["text_revision"]
            scope["scope_id"] = "scope_" + _digest(
                scope.get("evidence_digest"), stored["text_revision"]
            )[:24]
        states = material_text.read_state(subject_id)
        states["materials"][material_id] = material_text._pointer(
            text_revision=stored["text_revision"],
            signature="pending",
            material_revision=record["revision"],
            source_sha256=record["sha256"],
        )
        material_text._write_state(subject_id, states["materials"])
        material_row["text_revision"] = stored["text_revision"]
        old_state["materials"][material_id] = material_row
        new_state = _write_state(subject_id, old_state)
        effective = material_text.resolve_material_text(subject_id, material_id, record=record)
        states["materials"][material_id]["effective_text_signature"] = effective[
            "effective_text_signature"
        ]
        material_text._write_state(subject_id, states["materials"])
        result = {
            "material_id": material_id,
            "material_revision": record.get("revision"),
            "source_sha256": record.get("sha256"),
            "parse_revision": projection.get("parse_revision"),
            "effective_text_revision": effective.get("text_revision"),
            "effective_text_signature": effective.get("effective_text_signature"),
            "review_revision": new_state["revision"],
            "page_review_revision": _unit_review_revision(
                entry,
                _current_exam_evidence_digest(comparison, unit.get("printed_draft") or {}, entry, page)
                if scoped_exam else None,
            ),
            "locator": {"page": page, "slide": slide},
            "action": action,
            "status": entry["review_state"],
            **({"selected_candidate_id": candidate_id} if candidate_row is not None else {}),
            "page_text": entry["text"],
            "fact_eligible": entry["review_state"] == "confirmed" and (
                not entry.get("review_scope") or bool(entry.get("exam_confirmed_blocks"))
            ),
            "index_status": "pending_update" if action != "exclude" else "excluded",
            "review_scope": copy.deepcopy(entry.get("review_scope")),
            "scope_coverage": (entry.get("review_scope") or {}).get("coverage"),
            "pending": copy.deepcopy((entry.get("review_scope") or {}).get("pending") or []),
            "accept_partial": bool(accept_partial),
            "duplicate": False,
        }
        material_text._remember(subject_id, request_id, digest, result)
    material_text._invalidate_indexes(subject_id, [record])
    return result


def index_page_blocks(
    subject_id: str,
    record: Mapping[str, Any],
    *,
    projection: Mapping[str, Any],
    effective: Mapping[str, Any],
    has_pointer: bool,
) -> list[dict[str, Any]] | None:
    """Page-gated index input; ``None`` means no page decisions exist.

    With an existing text pointer, the already-published blocks retain their
    historical meaning and only explicit exclusions/confirmations alter them.
    Without a pointer, only pages the user confirmed are admitted; confirming
    one page cannot admit its unconfirmed neighbours.
    """

    from deeptutor.subjects import courseware_drafts
    if courseware_drafts.eligible(record):
        result = courseware_drafts.index_override(subject_id, record, effective)
        if result is not None:
            return result

    if record.get("representation") == "lecture_signals":
        from deeptutor.subjects import lesson_signal_publication
        if not lesson_signal_publication.is_current(subject_id, record):
            return []
        return list(effective.get("blocks") or [])
    if record.get("representation") == "cleaned_transcript":
        from deeptutor.subjects import lecture_projection
        if not lecture_projection.is_current(subject_id, record):
            candidates = (effective if has_pointer else projection).get("blocks") or []
            fragments = lecture_projection.surviving_fragments(subject_id, record)
            return [b for b in candidates if str(b.get("text") or "").strip() and all(any(piece in text for text in fragments) for piece in str(b["text"]).split("\n\n") if piece.strip())]

    reviews = material_reviews(
        subject_id, str(record["material_id"]), record=record, projection=projection
    )
    if not reviews.get("pages"):
        if not has_pointer and material_text.needs_textbook_confirmation(record, effective):
            return []
        old = material_reviews(subject_id, str(record["material_id"]))
        if reviews.get("stale") and old.get("text_revision") == effective.get("text_revision"):
            return []
        return None
    return _review_blocks(reviews, projection=projection, effective=effective,
                          subject_id=subject_id, record=record)


def _review_blocks(reviews, *, projection, effective, include_supplements=False,
                   subject_id=None, record=None):
    pages = reviews.get("pages") or {}
    baseline = [dict(row) for row in reviews.get("baseline_blocks") or []]
    out = [row for row in baseline if _key(*_locator(row)) not in pages]
    for key, review in pages.items():
        if (review.get("review_scope") and subject_id and record
                and key.startswith("page:")):
            page = int(key.split(":")[1])
            if not exam_scope_is_current(
                subject_id, record, page, review, projection=projection, effective=effective
            ):
                continue
        if review.get("exam_row_review") and review.get("review_state") == "unreviewed":
            if include_supplements:
                out.extend(dict(row) for row in review.get("blocks") or [])
            else:
                base = [b for b in baseline if _key(*_locator(b)) == key]
                out.extend(exam_rows.project_decisions(base, review))
            continue
        if review.get("review_state") != "confirmed" and not (include_supplements and
                review.get("review_state") == "unreviewed" and review.get("adopted_targets")):
            continue
        out.extend(dict(row) for row in review.get("blocks") or [])
    return sorted(
        out, key=lambda row: (row.get("page") is None, row.get("page") or row.get("slide") or 0)
    )


def exam_pending_hints(subject_id: str, material_ids=None) -> list[dict[str, Any]]:
    """Bounded, page-level review hints for partially confirmed exam pages."""
    from deeptutor.subjects import material_catalog, material_reader

    wanted = {str(value) for value in material_ids or []}
    try:
        records, _revision, _legacy = material_catalog.effective_materials(subject_id, include_deleted=False)
    except Exception:
        return []
    hints: list[dict[str, Any]] = []
    for record in records:
        mid = str(record.get("material_id") or "")
        if wanted and mid not in wanted:
            continue
        try:
            raw_reviews = material_reviews(subject_id, mid)
            raw_pages = raw_reviews.get("pages") or {}
            if not any(
                isinstance(entry, Mapping)
                and entry.get("review_state") == "confirmed"
                and (entry.get("review_scope") or {}).get("coverage") == "partial"
                for entry in raw_pages.values()
            ):
                continue
            projection = material_reader.source_blocks(subject_id, mid)
            reviews = material_reviews(subject_id, mid, record=record, projection=projection)
        except Exception:
            continue
        for key, entry in sorted((reviews.get("pages") or {}).items()):
            scope = entry.get("review_scope") or {}
            if entry.get("review_state") != "confirmed" or scope.get("coverage") != "partial":
                continue
            if not key.startswith("page:"):
                continue
            page = int(key.split(":")[1])
            if not exam_scope_is_current(subject_id, record, page, entry, projection=projection):
                continue
            for item in (scope.get("pending") or [])[:40]:
                hints.append({
                    "material_id": mid,
                    "filename": str(record.get("filename") or ""),
                    "page": page,
                    "scope_id": scope.get("scope_id"),
                    "precision": item.get("precision") or "page",
                    "reason": item.get("reason"),
                    "row_id": item.get("row_id"),
                    "layout_block_id": item.get("layout_block_id"),
                    "bbox": item.get("bbox"),
                    "text": str(item.get("text") or "")[:500],
                    "source_sha256": record.get("sha256"),
                    "url": f"/api/v1/subjects/{subject_id}/materials/{mid}/file#page={page}",
                })
        if len(hints) >= 200:
            break
    return hints[:200]


def item_document_preview(
    subject_id: str,
    item_id: str,
    *,
    limit: int | None = None,
    cursor: str | None = None,
) -> dict[str, Any]:
    """Full physical-unit view across an item's members in authoritative order."""

    from deeptutor.subjects import material_presentation

    meta = material_presentation.read_meta(subject_id)
    item = next((row for row in meta.get("items") or [] if row.get("item_id") == item_id), None)
    if item is None:
        raise WorkbenchError(WorkbenchCode.MATERIAL_NOT_FOUND)
    rows: list[dict[str, Any]] = []
    members: list[dict[str, Any]] = []
    for member in item.get("members") or []:
        mid = str(member.get("material_id") or "")
        try:
            preview = document_preview(subject_id, mid, _all_item_units=True)
        except WorkbenchError:
            members.append({"material_id": mid, "status": "missing", "units": 0})
            continue
        members.append(
            {
                "material_id": mid,
                "filename": preview["filename"],
                "material_revision": preview["material_revision"],
                "source_sha256": preview["source_sha256"],
                "review_revision": preview["review_revision"],
                "parse_revision": preview["parse_revision"],
                "parse_identity": preview["parse_identity"],
                "preview_version": preview["preview_version"],
                "effective_text_revision": preview["effective_text_revision"],
                "effective_text_signature": preview["effective_text_signature"],
                "total": preview["total"],
                "units": preview["total_units"],
            }
        )
        for unit in preview["units"]:
            rows.append(
                {
                    **unit,
                    "member_material_id": mid,
                    "member_filename": preview["display_name"] or preview["filename"],
                    "unit_id": f"{mid}|{unit['locator']['kind']}:{unit['page'] if unit['page'] is not None else unit['slide']}",
                }
            )
    version = _digest(
        "item-document-preview",
        {
            "item_id": item_id,
            "item_revision": item.get("revision"),
            "members": members,
        },
    )
    size = max(1, min(int(limit or 30), 200))
    offset = (
        decode_bound_cursor(cursor, f"item-document-preview:{item_id}", version) if cursor else 0
    )
    selected = rows[offset : offset + size]
    next_offset = offset + len(selected)
    return {
        "item_id": item_id,
        "item_revision": item.get("revision"),
        "preview_version": version,
        "members": members,
        "units": selected,
        "total_units": len(rows),
        "next_cursor": encode_bound_cursor(f"item-document-preview:{item_id}", next_offset, version)
        if next_offset < len(rows)
        else None,
    }


def annotate_effective(subject_id, record, effective):
    """Project page review onto the shared C03 gate without changing auto evidence."""
    from deeptutor.subjects.learning import quality_policy

    raw = material_reviews(subject_id, str(record["material_id"]))
    if not raw.get("pages"):
        return effective
    projection = material_reader.source_blocks(subject_id, str(record["material_id"]))
    active = material_reviews(
        subject_id, str(record["material_id"]), record=record, projection=projection
    )
    raw = material_reviews(subject_id, str(record["material_id"]))
    stale = active.get("stale") and raw.get("text_revision") == effective.get("text_revision")
    if not active.get("pages") and not stale:
        return effective
    rows = [dict(row) for row in effective.get("quality_pages") or []]
    by_key = {_key(*_locator(row)): row for row in rows}
    for key, review in active.get("pages", {}).items():
        if key not in by_key:
            locator_kind, number = key.split(":")
            by_key[key] = {locator_kind: int(number)}
        row = by_key[key]
        excluded = review.get("review_state") == "excluded"
        row.update(
            status="needs_review",
            reason="" if not excluded else "user_excluded",
            reasons=[],
            review_state="rejected" if excluded else "accepted",
            empty=False,
            has_visual_content=False,
            has_image_content=False,
            has_substantial_vector=False,
            validity="current",
        )
    if stale:
        for row in by_key.values():
            row.update(status="unknown", reason="quality_unmeasured", review_state="unreviewed")
    pages = quality_policy.annotate_legacy_pages(list(by_key.values()))
    return {
        **effective,
        "quality_pages": pages,
        "quality_summary": material_reader._quality_summary(pages),
    }
