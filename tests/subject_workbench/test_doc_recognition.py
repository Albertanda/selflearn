"""DOC-R2 D2-01/D2-02 candidate and adoption behaviour."""

from __future__ import annotations

import asyncio
from copy import deepcopy
import hashlib
import json
from pathlib import Path
import threading
import uuid

import pymupdf
import pytest

from deeptutor.services.parsing import recognition_contracts as contracts
from deeptutor.subjects import (
    document_recognition,
    document_state,
    material_catalog,
    material_reader,
    material_text,
    workbench_indexing,
    workbench_jobs,
)
from tests.subject_workbench.test_doc_state import (
    _engine_request,
    _material_record,
    _text_only_settings,
)
from tests.subject_workbench.test_mat1_presentation import _release, _upload


def _upload_one(
    client,
    subject,
    name="notes.md",
    body=b"ORIGINAL BODY",
    mime: str | None = None,
):
    if mime is None:
        mime = "application/pdf" if name.endswith(".pdf") else "text/markdown"
    result = _upload(client, subject, [(name, body, mime)])
    assert result.status_code == 202, result.text
    _release(subject)
    return result.json()["materials"][0]["material_id"]


def _parsed(blocks, *, cache_hit=False, local_to_original=None):
    return {
        "markdown": "\n".join(str(row.get("text") or "") for row in blocks),
        "blocks": blocks,
        "asset_dir": None,
        "workdir": None,
        "cache_hit": cache_hit,
        "local_to_original": local_to_original,
        "usage": {
            "parse_calls": 0 if cache_hit else 1,
            "cache_hits": 1 if cache_hit else 0,
            "fallback_calls": 0,
        },
    }


def _fake_parse(monkeypatch, blocks, *, cache_hit=False, local_to_original=None):
    calls = {"count": 0}

    def parse(*_args, **_kwargs):
        calls["count"] += 1
        return _parsed(
            deepcopy(blocks),
            cache_hit=cache_hit,
            local_to_original=local_to_original,
        )

    monkeypatch.setattr(document_recognition, "_parse_once", parse)
    return calls


def _create(
    subject,
    material_id,
    *,
    scope="all",
    pages=None,
    force=True,
    allow_fallback=False,
    max_pages=200,
    engine_request=None,
    expected_signature=None,
    expected_revision=None,
    auto_repair_after_parse=False,
):
    record = _material_record(subject, material_id)
    identity = material_text.current_text_identity(
        subject.subject_id, material_id, record=record
    )
    return document_recognition.create_parse_job(
        subject.subject_id,
        material_id,
        request_id=str(uuid.uuid4()),
        expected_material_revision=expected_revision or record["revision"],
        expected_effective_text_signature=expected_signature
        or identity["effective_text_signature"],
        engine_request=engine_request or _engine_request(),
        scope=scope,
        pages=pages or [],
        force=force,
        allow_fallback=allow_fallback,
        max_pages=max_pages,
        auto_repair_after_parse=auto_repair_after_parse,
        background_tasks=None,
    )


def _run(subject, job_id):
    asyncio.run(
        document_recognition.run_document_parse_job(subject.subject_id, job_id)
    )
    return workbench_jobs.read_job(subject.subject_id, job_id)


def _candidate(subject, job):
    meta = job["metadata"]
    return document_state.read_parse_revision(
        subject.subject_id,
        meta["material_id"],
        meta["candidate_parse_revision"],
    )


def _status(subject, material_id):
    return document_recognition.status(subject.subject_id, material_id)


def _adopt(
    subject,
    material_id,
    parse_revision,
    *,
    preserve_manual=False,
    replace_manual=False,
    confirm=False,
    review_ack=None,
    request_id=None,
    expected_state=None,
    expected_text=None,
    expected_signature=None,
):
    status = _status(subject, material_id)
    return document_recognition.adopt_candidate(
        subject.subject_id,
        material_id,
        parse_revision,
        request_id=request_id or str(uuid.uuid4()),
        expected_material_revision=status["material_revision"],
        expected_document_state_revision=expected_state
        or status["document_state_revision"],
        expected_text_revision=expected_text
        or status["effective_text_revision"],
        expected_effective_text_signature=expected_signature
        or status["effective_text_signature"],
        preserve_manual=preserve_manual,
        replace_manual=replace_manual,
        confirm_replace_manual=confirm,
        review_ack=review_ack,
    )


