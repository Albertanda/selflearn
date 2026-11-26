"""Immutable classroom-transcript snapshots and read-only legacy sources (SUB-R2).

The lecture store is deliberately independent from the material catalog:

* a *LectureSource* is a read-only projection of a completed ASR file or of an
  old ``materials/lecture/<file>.transcript.txt`` that has no ASR job;
* a registered *Lecture* owns immutable raw-text snapshot files and an opaque
  lecture collection revision;
* the raw ASR publication under ``materials/lecture`` is never rewritten by an
  edit — editing creates a new raw revision and clears the unreliable sentence
  time mapping.

Every GET is read-only.  Only an explicit registration/edit creates
``lectures.json`` or a snapshot file.
"""

from __future__ import annotations

from contextlib import contextmanager
import hashlib
import json
import os
from pathlib import Path
import re
import stat
from typing import Any, Iterator, Mapping, Sequence
import unicodedata
import uuid

from deeptutor.services.asr import job_store
from deeptutor.subjects import json_store, material_catalog, store, subject_operations, uploads
from deeptutor.subjects.workbench_contracts import (
    HASH_RE,
    LECTURE_ID_RE,
    decode_cursor,
    encode_cursor,
    lecture_source_view,
    lecture_view,
    new_revision,
    utc_now,
)
from deeptutor.subjects.workbench_errors import WorkbenchCode, WorkbenchError

LECTURES_NAME = "lectures.json"
REQUESTS_NAME = "lecture_requests.json"
VERSIONS_DIR = "lecture_versions"
WORK_DIR = ".lecture-clean-work"
SCHEMA_VERSION = 1
MAX_RAW_CHARS = 512_000
MAX_TITLE = 255
MAX_SOURCE_JOBS = 200
RAW_REVISION_RE = re.compile(r"^lraw_[A-Za-z0-9_-]{1,100}$")
CLEAN_REVISION_RE = re.compile(r"^lclean_[A-Za-z0-9_-]{1,100}$")
_TRANSCRIPT_SUFFIX = uploads.TRANSCRIPT_SUFFIX


def _sha_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _sha_bytes(value: bytes) -> str:
    return hashlib.sha256(value).hexdigest()


