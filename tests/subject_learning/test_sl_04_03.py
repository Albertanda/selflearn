"""SL-04-03: authenticated structure/semantics commands and atomic batches."""

from __future__ import annotations

from contextlib import contextmanager
import json
from pathlib import Path
import uuid

from fastapi import FastAPI
from fastapi.testclient import TestClient
import pytest

from deeptutor.subjects import uploads
from deeptutor.subjects.learning import material_semantics
from tests.phase1 import helpers
from tests.subject_workbench.test_mat1_presentation import _release, _upload


@contextmanager
def _client():
    from deeptutor.api.routers import subject_learning, subject_workbench, subjects

    app = FastAPI()
    app.include_router(subjects.router, prefix="/api/v1/subjects")
    app.include_router(subject_workbench.router, prefix="/api/v1/subjects")
    app.include_router(subject_learning.router, prefix="/api/v1/subjects")
    with TestClient(app, raise_server_exceptions=False) as client:
        yield client


@pytest.fixture(autouse=True)
def _reset_uploads():
    uploads.reset_registry_for_tests()
    yield
    uploads.reset_registry_for_tests()


@pytest.fixture
def runtime(tmp_path: Path):
    with helpers.isolated_runtime(tmp_path) as root:
        yield root


@pytest.fixture
def subject(runtime: Path):
    return helpers.make_subject(runtime, "SL04接口科目")


@pytest.fixture
def client(runtime: Path):
    with _client() as value:
        yield value


@pytest.fixture
def no_worker(monkeypatch):
    calls = []
    monkeypatch.setattr("deeptutor.subjects.material_mutations._schedule_worker", lambda *args: calls.append(args))
    return calls


def _material(client, subject, name: str = "接口.txt") -> str:
    response = _upload(client, subject, [(name, b"api body", "text/plain")], kind="textbook")
    assert response.status_code == 202, response.text
    _release(subject)
    return response.json()["materials"][0]["material_id"]


def _create_node(client, subject, title: str = "API章", parent=None):
    base = f"/api/v1/subjects/{subject.subject_id}/learning"
    tree = client.get(f"{base}/course").json()
    response = client.post(
        f"{base}/course/commands",
        json={
            "request_id": str(uuid.uuid4()),
            "expected_revision": tree["revision"],
            "commands": [{"action": "create", "parent_id": parent, "title": title, "node_kind": "chapter"}],
        },
    )
    assert response.status_code == 200, response.text
    return response.json()


def test_empty_structure_get_is_read_only(client, subject):
    path = subject.root / "learning" / "course_structure.json"
    before = sorted(p.relative_to(subject.root).as_posix() for p in subject.root.rglob("*") if p.is_file())
    response = client.get(f"/api/v1/subjects/{subject.subject_id}/learning/structure")
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["course"]["revision"] == "tree_empty"
    assert body["course"]["nodes"] == []
    assert body["semantics"]["revision"] == "mlm_empty"
    after = sorted(p.relative_to(subject.root).as_posix() for p in subject.root.rglob("*") if p.is_file())
    assert before == after
    assert not path.exists()


def test_course_api_expected_revision_idempotency_and_cycle(client, subject):
    first = _create_node(client, subject, "第一章")
    node_id = first["nodes"][0]["id"]
    base = f"/api/v1/subjects/{subject.subject_id}/learning/course/commands"
    request_id = str(uuid.uuid4())
    payload = {
        "request_id": request_id,
        "expected_revision": first["revision"],
        "commands": [{"action": "create", "parent_id": node_id, "title": "1.1", "node_kind": "section"}],
    }
    created = client.post(base, json=payload)
    assert created.status_code == 200, created.text
    replay = client.post(base, json=payload)
    assert replay.status_code == 200
    assert replay.json()["duplicate"] is True
    stale = client.post(
        base,
        json={**payload, "request_id": str(uuid.uuid4())},
    )
    assert stale.status_code == 409, stale.text
    assert stale.json()["error"]["code"] == "workbench_revision_conflict"
    # The stale request did not write.
    tree = client.get(f"/api/v1/subjects/{subject.subject_id}/learning/course").json()
    assert tree["revision"] == created.json()["revision"]


