"""Explicit, recoverable migration of historical subject data.

The tool is deliberately separate from GET handlers and application startup.
It accepts an explicit synthetic/historical snapshot and an explicit subject
directory, projects the legacy data through :mod:`legacy_projection`, and
publishes one canonical ``learning/sl05_knowledge.json`` document.

Safety properties:
* no parser/embedding/LLM/rerank call is imported or made here;
* the legacy snapshot is read-only; legacy ids, links and unmapped records are
  retained in the projection/state metadata instead of being guessed;
* a backup and durable journal are written before the atomic state
  activation; rollback only restores the exact state this run activated and
  refuses when a later write changed it;
* dry-run/status/recover never migrate implicitly.

The production consumer is ``concepts.read_state``/``review`` and the existing
material/course storage.  No generic private collection is sufficient evidence
of migration by itself.
"""

from __future__ import annotations

from functools import wraps
import hashlib
import json
import os
from pathlib import Path
import shutil
import tempfile
import time
from typing import Any, Mapping
import uuid

from deeptutor.subjects import json_store
from deeptutor.subjects.learning import legacy_projection

MIGRATION_VERSION = 1
STATE_SUFFIX = "learning/sl05_knowledge.json"
MIGRATION_DIR = "migration"
JOURNAL_NAME = "sl08_journal.json"
PLANNED_NAME = "sl08_planned.json"
BACKUP_ROOT = "backups"


class MigrationError(RuntimeError):
    def __init__(self, code: str, detail: str = ""):
        self.code = code
        super().__init__(detail or code)


def _canonical(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)


def _digest(value: Any) -> str:
    return hashlib.sha256(_canonical(value).encode("utf-8")).hexdigest()


def _serialized_state_bytes(state: Mapping[str, Any]) -> bytes:
    # Keep exactly the bytes produced by the product's atomic object writer.
    return (json.dumps(dict(state), ensure_ascii=False, indent=2, allow_nan=False) + "\n").encode("utf-8")


def _file_hash(path: Path) -> str | None:
    if not path.exists():
        return None
    if path.is_symlink() or not path.is_file():
        raise MigrationError("TARGET_UNSAFE", "target state is not a regular file")
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _read_json(path: Path, code: str) -> dict[str, Any]:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        raise MigrationError(code, "file does not exist") from None
    except (OSError, UnicodeError, json.JSONDecodeError):
        raise MigrationError(code, "invalid JSON") from None
    if not isinstance(value, dict):
        raise MigrationError(code, "top-level JSON must be an object")
    return value


def _atomic_json(path: Path, value: Mapping[str, Any]) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    json_store.atomic_write_object(path, dict(value))


def _durable_bytes(path: Path, body: bytes) -> None:
    """Preserve exact backup bytes; publish only after the file is synced."""
    descriptor, temporary = tempfile.mkstemp(prefix=".migration-", dir=path.parent)
    try:
        with os.fdopen(descriptor, "wb") as handle:
            handle.write(body)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, path)
        directory = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(directory)
        finally:
            os.close(directory)
    finally:
        Path(temporary).unlink(missing_ok=True)


def _ensure_target(target: Path, *, must_exist: bool = True) -> Path:
    target = Path(target)
    if target.is_symlink():
        raise MigrationError("TARGET_UNSAFE", "target may not be a symlink")
    if must_exist and not target.is_dir():
        raise MigrationError("TARGET_MISSING", "target subject directory does not exist")
    if not must_exist:
        if target.exists() and not target.is_dir():
            raise MigrationError("TARGET_UNSAFE", "target is not a directory")
    for component in (target / STATE_SUFFIX, target / MIGRATION_DIR / JOURNAL_NAME,
                      target / MIGRATION_DIR / PLANNED_NAME, target / MIGRATION_DIR / BACKUP_ROOT):
        try:
            json_store.confined(target, component)
        except Exception:
            raise MigrationError("TARGET_UNSAFE", "target contains a symlink or unsafe path") from None
    return target.absolute()


def _source_snapshot(source: Path) -> tuple[dict[str, Any], str]:
    source = Path(source)
    if source.is_symlink() or not source.is_file():
        raise MigrationError("SOURCE_UNSAFE", "source snapshot must be a regular file")
    raw = source.read_bytes()
    try:
        snapshot = json.loads(raw.decode("utf-8"))
    except (UnicodeError, json.JSONDecodeError):
        raise MigrationError("SOURCE_INVALID", "snapshot is not valid UTF-8 JSON") from None
    if not isinstance(snapshot, dict):
        raise MigrationError("SOURCE_INVALID", "snapshot must be an object")
    return snapshot, hashlib.sha256(raw).hexdigest()


