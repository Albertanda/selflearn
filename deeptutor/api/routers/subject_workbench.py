"""SUB-R1 subject-scoped material workbench API.

All routes live under ``/api/v1/subjects/{subject_id}``.  They never accept a
bare ``kb_name`` for a file/delete/retry operation, resolve every id through the
current user's subject registry, and return only bounded, path-free DTOs.
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any, Callable, Literal

from fastapi import (
    APIRouter,
    BackgroundTasks,
    Body,
    Depends,
    File,
    Form,
    HTTPException,
    Query,
    Request,
    UploadFile,
)
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse, Response
from fastapi.routing import APIRoute
from pydantic import BaseModel, ConfigDict, Field

from deeptutor.api.routers.auth import require_auth
from deeptutor.api.subject_route import (
    FRAMEWORK_PRIORITY_STATUSES,
    map_subject_exception,
    to_http_payload,
)
from deeptutor.services.parsing import pptx_formula_objects
from deeptutor.subjects import (
    document_batch_repair,
    document_fusion,
    document_fusion_jobs,
    document_quality_adoption,
    document_quality_jobs,
    document_quality_routing,
    document_fusion_publication,
    document_pair_sources,
    document_pairs,
    document_recognition,
    document_repair_marks,
    lecture_cleaning,
    lecture_imports,
    lessons,
    lectures,
    manual_index_build,
    material_catalog,
    material_mutations,
    material_pages,
    material_presentation,
    material_preview,
    material_reader,
    material_repair,
    material_text,
    question_links,
    source_anchors,
    source_preparation,
    store,
    study_index,
    workbench_indexing,
    workbench_jobs,
)
from deeptutor.subjects.errors import SubjectOperationError
from deeptutor.subjects.learning import initial_publication, pipeline_runs
from deeptutor.subjects.workbench_contracts import (
    JOB_KINDS,
    LECTURE_ORIGINS,
    job_view,
    paginate,
    require_kind,
    require_page,
    require_revision,
    require_uuid4,
)
from deeptutor.subjects.workbench_errors import WorkbenchCode, WorkbenchError

logger = logging.getLogger(__name__)


class WorkbenchRoute(APIRoute):
    """Project typed workbench failures; keep auth/validation untouched."""

    def get_route_handler(self) -> Callable[[Request], Any]:
        original = super().get_route_handler()

        async def boundary(request: Request) -> Response:
            try:
                return await original(request)
            except WorkbenchError as exc:
                logger.warning("workbench error %s on %s", exc.code.value, request.url.path)
                return JSONResponse(status_code=exc.status_code, content=exc.public())
            except RequestValidationError:
                raise
            except SubjectOperationError as exc:
                mapped = map_subject_exception(exc)
                return JSONResponse(status_code=mapped.http_status, content=to_http_payload(mapped))
            except HTTPException as exc:
                if exc.status_code in FRAMEWORK_PRIORITY_STATUSES:
                    raise
                raise
            except Exception:
                logger.error("unexpected workbench failure", exc_info=True)
                safe = WorkbenchError(WorkbenchCode.STORAGE_ERROR)
                return JSONResponse(status_code=safe.status_code, content=safe.public())

        return boundary


router = APIRouter(route_class=WorkbenchRoute)


def _subject(subject_id: str) -> dict:
    if not store.is_valid_subject_id(subject_id):
        raise store.InvalidSubjectIdError(subject_id)
    subject = store.get_subject(subject_id)
    if subject is None:
        raise store.SubjectNotFoundError(subject_id)
    return subject


def _revision(subject_id: str) -> str:
    _rows, revision, _legacy = material_catalog.effective_materials(subject_id)
    return revision


class DeleteMaterialBody(BaseModel):
    request_id: str = Field(min_length=1, max_length=64)
    expected_revision: str = Field(min_length=1, max_length=256)
    expected_material_revision: str = Field(min_length=1, max_length=256)


class ItemCreateBody(BaseModel):
    request_id: str = Field(min_length=1, max_length=64)
    expected_meta_revision: str = Field(min_length=1, max_length=256)
    kind: str
    title: str = Field(min_length=1, max_length=200)
    note: str = Field(default="", max_length=4000)
    material_ids: list[str] = Field(default_factory=list, max_length=200)


class ItemUpdateBody(BaseModel):
    request_id: str = Field(min_length=1, max_length=64)
    expected_meta_revision: str = Field(min_length=1, max_length=256)
    title: str | None = Field(default=None, max_length=200)
    note: str | None = Field(default=None, max_length=4000)
    kind: str | None = None
    material_ids: list[str] | None = Field(default=None, max_length=200)
    position: int | None = Field(default=None, ge=0)


class ItemDeleteBody(BaseModel):
    request_id: str = Field(min_length=1, max_length=64)
    expected_meta_revision: str = Field(min_length=1, max_length=256)


class FilePresentationBody(BaseModel):
    request_id: str = Field(min_length=1, max_length=64)
    expected_meta_revision: str = Field(min_length=1, max_length=256)
    display_name: str | None = Field(default=None, max_length=200)
    note: str | None = Field(default=None, max_length=4000)


class TextBlockBody(BaseModel):
    id: str | None = Field(default=None, max_length=256)
    text: str = Field(max_length=material_text.MAX_CODEPOINTS)
    source_block_id: str | None = Field(default=None, max_length=256)


class MaterialTextBody(BaseModel):
    request_id: str = Field(min_length=1, max_length=64)
    expected_text_revision: str = Field(min_length=1, max_length=256)
    expected_material_revision: str = Field(min_length=1, max_length=256)
    base_signature: str = Field(min_length=1, max_length=256)
    blocks: list[TextBlockBody] = Field(
        min_length=1, max_length=material_text.MAX_BLOCKS
    )
    followup: Literal["none", "update"] = "none"


class MaterialTextRestoreBody(BaseModel):
    request_id: str = Field(min_length=1, max_length=64)
    expected_text_revision: str = Field(min_length=1, max_length=256)
    expected_material_revision: str = Field(min_length=1, max_length=256)
    base_signature: str = Field(min_length=1, max_length=256)


class TextbookConfirmBody(MaterialTextRestoreBody):
    model_config = {"extra": "forbid"}
    accept_partial: bool = False
    reviewed_pages: list[int] = Field(default_factory=list, max_length=material_text.MAX_BLOCKS)
    expected_formula_digest: str | None = Field(default=None, min_length=1, max_length=128)


class FormulaLineBody(BaseModel):
    model_config = {"extra": "forbid"}
    request_id: str = Field(min_length=1, max_length=64)
    expected_material_revision: str = Field(min_length=1, max_length=256)
    expected_formula_review_revision: str = Field(min_length=1, max_length=128)
    line_id: str = Field(min_length=1, max_length=128)
    decision: Literal["keep", "replace", "exclude", "unresolved", "auto"]
    text: str | None = Field(default=None, max_length=16384)


class ItemMemberTextBody(BaseModel):
    material_id: str = Field(min_length=1, max_length=128)
    expected_text_revision: str = Field(min_length=1, max_length=256)
    expected_material_revision: str = Field(min_length=1, max_length=256)
    base_signature: str = Field(min_length=1, max_length=256)
    blocks: list[TextBlockBody] = Field(
        min_length=1, max_length=material_text.MAX_BLOCKS
    )


class ItemTextBody(BaseModel):
    request_id: str = Field(min_length=1, max_length=64)
    expected_item_revision: str = Field(min_length=1, max_length=256)
    expected_preview_revision: str = Field(min_length=1, max_length=256)
    members: list[ItemMemberTextBody] = Field(min_length=1, max_length=200)


class CancelBody(BaseModel):
    request_id: str = Field(min_length=1, max_length=64)
    expected_revision: str = Field(min_length=1, max_length=256)


class RetryJobBody(CancelBody):
    budget: dict[str, Any] | None = None


class IndexJobBody(BaseModel):
    request_id: str = Field(min_length=1, max_length=64)
    expected_revision: str = Field(min_length=1, max_length=256)
    mode: str = "retry"
    failed_job_id: str | None = None
    budget: dict[str, Any] | None = None


class RepairPreviewBody(BaseModel):
    expected_revision: str = Field(min_length=1, max_length=256)


class RepairBody(BaseModel):
    request_id: str = Field(min_length=1, max_length=64)
    expected_revision: str = Field(min_length=1, max_length=256)
    preview_revision: str = Field(min_length=1, max_length=256)
    action: str = "sync_raw_from_materials"


class LectureRegisterBody(BaseModel):
    origin: str
    request_id: str = Field(min_length=1, max_length=64)
    expected_revision: str = Field(min_length=1, max_length=256)
    asr_job_id: str | None = None
    file_index: int | None = None
    text: str | None = None
    title: str | None = None
    legacy_source_id: str | None = None


class RawRevisionBody(BaseModel):
    request_id: str = Field(min_length=1, max_length=64)
    expected_revision: str = Field(min_length=1, max_length=256)
    text: str


class CleanJobBody(BaseModel):
    force: bool = False
    request_id: str = Field(min_length=1, max_length=64)
    expected_revision: str = Field(min_length=1, max_length=256)
    raw_revision: str = Field(min_length=1, max_length=256)


class CleanRevisionBody(BaseModel):
    request_id: str = Field(min_length=1, max_length=64)
    expected_revision: str = Field(min_length=1, max_length=256)
    base_clean_revision: str = Field(min_length=1, max_length=256)
    selected_block_ids: list[str] = Field(default_factory=list, max_length=100_000)
    edited_text: str | None = None


class StudySelectionBody(BaseModel):
    enabled: bool = False
    association_material_ids: list[str] = Field(default_factory=list, max_length=100)


class LectureImportBody(BaseModel):
    index_mode: str | None = None
    index_block_ids: list[str] | None = None
    request_id: str = Field(min_length=1, max_length=64)
    expected_revision: str = Field(min_length=1, max_length=256)
    raw_revision: str = Field(min_length=1, max_length=256)
    clean_revision: str = Field(min_length=1, max_length=256)
    confirm_teaching_content: bool = False
    study_index: StudySelectionBody | None = None


class EmphasisBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    request_id: str
    expected_revision: str
    selected_block_ids: list[str] | None = None
    budget: dict[str, Any] | None = None


class EmphasisResumeBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    request_id: str
    budget: dict[str, Any] | None = None


class LessonSourceSelectionBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    lecture_id: str = Field(min_length=1, max_length=256)
    source_kind: Literal["raw", "clean"] = "raw"
    selected_block_ids: list[str] | None = None


class LessonEmphasisBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    request_id: str = Field(min_length=1, max_length=64)
    expected_revision: str = Field(min_length=1, max_length=256)
    expected_collection_revision: str | None = Field(default=None, min_length=1, max_length=256)
    default_source_kind: Literal["raw", "clean"] = "raw"
    selections: list[LessonSourceSelectionBody] | None = None
    budget: dict[str, Any] | None = None


class LessonEmphasisResumeBody(EmphasisResumeBody):
    expected_revision: str = Field(min_length=1, max_length=256)


class LessonSignalReviewBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    request_id: str = Field(min_length=1, max_length=64)
    expected_revision: str = Field(min_length=1, max_length=256)
    state: Literal["proposed", "confirmed", "rejected"]
    generation_id: str = Field(min_length=1, max_length=256)
    expected_statement_digest: str = Field(min_length=1, max_length=256)
    expected_evidence_digest: str = Field(min_length=1, max_length=256)


class LessonPublicationBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    request_id: str = Field(min_length=1, max_length=64)
    expected_revision: str = Field(min_length=1, max_length=256)
    generation_id: str = Field(min_length=1, max_length=256)
    expected_review_set_digest: str = Field(min_length=1, max_length=256)


class LessonPartialPublicationBody(LessonPublicationBody):
    expected_active_publication_id: str | None = None
    confirm_replace_active: bool = False


class PageReprocessBody(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")
    request_id: str = Field(min_length=1, max_length=64)
    expected_material_revision: str = Field(min_length=1, max_length=256)
    pages: list[int] = Field(default_factory=list)
    selection: dict[str, Any] | None = None
    force: bool = False
    budget: dict[str, Any] | None = None
    mode: str = "ocr"


class StudyBuildBody(BaseModel):
    request_id: str = Field(min_length=1, max_length=64)
    expected_revision: str = Field(min_length=1, max_length=256)
    material_ids: list[str] | None = Field(default=None, max_length=10_000)
    mode: str = "build"
    failed_job_id: str | None = None
    allow_quality_review: bool = False
    budget: dict[str, Any] | None = None


class RelationReviewBody(BaseModel):
    request_id: str = Field(min_length=1, max_length=64)
    expected_revision: str = Field(min_length=1, max_length=256)
    review_state: str


class ManualRelationBody(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    request_id: str = Field(min_length=1, max_length=64)
    expected_revision: str = Field(min_length=1, max_length=256)
    from_entity: dict = Field(alias="from")
    to: dict
    predicate: str
    source_refs: list[dict] = Field(min_length=1, max_length=100)


class WrongLinkBody(BaseModel):
    request_id: str = Field(min_length=1, max_length=64)
    expected_revision: str = Field(min_length=1, max_length=256)
    question_id: str | None = None
    concept_ids: list[str] = Field(default_factory=list, max_length=100)


class AddWrongBody(BaseModel):
    request_id: str = Field(min_length=1, max_length=64)
    expected_revision: str = Field(min_length=1, max_length=256)
    note: str = ""
    student_answer: str = ""


@router.get("/{subject_id}")
async def get_workbench_subject(subject_id: str, _: None = Depends(require_auth)):
    subject = _subject(subject_id)
    return {
        "subject": {
            "id": subject.get("id"),
            "name": subject.get("name") or subject.get("id"),
            "term": subject.get("term") or "",
            "description": subject.get("description") or "",
        },
        "revision": _revision(subject_id),
        "meta_revision": material_presentation.read_meta(subject_id)["revision"],
    }


@router.get("/{subject_id}/materials")
async def list_materials(
    subject_id: str,
    kind: str | None = Query(default=None),
    cursor: str | None = Query(default=None),
    limit: int | None = Query(default=None),
    include_deleted: bool = Query(default=False),
    include_publications: bool = Query(default=False),
    _: None = Depends(require_auth),
):
    _subject(subject_id)
    if kind is not None:
        kind = require_kind(kind)
    page_size = require_page(limit)
    rows, revision = material_reader.list_materials(
        subject_id, kind=kind, include_deleted=include_deleted
    )
    page = paginate(rows, limit=page_size, cursor=cursor, scope=f"materials:{subject_id}:{kind or '*'}", revision=revision)
    page["meta_revision"] = material_presentation.read_meta(subject_id)["revision"]
    if include_publications:
        page["publications"] = initial_publication.read_publications(
            subject_id, [row["material_id"] for row in page["items"]]
        )
    return page


@router.get("/{subject_id}/material-items")
async def list_material_items(subject_id: str, _: None = Depends(require_auth)):
    _subject(subject_id)
    return material_presentation.list_items(subject_id)


@router.get("/{subject_id}/material-items/{item_id}")
async def get_material_item(
    subject_id: str, item_id: str, _: None = Depends(require_auth)
):
    _subject(subject_id)
    item = material_presentation.get_item(subject_id, item_id)
    return {"item": item, "meta_revision": material_presentation.read_meta(subject_id)["revision"]}


@router.post("/{subject_id}/material-items", status_code=201)
async def create_material_item(
    subject_id: str,
    body: ItemCreateBody = Body(...),
    _: None = Depends(require_auth),
):
    _subject(subject_id)
    result = material_presentation.create_item(
        subject_id,
        kind=require_kind(body.kind),
        title=body.title,
        note=body.note,
        material_ids=body.material_ids,
        expected_meta_revision=require_revision(
            body.expected_meta_revision, what="expected_meta_revision"
        ),
        request_id=require_uuid4(body.request_id),
    )
    return JSONResponse(status_code=201, content=result)


@router.patch("/{subject_id}/material-items/{item_id}")
async def update_material_item(
    subject_id: str,
    item_id: str,
    body: ItemUpdateBody = Body(...),
    _: None = Depends(require_auth),
):
    _subject(subject_id)
    fields = body.model_dump(exclude_unset=True)
    kwargs = {}
    for key in ("title", "note", "kind", "material_ids", "position"):
        if key in fields:
            kwargs[key] = fields[key]
    result = material_presentation.update_item(
        subject_id,
        item_id,
        expected_meta_revision=require_revision(
            body.expected_meta_revision, what="expected_meta_revision"
        ),
        request_id=require_uuid4(body.request_id),
        **kwargs,
    )
    return result


@router.delete("/{subject_id}/material-items/{item_id}")
async def delete_material_item(
    subject_id: str,
    item_id: str,
    body: ItemDeleteBody = Body(...),
    _: None = Depends(require_auth),
):
    _subject(subject_id)
    return material_presentation.delete_item(
        subject_id,
        item_id,
        expected_meta_revision=require_revision(
            body.expected_meta_revision, what="expected_meta_revision"
        ),
        request_id=require_uuid4(body.request_id),
    )


@router.patch("/{subject_id}/materials/{material_id}/presentation")
async def update_material_presentation(
    subject_id: str,
    material_id: str,
    body: FilePresentationBody = Body(...),
    _: None = Depends(require_auth),
):
    _subject(subject_id)
    fields = body.model_dump(exclude_unset=True)
    updates = {key: fields[key] for key in ("display_name", "note") if key in fields}
    return material_presentation.update_file_presentation(
        subject_id,
        material_id,
        expected_meta_revision=require_revision(
            body.expected_meta_revision, what="expected_meta_revision"
        ),
        request_id=require_uuid4(body.request_id),
        updates=updates,
    )


@router.get("/{subject_id}/materials/{material_id}/file")
async def get_material_file(
    subject_id: str,
    material_id: str,
    download: bool = Query(default=False),
    expected_source_sha256: str | None = Query(default=None),
    _: None = Depends(require_auth),
):
    _subject(subject_id)
    detail, record, _revision_value = material_reader.get_material(subject_id, material_id)
    path = material_reader.resolve_material_file(subject_id, record)
    if expected_source_sha256 is not None and material_reader._sha(path) != expected_source_sha256:
        raise WorkbenchError(WorkbenchCode.SOURCE_CHANGED)
    views = detail["available_views"]
    suffix = path.suffix.lower()
    image_types = {".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".webp": "image/webp", ".gif": "image/gif", ".bmp": "image/bmp"}
    media_type = "application/pdf" if suffix == ".pdf" else image_types.get(suffix, str(record.get("mime_type") or "application/octet-stream"))
    inline = (bool(views.get("inline_text")) or suffix == ".pdf" or suffix in image_types) and not download
    return FileResponse(
        path,
        media_type=media_type,
        filename=str(record.get("filename") or path.name),
        content_disposition_type="inline" if inline else "attachment",
        headers={"X-Content-Type-Options": "nosniff"},
    )


@router.get("/{subject_id}/document-repair/summary")
async def document_repair_summary(subject_id: str, _: None = Depends(require_auth)):
    _subject(subject_id)
    return document_batch_repair.summary(subject_id)


@router.post("/{subject_id}/document-repair/marks")
async def document_repair_mark(subject_id: str, body: dict[str, Any] = Body(...), _: None = Depends(require_auth)):
    _subject(subject_id)
    allowed = {"request_id", "material_id", "expected_material_revision", "expected_source_sha256",
               "expected_parse_revision", "expected_parse_identity", "expected_effective_text_signature", "locator", "action", "reason"}
    if set(body) - allowed:
        raise WorkbenchError(WorkbenchCode.INVALID_INPUT, detail="页标记请求包含未支持字段")
    locator = body.get("locator")
    if not isinstance(locator, dict):
        raise WorkbenchError(WorkbenchCode.INVALID_INPUT, detail="缺少页定位")
    return document_repair_marks.mark_page(
        subject_id, str(body.get("material_id") or ""),
        request_id=str(body.get("request_id") or ""),
        expected_material_revision=str(body.get("expected_material_revision") or ""),
        expected_source_sha256=str(body.get("expected_source_sha256") or ""),
        expected_parse_revision=body.get("expected_parse_revision") if isinstance(body.get("expected_parse_revision"), str) else None,
        locator=locator, action=str(body.get("action") or ""),
        reason=str(body.get("reason") or "user_marked_missed"),
        expected_parse_identity=body.get("expected_parse_identity"),
        expected_effective_text_signature=body.get("expected_effective_text_signature"),
    )


@router.post("/{subject_id}/document-repair")
async def start_document_repair_batch(subject_id: str, background_tasks: BackgroundTasks,
                                       body: dict[str, Any] = Body(...), _: None = Depends(require_auth)):
    _subject(subject_id)
    allowed = {"request_id", "expected_summary_version", "budget", "material_ids"}
    if set(body) - allowed:
        raise WorkbenchError(WorkbenchCode.INVALID_INPUT, detail="批量修复请求包含未支持字段")
    if body.get("budget") is not None and not isinstance(body["budget"], dict):
        raise WorkbenchError(WorkbenchCode.INVALID_INPUT, detail="预算必须是对象")
    budget = body.get("budget")
    material_ids = body.get("material_ids")
    return document_batch_repair.create_batch(
        subject_id, request_id=str(body.get("request_id") or ""),
        expected_summary_version=str(body.get("expected_summary_version") or ""),
        budget=budget, material_ids=material_ids,
        background_tasks=background_tasks,
    )


@router.get("/{subject_id}/document-repair/{job_id}")
async def read_document_repair_batch(subject_id: str, job_id: str, _: None = Depends(require_auth)):
    _subject(subject_id)
    return document_batch_repair.batch_view(subject_id, job_id)


@router.post("/{subject_id}/document-repair/{job_id}/resume")
async def resume_document_repair_batch(subject_id: str, job_id: str, background_tasks: BackgroundTasks,
                                        body: dict[str, Any] = Body(...), _: None = Depends(require_auth)):
    _subject(subject_id)
    allowed = {"request_id", "budget"}
    if set(body) - allowed:
        raise WorkbenchError(WorkbenchCode.INVALID_INPUT, detail="续跑请求包含未支持字段")
    if body.get("budget") is not None and not isinstance(body["budget"], dict):
        raise WorkbenchError(WorkbenchCode.INVALID_INPUT, detail="预算必须是对象")
    budget = body.get("budget")
    return document_batch_repair.resume_batch(
        subject_id, job_id, request_id=str(body.get("request_id") or ""),
        budget=budget, background_tasks=background_tasks,
    )


@router.get("/{subject_id}/materials/{material_id}/fusion-provenance")
async def get_material_fusion_provenance(
    subject_id: str,
    material_id: str,
    _: None = Depends(require_auth),
):
    _subject(subject_id)
    try:
        return document_fusion_publication.provenance_for_material(subject_id, material_id)
    except WorkbenchError as exc:
        # Optional metadata on an ordinary/edited material is absence, not a
        # failed preview. Missing material/auth errors must still propagate.
        if exc.code in {WorkbenchCode.DOCUMENT_FUSION_NOT_READY, WorkbenchCode.DOCUMENT_FUSION_STALE}:
            return None
        raise


@router.get("/{subject_id}/document-pairs")
async def list_document_pairs(
    subject_id: str,
    include_dissolved: bool = Query(False),
    _: None = Depends(require_auth),
):
    _subject(subject_id)
    return document_pairs.list_documents(subject_id, include_dissolved=include_dissolved)


@router.post("/{subject_id}/document-pairs", status_code=201)
async def create_document_pair(
    subject_id: str,
    body: dict[str, Any] = Body(...),
    _: None = Depends(require_auth),
):
    _subject(subject_id)
    allowed = {
        "request_id",
        "expected_revision",
        "pdf_material_id",
        "pptx_material_id",
        "primary_material_id",
        "relationship",
        "title",
        "note",
    }
    if set(body) - allowed:
        raise WorkbenchError(WorkbenchCode.INVALID_INPUT, detail="配对请求包含未支持字段")
    for key in ("pdf_material_id", "pptx_material_id", "primary_material_id"):
        if not isinstance(body.get(key), str) or not body.get(key):
            raise WorkbenchError(WorkbenchCode.INVALID_INPUT, detail="请选择 PDF、PPTX 和主来源。")
    return document_pairs.create_document(
        subject_id,
        request_id=str(body.get("request_id") or ""),
        expected_revision=str(body.get("expected_revision") or ""),
        pdf_material_id=str(body["pdf_material_id"]),
        pptx_material_id=str(body["pptx_material_id"]),
        primary_material_id=str(body["primary_material_id"]),
        relationship=str(body.get("relationship") or "same_content"),
        title=body.get("title"),
        note=body.get("note"),
    )


@router.get("/{subject_id}/document-pairs/{document_id}")
async def get_document_pair(
    subject_id: str,
    document_id: str,
    _: None = Depends(require_auth),
):
    _subject(subject_id)
    return document_pairs.get_document(subject_id, document_id)


@router.patch("/{subject_id}/document-pairs/{document_id}")
async def update_document_pair(
    subject_id: str,
    document_id: str,
    body: dict[str, Any] = Body(...),
    _: None = Depends(require_auth),
):
    _subject(subject_id)
    allowed = {
        "request_id",
        "expected_revision",
        "expected_document_revision",
        "title",
        "note",
        "relationship",
    }
    if set(body) - allowed:
        raise WorkbenchError(WorkbenchCode.INVALID_INPUT, detail="配对修改请求包含未支持字段")
    return document_pairs.update_document(
        subject_id,
        document_id,
        request_id=str(body.get("request_id") or ""),
        expected_revision=str(body.get("expected_revision") or ""),
        expected_document_revision=str(body.get("expected_document_revision") or ""),
        title=body.get("title"),
        note=body.get("note"),
        relationship=body.get("relationship"),
    )


@router.post("/{subject_id}/document-pairs/{document_id}/primary")
async def change_document_pair_primary(
    subject_id: str,
    document_id: str,
    body: dict[str, Any] = Body(...),
    _: None = Depends(require_auth),
):
    _subject(subject_id)
    allowed = {"request_id", "expected_revision", "expected_document_revision", "primary_variant_id"}
    if set(body) - allowed:
        raise WorkbenchError(WorkbenchCode.INVALID_INPUT, detail="换主来源请求包含未支持字段")
    return document_pairs.change_primary(
        subject_id,
        document_id,
        request_id=str(body.get("request_id") or ""),
        expected_revision=str(body.get("expected_revision") or ""),
        expected_document_revision=str(body.get("expected_document_revision") or ""),
        primary_variant_id=str(body.get("primary_variant_id") or ""),
    )


@router.post("/{subject_id}/document-pairs/{document_id}/dissolve")
async def dissolve_document_pair(
    subject_id: str,
    document_id: str,
    body: dict[str, Any] = Body(...),
    _: None = Depends(require_auth),
):
    _subject(subject_id)
    allowed = {"request_id", "expected_revision", "expected_document_revision"}
    if set(body) - allowed:
        raise WorkbenchError(WorkbenchCode.INVALID_INPUT, detail="解除配对请求包含未支持字段")
    return document_pairs.dissolve(
        subject_id,
        document_id,
        request_id=str(body.get("request_id") or ""),
        expected_revision=str(body.get("expected_revision") or ""),
        expected_document_revision=str(body.get("expected_document_revision") or ""),
    )


@router.post("/{subject_id}/document-pairs/{document_id}/variants", status_code=201)
async def add_document_pair_variant(
    subject_id: str,
    document_id: str,
    body: dict[str, Any] = Body(...),
    _: None = Depends(require_auth),
):
    _subject(subject_id)
    allowed = {
        "request_id",
        "expected_revision",
        "expected_document_revision",
        "material_id",
        "relationship",
    }
    if set(body) - allowed:
        raise WorkbenchError(WorkbenchCode.INVALID_INPUT, detail="添加格式来源请求包含未支持字段")
    return document_pairs.add_variant(
        subject_id,
        document_id,
        request_id=str(body.get("request_id") or ""),
        expected_revision=str(body.get("expected_revision") or ""),
        expected_document_revision=str(body.get("expected_document_revision") or ""),
        material_id=str(body.get("material_id") or ""),
        relationship=str(body.get("relationship") or "same_content"),
    )


@router.post("/{subject_id}/document-pairs/{document_id}/variants/remove")
async def remove_document_pair_variant(
    subject_id: str,
    document_id: str,
    body: dict[str, Any] = Body(...),
    _: None = Depends(require_auth),
):
    _subject(subject_id)
    allowed = {
        "request_id",
        "expected_revision",
        "expected_document_revision",
        "variant_id",
        "primary_variant_id",
    }
    if set(body) - allowed:
        raise WorkbenchError(WorkbenchCode.INVALID_INPUT, detail="移除格式来源请求包含未支持字段")
    return document_pairs.remove_variant(
        subject_id,
        document_id,
        request_id=str(body.get("request_id") or ""),
        expected_revision=str(body.get("expected_revision") or ""),
        expected_document_revision=str(body.get("expected_document_revision") or ""),
        variant_id=str(body.get("variant_id") or ""),
        primary_variant_id=body.get("primary_variant_id"),
    )


@router.get("/{subject_id}/document-pairs/{document_id}/sources")
async def get_document_pair_sources(
    subject_id: str,
    document_id: str,
    _: None = Depends(require_auth),
):
    _subject(subject_id)
    detail = document_pairs.get_document(subject_id, document_id, include_alignment=False)
    views = document_pair_sources.pair_source_views(
        subject_id,
        {"document_id": document_id, "variants": detail["variants"]},
        for_alignment=False,
    )
    return {
        **views,
        "document_revision": detail["revision"],
        "collection_revision": detail["collection_revision"],
        "primary_variant_id": detail["primary_variant_id"],
        "effective_material_id": detail["effective_material_id"],
        "fused": detail["fused"],
        "fusion_publication_id": detail.get("fusion_publication_id"),
        "index_notice": detail["index_notice"],
    }


@router.get("/{subject_id}/document-pairs/{document_id}/alignment")
async def get_document_pair_alignment(
    subject_id: str,
    document_id: str,
    _: None = Depends(require_auth),
):
    _subject(subject_id)
    return document_pairs.read_alignment(subject_id, document_id)


@router.post("/{subject_id}/document-pairs/{document_id}/alignment/page-order")
async def document_pair_by_page_order(subject_id: str, document_id: str, body: dict[str, Any] = Body(...),
                                      _: None = Depends(require_auth)):
    from deeptutor.subjects import page_number_alignment
    _subject(subject_id)
    return page_number_alignment.command(subject_id, document_id, body)


@router.post("/{subject_id}/document-pairs/{document_id}/alignment/plan")
async def plan_document_pair_alignment(
    subject_id: str,
    document_id: str,
    body: dict[str, Any] = Body(...),
    _: None = Depends(require_auth),
):
    _subject(subject_id)
    allowed = {
        "request_id",
        "expected_revision",
        "expected_document_revision",
        "expected_alignment_revision",
    }
    if set(body) - allowed:
        raise WorkbenchError(WorkbenchCode.INVALID_INPUT, detail="生成对齐请求包含未支持字段")
    return document_pairs.plan_alignment(
        subject_id,
        document_id,
        request_id=str(body.get("request_id") or ""),
        expected_revision=str(body.get("expected_revision") or ""),
        expected_document_revision=str(body.get("expected_document_revision") or ""),
        expected_alignment_revision=body.get("expected_alignment_revision"),
    )


@router.put("/{subject_id}/document-pairs/{document_id}/alignment")
async def save_document_pair_alignment(
    subject_id: str,
    document_id: str,
    body: dict[str, Any] = Body(...),
    _: None = Depends(require_auth),
):
    _subject(subject_id)
    allowed = {
        "request_id",
        "expected_revision",
        "expected_document_revision",
        "expected_alignment_revision",
        "source_set_digest",
        "units",
        "confirm",
    }
    if set(body) - allowed:
        raise WorkbenchError(WorkbenchCode.INVALID_INPUT, detail="保存对齐请求包含未支持字段")
    units = body.get("units")
    if not isinstance(units, list):
        raise WorkbenchError(WorkbenchCode.INVALID_INPUT, detail="对齐映射必须是数组")
    return document_pairs.save_alignment(
        subject_id,
        document_id,
        request_id=str(body.get("request_id") or ""),
        expected_revision=str(body.get("expected_revision") or ""),
        expected_document_revision=str(body.get("expected_document_revision") or ""),
        expected_alignment_revision=str(body.get("expected_alignment_revision") or ""),
        source_set_digest=str(body.get("source_set_digest") or ""),
        units=units,
        confirm=body.get("confirm", False),
    )


@router.get("/{subject_id}/document-pairs/{document_id}/fusion")
async def get_document_pair_fusion(
    subject_id: str,
    document_id: str,
    _: None = Depends(require_auth),
):
    _subject(subject_id)
    return document_fusion.read_fusion(subject_id, document_id)


@router.post("/{subject_id}/document-pairs/{document_id}/fusion/readings")
def reconcile_pair_readings(subject_id: str, document_id: str, _: None = Depends(require_auth)):
    from deeptutor.subjects import document_fusion_readings
    _subject(subject_id)
    document_fusion_readings.refresh(subject_id, document_id)
    return document_fusion.read_fusion(subject_id, document_id)


@router.get("/{subject_id}/document-pairs/{document_id}/source-pixels/{material_id}/{page}")
def document_pair_pixels(subject_id: str, document_id: str, material_id: str, page: int,
                         _: None = Depends(require_auth)):
    from fastapi.responses import Response
    from deeptutor.subjects import document_fusion_readings
    _subject(subject_id)
    data, scope = document_fusion_readings.original_pixels(subject_id, document_id, material_id, page)
    return Response(data, media_type="image/png", headers={"Cache-Control": "private, no-store", "X-Pixel-Scope": scope})


@router.post("/{subject_id}/document-pairs/{document_id}/fusion/build")
async def build_document_pair_fusion(
    subject_id: str,
    document_id: str,
    body: dict[str, Any] = Body(...),
    _: None = Depends(require_auth),
):
    _subject(subject_id)
    allowed = {"request_id", "expected_revision", "expected_document_revision",
               "expected_alignment_revision", "expected_fusion_revision"}
    if set(body) - allowed:
        raise WorkbenchError(WorkbenchCode.INVALID_INPUT, detail="生成融合候选请求包含未支持字段")
    return document_fusion.build_candidates(
        subject_id, document_id,
        request_id=str(body.get("request_id") or ""),
        expected_revision=str(body.get("expected_revision") or ""),
        expected_document_revision=str(body.get("expected_document_revision") or ""),
        expected_alignment_revision=str(body.get("expected_alignment_revision") or ""),
        expected_fusion_revision=body.get("expected_fusion_revision"),
    )


@router.post("/{subject_id}/document-pairs/{document_id}/fusion/review-plan")
async def review_document_pair_fusion_plan(
    subject_id: str,
    document_id: str,
    body: dict[str, Any] = Body(...),
    _: None = Depends(require_auth),
):
    _subject(subject_id)
    allowed = {"expected_fusion_revision", "expected_document_revision",
               "expected_alignment_revision", "mode", "segment_ids", "regions"}
    if set(body) - allowed:
        raise WorkbenchError(WorkbenchCode.INVALID_INPUT, detail="补读规划请求包含未支持字段")
    mode = str(body.get("mode") or "")
    segment_ids = body.get("segment_ids")
    if segment_ids is not None and (not isinstance(segment_ids, list)
                                    or any(not isinstance(row, str) or not row for row in segment_ids)):
        raise WorkbenchError(WorkbenchCode.INVALID_INPUT, detail="片段 id 必须是数组")
    if mode == "all_problems" and segment_ids is not None:
        raise WorkbenchError(WorkbenchCode.INVALID_INPUT, detail="all_problems 模式不接受片段 id")
    if mode == "selected" and not segment_ids:
        raise WorkbenchError(WorkbenchCode.INVALID_INPUT, detail="selected 模式需要非空片段 id")
    return document_quality_routing.fusion_review_plan(
        subject_id, document_id,
        expected_fusion_revision=str(body.get("expected_fusion_revision") or ""),
        expected_document_revision=str(body.get("expected_document_revision") or ""),
        expected_alignment_revision=str(body.get("expected_alignment_revision") or ""),
        mode=mode, segment_ids=segment_ids, regions=body.get("regions"),
    )


@router.patch("/{subject_id}/document-pairs/{document_id}/fusion/selections")
async def save_document_fusion_selections(subject_id: str, document_id: str, body: dict[str, Any] = Body(...),
                                          _: None = Depends(require_auth)):
    _subject(subject_id)
    fields = {"request_id", "expected_document_revision", "expected_fusion_revision", "expected_alignment_revision", "changes"}
    if set(body) != fields:
        raise WorkbenchError(WorkbenchCode.INVALID_INPUT, detail="批量保存请求字段无效。")
    return document_fusion.save_selections(subject_id, document_id, **body)


@router.patch("/{subject_id}/document-pairs/{document_id}/fusion/selection")
async def update_document_pair_fusion_selection(
    subject_id: str,
    document_id: str,
    body: dict[str, Any] = Body(...),
    _: None = Depends(require_auth),
):
    _subject(subject_id)
    allowed = {"request_id", "expected_fusion_revision", "expected_document_revision",
               "expected_alignment_revision", "logical_unit_id", "segment_id",
               "candidate_id", "text", "action", "replace_manual"}
    if set(body) - allowed:
        raise WorkbenchError(WorkbenchCode.INVALID_INPUT, detail="融合采用请求包含未支持字段")
    text = body.get("text")
    if text is not None and not isinstance(text, str):
        raise WorkbenchError(WorkbenchCode.INVALID_INPUT, detail="人工正文必须是文本")
    candidate = body.get("candidate_id")
    if candidate is not None and not isinstance(candidate, str):
        raise WorkbenchError(WorkbenchCode.INVALID_INPUT, detail="候选标识必须是文本")
    return document_fusion.update_selection(
        subject_id, document_id,
        request_id=str(body.get("request_id") or ""),
        expected_fusion_revision=str(body.get("expected_fusion_revision") or ""),
        expected_document_revision=str(body.get("expected_document_revision") or ""),
        expected_alignment_revision=str(body.get("expected_alignment_revision") or ""),
        logical_unit_id=str(body.get("logical_unit_id") or ""),
        segment_id=str(body.get("segment_id") or ""),
        candidate_id=candidate,
        text=text,
        action=str(body.get("action") or ("select" if candidate else "edit")),
    )






@router.post("/{subject_id}/document-pairs/{document_id}/fusion/quality-candidates", status_code=201)
async def import_document_pair_quality_candidates(
    subject_id: str,
    document_id: str,
    body: dict[str, Any] = Body(...),
    _: None = Depends(require_auth),
):
    _subject(subject_id)
    allowed = {"request_id", "expected_fusion_revision", "expected_document_revision",
               "expected_alignment_revision", "quality_job_id", "expected_job_revision",
               "candidate_ids"}
    if set(body) != allowed:
        raise WorkbenchError(WorkbenchCode.INVALID_INPUT, detail="质量候选导入字段不完整或包含未支持字段")
    candidate_ids = body.get("candidate_ids")
    if not isinstance(candidate_ids, list):
        raise WorkbenchError(WorkbenchCode.INVALID_INPUT, detail="candidate_ids 必须是数组")
    return document_quality_adoption.import_pair_candidates(
        subject_id, document_id,
        request_id=str(body.get("request_id") or ""),
        expected_fusion_revision=str(body.get("expected_fusion_revision") or ""),
        expected_document_revision=str(body.get("expected_document_revision") or ""),
        expected_alignment_revision=str(body.get("expected_alignment_revision") or ""),
        quality_job_id=str(body.get("quality_job_id") or ""),
        expected_job_revision=str(body.get("expected_job_revision") or ""),
        candidate_ids=candidate_ids,
    )


@router.post("/{subject_id}/document-pairs/{document_id}/fusion/quality-confirmations")
async def confirm_document_pair_quality(
    subject_id: str,
    document_id: str,
    body: dict[str, Any] = Body(...),
    _: None = Depends(require_auth),
):
    _subject(subject_id)
    allowed = {"request_id", "expected_fusion_revision", "expected_document_revision",
               "expected_alignment_revision", "candidate_id", "text_hash",
               "assessment_id", "image_hash", "region_ids", "reason", "correction"}
    if set(body) - allowed or not {"request_id", "expected_fusion_revision", "expected_document_revision",
                                   "expected_alignment_revision", "candidate_id", "text_hash",
                                   "assessment_id", "image_hash", "region_ids"} <= set(body):
        raise WorkbenchError(WorkbenchCode.INVALID_INPUT, detail="质量确认字段不完整或包含未支持字段")
    regions = body.get("region_ids")
    if not isinstance(regions, list) or not regions or any(not isinstance(row, str) or not row for row in regions):
        raise WorkbenchError(WorkbenchCode.INVALID_INPUT, detail="region_ids 必须是非空字符串数组")
    return document_quality_adoption.confirm_pair_quality(
        subject_id, document_id,
        request_id=str(body.get("request_id") or ""),
        expected_fusion_revision=str(body.get("expected_fusion_revision") or ""),
        expected_document_revision=str(body.get("expected_document_revision") or ""),
        expected_alignment_revision=str(body.get("expected_alignment_revision") or ""),
        candidate_id=str(body.get("candidate_id") or ""),
        text_hash=str(body.get("text_hash") or ""),
        assessment_id=str(body.get("assessment_id") or ""),
        image_hash=str(body.get("image_hash") or ""),
        region_ids=regions, correction=body.get("correction"),
        reason=str(body.get("reason") or ""),
    )


@router.post("/{subject_id}/materials/{material_id}/quality/review-plan")
async def review_material_quality_plan(
    subject_id: str,
    material_id: str,
    body: dict[str, Any] = Body(...),
    _: None = Depends(require_auth),
):
    _subject(subject_id)
    allowed = {"expected_material_revision", "expected_parse_revision", "expected_text_revision"}
    if set(body) != allowed:
        raise WorkbenchError(WorkbenchCode.INVALID_INPUT, detail="单材料质量计划字段不完整或包含未支持字段")
    return document_quality_routing.material_review_plan(
        subject_id, material_id,
        expected_material_revision=str(body.get("expected_material_revision") or ""),
        expected_parse_revision=str(body.get("expected_parse_revision") or ""),
        expected_text_revision=str(body.get("expected_text_revision") or ""),
    )


@router.post("/{subject_id}/document-quality-jobs", status_code=202)
async def create_document_quality_job(
    subject_id: str,
    body: dict[str, Any] = Body(...),
    background_tasks: BackgroundTasks = None,
    _: None = Depends(require_auth),
):
    _subject(subject_id)
    allowed = {"request_id", "owner", "owner_id", "plan_id", "plan_request",
               "target_ids", "model_ref", "budget"}
    if set(body) - allowed:
        raise WorkbenchError(WorkbenchCode.INVALID_INPUT, detail="质量审查任务包含未支持字段")
    owner = str(body.get("owner") or "")
    if owner not in {"material", "pair"}:
        raise WorkbenchError(WorkbenchCode.INVALID_INPUT, detail="owner 必须是 material 或 pair")
    plan_request = body.get("plan_request")
    if not isinstance(plan_request, dict):
        raise WorkbenchError(WorkbenchCode.INVALID_INPUT, detail="plan_request 必须是对象")
    target_ids = body.get("target_ids")
    if not isinstance(target_ids, list):
        raise WorkbenchError(WorkbenchCode.INVALID_INPUT, detail="target_ids 必须是数组")
    model_ref = body.get("model_ref")
    if model_ref is not None and not isinstance(model_ref, dict):
        raise WorkbenchError(WorkbenchCode.INVALID_INPUT, detail="model_ref 必须是对象")
    budget = body.get("budget")
    if budget is not None and not isinstance(budget, dict):
        raise WorkbenchError(WorkbenchCode.INVALID_INPUT, detail="budget 必须是对象")
    created = document_quality_jobs.create_job(
        subject_id,
        request_id=str(body.get("request_id") or ""),
        owner=owner,
        owner_id=str(body.get("owner_id") or ""),
        plan_id=str(body.get("plan_id") or ""),
        plan_request=plan_request,
        target_ids=target_ids,
        model_ref=model_ref,
        budget=budget,
    )
    if background_tasks is not None and not created.get("duplicate"):
        background_tasks.add_task(document_quality_jobs.run_job, subject_id, created["job"]["job_id"])
    return created["job"]


@router.get("/{subject_id}/document-quality-jobs/{job_id}")
async def get_document_quality_job(
    subject_id: str,
    job_id: str,
    _: None = Depends(require_auth),
):
    _subject(subject_id)
    return document_quality_jobs.get_job(subject_id, job_id)


@router.post("/{subject_id}/document-quality-jobs/{job_id}/cancel")
async def cancel_document_quality_job(
    subject_id: str,
    job_id: str,
    body: dict[str, Any] = Body(...),
    _: None = Depends(require_auth),
):
    _subject(subject_id)
    allowed = {"request_id", "expected_job_revision"}
    if set(body) != allowed:
        raise WorkbenchError(WorkbenchCode.INVALID_INPUT, detail="取消质量审查字段不完整或包含未支持字段")
    return document_quality_jobs.cancel_job(
        subject_id, job_id, request_id=str(body.get("request_id") or ""),
        expected_job_revision=str(body.get("expected_job_revision") or ""),
    )


@router.post("/{subject_id}/document-quality-jobs/{job_id}/resume", status_code=202)
async def resume_document_quality_job(
    subject_id: str,
    job_id: str,
    body: dict[str, Any] = Body(...),
    background_tasks: BackgroundTasks = None,
    _: None = Depends(require_auth),
):
    _subject(subject_id)
    allowed = {"request_id", "expected_job_revision", "expected_plan_id"}
    if set(body) != allowed:
        raise WorkbenchError(WorkbenchCode.INVALID_INPUT, detail="恢复质量审查字段不完整或包含未支持字段")
    job = document_quality_jobs.resume_job(
        subject_id, job_id, request_id=str(body.get("request_id") or ""),
        expected_job_revision=str(body.get("expected_job_revision") or ""),
        expected_plan_id=str(body.get("expected_plan_id") or ""),
    )
    if background_tasks is not None and not job.get("duplicate"):
        background_tasks.add_task(document_quality_jobs.run_job, subject_id, job_id)
    return job


@router.get("/{subject_id}/document-quality-jobs/{job_id}/images/{image_id}")
async def get_document_quality_image(subject_id: str, job_id: str, image_id: str,
                                    _: None = Depends(require_auth)):
    _subject(subject_id)
    return Response(document_quality_jobs.image_bytes(subject_id, job_id, image_id),
                    media_type="image/png", headers={"Cache-Control": "private, no-store"})


@router.post("/{subject_id}/document-pairs/{document_id}/fusion/visual-jobs", status_code=202)
async def create_document_pair_visual_job(
    subject_id: str,
    document_id: str,
    body: dict[str, Any] = Body(...),
    background_tasks: BackgroundTasks = None,
    _: None = Depends(require_auth),
):
    _subject(subject_id)
    allowed = {"request_id", "expected_fusion_revision", "expected_document_revision",
               "segment_ids", "budget", "model_ref"}
    if set(body) - allowed:
        raise WorkbenchError(WorkbenchCode.INVALID_INPUT, detail="视觉补读请求包含未支持字段")
    segment_ids = body.get("segment_ids")
    if not isinstance(segment_ids, list) or not segment_ids:
        raise WorkbenchError(WorkbenchCode.INVALID_INPUT, detail="请选择待补读片段")
    budget = body.get("budget")
    if budget is not None and not isinstance(budget, dict):
        raise WorkbenchError(WorkbenchCode.INVALID_INPUT, detail="预算必须是对象")
    model_ref = body.get("model_ref")
    if model_ref is not None and not isinstance(model_ref, dict):
        raise WorkbenchError(WorkbenchCode.INVALID_INPUT, detail="视觉模型必须是对象")
    job = document_fusion_jobs.create_job(
        subject_id, document_id,
        request_id=str(body.get("request_id") or ""),
        expected_fusion_revision=str(body.get("expected_fusion_revision") or ""),
        expected_document_revision=str(body.get("expected_document_revision") or ""),
        segment_ids=segment_ids,
        budget=budget,
        model_ref=model_ref,
    )
    if background_tasks is not None:
        background_tasks.add_task(document_fusion_jobs.run_job, subject_id, job["job_id"])
    return job


@router.get("/{subject_id}/document-fusion-jobs/{job_id}")
async def get_document_fusion_job(
    subject_id: str,
    job_id: str,
    _: None = Depends(require_auth),
):
    _subject(subject_id)
    return document_fusion_jobs.get_job(subject_id, job_id)


@router.post("/{subject_id}/document-fusion-jobs/{job_id}/cancel")
async def cancel_document_fusion_job(
    subject_id: str,
    job_id: str,
    _: None = Depends(require_auth),
):
    _subject(subject_id)
    return document_fusion_jobs.cancel_job(subject_id, job_id)


@router.get("/{subject_id}/document-fusion-jobs/{job_id}/targets/{target_id}/image")
async def get_document_fusion_image(subject_id: str, job_id: str, target_id: str,
                                   _: None = Depends(require_auth)):
    _subject(subject_id)
    return Response(document_fusion_jobs.target_image(subject_id, job_id, target_id),
                    media_type="image/png", headers={"Cache-Control": "private, no-store"})


@router.post("/{subject_id}/document-fusion-jobs/{job_id}/resume", status_code=202)
async def resume_document_fusion_job(
    subject_id: str,
    job_id: str,
    background_tasks: BackgroundTasks = None,
    _: None = Depends(require_auth),
):
    _subject(subject_id)
    job = document_fusion_jobs.get_job(subject_id, job_id)
    if job.get("status") not in {"pending", "failed", "queued", "running"}:
        return job
    if background_tasks is not None:
        background_tasks.add_task(document_fusion_jobs.run_job, subject_id, job_id)
    return job


@router.post("/{subject_id}/document-pairs/{document_id}/fusion/publish", status_code=201)
async def publish_document_pair_fusion(
    subject_id: str,
    document_id: str,
    body: dict[str, Any] = Body(...),
    _: None = Depends(require_auth),
):
    _subject(subject_id)
    allowed = {"request_id", "expected_fusion_revision", "expected_document_revision",
               "expected_alignment_revision", "expected_active_publication_id",
               "accept_partial", "confirm_replace_manual", "expected_manual_text_revision"}
    if set(body) - allowed:
        raise WorkbenchError(WorkbenchCode.INVALID_INPUT, detail="发布统一正文请求包含未支持字段")
    if body.get("accept_partial") not in (None, True, False):
        raise WorkbenchError(WorkbenchCode.INVALID_INPUT, detail="部分发布确认无效")
    return document_fusion_publication.publish(
        subject_id, document_id,
        request_id=str(body.get("request_id") or ""),
        expected_fusion_revision=str(body.get("expected_fusion_revision") or ""),
        expected_document_revision=str(body.get("expected_document_revision") or ""),
        expected_alignment_revision=str(body.get("expected_alignment_revision") or ""),
        expected_active_publication_id=body.get("expected_active_publication_id"),
        accept_partial=body.get("accept_partial") is True,
        confirm_replace_manual=body.get("confirm_replace_manual") is True,
        expected_manual_text_revision=body.get("expected_manual_text_revision"),
    )


@router.get("/{subject_id}/document-pairs/{document_id}/fusion/provenance")
async def get_document_pair_fusion_provenance(
    subject_id: str,
    document_id: str,
    _: None = Depends(require_auth),
):
    _subject(subject_id)
    return document_fusion_publication.provenance(subject_id, document_id)


@router.post("/{subject_id}/document-pairs/{document_id}/fusion/recover")
async def recover_document_pair_fusion(
    subject_id: str,
    document_id: str,
    _: None = Depends(require_auth),
):
    _subject(subject_id)
    return {"recovered": document_fusion_publication.recover(subject_id)}


@router.get("/{subject_id}/index-build-choices")
async def index_build_choices(subject_id: str, _: None = Depends(require_auth)):
    _subject(subject_id)
    from deeptutor.subjects import lecture_projection
    return {"items": lecture_projection.choices(subject_id)}


@router.post("/{subject_id}/index-builds")
async def create_manual_index_build(subject_id: str, background_tasks: BackgroundTasks,
                                    body: dict[str, Any] = Body(...), _: None = Depends(require_auth)):
    _subject(subject_id)
    allowed = {"request_id", "expected_catalog_revision", "material_ids", "index_types",
               "retrieval_budget", "study_budget", "allow_partial_material_ids"}
    if set(body) - allowed:
        raise WorkbenchError(WorkbenchCode.INVALID_INPUT, detail="建立索引请求包含未支持字段")
    material_ids = body.get("material_ids")
    index_types = body.get("index_types")
    if not isinstance(material_ids, list) or not isinstance(index_types, list):
        raise WorkbenchError(WorkbenchCode.INVALID_INPUT, detail="必须提供范围与索引类型")
    for key in ('retrieval_budget', 'study_budget'):
        if body.get(key) is not None and not isinstance(body[key], dict):
            raise WorkbenchError(WorkbenchCode.INVALID_INPUT, detail='预算必须是对象')
    return manual_index_build.create_build(
        subject_id, request_id=str(body.get("request_id") or ""),
        expected_catalog_revision=str(body.get("expected_catalog_revision") or ""),
        material_ids=[str(value) for value in material_ids],
        index_types=[str(value) for value in index_types],
        retrieval_budget=body.get("retrieval_budget") if isinstance(body.get("retrieval_budget"), dict) else None,
        study_budget=body.get("study_budget") if isinstance(body.get("study_budget"), dict) else None,
        allow_partial_material_ids=body.get("allow_partial_material_ids"),
        background_tasks=background_tasks,
    )


@router.post("/{subject_id}/index-builds/{build_id}/resume")
async def resume_manual_index_build(subject_id: str, build_id: str, background_tasks: BackgroundTasks,
                                    body: dict[str, Any] = Body(...), _: None = Depends(require_auth)):
    _subject(subject_id)
    if set(body) - {'request_id', 'retrieval_budget', 'study_budget'}:
        raise WorkbenchError(WorkbenchCode.INVALID_INPUT)
    return manual_index_build.resume_build(subject_id, build_id, request_id=body.get('request_id'),
        retrieval_budget=body.get('retrieval_budget'), study_budget=body.get('study_budget'), background_tasks=background_tasks)


@router.get("/{subject_id}/index-builds/{build_id}")
async def read_manual_index_build(subject_id: str, build_id: str, _: None = Depends(require_auth)):
    _subject(subject_id)
    return manual_index_build.read_build(subject_id, build_id)




@router.get("/{subject_id}/materials/{material_id}/formula-objects")
async def get_formula_objects(
    subject_id: str,
    material_id: str,
    parse_revision: str | None = Query(default=None, max_length=128),
    catalog_sha256: str | None = Query(default=None, pattern=r"^[0-9a-f]{64}$"),
    _: None = Depends(require_auth),
):
    _subject(subject_id)
    from deeptutor.subjects import document_state

    identity = material_text.current_text_identity(subject_id, material_id)
    selected = parse_revision
    _detail, record, _rev = material_reader.get_material(subject_id, material_id)
    if record.get("deleted"):
        raise WorkbenchError(WorkbenchCode.MATERIAL_NOT_FOUND)
    if selected and catalog_sha256:
        raise WorkbenchError(WorkbenchCode.INVALID_INPUT)
    if not selected and not catalog_sha256:
        pinned = document_state.pinned_revision(subject_id, record)
        selected = str(pinned.get("parse_revision") or "") if pinned else ""
    value = pptx_formula_objects.objects_for_revision(subject_id, material_id, selected) if selected else None
    if not selected:
        value = pptx_formula_objects.objects_for_material(subject_id, record, catalog_sha256=catalog_sha256)
        if value is not None and not catalog_sha256:
            projection = material_reader.source_blocks(subject_id, material_id)
            value = pptx_formula_objects.with_block_alignment(value, projection.get("blocks") or [])
    if value is None:
        return {"available": False, "reason": "formula_objects_not_extracted",
                "parse_revision": selected or None, "objects": [], "slides": [], "counts": {},
                "text_revision": identity.get("text_revision")}
    return {"available": True, **value,
            "parse_revision": selected or value.get("parse_revision"),
            "text_revision": identity.get("text_revision")}


@router.get("/{subject_id}/materials/{material_id}/formula-objects/{occurrence_id}/preview")
async def get_formula_preview(subject_id: str, material_id: str, occurrence_id: str,
                              parse_revision: str | None = Query(default=None, max_length=128),
                              _: None = Depends(require_auth)):
    _subject(subject_id)
    _, record, _rev = material_reader.get_material(subject_id, material_id)
    if record.get("deleted"):
        raise WorkbenchError(WorkbenchCode.MATERIAL_NOT_FOUND)
    catalog = (pptx_formula_objects.objects_for_revision(subject_id, material_id, parse_revision)
               if parse_revision else pptx_formula_objects.objects_for_material(subject_id, record))
    obj = next((o for o in (catalog or {}).get("objects", []) if o["occurrence_id"] == occurrence_id), None)
    if obj and obj["source_sha256"] == record.get("sha256"):
        try:
            data = await asyncio.to_thread(pptx_formula_objects.preview_png,
                material_reader.resolve_material_file(subject_id, record), record, obj)
        except (OSError, ValueError, KeyError):
            data = None
        if data:
            return Response(content=data, media_type="image/png", headers={"X-Content-Type-Options": "nosniff"})
    raise HTTPException(status_code=404, detail="原件中没有可直接显示的公式预览图。")


@router.get("/{subject_id}/materials/{material_id}/text-preview")
async def get_material_text_preview(
    subject_id: str,
    material_id: str,
    cursor: str | None = Query(default=None),
    limit: int | None = Query(default=None),
    block_id: str | None = Query(default=None, max_length=256),
    text_revision: str | None = Query(default=None, max_length=256),
    material_revision: str | None = Query(default=None, max_length=256),
    _: None = Depends(require_auth),
):
    _subject(subject_id)
    result = material_preview.material_text_preview(
        subject_id, material_id, limit=require_page(limit), cursor=cursor,
        block_id=block_id, text_revision=text_revision, material_revision=material_revision,
    )
    if isinstance(result, dict):
        result = {**result, "quality_review": document_quality_adoption.material_quality_view(
            subject_id, material_id)}
    return result








@router.get("/{subject_id}/document-visual/models")
async def get_document_visual_models(subject_id: str, _: None = Depends(require_auth)):
    _subject(subject_id)
    from deeptutor.subjects import document_visual
    return document_visual.visual_models()


@router.get("/{subject_id}/materials/{material_id}/quality/candidates")
async def get_material_quality_candidates(subject_id: str, material_id: str,
                                          _: None = Depends(require_auth)):
    _subject(subject_id)
    return document_quality_adoption.material_quality_view(subject_id, material_id)


@router.post("/{subject_id}/materials/{material_id}/quality/candidates", status_code=201)
async def import_material_quality_candidates(
    subject_id: str, material_id: str, body: dict[str, Any] = Body(...),
    _: None = Depends(require_auth),
):
    _subject(subject_id)
    allowed = {"request_id", "expected_material_revision", "expected_text_revision",
               "quality_job_id", "expected_job_revision", "candidate_ids"}
    if set(body) != allowed:
        raise WorkbenchError(WorkbenchCode.INVALID_INPUT, detail="材料质量候选导入字段不完整或包含未支持字段")
    ids = body.get("candidate_ids")
    if not isinstance(ids, list):
        raise WorkbenchError(WorkbenchCode.INVALID_INPUT, detail="candidate_ids 必须是数组")
    return document_quality_adoption.import_material_candidates(
        subject_id, material_id, request_id=str(body.get("request_id") or ""),
        expected_material_revision=str(body.get("expected_material_revision") or ""),
        expected_text_revision=str(body.get("expected_text_revision") or ""),
        quality_job_id=str(body.get("quality_job_id") or ""),
        expected_job_revision=str(body.get("expected_job_revision") or ""),
        candidate_ids=ids,
    )


@router.post("/{subject_id}/materials/{material_id}/quality/selection")
async def select_material_quality_candidate(
    subject_id: str, material_id: str, body: dict[str, Any] = Body(...),
    _: None = Depends(require_auth),
):
    _subject(subject_id)
    allowed = {"request_id", "expected_material_revision", "expected_text_revision",
               "candidate_id", "text", "action", "replace_manual"}
    if set(body) - allowed or "request_id" not in body:
        raise WorkbenchError(WorkbenchCode.INVALID_INPUT, detail="材料选择字段不完整或包含未支持字段")
    return document_quality_adoption.select_material_candidate(
        subject_id, material_id, request_id=str(body.get("request_id") or ""),
        expected_material_revision=str(body.get("expected_material_revision") or ""),
        expected_text_revision=str(body.get("expected_text_revision") or ""),
        candidate_id=body.get("candidate_id"), text=body.get("text"), replace_manual=body.get("replace_manual") is True,
        action=str(body.get("action") or ("select" if body.get("candidate_id") else "edit")),
    )


@router.post("/{subject_id}/materials/{material_id}/quality/confirmations")
async def confirm_material_quality(
    subject_id: str, material_id: str, body: dict[str, Any] = Body(...),
    _: None = Depends(require_auth),
):
    _subject(subject_id)
    allowed = {"request_id", "expected_material_revision", "expected_text_revision",
               "candidate_id", "text_hash", "assessment_id", "image_hash", "region_ids", "reason", "correction"}
    required = {"request_id", "expected_material_revision", "expected_text_revision",
                "candidate_id", "text_hash", "assessment_id", "image_hash", "region_ids"}
    if set(body) - allowed or not required <= set(body):
        raise WorkbenchError(WorkbenchCode.INVALID_INPUT, detail="材料质量确认字段不完整或包含未支持字段")
    regions = body.get("region_ids")
    if not isinstance(regions, list) or not regions:
        raise WorkbenchError(WorkbenchCode.INVALID_INPUT, detail="region_ids 必须是非空数组")
    return document_quality_adoption.confirm_material_quality(
        subject_id, material_id, request_id=str(body.get("request_id") or ""),
        expected_material_revision=str(body.get("expected_material_revision") or ""),
        expected_text_revision=str(body.get("expected_text_revision") or ""),
        candidate_id=str(body.get("candidate_id") or ""),
        text_hash=str(body.get("text_hash") or ""),
        assessment_id=str(body.get("assessment_id") or ""),
        image_hash=str(body.get("image_hash") or ""),
        region_ids=[str(row) for row in regions], reason=str(body.get("reason") or ""), correction=body.get("correction"),
    )


@router.get("/{subject_id}/materials/{material_id}/quality")
async def get_material_quality(subject_id: str, material_id: str, _: None = Depends(require_auth)):
    _subject(subject_id)
    return document_quality_adoption.material_quality_view(subject_id, material_id)


@router.get("/{subject_id}/materials/{material_id}/document-preview")
async def get_document_preview(
    subject_id: str,
    material_id: str,
    cursor: str | None = Query(default=None),
    limit: int | None = Query(default=None),
    page: int | None = Query(default=None, ge=1),
    include_candidate: bool = Query(default=False),
    _: None = Depends(require_auth),
):
    _subject(subject_id)
    return material_pages.document_preview(
        subject_id, material_id, limit=require_page(limit), cursor=cursor, page_number=page,
        include_candidate=include_candidate,
    )




@router.get("/{subject_id}/material-items/{item_id}/document-preview")
async def get_item_document_preview(
    subject_id: str,
    item_id: str,
    cursor: str | None = Query(default=None),
    limit: int | None = Query(default=None),
    _: None = Depends(require_auth),
):
    _subject(subject_id)
    return material_pages.item_document_preview(
        subject_id, item_id, limit=require_page(limit), cursor=cursor
    )

@router.get("/{subject_id}/materials/{material_id}/pages/{page}/exam-rows/{row_id}/image")
def exam_row_image(subject_id: str, material_id: str, page: int, row_id: str,
                   context: bool = Query(default=False), _: None = Depends(require_auth)):
    from fastapi.responses import Response
    from deeptutor.subjects import exam_rows, material_reader, document_recognition, document_visual

    _subject(subject_id)
    _, record, _ = material_reader.get_material(subject_id, material_id)
    if record.get("deleted") or page < 1:
        raise WorkbenchError(WorkbenchCode.MATERIAL_NOT_FOUND)
    row = next((r for r in exam_rows.readings(subject_id, record, page) if r["id"] == row_id), None)
    if row is None:
        raise WorkbenchError(WorkbenchCode.REVISION_CONFLICT, detail="本行原页依据已变化。")
    source = document_recognition._verify_source(subject_id, record)
    bbox = None if context else row.get("bbox") or row["context_bbox"]
    if bbox:
        # Keep nearby labels in view and allow very short lines in high-resolution scans.
        x0, y0, x1, y1 = bbox
        bbox = [max(0., x0 - .025), max(0., y0 - .025), min(1., x1 + .025), min(1., y1 + .025)]
    if source.suffix.lower() == ".pdf":
        data, _, _ = document_visual._pdf_page_png(source, page=page, bbox=bbox)
    else:
        data, _, _ = document_visual._image_page_png(source, bbox=bbox)
    return Response(data, media_type="image/png", headers={"Cache-Control": "private, no-store"})


@router.post("/{subject_id}/materials/{material_id}/pages/review")
async def review_document_page(
    subject_id: str,
    material_id: str,
    body: dict[str, Any] = Body(...),
    _: None = Depends(require_auth),
):
    _subject(subject_id)
    allowed = {
        "request_id", "expected_material_revision", "expected_source_sha256",
        "expected_parse_revision", "expected_effective_text_signature", "locator",
        "action", "blocks", "candidate_id", "expected_page_review_revision", "exam_text", "exam_attribution",
        "replace_row_id", "accept_partial",
    }
    if set(body) - allowed:
        raise WorkbenchError(WorkbenchCode.INVALID_INPUT, detail="页复核请求包含未支持字段")
    locator = body.get("locator")
    if not isinstance(locator, dict):
        raise WorkbenchError(WorkbenchCode.INVALID_INPUT, detail="缺少页定位")
    action = str(body.get("action") or "")
    blocks = body.get("blocks")
    candidate_fields = {"candidate_id", "expected_page_review_revision"}
    exam_actions = material_pages.EXAM_ROW_ACTIONS
    scope_confirm = (action == "confirm" and "candidate_id" not in body
                     and "expected_page_review_revision" in body)
    if scope_confirm:
        required = {"expected_page_review_revision", "expected_material_revision",
                    "expected_source_sha256", "expected_parse_revision",
                    "expected_effective_text_signature"}
        if (not required.issubset(body)
                or not isinstance(body.get("expected_page_review_revision"), str)
                or body.get("expected_parse_revision") is not None
                and not isinstance(body.get("expected_parse_revision"), str)):
            raise WorkbenchError(WorkbenchCode.INVALID_INPUT, detail="缺少有效的页复核版本，请刷新后重试")
    elif action in {"adopt_candidate","revoke_candidate"} or action in exam_actions or candidate_fields.intersection(body):
        required = candidate_fields | {"expected_material_revision", "expected_source_sha256",
                                      "expected_parse_revision", "expected_effective_text_signature"}
        if (not required.issubset(body) or action not in {"adopt_candidate", "revoke_candidate", "edit_and_confirm", "adopt_region"} | exam_actions
                or not isinstance(body.get("candidate_id"), str) or not body["candidate_id"]
                or not isinstance(body.get("expected_page_review_revision"), str)
                or body["expected_parse_revision"] is not None and not isinstance(body["expected_parse_revision"], str)
                or action in {"adopt_candidate","revoke_candidate"} and "blocks" in body):
            raise WorkbenchError(WorkbenchCode.INVALID_INPUT, detail="缺少有效的页版本或候选信息，请重新打开识别结果")
    if "accept_partial" in body and type(body["accept_partial"]) is not bool:
        raise WorkbenchError(WorkbenchCode.INVALID_INPUT, detail="部分确认标记必须是布尔值")
    if action == "edit_and_confirm":
        if not isinstance(blocks, list) or not blocks:
            raise WorkbenchError(WorkbenchCode.INVALID_INPUT, detail="编辑确认需要这一页的正文")
    elif action in {"adopt_candidate", "adopt_region", "revoke_candidate"} | exam_actions:
        if blocks not in (None, []):
            raise WorkbenchError(WorkbenchCode.INVALID_INPUT, detail="采用候选项不接受客户端正文")
        blocks = []
    elif action in {"confirm", "exclude"}:
        if blocks not in (None, []):
            raise WorkbenchError(WorkbenchCode.INVALID_INPUT, detail="确认/排除不接受整页正文")
        blocks = []
    else:
        raise WorkbenchError(WorkbenchCode.INVALID_INPUT, detail="未知的页复核动作")
    return material_pages.review_page(
        subject_id,
        material_id,
        request_id=str(body.get("request_id") or ""),
        expected_material_revision=str(body.get("expected_material_revision") or ""),
        expected_source_sha256=str(body.get("expected_source_sha256") or ""),
        expected_parse_revision=body.get("expected_parse_revision") if isinstance(body.get("expected_parse_revision"), str) else None,
        expected_effective_text_signature=str(body.get("expected_effective_text_signature") or ""),
        locator=locator,
        action=action,
        blocks=blocks,
        candidate_id=body.get("candidate_id") if isinstance(body.get("candidate_id"), str) else None,
        exam_text=body.get("exam_text"), exam_attribution=body.get("exam_attribution"),
        replace_row_id=body.get("replace_row_id") if isinstance(body.get("replace_row_id"), str) else None,
        expected_page_review_revision=body.get("expected_page_review_revision") if isinstance(body.get("expected_page_review_revision"), str) else None,
        accept_partial=bool(body.get("accept_partial")),
    )


@router.get("/{subject_id}/material-items/{item_id}/text-preview")
async def get_item_text_preview(
    subject_id: str,
    item_id: str,
    cursor: str | None = Query(default=None),
    limit: int | None = Query(default=None),
    _: None = Depends(require_auth),
):
    _subject(subject_id)
    return material_preview.item_text_preview(
        subject_id, item_id, limit=require_page(limit), cursor=cursor
    )


@router.put("/{subject_id}/materials/{material_id}/text-revisions")
async def save_material_text_revision(
    subject_id: str,
    material_id: str,
    background_tasks: BackgroundTasks,
    body: MaterialTextBody = Body(...),
    _: None = Depends(require_auth),
):
    _subject(subject_id)
    result = material_text.save_material_text(
        subject_id,
        material_id,
        request_id=require_uuid4(body.request_id),
        expected_text_revision=require_revision(
            body.expected_text_revision, what="expected_text_revision"
        ),
        expected_material_revision=require_revision(
            body.expected_material_revision, what="expected_material_revision"
        ),
        base_signature=require_revision(body.base_signature, what="base_signature"),
        blocks=[row.model_dump() for row in body.blocks],
        followup=body.followup,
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
        result["update_status"] = "not_requested"
        result["update"] = None
    return result


@router.get("/{subject_id}/materials/{material_id}/formula-review")
def get_formula_review(subject_id: str, material_id: str, page: int = Query(ge=1),
                       _: None = Depends(require_auth)):
    _subject(subject_id)
    from deeptutor.subjects import formula_review
    _, record, _ = material_reader.get_material(subject_id, material_id)
    value = formula_review.page(subject_id, record, page)
    if value is None:
        raise WorkbenchError(WorkbenchCode.MATERIAL_NOT_FOUND, detail="这一页没有公式草稿")
    return value


@router.post("/{subject_id}/materials/{material_id}/formula-review/{page}/decisions")
def decide_formula_line(subject_id: str, material_id: str, page: int,
                        body: FormulaLineBody, _: None = Depends(require_auth)):
    _subject(subject_id)
    from deeptutor.subjects import formula_review
    _, record, _ = material_reader.get_material(subject_id, material_id)
    if str(record.get("revision") or "") != body.expected_material_revision:
        raise WorkbenchError(WorkbenchCode.REVISION_CONFLICT)
    try:
        return formula_review.decide(
            subject_id, record, page,
            line_id=body.line_id, decision=body.decision, text=body.text,
            expected_revision=body.expected_formula_review_revision,
        )
    except ValueError as exc:
        detail = {
            "stale_formula_review": "公式行草稿已变化，请刷新后重试。",
            "line_not_found": "公式行已变化，请刷新后重试。",
            "empty_replacement": "公式行替换不能为空。",
            "replacement_must_be_single_row": "请只输入当前公式行，正文和其他行保持原样。",
            "invalid_decision": "公式行决定无效。",
        }.get(str(exc), "公式行草稿不可用。")
        raise WorkbenchError(WorkbenchCode.REVISION_CONFLICT, detail=detail) from exc


@router.post("/{subject_id}/materials/{material_id}/text-revisions/confirm-textbook")
def confirm_textbook_revision(subject_id: str, material_id: str, body: TextbookConfirmBody,
                              _: None = Depends(require_auth)):
    _subject(subject_id)
    return material_text.confirm_textbook(subject_id, material_id, **body.model_dump())


@router.post("/{subject_id}/materials/{material_id}/text-revisions/restore")
async def restore_material_text_revision(
    subject_id: str,
    material_id: str,
    body: MaterialTextRestoreBody = Body(...),
    _: None = Depends(require_auth),
):
    _subject(subject_id)
    return material_text.restore_material_text(
        subject_id,
        material_id,
        request_id=require_uuid4(body.request_id),
        expected_text_revision=require_revision(
            body.expected_text_revision, what="expected_text_revision"
        ),
        expected_material_revision=require_revision(
            body.expected_material_revision, what="expected_material_revision"
        ),
        base_signature=require_revision(body.base_signature, what="base_signature"),
    )


@router.post("/{subject_id}/material-items/{item_id}/text-revisions", status_code=201)
async def save_item_text_revision(
    subject_id: str,
    item_id: str,
    body: ItemTextBody = Body(...),
    _: None = Depends(require_auth),
):
    _subject(subject_id)
    return material_text.save_item_text(
        subject_id,
        item_id,
        request_id=require_uuid4(body.request_id),
        expected_item_revision=require_revision(
            body.expected_item_revision, what="expected_item_revision"
        ),
        expected_preview_revision=require_revision(
            body.expected_preview_revision, what="expected_preview_revision"
        ),
        members=[row.model_dump() for row in body.members],
    )


@router.get("/{subject_id}/materials/{material_id}/parsed")
async def get_parsed(
    subject_id: str,
    material_id: str,
    cursor: str | None = Query(default=None),
    limit: int | None = Query(default=None),
    _: None = Depends(require_auth),
):
    _subject(subject_id)
    return material_reader.parsed_material(
        subject_id, material_id, limit=require_page(limit), cursor=cursor
    )

@router.get("/{subject_id}/materials/{material_id}/retrieval-chunks")
async def get_retrieval_chunks(
    subject_id: str,
    material_id: str,
    cursor: str | None = Query(default=None),
    limit: int | None = Query(default=None),
    _: None = Depends(require_auth),
):
    _subject(subject_id)
    return material_reader.retrieval_chunks(
        subject_id, material_id, limit=require_page(limit), cursor=cursor
    )


@router.get("/{subject_id}/materials/{material_id}")
async def get_material(
    subject_id: str,
    material_id: str,
    _: None = Depends(require_auth),
):
    _subject(subject_id)
    detail, _record, _revision_value = material_reader.get_material(subject_id, material_id)
    return detail


@router.post("/{subject_id}/materials/{material_id}/pages/reprocess", status_code=202)
async def reprocess_material_pages(
    subject_id: str,
    material_id: str,
    background_tasks: BackgroundTasks,
    body: PageReprocessBody = Body(...),
    _: None = Depends(require_auth),
):
    _subject(subject_id)
    if body.mode != "ocr":
        raise WorkbenchError(WorkbenchCode.INVALID_INPUT, detail="当前仅支持问题页 OCR")
    result = source_preparation.create_page_reprocess_job(
        subject_id,
        material_id=material_id,
        pages=body.pages,
        selection=body.selection,
        force=bool(body.force),
        budget=body.budget,
        expected_material_revision=require_revision(
            body.expected_material_revision, what="expected_material_revision"
        ),
        request_id=require_uuid4(body.request_id),
        background_tasks=background_tasks,
        mode=body.mode,
    )
    return JSONResponse(status_code=202, content=result)


@router.post("/{subject_id}/materials/upload", status_code=202)
async def upload_material(
    subject_id: str,
    background_tasks: BackgroundTasks,
    files: list[UploadFile] = File(...),
    kind: str = Form(...),
    request_id: str = Form(...),
    expected_revision: str = Form(...),
    replacements: str | None = Form(default=None),
    file_metadata_json: str | None = Form(default=None),
    item_id: str | None = Form(default=None),
    item_expected_revision: str | None = Form(default=None),
    new_item: str | None = Form(default=None),
    auto_repair_after_parse: str | None = Form(default=None),
    courseware_strategy: str | None = Form(default=None),
    courseware_budget: str | None = Form(default=None),
    _: None = Depends(require_auth),
):
    _subject(subject_id)
    request_id = require_uuid4(request_id)
    auto_repair: bool | None = None
    if auto_repair_after_parse is not None:
        if auto_repair_after_parse not in {"true", "false"}:
            raise WorkbenchError(WorkbenchCode.INVALID_INPUT, detail="auto_repair_after_parse 必须是 true 或 false")
        auto_repair = auto_repair_after_parse == "true"
    expected_revision = require_revision(expected_revision)
    kind = require_kind(kind)
    payload = await material_mutations.upload_batch(
        subject_id,
        files=files,
        kind=kind,
        expected_revision=expected_revision,
        request_id=request_id,
        replacements_raw=replacements,
        file_metadata_raw=file_metadata_json,
        item_id=item_id or None,
        item_expected_revision=item_expected_revision or None,
        new_item_raw=new_item,
        auto_repair_after_parse=auto_repair,
        courseware_strategy=courseware_strategy,
        courseware_budget=courseware_budget,
        background_tasks=background_tasks,
    )
    return JSONResponse(status_code=202, content=payload)


@router.get("/{subject_id}/learning/pipelines/{run_id}")
@router.get("/{subject_id}/pipelines/{run_id}")
async def get_pipeline_run(
    subject_id: str,
    run_id: str,
    _: None = Depends(require_auth),
):
    _subject(subject_id)
    run = pipeline_runs.get_run(subject_id, run_id)
    if run is None:
        raise WorkbenchError(WorkbenchCode.JOB_NOT_FOUND)
    return {"pipeline": pipeline_runs.public_run(run)}


@router.get("/{subject_id}/materials/{material_id}/pipeline")
async def get_material_pipeline(
    subject_id: str,
    material_id: str,
    _: None = Depends(require_auth),
):
    _subject(subject_id)
    material_reader.get_material(subject_id, material_id)
    run = pipeline_runs.latest_for_material(subject_id, material_id)
    return {
        "material_id": material_id,
        "pipeline": pipeline_runs.public_run(run) if run is not None else None,
    }


@router.get("/{subject_id}/materials/{material_id}/publication")
async def get_material_publication(
    subject_id: str,
    material_id: str,
    _: None = Depends(require_auth),
):
    _subject(subject_id)
    material_reader.get_material(subject_id, material_id)
    publication = initial_publication.read_publication(subject_id, material_id)
    return {
        "material_id": material_id,
        "publication": publication,
    }


@router.delete("/{subject_id}/materials/{material_id}")
async def delete_material(
    subject_id: str,
    material_id: str,
    background_tasks: BackgroundTasks,
    body: DeleteMaterialBody = Body(...),
    _: None = Depends(require_auth),
):
    _subject(subject_id)
    payload = await material_mutations.run_request_operation(asyncio.to_thread(
        material_mutations.delete_material,
        subject_id,
        material_id,
        expected_revision=require_revision(body.expected_revision),
        expected_material_revision=require_revision(body.expected_material_revision, what="expected_material_revision"),
        request_id=require_uuid4(body.request_id),
        background_tasks=background_tasks,
    ))
    return payload


@router.get("/{subject_id}/jobs")
async def list_jobs(
    subject_id: str,
    kind: str | None = Query(default=None),
    cursor: str | None = Query(default=None),
    limit: int | None = Query(default=None),
    active_first: bool = Query(default=False),
    _: None = Depends(require_auth),
):
    _subject(subject_id)
    if kind is not None and kind not in JOB_KINDS:
        raise WorkbenchError(WorkbenchCode.INVALID_INPUT)
    records = workbench_jobs.list_job_records(subject_id, kind=kind)
    if active_first:
        records.sort(key=lambda record: record["status"] not in ("queued", "running"))
    items = [document_recognition.public_document_job(record) for record in records]
    return paginate(items, limit=require_page(limit), cursor=cursor, scope=f"jobs:{subject_id}:{kind or '*'}:{active_first}", revision=_revision(subject_id))


@router.get("/{subject_id}/jobs/{job_id}")
async def get_job(subject_id: str, job_id: str, _: None = Depends(require_auth)):
    _subject(subject_id)
    return {
        "job": document_recognition.public_document_job(
            workbench_jobs.read_job(subject_id, job_id)
        )
    }


@router.post("/{subject_id}/jobs/{job_id}/cancel", status_code=202)
async def cancel_job(
    subject_id: str,
    job_id: str,
    body: CancelBody = Body(...),
    _: None = Depends(require_auth),
):
    _subject(subject_id)
    request_id = require_uuid4(body.request_id)
    expected = require_revision(body.expected_revision)
    digest = material_catalog.request_digest("job_cancel", {"job_id": job_id, "expected_revision": expected})
    prior = workbench_jobs.lookup_result(subject_id, request_id, digest)
    if prior is not None:
        return JSONResponse(status_code=202, content={"job": prior, "duplicate": True})
    record = workbench_jobs.request_cancel(subject_id, job_id, expected_revision=expected)
    try:
        pipeline_runs.cancel_for_job(subject_id, job_id)
    except Exception:
        logger.warning("Could not mark pipeline run cancelled", exc_info=True)
    if record["status"] == "running":
        if record.get("kind") == "lecture_clean":
            lecture_cleaning.cancel_event_for_tests(subject_id, job_id).set()
        elif record.get("kind") == "study_index":
            study_index.cancel_event_for_tests(subject_id, job_id).set()
        elif record.get("kind") == "page_reprocess":
            source_preparation.cancel_page_event_for_tests(subject_id, job_id).set()
        elif record.get("kind") in ("document_parse", "document_visual"):
            document_recognition.cancel_event_for_tests(subject_id, job_id).set()
        else:
            workbench_indexing.cancel_event_for_tests(subject_id, job_id).set()
    view = job_view(record)
    workbench_jobs.remember_result(subject_id, request_id, digest, view)
    return JSONResponse(status_code=202, content={"job": view, "duplicate": False})


@router.post("/{subject_id}/jobs/{job_id}/retry", status_code=202)
async def retry_job(
    subject_id: str,
    job_id: str,
    background_tasks: BackgroundTasks,
    body: RetryJobBody = Body(...),
    _: None = Depends(require_auth),
):
    _subject(subject_id)
    request_id = require_uuid4(body.request_id)
    expected = require_revision(body.expected_revision)
    current = workbench_jobs.read_job(subject_id, job_id)
    if current["revision"] != expected:
        raise WorkbenchError(WorkbenchCode.REVISION_CONFLICT)
    if current.get("kind") == "lesson_emphasis":
        from deeptutor.subjects import lesson_emphasis
        result = await _lesson_write(lesson_emphasis.resume_job, subject_id, job_id,
                                    request_id=request_id, expected_revision=expected,
                                    budget=body.budget, background_tasks=background_tasks)
        return JSONResponse(status_code=202, content=result)
    if current.get('kind') == 'manual_index_build':
        result = manual_index_build.resume_build(subject_id, job_id, request_id=request_id, background_tasks=background_tasks)
        return JSONResponse(status_code=202, content=result)
    if current.get("kind") == "study_index":
        result = await material_mutations.run_request_operation(asyncio.to_thread(
            study_index.retry_build_job,
            subject_id,
            job_id,
            expected_revision=expected,
            request_id=request_id,
            background_tasks=background_tasks,
            authorized_budget=body.budget,
        ))
        return JSONResponse(status_code=202, content=result)
    if current.get("kind") in ("document_parse", "document_visual"):
        result = document_recognition.retry_parse_job(
            subject_id,
            job_id,
            request_id=request_id,
            expected_revision=expected,
            budget=body.budget,
            background_tasks=background_tasks,
        )
        return JSONResponse(status_code=202, content=result)
    if current.get("kind") == "page_reprocess":
        digest = material_catalog.request_digest(
            "page_reprocess_retry", {"job_id": job_id, "expected_revision": expected}
        )
        prior = workbench_jobs.lookup_result(subject_id, request_id, digest)
        if prior is not None:
            return JSONResponse(status_code=202, content={"job": prior, "duplicate": True})
        result = await material_mutations.run_request_operation(asyncio.to_thread(
            source_preparation.retry_page_reprocess_job,
            subject_id,
            job_id,
            request_id=request_id,
            background_tasks=background_tasks,
        ))
        return JSONResponse(status_code=202, content=result)
    if current.get("kind") == "lecture_emphasis":
        from deeptutor.subjects import lecture_emphasis
        return JSONResponse(status_code=202, content=lecture_emphasis.resume_job(
            subject_id, job_id, request_id=require_uuid4(body.request_id),
            budget=body.budget, background_tasks=background_tasks))
    if current.get("kind") == "lecture_clean":
        digest = material_catalog.request_digest("lecture_clean_retry", {"failed_job_id": job_id})
        prior = workbench_jobs.lookup_result(subject_id, request_id, digest)
        if prior is not None:
            return JSONResponse(status_code=202, content={"job": prior, "duplicate": True})
        result = await material_mutations.run_request_operation(asyncio.to_thread(
            lecture_cleaning.retry_clean_job,
            subject_id,
            job_id,
            request_id=request_id,
            request_digest=digest,
            background_tasks=background_tasks,
        ))
        workbench_jobs.remember_result(subject_id, request_id, digest, result["job"])
        return JSONResponse(status_code=202, content=result)
    digest = material_catalog.request_digest("job_retry", {"job_id": job_id, "expected_revision": expected})
    prior = workbench_jobs.lookup_result(subject_id, request_id, digest)
    if prior is not None:
        return JSONResponse(status_code=202, content={"job": prior, "duplicate": True})
    result = await material_mutations.retry_job(
        subject_id,
        job_id,
        request_id=request_id,
        request_digest=digest,
        background_tasks=background_tasks,
    )
    workbench_jobs.remember_result(subject_id, request_id, digest, result["job"])
    return JSONResponse(status_code=202, content=result)


@router.post("/{subject_id}/knowledge/{kb_name}/index-jobs", status_code=202)
async def create_index_job(
    subject_id: str,
    kb_name: str,
    background_tasks: BackgroundTasks,
    body: IndexJobBody = Body(...),
    _: None = Depends(require_auth),
):
    _subject(subject_id)
    request_id = require_uuid4(body.request_id)
    expected = require_revision(body.expected_revision)
    if body.mode not in ("retry", "rebuild"):
        raise WorkbenchError(WorkbenchCode.INVALID_INPUT)
    digest_payload = {
        "kb_name": kb_name,
        "mode": body.mode,
        "failed_job_id": body.failed_job_id,
        "expected_revision": expected,
    }
    if body.budget is not None:
        digest_payload["budget"] = dict(body.budget)
    digest = material_catalog.request_digest("index_job", digest_payload)
    prior = workbench_jobs.lookup_result(subject_id, request_id, digest)
    if prior is not None:
        return JSONResponse(status_code=202, content={"job": prior, "duplicate": True, "noop": False})
    current = _revision(subject_id)
    if current != expected:
        raise WorkbenchError(WorkbenchCode.REVISION_CONFLICT)
    result = await material_mutations.rebuild_index(
        subject_id,
        kb_name=kb_name,
        request_id=request_id,
        request_digest=digest,
        background_tasks=background_tasks,
        mode=body.mode,
        failed_job_id=body.failed_job_id,
        budget=body.budget,
    )
    if result.get("job"):
        workbench_jobs.remember_result(subject_id, request_id, digest, result["job"])
    return JSONResponse(status_code=202, content=result)


@router.post("/{subject_id}/materials/repair-preview")
async def repair_preview(
    subject_id: str,
    body: RepairPreviewBody = Body(...),
    _: None = Depends(require_auth),
):
    _subject(subject_id)
    return material_repair.preview(
        subject_id, expected_revision=require_revision(body.expected_revision)
    )


@router.post("/{subject_id}/materials/repair")
async def repair_materials(
    subject_id: str,
    body: RepairBody = Body(...),
    _: None = Depends(require_auth),
):
    _subject(subject_id)
    return await material_mutations.run_request_operation(asyncio.to_thread(material_repair.repair,
        subject_id,
        expected_revision=require_revision(body.expected_revision),
        preview_revision=require_revision(body.preview_revision, what="preview_revision"),
        action=body.action,
        request_id=require_uuid4(body.request_id),
    ))


# ---------------------------------------------------------------------------
# SUB-R2 classroom sources, raw snapshots, cleaning and imports
# ---------------------------------------------------------------------------
class LessonCommandBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    request_id: str = Field(min_length=1, max_length=64)
    expected_revision: str = Field(min_length=1, max_length=256)


class LessonMemberBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    lecture_id: str = Field(min_length=1, max_length=256)
    label: str | None = Field(default=None, max_length=200)
    note: str = Field(default="", max_length=4000)
    activity: Literal["teaching", "break", "quiz", "unspecified"] = "unspecified"


class LessonCreateBody(LessonCommandBody):
    title: str = Field(min_length=1, max_length=200)
    date: str | None = Field(default=None, max_length=10)
    note: str = Field(default="", max_length=4000)
    members: list[LessonMemberBody] = Field(default_factory=list)


class LessonScopedBody(LessonCommandBody):
    expected_collection_revision: str = Field(min_length=1, max_length=256)


class LessonUpdateBody(LessonScopedBody):
    title: str | None = Field(default=None, max_length=200)
    date: str | None = Field(default=None, max_length=10)
    note: str | None = Field(default=None, max_length=4000)


class LessonAddMembersBody(LessonScopedBody):
    members: list[LessonMemberBody] = Field(min_length=1)


class LessonMemberIdsBody(LessonScopedBody):
    lecture_ids: list[str]


class LessonMemberUpdateBody(LessonScopedBody):
    label: str | None = Field(default=None, max_length=200)
    note: str | None = Field(default=None, max_length=4000)
    activity: Literal["teaching", "break", "quiz", "unspecified"] | None = None


class LessonMoveBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    request_id: str = Field(min_length=1, max_length=64)
    expected_collection_revision: str = Field(min_length=1, max_length=256)
    from_lesson_id: str = Field(min_length=1, max_length=256)
    to_lesson_id: str = Field(min_length=1, max_length=256)
    expected_from_revision: str = Field(min_length=1, max_length=256)
    expected_to_revision: str = Field(min_length=1, max_length=256)
    lecture_id: str = Field(min_length=1, max_length=256)
    position: int = Field(ge=0, strict=True)


class LessonRollbackBody(LessonCommandBody):
    migration_id: str = Field(min_length=1, max_length=256)


async def _lesson_write(fn, *args, **kwargs):
    # Once a mutation is dispatched, let its thread finish its atomic commit
    # even if the HTTP caller disconnects; never abandon a half-applied move.
    return await material_mutations.run_request_operation(asyncio.to_thread(fn, *args, **kwargs))


@router.get("/{subject_id}/lessons")
async def list_lessons(subject_id: str, cursor: str | None = None, limit: int | None = None,
                       include_dissolved: bool = False, _: None = Depends(require_auth)):
    _subject(subject_id)
    return await asyncio.to_thread(lessons.list_lessons_page, subject_id,
                                   cursor=cursor, limit=require_page(limit),
                                   include_dissolved=include_dissolved)


@router.get("/{subject_id}/lesson-sources")
async def list_lesson_sources(subject_id: str, assigned: bool = False, cursor: str | None = None,
                              limit: int | None = None, _: None = Depends(require_auth)):
    _subject(subject_id)
    # First-use audio identity checks may read a large original. Keep that I/O
    # off the API event loop; to_thread preserves the authenticated scope.
    return await asyncio.to_thread(lessons.list_lesson_sources_page, subject_id,
                                   assigned=assigned, cursor=cursor, limit=require_page(limit))


@router.get("/{subject_id}/lessons-migration/preview")
async def preview_lesson_migration(subject_id: str, _: None = Depends(require_auth)):
    _subject(subject_id)
    return await asyncio.to_thread(lessons.migration_preview, subject_id)


@router.post("/{subject_id}/lessons-migration")
async def apply_lesson_migration(subject_id: str, body: LessonCommandBody, _: None = Depends(require_auth)):
    _subject(subject_id)
    return await _lesson_write(lessons.apply_migration, subject_id, **body.model_dump())


@router.post("/{subject_id}/lessons-migration/rollback")
async def rollback_lesson_migration(subject_id: str, body: LessonRollbackBody, _: None = Depends(require_auth)):
    _subject(subject_id)
    return await _lesson_write(lessons.rollback_migration, subject_id, **body.model_dump())


@router.post("/{subject_id}/lessons/move-member")
async def move_lesson_member(subject_id: str, body: LessonMoveBody, _: None = Depends(require_auth)):
    _subject(subject_id)
    return await _lesson_write(lessons.move_member, subject_id, **body.model_dump())


@router.post("/{subject_id}/lessons", status_code=201)
async def create_lesson(subject_id: str, body: LessonCreateBody, _: None = Depends(require_auth)):
    _subject(subject_id)
    return await _lesson_write(lessons.create_lesson, subject_id, **body.model_dump())


@router.get("/{subject_id}/lessons/{lesson_id}")
async def get_lesson(subject_id: str, lesson_id: str, _: None = Depends(require_auth)):
    _subject(subject_id)
    return await asyncio.to_thread(lessons.get_lesson_detail, subject_id, lesson_id)


@router.patch("/{subject_id}/lessons/{lesson_id}")
async def update_lesson(subject_id: str, lesson_id: str, body: LessonUpdateBody, _: None = Depends(require_auth)):
    _subject(subject_id)
    changes = body.model_dump(exclude_unset=True, exclude={"request_id", "expected_revision", "expected_collection_revision"})
    return await _lesson_write(lessons.update_lesson, subject_id, lesson_id, request_id=body.request_id,
                               expected_revision=body.expected_revision,
                               expected_collection_revision=body.expected_collection_revision, changes=changes)


@router.post("/{subject_id}/lessons/{lesson_id}/members")
async def add_lesson_members(subject_id: str, lesson_id: str, body: LessonAddMembersBody, _: None = Depends(require_auth)):
    _subject(subject_id)
    return await _lesson_write(lessons.add_members, subject_id, lesson_id, **body.model_dump())


@router.put("/{subject_id}/lessons/{lesson_id}/member-order")
async def reorder_lesson_members(subject_id: str, lesson_id: str, body: LessonMemberIdsBody, _: None = Depends(require_auth)):
    _subject(subject_id)
    return await _lesson_write(lessons.reorder_members, subject_id, lesson_id, **body.model_dump())


@router.post("/{subject_id}/lessons/{lesson_id}/members/remove")
async def remove_lesson_members(subject_id: str, lesson_id: str, body: LessonMemberIdsBody, _: None = Depends(require_auth)):
    _subject(subject_id)
    return await _lesson_write(lessons.remove_members, subject_id, lesson_id, **body.model_dump())


@router.patch("/{subject_id}/lessons/{lesson_id}/members/{lecture_id}")
async def update_lesson_member(subject_id: str, lesson_id: str, lecture_id: str,
                               body: LessonMemberUpdateBody, _: None = Depends(require_auth)):
    _subject(subject_id)
    changes = body.model_dump(exclude_unset=True, exclude={"request_id", "expected_revision", "expected_collection_revision"})
    return await _lesson_write(lessons.update_member, subject_id, lesson_id, lecture_id=lecture_id,
                               request_id=body.request_id, expected_revision=body.expected_revision,
                               expected_collection_revision=body.expected_collection_revision, changes=changes)


@router.post("/{subject_id}/lessons/{lesson_id}/dissolve")
async def dissolve_lesson(subject_id: str, lesson_id: str, body: LessonScopedBody, _: None = Depends(require_auth)):
    _subject(subject_id)
    return await _lesson_write(lessons.dissolve_lesson, subject_id, lesson_id, **body.model_dump())


@router.get("/{subject_id}/lectures")
async def list_lectures(
    subject_id: str,
    cursor: str | None = Query(default=None),
    sources_cursor: str | None = Query(default=None),
    limit: int | None = Query(default=None),
    _: None = Depends(require_auth),
):
    _subject(subject_id)
    return lectures.list_lectures_page(
        subject_id,
        cursor=cursor,
        sources_cursor=sources_cursor,
        limit=require_page(limit),
    )


@router.post("/{subject_id}/lectures", status_code=201)
async def register_lecture(
    subject_id: str,
    body: LectureRegisterBody = Body(...),
    _: None = Depends(require_auth),
):
    _subject(subject_id)
    request_id = require_uuid4(body.request_id)
    expected = require_revision(body.expected_revision)
    if body.origin not in LECTURE_ORIGINS:
        raise WorkbenchError(WorkbenchCode.INVALID_INPUT, detail="unknown lecture origin")
    if body.origin == "asr":
        if not body.asr_job_id or body.file_index is None:
            raise WorkbenchError(WorkbenchCode.INVALID_INPUT, detail="asr_job_id and file_index are required")
        return await material_mutations.run_request_operation(asyncio.to_thread(
            lectures.register_asr,
            subject_id,
            asr_job_id=body.asr_job_id,
            file_index=body.file_index,
            title=body.title,
            expected_revision=expected,
            request_id=request_id,
        ))
    if body.origin == "legacy":
        if not body.legacy_source_id:
            raise WorkbenchError(WorkbenchCode.INVALID_INPUT, detail="legacy_source_id is required")
        return await material_mutations.run_request_operation(asyncio.to_thread(
            lectures.register_legacy,
            subject_id,
            legacy_source_id=body.legacy_source_id,
            title=body.title,
            expected_revision=expected,
            request_id=request_id,
        ))
    if body.text is None:
        raise WorkbenchError(WorkbenchCode.INVALID_INPUT, detail="text is required")
    return await material_mutations.run_request_operation(asyncio.to_thread(
        lectures.register_paste,
        subject_id,
        text=body.text,
        title=body.title or "",
        expected_revision=expected,
        request_id=request_id,
    ))


@router.get("/{subject_id}/lectures/{lecture_id}/text")
async def get_lecture_text(
    subject_id: str,
    lecture_id: str,
    view: str = Query(default="raw"),
    revision: str | None = Query(default=None),
    cursor: str | None = Query(default=None),
    limit: int | None = Query(default=None),
    _: None = Depends(require_auth),
):
    _subject(subject_id)
    return lectures.get_text_page(
        subject_id,
        lecture_id,
        view=view,
        revision=revision,
        cursor=cursor,
        limit=require_page(limit),
    )


@router.get("/{subject_id}/lectures/{lecture_id}/clean-preview")
async def get_lecture_clean_preview(
    subject_id: str,
    lecture_id: str,
    clean_revision: str | None = Query(default=None),
    _: None = Depends(require_auth),
):
    _subject(subject_id)
    return lectures.get_clean_preview(subject_id, lecture_id, clean_revision=clean_revision)


@router.get("/{subject_id}/lectures/{lecture_id}")
async def get_lecture(
    subject_id: str,
    lecture_id: str,
    _: None = Depends(require_auth),
):
    _subject(subject_id)
    return lectures.get_lecture_detail(subject_id, lecture_id)


@router.post("/{subject_id}/lectures/{lecture_id}/raw-revisions", status_code=201)
async def save_lecture_raw_revision(
    subject_id: str,
    lecture_id: str,
    body: RawRevisionBody = Body(...),
    _: None = Depends(require_auth),
):
    _subject(subject_id)
    return await material_mutations.run_request_operation(asyncio.to_thread(
        lectures.edit_raw,
        subject_id,
        lecture_id,
        text=body.text,
        expected_revision=require_revision(body.expected_revision),
        request_id=require_uuid4(body.request_id),
    ))


@router.post("/{subject_id}/lectures/{lecture_id}/clean-jobs", status_code=202)
async def create_lecture_clean_job(
    subject_id: str,
    lecture_id: str,
    background_tasks: BackgroundTasks,
    body: CleanJobBody = Body(...),
    _: None = Depends(require_auth),
):
    _subject(subject_id)
    result = await material_mutations.run_request_operation(asyncio.to_thread(
        lecture_cleaning.create_clean_job,
        subject_id,
        lecture_id=lecture_id,
        raw_revision=require_revision(body.raw_revision, what="raw_revision"),
        expected_revision=require_revision(body.expected_revision),
        request_id=require_uuid4(body.request_id),
        background_tasks=background_tasks,
        force=body.force,
    ))
    return JSONResponse(status_code=202, content=result)


@router.post("/{subject_id}/lectures/{lecture_id}/clean-revisions", status_code=201)
async def save_lecture_clean_revision(
    subject_id: str,
    lecture_id: str,
    body: CleanRevisionBody = Body(...),
    _: None = Depends(require_auth),
):
    _subject(subject_id)
    if len(body.selected_block_ids) > 100_000 or any(
        not isinstance(item, str) or not item or len(item) > 256 for item in body.selected_block_ids
    ):
        raise WorkbenchError(WorkbenchCode.INVALID_INPUT, detail="selected_block_ids invalid")
    return await material_mutations.run_request_operation(asyncio.to_thread(
        lectures.save_selected_clean_revision,
        subject_id,
        lecture_id,
        expected_revision=require_revision(body.expected_revision),
        base_clean_revision=require_revision(body.base_clean_revision, what="base_clean_revision"),
        selected_block_ids=body.selected_block_ids,
        edited_text=body.edited_text,
        request_id=require_uuid4(body.request_id),
    ))


@router.post("/{subject_id}/lectures/{lecture_id}/imports", status_code=202)
async def import_lecture(
    subject_id: str,
    lecture_id: str,
    background_tasks: BackgroundTasks,
    body: LectureImportBody = Body(...),
    _: None = Depends(require_auth),
):
    _subject(subject_id)
    return JSONResponse(status_code=202, content=await lecture_imports.import_lecture_async(
        subject_id,
        lecture_id=lecture_id,
        raw_revision=require_revision(body.raw_revision, what="raw_revision"),
        clean_revision=require_revision(body.clean_revision, what="clean_revision"),
        confirm_teaching_content=body.confirm_teaching_content,
        expected_revision=require_revision(body.expected_revision),
        request_id=require_uuid4(body.request_id),
        background_tasks=background_tasks,
        study_selection=(
            body.study_index.model_dump() if body.study_index is not None else None
        ),
        index_mode=body.index_mode,
        index_block_ids=body.index_block_ids,
    ))


@router.get("/{subject_id}/lectures/{lecture_id}/emphasis")
async def latest_emphasis(subject_id: str, lecture_id: str, _: None = Depends(require_auth)):
    _subject(subject_id)
    lectures.get_lecture_detail(subject_id, lecture_id)
    from deeptutor.subjects import lecture_emphasis
    jobs = [j for j in workbench_jobs.list_job_records(subject_id, kind=lecture_emphasis.KIND) if j['metadata'].get('lecture_id') == lecture_id]
    jobs.sort(key=workbench_jobs.job_sort_key, reverse=True)
    return {"result": lecture_emphasis.get_job(subject_id, jobs[0]['job_id']) if jobs else None}


@router.get("/{subject_id}/lessons/{lesson_id}/emphasis")
async def latest_lesson_emphasis(subject_id: str, lesson_id: str, _: None = Depends(require_auth)):
    _subject(subject_id)
    from deeptutor.subjects import lesson_emphasis

    def read():
        lessons.get_lesson_detail(subject_id, lesson_id)
        jobs = [j for j in workbench_jobs.list_job_records(subject_id, kind=lesson_emphasis.KIND)
                if j["metadata"].get("lesson_id") == lesson_id]
        jobs.sort(key=workbench_jobs.job_sort_key, reverse=True)
        return {"result": lesson_emphasis.get_job(subject_id, jobs[0]["job_id"]) if jobs else None}
    return await asyncio.to_thread(read)


@router.post("/{subject_id}/lessons/{lesson_id}/emphasis-jobs", status_code=202)
async def start_lesson_emphasis(subject_id: str, lesson_id: str, background_tasks: BackgroundTasks,
                               body: LessonEmphasisBody, _: None = Depends(require_auth)):
    _subject(subject_id)
    from deeptutor.subjects import lesson_emphasis
    return await _lesson_write(lesson_emphasis.create_job, subject_id, lesson_id,
                               **body.model_dump(), background_tasks=background_tasks)


@router.get("/{subject_id}/lesson-emphasis-jobs/{job_id}")
async def get_lesson_emphasis(subject_id: str, job_id: str, _: None = Depends(require_auth)):
    _subject(subject_id)
    from deeptutor.subjects import lesson_emphasis
    return await asyncio.to_thread(lesson_emphasis.get_job, subject_id, job_id)


@router.post("/{subject_id}/lesson-emphasis-jobs/{job_id}/resume", status_code=202)
async def resume_lesson_emphasis(subject_id: str, job_id: str, background_tasks: BackgroundTasks,
                                body: LessonEmphasisResumeBody, _: None = Depends(require_auth)):
    _subject(subject_id)
    from deeptutor.subjects import lesson_emphasis
    return await _lesson_write(lesson_emphasis.resume_job, subject_id, job_id,
                               **body.model_dump(), background_tasks=background_tasks)


@router.get("/{subject_id}/lessons/{lesson_id}/signals")
async def get_lesson_signals(subject_id: str, lesson_id: str, generation_id: str | None = None,
                             _: None = Depends(require_auth)):
    _subject(subject_id)
    from deeptutor.subjects import lesson_signals
    return await asyncio.to_thread(lesson_signals.get_signals, subject_id, lesson_id, generation_id=generation_id)


@router.patch("/{subject_id}/lessons/{lesson_id}/signals/{signal_id}/review")
async def review_lesson_signal(subject_id: str, lesson_id: str, signal_id: str,
                               body: LessonSignalReviewBody, _: None = Depends(require_auth)):
    _subject(subject_id)
    from deeptutor.subjects import lesson_signals
    return await _lesson_write(lesson_signals.review_signal, subject_id, lesson_id,
                               signal_id=signal_id, **body.model_dump())


@router.get("/{subject_id}/lessons/{lesson_id}/signal-publication")
async def get_lesson_publication(subject_id: str, lesson_id: str, _: None = Depends(require_auth)):
    _subject(subject_id)
    from deeptutor.subjects import lesson_signal_publication
    return await asyncio.to_thread(lesson_signal_publication.get_publication, subject_id, lesson_id)


@router.post("/{subject_id}/lessons/{lesson_id}/signal-publication/retry")
async def retry_lesson_publication(subject_id: str, lesson_id: str, body: LessonPublicationBody,
                                   _: None = Depends(require_auth)):
    _subject(subject_id)
    from deeptutor.subjects import lesson_signal_publication
    return await _lesson_write(lesson_signal_publication.retry_publication, subject_id, lesson_id,
                               **body.model_dump())


@router.post("/{subject_id}/lessons/{lesson_id}/signal-publication/accept-partial")
async def accept_partial_lesson_publication(subject_id: str, lesson_id: str,
                                            body: LessonPartialPublicationBody,
                                            _: None = Depends(require_auth)):
    _subject(subject_id)
    from deeptutor.subjects import lesson_signal_publication
    return await _lesson_write(lesson_signal_publication.publish_generation, subject_id, lesson_id,
                               accept_partial=True, **body.model_dump())


@router.post("/{subject_id}/lectures/{lecture_id}/emphasis-jobs", status_code=202)
async def start_emphasis(subject_id: str, lecture_id: str, background_tasks: BackgroundTasks,
                         body: EmphasisBody = Body(...), _: None = Depends(require_auth)):
    _subject(subject_id)
    from deeptutor.subjects import lecture_emphasis
    return lecture_emphasis.create_job(subject_id, lecture_id, request_id=body.request_id,
        expected_revision=body.expected_revision, selected_block_ids=body.selected_block_ids,
        budget=body.budget, background_tasks=background_tasks)


@router.get("/{subject_id}/emphasis-jobs/{job_id}")
async def get_emphasis(subject_id: str, job_id: str, _: None = Depends(require_auth)):
    _subject(subject_id)
    from deeptutor.subjects import lecture_emphasis
    return lecture_emphasis.get_job(subject_id, job_id)


@router.post("/{subject_id}/emphasis-jobs/{job_id}/resume", status_code=202)
async def resume_emphasis(subject_id: str, job_id: str, background_tasks: BackgroundTasks,
                          body: EmphasisResumeBody = Body(...), _: None = Depends(require_auth)):
    _subject(subject_id)
    from deeptutor.subjects import lecture_emphasis
    return lecture_emphasis.resume_job(subject_id, job_id, request_id=body.request_id,
        budget=body.budget, background_tasks=background_tasks)


# ---------------------------------------------------------------------------
# SUB-R3: learning index, source anchors, relations and wrong-book links
# ---------------------------------------------------------------------------
@router.get("/{subject_id}/study-index/status")
async def get_study_status(subject_id: str, _: None = Depends(require_auth)):
    _subject(subject_id)
    return study_index.get_status(subject_id)


@router.post("/{subject_id}/study-index/jobs", status_code=202)
async def create_study_job(
    subject_id: str,
    background_tasks: BackgroundTasks,
    body: StudyBuildBody = Body(...),
    _: None = Depends(require_auth),
):
    _subject(subject_id)
    request_id = require_uuid4(body.request_id)
    expected = require_revision(body.expected_revision, what="study_index revision")
    if body.mode not in ("build", "retry"):
        raise WorkbenchError(WorkbenchCode.INVALID_INPUT, detail="mode 非法")
    if body.mode == "retry":
        failed = body.failed_job_id
        if not failed:
            raise WorkbenchError(WorkbenchCode.INVALID_INPUT, detail="retry 需要 failed_job_id")
        return JSONResponse(status_code=202, content=await material_mutations.run_request_operation(
            asyncio.to_thread(
                study_index.retry_build_job,
                subject_id,
                failed,
                expected_revision=expected,
                request_id=request_id,
                background_tasks=background_tasks,
                authorized_budget=body.budget,
            )
        ))
    result = await material_mutations.run_request_operation(
        asyncio.to_thread(
            study_index.create_build_job,
            subject_id,
            material_ids=body.material_ids,
            expected_revision=expected,
            request_id=request_id,
            background_tasks=background_tasks,
            mode="build",
            allow_quality_review=bool(body.allow_quality_review),
            authorized_budget=body.budget,
        )
    )
    return JSONResponse(status_code=202, content=result)


@router.get("/{subject_id}/study-index/concepts")
async def list_study_concepts(
    subject_id: str,
    q: str | None = Query(default=None),
    cursor: str | None = Query(default=None),
    limit: int | None = Query(default=None),
    _: None = Depends(require_auth),
):
    _subject(subject_id)
    return study_index.list_concepts(
        subject_id, q=q, limit=require_page(limit), cursor=cursor
    )


@router.get("/{subject_id}/study-index/concepts/{concept_id}")
async def get_study_concept(
    subject_id: str, concept_id: str, _: None = Depends(require_auth)
):
    _subject(subject_id)
    return study_index.get_concept_detail(subject_id, concept_id)


@router.get("/{subject_id}/study-index/questions")
async def list_study_questions(
    subject_id: str,
    q: str | None = Query(default=None),
    material_id: str | None = Query(default=None),
    kind: str | None = Query(default=None),
    concept_id: str | None = Query(default=None),
    cursor: str | None = Query(default=None),
    limit: int | None = Query(default=None),
    _: None = Depends(require_auth),
):
    _subject(subject_id)
    if kind is not None:
        kind = require_kind(kind)
    return study_index.list_questions(
        subject_id,
        q=q,
        material_id=material_id,
        kind=kind,
        concept_id=concept_id,
        limit=require_page(limit),
        cursor=cursor,
    )


@router.get("/{subject_id}/study-index/questions/{question_id}")
async def get_study_question(
    subject_id: str, question_id: str, _: None = Depends(require_auth)
):
    _subject(subject_id)
    return study_index.get_question_detail(subject_id, question_id)


@router.get("/{subject_id}/study-index/relations")
async def list_study_relations(
    subject_id: str,
    entity_kind: str | None = Query(default=None),
    entity_id: str | None = Query(default=None),
    review_state: str | None = Query(default=None),
    cursor: str | None = Query(default=None),
    limit: int | None = Query(default=None),
    _: None = Depends(require_auth),
):
    _subject(subject_id)
    return study_index.list_relations(
        subject_id,
        entity_kind=entity_kind,
        entity_id=entity_id,
        review_state=review_state,
        limit=require_page(limit),
        cursor=cursor,
    )


@router.patch("/{subject_id}/study-index/relations/{relation_id}")
async def review_study_relation(
    subject_id: str,
    relation_id: str,
    body: RelationReviewBody = Body(...),
    _: None = Depends(require_auth),
):
    _subject(subject_id)
    return study_index.review_relation(
        subject_id,
        relation_id,
        review_state=body.review_state,
        expected_revision=require_revision(body.expected_revision),
        request_id=require_uuid4(body.request_id),
    )


@router.post("/{subject_id}/study-index/relations")
async def create_study_relation(
    subject_id: str,
    body: ManualRelationBody = Body(...),
    _: None = Depends(require_auth),
):
    _subject(subject_id)
    return study_index.create_manual_relation(
        subject_id,
        first=body.from_entity,
        second=body.to,
        predicate=body.predicate,
        source_refs=body.source_refs,
        expected_revision=require_revision(body.expected_revision),
        request_id=require_uuid4(body.request_id),
    )


@router.patch("/{subject_id}/study-index/signals/{signal_id}")
async def review_study_signal(
    subject_id: str,
    signal_id: str,
    body: RelationReviewBody = Body(...),
    _: None = Depends(require_auth),
):
    _subject(subject_id)
    return study_index.review_signal(
        subject_id,
        signal_id,
        review_state=body.review_state,
        expected_revision=require_revision(body.expected_revision),
        request_id=require_uuid4(body.request_id),
    )


@router.get("/{subject_id}/sources/{anchor_id}")
async def get_source_anchor(
    subject_id: str, anchor_id: str, _: None = Depends(require_auth)
):
    _subject(subject_id)
    if source_anchors.ANCHOR_ID_RE.fullmatch(anchor_id) is None:
        raise WorkbenchError(WorkbenchCode.MATERIAL_NOT_FOUND)
    return study_index.resolve_source(subject_id, anchor_id)


@router.get("/{subject_id}/wrong-book/{entry_id}/links")
async def get_wrong_question_link(
    subject_id: str, entry_id: str, _: None = Depends(require_auth)
):
    _subject(subject_id)
    return question_links.get_link(subject_id, entry_id)


@router.put("/{subject_id}/wrong-book/{entry_id}/links")
async def set_wrong_question_link(
    subject_id: str,
    entry_id: str,
    body: WrongLinkBody = Body(...),
    _: None = Depends(require_auth),
):
    _subject(subject_id)
    return question_links.set_link(
        subject_id,
        entry_id,
        question_id=body.question_id,
        concept_ids=body.concept_ids,
        expected_revision=require_revision(body.expected_revision, what="question links revision"),
        request_id=require_uuid4(body.request_id),
    )


@router.post("/{subject_id}/study-index/questions/{question_id}/wrong-entry", status_code=201)
async def add_study_question_to_wrong_book(
    subject_id: str,
    question_id: str,
    body: AddWrongBody = Body(...),
    _: None = Depends(require_auth),
):
    _subject(subject_id)
    result = question_links.add_question_as_wrong(
        subject_id,
        question_id,
        note=body.note,
        student_answer=body.student_answer,
        expected_revision=require_revision(body.expected_revision, what="question links revision"),
        request_id=require_uuid4(body.request_id),
    )
    return JSONResponse(status_code=201, content=result)

__all__ = ["router"]
