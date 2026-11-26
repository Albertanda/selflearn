"""SL-03-03: atomic reservations, usage truth and unknown-after-send."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import threading

import pytest

from deeptutor.subjects.learning import budget_ledger
from deeptutor.subjects.learning.budget_ledger import BudgetError, BudgetLedger


@pytest.fixture
def subject(runtime: Path):
    from tests.phase1 import helpers

    return helpers.make_subject(runtime, "SL03预算科目")


@pytest.fixture
def runtime(tmp_path: Path):
    from tests.phase1 import helpers

    with helpers.isolated_runtime(tmp_path) as root:
        yield root


def _budget(**overrides):
    now = datetime.now(timezone.utc)
    value = {
        "max_wire_calls": 5,
        "max_input_tokens": 10_000,
        "max_output_tokens": 4096,
        "max_single_output": 1024,
        "max_concurrency": 2,
        "deadline_at": (now + timedelta(hours=1)).isoformat().replace("+00:00", "Z"),
    }
    value.update(overrides)
    return value


def _ledger(subject, name: str = "job-a", **overrides) -> BudgetLedger:
    return BudgetLedger.open(subject.subject_id, name, budget=_budget(**overrides))


def _usage(*, input_tokens=None, output_tokens=None, reasoning=None, source="provider_reported"):
    return {
        "actual_input_tokens": input_tokens,
        "actual_output_tokens": output_tokens,
        "actual_reasoning_tokens": reasoning,
        "usage_source": source,
    }


def test_concurrent_reservations_never_exceed_wire_call_or_concurrency_caps(subject):
    calls = _ledger(subject, "calls", max_wire_calls=3, max_concurrency=3, max_input_tokens=100_000)
    errors: list[str] = []
    lock = threading.Lock()

    def reserve(index: int) -> None:
        try:
            calls.reserve(
                input_tokens=1,
                output_tokens=1,
                model_id="fixture",
                attempt_id=f"att_{index:016x}",
            )
        except BudgetError as exc:
            with lock:
                errors.append(exc.code)

    with ThreadPoolExecutor(max_workers=8) as pool:
        list(pool.map(reserve, range(12)))
    summary = calls.summary()
    assert summary["attempt_count"] == 3, summary
    assert summary["active_concurrency"] == 3, summary
    assert summary["remaining"]["wire_calls"] == 0, summary
    assert errors and set(errors) <= {"wire_calls_exhausted"}, errors

    concurrency = _ledger(subject, "concurrency", max_wire_calls=5, max_concurrency=2)
    concurrency_errors: list[str] = []
    with ThreadPoolExecutor(max_workers=6) as pool:
        def reserve2(index: int) -> None:
            try:
                concurrency.reserve(
                    input_tokens=1,
                    output_tokens=1,
                    model_id="fixture",
                    attempt_id=f"att_{index + 100:016x}",
                )
            except BudgetError as exc:
                with lock:
                    concurrency_errors.append(exc.code)
        list(pool.map(reserve2, range(6)))
    summary = concurrency.summary()
    assert summary["active_concurrency"] == 2, summary
    assert summary["attempt_count"] == 2, summary
    assert set(concurrency_errors) <= {"concurrency_exhausted"}, concurrency_errors


def test_settlement_keeps_reserved_values_and_does_not_double_add_reasoning(subject):
    ledger = _ledger(subject)
    reserved = ledger.reserve(
        input_tokens=100,
        output_tokens=200,
        model_id="fixture",
        provider_profile_id="local",
        attempt_id="att_0000000000000001",
    )
    assert reserved["status"] == "reserved"
    sent = ledger.mark_sent("att_0000000000000001")
    assert sent["status"] == "sent"
    settled = ledger.settle(
        "att_0000000000000001",
        usage=_usage(input_tokens=80, output_tokens=50, reasoning=30),
        status="succeeded",
        reasoning_included_in_output=True,
    )
    assert settled["actual_input_tokens"] == 80
    assert settled["actual_output_tokens"] == 50
    assert settled["actual_reasoning_tokens"] == 30
    assert settled["reasoning_included_in_output"] is True
    summary = ledger.summary()
    assert summary["reserved_input_tokens"] == 100
    assert summary["reserved_output_tokens"] == 200
    assert summary["actual_input_tokens"] == 80
    assert summary["actual_output_tokens"] == 50
    assert summary["actual_reasoning_tokens"] == 30
    # 50 is provider output; reasoning is disclosed separately and not added.
    assert summary["actual_output_tokens"] != 80


def test_unknown_and_failed_usage_are_null_not_zero_and_sent_crash_is_never_free(subject):
    ledger = _ledger(subject, "unknown")
    ledger.reserve(input_tokens=10, output_tokens=20, model_id="fixture", attempt_id="att_0000000000000002")
    ledger.mark_sent("att_0000000000000002")
    unknown = ledger.settle("att_0000000000000002", usage=None, status="failed")
    assert unknown["status"] == "failed"
    assert unknown["actual_input_tokens"] is None
    assert unknown["actual_output_tokens"] is None
    assert unknown["usage_source"] == "unavailable"
    summary = ledger.summary()
    assert summary["wire_calls"] == 1
    assert summary["actual_input_tokens"] is None  # no known actual is not a zero charge
    assert summary["unknown_usage_attempts"] == 1
    assert summary["actual_usage_complete"] is False

    never_sent = _ledger(subject, "not-sent")
    never_sent.reserve(input_tokens=10, output_tokens=20, model_id="fixture", attempt_id="att_0000000000000003")
    failed = never_sent.fail("att_0000000000000003", diagnostic_code="preflight")
    assert failed["status"] == "cancelled"
    assert never_sent.summary()["wire_calls"] == 0
    assert never_sent.summary()["reserved_output_tokens"] == 0

    crash = _ledger(subject, "crash")
    crash.reserve(input_tokens=10, output_tokens=20, model_id="fixture", attempt_id="att_0000000000000004")
    crash.mark_sent("att_0000000000000004")
    reconciled = BudgetLedger(subject.subject_id, "crash").reconcile()
    assert reconciled["wire_calls"] == 1
    assert reconciled["actual_usage_complete"] is False
    assert reconciled["attempts"][0]["status"] == "unknown"
    assert reconciled["attempts"][0]["actual_output_tokens"] is None
    assert reconciled["attempts"][0]["diagnostic_code"] == "worker_restarted_after_send"


def test_deadline_and_single_output_are_checked_before_send(subject):
    ledger = _ledger(subject, "deadline", max_single_output=64)
    with pytest.raises(BudgetError) as error:
        ledger.reserve(input_tokens=1, output_tokens=65, model_id="fixture", attempt_id="att_0000000000000005")
    assert error.value.code == "single_output_exceeded"
    assert ledger.summary()["attempt_count"] == 0

    deadline = _ledger(subject, "expired")
    path = deadline.path

    def _shrink(payload):
        payload["budget"]["deadline_at"] = (
            datetime.now(timezone.utc) - timedelta(seconds=1)
        ).isoformat().replace("+00:00", "Z")

    deadline._mutate(_shrink)
    with pytest.raises(BudgetError) as error:
        deadline.reserve(input_tokens=1, output_tokens=1, model_id="fixture", attempt_id="att_0000000000000006")
    assert error.value.code == "deadline_exceeded"
    summary = deadline.summary()
    assert summary["status"] == "exhausted"
    assert summary["stop_reason"]["code"] == "deadline_exceeded"
    assert summary["attempt_count"] == 0


def test_budget_rejects_zero_or_unbounded_limits_and_untrusted_ids(subject):
    for bad in (
        {"max_wire_calls": 0},
        {"max_input_tokens": 0},
        {"max_output_tokens": 0},
        {"max_single_output": 0},
        {"max_concurrency": 0},
        {"max_single_output": 5000, "max_output_tokens": 4096},
    ):
        with pytest.raises(BudgetError):
            BudgetLedger.open(subject.subject_id, "bad-0", budget=_budget(**bad))
    with pytest.raises(BudgetError):
        BudgetLedger(subject.subject_id, "../escape")
    with pytest.raises(BudgetError):
        _ledger(subject, "idcheck").reserve(
            input_tokens=1,
            output_tokens=1,
            model_id="fixture",
            attempt_id="../../escape",
        )


def test_usage_extraction_preserves_provider_values_and_unknown(subject):
    class Response:
        usage = {"prompt_tokens": 11, "completion_tokens": 7, "reasoning_tokens": 3}

    parsed = budget_ledger.usage_from_response(Response())
    assert parsed == {
        "actual_input_tokens": 11,
        "actual_output_tokens": 7,
        "actual_reasoning_tokens": 3,
        "actual_cached_input_tokens": None,
        "reasoning_included_in_output": True,
        "usage_source": "provider_reported",
        "usage_complete": True,
    }

    class Empty:
        usage = {}

    missing = budget_ledger.usage_from_response(Empty())
    assert missing["actual_input_tokens"] is None
    assert missing["actual_output_tokens"] is None
    assert missing["usage_source"] == "unavailable"

    class Raw:
        raw_response = {"usage": {"prompt_tokens": 4, "completion_tokens": 0}}

    raw = budget_ledger.usage_from_response(Raw())
    assert raw["actual_input_tokens"] == 4
    assert raw["actual_output_tokens"] == 0
    assert raw["usage_source"] == "provider_reported"


def test_ledger_file_is_strict_and_has_no_secret_fields(subject):
    ledger = _ledger(subject, "file-check")
    ledger.reserve(input_tokens=1, output_tokens=1, model_id="fixture", attempt_id="att_0000000000000007")
    payload = json.loads(ledger.path.read_text(encoding="utf-8"))
    text = json.dumps(payload)
    assert "api_key" not in text.lower()
    assert "authorization" not in text.lower()
    assert payload["attempts"][0]["actual_input_tokens"] is None


def test_each_retry_attempt_is_a_separate_wire_call_and_cancel_marks_unknown(subject):
    ledger = _ledger(subject, "retry", max_wire_calls=3)
    for index, code in enumerate(("provider_rate_limit", "timeout"), 1):
        attempt_id = f"att_retry{index:012d}"
        ledger.reserve(
            input_tokens=10,
            output_tokens=20,
            model_id="fixture",
            attempt_id=attempt_id,
        )
        ledger.mark_sent(attempt_id)
        ledger.fail(attempt_id, diagnostic_code=code)
    summary = ledger.summary()
    assert summary["wire_calls"] == 2
    assert summary["reserved_input_tokens"] == 20
    assert summary["reserved_output_tokens"] == 40
    assert summary["actual_input_tokens"] is None
    assert summary["actual_output_tokens"] is None
    assert [row["diagnostic_code"] for row in summary["attempts"]] == ["provider_rate_limit", "timeout"]

    cancel = _ledger(subject, "cancel")
    cancel.reserve(input_tokens=5, output_tokens=5, model_id="fixture", attempt_id="att_cancel00000001")
    cancel.mark_sent("att_cancel00000001")
    closed = cancel.cancel_active(reason="cancelled")
    assert closed["status"] == "closed"
    assert closed["wire_calls"] == 1
    assert closed["attempts"][0]["status"] == "unknown"
    assert closed["attempts"][0]["actual_input_tokens"] is None


def test_startup_reconcile_all_marks_sent_unknown(subject):
    ledger = _ledger(subject, "startup")
    ledger.reserve(input_tokens=1, output_tokens=1, model_id="fixture", attempt_id="att_startup000001")
    ledger.mark_sent("att_startup000001")
    count = budget_ledger.reconcile_all()
    assert count >= 1
    summary = ledger.summary()
    assert summary["wire_calls"] == 1
    assert summary["unknown_usage_attempts"] == 1
    assert summary["attempts"][0]["status"] == "unknown"


def test_sent_attempt_counts_once_against_authorized_calls(subject):
    ledger = _ledger(subject, "sent-cap", max_wire_calls=2)
    first = ledger.reserve(input_tokens=1, output_tokens=1, model_id="fixture")
    ledger.mark_sent(first["attempt_id"])
    assert ledger.summary()["remaining"]["wire_calls"] == 1
    ledger.reserve(input_tokens=1, output_tokens=1, model_id="fixture")
    assert ledger.summary()["remaining"]["wire_calls"] == 0


def test_attempt_history_is_segmented_without_a_512_cap(subject):
    ledger = _ledger(subject, "history", max_wire_calls=2)
    first = ledger.reserve(input_tokens=1, output_tokens=1, model_id="fixture")
    ledger.mark_sent(first["attempt_id"])
    ledger.settle(first["attempt_id"], usage=None)
    for _ in range(600):
        row = ledger.reserve(input_tokens=1, output_tokens=1, model_id="fixture")
        ledger.release(row["attempt_id"])
    summary = ledger.summary()
    assert summary["wire_calls"] == 1
    assert summary["attempt_count"] == 601
    head = json.loads(ledger.path.read_text(encoding="utf-8"))
    assert len(head["attempts"]) <= 128
    assert ledger.summary()["attempt_count"] == 601
    segments = sorted(ledger.path.parent.joinpath(ledger.ledger_id, "segments").glob("seg-*.json"))
    assert len(segments) >= 5
    assert sum(len(json.loads(path.read_text(encoding="utf-8"))["attempts"]) for path in segments) == 601


def test_partial_provider_usage_is_never_reported_complete(subject):
    ledger = _ledger(subject, "partial")
    row = ledger.reserve(input_tokens=1, output_tokens=1, model_id="fixture")
    ledger.mark_sent(row["attempt_id"])
    ledger.settle(row["attempt_id"], usage=_usage(input_tokens=1))
    summary = ledger.summary()
    assert summary["actual_input_tokens"] == 1
    assert summary["actual_output_tokens"] is None
    assert summary["actual_usage_complete"] is False
    assert summary["unknown_usage_attempts"] == 1


def test_retry_reserves_actual_feedback_prompt(monkeypatch):
    import asyncio

    from deeptutor.subjects import study_extract

    reserved = []
    requested = []

    def reserve(tokens, *, window):
        reserved.append(study_extract._prompt_token_bound(window))

    async def request(window, *, max_tokens, subject_id):
        requested.append(study_extract._prompt_token_bound(window))
        if len(requested) == 1:
            raise study_extract.ExtractionError(rule="json.invalid_json")
        return {"concepts": [], "questions": [], "relations": [], "exam_signals": []}

    monkeypatch.setattr(study_extract, "_request_window", request)
    asyncio.run(study_extract.request_with_retry(
        {"blocks": [{"id": "b1", "text": "Synthetic text"}]},
        max_tokens=32, subject_id="fixture", before_attempt=reserve,
    ))
    assert reserved == requested
    assert len(reserved) == 2
    assert reserved[1] > reserved[0]


def test_zero_usage_is_known_only_when_explicitly_reported(monkeypatch):
    from deeptutor.services.llm.provider_core.base import LLMResponse
    from deeptutor.services.llm.types import TutorResponse

    zeros = {"prompt_tokens": 0, "completion_tokens": 0}
    assert budget_ledger.usage_from_response(TutorResponse(content="x"))["usage_source"] == "unavailable"
    for response in (TutorResponse(content="x", usage=zeros), LLMResponse(content="x", usage=zeros)):
        normalized = budget_ledger.usage_from_response(response)
        assert normalized["actual_input_tokens"] is None
        assert normalized["actual_output_tokens"] is None
        assert normalized["usage_source"] == "unavailable"
        assert normalized["usage_complete"] is False

        # Model the same provider adapter retaining the original wire usage.
        # LLMResponse itself only declares normalized usage.
        monkeypatch.setattr(response, "raw_response", {"usage": zeros}, raising=False)
        reported = budget_ledger.usage_from_response(response)
        assert reported["actual_input_tokens"] == 0
        assert reported["actual_output_tokens"] == 0
        assert reported["usage_source"] == "provider_reported"
        assert reported["usage_complete"] is True


@pytest.mark.parametrize("mode", ["local_failure", "wire_failure", "responses_failure", "success"])
def test_real_factory_sdk_boundary_counts_exactly_once(subject, monkeypatch, mode):
    import asyncio
    from types import SimpleNamespace

    from deeptutor.services.llm import factory
    from deeptutor.services.llm.config import LLMConfig
    from deeptutor.services.llm.provider_core.base import LLMResponse
    from deeptutor.services.llm.provider_core.openai_compat_provider import OpenAICompatProvider

    ledger = _ledger(subject, "dispatch-" + mode)
    row = ledger.reserve(input_tokens=10, output_tokens=20, model_id="fixture")
    calls = []
    provider = OpenAICompatProvider(api_key="synthetic", api_base="https://synthetic.invalid/v1")
    cfg = LLMConfig(model="fixture", api_key="synthetic", base_url="https://synthetic.invalid/v1", binding="openai", provider_name="openai")
    monkeypatch.setattr(factory, "get_llm_config", lambda: cfg)
    monkeypatch.setattr(factory, "get_runtime_provider", lambda _cfg: provider)
    monkeypatch.setattr(provider, "_should_use_responses_api", lambda *_: mode == "responses_failure")
    monkeypatch.setattr(provider, "_should_fallback_from_responses_error", lambda *_: True)
    monkeypatch.setattr(provider, "_is_response_format_error", lambda *_: True)
    monkeypatch.setattr(provider, "_parse", lambda _: LLMResponse(content="ok", usage={"prompt_tokens": 4, "completion_tokens": 1}))

    def build(*args):
        if mode == "local_failure":
            raise ValueError("synthetic local preparation failure")
        return {"model": "fixture", "messages": [], "response_format": {"type": "json_object"}}

    monkeypatch.setattr(provider, "_build_kwargs", build)
    monkeypatch.setattr(provider, "_build_responses_body", build)

    async def create(**kwargs):
        assert "_on_wire_send" not in kwargs
        calls.append(kwargs)
        if mode in {"wire_failure", "responses_failure"}:
            raise ValueError("synthetic protocol failure")
        return object()

    monkeypatch.setattr(provider, "_client", SimpleNamespace(
        chat=SimpleNamespace(completions=SimpleNamespace(create=create)),
        responses=SimpleNamespace(create=create),
    ))
    async def run():
        try:
            response = await factory.complete_response("synthetic", max_tokens=20, max_retries=0,
                on_wire_send=lambda: ledger.mark_sent(row["attempt_id"]))
        except Exception:
            ledger.fail(row["attempt_id"], diagnostic_code="synthetic")
        else:
            ledger.settle(row["attempt_id"], usage=budget_ledger.usage_from_response(response))
    asyncio.run(run())
    summary = ledger.summary()
    assert len(calls) == (0 if mode == "local_failure" else 1)
    assert summary["wire_calls"] == len(calls)
    if mode == "local_failure":
        assert summary["reserved_output_tokens"] == 0
    elif mode != "success":
        assert summary["actual_output_tokens"] is None
        assert summary["unknown_usage_attempts"] == 1
    else:
        assert summary["actual_output_tokens"] == 1


@pytest.mark.parametrize("kind", ["build", "retry"])
def test_request_replay_precedes_deadline_normalization(subject, monkeypatch, kind):
    import uuid

    from deeptutor.subjects import study_index

    captured = []
    prior = {"job_id": "fixture-job"}
    def lookup(subject_id, request_id, digest):
        captured.append(digest)
        return prior
    monkeypatch.setattr(study_index.workbench_jobs, "lookup_result", lookup)
    monkeypatch.setattr(budget_ledger, "normalize_budget", lambda *_a, **_k: pytest.fail("replay must not normalize expired budget"))
    request_id = str(uuid.uuid4())
    budget = _budget(deadline_at="2020-01-01T00:00:00Z")
    if kind == "build":
        result = study_index.create_build_job(subject.subject_id, material_ids=None,
            expected_revision="none", request_id=request_id, background_tasks=None, authorized_budget=budget)
    else:
        result = study_index.retry_build_job(subject.subject_id, "fixture-job",
            expected_revision="none", request_id=request_id, background_tasks=None, authorized_budget=budget)
    assert result["duplicate"] is True
    assert result["job"] == prior
    assert len(captured) == 1


def test_preparation_route_keeps_explicit_budget_and_continue_link(subject, monkeypatch):
    import uuid

    from deeptutor.subjects import lecture_cleaning, study_index

    budget = _budget(max_wire_calls=1)
    captured = {}
    monkeypatch.setattr(study_index.workbench_jobs, "lookup_result", lambda *_: None)
    monkeypatch.setattr(lecture_cleaning, "model_identity", lambda: {"model": "fixture", "fingerprint": "fixture-fp"})
    monkeypatch.setattr(study_index, "get_status", lambda *_: {"revision": "none"})
    monkeypatch.setattr(study_index.study_extract, "material_records", lambda *_: [{"material_id": "fixture"}])
    monkeypatch.setattr(study_index.source_preparation, "needs_preparation", lambda *_: True)
    def prepare(subject_id, **kwargs):
        captured.update(kwargs)
        return {"job": {"job_id": "prepared"}}
    monkeypatch.setattr(study_index, "_create_preparation_job", prepare)
    study_index.create_build_job(subject.subject_id, material_ids=None, expected_revision="none",
        request_id=str(uuid.uuid4()), background_tasks=None, authorized_budget=budget,
        continued_from_run_id="run-fixture")
    assert captured["authorized_budget"]["max_wire_calls"] == 1
    assert captured["continued_from_run_id"] == "run-fixture"
    metadata = study_index._preparation_metadata(requested_material_ids=None, all_materials=True,
        model={"fingerprint": "fixture-fp"}, expected_index_revision="none", dependency_job_id=None,
        dependency_lecture_id=None, dependency_material_id=None, authorized_budget=budget,
        continued_from_run_id="run-fixture")
    assert metadata["authorized_budget"] == budget
    assert metadata["continued_from_run_id"] == "run-fixture"


@pytest.mark.parametrize("adapter", ["anthropic", "azure"])
@pytest.mark.parametrize("local_failure", [False, True])
def test_other_qualified_adapters_mark_after_local_preparation(subject, monkeypatch, adapter, local_failure):
    import asyncio
    from types import SimpleNamespace

    from deeptutor.services.llm.provider_core.anthropic_provider import AnthropicProvider
    from deeptutor.services.llm.provider_core.azure_openai_provider import AzureOpenAIProvider
    from deeptutor.services.llm.provider_core.base import LLMResponse

    cls = AnthropicProvider if adapter == "anthropic" else AzureOpenAIProvider
    provider = object.__new__(cls)
    ledger = _ledger(subject, "adapter-" + adapter + str(local_failure))
    row = ledger.reserve(input_tokens=1, output_tokens=1, model_id="fixture")
    calls = []
    def build(*_args):
        if local_failure:
            raise ValueError("synthetic preparation failure")
        return {"model": "fixture"}
    monkeypatch.setattr(provider, "_build_kwargs" if adapter == "anthropic" else "_build_body", build)
    monkeypatch.setattr(provider, "_handle_error", lambda _: LLMResponse(content="synthetic", finish_reason="error"))
    async def create(**kwargs):
        assert "_on_wire_send" not in kwargs
        calls.append(kwargs)
        raise ValueError("synthetic wire failure")
    provider._client = SimpleNamespace(messages=SimpleNamespace(create=create), responses=SimpleNamespace(create=create))
    async def run():
        try:
            await provider.chat(messages=[], _on_wire_send=lambda: ledger.mark_sent(row["attempt_id"]))
        except ValueError:
            pass
        ledger.fail(row["attempt_id"], diagnostic_code="synthetic")
    asyncio.run(run())
    assert len(calls) == int(not local_failure)
    assert ledger.summary()["wire_calls"] == len(calls)


def test_unqualified_dispatch_fails_before_provider_or_marker(monkeypatch):
    import asyncio

    from deeptutor.services.llm import factory
    from deeptutor.services.llm.config import LLMConfig
    from deeptutor.services.llm.exceptions import LLMConfigError
    from deeptutor.subjects import study_extract

    cfg = LLMConfig(model="fixture", api_key="synthetic", base_url="https://synthetic.invalid/v1", binding="openai", provider_name="openai")
    monkeypatch.setattr(factory, "get_llm_config", lambda: cfg)
    monkeypatch.setattr(factory, "get_runtime_provider", lambda _: object())
    with pytest.raises(LLMConfigError) as error:
        asyncio.run(factory.complete_response("synthetic", on_wire_send=lambda: pytest.fail("unqualified dispatch")))
    diagnostic = study_extract.classify_window_failure(error.value)
    assert diagnostic["retryable"] is False
    assert diagnostic["action"] == "fix_config"


@pytest.mark.parametrize("available", [False, True])
def test_budgeted_preparation_never_starts_unmetered_recognition(monkeypatch, available):
    import asyncio

    from deeptutor.subjects import source_preparation

    record = {"material_id": "fixture", "filename": "synthetic.pdf"}
    monkeypatch.setattr(source_preparation.study_extract, "material_records", lambda *_: [record])
    monkeypatch.setattr(source_preparation, "_verify_unchanged", lambda *_: Path("synthetic.pdf"))
    monkeypatch.setattr(source_preparation.material_reader, "source_blocks", lambda *_: {
        "status": "available" if available else "unavailable", "quality": "complete",
        "blocks": [{"id": "fixture", "text": "synthetic"}] if available else [],
    })
    async def forbidden(*_args, **_kwargs):
        pytest.fail("learning budget must not start extra parser or OCR calls")
    monkeypatch.setattr(source_preparation, "_prepare_one", forbidden)
    result = asyncio.run(source_preparation.prepare_materials("fixture", None, allow_provider_calls=False))
    assert result["ocr_output_budget"] == 0
    if available:
        assert len(result["ready"]) == 1
    else:
        assert result["rows"][0]["reason"] == "recognition_authorization_required"