def _state_path(target: Path) -> Path:
    path = target / STATE_SUFFIX
    json_store.confined(target, path)
    return path


def _journal_state_path(target: Path, journal: Mapping[str, Any]) -> Path:
    raw = journal.get("state_path")
    if not isinstance(raw, str) or not raw:
        raise MigrationError("JOURNAL_CORRUPT", "journal state path is missing")
    try:
        path = json_store.confined(target, Path(raw))
        if path != _state_path(target):
            raise MigrationError("JOURNAL_UNSAFE", "journal state path is not canonical")
        return path
    except Exception:
        raise MigrationError("JOURNAL_UNSAFE", "journal state path escapes the target") from None


def _legacy_state(projection: Mapping[str, Any], *, source_hash: str, subject_id: str, owner: str) -> dict[str, Any]:
    legacy: dict[str, Any] = {}
    concepts: dict[str, Any] = {}
    concept_map: dict[str, str | None] = {}
    for row in projection.get("concepts") or []:
        if not isinstance(row, Mapping):
            continue
        legacy_id = str(row.get("legacy_id") or "")
        concept = row.get("concept") if isinstance(row.get("concept"), Mapping) else None
        if not legacy_id or concept is None:
            continue
        concept_id = str(concept.get("id") or "")
        concept_map[legacy_id] = None
        concepts[concept_id] = {
            "payload": dict(concept), "status": "active", "merged_into": None,
            "split_into": [], "legacy_ids": [],
            "created_at": "1970-01-01T00:00:00Z", "updated_at": "1970-01-01T00:00:00Z",
        }
        # A projection is a candidate, never a confirmed fact. The legacy id
        # stays visible and a reviewer must confirm or reject it later.
        candidates = list((legacy.get(legacy_id) or {}).get("candidate_ids") or []) + [concept_id]
        legacy[legacy_id] = {
            "status": "legacy_unmapped",
            "concept_id": None,
            "candidate_ids": candidates,
            "name": str(row.get("legacy_name") or concept.get("display_name") or ""),
            "reason": "migration_projection_candidate_requires_review",
        }
    questions: dict[str, Any] = {}
    question_map: dict[str, str] = {}
    # Deterministic state content is required for idempotent replay and hash
    # comparison; the migration journal, not entity metadata, carries run time.
    now = "1970-01-01T00:00:00Z"
    for row in projection.get("questions") or []:
        if not isinstance(row, Mapping):
            continue
        legacy_id = str(row.get("legacy_id") or "")
        question = row.get("question") if isinstance(row.get("question"), Mapping) else None
        if not legacy_id or question is None:
            continue
        question_id = str(question.get("id") or "")
        if not question_id:
            continue
        question_map[legacy_id] = question_id
        questions[question_id] = {
            "payload": dict(question),
            "source_units": [],
            "legacy_ids": [legacy_id],
            "created_at": now,
            "updated_at": now,
        }
    links = [dict(row) for row in projection.get("question_links") or [] if isinstance(row, Mapping)]
    unmapped = [dict(row) for row in projection.get("legacy_unmapped") or [] if isinstance(row, Mapping)]
    state: dict[str, Any] = {
        "schema_version": 1,
        "revision": "",
        "concepts": concepts,
        "legacy": legacy,
        "operations": {},
        "requests": {},
        "questions": questions,
        "relations": {},
        "signals": {},
        "review_batches": {},
        "source_publication": {
            "migration": {
                "schema_version": MIGRATION_VERSION,
                "source_sha256": source_hash,
                "subject_id": subject_id,
                "owner_scope": owner,
                "projection_revision": projection.get("projection_revision"),
                "legacy_snapshot_sha256": projection.get("legacy_snapshot_sha256"),
                "backup_and_journal_required": True,
            },
            "concept_map": concept_map,
            "question_map": question_map,
            "legacy_question_links": links,
            "legacy_unmapped": unmapped,
            "index_revision": (projection.get("legacy_versions") or {}).get("study_index_revision"),
        },
    }
    state["revision"] = "sl05rev_" + _digest({k: v for k, v in state.items() if k != "revision"})[:28]
    return state