def test_candidate_is_private_and_does_not_change_current_text(
    wb_client, wb_subject, no_worker, monkeypatch
):
    _text_only_settings()
    mid = _upload_one(wb_client, wb_subject, body=b"ORIGINAL BODY")
    record = _material_record(wb_subject, mid)
    before = material_text.resolve_material_text(
        wb_subject.subject_id, mid, record=record
    )
    calls = _fake_parse(
        monkeypatch,
        [{"type": "text", "text": "CANDIDATE BODY", "page_idx": 0}],
    )
    created = _create(wb_subject, mid)
    job = _run(wb_subject, created["job"]["job_id"])
    assert job["status"] == "completed", job
    assert calls["count"] == 1
    after = material_text.resolve_material_text(
        wb_subject.subject_id, mid, record=record
    )
    assert after["effective_text_signature"] == before["effective_text_signature"]
    assert after["blocks"] == before["blocks"]
    assert "CANDIDATE BODY" not in "\n".join(
        row["text"] for row in after["blocks"]
    )
    assert not document_state.state_path(wb_subject.subject_id).exists()
    document = _candidate(wb_subject, job)
    assert document["source_sha256"] == record["sha256"]
    assert document_state.read_state(wb_subject.subject_id)["materials"] == {}


def test_candidate_has_sealed_artifact_and_job_public_fields(
    wb_client, wb_subject, no_worker, monkeypatch
):
    _text_only_settings()
    mid = _upload_one(wb_client, wb_subject)
    _fake_parse(monkeypatch, [{"type": "text", "text": "TEXT", "page_idx": 0}])
    created = _create(wb_subject, mid)
    job = _run(wb_subject, created["job"]["job_id"])
    document = _candidate(wb_subject, job)
    manifest = json.loads(
        (
            document_state.revision_dir(
                wb_subject.subject_id, mid, document["parse_revision"]
            )
            / "manifest.json"
        ).read_text()
    )
    assert manifest == document_state.seal_manifest(document)
    view = document_recognition.public_document_job(job)
    assert view["document"]["candidate_parse_revision"] == document["parse_revision"]
    assert "engine_request" not in view["document"]
    assert "/home/" not in json.dumps(view)


def test_source_change_during_parse_keeps_current_and_publishes_nothing(
    wb_client, wb_subject, no_worker, monkeypatch
):
    _text_only_settings()
    mid = _upload_one(wb_client, wb_subject)
    record = _material_record(wb_subject, mid)
    before = material_text.resolve_material_text(
        wb_subject.subject_id, mid, record=record
    )
    source = material_reader.resolve_material_file(wb_subject.subject_id, record)
    original = source.read_bytes()

    def parse(*_args, **_kwargs):
        source.write_bytes(b"CHANGED DURING PARSE")
        return _parsed([{"type": "text", "text": "LATE", "page_idx": 0}])

    monkeypatch.setattr(document_recognition, "_parse_once", parse)
    created = _create(wb_subject, mid)
    job = _run(wb_subject, created["job"]["job_id"])
    assert job["status"] == "failed"
    assert job["error"]["code"] == "workbench_doc_source_changed"
    assert job["metadata"].get("candidate_parse_revision") is None
    source.write_bytes(original)
    after = material_text.resolve_material_text(
        wb_subject.subject_id, mid, record=record
    )
    assert after["effective_text_signature"] == before["effective_text_signature"]
    assert not document_state.state_path(wb_subject.subject_id).exists()


def test_cancel_waits_for_inflight_parse_and_never_publishes(
    wb_client, wb_subject, no_worker, monkeypatch
):
    _text_only_settings()
    mid = _upload_one(wb_client, wb_subject)
    started = threading.Event()
    release = threading.Event()

    def parse(*_args, **_kwargs):
        started.set()
        assert release.wait(10)
        return _parsed([{"type": "text", "text": "LATE", "page_idx": 0}])

    monkeypatch.setattr(document_recognition, "_parse_once", parse)
    created = _create(wb_subject, mid)
    job_id = created["job"]["job_id"]

    async def scenario():
        task = asyncio.create_task(
            document_recognition.run_document_parse_job(
                wb_subject.subject_id, job_id
            )
        )
        while not started.is_set():
            await asyncio.sleep(0.01)
        running = workbench_jobs.read_job(wb_subject.subject_id, job_id)
        workbench_jobs.request_cancel(
            wb_subject.subject_id, job_id, expected_revision=running["revision"]
        )
        release.set()
        await task

    asyncio.run(scenario())
    job = workbench_jobs.read_job(wb_subject.subject_id, job_id)
    assert job["status"] == "cancelled"
    assert job["metadata"].get("candidate_parse_revision") is None
    assert not document_state.state_path(wb_subject.subject_id).exists()


def test_duplicate_create_does_not_parse_twice(
    wb_client, wb_subject, no_worker, monkeypatch
):
    _text_only_settings()
    mid = _upload_one(wb_client, wb_subject)
    calls = _fake_parse(
        monkeypatch, [{"type": "text", "text": "ONCE", "page_idx": 0}]
    )
    record = _material_record(wb_subject, mid)
    identity = material_text.current_text_identity(
        wb_subject.subject_id, mid, record=record
    )
    request_id = str(uuid.uuid4())
    kwargs = dict(
        request_id=request_id,
        expected_material_revision=record["revision"],
        expected_effective_text_signature=identity["effective_text_signature"],
        engine_request=_engine_request(),
        scope="all",
        pages=[],
        force=True,
        allow_fallback=False,
        max_pages=200,
        background_tasks=None,
    )
    first = document_recognition.create_parse_job(
        wb_subject.subject_id, mid, **kwargs
    )
    second = document_recognition.create_parse_job(
        wb_subject.subject_id, mid, **kwargs
    )
    assert second["duplicate"] is True
    assert second["job"]["job_id"] == first["job"]["job_id"]
    assert calls["count"] == 0
    _run(wb_subject, first["job"]["job_id"])
    assert calls["count"] == 1


