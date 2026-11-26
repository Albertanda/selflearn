"""SL-03 subject-learning coordination endpoints.

Only explicit, user-authorized operations live here.  The existing material,
study, recognition and pipeline routes remain the execution surfaces; this
router adds policy, continuation and (in SL-03-05) durable update intent reads.
"""

from __future__ import annotations

import asyncio
from typing import Any, Literal

from fastapi import APIRouter, BackgroundTasks, Body, Depends
from fastapi.responses import FileResponse
from pydantic import BaseModel, ConfigDict, Field

from deeptutor.api.routers.auth import require_auth
from deeptutor.api.routers.subject_workbench import WorkbenchRoute
from deeptutor.subjects import (
    material_catalog,
    material_mutations,
    material_text,
    store,
    study_index,
    workbench_jobs,
)
from deeptutor.subjects.learning import (
    adoption_updates,
    budget_ledger,
    budget_settings,
    concept_proposals,
    concepts,
    contracts,
    course_tree,
    extraction,
    material_semantics,
    pipeline_runs,
    processing_policy,
    query_service,
    questions,
    reference_resolution,
    relations,
    review,
)
from deeptutor.subjects.workbench_contracts import require_page, require_revision, require_uuid4
from deeptutor.subjects.workbench_errors import WorkbenchCode, WorkbenchError

router = APIRouter(route_class=WorkbenchRoute)


def _subject(subject_id: str) -> dict:
    if not store.is_valid_subject_id(subject_id):
        raise store.InvalidSubjectIdError(subject_id)
    subject = store.get_subject(subject_id)
    if subject is None:
        raise store.SubjectNotFoundError(subject_id)
    return subject


class PolicyBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    request_id: str = Field(min_length=1, max_length=64)
    expected_revision: str = Field(min_length=1, max_length=256)
    auto_extract: bool
    auto_extract_budget: dict[str, Any] | None = None


class BudgetSettingsBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    request_id: str = Field(min_length=1, max_length=64)
    expected_revision: str = Field(min_length=1, max_length=256)
    learning_index: dict[str, Any] | None = None
    retrieval_index: dict[str, Any] | None = None


class UpdateRetryBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    request_id: str = Field(min_length=1, max_length=64)
    expected_revision: str = Field(min_length=1, max_length=256)


class ContinueBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    action: Literal["continue"]
    request_id: str = Field(min_length=1, max_length=64)
    job_id: str = Field(min_length=1, max_length=64)
    expected_job_revision: str = Field(min_length=1, max_length=256)
    run_id: str | None = Field(default=None, min_length=1, max_length=128)
    expected_run_revision: str | None = Field(default=None, min_length=1, max_length=256)
    budget: dict[str, Any]




class CourseCommandBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    request_id: str = Field(min_length=1, max_length=64)
    expected_revision: str = Field(min_length=1, max_length=256)
    commands: list[dict[str, Any]] = Field(min_length=1, max_length=2000)


class SemanticsCommandBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    request_id: str = Field(min_length=1, max_length=64)
    expected_revision: str = Field(min_length=1, max_length=256)
    commands: list[dict[str, Any]] = Field(min_length=1, max_length=200)


class CanonicalCommandBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    request_id: str = Field(min_length=1, max_length=64)
    expected_revision: str = Field(min_length=1, max_length=256)
    commands: list[dict[str, Any]] = Field(min_length=1, max_length=500)


class ReviewPreviewBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    request_id: str = Field(min_length=1, max_length=64)
    expected_revision: str = Field(min_length=1, max_length=256)
    kind: Literal["relation", "concept"] = "relation"
    entity_ids: list[str] | None = Field(default=None, max_length=500)
    include_high_risk: bool = False


class ReviewConfirmBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    request_id: str = Field(min_length=1, max_length=64)
    expected_revision: str = Field(min_length=1, max_length=256)
    selected_ids: list[str] = Field(min_length=1, max_length=500)
    review_state: Literal["confirmed", "rejected"] = "confirmed"
    allow_high_risk: bool = False


class ReviewUndoBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    request_id: str = Field(min_length=1, max_length=64)
    expected_revision: str = Field(min_length=1, max_length=256)


class SubjectQueryBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    schema_version: int = Field(ge=1, le=1)
    query: dict[str, Any]
    risk_mode: bool = False


@router.get("/{subject_id}/learning/course")
async def get_course_tree(subject_id: str, _: None = Depends(require_auth)):
    _subject(subject_id)
    return await asyncio.to_thread(course_tree.read_tree, subject_id)


@router.post("/{subject_id}/learning/course/commands")
async def post_course_commands(
    subject_id: str,
    body: CourseCommandBody = Body(...),
    _: None = Depends(require_auth),
):
    _subject(subject_id)
    return await material_mutations.run_request_operation(asyncio.to_thread(
        course_tree.apply_commands,
        subject_id,
        request_id=require_uuid4(body.request_id),
        expected_revision=require_revision(body.expected_revision, what="课程目录 revision"),
        commands=body.commands,
    ))


@router.get("/{subject_id}/learning/material-semantics")
async def get_material_semantics(subject_id: str, _: None = Depends(require_auth)):
    _subject(subject_id)
    return await asyncio.to_thread(material_semantics.overview, subject_id)


@router.post("/{subject_id}/learning/material-semantics/commands")
async def post_material_semantics(
    subject_id: str,
    body: SemanticsCommandBody = Body(...),
    _: None = Depends(require_auth),
):
    _subject(subject_id)
    return await material_mutations.run_request_operation(asyncio.to_thread(
        material_semantics.apply_commands,
        subject_id,
        request_id=require_uuid4(body.request_id),
        expected_revision=require_revision(body.expected_revision, what="材料语义 revision"),
        commands=body.commands,
    ))


@router.get("/{subject_id}/learning/structure")
async def get_learning_structure(subject_id: str, _: None = Depends(require_auth)):
    _subject(subject_id)
    return await asyncio.to_thread(_read_learning_structure, subject_id)


def _read_learning_structure(subject_id: str) -> dict:
    # A concurrent tree command can change binding validity while the material
    # projection is being resolved. Return one consistent tree/semantics view.
    for _ in range(3):
        tree = course_tree.read_tree(subject_id)
        semantics = material_semantics.overview(subject_id)
        if course_tree.read_tree(subject_id)["revision"] == tree["revision"]:
            return {"course": tree, "semantics": semantics}
    raise WorkbenchError(WorkbenchCode.REVISION_CONFLICT)


# ---------------------------------------------------------------------------
# SL-05 canonical concepts / questions / relations / review
# ---------------------------------------------------------------------------
@router.get("/{subject_id}/learning/concepts")
async def get_canonical_concepts(
    subject_id: str,
    q: str | None = None,
    include_redirects: bool = False,
    _: None = Depends(require_auth),
):
    _subject(subject_id)
    payload = await asyncio.to_thread(concepts.read_concepts, subject_id, include_redirects=include_redirects)
    needle = (q or "").strip().casefold()
    if needle:
        payload["concepts"] = [
            row
            for row in payload["concepts"]
            if needle in str(row.get("display_name") or "").casefold()
            or any(needle in str(alias.get("literal") or "").casefold() for alias in row.get("aliases") or [])
        ]
        payload["count"] = len(payload["concepts"])
    return payload


@router.get("/{subject_id}/learning/concepts/{concept_id}")
async def get_canonical_concept(subject_id: str, concept_id: str, _: None = Depends(require_auth)):
    _subject(subject_id)
    return await asyncio.to_thread(concepts.get_concept, subject_id, concept_id)


