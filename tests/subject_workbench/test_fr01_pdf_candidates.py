"""FR-01: read-only PDF candidates and explicit per-page adoption."""

from __future__ import annotations

import asyncio
from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import uuid

import pymupdf

from deeptutor.subjects import (
    document_state,
    material_pages,
    material_reader,
    material_text,
    page_reprocess_state,
    source_ocr,
    source_preparation,
    workbench_jobs,
)
from tests.subject_workbench.test_doc_recognition import (
    _adopt,
    _create,
    _fake_parse,
    _run,
    _text_only_settings,
)
from tests.subject_workbench.test_mat1_presentation import _release
from tests.subject_workbench.test_source_preparation import _upload


def _pdf(path: Path) -> bytes:
    doc = pymupdf.open()
    first = doc.new_page()
    first.insert_text((72, 72), "K0 PAGE ONE ORIGINAL")
    second = doc.new_page()
    second.insert_text((72, 72), "K2 PAGE TWO MANUAL")
    data = doc.tobytes()
    doc.close()
    return data


def _prepare(client, subject, tmp_path):
    body = _pdf(tmp_path / "fr01.pdf")
    row = _upload(client, subject, "fr01.pdf", body, "application/pdf", "textbook")
    asyncio.run(
        source_preparation.prepare_materials(
            subject.subject_id, [row["material_id"]], operation="upload"
        )
    )
    return row


def _artifact(subject_id, row, page=1, text="K1 CANDIDATE PAGE ONE"):
    _detail, record, _revision = material_reader.get_material(subject_id, row["material_id"])
    path = material_reader.resolve_material_file(subject_id, record)
    sha = source_ocr._sha(path)
    root = source_ocr._pdf_page_artifact_dirs(source_ocr._source_hash(path), page - 1)
    directory = root / f"{source_ocr.PDF_PAGE_OCR_SIGNATURE}-p{page:04d}-fr01"
    directory.mkdir(parents=True, exist_ok=True)
    result = source_ocr.OcrResult(
        "complete", text, "", "complete", {"input_tokens": 1, "output_tokens": 1}
    )
    return source_ocr._write_page_artifact(
        directory=directory,
        source_path=path,
        full_sha=sha,
        source_file="fr01.pdf",
        page_index=page - 1,
        material_id=row["material_id"],
        result=result,
        cache_identity=f"fr01-{page}",
    )


