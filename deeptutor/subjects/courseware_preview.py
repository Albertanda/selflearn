"""Small read projections, pinned to the authoritative current draft revision."""

from deeptutor.subjects import courseware_drafts as drafts
from deeptutor.subjects.workbench_errors import WorkbenchCode, WorkbenchError

PAGE_SIZE = 10


def continuous_readings(row, source):
    """A complete same-page alternative, kept separate from the selected draft's gap."""
    if not source or not any(r.get("kind") == "image" for r in row.get("reading_regions", [])):
        return []
    identifiers = []
    for cid, candidate in row.get("candidates", {}).items():
        proof = candidate.get("evidence") or {}
        text = candidate.get("text", "")
        if (
            cid != row.get("selected")
            and candidate.get("method") == "reference_reading"
            and proof.get("source_sha256") == source and proof.get("page") == row["page"]
            and row.get("slide_id") and proof.get("slide_id") == row["slide_id"]
            and proof.get("pdf_sha256") and proof.get("artifact_sha256")
            and not proof.get("bbox") and text.strip() and text != row.get("text")
            and len([p for p in text.split("\n\n") if p.strip()]) >= 2
        ):
            identifiers.append(cid)
    return identifiers


def page_window(snap, offset, pending_only):
    rows = [p for p in snap["pages"] if not pending_only or p["issues"]]
    last_offset = max(0, (len(rows) - 1) // PAGE_SIZE * PAGE_SIZE)
    offset = min(offset, last_offset)
    fields = (
        "page",
        "slide_id",
        "status",
        "text",
        "selected",
        "issues",
        "notices",
        "reading_regions",
    )
    return {
        "revision": snap["revision"],
        "offset": offset,
        "pages": [
            {**{k: p[k] for k in fields if k in p},
             "continuous_readings": continuous_readings(p, snap.get("source_sha256"))}
            for p in rows[offset : offset + PAGE_SIZE]
        ],
    }


def summary(snap, *, include_window=False, offset=0, pending_only=False):
    if not snap["available"]:
        return {"available": False, "pages": [], "pending_count": 0, "total_pages": 0}
    rows = snap["pages"]
    result = {
        **{
            key: snap.get(key)
            for key in (
                "available",
                "revision",
                "total_pages",
                "presentation",
                "layout_reference",
                "comparison_reference",
                "preparation_error",
                "published_revision",
            )
        },
        "has_unlocated_manual": bool(snap.get("unlocated_manual")),
        "pending_count": sum(bool(row["issues"]) for row in rows),
        "pages": [{"page": row["page"], "pending": bool(row["issues"])} for row in rows],
        "gap_pages": [
            p["page"]
            for p in rows
            if set(p["issues"])
            & {
                "coverage_gap",
                "formula_region_gap",
                "missing_text",
                "missing_page_transcript",
                "invalid_page_receipt",
                "unreadable_content",
                "damaged_text_layer",
                "unreadable_text",
                "figure_partial",
            }
        ],
        "critical_pages": [
            p["page"]
            for p in rows
            if "symbol_conflict" in p["issues"]
            and any(
                d.get("code") != "native_formula_unlocated"
                and (d.get("candidate_span") or d.get("transcript_span") or d.get("bbox"))
                for d in p["differences"]
            )
        ],
        "layout_pages": [p["page"] for p in rows if "layout_needs_review" in p.get("notices", [])],
    }
    if include_window:
        result["initial_window"] = page_window(snap, offset, pending_only)
    return result


def current(subject_id, material_id, revision):
    # A material's hash alone does not identify edits, external readings, publication
    # or the layout reference. Use the same revision as the edit/confirm transaction.
    snap = drafts.view(subject_id, material_id)
    if not snap.get("available") or revision != snap["revision"]:
        raise WorkbenchError(WorkbenchCode.REVISION_CONFLICT, detail="课件草稿已更新，请重新载入。")
    return snap


def details(snap, page):
    if not 1 <= page <= len(snap["pages"]):
        raise WorkbenchError(WorkbenchCode.INVALID_INPUT, detail="页码超出草稿范围。")
    row = snap["pages"][page - 1]
    return {
        **{
            k: row[k]
            for k in (
                "page",
                "selected",
                "differences",
                "candidates",
                "coverage_regions",
                "figures",
                "figure_edits",
                "receipt_recovery",
            )
        },
        "revision": snap["revision"],
        "semantic_issues": row.get("semantic_issues", []),
        "content_regions": row.get("content_regions", []),
    }
