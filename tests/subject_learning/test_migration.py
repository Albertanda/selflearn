from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys

import pytest

from deeptutor.subjects import json_store, store
from deeptutor.subjects.learning import concepts, migration, questions, reference_resolution, review
from tests.subject_learning.test_sl_01_03 import _snapshot


@pytest.fixture
def migration_case(sl01_runtime: Path):
    created = store.create_subject("SL08 migration synthetic")
    subject_id = str(created["id"])
    snapshot = _snapshot()
    snapshot["subject_id"] = subject_id
    source = sl01_runtime / "legacy_synthetic.json"
    source.write_text(json.dumps(snapshot, ensure_ascii=False, indent=2), encoding="utf-8")
    target = store.subject_dir(subject_id)
    return subject_id, source, target, snapshot


def _state(target: Path) -> Path:
    return target / "learning" / "sl05_knowledge.json"


def test_dry_run_is_read_only_and_preserves_legacy_ids(migration_case):
    subject_id, source, target, snapshot = migration_case
    before_tree = sorted(p.relative_to(target).as_posix() for p in target.rglob("*"))
    before_source = hashlib.sha256(source.read_bytes()).hexdigest()
    plan = migration.dry_run(source, target, subject_id=subject_id, owner="owner-sl08")
    after_tree = sorted(p.relative_to(target).as_posix() for p in target.rglob("*"))
    assert before_tree == after_tree
    assert hashlib.sha256(source.read_bytes()).hexdigest() == before_source
    assert plan["would_write"] is False
    assert plan["counts"]["legacy_concepts"] == 3
    assert plan["counts"]["legacy_questions"] >= 1
    assert not _state(target).exists()


def test_execute_uses_sl05_canonical_consumer_and_preserves_old_links(migration_case):
    subject_id, source, target, snapshot = migration_case
    source_hash = hashlib.sha256(source.read_bytes()).hexdigest()
    result = migration.execute(source, target, subject_id=subject_id, owner="owner-sl08", confirm=True)
    assert result["phase"] == "activated"
    assert result["duplicate"] is False
    assert _state(target).is_file()
    assert hashlib.sha256(source.read_bytes()).hexdigest() == source_hash
    state = concepts.read_state(subject_id)
    assert state["legacy"]["kp1"]["status"] == "legacy_unmapped"
    assert "kp1" in state["source_publication"]["concept_map"]
    assert state["questions"]
    assert state["source_publication"]["question_map"]
    assert state["source_publication"]["legacy_question_links"]
    assert state["source_publication"]["migration"]["source_sha256"] == source_hash
    projection = review.legacy_projection(subject_id)
    assert any(row["legacy_id"] == "kp1" for row in projection["legacy_unmapped"])
    assert reference_resolution.resolve(subject_id, "concept", "kp1")["status"] == "legacy_unmapped"
    read_questions = questions.read_questions(subject_id)
    assert read_questions["questions"]
    assert read_questions["questions"][0]["source_refs"]
    assert result["counts"]["legacy_concepts"] == 3


def test_execute_is_idempotent_and_manual_backup_does_not_activate(migration_case):
    subject_id, source, target, _snapshot_value = migration_case
    first = migration.execute(source, target, subject_id=subject_id, owner="owner-sl08", confirm=True)
    state_before = _state(target).read_bytes()
    second = migration.execute(source, target, subject_id=subject_id, owner="owner-sl08", confirm=True)
    assert second["duplicate"] is True
    assert _state(target).read_bytes() == state_before
    manual = migration.backup(source, target, subject_id=subject_id, owner="owner-sl08")
    assert manual["mode"] == "backup"
    assert _state(target).read_bytes() == state_before


