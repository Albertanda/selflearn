"""Republishing an extraction must respect human identity decisions."""
import copy
import uuid

import pytest

from deeptutor.subjects import material_catalog, material_text, source_anchors
from deeptutor.subjects.learning import concepts, extraction, relations
from deeptutor.subjects.workbench_errors import WorkbenchError
from tests.subject_learning.test_sl_05_04 import _fixture, _index, runtime
from tests.subject_learning.test_sl_05_04 import subject as _subject_fixture

subject = _subject_fixture


def command(sid, commands):
    return concepts.apply_commands(sid, request_id=str(uuid.uuid4()), expected_revision=concepts.read_state(sid)["revision"], commands=commands)


def republish(subject, index):
    updated = copy.deepcopy(index)
    updated["revision"] = "studyrev_second"
    updated["concepts"][0]["name"] = "变化后的提取名称"
    return extraction.publish_index(subject.subject_id, updated)


def test_republish_after_merge_preserves_redirect_and_manual_fields(subject):
    record, block, _ = _fixture(subject)
    index = _index(subject, record, block)
    extraction.publish_index(subject.subject_id, index)
    state = concepts.read_state(subject.subject_id)
    original = state["source_publication"]["concept_map"]["kp_old"]
    command(subject.subject_id, [{"action": "create", "concept_id": "con_manual", "display_name": "人工名称", "aliases": [{"literal": "旧别名", "language": "und", "origin": "ai_inferred", "review_state": "rejected", "evidence": []}]}])
    command(subject.subject_id, [{"action": "merge", "source_ids": [original], "target_id": "con_manual"}])
    before = concepts.read_state(subject.subject_id)
    result = republish(subject, index)
    after = concepts.read_state(subject.subject_id)
    assert result["concepts"] == 0
    assert set(after["concepts"]) == set(before["concepts"])
    assert after["source_publication"]["concept_map"]["kp_old"] == original
    assert concepts.resolve_concept(after, original)["canonical_id"] == "con_manual"
    assert after["concepts"]["con_manual"]["payload"] == before["concepts"]["con_manual"]["payload"]
    assert any(a["literal"] == "旧别名" and a["review_state"] == "rejected" for a in after["concepts"]["con_manual"]["payload"]["aliases"])


def test_republish_after_split_keeps_choices_and_does_not_attach_relation(subject):
    record, block, _ = _fixture(subject)
    index = _index(subject, record, block)
    extraction.publish_index(subject.subject_id, index)
    original = concepts.read_state(subject.subject_id)["source_publication"]["concept_map"]["kp_old"]
    split = command(subject.subject_id, [{"action": "split", "concept_id": original, "targets": [{"display_name": "分支一"}, {"display_name": "分支二"}]}])
    choices = set(split["results"][0]["target_ids"])
    before = concepts.read_state(subject.subject_id)
    result = republish(subject, index)
    after = concepts.read_state(subject.subject_id)
    assert result["concepts"] == 0
    assert set(after["concepts"]) == set(before["concepts"])
    assert after["source_publication"]["concept_map"]["kp_old"] == original
    resolution = concepts.resolve_concept(after, original)
    assert resolution["status"] == "ambiguous" and set(resolution["choices"]) == choices
    assert any(s["kind"] == "relation" and s["reason"] == "relation_rejected" for s in result["skipped"])
    assert after["relations"] == before["relations"]


def test_reviewed_signal_and_relation_import_are_internal(subject):
    path = subject.root / "materials" / "textbook" / "signal.txt"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("方程不考。", encoding="utf-8")
    rows, _, _ = material_catalog.effective_materials(subject.subject_id)
    record = next(row for row in rows if row["filename"] == "signal.txt")
    block = material_text.resolve_material_text(subject.subject_id, record["material_id"], record=record)["blocks"][0]
    anchor = source_anchors.build_anchor(subject.subject_id, record, block, "方程不考。")
    index = {
        "revision": "reviewed_signal", "strategy": extraction.study_extract.STRATEGY_VERSION,
        "concepts": [{"concept_id": "old", "name": "方程", "source_refs": [anchor]}],
        "questions": [], "relations": [],
        "exam_signals": [{"signal_id": "old_signal", "concept_ids": ["old"], "source_refs": [anchor], "claim": "excluded", "quote": "方程不考。", "review_state": "confirmed"}],
    }
    result = extraction.publish_index(subject.subject_id, index)
    assert not result["skipped"]
    state = concepts.read_state(subject.subject_id)
    imported = next(iter(state["relations"].values()))["payload"]
    assert imported["review_state"] == "confirmed"
    assert next(iter(state["signals"].values()))["review_state"] == "confirmed"
    raw = {**imported, "review_state": "confirmed"}
    with pytest.raises(WorkbenchError):
        relations.create_relation(state, subject.subject_id, raw, request_id="api")


