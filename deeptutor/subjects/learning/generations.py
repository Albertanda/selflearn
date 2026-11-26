"""Versioned generation staging and atomic pointer publication (SL-01-02).

A generation is a directory containing a validated ``generation.json`` plus its
artifact bytes.  Publication is one atomic pointer replace:

    staged/<gid>  --(complete, hash-checked)-->  published/<gid>
    current.json  --(single atomic replace)-->  {"generation_id": gid, ...}

Readers trust only ``current.json``.  A crash before the pointer replace leaves
the old pointer (old complete generation); a crash after it leaves the new one.
Neither state exposes a half-written generation.  A small journal records the
last phase for diagnosis/recovery, but is never used as a second source of
truth.

No startup migration exists: ``current()`` only reads.  ``recover()`` is an
explicit operation (and publish calls its staging cleanup under the same lock);
it never deletes a complete published generation and never silently rewinds a
pointer.
"""

from __future__ import annotations

from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import tempfile
from typing import Any, Callable, Mapping

from deeptutor.subjects import json_store
from deeptutor.subjects.errors import StorageCorruptError, StorageIOError
from deeptutor.subjects.learning import contracts
from deeptutor.subjects.learning.repository import (
    RepositoryIdempotencyConflict,
    RepositoryRevisionConflict,
)
from deeptutor.subjects.workbench_errors import WorkbenchCode, WorkbenchError

SCHEMA_VERSION = 1
NEW_POINTER = "new"
GEN_DIR_NAME = "generations"
STAGED_NAME = "staged"
PUBLISHED_NAME = "published"
POINTER_NAME = "current.json"
JOURNAL_NAME = "journal.json"
MANIFEST_NAME = "generation.json"

GEN_ID_RE = re.compile(r"^gen_[A-Za-z0-9_-]{1,80}$")
POINTER_REV_RE = re.compile(r"^gptr_[0-9a-f]{28}$")
ARTIFACT_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")
REQUEST_ID_RE = re.compile(
    r"^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$"
)

#: Test-only fault hook.  Production is always ``None``.  A test sets this to a
#: callable to raise after one named boundary; the publisher's on-disk state
#: must still expose only a complete old or complete new generation.
_BOUNDARY_HOOK: Callable[[str], None] | None = None


def _boundary(name: str) -> None:
    hook = _BOUNDARY_HOOK
    if hook is not None:
        hook(name)


def _now() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def _invalid(detail: str) -> WorkbenchError:
    return WorkbenchError(WorkbenchCode.INVALID_INPUT, detail=detail)


def _canonical(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)


def _digest(value: Any) -> str:
    return hashlib.sha256(_canonical(value).encode("utf-8")).hexdigest()


def _corrupt(path: Path, detail: str) -> StorageCorruptError:
    return json_store.corrupt_error(path, detail)


