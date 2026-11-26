"""Evidence-bound concepts and exam-signal relation candidates (C11).

``origin``, ``review_state`` and ``validity`` are three independent axes.  A
model suggestion is always ``ai_inferred`` + ``proposed``; only an explicit
review command can confirm it.  A confirmed relation whose source text later
changes stays confirmed for audit but its public validity becomes ``stale`` and
it is excluded from fact context.  Confirmed ``requires``/``applies_under``
edges are checked as one acyclic graph.

High-risk review classes are deliberately explicit: ``same_question`` and a
current-year ``required`` exam signal never join an ordinary one-click select.
"""

from __future__ import annotations

import copy
import hashlib
import json
import re
from typing import Any, Mapping, Sequence

from deeptutor.subjects import material_catalog, study_index, wrong_book
from deeptutor.subjects.learning import concepts, contracts
from deeptutor.subjects.workbench_contracts import utc_now
from deeptutor.subjects.workbench_errors import WorkbenchCode, WorkbenchError

MAX_RELATIONS = 20_000
MAX_SIGNALS = 5_000
MAX_COMMANDS = 500
MAX_REFS = 200
REVIEW_STATES = ("proposed", "confirmed", "rejected")
POSITIVE_EXAM_RE = re.compile(r"必考|必须考|重点|强调|(?:will\s+be|is)\s+(?:required|tested)|mandatory|emphasi[sz]", re.I)
UNCERTAIN_EXAM_RE = re.compile(r"不确定|未确定|尚未确定|不一定|是否|可能|或许|不清楚|uncertain|possibly|maybe|might|whether|[?？]", re.I)
MIXED_EXAM_RE = re.compile(r"考过|考了|曾考|曾经考|previously\s+tested|was\s+tested", re.I)
NEGATION_RE = re.compile(r"不考|不再考|不会考|不一定考|不是必考|非必考|无须|无需|取消|不作为|非重点|不要求|没有考|not\s+(?:required|tested)|no\s+longer|excluded", re.I)


def _invalid(detail: str) -> WorkbenchError:
    return WorkbenchError(WorkbenchCode.INVALID_INPUT, detail=detail)


def _canonical(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), default=str)


def _hash(value: Any) -> str:
    return hashlib.sha256(_canonical(value).encode("utf-8")).hexdigest()


def _text(value: Any, what: str, *, maximum: int = 512) -> str:
    if not isinstance(value, str) or not value.strip():
        raise _invalid(f"{what} 不能为空")
    if len(value) > maximum:
        raise _invalid(f"{what} 过长")
    return value.strip()


def _entity(value: Any, what: str) -> dict[str, str]:
    if not isinstance(value, Mapping) or set(value) != {"kind", "id"}:
        raise _invalid(f"{what} 端点字段非法")
    kind = value.get("kind")
    ident = value.get("id")
    if kind not in contracts.ENTITY_KINDS or not isinstance(ident, str) or not ident:
        raise _invalid(f"{what} 端点非法")
    return {"kind": str(kind), "id": ident}


def _refs(subject_id: str, raw: Any) -> list[dict[str, Any]]:
    if not isinstance(raw, list) or not raw or len(raw) > MAX_REFS:
        raise _invalid("关系必须带 1..200 个来源引用")
    out: list[dict[str, Any]] = []
    seen: set[str] = set()
    for item in raw:
        ref = concepts.source_ref_from_spec(subject_id, item)
        key = _canonical(ref)
        if key in seen:
            continue
        seen.add(key)
        out.append(ref)
    return out


