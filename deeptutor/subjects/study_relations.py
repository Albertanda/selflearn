"""Cross-material relations and exam signals for study_index (SUB-R3).

Model suggestions stay ``proposed``; only an explicit user decision becomes
``confirmed``/``rejected``.  ``review_state`` and ``validity`` are independent:
a confirmed relation whose source revision disappeared stays confirmed for
audit but is no longer ``current`` and is never consumed as a fact.
"""

from __future__ import annotations

import hashlib
import json
from typing import Any, Mapping, Sequence

from deeptutor.subjects import exam_points, source_anchors, wrong_book
from deeptutor.subjects.workbench_errors import WorkbenchCode, WorkbenchError

PREDICATES = ("explains", "exercises", "similar_to", "same_question", "exam_signal", "wrong_attempt_of")
REVIEW_STATES = ("proposed", "confirmed", "rejected")
ENTITY_KINDS = ("material", "concept", "question", "exam_signal", "wrong_entry")


def _invalid(detail: str) -> WorkbenchError:
    return WorkbenchError(WorkbenchCode.INVALID_INPUT, detail=detail)


def _text(value: Any, what: str, *, maximum: int = 256) -> str:
    if not isinstance(value, str) or not value.strip():
        raise _invalid(f"{what} 不能为空")
    if len(value) > maximum:
        raise _invalid(f"{what} 过长")
    return value.strip()


def _entity(value: Any) -> dict:
    if not isinstance(value, Mapping) or set(value) != {"kind", "id"}:
        raise _invalid("关系端点字段非法")
    kind = value.get("kind")
    if kind not in ENTITY_KINDS:
        raise _invalid("关系端点类型非法")
    return {"kind": str(kind), "id": _text(value.get("id"), "关系端点 id")}


def _valid_endpoint_pair(predicate: str, first: Mapping[str, Any], second: Mapping[str, Any]) -> bool:
    if predicate == "explains":
        return first["kind"] == "material" and second["kind"] == "concept"
    if predicate == "exercises":
        return first["kind"] == "question" and second["kind"] == "concept"
    if predicate in ("similar_to", "same_question"):
        return first["kind"] == "question" and second["kind"] == "question"
    if predicate == "exam_signal":
        return first["kind"] == "exam_signal" and second["kind"] in ("concept", "question")
    if predicate == "wrong_attempt_of":
        return first["kind"] == "wrong_entry" and second["kind"] == "question"
    return False


def relation_id_for(
    *,
    subject_id: str,
    predicate: str,
    first: Mapping[str, Any],
    second: Mapping[str, Any],
    source_refs: Sequence[Mapping[str, Any]],
) -> str:
    refs = sorted(
        [
            str(item.get("anchor_id") or ""),
            str(item.get("material_id") or ""),
            str(item.get("material_revision") or ""),
            str(item.get("block_id") or ""),
            str(item.get("quote") or ""),
        ]
        for item in source_refs
    )
    seed = json.dumps(
        [subject_id, predicate, dict(first), dict(second), refs],
        ensure_ascii=False,
        separators=(",", ":"),
        sort_keys=True,
    )
    return "rel_" + hashlib.sha256(seed.encode("utf-8")).hexdigest()[:28]


def signal_id_for(
    *,
    subject_id: str,
    claim: str,
    quote: str,
    term: str | None,
    exam_year: int | None,
    source_refs: Sequence[Mapping[str, Any]],
) -> str:
    refs = sorted(str(item.get("anchor_id") or "") for item in source_refs)
    seed = json.dumps(
        [subject_id, claim, quote, term, exam_year, refs],
        ensure_ascii=False,
        separators=(",", ":"),
    )
    return "sig_" + hashlib.sha256(seed.encode("utf-8")).hexdigest()[:28]


