"""DQ-01-04/06: real API build -> review-plan -> select -> publish quality gate."""

from __future__ import annotations

import uuid

from deeptutor.subjects import (
    document_auto_repair,
    document_fusion,
    document_pair_sources,
    material_text,
    repair_plan,
)
from tests.subject_workbench.test_document_fusion_contracts import _confirm_pair


def _shortfall_pair(client, subject, monkeypatch):
    document, confirmed = _confirm_pair(client, subject)
    views = document_pair_sources.pair_source_views(subject.subject_id, document, for_alignment=True)
    page = views["sources"]["pdf"]["units"][0]
    page["text"] = "Chapter 1"
    page["adopted_text"] = "Chapter 1"
    page["structural_text"] = ""
    page["text_preview"] = "Chapter 1"
    monkeypatch.setattr(document_pair_sources, "pair_source_views", lambda *a, **kw: views)
    built = document_fusion.build_candidates(
        subject.subject_id, document["document_id"], request_id=str(uuid.uuid4()),
        expected_revision=confirmed["document"]["collection_revision"],
        expected_document_revision=confirmed["document"]["revision"],
        expected_alignment_revision=confirmed["alignment"]["revision"],
    )
    return document, built


def test_quality_gap_survives_plan_and_selection_and_requires_partial_publish(wb_client, wb_subject, no_worker, monkeypatch):
    sid = wb_subject.subject_id
    document, built = _shortfall_pair(wb_client, wb_subject, monkeypatch)
    base = f"/api/v1/subjects/{sid}/document-pairs/{document['document_id']}"
    fusion = wb_client.get(base + "/fusion").json()
    assert fusion["summary"]["quality_summary"]["definite_gap"] >= 1
    plan = wb_client.post(base + "/fusion/review-plan", json={
        "expected_fusion_revision": built["fusion_revision"],
        "expected_document_revision": built["document_revision"],
        "expected_alignment_revision": built["alignment_revision"],
        "mode": "all_problems",
    })
    assert plan.status_code == 200
    assert plan.json()["targets"]
    segment = next(seg for unit in fusion["units"] for seg in unit["segments"]
                   if seg["candidates"] and seg["candidates"][0]["quality_assessment"]["coverage_state"] == "definite_gap")
    selected = wb_client.patch(base + "/fusion/selection", json={
        "request_id": str(uuid.uuid4()), "expected_fusion_revision": fusion["fusion_revision"],
        "expected_document_revision": fusion["document_revision"],
        "expected_alignment_revision": fusion["alignment_revision"],
        "logical_unit_id": segment["logical_unit_id"], "segment_id": segment["segment_id"],
        "candidate_id": segment["candidates"][0]["candidate_id"],
    })
    assert selected.status_code == 200, selected.text
    after = selected.json()
    selected_segment = next(seg for unit in after["units"] for seg in unit["segments"]
                            if seg["segment_id"] == segment["segment_id"])
    # Quality is still present after adoption; selection does not resolve it.
    quality = next(c["quality_assessment"] for c in selected_segment["candidates"]
                   if c["candidate_id"] == segment["candidates"][0]["candidate_id"])
    assert quality["coverage_state"] == "definite_gap"
    denied = wb_client.post(base + "/fusion/publish", json={
        "request_id": str(uuid.uuid4()), "expected_fusion_revision": after["fusion_revision"],
        "expected_document_revision": after["document_revision"],
        "expected_alignment_revision": after["alignment_revision"],
    })
    assert denied.status_code == 409, denied.text
    assert denied.json()["error"]["code"].endswith("document_quality_gap")
    partial = wb_client.post(base + "/fusion/publish", json={
        "request_id": str(uuid.uuid4()), "expected_fusion_revision": after["fusion_revision"],
        "expected_document_revision": after["document_revision"],
        "expected_alignment_revision": after["alignment_revision"],
        "accept_partial": True,
    })
    assert partial.status_code == 201, partial.text
    publication = partial.json()["publication"]
    assert publication["quality_pending"]
    assert publication["quality_summary"]["definite_gap"] >= 1
    assert publication["status"] == "partial"


def test_get_and_plan_do_not_create_jobs_or_indexes(wb_client, wb_subject, no_worker, monkeypatch):
    sid = wb_subject.subject_id
    document, built = _shortfall_pair(wb_client, wb_subject, monkeypatch)
    base = f"/api/v1/subjects/{sid}/document-pairs/{document['document_id']}"
    jobs_before = wb_client.get(f"/api/v1/subjects/{sid}/jobs?limit=100").json()["items"]
    wb_client.get(base + "/fusion")
    wb_client.post(base + "/fusion/review-plan", json={
        "expected_fusion_revision": built["fusion_revision"],
        "expected_document_revision": built["document_revision"],
        "expected_alignment_revision": built["alignment_revision"],
        "mode": "all_problems",
    })
    jobs_after = wb_client.get(f"/api/v1/subjects/{sid}/jobs?limit=100").json()["items"]
    assert jobs_after == jobs_before


def test_single_file_quality_targets_union_with_existing_problem_pages():
    document = {"quality_pages": [{"page": 2, "status": "needs_review", "reason": "garbled"}]}
    targets = repair_plan.all_problem_targets(
        document, source_suffix=".pdf",
        quality_targets=[{"page": 1, "reason": "missing_required_region"},
                         {"page": 2, "reason": "missing_required_region"}],
    )
    assert [row["page"] for row in targets] == [1, 2]
    assert targets[0]["reason"] == "missing_required_region"


def test_offline_replay_reports_24_and_294_without_model_or_index(tmp_path):
    import json
    from pathlib import Path
    from scripts import check_document_quality_evidence as replay

    evidence = Path(".phase1-evidence/dl-full-live-xvecjhtk").resolve()
    if not evidence.is_dir():
        return
    out = tmp_path / "replay"
    assert replay.main(["--evidence", str(evidence), "--out", str(out)]) == 0
    rows = json.loads((out / "replay-24.json").read_text())["rows"]
    overview = json.loads((out / "replay-all-294.json").read_text())
    assert len(rows) == 24
    assert all(row["risk"]["reason"] and row["next_route"] for row in rows)
    assert overview["pages"] == 294
    assert overview["model_calls"] == 0 and overview["index_jobs"] == 0


def test_automatic_repair_signal_includes_quality_gap_without_extra_loop():
    targets = document_auto_repair.automatic_repair_targets(
        {"quality_pages": [], "blocks": []}, source_suffix=".pdf",
        quality_targets=[{"page": 3, "reason": "missing_required_region"}],
    )
    assert [row["page"] for row in targets] == [3]
    assert targets[0]["reason"] == "missing_required_region"
    assert document_auto_repair.automatic_repair_targets(
        {"quality_pages": [], "blocks": []}, source_suffix=".pptx",
        quality_targets=[{"page": 3, "reason": "missing_required_region"}],
    )[0]["page"] == 3