def test_adopt_no_manual_switches_pointer_and_is_idempotent(
    wb_client, wb_subject, no_worker, monkeypatch
):
    _text_only_settings()
    mid = _upload_one(wb_client, wb_subject, body=b"OLD")
    _fake_parse(monkeypatch, [{"type": "text", "text": "NEW ADOPTED", "page_idx": 0}])
    created = _create(wb_subject, mid)
    job = _run(wb_subject, created["job"]["job_id"])
    document = _candidate(wb_subject, job)
    invalidations = []
    monkeypatch.setattr(
        material_text, "_invalidate_indexes", lambda sid, rows: invalidations.append((sid, rows))
    )
    request_id = str(uuid.uuid4())
    before_status = _status(wb_subject, mid)
    result = _adopt(
        wb_subject,
        mid,
        document["parse_revision"],
        request_id=request_id,
        expected_state=before_status["document_state_revision"],
        expected_text=before_status["effective_text_revision"],
        expected_signature=before_status["effective_text_signature"],
    )
    assert result["adopted"] is True
    assert result["reindex_required"] is True
    assert invalidations
    effective = material_text.resolve_material_text(wb_subject.subject_id, mid)
    assert "NEW ADOPTED" in "\n".join(row["text"] for row in effective["blocks"])
    assert effective["effective_text_signature"] == result["effective_text_signature"]
    pointer = document_state.read_state(wb_subject.subject_id)["materials"][mid]
    assert pointer["parse_revision"] == document["parse_revision"]
    assert pointer["adoption_request_id"] == request_id
    duplicate = _adopt(
        wb_subject,
        mid,
        document["parse_revision"],
        request_id=request_id,
        expected_state=before_status["document_state_revision"],
        expected_text=before_status["effective_text_revision"],
        expected_signature=before_status["effective_text_signature"],
    )
    assert duplicate["duplicate"] is True
    assert duplicate["adopted"] is True


def _make_manual(client, subject, mid, text="MANUAL TEXT"):
    record = _material_record(subject, mid)
    base = material_text.resolve_material_text(
        subject.subject_id, mid, record=record
    )
    saved = material_text.save_material_text(
        subject.subject_id,
        mid,
        request_id=str(uuid.uuid4()),
        expected_text_revision=base["text_revision"],
        expected_material_revision=record["revision"],
        base_signature=base["effective_text_signature"],
        blocks=[{"id": base["blocks"][0]["id"], "text": text}],
    )
    return saved


def test_preserve_manual_does_not_touch_either_pointer(
    wb_client, wb_subject, no_worker, monkeypatch
):
    _text_only_settings()
    mid = _upload_one(wb_client, wb_subject, body=b"OLD")
    _make_manual(wb_client, wb_subject, mid, "KEEP MANUAL")
    _fake_parse(monkeypatch, [{"type": "text", "text": "CANDIDATE", "page_idx": 0}])
    created = _create(wb_subject, mid)
    job = _run(wb_subject, created["job"]["job_id"])
    document = _candidate(wb_subject, job)
    before_text = material_text.read_state(wb_subject.subject_id)
    before_doc = document_state.read_state(wb_subject.subject_id)
    effective_before = material_text.resolve_material_text(wb_subject.subject_id, mid)
    result = _adopt(
        wb_subject,
        mid,
        document["parse_revision"],
        preserve_manual=True,
    )
    assert result["adopted"] is False
    assert result["reason"] == "manual_preserved"
    assert result["effective_text_revision"] == effective_before["text_revision"]
    assert material_text.read_state(wb_subject.subject_id) == before_text
    assert document_state.read_state(wb_subject.subject_id) == before_doc
    effective_after = material_text.resolve_material_text(wb_subject.subject_id, mid)
    assert "KEEP MANUAL" in "\n".join(
        row["text"] for row in effective_after["blocks"]
    )
    assert "CANDIDATE" not in "\n".join(
        row["text"] for row in effective_after["blocks"]
    )


