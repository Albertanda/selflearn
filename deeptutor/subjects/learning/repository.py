"""Scoped, versioned JSON repository for the SL-01 learning foundation.

This is intentionally a *foundation*, not a second global database.  Each
instance is bound to one trusted, server-resolved subject directory (normally
the subject root returned by the existing path service).  User scope is the
directory boundary itself; the caller cannot pass an owner or a path in a
request body.

Properties:

* reads never ``mkdir`` or migrate; a GET on a new subject is just empty;
* writes use the existing reentrant ``json_store`` process+``flock``
  transaction and the existing fsync/atomic-replace JSON writer;
* one collection file is one atomic unit, so a document and its idempotency
  receipt cannot be observed apart;
* every mutation carries a UUID4 ``request_id`` and an ``expected_revision``
  (``"new"`` for create); one concurrent writer wins;
* same request id + same payload replays the stored result, same id + different
  payload conflicts, and a stale expected revision returns the current safe
  revision to the caller without exposing paths;
* collection names and document schemas are closed; a damaged file is an error,
  never an empty collection that a later write could overwrite.
"""

from __future__ import annotations

import copy
import hashlib
import json
from pathlib import Path
import re
from typing import Any, Mapping
import uuid

from deeptutor.subjects import json_store
from deeptutor.subjects.errors import StorageCorruptError, StorageIOError
from deeptutor.subjects.learning import contracts
from deeptutor.subjects.workbench_errors import WorkbenchCode, WorkbenchError

SCHEMA_VERSION = 1
NEW_REVISION = "new"
LEARNING_DIR_NAME = "learning"

COLLECTION_SCHEMAS: dict[str, str] = {
    "course_nodes": "course_node",
    "material_meta": "material_learning_meta",
    "concepts": "concept",
    "questions": "question",
    "relations": "relation",
    "pipeline_runs": "pipeline_run",
}
_ID_FIELDS = {
    "course_nodes": "id",
    "material_meta": "material_id",
    "concepts": "id",
    "questions": "id",
    "relations": "id",
    "pipeline_runs": "run_id",
}
_REQUEST_ID_RE = re.compile(
    r"^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$"
)


class RepositoryRevisionConflict(WorkbenchError):
    """409 with the current opaque revision available for a safe API mapping."""

    def __init__(self, current_revision: str) -> None:
        self.current_revision = current_revision
        super().__init__(WorkbenchCode.REVISION_CONFLICT)


class RepositoryIdempotencyConflict(WorkbenchError):
    def __init__(self) -> None:
        super().__init__(WorkbenchCode.IDEMPOTENCY_CONFLICT)


def _invalid(detail: str) -> WorkbenchError:
    return WorkbenchError(WorkbenchCode.INVALID_INPUT, detail=detail)


def _corrupt(path: Path, detail: str) -> StorageCorruptError:
    return json_store.corrupt_error(path, detail)


def _canonical(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)


def _digest(value: Any) -> str:
    return hashlib.sha256(_canonical(value).encode("utf-8")).hexdigest()


def _new_revision(payload: Any, previous: str) -> str:
    seed = json.dumps(
        {"payload": payload, "previous": previous, "nonce": uuid.uuid4().hex},
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        default=str,
    )
    return "lrev_" + hashlib.sha256(seed.encode("utf-8")).hexdigest()[:28]


def _empty_collection() -> dict[str, Any]:
    return {"schema_version": SCHEMA_VERSION, "documents": {}, "requests": {}}


