"""DOC-R3 D3-01..D3-03 visual targets, ledger, candidates and edits."""

from __future__ import annotations

import asyncio
import base64
from copy import deepcopy
import hashlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import threading
import uuid

from PIL import Image
import pymupdf
import pytest

from deeptutor.services.llm.types import TutorResponse
from deeptutor.services.parsing import recognition_contracts as contracts
from deeptutor.subjects import (
    document_recognition,
    document_state,
    document_visual,
    material_reader,
    material_text,
    source_preparation,
    workbench_indexing,
    workbench_jobs,
)
from deeptutor.subjects.workbench_errors import WorkbenchCode, WorkbenchError
from tests.subject_workbench.test_doc_recognition import (
    _adopt,
    _candidate,
    _create,
    _fake_parse,
    _make_manual,
    _run,
    _text_only_settings,
    _upload_one,
)
from tests.subject_workbench.test_doc_state import _material_record


def _catalog() -> dict:
    return {
        "version": 1,
        "services": {
            "vision": {
                "active_profile_id": "vision-main",
                "active_model_id": "vision-main-model",
                "profiles": [
                    {
                        "id": "vision-main",
                        "name": "Vision main",
                        "binding": "openai",
                        "base_url": "https://vision.invalid/v1",
                        "api_key": "sk-fictitious",
                        "api_version": "",
                        "extra_headers": {},
                        "models": [
                            {
                                "id": "vision-main-model",
                                "name": "Vision main model",
                                "model": "gpt-4o",
                            }
                        ],
                    }
                ],
            }
        },
    }


@pytest.fixture
def visual_catalog(monkeypatch):
    catalog = _catalog()
    monkeypatch.setattr(document_visual, "_load_catalog", lambda: deepcopy(catalog))
    return catalog


def _model_ref() -> dict:
    row = document_visual.visual_models()["models"][0]
    return {
        "profile_id": row["profile_id"],
        "model_id": row["model_id"],
        "fingerprint": row["fingerprint"],
    }


def _pdf_pages(count: int = 8) -> bytes:
    document = pymupdf.open()
    for index in range(count):
        page = document.new_page()
        page.insert_text((72, 72), f"PAGE {index + 1} ORIGINAL")
    body = document.tobytes()
    document.close()
    return body


def _base_blocks(count: int, *, page5_text: str = r"u_t + u u_x - \alpha u_{xx} = 0"):
    out = []
    for index in range(count):
        text = page5_text if index == 4 else f"PAGE {index + 1} ORIGINAL"
        row = {"type": "text", "text": text, "page_idx": index}
        if index == 4:
            row = {"type": "formula", "text": text, "page_idx": index}
        out.append(row)
    return out


def _identity(subject, mid):
    record = _material_record(subject, mid)
    return material_text.current_text_identity(subject.subject_id, mid, record=record), record


def _base_candidate(subject, mid, monkeypatch, *, pages=8, page5_text=None):
    _fake_parse(
        monkeypatch,
        _base_blocks(pages, **({"page5_text": page5_text} if page5_text else {})),
    )
    created = _create(subject, mid, force=True)
    job = _run(subject, created["job"]["job_id"])
    assert job["status"] == "completed", job
    return _candidate(subject, job), job


def _create_visual(
    subject,
    mid,
    base_document,
    *,
    targets,
    model_ref=None,
    max_calls=None,
    per_call=512,
    reserved=None,
    expected_signature=None,
    expected_revision=None,
    request_id=None,
):
    identity, record = _identity(subject, mid)
    return document_visual.create_visual_job(
        subject.subject_id,
        mid,
        request_id=request_id or str(uuid.uuid4()),
        expected_material_revision=expected_revision or record["revision"],
        expected_effective_text_signature=expected_signature
        or identity["effective_text_signature"],
        base_parse_revision=base_document["parse_revision"],
        model_ref=model_ref or _model_ref(),
        targets=targets,
        max_calls=max_calls if max_calls is not None else len(targets),
        max_output_tokens_per_call=per_call,
        max_reserved_output_tokens=reserved if reserved is not None else len(targets) * per_call,
        background_tasks=None,
    )


def _run_visual(subject, job_id):
    asyncio.run(document_visual.run_document_visual_job(subject.subject_id, job_id))
    return workbench_jobs.read_job(subject.subject_id, job_id)


def _fake_vision(monkeypatch, texts: dict[int, str], *, usage=None, finish="stop"):
    calls: list[dict] = []

    async def fake(**kwargs):
        calls.append(dict(kwargs))
        page = kwargs["page"]
        text = texts.get(page, "")
        return {
            "text": text,
            "finish_reason": finish,
            "truncated": finish in {"length", "max_tokens", "max_output_tokens"},
            "actual_input_tokens": (usage or {}).get("input", 100),
            "actual_output_tokens": (usage or {}).get("output", 20),
            "actual_reasoning_tokens": (usage or {}).get("reasoning"),
            "actual_cached_input_tokens": (usage or {}).get("cached"),
            "usage_complete": (usage or {}).get("complete", True),
            "cache_hit": bool((usage or {}).get("cached")),
        }

    monkeypatch.setattr(document_visual, "_call_vision", fake)
    return calls


def _visual_candidate(subject, job):
    meta = job["metadata"]
    document = document_state.read_parse_revision(
        subject.subject_id, meta["material_id"], meta["candidate_parse_revision"]
    )
    provenance = document_state.read_visual_provenance(
        subject.subject_id, meta["material_id"], document["parse_revision"], document
    )
    return document, provenance


