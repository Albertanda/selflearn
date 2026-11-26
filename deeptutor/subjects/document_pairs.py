"""DL-03 logical documents: one PDF/PPTX relation, independent of projects.

``material_presentation`` already owns "which materials belong to assignment
project X".  That relation answers a different question, so it is deliberately
not reused here.  A logical document freezes the two physical source identities
and points at one user-selected primary variant.

All reads are side-effect free.  Writes use the existing subject directory
transaction, an opaque collection revision, an entity revision, and persisted
request receipts for idempotent replay.
"""

from __future__ import annotations

from contextlib import contextmanager
import copy
from typing import Any, Mapping, Sequence

from deeptutor.subjects import document_pair_contracts as contracts
from deeptutor.subjects import (
    json_store,
    material_catalog,
    material_presentation,
    material_text,
    store,
    subject_operations,
)
from deeptutor.subjects.workbench_contracts import (
    new_id,
    new_revision,
    require_revision,
    require_uuid4,
    utc_now,
)
from deeptutor.subjects.workbench_errors import WorkbenchCode, WorkbenchError

REQUESTS_LIMIT = 500


def state_path(subject_id: str):
    return store.subject_data_path(subject_id, contracts.COLLECTION_NAME)


def _empty() -> dict:
    return {
        "schema_version": contracts.SCHEMA_VERSION,
        "revision": "dp_empty",
        "documents": [],
        "requests": {},
    }


def _error(code: WorkbenchCode, detail: str = "") -> WorkbenchError:
    return WorkbenchError(code, detail=detail)


def _validate_document(raw: Any, *, subject_id: str) -> dict:
    if not isinstance(raw, Mapping):
        raise _error(WorkbenchCode.STORAGE_ERROR, "document pair is not an object")
    document_id = str(raw.get("document_id") or "")
    if contracts.DOCUMENT_ID_RE.fullmatch(document_id) is None:
        raise _error(WorkbenchCode.STORAGE_ERROR, "document id invalid")
    variants = raw.get("variants")
    if not isinstance(variants, list) or not variants:
        raise _error(WorkbenchCode.STORAGE_ERROR, "document variants invalid")
    clean_variants: list[dict] = []
    for variant in variants:
        if not isinstance(variant, Mapping):
            raise _error(WorkbenchCode.STORAGE_ERROR, "variant invalid")
        variant_id = str(variant.get("variant_id") or "")
        if contracts.VARIANT_ID_RE.fullmatch(variant_id) is None:
            raise _error(WorkbenchCode.STORAGE_ERROR, "variant id invalid")
        fmt = str(variant.get("format") or "")
        if fmt not in contracts.FORMATS:
            raise _error(WorkbenchCode.STORAGE_ERROR, "variant format invalid")
        material_id = str(variant.get("material_id") or "")
        if material_catalog.MATERIAL_ID_RE.fullmatch(material_id) is None:
            raise _error(WorkbenchCode.STORAGE_ERROR, "variant material id invalid")
        clean_variants.append(
            {
                **contracts.variant_core(variant),
                "note": contracts.clean_note(variant.get("note")),
            }
        )
    contracts.ensure_supported_variants(clean_variants)
    primary = raw.get("primary_variant_id")
    if primary is not None and str(primary) not in {row["variant_id"] for row in clean_variants}:
        raise _error(WorkbenchCode.STORAGE_ERROR, "primary variant is not in the pair")
    alignment = raw.get("alignment")
    if alignment is not None:
        if not isinstance(alignment, Mapping):
            raise _error(WorkbenchCode.STORAGE_ERROR, "alignment invalid")
        alignment = _validate_alignment(alignment)
    return {
        "document_id": document_id,
        "subject_id": subject_id,
        "revision": str(raw.get("revision") or ""),
        "title": contracts.clean_title(raw.get("title"), fallback="文档配对"),
        "role": "paired_document",
        "primary_variant_id": str(primary) if primary else None,
        "effective_material_id": None,
        "variants": clean_variants,
        "alignment_revision": str(raw.get("alignment_revision") or "") or None,
        "alignment": alignment,
        "effective_text_revision": raw.get("effective_text_revision"),
        "state": str(raw.get("state") or "paired"),
        "note": contracts.clean_note(raw.get("note")),
        "created_at": str(raw.get("created_at") or ""),
        "updated_at": str(raw.get("updated_at") or ""),
        "dissolved_at": raw.get("dissolved_at"),
    }


def _validate_alignment(raw: Mapping[str, Any]) -> dict:
    units = contracts.normalize_units(raw.get("units") or [])
    alignment_id = str(raw.get("alignment_id") or "")
    if contracts.ALIGNMENT_ID_RE.fullmatch(alignment_id) is None:
        raise _error(WorkbenchCode.STORAGE_ERROR, "alignment id invalid")
    return {
        "alignment_id": alignment_id,
        "document_id": str(raw.get("document_id") or ""),
        "revision": str(raw.get("revision") or ""),
        "source_set_digest": str(raw.get("source_set_digest") or ""),
        "algorithm_version": str(raw.get("algorithm_version") or contracts.ALGORITHM_VERSION),
        "units": units,
        "summary": copy.deepcopy(raw.get("summary") or {}),
        "generated_at": str(raw.get("generated_at") or ""),
        "confirmed_at": raw.get("confirmed_at"),
    }


def read_state(subject_id: str) -> dict:
    """Strict read-only collection projection; missing is an empty default."""

    path = state_path(subject_id)
    text = json_store._read_text(path)
    if text is None:
        return _empty()
    payload = json_store._strict_loads(text, source=path)
    if not isinstance(payload, Mapping) or payload.get("schema_version") != contracts.SCHEMA_VERSION:
        raise _error(WorkbenchCode.STORAGE_ERROR, "document pair state version invalid")
    documents = payload.get("documents")
    requests = payload.get("requests")
    if not isinstance(documents, list) or not isinstance(requests, Mapping):
        raise _error(WorkbenchCode.STORAGE_ERROR, "document pair state shape invalid")
    return {
        "schema_version": contracts.SCHEMA_VERSION,
        "revision": str(payload.get("revision") or "dp_empty"),
        "documents": [_validate_document(row, subject_id=subject_id) for row in documents],
        "requests": {
            str(key): copy.deepcopy(value)
            for key, value in requests.items()
            if isinstance(value, Mapping)
        },
    }


@contextmanager
def _transaction(subject_id: str):
    with subject_operations.acquire_activity(subject_id, kind="document-pairs"):
        if store.get_subject(subject_id) is None:
            raise store.SubjectNotFoundError(subject_id)
        with json_store.json_transaction(store.subject_dir(subject_id)):
            yield


def _lookup(state: Mapping[str, Any], request_id: str, digest: str) -> dict | None:
    row = (state.get("requests") or {}).get(request_id)
    if row is None:
        return None
    if row.get("digest") != digest:
        raise _error(WorkbenchCode.IDEMPOTENCY_CONFLICT)
    result = row.get("result")
    if not isinstance(result, Mapping):
        return None
    return {**copy.deepcopy(dict(result)), "duplicate": True}


def _remember(state: dict, request_id: str, digest: str, result: Mapping[str, Any]) -> None:
    rows = state.setdefault("requests", {})
    rows[request_id] = {"digest": digest, "result": copy.deepcopy(dict(result)), "at": utc_now()}
    if len(rows) > REQUESTS_LIMIT:
        ordered = sorted(rows.items(), key=lambda item: str(item[1].get("at") or ""))
        for key, _value in ordered[: len(rows) - REQUESTS_LIMIT]:
            rows.pop(key, None)


