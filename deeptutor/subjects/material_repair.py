"""Controlled legacy repair: preview differences, then sync raw from originals.

The authoritative direction is always ``materials`` -> ``raw``.  A missing
original is reported as ``original_missing`` and is never resurrected from a raw
copy (that would silently turn a lost upload into a different material).  No
repair starts an index task or invokes a model; the UI must explicitly rebuild
afterwards.
"""

from __future__ import annotations

from contextlib import contextmanager, ExitStack
import hashlib
import json
import os
from pathlib import Path
import shutil
from typing import Any, Mapping, Sequence

from deeptutor.subjects import (
    json_store,
    material_catalog,
    material_manifest,
    store,
    subject_operations,
    uploads,
)
from deeptutor.subjects.workbench_errors import WorkbenchCode, WorkbenchError

_REPAIR_ACTION = "sync_raw_from_materials"
_READ_CHUNK = 1 << 20


def _regular(path: Path) -> bool:
    try:
        info = os.lstat(path)
    except FileNotFoundError:
        return False
    return os.path.isfile(path) and not os.path.islink(path)


def _sha(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for block in iter(lambda: handle.read(_READ_CHUNK), b""):
            digest.update(block)
    return digest.hexdigest()


def _subject_rel(subject_id: str, relative: str) -> Path:
    root = store.subject_dir(subject_id)
    return json_store.confined(root, root / relative)


def _diff(subject_id: str, rows: Sequence[Mapping[str, Any]]) -> list[dict]:
    differences: list[dict] = []
    known_raw: set[str] = set()
    for row in rows:
        if row.get("deleted"):
            continue
        material_id = str(row["material_id"])
        filename = str(row.get("filename") or "")
        kind = str(row.get("kind") or "")
        kb_name = str(row.get("kb_name") or "")
        if not kb_name:
            continue
        kb_candidate = Path(store.subject_dir(subject_id)) / "knowledge_bases" / kb_name
        if not kb_candidate.is_dir() or kb_candidate.is_symlink():
            # The material was never published to an index; that is not a
            # legacy two-copy inconsistency, and repair must not create a KB.
            continue
        original = _subject_rel(subject_id, str(row.get("storage_path") or ""))
        raw = _subject_rel(subject_id, str(row.get("raw_path") or ""))
        known_raw.add(str(row.get("raw_path") or ""))
        original_ok = _regular(original)
        raw_ok = _regular(raw)
        original_hash = _sha(original) if original_ok else None
        raw_hash = _sha(raw) if raw_ok else None
        if not original_ok and not raw_ok:
            differences.append(
                {
                    "kind": "both_missing",
                    "material_id": material_id,
                    "filename": filename,
                    "material_kind": kind,
                    "can_repair": False,
                    "message": "原件与索引副本都不存在，无法恢复。",
                }
            )
            continue
        if not original_ok:
            differences.append(
                {
                    "kind": "original_missing",
                    "material_id": material_id,
                    "filename": filename,
                    "material_kind": kind,
                    "can_repair": False,
                    "message": "原件缺失，仅保留索引副本，不能反向覆盖原件。",
                }
            )
            continue
        if not raw_ok:
            differences.append(
                {
                    "kind": "raw_missing",
                    "material_id": material_id,
                    "filename": filename,
                    "material_kind": kind,
                    "can_repair": True,
                    "message": "索引副本缺失，可从现有原件修复。",
                }
            )
            continue
        if original_hash != raw_hash:
            differences.append(
                {
                    "kind": "raw_differs",
                    "material_id": material_id,
                    "filename": filename,
                    "material_kind": kind,
                    "can_repair": True,
                    "message": "索引副本与现有原件不一致，可按原件修复副本。",
                }
            )
    # Raw-only files are a diagnostic, never a repair source.  A missing
    # authoritative original is not silently recreated from the index copy.
    kb_root = Path(store.subject_dir(subject_id)) / "knowledge_bases"
    if kb_root.is_dir() and not kb_root.is_symlink():
        for kb_dir in sorted(kb_root.iterdir(), key=lambda item: item.name):
            if not kb_dir.is_dir() or kb_dir.is_symlink():
                continue
            raw_dir = kb_dir / "raw"
            if not raw_dir.is_dir() or raw_dir.is_symlink():
                continue
            for child in sorted(raw_dir.rglob("*")):
                if not _regular(child):
                    continue
                relative = child.relative_to(Path(store.subject_dir(subject_id))).as_posix()
                if relative in known_raw:
                    continue
                filename = child.name
                inferred_kind = str(kb_dir.name).removesuffix("-kb")
                if inferred_kind not in ("textbook", "ppt", "assignment", "past_exam", "board", "lecture", "other"):
                    inferred_kind = "other"
                differences.append(
                    {
                        "kind": "original_missing",
                        "material_id": material_catalog.material_id_for(subject_id, inferred_kind, filename),
                        "filename": filename,
                        "material_kind": inferred_kind,
                        "can_repair": False,
                        "message": "原件缺失，仅保留索引副本，不能反向覆盖原件。",
                    }
                )
    # The preview token must bind bytes, not just an unchanged difference
    # label such as "raw_differs" (a persisted catalog doesn't track edits).
    by_id = {str(row["material_id"]): row for row in rows}
    for difference in differences:
        row = by_id.get(difference["material_id"])
        if row is not None:
            for label, field in (("original_sha256", "storage_path"), ("raw_sha256", "raw_path")):
                path = _subject_rel(subject_id, str(row.get(field) or ""))
                difference[label] = _sha(path) if _regular(path) else None
    return differences


def _preview_revision(expected_revision: str, differences: Sequence[Mapping[str, Any]]) -> str:
    payload = json.dumps([expected_revision, list(differences)], ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return "preview_" + hashlib.sha256(payload.encode("utf-8")).hexdigest()[:24]


def preview(subject_id: str, *, expected_revision: str) -> dict:
    rows, revision, legacy = material_catalog.effective_materials(subject_id, include_deleted=True)
    if revision != expected_revision:
        raise WorkbenchError(WorkbenchCode.REVISION_CONFLICT)
    differences = _diff(subject_id, rows)
    preview_revision = _preview_revision(expected_revision, differences)
    return {
        "preview_id": preview_revision,
        "preview_revision": preview_revision,
        "catalog_revision": revision,
        "legacy_projection": bool(legacy),
        "differences": differences,
        "can_repair": any(item.get("can_repair") for item in differences),
    }


def _copy_atomic(source: Path, target: Path) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    temp = target.parent / f".{target.name}.repair-part"
    try:
        if temp.exists():
            temp.unlink()
        with open(source, "rb") as src, open(temp, "xb") as dst:
            shutil.copyfileobj(src, dst, _READ_CHUNK)
            dst.flush()
            os.fsync(dst.fileno())
        os.replace(temp, target)
    except BaseException:
        try:
            temp.unlink()
        except FileNotFoundError:
            pass
        raise


@contextmanager
def _repair_guard(subject_id: str):
    with uploads.staging_root(subject_id) as staging:
        yield Path(staging)


def repair(
    subject_id: str,
    *,
    expected_revision: str,
    preview_revision: str,
    action: str,
    request_id: str,
) -> dict:
    if action != _REPAIR_ACTION:
        raise WorkbenchError(WorkbenchCode.INVALID_INPUT)
    digest = material_catalog.request_digest(
        "material_repair",
        {
            "expected_revision": expected_revision,
            "preview_revision": preview_revision,
            "action": action,
        },
    )
    prior = material_catalog.lookup_request(subject_id, request_id, digest)
    if prior is not None:
        return {**prior, "duplicate": True}
    lease = subject_operations.acquire_activity(subject_id, mode=subject_operations.EXCLUSIVE, kind="repair")
    try:
        # First explicit write may initialize the catalog, but only after the
        # preview still matches the current authoritative bytes.
        current_rows, current_revision, _legacy = material_catalog.effective_materials(
            subject_id, include_deleted=True
        )
        if current_revision != expected_revision:
            raise WorkbenchError(WorkbenchCode.REVISION_CONFLICT)
        differences = _diff(subject_id, current_rows)
        if _preview_revision(expected_revision, differences) != preview_revision:
            raise WorkbenchError(WorkbenchCode.SOURCE_CHANGED)
        repairable = [item for item in differences if item.get("can_repair")]
        if not repairable:
            raise WorkbenchError(WorkbenchCode.INVALID_INPUT, detail="no repairable differences")
        # First explicit write initializes the catalog from the pre-repair
        # authoritative snapshot.  Doing this before touching raw keeps the
        # legacy fingerprint check meaningful and leaves a valid catalog even
        # if the later copy fails and is fully restored.
        initialized_revision = material_catalog.initialize_if_missing(
            subject_id, expected_revision=expected_revision
        )
        by_id = {str(row["material_id"]): row for row in current_rows}
        kb_names = sorted({str(by_id[item["material_id"]].get("kb_name")) for item in repairable})
        with ExitStack() as locks, _repair_guard(subject_id) as staging:
            for kb_name in kb_names:
                kb_dir = uploads.kb_paths(subject_id, kb_name, create=False)[0]
                locks.enter_context(json_store.json_transaction(kb_dir))
                uploads.assert_kb_not_busy(kb_dir)
            if _preview_revision(expected_revision, _diff(subject_id, current_rows)) != preview_revision:
                raise WorkbenchError(WorkbenchCode.SOURCE_CHANGED)
            backups: list[tuple[Path, Path | None]] = []
            manifests: dict[str, tuple[Path, bytes | None]] = {}
            try:
                for item in repairable:
                    row = by_id[item["material_id"]]
                    original = _subject_rel(subject_id, str(row["storage_path"]))
                    target = _subject_rel(subject_id, str(row["raw_path"]))
                    if not _regular(original):
                        raise WorkbenchError(WorkbenchCode.SOURCE_CHANGED)
                    backup = staging / f"backup-{len(backups)}-{target.name}"
                    if _regular(target):
                        _copy_atomic(target, backup)
                        backups.append((target, backup))
                    else:
                        backups.append((target, None))
                    _copy_atomic(original, target)
                    if _sha(original) != item["original_sha256"] or _sha(target) != item["original_sha256"]:
                        raise WorkbenchError(WorkbenchCode.SOURCE_CHANGED)
                # Rebuild each touched KB manifest from the actual raw tree.
                for kb_name in sorted({str(by_id[item["material_id"]].get("kb_name")) for item in repairable}):
                    kb_dir = uploads.kb_paths(subject_id, kb_name, create=False)[0]
                    manifest_file = material_manifest.manifest_path(kb_dir)
                    previous = manifest_file.read_bytes() if manifest_file.is_file() else None
                    manifests[kb_name] = (manifest_file, previous)
                    files = material_manifest.source_files(kb_dir / "raw")
                    manifest = material_manifest.build_manifest(
                        subject_id=subject_id, kb_name=kb_name, files=files
                    )
                    material_manifest.save_manifest(kb_dir, manifest)
                # Mark the index as stale; repair never rebuilds silently.
                for kb_name in sorted(manifests):
                    base = uploads.kb_base_path(subject_id)
                    from deeptutor.knowledge.manager import KnowledgeBaseManager

                    manager = KnowledgeBaseManager(base_dir=str(base))
                    manager.update_kb_status(
                        name=kb_name,
                        status="stale",
                        progress={
                            "stage": "stale",
                            "message": "旧资料副本已按原件修复，请显式重建索引。",
                            "percent": 0,
                            "reason": "legacy_repair",
                        },
                    )
            except BaseException as exc:
                for target, backup in reversed(backups):
                    try:
                        if backup is None:
                            target.unlink(missing_ok=True)
                        else:
                            _copy_atomic(backup, target)
                    except OSError:
                        pass
                for _kb, (path, previous) in manifests.items():
                    try:
                        if previous is None:
                            path.unlink(missing_ok=True)
                        else:
                            json_store.atomic_write_object(path, json.loads(previous.decode("utf-8")))
                    except Exception:
                        pass
                if isinstance(exc, WorkbenchError):
                    raise
                raise WorkbenchError(WorkbenchCode.STORAGE_ERROR, cause=exc) from exc
            material_catalog.reconcile_repaired_sources(subject_id, [by_id[item["material_id"]] for item in repairable])
        revision = material_catalog.read_catalog(subject_id)["revision"]
        remaining = _diff(
            subject_id,
            material_catalog.effective_materials(subject_id, include_deleted=True)[0],
        )
        result = {
            "repaired": len(repairable),
            "catalog_revision": revision,
            "remaining_differences": remaining,
            "index_rebuilt": False,
            "message": "已按现有原件修复索引副本；请显式重建检索索引。",
        }
        material_catalog.remember_request(subject_id, request_id, digest, result)
        return result
    finally:
        lease.release()


__all__ = ["preview", "repair"]
