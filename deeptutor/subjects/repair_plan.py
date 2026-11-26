"""Shared manual document-repair planning.

The old OCR paths hard-capped a request at eight pages and a parse request at
200 physical units.  Those were transport/scheduling limits masquerading as
business limits.  This module freezes a user-selected repair scope, assigns
stable target ids and derives a Budget V2 snapshot from the number of real
targets.  It never calls a model and never changes the document authority.
"""
from __future__ import annotations

from collections.abc import Mapping, Sequence
import hashlib
import json
from typing import Any

from deeptutor.subjects.learning import budget_ledger
from deeptutor.subjects.workbench_errors import WorkbenchCode, WorkbenchError

SELECTION_MODES = ("selected", "all_problems", "failed")
PROBLEM_STATUSES = frozenset(
    {"needs_review", "unreadable", "warning", "partial", "failed", "unprocessed"}
)
DEFAULT_OUTPUT_PER_CALL = 4096
DEFAULT_INPUT_PER_TARGET = 4096
DEFAULT_BATCH_TARGETS = 16
DEFAULT_MAX_ATTEMPTS_PER_TARGET = 2


def is_uuid4_like(value: Any) -> bool:
    # Avoid importing the workbench contract helper here: this module is also
    # used by lightweight scripts and tests.
    if not isinstance(value, str) or not 1 <= len(value) <= 128:
        return False
    # Workbench job ids are ``swj_<uuid4>``; accept the opaque id but reject
    # path separators, whitespace and control characters.
    return all(char.isalnum() or char in "_-" for char in value)


def force_value(value: Any) -> bool:
    if value is None:
        return False
    if not isinstance(value, bool):
        raise WorkbenchError(WorkbenchCode.INVALID_INPUT, detail="请重新选择是否强制重新识别。")
    return value


def normalize_selection(
    value: Any,
    *,
    legacy_targets: Sequence[Mapping[str, Any]] | None = None,
) -> dict[str, Any]:
    """Normalize the new selection object, retaining the legacy target path.

    ``selection=None`` and non-empty legacy targets means a selected request.
    A missing selection with no targets is not a selection and is rejected by
    the caller before any model work.
    """

    if value is None:
        if not legacy_targets:
            raise WorkbenchError(WorkbenchCode.INVALID_INPUT, detail="请明确选择问题页或全部问题页")
        if any(not isinstance(row, Mapping) for row in legacy_targets):
            raise WorkbenchError(WorkbenchCode.INVALID_INPUT, detail="页码目标必须是对象")
        return {
            "mode": "selected",
            "targets": [dict(row) for row in legacy_targets or []],
            "prior_job_id": None,
        }
    if not isinstance(value, Mapping):
        raise WorkbenchError(WorkbenchCode.INVALID_INPUT, detail="选页参数必须是对象")
    if set(value) - {"mode", "targets", "prior_job_id"}:
        raise WorkbenchError(WorkbenchCode.INVALID_INPUT, detail="选页参数包含未支持的字段")
    mode = value.get("mode")
    if mode not in SELECTION_MODES:
        raise WorkbenchError(
            WorkbenchCode.INVALID_INPUT,
            detail="请选择指定页、全部问题页或继续上次任务。",
        )
    raw_targets = value.get("targets")
    if raw_targets is None:
        raw_targets = []
    if not isinstance(raw_targets, Sequence) or isinstance(raw_targets, (str, bytes)):
        raise WorkbenchError(WorkbenchCode.INVALID_INPUT, detail="无法读取已选页，请重新选择页码。")
    if any(not isinstance(row, Mapping) for row in raw_targets):
        raise WorkbenchError(WorkbenchCode.INVALID_INPUT, detail="页码目标必须是对象")
    if legacy_targets:
        raise WorkbenchError(
            WorkbenchCode.INVALID_INPUT,
            detail="不能同时提交页码与选页方式，请只保留一种。",
        )
    prior = value.get("prior_job_id")
    if prior is not None and not is_uuid4_like(prior):
        raise WorkbenchError(WorkbenchCode.INVALID_INPUT, detail="原任务编号无效。")
    if mode == "selected":
        if not raw_targets:
            raise WorkbenchError(WorkbenchCode.INVALID_INPUT, detail="指定页模式需要至少一个页码。")
    else:
        if raw_targets:
            raise WorkbenchError(
                WorkbenchCode.INVALID_INPUT,
                detail="按问题页或上次任务识别时，无需另外指定页码。",
            )
        if mode == "failed" and not prior:
            raise WorkbenchError(WorkbenchCode.INVALID_INPUT, detail="仅重试失败页模式需要原任务编号。")
    return {
        "mode": mode,
        "targets": [dict(row) for row in raw_targets],
        "prior_job_id": prior,
    }


def target_id(page: int, asset_id: str | None, bbox: Sequence[float] | None) -> str:
    payload = json.dumps(
        {"page": int(page), "asset_id": asset_id, "bbox": list(bbox) if bbox else None},
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    )
    return "vtarget_" + hashlib.sha256(payload.encode("utf-8")).hexdigest()[:24]