def _resolve_endpoint(state: Mapping[str, Any], subject_id: str, endpoint: Mapping[str, str]) -> dict[str, str]:
    kind, ident = endpoint["kind"], endpoint["id"]
    if kind == "concept":
        resolved = concepts.resolve_concept(state, ident)
        if resolved["status"] == "ambiguous":
            raise WorkbenchError(WorkbenchCode.CONCEPT_AMBIGUOUS)
        if resolved["status"] != "resolved" or not resolved.get("canonical_id"):
            raise WorkbenchError(WorkbenchCode.CONCEPT_NOT_FOUND)
        return {"kind": "concept", "id": str(resolved["canonical_id"])}
    if kind == "question":
        if ident in state["questions"]:
            return endpoint
        index = study_index.read_index(subject_id)
        if index is not None and any(str(row.get("question_id")) == ident for row in index.get("questions") or []):
            return endpoint
        raise _invalid("关系题目不存在")
    if kind == "material":
        try:
            record, _revision, _legacy = material_catalog.find_material(subject_id, ident)
        except Exception:
            raise _invalid("关系材料不存在") from None
        if record.get("deleted"):
            raise _invalid("关系材料已删除")
        return endpoint
    if kind == "exam_signal":
        if ident not in state["signals"]:
            raise _invalid("考试信号不存在")
        return endpoint
    if kind == "wrong_entry":
        if not any(str(row.get("id")) == ident for row in wrong_book.load(subject_id)):
            raise _invalid("错题记录不存在")
        return endpoint
    if kind == "course_node":
        from deeptutor.subjects.learning import course_tree

        if ident not in {str(row["id"]) for row in course_tree.read_tree(subject_id)["nodes"]}:
            raise _invalid("课程节点不存在")
        return endpoint
    raise _invalid("关系端点类型非法")


def _normalize_signal(
    subject_id: str,
    raw: Any,
    *,
    refs: Sequence[Mapping[str, Any]],
    current_year: int,
) -> dict[str, Any]:
    if not isinstance(raw, Mapping):
        raise _invalid("考试信号必须是对象")
    claim = raw.get("claim")
    if claim not in ("required", "emphasized", "excluded", "uncertain"):
        raise _invalid("考试信号结论非法")
    quote = _text(raw.get("quote"), "考试信号原句", maximum=20_000)
    if quote not in [str(item.get("quote") or "") for item in refs]:
        raise _invalid("考试信号原句必须来自关系引用")
    term = raw.get("term")
    if term is not None:
        term = _text(term, "学期", maximum=128)
    year = raw.get("exam_year")
    if year is not None and (isinstance(year, bool) or not isinstance(year, int) or not 1900 <= year <= 2200):
        raise _invalid("考试年份非法")
    if claim in ("required", "emphasized", "excluded") and UNCERTAIN_EXAM_RE.search(quote):
        raise _invalid("原句含不确定条件，不能作确定考试断言")
    if claim in ("required", "emphasized") and not POSITIVE_EXAM_RE.search(quote):
        raise _invalid("考试结论缺少明确的原文表达")
    if claim == "excluded" and MIXED_EXAM_RE.search(quote):
        raise _invalid("原句混合不同考试时期，请单独引用对应结论")
    if claim == "excluded" and NEGATION_RE.search(quote) is None:
        raise _invalid("否定结论必须保留原句中的否定表达")
    if claim in ("required", "emphasized") and NEGATION_RE.search(quote):
        raise _invalid("原句含否定，不能称为必考")
    if year is not None and (str(year) not in quote or len(set(re.findall(r"(?<!\d)(?:19|20|21)\d{2}(?!\d)", quote))) != 1):
        raise _invalid("考试年份必须唯一对应原句")
    if term and term not in quote:
        raise _invalid("学期必须有原句依据")
    signal_id = "sig_" + _hash(
        {
            "subject_id": subject_id,
            "claim": claim,
            "quote": quote,
            "term": term,
            "year": year,
            "refs": [[r.get("material_id"), r.get("block_id"), r.get("quote")] for r in refs],
        }
    )[:28]
    risk = claim == "required" and (year is None or year >= current_year)
    return {
        "signal_id": signal_id,
        "claim": claim,
        "quote": quote,
        "term": term,
        "exam_year": year,
        "source_refs": [dict(item) for item in refs],
        "review_state": "proposed",
        "validity": "current",
        "origin": "ai_inferred",
        "risk": bool(risk),
        "created_at": utc_now(),
    }


def _public_signal(subject_id: str, signal: Mapping[str, Any], state: Mapping[str, Any] | None = None) -> dict[str, Any]:
    refs = list(signal.get("source_refs") or [])
    validity = concepts.refs_validity(subject_id, refs)
    if state is not None and signal.get("review_state") == "confirmed":
        supporting = [record for record in state["relations"].values() if record["payload"].get("predicate") == "exam_signal" and record["payload"].get("from", {}).get("id") == signal.get("signal_id") and record["payload"].get("review_state") == "confirmed"]
        if not any(_public_relation(subject_id, record, state).get("validity") == "current" for record in supporting):
            validity = "stale"
    return {
        **copy.deepcopy(dict(signal)),
        "validity": validity,
        "quote": str(signal.get("quote") or "")[:20_000],
    }


