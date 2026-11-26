"""DL-04-02 conservative difference classification goldens."""

from __future__ import annotations

import uuid

import pytest

from deeptutor.subjects import document_fusion, document_pair_sources
from deeptutor.subjects.workbench_errors import WorkbenchError
from tests.subject_workbench.test_document_alignment import _unit
from tests.subject_workbench.test_document_fusion_contracts import _confirm_pair


def _views_for(document, alignment, pdf_texts, pptx_texts):
    variants = {row["format"]: row for row in document["variants"]}
    pdf = []
    pptx = []
    for index, text in enumerate(pdf_texts, start=1):
        pdf.append(_unit("pdf", index, text))
    for index, text in enumerate(pptx_texts, start=1):
        pptx.append(_unit("pptx", index, text))
    ids = {}
    for unit in alignment.get("units") or []:
        for source in unit.get("sources") or []:
            ids[(source.get("unit_kind"), source.get("physical_number"))] = source.get("unit_id")
    for row in pdf:
        row.update(variant_id=variants["pdf"]["variant_id"],
                   material_id=variants["pdf"]["material_id"],
                   material_revision=variants["pdf"]["material_revision"])
        row["unit_id"] = ids.get(("page", row["physical_number"]), f"{variants['pdf']['variant_id']}|page:{row['physical_number']}")
    for row in pptx:
        row.update(variant_id=variants["pptx"]["variant_id"],
                   material_id=variants["pptx"]["material_id"],
                   material_revision=variants["pptx"]["material_revision"])
        row["unit_id"] = ids.get(("slide", row["physical_number"]), f"{variants['pptx']['variant_id']}|slide:{row['physical_number']}")
    # These difference-classification fixtures describe complete synthetic
    # text pages. Supply the evidence explicitly; missing physical inventories
    # are no longer allowed to pass the DQ coverage gate by default.
    from deeptutor.subjects import document_quality_contracts as quality_contracts
    for row in [*pdf, *pptx]:
        row["source_facts"] = {"facts_known": True, "has_visible_content": bool(row["text"]),
                               "has_text": bool(row["text"]), "has_visual": False}
        region = quality_contracts.region({"source_ref": row, "kind": "body",
            "required": True, "order": 0, "bbox": [0, 0, 1, 1],
            "region_status": "located", "evidence_kind": "source_structure"})
        row["source_regions"] = [region] if row["text"] else []
        row["region_texts"] = {region["region_id"]: row["text"]}
    return {
        "source_set_digest": alignment["source_set_digest"],
        "coverage": "complete",
        "sources": {
            "pdf": {"available": True, "coverage": "complete", "units": pdf, "total": len(pdf)},
            "pptx": {"available": True, "coverage": "complete", "units": pptx, "total": len(pptx)},
        },
    }


def _build_with_texts(monkeypatch, client, subject, pdf_texts, pptx_texts):
    document, confirmed = _confirm_pair(client, subject)
    views = _views_for(document, confirmed["alignment"], pdf_texts, pptx_texts)
    monkeypatch.setattr(document_pair_sources, "pair_source_views", lambda *a, **kw: views)
    result = document_fusion.build_candidates(
        subject.subject_id, document["document_id"], request_id=str(uuid.uuid4()),
        expected_revision=confirmed["document"]["collection_revision"],
        expected_document_revision=confirmed["document"]["revision"],
        expected_alignment_revision=confirmed["alignment"]["revision"],
    )
    return document, result


@pytest.mark.parametrize("left,right,category", [
    ("x_0 + 1", "x + 1", "math"),
    ("l^2", "l^3", "math"),
    ("pi = 3.14159", "1", "number"),
    ("-x + 2", "x + 2", "math"),
    ("a < b", "a ≤ b", "condition"),
    ("H2O + O2", "H2O2 + O2", "math"),
    ("2024-01-01 10 kg", "2024-01-02 10 kg", "number"),
    ("条件：x>0 且 y≥1", "条件：x>0 或 y≥1", "condition"),
    ("不包含边界点", "包含边界点", "condition"),
])
def test_critical_field_differences_are_unresolved_and_never_auto_adopted(
    wb_client, wb_subject, no_worker, monkeypatch, left, right, category
):
    document, result = _build_with_texts(
        monkeypatch, wb_client, wb_subject, [left, "second page same"], [right, "second page same"]
    )
    unit = result["units"][0]
    segment = unit["segments"][0]

    assert segment["selection"] is None
    assert segment["conflicts"]
    assert segment["conflicts"][0]["critical"] is True
    assert segment["conflicts"][0]["category"] == category
    assert result["summary"]["unresolved_critical_conflicts"] >= 1


