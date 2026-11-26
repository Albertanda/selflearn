"""SL-01-02 scoped repository, atomic generation publication and recovery.

The tests use only temporary subject roots.  They do not construct a real
PathService home, a subject registry or a model client.
"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
from pathlib import Path
import shutil

import pytest

from deeptutor.subjects import json_store
from deeptutor.subjects.errors import StorageCorruptError, StorageIOError
from deeptutor.subjects.learning import generations
from deeptutor.subjects.learning.generations import GenerationPublisher
from deeptutor.subjects.learning.repository import (
    NEW_REVISION,
    LearningRepository,
    RepositoryIdempotencyConflict,
    RepositoryRevisionConflict,
)
from deeptutor.subjects.workbench_errors import WorkbenchCode

REQ = "11111111-1111-4111-8111-111111111111"
REQ_B = "22222222-2222-4222-8222-222222222222"
REQ_C = "33333333-3333-4333-8333-333333333333"
SHA_A = "a" * 64
SHA_B = "b" * 64


def question(text: str = "Example question.", *, qid: str = "qst_a") -> dict:
    quote = text
    ref = {
        "material_id": "mat_a",
        "material_revision": "matrev_1",
        "source_sha256": SHA_A,
        "text_revision": "txt_1",
        "block_id": "blk_1",
        "locator": {"kind": "page", "page": 1},
        "quote": quote,
        "content_hash": hashlib.sha256(quote.encode()).hexdigest(),
    }
    return {
        "id": qid,
        "material_id": "mat_a",
        "source_number": "1",
        "course_node_ids": [],
        "statement_parts": [{"id": "part_1", "kind": "text", "text": text, "source_refs": [ref], "completeness": "complete"}],
        "conditions": [],
        "subquestions": [],
        "source_answer": None,
        "source_analysis": None,
        "source_refs": [ref],
        "extraction_status": "complete",
        "missing_parts": [],
        "revision": "placeholder",
    }


def repo(root: Path, *, owner: str = "user_a", subject: str = "science") -> LearningRepository:
    target = root / subject
    target.mkdir(parents=True, exist_ok=True)
    return LearningRepository(target, owner_scope=owner, subject_id=subject)


def publisher(root: Path, *, owner: str = "user_a", subject: str = "science") -> GenerationPublisher:
    target = root / subject
    target.mkdir(parents=True, exist_ok=True)
    return GenerationPublisher(target, owner_scope=owner, subject_id=subject)


def generation(gid: str, artifact: bytes, *, name: str = "note.txt") -> dict:
    return {
        "generation_id": gid,
        "subject_revision": "subrev_1",
        "effective_text_manifest": {"mat_a": "txt_1"},
        "index_signature": "sig_1",
        "eligible_units": ["page_1"],
        "omitted_units": [],
        "artifact_refs": [{"name": name, "sha256": hashlib.sha256(artifact).hexdigest(), "size_bytes": len(artifact)}],
        "created_at": "2026-11-04T00:00:00Z",
    }


def test_create_replay_conflict_and_stale_revision(tmp_path: Path):
    repository = repo(tmp_path)
    first = repository.put("questions", "qst_a", question(), expected_revision=NEW_REVISION, request_id=REQ)
    assert first["duplicate"] is False
    assert first["revision"].startswith("lrev_")
    assert repository.get("questions", "qst_a") == first["payload"]
    replay = repository.put("questions", "qst_a", question(), expected_revision=NEW_REVISION, request_id=REQ)
    assert replay["duplicate"] is True
    assert replay["revision"] == first["revision"]
    assert repository.count("questions") == 1

    with pytest.raises(RepositoryIdempotencyConflict) as idem:
        repository.put("questions", "qst_a", question("Different payload."), expected_revision=NEW_REVISION, request_id=REQ)
    assert idem.value.code == WorkbenchCode.IDEMPOTENCY_CONFLICT

    with pytest.raises(RepositoryRevisionConflict) as stale:
        repository.put(
            "questions", "qst_a", question("Changed."), expected_revision="lrev_stale", request_id=REQ_B
        )
    assert stale.value.current_revision == first["revision"]

    update = question("Changed.", qid="qst_a")
    updated = repository.put("questions", "qst_a", update, expected_revision=first["revision"], request_id=REQ_B)
    assert updated["revision"] != first["revision"]
    with pytest.raises(RepositoryRevisionConflict):
        repository.put("questions", "qst_a", update, expected_revision=first["revision"], request_id=REQ_C)


def test_reads_do_not_create_or_migrate(tmp_path: Path):
    repository = repo(tmp_path)
    assert repository.list("questions") == []
    assert repository.get("questions", "qst_missing") is None
    assert not (repository.root / "learning").exists()
    publisher(tmp_path).current()
    assert not (tmp_path / "science" / "learning").exists()


def test_concurrent_writers_have_exactly_one_winner(tmp_path: Path):
    repository = repo(tmp_path)
    created = repository.put("questions", "qst_a", question(), expected_revision=NEW_REVISION, request_id=REQ)

    def compete(index: int) -> tuple[str, str | None]:
        request_id = f"0000000{index}-1111-4111-8111-111111111111"
        try:
            result = repository.put(
                "questions",
                "qst_a",
                question(f"Writer {index}."),
                expected_revision=created["revision"],
                request_id=request_id,
            )
            return "ok", result["revision"]
        except RepositoryRevisionConflict as exc:
            return "conflict", exc.current_revision

    with ThreadPoolExecutor(max_workers=2) as pool:
        outcomes = list(pool.map(compete, (1, 2)))
    assert sorted(status for status, _ in outcomes) == ["conflict", "ok"]
    current = repository.get("questions", "qst_a")
    winner = next(revision for status, revision in outcomes if status == "ok")
    assert current is not None and current["revision"] == winner
    conflict_revision = next(revision for status, revision in outcomes if status == "conflict")
    assert conflict_revision == winner


def test_two_users_same_subject_and_request_id_do_not_collide(tmp_path: Path):
    root_a = tmp_path / "user_a"
    root_b = tmp_path / "user_b"
    a = repo(root_a, owner="user_a")
    b = repo(root_b, owner="user_b")
    first = a.put("questions", "qst_a", question("User A."), expected_revision=NEW_REVISION, request_id=REQ)
    second = b.put("questions", "qst_a", question("User B."), expected_revision=NEW_REVISION, request_id=REQ)
    assert first["payload"] != second["payload"]
    assert a.get("questions", "qst_a")["statement_parts"][0]["text"] == "User A."
    assert b.get("questions", "qst_a")["statement_parts"][0]["text"] == "User B."


def test_unknown_collection_and_invalid_ids_are_rejected(tmp_path: Path):
    repository = repo(tmp_path)
    with pytest.raises(Exception):
        repository.put("global_library", "x", {}, expected_revision=NEW_REVISION, request_id=REQ)
    with pytest.raises(Exception):
        repository.put("questions", "qst_a", question(), expected_revision="", request_id=REQ)
    with pytest.raises(Exception):
        repository.put("questions", "qst_a", question(), expected_revision=NEW_REVISION, request_id="not-uuid")


def test_path_service_binding_uses_existing_subject_tree_without_creating(tmp_path: Path):
    class Paths:
        def get_workspace_dir(self) -> Path:
            return tmp_path / "workspace"

    subject = tmp_path / "workspace" / "subjects" / "science"
    subject.mkdir(parents=True)
    repository = LearningRepository.for_path_service(Paths(), owner_scope="user_a", subject_id="science")
    assert repository.root == subject
    assert repository.list("concepts") == []
    assert not (subject / "learning").exists()
    publisher_for_service = GenerationPublisher.for_path_service(Paths(), owner_scope="user_a", subject_id="science")
    assert publisher_for_service.current() is None


def test_corrupt_collection_is_an_error_not_empty(tmp_path: Path):
    repository = repo(tmp_path)
    learning = repository.root / "learning"
    learning.mkdir()
    path = learning / "questions.json"
    path.write_text("{not json", encoding="utf-8")
    before = path.read_bytes()
    with pytest.raises(StorageCorruptError):
        repository.list("questions")
    with pytest.raises(StorageCorruptError):
        repository.get("questions", "qst_a")
    assert path.read_bytes() == before


def test_stored_document_key_must_match_payload_identity(tmp_path: Path):
    repository = repo(tmp_path)
    created = repository.put("questions", "qst_a", question(), expected_revision=NEW_REVISION, request_id=REQ)
    assert created["revision"]
    path = repository.root / "learning" / "questions.json"
    data = json.loads(path.read_text(encoding="utf-8"))
    data["documents"]["qst_wrong_key"] = data["documents"].pop("qst_a")
    path.write_text(json.dumps(data), encoding="utf-8")
    with pytest.raises(StorageCorruptError):
        repository.list("questions")


def test_symlink_and_path_escape_are_rejected_before_write(tmp_path: Path):
    target = tmp_path / "subject"
    target.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    link = target / "learning"
    link.symlink_to(outside, target_is_directory=True)
    with pytest.raises(StorageIOError):
        LearningRepository(target, owner_scope="user_a", subject_id="science")
    assert list(outside.iterdir()) == []

    second = tmp_path / "subject2"
    second.mkdir()
    repository = LearningRepository(second, owner_scope="user_a", subject_id="science")
    (second / "learning").mkdir()
    target_file = outside / "questions.json"
    target_file.write_text("{}", encoding="utf-8")
    (second / "learning" / "questions.json").symlink_to(target_file)
    with pytest.raises(StorageIOError):
        repository.list("questions")
    with pytest.raises(StorageIOError):
        repository.put("questions", "qst_a", question(), expected_revision=NEW_REVISION, request_id=REQ)
    assert target_file.read_text(encoding="utf-8") == "{}"

    linked_root = tmp_path / "linked-subject"
    linked_root.symlink_to(target, target_is_directory=True)
    with pytest.raises(StorageIOError):
        LearningRepository(linked_root, owner_scope="user_a", subject_id="science")

    safe = repo(tmp_path / "safe")
    with pytest.raises(Exception):
        safe.put("questions", "../escape", question(), expected_revision=NEW_REVISION, request_id=REQ)


def test_generation_stage_publish_replay_and_history(tmp_path: Path):
    publish = publisher(tmp_path)
    assert publish.current() is None
    body_one = b"generation one"
    staged = publish.stage(generation("gen_one", body_one), {"note.txt": body_one})
    assert staged["generation_id"] == "gen_one"
    first = publish.publish("gen_one", expected_revision="new", request_id=REQ)
    current = publish.current()
    assert current is not None
    assert current["generation"]["generation_id"] == "gen_one"
    assert current["pointer_revision"] == first["pointer_revision"]
    assert publish.read_generation("gen_one")["artifact_refs"][0]["sha256"] == hashlib.sha256(body_one).hexdigest()

    replay = publish.publish("gen_one", expected_revision="new", request_id=REQ)
    assert replay["duplicate"] is True

    body_two = b"generation two"
    publish.stage(generation("gen_two", body_two), {"note.txt": body_two})
    second = publish.publish("gen_two", expected_revision=first["pointer_revision"], request_id=REQ_B)
    assert publish.current()["generation"]["generation_id"] == "gen_two"
    assert publish.read_generation("gen_one") is not None
    with pytest.raises(RepositoryRevisionConflict) as stale:
        publish.publish("gen_two", expected_revision=first["pointer_revision"], request_id=REQ_C)
    assert stale.value.current_revision == second["pointer_revision"]


def test_two_subjects_same_generation_id_are_isolated(tmp_path: Path):
    one = publisher(tmp_path / "one", subject="science")
    two = publisher(tmp_path / "two", subject="science")
    body_one, body_two = b"one", b"two"
    one.stage(generation("gen_same", body_one), {"note.txt": body_one})
    two.stage(generation("gen_same", body_two), {"note.txt": body_two})
    one.publish("gen_same", expected_revision="new", request_id=REQ)
    two.publish("gen_same", expected_revision="new", request_id=REQ)
    assert one.current()["generation"]["artifact_refs"][0]["sha256"] == hashlib.sha256(body_one).hexdigest()
    assert two.current()["generation"]["artifact_refs"][0]["sha256"] == hashlib.sha256(body_two).hexdigest()


def test_generation_invalid_artifact_and_pointer_corruption(tmp_path: Path):
    publish = publisher(tmp_path)
    body = b"one"
    bad = generation("gen_bad", body, name="../escape")
    with pytest.raises(Exception):
        publish.stage(bad, {"../escape": body})
    with pytest.raises(Exception):
        publish.read_generation("../../escape")

    with pytest.raises(Exception):
        publish.stage(generation("gen_one", body), {"note.txt": b"tampered"})

    body = b"valid"
    publish.stage(generation("gen_valid", body), {"note.txt": body})
    publish.publish("gen_valid", expected_revision="new", request_id=REQ_B)
    publish.pointer_path.write_text('{"schema_version":1}', encoding="utf-8")
    with pytest.raises(StorageCorruptError):
        publish.current()
    # An invalid current pointer must not fall back to an older generation.
    assert publish.pointer_path.exists()


def test_every_stage_and_publish_boundary_exposes_only_complete_generations(tmp_path: Path):
    boundaries = [
        "stage:journal",
        "stage:artifact:note.txt",
        "stage:before-manifest",
        "stage:after-manifest",
        "publish:before-move",
        "publish:after-move",
        "publish:before-pointer",
        "publish:after-pointer",
        "publish:after-journal",
    ]
    for boundary in boundaries:
        root = tmp_path / boundary.replace(":", "-")
        publish = publisher(root)
        old_body = b"old"
        publish.stage(generation("gen_old", old_body), {"note.txt": old_body})
        old = publish.publish("gen_old", expected_revision="new", request_id=REQ)

        new_body = b"new"
        if not boundary.startswith("stage:"):
            publish.stage(generation("gen_new", new_body), {"note.txt": new_body})

        def hook(name: str, wanted: str = boundary) -> None:
            if name == wanted:
                raise RuntimeError(f"injected {wanted}")

        generations._BOUNDARY_HOOK = hook
        try:
            if boundary.startswith("stage:"):
                with pytest.raises(RuntimeError):
                    publish.stage(generation("gen_new", new_body), {"note.txt": new_body})
            else:
                with pytest.raises(RuntimeError):
                    publish.publish("gen_new", expected_revision=old["pointer_revision"], request_id=REQ_B)
        finally:
            generations._BOUNDARY_HOOK = None

        # No half-generation is visible.  The old one is complete, or a fault
        # after the pointer exposes the complete new one.
        current = publish.current()
        assert current is not None
        assert current["generation"]["generation_id"] in {"gen_old", "gen_new"}
        if current["generation"]["generation_id"] == "gen_old":
            assert publish.read_generation("gen_old")["artifact_refs"][0]["size_bytes"] == 3
        else:
            assert publish.read_generation("gen_new")["artifact_refs"][0]["size_bytes"] == 3

        # Explicit recovery is safe and never moves the pointer.  A retry can
        # then publish the uncommitted generation without duplicating bytes.
        before_revision = current["pointer_revision"]
        recovered = publish.recover()
        assert recovered["ok"] is True
        after_recover = publish.current()
        assert after_recover["pointer_revision"] == before_revision
        if after_recover["generation"]["generation_id"] == "gen_old":
            publish.stage(generation("gen_new", new_body), {"note.txt": new_body})
            result = publish.publish(
                "gen_new", expected_revision=after_recover["pointer_revision"], request_id=REQ_C
            )
            assert result["generation_id"] == "gen_new"
            assert publish.current()["generation"]["generation_id"] == "gen_new"


def test_recover_removes_only_incomplete_staging_and_keeps_history(tmp_path: Path):
    publish = publisher(tmp_path)
    old_body = b"old"
    publish.stage(generation("gen_old", old_body), {"note.txt": old_body})
    publish.publish("gen_old", expected_revision="new", request_id=REQ)
    # Simulate a crashed stage: a directory with only a partial artifact.
    partial = publish.staged_dir / "gen_partial"
    partial.mkdir()
    (partial / "note.txt").write_bytes(b"partial")
    result = publish.recover()
    assert "gen_partial" in result["removed_staging"]
    assert publish.current()["generation"]["generation_id"] == "gen_old"
    assert publish.read_generation("gen_old") is not None


def test_repository_atomic_write_failure_keeps_old_and_no_receipt(tmp_path: Path, monkeypatch):
    repository = repo(tmp_path)
    first = repository.put("questions", "qst_a", question(), expected_revision=NEW_REVISION, request_id=REQ)

    def fail(*_args, **_kwargs):
        raise OSError("injected write failure")

    monkeypatch.setattr("deeptutor.subjects.json_store.atomic_write_json", fail)
    with pytest.raises(StorageIOError):
        repository.put(
            "questions", "qst_a", question("New."), expected_revision=first["revision"], request_id=REQ_B
        )
    monkeypatch.undo()
    assert repository.get("questions", "qst_a") == first["payload"]
    # The failed request left no receipt, so the same request id may be retried.
    updated = repository.put(
        "questions", "qst_a", question("New."), expected_revision=first["revision"], request_id=REQ_B
    )
    assert updated["duplicate"] is False
    assert repository.get("questions", "qst_a")["statement_parts"][0]["text"] == "New."


def test_publish_after_move_can_finish_from_complete_orphan(tmp_path: Path):
    publish = publisher(tmp_path)
    old_body = b"old"
    publish.stage(generation("gen_old", old_body), {"note.txt": old_body})
    old = publish.publish("gen_old", expected_revision="new", request_id=REQ)
    new_body = b"new"
    publish.stage(generation("gen_new", new_body), {"note.txt": new_body})

    def hook(name: str) -> None:
        if name == "publish:after-move":
            raise RuntimeError("injected")

    generations._BOUNDARY_HOOK = hook
    try:
        with pytest.raises(RuntimeError):
            publish.publish("gen_new", expected_revision=old["pointer_revision"], request_id=REQ_B)
    finally:
        generations._BOUNDARY_HOOK = None
    # The pointer still serves the complete old generation; the complete new
    # directory is an orphan.  A retry must not require re-staging.
    assert publish.current()["generation"]["generation_id"] == "gen_old"
    assert not (publish.staged_dir / "gen_new").exists()
    assert (publish.published_dir / "gen_new" / "note.txt").exists()
    result = publish.publish("gen_new", expected_revision=old["pointer_revision"], request_id=REQ_B)
    assert result["generation_id"] == "gen_new"
    assert publish.current()["generation"]["generation_id"] == "gen_new"


def test_generation_request_id_conflict(tmp_path: Path):
    publish = publisher(tmp_path)
    body = b"one"
    publish.stage(generation("gen_one", body), {"note.txt": body})
    publish.publish("gen_one", expected_revision="new", request_id=REQ)
    body_two = b"two"
    publish.stage(generation("gen_two", body_two), {"note.txt": body_two})
    with pytest.raises(RepositoryIdempotencyConflict):
        publish.publish("gen_two", expected_revision="new", request_id=REQ)