def inspect(source: Path, target: Path, *, subject_id: str, owner: str) -> dict[str, Any]:
    target = _ensure_target(target)
    snapshot, source_hash = _source_snapshot(source)
    if not isinstance(subject_id, str) or not subject_id or any(ch.isspace() for ch in subject_id):
        raise MigrationError("INVALID_SUBJECT", "subject id is required")
    if not isinstance(owner, str) or not owner.strip():
        raise MigrationError("INVALID_OWNER", "owner scope is required")
    if target.name != subject_id:
        raise MigrationError("SUBJECT_MISMATCH", "target directory does not match subject")
    snapshot_owner = snapshot.get("owner_scope")
    if snapshot_owner is not None and snapshot_owner != owner:
        raise MigrationError("OWNER_MISMATCH", "snapshot owner does not match requested owner")
    snapshot_subject = snapshot.get("subject_id")
    if snapshot_subject not in (None, subject_id):
        raise MigrationError("SUBJECT_MISMATCH", "snapshot subject does not match target subject")
    versions = snapshot.get("legacy_versions")
    if isinstance(versions, Mapping):
        version = versions.get("schema_version")
        if version is not None and (isinstance(version, bool) or not isinstance(version, int) or version < 0 or version > MIGRATION_VERSION):
            raise MigrationError("UNSUPPORTED_SCHEMA", "legacy schema version is not supported")
    projection = legacy_projection.project_snapshot(snapshot)
    if projection.get("subject_id") not in (None, subject_id):
        raise MigrationError("SUBJECT_MISMATCH", "projection subject does not match target subject")
    state = _legacy_state(projection, source_hash=source_hash, subject_id=subject_id, owner=owner)
    state_path = _state_path(target)
    before = _file_hash(state_path) if state_path.exists() else None
    expected_state_hash = hashlib.sha256(_serialized_state_bytes(state)).hexdigest()
    return {
        "migration_version": MIGRATION_VERSION,
        "source": str(Path(source).resolve()),
        "source_sha256": source_hash,
        "target": str(target.resolve()),
        "subject_id": subject_id,
        "owner_scope": owner,
        "state_path": str(state_path),
        "before": {"exists": before is not None, "sha256": before},
        "after_sha256": expected_state_hash,
        "counts": {
            "legacy_concepts": len(projection.get("concepts") or []),
            "legacy_questions": len(projection.get("questions") or []),
            "legacy_links": len(projection.get("question_links") or []),
            "legacy_unmapped": len(projection.get("legacy_unmapped") or []),
            "canonical_questions": len(state["questions"]),
        },
        "projection_revision": projection.get("projection_revision"),
        "state": state,
        "projection": projection,
    }


def _journal_path(target: Path) -> Path:
    return target / MIGRATION_DIR / JOURNAL_NAME


def _backup_root(target: Path) -> Path:
    return target / MIGRATION_DIR / BACKUP_ROOT


def _read_journal(target: Path) -> dict[str, Any] | None:
    path = _journal_path(target)
    if not path.exists():
        return None
    journal = _read_json(path, "JOURNAL_CORRUPT")
    before = journal.get("before")
    if (journal.get("schema_version") != MIGRATION_VERSION
            or journal.get("phase") not in {"prepared", "backed_up", "activated", "rolling_back", "rolled_back"}
            or not isinstance(journal.get("migration_id"), str)
            or not isinstance(journal.get("after_sha256"), str)
            or not isinstance(before, dict) or not isinstance(before.get("exists"), bool)
            or (before["exists"] != isinstance(before.get("sha256"), str))):
        raise MigrationError("JOURNAL_CORRUPT", "journal schema is invalid")
    return journal


def _plan_digest(plan: Mapping[str, Any]) -> str:
    return _digest({
        "source_sha256": plan["source_sha256"],
        "subject_id": plan["subject_id"],
        "owner_scope": plan["owner_scope"],
        "state": plan["state"],
    })


def dry_run(source: Path, target: Path, *, subject_id: str, owner: str) -> dict[str, Any]:
    plan = inspect(source, target, subject_id=subject_id, owner=owner)
    plan.pop("state", None)
    plan.pop("projection", None)
    plan["mode"] = "dry-run"
    plan["would_write"] = False
    return plan


