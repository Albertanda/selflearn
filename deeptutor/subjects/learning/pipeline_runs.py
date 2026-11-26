"""Durable upload coordination runs (C08).

A pipeline run is the durable intent around the existing workbench jobs.  It
does not replace job leases, authorisation or provider budgets: the existing
``workbench_jobs`` record remains the execution authority, while this module
keeps a versioned, CAS-updated projection of stages and child jobs in the
subject-scoped :class:`LearningRepository`.

The module is safe to call from a worker: every write re-reads the run, uses
the repository revision for CAS, and retries a bounded number of conflicts.
Reads never create the learning directory.  No host path, credential or raw
provider error is stored in the run.
"""

from __future__ import annotations

import copy
from dataclasses import dataclass
from datetime import datetime, timezone
import hashlib
import re
from typing import Any, Callable, Mapping, Sequence
import uuid

from deeptutor.subjects.learning import contracts
from deeptutor.subjects.learning.repository import (
    NEW_REVISION,
    LearningRepository,
    RepositoryRevisionConflict,
)

PIPELINE_POLICY_REVISION = "pipeline-policy-v1"
COLLECTION = "pipeline_runs"
UPLOAD_STAGES = ("document_parse", "quality", "publish", "retrieval_index")
TERMINAL_STEP_STATUSES = frozenset(
    {"completed", "skipped", "failed", "blocked_configuration", "budget_exhausted"}
)
_RUN_ID_RE = re.compile(r"^run_[0-9a-f]{24}$")
_UUID4_RE = re.compile(
    r"^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$"
)


def utc_now() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def owner_scope_for(path_service: Any) -> str:
    """Derive a stable, non-secret scope from the trusted workspace boundary."""

    workspace = str(path_service.get_workspace_dir().resolve())
    return "workspace_" + hashlib.sha256(workspace.encode("utf-8")).hexdigest()[:32]


def run_id_for(request_id: str, material_ids: Sequence[str]) -> str:
    if not isinstance(request_id, str) or _UUID4_RE.fullmatch(request_id) is None:
        raise ValueError("request_id must be a lowercase UUID4")
    ids = sorted({str(item) for item in material_ids if str(item)})
    if not ids:
        raise ValueError("pipeline run needs at least one material")
    digest = hashlib.sha256(
        f"{request_id}\0{','.join(ids)}".encode("utf-8")
    ).hexdigest()
    return "run_" + digest[:24]


def _repository(subject_id: str, repository: LearningRepository | None) -> LearningRepository:
    if repository is not None:
        if repository.subject_id != subject_id:
            raise ValueError("repository subject does not match")
        return repository
    from deeptutor.services.path_service import get_path_service

    service = get_path_service()
    return LearningRepository.for_path_service(
        service,
        owner_scope=owner_scope_for(service),
        subject_id=subject_id,
    )


def _zero_budget() -> dict[str, Any]:
    # The durable run does not replace the legacy worker's local bounds.
    # The unified C07 reservation/usage ledger is implemented in SL-03.
    # Zero means "this record does not itself authorise another provider call";
    # the child job remains the execution/budget authority for the legacy path.
    return {
        "max_wire_calls": 0,
        "max_input_tokens": 0,
        "max_output_tokens": 0,
        "max_single_output": 0,
        "max_concurrency": 1,
        "deadline_at": None,
    }


def _new_payload(
    *,
    run_id: str,
    material_ids: Sequence[str],
    request_id: str,
    job_id: str | None,
    auto_publish: bool,
    created_at: str,
    kind: str = 'retrieval_index',
) -> dict[str, Any]:
    ids = sorted({str(item) for item in material_ids if str(item)})
    stages = [
        {
            "stage": stage,
            "status": "queued",
            "reason": None,
            "started_at": None,
            "finished_at": None,
        }
        for stage in UPLOAD_STAGES
    ]
    child_jobs = []
    if job_id:
        child_jobs.append(
            {"stage": "retrieval_index", "job_id": str(job_id), "kind": kind}
        )
    payload = {
        "run_id": run_id,
        "material_ids": ids,
        "stages": stages,
        "snapshot": {"text_revisions": {}, "generation_id": None},
        "policy": {
            "auto_publish": bool(auto_publish),
            "auto_extract": False,
            "policy_revision": PIPELINE_POLICY_REVISION,
        },
        "budget": _zero_budget(),
        "status": "queued",
        "child_job_refs": child_jobs,
        "checkpoint": {
            "completed_steps": [],
            "failed_steps": [],
            "last_step": None,
            "updated_at": created_at,
        },
    }
    # Request id is used only for the repository idempotency receipt. It is not
    # stored in the payload and never appears in a public projection.
    _ = request_id
    return contracts.validate_pipeline_run(payload)


