"""Coordinator checks of faithful source parts and interrupted publication."""
import json
import subprocess
import sys
import uuid

import pytest

from deeptutor.subjects import material_catalog, material_text
from deeptutor.subjects.learning import (
    concepts,
    publication_transactions,
    question_assets,
    questions,
)
from deeptutor.subjects.workbench_errors import WorkbenchError
from tests.phase1 import helpers
from tests.subject_learning.test_sl_05_03 import _blocks, _question


@pytest.fixture
def subject(tmp_path):
    with helpers.isolated_runtime(tmp_path) as root:
        yield helpers.make_subject(root, "publication acceptance")


def test_code_indentation_cannot_be_rewritten_under_a_true_quote(subject):
    path = subject.root / "materials" / "textbook" / "code.txt"
    path.parent.mkdir(parents=True, exist_ok=True)
    text = "if enabled:\n    charge()\nfinish()"
    path.write_text(text)
    record = next(row for row in material_catalog.effective_materials(subject.subject_id)[0] if row["filename"] == "code.txt")
    block = material_text.resolve_material_text(subject.subject_id, record["material_id"], record=record)["blocks"][0]
    ref = {"material_id": record["material_id"], "block_id": block["id"], "quote": block["text"]}
    raw = {"material_id": record["material_id"], "source_refs": [ref],
           "statement_parts": [{"id": "code", "kind": "code", "text": block["text"].replace("    charge()", "charge()"),
                                "source_refs": [ref], "completeness": "complete"}]}
    with pytest.raises(WorkbenchError):
        questions.normalize_question_input(subject.subject_id, raw)


def test_question_material_must_own_a_source_ref(subject):
    record, blocks = _blocks(subject)
    raw = _question(record, blocks)
    raw["material_id"] = "mat_" + "f" * 32
    with pytest.raises(WorkbenchError):
        questions.normalize_question_input(subject.subject_id, raw)


def test_answer_elsewhere_in_material_is_not_this_questions_source_answer(subject):
    record, blocks = _blocks(subject)
    raw = _question(record, blocks, answer=None)
    raw["source_refs"] = raw["source_refs"][:1]
    raw["conditions"] = []
    raw["subquestions"] = []
    raw["source_answer"] = "解：x=1。"
    with pytest.raises(WorkbenchError):
        questions.normalize_question_input(subject.subject_id, raw)


def test_interrupted_publication_is_read_only_until_startup_recovery(subject):
    old = concepts._empty_state()
    target = subject.root / "knowledge_points.json"
    target.write_text("[]")
    state = subject.root / "learning/sl05_knowledge.json"
    state.parent.mkdir(exist_ok=True)
    state.write_text(json.dumps(old))
    script = """
import os,sys
from pathlib import Path
from deeptutor.subjects import json_store
from deeptutor.subjects.learning import publication_transactions as tx
root=Path(sys.argv[1]);sid=sys.argv[2]
tx.store.subject_dir=lambda requested: root if requested == sid else (_ for _ in ()).throw(ValueError())
with json_store.json_transaction(root):
    with tx.transaction(sid):
        json_store.atomic_write_list(tx._path(sid, "knowledge_points.json"), [{"partial": True}])
        os._exit(29)
"""
    done = subprocess.run([sys.executable, "-c", script, str(subject.root), subject.subject_id], check=False, timeout=60)
    assert done.returncode == 29
    before = {p: p.read_bytes() for p in subject.root.rglob("*") if p.is_file()}
    with pytest.raises(WorkbenchError):
        publication_transactions.assert_readable(subject.subject_id)
    assert before == {p: p.read_bytes() for p in subject.root.rglob("*") if p.is_file()}
    assert publication_transactions.recover_all_visible_workspaces() == 1
    assert target.read_text().strip() == "[]"
    assert json.loads(state.read_text()) == old