def test_replace_manual_creates_new_version_and_keeps_old(
    wb_client, wb_subject, no_worker, monkeypatch
):
    _text_only_settings()
    mid = _upload_one(wb_client, wb_subject, body=b"OLD")
    manual = _make_manual(wb_client, wb_subject, mid, "OLD MANUAL")
    old_revision = manual["text_revision"]
    _fake_parse(monkeypatch, [{"type": "text", "text": "NEW MANUAL BASE", "page_idx": 0}])
    created = _create(wb_subject, mid)
    job = _run(wb_subject, created["job"]["job_id"])
    document = _candidate(wb_subject, job)
    result = _adopt(
        wb_subject,
        mid,
        document["parse_revision"],
        replace_manual=True,
        confirm=True,
    )
    assert result["adopted"] is True
    assert result["user_edited"] is True
    assert result["effective_text_revision"] != old_revision
    assert result["effective_text_revision"].startswith("txtrev_")
    old = material_text.read_revision(wb_subject.subject_id, mid, old_revision)
    assert old["blocks"][0]["text"] == "OLD MANUAL"
    effective = material_text.resolve_material_text(wb_subject.subject_id, mid)
    assert "NEW MANUAL BASE" in "\n".join(
        row["text"] for row in effective["blocks"]
    )
    assert effective["user_edited"] is True
    pointer = document_state.read_state(wb_subject.subject_id)["materials"][mid]
    assert pointer["parse_revision"] == document["parse_revision"]


def test_replace_manual_requires_confirmation(
    wb_client, wb_subject, no_worker, monkeypatch
):
    _text_only_settings()
    mid = _upload_one(wb_client, wb_subject)
    _make_manual(wb_client, wb_subject, mid, "MANUAL")
    _fake_parse(monkeypatch, [{"type": "text", "text": "CANDIDATE", "page_idx": 0}])
    job = _run(wb_subject, _create(wb_subject, mid)["job"]["job_id"])
    document = _candidate(wb_subject, job)
    with pytest.raises(Exception) as exc:
        _adopt(
            wb_subject,
            mid,
            document["parse_revision"],
            replace_manual=True,
            confirm=False,
        )
    assert getattr(exc.value, "code", None) == document_recognition.WorkbenchCode.INVALID_INPUT


def test_adoption_rolls_back_state_and_text_on_receipt_failure(
    wb_client, wb_subject, no_worker, monkeypatch
):
    _text_only_settings()
    mid = _upload_one(wb_client, wb_subject, body=b"OLD")
    _fake_parse(monkeypatch, [{"type": "text", "text": "NEW", "page_idx": 0}])
    job = _run(wb_subject, _create(wb_subject, mid)["job"]["job_id"])
    document = _candidate(wb_subject, job)
    before_doc = document_state.read_state(wb_subject.subject_id)
    before_text = material_text.read_state(wb_subject.subject_id)
    before_effective = material_text.resolve_material_text(wb_subject.subject_id, mid)

    def fail(*_args, **_kwargs):
        raise RuntimeError("injected receipt failure")

    monkeypatch.setattr(document_recognition, "_remember_adoption", fail)
    with pytest.raises(RuntimeError):
        _adopt(wb_subject, mid, document["parse_revision"])
    assert document_state.read_state(wb_subject.subject_id) == before_doc
    assert material_text.read_state(wb_subject.subject_id) == before_text
    after = material_text.resolve_material_text(wb_subject.subject_id, mid)
    assert after["effective_text_signature"] == before_effective["effective_text_signature"]


def _write_error_candidate(subject, material_id):
    record = _material_record(subject, material_id)
    parse_revision = "dprev_" + hashlib.sha256(uuid.uuid4().bytes).hexdigest()[:32]
    block = {
        "block_id": "doc_bad",
        "order": 0,
        "kind": "text",
        "text": "bad \ufffd\ufffd\ufffd text",
        "page": None,
        "slide": None,
        "bbox": None,
        "source_block_ids": ["src"],
        "asset_ids": [],
        "formula_source": "none",
        "issues": [],
        "review": "unreviewed",
    }
    document = {
        "schema_version": 1,
        "parse_revision": parse_revision,
        "material_id": material_id,
        "material_revision": record["revision"],
        "source_sha256": record["sha256"],
        "engine_request": _engine_request(),
        "base_parse_revision": None,
        "original_pages": [],
        "blocks": [block],
        "coverage": {"total": None, "units": [], "complete": False},
        "quality": "needs_review",
        "issues": [
            {
                "code": "replacement_character",
                "severity": "error",
                "page": None,
                "slide": None,
                "block_ids": ["doc_bad"],
                "evidence_kind": "deterministic",
            }
        ],
        "review": "unreviewed",
        "assets": [],
        "created_at": "2026-11-01T00:00:00Z",
        "artifact_sha256": "0" * 64,
    }
    document["artifact_sha256"] = contracts.artifact_digest(document)
    document = contracts.validate_parse_revision(document)
    path = document_state.document_path(subject.subject_id, material_id, parse_revision)
    path.parent.mkdir(parents=True, exist_ok=True)
    json.dump(document, path.open("w"), ensure_ascii=False)
    manifest = document_state.seal_manifest(document)
    json.dump(manifest, (path.parent / "manifest.json").open("w"))
    return document