def test_visual_inputs_are_traceable_and_only_selected_pages_change(
    wb_client, wb_subject, no_worker, monkeypatch, visual_catalog
):
    _text_only_settings()
    mid = _upload_one(
        wb_client, wb_subject, name="visual.pdf", body=_pdf_pages(8), mime="application/pdf"
    )
    base_document, _base_job = _base_candidate(wb_subject, mid, monkeypatch)
    record = _material_record(wb_subject, mid)
    source = material_reader.resolve_material_file(wb_subject.subject_id, record)
    before = material_text.resolve_material_text(
        wb_subject.subject_id, mid, record=record
    )
    calls = _fake_vision(
        monkeypatch,
        {
            3: "VISUAL PAGE 3\n\nsecond line",
            5: r"u_t + u u_x - a u_{xx} = 0",
            7: "VISUAL PAGE 7",
            8: "VISUAL PAGE 8",
        },
    )
    created = _create_visual(
        wb_subject,
        mid,
        base_document,
        targets=[
            {"page": 3, "asset_id": None, "bbox": None},
            {"page": 5, "asset_id": None, "bbox": None},
            {"page": 7, "asset_id": None, "bbox": None},
            {"page": 8, "asset_id": None, "bbox": None},
        ],
    )
    job = _run_visual(wb_subject, created["job"]["job_id"])
    assert job["status"] == "completed", job
    assert len(calls) == 4
    assert [row["page"] for row in calls] == [3, 5, 7, 8]
    expected_page5 = document_visual._pdf_page_png(source, page=5, bbox=None)[0]
    assert calls[1]["image_bytes"] == expected_page5
    assert calls[1]["image_bytes"][:8] == b"\x89PNG\r\n\x1a\n"
    after = material_text.resolve_material_text(
        wb_subject.subject_id, mid, record=record
    )
    assert after["effective_text_signature"] == before["effective_text_signature"]
    assert not document_state.state_path(wb_subject.subject_id).exists()
    document, provenance = _visual_candidate(wb_subject, job)
    assert document["engine_request"]["engine"] == "vision"
    assert document["base_parse_revision"] == base_document["parse_revision"]
    assert document["original_pages"] == [3, 5, 7, 8]
    assert document["coverage"]["total"] == 8
    assert provenance["model"]["profile_id"] == "vision-main"
    assert provenance["visual_artifact_sha256"] == provenance["visual_artifact_sha256"]
    assert len(provenance["targets"]) == 4
    for target in provenance["targets"]:
        assert any(
            asset["asset_id"] == target["input_asset_id"]
            for asset in document["assets"]
        )
        assert target["input_sha256"] == next(
            asset["sha256"] for asset in document["assets"]
            if asset["asset_id"] == target["input_asset_id"]
        )
    base_by_page = {
        row["page"]: row["text"] for row in base_document["blocks"] if row.get("page")
    }
    candidate_by_page: dict[int, list[str]] = {}
    for block in document["blocks"]:
        candidate_by_page.setdefault(int(block["page"]), []).append(block["text"])
    for page in (1, 2, 4, 6):
        assert candidate_by_page[page] == [base_by_page[page]]
    assert "VISUAL PAGE 3" in "\n".join(candidate_by_page[3])
    assert "second line" in "\n".join(candidate_by_page[3])
    assert any("a u_{xx}" in text for text in candidate_by_page[5])
    assert base_by_page[5].count(r"\alpha") == 1
    assert any(
        row["code"] == "formula_symbol_conflict" and row["page"] == 5
        for row in document["issues"]
    )
    assert provenance["targets"][1]["status"] == "success"
    assert provenance["usage"]["actual_total_tokens"] == 4 * 120
    assert provenance["usage"]["missing_usage_calls"] == 0
    public = document_recognition.public_document_job(job)
    assert public["document"]["kind"] == "document_visual"
    assert public["document"]["usage"]["actual_total_tokens"] == 480
    assert "api_key" not in json.dumps(public)
    assert "vision.invalid" not in json.dumps(public)


def test_visual_idempotency_precedes_a_new_model_lookup(
    wb_client, wb_subject, no_worker, monkeypatch, visual_catalog
):
    _text_only_settings()
    mid = _upload_one(
        wb_client, wb_subject, name="idem.pdf", body=_pdf_pages(2), mime="application/pdf"
    )
    base_document, _ = _base_candidate(wb_subject, mid, monkeypatch, pages=2)
    request_id = str(uuid.uuid4())
    frozen_ref = _model_ref()
    first = _create_visual(
        wb_subject,
        mid,
        base_document,
        targets=[{"page": 1, "asset_id": None, "bbox": None}],
        request_id=request_id,
        model_ref=frozen_ref,
    )
    assert first["duplicate"] is False
    # The model is removed from the catalog; replaying the exact same request
    # must return the original job instead of opening a new-call prerequisite.
    visual_catalog["services"]["vision"]["profiles"] = []
    second = _create_visual(
        wb_subject,
        mid,
        base_document,
        targets=[{"page": 1, "asset_id": None, "bbox": None}],
        request_id=request_id,
        model_ref=frozen_ref,
    )
    assert second["duplicate"] is True
    assert second["job"]["job_id"] == first["job"]["job_id"]
    with pytest.raises(WorkbenchError) as exc:
        _create_visual(
            wb_subject,
            mid,
            base_document,
            targets=[{"page": 2, "asset_id": None, "bbox": None}],
            request_id=request_id,
            model_ref=frozen_ref,
        )
    assert exc.value.code == WorkbenchCode.IDEMPOTENCY_CONFLICT


def test_visual_budget_is_derived_from_targets_and_can_pause(
    wb_client, wb_subject, no_worker, monkeypatch, visual_catalog
):
    _text_only_settings()
    mid = _upload_one(
        wb_client, wb_subject, name="budget.pdf", body=_pdf_pages(2), mime="application/pdf"
    )
    base_document, _ = _base_candidate(wb_subject, mid, monkeypatch, pages=2)
    calls = _fake_vision(monkeypatch, {1: "ONE", 2: "TWO"})
    targets = [
        {"page": 1, "asset_id": None, "bbox": None},
        {"page": 2, "asset_id": None, "bbox": None},
    ]
    created = _create_visual(wb_subject, mid, base_document, targets=targets)
    stored = workbench_jobs.read_job(wb_subject.subject_id, created["job"]["job_id"])
    assert stored["metadata"]["budget"]["max_wire_calls"] == 2
    assert stored["metadata"]["budget"]["max_output_tokens"] == 2 * 512
    with pytest.raises(WorkbenchError) as exc:
        _create_visual(wb_subject, mid, base_document, targets=targets, per_call=8193)
    assert exc.value.code == WorkbenchCode.DOC_LIMIT_EXCEEDED
    assert calls == []
    _run_visual(wb_subject, created["job"]["job_id"])
    assert len(calls) == 2

