from __future__ import annotations

import hashlib
import json

import pytest

from deeptutor.subjects.learning import migration
from tests.subject_learning.test_migration import migration_case as migration_case


def test_interrupted_journal_cannot_be_replaced(migration_case):
    subject, source, target, _ = migration_case
    with pytest.raises(migration.MigrationError):
        migration.execute(source, target, subject_id=subject, owner="owner-sl08", confirm=True, _fault="after_backup")
    journal = (target / "migration/sl08_journal.json").read_bytes()
    with pytest.raises(migration.MigrationError) as error:
        migration.execute(source, target, subject_id=subject, owner="owner-sl08", confirm=True)
    assert error.value.code == "MIGRATION_IN_PROGRESS"
    assert (target / "migration/sl08_journal.json").read_bytes() == journal


def test_recovery_rejects_rehashed_tampered_plan(migration_case):
    subject, source, target, _ = migration_case
    with pytest.raises(migration.MigrationError):
        migration.execute(source, target, subject_id=subject, owner="owner-sl08", confirm=True, _fault="after_backup")
    planned_path = target / "migration/sl08_planned.json"
    planned = json.loads(planned_path.read_text())
    planned["state"]["revision"] = "tampered"
    planned["state_sha256"] = hashlib.sha256(migration._serialized_state_bytes(planned["state"])).hexdigest()
    planned_path.write_text(json.dumps(planned))
    with pytest.raises(migration.MigrationError) as error:
        migration.recover(target, subject_id=subject, owner="owner-sl08")
    assert error.value.code == "PLANNED_CORRUPT"
    assert not (target / migration.STATE_SUFFIX).exists()


def test_mismatched_target_or_owner_is_rejected(migration_case):
    subject, source, target, snapshot = migration_case
    other = target.parent / "other"
    other.mkdir()
    with pytest.raises(migration.MigrationError, match="target directory"):
        migration.inspect(source, other, subject_id=subject, owner="owner-sl08")
    snapshot["owner_scope"] = "another-owner"
    source.write_text(json.dumps(snapshot))
    with pytest.raises(migration.MigrationError) as error:
        migration.inspect(source, target, subject_id=subject, owner="owner-sl08")
    assert error.value.code == "OWNER_MISMATCH"


def test_projected_candidates_resolve_for_explicit_review(migration_case):
    from deeptutor.subjects.learning import concepts
    subject, source, target, _ = migration_case
    migration.execute(source, target, subject_id=subject, owner="owner-sl08", confirm=True)
    state = concepts.read_state(subject)
    row = state["legacy"]["kp1"]
    assert row["status"] == "legacy_unmapped"
    candidate = row["candidate_ids"][0]
    assert concepts.resolve_concept(state, candidate)["status"] == "resolved"
    result = concepts._cmd_confirm_legacy(state, {"legacy_id": "kp1", "concept_id": candidate})
    assert result["status"] == "mapped"


@pytest.mark.parametrize("fault,exit_code,expected", [
    ("os_exit_after_prepared", 90, "rolled_back"),
    ("os_exit_after_activation", 92, "activated"),
    ("os_exit_during_rollback", 93, "rolled_back"),
])
def test_process_death_at_boundaries(migration_case, fault, exit_code, expected):
    import subprocess
    import sys
    subject, source, target, _ = migration_case
    if fault == "os_exit_during_rollback":
        migration.execute(source, target, subject_id=subject, owner="owner-sl08", confirm=True)
        action = "migration.rollback(sys.argv[2], subject_id=sys.argv[3], owner='owner-sl08', confirm=True, _fault=sys.argv[4])"
    else:
        action = "migration.execute(sys.argv[1], sys.argv[2], subject_id=sys.argv[3], owner='owner-sl08', confirm=True, _fault=sys.argv[4])"
    proc = subprocess.run([sys.executable, "-c", "import sys; from deeptutor.subjects.learning import migration; " + action,
                           str(source), str(target), subject, fault], capture_output=True, timeout=30)
    assert proc.returncode == exit_code, proc.stderr
    result = migration.recover(target, subject_id=subject, owner="owner-sl08")
    assert result["phase"] == expected
    assert (target / migration.STATE_SUFFIX).exists() == (expected == "activated")
    if expected == "rolled_back":
        assert migration.execute(source, target, subject_id=subject, owner="owner-sl08", confirm=True)["phase"] == "activated"


def test_recovery_and_rollback_preserve_later_write(migration_case):
    subject, source, target, _ = migration_case
    with pytest.raises(migration.MigrationError):
        migration.execute(source, target, subject_id=subject, owner="owner-sl08", confirm=True, _fault="after_backup")
    path = target / migration.STATE_SUFFIX
    path.parent.mkdir(exist_ok=True)
    path.write_text('{"later": true}')
    later = path.read_bytes()
    with pytest.raises(migration.MigrationError) as error:
        migration.recover(target, subject_id=subject, owner="owner-sl08")
    assert error.value.code == "RECOVERY_CONFLICT"
    assert path.read_bytes() == later


def test_backup_io_failure_never_activates_and_prepared_can_be_aborted(migration_case, monkeypatch):
    subject, source, target, _ = migration_case
    def fail(*_args):
        raise OSError("synthetic disk failure")
    monkeypatch.setattr(migration, "_durable_bytes", fail)
    with pytest.raises(OSError):
        migration.execute(source, target, subject_id=subject, owner="owner-sl08", confirm=True)
    assert not (target / migration.STATE_SUFFIX).exists()
    assert migration.recover(target, subject_id=subject, owner="owner-sl08")["phase"] == "rolled_back"


def test_new_execute_after_rollback_cannot_replace_later_canonical_write(migration_case):
    subject, source, target, _ = migration_case
    migration.execute(source, target, subject_id=subject, owner="owner-sl08", confirm=True)
    migration.rollback(target, subject_id=subject, owner="owner-sl08", confirm=True)
    path = target / migration.STATE_SUFFIX
    path.write_bytes(b'{"later_user_content": true}')
    with pytest.raises(migration.MigrationError) as error:
        migration.execute(source, target, subject_id=subject, owner="owner-sl08", confirm=True)
    assert error.value.code == "CONCURRENT_WRITE"
    assert path.read_bytes() == b'{"later_user_content": true}'


def test_concurrent_writer_lock_precedes_rollback_cas(migration_case):
    from concurrent.futures import ThreadPoolExecutor
    import threading

    from deeptutor.subjects import json_store
    subject, source, target, _ = migration_case
    migration.execute(source, target, subject_id=subject, owner="owner-sl08", confirm=True)
    path = target / migration.STATE_SUFFIX
    started = threading.Event()
    def rollback():
        started.set()
        return migration.rollback(target, subject_id=subject, owner="owner-sl08", confirm=True)
    with ThreadPoolExecutor(max_workers=1) as pool:
        with json_store.json_transaction(target):
            pending = pool.submit(rollback)
            assert started.wait(2)
            json_store.atomic_write_object(path, {"later_user_content": True})
        with pytest.raises(migration.MigrationError) as error:
            pending.result(timeout=5)
    assert error.value.code == "ROLLBACK_CONFLICT"
    assert json.loads(path.read_text()) == {"later_user_content": True}