def _write(subject_id: str, state: dict, *, request_id: str, digest: str, result: Mapping[str, Any]) -> None:
    state["revision"] = new_revision(
        "dpset_", {"documents": state.get("documents"), "previous": state.get("revision")}
    )
    result = {**dict(result), "collection_revision": state["revision"]}
    state["requests"] = state.get("requests") or {}
    _remember(state, request_id, digest, result)
    json_store.atomic_write_object(state_path(subject_id), state)


def _request_digest(scope: str, payload: Mapping[str, Any]) -> str:
    return contracts.digest(f"document-pair-command:{scope}", payload)


def _active_documents(state: Mapping[str, Any]) -> list[dict]:
    return [row for row in state.get("documents") or [] if not row.get("dissolved_at")]


def _find_active(state: Mapping[str, Any], document_id: str) -> dict | None:
    return next(
        (row for row in _active_documents(state) if row["document_id"] == document_id), None
    )


def _find_any(state: Mapping[str, Any], document_id: str) -> dict | None:
    return next(
        (row for row in state.get("documents") or [] if row["document_id"] == document_id), None
    )


def _material(subject_id: str, material_id: str, *, include_deleted: bool = True) -> dict:
    record, _revision, _legacy = material_catalog.find_material(subject_id, material_id)
    if record.get("deleted") and not include_deleted:
        raise _error(WorkbenchCode.MATERIAL_NOT_FOUND)
    return dict(record)


def _project_item(subject_id: str, material_id: str) -> dict | None:
    projection = material_presentation.project(subject_id)
    row = (projection.get("presentations") or {}).get(material_id) or {}
    item = row.get("item")
    return dict(item) if isinstance(item, Mapping) else None


def _check_project_compatible(subject_id: str, material_ids: Sequence[str]) -> None:
    items = {material_id: _project_item(subject_id, material_id) for material_id in material_ids}
    present = {mid: item for mid, item in items.items() if item}
    if not present:
        return
    if len(present) != len(material_ids):
        raise _error(
            WorkbenchCode.DOCUMENT_PAIR_PROJECT_CONFLICT,
            detail="一个来源属于资料项目，另一个尚未分组。请先把两者放入同一项目或移出项目后再配对。",
        )
    item_ids = {str(item.get("item_id") or "") for item in present.values()}
    if len(item_ids) != 1:
        raise _error(
            WorkbenchCode.DOCUMENT_PAIR_PROJECT_CONFLICT,
            detail="两个来源属于不同资料项目。请先统一项目归属，系统不会自动搬动或解散项目。",
        )


def _variant_from_record(subject_id: str, record: Mapping[str, Any], *, relationship: str, note: str = "") -> dict:
    filename = str(record.get("filename") or "")
    fmt = contracts.format_for_filename(filename)
    if fmt is None:
        raise _error(WorkbenchCode.INVALID_INPUT, detail="配对只接受 PDF 与 PPTX 文件。")
    if record.get("deleted"):
        raise _error(WorkbenchCode.MATERIAL_NOT_FOUND)
    if str(record.get("representation") or "document") != "document":
        raise _error(WorkbenchCode.INVALID_INPUT, detail="录音、转写和课堂重点资料不能作为格式来源配对。")
    return {
        "variant_id": new_id("dvar_"),
        "material_id": str(record["material_id"]),
        "format": fmt,
        "material_revision": str(record.get("revision") or ""),
        "source_sha256": str(record.get("sha256") or ""),
        "relationship": contracts.require_relationship(relationship),
        "note": contracts.clean_note(note),
    }


def _used_material_ids(state: Mapping[str, Any], *, exclude_document: str | None = None) -> dict[str, str]:
    used: dict[str, str] = {}
    for document in _active_documents(state):
        if exclude_document and document["document_id"] == exclude_document:
            continue
        for variant in document.get("variants") or []:
            used[str(variant["material_id"])] = document["document_id"]
    return used


def _title_for(records: Sequence[Mapping[str, Any]]) -> str:
    names = [str(row.get("filename") or "") for row in records]
    title = " / ".join(name for name in names if name)
    return title[: contracts.MAX_TITLE] or "文档配对"


def _variant_availability(subject_id: str, variant: Mapping[str, Any]) -> dict:
    try:
        record = _material(subject_id, str(variant["material_id"]))
    except WorkbenchError:
        return {"available": False, "reason": "source_missing", "material_revision": None, "filename": None}
    current = (
        not record.get("deleted")
        and str(record.get("revision") or "") == str(variant.get("material_revision") or "")
        and str(record.get("sha256") or "") == str(variant.get("source_sha256") or "")
    )
    if current:
        try:
            from deeptutor.subjects import material_reader

            path = material_reader.resolve_material_file(subject_id, record)
            current = material_reader._sha(path) == str(variant.get("source_sha256") or "")
        except Exception:
            current = False
    return {
        "available": current,
        "reason": None if current else "source_changed",
        "material_revision": str(record.get("revision") or ""),
        "source_sha256": str(record.get("sha256") or ""),
        "filename": record.get("filename"),
        "deleted": bool(record.get("deleted")),
        "display_name": material_presentation.file_presentation(
            subject_id, str(record["material_id"])
        ).get("display_name"),
    }


def _alignment_summary(alignment: Mapping[str, Any] | None, *, stale: bool) -> dict:
    if not alignment:
        return {
            "available": False,
            "stale": False,
            "revision": None,
            "confirmed": 0,
            "proposed": 0,
            "ambiguous": 0,
            "unmatched": 0,
            "total": 0,
        }
    units = alignment.get("units") or []
    summary = {
        "available": True,
        "stale": bool(stale),
        "revision": alignment.get("revision"),
        "source_set_digest": alignment.get("source_set_digest"),
        "algorithm_version": alignment.get("algorithm_version"),
        "confirmed": sum(1 for row in units if row.get("status") == "confirmed"),
        "proposed": sum(1 for row in units if row.get("status") == "proposed"),
        "ambiguous": sum(1 for row in units if row.get("status") == "ambiguous"),
        "unmatched": sum(1 for row in units if row.get("relation") == "unmatched"),
        "total": len(units),
        "confirmed_at": alignment.get("confirmed_at"),
    }
    return summary


def _primary_text_identity(subject_id: str, primary: Mapping[str, Any] | None) -> str | None:
    if primary is None:
        return None
    try:
        record = _material(subject_id, str(primary["material_id"]))
        identity = material_text.current_text_identity(
            subject_id, str(record["material_id"]), record=record
        )
        return str(identity.get("text_revision") or "") or None
    except Exception:
        return None


def _fusion_view(subject_id: str, document_id: str) -> dict | None:
    try:
        from deeptutor.subjects import document_fusion_publication

        return document_fusion_publication.active_publication(subject_id, document_id)
    except Exception:
        return None


def _has_stale_fusion(subject_id: str, document_id: str) -> bool:
    try:
        from deeptutor.subjects import document_fusion

        state = document_fusion.read_state(subject_id)
        doc = (state.get("documents") or {}).get(document_id)
        if not isinstance(doc, dict):
            return False
        pub = (doc.get("publications") or {}).get(doc.get("active_publication_id") or "")
        from deeptutor.subjects import courseware_drafts
        document = _find_any(read_state(subject_id), document_id)
        if pub and document and courseware_drafts.supersedes_fusion(subject_id, document, pub["publication_id"]):
            return False
        return bool(isinstance(pub, dict) and pub.get("status") in {"complete", "partial"})
    except Exception:
        return False


