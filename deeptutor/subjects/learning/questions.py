"""Complete, source-bound questions (C02/C06/C12).

A question is stored as a closed C12 payload plus explicit ``source_units``.
Statement, conditions, subquestions, answer and analysis are content parts; each
one must be covered by an exact quote from a current source block.  Missing
conditions stay explicit in ``missing_parts`` and can never be promoted to
``complete`` by this module.  No model call is made here and no answer is
invented when the source has none.

Identity is a content/location digest, deliberately *not* the printed number:
``例 1`` in two chapters is two questions, and a renumbered extraction of the
same source span is the same question.
"""

from __future__ import annotations

import copy
import hashlib
import json
from typing import Any, Mapping, Sequence

from deeptutor.subjects.learning import concepts, contracts
from deeptutor.subjects.workbench_contracts import utc_now
from deeptutor.subjects.workbench_errors import WorkbenchCode, WorkbenchError

MAX_QUESTIONS = 20_000
MAX_COMMANDS = 500
MAX_SOURCE_REFS = 200
MAX_PARTS = 200
MAX_SUBMISSIONS = 50


def _invalid(detail: str) -> WorkbenchError:
    return WorkbenchError(WorkbenchCode.INVALID_INPUT, detail=detail)


def _canonical(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), default=str)


def _hash_id(*parts: Any) -> str:
    return hashlib.sha256(_canonical(list(parts)).encode("utf-8")).hexdigest()


def _bounded(value: Any, what: str, *, maximum: int = 512, allow_empty: bool = False) -> str:
    if not isinstance(value, str):
        raise _invalid(f"{what} 必须是文本")
    if not allow_empty and not value.strip():
        raise _invalid(f"{what} 不能为空")
    if len(value) > maximum:
        raise _invalid(f"{what} 过长")
    return value.strip()


def _question_id(subject_id: str, material_id: str, refs: Sequence[Mapping[str, Any]], statement_parts: Sequence[Mapping[str, Any]]) -> str:
    seed = {
        "subject_id": subject_id,
        "material_id": material_id,
        "refs": [
            [str(ref.get("material_id")), str(ref.get("block_id")), str(ref.get("quote") or "")]
            for ref in refs
        ],
        "statement": [str(part.get("text")) for part in statement_parts],
    }
    return "qst_" + _hash_id(seed)[:28]


def _revision() -> str:
    return "qrev_" + hashlib.sha256((_canonical({"nonce": __import__("uuid").uuid4().hex})).encode()).hexdigest()[:28]


def _combined(refs: Sequence[Mapping[str, Any]]) -> str:
    return "\n".join(str(ref.get("quote") or "") for ref in refs)


def _squash(value: str) -> str:
    return " ".join(value.replace("\r\n", "\n").split())


def _covered(text: str, refs: Sequence[Mapping[str, Any]], *, exact: bool = False) -> bool:
    if not text:
        return True
    candidates = [str(ref.get("quote") or "") for ref in refs]
    for separator in ("\n", "", " ", "\n\n"):
        joined = separator.join(candidates)
        if text in joined or (not exact and _squash(text) in _squash(joined)):
            return True
    return False