def build_relations(
    *,
    subject_id: str,
    source_revision: str,
    concept_ids_by_name: Mapping[str, str],
    questions: Sequence[Mapping[str, Any]],
    relation_suggestions: Sequence[Mapping[str, Any]],
    signals: Sequence[Mapping[str, Any]],
    concepts: Sequence[Mapping[str, Any]] = (),
) -> list[dict]:
    """Create deterministic proposed edges from already-validated entities."""
    by_question = {str(row["question_id"]): row for row in questions}
    out: list[dict] = []
    seen: set[str] = set()

    def add(predicate: str, first: dict, second: dict, refs: Sequence[Mapping[str, Any]], created_by: str = "model") -> None:
        if not refs or not _valid_endpoint_pair(predicate, first, second):
            return
        relation_id = relation_id_for(
            subject_id=subject_id,
            predicate=predicate,
            first=first,
            second=second,
            source_refs=refs,
        )
        if relation_id in seen:
            return
        seen.add(relation_id)
        out.append(
            {
                "relation_id": relation_id,
                "subject_id": subject_id,
                "from": first,
                "to": second,
                "predicate": predicate,
                "source_refs": [dict(item) for item in refs],
                "review_state": "proposed",
                "validity": "current",
                "created_by": created_by,
                "source_revision": source_revision,
            }
        )

    for concept in concepts:
        groups: dict[str, list] = {}
        for ref in concept.get("source_refs") or []:
            groups.setdefault(str(ref.get("material_id")), []).append(ref)
        for material_id, refs in groups.items():
            add("explains", {"kind": "material", "id": material_id}, {"kind": "concept", "id": str(concept["concept_id"])}, refs)
    for question in questions:
        qid = str(question["question_id"])
        for concept_id in question.get("concept_ids") or []:
            add(
                "exercises",
                {"kind": "question", "id": qid},
                {"kind": "concept", "id": str(concept_id)},
                question.get("source_refs") or [],
            )
    # Shared concepts produce bounded review candidates across documents.
    # They never assert identity, a past exam occurrence, or confirmed similarity.
    cross_count = 0
    comparisons = 0
    ordered = sorted(questions, key=lambda row: str(row["question_id"]))
    for i, first in enumerate(ordered):
        if cross_count >= 64 or comparisons >= 4096:
            break
        for second in ordered[i + 1:]:
            comparisons += 1
            if cross_count >= 64 or comparisons > 4096:
                break
            if first.get("material_id") == second.get("material_id") or not (set(first.get("concept_ids") or []) & set(second.get("concept_ids") or [])):
                continue
            refs = list(first.get("source_refs") or [])[:3] + list(second.get("source_refs") or [])[:3]
            add("similar_to", {"kind": "question", "id": str(first["question_id"])}, {"kind": "question", "id": str(second["question_id"])}, refs)
            cross_count += 1
    for suggestion in relation_suggestions:
        first = by_question.get(str(suggestion.get("from_question_id")))
        second = by_question.get(str(suggestion.get("to_question_id")))
        if first is None or second is None:
            continue
        refs = []
        for row in list(first.get("source_refs") or [])[:3] + list(second.get("source_refs") or [])[:3]:
            if row not in refs:
                refs.append(row)
        add(
            str(suggestion.get("predicate") or "similar_to"),
            {"kind": "question", "id": str(first["question_id"])},
            {"kind": "question", "id": str(second["question_id"])},
            refs,
        )
    for signal in signals:
        for name in signal.get("concept_names") or []:
            concept_id = concept_ids_by_name.get(str(name))
            if concept_id:
                add(
                    "exam_signal",
                    {"kind": "exam_signal", "id": str(signal["signal_id"])},
                    {"kind": "concept", "id": concept_id},
                    signal.get("source_refs") or [],
                )
        # A signal may also explicitly attach to one question through the
        # concept mapping; relation endpoint remains bounded to one question.
        for concept_name in signal.get("concept_names") or []:
            concept_id = concept_ids_by_name.get(str(concept_name))
            if not concept_id:
                continue
            for question in questions:
                if concept_id in (question.get("concept_ids") or []):
                    add(
                        "exam_signal",
                        {"kind": "exam_signal", "id": str(signal["signal_id"])},
                        {"kind": "question", "id": str(question["question_id"])},
                        signal.get("source_refs") or [],
                    )
                    break
    return out