def test_republish_refreshes_revised_source_without_overwriting_review(subject):
    record, block, projection = _fixture(subject)
    index = _index(subject, record, block)
    extraction.publish_index(subject.subject_id, index)
    sid = subject.subject_id
    original = concepts.read_state(sid)["source_publication"]["concept_map"]["kp_old"]
    payload = concepts.read_state(sid)["concepts"][original]["payload"]
    aliases = copy.deepcopy(payload["aliases"])
    aliases.append({"literal": "拒绝别名", "language": "und", "origin": "ai_inferred", "review_state": "rejected", "evidence": []})
    manual_update = command(sid, [{"action": "update", "concept_id": original, "display_name": "人工名称", "aliases": aliases}])
    before = concepts.read_state(sid)["concepts"][original]["payload"]
    material_text.save_material_text(
        sid, record["material_id"], request_id=str(uuid.uuid4()),
        expected_text_revision=projection["text_revision"], expected_material_revision=record["revision"],
        base_signature=projection["effective_text_signature"],
        blocks=[{"id": block["id"], "text": "修订后的方程内容。"}],
    )
    assert concepts.refs_validity(sid, before["evidence"]) == "stale"
    current = material_text.resolve_material_text(sid, record["material_id"], record=record)
    anchor = source_anchors.build_anchor(sid, record, current["blocks"][0], "修订后的方程内容。")
    updated = copy.deepcopy(index)
    updated.update(revision="revised_source", questions=[], relations=[])
    updated["concepts"][0]["source_refs"] = [anchor]
    result = extraction.publish_index(sid, updated)
    state = concepts.read_state(sid)
    after = state["concepts"][original]["payload"]
    assert result["concepts"] == 0 and not result["skipped"]
    assert state["source_publication"]["concept_map"]["kp_old"] == original
    assert after["display_name"] == "人工名称" and after["revision"] != before["revision"]
    assert concepts.refs_validity(sid, after["evidence"]) == "current"
    alias = next(a for a in after["aliases"] if a["literal"] == "方程")
    assert alias["review_state"] == "confirmed" and concepts.refs_validity(sid, alias["evidence"]) == "current"
    assert next(a for a in after["aliases"] if a["literal"] == "拒绝别名")["review_state"] == "rejected"
    with pytest.raises(WorkbenchError):
        command(sid, [{"action": "undo", "operation_id": manual_update["results"][0]["operation_id"]}])


def test_unmatched_republication_reports_identity_and_preserves_evidence(subject):
    record, block, _ = _fixture(subject)
    index = _index(subject, record, block)
    extraction.publish_index(subject.subject_id, index)
    before = concepts.read_state(subject.subject_id)
    original = before["source_publication"]["concept_map"]["kp_old"]
    result = republish(subject, index)
    after = concepts.read_state(subject.subject_id)
    assert {"kind": "concept", "id": "kp_old", "reason": "identity_not_confirmed"} in result["skipped"]
    assert after["concepts"][original] == before["concepts"][original]


def test_refresh_only_replaces_stale_evidence_for_incoming_material(monkeypatch):
    monkeypatch.setattr(concepts, "_current_ref", lambda _sid, ref: {**ref, "validity": ref["validity_fixture"]})
    stale = {"material_id": "m1", "quote": "方程旧", "validity_fixture": "stale"}
    current = {"material_id": "m1", "quote": "方程仍有效", "validity_fixture": "current"}
    other = {"material_id": "m2", "quote": "方程别处", "validity_fixture": "stale"}
    fresh = {"material_id": "m1", "quote": "方程新", "validity_fixture": "current"}
    record = {"payload": {"display_name": "方程", "revision": "old", "evidence": [stale, current, other], "aliases": []}}
    assert extraction._refresh_projected_concept("subject", record, "方程", [fresh])
    assert record["payload"]["evidence"] == [current, other, fresh]
    assert record["payload"]["revision"] != "old"
