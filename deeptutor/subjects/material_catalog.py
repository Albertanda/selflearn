"""Independent material catalog for the SUB-R1 subject workbench.

The catalog is a *read-only projection* until the first explicit write.  A GET
never creates this file, a directory or a lock and never calls a model.  Two
stable identities deliberately differ:

* ``material_id`` = UUIDv5(user namespace, subject, kind, normalized filename),
  so a legacy file keeps the same id across reads and a same-name replacement
  keeps its id;
* the *content* identity is ``sha256`` + a per-material opaque ``revision``,
  which changes when bytes are replaced.

C07's ``subject_sources.json`` and ``subject_index_state.json`` remain the
source/index proof.  This module only adds the logical material identity; it
does not replace either file.
"""

from __future__ import annotations

from contextlib import contextmanager
import hashlib
import json
import mimetypes
import os
from pathlib import Path
import stat
from typing import Any, Iterable, Iterator, Mapping, Sequence
import unicodedata
import uuid

from deeptutor.subjects import json_store, material_presentation, store, uploads
from deeptutor.subjects.workbench_contracts import (
    HASH_RE,
    INDEX_STATES,
    KINDS,
    MATERIAL_ID_RE,
    new_revision,
    utc_now,
)
from deeptutor.subjects.workbench_errors import WorkbenchCode, WorkbenchError

CATALOG_NAME = "materials_catalog.json"
REQUESTS_NAME = "workbench_requests.json"
SCHEMA_VERSION = 1
_READ_CHUNK = 1 << 20
_CONTROL = None

#: Old upload types are accepted as kinds; only these seven public kinds leave
#: the API, so a legacy value is mapped rather than echoed.
_KIND_ALIASES = {"lecture": "lecture", "other": "other"}
_AUDIO = set(uploads.AUDIO_EXTENSIONS)
_TRANSCRIPT_SUFFIX = uploads.TRANSCRIPT_SUFFIX


def _nfc(value: str) -> str:
    return unicodedata.normalize("NFC", value)


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for block in iter(lambda: handle.read(_READ_CHUNK), b""):
            digest.update(block)
    return digest.hexdigest()


def _size(path: Path) -> int:
    return int(os.lstat(path).st_size)


def _is_regular(path: Path) -> bool:
    try:
        info = os.lstat(path)
    except FileNotFoundError:
        return False
    return stat.S_ISREG(info.st_mode) and not stat.S_ISLNK(info.st_mode)


def _subject_digest(subject_id: str) -> str:
    return hashlib.sha256(subject_id.encode("utf-8")).hexdigest()[:12]


def _user_namespace() -> uuid.UUID:
    # ``store.subjects_root`` is the current user's workspace root.  Deriving
    # the namespace from it keeps ids stable for a user and distinct between
    # users without reading any file content.
    root = store.subjects_root()
    return uuid.uuid5(uuid.NAMESPACE_URL, f"selflearn-subject-materials:{root}")


def material_id_for(subject_id: str, kind: str, filename: str) -> str:
    normalized = _nfc(str(filename))
    namespace = _user_namespace()
    value = f"{subject_id}\0{kind}\0{normalized}"
    return f"mat_{uuid.uuid5(namespace, value).hex}"


def _mime_for(filename: str) -> str:
    guessed, _ = mimetypes.guess_type(filename)
    return guessed or "application/octet-stream"


def _representation(filename: str) -> str:
    lower = filename.lower()
    suffix = Path(lower).suffix
    if lower.endswith(_TRANSCRIPT_SUFFIX):
        return "raw_transcript"
    if suffix in _AUDIO:
        return "recording"
    return "document"


def _internal_fields(record: Mapping[str, Any]) -> dict:
    return {
        "storage_path": str(record.get("storage_path") or ""),
        "raw_path": str(record.get("raw_path") or ""),
        "request_id": str(record.get("request_id") or ""),
    }


def _public(record: Mapping[str, Any]) -> dict:
    fields = {
        "material_id",
        "subject_id",
        "revision",
        "filename",
        "kind",
        "representation",
        "sha256",
        "size_bytes",
        "mime_type",
        "kb_name",
        "lecture_id",
        "origin_material_id",
        "index_state",
        "active_job_id",
        "deleted",
        "exam_year",
        "term",
        "created_at",
        "updated_at",
    }
    out = {key: record.get(key) for key in fields}
    out["deleted"] = bool(out.get("deleted"))
    out["exam_year"] = out.get("exam_year")
    out["term"] = out.get("term")
    if record.get("representation") == "lecture_signals":
        from deeptutor.subjects import lesson_signal_publication

        out.update({key: record.get(key) for key in (
            "lesson_id", "publication_id", "content_revision", "provenance_revision",
            "snapshot_hash", "display_name", "coverage", "publication_status", "managed",
        )})
        view = lesson_signal_publication.material_view(str(record["subject_id"]), record)
        out["lesson_signal_state"] = view
        if not view["current"]:
            out["index_state"] = "stale"
        elif view["empty"]:
            out["index_state"] = "empty"
    if record.get("lecture_projection") and record.get("subject_id"):
        from deeptutor.subjects import lecture_projection
        if not lecture_projection.is_current(str(record["subject_id"]), record):
            out["index_state"] = "stale"
    return out