@dataclass(frozen=True)
class RunContext:
    run_id: str
    request_id: str
    material_ids: tuple[str, ...]
    auto_publish: bool


def context_from_job(job: Mapping[str, Any]) -> RunContext | None:
    metadata = job.get("metadata")
    if not isinstance(metadata, Mapping):
        return None
    run_id = metadata.get("pipeline_run_id")
    request_id = metadata.get("pipeline_request_id")
    ids = metadata.get("pipeline_material_ids")
    if (
        not isinstance(run_id, str)
        or _RUN_ID_RE.fullmatch(run_id) is None
        or not isinstance(request_id, str)
        or _UUID4_RE.fullmatch(request_id) is None
        or not isinstance(ids, list)
        or not ids
    ):
        return None
    material_ids = tuple(sorted({str(item) for item in ids if str(item)}))
    if run_id_for(request_id, material_ids) != run_id:
        return None
    return RunContext(
        run_id=run_id,
        request_id=request_id,
        material_ids=material_ids,
        auto_publish=bool(metadata.get("pipeline_auto_publish")),
    )


def _terminal_from_job(payload: dict[str, Any], job: Mapping[str, Any]) -> dict[str, Any]:
    status = str(job.get("status") or "")
    if status not in {"completed", "failed", "cancelled", "interrupted"}:
        return payload
    now = str(job.get("updated_at") or payload["checkpoint"]["updated_at"])
    rows = payload["stages"]
    if status == "completed":
        for row in rows:
            row["status"] = "skipped" if row["stage"] == "publish" else "completed"
            row["started_at"] = None
            row["finished_at"] = now
            row["reason"] = "initial_publication_not_signalled" if row["stage"] == "publish" else None
        payload["status"] = "completed"
    elif status == "cancelled":
        for row in rows:
            row["status"] = "skipped"
            row["started_at"] = None
            row["finished_at"] = now
            row["reason"] = "job_cancelled"
        payload["status"] = "cancelled"
    else:
        error = job.get("error") if isinstance(job.get("error"), Mapping) else {}
        reason = str(error.get("code") or ("job_interrupted" if status == "interrupted" else "job_failed"))[:512]
        for row in rows:
            if row["stage"] == "retrieval_index":
                row["status"] = "failed"
                row["reason"] = reason
                row["started_at"] = None
                row["finished_at"] = now
            else:
                row["status"] = "skipped"
                row["reason"] = "dependency_failed"
                row["started_at"] = None
                row["finished_at"] = now
        payload["status"] = "failed"
    payload["checkpoint"]["completed_steps"] = [
        str(row["stage"]) for row in rows if row["status"] in {"completed", "skipped"}
    ]
    payload["checkpoint"]["failed_steps"] = [
        str(row["stage"]) for row in rows if row["status"] == "failed"
    ]
    payload["checkpoint"]["last_step"] = "retrieval_index"
    payload["checkpoint"]["updated_at"] = now
    return contracts.validate_pipeline_run(payload)


