"""Wrong-book ↔ source-question sidecar links (SUB-R3).

The historical ``wrong_book.json`` remains authoritative for the learner's
attempts and status.  This file only stores an optional pointer to a published
study question, concept ids and anchors.  Creating a link never appends an
attempt and never changes mastery/status/error classification.
"""

from __future__ import annotations

from functools import wraps
from pathlib import Path
from typing import Any, Mapping, Sequence

from deeptutor.subjects import (
    json_store,
    knowledge_points,
    material_catalog,
    source_anchors,
    store,
    study_relations,
    subject_operations,
    workbench_transactions,
    wrong_book,
)
from deeptutor.subjects.workbench_contracts import (
    new_revision,
    require_revision,
    require_uuid4,
    utc_now,
)
from deeptutor.subjects.workbench_errors import WorkbenchCode, WorkbenchError

LINKS_NAME = "question_links.json"
REQUESTS_NAME = "question_links_requests.json"
SCHEMA_VERSION = 1


def _mutating_links(function):
    @wraps(function)
    def run(subject_id, *args, **kwargs):
        with subject_operations.acquire_activity(subject_id, kind="question-link"):
            with json_store.json_transaction(store.subject_dir(subject_id)):
                with workbench_transactions.rollback_files([
                    links_path(subject_id), requests_path(subject_id),
                    store.subject_data_path(subject_id, wrong_book.WRONG_BOOK_NAME),
                ]):
                    return function(subject_id, *args, **kwargs)
    return run


def _invalid(detail: str) -> WorkbenchError:
    return WorkbenchError(WorkbenchCode.INVALID_INPUT, detail=detail)


def links_path(subject_id: str) -> Path:
    return store.subject_data_path(subject_id, LINKS_NAME)


def requests_path(subject_id: str) -> Path:
    return store.subject_data_path(subject_id, REQUESTS_NAME)


def _validate(payload: Any) -> dict:
    if not isinstance(payload, dict) or set(payload) != {"schema_version", "revision", "links"}:
        raise json_store.corrupt_error(LINKS_NAME, "错题关联字段非法")
    if payload.get("schema_version") != SCHEMA_VERSION or not isinstance(payload.get("revision"), str):
        raise json_store.corrupt_error(LINKS_NAME, "错题关联版本非法")
    if not isinstance(payload.get("links"), list):
        raise json_store.corrupt_error(LINKS_NAME, "错题关联不是数组")
    return payload


def read_links(subject_id: str) -> dict:
    path = links_path(subject_id)
    text = json_store._read_text(path)
    if text is None:
        return {"schema_version": SCHEMA_VERSION, "revision": "qlinks_none", "links": []}
    return _validate(json_store._strict_loads(text, source=path))


def _read_requests(subject_id: str) -> dict:
    path = requests_path(subject_id)
    text = json_store._read_text(path)
    if text is None:
        return {"schema_version": 1, "requests": {}}
    payload = json_store._strict_loads(text, source=path)
    if not isinstance(payload, dict) or not isinstance(payload.get("requests"), dict):
        raise json_store.corrupt_error(REQUESTS_NAME, "错题关联请求记录非法")
    return payload


def _lookup_request(subject_id: str, request_id: str, digest: str) -> dict | None:
    row = _read_requests(subject_id)["requests"].get(request_id)
    if row is None:
        return None
    if row.get("digest") != digest:
        raise WorkbenchError(WorkbenchCode.IDEMPOTENCY_CONFLICT)
    result = row.get("result")
    return dict(result) if isinstance(result, dict) else None


def _remember_request(subject_id: str, request_id: str, digest: str, result: dict) -> None:
    payload = _read_requests(subject_id)
    payload["requests"][request_id] = {"digest": digest, "result": result, "at": utc_now()}
    rows = payload["requests"]
    if len(rows) > 500:
        for key, _value in sorted(rows.items(), key=lambda item: str(item[1].get("at") or ""))[: len(rows) - 500]:
            rows.pop(key, None)
    json_store.atomic_write_object(requests_path(subject_id), payload)


def _digest(scope: str, payload: Any) -> str:
    return material_catalog.request_digest(scope, payload)


def _entry(subject_id: str, entry_id: str) -> dict:
    entry = next((row for row in wrong_book.load(subject_id) if str(row.get("id")) == entry_id), None)
    if entry is None:
        raise _invalid("错题条目不存在")
    return entry


def _study_index(subject_id: str):
    from deeptutor.subjects import study_index

    return study_index


