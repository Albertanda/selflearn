"""SL-06-03: whole-question/context expansion, exact citations and recheck."""

from __future__ import annotations

import uuid

import pytest

from deeptutor.subjects import material_catalog, material_text
from deeptutor.subjects.learning import (
    concepts,
    questions,
    retrieval_context,
    retrieval_snapshot,
)


def _ref(subject_id: str, material_id: str, block_id: str, quote: str):
    return concepts.source_ref_from_spec(
        subject_id,
        {"material_id": material_id, "block_id": block_id, "quote": quote},
    )


def _create_question(subject_id: str):
    snapshot = retrieval_snapshot.get_snapshot(subject_id)
    b1 = next(u for u in snapshot["units"] if u["block_id"] == "sci-main-b1")
    b2 = next(u for u in snapshot["units"] if u["block_id"] == "sci-main-b2")
    state = concepts.read_state(subject_id)
    raw = {
        "material_id": "mat_sci_main",
        "source_number": "Q1",
        "statement_parts": [b1["text"]],
        "conditions": [b2["text"]],
        "source_answer": [{"text": "9.9 m/s", "source_refs": [_ref(subject_id, "mat_sci_main", "sci-main-b2", b2["text"])]}],
        "source_analysis": None,
        "source_refs": [
            _ref(subject_id, "mat_sci_main", "sci-main-b1", b1["text"]),
            _ref(subject_id, "mat_sci_main", "sci-main-b2", b2["text"]),
        ],
        "extraction_status": "complete",
        "missing_parts": [],
    }
    result = questions.apply_commands(
        subject_id,
        request_id=str(uuid.uuid4()),
        expected_revision=state["revision"],
        commands=[{"action": "create", "question": raw}],
    )
    return result["results"][0]["question"]


def test_whole_question_expansion_keeps_conditions_and_answer(sl06_benchmark):
    subject = sl06_benchmark["subjects"]["science"]["subject_id"]
    question = _create_question(subject)
    snapshot = retrieval_snapshot.get_snapshot(subject, force=True)
    unit_id = next(
        unit["unit_id"] for unit in snapshot["units"] if unit["block_id"] == "sci-main-b1"
    )
    results, reasons, metrics = retrieval_context.expand_results(
        subject,
        snapshot,
        [{"unit_id": unit_id, "matched_by": ["keyword"]}],
        intent="question",
    )
    assert not reasons
    assert metrics["questions"] == 1
    assert len(results) == 1
    result = results[0]
    assert result["entity_ref"] == {"kind": "question", "id": question["id"]}
    assert result["completeness"] == "complete"
    texts = [part["text"] for part in result["content_parts"]]
    assert any("frictionless ramp" in text for text in texts)
    assert any("9.9 m/s" in text for text in texts)
    # The answer is a current exact citation, not a synthesized value.
    assert result["citations"]
    assert all(ref["quote"] for ref in result["citations"])


def test_budget_excess_is_an_excerpt_with_full_source_path(sl06_benchmark):
    subject = sl06_benchmark["subjects"]["science"]["subject_id"]
    snapshot = retrieval_snapshot.get_snapshot(subject)
    unit = next(u for u in snapshot["units"] if u["block_id"] == "sci-main-b2")
    results, reasons, metrics = retrieval_context.expand_results(
        subject,
        snapshot,
        [{"unit_id": unit["unit_id"], "matched_by": ["keyword"]}],
        intent="concept",
        token_budget=2,
    )
    assert len(results) == 1
    assert "context_truncated" in reasons
    assert results[0]["completeness"] == "partial"
    part = results[0]["content_parts"][0]
    assert len(part["text"]) < len(unit["text"])
    assert part["source_refs"][0]["quote"] in unit["text"]
    assert part["source_refs"][0]["material_id"] == "mat_sci_main"
    assert "material_id" in part["source_refs"][0]
    assert "storage_path" not in str(results)


