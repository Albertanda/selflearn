"""P2-A/B: identity-preserving exam comparison and explicit confirmation scope."""
from __future__ import annotations

import asyncio
import hashlib
import json
import uuid

import pytest

from deeptutor.subjects import exam_rows, material_pages, material_text, source_preparation
from deeptutor.subjects.workbench_errors import WorkbenchError
from tests.subject_workbench.test_sd04_pages import _pdf
from tests.subject_workbench.test_source_preparation import _upload


def _rows():
    return {"rows": [
        {"question": "1.", "role": "stem", "script": "print",
         "text": "Find the surface equidistant from (1,1,-1) and y=-2.",
         "bbox": [0.05, 0.05, 0.95, 0.14]},
        {"question": "", "role": "working", "script": "handwriting",
         "text": "(x-1)^2+(y-1)^2+(z+1)^2=(y+2)^2", "bbox": [0.08, 0.18, 0.92, 0.25]},
        {"question": "", "role": "answer", "script": "handwriting",
         "text": "Paraboloid", "bbox": [0.35, 0.30, 0.55, 0.36]},
        {"question": "4.", "role": "stem", "script": "print",
         "text": "Find r(t) on the intersection with the plane 2x + 4y + z = 5.",
         "bbox": [0.05, 0.55, 0.95, 0.64]},
        {"question": "", "role": "working", "script": "handwriting",
         "text": "centered at origin", "bbox": [0.55, 0.70, 0.85, 0.76]},
        {"question": "", "role": "working", "script": "handwriting",
         "text": r"$\cancel{2x}+\cancel{4y}+x^2=\frac{5}{4}$", "bbox": [0.10, 0.80, 0.80, 0.88]},
    ]}


def _setup(wb_client, wb_subject, tmp_path):
    sid = wb_subject.subject_id
    data = _pdf(tmp_path / "p2-scope.pdf", 2)
    rec = _upload(wb_client, wb_subject, "p2-scope.pdf", data, "application/pdf", "assignment")
    mid = rec["material_id"]
    asyncio.run(source_preparation.prepare_materials(sid, [mid], operation="upload"))
    sha = hashlib.sha256(data).hexdigest()
    exam_rows.record_reply(
        sid, source_sha256=sha, page=2, raw=json.dumps(_rows()),
        image_sha256="3" * 64, model_identity="local-fixture",
    )
    return sid, mid, sha


def _preview(sid, mid, page=2):
    data = material_pages.document_preview(sid, mid, page_number=page, limit=1)
    return data, data["units"][0]


def _review(sid, mid, unit, *, action, row_id=None, partial=None, request_id=None,
            text=None, blocks=None, expected_revision=None):
    body = dict(
        request_id=request_id or str(uuid.uuid4()),
        expected_material_revision=unit["exam_comparison"]["source_sha256"] and
        material_pages.material_reader.get_material(sid, mid)[1]["revision"],
        expected_source_sha256=material_pages.material_reader.get_material(sid, mid)[1]["sha256"],
        expected_parse_revision=unit["parse_revision"],
        expected_effective_text_signature=unit.get("effective_text_signature") or
        material_pages.material_text.resolve_material_text(
            sid, mid, record=material_pages.material_reader.get_material(sid, mid)[1]
        )["effective_text_signature"],
        locator={"page": unit["page"]}, action=action,
    )
    if row_id is not None:
        body.update(candidate_id=row_id, expected_page_review_revision=unit["review_revision"])
    if text is not None:
        body["exam_text"] = text
    if blocks is not None:
        body["blocks"] = blocks
    if expected_revision is not None:
        body["expected_page_review_revision"] = expected_revision
    if partial is not None:
        body["accept_partial"] = partial
    return material_pages.review_page(sid, mid, **body)


def _adopt(sid, mid, unit, row, **kwargs):
    return _review(sid, mid, unit, action="adopt_exam_row", row_id=row["id"], **kwargs)