def _canonical_question(subject_id: str, question_id: str) -> tuple[dict, dict] | None:
    from deeptutor.subjects.learning import reference_resolution

    resolved = reference_resolution.question_view(subject_id, question_id)
    canonical = resolved.get("canonical_id")
    question = resolved.get("question")
    if not canonical or not isinstance(question, Mapping):
        return None
    parts = []
    for key in ("statement_parts", "conditions"):
        parts.extend(str(part.get("text") or "") for part in question.get(key) or [])
    for child in question.get("subquestions") or []:
        parts.extend(str(part.get("text") or "") for part in child.get("statement_parts") or [])
    answer = "\n".join(str(part.get("text") or "") for part in question.get("source_answer") or [])
    analysis = "\n".join(str(part.get("text") or "") for part in question.get("source_analysis") or [])
    refs = []
    from deeptutor.subjects.learning import concepts as canonical_concepts

    for ref in question.get("source_refs") or []:
        anchor = canonical_concepts.anchor_for_ref(subject_id, ref)
        if anchor is not None:
            refs.append(anchor)
    concepts = [
        {"concept_id": row["concept_id"], "name": row["display_name"]}
        for row in resolved.get("concepts") or []
    ]
    return (
        {
            "question_id": canonical,
            "text": "\n".join(part for part in parts if part),
            "number": question.get("source_number"),
            "source_refs": refs,
            "concept_ids": [row["concept_id"] for row in concepts],
            "extraction_status": question.get("extraction_status"),
            "source_answer": answer or None,
            "source_analysis": analysis or None,
            "question_type": None,
            "canonical": question,
        },
        {"concepts": concepts, "revision": "canonical"},
    )


def _question(subject_id: str, question_id: str) -> tuple[dict, dict]:
    study_index = _study_index(subject_id)
    index = study_index.read_index(subject_id)
    if index is not None:
        question = next(
            (row for row in index["questions"] if str(row.get("question_id")) == question_id),
            None,
        )
        if question is not None:
            return dict(question), index
    canonical = _canonical_question(subject_id, question_id)
    if canonical is not None:
        return canonical
    if index is None:
        raise _invalid("学习索引尚未发布")
    raise _invalid("资料原题不存在")


def _refreshed_refs(subject_id: str, question: Mapping[str, Any]) -> list[dict]:
    from deeptutor.subjects.learning import concepts as canonical_concepts

    anchors = []
    for ref in question.get("source_refs") or []:
        if not isinstance(ref, Mapping):
            continue
        if ref.get("anchor_id"):
            anchors.append(dict(ref))
            continue
        anchor = canonical_concepts.anchor_for_ref(subject_id, ref)
        if anchor is not None:
            anchors.append(anchor)
    anchors = source_anchors.refresh_anchors(subject_id, anchors)
    if not source_anchors.all_current(anchors):
        raise WorkbenchError(WorkbenchCode.SOURCE_CHANGED, detail="资料来源已失效，不能建立新的原题关联")
    return anchors


def _link_view(subject_id: str, link: Mapping[str, Any]) -> dict:
    anchors = source_anchors.refresh_anchors(subject_id, list(link.get("source_refs") or []))
    if anchors:
        validity = source_anchors.validity_for(anchors)
    else:
        validity = "current" if link.get("review_state") == "confirmed" else "stale"
    question_id = link.get("question_id")
    if question_id and validity == "current":
        try:
            from deeptutor.subjects.learning import reference_resolution

            resolved = reference_resolution.resolve(subject_id, "question", str(question_id))
            if resolved.get("status") not in ("resolved", "legacy_unmapped"):
                validity = "source_deleted" if resolved.get("status") == "source_deleted" else "stale"
        except Exception:
            # Old links may predate either index. They remain readable, but are
            # not asserted current without an identity.
            validity = "stale"
    return {
        "wrong_entry_id": str(link.get("wrong_entry_id") or ""),
        "subject_id": subject_id,
        "question_id": link.get("question_id"),
        "concept_ids": [str(item) for item in link.get("concept_ids") or []],
        "source_refs": anchors,
        "review_state": str(link.get("review_state") or "proposed"),
        "validity": validity,
    }


def get_link(subject_id: str, entry_id: str) -> dict:
    entry = _entry(subject_id, entry_id)
    payload = read_links(subject_id)
    link = next((row for row in payload["links"] if str(row.get("wrong_entry_id")) == entry_id), None)
    question_view = None
    if link and link.get("question_id"):
        try:
            from deeptutor.subjects.learning import reference_resolution

            question_view = reference_resolution.question_view(subject_id, str(link["question_id"]))
        except Exception:
            question_view = None
    return {
        "entry_id": entry_id,
        "question": question_view,
        "link": _link_view(subject_id, link) if link else None,
        "revision": str(payload["revision"]),
        "attempts": len(entry.get("attempts") or []),
        "status": str(entry.get("status") or "untracked"),
    }


