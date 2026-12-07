"""Guarded first publication of eligible text and a retrieval generation.

The effective-text resolver remains the only source of truth.  This module
publishes an explicit immutable text revision only when *all* of the following
hold at the final transaction boundary:

* the material record and source bytes still match;
* no matching manual/automatic pointer exists yet;
* the caller is the active upload/index coordination job and has not been
  cancelled;
* at least one physical unit passes the shared C03 fact gate.

When existing effective text exists, the new parse is left as a candidate and
the existing text is never overwritten.  A partial result writes only eligible
blocks and records every omitted unit (with a stable reason) in the current
generation's ``publication.json`` artifact.
"""

from __future__ import annotations

import hashlib
import json
import logging
from pathlib import Path
from typing import Any, Callable, Mapping, Sequence
import uuid

from deeptutor.subjects import material_catalog, material_reader, material_text
from deeptutor.subjects.learning import contracts, pipeline_runs, quality_policy
from deeptutor.subjects.learning.generations import (
    GenerationPublisher,
    RepositoryRevisionConflict,
)
from deeptutor.subjects.workbench_contracts import utc_now
from deeptutor.subjects.workbench_errors import WorkbenchError

logger = logging.getLogger(__name__)

POLICY_REVISION = "initial-publication-v1"
ARTIFACT_NAME = "publication.json"
_TEXTUAL_SUFFIXES = frozenset({".txt", ".text", ".md", ".markdown", ".rst"})


def _sha(value: Mapping[str, Any]) -> str:
    body = json.dumps(
        value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), default=str
    ).encode("utf-8")
    return hashlib.sha256(body).hexdigest()


def _unit_id(material_id: str, *, page: int | None, slide: int | None) -> str:
    if page is not None:
        return f"{material_id}|page:{page}"
    if slide is not None:
        return f"{material_id}|slide:{slide}"
    return f"{material_id}|text"


def _code_for(row: Mapping[str, Any]) -> str:
    quality = row.get("unit_quality") if isinstance(row.get("unit_quality"), Mapping) else {}
    for issue in quality.get("issues") or []:
        if isinstance(issue, Mapping) and issue.get("code"):
            return str(issue["code"])[:128]
    reason = str(row.get("reason") or "").strip()
    return reason[:128] if reason else "quality_not_eligible"