def document_view(
    subject_id: str,
    document: Mapping[str, Any],
    *,
    state: Mapping[str, Any] | None = None,
    include_alignment: bool = False,
) -> dict:
    """Public projection.  Never exposes storage paths or parser internals."""

    variants = []
    availability: dict[str, dict] = {}
    for variant in document.get("variants") or []:
        available = _variant_availability(subject_id, variant)
        availability[variant["variant_id"]] = available
        variants.append(
            {
                **contracts.variant_core(variant),
                "note": variant.get("note") or "",
                "available": available["available"],
                "availability_reason": available["reason"],
                "filename": available.get("filename"),
                "display_name": available.get("display_name"),
            }
        )
    primary = next(
        (row for row in variants if row["variant_id"] == document.get("primary_variant_id")), None
    )
    primary_available = bool(primary and primary["available"])
    others = [row for row in variants if row is not primary]
    other_unavailable = any(not row["available"] for row in others)
    if document.get("dissolved_at"):
        view_state = "dissolved"
    elif primary is None or not primary_available:
        view_state = "unavailable"
    elif other_unavailable:
        view_state = "stale"
    elif any(row.get("relationship") == "different_revision" for row in variants):
        view_state = "needs_review"
    elif not document.get("alignment"):
        view_state = "needs_alignment"
    else:
        stored = document.get("alignment") or {}
        summary = _alignment_summary(stored, stale=False)
        if summary["stale"]:
            view_state = "stale"
        elif summary["proposed"] or summary["ambiguous"] or summary["unmatched"]:
            view_state = "needs_review"
        elif summary["confirmed"] == summary["total"] and summary["total"]:
            view_state = "aligned"
        else:
            view_state = "needs_review"
    reasons: list[str] = []
    ready = bool(primary_available)
    if document.get("dissolved_at"):
        ready = False
        reasons.append("dissolved")
    if primary is None:
        ready = False
        reasons.append("primary_missing")
    elif not primary_available:
        ready = False
        reasons.append("primary_unavailable")
    if any(row.get("relationship") == "different_revision" for row in variants):
        ready = False
        reasons.append("different_revision")
    if other_unavailable:
        reasons.append("secondary_unavailable")
    alignment = document.get("alignment") or {}
    stale = False
    if alignment:
        stored_digest = str(alignment.get("source_set_digest") or "")
        current_digest = _stored_source_digest(subject_id, document)
        stale = bool(stored_digest and stored_digest != _alignment_stamp(subject_id,document,current_digest))
        if stale:
            reasons.append("alignment_stale")
    summary = _alignment_summary(alignment, stale=stale)
    if stale and view_state not in {"dissolved", "unavailable"}:
        view_state = "stale"
    from deeptutor.subjects import document_fusion_contracts as fusion_contracts
    fusion = _fusion_view(subject_id, document["document_id"])
    fusion_stale = bool(_has_stale_fusion(subject_id, document["document_id"]) and not fusion)
    if fusion_stale and view_state not in {"dissolved", "unavailable"}:
        view_state = "stale"
        reasons.append("fusion_stale")
        ready = False
    effective_material_id = str(fusion["effective_material_id"]) if fusion else None
    view = {
        "document_id": document["document_id"],
        "title": document.get("title") or "文档配对",
        "revision": document.get("revision") or "",
        "state": view_state,
        "ready": ready,
        "reasons": reasons,
        "role": "paired_document",
        "primary_variant_id": document.get("primary_variant_id"),
        "primary_material_id": primary["material_id"] if primary else None,
        "primary_format": primary["format"] if primary else None,
        "primary_title": (primary.get("display_name") if primary else None)
        or (primary.get("filename") if primary else None),
        "primary_available": primary_available,
        "effective_material_id": effective_material_id,
        "fusion_publication_id": str(fusion.get("publication_id") or "") or None if fusion else None,
        "fusion_publication": fusion_contracts.publication_public(fusion) if fusion else None,
        "effective_text_revision": str(fusion.get("text_revision") or "") if fusion else (
            document.get("effective_text_revision")
            if document.get("dissolved_at")
            else _primary_text_identity(subject_id, primary)
        ),
        "fused": bool(fusion),
        "relationship": "different_revision"
        if any(row.get("relationship") == "different_revision" for row in variants)
        else "same_content",
        "variants": variants,
        "alignment": summary,
        "current_source_set_digest": _stored_source_digest(subject_id, document) if not alignment else current_digest,
        "note": document.get("note") or "",
        "created_at": document.get("created_at"),
        "updated_at": document.get("updated_at"),
        "dissolved_at": document.get("dissolved_at"),
        "index_rule": "effective_only" if fusion else "primary_only_no_fusion",
        "index_notice": "当前使用已发布的统一正文" if fusion else (
            "统一正文已过期，请重新核对并发布" if fusion_stale else "当前使用主来源，尚未融合"
        ),
    }
    if include_alignment:
        view["alignment_units"] = copy.deepcopy(alignment.get("units") or [])
    return view


def _alignment_stamp(sid, document, content_digest):
    from deeptutor.subjects import page_number_alignment
    if (document.get("alignment") or {}).get("algorithm_version") == page_number_alignment.VERSION:
        try:
            return page_number_alignment.inventory(sid, document)[1]
        except (OSError, ValueError, WorkbenchError):
            return None
    return content_digest


def _stored_source_digest(subject_id: str, document: Mapping[str, Any]) -> str | None:
    """Current source digest, using read-only views of both variants."""

    try:
        from deeptutor.subjects import document_pair_sources

        views = document_pair_sources.pair_source_views(
            subject_id, document, for_alignment=True
        )
        return views.get("source_set_digest")
    except Exception:
        return None


def list_documents(subject_id: str, *, include_dissolved: bool = False) -> dict:
    state = read_state(subject_id)
    documents = []
    for row in state.get("documents") or []:
        if not include_dissolved and row.get("dissolved_at"):
            continue
        view = document_view(subject_id, row, state=state)
        view["collection_revision"] = state["revision"]
        documents.append(view)
    return {"revision": state["revision"], "items": documents}


def get_document(subject_id: str, document_id: str, *, include_alignment: bool = True) -> dict:
    state = read_state(subject_id)
    document = _find_any(state, document_id)
    if document is None:
        raise _error(WorkbenchCode.DOCUMENT_PAIR_NOT_FOUND)
    view = document_view(subject_id, document, state=state, include_alignment=include_alignment)
    view["collection_revision"] = state["revision"]
    return view


def _check_materials_for_create(
    subject_id: str, record: Mapping[str, Any], *, used: Mapping[str, str]
) -> None:
    if str(record.get("material_id")) in used:
        raise _error(
            WorkbenchCode.DOCUMENT_PAIR_CONFLICT,
            detail="这份来源已属于另一个活动配对。请先解除原配对，再建立新的格式关系。",
        )
    fmt = contracts.format_for_filename(record.get("filename"))
    if fmt is None:
        raise _error(WorkbenchCode.INVALID_INPUT, detail="配对只接受 PDF 与 PPTX 文件。")
    if str(record.get("representation") or "document") != "document":
        raise _error(WorkbenchCode.INVALID_INPUT, detail="只有文档正文来源可以按格式配对。")