def test_confirmation_scope_is_separate_from_saved_row_decisions(wb_client, wb_subject, tmp_path):
    sid, mid, sha = _setup(wb_client, wb_subject, tmp_path)
    _, unit = _preview(sid, mid)
    answer = next(row for row in unit["exam_rows"] if row["role"] == "answer")
    result = _adopt(sid, mid, unit, answer)
    assert result["status"] == "unreviewed"
    assert result["page_review_revision"]
    _, after_adopt = _preview(sid, mid)
    assert after_adopt["review_state"] == "unreviewed"
    assert after_adopt["review_scope"] is None
    assert answer["id"] in after_adopt["exam_decisions"]
    assert after_adopt["exam_answer_eligibility"][answer["id"]]["answer_eligible"] is False

    with pytest.raises(WorkbenchError) as conflict:
        _review(sid, mid, after_adopt, action="confirm")
    assert "部分确认" in conflict.value.public()["detail"]
    _, unchanged = _preview(sid, mid)
    assert unchanged["review_scope"] is None

    confirmed = _review(sid, mid, after_adopt, action="confirm", partial=True)
    assert confirmed["review_scope"]["coverage"] == "partial"
    assert confirmed["review_scope"]["pending"]
    assert answer["id"] in confirmed["review_scope"]["confirmed_row_ids"]
    _, after_confirm = _preview(sid, mid)
    assert after_confirm["review_state"] == "confirmed"
    assert after_confirm["review_scope"]["coverage"] == "partial"
    # This synthetic single-receipt mixed crop has no independent basis for an answer attribution.
    assert after_confirm["exam_answer_eligibility"][answer["id"]]["answer_eligible"] is False
    assert after_confirm["exam_answer_eligibility"][answer["id"]]["reason"] == "no_same_question"
    assert any(block["id"] == answer["id"] and block["quality_reason"] == "exam_answer_unqualified"
               for block in after_confirm["review_blocks"])
    assert any("试卷待核" in row["text"] for row in after_confirm["review_blocks"])
    assert "Paraboloid" in after_confirm["text"]
    # A pending or unadopted reading remains an explicitly marked hint, not
    # ordinary body text from the wrong row.
    assert "centered at origin" not in after_confirm["confirmed_text"]
    assert "centered at origin" in json.dumps(after_confirm["review_scope"]["pending"], ensure_ascii=False)


def test_derivation_is_never_a_unique_answer_and_revoke_invalidates_scope(wb_client, wb_subject, tmp_path):
    sid, mid, sha = _setup(wb_client, wb_subject, tmp_path)
    _, unit = _preview(sid, mid)
    working = next(row for row in unit["exam_rows"] if "centered at origin" in row["text"])
    _adopt(sid, mid, unit, working)
    _, unit = _preview(sid, mid)
    confirmed = _review(sid, mid, unit, action="confirm", partial=True)
    assert confirmed["review_scope"]["coverage"] == "partial"
    _, after = _preview(sid, mid)
    assert after["exam_answer_eligibility"][working["id"]]["answer_eligible"] is False
    assert after["exam_answer_eligibility"][working["id"]]["reason"] == "role_not_answer"

    revoked = _review(sid, mid, after, action="revoke_exam_row", row_id=working["id"])
    assert revoked["status"] == "unreviewed"
    _, after_revoke = _preview(sid, mid)
    assert after_revoke["review_scope"] is None
    assert after_revoke["exam_answer_eligibility"][working["id"]]["answer_eligible"] is False
    assert "centered at origin" not in after_revoke["text"]


def test_scope_idempotency_and_version_conflicts_do_not_write(wb_client, wb_subject, tmp_path):
    sid, mid, sha = _setup(wb_client, wb_subject, tmp_path)
    _, unit = _preview(sid, mid)
    answer = next(row for row in unit["exam_rows"] if row["role"] == "answer")
    _adopt(sid, mid, unit, answer)
    _, unit = _preview(sid, mid)
    request_id = str(uuid.uuid4())
    expected = unit["review_revision"]
    first = _review(sid, mid, unit, action="confirm", partial=True, request_id=request_id,
                    expected_revision=expected)
    replay = _review(sid, mid, unit, action="confirm", partial=True, request_id=request_id,
                     expected_revision=expected)
    assert replay["duplicate"] is True
    assert replay["review_scope"]["scope_id"] == first["review_scope"]["scope_id"]
    with pytest.raises(WorkbenchError):
        _review(sid, mid, unit, action="confirm", partial=False, request_id=request_id,
                expected_revision=expected)
    with pytest.raises(WorkbenchError):
        _review(sid, mid, unit, action="confirm", partial=True, request_id=request_id,
                expected_revision="pgrev_other")
    _, before = _preview(sid, mid)
    with pytest.raises(WorkbenchError):
        material_pages.review_page(
            sid, mid, request_id=str(uuid.uuid4()),
            expected_material_revision=material_pages.material_reader.get_material(sid, mid)[1]["revision"],
            expected_source_sha256=material_pages.material_reader.get_material(sid, mid)[1]["sha256"],
            expected_parse_revision=before["parse_revision"],
            expected_effective_text_signature=before["effective_text_signature"],
            locator={"page": 2}, action="confirm", accept_partial=True,
            expected_page_review_revision="pgrev_stale",
        )


