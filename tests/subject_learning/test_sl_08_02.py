from __future__ import annotations

import json
from pathlib import Path
import subprocess
import sys

from tests.subject_learning.test_migration import migration_case as migration_case

ROOT = Path(__file__).resolve().parents[2]
CLI = ROOT / "scripts" / "migrate_subject_learning.py"


def _run(*args: str):
    return subprocess.run(
        [sys.executable, str(CLI), *args],
        cwd=str(ROOT),
        capture_output=True,
        text=True,
        timeout=30,
    )


def test_cli_is_explicit_read_only_and_requires_confirm(migration_case):
    subject_id, source, target, _snapshot = migration_case
    dry = _run(
        "dry-run", "--source", str(source), "--target", str(target),
        "--subject-id", subject_id, "--owner", "owner-sl08",
    )
    assert dry.returncode == 0, dry.stderr
    payload = json.loads(dry.stdout)
    assert payload["would_write"] is False
    assert payload["counts"]["legacy_concepts"] == 3

    no_confirm = _run(
        "execute", "--source", str(source), "--target", str(target),
        "--subject-id", subject_id, "--owner", "owner-sl08",
    )
    assert no_confirm.returncode == 2
    assert "CONFIRM_REQUIRED" in no_confirm.stderr
    assert not (target / "learning" / "sl05_knowledge.json").exists()

    executed = _run(
        "execute", "--source", str(source), "--target", str(target),
        "--subject-id", subject_id, "--owner", "owner-sl08", "--confirm",
    )
    assert executed.returncode == 0, executed.stderr
    status = _run(
        "status", "--target", str(target),
        "--subject-id", subject_id, "--owner", "owner-sl08",
    )
    assert status.returncode == 0, status.stderr
    assert json.loads(status.stdout)["observed_phase"] == "activated"
    assert (target / "learning" / "sl05_knowledge.json").is_file()


def test_cli_status_has_no_source_or_implicit_migration(migration_case):
    subject_id, _source, target, _snapshot = migration_case
    status = _run(
        "status", "--target", str(target),
        "--subject-id", subject_id, "--owner", "owner-sl08",
    )
    assert status.returncode == 0
    assert json.loads(status.stdout)["phase"] == "none"
    assert not (target / "learning" / "sl05_knowledge.json").exists()