def test_semantics_api_role_and_batch_atomicity(client, subject, no_worker):
    material_id = _material(client, subject)
    base = f"/api/v1/subjects/{subject.subject_id}/learning"
    semantics = client.get(f"{base}/material-semantics").json()
    assert not (subject.root / material_semantics.META_FILE).exists()
    role = client.post(
        f"{base}/material-semantics/commands",
        json={
            "request_id": str(uuid.uuid4()),
            "expected_revision": semantics["revision"],
            "commands": [{"action": "set_role", "material_id": material_id, "role": "primary"}],
        },
    )
    assert role.status_code == 200, role.text
    assert role.json()["materials"][material_id]["role"] == "primary"
    listed = client.get(f"/api/v1/subjects/{subject.subject_id}/materials").json()
    row = next(item for item in listed["items"] if item["material_id"] == material_id)
    assert row["learning"]["role"] == "primary"
    before = client.get(f"{base}/material-semantics").json()
    bad = client.post(
        f"{base}/material-semantics/commands",
        json={
            "request_id": str(uuid.uuid4()),
            "expected_revision": before["revision"],
            "commands": [
                {"action": "set_role", "material_id": material_id, "role": "reference"},
                {"action": "set_bindings", "material_id": material_id, "bindings": [{"course_node_id": "cnd_bad", "source_scope": {"kind": "whole"}}]},
            ],
        },
    )
    assert bad.status_code == 400, bad.text
    after = client.get(f"{base}/material-semantics").json()
    assert after["revision"] == before["revision"]
    assert after["materials"][material_id]["role"] == "primary"


def test_semantics_rejects_cross_subject_node_and_wrong_request_replay(client, subject, runtime):
    other = helpers.make_subject(runtime, "SL04接口科目B")
    node = _create_node(client, subject, "仅本科目")["nodes"][0]["id"]
    material_id = _material(client, subject)
    base = f"/api/v1/subjects/{other.subject_id}/learning"
    semantics = client.get(f"{base}/material-semantics").json()
    assert material_id not in semantics["materials"]
    assert all(row["material_id"] != material_id for row in semantics["materials"].values())
    # A node id from another subject is indistinguishable from a missing node.
    response = client.post(
        f"{base}/material-semantics/commands",
        json={
            "request_id": str(uuid.uuid4()),
            "expected_revision": semantics["revision"],
            "commands": [{
                "action": "set_bindings",
                "material_id": material_id,
                "bindings": [{"course_node_id": node, "source_scope": {"kind": "whole"}}],
            }],
        },
    )
    assert response.status_code in (400, 404), response.text
    assert not (other.root / material_semantics.META_FILE).exists()


def test_role_order_node_operations_do_not_schedule_workers(client, subject, no_worker):
    material_id = _material(client, subject)
    no_worker.clear()
    node = _create_node(client, subject)["nodes"][0]["id"]
    base = f"/api/v1/subjects/{subject.subject_id}/learning"
    semantics = client.get(f"{base}/material-semantics").json()
    response = client.post(
        f"{base}/material-semantics/commands",
        json={
            "request_id": str(uuid.uuid4()),
            "expected_revision": semantics["revision"],
            "commands": [
                {"action": "set_role", "material_id": material_id, "role": "reference"},
                {"action": "set_bindings", "material_id": material_id, "bindings": [{"course_node_id": node, "source_scope": {"kind": "whole"}}]},
            ],
        },
    )
    assert response.status_code == 200, response.text
    assert no_worker == []
    tree = client.get(f"{base}/course").json()
    move = client.post(
        f"{base}/course/commands",
        json={
            "request_id": str(uuid.uuid4()),
            "expected_revision": tree["revision"],
            "commands": [{"action": "update", "node_id": node, "title": "改名"}],
        },
    )
    assert move.status_code == 200, move.text
    assert no_worker == []
    assert (subject.root / "materials" / "textbook" / "接口.txt").exists()


def test_upload_then_semantics_retry_keeps_uploaded_file(client, subject, no_worker):
    material_id = _material(client, subject, "两步上传.txt")
    no_worker.clear()
    base = f"/api/v1/subjects/{subject.subject_id}/learning"
    semantics = client.get(f"{base}/material-semantics").json()
    request_id = str(uuid.uuid4())
    invalid = client.post(
        f"{base}/material-semantics/commands",
        json={
            "request_id": request_id,
            "expected_revision": semantics["revision"],
            "commands": [{
                "action": "set_bindings",
                "material_id": material_id,
                "bindings": [{"course_node_id": "cnd_missing", "source_scope": {"kind": "whole"}}],
            }],
        },
    )
    assert invalid.status_code == 400
    source = subject.root / "materials" / "textbook" / "两步上传.txt"
    assert source.exists()
    # Retry the semantic step only, with a fresh request id after fixing the
    # target node; no second upload is made.
    node = _create_node(client, subject, "两步章")["nodes"][0]["id"]
    current = client.get(f"{base}/material-semantics").json()
    retried = client.post(
        f"{base}/material-semantics/commands",
        json={
            "request_id": str(uuid.uuid4()),
            "expected_revision": current["revision"],
            "commands": [
                {"action": "set_role", "material_id": material_id, "role": "primary"},
                {"action": "set_bindings", "material_id": material_id, "bindings": [{"course_node_id": node, "source_scope": {"kind": "whole"}}]},
            ],
        },
    )
    assert retried.status_code == 200, retried.text
    assert retried.json()["materials"][material_id]["role"] == "primary"
    assert source.exists()
    assert no_worker == []