def _validate_assertion(state: Mapping[str, Any], subject_id: str, payload: Mapping[str, Any]) -> None:
    """Conservatively distinguish a user assertion from a supported quotation."""
    predicate = payload.get("predicate")
    origin = payload.get("origin")
    if origin == "source_explicit" and predicate in ("requires", "applies_under"):
        raise _invalid("无法自动验证原文蕴含关系，请使用用户断言")
    if predicate != "exam_signal":
        return
    signal = payload.get("exam_signal") or {}
    _normalize_signal(subject_id, signal, refs=payload.get("source_refs") or [], current_year=0)
    # Human review may confirm an inferred association while retaining its
    # inferred origin. Only source_explicit claims promise that the quoted
    # sentence itself explicitly connects the target and the assertion.
    if origin != "source_explicit":
        return
    endpoint = payload.get("to") or {}
    if endpoint.get("kind") != "concept":
        raise _invalid("原文考试断言需要明确的概念对象")
    resolved = concepts.resolve_concept(state, str(endpoint.get("id") or ""))
    record = state.get("concepts", {}).get(resolved.get("canonical_id"))
    if resolved.get("status") != "resolved" or not record:
        raise _invalid("考试断言概念不可解析")
    concept = record.get("payload") or {}
    names = [concept.get("display_name"), *(alias.get("literal") for alias in concept.get("aliases") or [] if alias.get("review_state") == "confirmed")]
    quote = str(signal.get("quote") or "").casefold()
    claim = signal.get("claim")
    markers = {"required": r"必考|必须考|will\s+be\s+required", "emphasized": r"重点|强调|emphasized", "excluded": r"不考|不再考|不会考|不要求|excluded|not\s+tested", "uncertain": r"不确定|可能|uncertain"}
    marker = markers.get(claim, r"(?!)")
    # A bounded local grammar prevents a nearby unrelated claim from being
    # attributed to the named concept. Complex sentences need user_asserted.
    time = r"(?:(?:19|20|21)\d{2}\s*年|今年|本年|本学期|this\s+year)?"
    if not any(isinstance(name, str) and name.strip() and re.search(re.escape(name.casefold()) + r"\s*[:：，,]?\s*" + time + r"\s*(?:是|为|将)?\s*(?:" + marker + r")", quote) for name in names):
        raise _invalid("考试断言原句未明确关联目标概念；否则请使用用户断言")


