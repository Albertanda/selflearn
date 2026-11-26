"""Coordinator regressions: real inventories, scoped coverage and frozen plans."""
import copy
import hashlib
import json
import uuid

import pymupdf
import pytest
from pptx import Presentation
from pptx.util import Inches

from deeptutor.subjects import document_candidate_quality as quality
from deeptutor.subjects import document_content_inventory as inventories
from deeptutor.subjects import document_quality_contracts as contracts
from deeptutor.subjects import document_quality_routing as routing
from deeptutor.subjects.workbench_errors import WorkbenchError
from tests.subject_workbench.test_dq01_contracts import _inventory, _ref
from tests.subject_workbench.test_dq01_inventory import _record


def _region(text, box=(.1, .2, .9, .4), **kwargs):
    return dict(kind="body", required=True, bbox=list(box), region_status="located",
                text=text, **kwargs)


def _assess(inv, text, refs=None):
    return quality.assess(candidate_id="candidate", text=text, inventory=inv,
                          source_refs=refs if refs is not None else [inv["source_ref"]])


def test_repeated_body_and_bottom_condition_remain_required():
    rows = inventories.pdf_regions([
        {"text": "Assume n is positive.", "bbox": [.1, .3, .9, .4]},
        {"text": "Do not use the formula when x = 0.", "bbox": [.1, .92, .9, .97]},
        {"text": "3", "bbox": [.5, .92, .6, .97]},
    ], repeated={"Assume n is positive."})
    assert all(row["required"] is True for row, _ in rows)


def test_text_without_physical_inventory_is_not_a_complete_page():
    inv = inventories.unit_inventory(_ref(), structural_text="Title", facts={})
    assert inv["scope_state"] != "complete"
    assert _assess(inv, "Title")["coverage_state"] != "covered"


def test_empty_refs_unknown_required_and_duplicate_occurrences_do_not_pass():
    inv = _inventory([_region("Required condition.")])
    assert not contracts.is_clear(_assess(inv, "", refs=[]))
    unknown = _inventory([{**_region("Unclassified content"), "required": None}])
    assert not contracts.is_clear(_assess(unknown, ""))
    repeated = _inventory([_region("Repeat this.", (.1, .1, .9, .2)),
                           _region("Repeat this.", (.1, .6, .9, .8))])
    assert not contracts.is_clear(_assess(repeated, "Repeat this."))


def test_region_scope_and_source_identity_are_enforced():
    inv = _inventory([_region("Top", (.1, .1, .9, .3)),
                      _region("Bottom", (.1, .7, .9, .9))])
    scoped = {**inv["source_ref"], "bbox": [0, 0, 1, .5]}
    assert _assess(inv, "Top", [scoped])["coverage_state"] == "covered"
    wrong = {**inv["source_ref"], "source_sha256": "e" * 64}
    assert not contracts.is_clear(_assess(inv, "Top\nBottom", [wrong]))


def test_corrupt_native_text_is_not_ground_truth_for_a_missing_region():
    inv = _inventory([_region("x\ufffd = \ue011")])
    result = _assess(inv, "$x_1 = 2$")
    assert result["coverage_state"] != "definite_gap"
    assert not contracts.is_clear(result)


def test_assessment_binds_distinct_occurrences_to_raw_codepoint_spans():
    inv = _inventory([_region("中文😀", (.1, .1, .9, .3)),
                      _region("中文😀", (.1, .6, .9, .8))])
    result = _assess(inv, "中文😀\n中文😀")
    matches = result["region_matches"]
    assert [m["candidate_span"] for m in matches] == [
        {"start": 0, "end": 3, "unit": "codepoint"},
        {"start": 4, "end": 7, "unit": "codepoint"},
    ]
    assert result["candidate_digest"] == contracts.digest("candidate-text", "中文😀\n中文😀")


