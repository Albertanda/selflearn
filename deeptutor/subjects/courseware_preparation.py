"""Prepare page-bound review candidates. Only the confirmation service publishes text."""

from __future__ import annotations

import asyncio
from collections import Counter
import hashlib
import json
import logging
import zipfile
from pathlib import Path
import subprocess
import tempfile

import pymupdf
from deeptutor.services.parsing import pptx_page_preview
from deeptutor.subjects import (
    courseware_receipts,
    document_auto_repair,
    document_visual,
    json_store,
    material_reader,
    store,
)
from deeptutor.subjects.learning import budget_ledger
from deeptutor.subjects.workbench_errors import WorkbenchError


def managed(filename, kind):
    ext = Path(filename).suffix.lower()
    return ext in {".ppt", ".pptx"} or (ext == ".pdf" and kind == "ppt")


def _digest(value):
    return hashlib.sha256(
        json.dumps(value, ensure_ascii=False, sort_keys=True).encode()
    ).hexdigest()


def _checked_source(sid, record):
    current = material_reader.get_material(sid, record["material_id"])[1]
    if current.get("deleted") or (current["revision"], current["sha256"]) != (
        record["revision"],
        record["sha256"],
    ):
        raise ValueError("source_changed")
    path = material_reader.resolve_material_file(sid, current)
    if pptx_page_preview._sha256(path) != record["sha256"]:
        raise ValueError("source_changed")
    return path


def _converter_identity():
    # A different converter or font installation can change visible line breaks and equations.
    files = [Path("/usr/lib/libreoffice/program/soffice.bin")]
    try:
        fonts = subprocess.run(
            ["fc-list", "--format", "%{file}\\n"],
            capture_output=True,
            check=True,
            timeout=8,
            text=True,
        )
        files.extend(Path(p) for p in sorted(set(fonts.stdout.splitlines())) if p)
    except (OSError, subprocess.SubprocessError):
        files.extend(Path("/usr/share/fonts").rglob("*"))
    stamps = [(str(p), p.stat().st_size, p.stat().st_mtime_ns) for p in files if p.is_file()]
    return _digest(["clean-vector-pdf-v1", pymupdf.VersionBind, stamps])


def reference_pdf(sid, record):
    source = _checked_source(sid, record)
    if source.suffix.lower() in {".ppt", ".pptx"}:
        from deeptutor.subjects import courseware_reference

        override = courseware_reference.bound(sid, record)
        if override:
            return override
    sha = record["sha256"]
    if source.suffix.lower() == ".pdf":
        with pymupdf.open(source) as doc:
            if doc.needs_pass or not doc.page_count:
                raise ValueError("unreadable_pdf")
            return source, {
                "source_sha256": sha,
                "pdf_sha256": sha,
                "page_count": doc.page_count,
                "slide_ids": [None] * doc.page_count,
                "identity_basis": "original_pdf",
            }
    identity = _converter_identity()
    root = store.subject_dir(sid)
    directory = json_store.confined(root, root / "courseware_sources" / sha / identity)
    json_store.make_directory(directory)
    path = directory / "reference.pdf"
    with json_store.json_transaction(directory):
        meta_path = directory / "manifest.json"
        if meta_path.is_file() and path.is_file():
            info = json.loads(meta_path.read_text())
            if info.get("source_sha256") == sha and info.get(
                "pdf_sha256"
            ) == pptx_page_preview._sha256(path):
                if (info.get("font_audit") or {}).get(
                    "version"
                ) != 2 and source.suffix.lower() == ".pptx":
                    info["font_audit"] = pptx_page_preview.font_audit(source, info["slide_ids"])
                    json_store.atomic_write_object(meta_path, info)
                return path, info
        with tempfile.TemporaryDirectory(dir=directory) as temp:
            stage = Path(temp) / "clean.pdf"
            info = pptx_page_preview.export_reference_pdf(source, sha, stage)
            info["converter_identity"] = identity
            stage.replace(path)
            json_store.atomic_write_object(meta_path, info)
        return path, info


def page_image(sid, record, page):
    path, info = reference_pdf(sid, record)
    if type(page) is not int or not 1 <= page <= info["page_count"]:
        raise ValueError("page_out_of_range")
    return document_visual._pdf_page_png(path, page=page, bbox=None)[0]


