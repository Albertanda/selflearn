"""Subject-scoped draft review, confirmation and upgrade authorizations."""

from typing import Literal
from fastapi import APIRouter, Depends, Response, Form, UploadFile, Query
from pydantic import BaseModel, ConfigDict, Field

from deeptutor.api.routers.auth import require_auth
from deeptutor.api.routers.subject_workbench import WorkbenchRoute
from deeptutor.subjects import courseware_drafts as drafts
from deeptutor.subjects import store, courseware_preview
from deeptutor.subjects.workbench_errors import WorkbenchCode, WorkbenchError


def visible(subject_id: str):
    if not store.is_valid_subject_id(subject_id) or not store.get_subject(subject_id):
        raise store.SubjectNotFoundError(subject_id)


router = APIRouter(
    route_class=WorkbenchRoute, dependencies=[Depends(require_auth), Depends(visible)]
)
path = "/{subject_id}/materials/{material_id}/courseware-draft"


class Body(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")


class FigureDecision(Body):
    figure_id: str
    revision: str
    action: Literal["accept", "edit", "exclude", "confirm_relation", "correct_relation"]
    relation_index: int | None = Field(default=None, ge=0, lt=128)
    text: str | None = Field(default=None, max_length=16384)


class RegionQuote(Body):
    region_id: str = Field(min_length=1, max_length=256)
    quote: str = Field(min_length=2, max_length=4096)


class SemanticDecision(Body):
    issue_id: str = Field(pattern=r"^[0-9a-f]{64}$")
    action: Literal["keep", "adopt", "reopen"]


class PageEdit(Body):
    expected_revision: str = Field(min_length=64, max_length=64)
    candidate_id: str | None = None
    text: str | None = Field(default=None, max_length=128000)
    resolve_symbol: bool = False
    semantic_decision: SemanticDecision | None = None
    region_quote: RegionQuote | None = None
    uncertain: bool | None = None
    figures: list[FigureDecision] = Field(default_factory=list, max_length=256)


class Confirm(Body):
    expected_revision: str = Field(min_length=64, max_length=64)
    request_id: str
    accept_partial: bool = False


@router.get(path)
def get_draft(subject_id: str, material_id: str):
    return drafts.view(subject_id, material_id)


@router.get(path + "/summary")
def draft_summary(
    subject_id: str,
    material_id: str,
    include_window: bool = False,
    offset: int = Query(0, ge=0),
    pending_only: bool = False,
):
    return courseware_preview.summary(
        drafts.view(subject_id, material_id),
        include_window=include_window,
        offset=offset,
        pending_only=pending_only,
    )


@router.get(path + "/window")
def draft_window(
    subject_id: str,
    material_id: str,
    revision: str = Query(min_length=64, max_length=64),
    offset: int = Query(0, ge=0),
    pending_only: bool = False,
):
    return courseware_preview.page_window(
        courseware_preview.current(subject_id, material_id, revision), offset, pending_only
    )


@router.get(path + "/pages/{page}/details")
def draft_details(
    subject_id: str,
    material_id: str,
    page: int,
    revision: str = Query(min_length=64, max_length=64),
):
    snap = courseware_preview.current(subject_id, material_id, revision)
    detail = courseware_preview.details(snap, page)
    from deeptutor.subjects import courseware_figure_recovery
    detail["recovered_alternatives"] = {
        fig["figure_id"]: other for fig in detail["figures"]
        if courseware_figure_recovery._discarded(fig)
        and (other := courseware_figure_recovery.alternate(subject_id, material_id, fig))
    }
    slide = snap["pages"][page - 1].get("slide_id")
    if slide:
        from deeptutor.subjects import courseware_figure_semantics as semantics, courseware_preparation
        rec = drafts._record(subject_id, material_id)
        try:
            original = courseware_preparation._checked_source(subject_id, rec)
        except (OSError, ValueError, WorkbenchError):
            # A missing or changed original must not hide the saved text and decisions.
            detail["animations"] = []
        else:
            detail["animations"] = semantics.animations(original, slide)
    return detail


@router.get(path + "/pages/{page}/animations/{image_id}")
def animated_original(subject_id: str, material_id: str, page: int, image_id: str,
                      revision: str = Query(min_length=64, max_length=64)):
    from deeptutor.subjects import courseware_figure_semantics as semantics, courseware_preparation
    snap = courseware_preview.current(subject_id, material_id, revision)
    if not 1 <= page <= len(snap["pages"]):
        raise WorkbenchError(WorkbenchCode.INVALID_INPUT)
    rec = drafts._record(subject_id, material_id)
    payload = semantics.animations(courseware_preparation._checked_source(subject_id, rec),
        snap["pages"][page - 1].get("slide_id"), chosen=image_id)
    if not isinstance(payload, bytes):
        raise WorkbenchError(WorkbenchCode.SOURCE_UNAVAILABLE)
    return Response(payload, media_type="image/gif",
                    headers={"Cache-Control": "private, no-store", "X-Content-Type-Options": "nosniff"})


@router.get(path + "/previous-manual")
def previous_manual(
    subject_id: str, material_id: str, revision: str = Query(min_length=64, max_length=64)
):
    snap = courseware_preview.current(subject_id, material_id, revision)
    return {"text": snap.get("unlocated_manual") or "", "revision": revision}


@router.post(path + "/layout-reference")
def layout_reference(
    subject_id: str,
    material_id: str,
    file: UploadFile,
    expected_revision: str = Form(...),
    confirmed_order: bool = Form(...),
):
    from deeptutor.subjects import courseware_reference

    return courseware_reference.attach(
        subject_id, material_id, file.file, expected_revision, confirmed_order
    )


@router.patch(path + "/pages/{page}")
def edit(subject_id: str, material_id: str, page: int, body: PageEdit, compact: bool = False):
    if any(f.action in {"edit", "correct_relation"} and not (f.text or "").strip() for f in body.figures):
        raise WorkbenchError(WorkbenchCode.INVALID_INPUT, detail="请填写图解文字。")
    snap = drafts.edit_page(subject_id, material_id, page, **body.model_dump())
    return courseware_preview.summary(snap) if compact else snap


@router.post(path + "/confirm")
def confirm(subject_id: str, material_id: str, body: Confirm):
    return drafts.publish(subject_id, material_id, **body.model_dump())


@router.get(path + "/pages/{page}/receipt")
def raw_receipt(
    subject_id: str,
    material_id: str,
    page: int,
    revision: str = Query(min_length=64, max_length=64),
):
    from deeptutor.subjects.courseware_receipt_recovery import diagnostics

    courseware_preview.current(subject_id, material_id, revision)
    return diagnostics(subject_id, material_id, page)


@router.get(path + "/pages/{page}/image")
def pixels(
    subject_id: str,
    material_id: str,
    page: int,
    revision: str | None = Query(default=None, min_length=64, max_length=64),
):
    from deeptutor.subjects import courseware_preparation

    if revision is not None:
        courseware_preview.current(subject_id, material_id, revision)
    rec = drafts._record(subject_id, material_id)
    state = drafts._state(subject_id, material_id)
    if not drafts._match(rec, state) or not 1 <= page <= state["total_pages"]:
        raise WorkbenchError(WorkbenchCode.INVALID_INPUT)
    return Response(
        courseware_preparation.page_image(subject_id, rec, page),
        media_type="image/png",
        headers={"Cache-Control": "private, no-store"},
    )


from deeptutor.subjects import courseware_upgrade

upgrade = "/{subject_id}/courseware-upgrade"


class UpgradeOrder(Body):
    action: Literal["approve", "pause", "cancel", "resume"]
    digest: str = Field(min_length=64, max_length=64)
    max_calls: int | None = Field(default=None, gt=0)
    max_input_tokens: int | None = Field(default=None, gt=0)
    max_output_tokens: int | None = Field(default=None, gt=0)


@router.get(upgrade)
def upgrade_status(subject_id: str):
    return courseware_upgrade.status()


@router.post(upgrade + "/scan", status_code=202)
async def upgrade_scan(subject_id: str):
    courseware_upgrade.schedule(courseware_upgrade.scan())
    return {"scheduled": True}


@router.post(upgrade)
async def upgrade_order(subject_id: str, body: UpgradeOrder):
    courseware_upgrade.control(**body.model_dump())
    if body.action in {"resume", "approve"}:
        courseware_upgrade.schedule(courseware_upgrade.resume_when_available())
    return courseware_upgrade.status()
