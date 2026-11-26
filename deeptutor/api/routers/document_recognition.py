"""DOC-R2 subject-scoped recognition API.

Every route is bound to a visible subject and material. Candidate reads are
bound to the sealed parse revision; no route accepts a cache path, upstream
response, token or provider URL. GETs are read-only and never invoke a parser,
renderer or model.
"""

from __future__ import annotations

from typing import Any, Literal

from fastapi import APIRouter, BackgroundTasks, Body, Depends, Query
from fastapi.responses import FileResponse, JSONResponse, Response
from pydantic import BaseModel, ConfigDict, Field

from deeptutor.api.routers.auth import require_auth
from deeptutor.api.routers.subject_workbench import WorkbenchRoute
from deeptutor.subjects import document_policy, document_recognition, document_visual, store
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


class DocumentBody(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")


class DocumentPolicyBody(DocumentBody):
    request_id: str = Field(min_length=1, max_length=64)
    expected_revision: str = Field(min_length=1, max_length=64)
    auto_repair_after_parse: bool


class DocumentParseBody(DocumentBody):
    request_id: str = Field(min_length=1, max_length=64)
    expected_material_revision: str = Field(min_length=1, max_length=256)
    expected_effective_text_signature: str = Field(min_length=1, max_length=256)
    engine_request: dict[str, Any]
    scope: str = "all"
    pages: list[int] = Field(default_factory=list)
    force: bool = False
    allow_fallback: bool = False
    max_pages: int | None = Field(default=None, ge=1)
    auto_repair_after_parse: bool | None = None
    auto_repair_budget: dict[str, Any] | None = None


class ReviewAckBody(DocumentBody):
    artifact_sha256: str = Field(min_length=64, max_length=64)
    visual_artifact_sha256: str | None = Field(default=None, min_length=64, max_length=64)
    accepted_issue_codes: list[str] = Field(default_factory=list, max_length=200)
    issue_codes: list[str] | None = Field(default=None, max_length=200)


class DocumentAdoptBody(DocumentBody):
    request_id: str = Field(min_length=1, max_length=64)
    candidate_parse_revision: str | None = Field(default=None, max_length=64)
    manual_action: Literal["preserve_manual", "replace_manual"] | None = None
    expected_material_revision: str = Field(min_length=1, max_length=256)
    expected_document_state_revision: str = Field(min_length=1, max_length=256)
    expected_text_revision: str = Field(min_length=1, max_length=256)
    expected_effective_text_signature: str = Field(min_length=1, max_length=256)
    preserve_manual: bool = True
    replace_manual: bool = False
    confirm_replace_manual: bool = False
    review_ack: ReviewAckBody | None = None
    followup: Literal["none", "update"] = "none"


class VisualModelRefBody(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")
    profile_id: str = Field(min_length=1, max_length=160)
    model_id: str = Field(min_length=1, max_length=160)
    fingerprint: str = Field(min_length=64, max_length=64)


class VisualTargetBody(BaseModel):
    occurrence_id: str | None = Field(default=None, max_length=64)
    region_only: bool = False
    model_config = ConfigDict(strict=True, extra="forbid")
    page: int | None = Field(ge=1)
    asset_id: str | None = Field(min_length=1, max_length=80)
    bbox: list[float] | None = Field(min_length=4, max_length=4)


class VisualSelectionBody(DocumentBody):
    mode: Literal["selected", "all_problems", "failed"]
    targets: list[VisualTargetBody] = Field(default_factory=list)
    prior_job_id: str | None = Field(default=None, max_length=64)


class DocumentVisualBody(DocumentBody):
    request_id: str = Field(min_length=1, max_length=64)
    expected_material_revision: str = Field(min_length=1, max_length=256)
    expected_effective_text_signature: str = Field(min_length=1, max_length=256)
    base_parse_revision: str = Field(min_length=1, max_length=64)
    model_ref: VisualModelRefBody
    targets: list[VisualTargetBody] | None = None
    selection: VisualSelectionBody | None = None
    force: bool = False
    budget: dict[str, Any] | None = None
    max_calls: int | None = Field(default=None, ge=1)
    max_output_tokens_per_call: int | None = Field(default=None, ge=1)
    max_reserved_output_tokens: int | None = Field(default=None, ge=1)


class VisualEditRow(DocumentBody):
    page: int = Field(ge=1)
    text: str = Field(min_length=1, max_length=200_000)


class DocumentVisualEditBody(DocumentBody):
    request_id: str = Field(min_length=1, max_length=64)
    expected_material_revision: str = Field(min_length=1, max_length=256)
    expected_effective_text_signature: str = Field(min_length=1, max_length=256)
    edits: list[VisualEditRow] = Field(min_length=1, max_length=8)


@router.get("/{subject_id}/document-policy")
async def get_document_policy(subject_id: str, _: None = Depends(require_auth)):
    _subject(subject_id)
    return document_policy.read_policy(subject_id)


@router.put("/{subject_id}/document-policy")
async def put_document_policy(
    subject_id: str,
    body: DocumentPolicyBody = Body(...),
    _: None = Depends(require_auth),
):
    _subject(subject_id)
    return document_policy.update_policy(
        subject_id,
        request_id=require_uuid4(body.request_id),
        expected_revision=body.expected_revision,
        auto_repair_after_parse=body.auto_repair_after_parse,
    )


@router.get("/{subject_id}/document-capabilities")
async def get_document_capabilities(
    subject_id: str, _: None = Depends(require_auth)
):
    _subject(subject_id)
    return document_recognition.capabilities()


@router.get("/{subject_id}/materials/{material_id}/document-status")
async def get_document_status(
    subject_id: str,
    material_id: str,
    _: None = Depends(require_auth),
):
    _subject(subject_id)
    return document_recognition.status(subject_id, material_id)


@router.post("/{subject_id}/materials/{material_id}/document-parse-jobs", status_code=202)
async def create_document_parse_job(
    subject_id: str,
    material_id: str,
    background_tasks: BackgroundTasks,
    body: DocumentParseBody = Body(...),
    _: None = Depends(require_auth),
):
    _subject(subject_id)
    result = document_recognition.create_parse_job(
        subject_id,
        material_id,
        request_id=require_uuid4(body.request_id),
        expected_material_revision=require_revision(
            body.expected_material_revision, what="expected_material_revision"
        ),
        expected_effective_text_signature=require_revision(
            body.expected_effective_text_signature,
            what="expected_effective_text_signature",
        ),
        engine_request=body.engine_request,
        scope=body.scope,
        pages=body.pages,
        force=bool(body.force),
        allow_fallback=bool(body.allow_fallback),
        max_pages=body.max_pages,
        auto_repair_after_parse=body.auto_repair_after_parse,
        auto_repair_budget=body.auto_repair_budget,
        background_tasks=background_tasks,
    )
    return JSONResponse(status_code=202, content=result)


@router.get("/{subject_id}/materials/{material_id}/document-parses/{parse_revision}")
async def get_document_candidate(
    subject_id: str,
    material_id: str,
    parse_revision: str,
    cursor: str | None = Query(default=None),
    limit: int | None = Query(default=None),
    _: None = Depends(require_auth),
):
    _subject(subject_id)
    return document_recognition.candidate_view(
        subject_id,
        material_id,
        parse_revision,
        cursor=cursor,
        limit=require_page(limit),
    )


@router.post(
    "/{subject_id}/materials/{material_id}/document-parses/{parse_revision}/adopt"
)
async def adopt_document_candidate(
    subject_id: str,
    material_id: str,
    parse_revision: str,
    background_tasks: BackgroundTasks,
    body: DocumentAdoptBody = Body(...),
    _: None = Depends(require_auth),
):
    _subject(subject_id)
    if body.candidate_parse_revision and body.candidate_parse_revision != parse_revision:
        raise WorkbenchError(
            WorkbenchCode.DOC_REVISION_CONFLICT,
            detail="candidate revision in body and path differ",
        )
    preserve_manual = bool(body.preserve_manual)
    replace_manual = bool(body.replace_manual)
    if body.manual_action == "preserve_manual":
        preserve_manual, replace_manual = True, False
    elif body.manual_action == "replace_manual":
        preserve_manual, replace_manual = False, True
    ack = None
    if body.review_ack is not None:
        ack = body.review_ack.model_dump()
        if not ack.get("issue_codes"):
            ack["issue_codes"] = ack.get("accepted_issue_codes") or []
    result = document_recognition.adopt_candidate(
        subject_id,
        material_id,
        parse_revision,
        request_id=require_uuid4(body.request_id),
        expected_material_revision=require_revision(
            body.expected_material_revision, what="expected_material_revision"
        ),
        expected_document_state_revision=require_revision(
            body.expected_document_state_revision,
            what="expected_document_state_revision",
        ),
        expected_text_revision=require_revision(
            body.expected_text_revision, what="expected_text_revision"
        ),
        expected_effective_text_signature=require_revision(
            body.expected_effective_text_signature,
            what="expected_effective_text_signature",
        ),
        preserve_manual=preserve_manual,
        replace_manual=replace_manual,
        confirm_replace_manual=bool(body.confirm_replace_manual),
        review_ack=ack,
        update_after=body.followup == "update",
    )
    if result.get("update_intent_id"):
        from deeptutor.subjects.learning import adoption_updates

        update = adoption_updates.read_intent(subject_id, str(result["update_intent_id"]))
        if not result.get("duplicate") or (update and update["status"] == "pending"):
            update = await adoption_updates.dispatch(
                subject_id,
                str(result["update_intent_id"]),
                background_tasks=background_tasks,
            )
        result["update_status"] = update["status"]
        result["update"] = update
    else:
        result.setdefault("update_status", "not_requested")
        result.setdefault("update", None)
    return result


@router.get(
    "/{subject_id}/materials/{material_id}/document-parses/{parse_revision}/assets/{asset_id}"
)
async def get_document_asset(
    subject_id: str,
    material_id: str,
    parse_revision: str,
    asset_id: str,
    _: None = Depends(require_auth),
):
    _subject(subject_id)
    path, mime, sha = document_recognition.asset_response(
        subject_id, material_id, parse_revision, asset_id
    )
    return FileResponse(
        path,
        media_type=mime,
        headers={
            "X-Content-Type-Options": "nosniff",
            "Cache-Control": "private, max-age=300",
            "ETag": f'"{sha}"',
        },
    )


@router.post("/{subject_id}/materials/{material_id}/document-visual-jobs", status_code=202)
async def create_document_visual_job(
    subject_id: str,
    material_id: str,
    background_tasks: BackgroundTasks,
    body: DocumentVisualBody = Body(...),
    _: None = Depends(require_auth),
):
    _subject(subject_id)
    result = document_visual.create_visual_job(
        subject_id,
        material_id,
        request_id=require_uuid4(body.request_id),
        expected_material_revision=require_revision(
            body.expected_material_revision, what="expected_material_revision"
        ),
        expected_effective_text_signature=require_revision(
            body.expected_effective_text_signature,
            what="expected_effective_text_signature",
        ),
        base_parse_revision=body.base_parse_revision,
        model_ref=body.model_ref.model_dump(),
        targets=[row.model_dump(exclude_unset=True) for row in body.targets] if body.targets is not None else None,
        selection=body.selection.model_dump(exclude_unset=True) if body.selection is not None else None,
        force=bool(body.force),
        budget=body.budget,
        max_calls=int(body.max_calls) if body.max_calls is not None else None,
        max_output_tokens_per_call=int(body.max_output_tokens_per_call) if body.max_output_tokens_per_call is not None else None,
        max_reserved_output_tokens=int(body.max_reserved_output_tokens) if body.max_reserved_output_tokens is not None else None,
        background_tasks=background_tasks,
    )
    return JSONResponse(status_code=202, content=result)


@router.post(
    "/{subject_id}/materials/{material_id}/document-parses/{parse_revision}/visual-edits",
    status_code=201,
)
async def create_document_visual_edit(
    subject_id: str,
    material_id: str,
    parse_revision: str,
    body: DocumentVisualEditBody = Body(...),
    _: None = Depends(require_auth),
):
    _subject(subject_id)
    return document_visual.create_visual_edit(
        subject_id,
        material_id,
        parse_revision,
        request_id=require_uuid4(body.request_id),
        expected_material_revision=require_revision(
            body.expected_material_revision, what="expected_material_revision"
        ),
        expected_effective_text_signature=require_revision(
            body.expected_effective_text_signature,
            what="expected_effective_text_signature",
        ),
        edits=[row.model_dump() for row in body.edits],
    )


__all__ = ["router"]


@router.get("/{subject_id}/materials/{material_id}/document-visual-jobs/{job_id}/regions/{target_id}/image")
async def visual_region_image(subject_id: str, material_id: str, job_id: str, target_id: str, _: None = Depends(require_auth)):
    _subject(subject_id)
    return Response(document_visual.region_image(subject_id, material_id, job_id, target_id), media_type="image/png")

from deeptutor.api.routers import courseware as courseware_routes
router.include_router(courseware_routes.router)