def public_material(record: Mapping[str, Any]) -> dict:
    """A client Material; internal storage names never leave the server."""
    return _public(record)


def _validate_catalog(payload: Any, *, subject_id: str) -> dict:
    if not isinstance(payload, dict):
        raise json_store.corrupt_error(CATALOG_NAME, "顶层不是对象")
    if set(payload) != {"schema_version", "revision", "materials"}:
        raise json_store.corrupt_error(CATALOG_NAME, "字段与材料目录不一致")
    if payload.get("schema_version") != SCHEMA_VERSION:
        raise json_store.corrupt_error(CATALOG_NAME, "材料目录版本不受支持")
    revision = payload.get("revision")
    if not isinstance(revision, str) or not revision or len(revision) > 256:
        raise json_store.corrupt_error(CATALOG_NAME, "材料目录 revision 非法")
    rows = payload.get("materials")
    if not isinstance(rows, list):
        raise json_store.corrupt_error(CATALOG_NAME, "materials 必须是数组")
    seen: set[str] = set()
    for index, row in enumerate(rows):
        if not isinstance(row, dict):
            raise json_store.corrupt_error(CATALOG_NAME, "材料条目必须是对象", index=index)
        if row.get("subject_id") != subject_id:
            raise json_store.corrupt_error(CATALOG_NAME, "材料条目不属于当前科目", index=index)
        material_id = row.get("material_id")
        if not isinstance(material_id, str) or MATERIAL_ID_RE.fullmatch(material_id) is None:
            raise json_store.corrupt_error(CATALOG_NAME, "材料 id 非法", index=index)
        if material_id in seen:
            raise json_store.corrupt_error(CATALOG_NAME, "材料 id 重复", index=index)
        seen.add(material_id)
        if row.get("kind") not in KINDS:
            raise json_store.corrupt_error(CATALOG_NAME, "材料类别非法", index=index)
        if row.get("index_state") not in INDEX_STATES:
            raise json_store.corrupt_error(CATALOG_NAME, "材料索引状态非法", index=index)
        if row.get("representation") == "lecture_signals" and (
            not all(isinstance(row.get(key), str) and row[key] for key in (
                "lesson_id", "publication_id", "content_revision", "provenance_revision", "snapshot_hash"
            )) or row.get("managed") is not True
        ):
            raise json_store.corrupt_error(CATALOG_NAME, "课堂重点资料来源信息非法", index=index)
        digest = row.get("sha256")
        if not isinstance(digest, str) or HASH_RE.fullmatch(digest) is None:
            raise json_store.corrupt_error(CATALOG_NAME, "材料摘要非法", index=index)
        if not isinstance(row.get("filename"), str) or not row["filename"]:
            raise json_store.corrupt_error(CATALOG_NAME, "材料文件名非法", index=index)
        if not isinstance(row.get("revision"), str) or not row["revision"]:
            raise json_store.corrupt_error(CATALOG_NAME, "材料 revision 非法", index=index)
    return payload


def catalog_path(subject_id: str) -> Path:
    return store.subject_data_path(subject_id, CATALOG_NAME)


def requests_path(subject_id: str) -> Path:
    return store.subject_data_path(subject_id, REQUESTS_NAME)


def read_catalog(subject_id: str) -> dict | None:
    """Strict read; a missing file is ``None`` and never creates anything."""
    path = catalog_path(subject_id)
    text = json_store._read_text(path)
    if text is None:
        return None
    payload = json_store._strict_loads(text, source=path)
    return _validate_catalog(payload, subject_id=subject_id)


def _public_kind(kind: Any) -> str:
    return str(kind) if kind in KINDS else "other"


def _legacy_scan(subject_id: str) -> tuple[list[dict], str]:
    """Build the read-only legacy projection; no directory is created."""
    records = store.load_knowledge_records(subject_id)
    kb_by_kind: dict[str, str] = {}
    for record in records:
        kb_name = record.get("kb_name")
        kind = record.get("type")
        if isinstance(kb_name, str) and isinstance(kind, str):
            kb_by_kind.setdefault(_public_kind(kind), kb_name)

    rows: list[dict] = []
    seen_paths: set[tuple[str, str]] = set()
    kinds = sorted(set(kb_by_kind) | set(KINDS))
    for kind in kinds:
        if kind not in KINDS:
            continue
        directory = uploads.materials_path(subject_id, kind, create=False)
        if not directory.is_dir() or directory.is_symlink():
            continue
        kb_name = kb_by_kind.get(kind, uploads.kb_name_for_type(kind))
        try:
            children = sorted(directory.iterdir(), key=lambda item: item.name)
        except OSError as exc:
            raise json_store.corrupt_error(CATALOG_NAME, f"无法读取 {kind} 材料目录") from exc
        for child in children:
            if child.name.startswith(".") or not _is_regular(child):
                continue
            relative = f"materials/{kind}/{child.name}"
            key = (kind, _nfc(child.name))
            if key in seen_paths:
                continue
            seen_paths.add(key)
            try:
                size = _size(child)
                from deeptutor.subjects.material_manifest import _sha256_file
                digest = _sha256_file(child)
            except OSError as exc:
                raise json_store.corrupt_error(CATALOG_NAME, f"无法读取材料 {child.name}") from exc
            representation = _representation(child.name)
            stamp = _stamp_from_mtime(child)
            rows.append(
                {
                    "material_id": material_id_for(subject_id, kind, child.name),
                    "subject_id": subject_id,
                    "revision": _material_revision(subject_id, kind, child.name, digest),
                    "filename": child.name,
                    "kind": kind,
                    "representation": representation,
                    "sha256": digest,
                    "size_bytes": size,
                    "mime_type": _mime_for(child.name),
                    "kb_name": kb_name,
                    "lecture_id": None,
                    "origin_material_id": None,
                    "index_state": "not_indexed",
                    "active_job_id": None,
                    "deleted": False,
                    "exam_year": None,
                    "term": None,
                    "created_at": stamp,
                    "updated_at": stamp,
                    "storage_path": relative,
                    "raw_path": f"knowledge_bases/{kb_name}/raw/{child.name}",
                    "request_id": "",
                }
            )
    fingerprint = hashlib.sha256(
        json.dumps(
            [
                [
                    row["kb_name"],
                    row["kind"],
                    row["storage_path"],
                    row["size_bytes"],
                    row["sha256"],
                ]
                for row in sorted(rows, key=lambda item: item["material_id"])
            ],
            ensure_ascii=False,
            separators=(",", ":"),
        ).encode("utf-8")
    ).hexdigest()
    return rows, f"legacy:{fingerprint}"