def ensure_from_job(
    subject_id: str,
    job: Mapping[str, Any],
    *,
    repository: LearningRepository | None = None,
) -> dict[str, Any] | None:
    """Create the durable run implied by an upload job, if it is missing.

    The upload response and a racing worker use the same job metadata and the
    job's immutable ``created_at``, so both build an identical payload and the
    repository request id replays rather than conflicting.
    """

    context = context_from_job(job)
    if context is None:
        return None
    repo = _repository(subject_id, repository)
    existing = repo.get(COLLECTION, context.run_id)
    if existing is not None:
        return existing
    job_id = str(job.get("job_id") or "") or None
    created_at = str(job.get("created_at") or utc_now())
    payload = _new_payload(
        run_id=context.run_id,
        material_ids=context.material_ids,
        request_id=context.request_id,
        job_id=job_id,
        auto_publish=context.auto_publish,
        created_at=created_at,
        kind=str((job or {}).get('kind') or 'retrieval_index'),
    )
    payload = _terminal_from_job(payload, job)
    try:
        result = repo.put(
            COLLECTION,
            context.run_id,
            payload,
            expected_revision=NEW_REVISION,
            request_id=context.request_id,
        )
        return result["payload"]
    except RepositoryRevisionConflict:
        return repo.get(COLLECTION, context.run_id)
    except Exception:
        # A racing worker may have won the create; re-read once. A real IO or
        # corruption failure is re-raised, never hidden as "no run".
        current = repo.get(COLLECTION, context.run_id)
        if current is not None:
            return current
        raise


def create_for_upload(
    subject_id: str,
    *,
    request_id: str,
    material_ids: Sequence[str],
    job_id: str,
    auto_publish: bool,
    repository: LearningRepository | None = None,
) -> dict[str, Any]:
    repo = _repository(subject_id, repository)
    run_id = run_id_for(request_id, material_ids)
    existing = repo.get(COLLECTION, run_id)
    if existing is not None:
        return existing
    job = None
    try:
        from deeptutor.subjects import workbench_jobs

        job = workbench_jobs.read_job(subject_id, job_id)
        created_at = str(job.get("created_at") or utc_now())
    except Exception:
        created_at = utc_now()
    payload = _new_payload(
        run_id=run_id,
        material_ids=material_ids,
        request_id=request_id,
        job_id=job_id,
        auto_publish=auto_publish,
        created_at=created_at,
        kind=str((job or {}).get('kind') or 'retrieval_index'),
    )
    if job is not None:
        payload = _terminal_from_job(payload, job)
    try:
        result = repo.put(
            COLLECTION,
            run_id,
            payload,
            expected_revision=NEW_REVISION,
            request_id=request_id,
        )
        return result["payload"]
    except RepositoryRevisionConflict:
        current = repo.get(COLLECTION, run_id)
        if current is None:
            raise
        return current


def _status_from_stages(stages: Sequence[Mapping[str, Any]]) -> str:
    statuses = {str(row.get("status") or "queued") for row in stages}
    if "failed" in statuses:
        return "failed"
    if "blocked_configuration" in statuses:
        return "blocked_configuration"
    if "budget_exhausted" in statuses:
        return "budget_exhausted"
    if "awaiting_review" in statuses:
        return "awaiting_review"
    if "running" in statuses:
        return "running"
    if statuses <= {"completed", "skipped"}:
        return "completed"
    return "queued"


def _apply_stage(
    run: dict[str, Any],
    stage: str,
    status: str,
    *,
    reason: str | None,
    now: str,
) -> None:
    rows = run.get("stages")
    if not isinstance(rows, list):
        raise ValueError("pipeline run stages are invalid")
    row = next((item for item in rows if item.get("stage") == stage), None)
    if row is None:
        raise ValueError("unknown pipeline stage")
    if status not in contracts.PIPELINE_STEP_STATUS:
        raise ValueError("unknown pipeline step status")
    row["status"] = status
    if reason is not None:
        row["reason"] = str(reason)[:512]
    elif status not in {"failed", "blocked_configuration", "budget_exhausted"}:
        row["reason"] = None
    if status in {"running", "completed", "failed", "blocked_configuration", "budget_exhausted", "awaiting_review"} and not row.get("started_at"):
        row["started_at"] = now
    if status in TERMINAL_STEP_STATUSES:
        row["finished_at"] = now
    else:
        row["finished_at"] = None
    checkpoint = run.setdefault("checkpoint", {})
    checkpoint["completed_steps"] = [
        str(item["stage"])
        for item in rows
        if item.get("status") in {"completed", "skipped"}
    ]
    checkpoint["failed_steps"] = [
        str(item["stage"])
        for item in rows
        if item.get("status") in {"failed", "blocked_configuration", "budget_exhausted"}
    ]
    checkpoint["last_step"] = stage
    checkpoint["updated_at"] = now
    run["status"] = _status_from_stages(rows)