def _normalize_relation(
    state: dict[str, Any],
    subject_id: str,
    raw: Mapping[str, Any],
    *,
    current_year: int = 0,
    allow_reviewed_import: bool = False,
) -> tuple[dict[str, Any], dict[str, Any] | None]:
    predicate = raw.get("predicate")
    if predicate not in contracts.PREDICATES:
        raise _invalid("关系谓词非法")
    first = _entity(raw.get("from"), "from")
    second = _entity(raw.get("to"), "to")
    if first == second:
        raise _invalid("关系不能指向自身")
    refs = _refs(subject_id, raw.get("source_refs"))
    signal_row: dict[str, Any] | None = None
    if predicate == "exam_signal":
        if first["kind"] != "exam_signal":
            raise _invalid("考试信号关系的 from 必须是 exam_signal")
        if first["id"] not in state["signals"]:
            signal_row = _normalize_signal(
                subject_id,
                raw.get("exam_signal"),
                refs=refs,
                current_year=current_year,
            )
            first = {"kind": "exam_signal", "id": signal_row["signal_id"]}
        else:
            existing = state["signals"][first["id"]]
            if raw.get("exam_signal") is not None:
                candidate = _normalize_signal(subject_id, raw.get("exam_signal"), refs=refs, current_year=current_year)
                if candidate["signal_id"] != first["id"]:
                    raise _invalid("考试信号 id 与内容不一致")
    elif raw.get("exam_signal") is not None:
        raise _invalid("只有 exam_signal 关系可以携带考试结论")
    if signal_row is None:
        first = _resolve_endpoint(state, subject_id, first)
    second = _resolve_endpoint(state, subject_id, second)
    if first == second:
        raise _invalid("关系不能指向自身")
    origin = raw.get("origin") or "ai_inferred"
    if origin == "source_explicit" and predicate in ("requires", "applies_under"):
        raise _invalid("无法自动验证原文蕴含关系，请使用用户断言")
    review_state = raw.get("review_state") or "proposed"
    if origin not in contracts.RELATION_ORIGINS:
        raise _invalid("关系来源非法")
    if review_state not in REVIEW_STATES:
        raise _invalid("关系审核状态非法")
    if review_state == "confirmed" and origin == "ai_inferred" and not allow_reviewed_import:
        raise _invalid("模型候选需单独审核确认")
    exam_signal = None
    if signal_row is not None:
        exam_signal = {
            "claim": signal_row["claim"],
            "quote": signal_row["quote"],
            "term": signal_row["term"],
            "exam_year": signal_row["exam_year"],
        }
    elif first["kind"] == "exam_signal":
        existing = state["signals"][first["id"]]
        quote = str(existing.get("quote") or "")
        if quote not in [str(item.get("quote") or "") for item in refs]:
            raise _invalid("考试信号原句必须来自关系引用")
        exam_signal = {
            "claim": existing["claim"],
            "quote": quote,
            "term": existing.get("term"),
            "exam_year": existing.get("exam_year"),
        }
    relation_id = "rel_" + _hash(
        {
            "subject_id": subject_id,
            "predicate": predicate,
            "from": first,
            "to": second,
            "refs": [[r.get("material_id"), r.get("block_id"), r.get("quote")] for r in refs],
        }
    )[:28]
    payload: dict[str, Any] = {
        "id": relation_id,
        "predicate": predicate,
        "from": first,
        "to": second,
        "source_refs": refs,
        "origin": origin,
        "review_state": review_state,
        "validity": "current",
        "revision": str(raw.get("revision") or ("rrev_" + _hash({"id": relation_id, "nonce": utc_now()})[:28])),
    }
    if exam_signal is not None:
        payload["exam_signal"] = exam_signal
    try:
        payload = contracts.validate_relation(payload)
    except contracts.ContractViolation as exc:
        raise _invalid(f"关系不符合契约 ({exc.code})") from None
    if origin == "source_explicit" or review_state == "confirmed":
        _validate_assertion(state, subject_id, payload)
    # A caller may not claim a source version that no longer matches.
    if concepts.refs_validity(subject_id, payload["source_refs"]) != "current":
        raise WorkbenchError(WorkbenchCode.SOURCE_CHANGED)
    risk = predicate == "same_question"
    if predicate == "exam_signal":
        claim = str((payload.get("exam_signal") or {}).get("claim") or "")
        year = (payload.get("exam_signal") or {}).get("exam_year")
        risk = risk or (claim == "required" and (year is None or int(year) >= int(current_year or 0)))
    return payload, signal_row


def _public_relation(subject_id: str, record: Mapping[str, Any], state: Mapping[str, Any] | None = None) -> dict[str, Any]:
    payload = copy.deepcopy(record["payload"])
    validity = concepts.refs_validity(subject_id, payload.get("source_refs") or [])
    if state is not None:
        for field in ("from", "to"):
            endpoint = payload[field]
            if endpoint.get("kind") == "concept":
                resolved = concepts.resolve_concept(state, endpoint["id"])
                if resolved.get("status") != "resolved" or not resolved.get("canonical_id"):
                    validity = "stale"
                else:
                    payload[field] = {"kind": "concept", "id": resolved["canonical_id"]}
        if payload["from"] == payload["to"]:
            validity = "stale"
        if payload.get("review_state") == "confirmed":
            try:
                _validate_assertion(state, subject_id, payload)
            except WorkbenchError:
                validity = "stale"
    return {
        **payload,
        "validity": validity,
        "risk": bool(record.get("risk")),
        "high_risk": bool(record.get("risk")),
    }


def _validate_graph(state: Mapping[str, Any]) -> None:
    rows = []
    for record in state["relations"].values():
        payload = record["payload"]
        if payload.get("review_state") != "confirmed" or payload.get("validity") != "current" or payload.get("predicate") not in ("requires", "applies_under"):
            continue
        row = copy.deepcopy(payload)
        unresolved = False
        for field in ("from", "to"):
            endpoint = row[field]
            if endpoint.get("kind") == "concept":
                resolved = concepts.resolve_concept(state, endpoint["id"])
                if resolved.get("status") != "resolved" or not resolved.get("canonical_id"):
                    unresolved = True
                    break
                row[field]["id"] = resolved["canonical_id"]
        if not unresolved:
            rows.append(row)
    if not rows:
        return
    try:
        contracts.validate_relation_graph(rows)
    except contracts.ContractViolation as exc:
        raise WorkbenchError(WorkbenchCode.RELATION_CONFLICT, detail=f"确认关系形成循环 ({exc.code})") from None


