"""A user-supplied layout reference stays private to the original presentation."""

import hashlib
import os
import tempfile
from pathlib import Path

import pymupdf
from deeptutor.services.parsing.pptx_page_preview import MAX_SLIDES
from deeptutor.subjects import (
    courseware_drafts as drafts,
    document_pair_sources,
    json_store,
    store,
    uploads,
)
from deeptutor.subjects.workbench_errors import WorkbenchCode, WorkbenchError


def _asset(sid, mid, sha):
    root = drafts._root(sid, mid)
    if len(sha) != 64 or any(c not in "0123456789abcdef" for c in sha):
        raise WorkbenchError(WorkbenchCode.INVALID_INPUT)
    return json_store.confined(root, root / ("reference-" + sha + ".pdf"))


def bound(sid, rec):
    state = drafts._state(sid, rec["material_id"])
    ref = state.get("layout_reference")
    if not ref or not drafts._match(rec, state):
        return None
    asset = _asset(sid, rec["material_id"], ref["pdf_sha256"])
    with asset.open("rb") as stream:
        if hashlib.file_digest(stream, "sha256").hexdigest() != ref["pdf_sha256"]:
            raise WorkbenchError(
                WorkbenchCode.DOC_SOURCE_CHANGED, detail="版式参考文件发生变化，请重新提供原件。"
            )
    return asset, ref


def attach(sid, mid, stream, expected, confirmed_order):
    from deeptutor.subjects import courseware_upgrade

    if not confirmed_order:
        raise WorkbenchError(
            WorkbenchCode.INVALID_INPUT, detail="请先确认导出 PDF 与原幻灯片的顺序一致。"
        )
    rec = drafts._record(sid, mid)
    suffix = Path(rec["filename"]).suffix.lower()
    if suffix not in {".ppt", ".pptx"}:
        raise WorkbenchError(WorkbenchCode.DOC_UNSUPPORTED)
    root = drafts._root(sid, mid)
    json_store.make_directory(root)
    with tempfile.TemporaryDirectory(dir=root) as stage:
        path = Path(stage) / "provided.pdf"
        digest = hashlib.sha256()
        with path.open("wb") as out:
            while chunk := stream.read(1024 * 1024):
                if out.tell() + len(chunk) > uploads.max_file_size():
                    raise WorkbenchError(
                        WorkbenchCode.INVALID_INPUT, detail="版式参考文件超过上传大小上限。"
                    )
                out.write(chunk)
                digest.update(chunk)
        try:
            with pymupdf.open(path) as doc:
                if not doc.is_pdf or doc.needs_pass or not 0 < doc.page_count <= MAX_SLIDES:
                    raise ValueError()
                count = doc.page_count
        except (ValueError, RuntimeError) as exc:
            raise WorkbenchError(
                WorkbenchCode.INVALID_INPUT, detail="请选择可读取的未加密 PDF，并检查页数。"
            ) from exc
        slide_ids = [None] * count
        if suffix == ".pptx":
            original = drafts.material_reader.resolve_material_file(sid, rec)
            slides = document_pair_sources.pptx_slide_structure(original)
            if len(slides) != count or any(not r.get("slide_id") for r in slides):
                raise WorkbenchError(
                    WorkbenchCode.INVALID_INPUT,
                    detail="参考 PDF 页数与原幻灯片不一致，请检查隐藏页及导出范围。",
                )
            slide_ids = [r["slide_id"] for r in slides]
        sha = digest.hexdigest()
        with json_store.json_transaction(store.subject_dir(sid)):
            state = drafts._state(sid, mid)
            if (
                not drafts._match(drafts._record(sid, mid), state)
                or drafts.view(sid, mid)["revision"] != expected
            ):
                raise WorkbenchError(WorkbenchCode.REVISION_CONFLICT)
            if courseware_upgrade._busy(sid, mid) or courseware_upgrade.in_flight(sid, mid):
                raise WorkbenchError(
                    WorkbenchCode.JOB_BUSY, detail="请等待识别结束，或先暂停本轮识别。"
                )
            if state["total_pages"] and state["total_pages"] != count:
                raise WorkbenchError(
                    WorkbenchCode.INVALID_INPUT, detail="参考 PDF 页数与已有课件记录不一致。"
                )
            if (state.get("layout_reference") or {}).get("pdf_sha256") == sha:
                return {"pages": count}
            os.replace(path, _asset(sid, mid, sha))
            state["layout_reference"] = {
                "source_sha256": rec["sha256"],
                "pdf_sha256": sha,
                "page_count": count,
                "slide_ids": slide_ids,
                "identity_basis": "user_confirmed_export_order",
            }
            state.pop("preparation_error", None)
            state["total_pages"] = count
            for k, row in state["pages"].items():
                row.update(
                    status="pending",
                    reason="layout_reference_changed",
                    slide_id=slide_ids[int(k) - 1],
                    evidence={"pdf_sha256": sha, "active_figure_ids": []},
                )
                row.pop("latest", None)
            drafts._save(sid, mid, state)
        return {"pages": count}