def _mutate_run(
    subject_id: str,
    run_id: str,
    mutate: Callable[[dict[str, Any]], None],
    *,
    repository: LearningRepository | None = None,
) -> dict[str, Any] | None:
    repo = _repository(subject_id, repository)
    for _attempt in range(3):
        current = repo.get(COLLECTION, run_id)
        if current is None:
            return None
        candidate = copy.deepcopy(current)
        mutate(candidate)
        if candidate == current:
            return current
        contracts.validate_pipeline_run(candidate)
        try:
            result = repo.put(
                COLLECTION,
                run_id,
                candidate,
                expected_revision=str(current.get("revision") or ""),
                request_id=str(uuid.uuid4()),
            )
            return result["payload"]
        except RepositoryRevisionConflict:
            continue
    raise RepositoryRevisionConflict(str((repo.get(COLLECTION, run_id) or {}).get("revision") or ""))


def _mutate_for_job(
    subject_id: str,
    job_id: str,
    mutate: Callable[[dict[str, Any]], None],
    *,
    repository: LearningRepository | None = None,
    ensure: bool = True,
    takeover: bool = False,
    terminal: str | None = None,
) -> dict[str, Any] | None:
    from deeptutor.subjects import workbench_jobs

    try:
        job = workbench_jobs.read_job(subject_id, job_id)
    except Exception:
        return None
    if ensure:
        run = ensure_from_job(subject_id, job, repository=repository)
    else:
        context = context_from_job(job)
        run = (
            _repository(subject_id, repository).get(COLLECTION, context.run_id)
            if context is not None
            else None
        )
    if run is None:
        return None
    def guarded(candidate: dict[str, Any]) -> None:
        latest = workbench_jobs.read_job(subject_id, job_id)
        child_ids = {row["job_id"] for row in candidate["child_job_refs"] if row["stage"] == "retrieval_index"}
        if job_id not in child_ids:
            if not takeover or latest.get("retry_of") not in child_ids:
                return
        if terminal is None:
            if latest.get("cancel_requested") or latest.get("status") not in {"queued", "running"}:
                return
            # A failed preparation unit is not a terminal child job: the
            # worker may still publish/index other qualified units. Trust
            # the durable job status above, not an interim aggregate failure.
            if not takeover and candidate.get("status") in {"cancelled", "completed"}:
                return
        elif terminal == "cancelled":
            if not latest.get("cancel_requested") and latest.get("status") != "cancelled":
                return
        elif latest.get("status") != terminal or latest.get("cancel_requested"):
            return
        mutate(candidate)

    # Job transitions use this same short lock; a cancellation cannot slip
    # between validation and the repository CAS commit.
    with workbench_jobs._job_transaction(subject_id):
        return _mutate_run(subject_id, str(run["run_id"]), guarded, repository=repository)


def _replace_child_job(run: dict[str, Any], job_id: str, kind: str) -> None:
    refs = [
        row for row in run.get("child_job_refs") or []
        if row.get('stage') != 'retrieval_index'
    ]
    refs.append({"stage": "retrieval_index", "job_id": str(job_id), "kind": str(kind)[:128]})
    run["child_job_refs"] = refs


