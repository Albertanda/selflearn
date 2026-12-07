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


def focus_metadata(key):
    # Cache provenance stays tenant-scoped. Old successful caches may have no usage receipt.
    cached = json_store.read_object(_reading_path(key), default={})
    return {k:cached[k] for k in ("usage","attempt","incomplete_sha256") if k in cached and cached.get("cache_key")==key}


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
        reason = payload.get("failure_reason")
        return ("failed", "", reason) if reason in {"truncated", "empty_response"} else None
    text = payload.get("text")
    if isinstance(text, str) and text.strip() and "delivery" not in payload:
        try:
            if payload.get("text_digest") == _digest(text):
                return "cached", text, None
        except UnicodeEncodeError:
            pass
    return corrupt


async def _call(
    sid, rec, ledger, job_id, ref, pixels, page, bbox, prompt, cancel, *, allow_send, scope=None
):
    image_sha = hashlib.sha256(pixels).hexdigest()
    fingerprint = ref["fingerprint"]
    identity = [rec["sha256"], fingerprint, image_sha, page, bbox, prompt, "no-reasoning-v2"]
    if scope is not None:
        identity.append(scope)
    key = _digest(identity)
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
            else (
                f"Transcribe only the visible content in this crop from page {page}."
                if prompt == REGION_TEXT_PROMPT
                else f"Describe the visible figure from page {page}."
            ),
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
    receipt = {"cache_key": key, "attempt": attempt}
    if prompt.startswith("focused-questions-v2\n"):
        receipt["usage"] = {k:result.get(k) for k in ("actual_input_tokens","actual_output_tokens","usage_source")}
        if not ok:
            receipt["failure_reason"] = "truncated" if result.get("truncated") else "empty_response"
            if text and result.get("truncated"):
                # Kept only for inspecting the supplier's response. The cache reader
                # deliberately continues to expose this delivery as failed.
                receipt["incomplete_response"] = text
                receipt["incomplete_sha256"] = hashlib.sha256(text.encode()).hexdigest()
    if not ok:
        json_store.atomic_write_object(
            filename, dict(receipt, delivery="received")
        )
        return "failed", "", "truncated" if result.get("truncated") else "empty_response", image_sha
    json_store.make_directory(filename.parent)
    json_store.atomic_write_object(
        filename, dict(receipt, text=text, text_digest=_digest(text))
    )
    return "success", text, None, image_sha


# This is a separate cache/attempt identity, even if an old ordinary or
# combined prompt returned a figure description without the page transcript.
TRANSCRIPT_ONLY_PROMPT = (
    document_visual.VISUAL_SYSTEM_PROMPT
    + "\nThis is a page-text supplement. Return only the visible page transcription. "
    + "Figure descriptions are already stored. Do not return a JSON envelope or an exhibit."
)


PAGE_BODY_PROMPT = (
    document_visual.VISUAL_SYSTEM_PROMPT
    + "\nRead the whole page, including paragraphs, labels, legends, conditions and footnotes."
    + " Keep formulas at their position in the text. Do not add diagram descriptions or a response envelope."
)


REGION_TEXT_PROMPT = (
    document_visual.VISUAL_SYSTEM_PROMPT
    + "\nTranscribe only the supplied crop, preserving the exact wording and symbols. "
    + "Do not complete cut-off text or infer any missing conditions. Return only the transcription."
)


def _structured_prompt(prompt):
    return prompt not in (document_visual.VISUAL_SYSTEM_PROMPT, PAGE_BODY_PROMPT,
                          TRANSCRIPT_ONLY_PROMPT, REGION_TEXT_PROMPT)


def _region_receipt_identity(entry):
    # Same key as _call for REGION_TEXT_PROMPT. It identifies the exact encoded
    # pixels, coordinates, renderer input (PDF), slide and provider configuration.
    source, model, image, page, box, pdf, slide = (
        entry[k] for k in ("source_sha256", "model_fingerprint", "image_sha256", "page",
                           "bbox", "pdf_sha256", "slide_id")
    )
    return _digest([source, model, image, page, box, REGION_TEXT_PROMPT, "no-reasoning-v2", [pdf, slide]])