def backup(source: Path, target: Path, *, subject_id: str, owner: str) -> dict[str, Any]:
    """Create a manual backup only; never activates state."""
    target = _ensure_target(target)
    plan = inspect(source, target, subject_id=subject_id, owner=owner)
    state_path = Path(plan["state_path"])
    migration_id = "manual_" + uuid.uuid4().hex
    root = _backup_root(target) / migration_id
    json_store.confined(target, root)
    root.mkdir(parents=True, exist_ok=False)
    manifest: dict[str, Any] = {
        "schema_version": MIGRATION_VERSION,
        "migration_id": migration_id,
        "source_sha256": plan["source_sha256"],
        "subject_id": subject_id,
        "owner_scope": owner,
        "state": str(state_path),
        "before_exists": plan["before"]["exists"],
        "before_sha256": plan["before"]["sha256"],
        "after_sha256": plan["after_sha256"],
        "created_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
    }
    if state_path.exists():
        backup_file = root / "state.before.json"
        _durable_bytes(backup_file, state_path.read_bytes())
        manifest["backup_sha256"] = hashlib.sha256(backup_file.read_bytes()).hexdigest()
    else:
        _durable_bytes(root / "ABSENT", b"state did not exist before migration\n")
    _atomic_json(root / "manifest.json", manifest)
    return {**manifest, "mode": "backup", "would_write": False}


def _write_journal(target: Path, journal: Mapping[str, Any]) -> None:
    _atomic_json(_journal_path(target), journal)


def execute(
    source: Path,
    target: Path,
    *,
    subject_id: str,
    owner: str,
    confirm: bool = False,
    min_free_bytes: int = 1_048_576,
    _fault: str | None = None,
) -> dict[str, Any]:
    if not confirm:
        raise MigrationError("CONFIRM_REQUIRED", "execute requires an explicit confirm")
    target = _ensure_target(target)
    plan = inspect(source, target, subject_id=subject_id, owner=owner)
    state_path = Path(plan["state_path"])
    journal_path = _journal_path(target)
    existing_journal = _read_journal(target)
    if existing_journal is not None and existing_journal.get("phase") == "activated":
        if (existing_journal.get("subject_id") == subject_id and existing_journal.get("owner_scope") == owner
                and existing_journal.get("source_sha256") == plan["source_sha256"] and _file_hash(state_path) == plan["after_sha256"]):
            return {**existing_journal, "mode": "execute", "duplicate": True, "would_write": False}

    if existing_journal is not None and existing_journal.get("phase") != "rolled_back":
        raise MigrationError("MIGRATION_IN_PROGRESS", "existing migration must be recovered or rolled back")
    if existing_journal is not None and (existing_journal.get("subject_id") != subject_id or existing_journal.get("owner_scope") != owner):
        raise MigrationError("JOURNAL_SCOPE_MISMATCH", "journal belongs to another subject or owner")
    if (existing_journal is not None and existing_journal.get("phase") == "rolled_back"
            and plan["before"]["sha256"] != existing_journal["before"]["sha256"]):
        raise MigrationError("CONCURRENT_WRITE", "target changed after rollback; refusing a new activation")

    # A different already-migrated state is a conflict, not an overwrite.
    before = plan["before"]
    if before["exists"]:
        raise MigrationError("TARGET_NOT_EMPTY", "target already has learning state; use dry-run/status or a fresh subject copy")
    current = _file_hash(state_path)
    if current != before["sha256"]:
        raise MigrationError("CONCURRENT_WRITE", "target changed during migration inspection")
    source_size = Path(plan["source"]).stat().st_size
    required = max(min_free_bytes, source_size * 2 + 4096)
    try:
        free = shutil.disk_usage(target).free
    except OSError:
        raise MigrationError("SPACE_UNKNOWN", "could not inspect target disk space") from None
    if free < required:
        raise MigrationError("NO_SPACE", "insufficient free space for backup and journal")

    if _source_snapshot(Path(plan["source"]))[1] != plan["source_sha256"]:
        raise MigrationError("SOURCE_CHANGED", "source changed during inspection")
    migration_id = "mig_" + uuid.uuid4().hex
    root = _backup_root(target) / migration_id
    json_store.confined(target, root)
    root.mkdir(parents=True, exist_ok=False)
    journal: dict[str, Any] = {
        "schema_version": MIGRATION_VERSION,
        "migration_id": migration_id,
        "phase": "prepared",
        "source": plan["source"],
        "source_sha256": plan["source_sha256"],
        "subject_id": subject_id,
        "owner_scope": owner,
        "state_path": str(state_path),
        "before": before,
        "after_sha256": plan["after_sha256"],
        "backup": str(root),
        "counts": plan["counts"],
        "created_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
    }
    _write_journal(target, journal)
    if _fault == "os_exit_after_prepared":
        os._exit(90)

    # Backup must be durable before activation.
    backup_manifest = {
        **journal,
        "phase": "backed_up",
        "before_exists": before["exists"],
        "backup_sha256": None,
    }
    if state_path.exists():
        backup_file = root / "state.before.json"
        _durable_bytes(backup_file, state_path.read_bytes())
        backup_manifest["backup_sha256"] = hashlib.sha256(backup_file.read_bytes()).hexdigest()
    else:
        _durable_bytes(root / "ABSENT", b"state did not exist before migration\n")
    _atomic_json(root / "manifest.json", backup_manifest)
    _atomic_json(target / MIGRATION_DIR / PLANNED_NAME, {"schema_version": MIGRATION_VERSION, "migration_id": migration_id, "state_sha256": plan["after_sha256"], "state": plan["state"]})
    journal["phase"] = "backed_up"
    _write_journal(target, journal)
    if _fault == "after_backup":
        raise MigrationError("SIMULATED_CRASH", "fault injected after backup")
    if _fault == "os_exit_after_backup":
        os._exit(91)

    with json_store.json_transaction(target) as tx:
        if _file_hash(state_path) != before["sha256"]:
            raise MigrationError("CONCURRENT_WRITE", "target changed before activation")
        # Re-read the planned state and verify its hash immediately before the
        # single atomic replacement.
        planned = _read_json(target / MIGRATION_DIR / PLANNED_NAME, "PLANNED_CORRUPT")
        state = planned.get("state")
        if not isinstance(state, dict) or planned.get("migration_id") != journal["migration_id"] or planned.get("state_sha256") != journal["after_sha256"] or hashlib.sha256(_serialized_state_bytes(state)).hexdigest() != journal["after_sha256"]:
            raise MigrationError("PLANNED_CORRUPT", "planned state does not match its hash")
        state_path.parent.mkdir(parents=True, exist_ok=True)
        tx.write_object(state_path, state)
        if _file_hash(state_path) != plan["after_sha256"]:
            raise MigrationError("ACTIVATION_FAILED", "activated state hash mismatch")
        if _fault == "os_exit_after_activation":
            os._exit(92)
        journal["phase"] = "activated"
        journal["activated_at"] = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
        _write_journal(target, journal)
    return {**journal, "mode": "execute", "duplicate": False, "would_write": True, "backup_manifest": backup_manifest}