def test_revalidation_drops_deleted_and_revoked_sources(sl06_benchmark):
    subject = sl06_benchmark["subjects"]["science"]["subject_id"]
    snapshot = retrieval_snapshot.get_snapshot(subject)
    unit = next(u for u in snapshot["units"] if u["block_id"] == "sci-main-b2")
    result, _tokens, _truncated = retrieval_context._block_result(
        subject, snapshot, unit, max_chars=20_000, matched_by=["keyword"]
    )
    # Deleting the material after the snapshot must remove the citation.
    record, _revision, _legacy = material_catalog.find_material(subject, "mat_sci_main")
    catalog_path = material_catalog.catalog_path(subject)
    import json
    payload = json.loads(catalog_path.read_text(encoding="utf-8"))
    for row in payload["materials"]:
        if row["material_id"] == "mat_sci_main":
            row["deleted"] = True
    catalog_path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    kept, dropped, reasons = retrieval_context.revalidate_results(subject, snapshot, [result])
    assert kept == []
    assert dropped == 1
    assert "source_stale_filtered" in reasons


def test_text_edit_and_revoked_mount_invalidate_old_citations(sl06_benchmark):
    subject = sl06_benchmark["subjects"]["science"]["subject_id"]
    snapshot = retrieval_snapshot.get_snapshot(subject)
    unit = next(u for u in snapshot["units"] if u["block_id"] == "sci-main-b2")
    result, _tokens, _truncated = retrieval_context._block_result(
        subject, snapshot, unit, max_chars=20_000, matched_by=["keyword"]
    )
    current = material_text.resolve_material_text(subject, "mat_sci_main")
    record, _revision, _legacy = material_catalog.find_material(subject, "mat_sci_main")
    blocks = [
        {"id": block["id"], "text": block["text"] + (" (edited)" if block["id"] == "sci-main-b2" else "")}
        for block in current["blocks"]
    ]
    material_text.save_material_text(
        subject,
        "mat_sci_main",
        request_id=str(uuid.uuid4()),
        expected_text_revision=current["text_revision"],
        expected_material_revision=record["revision"],
        base_signature=current["effective_text_signature"],
        blocks=blocks,
    )
    kept, dropped, reasons = retrieval_context.revalidate_results(subject, snapshot, [result])
    assert kept == [] and dropped == 1
    assert "source_stale_filtered" in reasons


def test_revoked_kb_does_not_leak_old_result(sl06_benchmark):
    subject = sl06_benchmark["subjects"]["science"]["subject_id"]
    snapshot = retrieval_snapshot.get_snapshot(subject)
    unit = next(u for u in snapshot["units"] if u["block_id"] == "sci-main-b2")
    result, _tokens, _truncated = retrieval_context._block_result(
        subject, snapshot, unit, max_chars=20_000, matched_by=["keyword"]
    )
    import json

    from deeptutor.subjects import store
    path = store.subject_dir(subject) / "knowledge.json"
    records = json.loads(path.read_text(encoding="utf-8"))
    records = [row for row in records if row["kb_name"] != "kb-mat_sci_main"]
    path.write_text(json.dumps(records, ensure_ascii=False), encoding="utf-8")
    kept, dropped, reasons = retrieval_context.revalidate_results(subject, snapshot, [result])
    assert kept == [] and dropped == 1
    assert "source_stale_filtered" in reasons


def test_forged_asset_and_block_paths_are_rejected(sl06_benchmark):
    from deeptutor.subjects.learning import contracts

    subject = sl06_benchmark["subjects"]["science"]["subject_id"]
    with pytest.raises(Exception):
        concepts.source_ref_from_spec(
            subject,
            {"material_id": "mat_sci_main", "block_id": "../../etc/passwd", "quote": "x"},
        )
    with pytest.raises(contracts.ContractViolation):
        contracts.validate_content_part(
            {
                "id": "part_1",
                "kind": "image",
                "text": "image",
                "source_refs": [{"bad": "ref"}],
                "completeness": "complete",
                "asset_ref": "../../etc/passwd",
            }
        )
