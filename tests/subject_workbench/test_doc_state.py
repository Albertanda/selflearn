"""DOC-R1 D1-02/D1-05: deterministic parse selection and manual-text safety."""

from __future__ import annotations

from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import time
import uuid

import pymupdf
import pytest

from deeptutor.services.config.runtime_settings import (
    get_runtime_settings_service,
    load_document_parsing_settings,
)
from deeptutor.services.parsing import cache
from deeptutor.services.parsing import recognition_contracts as contracts
from deeptutor.services.parsing.engines.text_only.engine import TextOnlyParser
from deeptutor.services.parsing.signature import ParserSignature
from deeptutor.subjects import (
    document_state,
    json_store,
    material_catalog,
    material_reader,
    material_text,
    source_preparation,
    store,
)
from tests.subject_workbench.test_mat1_presentation import _release, _upload


def _material_record(subject, material_id: str) -> dict:
    rows, _revision, _legacy = material_catalog.effective_materials(
        subject.subject_id, include_deleted=True
    )
    return next(row for row in rows if row["material_id"] == material_id)


def _sha(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _tree(root: Path) -> dict[str, str]:
    out: dict[str, str] = {}
    for path in sorted(root.rglob("*")):
        rel = path.relative_to(root).as_posix()
        if path.is_file():
            out[rel] = _sha(path)
        elif path.is_dir():
            out[rel] = "dir"
    return out


def _pdf_body(text: str = "body") -> bytes:
    document = pymupdf.open()
    page = document.new_page()
    page.insert_text((72, 72), text)
    body = document.tobytes()
    document.close()
    return body


def _text_only_settings() -> None:
    service = get_runtime_settings_service()
    payload = load_document_parsing_settings()
    payload["engine"] = "text_only"
    service.save_document_parsing(payload)


def _mineru_settings() -> None:
    service = get_runtime_settings_service()
    payload = load_document_parsing_settings()
    payload["engine"] = "mineru"
    mineru = dict(payload["engines"]["mineru"])
    mineru.update(
        {
            "mode": "cloud",
            "api_token": "fake-not-used",
            "model_version": "pipeline",
            "language": "auto",
            "is_ocr": False,
        }
    )
    payload["engines"]["mineru"] = mineru
    service.save_document_parsing(payload)


def _write_cache(
    subject,
    source: Path,
    *,
    signature: str,
    text: str,
    blocks: list[dict] | None = None,
    engine: str = "text_only",
    mtime_ns: int | None = None,
) -> Path:
    root = store.current_subject_paths().get_parse_cache_root()
    source_hash = cache.source_hash_from_path(source)
    directory = cache.reserve(root, source_hash, signature)
    (directory / f"{source.stem}.md").write_text(text, encoding="utf-8")
    if blocks is not None:
        (directory / f"{source.stem}_content_list.json").write_text(
            json.dumps(blocks, ensure_ascii=False), encoding="utf-8"
        )
    cache.write_manifest(
        directory,
        {
            "engine": engine,
            "signature": signature,
            "source_hash": source_hash,
            "source_name": source.name,
        },
    )
    if mtime_ns is not None:
        os.utime(directory, ns=(mtime_ns, mtime_ns))
    return directory


def _engine_request(parser_signature: str | None = None) -> dict:
    return {
        "engine": "text_only",
        "backend_mode": "builtin",
        "model_version": None,
        "language": "auto",
        "is_ocr": False,
        "enable_formula": False,
        "enable_table": False,
        "parser_signature": parser_signature or TextOnlyParser().signature({}).hash(),
        "adapter_version": "doc-adapter-v1",
        "normalizer_version": "doc-normalize-v1",
        "quality_version": __import__("deeptutor.services.parsing.recognition_quality", fromlist=["QUALITY_VERSION"]).QUALITY_VERSION,
    }


def _write_pin(
    subject,
    record: dict,
    *,
    text: str = "pinned text",
    kinds: list[dict] | None = None,
    coverage: dict | None = None,
    assets: list[dict] | None = None,
) -> dict:
    parse_revision = "dprev_" + hashlib.sha256(uuid.uuid4().bytes).hexdigest()[:32]
    parser_signature = _engine_request()["parser_signature"]
    raw_blocks = kinds or [
        {
            "block_id": "doc_pinned_1",
            "order": 0,
            "kind": "text",
            "text": text,
            "page": None,
            "slide": None,
            "bbox": None,
            "source_block_ids": ["src_00000_text"],
            "asset_ids": [],
            "formula_source": "none",
            "issues": [],
            "review": "unreviewed",
        }
    ]
    document = {
        "schema_version": 1,
        "parse_revision": parse_revision,
        "material_id": record["material_id"],
        "material_revision": record["revision"],
        "source_sha256": record["sha256"],
        "engine_request": _engine_request(parser_signature),
        "base_parse_revision": None,
        "original_pages": [],
        "blocks": raw_blocks,
        "coverage": coverage
        or {"total": None, "units": [], "complete": False},
        "quality": "pass" if not kinds else "needs_review",
        "issues": [],
        "review": "unreviewed",
        "assets": assets or [],
        "created_at": "2026-11-01T00:00:00Z",
        "artifact_sha256": "0" * 64,
    }
    document["artifact_sha256"] = contracts.artifact_digest(document)
    document = contracts.validate_parse_revision(document)
    path = document_state.document_path(
        subject.subject_id, record["material_id"], parse_revision
    )
    path.parent.mkdir(parents=True, exist_ok=True)
    json_store.atomic_write_object(path, document)
    json_store.atomic_write_object(path.parent / "manifest.json", document_state.seal_manifest(document))
    pointer = {
        "material_revision": record["revision"],
        "source_sha256": record["sha256"],
        "parse_revision": parse_revision,
        "artifact_sha256": document["artifact_sha256"],
        "adoption_request_id": str(uuid.uuid4()),
    }
    state = {
        "schema_version": 1,
        "revision": contracts.document_state_revision({record["material_id"]: pointer}),
        "materials": {record["material_id"]: pointer},
        "updated_at": "2026-11-01T00:00:00Z",
    }
    json_store.atomic_write_object(document_state.state_path(subject.subject_id), state)
    return document


def _write_missing_pin(subject, record: dict) -> str:
    parse_revision = "dprev_" + hashlib.sha256(b"missing").hexdigest()[:32]
    pointer = {
        "material_revision": record["revision"],
        "source_sha256": record["sha256"],
        "parse_revision": parse_revision,
        "artifact_sha256": "0" * 64,
        "adoption_request_id": str(uuid.uuid4()),
    }
    state = {
        "schema_version": 1,
        "revision": contracts.document_state_revision({record["material_id"]: pointer}),
        "materials": {record["material_id"]: pointer},
        "updated_at": "2026-11-01T00:00:00Z",
    }
    json_store.atomic_write_object(document_state.state_path(subject.subject_id), state)
    return parse_revision


def test_exact_signature_wins_and_mtime_never_selects_text(
    wb_client, wb_subject, no_worker
) -> None:
    _text_only_settings()
    response = _upload(
        wb_client,
        wb_subject,
        [("mtime.pdf", _pdf_body("MTIME SOURCE"), "application/pdf")],
    )
    assert response.status_code == 202, response.text
    material = response.json()["materials"][0]
    _release(wb_subject)
    record = _material_record(wb_subject, material["material_id"])
    source = material_reader.resolve_material_file(wb_subject.subject_id, record)
    current = TextOnlyParser().signature({}).hash()
    old = ParserSignature.build("text_only", "builtin-v4", {}).hash()
    now = time.time_ns()
    current_dir = _write_cache(
        wb_subject,
        source,
        signature=current,
        text="CURRENT EXACT",
        blocks=[{"type": "text", "text": "CURRENT EXACT", "page_idx": 0}],
        mtime_ns=now - 10_000_000_000,
    )
    old_dir = _write_cache(
        wb_subject,
        source,
        signature=old,
        text="OLD LEGACY",
        blocks=[{"type": "text", "text": "OLD LEGACY", "page_idx": 0}],
        mtime_ns=now + 10_000_000_000,
    )

    first = material_reader.source_blocks(wb_subject.subject_id, material["material_id"])
    assert first["status"] == "available"
    assert first["parse_selection"] == "legacy_exact"
    assert first["legacy_state"] == "legacy_exact"
    assert "CURRENT EXACT" in first["blocks"][0]["text"]

    os.utime(old_dir, ns=(now - 20_000_000_000, now - 20_000_000_000))
    os.utime(current_dir, ns=(now + 20_000_000_000, now + 20_000_000_000))
    second = material_reader.source_blocks(wb_subject.subject_id, material["material_id"])
    assert second["parse_selection"] == "legacy_exact"
    assert second["artifact_sha256"] == first["artifact_sha256"]
    assert "CURRENT EXACT" in second["blocks"][0]["text"]


def test_multiple_legacy_artifacts_are_ambiguous_not_mtime_ordered(
    wb_client, wb_subject, no_worker
) -> None:
    _text_only_settings()
    response = _upload(
        wb_client,
        wb_subject,
        [("ambiguous.pdf", _pdf_body("AMBIGUOUS"), "application/pdf")],
    )
    material = response.json()["materials"][0]
    _release(wb_subject)
    record = _material_record(wb_subject, material["material_id"])
    source = material_reader.resolve_material_file(wb_subject.subject_id, record)
    for version, text in (("builtin-v3", "V3 TEXT"), ("builtin-v4", "V4 TEXT")):
        _write_cache(
            wb_subject,
            source,
            signature=ParserSignature.build("text_only", version, {}).hash(),
            text=text,
            blocks=[{"type": "text", "text": text, "page_idx": 0}],
        )

    projection = material_reader.source_blocks(
        wb_subject.subject_id, material["material_id"]
    )
    assert projection["status"] == "ambiguous"
    assert projection["legacy_state"] == "legacy_ambiguous"
    assert projection["selection_error"] == "legacy_ambiguous"
    assert projection["blocks"] == []
    assert len(projection["legacy_candidates"]) == 2
    assert not any("path" in json.dumps(row) for row in projection["legacy_candidates"])
    assert source_preparation.needs_preparation(wb_subject.subject_id, record) is False
    effective = material_text.resolve_material_text(
        wb_subject.subject_id, material["material_id"], record=record
    )
    assert effective["status"] == "ambiguous"
    assert effective["document_recognition"]["selection_error"] == "legacy_ambiguous"


def test_settings_change_is_only_outdated_and_get_is_zero_write(
    wb_client, wb_subject, no_worker
) -> None:
    _text_only_settings()
    response = _upload(
        wb_client,
        wb_subject,
        [("outdated.pdf", _pdf_body("SETTINGS SOURCE"), "application/pdf")],
    )
    material = response.json()["materials"][0]
    _release(wb_subject)
    record = _material_record(wb_subject, material["material_id"])
    source = material_reader.resolve_material_file(wb_subject.subject_id, record)
    _write_cache(
        wb_subject,
        source,
        signature=TextOnlyParser().signature({}).hash(),
        text="TEXT BEFORE SETTINGS CHANGE",
        blocks=[
            {"type": "text", "text": "TEXT BEFORE SETTINGS CHANGE", "page_idx": 0}
        ],
    )

    _mineru_settings()
    subject_dir = store.subject_dir(wb_subject.subject_id)
    settings_dir = get_runtime_settings_service().settings_dir
    before_subject = _tree(subject_dir)
    before_settings = _tree(settings_dir)
    projection = material_reader.source_blocks(
        wb_subject.subject_id, material["material_id"]
    )
    status = material_reader.document_status(
        wb_subject.subject_id, material["material_id"]
    )
    after_subject = _tree(subject_dir)
    after_settings = _tree(settings_dir)

    assert projection["status"] == "available"
    assert projection["actual_engine"] == "text_only"
    assert projection["desired_engine"] == "mineru"
    assert projection["settings_match"] is False
    assert projection["needs_reparse"] is True
    assert "TEXT BEFORE SETTINGS CHANGE" in projection["blocks"][0]["text"]
    assert status["current_parse_revision"] is None
    assert status["settings_match"] is False
    assert status["allowed_actions"] == []
    assert before_subject == after_subject
    assert before_settings == after_settings
    assert source_preparation.needs_preparation(wb_subject.subject_id, record) is False


def test_pinned_revision_is_strict_and_manual_text_survives_broken_auto_source(
    wb_client, wb_subject, no_worker
) -> None:
    _text_only_settings()
    response = _upload(
        wb_client,
        wb_subject,
        [("manual.md", b"original automatic text", "text/markdown")],
    )
    material = response.json()["materials"][0]
    _release(wb_subject)
    record = _material_record(wb_subject, material["material_id"])

    before = material_text.resolve_material_text(
        wb_subject.subject_id, material["material_id"], record=record
    )
    saved = material_text.save_material_text(
        wb_subject.subject_id,
        material["material_id"],
        request_id=str(uuid.uuid4()),
        expected_text_revision=before["text_revision"],
        expected_material_revision=record["revision"],
        base_signature=before["effective_text_signature"],
        blocks=[{"id": before["blocks"][0]["id"], "text": "MANUAL CORRECTION"}],
    )
    assert saved["user_edited"] is True
    _write_missing_pin(wb_subject, record)

    effective = material_text.resolve_material_text(
        wb_subject.subject_id, material["material_id"], record=record
    )
    assert effective["status"] == "available"
    assert effective["origin"] == "user_edit"
    assert effective["user_edited"] is True
    assert "MANUAL CORRECTION" in effective["blocks"][0]["text"]
    assert effective["quality"] == "needs_review"
    assert (
        effective["document_recognition"]["selection_error"]
        == document_state.NOT_FOUND
    )
    status = material_reader.document_status(
        wb_subject.subject_id, material["material_id"]
    )
    assert status["has_manual_text"] is True
    assert status["current_parse_revision"] is None
    assert source_preparation.needs_preparation(wb_subject.subject_id, record) is False


def test_pin_artifact_tampering_is_an_error_not_a_legacy_fallback(
    wb_client, wb_subject, no_worker
) -> None:
    _text_only_settings()
    response = _upload(
        wb_client,
        wb_subject,
        [("tamper.md", b"plain automatic fallback", "text/markdown")],
    )
    material = response.json()["materials"][0]
    _release(wb_subject)
    record = _material_record(wb_subject, material["material_id"])
    document = _write_pin(wb_subject, record, text="PINNED ORIGINAL")
    pinned = material_reader.source_blocks(wb_subject.subject_id, material["material_id"])
    assert pinned["status"] == "available"
    assert pinned["parse_selection"] == "pinned"
    assert pinned["blocks"][0]["text"] == "PINNED ORIGINAL"

    path = document_state.document_path(
        wb_subject.subject_id, material["material_id"], document["parse_revision"]
    )
    payload = json.loads(path.read_text(encoding="utf-8"))
    payload["blocks"][0]["text"] = "TAMPERED"
    path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")

    tampered = material_reader.source_blocks(
        wb_subject.subject_id, material["material_id"]
    )
    assert tampered["status"] == "error"
    assert tampered["selection_error"] == document_state.ARTIFACT_INVALID
    assert tampered["blocks"] == []
    assert source_preparation.needs_preparation(wb_subject.subject_id, record) is False


def test_pinned_rich_blocks_are_full_but_legacy_projection_has_no_placeholders(
    wb_client, wb_subject, no_worker
) -> None:
    _text_only_settings()
    response = _upload(
        wb_client,
        wb_subject,
        [("rich.pdf", _pdf_body("RICH SOURCE"), "application/pdf")],
    )
    material = response.json()["materials"][0]
    _release(wb_subject)
    record = _material_record(wb_subject, material["material_id"])
    blocks = [
        {
            "block_id": "doc_image_only",
            "order": 0,
            "kind": "image",
            "text": "",
            "page": 1,
            "slide": None,
            "bbox": None,
            "source_block_ids": ["src_00000_image"],
            "asset_ids": ["asset_" + "a" * 64],
            "formula_source": "none",
            "issues": [
                {
                    "code": "unprocessed_visual",
                    "severity": "info",
                    "page": 1,
                    "slide": None,
                    "block_ids": ["doc_image_only"],
                    "evidence_kind": "deterministic",
                }
            ],
            "review": "unreviewed",
        }
    ]
    coverage = {
        "total": 1,
        "units": [{"page": 1, "slide": None, "state": "unprocessed"}],
        "complete": False,
    }
    _write_pin(
        wb_subject,
        record,
        text="",
        kinds=blocks,
        coverage=coverage,
        assets=[
            {
                "asset_id": "asset_" + "a" * 64,
                "sha256": "a" * 64,
                "mime_type": "image/png",
                "bytes": 68,
            }
        ],
    )

    preview = material_reader.source_blocks(
        wb_subject.subject_id, material["material_id"]
    )
    rich = material_reader.recognition_document(
        wb_subject.subject_id, material["material_id"]
    )
    assert preview["status"] == "available"
    assert preview["blocks"] == []
    assert rich["status"] == "available"
    assert rich["document"]["blocks"][0]["kind"] == "image"
    assert rich["document"]["assets"][0]["mime_type"] == "image/png"
    assert str(wb_subject.materials) not in json.dumps(rich)


def test_legacy_projection_keeps_list_and_table_text_without_raw_html(
    wb_client, wb_subject, no_worker
) -> None:
    _text_only_settings()
    response = _upload(
        wb_client,
        wb_subject,
        [("structured.pdf", _pdf_body("STRUCTURED"), "application/pdf")],
    )
    material = response.json()["materials"][0]
    _release(wb_subject)
    record = _material_record(wb_subject, material["material_id"])
    source = material_reader.resolve_material_file(wb_subject.subject_id, record)
    _write_cache(
        wb_subject,
        source,
        signature=TextOnlyParser().signature({}).hash(),
        text="intro",
        blocks=[
            {"type": "text", "text": "intro", "page_idx": 0},
            {"type": "list", "list_items": ["alpha", "beta"], "page_idx": 0},
            {
                "type": "table",
                "table_body": "<table><tr><td>A</td><td>B</td></tr></table>",
                "page_idx": 0,
            },
        ],
    )
    projection = material_reader.source_blocks(
        wb_subject.subject_id, material["material_id"]
    )
    joined = "\n".join(row["text"] for row in projection["blocks"])
    assert "- alpha" in joined and "- beta" in joined
    assert "| A | B |" in joined
    assert "<table" not in joined
    assert projection["parse_selection"] == "legacy_exact"


def test_manual_text_survives_deleted_auto_source(
    wb_client, wb_subject, no_worker
) -> None:
    _text_only_settings()
    response = _upload(
        wb_client,
        wb_subject,
        [("deleted.md", b"automatic before deletion", "text/markdown")],
    )
    material = response.json()["materials"][0]
    _release(wb_subject)
    record = _material_record(wb_subject, material["material_id"])
    before = material_text.resolve_material_text(
        wb_subject.subject_id, material["material_id"], record=record
    )
    material_text.save_material_text(
        wb_subject.subject_id,
        material["material_id"],
        request_id=str(uuid.uuid4()),
        expected_text_revision=before["text_revision"],
        expected_material_revision=record["revision"],
        base_signature=before["effective_text_signature"],
        blocks=[{"id": before["blocks"][0]["id"], "text": "MANUAL AFTER DELETION"}],
    )
    source = material_reader.resolve_material_file(wb_subject.subject_id, record)
    source.unlink()

    effective = material_text.resolve_material_text(
        wb_subject.subject_id, material["material_id"], record=record
    )
    assert effective["status"] == "available"
    assert effective["user_edited"] is True
    assert "MANUAL AFTER DELETION" in effective["blocks"][0]["text"]
    assert effective["quality"] == "needs_review"