def _region_binding_file(entry):
    return _reading_path(_digest(["courseware-region-pixels-v1", entry["source_sha256"],
        entry["page"], entry["slide_id"], entry["pdf_sha256"], entry["model_fingerprint"],
        entry["bbox"], entry["region_id"], entry["source_proof"]]))


def _region_binding(entry, key):
    return {"version": 1, "receipt_key": key, "image_sha256": entry["image_sha256"],
            "text_sha256": hashlib.sha256(entry["text"].encode()).hexdigest()}


def _receipt_matches(entry, key):
    cached = _cached_reading(_reading_path(key), key)
    return bool(cached and cached[0] == "cached" and
        courseware_receipts.decode_page(cached[1], structured=False).transcript == entry["text"])


def bind_region_pixels(entry, pixels):
    """Only the preparation worker, holding the actual freshly rendered crop, binds a receipt."""
    if hashlib.sha256(pixels).hexdigest() != entry["image_sha256"]:
        return False
    key = _region_receipt_identity(entry)
    if not _receipt_matches(entry, key):
        return False
    binding = _region_binding(entry, key)
    path = _region_binding_file(entry)
    with json_store.json_transaction(path.parent):
        old = json_store.read_object(path, default={})
        if old and old != binding:
            return False
        if not old:
            json_store.atomic_write_object(path, binding)
    entry.update(receipt_key=key, text_sha256=binding["text_sha256"])
    return True


def verified_region_receipt(entry):
    """Draft reads check two independently stored records without rerendering the PDF."""
    if not entry.get("receipt_key") or not entry.get("text_sha256"):
        return False
    try:
        key = _region_receipt_identity(entry)
        binding = _region_binding(entry, key)
        return bool(entry["receipt_key"] == key and entry["text_sha256"] == binding["text_sha256"]
            and json_store.read_object(_region_binding_file(entry), default={}) == binding
            and _receipt_matches(entry, key))
    except (ValueError, KeyError, OSError, RuntimeError, WorkbenchError, RecursionError, UnicodeError):
        return False


def _region_key(page, item):
    box = item.get("bbox")
    if (
        not item.get("source_proof")
        or not item.get("region_id")
        or not isinstance(box, (tuple, list))
        or len(box) != 4
        or any(type(c) not in (int, float) or not 0 <= c <= 1 for c in box)
        or not (box[0] < box[2] and box[1] < box[3])
    ):
        return None
    return (page, item["region_id"], item["source_proof"], tuple(box))


def remaining_text_regions(snapshot):
    seen = set()
    for page in snapshot.get("pages", []):
        if not page.get("text") or page.get("status") in {"unknown_delivery", "blank"}:
            continue
        for item in page.get("coverage_regions", []):
            key = _region_key(page["page"], item)
            if key is None or key in seen:
                continue
            seen.add(key)
            yield {
                "page": page["page"],
                "slide_id": page.get("slide_id"),
                "bbox": list(key[3]),
                "region_id": key[1],
                "source_proof": key[2],
            }


def _store_region_reading(sid, record, entry):
    from deeptutor.subjects import courseware_drafts as drafts

    mid = record["material_id"]
    with json_store.json_transaction(store.subject_dir(sid)):
        state = drafts._state(sid, mid)
        row = state.get("pages", {}).get(str(entry["page"]), {})
        evidence = row.get("evidence", {})
        if (
            not drafts._match(record, state)
            or row.get("slide_id") != entry["slide_id"]
            or evidence.get("pdf_sha256") != entry["pdf_sha256"]
            or (
                state.get("layout_reference")
                and state["layout_reference"]["pdf_sha256"] != entry["pdf_sha256"]
            )
        ):
            raise ValueError("source_changed")
        prior = evidence.setdefault("region_transcripts", [])
        identity = ("region_id", "source_proof", "image_sha256", "model_fingerprint")
        old = next((r for r in prior if all(r.get(k) == entry[k] for k in identity)), None)
        upgrading = (old and old.get("text") and entry.get("receipt_key")
                     and not verified_region_receipt(old) and verified_region_receipt(entry))
        if old and not upgrading and (old.get("text") or old.get("status") == "unknown_delivery" or old == entry):
            return
        if old:
            prior.remove(old)
        prior.append(entry)
        drafts._save(sid, mid, state)