def test_inventory_identity_includes_text_and_scope_and_rejects_unknown_schema():
    inv = _inventory([_region("First")])
    other = copy.deepcopy(inv)
    other.pop("inventory_id")
    other["region_texts"][other["regions"][0]["region_id"]] = "Other"
    assert contracts.inventory(other, allow_internal=True)["inventory_id"] != inv["inventory_id"]
    with pytest.raises(WorkbenchError):
        contracts.inventory({**inv, "schema_version": 999})
    with pytest.raises(WorkbenchError):
        contracts.region({**inv["regions"][0], "required": 1})


def test_pending_summary_includes_disputed_stale_and_missing_quality():
    good = _assess(_inventory([_region("Body")]), "Body")
    for bad in ({**good, "fidelity_state": "disputed"}, {**good, "stale": True}):
        assert not contracts.is_clear(bad)
        assert contracts.quality_summary([bad])["quality_pending"] is True
    assert contracts.quality_summary([good, None])["quality_pending"] is True


def test_pptx_table_reads_cells_and_single_file_uses_slide_text(tmp_path):
    path = tmp_path / "table.pptx"
    prs = Presentation()
    slide = prs.slides.add_slide(prs.slide_layouts[6])
    table = slide.shapes.add_table(2, 2, Inches(1), Inches(1), Inches(6), Inches(2)).table
    for cell, text in zip([table.cell(0, 0), table.cell(0, 1), table.cell(1, 0), table.cell(1, 1)],
                          ["Element", "Charge", "Na", "+1"]):
        cell.text = text
    prs.save(path)
    record = _record(path, fmt="pptx")
    inv = inventories.material_inventory("s", record["material_id"], record,
                                         {"blocks": []}, path=path)
    assert "[table]" not in "\n".join(inv["region_texts"].values())
    assert "Charge" in "\n".join(inv["region_texts"].values())
    assert inv["units"][0]["source_ref"]["slide_id"]


def test_single_file_slide_content_is_not_mistaken_for_empty(monkeypatch):
    ref = {**_ref(), "unit_kind": "slide", "slide_id": "256", "slide_order": 1}
    inv = _inventory([_region("Required slide body.")], ref=ref)
    monkeypatch.setattr(routing, "material_inventory_for_routing", lambda *a, **k: inv)
    targets, _ = routing.single_file_repair_targets("s", ref["material_id"],
        {"blocks": [{"slide": 1, "text": "Required slide body."}]}, {}, source_suffix=".pptx")
    assert targets == []


def _plan_payload(fusion, **extra):
    return {"expected_fusion_revision": fusion["fusion_revision"],
            "expected_document_revision": fusion["document_revision"],
            "expected_alignment_revision": fusion["alignment_revision"],
            "mode": "all_problems", **extra}


def test_plan_rejects_partly_invalid_selection(wb_client, wb_subject, no_worker):
    from tests.subject_workbench.test_document_fusion_publication import _confirmed_and_built
    doc, _, fusion = _confirmed_and_built(wb_client, wb_subject)
    segment = fusion["units"][0]["segments"][0]["segment_id"]
    url = f"/api/v1/subjects/{wb_subject.subject_id}/document-pairs/{doc['document_id']}/fusion/review-plan"
    result = wb_client.post(url, json=_plan_payload(fusion, mode="selected", segment_ids=[segment, "missing"]))
    assert result.status_code == 400


def test_plan_routes_secondary_candidate_to_its_own_source(wb_client, wb_subject, no_worker, monkeypatch):
    from tests.subject_workbench.test_document_fusion_contracts import _confirm_pair
    from deeptutor.subjects import document_fusion, document_pair_sources
    doc, confirmed = _confirm_pair(wb_client, wb_subject)
    views = document_pair_sources.pair_source_views(wb_subject.subject_id, doc, for_alignment=True)
    slide = views["sources"]["pptx"]["units"][0]
    slide["text"] = slide["adopted_text"] = "Fragment"
    monkeypatch.setattr(document_pair_sources, "pair_source_views", lambda *a, **k: views)
    fusion = document_fusion.build_candidates(wb_subject.subject_id, doc["document_id"],
        request_id=str(uuid.uuid4()), expected_revision=confirmed["document"]["collection_revision"],
        expected_document_revision=confirmed["document"]["revision"],
        expected_alignment_revision=confirmed["alignment"]["revision"])
    plan = routing.fusion_review_plan(wb_subject.subject_id, doc["document_id"], **_plan_payload(fusion))
    target = next(t for t in plan["targets"] if t["action"] == "transcribe")
    assert target["unit_ref"]["material_id"] == slide["material_id"]
    assert target["candidate_id"]