def test_error_quality_requires_current_artifact_ack(
    wb_client, wb_subject, no_worker
):
    _text_only_settings()
    mid = _upload_one(wb_client, wb_subject)
    document = _write_error_candidate(wb_subject, mid)
    with pytest.raises(Exception) as exc:
        _adopt(wb_subject, mid, document["parse_revision"])
    assert getattr(exc.value, "code", None) == document_recognition.WorkbenchCode.DOC_REVIEW_REQUIRED
    result = _adopt(
        wb_subject,
        mid,
        document["parse_revision"],
        review_ack={
            "artifact_sha256": document["artifact_sha256"],
            "issue_codes": ["replacement_character"],
        },
    )
    assert result["adopted"] is True
    assert "replacement_character" in result["warnings_retained"]


def test_wrong_state_version_and_source_change_are_conflicts(
    wb_client, wb_subject, no_worker, monkeypatch
):
    _text_only_settings()
    mid = _upload_one(wb_client, wb_subject)
    _fake_parse(monkeypatch, [{"type": "text", "text": "NEW", "page_idx": 0}])
    job = _run(wb_subject, _create(wb_subject, mid)["job"]["job_id"])
    document = _candidate(wb_subject, job)
    before_status = _status(wb_subject, mid)
    with pytest.raises(Exception) as exc:
        _adopt(
            wb_subject,
            mid,
            document["parse_revision"],
            expected_state="dstate_ffffffffffffffffffff",
        )
    assert getattr(exc.value, "code", None) == document_recognition.WorkbenchCode.DOC_REVISION_CONFLICT
    record = _material_record(wb_subject, mid)
    material_reader.resolve_material_file(wb_subject.subject_id, record).write_bytes(
        b"CHANGED"
    )
    with pytest.raises(Exception) as changed:
        document_recognition.adopt_candidate(
            wb_subject.subject_id,
            mid,
            document["parse_revision"],
            request_id=str(uuid.uuid4()),
            expected_material_revision=before_status["material_revision"],
            expected_document_state_revision=before_status["document_state_revision"],
            expected_text_revision=before_status["effective_text_revision"],
            expected_effective_text_signature=before_status["effective_text_signature"],
            preserve_manual=False,
            replace_manual=False,
            confirm_replace_manual=False,
        )
    assert getattr(changed.value, "code", None) == document_recognition.WorkbenchCode.DOC_SOURCE_CHANGED


def test_more_than_limit_pages_is_rejected(wb_client, wb_subject, no_worker):
    _text_only_settings()
    document = pymupdf.open()
    for index in range(2):
        page = document.new_page()
        page.insert_text((72, 72), f"PAGE {index}")
    body = document.tobytes()
    document.close()
    mid = _upload_one(wb_client, wb_subject, name="two.pdf", body=body)
    with pytest.raises(Exception) as exc:
        _create(wb_subject, mid, scope="pages", pages=[1, 2], max_pages=1)
    assert getattr(exc.value, "code", None) == document_recognition.WorkbenchCode.DOC_BUDGET_EXHAUSTED
    with pytest.raises(Exception) as out:
        _create(wb_subject, mid, scope="pages", pages=[201])
    assert getattr(out.value, "code", None) == document_recognition.WorkbenchCode.DOC_LIMIT_EXCEEDED


def test_index_runner_and_embedding_are_never_called_by_candidate_or_adopt(
    wb_client, wb_subject, no_worker, monkeypatch
):
    _text_only_settings()
    mid = _upload_one(wb_client, wb_subject)
    calls: list[str] = []

    async def forbidden(*_args, **_kwargs):
        calls.append("index")
        raise AssertionError("index runner called")

    async def forbidden_embedding(*_args, **_kwargs):
        calls.append("embedding")
        raise AssertionError("embedding called")

    from deeptutor.services.embedding.client import EmbeddingClient

    monkeypatch.setattr(workbench_indexing, "_run_index", forbidden)
    monkeypatch.setattr(EmbeddingClient, "embed", forbidden_embedding)
    monkeypatch.setattr(EmbeddingClient, "embed_contents", forbidden_embedding)
    _fake_parse(monkeypatch, [{"type": "text", "text": "TEXT", "page_idx": 0}])
    job = _run(wb_subject, _create(wb_subject, mid)["job"]["job_id"])
    document = _candidate(wb_subject, job)
    _adopt(wb_subject, mid, document["parse_revision"])
    assert calls == []


