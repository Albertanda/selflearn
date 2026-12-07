"""SD04-A/B/C: physical preview, page review and page-gated index input."""

from __future__ import annotations

import asyncio
from pathlib import Path
import uuid

import pymupdf
import pytest

from deeptutor.subjects import (
    material_pages,
    material_text,
    source_preparation,
    uploads,
    workbench_jobs,
)
from deeptutor.subjects.workbench_errors import WorkbenchError
from tests.subject_workbench.test_source_preparation import _upload


def _pdf(path: Path, pages: int = 6, *, blank_last: bool = False) -> bytes:
    document = pymupdf.open()
    for index in range(pages):
        page = document.new_page()
        if not (blank_last and index == pages - 1):
            page.insert_text((72, 72), f"SD04 page {index + 1} text")
    data = document.tobytes()
    document.close()
    return data


def _prepare(wb_client, wb_subject, tmp_path, pages=6, blank_last=False):
    body = _pdf(tmp_path / "sd04.pdf", pages, blank_last=blank_last)
    row = _upload(wb_client, wb_subject, "sd04.pdf", body, "application/pdf", "textbook")
    asyncio.run(source_preparation.prepare_materials(
        wb_subject.subject_id, [row["material_id"]], operation="upload"
    ))
    return row, body


def _preview_all(subject_id: str, material_id: str, limit: int = 10) -> list[dict]:
    rows: list[dict] = []
    cursor = None
    while True:
        page = material_pages.document_preview(subject_id, material_id, limit=limit, cursor=cursor)
        rows.extend(page["units"])
        cursor = page["next_cursor"]
        if not cursor:
            return rows


def _review(subject_id: str, row, *, page: int, action="confirm", blocks=None, request_id=None, signature=None):
    status = material_pages.document_preview(subject_id, row["material_id"], limit=1)["units"]
    # Full preview has all physical units; use its identity for CAS.
    full = material_pages.document_preview(subject_id, row["material_id"], limit=30)
    return material_pages.review_page(
        subject_id, row["material_id"],
        request_id=request_id or str(uuid.uuid4()),
        expected_material_revision=row["revision"], expected_source_sha256=row["sha256"],
        expected_parse_revision=full["parse_revision"],
        expected_effective_text_signature=signature or full["effective_text_signature"],
        locator={"page": page}, action=action, blocks=blocks,
    )


def test_73_page_preview_covers_all_pages_when_only_ten_are_published(wb_client, wb_subject, tmp_path):
    row, _body = _prepare(wb_client, wb_subject, tmp_path, pages=73)
    projection = material_pages.material_reader.source_blocks(wb_subject.subject_id, row["material_id"])
    effective = material_text.resolve_material_text(
        wb_subject.subject_id, row["material_id"]
    )
    published = [
        {"id": str(block.get("id") or ""), "text": str(block.get("text") or ""),
         "source_block_id": str(block.get("source_block_id") or block.get("id") or "")}
        for block in effective["blocks"]
        if isinstance(block.get("page"), int) and 1 <= block["page"] <= 10
    ][:10]
    # Keep only ten current text blocks while the source/parse still has all 73.
    material_text.save_material_text(
        wb_subject.subject_id, row["material_id"],
        request_id=str(uuid.uuid4()), expected_text_revision=effective["text_revision"],
        expected_material_revision=row["revision"], base_signature=effective["effective_text_signature"],
        blocks=published,
    )
    units = _preview_all(wb_subject.subject_id, row["material_id"], limit=20)
    assert [unit["page"] for unit in units] == list(range(1, 74))
    assert len({unit["page"] for unit in units}) == 73
    assert sum(1 for unit in units if unit["published"]) == 10
    assert all(unit["text"] for unit in units[:10])
    assert any(unit["status"] == "missing" or unit["text"] for unit in units[10:])