def _record_operation(
    state: dict[str, Any],
    *,
    action: str,
    before_relations: Mapping[str, Any],
    before_signals: Mapping[str, Any],
    created_relations: Sequence[str],
    created_signals: Sequence[str],
    result: Mapping[str, Any],
    request_id: str,
) -> dict[str, Any]:
    operation_id = concepts.new_id("op")
    state["operations"][operation_id] = {
        "domain": "relation",
        "operation_id": operation_id,
        "action": action,
        "before_relations": copy.deepcopy(dict(before_relations)),
        "before_signals": copy.deepcopy(dict(before_signals)),
        "created_relations": list(created_relations),
        "created_signals": list(created_signals),
        "after_relations": {
            key: None if state["relations"].get(key) is None else state["relations"][key]["payload"]["revision"]
            for key in set(before_relations) | set(created_relations)
        },
        "after_signals": {
            key: None if state["signals"].get(key) is None else _hash(state["signals"][key])
            for key in set(before_signals) | set(created_signals)
        },
        "request_id": request_id,
        "created_at": utc_now(),
        "undone_at": None,
    }
    return {"operation_id": operation_id, "action": action, **dict(result)}


def create_relation(
    state: dict[str, Any],
    subject_id: str,
    raw: Mapping[str, Any],
    *,
    request_id: str,
    current_year: int = 0,
    allow_reviewed_import: bool = False,
) -> dict[str, Any]:
    payload, signal_row = _normalize_relation(state, subject_id, raw, current_year=current_year, allow_reviewed_import=allow_reviewed_import)
    relation_id = payload["id"]
    before_relations: dict[str, Any] = {}
    before_signals: dict[str, Any] = {}
    created_signals: list[str] = []
    if signal_row is not None:
        signal_id = str(signal_row["signal_id"])
        before_signals[signal_id] = copy.deepcopy(state["signals"].get(signal_id))
        state["signals"].setdefault(signal_id, signal_row)
        created_signals.append(signal_id)
    existing = state["relations"].get(relation_id)
    if existing is not None:
        if existing["payload"] == payload:
            return {
                "relation": _public_relation(subject_id, existing, state),
                "signal": _public_signal(subject_id, state["signals"][payload["from"]["id"]], state) if payload["from"]["kind"] == "exam_signal" else None,
                "created": False,
            }
        # Same deterministic identity can only differ by review state/revision;
        # preserve a human decision instead of resetting it.
        if existing["payload"].get("review_state") != "proposed":
            return {
                "relation": _public_relation(subject_id, existing, state),
                "signal": None,
                "created": False,
            }
        before_relations[relation_id] = copy.deepcopy(existing)
    else:
        if len(state["relations"]) >= MAX_RELATIONS:
            raise _invalid("关系数量超过上限")
        before_relations[relation_id] = None
    risk = payload["predicate"] == "same_question"
    if payload["predicate"] == "exam_signal":
        signal = state["signals"][payload["from"]["id"]]
        risk = bool(signal.get("risk"))
    record = {
        "payload": payload,
        "risk": bool(risk),
        "created_at": utc_now(),
        "updated_at": utc_now(),
    }
    state["relations"][relation_id] = record
    _validate_graph(state)
    return _record_operation(
        state,
        action="create_relation",
        before_relations=before_relations,
        before_signals=before_signals,
        created_relations=[relation_id],
        created_signals=created_signals,
        result={
            "relation": _public_relation(subject_id, record, state),
            "signal": _public_signal(subject_id, state["signals"][payload["from"]["id"]], state) if payload["from"]["kind"] == "exam_signal" else None,
            "created": True,
        },
        request_id=request_id,
    )