def test_api_accepts_exam_scope_version_without_candidate(wb_client, wb_subject, tmp_path):
    sid, mid, sha = _setup(wb_client, wb_subject, tmp_path)
    data, unit = _preview(sid, mid)
    answer = next(row for row in unit["exam_rows"] if row["role"] == "answer")
    _adopt(sid, mid, unit, answer)
    data, unit = _preview(sid, mid)
    endpoint = f"/api/v1/subjects/{sid}/materials/{mid}/pages/review"
    body = {
        "request_id": str(uuid.uuid4()),
        "expected_material_revision": data["material_revision"],
        "expected_source_sha256": data["source_sha256"],
        "expected_parse_revision": data["parse_revision"],
        "expected_effective_text_signature": data["effective_text_signature"],
        "expected_page_review_revision": unit["review_revision"],
        "locator": {"page": 2}, "action": "confirm", "accept_partial": True,
    }
    response = wb_client.post(endpoint, json=body)
    assert response.status_code == 200, response.text
    payload = response.json()
    assert payload["review_scope"]["coverage"] == "partial"


def test_new_receipt_stales_scope_but_preserves_saved_row_history(wb_client, wb_subject, tmp_path):
    sid, mid, sha = _setup(wb_client, wb_subject, tmp_path)
    _, unit = _preview(sid, mid)
    answer = next(row for row in unit["exam_rows"] if row["role"] == "answer")
    _adopt(sid, mid, unit, answer)
    _, unit = _preview(sid, mid)
    confirmed = _review(sid, mid, unit, action="confirm", partial=True)
    assert confirmed["review_scope"]["coverage"] == "partial"
    extra = _rows()
    extra["rows"].append({
        "question": "4.", "role": "stem", "script": "print",
        "text": "A later receipt adds a line.", "bbox": [0.05, 0.95, 0.95, 0.98],
    })
    exam_rows.record_reply(
        sid, source_sha256=sha, page=2, raw=json.dumps(extra),
        image_sha256="4" * 64, model_identity="local-later-receipt",
    )
    _, after = _preview(sid, mid)
    assert after["review_revision"] != confirmed["page_review_revision"]
    before_write = material_pages.read_state(sid)
    with pytest.raises(WorkbenchError):
        _review(sid, mid, after, action="confirm", partial=True,
                expected_revision=confirmed["page_review_revision"])
    assert material_pages.read_state(sid) == before_write
    assert after["scope_current"] is False
    assert after["fact_eligible"] is False
    assert after["review_state"] == "confirmed"
    assert answer["id"] in after["exam_decisions"]
    assert len(after["exam_rows"]) == len(unit["exam_rows"]) + 1



def test_whole_page_confirmation_cannot_insert_pending_handwriting(wb_client, wb_subject, tmp_path):
    sid, mid, _ = _setup(wb_client, wb_subject, tmp_path)
    _, unit = _preview(sid, mid)
    answer = next(row for row in unit["exam_rows"] if row["role"] == "answer")
    working = next(row for row in unit["exam_rows"] if "centered at origin" in row["text"])
    _adopt(sid, mid, unit, answer)
    _, unit = _preview(sid, mid)
    selected = unit["exam_decisions"][answer["id"]]
    before = material_pages.read_state(sid)
    with pytest.raises(WorkbenchError, match="revision_conflict"):
        _review(sid, mid, unit, action="edit_and_confirm", partial=True,
                blocks=[{"text": selected + "\n\n" + working["text"]}])
    assert material_pages.read_state(sid) == before

    saved = _review(sid, mid, unit, action="edit_and_confirm", partial=True, blocks=[{"text": selected}])
    _, confirmed = _preview(sid, mid)
    assert saved["scope_coverage"] == "partial"
    assert confirmed["scope_current"]
    assert confirmed["exam_decisions"][answer["id"]] == selected
    assert answer["id"] not in confirmed["review_scope"]["block_questions"]
    assert working["text"] not in confirmed["confirmed_text"]