def test_117_image_tail_is_still_locatable(wb_client, wb_subject, tmp_path):
    document = pymupdf.open()
    for index in range(117):
        page = document.new_page()
        if index == 116:
            pix = pymupdf.Pixmap(pymupdf.csRGB, pymupdf.IRect(0, 0, 20, 20))
            pix.clear_with(0x335577)
            page.insert_image(page.rect, stream=pix.tobytes("png"))
            pix = None
        else:
            page.insert_text((72, 72), f"tail page {index + 1}")
    body = document.tobytes()
    document.close()
    row = _upload(wb_client, wb_subject, "tail117.pdf", body, "application/pdf", "textbook")
    units = _preview_all(wb_subject.subject_id, row["material_id"], limit=25)
    assert [unit["page"] for unit in units] == list(range(1, 118))
    assert units[57]["page"] == 58
    assert units[116]["page"] == 117
    assert units[116]["source_facts"]["content_kind"] == "image"


def test_read_only_preview_does_not_write_or_tokenize(wb_client, wb_subject, tmp_path):
    row, _body = _prepare(wb_client, wb_subject, tmp_path, pages=6)
    before = sorted(
        (p.relative_to(tmp_path), p.stat().st_mtime_ns) for p in tmp_path.rglob("*")
    )
    first = material_pages.document_preview(wb_subject.subject_id, row["material_id"], limit=30)
    second = material_pages.document_preview(wb_subject.subject_id, row["material_id"], limit=30)
    after = sorted(
        (p.relative_to(tmp_path), p.stat().st_mtime_ns) for p in tmp_path.rglob("*")
    )
    assert first["units"] == second["units"]
    assert before == after


def test_five_confirmed_pages_feed_only_five_index_units(wb_client, wb_subject, tmp_path):
    row, _body = _prepare(wb_client, wb_subject, tmp_path, pages=6)
    assert len(_preview_all(wb_subject.subject_id, row["material_id"])) == 6
    # This test exercises the new page-gate branch, not the legacy pointer
    # branch: remove the upload's automatic pointer so only review decisions
    # can admit pages.
    state = material_text.read_state(wb_subject.subject_id)
    state["materials"].pop(row["material_id"], None)
    material_text._write_state(wb_subject.subject_id, state["materials"])
    # Native healthy text is already eligible. Model OCR outputs await review;
    # mark these synthetic parser pages as OCR results needing confirmation.
    import json

    from deeptutor.services.parsing import cache
    from deeptutor.subjects import material_reader, store
    record = material_reader.get_material(wb_subject.subject_id, row["material_id"])[1]
    source = material_reader.resolve_material_file(wb_subject.subject_id, record)
    projection = material_reader.source_blocks(wb_subject.subject_id, row["material_id"])
    directory = cache.lookup(store.current_subject_paths().get_parse_cache_root(), cache.source_hash_from_path(source), projection["actual_parser_signature"])
    sidecar = next(directory.rglob("*_page_quality.json"))
    payload = json.loads(sidecar.read_text())
    for quality in payload["pages"]:
        quality.update(status="needs_review", reason="artifact_needs_review", reasons=["artifact_needs_review"])
    sidecar.write_text(json.dumps(payload))
    for page in range(1, 6):
        result = _review(wb_subject.subject_id, row, page=page)
        assert result["status"] == "confirmed"
    units = _preview_all(wb_subject.subject_id, row["material_id"])
    assert len(units) == 6
    assert sum(unit["review_state"] == "confirmed" for unit in units) == 5
    index = material_text.prepare_index_source(wb_subject.subject_id, "textbook-kb")
    import json as _json
    entry = next(iter(_json.loads(Path(index["manifest"]).read_text())["files"].values()))
    assert entry["excluded"] is False
    assert "SD04 page 1 text" in entry["text"]
    assert "SD04 page 5 text" in entry["text"]
    assert "SD04 page 6 text" not in entry["text"]
    from deeptutor.subjects import study_extract
    plan = study_extract.plan_jobs(
        wb_subject.subject_id, [row["material_id"]],
        {"context_window": 8192, "output_limit": 4096},
    )
    planned_pages = {
        block.get("page") for source in plan["sources"] for block in source.get("blocks") or []
    }
    assert 1 <= len(planned_pages) <= 5
    assert 6 not in planned_pages


