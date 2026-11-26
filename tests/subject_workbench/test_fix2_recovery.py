"""SUB-FIX2: diagnostics, local continuation, bounded recovery and coverage scopes."""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
import uuid

from deeptutor.services.llm.exceptions import (
    LLMAuthenticationError,
    LLMEmptyResponseError,
    LLMProviderTransportError,
    LLMRateLimitError,
    LLMTimeoutError,
)
from deeptutor.subjects import (
    material_catalog,
    study_extract,
    study_index,
    workbench_jobs,
)
from deeptutor.subjects.errors import SubjectOutputTruncated
from deeptutor.subjects.workbench_contracts import job_view
from tests.subject_workbench.test_study_jobs import _fake_model, _upload


def _empty_output() -> dict:
    return {"concepts": [], "questions": [], "relations": [], "exam_signals": []}


def _run(subject, material_ids, monkeypatch, fake, budget=None):
    _fake_model(monkeypatch)
    monkeypatch.setattr(study_extract, "_request_window", fake)
    status = study_index.get_status(subject.subject_id)
    created = study_index.create_build_job(
        subject.subject_id,
        material_ids=material_ids,
        expected_revision=str(status["revision"]),
        request_id=str(uuid.uuid4()),
        background_tasks=None,
        authorized_budget=budget,
    )
    job_id = created["job"]["job_id"]
    asyncio.run(study_index.run_study_job(subject.subject_id, job_id))
    return job_id, workbench_jobs.read_job(subject.subject_id, job_id)


def _two_windows():
    return "\n\n".join("块" + str(index) + "：" + "甲" * 160 for index in range(3))


def test_local_evidence_failure_continues_with_two_bounded_diagnostics(
    wb_client, wb_subject, no_worker, monkeypatch
):
    monkeypatch.setattr(study_extract, "MAX_WINDOW_CHARS", 220)
    good_a = _upload(wb_client, wb_subject, "a.txt", "知识点：A\n\n例1 A 题。")
    bad_b = _upload(wb_client, wb_subject, "b.txt", _two_windows())
    good_c = _upload(wb_client, wb_subject, "c.txt", "知识点：C\n\n例1 C 题。")
    calls: list[tuple[str, int, bool]] = []
    secret = "sk-FIX2-MUST-NOT-LEAK"

    async def fake(window, *, max_tokens, subject_id):
        calls.append(
            (
                str(window["material_id"]),
                int(window["index"]),
                bool(window.get("_feedback")),
            )
        )
        if str(window["material_id"]) == bad_b["material_id"] and int(window["index"]) == 0:
            raise study_extract.ExtractionError(
                f"quote mismatch {secret}", rule="evidence.quote_exact"
            )
        return _empty_output()

    job_id, job = _run(
        wb_subject,
        [good_a["material_id"], bad_b["material_id"], good_c["material_id"]],
        monkeypatch,
        fake,
    )
    assert job["status"] == "completed", job
    assert job["phase"] == "completed_partial"
    assert {material for material, _index, _feedback in calls} == {
        good_a["material_id"],
        bad_b["material_id"],
        good_c["material_id"],
    }
    bad_calls = [row for row in calls if row[0] == bad_b["material_id"] and row[1] == 0]
    assert len(bad_calls) == 2
    assert any(feedback for _material, _index, feedback in bad_calls)
    diagnostics = job["diagnostics"]
    assert len(diagnostics) == 2
    assert {row["attempt"] for row in diagnostics} == {1, 2}
    assert {row["code"] for row in diagnostics} == {"evidence_mismatch"}
    assert all(row["retryable"] is True for row in diagnostics)
    assert all(row["action"] == "retry" for row in diagnostics)
    assert all(row["window_id"].startswith("w000.") for row in diagnostics)
    assert secret not in repr(job)
    coverage = {row["material_id"]: row for row in study_index.read_index(wb_subject.subject_id)["coverage"]["materials"]}
    assert coverage[good_a["material_id"]]["state"] == "complete"
    assert coverage[bad_b["material_id"]]["state"] == "partial"
    assert coverage[good_c["material_id"]]["state"] == "complete"
    assert workbench_jobs.read_job(wb_subject.subject_id, job_id).get("stop_reason") is None