def _problem_pages(sid, rec):
    projection = material_reader.source_blocks(sid, rec["material_id"])
    issues = set()
    for unit in (
        projection.get("quality_pages") or (projection.get("coverage") or {}).get("units") or []
    ):
        page = unit.get("page") or unit.get("slide")
        if page and (
            unit.get("issues")
            or (unit.get("status") or unit.get("state")) not in {"complete", "recognized", "ok"}
        ):
            issues.add(page)
    return issues


def _blank(page):
    # Inspect visible pixels, including annotations; vector/path counts alone mislabel scans.
    pix = page.get_pixmap(matrix=pymupdf.Matrix(0.5, 0.5), colorspace=pymupdf.csGRAY, alpha=False)
    return not page.get_text().strip() and bool(pix.samples) and min(pix.samples) == 255


RESERVED_INPUT = 4096
MAX_SINGLE_OUTPUT = 4096
_ACTIVE_MODEL = object()


def _reading_path(key):
    from deeptutor.multi_user.context import get_current_user

    user = get_current_user()
    workspace = store.current_subject_paths().get_workspace_dir()
    json_store.ensure_trusted_root(workspace)
    tenant = _digest([user.id, user.scope.cache_key, str(workspace.resolve())])
    return json_store.confined(
        workspace, workspace / "courseware_readings" / tenant / (key + ".json")
    )


def _cached_reading(filename, key):
    corrupt = ("unknown_delivery", "", "cache_corrupt")
    try:
        data = filename.read_text(encoding="utf-8")
        payload = json.loads(data)
    except FileNotFoundError:
        return None
    except (OSError, UnicodeError, ValueError, RecursionError):
        return corrupt
    if not isinstance(payload, dict) or payload.get("cache_key") != key:
        return corrupt
    if payload.get("delivery") == "unknown":
        return "unknown_delivery", "", "unknown_delivery"
    if (
        payload.get("delivery") == "received"
        and isinstance(payload.get("attempt"), str)
        and "text" not in payload
        and "text_digest" not in payload
    ):
        return None
    text = payload.get("text")
    if isinstance(text, str) and text.strip() and "delivery" not in payload:
        try:
            if payload.get("text_digest") == _digest(text):
                return "cached", text, None
        except UnicodeEncodeError:
            pass
    return corrupt