def test_visual_text_is_not_published_before_explicit_adoption(
    wb_client, wb_subject, no_worker, monkeypatch, visual_catalog
):
    _text_only_settings()
    mid = _upload_one(
        wb_client, wb_subject, name="adopt.pdf", body=_pdf_pages(5), mime="application/pdf"
    )
    base_document, _ = _base_candidate(wb_subject, mid, monkeypatch, pages=5)
    _fake_vision(monkeypatch, {5: r"u_t + u u_x - \alpha u_{xx} = 0"})
    job = _run_visual(
        wb_subject,
        _create_visual(
            wb_subject,
            mid,
            base_document,
            targets=[{"page": 5, "asset_id": None, "bbox": None}],
        )["job"]["job_id"],
    )
    assert job["status"] == "completed"
    document, _ = _visual_candidate(wb_subject, job)
    preview = material_text.resolve_material_text(
        wb_subject.subject_id, mid, record=_material_record(wb_subject, mid)
    )
    assert "VISUAL" not in "\n".join(row["text"] for row in preview["blocks"])
    assert document["parse_revision"] != base_document["parse_revision"]
    result = _adopt(
        wb_subject,
        mid,
        document["parse_revision"],
        review_ack={
            "artifact_sha256": document["artifact_sha256"],
            "accepted_issue_codes": document_recognition._review_required(document),
        },
    )
    assert result["adopted"] is True
    current = document_state.read_state(wb_subject.subject_id)
    assert current["materials"][mid]["parse_revision"] == document["parse_revision"]


def test_visual_rejects_unsafe_targets_before_any_wire(
    wb_client, wb_subject, no_worker, monkeypatch, visual_catalog
):
    _text_only_settings()
    mid = _upload_one(
        wb_client, wb_subject, name="invalid.pdf", body=_pdf_pages(3), mime="application/pdf"
    )
    base_document, _ = _base_candidate(wb_subject, mid, monkeypatch, pages=3)
    calls = _fake_vision(monkeypatch, {1: "SHOULD NOT RUN"})
    cases = [
        ([{"page": 1, "asset_id": None, "bbox": [0.5, 0.0, 0.5, 1.0]}], WorkbenchCode.INVALID_INPUT),
        ([{"page": 1, "asset_id": None, "bbox": [-0.1, 0.0, 0.5, 1.0]}], WorkbenchCode.INVALID_INPUT),
        ([{"page": 9, "asset_id": None, "bbox": None}], WorkbenchCode.DOC_LIMIT_EXCEEDED),
        ([{"page": 1, "asset_id": "asset_" + "0" * 16, "bbox": None}], WorkbenchCode.DOC_ARTIFACT_INVALID),
        ([{"page": 1, "asset_id": None, "bbox": None}, {"page": 1, "asset_id": None, "bbox": None}], WorkbenchCode.INVALID_INPUT),
    ]
    for targets, code in cases:
        with pytest.raises(WorkbenchError) as exc:
            _create_visual(wb_subject, mid, base_document, targets=targets)
        assert exc.value.code == code, (targets, exc.value.code)
    assert calls == []


def test_visual_source_change_and_model_change_stop_before_wire(
    wb_client, wb_subject, no_worker, monkeypatch, visual_catalog
):
    _text_only_settings()
    mid = _upload_one(
        wb_client, wb_subject, name="freeze.pdf", body=_pdf_pages(3), mime="application/pdf"
    )
    base_document, _ = _base_candidate(wb_subject, mid, monkeypatch, pages=3)
    calls = _fake_vision(monkeypatch, {1: "SHOULD NOT RUN"})
    created = _create_visual(
        wb_subject,
        mid,
        base_document,
        targets=[{"page": 1, "asset_id": None, "bbox": None}],
    )
    record = _material_record(wb_subject, mid)
    source = material_reader.resolve_material_file(wb_subject.subject_id, record)
    original = source.read_bytes()
    source.write_bytes(b"%PDF-1.4 changed")
    try:
        job = _run_visual(wb_subject, created["job"]["job_id"])
    finally:
        source.write_bytes(original)
    assert job["status"] == "failed"
    assert job["error"]["code"] == "workbench_doc_source_changed"
    assert calls == []
    assert job["metadata"]["candidate_parse_revision"] is None

    created = _create_visual(
        wb_subject,
        mid,
        base_document,
        targets=[{"page": 1, "asset_id": None, "bbox": None}],
    )
    visual_catalog["services"]["vision"]["profiles"][0]["models"][0]["model"] = "changed-model"
    job = _run_visual(wb_subject, created["job"]["job_id"])
    assert job["status"] == "failed"
    assert job["error"]["code"] == "workbench_doc_revision_conflict"
    assert calls == []
    assert job["metadata"]["candidate_parse_revision"] is None


def test_visual_usage_unknown_and_truncated_are_never_reported_as_complete(
    wb_client, wb_subject, no_worker, monkeypatch, visual_catalog
):
    _text_only_settings()
    mid = _upload_one(
        wb_client, wb_subject, name="usage.pdf", body=_pdf_pages(2), mime="application/pdf"
    )
    base_document, _ = _base_candidate(wb_subject, mid, monkeypatch, pages=2)
    _fake_vision(
        monkeypatch,
        {1: "UNKNOWN USAGE TEXT"},
        usage={"input": None, "output": None, "complete": False},
    )
    job = _run_visual(
        wb_subject,
        _create_visual(
            wb_subject,
            mid,
            base_document,
            targets=[{"page": 1, "asset_id": None, "bbox": None}],
        )["job"]["job_id"],
    )
    assert job["status"] == "completed"
    usage = job["metadata"]["usage"]
    assert usage["actual_total_tokens"] is None
    assert usage["actual_input_tokens"] is None
    assert usage["actual_output_tokens"] is None
    assert usage["missing_usage_calls"] == 1
    assert usage["usage_complete"] is False
    _document, provenance = _visual_candidate(wb_subject, job)
    assert provenance["usage"]["actual_total_tokens"] is None

    _fake_vision(
        monkeypatch,
        {2: "PARTIAL VISUAL TEXT"},
        usage={"input": 50, "output": 10, "complete": True},
        finish="length",
    )
    job = _run_visual(
        wb_subject,
        _create_visual(
            wb_subject,
            mid,
            base_document,
            targets=[{"page": 2, "asset_id": None, "bbox": None}],
        )["job"]["job_id"],
    )
    assert job["status"] == "completed"
    assert job["phase"] == "completed_partial"
    document, provenance = _visual_candidate(wb_subject, job)
    assert provenance["visual_partial"] is True
    assert provenance["targets"][0]["status"] == "partial"
    assert any(row["code"] == "unprocessed_visual" for row in document["issues"])
    assert job["metadata"]["usage"]["actual_total_tokens"] == 60