def test_truncated_window_splits_with_source_ranges_and_child_diagnostics(
    wb_client, wb_subject, no_worker, monkeypatch
):
    row = _upload(wb_client, wb_subject, "long.txt", "ABCDE" + "甲" * 1200)
    calls: list[dict] = []

    async def fake(window, *, max_tokens, subject_id):
        calls.append(
            {
                "leaf": window.get("_leaf_id"),
                "chars": window["source_chars"],
                "blocks": [dict(block) for block in window["blocks"]],
            }
        )
        if window.get("_leaf_id") == "r":
            raise SubjectOutputTruncated(
                diagnostics={"finish_reason": "length", "usage": {"completion_tokens": 4096}}
            )
        block = window["blocks"][0]
        quote = str(block["text"])[:20]
        return {
            "concepts": [
                {
                    "name": str(block["text"])[:5],
                    "quote": quote,
                    "block_id": block["id"],
                    "aliases": [],
                }
            ],
            "questions": [],
            "relations": [],
            "exam_signals": [],
        }

    _job, job = _run(wb_subject, [row["material_id"]], monkeypatch, fake)
    assert job["status"] == "completed", job
    assert job["phase"] == "completed"
    assert [row["leaf"] for row in calls].count("r") == 1
    child_calls = [row for row in calls if row["leaf"] in ("r1", "r2")]
    assert len(child_calls) == 2
    assert all(row["chars"] < 1205 for row in child_calls)
    leaves = job["metadata"]["leaf_states"]
    children = [row for row in leaves if row["leaf_id"] in ("r1", "r2")]
    assert {row["depth"] for row in children} == {1}
    assert all(row["ranges"][0]["id"] == leaves[0]["ranges"][0]["id"] for row in children)
    middle = children[0]["ranges"][0]["end"]
    assert children[0]["ranges"][0]["start"] == 0
    assert children[1]["ranges"][0]["start"] == middle
    assert job["diagnostics"][0]["code"] == "output_truncated"
    assert job["diagnostics"][0]["finish_reason"] == "length"
    assert job["diagnostics"][0]["completion_tokens"] == 4096
    assert study_index.read_index(wb_subject.subject_id) is not None


def test_wire_call_budget_stops_before_second_window_and_reports_partial(
    wb_client, wb_subject, no_worker, monkeypatch
):
    monkeypatch.setattr(study_extract, "MAX_WINDOW_CHARS", 220)
    monkeypatch.setattr(study_index, "MAX_INFERENCE_CALLS", 1)
    row = _upload(wb_client, wb_subject, "budget.txt", _two_windows())
    calls: list[int] = []

    async def fake(window, *, max_tokens, subject_id):
        calls.append(int(window["index"]))
        return _empty_output()

    budget = {
        "max_wire_calls": 1,
        "max_input_tokens": 1_000_000,
        "max_output_tokens": 1_000_000,
        "max_single_output": 4096,
        "max_concurrency": 1,
        "deadline_at": (datetime.now(timezone.utc) + timedelta(hours=1)).isoformat().replace("+00:00", "Z"),
    }
    _job, job = _run(wb_subject, [row["material_id"]], monkeypatch, fake, budget=budget)
    assert calls == [0]
    assert job["status"] == "completed", job
    assert job["phase"] == "completed_partial"
    assert job["stop_reason"]["code"] == "budget_exhausted"
    assert job['coverage']['successful'] == 0
    assert job['coverage']['partial'] == 1
    assert job["coverage"]["windows_succeeded"] == 1
    assert job["coverage"]["windows_unprocessed"] == (
        job["coverage"]["windows_planned"] - job["coverage"]["windows_succeeded"]
    )


def test_three_consecutive_provider_failures_open_task_circuit(
    wb_client, wb_subject, no_worker, monkeypatch
):
    rows = [
        _upload(wb_client, wb_subject, f"outage{i}.txt", f"知识点：outage {i}\n\n例1 题。")
        for i in range(4)
    ]
    calls: list[str] = []

    async def fake(window, *, max_tokens, subject_id):
        calls.append(str(window["material_id"]))
        raise LLMProviderTransportError("provider transport failure")

    _job, job = _run(
        wb_subject, [row["material_id"] for row in rows], monkeypatch, fake
    )
    assert job["status"] == "failed"
    assert job["stop_reason"]["code"] == "provider_unavailable"
    assert "熔断" in job["stop_reason"]["message"]
    # Each of the first three windows has two attempts; the fourth is never sent.
    assert len(calls) == 6
    assert len(set(calls)) == 3
    assert len({row["material_id"] for row in rows} - set(calls)) == 1
    assert job["coverage"]["windows_unprocessed"] >= 1