def status(source: Path | None, target: Path, *, subject_id: str, owner: str) -> dict[str, Any]:
    target = _ensure_target(target)
    journal = _read_journal(target)
    if journal is None:
        return {"mode": "status", "phase": "none", "would_write": False, "subject_id": subject_id}
    if journal.get("subject_id") != subject_id or journal.get("owner_scope") != owner:
        raise MigrationError("JOURNAL_SCOPE_MISMATCH", "journal belongs to another subject or owner")
    state_path = _journal_state_path(target, journal)
    current = _file_hash(state_path)
    if current == journal["after_sha256"]:
        phase = "activated"
    elif current == (journal.get("before") or {}).get("sha256"):
        phase = str(journal.get("phase"))
    else:
        phase = "conflict"
    return {**journal, "mode": "status", "would_write": False, "current_sha256": current, "observed_phase": phase}


def recover(target: Path, *, subject_id: str, owner: str) -> dict[str, Any]:
    target = _ensure_target(target)
    journal = _read_journal(target)
    if journal is None:
        return {"mode": "recover", "phase": "none", "would_write": False}
    if journal.get("subject_id") != subject_id or journal.get("owner_scope") != owner:
        raise MigrationError("JOURNAL_SCOPE_MISMATCH", "journal belongs to another subject or owner")
    state_path = _journal_state_path(target, journal)
    current = _file_hash(state_path)
    before = (journal.get("before") or {}).get("sha256")
    if journal.get("phase") == "prepared":
        if current != before:
            raise MigrationError("RECOVERY_CONFLICT", "state changed during preparation")
        journal["phase"] = "rolled_back"
        _write_journal(target, journal)
        return {**journal, "mode": "recover", "would_write": False}
    if journal.get("phase") == "rolling_back":
        if current == before:
            journal["phase"] = "rolled_back"
            _write_journal(target, journal)
            return {**journal, "mode": "recover", "would_write": False}
        if current == journal["after_sha256"]:
            result = rollback(target, subject_id=subject_id, owner=owner, confirm=True)
            return {**result, "mode": "recover"}
        raise MigrationError("RECOVERY_CONFLICT", "state changed during rollback")
    if journal.get("phase") == "activated" and current == journal["after_sha256"]:
        return {**journal, "mode": "recover", "phase": "activated", "would_write": False}
    if journal.get("phase") != "backed_up":
        raise MigrationError("JOURNAL_NOT_RECOVERABLE", f"journal phase {journal.get('phase')} cannot be recovered")
    if current not in (before, journal["after_sha256"]):
        raise MigrationError("RECOVERY_CONFLICT", "state changed after the interrupted migration")
    if current == journal["after_sha256"]:
        journal["phase"] = "activated"
        _write_journal(target, journal)
        return {**journal, "mode": "recover", "phase": "activated", "would_write": False}
    planned = _read_json(target / MIGRATION_DIR / PLANNED_NAME, "PLANNED_CORRUPT")
    state = planned.get("state")
    if not isinstance(state, dict) or planned.get("migration_id") != journal["migration_id"] or planned.get("state_sha256") != journal["after_sha256"] or hashlib.sha256(_serialized_state_bytes(state)).hexdigest() != journal["after_sha256"]:
        raise MigrationError("PLANNED_CORRUPT", "planned state does not match its hash")
    with json_store.json_transaction(target) as tx:
        tx.write_object(state_path, state)
    if _file_hash(state_path) != journal["after_sha256"]:
        raise MigrationError("RECOVERY_FAILED", "recovered state hash mismatch")
    journal["phase"] = "activated"
    journal["recovered_at"] = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    _write_journal(target, journal)
    return {**journal, "mode": "recover", "phase": "activated", "would_write": True}


