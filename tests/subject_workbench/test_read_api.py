"""SUB-R1-03: read-only materials, safe originals, existing parse/retrieval views."""

from __future__ import annotations

import json
from pathlib import Path


def _write(path: Path, payload) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def _legacy_kb(subject, *, status="error"):
    text = Path(subject.materials) / "textbook"
    text.mkdir(parents=True, exist_ok=True)
    (text / "same.pdf").write_bytes(b"%PDF-1.4 error index original")
    (text / "page.html").write_text("<html><script>alert(1)</script></html>", encoding="utf-8")
    _write(Path(subject.root) / "knowledge.json", [{"kb_name": "textbook-kb", "type": "textbook", "documents": 2}])
    kb = Path(subject.knowledge_bases) / "textbook-kb"
    (kb / "raw").mkdir(parents=True, exist_ok=True)
    (kb / "raw" / "same.pdf").write_bytes(b"%PDF-1.4 error index original")
    (kb / "raw" / "page.html").write_text("<html><script>alert(1)</script></html>", encoding="utf-8")
    _write(
        Path(subject.knowledge_bases) / "kb_config.json",
        {"knowledge_bases": {"textbook-kb": {"status": status}}},
    )
    return kb


def _row(client, subject, filename="same.pdf"):
    rows = client.get(f"/api/v1/subjects/{subject.subject_id}/materials?limit=100").json()["items"]
    return next(row for row in rows if row["filename"] == filename)


def test_error_kb_still_lists_downloads_and_reports_no_parse(wb_client, wb_subject):
    _legacy_kb(wb_subject)
    row = _row(wb_client, wb_subject)
    detail = wb_client.get(f"/api/v1/subjects/{wb_subject.subject_id}/materials/{row['material_id']}")
    assert detail.status_code == 200
    assert detail.json()["index_state"] == "failed"
    assert detail.json()["available_views"]["original"] is True
    file_response = wb_client.get(
        f"/api/v1/subjects/{wb_subject.subject_id}/materials/{row['material_id']}/file"
    )
    assert file_response.status_code == 200
    assert file_response.content == b"%PDF-1.4 error index original"
    parsed = wb_client.get(
        f"/api/v1/subjects/{wb_subject.subject_id}/materials/{row['material_id']}/parsed"
    )
    assert parsed.status_code == 200
    assert parsed.json()["status"] == "unavailable"
    assert parsed.json()["blocks"] == []
    chunks = wb_client.get(
        f"/api/v1/subjects/{wb_subject.subject_id}/materials/{row['material_id']}/retrieval-chunks"
    )
    assert chunks.status_code == 200
    assert chunks.json()["status"] == "unavailable"


def test_active_html_is_never_rendered_inline(wb_client, wb_subject):
    _legacy_kb(wb_subject)
    row = _row(wb_client, wb_subject, "page.html")
    response = wb_client.get(
        f"/api/v1/subjects/{wb_subject.subject_id}/materials/{row['material_id']}/file"
    )
    assert response.status_code == 200
    assert response.headers["content-disposition"].startswith("attachment")
    assert response.headers["x-content-type-options"] == "nosniff"


def test_unknown_cross_subject_and_invalid_ids_are_404(wb_client, wb_subject, wb_subject_b):
    _legacy_kb(wb_subject)
    row = _row(wb_client, wb_subject)
    assert (
        wb_client.get(
            f"/api/v1/subjects/{wb_subject_b.subject_id}/materials/{row['material_id']}"
        ).status_code
        == 404
    )
    for bad in ("../etc/passwd", "mat_doesnotexist", "mat_../../etc"):
        response = wb_client.get(f"/api/v1/subjects/{wb_subject.subject_id}/materials/{bad}")
        assert response.status_code in (404, 400)
        assert "passwd" not in response.text


def test_planted_symlink_cannot_redirect_a_download(wb_client, wb_subject):
    _legacy_kb(wb_subject)
    row = _row(wb_client, wb_subject)
    target = Path(wb_subject.materials) / "textbook" / "same.pdf"
    outside = Path(wb_subject.root).parent / "outside.txt"
    outside.write_text("SECRET-OUTSIDE", encoding="utf-8")
    target.unlink()
    target.symlink_to(outside)
    response = wb_client.get(
        f"/api/v1/subjects/{wb_subject.subject_id}/materials/{row['material_id']}/file"
    )
    assert response.status_code in (404, 409)
    assert b"SECRET-OUTSIDE" not in response.content


def test_material_pagination_is_capped_and_scoped(wb_client, wb_subject):
    _legacy_kb(wb_subject)
    for index in range(3):
        (Path(wb_subject.materials) / "textbook" / f"extra-{index}.txt").write_text(
            f"extra {index}", encoding="utf-8"
        )
    page = wb_client.get(f"/api/v1/subjects/{wb_subject.subject_id}/materials?limit=2").json()
    assert len(page["items"]) == 2
    assert page["next_cursor"]
    second = wb_client.get(
        f"/api/v1/subjects/{wb_subject.subject_id}/materials?limit=2&cursor={page['next_cursor']}"
    ).json()
    assert len({row["material_id"] for row in page["items"]} & {row["material_id"] for row in second["items"]}) == 0


def test_subject_name_is_real_not_the_route_id(wb_client, wb_subject):
    response = wb_client.get(f"/api/v1/subjects/{wb_subject.subject_id}")
    assert response.status_code == 200
    assert response.json()["subject"]["name"] == "工作台科目A"
    assert response.json()["subject"]["id"] == wb_subject.subject_id


def test_existing_parse_cache_is_returned_without_reparsing(wb_client, wb_subject):
    import hashlib
    import json

    from deeptutor.subjects import store

    _legacy_kb(wb_subject)
    row = _row(wb_client, wb_subject)
    digest = hashlib.sha256(b"%PDF-1.4 error index original").hexdigest()
    root = store.current_subject_paths().get_parse_cache_root()
    directory = root / digest[:2] / digest / "sig-1"
    directory.mkdir(parents=True)
    (directory / "manifest.json").write_text(
        json.dumps({"engine": "unit", "signature": "sig-1", "source_hash": digest}),
        encoding="utf-8",
    )
    (directory / "doc.md").write_text("第一段解析内容\n\n第二段解析内容", encoding="utf-8")
    response = wb_client.get(
        f"/api/v1/subjects/{wb_subject.subject_id}/materials/{row['material_id']}/parsed?limit=10"
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["status"] == "available"
    assert body["parser_signature"] == "sig-1"
    assert len(body["blocks"]) == 2
    assert body["blocks"][0]["text"] == "第一段解析内容"
    assert body["blocks"][0]["char_range"]["unit"] == "codepoint"
    assert body["blocks"][0]["page"] is None