@router.post("/{subject_id}/learning/concepts/commands")
async def post_canonical_concept_commands(
    subject_id: str,
    body: CanonicalCommandBody = Body(...),
    _: None = Depends(require_auth),
):
    _subject(subject_id)
    return await material_mutations.run_request_operation(asyncio.to_thread(
        concepts.apply_commands,
        subject_id,
        request_id=require_uuid4(body.request_id),
        expected_revision=require_revision(body.expected_revision, what="概念 revision"),
        commands=body.commands,
    ))


@router.get("/{subject_id}/learning/concept-proposals")
async def get_concept_proposals(subject_id: str, _: None = Depends(require_auth)):
    _subject(subject_id)
    return await asyncio.to_thread(concept_proposals.propose, subject_id)


@router.get("/{subject_id}/learning/questions")
async def get_canonical_questions(
    subject_id: str,
    q: str | None = None,
    material_id: str | None = None,
    concept_id: str | None = None,
    limit: int = 100,
    offset: int = 0,
    _: None = Depends(require_auth),
):
    _subject(subject_id)
    return await asyncio.to_thread(
        questions.read_questions,
        subject_id,
        q=q,
        material_id=material_id,
        concept_id=concept_id,
        limit=require_page(limit),
        offset=max(0, offset),
    )


@router.post("/{subject_id}/learning/query")
async def post_subject_query(
    subject_id: str,
    body: SubjectQueryBody = Body(...),
    _: None = Depends(require_auth),
):
    _subject(subject_id)
    try:
        envelope = contracts.validate_read_query_envelope(body.model_dump())
    except contracts.ContractViolation:
        raise WorkbenchError(WorkbenchCode.INVALID_INPUT, detail="query body failed contract") from None
    return await asyncio.to_thread(
        query_service.query,
        subject_id,
        query=envelope["query"],
        risk_mode=envelope["risk_mode"],
    )


@router.get("/{subject_id}/learning/questions/{question_id}/assets/{asset_ref}")
async def get_question_asset(
    subject_id: str, question_id: str, asset_ref: str, _: None = Depends(require_auth),
):
    _subject(subject_id)
    from deeptutor.subjects.learning import question_assets

    path, mime, sha = await asyncio.to_thread(question_assets.response, subject_id, question_id, asset_ref)
    return FileResponse(path, media_type=mime, headers={
        "X-Content-Type-Options": "nosniff", "Cache-Control": "private, no-store", "ETag": f'"{sha}"',
    })


@router.get("/{subject_id}/learning/questions/{question_id}")
async def get_canonical_question(subject_id: str, question_id: str, _: None = Depends(require_auth)):
    _subject(subject_id)
    return await asyncio.to_thread(reference_resolution.question_view, subject_id, question_id)


@router.get("/{subject_id}/learning/relations")
async def get_canonical_relations(
    subject_id: str,
    review_state: str | None = None,
    predicate: str | None = None,
    entity_kind: str | None = None,
    entity_id: str | None = None,
    validity: str | None = None,
    limit: int = 100,
    offset: int = 0,
    _: None = Depends(require_auth),
):
    _subject(subject_id)
    return await asyncio.to_thread(
        relations.read_relations,
        subject_id,
        review_state=review_state,
        predicate=predicate,
        entity_kind=entity_kind,
        entity_id=entity_id,
        validity=validity,
        limit=require_page(limit),
        offset=max(0, offset),
    )


@router.post("/{subject_id}/learning/relations/commands")
async def post_canonical_relation_commands(
    subject_id: str,
    body: CanonicalCommandBody = Body(...),
    _: None = Depends(require_auth),
):
    _subject(subject_id)
    return await material_mutations.run_request_operation(asyncio.to_thread(
        relations.apply_commands,
        subject_id,
        request_id=require_uuid4(body.request_id),
        expected_revision=require_revision(body.expected_revision, what="关系 revision"),
        commands=body.commands,
        current_year=extraction.current_year(subject_id),
    ))