def test_manual_paste_of_known_fragment_cannot_bypass_partial_publish(wb_client, wb_subject, no_worker, monkeypatch):
    from tests.subject_workbench.test_dq01_integration import _shortfall_pair
    from deeptutor.subjects import document_fusion
    doc, fusion = _shortfall_pair(wb_client, wb_subject, monkeypatch)
    segment = next(s for u in fusion["units"] for s in u["segments"]
                   if any(contracts.is_gap(c["quality_assessment"]) for c in s["candidates"]))
    url = f"/api/v1/subjects/{wb_subject.subject_id}/document-pairs/{doc['document_id']}/fusion"
    selected = wb_client.patch(url + "/selection", json={
        **{k: v for k, v in _plan_payload(fusion).items() if k != "mode"},
        "request_id": str(uuid.uuid4()), "logical_unit_id": segment["logical_unit_id"],
        "segment_id": segment["segment_id"], "text": "Chapter 1"})
    assert selected.status_code == 200, selected.text
    publish = wb_client.post(url + "/publish", json={
        **{k: v for k, v in _plan_payload(selected.json()).items() if k != "mode"},
        "request_id": str(uuid.uuid4())})
    assert publish.status_code == 409, publish.text


def test_plan_rejects_changed_source_even_when_draft_revision_matches(wb_client, wb_subject, no_worker):
    from tests.subject_workbench.test_document_fusion_publication import _confirmed_and_built
    from tests.subject_workbench.test_document_pair_index_selection import _save_text
    doc, _, fusion = _confirmed_and_built(wb_client, wb_subject)
    secondary = next(v for v in doc["variants"] if v["format"] == "pptx")
    _save_text(wb_subject, {"material_id": secondary["material_id"], "revision": secondary["material_revision"]}, "New content")
    url = f"/api/v1/subjects/{wb_subject.subject_id}/document-pairs/{doc['document_id']}/fusion/review-plan"
    result = wb_client.post(url, json=_plan_payload(fusion))
    assert result.status_code == 409, result.text


def test_unknown_inventory_still_gets_shared_shortfall_signal():
    unknown = _inventory([], scope="unknown")
    rows = quality.apply_shortfall([{"candidate_id": name, "text": text,
        "quality_assessment": _assess(unknown, text)} for name, text in
        [("short", "Title"), ("long", "Full body with actual conditions. " * 8)]])
    assert rows[0]["quality_assessment"]["coverage_state"] == "suspected_gap"
    assert rows[1]["quality_assessment"]["coverage_state"] == "unknown"


