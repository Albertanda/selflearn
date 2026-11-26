"""SL-05-01: canonical concept identity, merge/split, redirects and legacy map."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import uuid

import pytest

from deeptutor.subjects import material_catalog, material_text
from deeptutor.subjects.learning import concepts
from deeptutor.subjects.learning.repository import RepositoryRevisionConflict
from deeptutor.subjects.workbench_errors import WorkbenchCode, WorkbenchError
from tests.phase1 import helpers


@pytest.fixture
def runtime(tmp_path: Path):
    with helpers.isolated_runtime(tmp_path) as root:
        yield root


@pytest.fixture
def subject(runtime: Path):
    return helpers.make_subject(runtime, "SL05概念科目")


@pytest.fixture
def subject_b(runtime: Path):
    return helpers.make_subject(runtime, "SL05概念科目B")


def _source(subject, name: str = "concept.txt", text: str = "边界条件与初始条件不同。\nA 是 B 的基础。"):
    path = subject.root / "materials" / "textbook" / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    rows, _revision, _legacy = material_catalog.effective_materials(subject.subject_id)
    record = next(row for row in rows if row["filename"] == name)
    projection = material_text.resolve_material_text(subject.subject_id, record["material_id"], record=record)
    return record, projection


def _evidence(record, block, quote):
    return {"material_id": record["material_id"], "block_id": block["id"], "quote": quote}


def _create(subject, name, *, evidence=None, aliases=None):
    current = concepts.read_concepts(subject.subject_id)["revision"]
    return concepts.apply_commands(
        subject.subject_id,
        request_id=str(uuid.uuid4()),
        expected_revision=current,
        commands=[
            {
                "action": "create",
                "display_name": name,
                "kind": "concept",
                "evidence": evidence or [],
                "aliases": aliases or [],
            }
        ],
    )


def test_source_mention_is_separate_and_ai_name_cannot_masquerade_as_quote(subject):
    record, projection = _source(subject)
    block = projection["blocks"][0]
    quote = "边界条件与初始条件不同。"
    created = _create(
        subject,
        "两类定解条件",
        evidence=[_evidence(record, block, quote)],
        aliases=[
            {"literal": "边界条件", "language": "zh-CN", "origin": "source_explicit", "evidence": [_evidence(record, block, quote)], "review_state": "confirmed"},
            {"literal": "定解条件", "language": "zh-CN", "origin": "ai_inferred", "evidence": [], "review_state": "proposed"},
        ],
    )
    concept = next(row for row in created["concepts"] if row["display_name"] == "两类定解条件")
    assert concept["display_name"] == "两类定解条件"
    assert concept["source_mentions"][0]["literal"] == "边界条件"
    assert concept["source_mentions"][0]["language"] == "zh-CN"
    assert concept["source_mentions"][0]["source_refs"][0]["quote"] == quote
    inferred = next(row for row in concept["aliases"] if row["literal"] == "定解条件")
    assert inferred["origin"] == "ai_inferred"
    assert inferred["evidence"] == []

    # A source_explicit alias must be present in its quote; a model name alone
    # is not allowed to become a quote.
    with pytest.raises(WorkbenchError):
        _create(
            subject,
            "伪造概念",
            aliases=[{"literal": "不存在的原文", "language": "zh-CN", "origin": "source_explicit", "evidence": [_evidence(record, block, quote)], "review_state": "confirmed"}],
        )


def test_merge_keeps_old_id_redirect_and_undo_restores_both(subject):
    first = _create(subject, "边界条件")
    second = _create(subject, "初始条件")
    a = next(row["id"] for row in first["concepts"] if row["display_name"] == "边界条件")
    b = next(row["id"] for row in second["concepts"] if row["display_name"] == "初始条件")
    merged = concepts.apply_commands(
        subject.subject_id,
        request_id=str(uuid.uuid4()),
        expected_revision=second["revision"],
        commands=[{"action": "merge", "source_ids": [a, b], "target_id": a, "display_name": "定解条件"}],
    )
    assert len(merged["concepts"]) == 1
    target = merged["concepts"][0]
    assert target["id"] == a and target["display_name"] == "定解条件"
    assert concepts.get_concept(subject.subject_id, b)["concept"]["canonical_id"] == a
    redirected = concepts.read_concepts(subject.subject_id, include_redirects=True)
    assert {row["status"] for row in redirected["concepts"]} == {"active", "merged"}

    operation_id = merged["results"][0]["operation_id"]
    undone = concepts.undo(subject.subject_id, operation_id, request_id=str(uuid.uuid4()), expected_revision=merged["revision"])
    assert len(undone["concepts"]) == 2
    assert concepts.get_concept(subject.subject_id, b)["concept"]["display_name"] == "初始条件"
    # Old ids and evidence survived the whole round trip.
    assert concepts.get_concept(subject.subject_id, a)["concept"]["status"] == "active"


def test_merge_replay_is_idempotent_and_different_payload_conflicts(subject):
    first = _create(subject, "甲")
    second = _create(subject, "乙")
    a = next(row["id"] for row in first["concepts"] if row["display_name"] == "甲")
    b = next(row["id"] for row in second["concepts"] if row["display_name"] == "乙")
    request_id = str(uuid.uuid4())
    commands = [{"action": "merge", "source_ids": [a, b], "target_id": a}]
    one = concepts.apply_commands(subject.subject_id, request_id=request_id, expected_revision=second["revision"], commands=commands)
    two = concepts.apply_commands(subject.subject_id, request_id=request_id, expected_revision=second["revision"], commands=commands)
    assert two["duplicate"] is True
    assert two["revision"] == one["revision"]
    with pytest.raises(Exception):
        concepts.apply_commands(
            subject.subject_id,
            request_id=request_id,
            expected_revision=one["revision"],
            commands=[{"action": "create", "display_name": "丙"}],
        )


def test_split_is_ambiguous_until_choice_and_undo_removes_new_targets(subject):
    created = _create(subject, "定解条件")
    source_id = created["concepts"][0]["id"]
    split = concepts.apply_commands(
        subject.subject_id,
        request_id=str(uuid.uuid4()),
        expected_revision=created["revision"],
        commands=[{
            "action": "split",
            "concept_id": source_id,
            "targets": [
                {"display_name": "边界条件", "kind": "concept"},
                {"display_name": "初始条件", "kind": "concept"},
            ],
        }],
    )
    assert len(split["concepts"]) == 2
    resolution = concepts.resolve_concept(concepts.read_state(subject.subject_id), source_id)
    assert resolution["status"] == "ambiguous"
    assert len(resolution["choices"]) == 2
    with pytest.raises(WorkbenchError) as error:
        concepts.get_concept(subject.subject_id, source_id)
    assert error.value.code == WorkbenchCode.CONCEPT_AMBIGUOUS

    operation_id = split["results"][0]["operation_id"]
    undone = concepts.undo(subject.subject_id, operation_id, request_id=str(uuid.uuid4()), expected_revision=split["revision"])
    assert len(undone["concepts"]) == 1
    assert concepts.get_concept(subject.subject_id, source_id)["concept"]["display_name"] == "定解条件"


def test_legacy_name_match_is_only_candidate_and_unmapped_is_explicit(subject):
    one = _create(subject, "边界条件")
    two = _create(subject, "初始条件")
    imported = concepts.apply_commands(
        subject.subject_id,
        request_id=str(uuid.uuid4()),
        expected_revision=two["revision"],
        commands=[{
            "action": "import_legacy",
            "points": [
                {"id": "legacy-one", "name": "边界条件"},
                {"id": "legacy-none", "name": "没有对应"},
            ],
        }],
    )
    assert imported["results"][0]["mapped"] == 0
    assert imported["results"][0]["candidate"] == 1
    assert imported["results"][0]["legacy_unmapped"] == 1
    state = concepts.read_state(subject.subject_id)
    assert state["legacy"]["legacy-one"]["status"] == "candidate"
    assert state["legacy"]["legacy-none"]["status"] == "legacy_unmapped"
    # A name-only legacy record is not silently attached to the new concept.
    assert state["legacy"]["legacy-one"]["concept_id"] == one["concepts"][0]["id"]
    assert state["concepts"][one["concepts"][0]["id"]]["legacy_ids"] == []

    confirmed = concepts.apply_commands(
        subject.subject_id,
        request_id=str(uuid.uuid4()),
        expected_revision=imported["revision"],
        commands=[{"action": "confirm_legacy", "legacy_id": "legacy-one", "concept_id": one["concepts"][0]["id"]}],
    )
    assert confirmed["results"][0]["status"] == "mapped"
    state = concepts.read_state(subject.subject_id)
    assert state["legacy"]["legacy-one"]["status"] == "mapped"
    assert state["concepts"][one["concepts"][0]["id"]]["legacy_ids"] == ["legacy-one"]


def test_duplicate_legacy_names_remain_unmapped_not_guessed(subject):
    first = _create(subject, "同名甲")
    concepts.apply_commands(
        subject.subject_id,
        request_id=str(uuid.uuid4()),
        expected_revision=first["revision"],
        commands=[{"action": "create", "display_name": "同名甲", "kind": "concept"}],
    )
    current = concepts.read_concepts(subject.subject_id)["revision"]
    imported = concepts.apply_commands(
        subject.subject_id,
        request_id=str(uuid.uuid4()),
        expected_revision=current,
        commands=[{"action": "import_legacy", "points": [{"id": "legacy-amb", "name": "同名甲"}]}],
    )
    assert imported["results"][0]["legacy_unmapped"] == 1
    state = concepts.read_state(subject.subject_id)
    assert state["legacy"]["legacy-amb"]["status"] == "legacy_unmapped"
    assert state["legacy"]["legacy-amb"]["candidate_ids"]


def test_cross_subject_same_name_never_shares_identity_and_reads_do_not_write(subject, subject_b):
    one = _create(subject, "同名概念")
    other = _create(subject_b, "同名概念")
    assert one["concepts"][0]["id"] != other["concepts"][0]["id"]
    path = subject.root / concepts.STATE_FILE
    before = path.read_bytes()
    first = concepts.read_concepts(subject.subject_id)
    second = concepts.read_concepts(subject.subject_id)
    assert first == second
    assert path.read_bytes() == before
    assert concepts.read_concepts(subject_b.subject_id)["count"] == 1


def test_redirect_cycle_and_depth_are_reported_without_hanging(subject):
    created = _create(subject, "链起点")
    current_id = created["concepts"][0]["id"]
    revision = created["revision"]
    for index in range(9):
        target = concepts.apply_commands(
            subject.subject_id,
            request_id=str(uuid.uuid4()),
            expected_revision=revision,
            commands=[{"action": "create", "display_name": f"链{index}"}],
        )
        target_id = target["concepts"][-1]["id"]
        merged = concepts.apply_commands(
            subject.subject_id,
            request_id=str(uuid.uuid4()),
            expected_revision=target["revision"],
            commands=[{"action": "merge", "source_ids": [current_id], "target_id": target_id}],
        )
        current_id = target_id
        revision = merged["revision"]
    resolution = concepts.resolve_concept(concepts.read_state(subject.subject_id), created["concepts"][0]["id"])
    assert resolution["status"] == "conflict"
    assert resolution["reason"] == "redirect_cycle_or_depth"


def test_concurrent_merge_one_wins_one_revision_conflict(subject):
    first = _create(subject, "并发甲")
    second = _create(subject, "并发乙")
    third = _create(subject, "并发丙")
    a = next(row["id"] for row in first["concepts"] if row["display_name"] == "并发甲")
    b = next(row["id"] for row in second["concepts"] if row["display_name"] == "并发乙")
    c = next(row["id"] for row in third["concepts"] if row["display_name"] == "并发丙")
    before = third["revision"]
    outcomes: list[str] = []

    def merge(source: str) -> None:
        try:
            concepts.apply_commands(
                subject.subject_id,
                request_id=str(uuid.uuid4()),
                expected_revision=before,
                commands=[{"action": "merge", "source_ids": [source], "target_id": a}],
            )
            outcomes.append(source)
        except RepositoryRevisionConflict:
            outcomes.append("conflict")

    with ThreadPoolExecutor(max_workers=2) as pool:
        list(pool.map(merge, [b, c]))
    assert outcomes.count("conflict") == 1
    assert len(concepts.read_concepts(subject.subject_id)["concepts"]) == 2
