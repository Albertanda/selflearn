"""Regression tests for the offline fixture's budget ledger."""
from concurrent.futures import ThreadPoolExecutor
import threading

import pytest

from tests.subject_learning.conftest import FakeBudget, FakeServiceError, FakeServices


@pytest.mark.parametrize('invalid', [-1, True, 1.5, '1', None])
@pytest.mark.parametrize('field', ['input_tokens', 'output_tokens'])
def test_invalid_reservation_never_changes_ledger(field, invalid):
    budget = FakeBudget(max_calls=2, max_input_tokens=2, max_output_tokens=2)
    with pytest.raises(ValueError):
        budget.reserve(**{field: invalid})
    assert (budget.calls, budget.reserved_input_tokens, budget.reserved_output_tokens) == (0, 0, 0)
    budget.reserve(input_tokens=2, output_tokens=2)
    with pytest.raises(FakeServiceError):
        budget.reserve(input_tokens=1)
    assert (budget.calls, budget.reserved_input_tokens, budget.reserved_output_tokens) == (1, 2, 2)


@pytest.mark.parametrize('field', ['max_calls', 'max_input_tokens', 'max_output_tokens', 'calls', 'reserved_input_tokens', 'reserved_output_tokens'])
@pytest.mark.parametrize('invalid', [-1, True, 0.5])
def test_invalid_initial_counts_rejected(field, invalid):
    with pytest.raises(ValueError):
        FakeBudget(**{field: invalid})


def test_negative_fake_llm_output_does_not_restore_budget():
    services = FakeServices(budget=FakeBudget(max_calls=2, max_output_tokens=4))
    services.complete('one', max_tokens=4)
    with pytest.raises(ValueError):
        services.complete('two', max_tokens=-4)
    with pytest.raises(FakeServiceError) as exc:
        services.complete('three', max_tokens=1)
    assert exc.value.code == 'budget_exhausted'
    assert services.budget.calls == 1
    assert services.call_count == 1


@pytest.mark.parametrize('limit', ['calls', 'input', 'output'])
def test_concurrent_reservations_never_exceed_limits(limit):
    budget = FakeBudget(max_calls=1 if limit == 'calls' else 64,
                        max_input_tokens=1 if limit == 'input' else 64,
                        max_output_tokens=1 if limit == 'output' else 64)
    barrier = threading.Barrier(32)

    def reserve():
        barrier.wait(timeout=10)
        try:
            budget.reserve(input_tokens=1, output_tokens=1)
            return 'ok'
        except FakeServiceError as exc:
            assert exc.code == 'budget_exhausted'
            return 'exhausted'

    with ThreadPoolExecutor(max_workers=32) as executor:
        outcomes = list(executor.map(lambda _: reserve(), range(32)))
    assert outcomes.count('ok') == 1
    assert outcomes.count('exhausted') == 31
    assert (budget.calls, budget.reserved_input_tokens, budget.reserved_output_tokens) == (1, 1, 1)


def test_http_egress_is_rejected_by_isolated_runtime(sl01_runtime):
    import http.client

    from tests.phase1 import helpers

    connection = http.client.HTTPConnection('192.0.2.1', 80, timeout=1)
    try:
        with pytest.raises(helpers.ExternalNetworkBlocked):
            connection.request('GET', '/')
    finally:
        connection.close()