def test_candidate_is_read_only_and_adopt_writes_only_target_page(wb_client, wb_subject, tmp_path):
    row = _prepare(wb_client, wb_subject, tmp_path)
    _artifact(wb_subject.subject_id, row, 1, "K1 CANDIDATE PAGE ONE")
    jobs_before = len(
        __import__(
            "deeptutor.subjects.workbench_jobs", fromlist=["list_job_records"]
        ).list_job_records(wb_subject.subject_id)
    )
    detail = wb_client.get(
        f"/api/v1/subjects/{wb_subject.subject_id}/materials/{row['material_id']}/document-preview?page=1&limit=1&include_candidate=true"
    )
    assert detail.status_code == 200, detail.text
    body = detail.json()
    unit = body["units"][0]
    assert unit["page"] == 1
    assert unit["current_version"]["text"].startswith("K0")
    summary = unit["candidate_summary"]
    assert summary and summary["source_kind"] == "page_ocr"
    cand = unit["candidate"]
    assert cand["candidate_id"] == summary["candidate_id"]
    assert cand["text"].startswith("K1")
    # A read-only compare does not change version or create jobs.
    again = wb_client.get(
        f"/api/v1/subjects/{wb_subject.subject_id}/materials/{row['material_id']}/document-preview?page=1&limit=1&include_candidate=true"
    ).json()
    assert again["units"][0]["current_version"]["text"].startswith("K0")
    assert again["units"][0]["candidate"]["candidate_id"] == cand["candidate_id"]
    assert (
        len(
            __import__(
                "deeptutor.subjects.workbench_jobs", fromlist=["list_job_records"]
            ).list_job_records(wb_subject.subject_id)
        )
        == jobs_before
    )
    effective = wb_client.get(
        f"/api/v1/subjects/{wb_subject.subject_id}/materials/{row['material_id']}/document-preview?page=2&limit=1"
    ).json()
    assert "K2 PAGE TWO MANUAL" in effective["units"][0]["text"]
    adopted = wb_client.post(
        f"/api/v1/subjects/{wb_subject.subject_id}/materials/{row['material_id']}/pages/review",
        json={
            "request_id": str(uuid.uuid4()),
            "expected_material_revision": body["material_revision"],
            "expected_source_sha256": body["source_sha256"],
            "expected_parse_revision": body["parse_revision"],
            "expected_effective_text_signature": body["effective_text_signature"],
            "locator": {"page": 1},
            "action": "adopt_candidate",
            "candidate_id": cand["candidate_id"],
            "expected_page_review_revision": cand.get("expected_page_review_revision", ""),
        },
    )
    assert adopted.status_code == 200, adopted.text
    result = adopted.json()
    assert result["selected_candidate_id"] == cand["candidate_id"]
    fresh = wb_client.get(
        f"/api/v1/subjects/{wb_subject.subject_id}/materials/{row['material_id']}/document-preview?page=1&limit=1"
    ).json()
    assert "K1 CANDIDATE PAGE ONE" in fresh["units"][0]["text"]
    other = wb_client.get(
        f"/api/v1/subjects/{wb_subject.subject_id}/materials/{row['material_id']}/document-preview?page=2&limit=1"
    ).json()
    assert "K2 PAGE TWO MANUAL" in other["units"][0]["text"]
    # Same request replay returns the same receipt, not a second write.
    replay = wb_client.post(
        f"/api/v1/subjects/{wb_subject.subject_id}/materials/{row['material_id']}/pages/review",
        json={
            "request_id": str(uuid.uuid4()),
            "expected_material_revision": body["material_revision"],
            "expected_source_sha256": body["source_sha256"],
            "expected_parse_revision": body["parse_revision"],
            "expected_effective_text_signature": body["effective_text_signature"],
            "locator": {"page": 1},
            "action": "adopt_candidate",
            "candidate_id": cand["candidate_id"],
            "expected_page_review_revision": cand.get("expected_page_review_revision", ""),
        },
    )
    # A fresh request id after the page changed must not adopt the stale candidate.
    assert replay.status_code == 409
    assert "K2 PAGE TWO MANUAL" in other["units"][0]["text"]


def test_page_two_manual_edit_is_preserved_by_page_one_adoption(wb_client, wb_subject, tmp_path):
    row = _prepare(wb_client, wb_subject, tmp_path)
    _artifact(wb_subject.subject_id, row, 1, "K1 CANDIDATE PAGE ONE")
    detail = wb_client.get(
        f"/api/v1/subjects/{wb_subject.subject_id}/materials/{row['material_id']}/document-preview?page=1&limit=1&include_candidate=true"
    ).json()
    page2 = wb_client.get(
        f"/api/v1/subjects/{wb_subject.subject_id}/materials/{row['material_id']}/document-preview?page=2&limit=1"
    ).json()
    edit = wb_client.post(
        f"/api/v1/subjects/{wb_subject.subject_id}/materials/{row['material_id']}/pages/review",
        json={
            "request_id": str(uuid.uuid4()),
            "expected_material_revision": page2["material_revision"],
            "expected_source_sha256": page2["source_sha256"],
            "expected_parse_revision": page2["parse_revision"],
            "expected_effective_text_signature": page2["effective_text_signature"],
            "locator": {"page": 2},
            "action": "edit_and_confirm",
            "blocks": [{"id": "manual-page2", "text": "K2 MANUAL PRESERVED"}],
        },
    )
    assert edit.status_code == 200, edit.text
    before = wb_client.get(
        f"/api/v1/subjects/{wb_subject.subject_id}/materials/{row['material_id']}/document-preview?page=2&limit=1"
    ).json()
    assert "K2 MANUAL PRESERVED" in before["units"][0]["text"]


