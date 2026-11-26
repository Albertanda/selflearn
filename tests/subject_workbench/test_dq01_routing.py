"""DQ-01-04: pure review plans and single-file risk routing."""

from __future__ import annotations

import uuid

from deeptutor.subjects import document_fusion, document_pair_sources, document_quality_routing, repair_plan
from tests.subject_workbench.test_document_fusion_publication import _confirmed_and_built


def test_review_plan_is_read_only_and_keeps_covered_regions_as_skipped(wb_client, wb_subject, no_worker):
    sid = wb_subject.subject_id
    document, confirmed, result = _confirmed_and_built(wb_client, wb_subject)
    base = f"/api/v1/subjects/{sid}/document-pairs/{document['document_id']}"
    before = wb_client.get(base + "/fusion").json()
    response = wb_client.post(base + "/fusion/review-plan", json={
        "expected_fusion_revision": before["fusion_revision"],
        "expected_document_revision": before["document_revision"],
        "expected_alignment_revision": before["alignment_revision"],
        "mode": "all_problems",
    })
    assert response.status_code == 200, response.text
    plan = response.json()
    assert plan["plan_id"].startswith("plan_")
    assert plan["owner"] == "pair"
    assert plan["targets"] == []
    assert plan["skipped"]
    after = wb_client.get(base + "/fusion").json()
    assert after["fusion_revision"] == before["fusion_revision"]
    assert after["candidate_digest"] == before["candidate_digest"]


def test_all_problems_rejects_segment_ids_and_selected_requires_them(wb_client, wb_subject, no_worker):
    sid = wb_subject.subject_id
    document, _confirmed, _result = _confirmed_and_built(wb_client, wb_subject)
    base = f"/api/v1/subjects/{sid}/document-pairs/{document['document_id']}"
    fusion = wb_client.get(base + "/fusion").json()
    payload = {
        "expected_fusion_revision": fusion["fusion_revision"],
        "expected_document_revision": fusion["document_revision"],
        "expected_alignment_revision": fusion["alignment_revision"],
    }
    bad = wb_client.post(base + "/fusion/review-plan", json={**payload, "mode": "all_problems",
                                                              "segment_ids": ["x"]})
    assert bad.status_code == 400
    bad2 = wb_client.post(base + "/fusion/review-plan", json={**payload, "mode": "selected"})
    assert bad2.status_code == 400
    segment = fusion["units"][0]["segments"][0]["segment_id"]
    selected = wb_client.post(base + "/fusion/review-plan", json={**payload, "mode": "selected",
                                                                  "segment_ids": [segment]})
    assert selected.status_code == 200, selected.text
    assert selected.json()["skipped"] or selected.json()["targets"]
    missing = wb_client.post(base + "/fusion/review-plan", json={**payload, "mode": "selected",
                                                                 "segment_ids": ["not-a-segment"]})
    assert missing.status_code == 400


def test_review_plan_reports_known_shortfall_from_frozen_inventory(wb_client, wb_subject, no_worker, monkeypatch):
    sid = wb_subject.subject_id
    document, confirmed = __import__("tests.subject_workbench.test_document_fusion_contracts", fromlist=["_confirm_pair"])._confirm_pair(wb_client, wb_subject)
    views = document_pair_sources.pair_source_views(sid, document, for_alignment=True)
    page = views["sources"]["pdf"]["units"][0]
    page["text"] = "Chapter 1"
    page["adopted_text"] = "Chapter 1"
    page["structural_text"] = ""
    page["text_preview"] = "Chapter 1"
    monkeypatch.setattr(document_pair_sources, "pair_source_views", lambda *a, **kw: views)
    built = document_fusion.build_candidates(
        sid, document["document_id"], request_id=str(uuid.uuid4()),
        expected_revision=confirmed["document"]["collection_revision"],
        expected_document_revision=confirmed["document"]["revision"],
        expected_alignment_revision=confirmed["alignment"]["revision"],
    )
    base = f"/api/v1/subjects/{sid}/document-pairs/{document['document_id']}"
    response = wb_client.post(base + "/fusion/review-plan", json={
        "expected_fusion_revision": built["fusion_revision"],
        "expected_document_revision": built["document_revision"],
        "expected_alignment_revision": built["alignment_revision"],
        "mode": "all_problems",
    })
    assert response.status_code == 200, response.text
    plan = response.json()
    assert plan["targets"]
    assert any(row["action"] in {"transcribe", "verify"} for row in plan["targets"])


def test_single_file_all_problems_observes_quality_targets(monkeypatch):
    from deeptutor.subjects import document_visual
    from deeptutor.subjects import material_catalog
    from deeptutor.subjects import document_quality_routing

    monkeypatch.setattr(material_catalog, "find_material",
                        lambda subject_id, material_id: ({"material_id": material_id}, "", False))
    monkeypatch.setattr(document_quality_routing, "single_file_repair_targets",
                        lambda *a, **kw: ([{"page": 2, "reason": "missing_required_region"}], []))
    targets, _quality_sig = document_visual._selection_targets(
        "s", "mat_" + "a" * 32,
        selection={"mode": "all_problems"},
        base={"blocks": [], "coverage": {"units": []}},
        source_suffix=".pdf",
    )
    assert targets[0]["page"] == 2
    assert targets[0]["asset_id"] is None and targets[0]["bbox"] is None