def rollback(
    target: Path,
    *,
    subject_id: str,
    owner: str,
    confirm: bool = False,
    _fault: str | None = None,
) -> dict[str, Any]:
    if not confirm:
        raise MigrationError("CONFIRM_REQUIRED", "rollback requires an explicit confirm")
    target = _ensure_target(target)
    journal = _read_journal(target)
    if journal is None:
        raise MigrationError("NO_MIGRATION", "no migration journal")
    if journal.get("subject_id") != subject_id or journal.get("owner_scope") != owner:
        raise MigrationError("JOURNAL_SCOPE_MISMATCH", "journal belongs to another subject or owner")
    if journal.get("phase") not in {"activated", "rolling_back"}:
        raise MigrationError("JOURNAL_NOT_ACTIVE", "only an activated migration can be rolled back")
    state_path = _journal_state_path(target, journal)
    if _file_hash(state_path) != journal["after_sha256"]:
        raise MigrationError("ROLLBACK_CONFLICT", "state changed after migration; refusing to delete later writes")
    before = journal.get("before") or {}
    try:
        backup_dir = json_store.confined(target, Path(journal["backup"]))
    except Exception:
        raise MigrationError("JOURNAL_UNSAFE", "backup path escapes the target") from None
    backup_file = backup_dir / "state.before.json"
    try:
        json_store.confined(target, backup_file)
    except Exception:
        raise MigrationError("JOURNAL_UNSAFE", "backup path is unsafe") from None
    if before.get("exists"):
        if not backup_file.is_file() or hashlib.sha256(backup_file.read_bytes()).hexdigest() != before.get("sha256"):
            raise MigrationError("BACKUP_CORRUPT", "backup is missing or hash-mismatched")
        body = backup_file.read_bytes()
    journal["phase"] = "rolling_back"
    _write_journal(target, journal)
    if _fault == "os_exit_during_rollback":
        os._exit(93)
    if before.get("exists"):
        with json_store.json_transaction(target):
            _durable_bytes(state_path, body)
    else:
        state_path.unlink(missing_ok=True)
    journal["phase"] = "rolled_back"
    journal["rolled_back_at"] = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    _write_journal(target, journal)
    return {**journal, "mode": "rollback", "would_write": True, "restored": bool(before.get("exists"))}


def _locked_mutation(function):
    @wraps(function)
    def wrapped(*args, **kwargs):
        target = kwargs.get("target")
        if target is None:
            target = args[1] if function.__name__ in {"execute", "backup"} else args[0]
        target = _ensure_target(Path(target))
        with json_store.json_transaction(target):
            return function(*args, **kwargs)
    return wrapped


backup = _locked_mutation(backup)
execute = _locked_mutation(execute)
recover = _locked_mutation(recover)
rollback = _locked_mutation(rollback)


__all__ = [
    "BACKUP_ROOT", "JOURNAL_NAME", "MIGRATION_DIR", "MIGRATION_VERSION", "MigrationError",
    "backup", "dry_run", "execute", "inspect", "recover", "rollback", "status",
]
