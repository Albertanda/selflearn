"""Resolve immutable, material-bound PDF page candidates without changing the active text."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Mapping, Sequence
import hashlib
import json
from pathlib import Path
from typing import Any

from deeptutor.subjects import (
    document_recognition,
    document_state,
    material_reader,
    material_text,
    page_reprocess_state,
    source_ocr,
    workbench_jobs,
)
from deeptutor.subjects.learning import quality_policy
from deeptutor.subjects.workbench_errors import WorkbenchError


def _digest(value: Any) -> str:
    return hashlib.sha256(
        json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()


def _content(blocks):
    return [row["text"] for row in blocks]


def _current_version(unit: Mapping[str, Any]) -> dict[str, Any]:
    blocks = (
        unit.get("review_blocks") or unit.get("current_blocks") or unit.get("parse_blocks") or []
    )
    return {
        key: unit.get(key)
        for key in ("origin", "published", "review_state", "parse_revision", "text")
    } | {
        "blocks_digest": _digest(blocks),
    }


def _candidate(
    subject_id,
    record,
    page,
    kind,
    generation,
    artifact_sha,
    blocks,
    *,
    job=None,
    quality="needs_review",
    reason=None,
    risk="warning",
    document_review=False,
):
    blocks_sha = _digest(blocks)
    identity = [
        subject_id,
        record["material_id"],
        record["revision"],
        record["sha256"],
        page,
        kind,
        generation,
        artifact_sha,
        blocks_sha,
    ]
    return {
        "candidate_id": "cand_" + _digest(identity)[:32],
        "material_id": record["material_id"],
        "source_sha256": record["sha256"],
        "page": page,
        "source_kind": kind,
        "generation": generation,
        "artifact_sha256": artifact_sha,
        "blocks_sha256": blocks_sha,
        "blocks": blocks,
        "text": "\n\n".join(_content(blocks)),
        "quality": quality,
        "reason": reason,
        "review_required": True,
        "risk": risk,
        "document_review": document_review,
        "source_status": "verified" if job else "historical",
        "historical": job is None,
        "created_at": job.get("created_at") if job else None,
    }


def _material_jobs(subject_id, record):
    return [
        j
        for j in workbench_jobs.list_job_records(subject_id)
        if j.get("kind") in {"document_parse", "document_visual", "page_reprocess"}
        and (j.get("metadata") or {}).get("material_id") == record["material_id"]
        and (
            not j.get("source_set")
            or any(
                ref.get("material_id") == record["material_id"]
                and ref.get("sha256") == record["sha256"]
                and ref.get("material_revision") == record["revision"]
                for ref in j["source_set"]
            )
        )
    ]


def _bound_artifacts(subject_id, record, artifacts, jobs, unavailable):
    receipts = defaultdict(list)
    attempted_pages = set()
    for job in jobs:
        if job["kind"] != "page_reprocess":
            continue
        meta = job["metadata"]
        if (
            meta.get("expected_source_sha") != record["sha256"]
            or meta.get("expected_material_revision") != record["revision"]
        ):
            continue
        attempted_pages.update(page_reprocess_state.pages(subject_id, job["job_id"], meta))
        if job["status"] != "completed":
            continue
        for result in page_reprocess_state.results(
            subject_id, job["job_id"], meta, committed_only=True
        ):
            if result.get("status") == "success":
                receipts[(result["page"], result.get("artifact_sha256"))].append((job, result))
                unavailable.add(result["page"])
    for a in artifacts:
        if a["status"] not in {"complete", "needs_review"}:
            continue
        page = a["page"]
        matches = receipts.get((page, a["artifact_sha256"]), [])
        job = next(
            (
                j
                for j, r in matches
                if not r.get("blocks_sha256") or r["blocks_sha256"] == a["blocks_sha256"]
            ),
            None,
        )
        # A successful current-material cache hit may legitimately refer to bytes
        # produced by a different material. A content hash alone has no ownership.
        if job is None and a.get("material_id") is None:
            unavailable.add(page)
        if job is None and (
            page in attempted_pages or a.get("material_id") != record["material_id"]
        ):
            continue
        if any(b.get("page_idx") != page - 1 for b in a["blocks"]):
            continue
        yield job, a


def _latest(versions):
    ranked = [(workbench_jobs.job_sort_key(job)[:-1] if job else None, item) for job, item in versions]
    latest = max((rank for rank, _ in ranked if rank is not None), default=None)
    return (next(item for rank, item in ranked if rank == latest),
            [item for rank, item in ranked if rank is None or rank == latest])


def material_ocr_overrides(subject_id, record, source, source_sha):
    """Use the same successful, owned generations for the legacy read projection."""
    if source_sha != record["sha256"]:
        return []
    artifacts = source_ocr.load_pdf_page_artifact_versions(source, full_sha=source_sha)
    if not artifacts:
        return []
    grouped = defaultdict(list)
    jobs = [j for j in _material_jobs(subject_id, record) if not j["metadata"].get("candidate_only")]
    for job, artifact in _bound_artifacts(subject_id, record, artifacts, jobs, set()):
        grouped[artifact["page"]].append((job, artifact))
    result = []
    for page in sorted(grouped):
        chosen, choices = _latest(grouped[page])
        if len({(a["artifact_sha256"], a["blocks_sha256"]) for a in choices}) == 1:
            result.append(chosen)
    return result


def _legacy_candidates(subject_id, record, artifacts, jobs, unavailable):
    for job, a in _bound_artifacts(subject_id, record, artifacts, jobs, unavailable):
        page = a["page"]
        blocks = material_reader._blocks_from_ir(a["text"], a["blocks"])
        if not blocks or any(b.get("page") != page for b in blocks):
            continue
        for block in blocks:
            block["id"] = f"pdfocr_p{page:04d}_{block['id']}"
            block["char_range"] = None
        measured = material_reader._page_quality_from_legacy_blocks(
            blocks, parser_signature=a["parser_signature"]
        )[0]
        risk = quality_policy.from_legacy_page(measured)["risk"]
        yield (
            job,
            _candidate(
                subject_id,
                record,
                page,
                "page_ocr",
                a["blocks_sha256"],
                a["artifact_sha256"],
                blocks,
                job=job,
                reason=measured["reason"] or a.get("reason"),
                risk="error" if risk == "error" else "warning",
            ),
        )


def _document_candidates(subject_id, record, job):
    meta = job["metadata"]
    revision = meta.get("candidate_parse_revision")
    if (
        job["status"] != "completed"
        or not revision
        or meta.get("expected_source_sha256") != record["sha256"]
        or meta.get("expected_material_revision") != record["revision"]
    ):
        return
    try:
        doc = document_state.read_parse_revision(subject_id, record["material_id"], revision)
        if (
            doc["source_sha256"] != record["sha256"]
            or doc["material_revision"] != record["revision"]
            or doc["artifact_sha256"] != meta.get("candidate_artifact_sha256")
        ):
            return
        visual = doc["engine_request"]["engine"] == "vision" or job["kind"] == "document_visual"
        if visual:
            proof = document_state.read_visual_provenance(
                subject_id, record["material_id"], revision, doc
            )
            if not proof:
                return
            selected = {
                r["page"]
                for r in proof["targets"]
                if r.get("status") == "success" and not r.get("truncated")
            }
        else:
            selected = set(doc["original_pages"]) if meta.get("scope") == "pages" else None
    except document_state.DocumentStateError:
        return
    readable = {
        r["page"] for r in doc["coverage"]["units"] if r["state"] in {"recognized", "needs_review"}
    }
    blocks_by_page = defaultdict(list)
    for block in document_state.text_blocks(doc):
        if block["page"] not in readable:
            continue
        # Parser block numbers may have shifted relative to the untouched pages.
        # Keep the source ID but namespace the adopted block within its revision.
        stored = material_text._auto_block(block)
        stored["id"] = f"{revision}_{block['id']}"
        blocks_by_page[block["page"]].append(stored)
    required = set(document_recognition._review_required(doc))
    global_issues = [i for i in doc["issues"] if i["page"] is None and i["code"] in required]
    for row in quality_policy.annotate_recognition_pages(document_state.quality_pages(doc), doc):
        page = row.get("page")
        if not page or (selected is not None and page not in selected) or not blocks_by_page[page]:
            continue
        issues = [i for i in doc["issues"] if i["page"] == page and i["code"] in required]
        reason = next((i["code"] for i in global_issues or issues), row.get("reason"))
        yield (
            job,
            _candidate(
                subject_id,
                record,
                page,
                "document_visual" if visual else "document_parse",
                revision,
                doc["artifact_sha256"],
                blocks_by_page[page],
                job=job,
                reason=reason,
                quality=row.get("status"),
                risk="error" if issues else row.get("risk"),
                document_review=bool(global_issues),
            ),
        )


def candidates_for_units(
    subject_id: str, record: Mapping[str, Any], units: Sequence[Mapping[str, Any]], *, include_versions=False
) -> dict[int, dict]:
    if Path(str(record.get("filename") or "")).suffix.lower() != ".pdf":
        return {}
    try:
        source = material_reader.resolve_material_file(subject_id, record)
        if source_ocr._sha(source) != record["sha256"]:
            return {}
        artifacts = source_ocr.load_pdf_page_artifact_versions(source, full_sha=record["sha256"])
    except (WorkbenchError, OSError):
        return {}
    jobs = _material_jobs(subject_id, record)
    rows = defaultdict(list)
    unavailable: set[int] = set()
    for job, candidate in _legacy_candidates(subject_id, record, artifacts, jobs, unavailable):
        rows[candidate["page"]].append((job, candidate))
    for job in jobs:
        if job["kind"] != "page_reprocess":
            for pair in _document_candidates(subject_id, record, job):
                rows[pair[1]["page"]].append(pair)
    result = {}
    for unit in units:
        page = unit.get("page")
        versions = rows.get(page)
        if not versions and page in unavailable:
            result[page] = {"unavailable": True}
        if not versions or unit.get("review_state") == "excluded":
            continue
        # Rank completed jobs before comparing with the active text. Otherwise
        # adopting the latest result makes its predecessor reappear as "new".
        candidate, choices = _latest(versions)
        current = unit.get("review_blocks") or unit.get("current_blocks") or []
        if not unit.get("current_version", {}).get("published") and not unit.get("review_blocks"):
            current = []
        if len({_digest([_content(c["blocks"]), c["risk"], c["document_review"]]) for c in choices}) > 1:
            result[page] = {"candidate": candidate, "ambiguous": True}
        elif unit.get("selected_candidate_id") != candidate["candidate_id"] and _content(
            current
        ) != _content(candidate["blocks"]):
            result[page] = {"candidate": candidate, "ambiguous": False}
        if include_versions:
            result.setdefault(page, {})["versions"] = [item for _, item in versions]
    return result