class LearningRepository:
    """One user's one subject's versioned learning collections.

    ``root`` must be the subject directory resolved by the existing path/auth
    layer.  It is never derived from a request field and this class never
    searches a parent, a same-named global directory, or another user's tree.
    """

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
        self.learning_dir = raw_root / LEARNING_DIR_NAME
        # Validation only; this does not create anything.
        json_store.confined(self.root, self.learning_dir)

    @classmethod
    def for_path_service(cls, path_service: Any, *, owner_scope: str, subject_id: str) -> "LearningRepository":
        """Bind to the existing PathService's subject tree without creating it.

        The subject must already exist; a read/write constructor never creates
        a subject.  The path layout is the one used by ``subjects.store``.
        """
        workspace = Path(path_service.get_workspace_dir())
        return cls(workspace / "subjects" / subject_id, owner_scope=owner_scope, subject_id=subject_id)

    # -- paths -------------------------------------------------------------
    def _collection_path(self, collection: str) -> Path:
        if collection not in COLLECTION_SCHEMAS:
            raise _invalid("unknown learning collection")
        path = self.learning_dir / f"{collection}.json"
        return json_store.confined(self.root, path)

    def _ensure_learning_dir(self) -> Path:
        path = json_store.confined(self.root, self.learning_dir)
        if path.exists():
            if not path.is_dir() or path.is_symlink():
                raise StorageIOError("学习数据目录不是受信目录。", path=path.name)
            return path
        json_store.make_directory(path)
        json_store.confined(self.root, path)
        if path.is_symlink():  # pragma: no cover - defensive
            raise StorageIOError("学习数据目录是符号链接，已拒绝访问。", path=path.name)
        return path

    def _validate_collection(self, data: Mapping[str, Any], *, path: Path) -> dict[str, Any]:
        if not isinstance(data, dict):
            raise _corrupt(path, "collection is not an object")
        if set(data) != {"schema_version", "documents", "requests"}:
            raise _corrupt(path, "collection has unexpected fields")
        if data.get("schema_version") != SCHEMA_VERSION:
            raise _corrupt(path, "unsupported collection schema")
        if not isinstance(data.get("documents"), dict) or not isinstance(data.get("requests"), dict):
            raise _corrupt(path, "collection maps are invalid")
        return data

    def _validate_stored_record(self, collection: str, record: Any, *, path: Path) -> dict[str, Any]:
        if not isinstance(record, dict) or set(record) != {"revision", "payload"}:
            raise _corrupt(path, "stored record shape is invalid")
        revision = record.get("revision")
        payload = record.get("payload")
        if not isinstance(revision, str) or not revision or not isinstance(payload, dict):
            raise _corrupt(path, "stored record fields are invalid")
        if payload.get("revision") != revision:
            raise _corrupt(path, "stored revision does not match payload")
        try:
            normalized = contracts.SCHEMA_REGISTRY[COLLECTION_SCHEMAS[collection]](payload)
        except contracts.ContractViolation as exc:
            raise _corrupt(path, f"stored payload failed contract ({exc.code})") from None
        if normalized != payload:
            raise _corrupt(path, "stored payload is not normalized")
        return record

    def _load(self, collection: str) -> dict[str, Any]:
        path = self._collection_path(collection)
        data = json_store.read_object(path, default=_empty_collection())
        return self._validate_contents(collection, data, path=path)

    def _validate_contents(self, collection: str, data: Mapping[str, Any], *, path: Path) -> dict[str, Any]:
        data = self._validate_collection(data, path=path)
        id_field = _ID_FIELDS[collection]
        for key, record in list(data["documents"].items()):
            if not isinstance(key, str):
                raise _corrupt(path, "document key is invalid")
            self._validate_stored_record(collection, record, path=path)
            if record["payload"].get(id_field) != key:
                raise _corrupt(path, "document key does not match payload id")
        for key, record in data["requests"].items():
            if not isinstance(key, str) or not isinstance(record, dict):
                raise _corrupt(path, "request receipt is invalid")
            if set(record) != {"digest", "result"}:
                raise _corrupt(path, "request receipt has unexpected fields")
            if not isinstance(record["digest"], str) or not isinstance(record["result"], dict):
                raise _corrupt(path, "request receipt fields are invalid")
        return data

    # -- reads (never create/migrate) --------------------------------------
    def get(self, collection: str, entity_id: str) -> dict[str, Any] | None:
        """Return a defensive copy of one normalized document or ``None``."""
        if not isinstance(entity_id, str) or not entity_id:
            raise _invalid("entity id is required")
        data = self._load(collection)
        record = data["documents"].get(entity_id)
        return copy.deepcopy(record["payload"]) if record is not None else None

    def list(self, collection: str) -> list[dict[str, Any]]:
        data = self._load(collection)
        return [copy.deepcopy(data["documents"][key]["payload"]) for key in sorted(data["documents"])]

    def count(self, collection: str) -> int:
        return len(self._load(collection)["documents"])

    # -- writes -------------------------------------------------------------
    def put(
        self,
        collection: str,
        entity_id: str,
        payload: Mapping[str, Any],
        *,
        expected_revision: str,
        request_id: str,
    ) -> dict[str, Any]:
        """Create or replace one document under the subject lock.

        Result keys: ``entity_id``, ``revision``, ``payload``, ``duplicate``.
        A replay is checked before the expected revision: retrying the same
        request after a lost response must not fail merely because time passed.
        """
        if collection not in COLLECTION_SCHEMAS:
            raise _invalid("unknown learning collection")
        if not isinstance(entity_id, str) or not entity_id:
            raise _invalid("entity id is required")
        if not isinstance(request_id, str) or _REQUEST_ID_RE.fullmatch(request_id) is None:
            raise _invalid("request id must be a lowercase UUID4")
        if not isinstance(expected_revision, str) or not expected_revision:
            raise _invalid("expected revision is required")
        if not isinstance(payload, Mapping) or not isinstance(payload, dict):
            raise _invalid("payload must be an object")
        if expected_revision != NEW_REVISION and contracts.CONTROL_RE.search(expected_revision):
            raise _invalid("expected revision contains control characters")

        digest = _digest(
            {
                "collection": collection,
                "entity_id": entity_id,
                "expected_revision": expected_revision,
                "payload": payload,
            }
        )
        self._ensure_learning_dir()
        path = self._collection_path(collection)
        with json_store.json_transaction(self.learning_dir) as transaction:
            path = transaction.path(path.name)
            data = transaction.read_object(path, default=_empty_collection())
            data = self._validate_contents(collection, data, path=path)
            receipt = data["requests"].get(request_id)
            if receipt is not None:
                if receipt["digest"] != digest:
                    raise RepositoryIdempotencyConflict()
                result = copy.deepcopy(receipt["result"])
                result["duplicate"] = True
                return result

            existing = data["documents"].get(entity_id)
            current = existing["revision"] if existing is not None else None
            if expected_revision == NEW_REVISION:
                if existing is not None:
                    raise RepositoryRevisionConflict(current or "")
            else:
                if existing is None or expected_revision != current:
                    raise RepositoryRevisionConflict(current or "")

            candidate = copy.deepcopy(dict(payload))
            # The repository owns the next revision.  Requiring a placeholder on
            # create keeps the stored object valid before and after the write.
            candidate["revision"] = expected_revision if expected_revision != NEW_REVISION else "pending"
            validator = contracts.SCHEMA_REGISTRY[COLLECTION_SCHEMAS[collection]]
            try:
                normalized = validator(candidate)
            except contracts.ContractViolation as exc:
                raise _invalid(f"payload failed {exc.code} at {exc.path}") from None
            actual_id = normalized.get(_ID_FIELDS[collection])
            if actual_id != entity_id:
                raise _invalid("entity id does not match payload id")
            revision = _new_revision(normalized, current or "")
            normalized["revision"] = revision
            try:
                normalized = validator(normalized)
            except contracts.ContractViolation as exc:  # pragma: no cover - defensive
                raise _invalid(f"generated revision failed {exc.code}") from None

            record = {"revision": revision, "payload": normalized}
            data["documents"][entity_id] = record
            result = {
                "entity_id": entity_id,
                "revision": revision,
                "payload": copy.deepcopy(normalized),
                "duplicate": False,
            }
            data["requests"][request_id] = {"digest": digest, "result": copy.deepcopy(result)}
            transaction.write_object(path, data)
            return result

    # -- diagnostics --------------------------------------------------------
    def describe(self) -> dict[str, Any]:
        """Safe, read-only description (never a host path or owner token)."""
        return {
            "subject_id": self.subject_id,
            "collections": sorted(COLLECTION_SCHEMAS),
            "scope": "subject",
        }


__all__ = [
    "COLLECTION_SCHEMAS",
    "LearningRepository",
    "NEW_REVISION",
    "RepositoryIdempotencyConflict",
    "RepositoryRevisionConflict",
]