def test_visual_partial_and_cached_usage_keep_known_components(
    wb_client, wb_subject, no_worker, monkeypatch, visual_catalog
):
    _text_only_settings()
    mid = _upload_one(
        wb_client, wb_subject, name="partial-usage.pdf", body=_pdf_pages(2), mime="application/pdf"
    )
    base_document, _ = _base_candidate(wb_subject, mid, monkeypatch, pages=2)

    async def partial(**kwargs):
        return {
            "text": "PARTIAL USAGE TEXT",
            "finish_reason": "stop",
            "truncated": False,
            "actual_input_tokens": 50,
            "actual_output_tokens": None,
            "actual_reasoning_tokens": None,
            "actual_cached_input_tokens": 40,
            "usage_complete": False,
            "cache_hit": True,
        }

    monkeypatch.setattr(document_visual, "_call_vision", partial)
    job = _run_visual(
        wb_subject,
        _create_visual(
            wb_subject,
            mid,
            base_document,
            targets=[{"page": 1, "asset_id": None, "bbox": None}],
        )["job"]["job_id"],
    )
    usage = job["metadata"]["usage"]
    assert job["status"] == "completed"
    assert usage["actual_total_tokens"] is None
    assert usage["actual_input_tokens"] == 50
    assert usage["actual_output_tokens"] is None
    assert usage["actual_cached_input_tokens"] == 40
    assert usage["cache_hits"] == 1
    assert usage["missing_usage_calls"] == 1


def test_visual_shutdown_marks_interrupted_without_candidate(
    wb_client, wb_subject, no_worker, monkeypatch, visual_catalog
):
    _text_only_settings()
    mid = _upload_one(
        wb_client, wb_subject, name="shutdown.pdf", body=_pdf_pages(2), mime="application/pdf"
    )
    base_document, _ = _base_candidate(wb_subject, mid, monkeypatch, pages=2)
    started = threading.Event()
    release = threading.Event()

    async def blocking(**kwargs):
        started.set()
        while not release.is_set():
            await asyncio.sleep(0.01)
        return {
            "text": "LATE",
            "finish_reason": "stop",
            "truncated": False,
            "actual_input_tokens": None,
            "actual_output_tokens": None,
            "actual_reasoning_tokens": None,
            "actual_cached_input_tokens": None,
            "usage_complete": False,
            "cache_hit": False,
        }

    monkeypatch.setattr(document_visual, "_call_vision", blocking)
    created = _create_visual(
        wb_subject,
        mid,
        base_document,
        targets=[{"page": 1, "asset_id": None, "bbox": None}],
    )

    async def scenario():
        task = asyncio.create_task(
            document_visual.run_document_visual_job(
                wb_subject.subject_id, created["job"]["job_id"]
            )
        )
        assert await asyncio.to_thread(started.wait, 3.0)
        stopped = await document_visual.shutdown_visual_workers()
        release.set()
        with pytest.raises(asyncio.CancelledError):
            await task
        return stopped

    stopped = asyncio.run(scenario())
    assert stopped >= 1
    job = workbench_jobs.read_job(wb_subject.subject_id, created["job"]["job_id"])
    assert job["status"] == "interrupted"
    assert job["metadata"]["candidate_parse_revision"] is None
    assert job["metadata"]["attempts"][0]["request_started"] is True
    assert job["metadata"]["attempts"][0]["actual_input_tokens"] is None


def test_visual_empty_response_fails_with_attempt_ledger(
    wb_client, wb_subject, no_worker, monkeypatch, visual_catalog
):
    _text_only_settings()
    mid = _upload_one(
        wb_client, wb_subject, name="empty.pdf", body=_pdf_pages(2), mime="application/pdf"
    )
    base_document, _ = _base_candidate(wb_subject, mid, monkeypatch, pages=2)
    _fake_vision(monkeypatch, {1: ""})
    job = _run_visual(
        wb_subject,
        _create_visual(
            wb_subject,
            mid,
            base_document,
            targets=[{"page": 1, "asset_id": None, "bbox": None}],
        )["job"]["job_id"],
    )
    assert job["status"] == "failed"
    assert job["metadata"]["candidate_parse_revision"] is None
    attempts = job["metadata"]["attempts"]
    assert len(attempts) == 1
    assert attempts[0]["error_code"] == "empty_response"
    assert attempts[0]["request_started"] is True
    assert attempts[0]["target_status"] == "failed"


def test_visual_explicit_retry_creates_a_new_attempt_and_candidate(
    wb_client, wb_subject, no_worker, monkeypatch, visual_catalog
):
    _text_only_settings()
    mid = _upload_one(
        wb_client, wb_subject, name="retry-visual.pdf", body=_pdf_pages(2), mime="application/pdf"
    )
    base_document, _ = _base_candidate(wb_subject, mid, monkeypatch, pages=2)
    _fake_vision(monkeypatch, {1: ""})
    failed = _run_visual(
        wb_subject,
        _create_visual(
            wb_subject,
            mid,
            base_document,
            targets=[{"page": 1, "asset_id": None, "bbox": None}],
        )["job"]["job_id"],
    )
    assert failed["status"] == "failed"
    _fake_vision(monkeypatch, {1: "RETRY VISUAL TEXT"})
    retried = document_recognition.retry_parse_job(
        wb_subject.subject_id,
        failed["job_id"],
        request_id=str(uuid.uuid4()),
        expected_revision=failed["revision"],
        background_tasks=None,
    )
    assert retried["job"]["job_id"] != failed["job_id"]
    job = _run_visual(wb_subject, retried["job"]["job_id"])
    assert job["status"] == "completed", job
    assert job["attempt"] == 2
    assert job["retry_of"] == failed["job_id"]
    _document, provenance = _visual_candidate(wb_subject, job)
    assert provenance["targets"][0]["status"] == "success"