@router.post("/{subject_id}/learning/review/preview")
async def post_review_preview(
    subject_id: str,
    body: ReviewPreviewBody = Body(...),
    _: None = Depends(require_auth),
):
    _subject(subject_id)
    return await material_mutations.run_request_operation(asyncio.to_thread(
        review.preview,
        subject_id,
        request_id=require_uuid4(body.request_id),
        expected_revision=require_revision(body.expected_revision, what="审核 revision"),
        kind=body.kind,
        entity_ids=body.entity_ids,
        include_high_risk=body.include_high_risk,
    ))


@router.get("/{subject_id}/learning/review/{batch_id}")
async def get_review_batch(subject_id: str, batch_id: str, _: None = Depends(require_auth)):
    _subject(subject_id)
    return await asyncio.to_thread(review.get_batch, subject_id, batch_id)


@router.post("/{subject_id}/learning/review/{batch_id}/confirm")
async def post_review_confirm(
    subject_id: str,
    batch_id: str,
    body: ReviewConfirmBody = Body(...),
    _: None = Depends(require_auth),
):
    _subject(subject_id)
    return await material_mutations.run_request_operation(asyncio.to_thread(
        review.confirm,
        subject_id,
        batch_id,
        request_id=require_uuid4(body.request_id),
        expected_revision=require_revision(body.expected_revision, what="审核 revision"),
        selected_ids=body.selected_ids,
        review_state=body.review_state,
        allow_high_risk=body.allow_high_risk,
    ))


@router.post("/{subject_id}/learning/review/{batch_id}/undo")
async def post_review_undo(
    subject_id: str,
    batch_id: str,
    body: ReviewUndoBody = Body(...),
    _: None = Depends(require_auth),
):
    _subject(subject_id)
    batch = await asyncio.to_thread(review.get_batch, subject_id, batch_id)
    operation_id = str((batch.get("batch") or {}).get("operation_id") or "")
    if not operation_id:
        raise WorkbenchError(WorkbenchCode.REVIEW_CONFLICT, detail="该批次没有可撤销的审核")
    return await material_mutations.run_request_operation(asyncio.to_thread(
        review.undo,
        subject_id,
        operation_id,
        request_id=require_uuid4(body.request_id),
        expected_revision=require_revision(body.expected_revision, what="审核 revision"),
    ))


@router.get("/{subject_id}/learning/legacy-projection")
async def get_legacy_projection(subject_id: str, _: None = Depends(require_auth)):
    _subject(subject_id)
    return await asyncio.to_thread(review.legacy_projection, subject_id)


@router.get("/{subject_id}/learning/references/{kind}/{entity_id}")
async def get_reference(subject_id: str, kind: str, entity_id: str, _: None = Depends(require_auth)):
    _subject(subject_id)
    return await asyncio.to_thread(reference_resolution.resolve, subject_id, kind, entity_id)


@router.get("/{subject_id}/learning/question-view/{question_id}")
async def get_question_view(subject_id: str, question_id: str, _: None = Depends(require_auth)):
    _subject(subject_id)
    return await asyncio.to_thread(reference_resolution.question_view, subject_id, question_id)


@router.get("/{subject_id}/learning/budget-settings")
async def get_budget_settings(subject_id: str, _: None = Depends(require_auth)):
    _subject(subject_id)
    return await asyncio.to_thread(budget_settings.read_settings, subject_id)


@router.put("/{subject_id}/learning/budget-settings")
async def put_budget_settings(
    subject_id: str,
    body: BudgetSettingsBody = Body(...),
    _: None = Depends(require_auth),
):
    _subject(subject_id)
    return await asyncio.to_thread(
        budget_settings.update_settings,
        subject_id,
        request_id=require_uuid4(body.request_id),
        expected_revision=require_revision(body.expected_revision, what="budget settings revision"),
        learning_index=body.learning_index,
        retrieval_index=body.retrieval_index,
    )


@router.get("/{subject_id}/learning/processing-policy")
async def get_processing_policy(subject_id: str, _: None = Depends(require_auth)):
    _subject(subject_id)
    policy = processing_policy.read_policy(subject_id)
    return {"policy": policy, "revision": policy["revision"]}