def _set_review(
    state: dict[str, Any],
    subject_id: str,
    relation_ids: Sequence[str],
    review_state: str,
    *,
    request_id: str,
) -> dict[str, Any]:
    if review_state not in ("confirmed", "rejected"):
        raise _invalid("审核状态只能为 confirmed/rejected")
    if len(relation_ids) > 500:
        raise _invalid("一次审核关系过多")
    before: dict[str, Any] = {}
    created_signals: list[str] = []
    before_signals: dict[str, Any] = {}
    updated = []
    for relation_id in relation_ids:
        record = state["relations"].get(relation_id)
        if record is None:
            raise _invalid("关系不存在")
        before[relation_id] = copy.deepcopy(record)
        payload = record["payload"]
        if review_state == "confirmed":
            _validate_assertion(state, subject_id, payload)
            if not payload.get("source_refs"):
                raise _invalid("没有来源证据的关系不能确认")
            if concepts.refs_validity(subject_id, payload["source_refs"]) != "current":
                raise WorkbenchError(WorkbenchCode.SOURCE_CHANGED)
        payload["review_state"] = review_state
        payload["revision"] = "rrev_" + _hash({"id": relation_id, "state": review_state, "nonce": utc_now()})[:28]
        record["updated_at"] = utc_now()
        state["relations"][relation_id] = record
        if payload["predicate"] == "exam_signal":
            signal_id = payload["from"]["id"]
            signal = state["signals"].get(signal_id)
            if signal is not None:
                before_signals.setdefault(signal_id, copy.deepcopy(signal))
                signal["review_state"] = review_state
                state["signals"][signal_id] = signal
        updated.append(_public_relation(subject_id, record, state))
    _validate_graph(state)
    return _record_operation(
        state,
        action="review_relation",
        before_relations=before,
        before_signals=before_signals,
        created_relations=[],
        created_signals=created_signals,
        result={"relations": updated, "review_state": review_state},
        request_id=request_id,
    )


def _undo(state: dict[str, Any], command: Mapping[str, Any]) -> dict[str, Any]:
    operation_id = str(command.get("operation_id") or "")
    operation = state["operations"].get(operation_id)
    if operation is None or operation.get("domain") != "relation":
        raise _invalid("关系撤销操作不存在")
    if operation.get("undone_at"):
        raise WorkbenchError(WorkbenchCode.REVISION_CONFLICT, detail="该操作已经撤销")
    for relation_id, expected in (operation.get("after_relations") or {}).items():
        current = state["relations"].get(relation_id)
        current_revision = None if current is None else current["payload"].get("revision")
        if current_revision != expected:
            raise WorkbenchError(WorkbenchCode.REVIEW_CONFLICT, detail="操作后关系已修改")
    for signal_id, expected in (operation.get("after_signals") or {}).items():
        current = state["signals"].get(signal_id)
        current_revision = None if current is None else _hash(current)
        if current_revision != expected:
            raise WorkbenchError(WorkbenchCode.REVIEW_CONFLICT, detail="操作后考试信号已修改")
    for relation_id in operation.get("created_relations") or []:
        state["relations"].pop(relation_id, None)
    for signal_id in operation.get("created_signals") or []:
        state["signals"].pop(signal_id, None)
    for relation_id, snapshot in (operation.get("before_relations") or {}).items():
        if snapshot is None:
            state["relations"].pop(relation_id, None)
        else:
            state["relations"][relation_id] = copy.deepcopy(snapshot)
    for signal_id, snapshot in (operation.get("before_signals") or {}).items():
        if snapshot is None:
            state["signals"].pop(signal_id, None)
        else:
            state["signals"][signal_id] = copy.deepcopy(snapshot)
    operation["undone_at"] = utc_now()
    return {"operation_id": operation_id, "action": "undo", "restored_relations": sorted(operation.get("before_relations") or {})}


def apply_commands(
    subject_id: str,
    *,
    request_id: str,
    expected_revision: str,
    commands: Sequence[Mapping[str, Any]],
    current_year: int = 0,
) -> dict[str, Any]:
    if not isinstance(commands, Sequence) or isinstance(commands, (str, bytes)) or not commands or len(commands) > MAX_COMMANDS:
        raise _invalid("关系命令必须是非空有限数组")
    clean = [dict(command) for command in commands if isinstance(command, Mapping)]
    if len(clean) != len(commands):
        raise _invalid("关系命令必须是对象")

    def run(state: dict[str, Any]) -> dict[str, Any]:
        results = []
        for command in clean:
            action = command.get("action")
            if action == "create":
                raw = command.get("relation") if isinstance(command.get("relation"), Mapping) else command
                results.append(create_relation(state, subject_id, raw, request_id=request_id, current_year=current_year))
            elif action in ("confirm", "reject"):
                ids = command.get("relation_ids")
                if not isinstance(ids, list) or not ids:
                    raise _invalid("review 缺少 relation_ids")
                results.append(
                    _set_review(
                        state,
                        subject_id,
                        [str(item) for item in ids],
                        "confirmed" if action == "confirm" else "rejected",
                        request_id=request_id,
                    )
                )
            elif action == "undo":
                results.append(_undo(state, command))
            else:
                raise _invalid("未知的关系命令")
        return {
            "results": results,
            "relations": [_public_relation(subject_id, record, state) for record in state["relations"].values()],
            "signals": [_public_signal(subject_id, signal, state) for signal in state["signals"].values()],
        }

    return concepts.run_command(
        subject_id,
        request_id=request_id,
        expected_revision=expected_revision,
        action="relations",
        payload=clean,
        mutate=run,
    )