def test_visual_cancel_waits_and_never_publishes(
    wb_client, wb_subject, no_worker, monkeypatch, visual_catalog
):
    _text_only_settings()
    mid = _upload_one(
        wb_client, wb_subject, name="cancel.pdf", body=_pdf_pages(2), mime="application/pdf"
    )
    base_document, _ = _base_candidate(wb_subject, mid, monkeypatch, pages=2)
    started = threading.Event()
    release = threading.Event()

    async def fake(**kwargs):
        started.set()
        while not release.is_set():
            await asyncio.sleep(0.01)
        return {
            "text": "LATE TEXT",
            "finish_reason": "stop",
            "truncated": False,
            "actual_input_tokens": 1,
            "actual_output_tokens": 1,
            "actual_reasoning_tokens": None,
            "actual_cached_input_tokens": None,
            "usage_complete": True,
            "cache_hit": False,
        }

    monkeypatch.setattr(document_visual, "_call_vision", fake)
    created = _create_visual(
        wb_subject,
        mid,
        base_document,
        targets=[{"page": 1, "asset_id": None, "bbox": None}],
    )
    before = material_text.resolve_material_text(
        wb_subject.subject_id, mid, record=_material_record(wb_subject, mid)
    )

    async def scenario():
        task = asyncio.create_task(
            document_visual.run_document_visual_job(
                wb_subject.subject_id, created["job"]["job_id"]
            )
        )
        assert await asyncio.to_thread(started.wait, 3.0)
        document_visual.cancel_event_for_tests(
            wb_subject.subject_id, created["job"]["job_id"]
        ).set()
        release.set()
        await task

    asyncio.run(scenario())
    job = workbench_jobs.read_job(wb_subject.subject_id, created["job"]["job_id"])
    assert job["status"] == "cancelled"
    assert job["metadata"]["candidate_parse_revision"] is None
    after = material_text.resolve_material_text(
        wb_subject.subject_id, mid, record=_material_record(wb_subject, mid)
    )
    assert after["effective_text_signature"] == before["effective_text_signature"]


def test_visual_timeout_is_recorded_unknown(
    wb_client, wb_subject, no_worker, monkeypatch, visual_catalog
):
    _text_only_settings()
    mid = _upload_one(
        wb_client, wb_subject, name="timeout.pdf", body=_pdf_pages(2), mime="application/pdf"
    )
    base_document, _ = _base_candidate(wb_subject, mid, monkeypatch, pages=2)

    async def slow(**kwargs):
        await asyncio.sleep(0.2)
        return TutorResponse(content="LATE")

    monkeypatch.setattr(document_visual.factory, "complete_response", slow)
    monkeypatch.setattr(document_visual, "VISUAL_TIMEOUT_SECONDS", 0.02)
    job = _run_visual(
        wb_subject,
        _create_visual(
            wb_subject,
            mid,
            base_document,
            targets=[{"page": 1, "asset_id": None, "bbox": None}],
        )["job"]["job_id"],
    )
    assert job["status"] == "failed"
    attempt = job["metadata"]["attempts"][0]
    assert attempt["error_code"] == "timeout"
    assert attempt["actual_input_tokens"] is None
    assert attempt["actual_output_tokens"] is None
    assert job["metadata"]["usage"]["missing_usage_calls"] == 1
    assert job["metadata"]["candidate_parse_revision"] is None


def test_visual_region_preserves_outside_blocks(
    wb_client, wb_subject, no_worker, monkeypatch, visual_catalog
):
    _text_only_settings()
    mid = _upload_one(
        wb_client, wb_subject, name="region.pdf", body=_pdf_pages(2), mime="application/pdf"
    )
    blocks = [
        {"type": "text", "text": "TOP OUTSIDE", "page_idx": 0, "bbox": [0.0, 0.0, 1.0, 0.4]},
        {"type": "text", "text": r"REGION \alpha", "page_idx": 0, "bbox": [0.0, 0.4, 1.0, 0.7]},
        {"type": "text", "text": "BOTTOM OUTSIDE", "page_idx": 0, "bbox": [0.0, 0.7, 1.0, 1.0]},
        {"type": "text", "text": "PAGE 2", "page_idx": 1},
    ]
    _fake_parse(monkeypatch, blocks)
    base_document = _candidate(wb_subject, _run(wb_subject, _create(wb_subject, mid)["job"]["job_id"]))
    calls = _fake_vision(monkeypatch, {1: r"REGION a"})
    created = _create_visual(
        wb_subject,
        mid,
        base_document,
        targets=[{"page": 1, "asset_id": None, "bbox": [0.0, 0.4, 1.0, 0.7]}],
    )
    job = _run_visual(wb_subject, created["job"]["job_id"])
    assert job["status"] == "completed", job
    assert calls[0]["bbox"] == [0.0, 0.4, 1.0, 0.7]
    document, provenance = _visual_candidate(wb_subject, job)
    texts = [row["text"] for row in document["blocks"] if row.get("page") == 1]
    assert "TOP OUTSIDE" in texts
    assert "BOTTOM OUTSIDE" in texts
    assert "REGION a" in texts
    assert not any("REGION \\alpha" in text for text in texts)
    assert provenance["targets"][0]["mode"] == "region"


def test_visual_region_without_locatable_base_is_rejected_before_wire(
    wb_client, wb_subject, no_worker, monkeypatch, visual_catalog
):
    _text_only_settings()
    mid = _upload_one(
        wb_client, wb_subject, name="region-invalid.pdf", body=_pdf_pages(2), mime="application/pdf"
    )
    base_document, _ = _base_candidate(wb_subject, mid, monkeypatch, pages=2)
    calls = _fake_vision(monkeypatch, {1: "SHOULD NOT RUN"})
    with pytest.raises(WorkbenchError) as exc:
        _create_visual(
            wb_subject,
            mid,
            base_document,
            targets=[{"page": 1, "asset_id": None, "bbox": [0.0, 0.0, 0.5, 1.0]}],
        )
    assert exc.value.code == WorkbenchCode.DOC_UNSUPPORTED
    assert calls == []