@router.put("/{subject_id}/learning/processing-policy")
async def put_processing_policy(
    subject_id: str,
    body: PolicyBody = Body(...),
    _: None = Depends(require_auth),
):
    _subject(subject_id)
    result = processing_policy.update_policy(
        subject_id,
        request_id=require_uuid4(body.request_id),
        expected_revision=require_revision(body.expected_revision, what="policy revision"),
        auto_extract=bool(body.auto_extract),
        auto_extract_budget=body.auto_extract_budget,
    )
    return result


def _validate_continue(subject_id: str, body: ContinueBody) -> tuple[dict | None, dict]:
    run = None
    if body.run_id is not None:
        run = pipeline_runs.get_run(subject_id, body.run_id)
        if run is None:
            raise WorkbenchError(WorkbenchCode.INVALID_INPUT, detail="继续处理绑定的旧 run 不存在")
        if body.expected_run_revision is None or str((run or {}).get("revision") or "") != body.expected_run_revision:
            raise WorkbenchError(WorkbenchCode.REVISION_CONFLICT)
    elif body.expected_run_revision is not None:
        raise WorkbenchError(WorkbenchCode.INVALID_INPUT)
    job = workbench_jobs.read_job(subject_id, body.job_id)
    if job.get("kind") != "study_index":
        raise WorkbenchError(WorkbenchCode.INVALID_INPUT, detail="只有学习整理任务可以继续")
    if str(job.get("revision") or "") != require_revision(
        body.expected_job_revision, what="expected_job_revision"
    ):
        raise WorkbenchError(WorkbenchCode.REVISION_CONFLICT)
    job_ids = {
        str(row.get("material_id") or "")
        for row in job.get("source_set") or []
        if isinstance(row, dict)
    }
    run_ids = set(str(item) for item in (run or {}).get("material_ids") or [])
    # A study job may span several upload runs. Its immutable source/text
    # snapshot authorizes the entire retry, upload history is supplemental.
    if not job_ids or (run is not None and not job_ids.intersection(run_ids)):
        raise WorkbenchError(WorkbenchCode.INVALID_INPUT, detail="任务与旧 run 的材料范围不一致")
    job_metadata = job.get("metadata") if isinstance(job.get("metadata"), dict) else {}
    snapshot = job_metadata.get("text_snapshot")
    if not isinstance(snapshot, dict) or not snapshot:
        snapshot = ((run or {}).get("snapshot") or {}).get("text_revisions") or {}
    if not snapshot or not job_ids.issubset(snapshot):
        raise WorkbenchError(WorkbenchCode.SOURCE_CHANGED, detail="旧任务缺少完整正文快照，请重新规划")
    for material_id in sorted(job_ids):
        try:
            record, _revision, _legacy = material_catalog.find_material(subject_id, material_id)
        except WorkbenchError as exc:
            raise WorkbenchError(WorkbenchCode.SOURCE_CHANGED) from exc
        if record.get("deleted"):
            raise WorkbenchError(WorkbenchCode.SOURCE_CHANGED)
        source = next(
            (
                row
                for row in job.get("source_set") or []
                if isinstance(row, dict) and row.get("material_id") == material_id
            ),
            {},
        )
        if (
            str(record.get("revision") or "") != str(source.get("material_revision") or "")
            or str(record.get("sha256") or "") != str(source.get("sha256") or "")
        ):
            raise WorkbenchError(WorkbenchCode.SOURCE_CHANGED)
        projection = material_text.resolve_material_text(
            subject_id, material_id, record=record
        )
        expected_text = snapshot.get(material_id) if isinstance(snapshot, dict) else None
        if expected_text and str(projection.get("text_revision")) != str(expected_text):
            raise WorkbenchError(WorkbenchCode.SOURCE_CHANGED)
    try:
        normalized = budget_ledger.normalize_budget(body.budget)
    except budget_ledger.BudgetError as exc:
        raise WorkbenchError(WorkbenchCode.INVALID_INPUT, detail=exc.message) from exc
    return run, {"job": job, "budget": normalized}