def target_signature(targets: Sequence[Mapping[str, Any]]) -> str:
    rows = [
        {
            "page": int(row.get("page") or 0),
            "asset_id": row.get("asset_id"),
            "bbox": list(row["bbox"]) if row.get("bbox") else None,
            **({"occurrence_id": row["occurrence_id"]} if row.get("occurrence_id") else {}),
        }
        for row in targets
    ]
    return hashlib.sha256(
        json.dumps(rows, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).hexdigest()


def quality_signature(rows: Sequence[Mapping[str, Any]]) -> str:
    raw = [
        {"page": row.get("page"), "slide": row.get("slide"), "status": row.get("status"), "reason": row.get("reason")}
        for row in rows
    ]
    return hashlib.sha256(
        json.dumps(raw, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).hexdigest()


def all_problem_targets(
    document: Mapping[str, Any],
    *,
    source_suffix: str,
    quality_targets: Sequence[Mapping[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    """Extract every physically locatable problem unit from the base version."""

    from deeptutor.subjects import document_state

    try:
        rows = document_state.quality_pages(document)
    except Exception:
        rows = []
    targets: list[dict[str, Any]] = []
    seen: set[int] = set()
    for row in rows:
        page = row.get("page")
        status = str(row.get("status") or "")
        if type(page) is not int or page < 1 or page in seen:
            continue
        if status in PROBLEM_STATUSES:
            seen.add(page)
            targets.append({"page": page, "asset_id": None, "bbox": None,
                            "reason": status})
    for row in quality_targets or []:
        if not isinstance(row, Mapping):
            continue
        page = row.get("page")
        if type(page) is not int or page < 1 or page in seen:
            continue
        seen.add(page)
        targets.append({"page": page, "asset_id": None, "bbox": None,
                        "reason": str(row.get("reason") or "quality_gap"),
                        "region_id": row.get("region_id")})
    return sorted(targets, key=lambda row: row["page"])


def failed_targets(
    prior_metadata: Mapping[str, Any],
    results: Sequence[Mapping[str, Any]],
    *,
    targets: Sequence[Mapping[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    """Return only failed/interrupted/unprocessed targets from one prior job."""

    failed_pages = {
        int(row["page"])
        for row in results
        if isinstance(row, Mapping)
        and isinstance(row.get("page"), int)
        and row.get("status") not in {"success", "succeeded"}
    }
    plan = targets if targets is not None else (
        prior_metadata.get("targets") or prior_metadata.get("target_plan") or []
    )
    result_pages = {
        int(row["page"]) for row in results
        if isinstance(row, Mapping) and isinstance(row.get("page"), int)
    }
    # A paused or interrupted job has no result row for targets it never
    # reached; those are explicitly unprocessed, not successes.
    if plan and (
        any(str(row.get("status") or "") in {"unprocessed", "pending", "running"} for row in results)
        or len(result_pages) < len({int(row["page"]) for row in plan if isinstance(row, Mapping) and type(row.get("page")) is int})
    ):
        failed_pages |= {
            int(row["page"]) for row in plan
            if isinstance(row, Mapping) and type(row.get("page")) is int
            and int(row["page"]) not in {
                int(found["page"]) for found in results
                if isinstance(found, Mapping) and found.get("status") in {"success", "succeeded"} and isinstance(found.get("page"), int)
            }
        }
    out: list[dict[str, Any]] = []
    seen: set[tuple[int, str | None, tuple[float, ...] | None]] = set()
    for row in plan:
        if not isinstance(row, Mapping):
            continue
        page = row.get("page")
        if type(page) is not int or page < 1 or page not in failed_pages:
            continue
        bbox = tuple(float(item) for item in row["bbox"]) if row.get("bbox") else None
        key = (page, row.get("asset_id"), bbox)
        if key in seen:
            continue
        seen.add(key)
        out.append(
            {
                "page": page,
                "asset_id": row.get("asset_id"),
                "bbox": list(bbox) if bbox else None,
            }
        )
    return out


def default_budget(
    target_count: int,
    *,
    model_output_limit: int | None,
    explicit: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Derive a V2 limited snapshot for 2R target attempts."""

    if explicit is not None:
        try:
            return budget_ledger.normalize_budget(explicit)
        except budget_ledger.BudgetError as exc:
            raise WorkbenchError(WorkbenchCode.INVALID_INPUT, detail=exc.message) from exc
    count = max(1, int(target_count))
    single = DEFAULT_OUTPUT_PER_CALL
    if isinstance(model_output_limit, int) and model_output_limit > 0:
        single = min(single, model_output_limit)
    raw = {
        "version": 2,
        "mode": "limited",
        "max_wire_calls": count * DEFAULT_MAX_ATTEMPTS_PER_TARGET,
        "max_input_tokens": count * DEFAULT_MAX_ATTEMPTS_PER_TARGET * DEFAULT_INPUT_PER_TARGET,
        "max_output_tokens": count * DEFAULT_MAX_ATTEMPTS_PER_TARGET * single,
        "max_single_output": single,
        "max_concurrency": 2,
        "deadline_seconds": 86_400,
    }
    try:
        return budget_ledger.normalize_budget(raw)
    except budget_ledger.BudgetError as exc:
        raise WorkbenchError(WorkbenchCode.INVALID_INPUT, detail=exc.message) from exc


def selection_descriptor(
    *,
    selection: Mapping[str, Any],
    force: bool,
    targets: Sequence[Mapping[str, Any]],
    quality_sig: str,
) -> dict[str, Any]:
    return {
        "version": 2,
        "mode": str(selection["mode"]),
        "prior_job_id": selection.get("prior_job_id"),
        "force": bool(force),
        "target_count": len(targets),
        "targets_sha256": target_signature(targets),
        "quality_signature": quality_sig,
    }


__all__ = [
    "SELECTION_MODES",
    "DEFAULT_BATCH_TARGETS",
    "DEFAULT_MAX_ATTEMPTS_PER_TARGET",
    "normalize_selection",
    "force_value",
    "target_id",
    "target_signature",
    "quality_signature",
    "all_problem_targets",
    "failed_targets",
    "default_budget",
    "selection_descriptor",
]
