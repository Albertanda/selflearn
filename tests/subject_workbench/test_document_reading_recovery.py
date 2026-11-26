"""Recovery never sends a settled or uncertain target, including after a crash."""

from copy import deepcopy

import pytest

from deeptutor.subjects import document_repair_recovery as recovery, source_ocr
from deeptutor.subjects.learning import budget_ledger


def test_interrupted_material_keeps_success_and_unknown_but_can_finish_other_pages():
    rows = [{"page": i} for i in range(1, 6)]
    results = [
        {"page": 1, "status": "success"},
        {"page": 2, "status": "unsupported"},
        {"page": 3, "status": "unknown"},
        {"page": 4, "status": "unprocessed"},
    ]
    todo, held, success, unsupported = recovery._safe_remaining(
        rows, results, {(4, None): {"attempt"}}
    )
    assert [r["page"] for r in todo] == [5]
    assert [(r["page"], r["reason"]) for r in held] == [
        (3, "delivery_unknown"),
        (4, "delivery_unknown"),
    ]
    assert success == unsupported == 1


@pytest.mark.parametrize(
    "case", ["unlimited_changed", "exhausted", "expired", "closed", "in_flight", "missing"]
)
def test_recovery_never_extends_original_authorization(case):
    auth = {"deadline_at": "2099-01-01T00:00:00Z", "mode": "limited"}
    row = {
        "status": "completed",
        "attempts": [],
        "budget": auth,
        "remaining": {"wire_calls": 1, "input_tokens": 1000, "output_tokens": 10},
    }
    if case == "expired":
        auth["deadline_at"] = "2001-01-01T00:00:00Z"
    if case == "unlimited_changed":
        row["budget"] = {**auth, "mode": "unlimited"}
    if case == "exhausted":
        row["remaining"]["output_tokens"] = 0
    if case == "closed":
        row["status"] = "closed"
    if case == "in_flight":
        row["attempts"].append({"status": "sent"})
    before = deepcopy(row)
    assert budget_ledger.recovery_block(row, None if case == "missing" else auth)
    assert row == before


def test_ocr_candidate_requires_same_original_physical_page_and_both_checksums(
    tmp_path, monkeypatch
):
    cache = tmp_path / "cache"
    monkeypatch.setattr(source_ocr, "_cache_root", lambda: cache)
    original = tmp_path / "lecture.pdf"
    original.write_bytes(b"course-one")
    sha = source_ocr._sha(original)
    root = source_ocr._pdf_page_artifact_dirs(source_ocr._source_hash(original), 0)
    result = source_ocr.OcrResult("complete", "H2O: two atoms of hydrogen.", quality="needs_review")
    for profile in ("historical", "current"):
        source_ocr._write_page_artifact(
            directory=root / "new",
            source_path=original,
            full_sha=sha,
            source_file=original.name,
            page_index=0,
            material_id=None,
            result=result,
            cache_identity=source_ocr.page_cache_identity(profile, sha, 1),
        )
    read = lambda page=0: source_ocr.load_pdf_page_artifact_versions(
        original, full_sha=sha, page_index=page
    )
    assert len(read()) == 2 and not read(1)
    assert not source_ocr.load_pdf_page_artifact_versions(original, full_sha="0" * 64)
    first, second = sorted(root.iterdir())
    (first / "page.md").write_text("corrupt")
    assert len(read()) == 1
    second.rename(second.with_name(second.name.replace("-p0000-", "-p0001-")))
    assert not read() and not read(1)


def test_recovery_skips_disabled_and_unregistered_workspaces(tmp_path, monkeypatch):
    from deeptutor.multi_user import identity, paths
    from deeptutor.multi_user.models import UserScope

    for uid in ("alice", "bob", "unregistered", "promoted"):
        (tmp_path / uid / "user" / "workspace" / "subjects").mkdir(parents=True)
    accounts = [
        {"id": key, "username": key, "role": role, "disabled": disabled}
        for key, role, disabled in [
            ("alice", "user", False),
            ("bob", "user", True),
            ("promoted", "admin", False),
            ("absent", "user", False),
        ]
    ]
    monkeypatch.setattr(paths, "USERS_ROOT", tmp_path)
    monkeypatch.setattr(identity, "list_user_info", lambda: accounts)
    monkeypatch.setattr(
        paths,
        "scope_for_user",
        lambda uid, is_admin: UserScope(kind="user", user_id=uid, root=tmp_path / uid),
    )
    assert [u.id for u in recovery._registered_scopes()] == ["alice"]


def test_unreadable_material_does_not_abort_recovery_of_following_material(monkeypatch):
    seen = []

    def prepare(sid, parent, entry, newer, wires):
        if entry["material_id"] == "missing":
            raise OSError("unavailable")
        seen.append(entry["material_id"])

    plan = {"entries": [{"material_id": "missing"}, {"material_id": "next"}]}
    monkeypatch.setattr(recovery, "_prepare_entry", prepare)
    recovery._prepare_entries("scope", "parent", plan, set(), {})
    assert seen == ["next"]
    assert plan["entries"][0]["dispatch_error"]["reason"] == "source_unavailable"