def test_rollback_restores_absent_state_and_refuses_later_write(migration_case):
    subject_id, source, target, _snapshot_value = migration_case
    migration.execute(source, target, subject_id=subject_id, owner="owner-sl08", confirm=True)
    assert migration.rollback(target, subject_id=subject_id, owner="owner-sl08", confirm=True)["restored"] is False
    assert not _state(target).exists()

    # Execute again, then simulate a later canonical write. Rollback must keep
    # that new content and report a conflict rather than restoring blindly.
    migration.execute(source, target, subject_id=subject_id, owner="owner-sl08", confirm=True)
    state = json.loads(_state(target).read_text(encoding="utf-8"))
    state["revision"] = "sl05rev_later_user_write"
    json_store.atomic_write_object(_state(target), state)
    later = _state(target).read_bytes()
    with pytest.raises(migration.MigrationError) as exc:
        migration.rollback(target, subject_id=subject_id, owner="owner-sl08", confirm=True)
    assert exc.value.code == "ROLLBACK_CONFLICT"
    assert _state(target).read_bytes() == later


def test_recover_after_simulated_crash_and_corrupt_journal(migration_case):
    subject_id, source, target, _snapshot_value = migration_case
    with pytest.raises(migration.MigrationError) as exc:
        migration.execute(source, target, subject_id=subject_id, owner="owner-sl08", confirm=True, _fault="after_backup")
    assert exc.value.code == "SIMULATED_CRASH"
    assert not _state(target).exists()
    recovered = migration.recover(target, subject_id=subject_id, owner="owner-sl08")
    assert recovered["phase"] == "activated"
    assert concepts.read_state(subject_id)["questions"]

    journal = target / "migration" / "sl08_journal.json"
    journal.write_text("{not-json", encoding="utf-8")
    state_before = _state(target).read_bytes()
    with pytest.raises(migration.MigrationError) as exc2:
        migration.recover(target, subject_id=subject_id, owner="owner-sl08")
    assert exc2.value.code == "JOURNAL_CORRUPT"
    assert _state(target).read_bytes() == state_before


def test_disk_space_failure_happens_before_state_write(migration_case, monkeypatch):
    subject_id, source, target, _snapshot_value = migration_case
    class Usage:
        free = 0
    monkeypatch.setattr(migration.shutil, "disk_usage", lambda _path: Usage())
    with pytest.raises(migration.MigrationError) as exc:
        migration.execute(source, target, subject_id=subject_id, owner="owner-sl08", confirm=True)
    assert exc.value.code == "NO_SPACE"
    assert not _state(target).exists()


def test_os_exit_after_backup_can_be_recovered(migration_case):
    subject_id, source, target, _snapshot_value = migration_case
    code = (
        "import sys;"
        "from deeptutor.subjects.learning import migration;"
        "migration.execute(sys.argv[1], sys.argv[2], subject_id=sys.argv[3], "
        "owner='owner-sl08', confirm=True, _fault='os_exit_after_backup')"
    )
    proc = subprocess.run(
        [sys.executable, "-c", code, str(source), str(target), subject_id],
        cwd=str(Path(__file__).resolve().parents[2]),
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert proc.returncode == 91, proc.stderr
    recovered = migration.recover(target, subject_id=subject_id, owner="owner-sl08")
    assert recovered["phase"] == "activated"
    assert concepts.read_state(subject_id)["source_publication"]["migration"]["source_sha256"]


def test_invalid_target_and_source_are_rejected(migration_case):
    subject_id, source, target, _snapshot_value = migration_case
    with pytest.raises(migration.MigrationError):
        migration.inspect(source, target / "missing", subject_id=subject_id, owner="owner-sl08")
    link = target.parent / "target-link"
    link.symlink_to(target)
    with pytest.raises(migration.MigrationError) as exc:
        migration.inspect(source, link, subject_id=subject_id, owner="owner-sl08")
    assert exc.value.code == "TARGET_UNSAFE"
    with pytest.raises(migration.MigrationError):
        migration.inspect(target / "not-a-snapshot.json", target, subject_id=subject_id, owner="owner-sl08")