def test_partial_retry_reuses_successful_leaf_and_carries_retry_of(
    wb_client, wb_subject, no_worker, monkeypatch
):
    good = _upload(wb_client, wb_subject, "resume-good.txt", "知识点：good\n\n例1 good。")
    bad = _upload(wb_client, wb_subject, "resume-bad.txt", "知识点：bad\n\n例1 bad。")
    good_calls: list[int] = []
    bad_calls: list[int] = []

    async def first(window, *, max_tokens, subject_id):
        if str(window["material_id"]) == good["material_id"]:
            good_calls.append(1)
            return _empty_output()
        bad_calls.append(1)
        raise study_extract.ExtractionError("bad evidence", rule="evidence.quote_exact")

    first_id, first_job = _run(
        wb_subject, [good["material_id"], bad["material_id"]], monkeypatch, first
    )
    assert first_job["status"] == "completed"
    assert first_job["phase"] == "completed_partial"
    assert job_view(first_job)["can_retry"] is True
    assert good_calls == [1]
    assert len(bad_calls) == 2

    async def second(window, *, max_tokens, subject_id):
        if str(window["material_id"]) == good["material_id"]:
            good_calls.append(1)
        else:
            bad_calls.append(1)
        return _empty_output()

    monkeypatch.setattr(study_extract, "_request_window", second)
    retried = study_index.retry_build_job(
        wb_subject.subject_id,
        first_id,
        expected_revision=first_job["revision"],
        request_id=str(uuid.uuid4()),
        background_tasks=None,
    )
    retry_id = retried["job"]["job_id"]
    md = first_job["metadata"]
    print("CACHEFILES", [str(x.relative_to(study_index._cache_root(wb_subject.subject_id, md["plan_digest"]))) for x in study_index._cache_root(wb_subject.subject_id, md["plan_digest"]).rglob("*.json")])
    print("PLANDIGEST", md["plan_digest"])
    asyncio.run(study_index.run_study_job(wb_subject.subject_id, retry_id))
    final = workbench_jobs.read_job(wb_subject.subject_id, retry_id)
    assert final["status"] == "completed", final
    assert final["retry_of"] == first_id
    assert final["attempt"] == 2
    assert good_calls == [1]
    assert len(bad_calls) == 3
    assert final["phase"] == "completed"


def test_three_coverage_scopes_keep_deleted_history_out_of_current(
    wb_client, wb_subject, no_worker, monkeypatch
):
    rows = [
        _upload(wb_client, wb_subject, f"scope{i}.txt", f"知识点：scope {i}\n\n例1 题。")
        for i in range(2)
    ]

    async def fake(window, *, max_tokens, subject_id):
        return _empty_output()

    _job, job = _run(
        wb_subject, [row["material_id"] for row in rows], monkeypatch, fake
    )
    assert job["status"] == "completed"
    latest_total = job["coverage"]["total"]
    assert latest_total == 2
    before = study_index.get_status(wb_subject.subject_id)
    before_total = before["current_coverage"]["summary"]["total"]
    material_catalog.mark_replaced_and_deleted(
        wb_subject.subject_id,
        material_id=rows[1]["material_id"],
        expected_material_revision=rows[1]["revision"],
        request_id=str(uuid.uuid4()),
    )
    status = study_index.get_status(wb_subject.subject_id)
    assert status["coverage"]["scope"] == "published_history"
    assert status["coverage_scope"] == "published_history"
    assert status["latest_job"]["coverage"]["total"] == 2
    assert status["current_coverage"]["summary"]["total"] == before_total - 1
    assert status["current_coverage"]["summary"]["excluded_count"] == 0
    assert status["historical_coverage"]["summary"]["total"] >= 1
    assert {
        row["material_id"] for row in status["historical_coverage"]["materials"]
    } >= {rows[1]["material_id"]}
    current_ids = {row["material_id"] for row in status["current_coverage"]["materials"]}
    assert rows[1]["material_id"] not in current_ids


def test_diagnostic_classifier_is_stable_and_never_uses_exception_text():
    cases = [
        (LLMAuthenticationError("sk-secret auth body"), "provider_auth", "reauth", False),
        (LLMRateLimitError("rate body"), "provider_rate_limit", "wait_retry", True),
        (LLMTimeoutError("timeout body"), "timeout", "wait_retry", True),
        (LLMEmptyResponseError("empty body"), "empty_output", "retry", True),
        (
            SubjectOutputTruncated(
                "cut body",
                diagnostics={"finish_reason": "length", "usage": {"completion_tokens": 4096}},
            ),
            "output_truncated",
            "split_window",
            True,
        ),
        (
            study_extract.ExtractionError(
                "bad quote sk-secret", rule="evidence.quote_exact"
            ),
            "evidence_mismatch",
            "retry",
            True,
        ),
        (
            study_extract.ExtractionError("bad json sk-secret", rule="json.invalid_json"),
            "invalid_json",
            "retry",
            True,
        ),
        (RuntimeError("unknown sk-secret"), "internal_error", "inspect", False),
    ]
    for exc, code, action, retryable in cases:
        info = study_extract.classify_window_failure(exc)
        assert info["code"] == code
        assert info["action"] == action
        assert info["retryable"] is retryable
        assert "sk-secret" not in repr(info)
    trunc = study_extract.classify_window_failure(cases[4][0])
    assert trunc["finish_reason"] == "length"
    assert trunc["completion_tokens"] == 4096