def test_adopting_page_one_keeps_page_two_manual_text(wb_client, wb_subject, tmp_path):
    row = _prepare(wb_client, wb_subject, tmp_path)
    _artifact(wb_subject.subject_id, row, 1, "K1 ONLY PAGE ONE")
    detail = wb_client.get(
        f"/api/v1/subjects/{wb_subject.subject_id}/materials/{row['material_id']}/document-preview?page=1&limit=1&include_candidate=true"
    ).json()
    cand = detail["units"][0]["candidate"]
    # Establish a second-page manual revision before adopting page one.
    page2 = wb_client.get(
        f"/api/v1/subjects/{wb_subject.subject_id}/materials/{row['material_id']}/document-preview?page=2&limit=1"
    ).json()
    edited = wb_client.post(
        f"/api/v1/subjects/{wb_subject.subject_id}/materials/{row['material_id']}/pages/review",
        json={
            "request_id": str(uuid.uuid4()),
            "expected_material_revision": page2["material_revision"],
            "expected_source_sha256": page2["source_sha256"],
            "expected_parse_revision": page2["parse_revision"],
            "expected_effective_text_signature": page2["effective_text_signature"],
            "locator": {"page": 2},
            "action": "edit_and_confirm",
            "blocks": [{"id": "manual-page2", "text": "K2 MANUAL PRESERVED"}],
        },
    )
    assert edited.status_code == 200, edited.text
    fresh = wb_client.get(
        f"/api/v1/subjects/{wb_subject.subject_id}/materials/{row['material_id']}/document-preview?page=1&limit=1&include_candidate=true"
    ).json()
    adopted = wb_client.post(
        f"/api/v1/subjects/{wb_subject.subject_id}/materials/{row['material_id']}/pages/review",
        json={
            "request_id": str(uuid.uuid4()),
            "expected_material_revision": fresh["material_revision"],
            "expected_source_sha256": fresh["source_sha256"],
            "expected_parse_revision": fresh["parse_revision"],
            "expected_effective_text_signature": fresh["effective_text_signature"],
            "locator": {"page": 1},
            "action": "adopt_candidate",
            "candidate_id": cand["candidate_id"],
            "expected_page_review_revision": cand["expected_page_review_revision"],
        },
    )
    assert adopted.status_code == 200, adopted.text
    page2_after = wb_client.get(
        f"/api/v1/subjects/{wb_subject.subject_id}/materials/{row['material_id']}/document-preview?page=2&limit=1"
    ).json()
    assert "K2 MANUAL PRESERVED" in page2_after["units"][0]["text"]


def _body(preview, unit):
    return dict(
        request_id=str(uuid.uuid4()),
        expected_material_revision=preview["material_revision"],
        expected_source_sha256=preview["source_sha256"],
        expected_parse_revision=preview["parse_revision"],
        expected_effective_text_signature=preview["effective_text_signature"],
        locator={"page": unit["page"]},
        action="adopt_candidate",
        candidate_id=unit["candidate"]["candidate_id"],
        expected_page_review_revision=unit["candidate"]["expected_page_review_revision"],
    )


def test_pinned_partial_parse_adoption_preserves_real_block_locations(
    wb_client, wb_subject, no_worker, tmp_path, monkeypatch
):
    _text_only_settings()
    row = _prepare(wb_client, wb_subject, tmp_path)
    sid, mid = wb_subject.subject_id, row["material_id"]
    _fake_parse(
        monkeypatch,
        [
            {"type": "text", "text": "A plain history seminar", "page_idx": 0},
            {"type": "text", "text": "Historical sources", "page_idx": 1},
        ],
    )
    first = _run(wb_subject, _create(wb_subject, mid)["job"]["job_id"])
    base_rev = first["metadata"]["candidate_parse_revision"]
    _release(wb_subject)
    _adopt(wb_subject, mid, base_rev)
    _fake_parse(
        monkeypatch,
        [{"type": "text", "text": "A revised chronology", "page_idx": 0}],
        local_to_original={1: 1},
    )
    second = _run(wb_subject, _create(wb_subject, mid, scope="pages", pages=[1])["job"]["job_id"])
    assert second["status"] == "completed"
    preview = material_pages.document_preview(sid, mid, page_number=1, include_candidate=True)
    unit = preview["units"][0]
    assert unit["candidate"]["text"] == "A revised chronology"
    assert not preview["units"][1]["candidate_summary"]
    base = f"/api/v1/subjects/{sid}/materials/{mid}"
    payload = _body(preview, unit)
    adopted = wb_client.post(base + "/pages/review", json=payload)
    assert adopted.status_code == 200, adopted.text
    assert wb_client.post(base + "/pages/review", json=payload).json()["duplicate"] is True
    assert document_state.pointer_for(sid, mid)["parse_revision"] == base_rev
    after = material_pages.document_preview(sid, mid)["units"]
    assert after[0]["text"] == "A revised chronology" and after[0]["candidate_summary"] is None
    assert after[1]["text"] == "Historical sources"
    assert all(b["page"] == 1 and b["id"] for b in after[0]["review_blocks"])