async def _call(sid, rec, ledger, job_id, ref, pixels, page, bbox, prompt, cancel, *, allow_send):
    image_sha = hashlib.sha256(pixels).hexdigest()
    fingerprint = ref["fingerprint"]
    key = _digest([rec["sha256"], fingerprint, image_sha, page, bbox, prompt, "no-reasoning-v2"])
    filename = _reading_path(key)
    cached = _cached_reading(filename, key)
    if cached:
        return *cached, image_sha
    if not allow_send or ledger is None:
        return "pending", "", "automatic_recognition_disabled", image_sha
    if cancel():
        return "pending", "", "cancelled", image_sha
    if document_auto_repair._model_ref() != ref:
        return "pending", "", "model_changed", image_sha
    base_attempt = "att_" + _digest([job_id, rec["material_id"], rec["revision"], key])[:32]
    summary = ledger.summary()
    prior = {row["attempt_id"]: row for row in summary["attempts"]}
    attempt = base_attempt
    retry = 0
    while attempt in prior and prior[attempt]["released"] and not prior[attempt]["sent_at"]:
        retry += 1
        attempt = f"{base_attempt}-{retry}"
    if attempt in prior:
        status = "failed" if prior[attempt]["status"] == "failed" else "unknown_delivery"
        return status, "", "previous_attempt", image_sha
    budget = summary["budget"]
    accounted = sum(
        max(row["reserved_input_tokens"], row.get("actual_input_tokens") or 0)
        for row in prior.values()
        if not row["released"]
    )
    if (
        budget.get("max_input_tokens") is not None
        and accounted + RESERVED_INPUT > budget["max_input_tokens"]
    ):
        return "budget_paused", "", "input_tokens_exhausted", image_sha
    runtime = document_visual.resolve_model_ref(ref)["runtime"]
    cap = min(MAX_SINGLE_OUTPUT, budget["max_single_output"])
    try:
        ledger.reserve(
            input_tokens=RESERVED_INPUT,
            output_tokens=cap,
            model_id=ref["model_id"],
            provider_profile_id=ref["profile_id"],
            attempt_id=attempt,
        )
    except budget_ledger.BudgetError as exc:
        if exc.code == "duplicate_attempt":
            return "unknown_delivery", "", "previous_attempt", image_sha
        return "budget_paused", "", exc.code, image_sha
    sent = False

    def mark_sent():
        nonlocal sent
        if cancel():
            raise asyncio.CancelledError
        if document_auto_repair._model_ref() != ref:
            raise ValueError("model_changed")
        _checked_source(sid, rec)
        json_store.make_directory(filename.parent)
        with json_store.json_transaction(filename.parent):
            if _cached_reading(filename, key):
                raise ValueError("already_dispatched")
            json_store.atomic_write_object(
                filename, {"cache_key": key, "delivery": "unknown", "attempt": attempt}
            )
            ledger.mark_sent(attempt)
            sent = True

    try:
        result = await document_visual._call_vision(
            runtime=runtime,
            image_bytes=pixels,
            page=page,
            bbox=bbox,
            max_tokens=cap,
            prompt_override=f"Transcribe the visible page {page}."
            if bbox is None
            else f"Describe the visible figure from page {page}.",
            system_prompt_override=prompt,
            on_wire_send=mark_sent,
            preserve_raw=True,
        )
        text = result.get("text") or ""
        ok = bool(text.strip()) and not result.get("truncated")
        ledger.settle(
            attempt,
            status="succeeded" if ok else "failed",
            usage=result,
            diagnostic_code=None if ok else "transcription_incomplete",
        )
    except BaseException as exc:
        if sent:
            ledger.mark_unknown(attempt)
        else:
            ledger.release(attempt)
        if isinstance(exc, (KeyboardInterrupt, SystemExit, asyncio.CancelledError)):
            raise
        if not sent and str(exc) == "already_dispatched":
            cached = _cached_reading(filename, key)
            if cached:
                return *cached, image_sha
        if not sent and str(exc) in {"source_changed", "model_changed"}:
            return "pending", "", str(exc), image_sha
        return ("unknown_delivery" if sent else "failed"), "", "provider_unavailable", image_sha
    if not ok:
        json_store.atomic_write_object(
            filename, {"cache_key": key, "delivery": "received", "attempt": attempt}
        )
        return "failed", "", "truncated" if result.get("truncated") else "empty_response", image_sha
    json_store.make_directory(filename.parent)
    json_store.atomic_write_object(
        filename, {"cache_key": key, "text": text, "text_digest": _digest(text)}
    )
    return "success", text, None, image_sha


# This is a separate cache/attempt identity, even if an old ordinary or
# combined prompt returned a figure description without the page transcript.
TRANSCRIPT_ONLY_PROMPT = (
    document_visual.VISUAL_SYSTEM_PROMPT
    + "\nThis is a page-text supplement. Return only the visible page transcription. "
    + "Figure descriptions are already stored. Do not return a JSON envelope or an exhibit."
)


def needs_transcript_only(row):
    evidence = row.get("evidence") or {}
    if evidence.get("transcript_only_state") == "required":
        return True
    latest = (row.get("versions") or {}).get(row.get("latest"))
    if latest:
        ev = latest.get("evidence") or {}
        if latest.get("method") != "page_ocr" or ev.get("receipt_kind"):
            return False
        return courseware_receipts.decode_page(
            latest.get("text", ""), structured=bool(ev.get("active_figure_ids"))
        ).kind == "figure_only"
    return (evidence.get("receipt_kind") == "figure_only" or
            (row.get("receipt_recovery") or {}).get("classification") == "figure_only")