def test_diagnostics_are_bounded_and_old_jobs_remain_readable(
    wb_client, wb_subject, no_worker
):
    created = workbench_jobs.create_job(
        wb_subject.subject_id,
        kind="study_index",
        kb_name="",
        source_revision="cat_1",
        source_set=[],
        task_id="",
        materials_dir="",
        expected_source_fingerprint="plan",
        request_id=str(uuid.uuid4()),
        request_digest="f" * 64,
        metadata={"preparation_parent": True},
    )
    job_id = created["job"]["job_id"]
    for index in range(300):
        study_index._persist_diagnostics(
            wb_subject.subject_id,
            job_id,
            [
                {
                    "material_id": "mat_a",
                    "window_id": f"w{index:03d}.r",
                    "attempt": 1,
                    "code": "schema_invalid",
                    "rule": "schema.test",
                    "retryable": True,
                    "action": "retry",
                    "input_chars": 1,
                    "requested_output_tokens": 10,
                    "finish_reason": None,
                    "completion_tokens": None,
                }
            ],
        )
    recorded = workbench_jobs.read_job(wb_subject.subject_id, job_id)
    assert len(recorded["diagnostics"]) == 256
    assert recorded["diagnostics_overflow"] == 44
    view = job_view(recorded)
    assert len(view["diagnostics"]) == 256
    assert view["diagnostics_overflow"] == 44
    # A legacy record without the new keys remains readable and projects safely.
    legacy = dict(recorded)
    legacy.pop("diagnostics", None)
    legacy.pop("diagnostics_overflow", None)
    legacy.pop("stop_reason", None)
    legacy_view = job_view(legacy)
    assert legacy_view["diagnostics"] == []
    assert legacy_view["stop_reason"] is None


def test_nine_current_and_four_deleted_are_not_merged_into_latest_or_current(
    wb_client, wb_subject, no_worker, monkeypatch
):
    old = [
        _upload(wb_client, wb_subject, f"old-ppt-{i}.txt", f"知识点：旧 {i}\n\n例1 旧题。")
        for i in range(4)
    ]
    new = [
        _upload(wb_client, wb_subject, f"new-material-{i}.txt", f"知识点：新 {i}\n\n例1 新题。")
        for i in range(9)
    ]

    async def fake(window, *, max_tokens, subject_id):
        return _empty_output()

    _job, first = _run(
        wb_subject, [row["material_id"] for row in old + new], monkeypatch, fake
    )
    assert first["coverage"]["total"] == 13
    for row in old:
        material_catalog.mark_replaced_and_deleted(
            wb_subject.subject_id,
            material_id=row["material_id"],
            expected_material_revision=row["revision"],
            request_id=str(uuid.uuid4()),
        )
    second_id, second = _run(
        wb_subject, [row["material_id"] for row in new], monkeypatch, fake
    )
    status = study_index.get_status(wb_subject.subject_id)
    assert second["coverage"]["total"] == 9
    assert second["coverage"]["successful"] == 9
    assert status["latest_job"]["job_id"] == second_id
    assert status["latest_job"]["coverage"]["total"] == 9
    assert status["coverage"]["summary"]["total"] == 13
    current_ids = {
        row["material_id"] for row in status["current_coverage"]["materials"]
    }
    # The isolated fixture creates one lecture marker document; it is current
    # but was never in either selected build. The deleted four must not appear.
    assert len(current_ids - {row["material_id"] for row in new}) == 1
    assert status["current_coverage"]["summary"]["total"] == len(current_ids)
    assert status["historical_coverage"]["summary"]["total"] == 4
    assert {row["material_id"] for row in status["historical_coverage"]["materials"]} == {
        row["material_id"] for row in old
    }
    assert {row["material_id"] for row in new} <= current_ids
    assert {row["material_id"] for row in old}.isdisjoint(current_ids)
