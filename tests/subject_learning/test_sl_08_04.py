from __future__ import annotations

import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
DOCS = ROOT / "plans" / "subject-learning-foundation"


def test_final_handoff_documents_are_present_and_public_safe():
    required = [
        "FINAL_ACCEPTANCE.md",
        "USER_GUIDE.md",
        "MIGRATION.md",
        "THIRD_PARTY_NOTICES.md",
    ]
    for name in required:
        path = DOCS / name
        assert path.is_file(), name
        text = path.read_text(encoding="utf-8")
        assert len(text) > 500
        assert "/home/albert/" not in text
        assert "sk-" not in text
    final = (DOCS / "FINAL_ACCEPTANCE.md").read_text(encoding="utf-8")
    assert "not_run" in final
    assert "worker_verified" in final
    assert "accepted=false" in final
    migration = (DOCS / "MIGRATION.md").read_text(encoding="utf-8")
    for command in ("dry-run", "backup", "execute", "status", "rollback", "recover"):
        assert command in migration
    notices = (DOCS / "THIRD_PARTY_NOTICES.md").read_text(encoding="utf-8")
    assert "DeepTutor" in notices and "Apache-2.0" in notices
    assert "不是完整法律许可审计" in notices


def test_tasks_remain_planned_and_no_real_migration_artifact_exists():
    tasks = json.loads((DOCS / "TASKS.json").read_text(encoding="utf-8"))
    cards = tasks.get("tasks") or tasks.get("cards") or []
    assert len(cards) == 42
    assert all(card.get("status", "planned") == "planned" for card in cards) or all("status" not in card for card in cards)
    # Only explicit, temporary migration targets are allowed; the repository
    # must not contain a real user's migration journal from this stage.
    assert not (ROOT / "data" / "migration").exists()
    assert not any((ROOT / "data").rglob("sl08_journal.json")) if (ROOT / "data").exists() else True