@router.get("/{subject_id}/learning/updates/{intent_id}")
async def get_update_intent(
    subject_id: str,
    intent_id: str,
    _: None = Depends(require_auth),
):
    _subject(subject_id)
    intent = adoption_updates.read_intent(subject_id, intent_id)
    if intent is None:
        raise WorkbenchError(WorkbenchCode.INVALID_INPUT, detail="更新意图不存在")
    return {"update": intent}


@router.post("/{subject_id}/learning/updates/{intent_id}/retry", status_code=202)
async def retry_update_intent(
    subject_id: str,
    intent_id: str,
    background_tasks: BackgroundTasks,
    body: UpdateRetryBody = Body(...),
    _: None = Depends(require_auth),
):
    _subject(subject_id)
    intent = await adoption_updates.retry(
        subject_id,
        intent_id,
        request_id=require_uuid4(body.request_id),
        expected_revision=require_revision(
            body.expected_revision, what="update intent revision"
        ),
        background_tasks=background_tasks,
    )
    return {"update": intent, "duplicate": bool(intent.get("duplicate"))}


@router.post("/{subject_id}/learning/pipeline-runs", status_code=202)
async def post_pipeline_run(
    subject_id: str,
    background_tasks: BackgroundTasks,
    body: ContinueBody = Body(...),
    _: None = Depends(require_auth),
):
    """Explicitly continue only the remaining study work with a new budget.

    The old run revision, old job revision, job source set and current text
    revisions are all checked before a new retry attempt is created.  The old
    run is never mutated.  A repeated request is idempotent in the study retry
    request log.
    """
    _subject(subject_id)
    request_id = require_uuid4(body.request_id)
    receipt_id = adoption_updates._uuid4_from_text(f"learning-continue:{request_id}")
    digest = material_catalog.request_digest("learning_continue", body.model_dump())
    receipt = workbench_jobs.lookup_result(subject_id, receipt_id, digest)
    if receipt is not None and "continuation" in receipt:
        return {**receipt, "duplicate": True}
    if receipt is None:
        run, checked = _validate_continue(subject_id, body)
        old_job = checked["job"]
        continuation = {
            "run_id": body.run_id,
            "run_revision": str((run or {}).get("revision") or ""),
            "previous_job_id": str(old_job.get("job_id") or ""),
            "previous_job_revision": str(old_job.get("revision") or ""),
            "new_budget": checked["budget"],
            "checkpoint": "study_window_v1",
        }
        # Bind the complete command before dispatch. If the process stops
        # after child creation, the existing retry log recovers that child.
        receipt = {"pending_continuation": continuation}
        workbench_jobs.remember_result(subject_id, receipt_id, digest, receipt)
    else:
        # A pending receipt alone authorizes no new work after source/run
        # changes. Only an already-created retry child may be recovered without
        # revalidating a deadline that may since have expired.
        retry_digest = study_index._digest(
            "study_retry",
            {
                "job_id": body.job_id,
                "expected_revision": body.expected_job_revision,
                "authorized_budget": dict(body.budget),
                "continued_from_run_id": body.run_id or "",
            },
        )
        existing_retry = workbench_jobs.lookup_result(subject_id, request_id, retry_digest)
        if existing_retry is None:
            _validate_continue(subject_id, body)
    continuation = receipt["pending_continuation"]
    result = study_index.retry_build_job(
        subject_id,
        body.job_id,
        expected_revision=require_revision(
            body.expected_job_revision, what="expected_job_revision"
        ),
        request_id=request_id,
        background_tasks=background_tasks,
        authorized_budget=body.budget,
        continued_from_run_id=body.run_id,
    )
    response = {
        "job": result["job"],
        "duplicate": bool(result.get("duplicate")),
        "continuation": continuation,
    }
    workbench_jobs.remember_result(subject_id, receipt_id, digest, response)
    return response


__all__ = ["router"]
