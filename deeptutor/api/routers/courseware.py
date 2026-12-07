"""Subject-scoped draft review, confirmation and upgrade authorizations."""

from typing import Annotated, Literal

from fastapi import APIRouter, BackgroundTasks, Depends, Form, Query, Response, UploadFile
from pydantic import BaseModel, ConfigDict, Field

from deeptutor.api.routers.auth import require_auth
from deeptutor.api.routers.subject_workbench import WorkbenchRoute
from deeptutor.subjects import courseware_drafts as drafts
from deeptutor.subjects import courseware_preview, store
from deeptutor.subjects import teaching_figure_review as figure_review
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
    action: Literal["accept", "edit", "exclude", "confirm_relation", "correct_relation", "confirm_reading", "correct_reading",
                    "adopt_claim", "correct_claim", "excerpt_claim", "revoke_claim"]
    candidate_id: str | None = Field(default=None, pattern=r"^[0-9a-f]{64}$")
    claim_id: str | None = Field(default=None, pattern=r"^[0-9a-f]{64}$")
    excerpt_id: str | None = Field(default=None, min_length=1, max_length=128)
    start: int | None = Field(default=None, ge=0)
    end: int | None = Field(default=None, gt=0)
    source_reviewed: bool | None = None
    reading_group: Literal["legends", "values"] | None = None
    reading_index: int | None = Field(default=None, ge=0, lt=128)
    relation_index: int | None = Field(default=None, ge=0, lt=128)
    text: str | None = Field(default=None, max_length=16384)


class RegionQuote(Body):
    region_id: str = Field(min_length=1, max_length=256)
    quote: str = Field(min_length=2, max_length=4096)


class SemanticDecision(Body):
    issue_id: str = Field(pattern=r"^[0-9a-f]{64}$")
    action: Literal["keep", "adopt", "reopen"]


class PageEdit(Body):
    request_id: str | None = Field(default=None, max_length=36)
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
    from deeptutor.subjects import courseware_figure_semantics
    detail["same_crop_readings"] = courseware_figure_semantics.compare_same_crop(
        subject_id, material_id, detail["figures"]
    )
    from deeptutor.subjects import courseware_figure_candidates as candidates, courseware_figure_recovery
    page_state = drafts._state(subject_id, material_id).get("pages", {}).get(str(page), {})
    reviews = dict(page_state.get("focus_reviews", {}))
    options = {f["figure_id"]: items for f in detail["figures"]
               if (items := candidates.options(subject_id, material_id, f, receipt_reviews=reviews,
                   decisions=(detail["figure_edits"].get(f["figure_id"]) or {}).get("claim_reviews")))}
    detail["figure_alternatives"] = options
    detail["recovered_alternatives"] = {
        f["figure_id"]: alternative for f in detail["figures"]
        if courseware_figure_recovery._discarded(f)
        and (alternative := next((a for a in options.get(f["figure_id"], [])
                                  if a.get("recovered_receipt") and not candidates.focused(a)), None))
    }
    detail["historical_figure_alternatives"] = candidates.history(
        subject_id, material_id, snap["source_sha256"], page,
        {item["candidate_id"] for items in options.values() for item in items},
    )
    for key, delivery in page_state.get("focus_receipts", {}).items():
        if key not in reviews:
            # The old cache recorded transport status but did not retain a failure reason or exact usage.
            reviews[key] = {"cache_key": key, "page": page, "delivery": delivery,
                            "wire_status": "unknown" if delivery == "failed" else delivery,
                            "reason": "legacy_reason_unavailable" if delivery == "failed" else "legacy_receipt",
                            "questions": [], "usage": None}
    detail["focus_reviews"] = list(reviews.values())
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


@router.post(path + "/comparison-reference")
def comparison_reference(subject_id: str, material_id: str, file: UploadFile,
                         expected_revision: str = Form(...), confirmed_order: bool = Form(...)):
    from deeptutor.subjects import courseware_block_recovery
    return courseware_block_recovery.bind(subject_id, material_id, file.file,
                                          expected=expected_revision, confirmed_order=confirmed_order)


@router.delete(path + "/comparison-reference")
def remove_comparison_reference(subject_id: str, material_id: str,
                                expected_revision: str = Query(min_length=64, max_length=64)):
    from deeptutor.subjects import courseware_block_recovery
    return courseware_block_recovery.unbind(subject_id, material_id, expected=expected_revision)


@router.patch(path + "/pages/{page}")
def edit(subject_id: str, material_id: str, page: int, body: PageEdit, compact: bool = False):
    if any(f.action in {"edit", "correct_relation", "correct_reading"} and not (f.text or "").strip() for f in body.figures):
        raise WorkbenchError(WorkbenchCode.INVALID_INPUT, detail="请填写图解文字。")
    snap = drafts.edit_page(subject_id, material_id, page, **body.model_dump(exclude_none=True))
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
    focus_key: Annotated[str | None, Query(pattern=r"^[0-9a-f]{64}$")] = None,
):
    from deeptutor.subjects.courseware_receipt_recovery import diagnostics, focus_diagnostics

    courseware_preview.current(subject_id, material_id, revision)
    if focus_key is not None:
        return focus_diagnostics(subject_id, material_id, page, focus_key)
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