def create_document(
    subject_id: str,
    *,
    request_id: str,
    expected_revision: str,
    pdf_material_id: str,
    pptx_material_id: str,
    primary_material_id: str,
    relationship: str = "same_content",
    title: str | None = None,
    note: str | None = None,
) -> dict:
    request_id = require_uuid4(request_id)
    expected_revision = require_revision(expected_revision)
    relationship = contracts.require_relationship(relationship)
    if pdf_material_id == pptx_material_id:
        raise _error(WorkbenchCode.INVALID_INPUT, detail="同一份文件不能和自己配对；请选择另一种格式。")
    payload = {
        "pdf": pdf_material_id,
        "pptx": pptx_material_id,
        "primary": primary_material_id,
        "relationship": relationship,
        "title": title or "",
        "note": note or "",
    }
    digest = _request_digest("create", payload)
    with _transaction(subject_id):
        state = read_state(subject_id)
        prior = _lookup(state, request_id, digest)
        if prior is not None:
            return prior
        if state["revision"] != expected_revision:
            raise _error(WorkbenchCode.REVISION_CONFLICT)
        pdf = _material(subject_id, pdf_material_id)
        pptx = _material(subject_id, pptx_material_id)
        if contracts.format_for_filename(pdf.get("filename")) != "pdf":
            raise _error(WorkbenchCode.INVALID_INPUT, detail="请选择一个 PDF 来源和一个 PPTX 来源。")
        if contracts.format_for_filename(pptx.get("filename")) != "pptx":
            raise _error(WorkbenchCode.INVALID_INPUT, detail="请选择一个 PDF 来源和一个 PPTX 来源。")
        used = _used_material_ids(state)
        _check_materials_for_create(subject_id, pdf, used=used)
        _check_materials_for_create(subject_id, pptx, used=used)
        _check_project_compatible(subject_id, [pdf_material_id, pptx_material_id])
        primary_material_id = str(primary_material_id or "")
        if primary_material_id not in {pdf_material_id, pptx_material_id}:
            raise _error(WorkbenchCode.INVALID_INPUT, detail="请明确选择这份配对使用的主来源。")
        variants = [
            _variant_from_record(subject_id, pdf, relationship=relationship),
            _variant_from_record(subject_id, pptx, relationship=relationship),
        ]
        primary = next(row for row in variants if row["material_id"] == primary_material_id)
        now = utc_now()
        document = {
            "document_id": new_id("doc_"),
            "subject_id": subject_id,
            "revision": new_revision("docrev_", payload),
            "title": contracts.clean_title(title, fallback=_title_for([pdf, pptx])),
            "role": "paired_document",
            "primary_variant_id": primary["variant_id"],
            "effective_material_id": None,
            "variants": variants,
            "alignment_revision": None,
            "alignment": None,
            "effective_text_revision": None,
            "state": "paired",
            "note": contracts.clean_note(note),
            "created_at": now,
            "updated_at": now,
            "dissolved_at": None,
        }
        state["documents"].append(document)
        result = {
            **document_view(subject_id, document, state=state),
            "collection_revision": "",
            "duplicate": False,
        }
        _write(subject_id, state, request_id=request_id, digest=digest, result=result)
        result["collection_revision"] = state["revision"]
        return result


def _require_document(
    state: Mapping[str, Any], document_id: str, expected_document_revision: str | None
) -> dict:
    document = _find_active(state, document_id)
    if document is None:
        raise _error(WorkbenchCode.DOCUMENT_PAIR_NOT_FOUND)
    if expected_document_revision is not None and str(document.get("revision") or "") != str(
        expected_document_revision
    ):
        raise _error(WorkbenchCode.REVISION_CONFLICT)
    return document


def _replace_document(state: dict, document: dict) -> None:
    for index, row in enumerate(state.get("documents") or []):
        if row["document_id"] == document["document_id"]:
            state["documents"][index] = document
            return
    raise _error(WorkbenchCode.DOCUMENT_PAIR_NOT_FOUND)


def _touch(document: dict, *, payload: Any) -> None:
    document["updated_at"] = utc_now()
    document["revision"] = new_revision("docrev_", {**payload, "previous": document.get("revision")})


def change_primary(
    subject_id: str,
    document_id: str,
    *,
    request_id: str,
    expected_revision: str,
    expected_document_revision: str,
    primary_variant_id: str,
) -> dict:
    request_id = require_uuid4(request_id)
    expected_revision = require_revision(expected_revision)
    payload = {
        "document_id": document_id,
        "document_revision": expected_document_revision,
        "primary_variant_id": primary_variant_id,
    }
    digest = _request_digest("primary", payload)
    with _transaction(subject_id):
        state = read_state(subject_id)
        prior = _lookup(state, request_id, digest)
        if prior is not None:
            return prior
        if state["revision"] != expected_revision:
            raise _error(WorkbenchCode.REVISION_CONFLICT)
        document = _require_document(state, document_id, expected_document_revision)
        if str(primary_variant_id) not in {
            row["variant_id"] for row in document.get("variants") or []
        }:
            raise _error(WorkbenchCode.INVALID_INPUT, detail="所选主来源不在这个配对中。")
        if document.get("primary_variant_id") != str(primary_variant_id):
            document["primary_variant_id"] = str(primary_variant_id)
            _touch(document, payload=payload)
            _replace_document(state, document)
        result = {
            **document_view(subject_id, document, state=state),
            "collection_revision": "",
            "duplicate": False,
        }
        _write(subject_id, state, request_id=request_id, digest=digest, result=result)
        result["collection_revision"] = state["revision"]
        return result


def update_document(
    subject_id: str,
    document_id: str,
    *,
    request_id: str,
    expected_revision: str,
    expected_document_revision: str,
    title: str | None = None,
    note: str | None = None,
    relationship: str | None = None,
) -> dict:
    request_id = require_uuid4(request_id)
    expected_revision = require_revision(expected_revision)
    if relationship is not None and relationship != "different_revision":
        raise _error(
            WorkbenchCode.INVALID_INPUT,
            detail="不能只改标记把不同修订版变成同内容；请重新选择同版本来源并重新核对。",
        )
    payload = {
        "document_id": document_id,
        "document_revision": expected_document_revision,
        "title": title,
        "note": note,
        "relationship": relationship,
    }
    digest = _request_digest("update", payload)
    with _transaction(subject_id):
        state = read_state(subject_id)
        prior = _lookup(state, request_id, digest)
        if prior is not None:
            return prior
        if state["revision"] != expected_revision:
            raise _error(WorkbenchCode.REVISION_CONFLICT)
        document = _require_document(state, document_id, expected_document_revision)
        if title is not None:
            document["title"] = contracts.clean_title(title, fallback=document["title"])
        if note is not None:
            document["note"] = contracts.clean_note(note)
        if relationship == "different_revision":
            for variant in document["variants"]:
                variant["relationship"] = "different_revision"
        _touch(document, payload=payload)
        _replace_document(state, document)
        result = {
            **document_view(subject_id, document, state=state),
            "collection_revision": "",
            "duplicate": False,
        }
        _write(subject_id, state, request_id=request_id, digest=digest, result=result)
        result["collection_revision"] = state["revision"]
        return result