def _image_question(subject, *, unrelated_block=False):
    from PIL import Image

    from deeptutor.services.parsing import recognition_contracts
    from deeptutor.subjects import document_state, json_store
    from tests.subject_workbench.test_doc_api import _image_candidate
    from tests.subject_workbench.test_doc_recognition import _adopt

    path = subject.root / "materials" / "textbook" / "problem.png"
    path.parent.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", (24, 24), "white").save(path)
    record = next(row for row in material_catalog.effective_materials(subject.subject_id)[0] if row["filename"] == "problem.png")
    document, asset = _image_candidate(subject, record["material_id"])
    document.update(quality="pass", review="confirmed")
    document["blocks"][0]["review"] = "confirmed"
    if unrelated_block:
        document["blocks"].append({**document["blocks"][0], "block_id": "other_text", "order": 1,
                                   "kind": "text", "text": "UNRELATED TEXT", "asset_ids": []})
    document["artifact_sha256"] = recognition_contracts.artifact_digest(document)
    directory = document_state.revision_dir(subject.subject_id, record["material_id"], document["parse_revision"])
    json_store.atomic_write_object(directory / document_state.DOCUMENT_NAME, document)
    json_store.atomic_write_object(directory / document_state.MANIFEST_NAME, document_state.seal_manifest(document))
    _adopt(subject, record["material_id"], document["parse_revision"])
    effective = material_text.resolve_material_text(subject.subject_id, record["material_id"], record=record)
    block = effective["blocks"][1 if unrelated_block else 0]
    ref = {"material_id": record["material_id"], "block_id": block["id"], "quote": block["text"]}
    raw = {"material_id": record["material_id"], "source_refs": [ref],
           "statement_parts": [{"id": "diagram", "kind": "image", "text": block["text"],
                                "asset_ref": asset,
                                "source_refs": [ref], "completeness": "complete"}]}
    return raw, document_state.asset_path(subject.subject_id, record["material_id"], document["parse_revision"], asset)


def test_missing_image_cannot_be_claimed_complete(subject):
    record, blocks = _blocks(subject)
    raw = _question(record, blocks)
    raw["statement_parts"][0].update(kind="image", asset_ref="asset_missing")
    with pytest.raises(WorkbenchError):
        questions.normalize_question_input(subject.subject_id, raw)


def test_current_cited_image_is_served_and_unrelated_asset_is_not(subject):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from deeptutor.api.routers import subject_learning

    raw, source = _image_question(subject)
    created = questions.apply_commands(subject.subject_id, request_id=str(uuid.uuid4()),
                                      expected_revision=concepts.read_state(subject.subject_id)["revision"],
                                      commands=[{"action": "create", "question": raw}])
    question = created["results"][0]["question"]
    asset = raw["statement_parts"][0]["asset_ref"]
    assert question_assets.response(subject.subject_id, question["id"], asset)[0] == source
    app = FastAPI()
    app.include_router(subject_learning.router, prefix="/api/v1/subjects")
    base = f"/api/v1/subjects/{subject.subject_id}/learning/questions/{question['id']}/assets"
    with TestClient(app) as client:
        response = client.get(f"{base}/{asset}")
        assert response.status_code == 200, response.text
        assert response.content == source.read_bytes()
        assert response.headers["content-type"] == "image/png"
        assert response.headers["cache-control"] == "private, no-store"
        assert client.get(f"{base}/asset_unrelated").status_code >= 400


def test_image_content_change_invalidates_its_access(subject):
    raw, source = _image_question(subject)
    payload, _units = questions.normalize_question_input(subject.subject_id, raw)
    source.write_bytes(b"not the original image")
    with pytest.raises(WorkbenchError):
        question_assets.resolve_part(subject.subject_id, payload["statement_parts"][0])


def test_another_block_cannot_borrow_a_diagram_from_the_same_document(subject):
    raw, _source = _image_question(subject, unrelated_block=True)
    with pytest.raises(WorkbenchError):
        questions.normalize_question_input(subject.subject_id, raw)