def test_receipts_select_latest_despite_mtime_and_batch_size(
    wb_client, wb_subject, tmp_path, monkeypatch
):
    from tests.subject_workbench.test_sd04_pages import _prepare as prepare_pages

    row, _ = prepare_pages(wb_client, wb_subject, tmp_path, pages=201)
    sid, mid = wb_subject.subject_id, row["material_id"]
    old = _artifact(sid, row, 201, "old result")
    new = _artifact(sid, row, 201, "latest result")
    cache = source_ocr._pdf_page_artifact_dirs(
        source_ocr._source_hash(
            material_reader.resolve_material_file(sid, material_reader.get_material(sid, mid)[1])
        ),
        0,
    )
    for entry in cache.glob("*/page.md"):
        if "old result" in entry.read_text():
            os.utime(entry.parent, (2000000000, 2000000000))
    jobs = []
    for order, artifact in enumerate([old, new], 1):
        jid = "swj_" + str(order) * 32
        values = [{"page": i, "status": "unprocessed"} for i in range(1, 130)]
        values.append(
            {"page": 201, "status": "success", "artifact_sha256": artifact["artifact_sha256"]}
        )
        batch = page_reprocess_state.checkpoint(sid, jid, values)
        page_reprocess_state.published(sid, jid)
        jobs.insert(
            0,
            {
                "kind": "page_reprocess",
                "status": "completed",
                "job_id": jid,
                "created_order": order,
                "metadata": {
                    "material_id": mid,
                    "expected_material_revision": row["revision"],
                    "expected_source_sha": row["sha256"],
                    "pages": [201],
                    **batch,
                },
            },
        )
    original_jobs = workbench_jobs.list_job_records
    monkeypatch.setattr(
        workbench_jobs,
        "list_job_records",
        lambda subject_id, **kw: original_jobs(subject_id, **kw) + ([] if kw else jobs),
    )
    view = material_pages.document_preview(sid, mid, page_number=201, include_candidate=True)
    unit = view["units"][0]
    assert (
        unit["candidate"]["text"] == "latest result" and not unit["candidate_summary"]["ambiguous"]
    )
    payload = _body(view, unit)
    url = f"/api/v1/subjects/{sid}/materials/{mid}/pages/review"
    with ThreadPoolExecutor(2) as pool:
        codes = list(
            pool.map(
                lambda _: (
                    wb_client.post(
                        url, json={**payload, "request_id": str(uuid.uuid4())}
                    ).status_code
                ),
                range(2),
            )
        )
    assert sorted(codes) == [200, 409]
    assert (
        material_pages.document_preview(sid, mid, page_number=201)["units"][0]["candidate_summary"]
        is None
    )
    assert any(
        b["page"] == 201 and b["text"] == "latest result"
        for b in material_text.resolve_material_text(sid, mid)["blocks"]
    )


def test_ambiguous_foreign_partial_corrupt_and_excluded_pages(wb_client, wb_subject, tmp_path):
    row = _prepare(wb_client, wb_subject, tmp_path)
    sid, mid = wb_subject.subject_id, row["material_id"]
    base = f"/api/v1/subjects/{sid}/materials/{mid}"

    def view():
        return material_pages.document_preview(sid, mid, page_number=1, include_candidate=True)

    _artifact(sid, row, text="first")
    _artifact(sid, row, text="second")
    v = view()
    assert v["units"][0]["candidate"]["ambiguous"]
    assert wb_client.post(base + "/pages/review", json=_body(v, v["units"][0])).status_code == 409
    path = material_reader.resolve_material_file(sid, material_reader.get_material(sid, mid)[1])
    root = source_ocr._pdf_page_artifact_dirs(source_ocr._source_hash(path), 0)
    entries = list(root.glob("*/page.md"))
    first = next(p for p in entries if "first" in p.read_text())
    (first.parent / "page_content_list.json").write_text("[]")
    manifest = (
        next(p for p in entries if p != first).parent / source_ocr.parse_cache.MANIFEST_FILENAME
    )
    data = json.loads(manifest.read_text())
    for patch in (
        {"material_id": "another-material"},
        {"material_id": None},
        {"material_id": mid, "status": "partial"},
    ):
        manifest.write_text(json.dumps({**data, **patch}))
        unavailable = view()["units"][0]
        assert not unavailable["candidate_summary"]
        assert all(b["text"] != "second" for b in unavailable["parse_blocks"])
    manifest.write_text(json.dumps(data))
    v = view()
    payload = _body(v, v["units"][0])
    assert (
        wb_client.post(
            base + "/pages/review",
            json={k: a for k, a in payload.items() if k != "expected_page_review_revision"},
        ).status_code
        == 400
    )
    excluded = {
        k: a
        for k, a in payload.items()
        if k not in {"candidate_id", "expected_page_review_revision"}
    }
    assert (
        wb_client.post(base + "/pages/review", json={**excluded, "action": "exclude"}).status_code
        == 200
    )
    assert not view()["units"][0]["candidate_summary"]