def job_started(
    subject_id: str,
    job_id: str,
    *,
    repository: LearningRepository | None = None,
) -> dict[str, Any] | None:
    from deeptutor.subjects import workbench_jobs

    try:
        job = workbench_jobs.read_job(subject_id, job_id)
    except Exception:
        return None
    ensure_from_job(subject_id, job, repository=repository)

    def _mutate(run: dict[str, Any]) -> None:
        now = utc_now()
        previous_ids = {row["job_id"] for row in run["child_job_refs"]}
        if job_id in previous_ids and run.get("status") == "running":
            return
        _replace_child_job(run, job_id, str(job.get("kind") or "retrieval_index"))
        if job_id not in previous_ids or run.get("status") in {
            "failed", "cancelled", "blocked_configuration", "budget_exhausted", "partial"
        }:
            for row in run["stages"]:
                row.update(
                    {"status": "queued", "reason": None, "started_at": None, "finished_at": None}
                )
            run["checkpoint"] = {
                "completed_steps": [],
                "failed_steps": [],
                "last_step": None,
                "updated_at": now,
            }
        _apply_stage(run, "document_parse", "running", reason=None, now=now)

    return _mutate_for_job(subject_id, job_id, _mutate, repository=repository, takeover=True)


def preparation_finished(
    subject_id: str,
    job_id: str,
    rows: Sequence[Mapping[str, Any]],
    *,
    repository: LearningRepository | None = None,
) -> dict[str, Any] | None:
    """Project the existing source-preparation rows into parse/quality stages."""

    def _mutate(run: dict[str, Any]) -> None:
        now = utc_now()
        statuses = [str(row.get("state") or "") for row in rows]
        qualities = [str(row.get("quality") or "") for row in rows]
        if not rows:
            _apply_stage(run, "document_parse", "skipped", reason="source_already_prepared", now=now)
            _apply_stage(run, "quality", "skipped", reason="source_already_prepared", now=now)
            return
        if any(status == "failed" for status in statuses):
            _apply_stage(run, "document_parse", "completed", reason=None, now=now)
            _apply_stage(run, "quality", "failed", reason="source_preparation_failed", now=now)
        elif any(status == "unsupported" for status in statuses):
            _apply_stage(run, "document_parse", "completed", reason=None, now=now)
            _apply_stage(run, "quality", "blocked_configuration", reason="source_unsupported", now=now)
        else:
            _apply_stage(run, "document_parse", "completed", reason=None, now=now)
            review = any(
                status == "partial" or (quality and quality not in {"complete", "pass"})
                for status, quality in zip(statuses, qualities)
            )
            _apply_stage(
                run,
                "quality",
                "awaiting_review" if review else "completed",
                reason="quality_needs_review" if review else None,
                now=now,
            )

    return _mutate_for_job(subject_id, job_id, _mutate, repository=repository)


def publication_finished(
    subject_id: str,
    job_id: str,
    result: Mapping[str, Any],
    *,
    repository: LearningRepository | None = None,
) -> dict[str, Any] | None:
    """Project the guarded first-publication result onto the publish stage."""

    status = str(result.get("status") or "failed")
    reason = str(result.get("update_status") or "")
    if status == "published":
        stage_status = "completed"
        safe_reason = None
    elif status == "awaiting_review":
        stage_status = "awaiting_review"
        safe_reason = "initial_publication_needs_review"
    elif status == "blocked_configuration":
        stage_status = "blocked_configuration"
        safe_reason = "initial_publication_blocked"
    elif status == "cancelled":
        stage_status = "awaiting_review"
        safe_reason = "cancelled_before_publish"
    else:
        stage_status = "failed"
        safe_reason = "initial_publication_failed" if reason == "failed" else "initial_publication_failed"

    def _mutate(run: dict[str, Any]) -> None:
        now = utc_now()
        _apply_stage(run, "publish", stage_status, reason=safe_reason, now=now)
        text_revisions = result.get("text_revisions")
        if isinstance(text_revisions, Mapping) and text_revisions:
            run["snapshot"] = {
                "text_revisions": {
                    str(key): str(value) for key, value in text_revisions.items()
                },
                "generation_id": result.get("generation_id"),
            }
        run["checkpoint"]["updated_at"] = now

    return _mutate_for_job(subject_id, job_id, _mutate, repository=repository)