def _eligible(
    material_id: str,
    projection: Mapping[str, Any],
    *,
    subject_id: str | None = None,
    record: Mapping[str, Any] | None = None,
) -> tuple[list[dict[str, Any]], list[str], list[dict[str, Any]]]:
    """Return eligible blocks, eligible unit ids and omitted unit records.

    The optional subject/record pair enables the narrow P0-A PDF fragment
    selection. Existing callers that only have a projection keep the old page
    gate exactly.
    """

    blocks = [dict(row) for row in projection.get("blocks") or [] if isinstance(row, Mapping)]
    selection = {}
    if subject_id and record and Path(str(record.get("filename") or "")).suffix.lower() == ".pdf":
        from deeptutor.subjects import document_block_selection

        selection = document_block_selection.select(subject_id, record, projection)
    if projection.get("managed_signal_publication"):
        # Coverage belongs to the lesson task, not to a synthetic PDF page.
        # A partial version is only reachable through explicit publication and
        # the separate partial-index authorization in the manual build.
        if projection.get("current") and blocks:
            return blocks, [_unit_id(material_id, page=None, slide=None)], []
        return [], [], [{"unit_id": _unit_id(material_id, page=None, slide=None),
                        "code": "lesson_signals_changed", "page": None, "slide": None}]
    pages = [dict(row) for row in projection.get("quality_pages") or [] if isinstance(row, Mapping)]
    if not pages:
        quality = str(projection.get("quality") or "")
        # Only native unpaginated text has a known logical source without
        # physical page quality. Legacy parser output is not a proof of coverage.
        native = projection.get("parser_signature") == "builtin-plain-text-v1"
        accepted = native and quality in {"complete", "pass"} and all(
            block.get("quality_status") not in {"unknown", "needs_review", "error", "failed"}
            for block in blocks
        )
        if accepted and blocks:
            return (
                blocks,
                [_unit_id(material_id, page=None, slide=None)],
                [],
            )
        code = str(projection.get("quality_reason") or "quality_not_eligible")[:128]
        return (
            [],
            [],
            [
                {
                    "unit_id": _unit_id(material_id, page=None, slide=None),
                    "code": code,
                    "page": None,
                    "slide": None,
                }
            ],
        )

    eligible_keys: set[tuple[str, int]] = set()
    eligible_units: list[str] = []
    omitted: list[dict[str, Any]] = []
    physical = quality_policy.physical_quality_map(pages)
    selection_blocks = {
        page: [dict(row) for row in item.get("blocks") or []]
        for page, item in selection.items()
    }
    for row in pages:
        page = row.get("page") if type(row.get("page")) is int else None
        slide = row.get("slide") if type(row.get("slide")) is int else None
        if page is None and slide is None:
            continue
        key = ("page", page) if page is not None else ("slide", slide)
        unit_id = _unit_id(material_id, page=page, slide=slide)
        unit = physical.get(key, {})
        if page is not None and page in selection:
            eligible_keys.add(key)
            eligible_units.append(unit_id)
        elif contracts.is_fact_eligible(unit):
            eligible_keys.add(key)
            eligible_units.append(unit_id)
        else:
            omitted.append(
                {
                    "unit_id": unit_id,
                    "code": _code_for(row),
                    "page": page,
                    "slide": slide,
                }
            )
    selected: list[dict[str, Any]] = []
    emitted_selection_pages: set[int] = set()
    for block in blocks:
        page = block.get("page") if type(block.get("page")) is int else None
        slide = block.get("slide") if type(block.get("slide")) is int else None
        key = ("page", page) if page is not None else (("slide", slide) if slide is not None else None)
        if key is not None and key[0] == "page" and key[1] in selection:
            if page not in emitted_selection_pages:
                selected.extend(selection_blocks.get(page, []))
                emitted_selection_pages.add(page)
            continue
        if key is not None and key in eligible_keys:
            selected.append(block)
        else:
            unit_id = _unit_id(material_id, page=page, slide=slide)
            omitted.append(
                {
                    "unit_id": unit_id,
                    "code": "unlocated_or_ineligible_block",
                    "page": page,
                    "slide": slide,
                }
            )
    for page in sorted(set(selection) - emitted_selection_pages):
        selected.extend(selection_blocks.get(page, []))
    # Deduplicate omitted units by unit id; the first stable reason wins.
    deduped: list[dict[str, Any]] = []
    seen: set[str] = set()
    for row in omitted:
        if row["unit_id"] in seen:
            continue
        seen.add(row["unit_id"])
        deduped.append(row)
    return selected, eligible_units, deduped


def _origin(projection: Mapping[str, Any], record: Mapping[str, Any]) -> str:
    suffix = Path(str(record.get("filename") or "")).suffix.lower()
    if suffix in _TEXTUAL_SUFFIXES:
        return "plain_text"
    if projection.get("derived"):
        return "ocr"
    return "parser"


def _existing_text_state(subject_id: str, material_id: str, record: Mapping[str, Any]) -> dict[str, Any]:
    pointer = material_text.read_state(subject_id)["materials"].get(material_id)
    effective = material_text.resolve_material_text(
        subject_id, material_id, record=record
    )
    if record.get("representation") == "lecture_signals":
        # The lesson publisher already committed an immutable body + sidecar.
        # A retrieval build must not invent a second text version after its
        # source manifest was frozen.
        return {"explicit": True, "manual": False, "effective": effective}
    if pointer is None:
        return {"explicit": False, "manual": False, "effective": effective}
    matched = (
        str(pointer.get("material_revision") or "") == str(record.get("revision") or "")
        and str(pointer.get("source_sha256") or "") == str(record.get("sha256") or "")
    )
    if not matched:
        return {"explicit": False, "manual": False, "effective": effective}
    return {
        "explicit": True,
        "manual": bool(effective.get("user_edited")),
        "effective": effective,
    }


