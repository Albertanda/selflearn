import asyncio
import hashlib
import json
import uuid

import pytest

from deeptutor.subjects import exam_rows, material_pages, source_ocr, source_preparation
from tests.subject_workbench.test_sd04_pages import _pdf
from tests.subject_workbench.test_source_preparation import _upload


def wire():
    return json.dumps({"rows": [
        {"question": "2(a)", "script": "print", "role": "stem", "text": "For x < 0, find f(x).", "bbox": [0,.2,1,.3]},
        {"question": "2(a)", "script": "handwriting", "role": "working", "text": "x² − 1", "bbox": [.2,.4,.8,.6]},
        {"question": "", "script": "unknown", "role": "unknown", "text": "[UNREADABLE] kg", "bbox": None},
    ]})


def test_rows_bind_to_physical_page_crop_and_do_not_guess():
    sha = "1" * 64
    rows = exam_rows.decode_reply(wire(), source_sha256=sha, page=2, crop_bbox=[0,.5,.5,1])
    assert rows[0]["bbox"] == [0,.6,.5,.65] and rows[1]["bbox"] == [.1,.7,.4,.8]
    assert rows[2]["bbox"] is None and rows[2]["question"] == "" and rows[2]["text"].endswith(" kg")
    assert all(row["page"] == 2 for row in rows)
    assert rows[1]["id"] != exam_rows.decode_reply(wire(), source_sha256=sha, page=1)[1]["id"]
    for invalid in ('{"rows":[],"rows":[]}', 'prefix' + wire(), wire()[:-1]):
        with pytest.raises(ValueError):
            exam_rows.decode_reply(invalid, source_sha256=sha, page=2)
    assert not exam_rows.eligible({"kind":"textbook","filename":"scan.pdf"})


def test_verified_source_rows_preview_edit_revoke_and_refresh(wb_client, wb_subject, tmp_path, monkeypatch):
    sid = wb_subject.subject_id
    data = _pdf(tmp_path / "worksheet.pdf", 2)
    rec = _upload(wb_client, wb_subject, "worksheet.pdf", data, "application/pdf", "assignment")
    mid = rec["material_id"]
    asyncio.run(source_preparation.prepare_materials(sid, [mid], operation="upload"))
    sha = hashlib.sha256(data).hexdigest()
    result = source_ocr.OcrResult("complete", wire(), model="local-model", image_sha256="2" * 64)
    for _ in range(2):
        converted = source_ocr._exam_transcript(sid, sha, 2, result)
        assert converted.status == "needs_review" and "【2(a) · 推导 · 手写】" in converted.text
    partial = source_ocr.OcrResult("partial", wire()[:-2], reason="output_truncated", usage={"output":42})
    assert source_ocr._exam_transcript(sid, sha, 2, partial).usage == {"output":42}
    assert not source_ocr._exam_transcript(sid, sha, 1, partial).text
    def preview():
        data = material_pages.document_preview(sid, mid)
        return data, data["units"][1]
    p, u = preview()
    assert p["units"][0].get("exam_rows") == []
    assert len(u["exam_rows"]) == 3 and all(len(r["evidence"]) == 1 for r in u["exam_rows"])
    a, b, _ = u["exam_rows"]
    endpoint = f"/api/v1/subjects/{sid}/materials/{mid}/pages"
    for context in (True, False):
        image = wb_client.get(f"{endpoint}/2/exam-rows/{a['id']}/image", params={"context":str(context).lower()})
        assert image.status_code == 200 and image.content.startswith(b"\x89PNG")
    def apply(row, action, text=None, override=None):
        p, u = preview()
        req = dict(request_id=str(uuid.uuid4()), expected_material_revision=p["material_revision"],
                   expected_source_sha256=p["source_sha256"], expected_parse_revision=p["parse_revision"],
                   expected_effective_text_signature=p["effective_text_signature"], expected_page_review_revision=u["review_revision"],
                   action=action, candidate_id=row["id"], locator={"page":2})
        if action == "confirm":
            del req["candidate_id"], req["expected_page_review_revision"]
            req["accept_partial"] = True
        if text is not None:
            req["exam_text"] = text
        req.update(override or {})
        return wb_client.post(endpoint + "/review", json=req), req
    res, req = apply(a, "adopt_exam_row")
    assert res.status_code == 200, res.text
    assert wb_client.post(endpoint+"/review",json=req).json()["duplicate"]
    corrected = {"question":"2(b)", "role":"answer", "script":"print"}
    assert apply(b, "edit_exam_row", "x² − 2", {"exam_attribution":corrected})[0].status_code == 200
    assert apply(a, "revoke_exam_row")[0].status_code == 200
    _, u = preview()
    assert list(u["exam_decisions"]) == [b["id"]]
    assert u["exam_attributions"][b["id"]] == corrected and "【2(b) · 答案 · 印刷】" in u["text"]
    assert u["exam_rows"][1]["role"] == "working"
    assert "x² − 2" in u["text"] and "For x < 0" not in u["text"] and u["review_state"] == "unreviewed"
    assert apply(b,"edit_exam_row","bad",{"expected_page_review_revision":"stale"})[0].status_code == 409
    assert apply(a,"adopt_exam_row", override={"candidate_id": "exam_unknown"})[0].status_code == 409


    from deeptutor.subjects import material_reader, material_text, source_anchors
    from deeptutor.subjects.learning import citations, concepts
    from deeptutor.subjects.workbench_errors import WorkbenchError

    def row_anchor():
        record = material_reader.get_material(sid, mid)[1]
        view = material_text.resolve_material_text(sid, mid, record=record)
        block = next(item for item in view["blocks"] if item["id"] == b["id"])
        return source_anchors.build_anchor(
            sid, record, {**block, "text_revision": view["text_revision"]}, "x² − 2"
        )

    draft = row_anchor()
    assert source_anchors.resolve_anchor(sid, draft)["url"].endswith("/text-preview")
    response, _ = apply(b, "confirm")
    assert response.status_code == 200, response.text
    anchor = row_anchor()
    assert source_anchors.resolve_anchor(sid, draft)["status"] == "stale"
    assert source_anchors.resolve_anchor(sid, anchor)["url"].endswith("/file#page=2")
    unit = {
        "material_id": mid, "block_id": anchor["block_id"], "text": anchor["quote"],
        "material_revision": anchor["material_revision"], "text_revision": anchor["text_revision"],
        "source_sha256": anchor["artifact_sha256"], "mapping": "user_edited_unlocated", "page": 2,
    }
    ref = citations.source_ref_for_unit(sid, unit)
    assert ref["locator"] == {"kind": "page", "page": 2}
    assert citations.refresh_ref(sid, ref) == ref
    assert concepts.refs_validity(sid, [ref]) == "current"
    with pytest.raises(WorkbenchError):
        citations.refresh_ref(sid, {**ref, "locator": {"kind": "page", "page": 1}})
    with monkeypatch.context() as missing:
        missing.setattr(exam_rows, "readings", lambda *args: [])
        assert source_anchors.resolve_anchor(sid, anchor)["url"].endswith("/text-preview")
        assert citations.source_ref_for_unit(sid, unit)["locator"] == {"kind": "unlocated"}
        assert concepts.refs_validity(sid, [ref]) == "stale"
        with pytest.raises(WorkbenchError):
            citations.refresh_ref(sid, ref)
    assert apply(b, "revoke_exam_row")[0].status_code == 200
    assert source_anchors.resolve_anchor(sid, anchor)["status"] == "stale"
    assert concepts.refs_validity(sid, [ref]) == "stale"