def test_unrelated_exam_row_can_be_excluded_and_restored(wb_client, wb_subject, tmp_path):
    sid, mid, _ = _setup(wb_client, wb_subject, tmp_path)
    _, unit = _preview(sid, mid)
    answer = next(row for row in unit["exam_rows"] if row["role"] == "answer")
    working = next(row for row in unit["exam_rows"] if "centered at origin" in row["text"])
    _adopt(sid, mid, unit, answer)
    _, unit = _preview(sid, mid)
    with pytest.raises(WorkbenchError, match="revision_conflict"):
        _review(sid, mid, unit, action="ignore_exam_row", row_id=answer["id"])

    endpoint = f"/api/v1/subjects/{sid}/materials/{mid}/pages/review"
    data, unit = _preview(sid, mid)
    result = wb_client.post(endpoint, json={
        "request_id": str(uuid.uuid4()), "expected_material_revision": data["material_revision"],
        "expected_source_sha256": data["source_sha256"], "expected_parse_revision": data["parse_revision"],
        "expected_effective_text_signature": data["effective_text_signature"],
        "expected_page_review_revision": unit["review_revision"],
        "locator": {"page": 2}, "action": "ignore_exam_row", "candidate_id": working["id"],
    })
    assert result.status_code == 200, result.text
    _, ignored = _preview(sid, mid)
    assert ignored["exam_ignored_row_ids"] == [working["id"]]
    with pytest.raises(WorkbenchError, match="revision_conflict"):
        _adopt(sid, mid, ignored, working)
    confirmed = _review(sid, mid, ignored, action="confirm", partial=True)
    assert working["id"] in confirmed["review_scope"]["excluded_row_ids"]
    assert not any(item["row_id"] == working["id"] for item in confirmed["review_scope"]["pending"])
    _, after_confirmation = _preview(sid, mid)
    restored = _review(sid, mid, after_confirmation, action="restore_exam_row", row_id=working["id"])
    _, after_restore = _preview(sid, mid)
    assert restored["status"] == "unreviewed"
    assert after_restore["review_scope"] is None
    assert after_restore["exam_ignored_row_ids"] == []
    assert answer["id"] in after_restore["exam_decisions"]
    assert not any(exam_rows.pending_block(block) for block in after_restore["review_blocks"])
    next_confirmation = _review(sid, mid, after_restore, action="confirm", partial=True)
    assert working["id"] not in next_confirmation["review_scope"]["excluded_row_ids"]
    assert any(item["row_id"] == working["id"] for item in next_confirmation["review_scope"]["pending"])


def test_unlocated_question_and_handwritten_fraction_stay_unresolved():
    crop = [0.0, 0.0, 1.0, 1.0]
    comparison = {
        "printed_questions": [
            {"question": "3.", "rows": [{"row_id": "q3", "bbox": [0.0, 0.2, 1.0, 0.4], "context_bbox": crop}]},
            {"question": "4.", "rows": [{"row_id": "q4", "bbox": [0.0, 0.5, 1.0, 0.7], "context_bbox": crop}]},
        ],
    }
    row = {"question": "", "context_bbox": crop, "role": "working", "script": "handwriting", "text": "3/6"}
    assert material_pages._exam_question(row, comparison) == ""
    assert material_pages._exam_question({**row, "bbox": [0.0, 0.3, 1.0, 0.6]}, comparison) == ""
    assert not material_pages._exam_decorative({**row, "bbox": [0.1, 0.92, 0.9, 0.98]})
    assert material_pages._exam_decorative({
        "question": "", "role": "unknown", "script": "print", "text": "3 of 6",
        "bbox": [0.1, 0.92, 0.9, 0.98],
    })



