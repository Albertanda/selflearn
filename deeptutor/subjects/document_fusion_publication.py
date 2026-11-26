"""Atomic publication of one traceable fusion body.

The body, provenance sidecar, raw/storage copies, catalog row and fusion
pointer are installed through one durable journal.  GET never repairs or
rewrites a transaction; recovery is an explicit write/retry action.
"""

from __future__ import annotations

import copy
import hashlib
import json
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Mapping, Sequence
import uuid

from deeptutor.services.file_io import atomic_write_text
from deeptutor.subjects import (
    document_fusion,
    document_fusion_contracts as contracts,
    document_quality_contracts as quality_contracts,
    document_pairs,
    json_store,
    material_catalog,
    material_manifest,
    material_text,
    store,
    subject_operations,
    uploads,
)
from deeptutor.subjects.workbench_contracts import new_revision, require_revision, require_uuid4, utc_now
from deeptutor.subjects.workbench_errors import WorkbenchCode, WorkbenchError

JOURNAL = "document_fusion_publication_transaction.json"
VERSION = "dl04-fusion-publication-v1"


def _json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, indent=2) + "\n"


def _sha(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _journal_path(subject_id: str) -> Path:
    return store.subject_data_path(subject_id, JOURNAL)


def _read_journal(subject_id: str) -> dict | None:
    path = _journal_path(subject_id)
    text = json_store._read_text(path)
    if text is None:
        return None
    value = json_store._strict_loads(text, source=path)
    if not isinstance(value, dict) or value.get("subject_id") != subject_id or value.get("schema_version") != 1:
        raise json_store.corrupt_error(JOURNAL, "统一正文发布事务损坏。")
    return value


def pending_transaction(subject_id: str) -> bool:
    return _read_journal(subject_id) is not None


def _target(subject_id: str, relative: str) -> Path:
    if not isinstance(relative, str) or Path(relative).is_absolute() or ".." in Path(relative).parts:
        raise WorkbenchError(WorkbenchCode.INVALID_INPUT)
    root = store.subject_dir(subject_id)
    return json_store.confined(root, root / relative)


def _install(subject_id: str, relative: str, text: str | None) -> None:
    path = _target(subject_id, relative)
    json_store._read_text(path)
    if text is None:
        path.unlink(missing_ok=True)
    else:
        json_store.make_directory(path.parent)
        atomic_write_text(path, text)


def _commit_files(subject_id: str, files: Sequence[tuple[Path, str | None]]) -> None:
    root = store.subject_dir(subject_id)
    journal = {"schema_version": 1, "subject_id": subject_id, "committed": False, "files": []}
    for path, after in files:
        relative = str(Path(path).relative_to(root))
        before = json_store._read_text(_target(subject_id, relative))
        if before != after:
            journal["files"].append({"path": relative, "before": before, "after": after})
    if not journal["files"]:
        return
    json_store.atomic_write_object(_journal_path(subject_id), journal)
    try:
        for row in journal["files"]:
            _install(subject_id, row["path"], row["after"])
        journal["committed"] = True
        json_store.atomic_write_object(_journal_path(subject_id), journal)
        _journal_path(subject_id).unlink()
    except BaseException:
        recover(subject_id)
        raise


def recover(subject_id: str) -> bool:
    journal = _read_journal(subject_id)
    if journal is None:
        return False
    use = "after" if journal.get("committed") else "before"
    for row in journal.get("files") or []:
        current = json_store._read_text(_target(subject_id, row["path"]))
        if current not in (row.get("before"), row.get("after")):
            raise WorkbenchError(WorkbenchCode.REVISION_CONFLICT,
                                 detail="统一正文保存中断后资料又被修改，已停止恢复以保护修改。")
    for row in journal.get("files") or []:
        _install(subject_id, row["path"], row.get(use))
    _journal_path(subject_id).unlink()
    return True


def _filename(document_id: str) -> str:
    raw = document_id[4:] if document_id.startswith("doc_") else document_id
    try:
        return "pair_" + uuid.UUID(raw).hex + ".md"
    except ValueError:
        return "pair_" + _sha(document_id)[:32] + ".md"


def _primary(document: Mapping[str, Any]) -> dict:
    variants = document.get("variants") or []
    primary = next((row for row in variants if row.get("variant_id") == document.get("primary_variant_id")), None)
    if primary is None:
        raise WorkbenchError(WorkbenchCode.DOCUMENT_FUSION_NOT_READY, detail="配对没有显式主来源。")
    return dict(primary)


def _format_for_display(document: Mapping[str, Any]) -> str:
    return str(_primary(document).get("format") or "pdf")


def _material_kind(subject_id: str, document: Mapping[str, Any]) -> str:
    primary = _primary(document)
    try:
        record = material_catalog.find_material(subject_id, str(primary["material_id"]))[0]
        kind = str(record.get("kind") or "")
        if kind in {"textbook", "ppt", "assignment", "past_exam", "board", "other"}:
            return kind
    except Exception:
        pass
    return "textbook"


def _kb_for(subject_id: str, document: Mapping[str, Any], existing: Mapping[str, Any] | None = None) -> tuple[str, Path, Path]:
    deleted = False
    if existing is not None and str(existing.get("kb_name") or ""):
        kb_name = str(existing["kb_name"])
        deleted = bool(existing.get("deleted"))
    else:
        primary = _primary(document)
        try:
            record = material_catalog.find_material(subject_id, str(primary["material_id"]))[0]
        except WorkbenchError as exc:
            raise WorkbenchError(WorkbenchCode.DOCUMENT_FUSION_KB_UNAVAILABLE, cause=exc) from exc
        kb_name = str(record.get("kb_name") or "")
        deleted = bool(record.get("deleted"))
    if not kb_name or deleted:
        raise WorkbenchError(WorkbenchCode.DOCUMENT_FUSION_KB_UNAVAILABLE)
    try:
        kb_dir, raw_dir = uploads.kb_paths(subject_id, kb_name)
    except Exception as exc:
        raise WorkbenchError(WorkbenchCode.DOCUMENT_FUSION_KB_UNAVAILABLE, cause=exc) from exc
    if not kb_dir.is_dir() or not raw_dir.is_dir():
        raise WorkbenchError(WorkbenchCode.DOCUMENT_FUSION_KB_UNAVAILABLE)
    return kb_name, kb_dir, raw_dir


def _publication_id(document_id: str, candidate_digest: str, body: str, override_token: str = "") -> str:
    return "fp_" + contracts.digest("fusion-publication", [document_id, candidate_digest, _sha(body), override_token])[:26]


def _composition(subject_id: str, document_id: str) -> tuple[dict, dict, dict, dict]:
    pair_state = document_pairs.read_state(subject_id)
    document = document_pairs._find_any(pair_state, document_id)
    if document is None or document.get("dissolved_at"):
        raise WorkbenchError(WorkbenchCode.DOCUMENT_PAIR_NOT_FOUND)
    fusion_state = document_fusion.read_state(subject_id)
    doc = fusion_state.get("documents", {}).get(document_id)
    if not isinstance(doc, dict):
        raise WorkbenchError(WorkbenchCode.DOCUMENT_FUSION_NOT_READY)
    view = document_pairs.document_view(subject_id, document, state=pair_state, include_alignment=False)
    if document_fusion._stale(doc, document, view):
        raise WorkbenchError(WorkbenchCode.DOCUMENT_FUSION_STALE)
    preview = document_fusion.compose(subject_id, document_id)
    return document, doc, fusion_state, preview


def _manual_conflict(subject_id: str, material_id: str) -> bool:
    try:
        identity = material_text.current_text_identity(subject_id, material_id)
    except Exception:
        return False
    return bool(identity.get("user_edited"))


def publish(subject_id: str, document_id: str, **kwargs) -> dict:
    # The catalog, KB manifest and fusion document are one snapshot. Computing
    # them before the subject lock could overwrite a concurrent upload/edit.
    with subject_operations.acquire_activity(subject_id, kind="document-fusion-publication"):
        with json_store.json_transaction(store.subject_dir(subject_id)):
            recover(subject_id)
            return _publish_locked(subject_id, document_id, **kwargs)


def _publish_locked(
    subject_id: str,
    document_id: str,
    *,
    request_id: str,
    expected_fusion_revision: str,
    expected_document_revision: str,
    expected_alignment_revision: str,
    expected_active_publication_id: str | None = None,
    accept_partial: bool = False,
    confirm_replace_manual: bool = False,
    expected_manual_text_revision: str | None = None,
) -> dict:
    request_id = require_uuid4(request_id)
    expected_fusion_revision = require_revision(expected_fusion_revision)
    document, doc, fusion_state, preview = _composition(subject_id, document_id)
    command_digest = contracts.digest("fusion-publish-command", {
        "document_id": document_id,
        "expected_fusion_revision": expected_fusion_revision,
        "expected_document_revision": expected_document_revision,
        "expected_alignment_revision": expected_alignment_revision,
        "expected_active_publication_id": expected_active_publication_id,
        "accept_partial": accept_partial,
        "confirm_replace_manual": confirm_replace_manual,
        "expected_manual_text_revision": expected_manual_text_revision,
    })
    prior = (doc.get("publication_requests") or {}).get(request_id)
    if isinstance(prior, dict):
        if prior.get("digest") != command_digest:
            raise WorkbenchError(WorkbenchCode.IDEMPOTENCY_CONFLICT)
        return copy.deepcopy(prior.get("result") or {})
    if str(doc.get("revision") or "") != expected_fusion_revision:
        raise WorkbenchError(WorkbenchCode.REVISION_CONFLICT)
    if str(document.get("revision") or "") != str(expected_document_revision):
        raise WorkbenchError(WorkbenchCode.REVISION_CONFLICT)
    if str((document.get("alignment") or {}).get("revision") or "") != str(expected_alignment_revision):
        raise WorkbenchError(WorkbenchCode.DOCUMENT_ALIGNMENT_STALE)
    if expected_active_publication_id not in (None, "", doc.get("active_publication_id")):
        raise WorkbenchError(WorkbenchCode.REVISION_CONFLICT)
    if not preview["blocks"]:
        raise WorkbenchError(WorkbenchCode.DOCUMENT_FUSION_INVALID, detail="没有已采用的片段，不能发布统一正文。")
    summary = preview["summary"]
    pending = preview.get("pending") or []
    quality_rows = [block.get("quality_assessment") for block in preview["blocks"]]
    quality = quality_contracts.quality_summary(quality_rows)
    quality_pending = []
    for block in preview["blocks"]:
        assessment = block.get("quality_assessment") or {}
        for issue in assessment.get("issues") or []:
            quality_pending.append({"logical_unit_id": block.get("logical_unit_id"),
                                    "segment_id": block.get("segment_id"), **dict(issue)})
    for row in pending:
        quality_pending.append({"logical_unit_id": row.get("logical_unit_id"),
                                "segment_id": row.get("segment_id"),
                                "code": "missing_candidate", "certainty": "uncertain",
                                "observed_difference": "该区域尚未采用正文。",
                                "requires_review": True})
    known_gap = any(contracts.blocks_full_publication(row or {}) for row in quality_rows)
    if known_gap and not accept_partial:
        raise WorkbenchError(WorkbenchCode.DOCUMENT_QUALITY_GAP,
                             detail="仍有内容缺漏或原文差异待核对。请先核对，或选择部分发布。")
    if pending and not accept_partial:
        raise WorkbenchError(WorkbenchCode.DOCUMENT_FUSION_NOT_READY,
                             detail="仍有未采用或未匹配页面。请逐页采用，或明确接受部分发布。")
    if any(row.get("critical") and row.get("state") == "unresolved"
           for block in preview["blocks"] for row in block.get("conflicts") or []):
        raise WorkbenchError(WorkbenchCode.DOCUMENT_FUSION_INVALID,
                             detail="关键冲突仍未处理，不能用一键发布绕过核对。")
    body = str(preview["body"])
    if not body.strip():
        raise WorkbenchError(WorkbenchCode.DOCUMENT_FUSION_INVALID)
    filename = _filename(document_id)
    existing = None
    try:
        rows, _revision, _legacy = material_catalog.effective_materials(subject_id, include_deleted=True)
        existing = next((dict(row) for row in rows
                         if row.get("derivation_kind") == "paired_fusion"
                         and str(row.get("document_id") or "") == document_id), None)
    except Exception:
        existing = None
    if existing is not None:
        kind = str(existing.get("kind") or "textbook")
        mid = str(existing["material_id"])
    else:
        kind = _material_kind(subject_id, document)
        mid = material_catalog.material_id_for(subject_id, kind, filename)
    if existing is not None and existing.get("derivation_kind") not in (None, "paired_fusion"):
        raise WorkbenchError(WorkbenchCode.DOCUMENT_FUSION_INVALID, detail="统一正文内部文件名与已有原件冲突。")
    if existing is not None and existing.get("document_id") not in (None, document_id):
        raise WorkbenchError(WorkbenchCode.DOCUMENT_FUSION_INVALID, detail="统一正文身份属于另一份资料。")
    text_state_after = None
    replaced_text_revision = ""
    if existing is not None and _manual_conflict(subject_id, mid):
        if not confirm_replace_manual:
            raise WorkbenchError(WorkbenchCode.DOCUMENT_FUSION_INVALID,
                                 detail="统一正文已有用户人工修改；必须明确确认替换后才会生成新发布。")
        identity = material_text.current_text_identity(subject_id, mid, record=existing)
        replaced_text_revision = str(identity.get("text_revision") or "")
        if replaced_text_revision != expected_manual_text_revision:
            raise WorkbenchError(WorkbenchCode.REVISION_CONFLICT, detail="人工正文已变化，请重新查看当前版本后确认替换。")
        prepared = material_text.prepare_clear_user_override(
            subject_id, mid,
            expected_text_revision=str(identity.get("text_revision") or ""),
            expected_material_revision=str(existing.get("revision") or ""),
        )
        if prepared is not None:
            text_state_after = prepared[0]
    kb_name, kb_dir, raw_dir = _kb_for(subject_id, document, existing)
    publication_id = _publication_id(document_id, str(doc.get("candidate_digest") or ""), body,
                                     replaced_text_revision)
    text_revision = "ftxt_" + _sha(body)[:24]
    frozen_revision = new_revision("dfrev_", {"previous": doc.get("revision"), "publication": publication_id})
    provenance = {
        "schema_version": 1,
        "derivation_kind": "paired_fusion",
        "algorithm_version": contracts.FUSION_ALGORITHM_VERSION,
        "document_id": document_id,
        "publication_id": publication_id,
        "effective_material_id": mid,
        "alignment_revision": doc.get("alignment_revision"),
        "fusion_revision": frozen_revision,
        "candidate_digest": doc.get("candidate_digest"),
        "source_set_digest": doc.get("source_set_digest"),
        "content_digest": doc.get("content_digest"),
        "quality_summary": quality,
        "quality_pending": quality_pending,
        "coverage": {
            "state": "complete" if not pending and not known_gap else "partial",
            "logical_units": summary.get("logical_units", 0),
            "segments": summary.get("segments", 0),
            "selected_segments": summary.get("selected_segments", 0),
            "pending_segments": summary.get("pending_segments", 0),
            "unresolved_critical_conflicts": summary.get("unresolved_critical_conflicts", 0),
            "pending": pending,
        },
        "segments": [
            {
                "logical_unit_id": block["logical_unit_id"],
                "segment_id": block["segment_id"],
                "output_span": block["output_span"],
                "decision": block["decision"],
                "decision_basis": block["decision_basis"],
                "user_confirmed": block["user_confirmed"],
                "source_regions": block["source_regions"],
                "region_links": block.get("region_links") or [],
                "source_candidate_ids": block["source_candidate_ids"],
                "quality_assessment": block.get("quality_assessment"),
                "quality_confirmations": [dict(c) for c in (doc.get("quality_confirmations") or {}).values()
                                          if c.get("candidate_id") in block["source_candidate_ids"]],
                "conflicts": block["conflicts"],
            }
            for block in preview["blocks"]
        ],
        "pending": pending,
        "text_sha256": _sha(body),
        "replaced_user_text_revision": replaced_text_revision or None,
        "created_at": utc_now(),
    }
    provenance_revision = "fprov_" + contracts.digest("fusion-provenance", provenance)[:24]
    content_revision = "ftext_" + contracts.digest("fusion-body", [text_revision, provenance_revision])[:24]
    publication = {
        "publication_id": publication_id,
        "algorithm_version": contracts.FUSION_ALGORITHM_VERSION,
        "document_id": document_id,
        "effective_material_id": mid,
        "text_revision": text_revision,
        "provenance_revision": provenance_revision,
        "content_revision": content_revision,
        "alignment_revision": doc.get("alignment_revision"),
        "fusion_revision": frozen_revision,
        "candidate_digest": doc.get("candidate_digest"),
        "source_set_digest": doc.get("source_set_digest"),
        "content_digest": doc.get("content_digest"),
        "coverage": copy.deepcopy(provenance["coverage"]),
        "quality_summary": copy.deepcopy(quality),
        "quality_pending": copy.deepcopy(quality_pending),
        "conflicts": [dict(row) for unit in doc.get("units") or [] for seg in unit.get("segments") or []
                      for row in seg.get("conflicts") or []],
        "status": "complete" if not pending and not known_gap else "partial",
        "body_sha256": _sha(body),
        "display_name": str(document.get("title") or "统一正文") + " · 统一正文",
        "created_at": utc_now(),
        "derivation_kind": "paired_fusion",
        "kb_name": kb_name,
        "filename": filename,
    }
    version_dir = store.subject_dir(subject_id) / "document_fusion_versions" / publication_id
    body_path, provenance_path = version_dir / "body.md", version_dir / "provenance.json"
    storage = uploads.materials_path(subject_id, kind) / filename
    raw = raw_dir / filename
    now = utc_now()
    row = {
        **(existing or {}),
        "material_id": mid,
        "subject_id": subject_id,
        "revision": "matrev_" + contracts.digest("fusion-material", [publication_id, content_revision, provenance_revision])[:24],
        "filename": filename,
        "kind": kind,
        "representation": "document",
        "sha256": _sha(body),
        "size_bytes": len(body.encode("utf-8")),
        "mime_type": "text/markdown",
        "kb_name": kb_name,
        "lecture_id": None,
        "origin_material_id": None,
        "index_state": "stale" if existing and existing.get("index_state") in {"indexed", "stale", "indexing", "queued"} else "not_indexed",
        "active_job_id": None,
        "deleted": False,
        "exam_year": None,
        "term": None,
        "created_at": (existing or {}).get("created_at") or now,
        "updated_at": now,
        "storage_path": str(storage.relative_to(store.subject_dir(subject_id))),
        "raw_path": str(raw.relative_to(store.subject_dir(subject_id))),
        "request_id": request_id,
        "derivation_kind": "paired_fusion",
        "algorithm_version": contracts.FUSION_ALGORITHM_VERSION,
        "document_id": document_id,
        "fusion_publication_id": publication_id,
        "content_revision": content_revision,
        "provenance_revision": provenance_revision,
        "display_name": publication["display_name"],
        "managed": True,
    }
    rows, _revision, _legacy = material_catalog.effective_materials(subject_id, include_deleted=True)
    rows = [dict(item) for item in rows]
    rows = [item for item in rows if item.get("material_id") != mid] + [row]
    catalog = {"schema_version": 1, "revision": new_revision("cat_", rows), "materials": rows}
    material_catalog._validate_catalog(catalog, subject_id=subject_id)
    raw_files = material_manifest.source_files(raw_dir) if raw_dir.exists() else []
    raw_files = [item for item in raw_files if item.get("path") != filename]
    raw_files.append({"path": filename, "size": len(body.encode("utf-8")), "sha256": _sha(body)})
    manifest = material_manifest.build_manifest(
        subject_id=subject_id, kb_name=kb_name,
        files=sorted(raw_files, key=lambda item: str(item["path"])),
    )
    knowledge = store.load_knowledge_records(subject_id)
    kb_record = next((item for item in knowledge if item.get("kb_name") == kb_name), None)
    if kb_record is None:
        knowledge.append({"kb_name": kb_name, "type": "textbook", "documents": len(raw_files),
                          "kb_id": store.new_kb_id(), "created_at": now})
    else:
        kb_record["documents"] = len(raw_files)
    new_doc = copy.deepcopy(doc)
    new_doc["publications"] = {**(new_doc.get("publications") or {}), publication_id: publication}
    new_doc["active_publication_id"] = publication_id
    new_doc["revision"] = frozen_revision
    publication["fusion_revision"] = frozen_revision
    new_doc["publications"][publication_id] = publication
    new_fusion_state = {**fusion_state, "documents": {**(fusion_state.get("documents") or {}),
                                                       document_id: new_doc}}
    new_fusion_state["revision"] = new_revision("dfus_", new_fusion_state["documents"])
    result = {
        "document_id": document_id,
        "fusion_revision": new_doc["revision"],
        "collection_revision": new_fusion_state["revision"],
        "publication": contracts.publication_public(publication),
        "publication_current": True,
        "preview": preview,
        "duplicate": False,
    }
    publication_requests = dict(new_doc.get("publication_requests") or {})
    publication_requests[request_id] = {"digest": command_digest, "result": result, "at": utc_now()}
    while len(publication_requests) > 300:
        publication_requests.pop(next(iter(publication_requests)))
    new_doc["publication_requests"] = publication_requests
    new_fusion_state = {**fusion_state, "documents": {**(fusion_state.get("documents") or {}),
                                                       document_id: new_doc}}
    new_fusion_state["revision"] = new_revision("dfus_", new_fusion_state["documents"])
    result["collection_revision"] = new_fusion_state["revision"]
    with subject_operations.acquire_activity(subject_id, kind="document-fusion-publication"):
        with json_store.json_transaction(store.subject_dir(subject_id)):
            recover(subject_id)
            # Revalidate every mutable identity only after taking the lock.
            locked_fusion = document_fusion.read_state(subject_id)
            locked_doc = (locked_fusion.get("documents") or {}).get(document_id) or {}
            if str(locked_doc.get("revision") or "") != expected_fusion_revision:
                raise WorkbenchError(WorkbenchCode.REVISION_CONFLICT)
            if locked_doc.get("active_publication_id") != expected_active_publication_id:
                raise WorkbenchError(WorkbenchCode.REVISION_CONFLICT)
            locked_pair = document_pairs.read_state(subject_id)
            locked_document = document_pairs._find_any(locked_pair, document_id)
            if locked_document is None or str(locked_document.get("revision") or "") != str(expected_document_revision):
                raise WorkbenchError(WorkbenchCode.REVISION_CONFLICT)
            if str(document_pairs._stored_source_digest(subject_id, locked_document) or "") != str(doc.get("source_set_digest") or ""):
                raise WorkbenchError(WorkbenchCode.DOCUMENT_FUSION_STALE)
            try:
                locked_record = material_catalog.find_material(subject_id, mid)[0]
            except WorkbenchError:
                locked_record = None
            if (locked_record or {}).get("revision") != (existing or {}).get("revision") and not (
                locked_record is None and existing is None
            ):
                raise WorkbenchError(WorkbenchCode.REVISION_CONFLICT)
            if existing is not None and _manual_conflict(subject_id, mid) and text_state_after is None:
                raise WorkbenchError(WorkbenchCode.REVISION_CONFLICT)
            files = [
                (body_path, body),
                (provenance_path, _json(provenance)),
                (storage, body),
                (raw, body),
                (material_manifest.manifest_path(kb_dir), _json(manifest)),
                (store.subject_data_path(subject_id, "knowledge.json"), _json(knowledge)),
                (material_catalog.catalog_path(subject_id), _json(catalog)),
            ]
            if text_state_after is not None:
                files.append((material_text.state_path(subject_id), text_state_after))
            files.append((document_fusion.state_path(subject_id), _json(new_fusion_state)))
            _commit_files(subject_id, files)
    return result


def _read_publication_file(subject_id: str, publication: Mapping[str, Any]) -> dict | None:
    path = store.subject_dir(subject_id) / "document_fusion_versions" / str(publication.get("publication_id") or "") / "provenance.json"
    text = json_store._read_text(path)
    if text is None:
        return None
    try:
        value = json_store._strict_loads(text, source=path)
    except Exception:
        return None
    return value if isinstance(value, dict) else None


def active_publication(subject_id: str, document_id: str) -> dict | None:
    """Read-only current fusion publication; never repairs a pending write."""

    if pending_transaction(subject_id):
        return None
    try:
        fusion_state = document_fusion.read_state(subject_id)
        doc = (fusion_state.get("documents") or {}).get(document_id)
        if not isinstance(doc, dict):
            return None
        pub = (doc.get("publications") or {}).get(doc.get("active_publication_id") or "")
        if not isinstance(pub, dict) or pub.get("status") not in {"complete", "partial"}:
            return None
        pair_state = document_pairs.read_state(subject_id)
        document = document_pairs._find_any(pair_state, document_id)
        if document is None or document.get("dissolved_at"):
            return None
        from deeptutor.subjects import courseware_drafts
        if courseware_drafts.supersedes_fusion(subject_id, document, pub["publication_id"]):
            return None
        current_source = document_pairs._stored_source_digest(subject_id, document)
        if not current_source:
            return None
        if str(doc.get("source_set_digest") or "") != str(current_source):
            return None
        if str(doc.get("content_digest") or "") != str(current_source):
            return None
        if str(doc.get("alignment_revision") or "") != str((document.get("alignment") or {}).get("revision") or ""):
            return None
        if not document_fusion._publication_is_current(subject_id, document, doc, pub):
            return None
        mid = str(pub.get("effective_material_id") or "")
        record = material_catalog.find_material(subject_id, mid)[0]
        if record.get("deleted") or str(record.get("sha256") or "") != str(pub.get("body_sha256") or ""):
            return None
        if record.get("fusion_publication_id") != pub.get("publication_id"):
            return None
        body_path = store.subject_dir(subject_id) / "document_fusion_versions" / str(pub["publication_id"]) / "body.md"
        body_text = json_store._read_text(body_path)
        if body_text is None or _sha(body_text) != str(pub.get("body_sha256") or ""):
            return None
        identity = material_text.current_text_identity(subject_id, mid, record=record)
        if identity.get("user_edited"):
            return None
        try:
            resolved = material_text.resolve_material_text(subject_id, mid, record=record)
            resolved_text = "\n\n".join(str(block.get("text") or "") for block in resolved.get("blocks") or [])
            if resolved_text.strip() and contracts.normalized(resolved_text) != contracts.normalized(body_text):
                return None
        except Exception:
            return None
        sidecar = _read_publication_file(subject_id, pub)
        if sidecar is None or sidecar.get("publication_id") != pub.get("publication_id"):
            return None
        return {**dict(pub), "sidecar": sidecar, "material_id": mid}
    except Exception:
        return None


def read(subject_id: str, document_id: str) -> dict:
    fusion_state = document_fusion.read_state(subject_id)
    doc = (fusion_state.get("documents") or {}).get(document_id)
    if not isinstance(doc, dict):
        raise WorkbenchError(WorkbenchCode.DOCUMENT_FUSION_NOT_READY)
    current = active_publication(subject_id, document_id)
    return {
        "document_id": document_id,
        "fusion_revision": doc.get("revision"),
        "active_publication": contracts.publication_public(current) if current else None,
        "current": bool(current),
        "publication_current": bool(current),
        "history": [contracts.publication_public(row) for row in (doc.get("publications") or {}).values()],
        "pending_recovery": pending_transaction(subject_id),
    }


def provenance(subject_id: str, document_id: str) -> dict:
    current = active_publication(subject_id, document_id)
    if current is None:
        raise WorkbenchError(WorkbenchCode.DOCUMENT_FUSION_NOT_READY)
    sidecar = current.get("sidecar") or {}
    return {
        "document_id": document_id,
        "publication": contracts.publication_public(current),
        "sidecar": sidecar,
        "material_id": current["material_id"],
        "segments": sidecar.get("segments") or [],
        "pending": sidecar.get("pending") or [],
        "coverage": sidecar.get("coverage") or {},
    }


def provenance_for_material(subject_id: str, material_id: str) -> dict:
    """Public sidecar lookup for the effective material's preview/editor."""

    try:
        record = material_catalog.find_material(subject_id, material_id)[0]
    except WorkbenchError:
        raise WorkbenchError(WorkbenchCode.MATERIAL_NOT_FOUND)
    if record.get("derivation_kind") != "paired_fusion":
        raise WorkbenchError(WorkbenchCode.DOCUMENT_FUSION_NOT_READY)
    document_id = str(record.get("document_id") or "")
    current = active_publication(subject_id, document_id)
    if current is None or current.get("effective_material_id") != material_id:
        raise WorkbenchError(WorkbenchCode.DOCUMENT_FUSION_STALE)
    return {
        "document_id": document_id,
        "publication": contracts.publication_public(current),
        "sidecar": current.get("sidecar") or {},
        "segments": (current.get("sidecar") or {}).get("segments") or [],
        "pending": (current.get("sidecar") or {}).get("pending") or [],
        "coverage": (current.get("sidecar") or {}).get("coverage") or {},
        "material_id": material_id,
    }


def export_artifacts(subject_id: str) -> list[tuple[Path, str]]:
    out = []
    state = document_fusion.read_state(subject_id)
    for document_id in state.get("documents") or {}:
        current = active_publication(subject_id, document_id)
        if current is None:
            continue
        root = store.subject_dir(subject_id) / "document_fusion_versions" / current["publication_id"]
        for name in ("body.md", "provenance.json"):
            path = root / name
            if path.is_file() and not path.is_symlink():
                out.append((path, f"learning/document_fusion/{document_id}/{current['publication_id']}/{name}"))
    return out
