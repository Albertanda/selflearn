"""Regression coverage for late upload pipeline callbacks."""
import asyncio
import uuid

from deeptutor.subjects import workbench_indexing, workbench_jobs
from deeptutor.subjects.learning import pipeline_runs as runs
from tests.subject_learning.test_sl_02_03 import (
    _failure_runner,
    _upload,
)
from tests.subject_learning.test_sl_02_03 import (
    _reset_uploads as _reset_uploads,
)
from tests.subject_learning.test_sl_02_03 import (
    client as client,
)
from tests.subject_learning.test_sl_02_03 import (
    no_worker as no_worker,
)
from tests.subject_learning.test_sl_02_03 import (
    runtime as runtime,
)
from tests.subject_learning.test_sl_02_03 import (
    subject as subject,
)


def test_late_stage_callbacks_cannot_resurrect_cancelled_run(client, subject, no_worker):
    response, _ = _upload(client, subject)
    body = response.json()
    sid, job_id = subject.subject_id, body['job']['job_id']
    cancelled = client.post(f'/api/v1/subjects/{sid}/jobs/{job_id}/cancel', json={
        'request_id': str(uuid.uuid4()), 'expected_revision': body['job']['revision'],
    })
    assert cancelled.status_code == 202
    runs.preparation_finished(sid, job_id, [{'state': 'complete', 'quality': 'complete'}])
    runs.publication_finished(sid, job_id, {'status': 'published', 'text_revisions': {'fake': 'rev'}})
    runs.indexing_started(sid, job_id)
    runs.job_started(sid, job_id)
    run = runs.get_run(sid, body['pipeline']['run_id'])
    assert run['status'] == 'cancelled'
    assert run['snapshot']['text_revisions'] == {}


def test_old_job_terminal_callback_cannot_overwrite_retry(client, subject, no_worker, monkeypatch):
    response, _ = _upload(client, subject)
    body = response.json()
    sid, old = subject.subject_id, body['job']['job_id']
    _failure_runner(monkeypatch)
    asyncio.run(workbench_indexing.run_index_job(sid, old))
    job = workbench_jobs.read_job(sid, old)
    retry = client.post(f'/api/v1/subjects/{sid}/jobs/{old}/retry', json={
        'request_id': str(uuid.uuid4()), 'expected_revision': job['revision'],
    })
    assert retry.status_code == 202, retry.text
    new = retry.json()['job']['job_id']
    runs.job_started(sid, new)
    runs.sync_job_terminal(sid, old, status='failed', error_code='old_failure')
    run = runs.get_run(sid, body['pipeline']['run_id'])
    assert run['status'] == 'running'
    assert run['child_job_refs'][0]['job_id'] == new


def test_repeated_retry_start_preserves_completed_steps(client, subject, no_worker, monkeypatch):
    response, _ = _upload(client, subject)
    body = response.json()
    sid, old = subject.subject_id, body['job']['job_id']
    _failure_runner(monkeypatch)
    asyncio.run(workbench_indexing.run_index_job(sid, old))
    job = workbench_jobs.read_job(sid, old)
    retry = client.post(f'/api/v1/subjects/{sid}/jobs/{old}/retry', json={
        'request_id': str(uuid.uuid4()), 'expected_revision': job['revision'],
    })
    assert retry.status_code == 202, retry.text
    new = retry.json()['job']['job_id']
    runs.job_started(sid, new)
    runs.preparation_finished(sid, new, [{'state': 'ready', 'quality': 'complete'}])
    runs.indexing_started(sid, new)
    before = runs.get_run(sid, body['pipeline']['run_id'])
    runs.job_started(sid, old)
    runs.job_started(sid, new)
    after = runs.get_run(sid, body['pipeline']['run_id'])
    assert after == before


def test_untrue_terminal_callback_is_ignored_and_canonical_route_works(client, subject, no_worker):
    response, _ = _upload(client, subject)
    body = response.json()
    sid, job_id, run_id = subject.subject_id, body['job']['job_id'], body['pipeline']['run_id']
    before = runs.get_run(sid, run_id)
    runs.sync_job_terminal(sid, job_id, status='completed')
    assert runs.get_run(sid, run_id) == before
    canonical = client.get(f'/api/v1/subjects/{sid}/learning/pipelines/{run_id}')
    legacy = client.get(f'/api/v1/subjects/{sid}/pipelines/{run_id}')
    assert canonical.status_code == legacy.status_code == 200
    assert canonical.json() == legacy.json()


def test_failed_preparation_unit_does_not_suppress_later_publication(client, subject, no_worker):
    response, _ = _upload(client, subject)
    body = response.json()
    sid, job_id = subject.subject_id, body['job']['job_id']
    runs.job_started(sid, job_id)
    runs.preparation_finished(sid, job_id, [{'state': 'failed', 'quality': 'unavailable'}])
    runs.publication_finished(sid, job_id, {'status': 'blocked_configuration'})
    run = runs.get_run(sid, body['pipeline']['run_id'])
    assert next(row for row in run['stages'] if row['stage'] == 'publish')['status'] == 'blocked_configuration'