def _generation_payload(
    subject_id: str,
    materials: Sequence[Mapping[str, Any]],
    *,
    created_at: str,
) -> tuple[dict[str, Any], dict[str, Any]]:
    publisher = _publisher(subject_id)
    current = publisher.current()
    existing = current["generation"] if current is not None else None
    manifest: dict[str, str] = dict((existing or {}).get("effective_text_manifest") or {})
    eligible_units = list((existing or {}).get("eligible_units") or [])
    omitted_units = list((existing or {}).get("omitted_units") or [])
    prior_materials: dict[str, Any] = {}
    if existing is not None:
        try:
            prior_path = publisher._artifact_path(
                str(existing["generation_id"]), ARTIFACT_NAME
            )
            prior_payload = json.loads(prior_path.read_text(encoding="utf-8"))
            raw_prior = prior_payload.get("materials")
            if isinstance(raw_prior, dict):
                prior_materials = {
                    str(key): dict(value)
                    for key, value in raw_prior.items()
                    if isinstance(value, dict)
                }
        except Exception:
            prior_materials = {}
    target_ids = {str(row["material_id"]) for row in materials}
    eligible_units = [
        value for value in eligible_units
        if not any(value.startswith(f"{mid}|") for mid in target_ids)
    ]
    omitted_units = [
        value for value in omitted_units
        if not any(value.startswith(f"{mid}|") for mid in target_ids)
    ]
    records, subject_revision, _legacy = material_catalog.effective_materials(
        subject_id, include_deleted=False
    )
    current_records = {str(row["material_id"]): row for row in records}
    retained = set()
    for mid, revision in list(manifest.items()):
        record = current_records.get(mid)
        prior = prior_materials.get(mid)
        if mid in target_ids or record is None or prior is None:
            continue
        identity = material_text.current_text_identity(subject_id, mid, record=record)
        if (identity["status"] == "available" and identity["text_revision"] == revision
                and prior.get("text_revision") == revision
                and prior.get("material_revision") == record.get("revision")
                and prior.get("source_sha256") == record.get("sha256")):
            retained.add(mid)
    manifest = {mid: revision for mid, revision in manifest.items() if mid in retained}
    eligible_units = [unit for unit in eligible_units if unit.split("|", 1)[0] in retained]
    omitted_units = [unit for unit in omitted_units if unit.split("|", 1)[0] in retained]
    prior_materials = {mid: row for mid, row in prior_materials.items() if mid in retained}
    for row in materials:
        material_id = str(row["material_id"])
        if row.get("text_revision"):
            manifest[material_id] = str(row["text_revision"])
        eligible_units.extend(row["eligible_units"])
        omitted_units.extend(
            f"{item['unit_id']}|{item['code']}" for item in row["omitted_units"]
        )
    eligible_units = list(dict.fromkeys(eligible_units))[:20_000]
    omitted_units = list(dict.fromkeys(omitted_units))[:20_000]
    # A unit that became ineligible must not remain in the eligible whitelist.
    omitted_bases = {value.rsplit("|", 1)[0] for value in omitted_units}
    eligible_units = [value for value in eligible_units if value not in omitted_bases]
    if not manifest:
        raise ValueError("generation manifest cannot be empty")
    index_signature = "material-text-v1:" + _sha(
        {"manifest": manifest, "eligible": eligible_units, "omitted": omitted_units}
    )
    artifact = {
        "schema_version": 1,
        "policy_revision": POLICY_REVISION,
        "subject_revision": subject_revision,
        "materials": {
            **{
                key: value
                for key, value in prior_materials.items()
                if key not in target_ids
            },
            **{
                str(row["material_id"]): {
                    "material_id": str(row["material_id"]),
                    "text_revision": row.get("text_revision"),
                    "source_sha256": str(row["source_sha256"]),
                    "material_revision": str(row["material_revision"]),
                    "eligible_units": list(row["eligible_units"]),
                    "omitted_units": [dict(item) for item in row["omitted_units"]],
                    "auto_published": bool(row.get("auto_published")),
                    "candidate_only": bool(row.get("candidate_only")),
                    "reason": row.get("reason"),
                }
                for row in materials
            },
        },
    }
    artifact_body = json.dumps(
        artifact, ensure_ascii=False, sort_keys=True, separators=(",", ":")
    ).encode("utf-8")
    generation_seed = {
        "created_at": created_at,
        "subject_revision": subject_revision,
        "manifest": manifest,
        "eligible": eligible_units,
        "omitted": omitted_units,
        "artifact": hashlib.sha256(artifact_body).hexdigest(),
    }
    generation_id = "gen_" + hashlib.sha256(
        json.dumps(generation_seed, sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).hexdigest()[:32]
    generation = contracts.validate_generation(
        {
            "generation_id": generation_id,
            "subject_revision": str(subject_revision),
            "effective_text_manifest": manifest,
            "index_signature": index_signature[:512],
            "eligible_units": eligible_units,
            "omitted_units": omitted_units,
            "artifact_refs": [
                {
                    "name": ARTIFACT_NAME,
                    "sha256": hashlib.sha256(artifact_body).hexdigest(),
                    "size_bytes": len(artifact_body),
                }
            ],
            "created_at": created_at,
        }
    )
    return generation, {"artifact": artifact, "body": artifact_body, "publisher": publisher, "current": current}


def _publisher(subject_id: str) -> GenerationPublisher:
    from deeptutor.services.path_service import get_path_service

    service = get_path_service()
    return GenerationPublisher.for_path_service(
        service,
        owner_scope=pipeline_runs.owner_scope_for(service),
        subject_id=subject_id,
    )


def _source_unchanged(subject_id: str, row: Mapping[str, Any]) -> bool:
    try:
        current, _catalog, _legacy = material_catalog.find_material(
            subject_id, str(row["material_id"])
        )
        return (
            not current.get("deleted")
            and str(current.get("revision") or "") == str(row["material_revision"])
            and str(current.get("sha256") or "") == str(row["source_sha256"])
        )
    except Exception:
        return False


def _publish_generation_locked(
    subject_id: str,
    materials: Sequence[Mapping[str, Any]],
    *,
    created_at: str,
    cancel: Callable[[], bool] | None,
) -> dict[str, Any]:
    if cancel is not None and cancel():
        return {"generation_id": None, "error": "cancelled"}
    generation, context = _generation_payload(subject_id, materials, created_at=created_at)
    publisher: GenerationPublisher = context["publisher"]
    current = context["current"]
    if cancel is not None and cancel():
        return {"generation_id": None, "error": "cancelled"}
    verified_materials = [row for row in materials if row.get("text_revision")]
    if any(not _source_unchanged(subject_id, row) for row in verified_materials):
        return {"generation_id": None, "error": "source_changed"}
    for row in verified_materials:
        identity = material_text.current_text_identity(subject_id, str(row["material_id"]))
        if (
            identity["status"] != "available"
            or str(identity["text_revision"]) != str(row["text_revision"])
        ):
            return {"generation_id": None, "error": "text_changed"}
    if current is not None:
        current_generation = current["generation"]
        if (
            current_generation["effective_text_manifest"] == generation["effective_text_manifest"]
            and current_generation["eligible_units"] == generation["eligible_units"]
            and current_generation["omitted_units"] == generation["omitted_units"]
            and current_generation["artifact_refs"] == generation["artifact_refs"]
        ):
            return {
                "generation_id": current_generation["generation_id"],
                "pointer_revision": current["pointer_revision"],
                "reused": True,
            }
    try:
        publisher.stage(generation, {ARTIFACT_NAME: context["body"]})
    except Exception:
        logger.warning("Could not stage initial retrieval generation", exc_info=True)
        return {"generation_id": None, "error": "stage_failed"}
    if cancel is not None and cancel():
        return {"generation_id": generation["generation_id"], "error": "cancelled_after_stage"}
    if any(not _source_unchanged(subject_id, row) for row in verified_materials):
        return {"generation_id": generation["generation_id"], "error": "source_changed_after_stage"}
    for row in verified_materials:
        identity = material_text.current_text_identity(subject_id, str(row["material_id"]))
        if (
            identity["status"] != "available"
            or str(identity["text_revision"]) != str(row["text_revision"])
        ):
            return {"generation_id": generation["generation_id"], "error": "text_changed_after_stage"}
    try:
        published = publisher.publish(
            generation["generation_id"],
            expected_revision=str(current["pointer_revision"]) if current is not None else "new",
            request_id=str(uuid.uuid4()),
        )
    except RepositoryRevisionConflict:
        return {"generation_id": generation["generation_id"], "error": "generation_conflict"}
    except Exception:
        logger.warning("Could not publish initial retrieval generation", exc_info=True)
        return {"generation_id": generation["generation_id"], "error": "publish_failed"}
    return {
        "generation_id": published["generation_id"],
        "pointer_revision": published["pointer_revision"],
        "reused": False,
    }


def _publish_generation(subject_id, materials, *, created_at, cancel):
    if cancel is not None and cancel():
        return {"generation_id": None, "error": "cancelled"}
    # The same short subject transaction as text adoption/edit/delete: version
    # checks and pointer commit must not straddle a concurrent text edit.
    with material_text._transaction(subject_id):
        return _publish_generation_locked(subject_id, materials, created_at=created_at, cancel=cancel)


def publish_after_preparation(
    subject_id: str,
    material_ids: Sequence[str],
    *,
    job_id: str,
    auto_publish: bool,
    cancel: Callable[[], bool] | None = None,
) -> dict[str, Any]:
    """Publish only eligible first text; leave all other text as a candidate."""

    rows: list[dict[str, Any]] = []
    any_adopted = False
    review = False
    blocked = False
    failed = False
    for material_id in sorted({str(item) for item in material_ids if str(item)}):
        record, _catalog, _legacy = material_catalog.find_material(subject_id, material_id)
        if record.get("deleted"):
            failed = True
            rows.append({"material_id": material_id, "status": "failed", "reason": "source_deleted"})
            continue
        if cancel is not None and cancel():
            review = True
            rows.append(
                {
                    "material_id": material_id,
                    "status": "cancelled",
                    "reason": "cancelled_before_publish",
                    "source_sha256": str(record.get("sha256") or ""),
                    "material_revision": str(record.get("revision") or ""),
                    "eligible_units": [],
                    "omitted_units": [],
                }
            )
            continue
        material_revision = str(record.get("revision") or "")
        source_sha = str(record.get("sha256") or "")
        projection = material_reader.source_blocks(subject_id, material_id)
        if projection.get("status") != "available" or not projection.get("blocks"):
            blocked = True
            rows.append(
                {
                    "material_id": material_id,
                    "status": "blocked_configuration",
                    "reason": str(projection.get("quality_reason") or "source_unavailable"),
                    "source_sha256": source_sha,
                    "material_revision": material_revision,
                }
            )
            continue
        existing = _existing_text_state(subject_id, material_id, record)
        selected, eligible_units, omitted_units = _eligible(
            material_id, projection, subject_id=subject_id, record=record
        )
        if existing["explicit"]:
            effective = existing["effective"]
            text_revision = str(effective["text_revision"])
            # Admission metadata must describe the pinned text, never the
            # newly parsed candidate. A retry may reuse identical content;
            # changed parser text still needs explicit adoption.
            prior = read_publication(subject_id, material_id)
            candidate_changed = (
                [material_text._auto_block(block) for block in selected] != effective["blocks"]
                or projection.get("parser_signature") != effective.get("parser_signature")
            )
            if prior is not None and str(prior.get("text_revision")) == text_revision:
                eligible_units = list(prior.get("eligible_units") or [])
                omitted_units = [dict(item) for item in prior.get("omitted_units") or []]
            else:
                eligible_units = list(dict.fromkeys(
                    _unit_id(material_id, page=block.get("page"), slide=block.get("slide"))
                    for block in effective["blocks"]
                ))
                omitted_units = []
            if existing["manual"]:
                status = "manual_preserved"
                auto_published = False
                candidate_only = True
                review = True
                omitted_units = []
            elif candidate_changed:
                status = "candidate_only"
                auto_published = False
                candidate_only = True
                review = True
            else:
                # This pointer was written by the same initial-publication
                # policy. A retry must not reclassify it as a pending candidate.
                status = "already_published"
                auto_published = True
                candidate_only = False
                any_adopted = True
        elif not auto_publish or material_text.needs_textbook_confirmation(record, projection):
            effective = existing["effective"]
            text_revision = str(effective["text_revision"])
            status = "candidate_only"
            auto_published = False
            candidate_only = True
            review = True
        elif not selected:
            review = True
            rows.append(
                {
                    "material_id": material_id,
                    "status": "awaiting_review",
                    "reason": "no_eligible_units",
                    "source_sha256": source_sha,
                    "material_revision": material_revision,
                    "eligible_units": [],
                    "omitted_units": omitted_units,
                }
            )
            continue
        else:
            try:
                auto_blocks = [material_text._auto_block(row) for row in selected]
                published = material_text.publish_initial_text(
                    subject_id,
                    material_id,
                    blocks=auto_blocks,
                    parser_signature=projection.get("parser_signature"),
                    origin=_origin(projection, record),
                    quality_signature=str(projection.get("quality_signature") or ""),
                    request_id=str(uuid.uuid4()),
                    expected_material_revision=material_revision,
                    expected_source_sha256=source_sha,
                    cancel=cancel,
                )
            except WorkbenchError as exc:
                failed = True
                rows.append(
                    {
                        "material_id": material_id,
                        "status": "failed",
                        "reason": str(getattr(exc, "code", "") or "publication_failed")[:128],
                        "source_sha256": source_sha,
                        "material_revision": material_revision,
                        "eligible_units": [],
                        "omitted_units": omitted_units,
                    }
                )
                continue
            except Exception:
                logger.warning("Initial text publication failed", exc_info=True)
                failed = True
                rows.append(
                    {
                        "material_id": material_id,
                        "status": "failed",
                        "reason": "publication_failed",
                        "source_sha256": source_sha,
                        "material_revision": material_revision,
                        "eligible_units": [],
                        "omitted_units": omitted_units,
                    }
                )
                continue
            text_revision = (
                str(published["text_revision"])
                if published.get("text_revision") is not None
                else None
            )
            reason = str(published.get("reason") or "")
            if reason == "cancelled":
                review = True
                status = "cancelled"
                candidate_only = True
                auto_published = False
                rows.append(
                    {
                        "material_id": material_id,
                        "status": "cancelled",
                        "reason": "cancelled_before_publish",
                        "source_sha256": source_sha,
                        "material_revision": material_revision,
                        "text_revision": None,
                        "eligible_units": [],
                        "omitted_units": omitted_units,
                    }
                )
                continue
            if reason == "already_published":
                auto_published = True
            else:
                auto_published = bool(published["adopted"])
            any_adopted = any_adopted or auto_published
            candidate_only = not auto_published
            status = "published" if auto_published else (reason or "candidate")
            if reason == "manual_preserved":
                eligible_units = [_unit_id(material_id, page=None, slide=None)]
                omitted_units = []
            if not auto_published:
                review = True
            if cancel is not None and cancel():
                review = True
                status = "cancelled"
        rows.append(
            {
                "material_id": material_id,
                "status": status,
                "source_sha256": source_sha,
                "material_revision": material_revision,
                "text_revision": text_revision,
                "eligible_units": eligible_units,
                "omitted_units": omitted_units,
                "auto_published": auto_published,
                "candidate_only": candidate_only,
                "reason": (
                    None
                    if status == "published"
                    else status
                    if status in {"manual_preserved", "already_published", "candidate_only"}
                    else None
                ),
                "parser_signature": projection.get("parser_signature"),
            }
        )
    for row in rows:
        row.setdefault("source_sha256", "")
        row.setdefault("material_revision", "")
        row.setdefault("eligible_units", [])
        row.setdefault("omitted_units", [])
        if not row.get("text_revision") and not row["omitted_units"]:
            row["omitted_units"] = [{"unit_id": _unit_id(row["material_id"], page=None, slide=None),
                                     "code": row.get("reason") or "source_unavailable", "page": None, "slide": None}]
        if not row.get("text_revision"):
            row["candidate_only"] = True
    publishable = [row for row in rows if row.get("text_revision")]
    generation_result: dict[str, Any] = {"generation_id": None, "error": "no_material"}
    if publishable:
        if cancel is not None and cancel():
            generation_result = {"generation_id": None, "error": "cancelled"}
        else:
            generation_result = _publish_generation(
                subject_id,
                rows,
                created_at=utc_now(),
                cancel=cancel,
            )
    update_ok = generation_result.get("error") is None
    if not update_ok:
        if generation_result.get("error") in {
            "source_changed",
            "source_changed_after_stage",
            "text_changed",
            "text_changed_after_stage",
        }:
            failed = True
        elif generation_result.get("error") == "cancelled":
            review = True
        else:
            failed = bool(publishable) or failed
    if failed:
        status = "failed"
    elif blocked:
        status = "blocked_configuration"
    elif review:
        status = "awaiting_review"
    elif any_adopted:
        status = "published"
    else:
        status = "candidate_only"
    return {
        "status": status,
        "adopted": any_adopted,
        "candidate_only": any(row.get("candidate_only") for row in rows),
        "generation_id": generation_result.get("generation_id"),
        "generation_error": generation_result.get("error"),
        "update_status": "completed" if update_ok else "failed",
        "materials": rows,
        "text_revisions": {
            str(row["material_id"]): str(row["text_revision"])
            for row in publishable
            if row.get("text_revision")
        },
        "eligible_units": [
            unit for row in publishable for unit in row.get("eligible_units") or []
        ],
        "omitted_units": [
            item for row in rows for item in row.get("omitted_units") or []
        ],
        "policy_revision": POLICY_REVISION,
    }


def read_publication(subject_id: str, material_id: str) -> dict[str, Any] | None:
    return read_publications(subject_id, [material_id])[material_id]


def read_publications(subject_id: str, material_ids: list[str]) -> dict[str, Any]:
    """Resolve rows for a single visible page against the same published generation."""
    results = dict.fromkeys(material_ids)
    if not material_ids:
        return results
    artifact = read_generation_artifact(subject_id)
    if not artifact:
        return results
    published = artifact["publication"].get("materials") or {}
    relevant = {key for key in material_ids if isinstance(published.get(key), dict)}
    if not relevant:
        return results
    records, _, _ = material_catalog.effective_materials(subject_id, include_deleted=True)
    by_id = {record["material_id"]: record for record in records if record["material_id"] in relevant}
    for key in relevant:
        results[key] = _publication_view(subject_id, key, published[key], artifact, by_id.get(key))
    return results


def _publication_view(subject_id, material_id, row, artifact, record):
    result = {
        **row,
        "generation_id": artifact["generation"]["generation_id"],
        "pointer_revision": artifact["pointer_revision"],
    }
    try:
        if not record:
            return {**result, "current": False}
        identity = material_text.current_text_identity(subject_id, material_id, record=record)
        result["current"] = bool(
            not record.get("deleted") and identity["status"] == "available"
            and identity["text_revision"] == result.get("text_revision")
            and record.get("revision") == result.get("material_revision")
            and record.get("sha256") == result.get("source_sha256")
        )
    except Exception:
        result["current"] = False
    return result


def read_generation_artifact(subject_id: str) -> dict[str, Any] | None:
    publisher = _publisher(subject_id)
    current = publisher.current()
    if current is None:
        return None
    generation_id = str(current["generation"]["generation_id"])
    path = publisher._artifact_path(generation_id, ARTIFACT_NAME)
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return None
    return {
        "generation": current["generation"],
        "publication": payload,
        "pointer_revision": current["pointer_revision"],
    }


__all__ = [
    "ARTIFACT_NAME",
    "POLICY_REVISION",
    "publish_after_preparation",
    "read_generation_artifact",
    "read_publication",
    "read_publications",
]