def _question_ids(index: Mapping[str, Any]) -> set[str]:
    return {str(row.get("question_id")) for row in index.get("questions") or []}


def _concept_ids(index: Mapping[str, Any]) -> set[str]:
    return {str(row.get("concept_id")) for row in index.get("concepts") or []}


def _signal_ids(index: Mapping[str, Any]) -> set[str]:
    return {str(row.get("signal_id")) for row in index.get("exam_signals") or []}


def validate_endpoints(subject_id: str, index: Mapping[str, Any], relation: Mapping[str, Any]) -> None:
    first = _entity(relation.get("from"))
    second = _entity(relation.get("to"))
    predicate = str(relation.get("predicate") or "")
    if predicate not in PREDICATES or not _valid_endpoint_pair(predicate, first, second):
        raise _invalid("关系谓词与端点类型不匹配")
    question_ids = _question_ids(index)
    concept_ids = _concept_ids(index)
    signal_ids = _signal_ids(index)
    material_ids = {
        str(item.get("material_id"))
        for item in index.get("source_set") or []
        if item.get("material_id")
    }
    for endpoint in (first, second):
        if endpoint["kind"] == "question" and endpoint["id"] not in question_ids:
            raise _invalid("关系题目不属于当前科目学习索引")
        if endpoint["kind"] == "concept" and endpoint["id"] not in concept_ids:
            raise _invalid("关系知识点不存在")
        if endpoint["kind"] == "exam_signal" and endpoint["id"] not in signal_ids:
            raise _invalid("关系考试信号不存在")
        if endpoint["kind"] == "material" and endpoint["id"] not in material_ids:
            raise _invalid("关系材料不属于当前学习索引")
        if endpoint["kind"] == "wrong_entry":
            entry = next((row for row in wrong_book.load(subject_id) if str(row.get("id")) == endpoint["id"]), None)
            if entry is None:
                raise _invalid("关系错题不存在")
            if predicate == "wrong_attempt_of" and not entry.get("attempts"):
                raise _invalid("未作答错题不能派生“曾答错”关系")


def refresh_relation(subject_id: str, relation: Mapping[str, Any], *, index_data: Mapping[str, Any] | None = None) -> dict:
    """Recalculate source validity from the actual material revision/block."""
    refreshed = dict(relation)
    anchors = source_anchors.refresh_anchors(subject_id, list(relation.get("source_refs") or []))
    refreshed["source_refs"] = anchors
    validity = source_anchors.validity_for(anchors)
    # A relation with no anchor is a legacy projection and cannot be current.
    refreshed["validity"] = validity if anchors else "stale"
    if refreshed["validity"] == "current":
        from deeptutor.subjects import material_catalog, study_index
        index = index_data if index_data is not None else (study_index.read_index(subject_id) or {})
        for endpoint in (relation.get("from") or {}, relation.get("to") or {}):
            kind, ident = endpoint.get("kind"), endpoint.get("id")
            rows = index.get({"question": "questions", "concept": "concepts", "exam_signal": "exam_signals"}.get(kind, "")) or []
            key = {"question": "question_id", "concept": "concept_id", "exam_signal": "signal_id"}.get(kind)
            if key:
                row = next((row for row in rows if row.get(key) == ident), None)
                if row is None:
                    refreshed["validity"] = "stale"
                    break
                if kind in ("question", "exam_signal"):
                    refs = source_anchors.refresh_anchors(subject_id, row.get("source_refs") or [])
                    state = source_anchors.validity_for(refs) if refs else "stale"
                    if state != "current":
                        refreshed["validity"] = state
                        break
            elif kind == "material":
                try:
                    record, _, _ = material_catalog.find_material(subject_id, str(ident))
                    if record.get("deleted"):
                        refreshed["validity"] = "source_deleted"
                except Exception:
                    refreshed["validity"] = "source_deleted"
            elif kind == "wrong_entry":
                row = next((row for row in wrong_book.load(subject_id) if row.get("id") == ident), None)
                if row is None or row.get("archived") or (relation.get("predicate") == "wrong_attempt_of" and not row.get("attempts")):
                    refreshed["validity"] = "stale"
    return refreshed