def _refs_for_text(text: str, refs: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    direct = [dict(ref) for ref in refs if text in str(ref.get("quote") or "")]
    if direct:
        return direct
    squashed = _squash(text)
    matched = [dict(ref) for ref in refs if squashed and squashed in _squash(str(ref.get("quote") or ""))]
    return matched or [dict(ref) for ref in refs]


def _normalize_refs(subject_id: str, raw: Any) -> list[dict[str, Any]]:
    if not isinstance(raw, list) or not raw or len(raw) > MAX_SOURCE_REFS:
        raise _invalid("source_refs 必须是 1..200 个来源")
    refs: list[dict[str, Any]] = []
    seen: set[str] = set()
    for item in raw:
        ref = concepts.source_ref_from_spec(subject_id, item)
        key = _canonical(ref)
        if key in seen:
            continue
        seen.add(key)
        refs.append(ref)
    if not refs:
        raise _invalid("source_refs 不能为空")
    return refs


def _part(
    subject_id: str,
    raw: Any,
    *,
    refs: Sequence[Mapping[str, Any]],
    index: int,
    path: str,
) -> dict[str, Any]:
    if isinstance(raw, str):
        text = raw
        own_refs = _refs_for_text(text, refs)
        candidate = {
            "id": f"part_{path}_{index}",
            "kind": "text",
            "text": text,
            "source_refs": own_refs,
            "completeness": "complete",
        }
    elif isinstance(raw, Mapping):
        candidate = dict(raw)
        candidate.setdefault("id", f"part_{path}_{index}")
        candidate.setdefault("kind", "text")
        candidate.setdefault("text", "")
        candidate.setdefault("source_refs", _refs_for_text(str(candidate.get("text") or ""), refs))
        candidate.setdefault("completeness", "complete")
    else:
        raise _invalid(f"{path} 内容必须是文本或对象")
    raw_part_refs = candidate.get("source_refs")
    if not isinstance(raw_part_refs, list):
        raise _invalid("内容片段的 source_refs 必须是数组")
    candidate["source_refs"] = [
        concepts.source_ref_from_spec(subject_id, ref)
        for ref in raw_part_refs
    ]
    try:
        normalized = contracts.validate_content_part(candidate)
    except contracts.ContractViolation as exc:
        raise _invalid(f"题目内容不符合契约 ({exc.code})") from None
    allowed = {
        (str(ref.get("material_id")), str(ref.get("block_id")), str(ref.get("quote") or ""))
        for ref in refs
    }
    for ref in normalized["source_refs"]:
        key = (str(ref.get("material_id")), str(ref.get("block_id")), str(ref.get("quote") or ""))
        if key not in allowed:
            raise _invalid("内容片段的来源必须属于本题的 source_refs")
        try:
            source = concepts.source_ref_from_spec(subject_id, ref)
        except WorkbenchError:
            raise
        if _canonical(source) != _canonical(ref):
            raise _invalid("内容片段的来源不是当前精确版本")
    if not _covered(normalized["text"], normalized["source_refs"], exact=normalized["kind"] == "code"):
        raise WorkbenchError(WorkbenchCode.QUESTION_INCOMPLETE, detail="题干内容无法在来源引用中精确找到")
    if normalized["kind"] == "image" and normalized["completeness"] == "complete":
        from deeptutor.subjects.learning import question_assets

        try:
            question_assets.resolve_part(subject_id, normalized)
        except WorkbenchError:
            raise WorkbenchError(WorkbenchCode.QUESTION_INCOMPLETE, detail="题目图片不可用，不能标记完整") from None
    return normalized


def _parts(
    subject_id: str,
    raw: Any,
    *,
    refs: Sequence[Mapping[str, Any]],
    path: str,
    minimum: int = 0,
) -> list[dict[str, Any]]:
    if raw is None:
        values: list[Any] = []
    elif isinstance(raw, (str, Mapping)):
        values = [raw]
    elif isinstance(raw, list):
        values = raw
    else:
        raise _invalid(f"{path} 必须是数组")
    if len(values) > MAX_PARTS:
        raise _invalid(f"{path} 过多")
    out = [_part(subject_id, item, refs=refs, index=index, path=path) for index, item in enumerate(values)]
    if len(out) < minimum:
        raise _invalid(f"{path} 至少需要 {minimum} 项")
    return out


def _find_ref_for_text(subject_id: str, text: str, refs: Sequence[Mapping[str, Any]]) -> dict[str, Any] | None:
    seen: set[str] = set()
    for base in refs:
        material_id = str(base.get("material_id"))
        if material_id in seen:
            continue
        seen.add(material_id)
        try:
            _record, projection = concepts.source_projection(subject_id, material_id)
        except Exception:
            continue
        from deeptutor.subjects import exam_rows

        for block in projection.get("blocks") or []:
            if (not exam_rows.exam_block(block)
                    and text in str(block.get("text") or "")):
                try:
                    return concepts.source_ref_from_spec(
                        subject_id,
                        {"material_id": material_id, "block_id": block["id"], "quote": text},
                    )
                except WorkbenchError:
                    return None
    return None


def _scoped_exam_refs(subject_id, refs, number):
    from deeptutor.subjects import exam_rows, source_anchors

    entries = []
    for ref in refs:
        record, _projection, block = concepts._current_block(subject_id, ref["material_id"], ref["block_id"])
        entries.append((ref, record, block))
    if not any(exam_rows.confirmed_block(block) or exam_rows.pending_block(block)
               for _ref, _record, block in entries):
        return None
    identities = set()
    stem = False
    answers, analyses = [], []
    for ref, record, block in entries:
        if not exam_rows.confirmed_block(block):
            return [], []
        entry, current = source_anchors._confirmed_exam_entry(subject_id, record, block["page"])
        scope = entry.get("review_scope") or {}
        label = (scope.get("block_questions") or {}).get(str(block["id"]))
        if not current or not label or (number and exam_rows._question_label(number) != exam_rows._question_label(label)):
            return [], []
        identities.add((ref["material_id"], block["page"], scope.get("scope_id"), label))
        role = exam_rows.block_role(block)
        stem = stem or role == "stem"
        if exam_rows.answer_capable_block(block):
            answers.append(ref)
        if role == "working" and not exam_rows._contains_cancellation(block.get("text")):
            analyses.append(ref)
    return (answers, analyses) if stem and len(identities) == 1 else ([], [])


def _answer(
    subject_id: str,
    raw: Any,
    *,
    refs: Sequence[Mapping[str, Any]],
    path: str,
    extra_refs: list[dict[str, Any]] | None = None,
    allow_ref_search: bool = True,
) -> list[dict[str, Any]] | None:
    if raw is None:
        return None
    if isinstance(raw, str):
        text = raw
        local_refs = list(refs)
        if not _covered(text, local_refs):
            found = _find_ref_for_text(subject_id, text, local_refs) if allow_ref_search else None
            if found is None:
                raise _invalid(f"{path} 不是来源原文，不能伪造答案")
            local_refs.append(found)
            if extra_refs is not None:
                extra_refs.append(found)
        return [_part(subject_id, text, refs=local_refs, index=0, path=path)]
    if isinstance(raw, list):
        if not raw:
            return None
        return _parts(subject_id, raw, refs=refs, path=path, minimum=1)
    raise _invalid(f"{path} 必须是文本、数组或 null")


def _source_units(subject_id: str, refs: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """Ordered source spans; records real adjacent-page/file dependencies."""
    units: list[dict[str, Any]] = []
    by_key: dict[tuple[str, str], dict[str, Any]] = {}
    for ref in refs:
        material_id = str(ref["material_id"])
        block_id = str(ref["block_id"])
        key = (material_id, block_id)
        if key in by_key:
            continue
        _record, projection = concepts.source_projection(subject_id, material_id)
        order = next(
            (index for index, row in enumerate(projection.get("blocks") or []) if str(row.get("id")) == block_id),
            -1,
        )
        unit = {
            "material_id": material_id,
            "block_id": block_id,
            "order": order,
            "page": ref.get("locator", {}).get("page"),
            "slide": ref.get("locator", {}).get("slide"),
            "text_revision": str(ref.get("text_revision") or ""),
        }
        by_key[key] = unit
        units.append(unit)
    # All refs must follow source order within one material; cross-material
    # units are allowed only when the caller provided a real second file.
    last_by_material: dict[str, int] = {}
    for unit in units:
        material_id = unit["material_id"]
        if unit["order"] < 0:
            raise WorkbenchError(WorkbenchCode.QUESTION_INCOMPLETE, detail="来源块不在当前正文中")
        previous = last_by_material.get(material_id)
        if previous is not None and unit["order"] < previous:
            raise _invalid("source_refs 顺序与来源顺序相反")
        last_by_material[material_id] = unit["order"]
    return units


def _stitch_gap(subject_id: str, units: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """Return non-adjacent same-file block transitions (explicit evidence gap)."""
    gaps: list[dict[str, Any]] = []
    previous: Mapping[str, Any] | None = None
    for unit in units:
        if previous is not None and previous["material_id"] == unit["material_id"]:
            if int(unit["order"]) - int(previous["order"]) > 1:
                gaps.append(
                    {
                        "from_block_id": previous["block_id"],
                        "to_block_id": unit["block_id"],
                        "skipped_blocks": int(unit["order"]) - int(previous["order"]) - 1,
                    }
                )
        previous = unit
    return gaps


def normalize_question_input(subject_id: str, raw: Mapping[str, Any], *, question_id: str | None = None) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    if not isinstance(raw, Mapping):
        raise _invalid("题目必须是对象")
    refs = _normalize_refs(subject_id, raw.get("source_refs"))
    material_id = raw.get("material_id") or (refs[0]["material_id"] if refs else None)
    if not isinstance(material_id, str) or not material_id.startswith("mat_"):
        raise _invalid("题目 material_id 非法")
    if not any(ref["material_id"] == material_id for ref in refs):
        raise _invalid("题目所属材料必须包含在其来源证据中")
    statement_raw = raw.get("statement_parts")
    if statement_raw is None and raw.get("text") is not None:
        statement_raw = [raw.get("text")]
    statement_parts = _parts(subject_id, statement_raw, refs=refs, path="statement", minimum=1)
    conditions = _parts(subject_id, raw.get("conditions"), refs=refs, path="conditions")
    subquestions_raw = raw.get("subquestions") or []
    if not isinstance(subquestions_raw, list) or len(subquestions_raw) > MAX_SUBMISSIONS:
        raise _invalid("subquestions 必须是有限数组")
    subquestions: list[dict[str, Any]] = []
    for index, child in enumerate(subquestions_raw):
        if not isinstance(child, Mapping):
            raise _invalid("子问必须是对象")
        child_parts = _parts(
            subject_id,
            child.get("statement_parts") or child.get("text"),
            refs=refs,
            path=f"subquestion_{index}",
            minimum=1,
        )
        subquestions.append(
            {
                "id": _bounded(child.get("id") or f"sub_{index + 1}", "子问 id", maximum=128),
                "label": _bounded(child.get("label") or str(index + 1), "子问标签", maximum=128),
                "statement_parts": child_parts,
            }
        )
    extra_refs: list[dict[str, Any]] = []
    answer_raw, analysis_raw = raw.get("source_answer"), raw.get("source_analysis")
    number = raw.get("source_number", raw.get("number"))
    scoped = _scoped_exam_refs(subject_id, refs, number) if answer_raw or analysis_raw else None
    answer_refs, analysis_refs = scoped if scoped is not None else (refs, refs)
    answer = _answer(subject_id, answer_raw, refs=answer_refs, path="source_answer",
                     extra_refs=extra_refs, allow_ref_search=scoped is None)
    analysis = _answer(subject_id, analysis_raw, refs=analysis_refs, path="source_analysis",
                       extra_refs=extra_refs, allow_ref_search=scoped is None)
    for ref in extra_refs:
        if _canonical(ref) not in {_canonical(item) for item in refs}:
            refs.append(ref)
    missing = raw.get("missing_parts") or []
    if not isinstance(missing, list) or len(missing) > 50:
        raise _invalid("missing_parts 必须是有限数组")
    missing_clean = [_bounded(item, "缺失项", maximum=256) for item in missing]
    status = raw.get("extraction_status")
    if status is None:
        status = "complete" if not missing_clean else "incomplete"
    if status not in ("complete", "incomplete", "unknown"):
        raise _invalid("extraction_status 非法")
    if status == "complete" and missing_clean:
        raise WorkbenchError(WorkbenchCode.QUESTION_INCOMPLETE, detail="缺失条件不能同时标记 complete")
    if status != "complete" and not missing_clean:
        # A caller that marks a question incomplete must say what is missing;
        # otherwise the UI cannot distinguish a real gap from a typo.
        missing_clean = ["来源未提供完整题干或条件"]
    node_ids = raw.get("course_node_ids") or []
    if not isinstance(node_ids, list) or len(node_ids) > 100:
        raise _invalid("course_node_ids 非法")
    node_clean: list[str] = []
    for item in node_ids:
        if not isinstance(item, str) or contracts.ENTITY_ID_RE.fullmatch(item) is None:
            raise _invalid("课程节点 id 非法")
        if item not in node_clean:
            node_clean.append(item)
    units = _source_units(subject_id, refs)
    gaps = _stitch_gap(subject_id, units)
    if gaps and status == "complete":
        raise WorkbenchError(WorkbenchCode.QUESTION_INCOMPLETE, detail="来源块之间存在缺口，不能标记 complete")
    if gaps:
        for gap in gaps:
            reason = f"来源块之间存在 {gap['skipped_blocks']} 个未引用块"
            if reason not in missing_clean:
                missing_clean.append(reason)
    ident = question_id or raw.get("id")
    if ident is None:
        ident = _question_id(subject_id, material_id, refs, statement_parts)
    if not isinstance(ident, str) or contracts.ENTITY_ID_RE.fullmatch(ident) is None:
        raise _invalid("题目 id 非法")
    source_number = raw.get("source_number", raw.get("number"))
    if source_number is not None:
        source_number = _bounded(source_number, "题号", maximum=128)
    payload = {
        "id": ident,
        "material_id": material_id,
        "source_number": source_number,
        "course_node_ids": node_clean,
        "statement_parts": statement_parts,
        "conditions": conditions,
        "subquestions": subquestions,
        "source_answer": answer,
        "source_analysis": analysis,
        "source_refs": refs,
        "extraction_status": status,
        "missing_parts": missing_clean,
        "revision": str(raw.get("revision") or _revision()),
    }
    try:
        payload = contracts.validate_question(payload)
    except contracts.ContractViolation as exc:
        raise _invalid(f"题目不符合契约 ({exc.code})") from None
    return payload, units


def _public_question(subject_id: str, record: Mapping[str, Any]) -> dict[str, Any]:
    payload = copy.deepcopy(record["payload"])
    refs = payload.get("source_refs") or []
    validity = concepts.refs_validity(subject_id, refs)
    if validity != "current" and any(str(ref.get("block_id") or "").startswith(("exam_", "printed_")) for ref in refs):
        payload.update(source_answer=None, source_analysis=None, extraction_status="incomplete")
    return {
        **payload,
        "validity": validity,
        "source_units": copy.deepcopy(record.get("source_units") or []),
        "legacy_ids": list(record.get("legacy_ids") or []),
    }


def read_questions(
    subject_id: str,
    *,
    q: str | None = None,
    material_id: str | None = None,
    concept_id: str | None = None,
    course_node_ids: Sequence[str] | None = None,
    limit: int = 100,
    offset: int = 0,
) -> dict[str, Any]:
    state = concepts.read_state(subject_id)
    needle = (q or "").strip().casefold()
    nodes = set(course_node_ids or [])
    rows: list[dict[str, Any]] = []
    for question_id in sorted(state["questions"]):
        record = state["questions"][question_id]
        payload = record["payload"]
        if material_id and payload.get("material_id") != material_id:
            continue
        # Concepts are attached through canonical relations; no fabricated
        # attribution is made from a name.
        if concept_id:
            attached = any(
                (rel.get("payload") or {}).get("predicate") in ("exercises",)
                and (rel.get("payload") or {}).get("review_state") == "confirmed"
                and (rel.get("payload") or {}).get("from") == {"kind": "question", "id": question_id}
                and (rel.get("payload") or {}).get("to") == {"kind": "concept", "id": concept_id}
                for rel in state["relations"].values()
            )
            if not attached:
                continue
        if nodes and not (nodes & set(payload.get("course_node_ids") or [])):
            continue
        if needle and needle not in str(payload.get("source_number") or "").casefold() and not any(
            needle in str(part.get("text") or "").casefold()
            for part in list(payload.get("statement_parts") or []) + list(payload.get("conditions") or [])
        ):
            continue
        rows.append(_public_question(subject_id, record))
    rows.sort(key=lambda row: (str(row.get("material_id")), str(row.get("source_number") or ""), str(row["id"])))
    total = len(rows)
    limit = max(1, min(200, int(limit)))
    offset = max(0, int(offset))
    return {
        "revision": state["revision"],
        "questions": rows[offset : offset + limit],
        "items": rows[offset : offset + limit],
        "total": total,
        "next_offset": offset + limit if offset + limit < total else None,
    }


def get_question(subject_id: str, question_id: str) -> dict[str, Any]:
    state = concepts.read_state(subject_id)
    record = state["questions"].get(question_id)
    if record is None:
        legacy = state["legacy"].get(f"question:{question_id}") or state["legacy"].get(question_id)
        if legacy and legacy.get("status") == "mapped":
            record = state["questions"].get(str(legacy.get("concept_id")))
            if record is not None:
                question_id = str(record["payload"]["id"])
        if record is None:
            raise _invalid("原题不存在或未映射")
    return {
        "question": _public_question(subject_id, record),
        "revision": state["revision"],
        "source_units": copy.deepcopy(record.get("source_units") or []),
    }


def _record_operation(
    state: dict[str, Any],
    *,
    action: str,
    affected: Mapping[str, Any],
    created: Sequence[str],
    result: Mapping[str, Any],
    request_id: str,
) -> dict[str, Any]:
    operation_id = concepts.new_id("op")
    after: dict[str, str | None] = {}
    for key in set(affected) | set(created):
        value = state["questions"].get(key)
        after[key] = None if value is None else str(value["payload"].get("revision"))
    state["operations"][operation_id] = {
        "domain": "question",
        "operation_id": operation_id,
        "action": action,
        "before": copy.deepcopy(dict(affected)),
        "created_ids": list(created),
        "after": after,
        "affected_ids": sorted(set(affected) | set(created)),
        "request_id": request_id,
        "created_at": utc_now(),
        "undone_at": None,
    }
    return {
        "operation_id": operation_id,
        "action": action,
        "affected_ids": sorted(set(affected) | set(created)),
        "created_ids": list(created),
        **dict(result),
    }


def _create(state: dict[str, Any], subject_id: str, command: Mapping[str, Any], request_id: str) -> dict[str, Any]:
    raw = command.get("question") if isinstance(command.get("question"), Mapping) else command
    requested = command.get("question_id") or (raw.get("id") if isinstance(raw, Mapping) else None)
    payload, units = normalize_question_input(subject_id, raw, question_id=requested if isinstance(requested, str) else None)
    if payload["id"] in state["questions"]:
        # A deterministic identical create is an idempotent upsert only when
        # the stored payload is byte-identical.  A different question with the
        # same caller-supplied id is a conflict.
        existing = state["questions"][payload["id"]]["payload"]
        if {key: value for key, value in existing.items() if key != "revision"} == {
            key: value for key, value in payload.items() if key != "revision"
        }:
            return {"question": _public_question(subject_id, state["questions"][payload["id"]]), "duplicate": True}
        raise _invalid("题目 id 已存在")
    if len(state["questions"]) >= MAX_QUESTIONS:
        raise _invalid("题目数量超过上限")
    now = utc_now()
    record = {
        "payload": payload,
        "source_units": units,
        "legacy_ids": [],
        "created_at": now,
        "updated_at": now,
    }
    state["questions"][payload["id"]] = record
    return _record_operation(
        state,
        action="create",
        affected={},
        created=[payload["id"]],
        result={"question": _public_question(subject_id, record)},
        request_id=request_id,
    )


def _update(state: dict[str, Any], subject_id: str, command: Mapping[str, Any], request_id: str) -> dict[str, Any]:
    question_id = str(command.get("question_id") or "")
    record = state["questions"].get(question_id)
    if record is None:
        raise _invalid("题目不存在")
    before = copy.deepcopy(record)
    raw = copy.deepcopy(record["payload"])
    raw.update({key: command[key] for key in ("source_number", "course_node_ids", "extraction_status", "missing_parts") if key in command})
    if "statement_parts" in command:
        raw["statement_parts"] = command["statement_parts"]
    if "conditions" in command:
        raw["conditions"] = command["conditions"]
    if "source_answer" in command:
        raw["source_answer"] = command["source_answer"]
    if "source_analysis" in command:
        raw["source_analysis"] = command["source_analysis"]
    if "source_refs" in command:
        raw["source_refs"] = command["source_refs"]
    payload, units = normalize_question_input(subject_id, raw, question_id=question_id)
    record["payload"] = payload
    record["source_units"] = units
    record["updated_at"] = utc_now()
    state["questions"][question_id] = record
    return _record_operation(
        state,
        action="update",
        affected={question_id: before},
        created=[],
        result={"question": _public_question(subject_id, record)},
        request_id=request_id,
    )


def _undo(state: dict[str, Any], command: Mapping[str, Any]) -> dict[str, Any]:
    operation_id = str(command.get("operation_id") or "")
    operation = state["operations"].get(operation_id)
    if operation is None or operation.get("domain") != "question":
        raise _invalid("题目撤销操作不存在")
    if operation.get("undone_at"):
        raise WorkbenchError(WorkbenchCode.REVISION_CONFLICT, detail="该操作已经撤销")
    for question_id, expected in (operation.get("after") or {}).items():
        current = state["questions"].get(question_id)
        current_revision = None if current is None else current["payload"].get("revision")
        if current_revision != expected:
            raise WorkbenchError(WorkbenchCode.REVISION_CONFLICT, detail="操作后题目已修改")
    created = list(operation.get("created_ids") or [])
    before = operation.get("before") or {}
    for question_id in created:
        state["questions"].pop(question_id, None)
    for question_id, snapshot in before.items():
        if snapshot is None:
            state["questions"].pop(question_id, None)
        else:
            state["questions"][question_id] = copy.deepcopy(snapshot)
    operation["undone_at"] = utc_now()
    return {"operation_id": operation_id, "action": "undo", "restored_ids": sorted(before), "removed_ids": created}


def apply_commands(
    subject_id: str,
    *,
    request_id: str,
    expected_revision: str,
    commands: Sequence[Mapping[str, Any]],
) -> dict[str, Any]:
    if not isinstance(commands, Sequence) or isinstance(commands, (str, bytes)) or not commands or len(commands) > MAX_COMMANDS:
        raise _invalid("题目命令必须是非空有限数组")
    clean = [dict(command) for command in commands if isinstance(command, Mapping)]
    if len(clean) != len(commands):
        raise _invalid("题目命令必须是对象")

    def run(state: dict[str, Any]) -> dict[str, Any]:
        results = []
        for command in clean:
            action = command.get("action")
            if action == "create":
                results.append(_create(state, subject_id, command, request_id))
            elif action == "update":
                results.append(_update(state, subject_id, command, request_id))
            elif action == "undo":
                results.append(_undo(state, command))
            else:
                raise _invalid("未知的题目命令")
        return {"results": results, "count": len(state["questions"])}

    return concepts.run_command(
        subject_id,
        request_id=request_id,
        expected_revision=expected_revision,
        action="questions",
        payload=clean,
        mutate=run,
    )


def questions_for_material(subject_id: str, material_id: str) -> list[dict[str, Any]]:
    return read_questions(subject_id, material_id=material_id, limit=200)["questions"]


__all__ = [
    "apply_commands",
    "get_question",
    "normalize_question_input",
    "questions_for_material",
    "read_questions",
]