async def finish_deferred(stages):
    # The input may contain many documents from a single upload round.
    blocked = set()
    for phase in ("regions", "figures"):
        for index, stage in enumerate(stages):
            if index in blocked:
                continue
            try:
                await stage[phase]()
            except (OSError, ValueError, RuntimeError, WorkbenchError) as exc:
                logging.getLogger(__name__).warning("Deferred courseware %s failed", phase, exc_info=True)
                code = getattr(exc, "code", None)
                reason = getattr(code, "value", code) or (
                    "region_inventory_unavailable" if phase == "regions" else "figure_pending"
                )
                stage["result"].update(state="partial", reason=reason)
                blocked.add(index)


def needs_transcript_only(row):
    evidence = row.get("evidence") or {}
    if evidence.get("transcript_only_state") == "required":
        return True
    latest = (row.get("versions") or {}).get(row.get("latest"))
    if latest:
        ev = latest.get("evidence") or {}
        if latest.get("method") != "page_ocr" or ev.get("receipt_kind"):
            return False
        return (
            courseware_receipts.decode_page(
                latest.get("text", ""), structured=bool(ev.get("active_figure_ids"))
            ).kind
            == "figure_only"
        )
    return (
        evidence.get("receipt_kind") == "figure_only"
        or (row.get("receipt_recovery") or {}).get("classification") == "figure_only"
    )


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

    prompt = (
        courseware_figures.LEGACY_FIGURE_PROMPT if previous else courseware_figures.FIGURE_PROMPT
    )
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


def _cached_joint_exhibits(sha, fingerprint, image_sha, n, frozen):
    if not frozen:
        return {}
    exhibits = {}
    for prompt in (
        _combined_prompt(frozen),
        _combined_prompt(frozen, previous=True),
        _legacy_combined_prompt(frozen),
    ):
        key = _page_key(sha, fingerprint, image_sha, n, prompt)
        hit = _cached_reading(_reading_path(key), key)
        if hit and hit[0] == "cached":
            decoded = courseware_receipts.decode_page(hit[1], structured=True)
            for identity, exhibit in courseware_receipts.bound_exhibits(decoded, frozen).items():
                exhibits.setdefault(identity, exhibit)
    return exhibits


