"""DL-01 explicit migration and export acceptance; real data is never used."""
import json
from pathlib import Path
import uuid
import zipfile

from deeptutor.subjects import export_bundle, lectures, lessons
from tests.subject_workbench.test_lecture_exam_export import _lecture
from tests.subject_workbench.test_lesson_api import _base, _get, _hashes, _write


def test_migration_preview_apply_replay_and_guarded_rollback(wb_client, wb_subject):
    base = _base(wb_subject)
    for i in range(4):
        _lecture(wb_client, wb_subject, title=f"第{i}段")
    before = _hashes(Path(wb_subject.root))
    preview = _get(wb_client, base + "/lessons-migration/preview")
    assert preview["source_count"] == 4 and preview["projection_only"]
    assert before == _hashes(Path(wb_subject.root))
    body = {"request_id": str(uuid.uuid4()), "expected_revision": preview["revision"]}
    result = _write(wb_client, "post", base + "/lessons-migration", body)
    replay = _write(wb_client, "post", base + "/lessons-migration", body)
    assert replay["migration_receipt"] == result["migration_receipt"]
    assert not _get(wb_client, base + "/lessons")["projection_only"]
    for name, sha in before.items():
        assert _hashes(Path(wb_subject.root))[name] == sha
    rolled = _write(wb_client, "post", base + "/lessons-migration/rollback", {
        "expected_revision": result["collection_revision"],
        "migration_id": result["migration_receipt"]["migration_id"],
    })
    assert rolled["rolled_back"]
    current = _get(wb_client, base + "/lessons-migration/preview")
    again = _write(wb_client, "post", base + "/lessons-migration", {"expected_revision": current["revision"]})
    row = _get(wb_client, base + "/lessons")["items"][0]
    changed = _write(wb_client, "patch", base + "/lessons/" + row["lesson_id"], {
        "expected_revision": row["revision"], "expected_collection_revision": again["collection_revision"],
        "title": "迁移之后的用户编辑",
    })
    denied = wb_client.post(base + "/lessons-migration/rollback", json={"request_id": str(uuid.uuid4()),
        "expected_revision": changed["collection_revision"], "migration_id": again["migration_receipt"]["migration_id"]})
    assert denied.status_code == 409
    assert _get(wb_client, base + "/lessons/" + row["lesson_id"])["lesson"]["title"] == "迁移之后的用户编辑"


def test_export_keeps_order_and_names_but_not_private_command_receipts(wb_client, wb_subject):
    base = _base(wb_subject)
    first = _lecture(wb_client, wb_subject, title="第一节")
    second = _lecture(wb_client, wb_subject, title="第二节")
    listing = _get(wb_client, base + "/lessons")
    rows = {r["members"][0]["lecture_id"]: r for r in listing["items"]}
    a, b = rows[first["lecture_id"]], rows[second["lecture_id"]]
    _write(wb_client, "post", base + "/lessons/move-member", {
        "expected_collection_revision": listing["revision"], "from_lesson_id": b["lesson_id"],
        "to_lesson_id": a["lesson_id"], "expected_from_revision": b["revision"],
        "expected_to_revision": a["revision"], "lecture_id": second["lecture_id"], "position": 1,
    })
    snapshot = lessons.export_projection(wb_subject.subject_id)
    before = _hashes(Path(wb_subject.root))
    assert lessons.export_projection(wb_subject.subject_id) == snapshot
    assert _hashes(Path(wb_subject.root)) == before
    result = export_bundle.export_subject_bundle(wb_subject.subject_id)
    with zipfile.ZipFile(result["zip_path"]) as archive:
        payload = archive.read("learning/lessons.json")
        view = json.loads(payload)
        assert "requests" not in view
        assert str(wb_subject.root).encode() not in payload
        row = next(r for r in view["lessons"] if r["lesson_id"] == a["lesson_id"])
        assert [m["lecture_id"] for m in row["members"]] == [first["lecture_id"], second["lecture_id"]]
        assert "learning/lectures.json" in archive.namelist()