def _legacy_combined_prompt(frozen):
    from deeptutor.subjects import courseware_figures

    return (
        document_visual.VISUAL_SYSTEM_PROMPT.partition("Output only the transcript")[0]
        + "\nFor this page return JSON with schema 'courseware-page-figures-v1', transcript (only original page text), and figures (an array). "
        + "Each figure entry echoes the exact bbox and image_sha256 from the list below and contains an exhibit object. "
        + "Do not guess. If the diagram cannot be resolved at this scale leave it out. Exhibit bbox coordinates use crop-local coordinates. "
        + "For each exhibit follow these rules: "
        + courseware_figures.LEGACY_FIGURE_PROMPT
        + "\nFrozen regions: "
        + json.dumps(frozen, separators=(",", ":"))
    )


def _combined_prompt(frozen, *, previous=False):
    from deeptutor.subjects import courseware_figures

    prompt = courseware_figures.LEGACY_FIGURE_PROMPT if previous else courseware_figures.FIGURE_PROMPT
    exhibit_rules = prompt.partition("Return ONE JSON object with ")[2]
    return (
        document_visual.VISUAL_SYSTEM_PROMPT.partition("Output only the transcript")[0]
        + "\nReturn exactly ONE JSON object, without fences or additional narrative: "
        + '{"schema":"courseware-page-figures-v1","transcript":"verbatim page text","figures":[]}. '
        + "The transcript field always contains the complete visible page, including equations and conditions. "
        + "Never substitute a figure description for the page text. Each optional entry in figures has "
        + "bbox and image_sha256 copied verbatim from a frozen region, and exhibit containing "
        + exhibit_rules
        + " Exhibit coordinates are relative to that crop. Omit uncertain exhibits. "
        + "\nFrozen regions: "
        + json.dumps(frozen, separators=(",", ":"))
    )


def _page_key(sha, fingerprint, pixels_sha, page, prompt):
    return _digest([sha, fingerprint, pixels_sha, page, None, prompt, "no-reasoning-v2"])


def _page_prompt(sha, fingerprint, pixels_sha, page, frozen):
    if not frozen:
        return document_visual.VISUAL_SYSTEM_PROMPT
    current = _combined_prompt(frozen)
    # A bound legacy receipt (including unknown delivery) prevents a second request.
    for prompt in (current, _combined_prompt(frozen, previous=True), _legacy_combined_prompt(frozen)):
        key = _page_key(sha, fingerprint, pixels_sha, page, prompt)
        if _cached_reading(_reading_path(key), key) is not None:
            return prompt
    return current


def _split_page_reply(raw, frozen):
    decoded = courseware_receipts.decode_page(raw, structured=bool(frozen))
    return decoded.transcript, courseware_receipts.bound_exhibits(decoded, frozen)