def indexing_started(
    subject_id: str,
    job_id: str,
    *,
    repository: LearningRepository | None = None,
) -> dict[str, Any] | None:
    def _mutate(run: dict[str, Any]) -> None:
        now = utc_now()
        # SL-02-04 replaces this compatibility skip with the guarded initial
        # text/generation publication. Until then the existing retrieval path
        # still indexes the effective text and must not claim a new publication.
        publish = next(row for row in run["stages"] if row["stage"] == "publish")
        if publish["status"] == "queued":
            _apply_stage(
                run,
                "publish",
                "skipped",
                reason="initial_publication_handled_by_index_compatibility",
                now=now,
            )
        _apply_stage(run, "retrieval_index", "running", reason=None, now=now)

    return _mutate_for_job(subject_id, job_id, _mutate, repository=repository)


def sync_job_terminal(
    subject_id: str,
    job_id: str,
    *,
    status: str,
    error_code: str | None = None,
    kind: str | None = None,
    repository: LearningRepository | None = None,
) -> dict[str, Any] | None:
    """Reconcile a terminal workbench job; safe to call for non-pipeline jobs."""

    def _mutate(run: dict[str, Any]) -> None:
        now = utc_now()
        rows = run["stages"]
        if kind == "document_prepare" and status == "completed":
            _apply_stage(run, "retrieval_index", "skipped", reason="manual_build_required", now=now)
            run["status"] = _status_from_stages(rows)
            return
        if status == "failed" and error_code in {
            "workbench_document_review_required",
            "workbench_document_blocked",
        }:
            publish = next(row for row in rows if row["stage"] == "publish")
            if publish["status"] in {"awaiting_review", "blocked_configuration"}:
                _apply_stage(
                    run,
                    "retrieval_index",
                    "skipped",
                    reason="publication_not_ready",
                    now=now,
                )
                run["status"] = _status_from_stages(rows)
                return
        if status == "completed":
            for row in rows:
                if row["status"] in {"queued", "running"}:
                    _apply_stage(
                        run,
                        str(row["stage"]),
                        "skipped" if row["stage"] == "publish" and row["status"] == "queued" else "completed",
                        reason="no_stage_signal" if row["stage"] != "publish" else "initial_publication_not_signalled",
                        now=now,
                    )
            _apply_stage(run, "retrieval_index", "completed", reason=None, now=now)
            run["status"] = _status_from_stages(rows)
        elif status == "cancelled":
            for row in rows:
                if row["status"] in {"queued", "running", "awaiting_review"}:
                    _apply_stage(run, str(row["stage"]), "skipped", reason="job_cancelled", now=now)
            run["status"] = "cancelled"
            run["checkpoint"]["failed_steps"] = []
            run["checkpoint"]["updated_at"] = now
        else:
            reason = str(error_code or status or "job_failed")[:512]
            target = next(
                (row for row in rows if row["status"] == "running"),
                next((row for row in rows if row["stage"] == "retrieval_index"), rows[-1]),
            )
            _apply_stage(run, str(target["stage"]), "failed", reason=reason, now=now)
            for row in rows:
                if row["status"] == "queued":
                    _apply_stage(run, str(row["stage"]), "skipped", reason="dependency_failed", now=now)
            run["status"] = "failed"

    return _mutate_for_job(
        subject_id, job_id, _mutate, repository=repository, ensure=False, terminal=status
    )


def cancel_for_job(
    subject_id: str,
    job_id: str,
    *,
    repository: LearningRepository | None = None,
) -> dict[str, Any] | None:
    return sync_job_terminal(
        subject_id,
        job_id,
        status="cancelled",
        error_code="job_cancelled",
        repository=repository,
    )