def test_exact_cache_is_copied_without_global_write_or_parser_call(
    wb_client, wb_subject, no_worker, monkeypatch
):
    from deeptutor.services.parsing.engines.text_only.engine import TextOnlyParser
    from deeptutor.services.parsing.service import ParseService
    from deeptutor.subjects import json_store, store
    from tests.subject_workbench.test_doc_state import _write_cache

    _text_only_settings()
    document = pymupdf.open()
    for index in range(2):
        page = document.new_page()
        page.insert_text((72, 72), f"CACHE PAGE {index + 1}")
    body = document.tobytes()
    document.close()
    mid = _upload_one(wb_client, wb_subject, name="cache.pdf", body=body)
    record = _material_record(wb_subject, mid)
    source = material_reader.resolve_material_file(wb_subject.subject_id, record)
    cache_dir = _write_cache(
        wb_subject,
        source,
        signature=TextOnlyParser().signature({}).hash(),
        text="CACHE PAGE 1\n\nCACHE PAGE 2",
        blocks=[
            {"type": "text", "text": "CACHE PAGE 1", "page_idx": 0},
            {"type": "text", "text": "CACHE PAGE 2", "page_idx": 1},
        ],
    )
    before = material_text.resolve_material_text(
        wb_subject.subject_id, mid, record=record
    )
    before_tree = {
        path.relative_to(cache_dir).as_posix(): hashlib.sha256(path.read_bytes()).hexdigest()
        for path in sorted(cache_dir.rglob("*"))
        if path.is_file()
    }

    def forbidden(*_args, **_kwargs):
        raise AssertionError("parse_into must not run on an exact cache hit")

    monkeypatch.setattr(ParseService, "parse_into", forbidden)
    created = _create(wb_subject, mid, force=False)
    job = _run(wb_subject, created["job"]["job_id"])
    assert job["status"] == "completed", job
    assert job["metadata"]["cache_hit"] is True
    assert job["metadata"]["usage"]["parse_calls"] == 0
    candidate = _candidate(wb_subject, job)
    assert "CACHE PAGE 1" in candidate["blocks"][0]["text"]
    after_tree = {
        path.relative_to(cache_dir).as_posix(): hashlib.sha256(path.read_bytes()).hexdigest()
        for path in sorted(cache_dir.rglob("*"))
        if path.is_file()
    }
    assert before_tree == after_tree
    after = material_text.resolve_material_text(
        wb_subject.subject_id, mid, record=record
    )
    assert after["effective_text_signature"] == before["effective_text_signature"]


def test_pages_scope_maps_pdf_subset_and_preserves_baseline_pages(
    wb_client, wb_subject, no_worker, monkeypatch
):
    _text_only_settings()
    document = pymupdf.open()
    for index in range(3):
        page = document.new_page()
        page.insert_text((72, 72), f"PHYSICAL PAGE {index + 1}")
    body = document.tobytes()
    document.close()
    mid = _upload_one(wb_client, wb_subject, name="pages.pdf", body=body)
    _fake_parse(
        monkeypatch,
        [
            {"type": "text", "text": "NEW PAGE 1", "page_idx": 0},
            {"type": "text", "text": "NEW PAGE 3", "page_idx": 1},
        ],
        local_to_original={1: 1, 2: 3},
    )
    created = _create(
        wb_subject, mid, scope="pages", pages=[1, 3], max_pages=2
    )
    job = _run(wb_subject, created["job"]["job_id"])
    assert job["status"] == "completed", job
    candidate = _candidate(wb_subject, job)
    assert candidate["original_pages"] == [1, 3]
    assert [row["page"] for row in candidate["blocks"]] == [1, 3]
    assert candidate["coverage"]["total"] == 3
    assert candidate["coverage"]["complete"] is False
    states = {row["page"]: row["state"] for row in candidate["coverage"]["units"]}
    assert states == {1: "recognized", 2: "unprocessed", 3: "recognized"}

    adopted = _adopt(wb_subject, mid, candidate["parse_revision"])
    assert adopted["adopted"] is True
    _fake_parse(
        monkeypatch,
        [{"type": "text", "text": "NEW PAGE 2", "page_idx": 0}],
        local_to_original={1: 2},
    )
    created_pages = _create(
        wb_subject, mid, scope="pages", pages=[2], max_pages=1
    )
    pages_job = _run(wb_subject, created_pages["job"]["job_id"])
    assert pages_job["status"] == "completed", pages_job
    pages_candidate = _candidate(wb_subject, pages_job)
    assert pages_candidate["base_parse_revision"] == candidate["parse_revision"]
    by_page = {
        row["page"]: row["text"]
        for row in pages_candidate["blocks"]
        if row.get("page") is not None
    }
    assert by_page[2] == "NEW PAGE 2"
    assert "NEW PAGE 1" in by_page[1]
    assert "NEW PAGE 3" in by_page[3]
    assert [row["order"] for row in pages_candidate["blocks"]] == list(
        range(len(pages_candidate["blocks"]))
    )