def read_relations(
    subject_id: str,
    *,
    review_state: str | None = None,
    predicate: str | None = None,
    entity_kind: str | None = None,
    entity_id: str | None = None,
    validity: str | None = None,
    limit: int = 100,
    offset: int = 0,
) -> dict[str, Any]:
    state = concepts.read_state(subject_id)
    rows = []
    for relation_id in sorted(state["relations"]):
        view = _public_relation(subject_id, state["relations"][relation_id], state)
        if review_state and view["review_state"] != review_state:
            continue
        if predicate and view["predicate"] != predicate:
            continue
        if validity and view["validity"] != validity:
            continue
        if entity_kind or entity_id:
            matched = False
            for endpoint in (view["from"], view["to"]):
                if entity_kind and endpoint.get("kind") != entity_kind:
                    continue
                if entity_id and endpoint.get("id") != entity_id:
                    continue
                matched = True
            if not matched:
                continue
        rows.append(view)
    rows.sort(key=lambda row: (row["predicate"], row["review_state"], row["id"]))
    total = len(rows)
    limit = max(1, min(200, int(limit)))
    offset = max(0, int(offset))
    return {
        "revision": state["revision"],
        "relations": rows[offset : offset + limit],
        "items": rows[offset : offset + limit],
        "total": total,
        "next_offset": offset + limit if offset + limit < total else None,
        "signals": [_public_signal(subject_id, state["signals"][key], state) for key in sorted(state["signals"])],
    }


def fact_relations(subject_id: str, *, limit: int = 20, max_chars: int = 8_000) -> list[dict[str, Any]]:
    """Only confirmed+current+source-accessible facts; candidates excluded."""
    state = concepts.read_state(subject_id)
    out = []
    for relation_id in sorted(state["relations"]):
        view = _public_relation(subject_id, state["relations"][relation_id], state)
        if view["review_state"] != "confirmed" or view["validity"] != "current":
            continue
        if not view.get("source_refs"):
            continue
        out.append(view)
        if len(out) >= limit:
            break
    return out


def context_relations(subject_id: str, *, limit: int = 20, max_chars: int = 8_000) -> list[str]:
    state = concepts.read_state(subject_id)
    concepts_by_id = {key: row["payload"] for key, row in state["concepts"].items()}
    questions_by_id = {key: row["payload"] for key, row in state["questions"].items()}
    lines: list[str] = []
    used = 0
    for relation in fact_relations(subject_id, limit=limit, max_chars=max_chars):
        labels = []
        for endpoint in (relation["from"], relation["to"]):
            kind, ident = endpoint["kind"], endpoint["id"]
            if kind == "concept":
                labels.append(f"概念“{concepts_by_id.get(ident, {}).get('display_name', ident)}”")
            elif kind == "question":
                labels.append(f"题目“{questions_by_id.get(ident, {}).get('source_number') or ident}”")
            elif kind == "exam_signal":
                signal = state["signals"].get(ident, {})
                labels.append(
                    f"考试信号[{signal.get('claim', 'uncertain')}；学期:{signal.get('term') or '未知'}；{signal.get('exam_year') or '年份未知'}]“{str(signal.get('quote') or '')[:400]}”"
                )
            else:
                labels.append(f"{kind}:{ident}")
        ref = relation["source_refs"][0]
        where = f"第{ref['locator']['page']}页" if ref.get("locator", {}).get("kind") == "page" else str(ref.get("block_id"))
        line = f"- {labels[0]} —{relation['predicate']}→ {labels[1]}（{where}）"
        if used + len(line) > max_chars:
            break
        lines.append(line)
        used += len(line)
    return lines


__all__ = [
    "apply_commands",
    "context_relations",
    "create_relation",
    "fact_relations",
    "read_relations",
]