def test_edit_one_page_preserves_other_pages_and_is_idempotent(wb_client, wb_subject, tmp_path):
    row, _body = _prepare(wb_client, wb_subject, tmp_path, pages=6)
    request_id = str(uuid.uuid4())
    signature = material_pages.document_preview(wb_subject.subject_id, row["material_id"])["effective_text_signature"]
    edited = _review(
        wb_subject.subject_id, row, page=2, action="edit_and_confirm",
        blocks=[{"id": "edit-page-2", "text": "SD04 EDITED PAGE 2"}], request_id=request_id, signature=signature,
    )
    assert edited["page_text"] == "SD04 EDITED PAGE 2"
    repeat = _review(
        wb_subject.subject_id, row, page=2, action="edit_and_confirm",
        blocks=[{"id": "edit-page-2", "text": "SD04 EDITED PAGE 2"}], request_id=request_id, signature=signature,
    )
    assert repeat["duplicate"] is True
    with pytest.raises(WorkbenchError) as exc:
        _review(
            wb_subject.subject_id, row, page=2, action="edit_and_confirm",
            blocks=[{"id": "edit-page-2", "text": "DIFFERENT"}], request_id=request_id, signature=signature,
        )
    assert "idempot" in (exc.value.detail or "").lower() or exc.value.code.value == "idempotency_conflict"
    units = _preview_all(wb_subject.subject_id, row["material_id"])
    assert [unit["page"] for unit in units] == [1, 2, 3, 4, 5, 6]
    assert units[1]["text"] == "SD04 EDITED PAGE 2"
    assert "SD04 page 1 text" in units[0]["text"]
    assert "SD04 page 3 text" in units[2]["text"]


def test_blank_page_cannot_be_confirmed_into_text(wb_client, wb_subject, tmp_path):
    row, _body = _prepare(wb_client, wb_subject, tmp_path, pages=3, blank_last=True)
    full = material_pages.document_preview(wb_subject.subject_id, row["material_id"], limit=30)
    assert full["units"][-1]["status"] in {"empty", "missing"}
    with pytest.raises(WorkbenchError):
        _review(wb_subject.subject_id, row, page=3)


def test_correct_jpg_page_confirms_without_editing_text(wb_client, wb_subject, monkeypatch):
    import io

    from PIL import Image

    buffer = io.BytesIO()
    Image.new("RGB", (64, 64), (80, 120, 160)).save(buffer, format="JPEG")
    row = _upload(wb_client, wb_subject, "correct.jpg", buffer.getvalue(), "image/jpeg", "assignment")
    projection = {
        "status": "available", "parse_revision": None,
        "blocks": [{"id": "jpg-block-1", "text": "CORRECT JPG OCR TEXT", "page": 1}],
        "quality_pages": [], "coverage": {"total": 1, "complete": True},
        "quality": "complete", "quality_reason": "",
    }
    monkeypatch.setattr(material_pages.material_reader, "source_blocks", lambda *a: dict(projection))
    monkeypatch.setattr(material_pages, "_source_facts", lambda *a: [{
        "page": 1, "slide": None, "has_text": False, "has_visual": True,
        "has_visible_content": True, "content_kind": "image", "facts_known": True,
    }])
    identity = material_pages.document_preview(wb_subject.subject_id, row["material_id"])
    result = material_pages.review_page(
        wb_subject.subject_id, row["material_id"], request_id=str(uuid.uuid4()),
        expected_material_revision=row["revision"], expected_source_sha256=row["sha256"],
        expected_parse_revision=None, expected_effective_text_signature=identity["effective_text_signature"],
        locator={"page": 1}, action="confirm",
    )
    assert result["page_text"] == "CORRECT JPG OCR TEXT"
    assert result["status"] == "confirmed"
    assert result["fact_eligible"] is True


def test_item_full_preview_keeps_member_order_and_original_pages(wb_client, wb_subject, tmp_path):
    from tests.subject_workbench.test_mat1_preview import _create_item

    a, _ = _prepare(wb_client, wb_subject, tmp_path, pages=3)
    b_body = _pdf(tmp_path / "second.pdf", 2)
    b = _upload(wb_client, wb_subject, "second.pdf", b_body, "application/pdf", "textbook")
    asyncio.run(source_preparation.prepare_materials(
        wb_subject.subject_id, [b["material_id"]], operation="upload"
    ))
    item_response = _create_item(wb_client, wb_subject, [b["material_id"], a["material_id"]], title="SD04 group")
    assert item_response.status_code == 201, item_response.text
    item = item_response.json()["item"]
    preview = material_pages.item_document_preview(wb_subject.subject_id, item["item_id"], limit=100)
    assert [(row["member_material_id"], row["page"]) for row in preview["units"]] == [
        (b["material_id"], 1), (b["material_id"], 2),
        (a["material_id"], 1), (a["material_id"], 2), (a["material_id"], 3),
    ]