def test_visual_edit_keeps_machine_draft_and_creates_new_candidate(
    wb_client, wb_subject, no_worker, monkeypatch, visual_catalog
):
    _text_only_settings()
    mid = _upload_one(
        wb_client, wb_subject, name="edit.pdf", body=_pdf_pages(5), mime="application/pdf"
    )
    base_document, _ = _base_candidate(wb_subject, mid, monkeypatch, pages=5)
    _fake_vision(monkeypatch, {5: r"u_t + u u_x - a u_{xx} = 0"})
    job = _run_visual(
        wb_subject,
        _create_visual(
            wb_subject,
            mid,
            base_document,
            targets=[{"page": 5, "asset_id": None, "bbox": None}],
        )["job"]["job_id"],
    )
    machine, machine_prov = _visual_candidate(wb_subject, job)
    assert any(row["code"] == "formula_symbol_conflict" for row in machine["issues"])
    identity, record = _identity(wb_subject, mid)
    edited = document_visual.create_visual_edit(
        wb_subject.subject_id,
        mid,
        machine["parse_revision"],
        request_id=str(uuid.uuid4()),
        expected_material_revision=record["revision"],
        expected_effective_text_signature=identity["effective_text_signature"],
        edits=[{"page": 5, "text": r"u_t + u u_x - \alpha u_{xx} = 0"}],
    )
    assert edited["job"]["status"] == "completed"
    edited_record = workbench_jobs.read_job(
        wb_subject.subject_id, edited["job"]["job_id"]
    )
    new_revision = edited_record["metadata"]["candidate_parse_revision"]
    assert new_revision != machine["parse_revision"]
    edited_doc = document_state.read_parse_revision(
        wb_subject.subject_id, mid, new_revision
    )
    edited_prov = document_state.read_visual_provenance(
        wb_subject.subject_id, mid, new_revision, edited_doc
    )
    assert edited_prov["parent_parse_revision"] == machine["parse_revision"]
    assert edited_prov["parent_visual_artifact_sha256"] == machine_prov["visual_artifact_sha256"]
    assert edited_prov["edited_pages"] == [5]
    assert not any(row["code"] == "formula_symbol_conflict" for row in edited_doc["issues"])
    assert any(row["code"] == "formula_symbol_conflict" for row in machine["issues"])
    with pytest.raises(WorkbenchError) as exc:
        _adopt(
            wb_subject,
            mid,
            new_revision,
            review_ack={
                "artifact_sha256": machine["artifact_sha256"],
                "visual_artifact_sha256": machine_prov["visual_artifact_sha256"],
                "accepted_issue_codes": ["formula_symbol_conflict"],
            },
        )
    assert exc.value.code == WorkbenchCode.DOC_REVIEW_REQUIRED
    result = _adopt(wb_subject, mid, new_revision)
    assert result["adopted"] is True
    assert result["visual_artifact_sha256"] == edited_prov["visual_artifact_sha256"]
    current = material_state_text(wb_subject, mid)
    assert r"\alpha" in current
    assert document_state.read_parse_revision(
        wb_subject.subject_id, mid, machine["parse_revision"]
    )["artifact_sha256"] == machine["artifact_sha256"]


def material_state_text(subject, mid):
    record = _material_record(subject, mid)
    preview = material_text.resolve_material_text(subject.subject_id, mid, record=record)
    return "\n".join(row["text"] for row in preview["blocks"])


def test_visual_edit_is_bound_to_the_target_pages(
    wb_client, wb_subject, no_worker, monkeypatch, visual_catalog
):
    _text_only_settings()
    mid = _upload_one(
        wb_client, wb_subject, name="edit-bounds.pdf", body=_pdf_pages(4), mime="application/pdf"
    )
    base_document, _ = _base_candidate(wb_subject, mid, monkeypatch, pages=4)
    identity, record = _identity(wb_subject, mid)
    with pytest.raises(WorkbenchError) as exc:
        document_visual.create_visual_edit(
            wb_subject.subject_id,
            mid,
            base_document["parse_revision"],
            request_id=str(uuid.uuid4()),
            expected_material_revision=record["revision"],
            expected_effective_text_signature=identity["effective_text_signature"],
            edits=[{"page": 1, "text": "not a visual candidate"}],
        )
    assert exc.value.code == WorkbenchCode.DOC_UNSUPPORTED
    _fake_vision(monkeypatch, {3: "MACHINE THREE"})
    job = _run_visual(
        wb_subject,
        _create_visual(
            wb_subject,
            mid,
            base_document,
            targets=[{"page": 3, "asset_id": None, "bbox": None}],
        )["job"]["job_id"],
    )
    machine, _ = _visual_candidate(wb_subject, job)
    identity, record = _identity(wb_subject, mid)
    for edits in (
        [{"page": 1, "text": "outside"}],
        [{"page": 3, "text": "ok"}, {"page": 3, "text": "duplicate"}],
    ):
        with pytest.raises(WorkbenchError) as exc:
            document_visual.create_visual_edit(
                wb_subject.subject_id,
                mid,
                machine["parse_revision"],
                request_id=str(uuid.uuid4()),
                expected_material_revision=record["revision"],
                expected_effective_text_signature=identity["effective_text_signature"],
                edits=edits,
            )
        assert exc.value.code == WorkbenchCode.INVALID_INPUT


def test_visual_candidate_reuses_manual_preserve_and_replace_semantics(
    wb_client, wb_subject, no_worker, monkeypatch, visual_catalog
):
    _text_only_settings()
    mid = _upload_one(
        wb_client, wb_subject, name="manual-visual.pdf", body=_pdf_pages(3), mime="application/pdf"
    )
    base_document, _ = _base_candidate(wb_subject, mid, monkeypatch, pages=3)
    _adopt(wb_subject, mid, base_document["parse_revision"])
    manual = _make_manual(wb_client, wb_subject, mid, "KEEP VISUAL MANUAL")
    _fake_vision(monkeypatch, {3: r"u_t + u u_x - \alpha u_{xx} = 0"})
    job = _run_visual(
        wb_subject,
        _create_visual(
            wb_subject,
            mid,
            base_document,
            targets=[{"page": 3, "asset_id": None, "bbox": None}],
        )["job"]["job_id"],
    )
    assert job["status"] == "completed", job
    document, _ = _visual_candidate(wb_subject, job)
    preserved = _adopt(wb_subject, mid, document["parse_revision"], preserve_manual=True)
    assert preserved["adopted"] is False
    assert preserved["reason"] == "manual_preserved"
    assert material_text.resolve_material_text(
        wb_subject.subject_id, mid, record=_material_record(wb_subject, mid)
    )["text_revision"] == manual["text_revision"]
    _document, provenance = _visual_candidate(wb_subject, job)
    required = document_recognition._review_required(document)
    replaced = _adopt(
        wb_subject,
        mid,
        document["parse_revision"],
        replace_manual=True,
        confirm=True,
        review_ack={
            "artifact_sha256": document["artifact_sha256"],
            "visual_artifact_sha256": provenance["visual_artifact_sha256"],
            "accepted_issue_codes": required,
        },
    )
    assert replaced["adopted"] is True
    assert replaced["effective_text_revision"] != manual["text_revision"]
    assert material_text.read_revision(
        wb_subject.subject_id, mid, manual["text_revision"]
    )["origin"] == "user_edit"


