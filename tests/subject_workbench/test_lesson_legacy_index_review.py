"""DL-02 compatibility: old imported lecture evidence must not cross-link concepts."""
import uuid

from deeptutor.subjects import lectures, lecture_projection, material_catalog, source_anchors, study_extract
from tests.subject_workbench.test_sd07_review import detector, _start, _detect


def test_old_cleaned_lecture_exam_claims_only_attach_located_concepts(wb_client, wb_subject, detector):
    sid = wb_subject.subject_id
    lid, _preview, revision = _start(wb_client, wb_subject,
        text="老师：甲知识点今年必考。\n\n老师：乙知识点今年不考。")
    detected = _detect(sid, lid, revision)
    assert detected["job"]["status"] == "completed"
    row = lectures.get_lecture_detail(sid, lid)["lecture"]
    response = wb_client.post(f"/api/v1/subjects/{sid}/lectures/{lid}/imports", json={
        "request_id": str(uuid.uuid4()), "expected_revision": row["revision"],
        "raw_revision": row["raw_revision"], "clean_revision": row["clean_revision"],
        "confirm_teaching_content": True, "index_mode": "highlights"})
    assert response.status_code == 202, response.text
    mid = response.json()["material"]["material_id"]
    record = material_catalog.find_material(sid, mid)[0]
    assert record["representation"] == "cleaned_transcript"
    source = study_extract.source_materials(sid, [mid])[0]
    concepts = {}
    blocks = []
    for name in ("甲知识点", "乙知识点"):
        block = next(b for b in source["blocks"] if name in b["text"])
        blocks.append(block["id"])
        concepts[name] = {"name": name, "source_refs": [source_anchors.build_anchor(sid, record, block, name)]}
    assert len(set(blocks)) == 2, source["blocks"]
    concepts["没有出处的概念"] = {"name": "没有出处的概念", "source_refs": []}
    projected = lecture_projection.study_signals(sid, source, concepts)
    assert {r["claim"]: r["concept_names"] for r in projected} == {
        "required": ["甲知识点"], "excluded": ["乙知识点"]}