def test_two_rows_in_one_block_independent_regression():
    sha = "5" * 64
    rows = [{**r, "evidence": []} for r in exam_rows.decode_reply(wire(), source_sha256=sha, page=2)]
    a, b, _ = rows
    before = a["text"] + "\n" + b["text"] + "\nother text"
    base = [{"id":"old", "page":2, "text":before}]
    unit = {"current_blocks":base, "parse_blocks":[]}
    reviewed = {}
    exam_rows.decide(reviewed, unit, a, "edit_exam_row", "first correction")
    exam_rows.decide(reviewed, unit, b, "edit_exam_row", "second correction")
    assert len(reviewed["blocks"]) == 1
    projected = exam_rows.project_decisions(base, reviewed)
    assert projected == reviewed["blocks"] and projected[0]["text"].endswith("other text")
    exam_rows.decide(reviewed, unit, a, "revoke_exam_row")
    assert reviewed["blocks"][0]["text"].startswith(a["text"])
    assert "second correction" in reviewed["blocks"][0]["text"]
    assert before == base[0]["text"]


def test_cached_readings_shared_only_when_rendered_text_and_identity_match(wb_subject, wb_subject_b):
    sha = "7" * 64
    result = source_ocr.OcrResult("complete", wire(), model="local", image_sha256="4" * 64)
    page = source_ocr._exam_transcript(wb_subject.subject_id, sha, 2, result)
    cached = {"source_sha256":sha, "page_idx":1, "_exam_evidence":page.exam_evidence,
              "text":"【PDF第2页派生OCR，需人工核对】\n"+page.text}
    rec = {"kind":"past_exam","filename":"test.pdf","sha256":sha}
    source_ocr.restore_exam_rows(wb_subject_b.subject_id, sha, 2, {**cached, "text":"altered"})
    source_ocr.restore_exam_rows(wb_subject_b.subject_id, sha, 1, cached)
    assert exam_rows.readings(wb_subject_b.subject_id, rec, 2) == []
    source_ocr.restore_exam_rows(wb_subject_b.subject_id, sha, 2, cached)
    assert len(exam_rows.readings(wb_subject_b.subject_id, rec, 2)) == 3
