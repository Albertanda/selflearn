"""SUB-FIX2: material projection honours PDF page quality and legacy recompute."""

from __future__ import annotations

from pathlib import Path

from deeptutor.services.parsing.engines.text_only.engine import PDF_PAGE_QUALITY_STRATEGY
from tests.services.parsing.test_fix2_pdf_quality import _pdf_with_blank_page


def test_page_level_hard_replacement_marks_projection_needs_review(
    wb_client, wb_subject, no_worker, tmp_path: Path
):
    import json
    import uuid

    from deeptutor.services.parsing import cache
    from deeptutor.services.parsing.signature import ParserSignature
    from deeptutor.subjects import material_reader, store

    source = _pdf_with_blank_page(tmp_path)
    body = source.read_bytes()
    revision = wb_client.get(f"/api/v1/subjects/{wb_subject.subject_id}").json()["revision"]
    response = wb_client.post(
        f"/api/v1/subjects/{wb_subject.subject_id}/materials/upload",
        files=[("files", ("quality.pdf", body, "application/pdf"))],
        data={"kind": "textbook", "request_id": str(uuid.uuid4()), "expected_revision": revision},
    )
    assert response.status_code == 202, response.text
    row = next(
        item
        for item in wb_client.get(
            f"/api/v1/subjects/{wb_subject.subject_id}/materials?limit=100"
        ).json()["items"]
        if item["filename"] == "quality.pdf"
    )
    source_hash = cache.source_hash_from_path(source)
    signature = ParserSignature.build("text_only", "fixture-fix2", {}).hash()
    directory = cache.reserve(
        store.current_subject_paths().get_parse_cache_root(), source_hash, signature
    )
    blocks = [
        {
            "type": "text",
            "text": "bad page " + ("\ufffd" * 4) + " " + ("x" * 100),
            "page_idx": 0,
            "quality_status": "needs_review",
            "quality_reason": "replacement_characters",
        },
        {"type": "text", "text": "good page", "page_idx": 2},
    ]
    (directory / "quality_content_list.json").write_text(
        json.dumps(blocks, ensure_ascii=False), encoding="utf-8"
    )
    (directory / "quality.md").write_text("bad page\ufffd\ufffd\ufffd\ufffd\ngood page", encoding="utf-8")
    (directory / "quality_page_quality.json").write_text(
        json.dumps(
            {
                "pages": [
                    {
                        "page": 1,
                        "page_idx": 0,
                        "chars": 110,
                        "replacement_count": 4,
                        "replacement_ratio": 0.036,
                        "status": "needs_review",
                        "reason": "replacement_characters",
                        "strategy": PDF_PAGE_QUALITY_STRATEGY,
                    },
                    {
                        "page": 2,
                        "page_idx": 1,
                        "chars": 0,
                        "replacement_count": 0,
                        "replacement_ratio": 0.0,
                        "status": "empty",
                        "reason": "blank_page",
                        "strategy": PDF_PAGE_QUALITY_STRATEGY,
                    },
                    {
                        "page": 3,
                        "page_idx": 2,
                        "chars": 9,
                        "replacement_count": 0,
                        "replacement_ratio": 0.0,
                        "status": "complete",
                        "reason": "",
                        "strategy": PDF_PAGE_QUALITY_STRATEGY,
                    },
                ]
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    cache.write_manifest(
        directory,
        {
            "engine": "fixture",
            "signature": signature,
            "source_hash": source_hash,
            "source_name": source.name,
        },
    )
    projection = material_reader.source_blocks(wb_subject.subject_id, row["material_id"])
    assert projection["status"] == "available"
    assert projection["quality"] == "needs_review"
    assert projection["quality_reason"] == "replacement_characters"
    assert [p["page"] for p in projection["quality_pages"]] == [1, 2, 3]
    assert projection["quality_summary"]["needs_review_pages"] == [1]
    assert projection["quality_basis"] == "page-artifact"
    assert projection["blocks"][0]["quality_status"] == "needs_review"


def test_legacy_v3_pdf_cache_is_read_only_recomputed_and_not_complete(
    wb_client, wb_subject, no_worker, tmp_path: Path
):
    import json
    import uuid

    from deeptutor.services.parsing import cache
    from deeptutor.services.parsing.signature import ParserSignature
    from deeptutor.subjects import material_reader, store

    source = _pdf_with_blank_page(tmp_path)
    body = source.read_bytes()
    revision = wb_client.get(f"/api/v1/subjects/{wb_subject.subject_id}").json()["revision"]
    response = wb_client.post(
        f"/api/v1/subjects/{wb_subject.subject_id}/materials/upload",
        files=[("files", ("legacy.pdf", body, "application/pdf"))],
        data={"kind": "textbook", "request_id": str(uuid.uuid4()), "expected_revision": revision},
    )
    assert response.status_code == 202, response.text
    row = next(
        item
        for item in wb_client.get(
            f"/api/v1/subjects/{wb_subject.subject_id}/materials?limit=100"
        ).json()["items"]
        if item["filename"] == "legacy.pdf"
    )
    source_hash = cache.source_hash_from_path(source)
    signature = ParserSignature.build("text_only", "builtin-v3", {}).hash()
    directory = cache.reserve(
        store.current_subject_paths().get_parse_cache_root(), source_hash, signature
    )
    blocks = [
        {"type": "text", "text": "old page " + "\ufffd" * 4 + " " + "y" * 100, "page_idx": 0}
    ]
    (directory / "legacy_content_list.json").write_text(json.dumps(blocks, ensure_ascii=False), encoding="utf-8")
    (directory / "legacy.md").write_text("old page", encoding="utf-8")
    cache.write_manifest(
        directory,
        {
            "engine": "text_only",
            "signature": signature,
            "source_hash": source_hash,
            "source_name": source.name,
        },
    )
    before = sorted(path.relative_to(directory).as_posix() for path in directory.rglob("*"))
    projection = material_reader.source_blocks(wb_subject.subject_id, row["material_id"])
    after = sorted(path.relative_to(directory).as_posix() for path in directory.rglob("*"))
    assert before == after  # GET-side recomputation never writes
    assert projection["status"] == "available"
    assert projection["legacy_parser"] is True
    assert projection["quality"] == "needs_review"
    assert projection["quality_basis"] == "legacy-source-unit"
    assert len(projection["quality_pages"]) == 3
    assert projection["quality_pages"][1]["status"] == "unknown"
    assert projection["quality_pages"][1]["reason"] == "legacy_page_missing"
    assert projection["quality_pages"][0]["replacement_count"] == 4


def test_preview_api_exposes_private_use_page_reason_and_old_missing_rows(
    wb_client, wb_subject, no_worker, tmp_path: Path
):
    import json
    import uuid

    from deeptutor.services.parsing import cache
    from deeptutor.services.parsing.signature import ParserSignature
    from deeptutor.subjects import material_reader, store

    source = _pdf_with_blank_page(tmp_path)
    body = source.read_bytes()
    revision = wb_client.get(f"/api/v1/subjects/{wb_subject.subject_id}").json()["revision"]
    response = wb_client.post(
        f"/api/v1/subjects/{wb_subject.subject_id}/materials/upload",
        files=[("files", ("pua.pdf", body, "application/pdf"))],
        data={"kind": "textbook", "request_id": str(uuid.uuid4()), "expected_revision": revision},
    )
    assert response.status_code == 202, response.text
    row = next(
        item for item in wb_client.get(f"/api/v1/subjects/{wb_subject.subject_id}/materials?limit=100").json()["items"]
        if item["filename"] == "pua.pdf"
    )
    source_hash = cache.source_hash_from_path(source)
    signature = ParserSignature.build("text_only", "builtin-v6", {}).hash()
    directory = cache.reserve(store.current_subject_paths().get_parse_cache_root(), source_hash, signature)
    blocks = [{
        "type": "text", "text": "formula \ue000 x", "page_idx": 0,
    }, {"type": "text", "text": "normal third page", "page_idx": 2}]
    (directory / "pua_content_list.json").write_text(json.dumps(blocks, ensure_ascii=False), encoding="utf-8")
    (directory / "pua.md").write_text("formula \ue000 x", encoding="utf-8")
    (directory / "pua_page_quality.json").write_text(json.dumps({
        "pages": [
            {"page": 1, "page_idx": 0, "chars": 9, "replacement_count": 0,
             "status": "complete",
             "reason": "", "strategy": PDF_PAGE_QUALITY_STRATEGY},
            {"page": 2, "page_idx": 1, "chars": 0, "status": "empty",
             "reason": "blank_page", "strategy": PDF_PAGE_QUALITY_STRATEGY},
            {"page": 3, "page_idx": 2, "chars": 9, "status": "complete",
             "reason": "", "strategy": PDF_PAGE_QUALITY_STRATEGY},
        ]
    }, ensure_ascii=False), encoding="utf-8")
    cache.write_manifest(directory, {
        "engine": "text_only", "signature": signature, "source_hash": source_hash,
        "source_name": source.name,
    })
    base = f"/api/v1/subjects/{wb_subject.subject_id}/materials/{row['material_id']}/text-preview"
    before = sorted((path.relative_to(directory).as_posix(), path.stat().st_mtime_ns) for path in directory.rglob("*"))
    first = wb_client.get(base, params={"limit": 10})
    second = wb_client.get(base, params={"limit": 10})
    after = sorted((path.relative_to(directory).as_posix(), path.stat().st_mtime_ns) for path in directory.rglob("*"))
    assert first.status_code == 200 and second.status_code == 200
    assert before == after
    preview = first.json()
    page = next(row for row in preview["quality_pages"] if row["page"] == 1)
    assert page["status"] == "needs_review"
    assert page["reason"] == "private_use_characters"
    assert page["evaluated_quality_version"] == "doc-quality-v2"
    projection = material_reader.source_blocks(wb_subject.subject_id, row["material_id"])
    assert projection["legacy_parser"] and projection["coverage"]["complete"]
    assert projection["quality_version_current"] is False
    assert preview["quality"] == "needs_review"
    assert all(not row.get("fact_eligible") for row in preview["quality_pages"] if row["page"] == 1)
    # A sidecar can outlive its text blocks. A green row alone cannot prove
    # that this physically nonblank third page is available for retrieval.
    (directory / "pua_content_list.json").write_text(json.dumps(blocks[:1]), encoding="utf-8")
    incomplete = material_reader.source_blocks(wb_subject.subject_id, row["material_id"])
    missing = next(page for page in incomplete["quality_pages"] if page["page"] == 3)
    assert not incomplete["coverage"]["complete"]
    assert missing["reason"] == "missing_page" and not missing["fact_eligible"]
