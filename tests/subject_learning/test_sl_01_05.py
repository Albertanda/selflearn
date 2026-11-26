"""SL-01-05 stage integration, 42-card plan audit and evidence manifest."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
import uuid

from deeptutor.subjects import store
from deeptutor.subjects.learning import contracts
from deeptutor.subjects.learning.generations import GenerationPublisher
from deeptutor.subjects.learning.legacy_projection import project_snapshot
from deeptutor.subjects.learning.repository import NEW_REVISION, LearningRepository

REPO = Path(__file__).resolve().parents[2]
PLAN = REPO / "plans" / "subject-learning-foundation" / "TASKS.json"
REQ = "44444444-4444-4444-8444-444444444444"
REQ_PUBLISH = "55555555-5555-4555-8555-555555555555"

SL01_NEW_CODE = {
    "deeptutor/subjects/learning/__init__.py",
    "deeptutor/subjects/learning/contracts.py",
    "deeptutor/subjects/learning/repository.py",
    "deeptutor/subjects/learning/generations.py",
    "deeptutor/subjects/learning/legacy_projection.py",
    "web/lib/subject-learning.ts",
    "tests/subject_learning/conftest.py",
    "tests/subject_learning/evaluate.py",
    "tests/subject_learning/test_isolation.py",
    "tests/subject_learning/test_sl_01_01.py",
    "tests/subject_learning/test_sl_01_02.py",
    "tests/subject_learning/test_sl_01_03.py",
    "tests/subject_learning/test_sl_01_04.py",
    "tests/subject_learning/test_sl_01_05.py",
    "tests/subject_learning/fixtures/manifest.json",
    "tests/subject_learning/fixtures/README.md",
    "tests/subject_learning/fixtures/corpus.json",
    "tests/subject_learning/fixtures/queries.json",
    "tests/subject_learning/fixtures/generate.py",
}
SL01_PLANNING = {
    "plans/subject-learning-foundation/REPORT_SL-01.json",
    "plans/subject-learning-foundation/HANDOFF_SL-01.md",
    "plans/subject-learning-foundation/IMPLEMENTATION_SL-01.md",
    "plans/subject-learning-foundation/CONTRACT_IMPLEMENTATION.md",
    "plans/subject-learning-foundation/BASELINE.json",
    "plans/subject-learning-foundation/STAGE_AUDIT_SL-01.md",
    "plans/subject-learning-foundation/state/SL-01/SL-01-01.json",
    "plans/subject-learning-foundation/state/SL-01/SL-01-02.json",
    "plans/subject-learning-foundation/state/SL-01/SL-01-03.json",
    "plans/subject-learning-foundation/state/SL-01/SL-01-04.json",
    "plans/subject-learning-foundation/state/SL-01/SL-01-05.json",
    "plans/subject-learning-foundation/state/SL-01/CURRENT.md",
}


def _plan() -> dict:
    return json.loads(PLAN.read_text(encoding="utf-8"))


def test_42_card_dependency_contract_and_whitelist_audit():
    plan = _plan()
    assert len(plan["stages"]) == 8
    tasks = plan["tasks"]
    assert len(tasks) == 42
    ids = [task["id"] for task in tasks]
    assert len(set(ids)) == 42
    index = {task["id"]: pos for pos, task in enumerate(tasks)}
    valid_contracts = {f"C{i:02d}" for i in range(1, 17)}
    for task in tasks:
        assert task["status"] == "planned", "worker must not rewrite the task definition"
        assert task["stage"] in {stage["id"] for stage in plan["stages"]}
        assert task["contracts"] and set(task["contracts"]).issubset(valid_contracts), task["id"]
        assert task["goal"].strip() and task["evidence"] and task["done_conditions"]
        for dependency in task["depends_on"]:
            assert dependency in index, f"{task['id']} depends on unknown {dependency}"
            assert index[dependency] < index[task["id"]], f"{task['id']} depends on a later card"
        allowed = task["allowed_changes"]
        paths = [*allowed["existing_files"], *allowed["new_files"], *allowed["test_files"], *allowed["planning_files"]]
        assert paths, task["id"]
        for raw in paths:
            path = Path(raw)
            assert not path.is_absolute() and ".." not in path.parts, f"{task['id']} escapes repository: {raw}"
        assert allowed["shared_rules"].strip()

    stages = plan["stages"]
    assert [stage["id"] for stage in stages] == [f"SL-{i:02d}" for i in range(1, 9)]
    for pos, stage in enumerate(stages[1:], start=1):
        assert stage["depends_on"], stage["id"]
        assert stages[pos - 1]["id"] in stage["depends_on"]
    sl01 = [task for task in tasks if task["stage"] == "SL-01"]
    assert [task["id"] for task in sl01] == [f"SL-01-{i:02d}" for i in range(1, 6)]
    sl01_allowed = set()
    for task in sl01:
        changes = task["allowed_changes"]
        sl01_allowed.update(changes["new_files"], changes["test_files"], changes["planning_files"])
    assert SL01_NEW_CODE.issubset(sl01_allowed), sorted(SL01_NEW_CODE - sl01_allowed)
    assert SL01_PLANNING.issubset(sl01_allowed), sorted(SL01_PLANNING - sl01_allowed)
    # No SL-01 task claims permission to modify an existing product file.
    assert all(not task["allowed_changes"]["existing_files"] for task in sl01)
    assert plan["tasks"][0]["contracts"] == [f"C{i:02d}" for i in range(1, 17)]


def test_cross_card_projection_repository_and_generation_integration(sl01_runtime, sl01_subjects, sl01_evidence_dir, sl01_evidence_manifest):
    subject_a, _subject_b = sl01_subjects
    block_text = "Example question. Answer: 3.5. A worked explanation."
    raw_snapshot = {
        "schema_version": 1,
        "subject_id": subject_a.subject_id,
        "materials": [
            {
                "material_id": "mat_integration",
                "revision": "matrev_1",
                "filename": "integration.md",
                "kind": "textbook",
                "sha256": "a" * 64,
            }
        ],
        "texts": {
            "mat_integration": {
                "material_id": "mat_integration",
                "material_revision": "matrev_1",
                "source_sha256": "a" * 64,
                "text_revision": "txt_1",
                "status": "available",
                "quality": "pass",
                "quality_signature": "quality_1",
                "origin": "auto",
                "blocks": [
                    {
                        "id": "blk_integration",
                        "text": block_text,
                        "page": 1,
                        "mapping": "exact",
                        "char_range": {"start": 0, "end": len(block_text), "unit": "codepoint"},
                    }
                ],
            }
        },
        "knowledge_points": [
            {"id": "legacy-kp", "name": "Integration concept", "path": "ch1", "source": "manual"}
        ],
        "study_index": {"revision": "idx_1", "questions": []},
        "question_links": {"schema_version": 1, "revision": "ql_1", "links": []},
    }
    projection = project_snapshot(raw_snapshot)
    concept = projection["concepts"][0]["concept"]
    assert contracts.validate_concept(concept) == concept

    paths = store.current_subject_paths()
    repository = LearningRepository.for_path_service(paths, owner_scope="fixture-user", subject_id=subject_a.subject_id)
    created = repository.put("concepts", concept["id"], concept, expected_revision=NEW_REVISION, request_id=REQ)
    assert created["duplicate"] is False
    assert repository.get("concepts", concept["id"]) == created["payload"]

    publisher = GenerationPublisher.for_path_service(paths, owner_scope="fixture-user", subject_id=subject_a.subject_id)
    artifact = b"synthetic-index-artifact"
    generation = {
        "generation_id": "gen_integration",
        "subject_revision": "subrev_1",
        "effective_text_manifest": {"mat_integration": "txt_1"},
        "index_signature": "idx_sig_1",
        "eligible_units": ["blk_integration"],
        "omitted_units": [],
        "artifact_refs": [{"name": "index.bin", "sha256": hashlib.sha256(artifact).hexdigest(), "size_bytes": len(artifact)}],
        "created_at": "2026-11-04T00:00:00Z",
    }
    publisher.stage(generation, {"index.bin": artifact})
    published = publisher.publish("gen_integration", expected_revision="new", request_id=REQ_PUBLISH)
    current = publisher.current()
    assert published["generation_id"] == "gen_integration"
    assert current is not None and current["generation"]["generation_id"] == "gen_integration"

    record = sl01_evidence_dir / "integration.json"
    record.write_text(
        json.dumps(
            {
                "subject_id": subject_a.subject_id,
                "projection_revision": projection["projection_revision"],
                "concept_id": concept["id"],
                "repository_revision": created["revision"],
                "generation_id": current["generation"]["generation_id"],
                "pointer_revision": current["pointer_revision"],
                "read_only_legacy": projection["read_only"],
            },
            ensure_ascii=False,
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )
    entry = sl01_evidence_manifest.add("integration", record, status="passed", command="test_cross_card_projection_repository_and_generation_integration", exit_code=0)
    assert entry["sha256"]
    manifest = sl01_evidence_manifest.write(
        extra={
            "stage": "SL-01",
            "card": "SL-01-05",
            "phase_test_selection": [
                "tests/subject_learning/test_sl_01_01.py",
                "tests/subject_learning/test_sl_01_02.py",
                "tests/subject_learning/test_sl_01_03.py",
                "tests/subject_learning/test_sl_01_04.py",
                "tests/subject_learning/test_isolation.py",
                "tests/subject_learning/test_sl_01_05.py",
            ],
            "old_regression_selection": [
                "tests/subject_workbench/test_contracts.py",
                "tests/subject_workbench/test_doc_state.py",
                "tests/subject_workbench/test_study_consumers.py",
                "tests/subject_workbench/test_question_links.py",
                "tests/services/config/test_embedding_runtime.py",
            ],
            "product_behavior_changed": False,
            "real_data_used": False,
            "real_model_called": False,
        }
    )
    assert manifest.is_file()


def test_no_ui_or_product_endpoint_file_is_part_of_sl01():
    code_files = sorted(SL01_NEW_CODE)
    for path in code_files:
        assert not path.startswith("web/app/")
        assert not path.startswith("web/components/")
        assert not path.startswith("deeptutor/api/")
        assert not path.startswith("deeptutor/services/")
    # SL-01's mirror was initially unused. SL-04 explicitly integrates the
    # course tree/material semantics into the subject page and material editor;
    # SL-05 uses the course types in the wrongbook resolver. Those named files
    # are the only allowed consumers, so a new accidental import outside that
    # surface still fails this historical guard.
    sl04_consumers = {
        "web/app/(workspace)/subjects/[id]/page.tsx",
        "web/components/subjects/learning/CourseOutline.tsx",
        "web/components/subjects/materials/MaterialItemEditor.tsx",
        "web/components/subjects/materials/MaterialPresentationEditor.tsx",
        "web/components/subjects/materials/MaterialProjectRow.tsx",
        "web/components/subjects/materials/MaterialRow.tsx",
        "web/components/subjects/materials/MaterialUploadDialog.tsx",
        "web/components/subjects/materials/MaterialsWorkbench.tsx",
    }
    sl05_consumers = {
        "web/components/subjects/wrongbook/WrongBookQuestionLink.tsx",
    }
    sl06_consumers = {
        "web/components/subjects/learning/SubjectSearch.tsx",
    }
    for root in ("web/app", "web/components"):
        for candidate in (REPO / root).rglob("*"):
            if candidate.is_file() and candidate.suffix in {".ts", ".tsx"}:
                relative = candidate.relative_to(REPO).as_posix()
                if relative in sl04_consumers or relative in sl05_consumers or relative in sl06_consumers:
                    continue
                text = candidate.read_text(encoding="utf-8", errors="ignore")
                assert "subject-learning" not in text, f"unexpected UI import in {candidate}"
