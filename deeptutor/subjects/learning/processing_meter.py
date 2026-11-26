"""Durable bounds for retrieval preparation and actual embedding HTTP attempts."""
from contextlib import contextmanager
import json
from types import SimpleNamespace

from deeptutor.subjects.learning import budget_ledger


class ProcessingMeter:
    def __init__(self, subject_id, job_id, cancel, budget=None, ledger_id=None):
        self.subject_id = subject_id
        self.job_id = job_id
        self.cancel = cancel
        self.budget = budget
        self.ledger = None
        self.ledger_id = ledger_id or job_id
        self.shared = ledger_id is not None

    def _ledger(self):
        if self.ledger is None:
            self.ledger = budget_ledger.open_for_job(
                self.subject_id, self.ledger_id,
                budget=self.budget,
                metadata={"kind": "retrieval_index", "estimate": "utf8_payload_bytes_upper_bound"},
                default_calls=budget_ledger.DEFAULT_RETRIEVAL_CALLS,
                default_input_tokens=budget_ledger.DEFAULT_RETRIEVAL_INPUT_TOKENS,
                default_output_tokens=budget_ledger.DEFAULT_RETRIEVAL_OUTPUT_TOKENS,
                default_single_output=budget_ledger.DEFAULT_RETRIEVAL_SINGLE_OUTPUT,
                default_concurrency=budget_ledger.DEFAULT_RETRIEVAL_CONCURRENCY)
        return self.ledger

    @contextmanager
    def attempt(self, payload, *, kind, output_tokens=0):
        ledger = self._ledger()
        if self.cancel():
            raise budget_ledger.BudgetError("cancelled", "任务已取消")
        # File-based parser services have no token input. Record file units.
        estimate = 0 if kind == "file" else len(json.dumps(payload, ensure_ascii=False).encode()) + 256
        try:
            inputs = payload.get("input") or payload.get("texts")
            units = len(inputs) if isinstance(inputs, list) else 1
            row = ledger.reserve(input_tokens=estimate, output_tokens=output_tokens,
                                 model_id=str(payload.get("model") or kind),
                                 provider_profile_id=kind, units=units)
        except budget_ledger.BudgetError as exc:
            ledger.close(code=exc.code, message=exc.message)
            raise
        attempt = _Attempt(ledger, row["attempt_id"], self.cancel)
        try:
            yield attempt
        except BaseException:
            if not attempt.settled:
                if attempt.sent:
                    ledger.mark_unknown(row['attempt_id'])
                else:
                    ledger.release(row['attempt_id'], reason='request_not_sent')
                attempt.settled = True
            raise
        finally:
            if not attempt.settled:
                ledger.fail(row["attempt_id"], diagnostic_code="usage_unavailable")

    def finish(self, status):
        if self.ledger is None:
            return None
        if status in {"cancelled", "interrupted"}:
            return self.ledger.cancel_active()
        if status == "completed":
            return self.ledger.summary() if self.shared else self.ledger.complete()
        summary = self.ledger.summary()
        if summary.get("stop_reason"):
            return summary
        return self.ledger.close(code="processing_stopped", message="处理未完成，已发送调用的未知用量已保留。")


class _Attempt:
    def __init__(self, ledger, attempt_id, cancel):
        self.ledger = ledger
        self.attempt_id = attempt_id
        self.cancel = cancel
        self.settled = False
        self.sent = False

    def mark_sent(self):
        if self.cancel():
            raise budget_ledger.BudgetError("cancelled", "任务已取消")
        try:
            self.ledger.mark_sent(self.attempt_id)
            self.sent = True
        except budget_ledger.BudgetError as exc:
            self.ledger.close(code=exc.code, message=exc.message)
            raise

    def settle(self, response, *, success=True):
        if isinstance(response, dict):
            usage = budget_ledger.usage_from_response(SimpleNamespace(raw_response=response))
        else:
            usage = budget_ledger.usage_from_response(response)
        self.ledger.settle(self.attempt_id, usage=usage,
                           status="succeeded" if success else "failed")
        self.settled = True