def public_relation(subject_id: str, relation: Mapping[str, Any]) -> dict:
    current = refresh_relation(subject_id, relation)
    return {
        "relation_id": str(current.get("relation_id") or ""),
        "subject_id": subject_id,
        "from": dict(current.get("from") or {}),
        "to": dict(current.get("to") or {}),
        "predicate": str(current.get("predicate") or ""),
        "source_refs": list(current.get("source_refs") or []),
        "review_state": str(current.get("review_state") or "proposed"),
        "validity": str(current.get("validity") or "stale"),
        "created_by": str(current.get("created_by") or "model"),
        "source_revision": str(current.get("source_revision") or ""),
    }


def public_signal(subject_id: str, signal: Mapping[str, Any]) -> dict:
    anchors = source_anchors.refresh_anchors(subject_id, list(signal.get("source_refs") or []))
    validity = source_anchors.validity_for(anchors) if anchors else (
        "current" if signal.get("source_status") == "legacy_unlocated" else "stale"
    )
    return {
        **({"signal_kind": signal["signal_kind"]} if signal.get("signal_kind") else {}),
        "signal_id": str(signal.get("signal_id") or ""),
        "subject_id": subject_id,
        "claim": str(signal.get("claim") or "uncertain"),
        "quote": str(signal.get("quote") or "")[:4000],
        "term": signal.get("term"),
        "exam_year": signal.get("exam_year"),
        "speaker_verified": bool(signal.get("speaker_verified")),
        "source_refs": anchors,
        "review_state": str(signal.get("review_state") or "proposed"),
        "validity": validity,
        "exam_point_id": signal.get("exam_point_id"),
        "source_status": str(signal.get("source_status") or ("located" if anchors else "legacy_unlocated")),
    }


def legacy_signals(subject_id: str) -> list[dict]:
    """Read-only projection of old confirmed points; never rewrites them."""
    out: list[dict] = []
    for point in exam_points.load(subject_id):
        if not point.get("confirmed"):
            continue
        claim = "excluded" if "不考" in str(point.get("content") or "") else (
            "required" if point.get("level") == "explicit" else "emphasized"
        )
        if point.get("signal_kind"):
            claim = {"explicit_exam": "required", "emphasis": "emphasized", "possible_exam": "uncertain",
                     "past_exam_recollection": "uncertain", "excluded_exam": "excluded"}.get(point["signal_kind"], "uncertain")
        # Old exam_points refs use the pre-R3 classroom shape.  They are kept as
        # historical signals, not relabelled as SourceAnchor records; only a new
        # extraction can produce a located R3 anchor.
        out.append(
            {
                **({"signal_kind": point["signal_kind"]} if point.get("signal_kind") else {}),
                "signal_id": "sig_legacy_" + hashlib.sha256(str(point.get("id")).encode()).hexdigest()[:20],
                "subject_id": subject_id,
                "claim": claim,
                "quote": str(point.get("evidence") or point.get("content") or "")[:4000],
                "term": point.get("term") or None,
                "exam_year": None,
                "speaker_verified": False,
                "source_refs": [],
                "review_state": "confirmed",
                "validity": "stale",
                "exam_point_id": str(point.get("id")),
                "source_status": "legacy_unlocated",
            }
        )
    return out