def _stamp_from_mtime(path: Path) -> str:
    from datetime import datetime, timezone

    try:
        value = path.stat().st_mtime
    except OSError:
        value = 0
    return datetime.fromtimestamp(value, tz=timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def _material_revision(subject_id: str, kind: str, filename: str, digest: str) -> str:
    seed = f"{subject_id}\0{kind}\0{_nfc(filename)}\0{digest}"
    return "matrev_" + hashlib.sha256(seed.encode()).hexdigest()[:24]


def material_revision_for(subject_id: str, kind: str, filename: str, digest: str) -> str:
    """Public helper for planning an upload before the catalog write."""
    return _material_revision(subject_id, kind, filename, digest)


def _legacy_public(rows: Sequence[dict]) -> list[dict]:
    return [_public(row) for row in rows]


def effective_materials(subject_id: str, *, include_deleted: bool = False) -> tuple[list[dict], str, bool]:
    """Return ``(internal records, revision, legacy)`` without any write."""
    catalog = read_catalog(subject_id)
    if catalog is not None:
        rows = [dict(row) for row in catalog["materials"]]
        if not include_deleted:
            rows = [row for row in rows if not row.get("deleted")]
        return rows, str(catalog["revision"]), False
    rows, revision = _legacy_scan(subject_id)
    if not include_deleted:
        rows = [row for row in rows if not row.get("deleted")]
    return rows, revision, True


def list_materials(
    subject_id: str,
    *,
    kind: str | None = None,
    include_deleted: bool = False,
) -> tuple[list[dict], str]:
    rows, revision, _legacy = effective_materials(subject_id, include_deleted=include_deleted)
    if kind is not None:
        rows = [row for row in rows if row.get("kind") == kind]
    rows.sort(key=lambda row: (str(row.get("kind")), str(row.get("filename")).lower(), str(row.get("material_id"))))
    return [public_material(row) for row in rows], revision


def find_material(subject_id: str, material_id: str) -> tuple[dict, str, bool]:
    if not isinstance(material_id, str) or MATERIAL_ID_RE.fullmatch(material_id) is None:
        raise WorkbenchError(WorkbenchCode.MATERIAL_NOT_FOUND)
    rows, revision, legacy = effective_materials(subject_id, include_deleted=True)
    for row in rows:
        if row.get("material_id") == material_id:
            return dict(row), revision, legacy
    raise WorkbenchError(WorkbenchCode.MATERIAL_NOT_FOUND)


def request_digest(scope: str, payload: Any) -> str:
    blob = json.dumps([scope, payload], ensure_ascii=False, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()


def read_requests(subject_id: str) -> dict:
    path = requests_path(subject_id)
    text = json_store._read_text(path)
    if text is None:
        return {"schema_version": 1, "requests": {}}
    payload = json_store._strict_loads(text, source=path)
    if not isinstance(payload, dict) or not isinstance(payload.get("requests"), dict):
        raise json_store.corrupt_error(REQUESTS_NAME, "请求记录不是对象")
    return payload


def lookup_request(subject_id: str, request_id: str, digest: str) -> dict | None:
    payload = read_requests(subject_id)
    row = payload["requests"].get(request_id)
    if row is None:
        return None
    if row.get("digest") != digest:
        raise WorkbenchError(WorkbenchCode.IDEMPOTENCY_CONFLICT)
    result = row.get("result")
    return dict(result) if isinstance(result, dict) else None


def remember_request(subject_id: str, request_id: str, digest: str, result: dict) -> None:
    """Persist an idempotent write result (public wrapper for mutations)."""
    with _subject_catalog_transaction(subject_id):
        _remember_request(subject_id, request_id, digest, result)


def _remember_request(subject_id: str, request_id: str, digest: str, result: dict) -> None:
    payload = read_requests(subject_id)
    rows = payload["requests"]
    rows[request_id] = {"digest": digest, "result": result, "at": utc_now()}
    # Keep the sidecar bounded; replay is a short-lived convenience, not an
    # audit log.  A request older than the retained 500 can be repeated safely
    # only when the caller's expected revision still matches.
    if len(rows) > 500:
        ordered = sorted(rows.items(), key=lambda item: str(item[1].get("at") or ""))
        for key, _value in ordered[: len(rows) - 500]:
            rows.pop(key, None)
    json_store.atomic_write_object(requests_path(subject_id), payload)


@contextmanager
def _subject_catalog_transaction(subject_id: str) -> Iterator[None]:
    directory = store.subject_dir(subject_id)
    with json_store.json_transaction(directory):
        yield


def _validate_row_paths(subject_id: str, row: Mapping[str, Any]) -> tuple[Path, Path]:
    directory = store.subject_dir(subject_id)
    storage = json_store.confined(directory, directory / str(row.get("storage_path") or ""))
    raw = json_store.confined(directory, directory / str(row.get("raw_path") or ""))
    return storage, raw


def _legacy_rows_for_write(subject_id: str, expected_revision: str) -> list[dict]:
    rows, revision = _legacy_scan(subject_id)
    if revision != expected_revision:
        raise WorkbenchError(WorkbenchCode.REVISION_CONFLICT)
    return rows


def _same_name(rows: Iterable[Mapping[str, Any]], kind: str, filename: str) -> Mapping[str, Any] | None:
    target = _nfc(filename)
    for row in rows:
        if row.get("deleted"):
            continue
        if row.get("kind") == kind and _nfc(str(row.get("filename") or "")) == target:
            return row
    return None


def _raw_path_for(kb_name: str, filename: str) -> str:
    return f"knowledge_bases/{kb_name}/raw/{filename}"


def commit_upload(
    subject_id: str,
    *,
    expected_revision: str,
    kind: str,
    files: Sequence[dict],
    job_id: str,
    request_id: str,
    digest: str,
    replacements: Mapping[int, Mapping[str, Any]] | None = None,
    presentation_intent: Mapping[str, Any] | None = None,
) -> dict:
    """Publish the catalog side of one already-staged document batch.

    Called *last* inside ``uploads.commit_documents``: the bytes, manifest,
    KB record and reservation are already in place.  Any failure here raises
    and the caller's rollback removes those bytes.  The catalog write itself is
    atomic and occurs inside the same short subject transaction.
    """
    if kind not in KINDS:
        raise WorkbenchError(WorkbenchCode.INVALID_INPUT)
    replacements = replacements or {}
    with _subject_catalog_transaction(subject_id):
        catalog = read_catalog(subject_id)
        if catalog is None:
            rows = _legacy_rows_for_write(subject_id, expected_revision)
            revision = new_revision("cat_", rows)
            legacy = True
        else:
            if catalog["revision"] != expected_revision:
                raise WorkbenchError(WorkbenchCode.REVISION_CONFLICT)
            rows = [dict(item) for item in catalog["materials"]]
            revision = str(catalog["revision"])
            legacy = False
        now = utc_now()
        result_ids: list[str] = []
        for index, item in enumerate(files):
            filename = _nfc(str(item["filename"]))
            digest_value = str(item["sha256"])
            size = int(item["size"])
            existing = _same_name(rows, kind, filename)
            replacement = replacements.get(index)
            if existing is not None:
                if replacement is None:
                    raise WorkbenchError(
                        WorkbenchCode.SOURCE_CHANGED,
                        detail="same-kind same-name material already exists",
                    )
                if replacement.get("material_id") != existing["material_id"]:
                    raise WorkbenchError(WorkbenchCode.REVISION_CONFLICT)
                if replacement.get("expected_material_revision") != existing["revision"]:
                    raise WorkbenchError(WorkbenchCode.REVISION_CONFLICT)
                target = existing
                target["revision"] = str(item.get("revision") or new_revision("matrev_", [target["material_id"], digest_value]))
                target["sha256"] = digest_value
                target["size_bytes"] = size
                target["mime_type"] = str(item.get("mime_type") or _mime_for(filename))
                target["updated_at"] = now
                target["index_state"] = "queued"
                target["active_job_id"] = job_id
                target["deleted"] = False
                target["request_id"] = request_id
            else:
                if replacement is not None:
                    raise WorkbenchError(WorkbenchCode.MATERIAL_NOT_FOUND)
                material_id = str(item.get("material_id") or material_id_for(subject_id, kind, filename))
                if any(row.get("material_id") == material_id for row in rows):
                    material_id = f"mat_{uuid.uuid4()}"
                kb_name = uploads.kb_name_for_type(kind)
                target = {
                    "material_id": material_id,
                    "subject_id": subject_id,
                    "revision": str(item.get("revision") or new_revision("matrev_", [material_id, digest_value])),
                    "filename": filename,
                    "kind": kind,
                    "representation": _representation(filename),
                    "sha256": digest_value,
                    "size_bytes": size,
                    "mime_type": str(item.get("mime_type") or _mime_for(filename)),
                    "kb_name": kb_name,
                    "lecture_id": None,
                    "origin_material_id": None,
                    "index_state": "queued",
                    "active_job_id": job_id,
                    "deleted": False,
                    "exam_year": None,
                    "term": None,
                    "created_at": now,
                    "updated_at": now,
                    "storage_path": f"materials/{kind}/{filename}",
                    "raw_path": _raw_path_for(kb_name, filename),
                    "request_id": request_id,
                }
                rows.append(target)
            result_ids.append(target["material_id"])
        new_catalog = {"schema_version": SCHEMA_VERSION, "revision": new_revision("cat_", rows), "materials": rows}
        _validate_catalog(new_catalog, subject_id=subject_id)
        before_catalog = read_catalog(subject_id)
        before_requests = read_requests(subject_id)
        requests_existed = requests_path(subject_id).exists()
        meta_file = material_presentation.meta_path(subject_id)
        before_meta = meta_file.read_bytes() if meta_file.is_file() else None
        before_meta_state = material_presentation.read_meta(subject_id)
        active = {
            str(row["material_id"]): dict(row)
            for row in rows
            if not row.get("deleted")
        }
        metadata_result: dict[str, Any] = {}
        after_meta = before_meta_state
        if presentation_intent is not None:
            after_meta, metadata_result = material_presentation.apply_upload_metadata(
                before_meta_state,
                kind=kind,
                material_ids=result_ids,
                active=active,
                file_updates=presentation_intent.get("file_updates") or (),
                item_id=presentation_intent.get("item_id"),
                item_expected_revision=presentation_intent.get("item_expected_revision"),
                new_item=presentation_intent.get("new_item"),
            )
            metadata_result["meta_revision"] = after_meta["revision"]
        result = {
            "material_ids": result_ids,
            "catalog_revision": new_catalog["revision"],
            "legacy_initialized": legacy,
            "job_id": job_id,
            "metadata": metadata_result,
        }
        meta_changed = (
            presentation_intent is not None
            and after_meta.get("revision") != before_meta_state.get("revision")
        )
        try:
            if meta_changed:
                json_store.atomic_write_object(meta_file, after_meta)
            json_store.atomic_write_object(catalog_path(subject_id), new_catalog)
            _remember_request(subject_id, request_id, digest, result)
        except BaseException:
            if before_catalog is None:
                catalog_path(subject_id).unlink(missing_ok=True)
            else:
                json_store.atomic_write_object(catalog_path(subject_id), before_catalog)
            if before_meta is None:
                meta_file.unlink(missing_ok=True)
            else:
                json_store.atomic_write_object(
                    meta_file, json.loads(before_meta.decode("utf-8"))
                )
            if requests_existed:
                json_store.atomic_write_object(requests_path(subject_id), before_requests)
            else:
                requests_path(subject_id).unlink(missing_ok=True)
            raise
        return result


def mark_job_state(
    subject_id: str,
    *,
    job_id: str,
    kb_name: str,
    state: str,
    material_ids: Sequence[str] | None = None,
    expected_catalog_revision: str | None = None,
) -> str:
    """Update only the index-state fields, never a material's content revision."""
    if state not in INDEX_STATES:
        raise ValueError("invalid material index state")
    with _subject_catalog_transaction(subject_id):
        catalog = read_catalog(subject_id)
        if catalog is None:
            return ""
        if expected_catalog_revision is not None and catalog["revision"] != expected_catalog_revision:
            # A later structural write advanced the catalog.  Index state is
            # still safe to merge for the same material ids, which is why this
            # check is deliberately not a 409 for a background finalizer.
            pass
        targets = set(material_ids or ())
        changed = False
        for row in catalog["materials"]:
            if row.get("kb_name") != kb_name:
                continue
            if targets and row.get("material_id") not in targets:
                continue
            if row.get("deleted"):
                continue
            if row.get("index_state") != state or row.get("active_job_id") != (None if state in ("indexed", "failed") else job_id):
                row["index_state"] = state
                row["active_job_id"] = None if state in ("indexed", "failed", "empty", "not_indexed", "stale") else job_id
                changed = True
        if changed:
            # Index progress has its own job revision. It is not a structural
            # material change and must not invalidate a user's upload/delete
            # confirmation while an unrelated KB finishes in the background.
            _validate_catalog(catalog, subject_id=subject_id)
            json_store.atomic_write_object(catalog_path(subject_id), catalog)
        return str(catalog["revision"])


def mark_replaced_and_deleted(
    subject_id: str,
    *,
    material_id: str,
    expected_material_revision: str,
    request_id: str,
) -> dict:
    with _subject_catalog_transaction(subject_id):
        catalog = read_catalog(subject_id)
        if catalog is None:
            raise WorkbenchError(WorkbenchCode.LEGACY_REPAIR_REQUIRED)
        target = None
        for row in catalog["materials"]:
            if row.get("material_id") == material_id:
                target = row
                break
        if target is None or target.get("deleted"):
            raise WorkbenchError(WorkbenchCode.MATERIAL_NOT_FOUND)
        if target.get("revision") != expected_material_revision:
            raise WorkbenchError(WorkbenchCode.REVISION_CONFLICT)
        target["deleted"] = True
        target["index_state"] = "stale"
        target["active_job_id"] = None
        target["updated_at"] = utc_now()
        target["request_id"] = request_id
        catalog["revision"] = new_revision("cat_", catalog["materials"])
        _validate_catalog(catalog, subject_id=subject_id)
        json_store.atomic_write_object(catalog_path(subject_id), catalog)
        return {"catalog_revision": catalog["revision"], "material": dict(target)}


def sync_upload_from_disk(
    subject_id: str,
    *,
    kind: str,
    filenames: Sequence[str],
    request_id: str = "",
) -> str:
    """Keep the catalog in step with a legacy upload that already committed.

    Only records that really exist in the authoritative ``materials/<kind>``
    directory are touched.  If no catalog exists, the legacy projection already
    sees the new files read-only; the old route therefore does not create a
    catalog just to describe its own upload.
    """
    catalog = read_catalog(subject_id)
    if catalog is None:
        return ""
    directory = uploads.materials_path(subject_id, kind, create=False)
    now = utc_now()
    with _subject_catalog_transaction(subject_id):
        catalog = read_catalog(subject_id)
        if catalog is None:
            return ""
        rows = [dict(item) for item in catalog["materials"]]
        for raw_name in filenames:
            filename = _nfc(str(raw_name))
            source = directory / filename
            if not _is_regular(source):
                continue
            digest = _sha256(source)
            size = _size(source)
            existing = _same_name(rows, kind, filename)
            if existing is not None:
                existing["sha256"] = digest
                existing["size_bytes"] = size
                existing["revision"] = new_revision("matrev_", [existing["material_id"], digest])
                existing["index_state"] = "queued"
                existing["active_job_id"] = None
                existing["updated_at"] = now
                if request_id:
                    existing["request_id"] = request_id
                continue
            kb_name = uploads.kb_name_for_type(kind)
            material_id = material_id_for(subject_id, kind, filename)
            if any(row.get("material_id") == material_id for row in rows):
                material_id = f"mat_{uuid.uuid4()}"
            rows.append(
                {
                    "material_id": material_id,
                    "subject_id": subject_id,
                    "revision": new_revision("matrev_", [material_id, digest]),
                    "filename": filename,
                    "kind": kind,
                    "representation": _representation(filename),
                    "sha256": digest,
                    "size_bytes": size,
                    "mime_type": _mime_for(filename),
                    "kb_name": kb_name,
                    "lecture_id": None,
                    "origin_material_id": None,
                    "index_state": "queued",
                    "active_job_id": None,
                    "deleted": False,
                    "exam_year": None,
                    "term": None,
                    "created_at": now,
                    "updated_at": now,
                    "storage_path": f"materials/{kind}/{filename}",
                    "raw_path": _raw_path_for(kb_name, filename),
                    "request_id": request_id,
                }
            )
        payload = {
            "schema_version": SCHEMA_VERSION,
            "revision": new_revision("cat_", rows),
            "materials": rows,
        }
        _validate_catalog(payload, subject_id=subject_id)
        json_store.atomic_write_object(catalog_path(subject_id), payload)
        return str(payload["revision"])



def sync_transcripts_from_disk(
    subject_id: str,
    *,
    filenames: Sequence[str],
) -> str:
    """Project newly published ASR audio/transcript files into an existing catalog.

    The old ASR route predates the independent catalog.  With a catalog present,
    a newly finished recording must still be visible there.  This is a
    projection of already-published bytes, never a second publication and never
    a revival of a tombstoned logical material.
    """
    catalog = read_catalog(subject_id)
    if catalog is None:
        return ""
    directory = uploads.materials_path(subject_id, "lecture", create=False)
    kb_name = uploads.kb_name_for_type("lecture")
    now = utc_now()
    with _subject_catalog_transaction(subject_id):
        catalog = read_catalog(subject_id)
        if catalog is None:
            return ""
        rows = [dict(item) for item in catalog["materials"]]
        changed = False
        for raw_name in filenames:
            audio_name = _nfc(str(raw_name))
            for filename, representation, kb_type in (
                (audio_name, "recording", "lecture"),
                (f"{audio_name}{uploads.TRANSCRIPT_SUFFIX}", "raw_transcript", "lecture"),
            ):
                source = directory / filename
                if not _is_regular(source):
                    continue
                digest = _sha256(source)
                size = _size(source)
                existing = next(
                    (
                        row
                        for row in rows
                        if row.get("kind") == "lecture" and _nfc(str(row.get("filename") or "")) == filename
                    ),
                    None,
                )
                if existing is not None and existing.get("deleted"):
                    # A deleted transcript stays a tombstone. A later identical
                    # file name from a new ASR publication is a new identity.
                    existing = None
                if existing is not None:
                    new_revision_value = new_revision("matrev_", [existing["material_id"], digest])
                    if (
                        existing.get("sha256") == digest
                        and existing.get("size_bytes") == size
                        and existing.get("representation") == representation
                        and existing.get("storage_path") == f"materials/{kb_type}/{filename}"
                    ):
                        continue
                    existing.update(
                        {
                            "revision": new_revision_value,
                            "sha256": digest,
                            "size_bytes": size,
                            "mime_type": _mime_for(filename),
                            "representation": representation,
                            "storage_path": f"materials/{kb_type}/{filename}",
                            "raw_path": _raw_path_for(kb_name, filename),
                            "updated_at": now,
                        }
                    )
                    changed = True
                    continue
                material_id = material_id_for(subject_id, "lecture", filename)
                if any(row.get("material_id") == material_id for row in rows):
                    material_id = f"mat_{uuid.uuid4()}"
                rows.append(
                    {
                        "material_id": material_id,
                        "subject_id": subject_id,
                        "revision": new_revision("matrev_", [material_id, digest]),
                        "filename": filename,
                        "kind": "lecture",
                        "representation": representation,
                        "sha256": digest,
                        "size_bytes": size,
                        "mime_type": _mime_for(filename),
                        "kb_name": kb_name,
                        "lecture_id": None,
                        "origin_material_id": None,
                        "index_state": "not_indexed",
                        "active_job_id": None,
                        "deleted": False,
                        "exam_year": None,
                        "term": None,
                        "created_at": now,
                        "updated_at": now,
                        "storage_path": f"materials/{kb_type}/{filename}",
                        "raw_path": _raw_path_for(kb_name, filename),
                        "request_id": "",
                    }
                )
                changed = True
        if not changed:
            return str(catalog["revision"])
        payload = {
            "schema_version": SCHEMA_VERSION,
            "revision": new_revision("cat_", rows),
            "materials": rows,
        }
        _validate_catalog(payload, subject_id=subject_id)
        json_store.atomic_write_object(catalog_path(subject_id), payload)
        return str(payload["revision"])


def commit_cleaned_lecture(
    subject_id: str,
    *,
    expected_revision: str,
    filename: str,
    sha256: str,
    size_bytes: int,
    lecture_id: str,
    raw_revision: str,
    clean_revision: str,
    job_id: str,
    request_id: str,
    material_id: str | None,
    expected_material_revision: str | None,
    origin_material_id: str | None = None,
    material_revision: str | None = None,
    lecture_projection: Mapping[str, Any] | None = None,
) -> dict:
    """Publish only a confirmed cleaned transcript into the internal category.

    Called last from ``uploads.commit_documents``; a failure here rolls the
    lecture-notes bytes, manifest and KB record back with the existing C07
    transaction.  This module never copies the original lecture directory.
    """
    if not HASH_RE.fullmatch(str(sha256)):
        raise WorkbenchError(WorkbenchCode.INVALID_INPUT, detail="cleaned transcript hash is invalid")
    filename = _nfc(str(filename))
    if not filename or "/" in filename or "\\" in filename:
        raise WorkbenchError(WorkbenchCode.INVALID_INPUT, detail="invalid cleaned transcript filename")
    kb_name = uploads.LECTURE_NOTES_KB
    now = utc_now()
    with _subject_catalog_transaction(subject_id):
        catalog = read_catalog(subject_id)
        if catalog is None:
            raise WorkbenchError(WorkbenchCode.LEGACY_REPAIR_REQUIRED)
        if catalog["revision"] != expected_revision:
            raise WorkbenchError(WorkbenchCode.REVISION_CONFLICT)
        rows = [dict(item) for item in catalog["materials"]]
        target = None
        if material_id:
            target = next((row for row in rows if row.get("material_id") == material_id), None)
            if target is not None and target.get("deleted"):
                raise WorkbenchError(WorkbenchCode.MATERIAL_NOT_FOUND)
            if target is not None and target.get("revision") != expected_material_revision:
                raise WorkbenchError(WorkbenchCode.REVISION_CONFLICT)
        if target is None:
            target = next(
                (
                    row
                    for row in rows
                    if not row.get("deleted")
                    and row.get("lecture_id") == lecture_id
                    and row.get("representation") == "cleaned_transcript"
                    and row.get("kb_name") == kb_name
                ),
                None,
            )
            if target is not None:
                material_id = str(target["material_id"])
                if expected_material_revision and target.get("revision") != expected_material_revision:
                    raise WorkbenchError(WorkbenchCode.REVISION_CONFLICT)
        if target is None:
            material_id = str(material_id or new_revision("mat_", [lecture_id, clean_revision]))
            if any(row.get("material_id") == material_id for row in rows):
                material_id = f"mat_{uuid.uuid4()}"
            target = {
                "material_id": material_id,
                "subject_id": subject_id,
                "revision": str(material_revision or new_revision("matrev_", [material_id, sha256, clean_revision])),
                "filename": filename,
                "kind": "lecture",
                "representation": "cleaned_transcript",
                "sha256": str(sha256),
                "size_bytes": int(size_bytes),
                "mime_type": "text/plain",
                "kb_name": kb_name,
                "lecture_id": lecture_id,
                "origin_material_id": origin_material_id,
                "index_state": "queued",
                "active_job_id": job_id,
                "deleted": False,
                "exam_year": None,
                "created_at": now,
                "updated_at": now,
                "storage_path": f"materials/{uploads.LECTURE_NOTES_TYPE}/{filename}",
                "raw_path": _raw_path_for(kb_name, filename),
                "request_id": request_id,
                "import_raw_revision": raw_revision,
                "import_clean_revision": clean_revision,
                "term": (store.get_subject(subject_id) or {}).get("term") or None,
            }
            rows.append(target)
            replaced = False
        else:
            if target.get("kind") != "lecture" or target.get("representation") != "cleaned_transcript":
                raise WorkbenchError(WorkbenchCode.REVISION_CONFLICT)
            target.update(
                {
                    "revision": str(material_revision or new_revision("matrev_", [target["material_id"], sha256, clean_revision])),
                    "filename": filename,
                    "sha256": str(sha256),
                    "size_bytes": int(size_bytes),
                    "mime_type": "text/plain",
                    "kb_name": kb_name,
                    "lecture_id": lecture_id,
                    "origin_material_id": origin_material_id,
                    "storage_path": f"materials/{uploads.LECTURE_NOTES_TYPE}/{filename}",
                    "raw_path": _raw_path_for(kb_name, filename),
                    "index_state": "queued",
                    "active_job_id": job_id,
                    "deleted": False,
                    "updated_at": now,
                    "request_id": request_id,
                    "import_raw_revision": raw_revision,
                    "import_clean_revision": clean_revision,
                    "term": (store.get_subject(subject_id) or {}).get("term") or None,
                }
            )
            replaced = True
        if lecture_projection is not None:
            target["lecture_projection"] = dict(lecture_projection)
        else:
            target.pop("lecture_projection", None)
        payload = {
            "schema_version": SCHEMA_VERSION,
            "revision": new_revision("cat_", rows),
            "materials": rows,
        }
        _validate_catalog(payload, subject_id=subject_id)
        json_store.atomic_write_object(catalog_path(subject_id), payload)
        return {
            "material": dict(target),
            "catalog_revision": payload["revision"],
            "material_id": target["material_id"],
            "material_revision": target["revision"],
            "replaced": replaced,
        }


def materials_dir_for_record(subject_id: str, record: Mapping[str, Any]) -> Path:
    """Authoritative materials directory for a catalog record's storage path."""
    directory = store.subject_dir(subject_id)
    relative = str(record.get("storage_path") or "")
    if not relative:
        raise WorkbenchError(WorkbenchCode.SOURCE_UNAVAILABLE)
    path = json_store.confined(directory, directory / relative)
    try:
        path.relative_to(directory / "materials")
    except ValueError as exc:
        raise WorkbenchError(WorkbenchCode.STORAGE_ERROR, cause=exc) from exc
    return path.parent


def project_for_export(subject_id: str) -> dict:
    """A read-only catalog projection for a ZIP; never writes the workspace."""
    rows, revision, legacy = effective_materials(subject_id, include_deleted=True)
    return {
        "schema_version": SCHEMA_VERSION,
        "revision": revision,
        "legacy_projection": legacy,
        "materials": [_public(row) for row in rows],
    }


def initialize_if_missing(subject_id: str, *, expected_revision: str) -> str:
    """First explicit write: validate the legacy fingerprint and persist it.

    This is the one place a missing catalog is created.  It is called only from
    a write flow, inside the subject short transaction, after the activity lease
    and any KB lock have already been taken.
    """
    with _subject_catalog_transaction(subject_id):
        catalog = read_catalog(subject_id)
        if catalog is not None:
            if catalog["revision"] != expected_revision:
                raise WorkbenchError(WorkbenchCode.REVISION_CONFLICT)
            return str(catalog["revision"])
        rows = _legacy_rows_for_write(subject_id, expected_revision)
        payload = {
            "schema_version": SCHEMA_VERSION,
            "revision": new_revision("cat_", rows),
            "materials": rows,
        }
        _validate_catalog(payload, subject_id=subject_id)
        json_store.atomic_write_object(catalog_path(subject_id), payload)
        return str(payload["revision"])


def known_kb_names(subject_id: str) -> list[str]:
    rows, _revision, _legacy = effective_materials(subject_id, include_deleted=False)
    names = sorted({str(row.get("kb_name")) for row in rows if row.get("kb_name")})
    return names


def reconcile_repaired_sources(subject_id: str, rows: Sequence[Mapping[str, Any]]) -> str:
    """Bind repaired originals to new content revisions without changing IDs."""
    with _subject_catalog_transaction(subject_id):
        catalog = read_catalog(subject_id)
        if catalog is None:
            raise WorkbenchError(WorkbenchCode.LEGACY_REPAIR_REQUIRED)
        by_id = {row["material_id"]: row for row in rows}
        for row in catalog["materials"]:
            source = by_id.get(row["material_id"])
            if source is None or row.get("deleted"):
                continue
            path = json_store.confined(store.subject_dir(subject_id), store.subject_dir(subject_id) / str(source["storage_path"]))
            digest = _sha256(path)
            if row["sha256"] != digest:
                row["revision"] = new_revision("matrev_", [row["material_id"], digest])
                row["sha256"] = digest
                row["size_bytes"] = _size(path)
            row["index_state"] = "stale"
            row["active_job_id"] = None
            row["updated_at"] = utc_now()
        catalog["revision"] = new_revision("cat_", catalog["materials"])
        json_store.atomic_write_object(catalog_path(subject_id), catalog)
        return str(catalog["revision"])


__all__ = [
    "CATALOG_NAME",
    "REQUESTS_NAME",
    "SCHEMA_VERSION",
    "catalog_path",
    "commit_cleaned_lecture",
    "commit_upload",
    "effective_materials",
    "find_material",
    "initialize_if_missing",
    "known_kb_names",
    "list_materials",
    "lookup_request",
    "mark_job_state",
    "mark_replaced_and_deleted",
    "material_id_for",
    "materials_dir_for_record",
    "material_revision_for",
    "project_for_export",
    "public_material",
    "read_catalog",
    "read_requests",
    "remember_request",
    "request_digest",
    "sync_transcripts_from_disk",
    "sync_upload_from_disk",
    "requests_path",
]
