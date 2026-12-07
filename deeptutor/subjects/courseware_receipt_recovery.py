"""Offline, source-bound repair of historical whole-page receipts. No scheduler or model client."""

from __future__ import annotations

import argparse
from collections import Counter
from contextlib import nullcontext
import hashlib
import json
import re

from deeptutor.subjects import courseware_drafts as drafts
from deeptutor.subjects import courseware_preparation as prep
from deeptutor.subjects import courseware_receipts as receipts
from deeptutor.subjects import courseware_reference, document_visual, json_store, store
from deeptutor.subjects.workbench_errors import WorkbenchCode, WorkbenchError

_SHA = re.compile(r"^[a-f0-9]{64}$")


def _sha(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def _reference_catalog(sid, rec, state):
    # Do not call reference_pdf: that would create/convert missing artifacts during a dry run.
    original = prep._checked_source(sid, rec)
    if original.suffix.lower() == ".pdf":
        import pymupdf

        with pymupdf.open(original) as pdf:
            return {rec["sha256"]: [None] * len(pdf)}
    if state.get("layout_reference"):
        _, meta = courseware_reference.bound(sid, rec)
        return {meta["pdf_sha256"]: meta["slide_ids"]}
    root = store.subject_dir(sid)
    source_dir = json_store.confined(root, root / "courseware_sources" / rec["sha256"])
    catalogs = {}
    for filename in source_dir.glob("*/manifest.json"):
        try:
            meta = json_store.read_object(json_store.confined(root, filename), default={})
            asset = json_store.confined(root, filename.with_name("reference.pdf"))
            if meta.get("source_sha256") != rec["sha256"] or not asset.is_file():
                continue
            sha = _sha(asset)
            slides = meta.get("slide_ids")
            if (
                sha == meta.get("pdf_sha256")
                and isinstance(slides, list)
                and len(slides) == meta.get("page_count")
            ):
                catalogs[sha] = slides
        except (OSError, ValueError):
            continue
    return catalogs


def _context(sid, mid):
    rec = drafts._record(sid, mid)
    state = drafts._state(sid, mid)
    if not drafts._match(rec, state):
        raise WorkbenchError(WorkbenchCode.DOC_SOURCE_CHANGED)
    refs = _reference_catalog(sid, rec, state)
    figures = {item["figure_id"]: item for item in drafts.current_figures(sid, mid, state)}
    return rec, state, refs, figures


def _receipt(sha, row, n, refs, figures):
    ev = row.get("evidence") or {}
    slides = refs.get(ev.get("pdf_sha256"), [])
    pixel, fp = ev.get("image_sha256"), ev.get("model_fingerprint")
    if not isinstance(pixel, str) or not _SHA.fullmatch(pixel) or not fp:
        return "no_page_receipt", None, None, False
    if not (
        ev.get("artifact_sha256") == ev.get("pdf_sha256")
        and ev.get("physical_page") == n
        and 1 <= n <= len(slides)
        and slides[n - 1] == row.get("slide_id")
    ):
        return "source_evidence_changed", None, None, False
    frozen = []
    for fid in (ev.get("active_figure_ids") or [])[:4]:
        fig = figures.get(fid)
        if not fig or fig.get("page") != n or fig.get("slide_id") != row.get("slide_id"):
            continue
        if fig.get("image_sha256"):
            frozen.append({"bbox": fig["bbox"], "image_sha256": fig["image_sha256"]})
    if "receipt_regions" in ev:
        # Region list of an explicitly limited job may omit other, unauthorized figures.
        requested = ev["receipt_regions"]
        if not isinstance(requested, list) or any(item not in frozen for item in requested):
            return "source_evidence_changed", None, None, False
        frozen = requested
    prompts = [(document_visual.VISUAL_SYSTEM_PROMPT, False), (prep.PAGE_BODY_PROMPT, False), (prep.TRANSCRIPT_ONLY_PROMPT, False)]
    if frozen:
        prompts = [
            (prep._combined_prompt(frozen), True),
            (prep._combined_prompt(frozen, previous=True), True),
            (prep._legacy_combined_prompt(frozen), True),
        ] + prompts
    if ev.get("transcript_only_state"):
        prompts = [(prep.TRANSCRIPT_ONLY_PROMPT, False)]
    for prompt, structured in prompts:
        key = prep._page_key(sha, fp, pixel, n, prompt)
        if ev.get("page_receipt_key") and ev["page_receipt_key"] != key:
            continue
        hit = prep._cached_reading(prep._reading_path(key), key)
        if hit is not None:
            status, raw, reason = hit
            return reason or status, key, raw, structured
    return "receipt_unavailable", None, None, False


def focus_diagnostics(sid, mid, page, key):
    """Read only the response registered against this material and physical page."""
    state = drafts._state(sid, mid)
    if not _SHA.fullmatch(key) or not 1 <= page <= state.get("total_pages", 0):
        raise WorkbenchError(WorkbenchCode.INVALID_INPUT)
    review = state.get("pages", {}).get(str(page), {}).get("focus_reviews", {}).get(key)
    if not review or review.get("page") != page or review.get("cache_key") != key:
        raise WorkbenchError(WorkbenchCode.SOURCE_UNAVAILABLE)
    path = prep._reading_path(key)
    cache = prep._cached_reading(path, key)
    if cache and cache[0] == "cached":
        text = cache[1]
        digest = hashlib.sha256(text.encode()).hexdigest()
        if digest == review.get("receipt_sha256"):
            return {"status": "received", "raw": text, "raw_sha256": digest}
    if cache and cache[0] == "failed" and cache[2] == "truncated" and review.get("attempt"):
        stored = json_store.read_object(path, default={})
        raw = stored.get("incomplete_response")
        if isinstance(raw, str) and stored.get("attempt") == review["attempt"]:
            digest = hashlib.sha256(raw.encode()).hexdigest()
            if stored.get("cache_key") == key and stored.get("incomplete_sha256") == digest == review.get("incomplete_sha256"):
                return {"status": "truncated", "raw": raw, "raw_sha256": digest}
    from deeptutor.subjects.courseware_focus import archived_raw_text

    raw = archived_raw_text(sid, mid, state["source_sha256"], review)
    if raw is not None:
        return {
            "status": "truncated" if review.get("reason") in {"truncated", "figure_receipt_truncated"} else "received",
            "raw": raw,
            "raw_sha256": hashlib.sha256(raw.encode()).hexdigest(),
        }
    return {"status": "unavailable"}


def diagnostics(sid, mid, page):
    rec, state, refs, figures = _context(sid, mid)
    if type(page) is not int or not 1 <= page <= state.get("total_pages", 0):
        raise WorkbenchError(WorkbenchCode.INVALID_INPUT)
    row = state["pages"].get(str(page), {})
    outcome, key, raw, structured = _receipt(rec["sha256"], row, page, refs, figures)
    result = {"page": page, "status": outcome, "cache_key": key}
    if outcome == "cached":
        result.update(
            raw=raw,
            raw_sha256=hashlib.sha256(raw.encode()).hexdigest(),
            classification=receipts.decode_page(raw, structured=structured).kind,
        )
    return result


def _recover_page(rec, row, n, refs, figures):
    status, key, raw, structured = _receipt(rec["sha256"], row, n, refs, figures)
    if status != "cached":
        return {"page": n, "classification": status}, False
    sha = hashlib.sha256(raw.encode()).hexdigest()
    decoded = receipts.decode_page(raw, structured=structured)
    audit = {
        "classification": decoded.kind,
        "raw_sha256": sha,
        "cache_key": key,
        "decoder_version": 1,
    }
    result = {"page": n, **audit}
    ev = row["evidence"]
    # Earlier pure-transcription requests were incorrectly recorded as
    # structured. Only replace the exact old interpretation of the same saved
    # wire reply, never a newer candidate or an edit.
    old_decode = None
    if decoded.kind == "plain":
        if structured or ev.get("page_receipt_key") != key or not ev.get("receipt_kind"):
            return result, False
        old_decode = receipts.decode_page(raw, structured=True)
        if old_decode.kind == "plain" or ev.get("receipt_kind") != old_decode.kind:
            return result, False
        audit["decoder_version"] = 2
        result["decoder_version"] = 2
    old_meta = row.get("receipt_recovery")
    if old_meta and all(old_meta.get(k) == v for k, v in audit.items()):
        return result, False
    items = row.get("versions", {})
    # Only quarantine candidates with the exact bytes and the same image/config provenance.
    old = [
        cid
        for cid, item in items.items()
        if item.get("method") == "page_ocr"
        and (item.get("text") == raw or old_decode and item.get("text") == old_decode.transcript
             and (item.get("evidence") or {}).get("page_receipt_key") == key)
        and (item.get("evidence") or {}).get("image_sha256") == ev["image_sha256"]
        and (item.get("evidence") or {}).get("model_fingerprint") == ev["model_fingerprint"]
    ]
    latest = row.get("latest")
    missing = not latest and row.get("reason") in {
        "missing_page_transcript",
        "invalid_page_receipt",
    }
    already_clean = latest and items.get(latest, {}).get("text") == decoded.transcript
    if not old and not missing and not already_clean:
        return dict(result, classification="newer_reading_preserved"), False
    if already_clean and ev.get("receipt_kind") and not old_meta:
        return result, False
    if old:
        archive = row.setdefault("receipt_archive", {})
        for cid in old:
            archive[cid] = audit
    new_ev = {
        **ev,
        "receipt_kind": decoded.kind,
        "page_receipt_key": key,
        "receipt_structured": structured,
    }
    issues = list(ev.get("issues") or [])
    if decoded.transcript:
        issues = [
            i
            for i in issues
            if i not in ("missing_text", "missing_page_transcript", "invalid_page_receipt")
        ]
    if decoded.issue and decoded.issue not in issues:
        issues.append(decoded.issue)
    new_ev["issues"] = issues
    replacement = None
    if decoded.transcript:
        replacement = drafts._add_reading(
            row,
            text=decoded.transcript,
            method="page_ocr",
            evidence=new_ev,
            source_sha256=rec["sha256"],
            page=n,
        )
    if latest in old or missing or already_clean:
        row["evidence"] = new_ev
        if replacement:
            row.update(latest=replacement, status="cached", reason=None)
        else:
            row.pop("latest", None)
            row.update(status="failed", reason=decoded.issue or "missing_page_transcript")
    row["receipt_recovery"] = {**audit, "previous_candidate_ids": old, "candidate_id": replacement}
    return result, True


def _has_old_receipts(state):
    for row in state.get("pages", {}).values():
        ev = row.get("evidence") or {}
        if ev.get("receipt_kind"):
            continue
        if row.get("reason") in {"missing_page_transcript", "invalid_page_receipt"} and ev.get(
            "image_sha256"
        ):
            return True
        if drafts._transport_candidates(row) - set(row.get("receipt_archive", {})):
            return True
    return False


def _startup_protection(sid, mid, record):
    from deeptutor.subjects import (
        courseware_upgrade,
        document_fusion,
        document_pairs,
        material_text,
    )

    if material_text.read_state(sid)["materials"].get(mid):
        return "published"
    # Read the existing publication pointers directly; never build a pair view or render its files.
    pairs = [
        doc["document_id"]
        for doc in document_pairs.read_state(sid)["documents"]
        if any(v.get("material_id") == mid for v in doc.get("variants", []))
    ]
    if pairs:
        documents = document_fusion.read_state(sid)["documents"]
        if any((documents.get(did) or {}).get("active_publication_id") for did in pairs):
            return "published"
    if courseware_upgrade._busy(sid, mid) or courseware_upgrade.in_flight(sid, mid):
        return "material_busy"
    try:
        material_text._assert_no_active_jobs(
            sid, material_ids=[mid], kb_names=[record.get("kb_name")]
        )
    except WorkbenchError as exc:
        if exc.code == WorkbenchCode.JOB_BUSY:
            return "material_busy"
        raise
    return None


def _recover_existing(sid, mid):
    state = drafts._state(sid, mid)
    if not _has_old_receipts(state):
        return "unchanged", 0
    record = drafts._record(sid, mid)
    if not drafts.eligible(record) or not drafts._match(record, state):
        return "source_changed", 0
    blocked = _startup_protection(sid, mid, record)
    if blocked:
        return blocked, 0
    preview = recover(sid, mid)
    if not preview["changed_pages"]:
        return "no_verified_receipt", 0
    result = recover(
        sid,
        mid,
        apply=True,
        expected_source_revision=preview["source_revision"],
        expected_draft_digest=preview["draft_digest"],
        _startup=True,
    )
    pages = len(result.get("changed_pages", []))
    return result.get("skipped", "recovered" if pages else "unchanged"), pages


def recover_workspace():
    """Only existing dirty drafts in the active user's workspace; never schedule recognition."""
    import logging

    log = logging.getLogger(__name__)
    counts = Counter(recovered_pages=0)
    for subject in store.load_subjects():
        sid = subject["id"]
        try:
            root = store.subject_dir(sid)
            parent = json_store.confined(root, root / "courseware_drafts")
            material_ids = (
                [
                    entry.name
                    for entry in parent.iterdir()
                    if drafts.MATERIAL_ID_RE.fullmatch(entry.name)
                    and not entry.is_symlink()
                    and entry.is_dir()
                ]
                if parent.is_dir()
                else []
            )
        except Exception:
            log.warning("Cannot read courseware drafts in %s", sid, exc_info=True)
            counts["failed_subjects"] += 1
            continue
        for mid in material_ids:
            try:
                outcome, pages = _recover_existing(sid, mid)
                counts[outcome] += 1
                counts["recovered_pages"] += pages
                from deeptutor.subjects import courseware_figure_recovery
                crop_preview = courseware_figure_recovery.replay(sid, mid)
                if any(crop_preview["counts"].get(key) for key in ("recoverable", "recoverable_alternative")):
                    result = courseware_figure_recovery.replay(
                        sid, mid, apply=True, expected_digest=crop_preview["digest"]
                    )
                    counts["recovered_figures"] += result["applied"]
            except ValueError as exc:
                if str(exc) == "source_changed":
                    counts["source_changed"] += 1
                else:
                    log.warning(
                        "Could not recover local courseware receipt for %s/%s",
                        sid,
                        mid,
                        exc_info=True,
                    )
                    counts["failed_materials"] += 1
            except Exception:
                log.warning(
                    "Could not recover local courseware receipt for %s/%s", sid, mid, exc_info=True
                )
                counts["failed_materials"] += 1
    if counts.get("recovered"):
        log.info("Repaired historical courseware drafts using offline receipts: %s", dict(counts))
    return dict(counts)


def recover(
    sid,
    mid,
    *,
    apply=False,
    expected_source_revision=None,
    expected_draft_digest=None,
    _startup=False,
):
    """Preview by default. Applying requires the exact draft and source observed on preview."""
    if apply and (not expected_source_revision or not expected_draft_digest):
        raise WorkbenchError(
            WorkbenchCode.INVALID_INPUT, detail="请先预览并提供当时的材料与草稿版本。"
        )
    with json_store.json_transaction(store.subject_dir(sid)) if apply else nullcontext():
        rec, state, refs, figures = _context(sid, mid)
        if expected_source_revision is not None and rec["revision"] != expected_source_revision:
            raise WorkbenchError(WorkbenchCode.DOC_SOURCE_CHANGED)
        before = drafts._digest(state)
        previous = state.get("last_receipt_recovery", {})
        rows = []
        changed = []
        for n in range(1, state["total_pages"] + 1):
            detail, change = _recover_page(rec, state["pages"].get(str(n), {}), n, refs, figures)
            rows.append(detail)
            if change:
                changed.append(n)
        # Also bind the preview to the exact source receipts, including missing/corrupt results.
        digest = drafts._digest([before, rows])
        result_digest = drafts._digest(
            [{k: v for k, v in state.items() if k != "last_receipt_recovery"}, rows]
        )
        if expected_draft_digest is not None and expected_draft_digest != digest:
            replay = (
                not changed
                and previous.get("preview_digest") == expected_draft_digest
                and previous.get("result_digest") == result_digest
            )
            if not replay:
                raise WorkbenchError(WorkbenchCode.REVISION_CONFLICT)
        if apply and changed:
            if _startup:
                # The preview can race a publication, edit, or job start. Recheck under
                # the same subject lock used by publication and page updates.
                blocked = _startup_protection(sid, mid, rec)
                if blocked:
                    return {"skipped": blocked, "changed_pages": []}
            state["last_receipt_recovery"] = {
                "preview_digest": digest,
                "result_digest": result_digest,
                "changed_pages": changed,
            }
            drafts._save(sid, mid, state)
        return {
            "subject_id": sid,
            "material_id": mid,
            "source_revision": rec["revision"],
            "draft_digest": digest,
            "apply": apply,
            "changed_pages": changed,
            "counts": dict(Counter(item["classification"] for item in rows)),
            "pages": rows,
        }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("subject_id")
    parser.add_argument("material_id")
    parser.add_argument("--apply", action="store_true")
    parser.add_argument("--source-revision")
    parser.add_argument("--draft-digest")
    args = parser.parse_args()
    print(
        json.dumps(
            recover(
                args.subject_id,
                args.material_id,
                apply=args.apply,
                expected_source_revision=args.source_revision,
                expected_draft_digest=args.draft_digest,
            ),
            ensure_ascii=False,
        )
    )


if __name__ == "__main__":
    main()