def links_for_question(subject_id: str, question_id: str) -> list[dict]:
    payload = read_links(subject_id)
    rows = []
    for link in payload["links"]:
        if str(link.get("question_id")) != question_id:
            continue
        entry = next(
            (row for row in wrong_book.load(subject_id) if str(row.get("id")) == str(link.get("wrong_entry_id"))),
            None,
        )
        if entry is None:
            continue
        rows.append(
            {
                "entry_id": str(entry.get("id")),
                "question": str(entry.get("question") or "")[:2000],
                "status": str(entry.get("status") or "untracked"),
                "attempt_count": len(entry.get("attempts") or []),
                "validity": _link_view(subject_id, link)["validity"],
            }
        )
    rows.sort(key=lambda row: row["entry_id"])
    return rows[:100]


def find_anchor(subject_id: str, anchor_id: str) -> dict | None:
    payload = read_links(subject_id)
    for link in payload["links"]:
        for anchor in link.get("source_refs") or []:
            if str(anchor.get("anchor_id")) == anchor_id:
                return dict(anchor)
    return None


def _write_links(subject_id: str, payload: dict) -> None:
    json_store.atomic_write_object(links_path(subject_id), payload)


@_mutating_links
def set_link(
    subject_id: str,
    entry_id: str,
    *,
    question_id: str | None,
    concept_ids: Sequence[str],
    expected_revision: str,
    request_id: str,
) -> dict:
    request_id = require_uuid4(request_id)
    expected_revision = require_revision(expected_revision, what="question links revision")
    if not isinstance(concept_ids, Sequence) or isinstance(concept_ids, (str, bytes)):
        raise _invalid("concept_ids 必须是数组")
    clean_concepts: list[str] = []
    for raw in concept_ids:
        if not isinstance(raw, str) or not raw:
            raise _invalid("关联知识点不属于当前科目")
        if raw not in clean_concepts:
            clean_concepts.append(raw)
    if len(clean_concepts) > 100:
        raise _invalid("关联知识点过多")
    digest = _digest(
        "question_link_set",
        {
            "entry_id": entry_id,
            "question_id": question_id,
            "concept_ids": clean_concepts,
            "expected_revision": expected_revision,
        },
    )
    prior = _lookup_request(subject_id, request_id, digest)
    if prior is not None:
        return {**prior, "duplicate": True}
    entry = _entry(subject_id, entry_id)
    known = {str(point.get("id")) for point in knowledge_points.load(subject_id)}
    from deeptutor.subjects.learning import concepts as canonical_concepts

    canonical_ids = {str(row["id"]) for row in canonical_concepts.read_concepts(subject_id)["concepts"]}
    unknown = [ident for ident in clean_concepts if ident not in known and ident not in canonical_ids]
    if unknown:
        raise _invalid("关联知识点不属于当前科目")
    if question_id is not None:
        question, _index = _question(subject_id, str(question_id))
        anchors = _refreshed_refs(subject_id, question)
    else:
        anchors = []
    with subject_operations.acquire_activity(subject_id, kind="question-link"):
        with json_store.json_transaction(store.subject_dir(subject_id)):
            payload = read_links(subject_id)
            if payload["revision"] != expected_revision:
                raise WorkbenchError(WorkbenchCode.REVISION_CONFLICT)
            link = {
                "wrong_entry_id": entry_id,
                "subject_id": subject_id,
                "question_id": question_id,
                "concept_ids": clean_concepts,
                "source_refs": anchors,
                "review_state": "confirmed",
                "validity": "current",
            }
            replaced = False
            for index, row in enumerate(payload["links"]):
                if str(row.get("wrong_entry_id")) == entry_id:
                    payload["links"][index] = link
                    replaced = True
                    break
            if not replaced:
                payload["links"].append(link)
            payload["revision"] = new_revision("qlinks_", payload["links"])
            _write_links(subject_id, payload)
            view = _link_view(subject_id, link)
    result = {
        "entry_id": entry_id,
        "question": None,
        "link": view,
        "revision": payload["revision"],
        "attempts": len(entry.get("attempts") or []),
        "status": str(entry.get("status") or "untracked"),
    }
    _remember_request(subject_id, request_id, digest, result)
    return {**result, "duplicate": False}


def _existing_source_entry(subject_id: str, question_id: str) -> dict | None:
    source = f"study_question:{question_id}"
    return next(
        (
            row
            for row in wrong_book.load(subject_id)
            if not row.get("archived") and str(row.get("source") or "") == source
        ),
        None,
    )