async def run_material(
    sid,
    record,
    *,
    ledger,
    job_id,
    strategy="all_pages",
    enabled=True,
    cancel=lambda: False,
    legacy=False,
    authorized_model_ref=_ACTIVE_MODEL,
    authorized_targets=None,
    transcript_only_pages=(),
):
    from deeptutor.subjects import courseware_drafts, courseware_figures

    if Path(record["filename"]).suffix.lower() == ".pptx":
        from deeptutor.services.parsing import pptx_formula_objects

        # The source inventory depends only on the validated original OOXML.
        # It must remain usable when a missing canvas blocks whole-slide rendering.
        if pptx_formula_objects.objects_for_material(sid, record) is None:
            await asyncio.to_thread(_checked_source, sid, record)
            try:
                await asyncio.to_thread(pptx_formula_objects.write_material_objects, sid, record)
            except (OSError, ValueError, KeyError, zipfile.BadZipFile):
                logging.getLogger(__name__).warning(
                    "PPTX formula inventory unavailable", exc_info=True
                )
    try:
        path, info = await asyncio.to_thread(reference_pdf, sid, record)
    except pptx_page_preview.PptxPreviewError as exc:
        courseware_drafts.record_problem(sid, record, exc, legacy=legacy)
        raise
    total = info["page_count"]
    courseware_drafts.begin(sid, record, total_pages=total, strategy=strategy, legacy=legacy)
    ref = (
        document_auto_repair._model_ref()
        if authorized_model_ref is _ACTIVE_MODEL
        else authorized_model_ref
    )
    counts = Counter()
    problem = _problem_pages(sid, record) if strategy == "problem_pages" else set()
    mid = record["material_id"]
    stop = None
    prior_pages = courseware_drafts._state(sid, mid).get("pages", {})
    scoped_pages = {n for n, _ in authorized_targets} if authorized_targets is not None else None

    async def supplement(n, slide, previous):
        # Preserve all figure revisions and their active membership. The source
        # image, slide and derived PDF must match the frozen evidence.
        prior = previous.get("evidence") or {}
        if (
            prior.get("pdf_sha256") != info["pdf_sha256"]
            or prior.get("physical_page") != n
            or previous.get("slide_id") != slide
            or not ref
        ):
            return "supplement_source_unavailable", None
        pixels, *_ = await asyncio.to_thread(document_visual._pdf_page_png, path, page=n, bbox=None)
        image_sha = hashlib.sha256(pixels).hexdigest()
        if image_sha != prior.get("image_sha256"):
            return "supplement_source_unavailable", None
        status, raw, why, _ = await _call(
            sid,
            record,
            ledger,
            job_id,
            ref,
            pixels,
            n,
            None,
            TRANSCRIPT_ONLY_PROMPT,
            cancel,
            allow_send=True,
        )
        text = ""
        ev = {
            **prior,
            "transcript_only_state": "required",
            "page_receipt_key": _page_key(
                record["sha256"], ref["fingerprint"], image_sha, n, TRANSCRIPT_ONLY_PROMPT
            ),
            "receipt_regions": [],
            "receipt_structured": False,
            "model_fingerprint": ref["fingerprint"],
        }
        if status in {"success", "cached"}:
            decoded = courseware_receipts.decode_page(raw, structured=True)
            text = decoded.transcript
            ev["receipt_kind"] = decoded.kind
            if text:
                ev["transcript_only_state"] = "complete"
                ev["issues"] = [
                    i
                    for i in ev.get("issues", [])
                    if i
                    not in (
                        "missing_text",
                        "missing_page_transcript",
                        "invalid_page_receipt",
                        previous.get("reason"),
                    )
                ]
                if decoded.issue:
                    ev["issues"].append(decoded.issue)
            else:
                status, why = "failed", decoded.issue or "missing_page_transcript"
        courseware_drafts.record_page(
            sid,
            mid,
            source_revision=record["revision"],
            source_sha256=record["sha256"],
            physical_page=n,
            slide_id=slide,
            text=text,
            status=status,
            reason=why,
            evidence=ev,
        )
        return status, why

    with pymupdf.open(path) as doc:

        def permitted(n, box):
            return enabled and (
                authorized_targets is None or (n, tuple(box) if box else None) in authorized_targets
            )

        async def process_page(idx):
            nonlocal stop
            n = idx + 1
            slide = info["slide_ids"][idx]
            previous = prior_pages.get(str(n), {})
            if scoped_pages is not None and n not in scoped_pages:
                counts["retained"] += 1
                return
            missing_transcript = needs_transcript_only(previous)
            if missing_transcript or n in transcript_only_pages:
                if (
                    not missing_transcript
                    or n not in transcript_only_pages
                    or scoped_pages is None
                    or not permitted(n, None)
                    or ledger is None
                    or stop
                    or cancel()
                    or previous.get("status") == "unknown_delivery"
                ):
                    counts["transcript_pending" if missing_transcript else "retained"] += 1
                    return
                try:
                    status, why = await supplement(n, slide, previous)
                except (ValueError, OSError, RuntimeError, WorkbenchError):
                    # Keep the old page and its figures intact on local rendering failure.
                    counts["supplement_source_unavailable"] += 1
                    return
                counts[status] += 1
                if status == "budget_paused" or why == "model_changed":
                    stop = (status, why)
                return
            if (
                (previous.get("evidence") or {}).get("transcript_only_state") == "complete"
                and (previous["evidence"].get("pdf_sha256"), previous.get("slide_id"))
                == (info["pdf_sha256"], slide)
                and previous["evidence"].get("model_fingerprint") == (ref or {}).get("fingerprint")
                and not (authorized_targets and any(p == n and b for p, b in authorized_targets))
            ):
                counts["retained"] += 1
                return
            page = doc[idx]
            native = page.get_text()
            evidence = {
                "pdf_sha256": info["pdf_sha256"],
                "physical_page": n,
                "native_text": native,
                "identity_basis": info["identity_basis"],
                "model_fingerprint": (ref or {}).get("fingerprint"),
                "issues": [],
                "active_figure_ids": [],
                "artifact_sha256": info["pdf_sha256"],
            }
            if info["identity_basis"] in {"original_slide_id", "converted_slide_order"}:
                fonts = (
                    (info.get("font_audit") or {})
                    .get("slides", {})
                    .get(slide, {"status": "unverified"})
                )
                evidence["font_audit"] = fonts
                if (
                    fonts["status"] in {"missing_explicit_fonts", "unverified"}
                    or info["identity_basis"] == "converted_slide_order"
                ):
                    evidence["issues"].append("layout_needs_review")
            orig_path = material_reader.resolve_material_file(sid, record)
            diagrams = courseware_figures.discover(
                page,
                pptx_path=orig_path if orig_path.suffix.lower() == ".pptx" else None,
                slide_id=slide,
            )
            text = ""
            frozen = []
            combined = {}
            previews = {}
            why = None
            if cancel() or stop:
                status, why = stop or ("pending", "cancelled")
            elif _blank(page):
                status = "blank"
            elif (
                strategy == "problem_pages"
                and n not in problem
                and native.strip()
                and not diagrams
                and "\ufffd" not in native
            ):
                status, text = "native", native
            elif not ref:
                status, why = "pending", "model_unavailable"
            else:
                pixels = await asyncio.to_thread(
                    document_visual._pdf_page_png, path, page=n, bbox=None
                )
                for region in diagrams[:4]:
                    box = region["bbox"]
                    if authorized_targets is not None and (n, tuple(box)) not in authorized_targets:
                        continue
                    try:
                        if tuple(box) == (0, 0, 1, 1):
                            data = pixels[0]
                        else:
                            data = (
                                await asyncio.to_thread(
                                    document_visual._pdf_page_png, path, page=n, bbox=box
                                )
                            )[0]
                    except (ValueError, OSError, RuntimeError, WorkbenchError):
                        continue
                    previews[tuple(box)] = data
                    frozen.append({"bbox": box, "image_sha256": hashlib.sha256(data).hexdigest()})
                page_sha = hashlib.sha256(pixels[0]).hexdigest()
                prompt = _page_prompt(record["sha256"], ref["fingerprint"], page_sha, n, frozen)
                evidence["page_receipt_key"] = _page_key(
                    record["sha256"], ref["fingerprint"], page_sha, n, prompt
                )
                evidence["receipt_structured"] = bool(frozen)
                evidence["receipt_regions"] = frozen
                status, text, why, pixel_sha = await _call(
                    sid,
                    record,
                    ledger,
                    job_id,
                    ref,
                    pixels[0],
                    n,
                    None,
                    prompt,
                    cancel,
                    allow_send=permitted(n, None),
                )
                if status in {"success", "cached"}:
                    decoded = courseware_receipts.decode_page(text, structured=bool(frozen))
                    text = decoded.transcript
                    combined = courseware_receipts.bound_exhibits(decoded, frozen)
                    evidence["receipt_kind"] = decoded.kind
                    if decoded.issue:
                        evidence["issues"].append(decoded.issue)
                    if not text.strip():
                        status, why = "failed", decoded.issue or "missing_page_transcript"
                evidence["image_sha256"] = pixel_sha
                if "[UNREADABLE]" in text or "\ufffd" in text:
                    evidence["issues"].append("unreadable_content")
            if status == "budget_paused" or why == "model_changed":
                stop = (status, why)
            for region in diagrams:
                box = region["bbox"]
                image_sha = None
                reply = None
                fig_status = "pending"
                if not stop and ref and not cancel():
                    crop = previews.get(tuple(box))
                    if crop is None:
                        crop = (
                            await asyncio.to_thread(
                                document_visual._pdf_page_png, path, page=n, bbox=box
                            )
                        )[0]
                    image_sha = hashlib.sha256(crop).hexdigest()
                    reply = combined.get((tuple(box), image_sha))
                    candidate = courseware_figures.validate_reply(
                        reply,
                        source_sha256=record["sha256"],
                        page=n,
                        bbox=box,
                        image_sha256=image_sha,
                        slide_id=slide,
                    )
                    if candidate["status"] == "reviewable" and (
                        candidate.get("legends") or candidate["relations"]
                        or candidate["values"]
                        or (candidate["kind"] == "photo" and candidate["objects"])
                    ):
                        fig_status, fig_reason = "page_reading", None
                    else:
                        prompt = courseware_figures.FIGURE_PROMPT
                        for option in (prompt, courseware_figures.LEGACY_FIGURE_PROMPT):
                            key = _digest([record["sha256"], ref["fingerprint"], image_sha, n, box, option, "no-reasoning-v2"])
                            if _cached_reading(_reading_path(key), key) is not None:
                                prompt = option
                                break
                        fig_status, reply, fig_reason, image_sha = await _call(
                            sid,
                            record,
                            ledger,
                            job_id,
                            ref,
                            crop,
                            n,
                            box,
                            prompt,
                            cancel,
                            allow_send=permitted(n, box),
                        )
                    if not reply:
                        reply = None
                    if fig_status == "budget_paused":
                        stop = (fig_status, fig_reason)
                item = courseware_figures.validate_reply(
                    reply,
                    source_sha256=record["sha256"],
                    page=n,
                    bbox=box,
                    image_sha256=image_sha,
                    slide_id=slide,
                )
                evidence["active_figure_ids"].append(item["figure_id"])
                item["delivery_status"] = fig_status
                courseware_figures.write_result(sid, mid, item)
                if item.get("status") not in {"reviewable", "decorative"}:
                    evidence["issues"].append("figure_needs_review")
            if why:
                evidence["issues"].append(why)
            if previous.get("evidence", {}).get(
                "transcript_only_state"
            ) == "complete" and not permitted(n, None):
                # An independently authorised crop can update its own result; it
                # cannot supersede the page transcript with an older combined receipt.
                counts["retained"] += 1
                return
            previous = (
                courseware_drafts._state(sid, mid).get("pages", {}).get(str(n), {})
                if not permitted(n, None)
                else {}
            )
            if (
                not permitted(n, None)
                and previous.get("latest")
                and status not in {"success", "cached", "native"}
            ):
                counts["retained"] += 1
                return
            courseware_drafts.record_page(
                sid,
                mid,
                source_revision=record["revision"],
                source_sha256=record["sha256"],
                physical_page=n,
                slide_id=slide,
                text=text,
                status=status,
                reason=why,
                evidence=evidence,
            )
            counts[status] += 1

        for idx in range(total):
            try:
                await process_page(idx)
            except (ValueError, OSError, RuntimeError, WorkbenchError) as exc:
                if str(exc) == "source_changed":
                    raise
                why = (
                    getattr(getattr(exc, "code", None), "value", None)
                    or "page_evidence_unavailable"
                )
                logging.getLogger(__name__).warning(
                    "Courseware page %s failed (%s)", idx + 1, why, exc_info=True
                )
                courseware_drafts.record_page(
                    sid,
                    mid,
                    source_revision=record["revision"],
                    source_sha256=record["sha256"],
                    physical_page=idx + 1,
                    slide_id=info["slide_ids"][idx],
                    text="",
                    status="failed",
                    reason=why,
                    evidence={
                        "artifact_sha256": info["pdf_sha256"],
                        "pdf_sha256": info["pdf_sha256"],
                        "issues": [why],
                    },
                )
                counts["failed"] += 1
    return {
        "material_id": mid,
        "state": "partial"
        if set(counts) - {"success", "cached", "blank", "native", "retained"}
        else "prepared",
        "quality": "needs_review",
        "reason": stop[1] if stop else ("page_evidence_unavailable" if counts["failed"] else ""),
        "page_counts": dict(counts),
    }