def add_variant(
    subject_id: str,
    document_id: str,
    *,
    request_id: str,
    expected_revision: str,
    expected_document_revision: str,
    material_id: str,
    relationship: str = "same_content",
) -> dict:
    request_id = require_uuid4(request_id)
    expected_revision = require_revision(expected_revision)
    payload = {
        "document_id": document_id,
        "document_revision": expected_document_revision,
        "material_id": material_id,
        "relationship": relationship,
    }
    digest = _request_digest("add-variant", payload)
    with _transaction(subject_id):
        state = read_state(subject_id)
        prior = _lookup(state, request_id, digest)
        if prior is not None:
            return prior
        if state["revision"] != expected_revision:
            raise _error(WorkbenchCode.REVISION_CONFLICT)
        document = _require_document(state, document_id, expected_document_revision)
        record = _material(subject_id, material_id)
        fmt = contracts.format_for_filename(record.get("filename"))
        if fmt is None:
            raise _error(WorkbenchCode.INVALID_INPUT, detail="配对只接受 PDF 与 PPTX 文件。")
        if any(row.get("format") == fmt for row in document["variants"]):
            raise _error(WorkbenchCode.INVALID_INPUT, detail="这个配对已经有同格式来源。")
        used = _used_material_ids(state, exclude_document=document_id)
        _check_materials_for_create(subject_id, record, used=used)
        _check_project_compatible(
            subject_id, [row["material_id"] for row in document["variants"]] + [material_id]
        )
        document["variants"].append(
            _variant_from_record(subject_id, record, relationship=relationship)
        )
        contracts.ensure_supported_variants(document["variants"])
        _touch(document, payload=payload)
        _replace_document(state, document)
        result = {
            **document_view(subject_id, document, state=state),
            "collection_revision": "",
            "duplicate": False,
        }
        _write(subject_id, state, request_id=request_id, digest=digest, result=result)
        result["collection_revision"] = state["revision"]
        return result


def remove_variant(
    subject_id: str,
    document_id: str,
    *,
    request_id: str,
    expected_revision: str,
    expected_document_revision: str,
    variant_id: str,
    primary_variant_id: str | None = None,
) -> dict:
    request_id = require_uuid4(request_id)
    expected_revision = require_revision(expected_revision)
    payload = {
        "document_id": document_id,
        "document_revision": expected_document_revision,
        "variant_id": variant_id,
        "primary_variant_id": primary_variant_id,
    }
    digest = _request_digest("remove-variant", payload)
    with _transaction(subject_id):
        state = read_state(subject_id)
        prior = _lookup(state, request_id, digest)
        if prior is not None:
            return prior
        if state["revision"] != expected_revision:
            raise _error(WorkbenchCode.REVISION_CONFLICT)
        document = _require_document(state, document_id, expected_document_revision)
        remaining = [row for row in document["variants"] if row["variant_id"] != variant_id]
        if len(remaining) == len(document["variants"]):
            raise _error(WorkbenchCode.INVALID_INPUT, detail="所选格式来源不在这个配对中。")
        if not remaining:
            document["dissolved_at"] = utc_now()
            document["primary_variant_id"] = None
            document["state"] = "dissolved"
        else:
            if document.get("primary_variant_id") == variant_id:
                target = str(primary_variant_id or "")
                if target not in {row["variant_id"] for row in remaining}:
                    raise _error(
                        WorkbenchCode.INVALID_INPUT,
                        detail="移除主来源前必须明确选择剩余来源作为新的主来源。",
                    )
                document["primary_variant_id"] = target
            document["variants"] = remaining
        document["alignment"] = None
        document["alignment_revision"] = None
        _touch(document, payload=payload)
        _replace_document(state, document)
        result = {
            **document_view(subject_id, document, state=state, include_alignment=False),
            "collection_revision": "",
            "duplicate": False,
        }
        _write(subject_id, state, request_id=request_id, digest=digest, result=result)
        result["collection_revision"] = state["revision"]
        return result


def dissolve(
    subject_id: str,
    document_id: str,
    *,
    request_id: str,
    expected_revision: str,
    expected_document_revision: str,
) -> dict:
    request_id = require_uuid4(request_id)
    expected_revision = require_revision(expected_revision)
    payload = {
        "document_id": document_id,
        "document_revision": expected_document_revision,
    }
    digest = _request_digest("dissolve", payload)
    with _transaction(subject_id):
        state = read_state(subject_id)
        prior = _lookup(state, request_id, digest)
        if prior is not None:
            return prior
        if state["revision"] != expected_revision:
            raise _error(WorkbenchCode.REVISION_CONFLICT)
        document = _require_document(state, document_id, expected_document_revision)
        document["dissolved_at"] = utc_now()
        document["state"] = "dissolved"
        document["alignment"] = None
        document["alignment_revision"] = None
        _touch(document, payload=payload)
        _replace_document(state, document)
        result = {
            **document_view(subject_id, document, state=state),
            "collection_revision": "",
            "duplicate": False,
        }
        _write(subject_id, state, request_id=request_id, digest=digest, result=result)
        result["collection_revision"] = state["revision"]
        return result


def active_variant_context(
    subject_id: str, material_id: str, *, state: Mapping[str, Any] | None = None
) -> dict | None:
    """Return the active pair fact for a material, or None.

    Non-primary variants are deliberately *not* silently replaced by their
    primary here.  Callers that are selecting index input must either resolve
    the logical option explicitly or reject the mixed selection; the retrieval
    loader only sees the final explicit exclusion.
    """

    state = state if state is not None else read_state(subject_id)
    for document in _active_documents(state):
        for variant in document.get("variants") or []:
            if variant["material_id"] == material_id:
                primary = document.get("primary_variant_id") == variant["variant_id"]
                view = document_view(subject_id, document, state=state)
                fusion = _fusion_view(subject_id, document["document_id"])
                return {
                    "document_id": document["document_id"],
                    "document_revision": document["revision"],
                    "document_state": view["state"],
                    "primary_variant_id": document.get("primary_variant_id"),
                    "variant_id": variant["variant_id"],
                    "format": variant["format"],
                    "is_primary": primary,
                    "ready": bool(view["ready"] and primary and not fusion),
                    "selection_digest": pair_selection_digest(subject_id, document, state=state),
                    "alignment_revision": document.get("alignment_revision"),
                    "content_digest": view["current_source_set_digest"] or "unavailable",
                    "fused": bool(fusion),
                    "effective_material_id": str(fusion["effective_material_id"]) if fusion else None,
                }
    return None


def pair_selection_digest(
    subject_id: str, document: Mapping[str, Any], *, state: Mapping[str, Any] | None = None
) -> str:
    alignment = document.get("alignment") or {}
    return contracts.pair_selection_digest(
        document,
        alignment_revision=document.get("alignment_revision"),
        alignment_digest=alignment.get("source_set_digest"),
    )