def test_migration_cli_dry_run_is_read_only_and_apply_checks_revision(wb_client, wb_subject, wb_runtime, capsys):
    from scripts.migrate_subject_lessons import main
    _lecture(wb_client, wb_subject, title="CLI 原课堂")
    before = _hashes(Path(wb_subject.root))
    common = ["--home", str(wb_runtime.parent), "--subject-id", wb_subject.subject_id]
    assert main(["dry-run", *common]) == 0
    preview = json.loads(capsys.readouterr().out)
    assert preview["ok"] and preview["projection_only"]
    assert _hashes(Path(wb_subject.root)) == before
    assert main(["apply", *common, "--expected-revision", preview["revision"]]) == 0
    result = json.loads(capsys.readouterr().out)
    assert result["ok"] and result["migration_receipt"]
    assert main(["apply", *common, "--expected-revision", preview["revision"]]) == 2
    assert json.loads(capsys.readouterr().err)["ok"] is False


def test_cli_explicit_home_wins_over_cached_runtime_and_missing_home_stays_empty(
    wb_client, wb_subject, wb_runtime, tmp_path, capsys,
):
    from scripts.migrate_subject_lessons import main
    from tests.phase1 import helpers
    _lecture(wb_client, wb_subject, title="原目录的录音")
    original = _hashes(wb_subject.root)
    other_home = tmp_path / "different-home"
    other = helpers.make_subject(other_home / "data", wb_subject.subject_id)
    assert other.subject_id == wb_subject.subject_id
    common = ["--home", str(other_home), "--subject-id", wb_subject.subject_id]
    before = _hashes(other_home)
    assert main(["dry-run", *common]) == 0
    preview = json.loads(capsys.readouterr().out)
    assert preview["source_count"] == 0  # Never reuse the cached first home.
    assert _hashes(other_home) == before
    assert main(["apply", *common, "--expected-revision", preview["revision"]]) == 0
    assert json.loads(capsys.readouterr().out)["lessons"] == []
    assert (Path(other.root) / "lessons.json").exists()
    assert _hashes(wb_subject.root) == original
    # The command restores the caller's current scope after it returns.
    assert lessons.migration_preview(wb_subject.subject_id)["source_count"] == 1
    empty_home = tmp_path / "empty-home"
    empty_home.mkdir()
    assert main(["dry-run", "--home", str(empty_home), "--subject-id", wb_subject.subject_id]) == 2
    assert json.loads(capsys.readouterr().err)["ok"] is False
    assert list(empty_home.rglob("*")) == []


def test_export_audio_flags_follow_actual_archive_members(wb_subject):
    from tests.subject_workbench.test_lectures import _asr_source
    from deeptutor.services.asr import job_store
    import hashlib
    for name in ("ordinary.wav", ".hidden.wav"):
        job_id = _asr_source(wb_subject, name=name)
        audio = Path(wb_subject.materials) / "lecture" / name
        audio.write_bytes(b"audio")
        manifest = job_store.read_manifest(wb_subject.subject_id, job_id)
        manifest["files"][0]["sha256"] = hashlib.sha256(b"audio").hexdigest()
        job_store.write_manifest(wb_subject.subject_id, job_id, manifest)
        lectures.register_asr(wb_subject.subject_id, asr_job_id=job_id, file_index=0,
            title=name, expected_revision=lectures.collection_revision(wb_subject.subject_id),
            request_id=str(uuid.uuid4()))
    result = export_bundle.export_subject_bundle(wb_subject.subject_id)
    with zipfile.ZipFile(result["zip_path"]) as archive:
        view = json.loads(archive.read("learning/lessons.json"))
        rows = {r["title"]: r for r in view["sources"]}
        assert rows["ordinary.wav"]["audio_available"]
        assert rows["ordinary.wav"]["audio_included"]
        assert archive.read(rows["ordinary.wav"]["audio_archive_path"]) == b"audio"
        assert rows[".hidden.wav"]["audio_available"]
        assert not rows[".hidden.wav"]["audio_included"]
        assert rows[".hidden.wav"]["audio_archive_path"] is None
        assert not any(name.endswith(".hidden.wav") for name in archive.namelist())