class FocusScope(Body):
    digest: str = Field(pattern=r"^[0-9a-f]{64}$")
    material_subject_id: str = Field(min_length=1, max_length=200)
    material_id: str = Field(min_length=1, max_length=128)
    page: int = Field(ge=1)
    image_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    question: Literal["cell_grid", "map_labels", "series_order", "image_comparison", "feature_trace"]
    question_id: str = Field(min_length=1, max_length=64)
    participants: list[str] = Field(min_length=1, max_length=12)
    common_reference: str | None = Field(default=None, min_length=1, max_length=60)


@router.post(upgrade + "/focus-scope")
def change_focus_scope(subject_id: str, body: FocusScope):
    visible(body.material_subject_id)
    courseware_upgrade.set_focus_scope(**body.model_dump(exclude_unset=True))
    return courseware_upgrade.status()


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


@router.get(upgrade + "/planned-image")
def planned_image(subject_id: str, digest: str = Query(min_length=64, max_length=64),
                  material_id: str = Query(max_length=128), image_sha256: str = Query(min_length=64, max_length=64),
                  page: int = Query(ge=1)):
    from deeptutor.subjects import courseware_focus

    plan = courseware_upgrade.status()["plan"]
    if plan.get("digest") != digest:
        raise WorkbenchError(WorkbenchCode.REVISION_CONFLICT)
    for item in plan["materials"]:
        if (item["subject_id"], item["material_id"]) != (subject_id, material_id):
            continue
        rec = drafts._record(subject_id, material_id)
        if (rec["sha256"], rec["revision"]) != (item["source_sha256"], item["source_revision"]):
            raise WorkbenchError(WorkbenchCode.DOC_SOURCE_CHANGED)
        for target in item.get("focus_targets", []):
            if (target["page"], target["image_sha256"]) == (page, image_sha256):
                return Response(courseware_focus._target_frame(subject_id, rec, target), media_type="image/png",
                                headers={"Cache-Control": "private, no-store"})
    raise WorkbenchError(WorkbenchCode.INVALID_INPUT)

# Teaching figures are material scoped and share the workbench visibility/authentication dependencies.

figure_path = "/{subject_id}/materials/{material_id}/teaching-figures"


class FigureSupplement(Body):
    request_id: str = Field(min_length=36, max_length=36)
    model_stamp: str = Field(pattern=r"^[0-9a-f]{64}$")
    calls: Literal[4, 8, 16]


class FigureRun(Body):
    expected_revision: str = Field(pattern=r"^[0-9a-f]{64}$")
    recognize: bool = False
    supplement: FigureSupplement | None = None
    figure_id: str | None = Field(default=None,min_length=1,max_length=256)
    question: str | None = Field(default=None,min_length=1,max_length=1600)


class TeachingClaimAction(Body):
    figure_id: str = Field(min_length=1, max_length=256)
    claim_id: str = Field(min_length=1, max_length=256)
    action: Literal["accept", "edit", "revoke"]
    source_reviewed: bool = False
    text: str | None = Field(default=None, max_length=16000)


class TeachingClaimBatch(Body):
    expected_revision: str = Field(pattern=r"^[0-9a-f]{64}$")
    request_id: str = Field(min_length=1, max_length=80)
    actions: list[TeachingClaimAction] = Field(min_length=1, max_length=256)


@router.get(figure_path)
def teaching_figures(subject_id: str, material_id: str):
    return figure_review.details(subject_id, material_id)


@router.post(figure_path + "/start", status_code=202)
def start_teaching_figures(subject_id: str, material_id: str, body: FigureRun, background: BackgroundTasks):
    record = figure_review.begin_explicit(subject_id, material_id, expected_revision=body.expected_revision,
                                          recognize=body.recognize, figure_id=body.figure_id, question=body.question, supplement=body.supplement.model_dump() if body.supplement else None)
    if record is not None:
        background.add_task(figure_review.execute, subject_id, record)
    return teaching_figures(subject_id, material_id)


@router.post(figure_path + "/pause")
def pause_teaching_figures(subject_id: str, material_id: str):
    return figure_review.cancel(subject_id, material_id)


@router.get(figure_path + "/{figure_id}/image")
def teaching_figure_image(subject_id: str, material_id: str, figure_id: str, view: Literal["detail", "context"] = "detail"):
    data = figure_review.original(subject_id, material_id, figure_id, view)
    return Response(content=data, media_type="image/png", headers={"Cache-Control": "private, no-store"})


@router.post(figure_path + "/decisions")
def save_teaching_claims(subject_id: str, material_id: str, body: TeachingClaimBatch):
    return figure_review.decide(subject_id, material_id, expected_revision=body.expected_revision,
                                request_id=body.request_id, actions=[row.model_dump() for row in body.actions])