def test_scoped_whole_page_candidate_is_guarded_and_reversible(wb_client, wb_subject, tmp_path, monkeypatch):
    sid, mid, _ = _setup(wb_client, wb_subject, tmp_path)
    _, unit = _preview(sid, mid)
    answer = next(row for row in unit["exam_rows"] if row["role"] == "answer")
    _adopt(sid, mid, unit, answer)
    _, unit = _preview(sid, mid)
    selected = unit["exam_decisions"][answer["id"]]
    candidate = {
        "candidate_id": "exam-scope-test-page", "source_kind": "ocr", "quality": "complete",
        "review_required": False, "source_status": "ready", "risk": "none", "document_review": False,
    }
    monkeypatch.setattr(material_pages.pdf_page_candidates, "candidates_for_units",
                        lambda *args, **kwargs: {2: {"candidate": candidate, "versions": [candidate]}})
    candidate["text"] = selected + "\n\nCentered at origin."
    candidate["blocks"] = [{"id": "page_candidate_1", "text": candidate["text"], "page": 2}]
    before = material_pages.read_state(sid)
    with pytest.raises(WorkbenchError, match="revision_conflict"):
        _review(sid, mid, unit, action="adopt_candidate", row_id=candidate["candidate_id"], partial=True)
    assert material_pages.read_state(sid) == before

    candidate["text"] = selected
    candidate["blocks"][0]["text"] = selected
    adopted = _review(sid, mid, unit, action="adopt_candidate", row_id=candidate["candidate_id"], partial=True)
    _, current = _preview(sid, mid)
    assert adopted["scope_coverage"] == "partial"
    assert current["candidate_reversible"]
    assert current["scope_current"]
    _review(sid, mid, current, action="revoke_candidate", row_id=candidate["candidate_id"])
    _, reverted = _preview(sid, mid)
    assert reverted["review_state"] == "unreviewed"
    assert reverted["review_scope"] is None
    assert not reverted["candidate_reversible"]
    assert reverted["exam_decisions"][answer["id"]] == selected

    _review(sid, mid, reverted, action="confirm", partial=True)
    _, prior = _preview(sid, mid)
    assert prior["scope_current"]
    _review(sid, mid, prior, action="adopt_candidate", row_id=candidate["candidate_id"], partial=True)
    _, current = _preview(sid, mid)
    _review(sid, mid, current, action="revoke_candidate", row_id=candidate["candidate_id"])
    _, restored = _preview(sid, mid)
    assert restored["scope_current"]
    assert restored["confirmed_text"] == prior["confirmed_text"]
    revision = material_text.read_revision(sid, mid, restored["review_scope"]["text_revision"])
    assert any(row["id"] == answer["id"] for row in revision["blocks"])
    assert any(exam_rows.pending_block(row) for row in revision["blocks"])




def test_exam_scope_on_other_page_survives_row_changes(wb_client, wb_subject, tmp_path):
    sid, mid, sha = _setup(wb_client, wb_subject, tmp_path)
    exam_rows.record_reply(
        sid, source_sha256=sha, page=1, raw=json.dumps(_rows()),
        image_sha256="5" * 64, model_identity="local-first-page",
    )
    _, page_one = _preview(sid, mid, page=1)
    answer = next(row for row in page_one["exam_rows"] if row["role"] == "answer")
    _adopt(sid, mid, page_one, answer)
    _, page_one = _preview(sid, mid, page=1)
    _review(sid, mid, page_one, action="confirm", partial=True)
    _, first_confirmed = _preview(sid, mid, page=1)
    assert first_confirmed["scope_current"]

    _, page_two = _preview(sid, mid)
    working = next(row for row in page_two["exam_rows"] if row["role"] == "working")
    _adopt(sid, mid, page_two, working)
    _, first_after = _preview(sid, mid, page=1)
    assert first_after["scope_current"]
    assert first_after["confirmed_text"] == first_confirmed["confirmed_text"]
    assert first_after["review_revision"] == first_confirmed["review_revision"]
    assert first_after["review_scope"]["text_revision"] != first_confirmed["review_scope"]["text_revision"]


def test_explicit_replacement_excludes_old_reading_from_current_scope():
    first = {"id": "first", "question": "1", "role": "answer",
             "text": "Parabola", "script": "handwriting"}
    last = {**first, "id": "last", "text": "Paraboloid"}
    conflict = {"conflict_id": "comparison", "kind": "reading_conflict",
                "row_ids": ["first", "last"], "resolved_by_row_id": "last"}
    comparison = {"rows": [first, last], "conflicts": [conflict]}
    history = [{"row_id": "first", "action": "adopt_exam_row", "selected_text": "Parabola"}]
    entry = {"exam_decisions": {"last": {"replaced_row_id": "first"}}, "exam_decision_history": history}
    scope = material_pages._exam_scope(
        "fixture", {"sha256": "sha", "revision": "revision"}, 1, {"exam_comparison": comparison},
        entry, accept_partial=False,
    )
    assert scope["coverage"] == "complete"
    assert scope["pending"] == []
    assert scope["confirmed_row_ids"] == ["last"]
    assert scope["excluded_row_ids"] == ["first"]
    assert entry["exam_decision_history"] == history
    assert comparison["rows"] == [first, last]
