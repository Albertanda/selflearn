"""Batch review with frozen membership and whole-batch revalidation.

A preview is a durable snapshot: explicit ids, each entity's revision, the
current canonical state revision, and the exact selectable set.  Confirmation
re-reads every frozen member; one changed member rejects the entire batch.  New
candidates that appeared after preview are not part of the batch and therefore
cannot be swallowed by a stale "select all".

High-risk ``same_question`` and current-year required exam signals are excluded
from ``default_selected_ids``.  Selecting them requires an explicit
``allow_high_risk`` assertion.
"""

from __future__ import annotations

import copy
import hashlib
import json
from typing import Any, Mapping, Sequence

from deeptutor.subjects.learning import concept_proposals, concepts, relations
from deeptutor.subjects.workbench_contracts import utc_now
from deeptutor.subjects.workbench_errors import WorkbenchCode, WorkbenchError

MAX_BATCH_ITEMS = 500


def _invalid(detail: str) -> WorkbenchError:
    return WorkbenchError(WorkbenchCode.INVALID_INPUT, detail=detail)


def _canonical(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), default=str)


def _hash(value: Any) -> str:
    return hashlib.sha256(_canonical(value).encode("utf-8")).hexdigest()


def _public_batch(batch: Mapping[str, Any]) -> dict[str, Any]:
    return copy.deepcopy(dict(batch))


def _relation_item(subject_id: str, relation_id: str, record: Mapping[str, Any], state: Mapping[str, Any]) -> dict[str, Any]:
    view = relations._public_relation(subject_id, record, state)
    return {
        "kind": "relation",
        "id": relation_id,
        "revision": str(view.get("revision") or ""),
        "predicate": view.get("predicate"),
        "from": view.get("from"),
        "to": view.get("to"),
        "review_state": view.get("review_state"),
        "validity": view.get("validity"),
        "risk": bool(view.get("risk")),
        "high_risk": bool(view.get("high_risk")),
        "source_refs": view.get("source_refs") or [],
        "summary": f"{view.get('predicate')}: {view.get('from', {}).get('kind')} {view.get('from', {}).get('id')} -> {view.get('to', {}).get('kind')} {view.get('to', {}).get('id')}",
    }


def _proposal_item(proposal: Mapping[str, Any], state: Mapping[str, Any], subject_id: str) -> dict[str, Any]:
    refs = list(proposal.get("source_refs") or [])
    return {
        "kind": "concept_proposal",
        "id": str(proposal["id"]),
        "revision": _hash({"proposal": proposal, "concept_revisions": {str(key): (state["concepts"].get(str(key)) or {}).get("payload", {}).get("revision") for key in (proposal.get("from_concept_id"), proposal.get("to_concept_id"))}}),
        "predicate": proposal.get("predicate"),
        "from_concept_id": proposal.get("from_concept_id"),
        "to_concept_id": proposal.get("to_concept_id"),
        "literals": list(proposal.get("literals") or []),
        "review_state": "proposed",
        "validity": concepts.refs_validity(subject_id, refs) if refs else "current",
        "risk": bool(proposal.get("risk")),
        "high_risk": bool(proposal.get("high_risk")),
        "source_refs": list(proposal.get("source_refs") or []),
        "summary": f"{' / '.join(proposal.get('literals') or [])} -> {proposal.get('to_concept_id')}",
    }