def _page_prompt(sha, fingerprint, pixels_sha, page, frozen):
    ordinary = document_visual.VISUAL_SYSTEM_PROMPT
    historical = (
        [
            _combined_prompt(frozen),
            _combined_prompt(frozen, previous=True),
            _legacy_combined_prompt(frozen),
        ]
        if frozen
        else []
    )
    preferred = PAGE_BODY_PROMPT
    # An intact legacy transcript is a valid result. Unknown delivery for ANY
    # equivalent prompt blocks dispatch, including a switch to text-only.
    selected = None
    for prompt in dict.fromkeys([preferred, *historical, ordinary, TRANSCRIPT_ONLY_PROMPT]):
        key = _page_key(sha, fingerprint, pixels_sha, page, prompt)
        hit = _cached_reading(_reading_path(key), key)
        if hit is None:
            continue
        if hit[0] == "unknown_delivery":
            return prompt
        if selected is None:
            selected = prompt
    return selected or preferred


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
    deferred=None,
    text_region_targets=(),
    resume_original=False,
    shared_figure_review=False,
):
    from deeptutor.subjects import courseware_drafts, courseware_figures

    if Path(record["filename"]).suffix.lower() == ".pptx":
        from deeptutor.services.parsing.formula_catalog_upgrade import prepare_material_catalog

        # Original OOXML is sufficient for the inventory even when slide rendering is unavailable.
        try:
            await asyncio.to_thread(prepare_material_catalog, sid, record)
        except (OSError, ValueError, KeyError, zipfile.BadZipFile):
            logging.getLogger(__name__).warning("PPTX formula inventory unavailable", exc_info=True)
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
    figure_tasks = []
    problem = _problem_pages(sid, record) if strategy == "problem_pages" else set()
    mid = record["material_id"]
    stop = None
    prior_state = courseware_drafts._state(sid, mid)
    prior_pages = prior_state.get("pages", {})
    previous_regions = {}
    if prior_pages:
        for old_figure in courseware_drafts.current_figures(sid, mid, prior_state):
            previous_regions.setdefault(old_figure["page"], []).append(old_figure["bbox"])
    scoped_pages = {n for n, _ in authorized_targets} if authorized_targets is not None else None

    if scoped_pages is not None:
        scoped_pages.update(t["page"] for t in text_region_targets)

    async def supplement(n, slide, previous):
        # Preserve all figure revisions and their active membership. The source
        # image, slide and derived PDF must match the frozen evidence.
        prior = previous.get("evidence") or {}
        if (
            prior.get("pdf_sha256") != info["pdf_sha256"]
            or prior.get("physical_page") != n
            or previous.get("slide_id") != slide
            or not ref
            or (resume_original and prior.get("model_fingerprint") != ref["fingerprint"])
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
            decoded = courseware_receipts.decode_page(raw, structured=False)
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
                    or not (
                        n in transcript_only_pages
                        and scoped_pages is not None
                        or scoped_pages is None
                        and (
                            previous.get("evidence", {}).get("body_job_id") == job_id
                            or resume_original
                        )
                    )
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
                "body_job_id": job_id
                if enabled and ledger is not None
                else previous.get("evidence", {}).get("body_job_id"),
                "native_text": native,
                "identity_basis": info["identity_basis"],
                "figure_inventory_version": 2,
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
            old = previous.get("evidence", {})
            if (old.get("figure_inventory_version", 1) < 2 and old.get("page_receipt_key")
                    and old.get("pdf_sha256") == info["pdf_sha256"] and previous.get("slide_id") == slide):
                # Preserve the exact pixel ordering in earlier joint receipts, including
                # an empty figure inventory. Newly discovered grid crops use their own consent.
                boxes = [r["bbox"] for r in old.get("receipt_regions", []) if r.get("bbox")]
                boxes.extend(b for b in previous_regions.get(n, []) if b not in boxes)
                diagrams = [{"bbox": b} for b in boxes]
                evidence["figure_inventory_version"] = old.get("figure_inventory_version", 1)
            text = ""
            frozen = []
            combined = {}
            why = None
            if cancel():
                status, why = "pending", "cancelled"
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
                    frozen.append({"bbox": box, "image_sha256": hashlib.sha256(data).hexdigest()})
                page_sha = hashlib.sha256(pixels[0]).hexdigest()
                combined = _cached_joint_exhibits(
                    record["sha256"], ref["fingerprint"], page_sha, n, frozen
                )
                prompt = _page_prompt(record["sha256"], ref["fingerprint"], page_sha, n, frozen)
                evidence["page_receipt_key"] = _page_key(
                    record["sha256"], ref["fingerprint"], page_sha, n, prompt
                )
                structured = _structured_prompt(prompt)
                evidence["receipt_structured"] = structured
                evidence["receipt_regions"] = (
                    frozen
                    if prompt
                    not in (
                        PAGE_BODY_PROMPT,
                        TRANSCRIPT_ONLY_PROMPT,
                        document_visual.VISUAL_SYSTEM_PROMPT,
                    )
                    else []
                )
                previous_ev = previous.get("evidence") or {}
                blocked_delivery = (
                    previous.get("status") == "unknown_delivery"
                    and previous_ev.get("image_sha256") == page_sha
                    and previous_ev.get("pdf_sha256") == info["pdf_sha256"]
                    and previous_ev.get("model_fingerprint") == ref["fingerprint"]
                    and previous.get("slide_id") == slide
                )
                if blocked_delivery:
                    status, text, why, pixel_sha = (
                        "unknown_delivery",
                        "",
                        "unknown_delivery",
                        page_sha,
                    )
                    evidence.update(
                        {
                            k: previous_ev[k]
                            for k in ("page_receipt_key", "receipt_regions", "receipt_structured")
                            if k in previous_ev
                        }
                    )
                else:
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
                        allow_send=not stop and permitted(n, None),
                    )
                if stop and status == "pending":
                    status, why = stop
                if status in {"success", "cached"}:
                    decoded = courseware_receipts.decode_page(text, structured=structured)
                    text = decoded.transcript
                    combined.update(courseware_receipts.bound_exhibits(decoded, frozen))
                    if (
                        decoded.kind == "figure_only"
                        and prompt not in (PAGE_BODY_PROMPT, TRANSCRIPT_ONLY_PROMPT)
                        and not stop
                        and permitted(n, None)
                        and not previous
                        and not legacy
                        and scoped_pages is None
                    ):
                        # A newly uploaded copy can reuse an older figure receipt
                        # and use its own authorized budget for the missing text.
                        status, raw, why, _ = await _call(
                            sid,
                            record,
                            ledger,
                            job_id,
                            ref,
                            pixels[0],
                            n,
                            None,
                            TRANSCRIPT_ONLY_PROMPT,
                            cancel,
                            allow_send=True,
                        )
                        evidence["page_receipt_key"] = _page_key(
                            record["sha256"],
                            ref["fingerprint"],
                            page_sha,
                            n,
                            TRANSCRIPT_ONLY_PROMPT,
                        )
                        evidence["receipt_regions"] = []
                        evidence["receipt_structured"] = False
                        if status in {"success", "cached"}:
                            decoded = courseware_receipts.decode_page(raw, structured=False)
                            text = decoded.transcript
                    evidence["receipt_kind"] = decoded.kind
                    if decoded.issue:
                        evidence["issues"].append(decoded.issue)
                    if not text.strip() and status in {"success", "cached"}:
                        status, why = "failed", decoded.issue or "missing_page_transcript"
                evidence["image_sha256"] = pixel_sha
                if "[UNREADABLE]" in text or "\ufffd" in text:
                    evidence["issues"].append("unreadable_content")
            previous_ev = previous.get("evidence", {})
            if (
                previous.get("slide_id") == slide
                and previous_ev.get("pdf_sha256") == info["pdf_sha256"]
            ):
                if previous_ev.get("region_transcripts"):
                    evidence["region_transcripts"] = previous_ev["region_transcripts"]
            if status == "budget_paused" or why == "model_changed":
                stop = (status, why)
            # Save a durable region inventory with the page before spending the
            # shared budget on any crops. Queue coordinates, never raster bytes.
            for region in diagrams:
                box = region["bbox"]
                pending = courseware_figures.validate_reply(
                    None,
                    source_sha256=record["sha256"],
                    page=n,
                    bbox=box,
                    image_sha256=None,
                    slide_id=slide,
                )
                pending["delivery_status"] = "pending"
                courseware_figures.write_result(sid, mid, pending)
                evidence["active_figure_ids"].append(pending["figure_id"])
                figure_tasks.append((n, slide, box, combined))
            if diagrams:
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
    result = {
        "material_id": mid,
        "state": "partial"
        if set(counts) - {"success", "cached", "blank", "native", "retained"}
        else "prepared",
        "quality": "needs_review",
        "reason": stop[1] if stop else ("page_evidence_unavailable" if counts["failed"] else ""),
        "page_counts": dict(counts),
    }

    async def process_figure(n, slide, box, combined):
        nonlocal stop
        crop = (await asyncio.to_thread(document_visual._pdf_page_png, path, page=n, bbox=box))[0]
        image_sha = hashlib.sha256(crop).hexdigest()
        reply = combined.get((tuple(box), image_sha))
        item = courseware_figures.validate_reply(
            reply,
            source_sha256=record["sha256"],
            page=n,
            bbox=box,
            image_sha256=image_sha,
            slide_id=slide,
        )
        if item["status"] == "reviewable" and (
            item.get("legends")
            or item["relations"]
            or item["values"]
            or (item["kind"] == "photo" and item["objects"])
        ):
            fig_status, fig_reason = "page_reading", None
        elif ref:
            prompt = courseware_figures.FIGURE_PROMPT
            for option in (prompt, courseware_figures.LEGACY_FIGURE_PROMPT):
                key = _digest(
                    [
                        record["sha256"],
                        ref["fingerprint"],
                        image_sha,
                        n,
                        box,
                        option,
                        "no-reasoning-v2",
                    ]
                )
                if _cached_reading(_reading_path(key), key) is not None:
                    prompt = option
                    break
            fig_status, reply, fig_reason, _ = await _call(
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
                # The shared workbench owns new crop calls on new uploads. Always
                # allow this path to recover a previously paid-for exact receipt.
                allow_send=not shared_figure_review and not stop and permitted(n, box),
            )
            if shared_figure_review and fig_status == "pending" and not stop:
                fig_reason = "queued_for_figure_review"
            if stop and fig_status == "pending":
                fig_status, fig_reason = stop
            item = courseware_figures.validate_reply(
                reply or None,
                source_sha256=record["sha256"],
                page=n,
                bbox=box,
                image_sha256=image_sha,
                slide_id=slide,
            )
        else:
            fig_status, fig_reason = "pending", "model_unavailable"
        if fig_status == "budget_paused" or fig_reason == "model_changed":
            stop = (fig_status, fig_reason)
        if fig_status in {"success", "cached"} and item["status"] == "pending":
            fig_status, fig_reason = "failed", "incomplete_figure_receipt"
        if shared_figure_review and ref and fig_status in {"cached", "success", "page_reading"}:
            item["model_fingerprint"] = ref["fingerprint"]
        item["delivery_status"] = fig_status
        item["delivery_reason"] = fig_reason
        courseware_figures.write_result(sid, mid, item)
        return fig_status

    async def finish_regions():
        nonlocal stop
        region_counts = Counter()
        result["region_counts"] = {}
        if (
            not ref
            or not any(counts.values())
            or (scoped_pages is not None and not text_region_targets)
        ):
            return
        allowed = {_region_key(t["page"], t) for t in text_region_targets}
        try:
            snapshot = await asyncio.to_thread(courseware_drafts.view, sid, mid)
        except (ValueError, OSError, RuntimeError, WorkbenchError):
            logging.getLogger(__name__).warning(
                "Courseware region inventory unavailable", exc_info=True
            )
            result.update(
                state="partial", reason=result["reason"] or "region_inventory_unavailable"
            )
            return
        persisted = courseware_drafts._state(sid, mid)["pages"]
        for target in remaining_text_regions(snapshot):
            n, box = target["page"], target["bbox"]
            if scoped_pages is not None and _region_key(n, target) not in allowed:
                continue
            status, why, digest, text = "failed", "region_evidence_unavailable", None, ""
            try:
                pixels = (
                    await asyncio.to_thread(document_visual._pdf_page_png, path, page=n, bbox=box)
                )[0]
                digest = hashlib.sha256(pixels).hexdigest()
                history = (
                    persisted.get(str(n), {}).get("evidence", {}).get("region_transcripts", [])
                )
                # A historical success with an incomplete evidence chain may be
                # re-bound offline from the exact cache, never paid for twice.
                historical_success = any(
                    isinstance(r, dict) and r.get("text")
                    and _region_key(n, r) == _region_key(n, target)
                    and r.get("source_sha256") == record["sha256"]
                    and r.get("pdf_sha256") == info["pdf_sha256"]
                    and r.get("slide_id") == target["slide_id"]
                    and r.get("model_fingerprint") == ref["fingerprint"]
                    for r in history
                )
                prior = next(
                    (
                        r
                        for r in history
                        if (
                            _region_key(n, r) == _region_key(n, target)
                            and r.get("source_sha256") == record["sha256"]
                            and r.get("pdf_sha256") == info["pdf_sha256"]
                            and r.get("slide_id") == target["slide_id"]
                            and r.get("image_sha256") == digest
                            and r.get("model_fingerprint") == ref["fingerprint"]
                            and r.get("status") == "unknown_delivery"
                        )
                    ),
                    None,
                )
                if prior:
                    region_counts["unknown_delivery"] += 1
                    continue
                status, raw, why, digest = await _call(
                    sid,
                    record,
                    ledger,
                    job_id,
                    ref,
                    pixels,
                    n,
                    box,
                    REGION_TEXT_PROMPT,
                    cancel,
                    allow_send=bool(
                        enabled and not historical_success and not stop and (not legacy or scoped_pages is not None)
                    ),
                    scope=[info["pdf_sha256"], target["slide_id"]],
                )
                if historical_success and status == "pending":
                    why = "historical_region_unverified"
                elif stop and status == "pending":
                    status, why = stop
                if status in {"success", "cached"}:
                    decoded = courseware_receipts.decode_page(raw, structured=False)
                    text = decoded.transcript
                    if not text.strip():
                        status, why = "failed", decoded.issue or "missing_region_transcript"
                    elif decoded.issue:
                        status, why = "needs_review", decoded.issue
                if status == "budget_paused" or why == "model_changed":
                    stop = (status, why)
            except (ValueError, OSError, RuntimeError, WorkbenchError):
                logging.getLogger(__name__).warning(
                    "Courseware crop unavailable on page %s", n, exc_info=True
                )
            entry = {
                **target,
                "source_sha256": record["sha256"],
                "pdf_sha256": info["pdf_sha256"],
                "image_sha256": digest,
                "model_fingerprint": ref["fingerprint"],
                "status": status,
                "text": text,
                "reason": why,
            }
            try:
                if status in {"success", "cached", "needs_review"} and not bind_region_pixels(entry, pixels):
                    status = "failed"
                    entry.update(status=status, reason="region_receipt_unverified")
                _store_region_reading(sid, record, entry)
            except ValueError:
                result.update(state="partial", reason="source_changed")
                break
            except (OSError, RuntimeError, WorkbenchError):
                logging.getLogger(__name__).warning("Unable to persist crop receipt on page %s", n, exc_info=True)
                status = "failed"
                result.update(state="partial", reason="region_receipt_unverified")
            region_counts[status] += 1
        result["region_counts"] = dict(region_counts)
        if set(region_counts) - {"success", "cached"}:
            result["state"] = "partial"
            result["reason"] = (stop[1] if stop else None) or result["reason"] or "region_pending"

    async def finish_figures():
        figure_counts = Counter()
        for n, slide, box, combined in figure_tasks:
            try:
                status = await process_figure(n, slide, box, combined)
            except (ValueError, OSError, RuntimeError, WorkbenchError) as exc:
                if str(exc) == "source_changed":
                    result.update(state="partial", reason="source_changed")
                    break
                logging.getLogger(__name__).warning(
                    "Figure evidence unavailable on page %s", n, exc_info=True
                )
                pending = courseware_figures.validate_reply(
                    None,
                    source_sha256=record["sha256"],
                    page=n,
                    bbox=box,
                    image_sha256=None,
                    slide_id=slide,
                )
                pending.update(
                    delivery_status="failed", delivery_reason="region_evidence_unavailable"
                )
                courseware_figures.write_result(sid, mid, pending)
                status = "failed"
            figure_counts[status] += 1
        result["figure_counts"] = dict(figure_counts)
        if set(figure_counts) - {"success", "cached", "page_reading"}:
            result["state"] = "partial"
            result["reason"] = (stop[1] if stop else None) or result["reason"] or "figure_pending"

    stages = {"regions": finish_regions, "figures": finish_figures, "result": result}
    if deferred is None:
        await finish_deferred([stages])
    else:
        deferred.append(stages)
    return result


def record_round(sid, jid, rows, *, update_reading_status=True):
    from deeptutor.subjects import workbench_jobs

    counts = Counter()
    for row in rows:
        for key in ("page_counts", "region_counts", "figure_counts"):
            counts.update(row.get(key, {}))
    done = sum(
        counts[k] for k in ("success", "cached", "blank", "native", "retained", "page_reading")
    )
    total = sum(counts.values())

    def mutate(job):
        meta = {**job["metadata"], "courseware_results": rows}
        if update_reading_status and meta.get("auto_repair", {}).get("enabled"):
            meta["auto_repair"] = {
                **meta["auto_repair"],
                "status": "completed" if total and total == done and all(r.get("state") != "partial" for r in rows) else "completed_partial",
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
        deferred = []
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
                    resume_original=True,
                    deferred=deferred,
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
        await finish_deferred(deferred)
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
