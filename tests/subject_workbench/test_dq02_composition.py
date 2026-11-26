"""DQ-02-04: region/atomic-group composition remains a traceable candidate."""

from __future__ import annotations

import pytest

from deeptutor.subjects import document_fidelity as fidelity
from deeptutor.subjects.workbench_errors import WorkbenchError


def _ref(material: str = "mat_pdf", revision: str = "matrev_1", sha: str = "a" * 64) -> dict:
    return {"material_id": material, "source_sha256": sha, "material_revision": revision,
            "unit_kind": "page", "unit_id": "page:1", "physical_number": 1}


def _part(text, order, *, cid="fc_1", region="r1", group=None, status="located", ref=None):
    return {"candidate_id": cid, "text": text, "source_ref": ref or _ref(),
            "regions": [{"region_id": region, "order": order}],
            "atomic_group_id": group, "status": status}


def test_reading_order_and_source_spans_are_preserved():
    composed = fidelity.compose_candidate([
        _part("BODY", 2, cid="fc_b", region="r2"),
        _part("TITLE", 1, cid="fc_a", region="r1"),
    ], owner="pair")
    assert composed["text"] == "TITLEBODY"
    assert [seg["candidate_id"] for seg in composed["segments"]] == ["fc_a", "fc_b"]
    assert composed["segments"][0]["span"] == {"start": 0, "end": 5, "unit": "codepoint"}
    assert composed["segments"][1]["span"] == {"start": 5, "end": 9, "unit": "codepoint"}
    assert composed["status"] == "candidate"
    assert composed["note"].startswith("Candidate only")


def test_pending_regions_are_separate_and_not_inserted_as_invented_text():
    composed = fidelity.compose_candidate([
        _part("KNOWN", 1), _part("", 2, region="r2", status="pending"),
    ], owner="material")
    assert composed["text"] == "KNOWN"
    assert len(composed["pending"]) == 1
    assert composed["pending"][0]["regions"][0]["region_id"] == "r2"
    assert "inferred" not in composed["text"].lower()


def test_atomic_group_is_not_split_when_one_part_is_pending():
    composed = fidelity.compose_candidate([
        _part("A", 1, region="ra", group="g1"),
        _part("B", 2, region="rb", group="g1", status="pending"),
        _part("C", 3, region="rc", group="g2"),
    ], owner="pair")
    assert composed["text"] == "C"
    assert any(row["atomic_group_id"] == "g1" for row in composed["pending"])


def test_same_text_at_different_positions_is_not_string_deduped():
    composed = fidelity.compose_candidate([
        _part("x^2", 1, region="r1"), _part("x^2", 2, region="r2"),
    ], owner="pair")
    assert composed["text"] == "x^2x^2"
    assert len(composed["segments"]) == 2


def test_exact_overlapping_region_is_skipped_without_erasing_other_positions():
    composed = fidelity.compose_candidate([
        _part("ONE", 1, region="same"), _part("TWO", 2, region="same"),
        _part("THREE", 3, region="other"),
    ], owner="pair")
    assert composed["text"] == "ONETHREE"


def test_different_revisions_cannot_be_mixed():
    with pytest.raises(WorkbenchError):
        fidelity.compose_candidate([
            _part("A", 1, ref=_ref(revision="matrev_1")),
            _part("B", 2, ref=_ref(revision="matrev_2")),
        ], owner="pair")


def test_composed_candidate_has_no_variant_id_and_no_adoption():
    composed = fidelity.compose_candidate([_part("A", 1)], owner="pair")
    assert "variant_id" not in composed
    assert composed["user_confirmed"] is False
    assert composed["machine_reviewed"] is False


def test_two_source_pair_composes_when_each_material_has_one_current_revision():
    pdf = _part("PDF", 1, region="rp", ref=_ref("mat_pdf", "revp", "a" * 64))
    pptx = _part("PPTX", 2, region="rs", ref=_ref("mat_pptx", "revs", "b" * 64))
    result = fidelity.compose_candidate([pdf, pptx], owner="pair")
    assert result["text"] == "PDFPPTX"
    assert {row["material_id"] for row in result["source_refs"]} == {"mat_pdf", "mat_pptx"}