def _empty_batch(batch_id: str, kind: str, state_revision: str, items: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    high = [str(item["id"]) for item in items if item.get("high_risk")]
    blocked = [str(item["id"]) for item in items if item.get("validity") not in (None, "current")]
    default = [str(item["id"]) for item in items if item["id"] not in high and item["id"] not in blocked]
    return {
        "batch_id": batch_id,
        "kind": kind,
        "status": "preview",
        "snapshot_revision": state_revision,
        "created_at": utc_now(),
        "items": [dict(item) for item in items],
        "high_risk_ids": high,
        "blocked_ids": blocked,
        "default_selected_ids": default,
        "selected_ids": [],
        "review_state": None,
        "operation_id": None,
        "confirmed_at": None,
        "undone_at": None,
    }


def preview(
    subject_id: str,
    *,
    request_id: str,
    expected_revision: str,
    kind: str = "relation",
    entity_ids: Sequence[str] | None = None,
    include_high_risk: bool = False,
) -> dict[str, Any]:
    if kind not in ("relation", "concept"):
        raise _invalid("审核批次类型非法")

    def mutate(state: dict[str, Any]) -> dict[str, Any]:
        items = []
        if kind == "relation":
            wanted = set(str(item) for item in entity_ids) if entity_ids is not None else None
            for relation_id in sorted(state["relations"]):
                record = state["relations"][relation_id]
                view = relations._public_relation(subject_id, record, state)
                if view["review_state"] not in ("proposed", "confirmed", "rejected"):
                    continue
                if wanted is not None and relation_id not in wanted:
                    continue
                if wanted is None and view["review_state"] != "proposed":
                    continue
                items.append(_relation_item(subject_id, relation_id, record, state))
        else:
            proposals = concept_proposals.propose(subject_id, max_candidates=MAX_BATCH_ITEMS)["proposals"]
            wanted = set(str(item) for item in entity_ids) if entity_ids is not None else None
            for proposal in proposals:
                if wanted is not None and proposal["id"] not in wanted:
                    continue
                items.append(_proposal_item(proposal, state, subject_id))
        if wanted is not None and wanted != {str(item["id"]) for item in items}:
            raise _invalid("审核成员不存在")
        if not items:
            raise _invalid("没有可审核的候选")
        if len(items) > MAX_BATCH_ITEMS:
            raise _invalid("审核批次过大")
        batch_id = "bat_" + _hash({"subject": subject_id, "kind": kind, "items": [[i["id"], i.get("revision")] for i in items], "revision": state["revision"]})[:24]
        batch = _empty_batch(batch_id, kind, str(state["revision"]), items)
        if include_high_risk:
            batch["default_selected_ids"] = [
                str(item["id"]) for item in items if item.get("validity") in (None, "current")
            ]
        state["review_batches"][batch_id] = batch
        return {"batch": _public_batch(batch)}

    return concepts.run_command(
        subject_id,
        request_id=request_id,
        expected_revision=expected_revision,
        action="review_preview",
        payload={"kind": kind, "entity_ids": list(entity_ids or []) if entity_ids is not None else None, "include_high_risk": include_high_risk},
        mutate=mutate,
    )


def get_batch(subject_id: str, batch_id: str) -> dict[str, Any]:
    state = concepts.read_state(subject_id)
    batch = state["review_batches"].get(batch_id)
    if batch is None:
        raise _invalid("审核批次不存在")
    return {"batch": _public_batch(batch), "revision": state["revision"]}


def _revalidate_batch(subject_id: str, state: Mapping[str, Any], batch: Mapping[str, Any]) -> None:
    for item in batch.get("items") or []:
        if item.get("kind") == "relation":
            record = state["relations"].get(str(item["id"]))
            if record is None or str(record["payload"].get("revision") or "") != str(item.get("revision")):
                raise WorkbenchError(WorkbenchCode.REVIEW_CONFLICT, detail="批次成员已变化")
            view = relations._public_relation(subject_id, record, state)
            if view.get("source_refs") != item.get("source_refs") or view.get("from") != item.get("from") or view.get("to") != item.get("to"):
                raise WorkbenchError(WorkbenchCode.REVIEW_CONFLICT, detail="批次快照已变化")
            if view.get("validity") != "current":
                raise WorkbenchError(WorkbenchCode.REVIEW_CONFLICT, detail="批次来源已变化")
            if view.get("review_state") not in ("proposed", "confirmed", "rejected"):
                raise WorkbenchError(WorkbenchCode.REVIEW_CONFLICT)
        else:
            # A proposal is deterministic; it is re-derived and must still
            # exist with the same target/literal pair.
            current = {row["id"]: row for row in concept_proposals.propose(subject_id, max_candidates=MAX_BATCH_ITEMS)["proposals"]}
            proposal = current.get(str(item["id"]))
            if proposal is None or _proposal_item(proposal, state, subject_id) != item:
                raise WorkbenchError(WorkbenchCode.REVIEW_CONFLICT, detail="候选已变化")
            refs = item.get("source_refs") or []
            if refs and concepts.refs_validity(subject_id, refs) != "current":
                raise WorkbenchError(WorkbenchCode.REVIEW_CONFLICT, detail="批次来源已变化")


def confirm(
    subject_id: str,
    batch_id: str,
    *,
    request_id: str,
    expected_revision: str,
    selected_ids: Sequence[str],
    review_state: str = "confirmed",
    allow_high_risk: bool = False,
) -> dict[str, Any]:
    if review_state not in ("confirmed", "rejected"):
        raise _invalid("审核状态只能为 confirmed/rejected")
    requested = [str(item) for item in selected_ids]
    if len(requested) != len(set(requested)) or not requested:
        raise _invalid("selected_ids 必须是非空且不重复的数组")

    def mutate(state: dict[str, Any]) -> dict[str, Any]:
        batch = state["review_batches"].get(batch_id)
        if batch is None:
            raise _invalid("审核批次不存在")
        if batch.get("status") != "preview":
            raise WorkbenchError(WorkbenchCode.REVIEW_CONFLICT, detail="该批次已处理")
        _revalidate_batch(subject_id, state, batch)
        frozen = {str(item["id"]): item for item in batch.get("items") or []}
        unknown = [item for item in requested if item not in frozen]
        if unknown:
            raise WorkbenchError(WorkbenchCode.REVIEW_CONFLICT, detail="选择项不在冻结批次中")
        high = set(batch.get("high_risk_ids") or [])
        if high.intersection(requested) and not allow_high_risk:
            raise WorkbenchError(WorkbenchCode.REVIEW_CONFLICT, detail="高风险项需要显式确认")
        before_relations: dict[str, Any] = {}
        before_signals: dict[str, Any] = {}
        before_concepts: dict[str, Any] = {}
        created_relation_ids: list[str] = []
        if batch.get("kind") == "relation":
            for relation_id in requested:
                record = state["relations"][relation_id]
                before_relations[relation_id] = copy.deepcopy(record)
                payload = record["payload"]
                if review_state == "confirmed":
                    relations._validate_assertion(state, subject_id, payload)
                payload["review_state"] = review_state
                payload["revision"] = "rrev_" + _hash({"id": relation_id, "state": review_state, "nonce": utc_now()})[:28]
                if payload.get("predicate") == "exam_signal":
                    signal = state["signals"].get(payload["from"]["id"])
                    if signal is not None:
                        before_signals.setdefault(signal["signal_id"], copy.deepcopy(signal))
                        signal["review_state"] = review_state
                        state["signals"][signal["signal_id"]] = signal
            relations._validate_graph(state)
        else:
            for proposal_id in requested:
                item = frozen[proposal_id]
                target = str(item.get("to_concept_id") or "")
                record = state["concepts"].get(target)
                if record is None or record["status"] != "active":
                    raise WorkbenchError(WorkbenchCode.REVIEW_CONFLICT, detail="候选目标已变化")
                before_concepts[target] = copy.deepcopy(record)
                literal = (item.get("literals") or [""])[0]
                alias = {
                    "language": "und",
                    "literal": str(literal),
                    "origin": "ai_inferred",
                    "evidence": [],
                    "review_state": review_state,
                }
                existing = {
                    (a["language"], a["literal"].casefold(), a["origin"])
                    for a in record["payload"].get("aliases") or []
                }
                if (alias["language"], alias["literal"].casefold(), alias["origin"]) not in existing:
                    record["payload"]["aliases"].append(alias)
                    record["payload"]["revision"] = "crev_" + _hash({"id": target, "nonce": utc_now()})[:28]
                    record["updated_at"] = utc_now()
                    state["concepts"][target] = record
        operation_id = concepts.new_id("op")
        after_relations = {
            key: str(state["relations"][key]["payload"].get("revision"))
            for key in before_relations
            if key in state["relations"]
        }
        state["operations"][operation_id] = {
            "domain": "review",
            "operation_id": operation_id,
            "action": "review_confirm",
            "batch_id": batch_id,
            "before_relations": copy.deepcopy(before_relations),
            "before_signals": copy.deepcopy(before_signals),
            "before_concepts": copy.deepcopy(before_concepts),
            "after_relations": after_relations,
            "after_concepts": {key: str(state["concepts"][key]["payload"].get("revision")) for key in before_concepts},
            "after_signals": {key: _hash(state["signals"][key]) for key in before_signals},
            "selected_ids": requested,
            "review_state": review_state,
            "created_at": utc_now(),
            "undone_at": None,
        }
        batch["status"] = review_state
        batch["selected_ids"] = requested
        batch["review_state"] = review_state
        batch["operation_id"] = operation_id
        batch["confirmed_at"] = utc_now()
        state["review_batches"][batch_id] = batch
        return {
            "batch": _public_batch(batch),
            "operation_id": operation_id,
            "updated": requested,
        }

    return concepts.run_command(
        subject_id,
        request_id=request_id,
        expected_revision=expected_revision,
        action="review_confirm",
        payload={"batch_id": batch_id, "selected_ids": requested, "review_state": review_state, "allow_high_risk": allow_high_risk},
        mutate=mutate,
    )


def undo(
    subject_id: str,
    operation_id: str,
    *,
    request_id: str,
    expected_revision: str,
) -> dict[str, Any]:
    def mutate(state: dict[str, Any]) -> dict[str, Any]:
        operation = state["operations"].get(operation_id)
        if operation is None or operation.get("domain") != "review":
            raise _invalid("审核撤销操作不存在")
        if operation.get("undone_at"):
            raise WorkbenchError(WorkbenchCode.REVIEW_CONFLICT, detail="该审核已撤销")
        for relation_id, expected in (operation.get("after_relations") or {}).items():
            current = state["relations"].get(relation_id)
            if current is None or str(current["payload"].get("revision")) != str(expected):
                raise WorkbenchError(WorkbenchCode.REVIEW_CONFLICT, detail="审核后关系已修改")
        for concept_id, expected in (operation.get("after_concepts") or {}).items():
            current = state["concepts"].get(concept_id)
            if current is None or str(current["payload"].get("revision")) != str(expected):
                raise WorkbenchError(WorkbenchCode.REVIEW_CONFLICT, detail="审核后概念已修改")
        for signal_id, expected in (operation.get("after_signals") or {}).items():
            current = state["signals"].get(signal_id)
            if current is None or _hash(current) != expected:
                raise WorkbenchError(WorkbenchCode.REVIEW_CONFLICT, detail="审核后考试信号已修改")
        if (operation.get("before_concepts") and not operation.get("after_concepts")) or (operation.get("before_signals") and not operation.get("after_signals")):
            raise WorkbenchError(WorkbenchCode.REVIEW_CONFLICT, detail="旧审核缺少版本快照")
        for relation_id, snapshot in (operation.get("before_relations") or {}).items():
            state["relations"][relation_id] = copy.deepcopy(snapshot)
        for signal_id, snapshot in (operation.get("before_signals") or {}).items():
            state["signals"][signal_id] = copy.deepcopy(snapshot)
        for concept_id, snapshot in (operation.get("before_concepts") or {}).items():
            current = state["concepts"].get(concept_id)
            if current is None:
                raise WorkbenchError(WorkbenchCode.REVIEW_CONFLICT)
            state["concepts"][concept_id] = copy.deepcopy(snapshot)
        operation["undone_at"] = utc_now()
        batch = state["review_batches"].get(str(operation.get("batch_id") or ""))
        if batch is not None:
            batch["status"] = "undone"
            batch["undone_at"] = utc_now()
            state["review_batches"][batch["batch_id"]] = batch
        return {"operation_id": operation_id, "restored": True}

    return concepts.run_command(
        subject_id,
        request_id=request_id,
        expected_revision=expected_revision,
        action="review_undo",
        payload={"operation_id": operation_id},
        mutate=mutate,
    )


def legacy_projection(subject_id: str) -> dict[str, Any]:
    """Read-only map for old consumers; missing links remain explicit."""
    state = concepts.read_state(subject_id)
    publication = state.get("source_publication") or {}
    confirmed = [
        relations._public_relation(subject_id, record, state)
        for record in state["relations"].values()
        if record["payload"].get("review_state") == "confirmed"
    ]
    confirmed = [row for row in confirmed if row.get("validity") == "current"]
    return {
        "revision": state["revision"],
        "index_revision": publication.get("index_revision"),
        "concept_map": dict(publication.get("concept_map") or {}),
        "question_map": dict(publication.get("question_map") or {}),
        "relations": confirmed,
        "legacy_unmapped": [
            {"legacy_id": key, **copy.deepcopy(value)}
            for key, value in state["legacy"].items()
            if value.get("status") == "legacy_unmapped"
        ][:500],
    }


__all__ = ["confirm", "get_batch", "legacy_projection", "preview", "undo"]
