"""SUB-R3-01: stable source blocks, physical pages and safe anchors."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
import uuid

from deeptutor.subjects import material_catalog, material_reader, source_anchors, store


def _upload(client, subject, filename: str, body: bytes, kind: str, mime: str):
    revision = client.get(f"/api/v1/subjects/{subject.subject_id}").json()["revision"]
    response = client.post(
        f"/api/v1/subjects/{subject.subject_id}/materials/upload",
        files=[("files", (filename, body, mime))],
        data={"kind": kind, "request_id": str(uuid.uuid4()), "expected_revision": revision},
    )
    assert response.status_code == 202, response.text
    rows = client.get(
        f"/api/v1/subjects/{subject.subject_id}/materials?limit=100"
    ).json()["items"]
    row = next(item for item in rows if item["filename"] == filename)
    return row


def _write_parse_cache(subject, filename: str, kind: str, blocks: list[dict]) -> None:
    path = Path(subject.materials) / kind / filename
    source_hash = hashlib.sha256(path.read_bytes()).hexdigest()[:16]
    cache_root = store.current_subject_paths().get_parse_cache_root()
    directory = cache_root / source_hash[:2] / source_hash / "fixture-pdf-v1"
    directory.mkdir(parents=True, exist_ok=True)
    (directory / "slides_content_list.json").write_text(
        json.dumps(blocks, ensure_ascii=False), encoding="utf-8"
    )
    (directory / "manifest.json").write_text(
        json.dumps({"signature": "fixture-pdf-v1"}), encoding="utf-8"
    )


def test_pdf_page_is_physical_one_based_and_parser_basis_is_retained(wb_client, wb_subject, no_worker):
    row = _upload(
        wb_client,
        wb_subject,
        "slides.pdf",
        b"%PDF-1.4 synthetic slides",
        "ppt",
        "application/pdf",
    )
    blocks = json.loads(
        (Path(__file__).parent / "fixtures/r3/slides_blocks.json").read_text(encoding="utf-8")
    )
    _write_parse_cache(wb_subject, "slides.pdf", "ppt", blocks)
    projection = material_reader.source_blocks(wb_subject.subject_id, row["material_id"])
    assert projection["status"] == "available"
    first = projection["blocks"][0]
    assert first["page"] == 1
    assert first["parser_position"] == {"field": "page_idx", "value": 0, "basis": "zero_based"}
    record, _revision, _legacy = material_catalog.find_material(
        wb_subject.subject_id, row["material_id"]
    )
    anchor = source_anchors.build_anchor(
        wb_subject.subject_id, record, first, "第三章 大数定律"
    )
    assert anchor["page"] == 1
    assert anchor["parser_position"]["value"] == 0
    assert anchor["char_range"] == {"start": 0, "end": 8, "unit": "codepoint"}
    refreshed = source_anchors.refresh_anchor(wb_subject.subject_id, anchor)
    assert refreshed["validity"] == "current"
    resolved = source_anchors.resolve_anchor(wb_subject.subject_id, anchor)
    assert resolved["status"] == "current"
    assert resolved["block_text"].startswith("第三章")
    assert resolved["url"].startswith(f"/api/v1/subjects/{wb_subject.subject_id}/materials/{row['material_id']}/file")
    assert resolved["url"].endswith("#page=1")


def test_chinese_and_emoji_offsets_are_codepoints_not_utf16(wb_client, wb_subject, no_worker):
    text = "前缀🙂中文\n\n第二段：条件概率 P(A|B) 在 B 发生条件下定义。"
    row = _upload(
        wb_client, wb_subject, "notes.txt", text.encode("utf-8"), "textbook", "text/plain"
    )
    record, _revision, _legacy = material_catalog.find_material(
        wb_subject.subject_id, row["material_id"]
    )
    projection = material_reader.source_blocks(wb_subject.subject_id, row["material_id"])
    block = next(item for item in projection["blocks"] if "🙂" in item["text"])
    anchor = source_anchors.build_anchor(wb_subject.subject_id, record, block, "🙂中文")
    assert anchor["char_range"] == {"start": 2, "end": 5, "unit": "codepoint"}
    assert block["text"][2:5] == "🙂中文"
    assert anchor["page"] is None and anchor["slide"] is None
    assert source_anchors.refresh_anchor(wb_subject.subject_id, anchor)["validity"] == "current"


def test_wrong_quote_cross_subject_and_old_revision_are_rejected_or_stale(
    wb_client, wb_subject, wb_subject_b, no_worker
):
    row = _upload(
        wb_client,
        wb_subject,
        "chapter.txt",
        "条件概率定义 P(A|B)=P(AB)/P(B)。".encode(),
        "textbook",
        "text/plain",
    )
    record, _revision, _legacy = material_catalog.find_material(
        wb_subject.subject_id, row["material_id"]
    )
    projection = material_reader.source_blocks(wb_subject.subject_id, row["material_id"])
    block = projection["blocks"][0]
    try:
        source_anchors.build_anchor(wb_subject.subject_id, record, block, "完全不存在的一句话")
    except Exception:
        pass
    else:  # pragma: no cover
        raise AssertionError("fabricated quote was accepted")
    anchor = source_anchors.build_anchor(wb_subject.subject_id, record, block, "条件概率")
    try:
        source_anchors.refresh_anchor(wb_subject_b.subject_id, anchor)
    except Exception:
        pass
    else:  # pragma: no cover
        raise AssertionError("cross-subject anchor was resolved")
    catalog = material_catalog.read_catalog(wb_subject.subject_id)
    target = next(
        item for item in catalog["materials"] if item["material_id"] == row["material_id"]
    )
    target["revision"] = "matrev_advanced"
    material_catalog.json_store.atomic_write_object(
        material_catalog.catalog_path(wb_subject.subject_id), catalog
    )
    assert source_anchors.refresh_anchor(wb_subject.subject_id, anchor)["validity"] == "stale"


def test_deleted_material_is_source_deleted_not_redirected(wb_client, wb_subject, no_worker):
    row = _upload(
        wb_client, wb_subject, "deleted.txt", b"will be deleted", "textbook", "text/plain"
    )
    record, _revision, _legacy = material_catalog.find_material(
        wb_subject.subject_id, row["material_id"]
    )
    block = material_reader.source_blocks(wb_subject.subject_id, row["material_id"])["blocks"][0]
    anchor = source_anchors.build_anchor(wb_subject.subject_id, record, block, "will be deleted")
    material_catalog.mark_replaced_and_deleted(
        wb_subject.subject_id,
        material_id=row["material_id"],
        expected_material_revision=row["revision"],
        request_id=str(uuid.uuid4()),
    )
    current = source_anchors.refresh_anchor(wb_subject.subject_id, anchor)
    assert current["validity"] == "source_deleted"
    assert source_anchors.resolve_anchor(wb_subject.subject_id, anchor)["url"] is None


def test_asr_anchor_uses_only_a_real_chunk_that_contains_the_quote(
    wb_client, wb_subject, no_worker
):
    from tests.subject_workbench.test_lecture_imports import _import, _preview
    from tests.subject_workbench.test_lectures import _asr_source, _page, _register

    _asr_source(wb_subject, "老师：条件概率这个必考。\n\n学生：这个考不考？", "第一课.wav")
    page = _page(wb_client, wb_subject)
    source = next(row for row in page["available_sources"] if row["origin"] == "asr")
    registered = _register(wb_client, wb_subject, {
        "origin": "asr",
        "asr_job_id": source["asr_job_id"],
        "file_index": 0,
        "title": "ASR 条件概率",
        "expected_revision": page["revision"],
    })
    assert registered.status_code == 201, registered.text
    lecture = registered.json()
    preview, _decisions, _selected = _preview(wb_client, wb_subject, lecture)
    imported = _import(wb_client, wb_subject, lecture, preview)
    assert imported.status_code == 202, imported.text
    material = imported.json()["material"]
    record, _revision, _legacy = material_catalog.find_material(
        wb_subject.subject_id, material["material_id"]
    )
    block = next(
        item for item in material_reader.source_blocks(wb_subject.subject_id, material["material_id"])["blocks"]
        if "条件概率" in item["text"]
    )
    anchor = source_anchors.build_anchor(
        wb_subject.subject_id, record, block, "条件概率"
    )
    assert anchor["time_range"] == {"start_ms": 0, "end_ms": 1000, "accuracy": "chunk"}
    assert anchor["page"] is None
    assert source_anchors.refresh_anchor(wb_subject.subject_id, anchor)["validity"] == "current"


def test_retrieval_sources_gain_material_revision_and_block_without_reparsing(
    wb_client, wb_subject, no_worker
):
    row = _upload(
        wb_client,
        wb_subject,
        "retrieved.txt",
        "检索来源正文：条件概率 P(A|B)。".encode(),
        "textbook",
        "text/plain",
    )
    source = {
        "title": "retrieved.txt",
        "content": "检索来源正文：条件概率 P(A|B)。",
        "source": "retrieved.txt",
        "page": "",
        "chunk_id": "node-1",
        "score": 0.9,
    }
    enriched = source_anchors.enrich_retrieval_sources(
        wb_subject.subject_id, [source], kb_name="textbook-kb"
    )[0]
    assert enriched["material_id"] == row["material_id"]
    assert enriched["material_revision"] == row["revision"]
    assert enriched["artifact_sha256"] == row["sha256"]
    assert enriched["block_id"].startswith("blk_")
    # A source from another KB cannot borrow the same filename's identity.
    other = source_anchors.enrich_retrieval_sources(
        wb_subject.subject_id, [source], kb_name="ppt-kb"
    )[0]
    assert "material_id" not in other


def test_tampered_file_bytes_make_anchor_stale_even_if_catalog_was_not_updated(
    wb_client, wb_subject, no_worker
):
    row = _upload(
        wb_client, wb_subject, "tamper.txt", b"original anchor text", "textbook", "text/plain"
    )
    record, _revision, _legacy = material_catalog.find_material(
        wb_subject.subject_id, row["material_id"]
    )
    block = material_reader.source_blocks(wb_subject.subject_id, row["material_id"])["blocks"][0]
    anchor = source_anchors.build_anchor(
        wb_subject.subject_id, record, block, "original anchor text"
    )
    assert source_anchors.refresh_anchor(wb_subject.subject_id, anchor)["validity"] == "current"
    (Path(wb_subject.materials) / "textbook" / "tamper.txt").write_text(
        "original anchor text with changed bytes", encoding="utf-8"
    )
    assert source_anchors.refresh_anchor(wb_subject.subject_id, anchor)["validity"] == "stale"


def test_restored_pdf_page_requires_reproduced_body_and_original_parser_block(monkeypatch):
    from deeptutor.subjects import document_local_reading

    original = {"id": "raw", "page": 7, "text": "Value 3\n10"}
    unrelated = {"id": "other", "page": 8, "text": "Unrelated"}
    block = {
        "id": "previous-rule", "source_block_id": "raw", "page": 7,
        "mapping": "quality_region", "quality_reason": "local_fraction_repair",
        "text": "Value 3/10",
    }
    selection = {
        7: {
            "reason": "local_fraction_repair",
            "blocks": [{**block, "id": "current-rule"}],
        }
    }
    monkeypatch.setattr(
        material_reader, "source_blocks",
        lambda *args: {"status": "available", "blocks": [original, unrelated]},
    )

    def replay(_subject, _record, projection):
        assert projection["blocks"] == [original]
        return selection

    monkeypatch.setattr(document_local_reading, "select", replay)
    record = {"material_id": "material"}
    anchor = {"page": 7, "text_revision": "txtrev_confirmed"}
    prove = source_anchors._derived_page_is_located
    assert prove("subject", record, block, anchor)
    assert prove(
        "subject", record,
        {**block, "quality_reason": "courseware_semantic_pending",
         "text": "【教材原文待核对 · 第 7 页】\n" + block["text"]},
        anchor,
    )
    assert not prove("subject", record, {**block, "text": "Value 8/10"}, anchor)
    assert not prove("subject", record, {**block, "source_block_id": "other"}, anchor)
    assert not prove("subject", record, {**block, "quality_reason": "courseware_semantic_pending"}, anchor)
    selection.clear()
    assert not prove("subject", record, block, anchor)