def test_same_text_is_agree_not_human_verified(wb_client, wb_subject, no_worker, monkeypatch):
    _document, result = _build_with_texts(
        monkeypatch, wb_client, wb_subject,
        ["x_0 = 1", "same second page"], ["x_0 = 1", "same second page"],
    )
    assert result["summary"]["selected_segments"] == 2
    selection = result["units"][0]["segments"][0]["selection"]
    assert selection["decision"] == "equivalent"
    assert selection["user_confirmed"] is False
    assert selection["decision_basis"] == "identical_normalized_text"


def test_transparent_formatting_is_equivalent_but_symbol_changes_are_not(wb_client, wb_subject, no_worker, monkeypatch):
    _document, result = _build_with_texts(
        monkeypatch, wb_client, wb_subject,
        ["$x_0 = 1$", "same second page"], ["x_0 = 1", "same second page"],
    )
    selection = result["units"][0]["segments"][0]["selection"]
    assert selection is not None
    assert selection["decision"] == "equivalent"
    assert selection["decision_basis"] == "lossless_formatting_whitelist"


def test_symbol_change_is_not_formatting_equivalent(wb_client, wb_subject, no_worker, monkeypatch):
    _document, result = _build_with_texts(
        monkeypatch, wb_client, wb_subject,
        ["x_0 = 1", "same second page"], ["x = 1", "same second page"],
    )
    segment = result["units"][0]["segments"][0]
    assert segment["selection"] is None
    assert segment["conflicts"][0]["category"] == "math"
    assert segment["conflicts"][0]["critical"] is True


def test_missing_side_is_not_filled_by_model_or_other_source(wb_client, wb_subject, no_worker, monkeypatch):
    document, result = _build_with_texts(
        monkeypatch, wb_client, wb_subject, ["", "same second page"], ["present only here", "same second page"]
    )
    segment = result["units"][0]["segments"][0]
    assert segment["selection"] is None
    assert segment["conflicts"][0]["category"] == "missing"
    assert segment["conflicts"][0]["critical"] is True


def test_rebuild_retains_only_the_unchanged_segment_and_archives_the_other(
        wb_client, wb_subject, no_worker, monkeypatch):
    document, confirmed = _confirm_pair(wb_client, wb_subject)
    sid, doc_id = wb_subject.subject_id, document["document_id"]
    texts = ["A laboratory sample", "An independent second experiment"]
    views = _views_for(document, confirmed["alignment"], texts, texts)
    monkeypatch.setattr(document_pair_sources, "pair_source_views", lambda *args, **kwargs: views)
    base = dict(expected_document_revision=confirmed["document"]["revision"],
                expected_alignment_revision=confirmed["alignment"]["revision"])
    def rebuild(revision=None):
        return document_fusion.build_candidates(sid, doc_id, request_id=str(uuid.uuid4()), **base,
            expected_revision=confirmed["document"]["collection_revision"], expected_fusion_revision=revision)
    initial = rebuild()
    segments = [unit["segments"][0] for unit in initial["units"]]
    changes = [dict(logical_unit_id=seg["logical_unit_id"], segment_id=seg["segment_id"],
                    action="edit", text="Instructor correction "+str(i)) for i,seg in enumerate(segments)]
    receipt = document_fusion.save_selections(sid, doc_id, request_id=str(uuid.uuid4()),
        **base, expected_fusion_revision=initial["fusion_revision"], changes=changes)
    views = _views_for(document, confirmed["alignment"], texts, [texts[0], "A corrected second experiment"])
    updated = rebuild(receipt["fusion_revision"])
    assert updated["units"][0]["segments"][0]["selection"]["text"] == "Instructor correction 0"
    assert updated["units"][1]["segments"][0]["selection"] is None
    archived = document_fusion.read_fusion(sid,doc_id)["previous_choices"]
    assert [(row["segment_id"],row["selection"]["text"]) for row in archived] == [(segments[1]["segment_id"],"Instructor correction 1")]
