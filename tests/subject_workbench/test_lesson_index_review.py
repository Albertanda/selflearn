"""Independent DL-02 integration review: evidence-to-concept associations."""
from __future__ import annotations

import pytest

from deeptutor.subjects import lesson_emphasis, lesson_signal_indexing, lesson_signal_publication, material_catalog, source_anchors, study_extract
from tests.subject_workbench.test_lesson_jobs import detector, start, response
from tests.subject_workbench.test_lesson_snapshots import grouped


def test_exam_claims_only_attach_concepts_grounded_in_the_same_signal_block(wb_subject,detector,monkeypatch):
    sid=wb_subject.subject_id
    lesson,_=grouped(wb_subject,["老师：甲知识点今年必考。","老师：乙知识点今年不考。"])
    async def detect(window,*,max_tokens,on_send):
        on_send();detector.append(window["window_id"])
        return response([{"topic":"甲知识点" if "甲" in b["text"] else "乙知识点",
                          "content":"教师的范围说明","signal_kind":"explicit_exam" if "甲" in b["text"] else "excluded_exam",
                          "evidence":[{"block_id":b["id"]}],"year_basis":None} for b in window["blocks"]])
    monkeypatch.setattr(lesson_emphasis,"_request",detect)
    result=start(sid,lesson["lesson_id"])
    assert result["coverage"]["state"]=="complete"
    publication=lesson_signal_publication.get_publication(sid,lesson["lesson_id"])["active_publication"]
    mid=publication["material_id"]
    source=study_extract.source_materials(sid,[mid])[0]
    record=material_catalog.find_material(sid,mid)[0]
    concepts={}
    for name in ["甲知识点","乙知识点"]:
        block=next(b for b in source["blocks"] if name in b["text"] and b.get("id","").startswith("lsb_"))
        concepts[name]={"name":name,"aliases":[],"source_refs":[source_anchors.build_anchor(sid,record,block,name)]}
    # A concept with no supporting source must not inherit every examination claim.
    concepts["无出处概念"]={"name":"无出处概念","source_refs":[]}
    signals=lesson_signal_indexing.study_signals(sid,source,concepts)
    by_claim={s["claim"]:s["concept_names"] for s in signals}
    assert by_claim=={"required":["甲知识点"],"excluded":["乙知识点"]}