def record_round(sid, jid, rows, *, update_reading_status=True):
    from deeptutor.subjects import workbench_jobs

    counts = Counter()
    for row in rows:
        counts.update(row.get("page_counts", {}))
    done = sum(counts[k] for k in ("success", "cached", "blank", "native", "retained"))
    total = sum(counts.values())

    def mutate(job):
        meta = {**job["metadata"], "courseware_results": rows}
        if update_reading_status and meta.get("auto_repair", {}).get("enabled"):
            meta["auto_repair"] = {
                **meta["auto_repair"],
                "status": "completed" if total and total == done else "completed_partial",
                "target_count": total,
                "succeeded": done,
                "failed": counts["failed"],
                "unsupported": counts["unsupported"],
                "unprocessed": total - done - counts["failed"] - counts["unsupported"],
                "reason": next((r.get("reason") for r in rows if r.get("reason")), ""),
            }
        return {**job, "metadata": meta}

    workbench_jobs.update_job(sid, jid, mutate=mutate)


async def recover_upload(sid, job, newer):
    """Resume only a previously committed upload's bound sources, model and original ledger."""
    from deeptutor.subjects import document_policy, material_catalog, workbench_jobs
    from deeptutor.subjects.workbench_errors import WorkbenchCode

    jid, meta = job["job_id"], job["metadata"]
    if (
        job["status"] != "interrupted"
        or job.get("cancel_requested")
        or not meta["auto_repair"].get("enabled")
    ):
        return
    active = lambda: document_policy.snapshot(sid)["enabled"]
    oldref = meta["auto_repair"].get("model_ref")
    ledger = budget_ledger.BudgetLedger(sid, meta.get("budget_ledger_id") or jid)
    budget = meta.get("authorized_budget")
    reason = None
    if not active():
        reason = "policy_disabled"
    elif not oldref or oldref != document_auto_repair._model_ref():
        reason = "configuration_changed"
    elif (
        not ledger.path.is_file()
        or not budget
        or budget_ledger.recovery_block(ledger.summary(), budget)
    ):
        reason = "budget_unavailable"
    if reason:
        from deeptutor.subjects.document_repair_recovery import _paused

        _paused(sid, job, reason)
        return

    def claim(row):
        if (
            row["revision"] != job["revision"]
            or row.get("cancel_requested")
            or workbench_jobs.active_for_exclusive_key(sid, "llm_derived")
        ):
            raise WorkbenchError(WorkbenchCode.JOB_BUSY)
        return {
            **row,
            "status": "running",
            "phase": "repairing",
            "worker": workbench_jobs._process_birth(),
            "exclusive_key": "llm_derived",
        }

    workbench_jobs.update_job(sid, jid, mutate=claim)
    rows = []
    ids = set(meta["courseware_material_ids"])
    interrupted = True
    cancel = lambda: workbench_jobs.read_job(sid, jid).get("cancel_requested") or not active()
    try:
        ledger.resume_remaining(budget)
        for frozen in job["source_set"]:
            mid = frozen["material_id"]
            if mid not in ids:
                continue
            try:
                rec = material_catalog.find_material(sid, mid)[0]
                if (mid, rec["sha256"]) in newer:
                    raise ValueError("superseded")
                if (
                    rec["revision"] != frozen["material_revision"]
                    or rec["sha256"] != frozen["sha256"]
                    or rec.get("deleted")
                ):
                    raise ValueError("source_changed")
                res = await run_material(
                    sid,
                    rec,
                    ledger=ledger,
                    job_id=jid,
                    strategy=meta["courseware_strategy"],
                    authorized_model_ref=oldref,
                    cancel=cancel,
                )
            except (WorkbenchError, ValueError, OSError) as exc:
                res = {
                    "material_id": mid,
                    "state": "partial",
                    "reason": str(exc)[:200],
                    "page_counts": {},
                }
            rows.append(res)
        record_round(
            sid,
            jid,
            rows,
            update_reading_status=all(r["material_id"] in ids for r in job["source_set"]),
        )
        interrupted = False
    finally:
        current = workbench_jobs.read_job(sid, jid)
        cancelled = current.get("cancel_requested")
        summary = (
            ledger.summary()
            if interrupted or ledger.summary()["status"] != "active"
            else ledger.complete()
        )
        status = "interrupted" if interrupted else ("cancelled" if cancelled else "completed")
        workbench_jobs.update_job(
            sid,
            jid,
            mutate=lambda r: {
                **r,
                "worker": None,
                "status": status,
                "phase": status,
                "retryable": interrupted,
                "metadata": {
                    **r["metadata"],
                    "budget_summary": summary,
                    "courseware_recovery": status,
                },
            },
        )