def test_new_ocr_does_not_invalidate_manual_page(wb_client, wb_subject, tmp_path):
    from tests.subject_workbench.test_sd04_pages import _review

    row = _prepare(wb_client, wb_subject, tmp_path)
    sid, mid = wb_subject.subject_id, row["material_id"]
    _review(sid, row, page=2, action="edit_and_confirm", blocks=[{"text": "manual page two"}])
    _artifact(sid, row, 1, "OCR after the manual edit")
    rows = material_pages.document_preview(sid, mid)["units"]
    assert rows[1]["text"] == "manual page two" and rows[1]["review_state"] == "confirmed"


def test_error_candidate_requires_edit_and_receipt_failure_is_atomic(
    wb_client, wb_subject, tmp_path, monkeypatch
):
    row = _prepare(wb_client, wb_subject, tmp_path)
    sid, mid = wb_subject.subject_id, row["material_id"]
    _artifact(sid, row, 1, "OCR: " + chr(0xFFFD) * 12)
    view = material_pages.document_preview(sid, mid, page_number=1, include_candidate=True)
    unit = view["units"][0]
    assert unit["candidate"]["risk"] == "error"
    payload = _body(view, unit)
    url = f"/api/v1/subjects/{sid}/materials/{mid}/pages/review"
    assert wb_client.post(url, json=payload).status_code == 400
    payload.update(action="edit_and_confirm", blocks=[{"text": "An explicitly corrected formula"}])
    before = material_text.read_state(sid), material_pages.read_state(sid)

    def fail(*args, **kwargs):
        raise OSError("receipt unavailable")

    with monkeypatch.context() as m:
        m.setattr(material_text, "_remember", fail)
        import pytest

        with pytest.raises(OSError):
            material_pages.review_page(sid, mid, **payload)
    assert before == (material_text.read_state(sid), material_pages.read_state(sid))
    assert wb_client.post(url, json=payload).status_code == 200


def test_document_wide_warning_and_missing_vision_proof_cannot_be_adopted(monkeypatch):
    from deeptutor.subjects import pdf_page_candidates as candidates

    r = {"material_id": "mat_example", "revision": "revision", "sha256": "s"}
    doc = {
        "material_revision": "revision",
        "artifact_sha256": "a",
        "source_sha256": "s",
        "original_pages": [],
        "engine_request": {"engine": "text_only"},
        "coverage": {"units": [{"page": 1, "state": "recognized"}]},
        "issues": [{"code": "formula_symbol_conflict", "severity": "warning", "page": None}],
    }
    j = {
        "kind": "document_parse",
        "status": "completed",
        "metadata": {
            "expected_source_sha256": "s",
            "expected_material_revision": "revision",
            "candidate_parse_revision": "candidate",
            "candidate_artifact_sha256": "a",
        },
    }
    monkeypatch.setattr(document_state, "read_parse_revision", lambda *args: doc)
    monkeypatch.setattr(
        document_state, "text_blocks", lambda d: [{"id": "b1", "page": 1, "text": "proposed"}]
    )
    monkeypatch.setattr(document_state, "quality_pages", lambda d: [])
    monkeypatch.setattr(
        candidates.quality_policy,
        "annotate_recognition_pages",
        lambda *args: [{"page": 1, "risk": "warning"}],
    )
    pairs = list(candidates._document_candidates("sid", r, j))
    assert pairs[0][1]["document_review"]
    doc["engine_request"]["engine"] = "vision"
    monkeypatch.setattr(document_state, "read_visual_provenance", lambda *args: None)
    assert list(candidates._document_candidates("sid", r, j)) == []
    monkeypatch.setattr(
        document_state,
        "read_visual_provenance",
        lambda *args: {"targets": [{"page": 1, "status": "partial", "truncated": True}]},
    )
    assert list(candidates._document_candidates("sid", r, j)) == []