def test_fallback_runs_once_only_when_authorized(
    wb_client, wb_subject, no_worker, monkeypatch
):
    from deeptutor.services.config.runtime_settings import (
        get_runtime_settings_service,
        load_document_parsing_settings,
    )
    from tests.subject_workbench.test_doc_state import _mineru_settings

    _mineru_settings()
    service = get_runtime_settings_service()
    payload = load_document_parsing_settings()
    payload["engine"] = "mineru"
    mineru = dict(payload["engines"]["mineru"])
    mineru["mode"] = "cloud"
    mineru["api_token"] = "fake-token"
    mineru["model_version"] = "pipeline"
    payload["engines"]["mineru"] = mineru
    service.save_document_parsing(payload)
    request = document_recognition._mineru_request(
        backend_mode="cloud",
        model_version="pipeline",
        language="auto",
        is_ocr=False,
        enable_formula=True,
        enable_table=True,
    )
    document = pymupdf.open()
    page = document.new_page()
    page.insert_text((72, 72), "FALLBACK PAGE")
    body = document.tobytes()
    document.close()
    mid = _upload_one(wb_client, wb_subject, name="fallback.pdf", body=body)
    requests = []

    def parse(*_args, request=None, **_kwargs):
        requests.append(dict(request))
        if request["model_version"] == "pipeline":
            return _parsed(
                [{"type": "text", "text": "bad \ufffd\ufffd\ufffd", "page_idx": 0}]
            )
        return _parsed([{"type": "text", "text": "GOOD VLM", "page_idx": 0}])

    monkeypatch.setattr(document_recognition, "_parse_once", parse)
    created = _create(
        wb_subject,
        mid,
        engine_request=request,
        allow_fallback=True,
    )
    job = _run(wb_subject, created["job"]["job_id"])
    assert job["status"] == "completed", job
    assert job["metadata"]["fallback_used"] is True
    assert [row["model_version"] for row in requests] == ["pipeline", "vlm"]
    candidate = _candidate(wb_subject, job)
    assert candidate["engine_request"]["model_version"] == "vlm"
    assert candidate["quality"] == "pass"
    assert "GOOD VLM" in candidate["blocks"][0]["text"]
    listed = document_recognition.recent_candidates(wb_subject.subject_id, mid)
    assert listed[0]["model_version"] == "vlm"


def test_unadopted_candidates_are_not_exported(
    wb_client, wb_subject, no_worker, monkeypatch
):
    from deeptutor.subjects import export_bundle, uploads

    _text_only_settings()
    mid = _upload_one(wb_client, wb_subject, name="export.txt", body=b"OLD")
    _fake_parse(monkeypatch, [{"type": "text", "text": "ADOPTED EXPORT", "page_idx": 0}])
    job = _run(wb_subject, _create(wb_subject, mid)["job"]["job_id"])
    document = _candidate(wb_subject, job)
    assert document_state.export_projection(wb_subject.subject_id)["revisions"] == []
    _adopt(wb_subject, mid, document["parse_revision"])
    first_projection = document_state.export_projection(wb_subject.subject_id)
    assert [row["parse_revision"] for row in first_projection["revisions"]] == [
        document["parse_revision"]
    ]
    _fake_parse(monkeypatch, [{"type": "text", "text": "UNADOPTED", "page_idx": 0}])
    second = _run(wb_subject, _create(wb_subject, mid)["job"]["job_id"])
    second_doc = _candidate(wb_subject, second)
    projection = document_state.export_projection(wb_subject.subject_id)
    assert [row["parse_revision"] for row in projection["revisions"]] == [
        document["parse_revision"]
    ]
    assert second_doc["parse_revision"] != document["parse_revision"]

    uploads.reset_registry_for_tests()
    result = export_bundle.export_subject_bundle(wb_subject.subject_id)
    import zipfile

    with zipfile.ZipFile(result["zip_path"]) as archive:
        names = set(archive.namelist())
        payload = json.loads(
            archive.read("learning/document_parse_revisions.json")
        )
        assert [row["parse_revision"] for row in payload["revisions"]] == [
            document["parse_revision"]
        ]
        assert not any(
            second_doc["parse_revision"] in name for name in names
        )
        assert not any("document_parse_work" in name for name in names)


def test_local_mineru_pptx_is_rejected_before_any_job(
    wb_client, wb_subject, no_worker
):
    from pptx import Presentation
    from pptx.util import Inches

    from tests.subject_workbench.test_doc_state import _mineru_settings

    _mineru_settings()
    presentation = Presentation()
    slide = presentation.slides.add_slide(presentation.slide_layouts[6])
    box = slide.shapes.add_textbox(Inches(1), Inches(1), Inches(2), Inches(1))
    box.text = "LOCAL PPTX"
    import io

    raw = io.BytesIO()
    presentation.save(raw)
    mid = _upload_one(
        wb_client,
        wb_subject,
        name="local.pptx",
        body=raw.getvalue(),
        mime="application/vnd.openxmlformats-officedocument.presentationml.presentation",
    )
    request = document_recognition._mineru_request(
        backend_mode="local",
        model_version="pipeline",
        language="auto",
        is_ocr=False,
        enable_formula=True,
        enable_table=True,
    )
    with pytest.raises(Exception) as exc:
        _create(wb_subject, mid, engine_request=request)
    assert getattr(exc.value, "code", None) == document_recognition.WorkbenchCode.DOC_UNSUPPORTED
    assert workbench_jobs.list_job_records(wb_subject.subject_id, kind="document_parse") == []