def _atomic_write_bytes(path: Path, data: bytes) -> None:
    """Same-directory temp + fsync + atomic replace for artifact bytes."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary: Path | None = None
    try:
        with tempfile.NamedTemporaryFile("wb", dir=str(path.parent), delete=False) as handle:
            temporary = Path(handle.name)
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, path)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def _fsync_directory(path: Path) -> None:
    """Persist directory entries before a pointer can refer to them."""
    descriptor = os.open(path, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


def _validate_pointer(value: Mapping[str, Any], *, path: Path) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise _corrupt(path, "pointer is not an object")
    if set(value) != {"schema_version", "revision", "generation_id", "published_at", "requests"}:
        raise _corrupt(path, "pointer has unexpected fields")
    if value.get("schema_version") != SCHEMA_VERSION:
        raise _corrupt(path, "unsupported pointer schema")
    revision = value.get("revision")
    if not isinstance(revision, str) or POINTER_REV_RE.fullmatch(revision) is None:
        raise _corrupt(path, "pointer revision is invalid")
    generation_id = value.get("generation_id")
    if not isinstance(generation_id, str) or GEN_ID_RE.fullmatch(generation_id) is None:
        raise _corrupt(path, "pointer generation id is invalid")
    published_at = value.get("published_at")
    if not isinstance(published_at, str) or not published_at.endswith("Z"):
        raise _corrupt(path, "pointer timestamp is invalid")
    requests = value.get("requests")
    if not isinstance(requests, dict):
        raise _corrupt(path, "pointer requests are invalid")
    for request_id, receipt in requests.items():
        if not isinstance(request_id, str) or REQUEST_ID_RE.fullmatch(request_id) is None:
            raise _corrupt(path, "pointer request id is invalid")
        if not isinstance(receipt, dict) or set(receipt) != {"digest", "result"}:
            raise _corrupt(path, "pointer receipt is invalid")
        if not isinstance(receipt["digest"], str) or not isinstance(receipt["result"], dict):
            raise _corrupt(path, "pointer receipt fields are invalid")
    return value


class GenerationPublisher:
    """One subject's generation store.  No global registry and no fallback."""

    def __init__(self, root: Path, *, owner_scope: str, subject_id: str) -> None:
        raw_root = Path(root)
        if not isinstance(owner_scope, str) or not owner_scope.strip():
            raise _invalid("owner scope is required")
        if not isinstance(subject_id, str) or contracts.SUBJECT_ID_RE.fullmatch(subject_id) is None:
            raise _invalid("subject id is invalid")
        if raw_root.is_symlink():
            raise StorageIOError("科目根目录是符号链接，已拒绝访问。", path=raw_root.name)
        if not raw_root.exists() or not raw_root.is_dir():
            raise StorageIOError("科目数据根不存在。", path=raw_root.name)
        json_store.ensure_trusted_root(raw_root)
        self.root = raw_root
        self.owner_scope = owner_scope
        self.subject_id = subject_id
        self.generations_dir = raw_root / "learning" / GEN_DIR_NAME
        json_store.confined(self.root, self.generations_dir)
        self.staged_dir = self.generations_dir / STAGED_NAME
        self.published_dir = self.generations_dir / PUBLISHED_NAME
        self.pointer_path = self.generations_dir / POINTER_NAME
        self.journal_path = self.generations_dir / JOURNAL_NAME

    @classmethod
    def for_path_service(cls, path_service: Any, *, owner_scope: str, subject_id: str) -> "GenerationPublisher":
        """Bind to the existing PathService's subject tree without creating it."""
        workspace = Path(path_service.get_workspace_dir())
        return cls(workspace / "subjects" / subject_id, owner_scope=owner_scope, subject_id=subject_id)

    # -- path checks --------------------------------------------------------
    def _path(self, *parts: str) -> Path:
        path = self.generations_dir
        for part in parts:
            path = path / part
        return json_store.confined(self.root, path)

    def _safe_dir(self, path: Path, *, create: bool = False) -> Path:
        path = json_store.confined(self.root, path)
        if path.exists():
            if path.is_symlink() or not path.is_dir():
                raise StorageIOError("代发布目录不是受信目录。", path=path.name)
            return path
        if not create:
            return path
        json_store.make_directory(path)
        json_store.confined(self.root, path)
        if path.is_symlink():  # pragma: no cover - defensive
            raise StorageIOError("代发布目录是符号链接，已拒绝访问。", path=path.name)
        return path

    def _ensure_write_root(self) -> None:
        self._safe_dir(self.generations_dir, create=True)
        self._safe_dir(self.staged_dir, create=True)
        self._safe_dir(self.published_dir, create=True)

    def _artifact_path(self, generation_id: str, name: str) -> Path:
        if GEN_ID_RE.fullmatch(generation_id) is None:
            raise _invalid("generation id is invalid")
        if not isinstance(name, str) or ARTIFACT_RE.fullmatch(name) is None:
            raise _invalid("artifact name is not a safe single segment")
        return self._path(PUBLISHED_NAME, generation_id, name)

    # -- read-only APIs -----------------------------------------------------
    def _read_pointer(self) -> dict[str, Any] | None:
        if not self.generations_dir.exists():
            return None
        self._safe_dir(self.generations_dir)
        self._safe_dir(self.pointer_path.parent)
        pointer = json_store.read_object(self.pointer_path, default={})
        if not pointer:
            # read_object's default only applies when the file is absent; an
            # existing empty object is corruption, not "no generation".
            if self.pointer_path.exists():
                raise _corrupt(self.pointer_path, "pointer is empty")
            return None
        return _validate_pointer(pointer, path=self.pointer_path)

    def _read_generation_dir(self, generation_id: str, *, directory: Path) -> dict[str, Any]:
        if GEN_ID_RE.fullmatch(generation_id) is None:
            raise _invalid("generation id is invalid")
        base = self._safe_dir(directory / generation_id)
        manifest_path = base / MANIFEST_NAME
        manifest = json_store.read_object(manifest_path, default={})
        if not manifest:
            raise _corrupt(manifest_path, "generation manifest is missing")
        try:
            generation = contracts.validate_generation(manifest)
        except contracts.ContractViolation as exc:
            raise _corrupt(manifest_path, f"generation manifest failed contract ({exc.code})") from None
        if generation["generation_id"] != generation_id:
            raise _corrupt(manifest_path, "generation id does not match directory")
        for artifact in generation["artifact_refs"]:
            name = artifact["name"]
            if ARTIFACT_RE.fullmatch(name) is None:
                raise _corrupt(manifest_path, "artifact name is invalid")
            path = json_store.confined(self.root, base / name)
            if not path.exists() or path.is_symlink() or not path.is_file():
                raise _corrupt(manifest_path, f"artifact {name} is missing")
            body = path.read_bytes()
            if hashlib.sha256(body).hexdigest() != artifact["sha256"]:
                raise _corrupt(manifest_path, f"artifact {name} hash mismatch")
            if "size_bytes" in artifact and len(body) != artifact["size_bytes"]:
                raise _corrupt(manifest_path, f"artifact {name} size mismatch")
        return generation

    def current(self) -> dict[str, Any] | None:
        """The current complete generation, or ``None``.  Never creates/migrates."""
        pointer = self._read_pointer()
        if pointer is None:
            return None
        generation = self._read_generation_dir(pointer["generation_id"], directory=self.published_dir)
        return {
            "pointer_revision": pointer["revision"],
            "published_at": pointer["published_at"],
            "generation": generation,
        }

    def read_generation(self, generation_id: str) -> dict[str, Any] | None:
        """Read one complete published generation by id (history included)."""
        if GEN_ID_RE.fullmatch(generation_id) is None:
            raise _invalid("generation id is invalid")
        if not self.generations_dir.exists():
            return None
        base = self._safe_dir(self.published_dir / generation_id)
        if not base.exists():
            return None
        return self._read_generation_dir(generation_id, directory=self.published_dir)

    # -- stage --------------------------------------------------------------
    def stage(
        self,
        generation: Mapping[str, Any],
        artifacts: Mapping[str, bytes],
    ) -> dict[str, Any]:
        """Write and validate a complete generation under ``staged/``.

        The generation is not visible to readers until :meth:`publish` replaces
        the pointer. A complete generation ID is immutable; identical input replays.
        """
        try:
            validated = contracts.validate_generation(generation)
        except contracts.ContractViolation as exc:
            raise _invalid(f"generation failed {exc.code} at {exc.path}") from None
        generation_id = validated["generation_id"]
        if GEN_ID_RE.fullmatch(generation_id) is None:
            raise _invalid("generation id is invalid")
        if not isinstance(artifacts, Mapping):
            raise _invalid("artifacts must be a mapping")
        refs = {row["name"]: row for row in validated["artifact_refs"]}
        if len(refs) != len(validated["artifact_refs"]):
            raise _invalid("artifact names must be unique")
        if set(artifacts) != set(refs):
            raise _invalid("artifact bytes do not match the manifest")
        # Validate everything before creating or changing any on-disk state.
        for name, row in refs.items():
            body = artifacts[name]
            if ARTIFACT_RE.fullmatch(name) is None or name == MANIFEST_NAME:
                raise _invalid("artifact name is not a safe, unreserved single segment")
            if not isinstance(body, bytes):
                raise _invalid("artifact content must be bytes")
            if hashlib.sha256(body).hexdigest() != row["sha256"]:
                raise _invalid("artifact hash does not match the manifest")
            if "size_bytes" in row and len(body) != row["size_bytes"]:
                raise _invalid("artifact size does not match the manifest")
        staged_digest = _digest(validated)
        self._ensure_write_root()
        with json_store.json_transaction(self.generations_dir):
            staging = self._path(STAGED_NAME, generation_id)
            published = self._path(PUBLISHED_NAME, generation_id)
            complete_exists = False
            if published.exists():
                existing = self._read_generation_dir(generation_id, directory=self.published_dir)
                if _canonical(existing) != _canonical(validated):
                    raise _invalid("generation id already belongs to different content")
                complete_exists = True
            if staging.exists():
                if staging.is_symlink() or not staging.is_dir():
                    raise StorageIOError("暂存代路径不是目录。", path=staging.name)
                try:
                    existing = self._read_generation_dir(generation_id, directory=self.staged_dir)
                except StorageCorruptError:
                    # An interrupted stage can be retried; do not remove on IO errors.
                    shutil.rmtree(staging)
                else:
                    if _canonical(existing) != _canonical(validated):
                        raise _invalid("generation id already belongs to different content")
                    complete_exists = True
            if complete_exists:
                return {"generation_id": generation_id, "digest": staged_digest}
            json_store.make_directory(staging)
            json_store.confined(self.root, staging)
            self._write_journal({"phase": "staging", "generation_id": generation_id, "updated_at": _now()})
            _boundary("stage:journal")
            for name in refs:
                target = self._path(STAGED_NAME, generation_id, name)
                _atomic_write_bytes(target, artifacts[name])
                _boundary(f"stage:artifact:{name}")
            _boundary("stage:before-manifest")
            manifest_path = self._path(STAGED_NAME, generation_id, MANIFEST_NAME)
            json_store.atomic_write_object(manifest_path, validated)
            _fsync_directory(staging)
            _fsync_directory(self.staged_dir)
            _boundary("stage:after-manifest")
            self._write_journal(
                {"phase": "staged", "generation_id": generation_id, "digest": staged_digest, "updated_at": _now()}
            )
            return {"generation_id": generation_id, "digest": staged_digest}

    # -- publish ------------------------------------------------------------
    def publish(
        self,
        generation_id: str,
        *,
        expected_revision: str,
        request_id: str,
    ) -> dict[str, Any]:
        if GEN_ID_RE.fullmatch(generation_id) is None:
            raise _invalid("generation id is invalid")
        if not isinstance(request_id, str) or REQUEST_ID_RE.fullmatch(request_id) is None:
            raise _invalid("request id must be a lowercase UUID4")
        if not isinstance(expected_revision, str) or not expected_revision:
            raise _invalid("expected revision is required")
        self._ensure_write_root()
        with json_store.json_transaction(self.generations_dir):
            pointer = self._read_pointer()
            staged = self._path(STAGED_NAME, generation_id)
            published = self._path(PUBLISHED_NAME, generation_id)
            if not staged.exists() and not published.exists():
                raise _invalid("generation is not staged")
            generation = self._read_generation_dir(
                generation_id,
                directory=self.staged_dir if staged.exists() else self.published_dir,
            )
            digest = _digest({"generation": generation, "expected_revision": expected_revision})
            if pointer is not None:
                receipt = pointer["requests"].get(request_id)
                if receipt is not None:
                    if receipt["digest"] != digest:
                        raise RepositoryIdempotencyConflict()
                    result = dict(receipt["result"])
                    result["duplicate"] = True
                    return result
                if expected_revision != pointer["revision"]:
                    raise RepositoryRevisionConflict(pointer["revision"])
            elif expected_revision != NEW_POINTER:
                raise RepositoryRevisionConflict("")

            if published.exists():
                existing = self._read_generation_dir(generation_id, directory=self.published_dir)
                if _canonical(existing) != _canonical(generation):
                    raise WorkbenchError(WorkbenchCode.STORAGE_ERROR, detail="published generation differs from staged manifest")
            else:
                _boundary("publish:before-move")
                os.replace(staged, published)
                _fsync_directory(self.staged_dir)
                _fsync_directory(self.published_dir)
                _boundary("publish:after-move")
                published = self._safe_dir(published)
            # Also flush on orphan retries after an interrupted or failed sync.
            _fsync_directory(self.staged_dir)
            _fsync_directory(self.published_dir)
            _fsync_directory(self.generations_dir)
            published_at = _now()
            pointer_revision = "gptr_" + hashlib.sha256(
                f"{generation_id}:{request_id}:{os.urandom(16).hex()}".encode("utf-8")
            ).hexdigest()[:28]
            result = {
                "generation_id": generation_id,
                "pointer_revision": pointer_revision,
                "published_at": published_at,
                "duplicate": False,
            }
            requests = dict(pointer["requests"]) if pointer is not None else {}
            requests[request_id] = {"digest": digest, "result": dict(result)}
            new_pointer = {
                "schema_version": SCHEMA_VERSION,
                "revision": pointer_revision,
                "generation_id": generation_id,
                "published_at": published_at,
                "requests": requests,
            }
            _boundary("publish:before-pointer")
            json_store.atomic_write_object(self.pointer_path, new_pointer)
            _fsync_directory(self.generations_dir)
            _boundary("publish:after-pointer")
            self._write_journal(
                {
                    "phase": "published",
                    "generation_id": generation_id,
                    "pointer_revision": pointer_revision,
                    "updated_at": _now(),
                }
            )
            _boundary("publish:after-journal")
            return result

    # -- recovery -----------------------------------------------------------
    def _write_journal(self, payload: dict[str, Any]) -> None:
        path = self._path(JOURNAL_NAME)
        json_store.atomic_write_object(path, payload)

    def recover(self) -> dict[str, Any]:
        """Clean incomplete staging dirs; never move the pointer or delete history.

        This is explicit, not startup behavior.  Published generations that the
        pointer does not reference are reported as ``orphan_published`` and left
        untouched for an operator/next publish to resolve.
        """
        if not self.generations_dir.exists():
            return {
                "ok": True,
                "removed_staging": [],
                "orphan_published": [],
                "pointer_generation": None,
                "journal_phase": None,
            }
        self._safe_dir(self.generations_dir)
        with json_store.json_transaction(self.generations_dir):
            pointer = self._read_pointer()
            current_id = pointer["generation_id"] if pointer else None
            if current_id is not None:
                self._read_generation_dir(current_id, directory=self.published_dir)
            removed: list[str] = []
            if self.staged_dir.exists():
                self._safe_dir(self.staged_dir)
                for entry in sorted(self.staged_dir.iterdir(), key=lambda p: p.name):
                    if entry.is_symlink() or not entry.is_dir():
                        continue
                    if GEN_ID_RE.fullmatch(entry.name) is None:
                        continue
                    try:
                        self._read_generation_dir(entry.name, directory=self.staged_dir)
                    except StorageCorruptError:
                        shutil.rmtree(entry)
                        removed.append(entry.name)
            published: list[str] = []
            if self.published_dir.exists():
                self._safe_dir(self.published_dir)
                for entry in sorted(self.published_dir.iterdir(), key=lambda p: p.name):
                    if entry.is_dir() and not entry.is_symlink() and GEN_ID_RE.fullmatch(entry.name):
                        published.append(entry.name)
            journal_phase = None
            if self.journal_path.exists():
                journal = json_store.read_object(self.journal_path, default={})
                if not isinstance(journal, dict):
                    raise _corrupt(self.journal_path, "journal is not an object")
                journal_phase = journal.get("phase")
                self._write_journal(
                    {
                        "phase": "recovered",
                        "generation_id": current_id,
                        "last_phase": journal_phase,
                        "updated_at": _now(),
                    }
                )
            return {
                "ok": True,
                "removed_staging": removed,
                "orphan_published": [gid for gid in published if gid != current_id],
                "pointer_generation": current_id,
                "journal_phase": journal_phase,
            }


__all__ = [
    "GenerationPublisher",
    "MANIFEST_NAME",
    "NEW_POINTER",
    "POINTER_NAME",
    "SCHEMA_VERSION",
]
