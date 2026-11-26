"""SUB-FIX1-B: safe, actionable index failure categories."""

from __future__ import annotations

import asyncio
import uuid

from deeptutor.services.embedding.adapters.base import EmbeddingProviderError
from deeptutor.services.parsing.types import ParserError
from deeptutor.subjects import workbench_indexing, workbench_jobs
from deeptutor.subjects.workbench_errors import failure_message


def _upload(client, subject):
    revision = client.get(f"/api/v1/subjects/{subject.subject_id}").json()["revision"]
    response = client.post(
        f"/api/v1/subjects/{subject.subject_id}/materials/upload",
        files=[("files", ("lecture.txt", b"index me", "text/plain"))],
        data={"kind": "textbook", "request_id": str(uuid.uuid4()), "expected_revision": revision},
    )
    assert response.status_code == 202, response.text
    from tests.subject_workbench.sd06_helpers import queue_retrieval
    return queue_retrieval(subject.subject_id, response.json())


def test_categories_are_distinct_and_do_not_copy_upstream_text() -> None:
    secret = "sk-SUPER-SECRET Authorization: Bearer token traceback"
    auth = EmbeddingProviderError(
        "auth failed",
        status=401,
        body=f"upstream body {secret}",
        url="https://gateway.test/v1/embeddings?api_key=SECRET",
        provider="aliyun",
        model="text-embedding-v4",
    )
    code, message, retryable = failure_message(auth)
    assert code == "workbench_embedding_auth"
    assert retryable is False
    assert "密钥" in message
    assert secret not in message
    assert "gateway.test" not in message

    rate_code, rate_message, rate_retry = failure_message(
        EmbeddingProviderError("limited", status=429)
    )
    assert rate_code == "workbench_rate_limited"
    assert rate_retry is True
    assert "限流" in rate_message

    assert failure_message(TimeoutError())[0] == "workbench_request_timeout"
    assert failure_message(ParserError("not ready"))[0] == "workbench_parser_unavailable"
    assert failure_message(FileNotFoundError("gone"))[0] == "workbench_source_missing"
    # Unknown exceptions are not renamed a provider outage.
    assert failure_message(RuntimeError("mystery"))[0] == "workbench_internal_error"


def test_trusted_task_code_wins_and_unknown_code_falls_back_safely() -> None:
    assert failure_message(None, task_error_code="embedding_config")[0] == "workbench_embedding_config"
    assert failure_message(None, task_error_code="graphrag_model_authentication_failed")[0] == "workbench_embedding_auth"
    assert failure_message(None, task_error_code="graphrag_model_rate_limited")[0] == "workbench_rate_limited"
    code, message, _ = failure_message(None, task_error_code="p1-19-FAKE-MARKER")
    assert code == "workbench_provider_unavailable"
    assert "FAKE-MARKER" not in message


def test_index_worker_projects_auth_category_and_never_leaks_body(
    wb_client, wb_subject, no_worker, monkeypatch
):
    body = _upload(wb_client, wb_subject)
    job_id = body["job"]["job_id"]
    secret = "sk-LEAK-ME-Authorization-Bearer-123"

    async def fail(subject_id: str, kb_name: str, task_id: str) -> None:
        raise EmbeddingProviderError(
            "upstream auth failure",
            status=401,
            body=f"Authorization: Bearer {secret}",
            model="qwen3.7-text-embedding",
            url="https://dashscope.aliyuncs.com/compatible-mode/v1/embeddings?token=SECRET",
            provider="aliyun",
        )

    monkeypatch.setattr(workbench_indexing, "_run_index", fail)
    asyncio.run(workbench_indexing.run_index_job(wb_subject.subject_id, job_id))
    failed = workbench_jobs.read_job(wb_subject.subject_id, job_id)
    assert failed["status"] == "failed"
    assert failed["error"]["code"] == "workbench_embedding_auth"
    assert failed["error"]["retryable"] is False
    assert "密钥" in failed["error"]["message"]
    rendered = repr(failed)
    assert secret not in rendered
    assert "Authorization" not in rendered
    assert "token=SECRET" not in rendered
    assert "/home/" not in rendered


def test_artifact_verification_failure_is_not_reported_as_bad_embedding(
    wb_client, wb_subject, no_worker, monkeypatch
):
    body = _upload(wb_client, wb_subject)
    job_id = body["job"]["job_id"]

    async def incomplete(subject_id: str, kb_name: str, task_id: str) -> None:
        return None

    monkeypatch.setattr(workbench_indexing, "_run_index", incomplete)
    asyncio.run(workbench_indexing.run_index_job(wb_subject.subject_id, job_id))
    failed = workbench_jobs.read_job(wb_subject.subject_id, job_id)
    assert failed["error"]["code"] == "workbench_artifact_invalid"
    assert "嵌入" not in failed["error"]["message"]


def test_swallowed_runner_uses_trusted_task_metadata_not_exception_text(
    wb_client, wb_subject, no_worker, monkeypatch
):
    from deeptutor.api.utils.task_id_manager import TaskIDManager

    body = _upload(wb_client, wb_subject)
    job_id = body["job"]["job_id"]
    stored = workbench_jobs.read_job(wb_subject.subject_id, job_id)
    task_id = stored["task_id"]

    async def swallowed(subject_id: str, kb_name: str, runner_task_id: str) -> None:
        TaskIDManager.get_instance().update_task_status(
            runner_task_id,
            "error",
            error="raw provider body Authorization: Bearer SHOULD-NOT-LEAK",
            error_code="graphrag_model_rate_limited",
            retryable=True,
        )

    monkeypatch.setattr(workbench_indexing, "_run_index", swallowed)
    asyncio.run(workbench_indexing.run_index_job(wb_subject.subject_id, job_id))
    failed = workbench_jobs.read_job(wb_subject.subject_id, job_id)
    assert failed["error"]["code"] == "workbench_rate_limited"
    assert failed["error"]["retryable"] is True
    assert "SHOULD-NOT-LEAK" not in repr(failed)
    assert task_id
