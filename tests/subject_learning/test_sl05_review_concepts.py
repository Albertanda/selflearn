"""SL-05 identity and redirect regressions."""
import copy
import uuid

import pytest

from deeptutor.subjects.learning import concepts
from deeptutor.subjects.workbench_errors import WorkbenchError
from tests.phase1 import helpers


def _command(sid, commands):
    return concepts.apply_commands(sid, request_id=str(uuid.uuid4()), expected_revision=concepts.read_state(sid)["revision"], commands=commands)


def test_split_rejects_existing_target_id(tmp_path):
    with helpers.isolated_runtime(tmp_path) as root:
        sid = helpers.make_subject(root, "split collision").subject_id
        a = _command(sid, [{"action": "create", "concept_id": "con_a", "display_name": "A"}, {"action": "create", "concept_id": "con_b", "display_name": "B"}])
        before = concepts.read_state(sid)
        with pytest.raises(WorkbenchError):
            _command(sid, [{"action": "split", "concept_id": "con_a", "targets": [{"id": "con_b", "display_name": "X"}, {"display_name": "Y"}]}])
        assert concepts.read_state(sid) == before


def test_split_redirect_cycle_returns_conflict():
    state = concepts._empty_state()
    state["concepts"] = {"con_a": {"status": "split", "split_into": ["con_b"]}, "con_b": {"status": "split", "split_into": ["con_a"]}}
    assert concepts.resolve_concept(state, "con_a")["status"] == "conflict"


def test_undo_old_merge_after_split_rejects(tmp_path):
    with helpers.isolated_runtime(tmp_path) as root:
        sid = helpers.make_subject(root, "undo after split").subject_id
        _command(sid, [{"action": "create", "concept_id": "con_a", "display_name": "A"}, {"action": "create", "concept_id": "con_b", "display_name": "B"}])
        merge = _command(sid, [{"action": "merge", "source_ids": ["con_b"], "target_id": "con_a"}])
        _command(sid, [{"action": "split", "concept_id": "con_a", "targets": [{"display_name": "X"}, {"display_name": "Y"}]}])
        before = concepts.read_state(sid)
        with pytest.raises(WorkbenchError):
            _command(sid, [{"action": "undo", "operation_id": merge["results"][0]["operation_id"]}])
        assert concepts.read_state(sid) == before


def test_alias_dedup_preserves_all_evidence():
    a = {"language": "zh", "literal": "边界", "origin": "source_explicit", "review_state": "confirmed", "evidence": [{"block_id": "b1"}]}
    b = {**a, "evidence": [{"block_id": "b2"}]}
    aliases = [copy.deepcopy(a)]
    concepts._merge_aliases(aliases, [b])
    assert {ref["block_id"] for ref in aliases[0]["evidence"]} == {"b1", "b2"}


def test_legacy_mapping_survives_reimport_and_split_returns_choices(tmp_path):
    from deeptutor.subjects.learning import reference_resolution
    with helpers.isolated_runtime(tmp_path) as root:
        sid = helpers.make_subject(root, "legacy mapping").subject_id
        _command(sid, [{"action": "create", "concept_id": "con_a", "display_name": "A"}])
        _command(sid, [{"action": "import_legacy", "points": [{"id": "old-a", "name": "A", "concept_id": "con_a"}]}])
        _command(sid, [{"action": "import_legacy", "points": [{"id": "old-a", "name": "A"}]}])
        assert concepts.read_state(sid)["legacy"]["old-a"]["status"] == "mapped"
        _command(sid, [{"action": "split", "concept_id": "con_a", "targets": [{"display_name": "X"}, {"display_name": "Y"}]}])
        resolved = reference_resolution.resolve(sid, "concept", "old-a")
        assert resolved["status"] == "ambiguous"
        assert len(resolved["choices"]) == 2


def test_source_ref_preserves_verified_page_and_rejects_wrong_location(monkeypatch):
    record = {"revision": "rev", "sha256": "a" * 64}
    projection = {"text_revision": "textrev"}
    block = {"id": "b1", "text": "原文", "page": 3, "mapping": "exact"}
    monkeypatch.setattr(concepts, "_current_block", lambda *args: (record, projection, block))
    ref = concepts.source_ref_from_spec("sub", {"material_id": "mat_a", "block_id": "b1", "quote": "原文", "locator": {"kind": "page", "page": 3}})
    assert ref["locator"] == {"kind": "page", "page": 3}
    with pytest.raises(WorkbenchError):
        concepts.source_ref_from_spec("sub", {"material_id": "mat_a", "block_id": "b1", "quote": "原文", "locator": {"kind": "page", "page": 9}})


def test_quality_gate_and_unlocated_edit(monkeypatch):
    assert not concepts._block_fact_eligible({"quality_pages": [{"page": 1, "status": "unreadable"}]}, {"page": 1})
    assert not concepts._block_fact_eligible({"quality_pages": [{"page": 1, "status": "unreadable"}]}, {"page": 2})
    record = {"revision": "rev", "sha256": "a" * 64}
    projection = {"text_revision": "textrev"}
    block = {"id": "b1", "text": "原文", "page": None, "mapping": "user_edited_unlocated"}
    monkeypatch.setattr(concepts, "_current_block", lambda *args: (record, projection, block))
    ref = concepts.source_ref_from_spec("sub", {"material_id": "mat_a", "block_id": "b1", "quote": "原文"})
    assert ref["locator"] == {"kind": "unlocated"}


def test_split_targets_merged_resolve_to_one_active_concept(tmp_path):
    with helpers.isolated_runtime(tmp_path) as root:
        sid = helpers.make_subject(root, "split merge").subject_id
        _command(sid, [{"action": "create", "concept_id": "con_a", "display_name": "A"}])
        split = _command(sid, [{"action": "split", "concept_id": "con_a", "targets": [{"display_name": "X"}, {"display_name": "Y"}]}])
        x, y = split["results"][0]["target_ids"]
        _command(sid, [{"action": "merge", "source_ids": [y], "target_id": x}])
        result = concepts.resolve_concept(concepts.read_state(sid), "con_a")
        assert result["status"] == "resolved" and result["canonical_id"] == x
