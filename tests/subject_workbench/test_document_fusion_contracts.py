"""DL-04-01 candidate, source and span contracts."""

from __future__ import annotations

import uuid

import pytest

from deeptutor.subjects import document_fusion, document_fusion_contracts as contracts
from deeptutor.subjects.workbench_errors import WorkbenchError
from tests.subject_workbench.test_document_alignment import _real_pair


def _confirm_pair(client, subject):
    document = _real_pair(client, subject)
    base = f"/api/v1/subjects/{subject.subject_id}/document-pairs/{document['document_id']}"
    plan_response = client.post(base + "/alignment/plan", json={
        "request_id": str(uuid.uuid4()),
        "expected_revision": document["collection_revision"],
        "expected_document_revision": document["revision"],
        "expected_alignment_revision": None,
    })
    assert plan_response.status_code == 200, plan_response.text
    plan = plan_response.json()
    units = [{
        "logical_unit_id": unit["logical_unit_id"],
        "relation": unit["relation"],
        "status": "confirmed",
        "sources": [{"variant_id": source["variant_id"], "unit_id": source["unit_id"],
                     "bbox": source.get("bbox")} for source in unit["sources"]],
    } for unit in plan["alignment"]["units"]]
    saved = client.put(base + "/alignment", json={
        "request_id": str(uuid.uuid4()),
        "expected_revision": plan["collection_revision"],
        "expected_document_revision": plan["document"]["revision"],
        "expected_alignment_revision": plan["alignment"]["revision"],
        "source_set_digest": plan["alignment"]["source_set_digest"],
        "units": units,
        "confirm": True,
    })
    assert saved.status_code == 200, saved.text
    body = saved.json()
    body["document"] = {**body["document"], "collection_revision": body["collection_revision"]}
    return document, body


def _build(client, subject, document_body):
    return document_fusion.build_candidates(
        subject.subject_id,
        document_body["document"]["document_id"],
        request_id=str(uuid.uuid4()),
        expected_revision=document_body["document"]["collection_revision"],
        expected_document_revision=document_body["document"]["revision"],
        expected_alignment_revision=document_body["alignment"]["revision"],
    )


def test_candidates_bind_physical_units_and_are_not_adoption():
    ref = contracts.source_ref({
        "variant_id": "dvar_" + "a" * 36, "material_id": "mat_" + "b" * 32,
        "material_revision": "rev", "source_sha256": "c" * 64,
        "unit_id": "u|page:1", "physical_number": 1, "unit_kind": "page", "bbox": [0.1, 0.2, 0.5, 0.6],
    })
    candidate = contracts.candidate({
        "variant_id": ref["variant_id"], "text": "x_0 + l^2", "method": "structural_text",
        "source_unit_refs": [ref],
    }, segment_id="fs_segment", logical_unit_id="lu_1")
    assert candidate["source_unit_refs"][0]["bbox"] == [0.1, 0.2, 0.5, 0.6]
    assert candidate["candidate_id"].startswith("fc_")
    assert candidate["candidate_id"] == contracts.candidate({
        "variant_id": ref["variant_id"], "text": "x_0 + l^2", "method": "structural_text",
        "source_unit_refs": [ref],
    }, segment_id="fs_segment", logical_unit_id="lu_1")["candidate_id"]
    with pytest.raises(WorkbenchError):
        contracts.candidate({"variant_id": ref["variant_id"], "text": "no source"},
                            segment_id="s", logical_unit_id="u")
    with pytest.raises(WorkbenchError):
        contracts.require_span({"start": 4, "end": 2, "unit": "codepoint"})
    assert contracts.require_span({"start": 4, "end": 9, "unit": "codepoint"}) == {
        "start": 4, "end": 9, "unit": "codepoint"}


def test_formatting_whitelist_never_treats_symbols_as_equivalent():
    assert contracts.formatting_equivalent("x_0 = 1", "x_0 = 1")
    assert contracts.formatting_equivalent("x_0 = 1", "x_0 = 1\n")
    assert contracts.formatting_equivalent("\\frac{1}{2}", "$\\frac{1}{2}$")
    assert not contracts.formatting_equivalent("x_0", "x")
    assert not contracts.formatting_equivalent("l^2", "l^3")
    assert not contracts.formatting_equivalent("π", "1")
    assert not contracts.formatting_equivalent("-x", "x")
    assert not contracts.formatting_equivalent("a < b", "a ≤ b")
    assert not contracts.formatting_equivalent("H2O", "H2O2")


def test_fusion_only_uses_confirmed_same_content_and_preserves_pending(wb_client, wb_subject, no_worker):
    document, confirmed = _confirm_pair(wb_client, wb_subject)
    result = _build(wb_client, wb_subject, confirmed)
    assert result["available"] is True
    assert result["summary"]["segments"] == 2
    assert result["summary"]["selected_segments"] == 2
    assert result["summary"]["pending_segments"] == 0
    selected = [seg["selection"] for unit in result["units"] for seg in unit["segments"] if seg.get("selection")]
    assert len(selected) == 2
    assert all(row["decision"] == "equivalent" for row in selected)
    assert all(row["user_confirmed"] is False for row in selected)
    # A candidate is not a confirmed human verification.
    assert all(seg["selection"] and not seg["selection"]["user_confirmed"]
               for unit in result["units"] for seg in unit["segments"])


def test_source_or_alignment_change_makes_candidate_generation_stale(wb_client, wb_subject, no_worker):
    document, confirmed = _confirm_pair(wb_client, wb_subject)
    built = _build(wb_client, wb_subject, confirmed)
    # Change the secondary effective text; the next build must not reuse the
    # frozen alignment/candidate generation.
    from tests.subject_workbench.test_document_pair_index_selection import _save_text
    pptx = next(row for row in document["variants"] if row["format"] == "pptx")
    _save_text(wb_subject, {"material_id": pptx["material_id"], "revision": pptx["material_revision"]}, "changed secondary text")
    with pytest.raises(WorkbenchError):
        document_fusion.build_candidates(
            wb_subject.subject_id, document["document_id"], request_id=str(uuid.uuid4()),
            expected_revision=confirmed["document"]["collection_revision"],
            expected_document_revision=confirmed["document"]["revision"],
            expected_alignment_revision=confirmed["alignment"]["revision"],
        )


def test_multi_region_links_are_preserved_and_each_region_has_its_own_segment():
    from deeptutor.subjects import document_alignment as align
    from tests.subject_workbench.test_document_alignment import _blocks, _sample_units, _views

    pdf, slides = _sample_units()
    views = _views(pdf, slides)
    plan = align.plan_units({"document_id": "doc_test"}, views, pdf_blocks=_blocks())
    group = next(unit for unit in plan["units"] if unit["relation"] == "many_to_one")
    source_by_key = {((row["variant_id"]), row["unit_id"]): row
                     for fmt in ("pdf", "pptx") for row in views["sources"][fmt]["units"]}
    segments = document_fusion._segments_for_unit(
        group, document_id="doc_test", source_by_key=source_by_key, source_views=views,
    )
    assert len(segments) == 2
    assert [segment["region_links"][0]["pdf_bbox"] for segment in segments] == [
        [0.1, 0.1, 0.9, 0.4], [0.1, 0.5, 0.9, 0.9]]
    assert all(len(segment["sources"]) == 2 for segment in segments)
    assert {segment["sources"][0]["bbox"][1] for segment in segments} == {0.1, 0.5}