def test_oversized_and_empty_candidates_fail_without_current_change(
    wb_client, wb_subject, no_worker, monkeypatch
):
    _text_only_settings()
    mid = _upload_one(wb_client, wb_subject, body=b"ORIGINAL")
    record = _material_record(wb_subject, mid)
    before = material_text.resolve_material_text(
        wb_subject.subject_id, mid, record=record
    )
    _fake_parse(monkeypatch, [{"type": "text", "text": "x" * 2_000_001}])
    job = _run(wb_subject, _create(wb_subject, mid)["job"]["job_id"])
    assert job["status"] == "failed"
    assert job["error"]["code"] == "workbench_doc_limit_exceeded"
    _fake_parse(monkeypatch, [{"type": "text", "text": ""}])
    empty = _run(wb_subject, _create(wb_subject, mid)["job"]["job_id"])
    assert empty["status"] == "failed"
    assert empty["error"]["code"] == "workbench_doc_artifact_invalid"
    after = material_text.resolve_material_text(
        wb_subject.subject_id, mid, record=record
    )
    assert after["effective_text_signature"] == before["effective_text_signature"]


def test_active_index_writer_blocks_adoption(
    wb_client, wb_subject, no_worker, monkeypatch
):
    _text_only_settings()
    mid = _upload_one(wb_client, wb_subject)
    _fake_parse(monkeypatch, [{"type": "text", "text": "TEXT", "page_idx": 0}])
    job = _run(wb_subject, _create(wb_subject, mid)["job"]["job_id"])
    document = _candidate(wb_subject, job)
    record = _material_record(wb_subject, mid)
    active = workbench_jobs.create_job(
        wb_subject.subject_id,
        kind="retrieval_index",
        kb_name=str(record.get("kb_name") or "textbook-kb"),
        source_revision="cat_active",
        source_set=[
            {
                "material_id": mid,
                "material_revision": record["revision"],
                "sha256": record["sha256"],
            }
        ],
        task_id="workbench_active_fixture",
        materials_dir="",
        expected_source_fingerprint=record["sha256"],
        request_id=str(uuid.uuid4()),
        request_digest="a" * 64,
    )["job"]
    try:
        with pytest.raises(Exception) as exc:
            _adopt(wb_subject, mid, document["parse_revision"])
        assert getattr(exc.value, "code", None) == document_recognition.WorkbenchCode.JOB_BUSY
        assert not document_state.state_path(wb_subject.subject_id).exists()
    finally:
        workbench_jobs.complete_job(
            wb_subject.subject_id,
            active["job_id"],
            status="cancelled",
            phase="cancelled",
        )


def test_same_adoption_request_id_with_different_payload_conflicts(
    wb_client, wb_subject, no_worker, monkeypatch
):
    _text_only_settings()
    mid = _upload_one(wb_client, wb_subject)
    _fake_parse(monkeypatch, [{"type": "text", "text": "TEXT", "page_idx": 0}])
    job = _run(wb_subject, _create(wb_subject, mid)["job"]["job_id"])
    document = _candidate(wb_subject, job)
    request_id = str(uuid.uuid4())
    before = _status(wb_subject, mid)
    _adopt(
        wb_subject,
        mid,
        document["parse_revision"],
        request_id=request_id,
        expected_state=before["document_state_revision"],
        expected_text=before["effective_text_revision"],
        expected_signature=before["effective_text_signature"],
    )
    with pytest.raises(Exception) as exc:
        _adopt(
            wb_subject,
            mid,
            document["parse_revision"],
            request_id=request_id,
            preserve_manual=False,
            expected_state="dstate_ffffffffffffffffffff",
        )
    assert getattr(exc.value, "code", None) == document_recognition.WorkbenchCode.IDEMPOTENCY_CONFLICT


def test_abandoned_document_job_is_interrupted_not_retried(
    wb_client, wb_subject, no_worker, monkeypatch
):
    _text_only_settings()
    mid = _upload_one(wb_client, wb_subject)
    job = _create(wb_subject, mid)["job"]
    monkeypatch.setattr(workbench_jobs, "owner_is_alive", lambda _record: False)
    recovered = workbench_jobs.recover_interrupted_jobs(wb_subject.subject_id)
    assert job["job_id"] in recovered
    stored = workbench_jobs.read_job(wb_subject.subject_id, job["job_id"])
    assert stored["status"] == "interrupted"
    assert stored["metadata"].get("candidate_parse_revision") is None
    assert not document_state.state_path(wb_subject.subject_id).exists()