def test_visual_73_pages_replace_four_and_keep_other_69(
    wb_client, wb_subject, no_worker, monkeypatch, visual_catalog
):
    _text_only_settings()
    mid = _upload_one(
        wb_client, wb_subject, name="chapter.pdf", body=_pdf_pages(73), mime="application/pdf"
    )
    base_document, _ = _base_candidate(wb_subject, mid, monkeypatch, pages=73)
    targets = [3, 5, 14, 60]
    _fake_vision(monkeypatch, {page: f"VISUAL {page}" for page in targets})
    job = _run_visual(
        wb_subject,
        _create_visual(
            wb_subject,
            mid,
            base_document,
            targets=[{"page": page, "asset_id": None, "bbox": None} for page in targets],
        )["job"]["job_id"],
    )
    assert job["status"] == "completed", job
    document, _ = _visual_candidate(wb_subject, job)
    assert document["coverage"]["total"] == 73
    assert document["original_pages"] == targets
    page_counts: dict[int, int] = {}
    for block in document["blocks"]:
        page_counts[int(block["page"])] = page_counts.get(int(block["page"]), 0) + 1
    assert set(page_counts) == set(range(1, 74))
    assert all(count == 1 for count in page_counts.values())
    base_by_page = {row["page"]: row["text"] for row in base_document["blocks"]}
    for page in range(1, 74):
        text = next(row["text"] for row in document["blocks"] if row["page"] == page)
        if page in targets:
            assert text == f"VISUAL {page}"
        else:
            assert text == base_by_page[page]
    assert len(document["blocks"]) == 73


def test_visual_chain_never_calls_index_runner_or_embedding(
    wb_client, wb_subject, no_worker, monkeypatch, visual_catalog
):
    _text_only_settings()
    mid = _upload_one(
        wb_client, wb_subject, name="no-index.pdf", body=_pdf_pages(3), mime="application/pdf"
    )
    base_document, _ = _base_candidate(wb_subject, mid, monkeypatch, pages=3)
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
    _fake_vision(monkeypatch, {3: "VISUAL NO INDEX"})
    job = _run_visual(
        wb_subject,
        _create_visual(
            wb_subject,
            mid,
            base_document,
            targets=[{"page": 3, "asset_id": None, "bbox": None}],
        )["job"]["job_id"],
    )
    assert job["status"] == "completed"
    assert calls == []


def test_visual_image_and_large_pdf_inputs_stay_bounded(tmp_path):
    image_path = tmp_path / "huge.png"
    Image.new("RGB", (3000, 1200), "white").save(image_path)
    data, width, height = document_visual._image_page_png(image_path, bbox=None)
    assert max(width, height) <= document_visual.MAX_LONG_EDGE
    assert len(data) <= document_visual.MAX_INPUT_BYTES
    assert data.startswith(b"\x89PNG\r\n\x1a\n")
    crop, crop_width, crop_height = document_visual._image_page_png(
        image_path, bbox=[0.0, 0.0, 0.5, 1.0]
    )
    assert crop_width < width
    assert crop.startswith(b"\x89PNG\r\n\x1a\n")
    targets = document_visual._targets(
        [{"page": None, "asset_id": None, "bbox": None}], source_suffix=".png"
    )
    assert targets[0]["page"] == 1
    with pytest.raises(WorkbenchError) as exc:
        document_visual._targets(
            [
                {"page": 1, "asset_id": None, "bbox": None},
                {"page": 1, "asset_id": None, "bbox": None},
            ],
            source_suffix=".png",
        )
    assert exc.value.code == WorkbenchCode.DOC_LIMIT_EXCEEDED

    huge = tmp_path / "huge.pdf"
    document = pymupdf.open()
    page = document.new_page(width=1800, height=2600)
    page.insert_text((72, 72), "HUGE PAGE")
    document.save(huge)
    document.close()
    rendered, page_width, page_height = document_visual._pdf_page_png(
        huge, page=1, bbox=None
    )
    assert max(page_width, page_height) <= document_visual.MAX_LONG_EDGE
    assert len(rendered) <= document_visual.MAX_INPUT_BYTES
    assert rendered.startswith(b"\x89PNG\r\n\x1a\n")


def test_visual_pptx_is_rejected_without_installing_or_substituting_a_renderer(
    wb_client, wb_subject, no_worker, monkeypatch, visual_catalog
):
    from pptx import Presentation
    from pptx.util import Inches

    _text_only_settings()
    presentation = Presentation()
    slide = presentation.slides.add_slide(presentation.slide_layouts[6])
    slide.shapes.add_textbox(Inches(1), Inches(1), Inches(4), Inches(1)).text_frame.text = "SLIDE"
    import io

    buffer = io.BytesIO()
    presentation.save(buffer)
    mid = _upload_one(
        wb_client,
        wb_subject,
        name="visual.pptx",
        body=buffer.getvalue(),
        mime="application/vnd.openxmlformats-officedocument.presentationml.presentation",
    )
    calls = _fake_vision(monkeypatch, {1: "SHOULD NOT RUN"})
    with pytest.raises(WorkbenchError) as exc:
        _create_visual(
            wb_subject,
            mid,
            {"parse_revision": "dprev_" + "0" * 32},
            targets=[{"page": 1, "asset_id": None, "bbox": None}],
        )
    assert exc.value.code == WorkbenchCode.DOC_UNSUPPORTED
    assert calls == []