def test_replay_decisions_precede_labels_and_rejection_lengths(tmp_path, monkeypatch):
    from pathlib import Path
    from scripts import check_document_quality_evidence as replay
    evidence = tmp_path / "inputs"
    chapter = evidence / "chapter-1"
    chapter.mkdir(parents=True)
    ref = {**_ref(), "variant_id": "v1"}
    candidate = {"candidate_id": "short", "text": "Title", "source_unit_refs": [ref]}
    long = {**candidate, "candidate_id": "long", "text": "Long source content. " * 20}
    source = {**ref, "source_facts": {"facts_known": False}, "structural_text": ""}
    (chapter / "pdf-source-view.json").write_text(json.dumps({"units": [source]}))
    (chapter / "pptx-source-view.json").write_text(json.dumps({"units": []}))
    (chapter / "fusion-with-visual.json").write_text(json.dumps({"units": [{"logical_unit_id": "u", "segments": [
        {"segment_id": "s", "sources": [ref], "candidates": [candidate, long]}]}]}))
    rejection = evidence / "completeness-rejections.json"
    rejection.write_text(json.dumps({"rows": [{"chapter": 1, "page": 1, "chosen_characters": 99999,
                                               "largest_candidate_characters": 1}]}))
    out = tmp_path / "result"
    original_load, original_calculate = replay._load, replay._calculate
    calculated = []
    def calculate(data):
        result = original_calculate(data)
        calculated.append(True)
        return result
    def load(path):
        if path.name in {"completeness-rejections.json", "human-audit.json"}:
            assert calculated
        return original_load(path)
    monkeypatch.setattr(replay, "_calculate", calculate)
    monkeypatch.setattr(replay, "_load", load)
    assert replay.main(["--evidence", str(evidence), "--out", str(out)]) == 0
    result = json.loads((out / "replay-24.json").read_text())["rows"][0]
    assert result["risk"]["code"] == "cross_source_shortfall"
    assert result["next_route"] == "verify"
    with pytest.raises(SystemExit):
        replay.main(["--evidence", str(evidence), "--out", str(Path(replay.REPO) / "data" / "bad-review")])


def test_pdf_visual_body_is_not_covered_by_title(tmp_path):
    import io
    from PIL import Image
    image = io.BytesIO()
    Image.new("RGB", (300, 300), "black").save(image, format="PNG")
    path = tmp_path / "image.pdf"
    pdf = pymupdf.open()
    page = pdf.new_page()
    page.insert_text((72, 60), "Title")
    page.insert_image(pymupdf.Rect(72, 150, 400, 500), stream=image.getvalue())
    pdf.save(path)
    pdf.close()
    record = _record(path)
    inv = inventories.material_inventory("s", record["material_id"], record, {}, path=path)
    assessment = _assess(inv, "Title", [inv["units"][0]["source_ref"]])
    assert not contracts.is_clear(assessment)
    assert any(i["code"] == "source_visual_unreviewed" for i in assessment["issues"])


def test_fusion_quality_cannot_follow_a_changed_candidate_text():
    from deeptutor.subjects import document_fusion_contracts as fusion_contracts
    inv = _inventory([_region("Verified body")])
    ref = {**inv["source_ref"], "variant_id": "variant"}
    old = _assess(inv, "Verified body")
    candidate = fusion_contracts.candidate({"variant_id": "variant", "text": "Different body",
        "source_unit_refs": [ref], "quality_assessment": old}, segment_id="s", logical_unit_id="u")
    assert candidate["quality_assessment"]["stale"] is True
    assert not contracts.is_clear(candidate["quality_assessment"])


def test_code_indentation_difference_never_auto_adopts_even_with_covered_sources(wb_client, wb_subject, no_worker, monkeypatch):
    from tests.subject_workbench.test_document_fusion_contracts import _confirm_pair
    from tests.subject_workbench.test_document_fusion_rules import _views_for
    from deeptutor.subjects import document_pair_sources, document_fusion
    doc, confirmed = _confirm_pair(wb_client, wb_subject)
    views = _views_for(doc, confirmed["alignment"], ["def f():\n    return 1", "same"],
                       ["def f():\nreturn 1", "same"])
    for view in views["sources"].values():
        view["units"][0]["source_regions"][0]["kind"] = "code"
    monkeypatch.setattr(document_pair_sources, "pair_source_views", lambda *a, **k: views)
    result = document_fusion.build_candidates(wb_subject.subject_id, doc["document_id"],
        request_id=str(uuid.uuid4()), expected_revision=confirmed["document"]["collection_revision"],
        expected_document_revision=confirmed["document"]["revision"],
        expected_alignment_revision=confirmed["alignment"]["revision"])
    segment = result["units"][0]["segments"][0]
    assert all(contracts.is_clear(c["quality_assessment"]) for c in segment["candidates"])
    assert segment["selection"] is None


def test_model_proposed_box_cannot_be_labeled_located():
    with pytest.raises(WorkbenchError):
        contracts.region({**_region("Body"), "source_ref": _ref(), "evidence_kind": "model_proposal"})
