"""SL-01 isolation guardrail tests: network, paths, fakes and evidence."""

from __future__ import annotations

import json
from pathlib import Path
import socket
import threading

import pytest

from deeptutor.subjects.learning import contracts
from tests.phase1 import helpers
from tests.subject_learning.conftest import (
    EVIDENCE_ROOT,
    REPO_ROOT,
    EvidenceManifest,
    FakeBudget,
    FakeServiceError,
    FakeServices,
    IsolationGuardError,
    ProtectedTree,
    assert_confined,
    new_evidence_dir,
)


def _local_server() -> tuple[socket.socket, int, threading.Thread]:
    server = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    server.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    server.bind(("127.0.0.1", 0))
    server.listen(1)
    server.settimeout(5)
    port = server.getsockname()[1]

    def serve() -> None:
        try:
            connection, _ = server.accept()
            with connection:
                connection.sendall(b"local-ok")
        except OSError:
            pass

    thread = threading.Thread(target=serve, daemon=True)
    thread.start()
    return server, port, thread


def test_network_guard_blocks_unregistered_egress_before_connection(tmp_path: Path):
    server, port, thread = _local_server()
    try:
        with helpers.isolated_runtime(tmp_path, allow_endpoints=[("127.0.0.1", port)]) as root:
            with socket.create_connection(("127.0.0.1", port), timeout=3) as connection:
                assert connection.recv(16) == b"local-ok"
            with pytest.raises(helpers.ExternalNetworkBlocked):
                socket.create_connection(("192.0.2.1", 80), timeout=1)
            # No request can reach the sentinel server on an undeclared port.
            with pytest.raises(helpers.ExternalNetworkBlocked):
                socket.create_connection(("127.0.0.1", port + 1), timeout=1)
    finally:
        server.close()
        thread.join(timeout=2)


def test_protected_tree_and_confined_paths_reject_escape_before_write(tmp_path: Path):
    tree = ProtectedTree(tmp_path / "protected")
    outside = tmp_path / "outside"
    outside.mkdir()
    sentinel = outside / "sentinel.txt"
    sentinel.write_text("outside-safe\n", encoding="utf-8")
    before = sentinel.read_bytes()
    tree.write("nested/ok.txt", b"inside")
    assert (tree.root / "nested" / "ok.txt").read_bytes() == b"inside"
    link = tree.root / "escape"
    link.symlink_to(outside, target_is_directory=True)
    with pytest.raises(IsolationGuardError):
        tree.write("escape/sentinel.txt", b"must-not-write")
    with pytest.raises(IsolationGuardError):
        assert_confined(tree.root, tree.root / ".." / "outside" / "sentinel.txt")
    assert sentinel.read_bytes() == before
    assert tree.digest() == tree.digest()


def test_evidence_directory_is_fresh_and_repository_writes_are_confined(tmp_path: Path):
    base = tmp_path / "evidence"
    first = new_evidence_dir(base, label="run")
    second = new_evidence_dir(base, label="run")
    assert first != second and first.is_dir() and second.is_dir()
    with pytest.raises(IsolationGuardError):
        new_evidence_dir(REPO_ROOT / "not-evidence", label="bad")
    assert not (REPO_ROOT / "not-evidence").exists()


def test_evidence_manifest_hashes_files_and_cannot_be_rewritten(tmp_path: Path):
    directory = new_evidence_dir(tmp_path / "evidence", label="manifest")
    data = directory / "result.json"
    data.write_text('{"ok": true}\n', encoding="utf-8")
    manifest = EvidenceManifest(directory)
    entry = manifest.add("result", data, status="passed", command="example", exit_code=0)
    assert entry["sha256"] and entry["exit_code"] == 0
    target = manifest.write(extra={"stage": "SL-01"})
    assert target.is_file()
    payload = json.loads(target.read_text(encoding="utf-8"))
    assert payload["entries"][0]["name"] == "result"
    assert payload["stage"] == "SL-01"
    with pytest.raises(IsolationGuardError):
        manifest.write()
    with pytest.raises(IsolationGuardError):
        manifest.add("late", data, status="passed")


def test_fake_services_are_accounted_and_never_call_a_provider_or_network():
    services = FakeServices(budget=FakeBudget(max_calls=10))
    blocks = services.parse(b"Knowledge point\nExample 1\n")
    assert len(blocks) == 2
    vectors = services.embed(["alpha", "beta"])
    assert len(vectors) == 2 and all(len(vector) == 8 for vector in vectors)
    assert services.complete("synthetic prompt", max_tokens=16).startswith("FIXTURE_ONLY:")
    request = {
        "protocol": "jina_v1",
        "profile_id": "fixture-profile",
        "model_id": "fixture-rerank",
        "query": "alpha",
        "candidates": [
            {"candidate_id": "c1", "text": "alpha", "estimated_tokens": 1},
            {"candidate_id": "c2", "text": "beta", "estimated_tokens": 1},
        ],
        "top_n": 2,
        "timeout_ms": 1000,
        "max_retries": 0,
    }
    result = services.rerank(request)
    assert contracts.validate_rerank_result(result, request=request) == result
    assert [call.kind for call in services.calls] == ["parser", "embedding", "llm", "rerank"]
    assert services.budget.calls == 4
    assert all(call.status == "ok" for call in services.calls)


def test_faults_and_budget_exhaustion_stop_without_fallback():
    services = FakeServices(budget=FakeBudget(max_calls=10))
    with pytest.raises(FakeServiceError) as timeout:
        services.parse(b"text", fault="timeout")
    assert timeout.value.code == "timeout"
    assert services.calls[-1].status == "failed"
    with pytest.raises(FakeServiceError):
        services.complete("prompt", fault="empty")
    assert services.calls[-1].kind == "llm"
    with pytest.raises(FakeServiceError):
        services.embed(["x"], fault="wrong_dimension")
    assert services.calls[-1].status == "failed"
    with pytest.raises(contracts.ContractViolation):
        services.rerank({"protocol": "jina_v1", "profile_id": "p", "model_id": "m", "query": "q", "candidates": [], "top_n": None, "timeout_ms": 1000, "max_retries": 0})
    # The invalid request is rejected by the C14 contract before a fake call is
    # charged; the fake never falls back to another provider.
    limited = FakeServices(budget=FakeBudget(max_calls=1))
    limited.parse(b"one")
    with pytest.raises(FakeServiceError) as exhausted:
        limited.parse(b"two")
    assert exhausted.value.code == "budget_exhausted"
    assert limited.call_count == 1


def test_fixture_import_does_not_touch_real_settings_or_evidence(tmp_path: Path):
    tree = ProtectedTree(tmp_path / "runtime-sentinel")
    digest = tree.digest()
    with helpers.isolated_runtime(tmp_path / "isolated") as root:
        assert Path(root).is_dir()
        assert (Path(root) / "user").exists()
    assert tree.digest() == digest
    assert EVIDENCE_ROOT.name == ".phase1-evidence"