def _sha_file(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for block in iter(lambda: handle.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def _is_regular(path: Path) -> bool:
    try:
        info = os.lstat(path)
    except OSError:
        return False
    return stat.S_ISREG(info.st_mode) and not stat.S_ISLNK(info.st_mode)


def _read_text_file(path: Path) -> str:
    if not _is_regular(path):
        raise WorkbenchError(WorkbenchCode.SOURCE_UNAVAILABLE)
    try:
        return path.read_text(encoding="utf-8")
    except (OSError, UnicodeError) as exc:
        raise WorkbenchError(WorkbenchCode.SOURCE_UNAVAILABLE, cause=exc) from exc


def _validate_raw_text(value: Any, *, what: str = "text") -> str:
    if not isinstance(value, str):
        raise WorkbenchError(WorkbenchCode.INVALID_INPUT, detail=f"{what} must be text")
    if len(value) > MAX_RAW_CHARS:
        raise WorkbenchError(WorkbenchCode.INVALID_INPUT, detail="课堂原文超过 512000 个字符上限")
    if "\x00" in value:
        raise WorkbenchError(WorkbenchCode.INVALID_INPUT, detail="课堂原文包含空字符")
    if not value.strip():
        raise WorkbenchError(WorkbenchCode.INVALID_INPUT, detail="课堂原文不能为空")
    return value


def _validate_title(value: Any, fallback: str) -> str:
    if value is None or (isinstance(value, str) and not value.strip()):
        value = fallback
    if not isinstance(value, str):
        raise WorkbenchError(WorkbenchCode.INVALID_INPUT, detail="课堂标题必须是文本")
    title = value.strip()
    if not title:
        raise WorkbenchError(WorkbenchCode.INVALID_INPUT, detail="课堂标题不能为空")
    if len(title) > MAX_TITLE or re.search(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]", title):
        raise WorkbenchError(WorkbenchCode.INVALID_INPUT, detail="课堂标题非法")
    return title


def _relative(subject_id: str, path: Path) -> str:
    root = store.subject_dir(subject_id)
    return path.relative_to(root).as_posix()


def _confined(subject_id: str, relative: str) -> Path:
    root = store.subject_dir(subject_id)
    return json_store.confined(root, root / relative)


def _state_path(subject_id: str) -> Path:
    return store.subject_data_path(subject_id, LECTURES_NAME)


def _requests_path(subject_id: str) -> Path:
    return store.subject_data_path(subject_id, REQUESTS_NAME)


def _read_state(subject_id: str) -> dict | None:
    path = _state_path(subject_id)
    text = json_store._read_text(path)
    if text is None:
        return None
    payload = json_store._strict_loads(text, source=path)
    return _validate_state(payload, subject_id=subject_id)


def _validate_state(payload: Any, *, subject_id: str) -> dict:
    if not isinstance(payload, dict):
        raise json_store.corrupt_error(LECTURES_NAME, "顶层不是对象")
    if set(payload) != {"schema_version", "revision", "lectures"}:
        raise json_store.corrupt_error(LECTURES_NAME, "字段与课堂集合不一致")
    if payload.get("schema_version") != SCHEMA_VERSION:
        raise json_store.corrupt_error(LECTURES_NAME, "课堂集合版本不受支持")
    if not isinstance(payload.get("revision"), str) or not payload["revision"]:
        raise json_store.corrupt_error(LECTURES_NAME, "课堂集合 revision 非法")
    rows = payload.get("lectures")
    if not isinstance(rows, list):
        raise json_store.corrupt_error(LECTURES_NAME, "lectures 必须是数组")
    seen: set[str] = set()
    for index, row in enumerate(rows):
        if not isinstance(row, dict):
            raise json_store.corrupt_error(LECTURES_NAME, "课堂记录必须是对象", index=index)
        if row.get("subject_id") != subject_id:
            raise json_store.corrupt_error(LECTURES_NAME, "课堂不属于当前科目", index=index)
        if not isinstance(row.get("lecture_id"), str) or LECTURE_ID_RE.fullmatch(row["lecture_id"]) is None:
            raise json_store.corrupt_error(LECTURES_NAME, "课堂 id 非法", index=index)
        if row["lecture_id"] in seen:
            raise json_store.corrupt_error(LECTURES_NAME, "课堂 id 重复", index=index)
        seen.add(row["lecture_id"])
        if row.get("origin") not in ("asr", "paste", "legacy"):
            raise json_store.corrupt_error(LECTURES_NAME, "课堂来源非法", index=index)
        if not HASH_RE.fullmatch(str(row.get("raw_sha256") or "")):
            raise json_store.corrupt_error(LECTURES_NAME, "课堂原文摘要非法", index=index)
        if not isinstance(row.get("raw_revision"), str) or not row["raw_revision"]:
            raise json_store.corrupt_error(LECTURES_NAME, "课堂原文 revision 非法", index=index)
        if not isinstance(row.get("revision"), str) or not row["revision"]:
            raise json_store.corrupt_error(LECTURES_NAME, "课堂 revision 非法", index=index)
        for field in ("raw_path", "clean_path"):
            value = row.get(field)
            if value is not None and (not isinstance(value, str) or not value or value.startswith("/")):
                raise json_store.corrupt_error(LECTURES_NAME, "课堂文件路径非法", index=index)
    return payload


def _write_state(subject_id: str, rows: Sequence[dict]) -> dict:
    payload = {
        "schema_version": SCHEMA_VERSION,
        "revision": new_revision("lec_", rows),
        "lectures": [dict(row) for row in rows],
    }
    _validate_state(payload, subject_id=subject_id)
    json_store.atomic_write_object(_state_path(subject_id), payload)
    return payload


@contextmanager
def _transaction(subject_id: str) -> Iterator[None]:
    directory = store.subject_dir(subject_id)
    from deeptutor.subjects import subject_operations

    with subject_operations.acquire_activity(subject_id, kind="lecture-write"):
        with json_store.json_transaction(directory):
            yield


def _request_digest(scope: str, payload: Any) -> str:
    return material_catalog.request_digest(f"lecture:{scope}", payload)


def _read_requests(subject_id: str) -> dict:
    path = _requests_path(subject_id)
    text = json_store._read_text(path)
    if text is None:
        return {"schema_version": 1, "requests": {}}
    payload = json_store._strict_loads(text, source=path)
    if not isinstance(payload, dict) or not isinstance(payload.get("requests"), dict):
        raise json_store.corrupt_error(REQUESTS_NAME, "课堂请求记录不是对象")
    return payload


def lookup_request(subject_id: str, request_id: str, digest: str) -> dict | None:
    row = _read_requests(subject_id)["requests"].get(request_id)
    if row is None:
        return None
    if row.get("digest") != digest:
        raise WorkbenchError(WorkbenchCode.IDEMPOTENCY_CONFLICT)
    result = row.get("result")
    return dict(result) if isinstance(result, dict) else None


def remember_request(subject_id: str, request_id: str, digest: str, result: dict) -> None:
    with _transaction(subject_id):
        payload = _read_requests(subject_id)
        rows = payload["requests"]
        rows[request_id] = {"digest": digest, "result": result, "at": utc_now()}
        if len(rows) > 500:
            for key, _value in sorted(rows.items(), key=lambda item: str(item[1].get("at") or ""))[: len(rows) - 500]:
                rows.pop(key, None)
        json_store.atomic_write_object(_requests_path(subject_id), payload)


def _source_fingerprint(sources: Sequence[Mapping[str, Any]]) -> str:
    payload = [
        [str(item.get("source_id")), str(item.get("raw_sha256")), bool(item.get("available"))]
        for item in sources
    ]
    return hashlib.sha256(json.dumps(payload, separators=(",", ":")).encode()).hexdigest()


def collection_revision(subject_id: str, sources: Sequence[Mapping[str, Any]] | None = None) -> str:
    """The opaque revision used by the first registration/edit request."""
    state = _read_state(subject_id)
    if state is not None:
        return str(state["revision"])
    if sources is None:
        sources = list_sources(subject_id)
    return f"lec0_{_source_fingerprint(sources)[:24]}"


def _lecture_by_id(rows: Sequence[Mapping[str, Any]], lecture_id: str) -> Mapping[str, Any]:
    if not isinstance(lecture_id, str) or LECTURE_ID_RE.fullmatch(lecture_id) is None:
        raise WorkbenchError(WorkbenchCode.LECTURE_NOT_FOUND)
    for row in rows:
        if row.get("lecture_id") == lecture_id:
            return row
    raise WorkbenchError(WorkbenchCode.LECTURE_NOT_FOUND)


def _find_source_lecture(rows: Sequence[Mapping[str, Any]], source: Mapping[str, Any]) -> Mapping[str, Any] | None:
    for row in rows:
        if source.get("origin") == "asr":
            if row.get("asr_job_id") == source.get("asr_job_id") and row.get("file_index") == source.get("file_index"):
                return row
        elif row.get("legacy_source_id") == source.get("source_id"):
            return row
    return None


# ---------------------------------------------------------------------------
# ASR and legacy source projections (GET-safe)
# ---------------------------------------------------------------------------
def _published_lecture_dir(subject_id: str) -> Path:
    return uploads.materials_path(subject_id, "lecture", create=False)


def _published_transcript(subject_id: str, file_name: str) -> Path:
    return _published_lecture_dir(subject_id) / f"{file_name}{_TRANSCRIPT_SUFFIX}"


def _asr_source_rows(subject_id: str, states: Sequence[Mapping[str, Any]]) -> list[dict]:
    try:
        manifests = job_store.list_manifests(subject_id, limit=MAX_SOURCE_JOBS)
    except Exception:
        manifests = []
    out: list[dict] = []
    for manifest in manifests:
        if manifest.get("status") != "completed":
            continue
        job_id = str(manifest.get("job_id") or "")
        if not job_id:
            continue
        try:
            result = job_store.read_result(subject_id, job_id)
        except Exception:
            result = {}
        transcripts = result.get("transcripts") if isinstance(result.get("transcripts"), list) else []
        for index, file_row in enumerate(manifest.get("files") or []):
            if not isinstance(file_row, Mapping):
                continue
            file_name = str(file_row.get("name") or "")
            if not file_name:
                continue
            text = ""
            if index < len(transcripts) and isinstance(transcripts[index], Mapping):
                text = str(transcripts[index].get("text") or "")
            transcript_path = _published_transcript(subject_id, file_name)
            available = bool(text.strip())
            reason: str | None = None
            current_sha = _sha_text(text)
            if not _is_regular(transcript_path):
                available = False
                reason = "source_missing"
            else:
                try:
                    published = _read_text_file(transcript_path)
                except WorkbenchError:
                    published = ""
                    available = False
                    reason = "source_missing"
                if published != text:
                    available = False
                    reason = "source_changed"
            source_id = "asr_" + hashlib.sha256(
                f"{subject_id}\0{job_id}\0{index}".encode()
            ).hexdigest()[:24]
            registered = _find_source_lecture(states, {"origin": "asr", "asr_job_id": job_id, "file_index": index})
            if registered is not None and not registered.get("raw_user_edited"):
                stored = str(registered.get("raw_sha256") or "")
                if stored and stored != current_sha:
                    available = False
                    reason = "source_changed"
            title = _validate_title(str(transcripts[index].get("file") if index < len(transcripts) and isinstance(transcripts[index], Mapping) else Path(file_name).stem), Path(file_name).stem)
            out.append(
                lecture_source_view(
                    {
                        "source_id": source_id,
                        "origin": "asr",
                        "title": title[:MAX_TITLE],
                        "file_name": file_name[:253],
                        "asr_job_id": job_id,
                        "file_index": index,
                        "raw_sha256": current_sha,
                        "available": available,
                        "reason": reason,
                        "registered_lecture_id": str(registered["lecture_id"]) if registered else None,
                    }
                )
            )
    out.sort(key=lambda row: (str(row.get("asr_job_id") or ""), int(row.get("file_index") or 0)), reverse=True)
    return out


def _legacy_source_rows(subject_id: str, states: Sequence[Mapping[str, Any]]) -> list[dict]:
    directory = _published_lecture_dir(subject_id)
    if not directory.is_dir() or directory.is_symlink():
        return []
    # A completed ASR job already owns its published `<file>.transcript.txt`.
    asr_names: set[str] = set()
    try:
        for manifest in job_store.list_manifests(subject_id, limit=MAX_SOURCE_JOBS):
            if manifest.get("status") != "completed":
                continue
            for row in manifest.get("files") or []:
                if isinstance(row, Mapping) and row.get("name"):
                    asr_names.add(str(row["name"]))
    except Exception:
        asr_names = set()

    children: list[Path] = []
    try:
        children = sorted(directory.iterdir(), key=lambda item: item.name)
    except OSError:
        return []
    rows: list[dict] = []
    transcript_bases: set[str] = set()
    for child in children:
        if child.name.startswith(".") or child.is_symlink() or not _is_regular(child):
            continue
        name = unicodedata.normalize("NFC", child.name)
        if name.endswith(_TRANSCRIPT_SUFFIX):
            base = name[: -len(_TRANSCRIPT_SUFFIX)]
            transcript_bases.add(base)
            if base in asr_names:
                continue
            source_id = "legacy_" + hashlib.sha256(f"{subject_id}\0{name}".encode()).hexdigest()[:24]
            registered = _find_source_lecture(states, {"origin": "legacy", "source_id": source_id})
            try:
                digest = _sha_file(child)
            except OSError:
                digest = _sha_text(name)
            reason: str | None = None
            available = True
            if registered is not None and not registered.get("raw_user_edited"):
                if str(registered.get("raw_sha256") or "") != digest:
                    available = False
                    reason = "source_changed"
            title = base
            if base.lower().endswith((".mp3", ".m4a", ".wav", ".flac", ".ogg", ".aac", ".amr", ".wma")):
                title = Path(base).stem
            rows.append(
                lecture_source_view(
                    {
                        "source_id": source_id,
                        "origin": "legacy",
                        "title": _validate_title(title, "历史课堂")[:MAX_TITLE],
                        "file_name": name[:253],
                        "asr_job_id": None,
                        "file_index": None,
                        "raw_sha256": digest,
                        "available": available,
                        "reason": reason,
                        "registered_lecture_id": str(registered["lecture_id"]) if registered else None,
                    }
                )
            )
    # Old recordings with no transcript remain visible but cannot be selected.
    for child in children:
        if child.name.startswith(".") or child.is_symlink() or not _is_regular(child):
            continue
        name = unicodedata.normalize("NFC", child.name)
        suffix = Path(name).suffix.lower()
        if suffix not in uploads.AUDIO_EXTENSIONS or name in asr_names or name in transcript_bases:
            continue
        if name in asr_names:
            continue
        source_id = "legacy_" + hashlib.sha256(f"{subject_id}\0{name}".encode()).hexdigest()[:24]
        registered = _find_source_lecture(states, {"origin": "legacy", "source_id": source_id})
        try:
            digest = _sha_file(child)
        except OSError:
            digest = _sha_text(name)
        rows.append(
            lecture_source_view(
                {
                    "source_id": source_id,
                    "origin": "legacy",
                    "title": _validate_title(Path(name).stem, "历史课堂")[:MAX_TITLE],
                    "file_name": name[:253],
                    "asr_job_id": None,
                    "file_index": None,
                    "raw_sha256": digest,
                    "available": False,
                    "reason": "source_missing",
                    "registered_lecture_id": str(registered["lecture_id"]) if registered else None,
                }
            )
        )
    return rows


def list_sources(subject_id: str) -> list[dict]:
    """Read-only ASR/legacy source candidates, independently from registrations."""
    state = _read_state(subject_id)
    states = list(state["lectures"]) if state else []
    rows = _asr_source_rows(subject_id, states)
    rows.extend(_legacy_source_rows(subject_id, states))
    return rows


def _source_by_id(subject_id: str, source_id: str) -> dict:
    for row in list_sources(subject_id):
        if row.get("source_id") == source_id:
            return row
    raise WorkbenchError(WorkbenchCode.SOURCE_UNAVAILABLE)


# ---------------------------------------------------------------------------
# Source validation and immutable snapshots
# ---------------------------------------------------------------------------
def _asr_time_chunks(subject_id: str, job_id: str, file_index: int, text: str) -> list[dict]:
    """Map merged transcript ranges to real ASR chunk sample ranges only."""
    try:
        result = job_store.read_result(subject_id, job_id)
        maps = result.get("chunk_maps")
        if isinstance(maps, list) and file_index < len(maps) and isinstance(maps[file_index], list):
            rows = [dict(item) for item in maps[file_index] if isinstance(item, Mapping)]
            if rows and all(
                item.get("accuracy") == "chunk"
                and isinstance(item.get("start_char"), int)
                and isinstance(item.get("end_char"), int)
                and 0 <= item["start_char"] < item["end_char"] <= len(text)
                for item in rows
            ):
                return rows
        manifest = job_store.read_manifest(subject_id, job_id)
        directory = job_store.job_dir(subject_id, job_id)
        rows = sorted(
            (
                row
                for row in manifest.get("chunks") or []
                if isinstance(row, Mapping)
                and int(row.get("file_index") or 0) == file_index
                and row.get("status") == "success"
            ),
            key=lambda row: int(row.get("chunk_index") or 0),
        )
        pieces: list[str] = []
        spans: list[tuple[int, int, int, int]] = []
        cursor = 0
        for row in rows:
            value = job_store.read_chunk_text(directory, str(row.get("text_path") or ""))
            stripped = value.strip()
            if not stripped:
                continue
            if pieces:
                cursor += 1
            start = cursor
            cursor += len(stripped)
            start_sample = int(row.get("start_sample") or 0)
            end_sample = int(row.get("end_sample") or 0)
            if end_sample <= start_sample:
                return []
            spans.append(
                (
                    start,
                    cursor,
                    start_sample * 1000 // 16_000,
                    end_sample * 1000 // 16_000,
                )
            )
            pieces.append(stripped)
        if "\n".join(pieces) != text:
            return []
        return [
            {
                "start_char": start,
                "end_char": end,
                "start_ms": start_ms,
                "end_ms": end_ms,
                "accuracy": "chunk",
            }
            for start, end, start_ms, end_ms in spans
        ]
    except Exception:
        # A historical result without a verifiable chunk→text mapping keeps
        # time_range=null rather than distributing the duration heuristically.
        return []


def _validate_asr_source(subject_id: str, asr_job_id: str, file_index: int) -> dict:
    if not isinstance(asr_job_id, str) or not job_store.valid_job_id(asr_job_id):
        raise WorkbenchError(WorkbenchCode.SOURCE_UNAVAILABLE)
    if isinstance(file_index, bool) or not isinstance(file_index, int) or file_index < 0:
        raise WorkbenchError(WorkbenchCode.INVALID_INPUT, detail="file_index 非法")
    try:
        manifest = job_store.read_manifest(subject_id, asr_job_id)
        result = job_store.read_result(subject_id, asr_job_id)
    except Exception as exc:
        raise WorkbenchError(WorkbenchCode.SOURCE_UNAVAILABLE, cause=exc) from exc
    if manifest.get("status") != "completed":
        raise WorkbenchError(WorkbenchCode.SOURCE_UNAVAILABLE, detail="ASR 任务尚未完成")
    files = manifest.get("files") or []
    if file_index >= len(files) or not isinstance(files[file_index], Mapping):
        raise WorkbenchError(WorkbenchCode.INVALID_INPUT, detail="file_index 越界")
    file_name = str(files[file_index].get("name") or "")
    if not file_name:
        raise WorkbenchError(WorkbenchCode.SOURCE_UNAVAILABLE)
    transcripts = result.get("transcripts") if isinstance(result.get("transcripts"), list) else []
    if file_index >= len(transcripts) or not isinstance(transcripts[file_index], Mapping):
        raise WorkbenchError(WorkbenchCode.SOURCE_UNAVAILABLE)
    text = _validate_raw_text(str(transcripts[file_index].get("text") or ""), what="ASR 转写")
    published_path = _published_transcript(subject_id, file_name)
    if not _is_regular(published_path):
        raise WorkbenchError(WorkbenchCode.SOURCE_UNAVAILABLE, detail="ASR 转写发布文件不存在")
    published = _read_text_file(published_path)
    if published != text or _sha_text(published) != _sha_text(text):
        raise WorkbenchError(WorkbenchCode.SOURCE_CHANGED, detail="ASR 转写文件已变化")
    time_chunks = _asr_time_chunks(subject_id, asr_job_id, file_index, text)
    return {
        "text": text,
        "title_file": file_name,
        "file_name": file_name,
        "asr_job_id": asr_job_id,
        "file_index": file_index,
        "time_chunks": time_chunks,
        "time_accuracy": "chunk" if time_chunks else None,
    }


def _validate_legacy_source(subject_id: str, source_id: str) -> dict:
    source = _source_by_id(subject_id, source_id)
    if source.get("origin") != "legacy":
        raise WorkbenchError(WorkbenchCode.SOURCE_UNAVAILABLE)
    if not source.get("available"):
        raise WorkbenchError(WorkbenchCode.SOURCE_CHANGED, detail="旧转写来源不可用")
    file_name = str(source.get("file_name") or "")
    if not file_name.endswith(_TRANSCRIPT_SUFFIX):
        raise WorkbenchError(WorkbenchCode.SOURCE_UNAVAILABLE, detail="旧来源没有转写文本")
    path = _published_lecture_dir(subject_id) / file_name
    if not _is_regular(path):
        raise WorkbenchError(WorkbenchCode.SOURCE_UNAVAILABLE)
    text = _validate_raw_text(_read_text_file(path), what="旧转写")
    if _sha_text(text) != source.get("raw_sha256"):
        raise WorkbenchError(WorkbenchCode.SOURCE_CHANGED)
    return {
        "text": text,
        "title_file": file_name[: -len(_TRANSCRIPT_SUFFIX)],
        "file_name": file_name,
        "legacy_source_id": source_id,
        "time_chunks": [],
        "time_accuracy": None,
    }


def _write_text_version(subject_id: str, relative: str, text: str) -> str:
    path = _confined(subject_id, relative)
    json_store.make_directory(path.parent)
    if path.is_symlink():
        raise WorkbenchError(WorkbenchCode.STORAGE_ERROR)
    temporary = path.parent / f".{path.name}.{uuid.uuid4().hex}.tmp"
    try:
        with temporary.open("xb") as handle:
            handle.write(text.encode("utf-8"))
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, path)
    except OSError as exc:
        try:
            temporary.unlink(missing_ok=True)
        except OSError:
            pass
        raise WorkbenchError(WorkbenchCode.STORAGE_ERROR, cause=exc) from exc
    return _sha_text(text)


def _snapshot_relative(lecture_id: str, raw_revision: str) -> str:
    return f"{VERSIONS_DIR}/raw/{lecture_id}/{raw_revision}.txt"


def _clean_relative(lecture_id: str, clean_revision: str) -> str:
    return f"{VERSIONS_DIR}/clean/{lecture_id}/{clean_revision}.json"


def _clean_text_relative(lecture_id: str, clean_revision: str) -> str:
    return f"{VERSIONS_DIR}/clean/{lecture_id}/{clean_revision}.txt"


def _imported_material(subject_id: str, record: Mapping[str, Any]) -> Mapping[str, Any] | None:
    try:
        catalog = material_catalog.read_catalog(subject_id)
    except Exception:
        return None
    if catalog is None:
        return None
    by_id = {str(row.get("material_id")): row for row in catalog.get("materials") or []}
    stored = record.get("imported_material_id")
    if isinstance(stored, str) and stored in by_id:
        row = by_id[stored]
        if row.get("deleted"):
            return None
        return row
    # A crash between publication and the lecture-state write must not hide a
    # successfully imported cleaned transcript. The catalog is authoritative.
    for row in catalog.get("materials") or []:
        if (
            row.get("lecture_id") == record.get("lecture_id")
            and row.get("representation") == "cleaned_transcript"
            and not row.get("deleted")
        ):
            return row
    return None


def _import_state(subject_id: str, record: Mapping[str, Any]) -> tuple[str, str | None]:
    material = _imported_material(subject_id, record)
    stored_id = record.get("imported_material_id")
    if material is None:
        return ("stale" if stored_id else "not_imported", str(stored_id) if stored_id else None)
    if (
        material.get("import_raw_revision") != record.get("raw_revision")
        or material.get("import_clean_revision") != record.get("clean_revision")
    ):
        return "stale", str(material.get("material_id"))
    state = str(material.get("index_state") or "")
    mapped = {
        "indexed": "indexed",
        "queued": "queued",
        "indexing": "indexing",
        "failed": "failed",
        "stale": "stale",
        "empty": "stale",
        "not_indexed": "saved",
    }.get(state, "saved")
    return mapped, str(material.get("material_id"))


def _public_lecture(subject_id: str, record: Mapping[str, Any]) -> dict:
    state, material_id = _import_state(subject_id, record)
    return lecture_view(record, import_state=state, imported_material_id=material_id)


def _source_status(subject_id: str, record: Mapping[str, Any]) -> tuple[bool, str | None]:
    if record.get("origin") == "paste":
        return True, None
    if record.get("origin") == "asr":
        match = {
            "origin": "asr",
            "asr_job_id": record.get("asr_job_id"),
            "file_index": record.get("file_index"),
        }
    else:
        match = {"origin": "legacy", "source_id": record.get("legacy_source_id")}
    for source in list_sources(subject_id):
        if source.get("origin") == match.get("origin") and (
            (source.get("asr_job_id") == match.get("asr_job_id") and source.get("file_index") == match.get("file_index"))
            if match.get("origin") == "asr"
            else source.get("source_id") == match.get("source_id")
        ):
            if source.get("available"):
                return True, None
            return False, str(source.get("reason") or "source_changed")
    return False, "source_missing"


def _raw_file(subject_id: str, record: Mapping[str, Any]) -> Path:
    raw_path = str(record.get("raw_path") or "")
    if not raw_path:
        raise WorkbenchError(WorkbenchCode.SOURCE_UNAVAILABLE)
    path = _confined(subject_id, raw_path)
    if not _is_regular(path):
        raise WorkbenchError(WorkbenchCode.SOURCE_UNAVAILABLE)
    return path


def read_raw(subject_id: str, record: Mapping[str, Any]) -> str:
    text = _read_text_file(_raw_file(subject_id, record))
    if _sha_text(text) != record.get("raw_sha256"):
        raise WorkbenchError(WorkbenchCode.SOURCE_CHANGED, detail="课堂原文快照损坏")
    return text


def _write_snapshot(subject_id: str, lecture_id: str, raw_revision: str, text: str) -> str:
    relative = _snapshot_relative(lecture_id, raw_revision)
    _write_text_version(subject_id, relative, text)
    return relative


# ---------------------------------------------------------------------------
# Registration and raw edits
# ---------------------------------------------------------------------------
def _register(
    subject_id: str,
    *,
    origin: str,
    title: str,
    expected_revision: str,
    request_id: str,
    digest: str,
    source: Mapping[str, Any],
    source_title: str,
) -> dict:
    with _transaction(subject_id):
        prior = lookup_request(subject_id, request_id, digest)
        if prior is not None:
            state = _read_state(subject_id)
            rows = state["lectures"] if state else []
            row = _lecture_by_id(rows, str(prior.get("lecture_id") or ""))
            return _public_lecture(subject_id, row)
        state = _read_state(subject_id)
        rows = list(state["lectures"]) if state else []
        current = str(state["revision"]) if state else f"lec0_{_source_fingerprint(list_sources(subject_id))[:24]}"
        if expected_revision != current:
            raise WorkbenchError(WorkbenchCode.REVISION_CONFLICT)
        if origin == "asr":
            existing = _find_source_lecture(
                rows,
                {"origin": "asr", "asr_job_id": source.get("asr_job_id"), "file_index": source.get("file_index")},
            )
        elif origin == "legacy":
            existing = _find_source_lecture(rows, {"origin": "legacy", "source_id": source.get("legacy_source_id")})
        else:
            existing = None
        text = str(source["text"])
        raw_sha = _sha_text(text)
        if existing is not None:
            if existing.get("raw_sha256") != raw_sha and not existing.get("raw_user_edited"):
                raise WorkbenchError(WorkbenchCode.SOURCE_CHANGED)
            public = _public_lecture(subject_id, existing)
            remember_request(subject_id, request_id, digest, public)
            return public
        lecture_id = f"lec_{uuid.uuid4()}"
        raw_revision = f"lraw_{raw_sha[:24]}"
        raw_path = _write_snapshot(subject_id, lecture_id, raw_revision, text)
        now = utc_now()
        resolved_title = _validate_title(title, source_title or "课堂录音")
        record = {
            "subject_id": subject_id,
            "lecture_id": lecture_id,
            "revision": new_revision("lecrev_", [lecture_id, raw_sha]),
            "title": resolved_title,
            "origin": origin,
            "asr_job_id": source.get("asr_job_id"),
            "file_index": source.get("file_index"),
            "legacy_source_id": source.get("legacy_source_id"),
            "source_file_name": str(source.get("file_name") or ""),
            "raw_revision": raw_revision,
            "raw_sha256": raw_sha,
            "raw_path": raw_path,
            "raw_char_count": len(text),
            "raw_user_edited": False,
            "time_accuracy": source.get("time_accuracy"),
            "time_chunks": list(source.get("time_chunks") or []),
            "clean_revision": None,
            "clean_sha256": None,
            "clean_path": None,
            "clean_text_path": None,
            "clean_base_raw_revision": None,
            "clean_user_edited": False,
            "clean_no_teaching_content": False,
            "import_state": "not_imported",
            "imported_material_id": None,
            "imported_raw_revision": None,
            "imported_clean_revision": None,
            "imported_job_id": None,
            "created_at": now,
            "updated_at": now,
        }
        rows.append(record)
        _write_state(subject_id, rows)
        public = _public_lecture(subject_id, record)
        remember_request(subject_id, request_id, digest, public)
        return public


def register_asr(
    subject_id: str,
    *,
    asr_job_id: str,
    file_index: int,
    title: str | None,
    expected_revision: str,
    request_id: str,
) -> dict:
    source = _validate_asr_source(subject_id, asr_job_id, file_index)
    digest = _request_digest(
        "register_asr",
        {
            "asr_job_id": asr_job_id,
            "file_index": file_index,
            "title": title or "",
            "expected_revision": expected_revision,
        },
    )
    lease = subject_operations.acquire_activity(subject_id, kind="lecture-register")
    try:
        return _register(
            subject_id,
            origin="asr",
            title=title or "",
            expected_revision=expected_revision,
            request_id=request_id,
            digest=digest,
            source=source,
            source_title=Path(source["title_file"]).stem,
        )
    finally:
        lease.release()


def register_legacy(
    subject_id: str,
    *,
    legacy_source_id: str,
    title: str | None,
    expected_revision: str,
    request_id: str,
) -> dict:
    source = _validate_legacy_source(subject_id, legacy_source_id)
    digest = _request_digest(
        "register_legacy",
        {
            "legacy_source_id": legacy_source_id,
            "title": title or "",
            "expected_revision": expected_revision,
        },
    )
    lease = subject_operations.acquire_activity(subject_id, kind="lecture-register")
    try:
        return _register(
            subject_id,
            origin="legacy",
            title=title or "",
            expected_revision=expected_revision,
            request_id=request_id,
            digest=digest,
            source=source,
            source_title=Path(source["title_file"]).name,
        )
    finally:
        lease.release()


def register_paste(
    subject_id: str,
    *,
    text: str,
    title: str,
    expected_revision: str,
    request_id: str,
) -> dict:
    text = _validate_raw_text(text)
    digest = _request_digest(
        "register_paste",
        {"text_sha256": _sha_text(text), "title": title, "expected_revision": expected_revision},
    )
    source = {
        "text": text,
        "file_name": "",
        "time_accuracy": None,
        "time_chunks": [],
    }
    lease = subject_operations.acquire_activity(subject_id, kind="lecture-register")
    try:
        return _register(
            subject_id,
            origin="paste",
            title=title,
            expected_revision=expected_revision,
            request_id=request_id,
            digest=digest,
            source=source,
            source_title="粘贴课堂",
        )
    finally:
        lease.release()


def edit_raw(
    subject_id: str,
    lecture_id: str,
    *,
    text: str,
    expected_revision: str,
    request_id: str,
) -> dict:
    text = _validate_raw_text(text)
    text_sha = _sha_text(text)
    digest = _request_digest(
        "edit_raw",
        {"lecture_id": lecture_id, "text_sha256": text_sha, "expected_revision": expected_revision},
    )
    with _transaction(subject_id):
        prior = lookup_request(subject_id, request_id, digest)
        if prior is not None:
            state = _read_state(subject_id)
            rows = state["lectures"] if state else []
            return _public_lecture(subject_id, _lecture_by_id(rows, lecture_id))
        state = _read_state(subject_id)
        if state is None:
            raise WorkbenchError(WorkbenchCode.LECTURE_NOT_FOUND)
        rows = list(state["lectures"])
        row = dict(_lecture_by_id(rows, lecture_id))
        if row.get("revision") != expected_revision:
            raise WorkbenchError(WorkbenchCode.REVISION_CONFLICT)
        if text_sha == row.get("raw_sha256"):
            public = _public_lecture(subject_id, row)
            remember_request(subject_id, request_id, digest, public)
            return public
        # A -> B -> A is a new edit, not the old source version returning.
        raw_revision = f"lraw_{uuid.uuid4().hex[:24]}"
        raw_path = _write_snapshot(subject_id, lecture_id, raw_revision, text)
        row.update(
            {
                "revision": new_revision("lecrev_", [lecture_id, text_sha]),
                "raw_revision": raw_revision,
                "raw_sha256": text_sha,
                "raw_path": raw_path,
                "raw_char_count": len(text),
                "raw_user_edited": True,
                "time_accuracy": None,
                "time_chunks": [],
                "clean_revision": None,
                "clean_sha256": None,
                "clean_path": None,
                "clean_text_path": None,
                "clean_base_raw_revision": None,
                "clean_user_edited": False,
                "clean_no_teaching_content": False,
                "updated_at": utc_now(),
            }
        )
        for index, item in enumerate(rows):
            if item.get("lecture_id") == lecture_id:
                rows[index] = row
                break
        _write_state(subject_id, rows)
        public = _public_lecture(subject_id, row)
        remember_request(subject_id, request_id, digest, public)
        return public


# ---------------------------------------------------------------------------
# Read projections
# ---------------------------------------------------------------------------
def list_lectures_page(
    subject_id: str,
    *,
    cursor: str | None,
    sources_cursor: str | None,
    limit: int,
) -> dict:
    state = _read_state(subject_id)
    rows = [dict(row) for row in (state["lectures"] if state else [])]
    rows.sort(key=lambda row: (str(row.get("updated_at") or ""), str(row.get("lecture_id") or "")), reverse=True)
    items = [_public_lecture(subject_id, row) for row in rows]
    sources = list_sources(subject_id)
    revision = str(state["revision"]) if state else f"lec0_{_source_fingerprint(sources)[:24]}"
    item_scope = f"lectures:{subject_id}:items"
    source_scope = f"lectures:{subject_id}:sources"
    item_offset = decode_cursor(cursor, item_scope)
    source_offset = decode_cursor(sources_cursor, source_scope)
    item_page = items[item_offset:item_offset + limit]
    source_page = sources[source_offset:source_offset + limit]
    item_next = item_offset + len(item_page)
    source_next = source_offset + len(source_page)
    return {
        "items": item_page,
        "available_sources": source_page,
        "next_cursor": encode_cursor(item_scope, item_next) if item_next < len(items) else None,
        "sources_next_cursor": encode_cursor(source_scope, source_next) if source_next < len(sources) else None,
        "revision": revision,
    }


def get_lecture_detail(subject_id: str, lecture_id: str) -> dict:
    state = _read_state(subject_id)
    if state is None:
        raise WorkbenchError(WorkbenchCode.LECTURE_NOT_FOUND)
    record = _lecture_by_id(state["lectures"], lecture_id)
    source_available, source_reason = _source_status(subject_id, record)
    try:
        raw = read_raw(subject_id, record)
        raw_available = True
    except WorkbenchError:
        raw = ""
        raw_available = False
    clean_summary = None
    if record.get("clean_revision"):
        try:
            clean = get_clean_record(subject_id, lecture_id, str(record["clean_revision"]))
            clean_summary = {
                "clean_revision": clean["clean_revision"],
                "raw_revision": clean["raw_revision"],
                "user_edited": bool(clean.get("user_edited")),
                "no_teaching_content": bool(clean.get("no_teaching_content")),
                "text_chars": len(clean.get("text") or ""),
            }
        except WorkbenchError:
            clean_summary = {
                "clean_revision": record.get("clean_revision"),
                "raw_revision": record.get("clean_base_raw_revision"),
                "user_edited": bool(record.get("clean_user_edited")),
                "no_teaching_content": bool(record.get("clean_no_teaching_content")),
                "text_chars": 0,
            }
    jobs = [
        row
        for row in __import__("deeptutor.subjects.workbench_jobs", fromlist=["list_job_records"]).list_job_records(subject_id)
        if row.get('kind') in ('retrieval_index','document_prepare') and (row.get('metadata') or {}).get('lecture_id') == lecture_id
    ]
    import_job = None
    if jobs:
        from deeptutor.subjects import workbench_jobs
        from deeptutor.subjects.workbench_contracts import job_view

        jobs.sort(key=workbench_jobs.job_sort_key, reverse=True)
        import_job = job_view(jobs[0])
    clean_jobs = [
        row
        for row in __import__("deeptutor.subjects.workbench_jobs", fromlist=["list_job_records"]).list_job_records(subject_id)
        if row.get("kind") == "lecture_clean" and (row.get("metadata") or {}).get("lecture_id") == lecture_id
    ]
    clean_job = None
    if clean_jobs:
        from deeptutor.subjects import workbench_jobs
        from deeptutor.subjects.workbench_contracts import job_view

        clean_jobs.sort(key=workbench_jobs.job_sort_key, reverse=True)
        clean_job = job_view(clean_jobs[0])
    return {
        "lecture": _public_lecture(subject_id, record),
        "raw": {
            "revision": record.get("raw_revision"),
            "sha256": record.get("raw_sha256"),
            "char_count": record.get("raw_char_count", len(raw)),
            "user_edited": bool(record.get("raw_user_edited")),
            "available": raw_available,
            "time_accuracy": record.get("time_accuracy"),
            "time_chunks": list(record.get("time_chunks") or []),
            "source_file_name": record.get("source_file_name") or "",
        },
        "clean": clean_summary,
        "source": {
            "available": source_available,
            "reason": source_reason,
            "origin": record.get("origin"),
        },
        "speaker_verified": False,
        "speaker_note": "没有声纹/说话人分离；说话人标签只能是模型建议。",
        "clean_job": clean_job,
        "import_job": import_job,
    }


def _raw_display_blocks(raw_revision: str, text: str) -> list[dict]:
    # Display/edit is lossless. Decision blocks deliberately trim whitespace
    # and must not be used to reconstruct the user's original document.
    return _fallback_text_blocks(text, raw_revision)


def _fallback_text_blocks(text: str, prefix: str) -> list[dict]:
    rows: list[dict] = []
    start = 0
    index = 0
    while start < len(text):
        end = min(len(text), start + 4000)
        if end < len(text):
            newline = text.rfind("\n", start + 1, end)
            if newline > start + 1000:
                end = newline + 1
            else:
                space = text.rfind(" ", start + 1, end)
                if space > start + 1000:
                    end = space + 1
        rows.append(
            {
                "id": f"{prefix}_{index}",
                "text": text[start:end],
                "char_range": {"start": start, "end": end, "unit": "codepoint"},
            }
        )
        index += 1
        start = end
    return rows


def _paginate_blocks(blocks: Sequence[Mapping[str, Any]], *, cursor: str | None, scope: str, limit: int) -> tuple[list[dict], str | None]:
    offset = decode_cursor(cursor, scope)
    page = [dict(row) for row in blocks[offset:offset + limit]]
    next_offset = offset + len(page)
    return page, (encode_cursor(scope, next_offset) if next_offset < len(blocks) else None)


def get_text_page(
    subject_id: str,
    lecture_id: str,
    *,
    view: str,
    revision: str | None,
    cursor: str | None,
    limit: int,
) -> dict:
    if view not in ("raw", "clean"):
        raise WorkbenchError(WorkbenchCode.INVALID_INPUT, detail="view must be raw or clean")
    state = _read_state(subject_id)
    if state is None:
        raise WorkbenchError(WorkbenchCode.LECTURE_NOT_FOUND)
    record = _lecture_by_id(state["lectures"], lecture_id)
    time_chunks: list[dict] = []
    time_accuracy: str | None = None
    if view == "raw":
        target = str(revision or record.get("raw_revision") or "")
        if RAW_REVISION_RE.fullmatch(target) is None:
            raise WorkbenchError(WorkbenchCode.SOURCE_UNAVAILABLE, detail="原课堂版本非法")
        if target == record.get("raw_revision"):
            text = read_raw(subject_id, record)
            time_chunks = list(record.get("time_chunks") or [])
            time_accuracy = record.get("time_accuracy")
        else:
            # Old raw snapshots remain immutable and readable by revision, but
            # the unreliable chunk timing belongs only to the current ASR file.
            path = _confined(subject_id, _snapshot_relative(lecture_id, target))
            if not _is_regular(path):
                raise WorkbenchError(WorkbenchCode.SOURCE_UNAVAILABLE, detail="原课堂版本不存在")
            text = _read_text_file(path)
            time_chunks = []
            time_accuracy = None
        blocks = _raw_display_blocks(target, text)
    else:
        clean_revision = str(revision or record.get("clean_revision") or "")
        if not clean_revision:
            raise WorkbenchError(WorkbenchCode.SOURCE_UNAVAILABLE, detail="尚无清洗稿")
        clean = get_clean_record(subject_id, lecture_id, clean_revision)
        text = str(clean.get("text") or "")
        blocks = _fallback_text_blocks(text, "clean")
        time_chunks = []
        time_accuracy = None
    scope = f"lectures:{subject_id}:{lecture_id}:{view}:{revision or 'current'}"
    page, next_cursor = _paginate_blocks(blocks, cursor=cursor, scope=scope, limit=limit)
    if view == "raw" and time_chunks and page:
        start = min(int((row.get("char_range") or {}).get("start") or 0) for row in page)
        end = max(int((row.get("char_range") or {}).get("end") or 0) for row in page)
        time_chunks = [
            row for row in time_chunks
            if int(row.get("end_char") or 0) > start and int(row.get("start_char") or 0) < end
        ]
    return {
        "lecture_id": lecture_id,
        "view": view,
        "revision": revision or (record.get("raw_revision") if view == "raw" else record.get("clean_revision")),
        "blocks": page,
        "next_cursor": next_cursor,
        "time_accuracy": time_accuracy,
        "time_chunks": time_chunks,
        "speaker_verified": False,
    }


# ---------------------------------------------------------------------------
# Clean revisions
# ---------------------------------------------------------------------------
_CLEAN_DECISIONS = {"keep", "drop", "review"}
_CLEAN_REASONS = {
    "teaching",
    "exam_signal",
    "irrelevant",
    "noise",
    "speaker_uncertain",
    "mixed_content",
    "context_needed",
}
_CLEAN_SPEAKERS = {"teacher", "other", "unknown"}
_CLEAN_BLOCK_FIELDS = {"id", "text", "decision", "reason", "speaker_hint", "speaker_verified"}


def _validate_clean_blocks(blocks: Any) -> list[dict]:
    if not isinstance(blocks, list) or len(blocks) > 100_000:
        raise WorkbenchError(WorkbenchCode.INVALID_INPUT, detail="清洗块数量非法")
    out: list[dict] = []
    seen: set[str] = set()
    for index, block in enumerate(blocks):
        if not isinstance(block, Mapping) or set(block) != _CLEAN_BLOCK_FIELDS:
            raise WorkbenchError(WorkbenchCode.INVALID_INPUT, detail=f"清洗块 {index} 字段非法")
        block_id = block.get("id")
        text = block.get("text")
        if not isinstance(block_id, str) or not block_id or len(block_id) > 256 or block_id in seen:
            raise WorkbenchError(WorkbenchCode.INVALID_INPUT, detail="清洗块 id 非法")
        if not isinstance(text, str) or len(text) > 8000:
            raise WorkbenchError(WorkbenchCode.INVALID_INPUT, detail="清洗块文本非法")
        if block.get("decision") not in _CLEAN_DECISIONS or block.get("reason") not in _CLEAN_REASONS:
            raise WorkbenchError(WorkbenchCode.INVALID_INPUT, detail="清洗块决策非法")
        if block.get("speaker_hint") not in _CLEAN_SPEAKERS or block.get("speaker_verified") is not False:
            raise WorkbenchError(WorkbenchCode.INVALID_INPUT, detail="清洗块说话人状态非法")
        seen.add(block_id)
        out.append(
            {
                "id": block_id,
                "text": text,
                "decision": block["decision"],
                "reason": block["reason"],
                "speaker_hint": block["speaker_hint"],
                "speaker_verified": False,
            }
        )
    return out


def _validate_coverage(value: Any) -> dict:
    if not isinstance(value, Mapping) or set(value) != {
        "processed", "successful", "failed", "unprocessed", "unsupported", "total", "state"
    }:
        raise WorkbenchError(WorkbenchCode.INVALID_INPUT, detail="coverage 字段非法")
    numbers = {}
    for key in ("processed", "successful", "failed", "unprocessed", "unsupported", "total"):
        raw = value.get(key)
        if isinstance(raw, bool) or not isinstance(raw, int) or raw < 0:
            raise WorkbenchError(WorkbenchCode.INVALID_INPUT, detail="coverage 计数非法")
        numbers[key] = raw
    if value.get("state") not in ("complete", "partial", "failed", "not_started"):
        raise WorkbenchError(WorkbenchCode.INVALID_INPUT, detail="coverage 状态非法")
    if numbers["processed"] != numbers["successful"] + numbers["failed"] + numbers["unsupported"]:
        raise WorkbenchError(WorkbenchCode.INVALID_INPUT, detail="coverage 不一致")
    if numbers["total"] != numbers["processed"] + numbers["unprocessed"]:
        raise WorkbenchError(WorkbenchCode.INVALID_INPUT, detail="coverage 不一致")
    return {**numbers, "state": str(value["state"])}


def _clean_from_selection(blocks: Sequence[Mapping[str, Any]], selected: Sequence[str]) -> str:
    wanted = set(selected)
    texts = [str(block["text"]) for block in blocks if block["id"] in wanted]
    return "\n\n".join(texts)


def _clean_sha(clean_revision: str, text: str) -> str:
    return hashlib.sha256(f"{clean_revision}\0{text}".encode("utf-8")).hexdigest()


def _clean_record_path(subject_id: str, row: Mapping[str, Any], clean_revision: str) -> tuple[Path, Path]:
    json_path = _confined(subject_id, _clean_relative(str(row["lecture_id"]), clean_revision))
    text_path = _confined(subject_id, _clean_text_relative(str(row["lecture_id"]), clean_revision))
    return json_path, text_path


def get_clean_record(subject_id: str, lecture_id: str, clean_revision: str) -> dict:
    if not isinstance(clean_revision, str) or CLEAN_REVISION_RE.fullmatch(clean_revision) is None:
        raise WorkbenchError(WorkbenchCode.SOURCE_UNAVAILABLE)
    state = _read_state(subject_id)
    if state is None:
        raise WorkbenchError(WorkbenchCode.LECTURE_NOT_FOUND)
    row = _lecture_by_id(state["lectures"], lecture_id)
    json_path, text_path = _clean_record_path(subject_id, row, clean_revision)
    if not _is_regular(json_path) or not _is_regular(text_path):
        raise WorkbenchError(WorkbenchCode.SOURCE_UNAVAILABLE)
    try:
        payload = json_store._strict_loads(json_store._read_text(json_path) or "null", source=json_path)
        text = _read_text_file(text_path)
    except Exception as exc:
        raise WorkbenchError(WorkbenchCode.SOURCE_UNAVAILABLE, cause=exc) from exc
    if not isinstance(payload, dict) or payload.get("lecture_id") != lecture_id or payload.get("clean_revision") != clean_revision:
        raise WorkbenchError(WorkbenchCode.SOURCE_UNAVAILABLE)
    if payload.get("text_sha256") != _sha_text(text):
        raise WorkbenchError(WorkbenchCode.SOURCE_CHANGED)
    payload["text"] = text
    return payload


def _clean_record_public(record: Mapping[str, Any]) -> dict:
    warnings = [str(item)[:1000] for item in record.get("warnings") or [] if str(item).strip()][:100]
    return {
        "lecture_id": str(record["lecture_id"]),
        "raw_revision": str(record["raw_revision"]),
        "clean_revision": str(record["clean_revision"]),
        "blocks": [dict(block) for block in record["blocks"]],
        "selected_block_ids": [str(item) for item in record["selected_block_ids"]],
        "coverage": dict(record["coverage"]),
        "warnings": warnings,
    }


def get_clean_preview(subject_id: str, lecture_id: str, *, clean_revision: str | None = None) -> dict:
    state = _read_state(subject_id)
    if state is None:
        raise WorkbenchError(WorkbenchCode.LECTURE_NOT_FOUND)
    row = _lecture_by_id(state["lectures"], lecture_id)
    target = clean_revision or row.get("clean_revision")
    if not target:
        raise WorkbenchError(WorkbenchCode.SOURCE_UNAVAILABLE, detail="尚无清洗预览")
    record = get_clean_record(subject_id, lecture_id, str(target))
    return _clean_record_public(record)


def save_clean_preview(
    subject_id: str,
    lecture_id: str,
    *,
    raw_revision: str,
    blocks: Sequence[Mapping[str, Any]],
    selected_block_ids: Sequence[str],
    coverage: Mapping[str, Any],
    warnings: Sequence[str],
) -> dict:
    """Worker-only publication of a fully validated preview (no user action yet)."""
    clean_blocks = _validate_clean_blocks(blocks)
    coverage_value = _validate_coverage(coverage)
    block_ids = [str(block["id"]) for block in clean_blocks]
    selected_raw = [str(item) for item in selected_block_ids]
    if len(selected_raw) != len(set(selected_raw)) or any(item not in block_ids for item in selected_raw):
        raise WorkbenchError(WorkbenchCode.INVALID_INPUT, detail="selected_block_ids 非法")
    selected = [item for item in block_ids if item in set(selected_raw)]
    clean_text = _clean_from_selection(clean_blocks, selected)
    no_teaching = not clean_text.strip()
    # Every completed analysis is an immutable version, even when its text is
    # identical but reasons, speaker suggestions or warnings have changed.
    clean_revision = "lclean_" + uuid.uuid4().hex[:24]
    selected_blocks = [block for block in clean_blocks if block["id"] in set(selected)]
    display_blocks = [
        {
            "id": block["id"],
            "text": block["text"],
            "char_range": _next_clean_range(selected_blocks, index),
        }
        for index, block in enumerate(selected_blocks)
    ]
    clean_payload = {
        "schema_version": 1,
        "lecture_id": lecture_id,
        "raw_revision": raw_revision,
        "clean_revision": clean_revision,
        "blocks": clean_blocks,
        "selected_block_ids": selected,
        "coverage": coverage_value,
        "warnings": [str(item)[:1000] for item in warnings][:100],
        "text_sha256": _sha_text(clean_text),
        "display_blocks": display_blocks,
        "block_map": [],
        "user_edited": False,
        "no_teaching_content": no_teaching,
        "created_at": utc_now(),
    }
    with _transaction(subject_id):
        state = _read_state(subject_id)
        if state is None:
            raise WorkbenchError(WorkbenchCode.LECTURE_NOT_FOUND)
        row = dict(_lecture_by_id(state["lectures"], lecture_id))
        if row.get("raw_revision") != raw_revision:
            raise WorkbenchError(WorkbenchCode.SOURCE_CHANGED)
        from deeptutor.subjects.lecture_cleaning import build_blocks

        actual = build_blocks(read_raw(subject_id, row), raw_revision)
        if [(block["id"], block["text"]) for block in clean_blocks] != [(block["id"], block["text"]) for block in actual]:
            raise WorkbenchError(WorkbenchCode.SOURCE_CHANGED)
        json_path, text_path = _clean_record_path(subject_id, row, clean_revision)
        _write_text_version(subject_id, _clean_text_relative(lecture_id, clean_revision), clean_text)
        json_store.make_directory(json_path.parent)
        temporary = json_path.parent / f".{json_path.name}.{uuid.uuid4().hex}.tmp"
        try:
            json_store.atomic_write_object(temporary, clean_payload)
            os.replace(temporary, json_path)
        finally:
            temporary.unlink(missing_ok=True)
        rows = list(state["lectures"])
        row.update(
            {
                "revision": new_revision("lecrev_", [lecture_id, clean_revision]),
                "clean_revision": clean_revision,
                "clean_sha256": _sha_text(clean_text),
                "clean_path": _clean_relative(lecture_id, clean_revision),
                "clean_text_path": _clean_text_relative(lecture_id, clean_revision),
                "clean_base_raw_revision": raw_revision,
                "clean_user_edited": False,
                "clean_no_teaching_content": no_teaching,
                "updated_at": utc_now(),
            }
        )
        for index, item in enumerate(rows):
            if item.get("lecture_id") == lecture_id:
                rows[index] = row
                break
        _write_state(subject_id, rows)
    return get_clean_preview(subject_id, lecture_id, clean_revision=clean_revision)


def _block_offset(blocks: Sequence[Mapping[str, Any]], index: int) -> int:
    # The cleaned text is the selected blocks joined by two newlines, so ranges
    # are derivable without pretending to be original ASR coordinates.
    start = 0
    for item in blocks[:index]:
        start += len(str(item.get("text") or "")) + 2
    return start


def _map_edited_blocks(blocks: Sequence[Mapping[str, Any]], edited_text: str) -> tuple[list[dict], list[dict], int]:
    display: list[dict] = []
    mapping: list[dict] = []
    unlocated = 0
    cursor = 0
    for block in blocks:
        found = edited_text.find(str(block["text"]), cursor)
        if found < 0:
            unlocated += 1
            mapping.append({"block_id": block["id"], "char_range": None})
            continue
        cursor = found + len(str(block["text"]))
        mapping.append(
            {
                "block_id": block["id"],
                "char_range": {"start": found, "end": cursor, "unit": "codepoint"},
            }
        )
    rebuilt = "\n\n".join(str(block["text"]) for block in blocks)
    if unlocated or not mapping or edited_text != rebuilt:
        # Preserve the complete edited body as one user-edited segment. The
        # block_map still records every original block that could be aligned;
        # we do not pretend the rest has an ASR/page coordinate.
        if edited_text != rebuilt:
            unlocated += 1
        display = _fallback_text_blocks(edited_text, "user_edited")
    else:
        display = [
            {
                "id": item["block_id"],
                "text": str(blocks[index]["text"]),
                "char_range": item["char_range"],
            }
            for index, item in enumerate(mapping)
        ]
    return display, mapping, unlocated


def save_selected_clean_revision(
    subject_id: str,
    lecture_id: str,
    *,
    expected_revision: str,
    base_clean_revision: str,
    selected_block_ids: Sequence[str],
    edited_text: str | None,
    request_id: str,
) -> dict:
    digest = _request_digest(
        "save_clean",
        {
            "lecture_id": lecture_id,
            "expected_revision": expected_revision,
            "base_clean_revision": base_clean_revision,
            "selected_block_ids": list(selected_block_ids),
            "edited_text_sha256": _sha_text(edited_text) if isinstance(edited_text, str) else None,
        },
    )
    with _transaction(subject_id):
        prior = lookup_request(subject_id, request_id, digest)
        if prior is not None:
            return dict(prior)
        state = _read_state(subject_id)
        if state is None:
            raise WorkbenchError(WorkbenchCode.LECTURE_NOT_FOUND)
        rows = list(state["lectures"])
        row = dict(_lecture_by_id(rows, lecture_id))
        if row.get("revision") != expected_revision:
            raise WorkbenchError(WorkbenchCode.REVISION_CONFLICT)
        if row.get("clean_revision") != base_clean_revision:
            raise WorkbenchError(WorkbenchCode.REVISION_CONFLICT)
        base = get_clean_record(subject_id, lecture_id, base_clean_revision)
        block_by_id = {str(block["id"]): block for block in base["blocks"]}
        requested = [str(item) for item in selected_block_ids]
        if len(requested) != len(set(requested)) or any(item not in block_by_id for item in requested):
            raise WorkbenchError(WorkbenchCode.INVALID_INPUT, detail="selected_block_ids 非法")
        selected = [str(block["id"]) for block in base["blocks"] if str(block["id"]) in set(requested)]
        if edited_text is not None:
            edited = _validate_raw_text(edited_text, what="编辑后的课堂讲义")
        else:
            edited = None
        text = _clean_from_selection([block_by_id[item] for item in selected], selected)
        if edited is not None:
            text = edited
        if not text.strip():
            raise WorkbenchError(WorkbenchCode.INVALID_INPUT, detail="未检测到可导入的授课内容")
        suffix = _sha_text(text)
        clean_revision = "lclean_" + hashlib.sha256(
            f"{base_clean_revision}\0{suffix}\0{','.join(selected)}\0{int(edited is not None)}".encode()
        ).hexdigest()[:24]
        display_blocks: list[dict]
        block_map: list[dict] = []
        unlocated = 0
        if edited is not None:
            selected_blocks = [block_by_id[item] for item in selected]
            display_blocks, block_map, unlocated = _map_edited_blocks(selected_blocks, text)
        else:
            selected_blocks = [block_by_id[item] for item in selected]
            display_blocks = [
                {
                    "id": block["id"],
                    "text": block["text"],
                    "char_range": _next_clean_range(selected_blocks, index),
                }
                for index, block in enumerate(selected_blocks)
            ]
        warnings = list(base.get("warnings") or [])
        if edited is not None:
            warnings.append("正文经过人工编辑；无法逐块对齐的片段标为用户编辑，时间定位为空。")
        if unlocated:
            warnings.append(f"有 {unlocated} 个原块无法在编辑稿中对齐。")
        payload = {
            "schema_version": 1,
            "lecture_id": lecture_id,
            "raw_revision": base["raw_revision"],
            "clean_revision": clean_revision,
            "blocks": base["blocks"],
            "selected_block_ids": selected,
            "coverage": dict(base["coverage"]),
            "warnings": warnings[:100],
            "text_sha256": _sha_text(text),
            "display_blocks": display_blocks,
            "block_map": block_map,
            "user_edited": edited is not None,
            "no_teaching_content": False,
            "created_at": utc_now(),
        }
        json_path, _text_path = _clean_record_path(subject_id, row, clean_revision)
        _write_text_version(subject_id, _clean_text_relative(lecture_id, clean_revision), text)
        json_store.make_directory(json_path.parent)
        temporary = json_path.parent / f".{json_path.name}.{uuid.uuid4().hex}.tmp"
        try:
            json_store.atomic_write_object(temporary, payload)
            os.replace(temporary, json_path)
        finally:
            temporary.unlink(missing_ok=True)
        row.update(
            {
                "revision": new_revision("lecrev_", [lecture_id, clean_revision]),
                "clean_revision": clean_revision,
                "clean_sha256": _sha_text(text),
                "clean_path": _clean_relative(lecture_id, clean_revision),
                "clean_text_path": _clean_text_relative(lecture_id, clean_revision),
                "clean_base_raw_revision": base["raw_revision"],
                "clean_user_edited": edited is not None,
                "clean_no_teaching_content": False,
                "updated_at": utc_now(),
            }
        )
        for index, item in enumerate(rows):
            if item.get("lecture_id") == lecture_id:
                rows[index] = row
                break
        _write_state(subject_id, rows)
        result = {
            "lecture": _public_lecture(subject_id, row),
            "clean_revision": clean_revision,
            "user_edited": edited is not None,
            "warnings": warnings[:100],
            "text_sha256": _sha_text(text),
            "unlocated_blocks": unlocated,
        }
        remember_request(subject_id, request_id, digest, result)
        return result


def _next_clean_range(blocks: Sequence[Mapping[str, Any]], index: int) -> dict:
    start = _block_offset(blocks, index)
    return {"start": start, "end": start + len(str(blocks[index]["text"])), "unit": "codepoint"}


def clean_text_for_import(subject_id: str, lecture_id: str, clean_revision: str) -> tuple[str, dict, dict]:
    state = _read_state(subject_id)
    if state is None:
        raise WorkbenchError(WorkbenchCode.LECTURE_NOT_FOUND)
    row = _lecture_by_id(state["lectures"], lecture_id)
    if row.get("clean_revision") != clean_revision:
        raise WorkbenchError(WorkbenchCode.REVISION_CONFLICT)
    clean = get_clean_record(subject_id, lecture_id, clean_revision)
    if clean.get("raw_revision") != row.get("raw_revision"):
        raise WorkbenchError(WorkbenchCode.REVISION_CONFLICT)
    read_raw(subject_id, row)
    if bool(clean.get("no_teaching_content")) or not str(clean.get("text") or "").strip():
        raise WorkbenchError(WorkbenchCode.INVALID_INPUT, detail="未检测到授课内容，不创建空讲义")
    return str(clean["text"]), clean, dict(row)


def mark_import_committed(
    subject_id: str,
    lecture_id: str,
    *,
    material_id: str,
    raw_revision: str,
    clean_revision: str,
    job_id: str,
) -> dict:
    with _transaction(subject_id):
        state = _read_state(subject_id)
        if state is None:
            raise WorkbenchError(WorkbenchCode.LECTURE_NOT_FOUND)
        rows = list(state["lectures"])
        row = dict(_lecture_by_id(rows, lecture_id))
        row.update(
            {
                "revision": new_revision("lecrev_", [lecture_id, material_id, clean_revision]),
                "imported_material_id": material_id,
                "imported_raw_revision": raw_revision,
                "imported_clean_revision": clean_revision,
                "imported_job_id": job_id,
                "import_state": "saved",
                "updated_at": utc_now(),
            }
        )
        for index, item in enumerate(rows):
            if item.get("lecture_id") == lecture_id:
                rows[index] = row
                break
        _write_state(subject_id, rows)
        return _public_lecture(subject_id, row)


def find_import_material(subject_id: str, lecture_id: str) -> dict | None:
    state = _read_state(subject_id)
    if state is None:
        return None
    try:
        row = _lecture_by_id(state["lectures"], lecture_id)
    except WorkbenchError:
        return None
    material = _imported_material(subject_id, row)
    return dict(material) if material is not None else None


def latest_clean_job(subject_id: str, lecture_id: str, raw_revision: str) -> dict | None:
    from deeptutor.subjects import workbench_jobs

    jobs = [
        row for row in workbench_jobs.list_job_records(subject_id, kind="lecture_clean")
        if (row.get("metadata") or {}).get("lecture_id") == lecture_id
        and (row.get("metadata") or {}).get("raw_revision") == raw_revision
    ]
    jobs.sort(key=workbench_jobs.job_sort_key, reverse=True)
    return jobs[0] if jobs else None


def export_projection(subject_id: str) -> tuple[dict, list[tuple[Path, str]]]:
    """Sanitized lecture metadata plus only confirmed/imported version files."""
    state = _read_state(subject_id)
    if state is None:
        return {"schema_version": SCHEMA_VERSION, "revision": "none", "lectures": []}, []
    files: list[tuple[Path, str]] = []
    public_rows: list[dict] = []
    for row in state["lectures"]:
        public = _public_lecture(subject_id, row)
        public_rows.append(
            {
                **public,
                "raw_version": {
                    "revision": row.get("raw_revision"),
                    "sha256": row.get("raw_sha256"),
                    "char_count": row.get("raw_char_count"),
                    "time_accuracy": row.get("time_accuracy"),
                    "user_edited": bool(row.get("raw_user_edited")),
                },
                "clean_version": None,
            }
        )
        raw_path = _confined(subject_id, str(row.get("raw_path") or ""))
        if _is_regular(raw_path):
            files.append((raw_path, f"learning/lecture_versions/raw/{row['lecture_id']}/{row['raw_revision']}.txt"))
        material = _imported_material(subject_id, row)
        if material is None or not material.get("import_clean_revision"):
            continue
        # The catalog identifies the confirmed version. The current classroom
        # preview can be newer, or absent after an edit to the raw document.
        imported_clean = str(material["import_clean_revision"])
        clean = get_clean_record(subject_id, row["lecture_id"], imported_clean)
        public_rows[-1]["clean_version"] = {
            "revision": clean["clean_revision"],
            "sha256": _sha_text(clean["text"]),
            "user_edited": bool(clean.get("user_edited")),
            "no_teaching_content": bool(clean.get("no_teaching_content")),
            "selected_block_ids": list(clean.get("selected_block_ids") or []),
            "coverage": dict(clean.get("coverage") or {}),
        }
        imported_raw = str(clean["raw_revision"])
        source_path = _confined(subject_id, _snapshot_relative(row["lecture_id"], imported_raw))
        source_name = f"learning/lecture_versions/raw/{row['lecture_id']}/{imported_raw}.txt"
        if _is_regular(source_path) and all(name != source_name for _, name in files):
            files.append((source_path, source_name))
        json_path, text_path = _clean_record_path(subject_id, row, imported_clean)
        if _is_regular(text_path):
            files.append((text_path, f"learning/lecture_versions/clean/{row['lecture_id']}/{imported_clean}.txt"))
        if _is_regular(json_path):
            files.append((json_path, f"learning/lecture_versions/decisions/{row['lecture_id']}/{imported_clean}.json"))
    projection = {
        "schema_version": SCHEMA_VERSION,
        "revision": state["revision"],
        "lectures": public_rows,
    }
    return projection, files


def block_time_range(raw_view: Mapping[str, Any], start: int, end: int) -> dict | None:
    """Return a containing ASR chunk, never pretend it is word-level timing."""
    if raw_view.get("user_edited") or raw_view.get("raw_user_edited"):
        return None
    for chunk in raw_view.get("time_chunks") or []:
        if int(chunk.get("start_char") or 0) <= start and end <= int(chunk.get("end_char") or -1):
            return {"start_ms": int(chunk["start_ms"]), "end_ms": int(chunk["end_ms"]),
                    "accuracy": "chunk"}
    return None


def source_display(subject_id: str, lecture_id: str) -> dict:
    """Read-only names for presentation, separate from immutable evidence."""
    detail = get_lecture_detail(subject_id, lecture_id)
    return {"lecture_title": detail["lecture"]["title"],
            "recording_name": detail["raw"].get("source_file_name") or None}


def validate_source_refs(
    subject_id: str,
    *,
    lecture_id: str,
    raw_revision: str,
    clean_revision: str,
    selected_block_ids: Sequence[str],
) -> tuple[dict, list[dict]]:
    """Validate a classroom source selection before exam-point detection."""
    state = _read_state(subject_id)
    if state is None:
        raise WorkbenchError(WorkbenchCode.LECTURE_NOT_FOUND)
    row = _lecture_by_id(state["lectures"], lecture_id)
    if row.get("raw_revision") != raw_revision:
        raise WorkbenchError(WorkbenchCode.REVISION_CONFLICT)
    if row.get("clean_revision") != clean_revision:
        raise WorkbenchError(WorkbenchCode.REVISION_CONFLICT)
    clean = get_clean_record(subject_id, lecture_id, clean_revision)
    block_by_id = {str(block["id"]): block for block in detection_blocks(clean)}
    requested = [str(item) for item in selected_block_ids]
    if len(requested) != len(set(requested)) or any(item not in block_by_id for item in requested):
        raise WorkbenchError(WorkbenchCode.INVALID_INPUT, detail="考点来源块非法")
    selected = [block_by_id[item] for item in requested]
    from deeptutor.subjects.lecture_cleaning import build_blocks

    raw = read_raw(subject_id, row)
    raw_blocks = {str(block["id"]): block for block in build_blocks(raw, raw_revision)}
    result = []
    for block in selected:
        raw_block = raw_blocks.get(str(block["id"]))
        time_range = None
        char_range = None
        if raw_block is not None and not clean.get("user_edited"):
            start = int(raw_block["char_start"])
            end = int(raw_block["char_end"])
            char_range = {"start": start, "end": end, "unit": "codepoint"}
            time_range = block_time_range(row, start, end)
        result.append(
            {
                "lecture_id": lecture_id,
                "raw_revision": raw_revision,
                "clean_revision": clean_revision,
                "block_id": block["id"],
                "quote": block["text"][:4000],
                "char_range": char_range,
                "time_range": time_range,
                "speaker_verified": False,
            }
        )
    return row, result


def detection_blocks(clean: Mapping[str, Any]) -> list[dict]:
    """The saved edited body is authoritative; never resurrect removed text."""
    return list(clean.get("display_blocks") or []) if clean.get("user_edited") else list(clean["blocks"])


__all__ = [
    "LECTURES_NAME",
    "MAX_RAW_CHARS",
    "VERSIONS_DIR",
    "clean_text_for_import",
    "collection_revision",
    "edit_raw",
    "export_projection",
    "find_import_material",
    "get_clean_preview",
    "get_clean_record",
    "get_lecture_detail",
    "get_text_page",
    "latest_clean_job",
    "list_lectures_page",
    "list_sources",
    "mark_import_committed",
    "read_raw",
    "register_asr",
    "register_legacy",
    "register_paste",
    "save_clean_preview",
    "save_selected_clean_revision",
    "validate_source_refs",
]