def test_visual_wire_has_real_image_and_no_retry_or_thinking(wb_subject, monkeypatch, visual_catalog):
    captured: dict = {}

    class FakeProvider:
        async def chat_with_retry(self, **kwargs):
            captured.update(kwargs)
            return TutorResponse(
                content="WIRE TEXT",
                raw_response={
                    "usage": {
                        "prompt_tokens": 11,
                        "completion_tokens": 7,
                        "prompt_tokens_details": {"cached_tokens": 0},
                    }
                },
                usage={"prompt_tokens": 11, "completion_tokens": 7, "total_tokens": 18},
                provider="openai",
                model="gpt-4o",
                finish_reason="stop",
            )

    monkeypatch.setattr(
        "deeptutor.services.llm.factory.get_runtime_provider", lambda _config: FakeProvider()
    )
    image = Image.new("RGB", (32, 24), "white")
    output = Path("/tmp/doc-r3-wire.png")
    image.save(output)
    data = output.read_bytes()
    result = asyncio.run(
        document_visual._call_vision(
            runtime={
                "model": "gpt-4o",
                "api_key": "sk-fictitious",
                "base_url": "https://vision.invalid/v1",
                "api_version": None,
                "binding": "openai",
                "extra_headers": {},
            },
            image_bytes=data,
            page=5,
            bbox=None,
            max_tokens=512,
        )
    )
    assert result["text"] == "WIRE TEXT"
    assert result["actual_input_tokens"] == 11
    assert result["actual_output_tokens"] == 7
    assert captured["retry_delays"] == ()
    assert captured["allow_image_fallback"] is False
    assert captured["reasoning_effort"] == "none"
    assert captured["max_tokens"] == 512
    assert len(captured["messages"]) == 2
    content = captured["messages"][1]["content"]
    assert isinstance(content, list)
    image_parts = [
        part for part in content
        if isinstance(part, dict) and part.get("type") in {"image_url", "input_image", "image"}
    ]
    assert len(image_parts) == 1
    uri = image_parts[0]["image_url"]["url"]
    assert uri.startswith("data:image/png;base64,")
    assert base64.b64decode(uri.split(",", 1)[1]) == data
    assert captured["model"] == "gpt-4o"
    assert result["usage_complete"] is True


def test_visual_deepseek_wire_disables_thinking_and_keeps_image(wb_subject):
    import time

    captured: list[dict] = []

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            length = int(self.headers.get("Content-Length") or 0)
            body = json.loads(self.rfile.read(length).decode("utf-8"))
            captured.append({"path": self.path, "body": body})
            response = {
                "id": "chatcmpl-wire",
                "object": "chat.completion",
                "created": int(time.time()),
                "model": body.get("model") or "deepseek-vl",
                "choices": [
                    {
                        "index": 0,
                        "message": {"role": "assistant", "content": "WIRE ALPHA"},
                        "finish_reason": "stop",
                    }
                ],
                "usage": {
                    "prompt_tokens": 13,
                    "completion_tokens": 5,
                    "total_tokens": 18,
                },
            }
            encoded = json.dumps(response).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(encoded)))
            self.end_headers()
            self.wfile.write(encoded)

        def log_message(self, *_args):
            return

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        port = server.server_address[1]
        assert thread.is_alive()
        from tests.phase1.helpers import block_external_network

        image = Image.new("RGB", (40, 30), "white")
        output = Path("/tmp/doc-r3-deepseek-wire.png")
        image.save(output)
        data = output.read_bytes()
        with block_external_network(allow_endpoints=[("127.0.0.1", port)]):
            result = asyncio.run(
                document_visual._call_vision(
                    runtime={
                        "model": "deepseek-flash",
                        "api_key": "sk-fictitious",
                        "base_url": f"http://127.0.0.1:{port}/v1",
                        "api_version": None,
                        "binding": "deepseek",
                        "extra_headers": {},
                    },
                    image_bytes=data,
                    page=5,
                    bbox=None,
                    max_tokens=512,
                )
            )
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=3)
    assert len(captured) == 1
    body = captured[0]["body"]
    assert body["model"] == "deepseek-flash"
    assert body["max_tokens"] == 512
    assert body["thinking"] == {"type": "disabled"}
    assert "reasoning_effort" not in body
    messages = body["messages"]
    image_parts = [
        part
        for message in messages
        if isinstance(message.get("content"), list)
        for part in message["content"]
        if isinstance(part, dict) and part.get("type") in {"image_url", "input_image", "image"}
    ]
    assert len(image_parts) == 1
    uri = image_parts[0]["image_url"]["url"]
    assert uri.startswith("data:image/png;base64,")
    assert base64.b64decode(uri.split(",", 1)[1]) == data
    assert result["text"] == "WIRE ALPHA"
    assert result["actual_input_tokens"] == 13
    assert result["actual_output_tokens"] == 5
    assert result["usage_complete"] is True


def test_legacy_page_reprocess_on_pinned_material_returns_migration_guidance(
    wb_client, wb_subject, no_worker, monkeypatch
):
    _text_only_settings()
    mid = _upload_one(
        wb_client, wb_subject, name="legacy.pdf", body=_pdf_pages(3), mime="application/pdf"
    )
    base_document, _ = _base_candidate(wb_subject, mid, monkeypatch, pages=3)
    _adopt(wb_subject, mid, base_document["parse_revision"])
    with pytest.raises(WorkbenchError) as exc:
        source_preparation.create_page_reprocess_job(
            wb_subject.subject_id,
            material_id=mid,
            pages=[1],
            expected_material_revision=_material_record(wb_subject, mid)["revision"],
            request_id=str(uuid.uuid4()),
            background_tasks=None,
        )
    assert exc.value.code == WorkbenchCode.DOC_MIGRATION_REQUIRED
    assert "视觉候选" in exc.value.spec.message


def test_visual_asset_target_must_map_to_same_page(
    wb_client, wb_subject, no_worker, monkeypatch, visual_catalog
):
    _text_only_settings()
    mid = _upload_one(
        wb_client, wb_subject, name="asset.pdf", body=_pdf_pages(4), mime="application/pdf"
    )
    base_document, _ = _base_candidate(wb_subject, mid, monkeypatch, pages=4)
    _renderer, page_map = document_recognition._read_page_map(
        wb_subject.subject_id, mid, base_document["parse_revision"], base_document, unit="page"
    )
    assert page_map.get(1)
    with pytest.raises(WorkbenchError) as exc:
        _create_visual(
            wb_subject,
            mid,
            base_document,
            targets=[{"page": 2, "asset_id": page_map[1], "bbox": None}],
        )
    assert exc.value.code == WorkbenchCode.DOC_ARTIFACT_INVALID
    created = _create_visual(
        wb_subject,
        mid,
        base_document,
        targets=[{"page": 1, "asset_id": page_map[1], "bbox": None}],
    )
    assert created["job"]["document"]["targets"][0]["asset_id"] == page_map[1]