def index_choices(subject_id: str, records: Sequence[Mapping[str, Any]] | None = None) -> list[dict]:
    """One logical option per active pair; never one option per physical file."""

    state = read_state(subject_id)
    if not state.get("documents"):
        return []
    result: list[dict] = []
    for document in _active_documents(state):
        view = document_view(subject_id, document, state=state)
        selection = pair_selection_digest(subject_id, document, state=state)
        fused = bool(view["fused"])
        build_id = view["effective_material_id"] if fused else (view["primary_material_id"] if view["ready"] else None)
        ready = bool(view["ready"] and build_id)
        reason = view["reasons"][0] if view["reasons"] else None
        result.append(
            {
                "id": "document_pair:" + document["document_id"],
                "logical_id": "document_pair:" + document["document_id"],
                "kind": "document_pair",
                "document_id": document["document_id"],
                "title": view["title"],
                "material_ids": [row["material_id"] for row in view["variants"]] + ([build_id] if build_id and fused else []),
                "member_material_ids": [row["material_id"] for row in view["variants"]],
                "build_material_id": build_id if ready else None,
                "primary_material_id": view["primary_material_id"],
                "primary_variant_id": view["primary_variant_id"],
                "primary_format": view["primary_format"],
                "effective_material_id": view["effective_material_id"],
                "fused": fused,
                "fusion_publication_id": view.get("fusion_publication_id"),
                "fusion_text_revision": (view.get("fusion_publication") or {}).get("text_revision"),
                "ready": ready,
                "reason": reason,
                "state": view["state"],
                "warnings": view["reasons"],
                "source_digest": selection,
                "alignment_revision": view["alignment"].get("revision"),
                "coverage": {
                    "variants": len(view["variants"]),
                    "alignment_units": view["alignment"].get("total", 0),
                    "aligned": view["alignment"].get("confirmed", 0),
                    "unmatched": view["alignment"].get("unmatched", 0),
                    "ambiguous": view["alignment"].get("ambiguous", 0),
                },
                "requires_partial_ack": bool(fused and (view.get("fusion_publication") or {}).get("status") == "partial"),
                "index_notice": view["index_notice"],
            }
        )
    return result


def paired_material_ids(subject_id: str) -> set[str]:
    state = read_state(subject_id)
    return {
        str(variant["material_id"])
        for document in _active_documents(state)
        for variant in document.get("variants") or []
    }


def non_primary_material_ids(subject_id: str) -> set[str]:
    state = read_state(subject_id)
    out: set[str] = set()
    for document in _active_documents(state):
        fusion = _fusion_view(subject_id, document["document_id"])
        for variant in document.get("variants") or []:
            if fusion is not None or variant["variant_id"] != document.get("primary_variant_id"):
                out.add(str(variant["material_id"]))
    return out


def indexable_material_ids(subject_id: str) -> set[str]:
    """Physical materials that may enter a current index for each pair."""

    state = read_state(subject_id)
    out: set[str] = set()
    for document in _active_documents(state):
        fusion = _fusion_view(subject_id, document["document_id"])
        if fusion is not None:
            out.add(str(fusion["effective_material_id"]))
        else:
            for variant in document.get("variants") or []:
                if variant["variant_id"] == document.get("primary_variant_id"):
                    out.add(str(variant["material_id"]))
    return out


def resolve_selection_ids(
    subject_id: str, material_ids: Sequence[str], *, records: Sequence[Mapping[str, Any]] | None = None
) -> list[str]:
    """Resolve logical and physical selections to the explicit primary source.

    Selecting both members of one pair (or the logical option plus a member)
    collapses to one physical primary; a pair that is not ready is a readable
    rejection.  No display-name matching is used anywhere here.
    """

    if not isinstance(material_ids, Sequence) or isinstance(material_ids, (str, bytes)):
        raise _error(WorkbenchCode.INVALID_INPUT, detail="资料选择必须是数组。")
    state = read_state(subject_id)
    by_material: dict[str, dict] = {}
    by_document: dict[str, dict] = {}
    for document in _active_documents(state):
        by_document[document["document_id"]] = document
        for variant in document.get("variants") or []:
            by_material[str(variant["material_id"])] = document
    out: list[str] = []
    for raw in material_ids:
        value = str(raw or "")
        document = None
        if value.startswith("document_pair:"):
            document = by_document.get(value.split(":", 1)[1])
            if document is None:
                raise _error(
                    WorkbenchCode.DOCUMENT_PAIR_NOT_FOUND,
                    detail="所选逻辑资料已解除配对或不存在，请刷新索引选择。",
                )
        elif value in by_material:
            document = by_material[value]
        if document is not None:
            view = document_view(subject_id, document, state=state)
            if not view["ready"]:
                reason = view["reasons"][0] if view["reasons"] else "pair_unavailable"
                raise _error(
                    WorkbenchCode.DOCUMENT_PAIR_SOURCE_UNAVAILABLE
                    if reason in {"primary_unavailable", "primary_missing"}
                    else WorkbenchCode.DOCUMENT_FUSION_STALE
                    if reason == "fusion_stale"
                    else WorkbenchCode.INVALID_INPUT,
                    detail="该配对当前不能建立索引：请先处理主来源、版本关系、融合发布或解除配对；不会自动改用另一种格式或旧正文。",
                )
            target = str(view["effective_material_id"] if view["fused"] else view["primary_material_id"])
            if target not in out:
                out.append(target)
            continue
        try:
            record, _revision, _legacy = material_catalog.find_material(subject_id, value)
        except WorkbenchError:
            record = None
        if record is not None and record.get("derivation_kind") == "paired_fusion":
            document_id = str(record.get("document_id") or "")
            fusion = _fusion_view(subject_id, document_id)
            if fusion is None or str(fusion.get("effective_material_id") or "") != value:
                raise _error(WorkbenchCode.DOCUMENT_FUSION_STALE,
                             detail="统一正文已失效，不能再作为索引输入；请重新核对并发布。")
        if value not in out:
            out.append(value)
    return sorted(out)


def pair_fields_for_record(
    subject_id: str, record: Mapping[str, Any], *, state: Mapping[str, Any] | None = None
) -> dict:
    material_id = str(record.get("material_id") or "")
    state = state if state is not None else read_state(subject_id)
    if record.get("derivation_kind") == "paired_fusion":
        for document in _active_documents(state):
            fusion = _fusion_view(subject_id, document["document_id"])
            if fusion is not None and str(fusion.get("effective_material_id") or "") == material_id:
                primary_variant = next((row for row in document.get("variants") or []
                                        if row.get("variant_id") == document.get("primary_variant_id")), {})
                return {
                    "document_pair_id": document["document_id"],
                    "document_pair_revision": document["revision"],
                    "document_pair_source_digest": pair_selection_digest(subject_id, document, state=state),
                    "document_pair_primary": True,
                    "document_pair_state": "fused",
                    "document_pair_ready": True,
                    "document_pair_alignment_revision": document.get("alignment_revision"),
                    "document_pair_content_digest": fusion.get("source_set_digest") or "",
                    "document_fusion_publication_id": fusion.get("publication_id"),
                    "document_fusion_text_revision": fusion.get("text_revision"),
                    "document_fusion_source_digest": fusion.get("source_set_digest"),
                    "document_fusion_body_sha256": fusion.get("body_sha256"),
                }
        return {}
    context = active_variant_context(subject_id, material_id, state=state)
    if context is None:
        return {}
    return {
        "document_pair_id": context["document_id"],
        "document_pair_revision": context["document_revision"],
        "document_pair_source_digest": context["selection_digest"],
        "document_pair_primary_variant_id": context["primary_variant_id"],
        "document_pair_primary": bool(context["is_primary"]),
        "document_pair_state": context["document_state"],
        "document_pair_ready": bool(context["ready"]),
        "document_pair_alignment_revision": context["alignment_revision"],
        "document_pair_content_digest": context["content_digest"],
        "document_fusion_publication_id": None,
    }