def recover_for_subject(
    subject_id: str,
    *,
    repository: LearningRepository | None = None,
) -> list[dict[str, Any]]:
    """Reconcile active runs with their durable child jobs.

    It never starts a second worker: a live queued/running job is left alone;
    a terminal/interrupted/missing job is reflected truthfully. An explicit
    retry creates a new job with the same run id.
    """

    from deeptutor.subjects import workbench_jobs

    repo = _repository(subject_id, repository)
    touched: list[dict[str, Any]] = []
    for run in repo.list(COLLECTION):
        if run.get("status") not in {"queued", "running", "awaiting_review", "blocked_configuration"}:
            continue
        refs = [row for row in run.get("child_job_refs") or [] if row.get("stage") == "retrieval_index"]
        if not refs:
            updated = _mutate_run(
                subject_id,
                str(run["run_id"]),
                lambda row: _apply_stage(
                    row,
                    "retrieval_index",
                    "failed",
                    reason="child_job_missing",
                    now=utc_now(),
                ),
                repository=repo,
            )
            touched.append(updated)
            continue
        job_id = str(refs[-1].get("job_id") or "")
        try:
            job = workbench_jobs.read_job(subject_id, job_id)
        except Exception:
            job = {}
        if not job:
            updated = _mutate_run(
                subject_id,
                str(run["run_id"]),
                lambda row: _apply_stage(
                    row,
                    "retrieval_index",
                    "failed",
                    reason="child_job_missing",
                    now=utc_now(),
                ),
                repository=repo,
            )
        elif job.get("status") in {"completed", "failed", "cancelled", "interrupted"}:
            updated = sync_job_terminal(
                subject_id,
                job_id,
                status=str(job.get("status")),
                error_code=str((job.get("error") or {}).get("code") or ""),
                repository=repo,
            )
        else:
            updated = None
        if updated is not None:
            touched.append(updated)
    return touched


def public_run(run: Mapping[str, Any]) -> dict[str, Any]:
    """Return a path-free, secret-free projection for API/UI consumers."""

    stages = [dict(row) for row in run.get("stages") or []]
    completed = sum(1 for row in stages if row.get("status") in {"completed", "skipped"})
    return {
        "run_id": str(run.get("run_id") or ""),
        "revision": str(run.get("revision") or ""),
        "material_ids": [str(item) for item in run.get("material_ids") or []],
        "status": str(run.get("status") or ""),
        "stages": stages,
        "snapshot": {
            "text_revisions": dict((run.get("snapshot") or {}).get("text_revisions") or {}),
            "generation_id": (run.get("snapshot") or {}).get("generation_id"),
        },
        "policy": dict(run.get("policy") or {}),
        "child_job_refs": [dict(row) for row in run.get("child_job_refs") or []],
        "checkpoint": dict(run.get("checkpoint") or {}),
        "progress": {"completed": completed, "total": len(stages)},
    }


def get_run(
    subject_id: str,
    run_id: str,
    *,
    repository: LearningRepository | None = None,
) -> dict[str, Any] | None:
    if not isinstance(run_id, str) or _RUN_ID_RE.fullmatch(run_id) is None:
        return None
    return _repository(subject_id, repository).get(COLLECTION, run_id)


def latest_for_material(
    subject_id: str,
    material_id: str,
    *,
    repository: LearningRepository | None = None,
) -> dict[str, Any] | None:
    rows = [
        run for run in _repository(subject_id, repository).list(COLLECTION)
        if material_id in run.get("material_ids", [])
    ]
    if not rows:
        return None
    rows.sort(key=lambda row: str((row.get("checkpoint") or {}).get("updated_at") or ""), reverse=True)
    return rows[0]


def set_snapshot(
    subject_id: str,
    run_id: str,
    *,
    text_revisions: Mapping[str, str],
    generation_id: str | None,
    repository: LearningRepository | None = None,
) -> dict[str, Any] | None:
    def _mutate(run: dict[str, Any]) -> None:
        run["snapshot"] = {
            "text_revisions": dict(text_revisions),
            "generation_id": generation_id,
        }
        run["checkpoint"]["updated_at"] = utc_now()

    return _mutate_run(subject_id, run_id, _mutate, repository=repository)


__all__ = [
    "COLLECTION",
    "PIPELINE_POLICY_REVISION",
    "UPLOAD_STAGES",
    "RunContext",
    "cancel_for_job",
    "context_from_job",
    "create_for_upload",
    "ensure_from_job",
    "get_run",
    "indexing_started",
    "job_started",
    "latest_for_material",
    "owner_scope_for",
    "preparation_finished",
    "public_run",
    "publication_finished",
    "recover_for_subject",
    "run_id_for",
    "set_snapshot",
    "sync_job_terminal",
]