def test_emit_sd04_page_matrix(wb_client, wb_subject, tmp_path):
    import json
    import os

    target = os.environ.get("SL01_EVIDENCE_DIR")
    if not target:
        return
    row, _body = _prepare(wb_client, wb_subject, tmp_path, pages=73)
    effective = material_text.resolve_material_text(wb_subject.subject_id, row["material_id"])
    published = [
        {"id": str(block.get("id") or ""), "text": str(block.get("text") or ""),
         "source_block_id": str(block.get("source_block_id") or block.get("id") or "")}
        for block in effective["blocks"]
        if isinstance(block.get("page"), int) and 1 <= block["page"] <= 10
    ][:10]
    material_text.save_material_text(
        wb_subject.subject_id, row["material_id"], request_id=str(uuid.uuid4()),
        expected_text_revision=effective["text_revision"],
        expected_material_revision=row["revision"], base_signature=effective["effective_text_signature"],
        blocks=published,
    )
    units = _preview_all(wb_subject.subject_id, row["material_id"], limit=20)
    payload = {
        "fixture": "sd04-73.pdf", "total_pages": 73,
        "published_pages": [unit["page"] for unit in units if unit["published"]],
        "rows": [{"page": unit["page"], "status": unit["status"], "published": unit["published"],
                  "review_state": unit["review_state"], "text_chars": len(unit["text"])} for unit in units],
    }
    Path(target).mkdir(parents=True, exist_ok=True)
    (Path(target) / "sd04-page-matrix.json").write_text(
        json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )


def test_adopted_archive_page_shares_formal_blocks_with_both_indexes_and_anchor(wb_client, wb_subject, tmp_path):
    import hashlib
    import json
    from deeptutor.subjects import material_page_evidence, material_reader, source_anchors, study_extract, study_index

    sid = wb_subject.subject_id
    body = _pdf(tmp_path / "exam.pdf", pages=3)
    row = _upload(wb_client, wb_subject, "exam.pdf", body, "application/pdf", "past_exam")
    mid = row["material_id"]
    record = material_reader.get_material(sid, mid)[1]
    text = "Question 2 requires the units to be milliseconds."
    material_page_evidence._store(
        sid, record, 2, [text], {"kind": "page_image", "receipt": hashlib.sha256(text.encode()).hexdigest()},
    )
    view = wb_client.get(f"/api/v1/subjects/{sid}/materials/{mid}/document-preview",
                         params={"page": 2, "limit": 1, "include_candidate": "true"}).json()
    unit = view["units"][0]
    option = unit["recovered_readings"]["readings"][0]
    material_pages.review_page(
        sid, mid, request_id=str(uuid.uuid4()), action="adopt_candidate", candidate_id=option["candidate_id"],
        expected_material_revision=row["revision"], expected_source_sha256=row["sha256"],
        expected_parse_revision=view["parse_revision"], expected_effective_text_signature=view["effective_text_signature"],
        expected_page_review_revision=unit["review_revision"], locator={"page": 2},
    )
    manifest = material_text.prepare_index_source(sid, record["kb_name"], material_ids=[mid])
    sources = json.loads(Path(manifest["manifest"]).read_text())["files"]["exam.pdf"]["source_units"]
    assert any(b["text"] == text and b["page"] == 2 for b in sources)
    planned = study_extract.source_materials(sid, [mid])
    study_index._verify_sources(sid, planned, plan_sources=planned)
    block = next(b for b in planned[0]["blocks"] if b["text"] == text)
    anchor = source_anchors.build_anchor(sid, record, block, text)
    resolved = source_anchors.resolve_anchor(sid, anchor)
    assert resolved["status"] == "current" and resolved["url"].endswith("#page=2")
    _review(sid, row, page=2, action="exclude")
    assert source_anchors.resolve_anchor(sid, anchor)["status"] == "stale"
    with pytest.raises(WorkbenchError):
        study_index._verify_sources(sid, planned, plan_sources=planned)