@_mutating_links
def add_question_as_wrong(
    subject_id: str,
    question_id: str,
    *,
    note: str = "",
    student_answer: str = "",
    expected_revision: str,
    request_id: str,
) -> dict:
    request_id = require_uuid4(request_id)
    expected_revision = require_revision(expected_revision, what="question links revision")
    if len(note) > 4000 or len(student_answer) > 16_000:
        raise _invalid("备注或作答内容过长")
    digest = _digest(
        "question_add_wrong",
        {
            "question_id": question_id,
            "note": note,
            "student_answer": student_answer,
            "expected_revision": expected_revision,
        },
    )
    prior = _lookup_request(subject_id, request_id, digest)
    if prior is not None:
        return {**prior, "duplicate": True}
    question, index = _question(subject_id, question_id)
    anchors = _refreshed_refs(subject_id, question)
    current = read_links(subject_id)
    if current["revision"] != expected_revision:
        raise WorkbenchError(WorkbenchCode.REVISION_CONFLICT)
    entry = _existing_source_entry(subject_id, question_id)
    concept_names = {
        str(row.get("concept_id")): str(row.get("name") or "")
        for row in index.get("concepts") or []
    }
    kp = concept_names.get((question.get("concept_ids") or [""])[0], "")
    if entry is None:
        extra = {}
        if note:
            extra["source_note"] = note
        if student_answer:
            extra["ungraded_student_answer"] = student_answer
        entry = wrong_book.add_untracked_entry(
            subject_id,
            question=str(question["text"]),
            answer=str(question.get("source_answer") or ""),
            analysis=str(question.get("source_analysis") or ""),
            kp=kp,
            question_type=str(question.get("question_type") or "written"),
            source=f"study_question:{question_id}",
            extra=extra,
        )
    concept_ids = [str(item) for item in question.get("concept_ids") or []]
    with subject_operations.acquire_activity(subject_id, kind="question-link"):
        with json_store.json_transaction(store.subject_dir(subject_id)):
            payload = read_links(subject_id)
            if payload["revision"] != expected_revision:
                raise WorkbenchError(WorkbenchCode.REVISION_CONFLICT)
            link = {
                "wrong_entry_id": str(entry["id"]),
                "subject_id": subject_id,
                "question_id": question_id,
                "concept_ids": concept_ids,
                "source_refs": anchors,
                "review_state": "confirmed",
                "validity": "current",
            }
            payload["links"] = [
                row for row in payload["links"] if str(row.get("wrong_entry_id")) != str(entry["id"])
            ] + [link]
            payload["revision"] = new_revision("qlinks_", payload["links"])
            _write_links(subject_id, payload)
            view = _link_view(subject_id, link)
    result = {
        "entry": entry,
        "entry_id": str(entry["id"]),
        "link": view,
        "revision": payload["revision"],
        "duplicate": False,
        "attempts_added": 0,
    }
    _remember_request(subject_id, request_id, digest, result)
    return result


def derived_relations(subject_id: str, index: Mapping[str, Any]) -> list[dict]:
    """Read-time ``wrong_attempt_of`` edges only for entries with real attempts.

    Nothing is written by this projection.  A zero-attempt sidecar link remains
    only a source-question reference; it cannot become "the learner got this
    wrong" without an actual attempt history.
    """
    by_entry = {str(row.get("id")): row for row in wrong_book.load(subject_id)}
    question_ids = {str(row.get("question_id")) for row in index.get("questions") or []}
    out: list[dict] = []
    for link in read_links(subject_id)["links"]:
        entry_id = str(link.get("wrong_entry_id") or "")
        question_id = str(link.get("question_id") or "")
        entry = by_entry.get(entry_id)
        if entry is None or not entry.get("attempts") or not question_id or question_id not in question_ids:
            continue
        anchors = source_anchors.refresh_anchors(subject_id, list(link.get("source_refs") or []))
        if not anchors:
            continue
        first = {"kind": "wrong_entry", "id": entry_id}
        second = {"kind": "question", "id": question_id}
        out.append(
            {
                "relation_id": study_relations.relation_id_for(
                    subject_id=subject_id,
                    predicate="wrong_attempt_of",
                    first=first,
                    second=second,
                    source_refs=anchors,
                ),
                "subject_id": subject_id,
                "from": first,
                "to": second,
                "predicate": "wrong_attempt_of",
                "source_refs": anchors,
                "review_state": "confirmed",
                "validity": "current",
                "created_by": "user",
                "source_revision": str(index.get("revision") or "studyrev_current"),
            }
        )
    return out


__all__ = [
    "LINKS_NAME",
    "add_question_as_wrong",
    "derived_relations",
    "find_anchor",
    "get_link",
    "links_for_question",
    "read_links",
    "set_link",
]