def merge_review_state(
    new_relations: Sequence[Mapping[str, Any]],
    existing_relations: Sequence[Mapping[str, Any]],
) -> list[dict]:
    """Same input rebuild keeps accepted/rejected decisions; user edges survive."""
    by_id = {str(row.get("relation_id")): row for row in existing_relations}
    out: list[dict] = []
    seen: set[str] = set()
    for row in new_relations:
        relation_id = str(row.get("relation_id"))
        seen.add(relation_id)
        prior = by_id.get(relation_id)
        current = dict(row)
        if prior is not None:
            current["review_state"] = str(prior.get("review_state") or "proposed")
        out.append(current)
    for prior in existing_relations:
        relation_id = str(prior.get("relation_id"))
        if relation_id not in seen and prior.get("created_by") == "user":
            out.append(dict(prior))
    return out


def context_relations(
    subject_id: str,
    relations: Sequence[Mapping[str, Any]],
    *,
    index_data: Mapping[str, Any],
    limit: int = 20,
    max_chars: int = 8000,
    term: str | None = None,
) -> list[str]:
    """Only confirmed+current facts, bounded and with an accessible source."""
    questions = {str(row.get("question_id")): row for row in index_data.get("questions") or []}
    concepts = {str(row.get("concept_id")): row for row in index_data.get("concepts") or []}
    signals = {str(row.get("signal_id")): row for row in index_data.get("exam_signals") or []}
    lines: list[str] = []
    used = 0
    for relation in relations:
        if relation.get("review_state") != "confirmed":
            continue
        current = refresh_relation(subject_id, relation, index_data=index_data)
        if current.get("validity") != "current":
            continue
        first, second = current.get("from") or {}, current.get("to") or {}
        if first.get("kind") == "exam_signal":
            signal = signals.get(first.get("id"), {})
            if term and signal.get("term") != term:
                continue
            if signal.get("review_state") != "confirmed":
                continue
        labels = []
        for endpoint in (first, second):
            kind, ident = endpoint.get("kind"), endpoint.get("id")
            if kind == "question":
                labels.append(f"题目“{questions.get(ident, {}).get('text', '')[:40]}”")
            elif kind == "concept":
                labels.append(f"知识点“{concepts.get(ident, {}).get('name', '')}”")
            elif kind == "exam_signal":
                signal = signals.get(ident, {})
                labels.append(f"考试信号[{signal.get('claim', 'uncertain')}；学期:{signal.get('term') or '未知'}]“{signal.get('quote', '')[:4000]}”")
            else:
                labels.append(f"{kind}:{ident}")
        anchor = (current.get("source_refs") or [{}])[0]
        where = ""
        if anchor.get("page"):
            where = f"第{anchor['page']}页"
        elif anchor.get("slide"):
            where = f"幻灯片{anchor['slide']}"
        elif anchor.get("time_range"):
            where = f"{int(anchor['time_range']['start_ms']) // 1000}s"
        source = f"/api/v1/subjects/{subject_id}/sources/{anchor.get('anchor_id', '')}"
        predicate = current.get("predicate")
        line = f"- {labels[0]} —{predicate}→ {labels[1]}（{where or anchor.get('block_id', '来源')}；{source}）"
        if used + len(line) > max_chars or len(lines) >= limit:
            break
        lines.append(line)
        used += len(line)
    # SL-05 canonical confirmed+current facts are appended only when they have
    # an accessible source.  Candidates, stale rows and rejected decisions stay
    # out of the injected context.
    if used < max_chars and len(lines) < limit:
        try:
            from deeptutor.subjects.learning import relations as canonical_relations

            for line in canonical_relations.context_relations(
                subject_id,
                limit=max(0, limit - len(lines)),
                max_chars=max(0, max_chars - used),
            ):
                if line not in lines:
                    lines.append(line)
                    used += len(line)
                    if len(lines) >= limit or used >= max_chars:
                        break
        except Exception:
            pass
    return lines


__all__ = [
    "ENTITY_KINDS",
    "PREDICATES",
    "REVIEW_STATES",
    "build_relations",
    "context_relations",
    "legacy_signals",
    "merge_review_state",
    "public_relation",
    "public_signal",
    "refresh_relation",
    "relation_id_for",
    "signal_id_for",
    "validate_endpoints",
]
