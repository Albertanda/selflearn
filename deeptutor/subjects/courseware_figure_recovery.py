"""Revalidate exact delivered crop receipts whose observations or bindings were lost."""

from __future__ import annotations

from collections import Counter
import hashlib

from deeptutor.subjects import courseware_figures as figures
from deeptutor.subjects import courseware_preparation as prep
from deeptutor.subjects import courseware_receipt_recovery as recovery
from deeptutor.subjects import json_store, store
from deeptutor.subjects.workbench_errors import WorkbenchCode, WorkbenchError


def _discarded(item):
    if item.get("status") != "partial" or item.get("delivery_status") not in {"success", "cached"}:
        return False
    issues = set(item.get("uncertainties", []))
    empty = (
        item.get("kind") == "unknown"
        and not any(item.get(k) for k in ("objects", "relations", "values", "captions"))
        and "missing_or_invalid_objects" in issues
    )
    lost_association = item.get("decoder_version", 0) < figures.RELATION_DECODER_VERSION and bool(
        issues & {"unsupported_object", "unsupported_relation"}
    )
    return empty or lost_association


def _replacement(sha, row, refs, item):
    n, slide = item["page"], item.get("slide_id")
    ev = row.get("evidence", {})
    slides = refs.get(ev.get("pdf_sha256"), [])
    if (
        row.get("slide_id") != slide
        or not 1 <= n <= len(slides)
        or slides[n - 1] != slide
        or ev.get("artifact_sha256") != ev.get("pdf_sha256")
        or ev.get("physical_page") != n
        or item["figure_id"] not in (ev.get("active_figure_ids") or [])
        or item.get("source_sha256") != sha
        or not ev.get("model_fingerprint")
        or not item.get("image_sha256")
    ):
        return None, "source_evidence_changed"
    hits = []
    expected_key = (item.get("recovered_receipt") or {}).get("cache_key")
    for prompt in (figures.FIGURE_PROMPT, figures.LEGACY_FIGURE_PROMPT):
        key = prep._digest(
            [
                sha,
                ev["model_fingerprint"],
                item["image_sha256"],
                n,
                item["bbox"],
                prompt,
                "no-reasoning-v2",
            ]
        )
        if expected_key and key != expected_key:
            continue
        hit = prep._cached_reading(prep._reading_path(key), key)
        if hit is None:
            continue
        status, raw, reason = hit
        if status != "cached":
            return None, reason or status
        hits.append((key, raw))
    if not hits:
        return None, "receipt_unavailable"
    if len({raw for _, raw in hits}) > 1:
        return None, "multiple_receipts_require_review"
    key, raw = hits[0]
    decoded, issue = figures.decode_exhibit_result(raw)
    if issue:
        return None, issue
    replacement = figures.validate_reply(
        decoded,
        source_sha256=sha,
        page=n,
        bbox=item["bbox"],
        slide_id=slide,
        image_sha256=item["image_sha256"],
    )
    if (
        replacement["figure_id"] != item["figure_id"]
        or replacement["kind"] == "unknown"
        and not any(replacement.get(k) for k in ("objects", "relations", "values", "captions"))
    ):
        return None, "no_recoverable_observations"
    if item.get("objects") or item.get("relations"):
        fields = ("objects", "relations", "unverified_relations")
        if all(item.get(k, []) == replacement.get(k, []) for k in fields):
            return None, "no_additional_bindings"
    replacement.update(
        delivery_status="cached",
        recovered_receipt={
            "previous_revision": item["revision"],
            "cache_key": key,
            "raw_sha256": hashlib.sha256(raw.encode()).hexdigest(),
            "decoder_version": figures.RELATION_DECODER_VERSION,
        },
    )
    return replacement, "recoverable"


def replay(sid, mid, *, apply=False, expected_digest=None):
    """A compare-and-swap across the source, draft decisions and observed crop receipts."""
    if apply and not expected_digest:
        raise WorkbenchError(WorkbenchCode.INVALID_INPUT)
    from contextlib import nullcontext

    from deeptutor.subjects import courseware_drafts as drafts

    with json_store.json_transaction(store.subject_dir(sid)) if apply else nullcontext():
        state = drafts._state(sid, mid)
        if not state.get("source_sha256"):
            return {"items": [], "counts": {}, "applied": 0, "digest": None}
        targets = [item for item in drafts.current_figures(sid, mid, state) if _discarded(item)]
        if not targets:
            return {"items": [], "counts": {}, "applied": 0, "digest": None}
        rec = drafts._record(sid, mid)
        if not drafts._match(rec, state):
            raise WorkbenchError(WorkbenchCode.DOC_SOURCE_CHANGED)
        refs = recovery._reference_catalog(sid, rec, state)
        protection = recovery._startup_protection(sid, mid, rec)
        output, writes = [], []
        for item in targets:
            n = str(item["page"])
            new, status = _replacement(rec["sha256"], state["pages"][n], refs, item)
            if new is not None:
                decision = (
                    state.get("edits", {}).get(n, {}).get("figures", {}).get(item["figure_id"])
                )
                preserve = protection == "published" or bool(decision)
                if preserve and any(alt["revision"] == new["revision"] for alt in alternatives(sid, mid, item)):
                    status = "alternative_already_saved"
                else:
                    if preserve:
                        status = "recoverable_alternative"
                    writes.append((item, new, preserve))
            output.append(
                {
                    "page": item["page"],
                    "figure_id": item["figure_id"],
                    "status": status,
                    **(
                        {"message": figures.RECEIPT_ISSUES[status]}
                        if status in figures.RECEIPT_ISSUES
                        else {}
                    ),
                    "revision": item["revision"],
                    "receipt": (new or {}).get("recovered_receipt"),
                }
            )
        digest = drafts._digest([rec["revision"], state, output])
        if apply and digest != expected_digest:
            raise WorkbenchError(WorkbenchCode.REVISION_CONFLICT)
        if apply and protection == "material_busy":
            return {"items": output, "counts": {}, "applied": 0, "digest": digest}
        applied = 0
        if apply:
            for old, new, preserve in writes:
                if preserve:
                    if alternate(sid, mid, old, save=new):
                        applied += 1
                elif figures.write_result(sid, mid, new, expected_revision=old["revision"]):
                    applied += 1
        return {
            "items": output,
            "counts": dict(Counter(r["status"] for r in output)),
            "applied": applied,
            "digest": digest,
        }


def alternatives(sid, mid, item):
    from deeptutor.subjects import courseware_figure_candidates
    return courseware_figure_candidates.current(sid, mid, item)


def alternate(sid, mid, item, *, save=None):
    from deeptutor.subjects import courseware_figure_candidates
    if save is not None:
        return courseware_figure_candidates.save(sid, mid, item, save)
    return next(iter(alternatives(sid, mid, item)), {})


if __name__ == "__main__":
    import argparse
    import json

    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("subject_id")
    cli.add_argument("material_id")
    cli.add_argument("--apply", action="store_true")
    cli.add_argument("--digest")
    args = cli.parse_args()
    result = replay(
        args.subject_id, args.material_id, apply=args.apply, expected_digest=args.digest
    )
    print(json.dumps(result, ensure_ascii=False))