def verify_manifest(subject_id: str, manifest: Sequence[Mapping[str, Any]], *, check_content: bool = True) -> None:
    """Reject a frozen manifest whose pair/primary or fusion identity changed."""

    state = read_state(subject_id)
    for row in manifest:
        material_id = str(row.get("material_id") or "")
        try:
            record, _revision, _legacy = material_catalog.find_material(subject_id, material_id)
        except WorkbenchError:
            record = {"material_id": material_id}
        current = pair_fields_for_record(subject_id, record, state=state)
        frozen_id = str(row.get("document_pair_id") or "")
        frozen_fusion = str(row.get("document_fusion_publication_id") or "")
        if current.get("document_fusion_publication_id"):
            if frozen_fusion != current["document_fusion_publication_id"]:
                raise _error(WorkbenchCode.DOCUMENT_FUSION_STALE,
                             detail="统一正文发布已变化，旧索引输入不再有效；请重新建立索引。")
            for key in ("document_pair_id", "document_pair_source_digest", "document_fusion_text_revision",
                        "document_fusion_body_sha256"):
                if str(row.get(key) or "") != str(current.get(key) or ""):
                    raise _error(WorkbenchCode.DOCUMENT_FUSION_STALE,
                                 detail="统一正文来源或发布身份已变化，请重新建立索引。")
            continue
        context = active_variant_context(subject_id, material_id, state=state)
        if context is None:
            if frozen_id:
                raise _error(
                    WorkbenchCode.DOCUMENT_ALIGNMENT_STALE,
                    detail="配对已解除或来源已更换，旧索引不再代表当前主来源选择。",
                )
            continue
        if not context["is_primary"] or not context["ready"]:
            raise _error(
                WorkbenchCode.DOCUMENT_ALIGNMENT_STALE,
                detail="非主来源或已融合配对的原格式不能进入当前索引。",
            )
        if frozen_id != context["document_id"] or str(
            row.get("document_pair_source_digest") or ""
        ) != context["selection_digest"] or (
            check_content and row.get("document_pair_content_digest") != context["content_digest"]
        ):
            raise _error(
                WorkbenchCode.DOCUMENT_ALIGNMENT_STALE,
                detail="配对、主来源或对齐已变化，冻结索引输入不再有效；请重新建立索引。",
            )


def publication_current(
    subject_id: str, record: Mapping[str, Any], row: Mapping[str, Any]
) -> bool:
    """Current-query filter for an already published retrieval/study row."""

    state = read_state(subject_id)
    if record.get("derivation_kind") == "paired_fusion":
        fusion = _fusion_view(subject_id, str(record.get("document_id") or ""))
        return bool(
            fusion
            and str(row.get("document_fusion_publication_id") or "") == str(fusion.get("publication_id") or "")
            and str(row.get("document_fusion_text_revision") or "") == str(fusion.get("text_revision") or "")
            and str(row.get("document_fusion_body_sha256") or "") == str(fusion.get("body_sha256") or "")
            and row.get("document_pair_ready") is True
        )
    context = active_variant_context(subject_id, str(record.get("material_id") or ""), state=state)
    frozen = str(row.get("document_pair_id") or "")
    if context is None:
        return not frozen
    if context.get("fused"):
        return False
    if not context["is_primary"] or not context["ready"]:
        return False
    return (
        frozen == context["document_id"]
        and str(row.get("document_pair_source_digest") or "") == context["selection_digest"]
        and bool(row.get("document_pair_primary"))
        and row.get("document_pair_content_digest") == context["content_digest"]
    )


def export_projection(subject_id: str) -> dict:
    state = read_state(subject_id)
    items = []
    for document in state.get("documents") or []:
        view = document_view(subject_id, document, state=state, include_alignment=True)
        items.append(
            {
                "document_id": view["document_id"],
                "title": view["title"],
                "state": view["state"],
                "primary_material_id": view["primary_material_id"],
                "primary_format": view["primary_format"],
                "effective_material_id": view["effective_material_id"],
                "fused": view["fused"],
                "fusion_publication_id": view.get("fusion_publication_id"),
                "fusion_publication": view.get("fusion_publication"),
                "variants": [
                    {
                        "variant_id": row["variant_id"],
                        "material_id": row["material_id"],
                        "format": row["format"],
                        "material_revision": row["material_revision"],
                        "source_sha256": row["source_sha256"],
                        "relationship": row["relationship"],
                        "available": row["available"],
                        "note": row["note"],
                    }
                    for row in view["variants"]
                ],
                "alignment": view["alignment"],
                "alignment_units": view.get("alignment_units") or [],
                "dissolved_at": view["dissolved_at"],
            }
        )
    return {"revision": state["revision"], "documents": items}


def _unit_summary(units: Sequence[Mapping[str, Any]]) -> dict:
    return {
        "total": len(units),
        "one_to_one": sum(1 for row in units if row.get("relation") == "one_to_one"),
        "one_to_many": sum(1 for row in units if row.get("relation") == "one_to_many"),
        "many_to_one": sum(1 for row in units if row.get("relation") == "many_to_one"),
        "unmatched": sum(1 for row in units if row.get("relation") == "unmatched"),
        "proposed": sum(1 for row in units if row.get("status") == "proposed"),
        "ambiguous": sum(1 for row in units if row.get("status") == "ambiguous"),
        "confirmed": sum(1 for row in units if row.get("status") == "confirmed"),
    }


def read_alignment(subject_id: str, document_id: str) -> dict:
    state = read_state(subject_id)
    document = _find_any(state, document_id)
    if document is None:
        raise _error(WorkbenchCode.DOCUMENT_PAIR_NOT_FOUND)
    alignment = document.get("alignment")
    current_digest = _stored_source_digest(subject_id, document)
    stored_digest = (alignment or {}).get("source_set_digest")
    stale = bool(alignment and stored_digest != _alignment_stamp(subject_id,document,current_digest))
    view = document_view(subject_id, document, state=state, include_alignment=False)
    return {
        "document_id": document_id,
        "document_revision": document["revision"],
        "collection_revision": state["revision"],
        "available": bool(alignment),
        "stale": stale,
        "source_set_digest": current_digest,
        "alignment": copy.deepcopy(alignment) if alignment else None,
        "summary": view["alignment"],
        "state": view["state"],
    }


def plan_alignment(
    subject_id: str,
    document_id: str,
    *,
    request_id: str,
    expected_revision: str,
    expected_document_revision: str,
    expected_alignment_revision: str | None = None,
) -> dict:
    request_id = require_uuid4(request_id)
    expected_revision = require_revision(expected_revision)
    payload = {
        "document_id": document_id,
        "document_revision": expected_document_revision,
        "expected_alignment_revision": expected_alignment_revision,
    }
    digest = _request_digest("alignment-plan", payload)
    with _transaction(subject_id):
        state = read_state(subject_id)
        prior = _lookup(state, request_id, digest)
        if prior is not None:
            return prior
        if state["revision"] != expected_revision:
            raise _error(WorkbenchCode.REVISION_CONFLICT)
        document = _require_document(state, document_id, expected_document_revision)
        current = document.get("alignment")
        current_revision = document.get("alignment_revision")
        if current is not None:
            if str(expected_alignment_revision or "") != str(current_revision or ""):
                raise _error(
                    WorkbenchCode.REVISION_CONFLICT,
                    detail="对齐计划已在另一处更新，请刷新后再生成，避免覆盖新的确认。",
                )
        elif expected_alignment_revision not in (None, ""):
            raise _error(WorkbenchCode.REVISION_CONFLICT)
        from deeptutor.subjects import document_alignment

        plan = document_alignment.build_plan(subject_id, document)
        alignment_id = str((current or {}).get("alignment_id") or new_id("aln_"))
        units = contracts.normalize_units(plan["units"])
        alignment = {
            "alignment_id": alignment_id,
            "document_id": document_id,
            "revision": new_revision("alnrev_", {"units": units, "source": plan["source_set_digest"]}),
            "source_set_digest": plan["source_set_digest"],
            "algorithm_version": plan["algorithm_version"],
            "units": units,
            "summary": _unit_summary(units),
            "generated_at": utc_now(),
            "confirmed_at": None,
        }
        if current:
            from deeptutor.subjects import document_fusion
            fusion = document_fusion.read_state(subject_id)["documents"].get(document_id, {})
            selected_counts = {u["logical_unit_id"]: sum(bool(seg.get("selection")) for seg in u["segments"])
                               for u in fusion.get("units", [])}
            # The UI may discard this proposal. Only the explicit save advances CAS.
            return {"document": document_view(subject_id, document, state=state, include_alignment=False),
                    "alignment": alignment, "preview": True, "selected_counts": selected_counts,
                    "collection_revision": state["revision"], "duplicate": False}
        document["alignment"] = alignment
        document["alignment_revision"] = alignment["revision"]
        document["state"] = "needs_review"
        _touch(document, payload=payload)
        _replace_document(state, document)
        result = {
            "document": document_view(subject_id, document, state=state, include_alignment=False),
            "alignment": copy.deepcopy(alignment),
            "collection_revision": "",
            "duplicate": False,
        }
        _write(subject_id, state, request_id=request_id, digest=digest, result=result)
        result["collection_revision"] = state["revision"]
        return result


def save_alignment(
    subject_id: str,
    document_id: str,
    *,
    request_id: str,
    expected_revision: str,
    expected_document_revision: str,
    expected_alignment_revision: str,
    source_set_digest: str,
    units: Sequence[Mapping[str, Any]],
    confirm: bool = False,
) -> dict:
    request_id = require_uuid4(request_id)
    expected_revision = require_revision(expected_revision)
    if type(confirm) is not bool:
        raise _error(WorkbenchCode.INVALID_INPUT, detail="确认选项必须为 true 或 false。")
    units = contracts.validate_alignment_units(units)
    payload = {
        "document_id": document_id,
        "document_revision": expected_document_revision,
        "alignment_revision": expected_alignment_revision,
        "source_set_digest": source_set_digest,
        "units": [
            {
                "logical_unit_id": str(row.get("logical_unit_id") or ""),
                "relation": str(row.get("relation") or ""),
                "status": str(row.get("status") or ""),
                "sources": [
                    {
                        "variant_id": str(source.get("variant_id") or ""),
                        "unit_id": str(source.get("unit_id") or ""),
                        "bbox": source.get("bbox"),
                    }
                    for source in row.get("sources") or []
                ],
                "region_links": row["region_links"],
            }
            for row in units
        ],
        "confirm": bool(confirm),
    }
    digest = _request_digest("alignment-save", payload)
    with _transaction(subject_id):
        state = read_state(subject_id)
        prior = _lookup(state, request_id, digest)
        if prior is not None:
            return prior
        if state["revision"] != expected_revision:
            raise _error(WorkbenchCode.REVISION_CONFLICT)
        document = _require_document(state, document_id, expected_document_revision)
        current = document.get("alignment")
        if current is None:
            raise _error(
                WorkbenchCode.DOCUMENT_ALIGNMENT_STALE,
                detail="没有可确认的对齐计划，请先生成建议。",
            )
        if str(current.get("revision") or "") != str(expected_alignment_revision or ""):
            raise _error(
                WorkbenchCode.DOCUMENT_ALIGNMENT_STALE,
                detail="对齐计划已在另一处更新，旧确认不能保存；请刷新后重试。",
            )
        from deeptutor.subjects import document_alignment

        from deeptutor.subjects import page_number_alignment
        if current.get("algorithm_version") == page_number_alignment.VERSION and source_set_digest == current.get("source_set_digest"):
            if page_number_alignment.inventory(subject_id, document)[1] != source_set_digest:
                raise _error(WorkbenchCode.DOCUMENT_ALIGNMENT_STALE)
            source_set_digest = _stored_source_digest(subject_id, document)
        rehydrated = document_alignment.validate_saved_units(
            subject_id,
            document,
            units,
            source_set_digest=source_set_digest,
        )
        if confirm:
            for row in rehydrated:
                row["status"] = "confirmed"
        else:
            for row in rehydrated:
                if row["status"] == "stale":
                    raise _error(WorkbenchCode.DOCUMENT_ALIGNMENT_STALE)
        # Only the server may attest how a suggestion was obtained. Match the
        # validated geometry and source revisions before reusing its evidence.
        def mapping_key(row):
            return contracts.digest("alignment-mapping", [row["relation"],
                sorted((s["unit_id"], s["material_revision"], s["source_sha256"],
                        s["text_signature"], s["text_revision"], s.get("bbox")) for s in row["sources"]),
                row.get("region_links") or []])

        proposal = document_alignment.build_plan(subject_id, document)
        if proposal["source_set_digest"] != source_set_digest:
            raise _error(WorkbenchCode.DOCUMENT_ALIGNMENT_STALE)
        suggested = {mapping_key(row): row for row in proposal["units"]}
        for row in rehydrated:
            original = suggested.get(mapping_key(row))
            if original:
                row["evidence"] = original["evidence"]
                row["reasons"] = original["reasons"]
        alignment = {
            **current,
            "algorithm_version": proposal["algorithm_version"],
            "source_set_digest": source_set_digest,
            "revision": new_revision("alnrev_", {"units": rehydrated, "confirm": bool(confirm)}),
            "units": rehydrated,
            "summary": _unit_summary(rehydrated),
            "confirmed_at": utc_now() if confirm else current.get("confirmed_at"),
        }
        document["alignment"] = alignment
        document["alignment_revision"] = alignment["revision"]
        _touch(document, payload=payload)
        _replace_document(state, document)
        result = {
            "document": document_view(subject_id, document, state=state, include_alignment=False),
            "alignment": copy.deepcopy(alignment),
            "collection_revision": "",
            "duplicate": False,
        }
        _write(subject_id, state, request_id=request_id, digest=digest, result=result)
        result["collection_revision"] = state["revision"]
        return result


def selection_fingerprint(subject_id: str, material_ids: Sequence[str]) -> str:
    """Stable fingerprint of the pair role for a set of physical sources.

    Used by index workers that were queued before the relation changed.  It is
    intentionally independent of parse/text state, which the publication row
    already checks separately.
    """

    state = read_state(subject_id)
    rows = []
    for material_id in sorted({str(value) for value in material_ids}):
        context = active_variant_context(subject_id, material_id, state=state)
        if context is None:
            rows.append([material_id, None])
        else:
            rows.append(
                [
                    material_id,
                    context["document_id"],
                    bool(context["is_primary"]),
                    context["selection_digest"],
                ]
            )
    return "dpfp_" + contracts.digest("document-pair-selection-fingerprint", rows)
