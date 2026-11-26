"""Independent SUB-R1 acceptance: legacy paths and production-shaped artifacts."""
from __future__ import annotations

import asyncio
import hashlib
import json
from pathlib import Path
import uuid

import pytest

from deeptutor.subjects import (
    material_catalog,
    material_reader,
    material_repair,
    uploads,
    workbench_jobs,
)
from tests.subject_workbench.test_catalog import _legacy
from tests.subject_workbench.test_delete import _delete, _upload


def _listing(client, subject):
    return client.get(f"/api/v1/subjects/{subject.subject_id}/materials?limit=100").json()


def test_old_failed_material_can_be_deleted_without_upload_first(wb_client, wb_subject):
    _legacy(wb_subject)
    page = _listing(wb_client, wb_subject)
    assert material_catalog.read_catalog(wb_subject.subject_id) is None
    row = next(x for x in page['items'] if x['filename'] == 'same.pdf')
    response = _delete(wb_client, wb_subject, row, page['revision'])
    assert response.status_code == 200, response.text
    assert not (Path(wb_subject.materials) / 'textbook/same.pdf').exists()
    assert not (Path(wb_subject.knowledge_bases) / 'textbook-kb/raw/same.pdf').exists()


def test_old_failed_index_can_be_retried_without_upload_first(wb_client, wb_subject, no_worker):
    _legacy(wb_subject)
    page = _listing(wb_client, wb_subject)
    response = wb_client.post(f'/api/v1/subjects/{wb_subject.subject_id}/knowledge/textbook-kb/index-jobs',
        json={'request_id': str(uuid.uuid4()), 'expected_revision': page['revision'], 'mode': 'retry'})
    assert response.status_code == 202, response.text
    assert response.json()['job']['status'] == 'queued'


def test_delete_then_upload_same_name_creates_new_identity(wb_client, wb_subject, no_worker):
    original = _upload(wb_client, wb_subject, [('same.txt', b'old fact')])
    uploads.reset_registry_for_tests()
    assert _delete(wb_client, wb_subject, original['materials'][0], original['catalog_revision']).status_code == 200
    new = _upload(wb_client, wb_subject, [('same.txt', b'new fact')])
    assert new['materials'][0]['material_id'] != original['materials'][0]['material_id']
    old = material_catalog.find_material(wb_subject.subject_id, original['materials'][0]['material_id'])[0]
    assert old['deleted'] is True
    assert wb_client.get(f"/api/v1/subjects/{wb_subject.subject_id}/materials/{old['material_id']}/file").status_code == 409


def test_parsed_view_reads_real_cache_key_not_full_hash(wb_client, wb_subject):
    from deeptutor.services.parsing import cache
    from deeptutor.subjects import store
    _legacy(wb_subject)
    page = _listing(wb_client, wb_subject)
    row = next(x for x in page['items'] if x['filename'] == 'same.pdf')
    source = Path(wb_subject.materials) / 'textbook/same.pdf'
    key = cache.source_hash_from_path(source)
    assert len(key) == 16
    directory = cache.signature_dir(store.current_subject_paths().get_parse_cache_root(), key, 'real-signature')
    directory.mkdir(parents=True)
    (directory / 'actual.md').write_text('PRODUCTION-CACHE-CONTENT', encoding='utf-8')
    cache.write_manifest(directory, {'source_hash': key, 'signature': 'real-signature'})
    result = wb_client.get(f"/api/v1/subjects/{wb_subject.subject_id}/materials/{row['material_id']}/parsed").json()
    assert result['status'] == 'available'
    assert result['blocks'][0]['text'] == 'PRODUCTION-CACHE-CONTENT'


def test_parsed_blocks_never_drop_text_or_fake_ranges():
    source = '第一段😀' * 1700 + '\n\n' + '\n\n'.join(f'段落{i}' for i in range(1100))
    blocks = material_reader._blocks_from_ir(source, None)
    assert len(blocks) > 1000
    for block in blocks:
        span = block['char_range']
        assert block['text'] == source[span['start']:span['end']]
        assert len(block['text']) <= 4000
    assert ''.join(x['text'] for x in blocks).replace('\n', '') == source.replace('\n', '')


def test_plain_text_preview_paginates_without_creating_parse_cache(wb_client, wb_subject):
    _legacy(wb_subject)
    original = Path(wb_subject.materials) / 'textbook/plain.txt'
    original.write_text('\n\n'.join(f'plain-{n:03d}' for n in range(45)), encoding='utf-8')
    page = _listing(wb_client, wb_subject)
    row = next(item for item in page['items'] if item['filename']=='plain.txt')
    root = f"/api/v1/subjects/{wb_subject.subject_id}/materials/{row['material_id']}/parsed"
    first = wb_client.get(root).json()
    assert first['status'] == 'available'
    assert len(first['blocks']) == 30
    assert first['blocks'][-1]['text'] == 'plain-029'
    last = wb_client.get(root, params={'cursor':first['next_cursor']}).json()
    assert last['blocks'][-1]['text'] == 'plain-044'
    assert last['next_cursor'] is None


def test_parser_page_fields_have_explicit_bases():
    rows = material_reader._blocks_from_ir('', [{'text': 'zero', 'page_idx': 0},
        {'text': 'one', 'page': 1}, {'text': 'unknown', 'page_no': 2}])
    assert rows[0]['page'] == 1
    # page (without documented basis) cannot be blindly incremented.
    assert rows[1]['page'] in (None, 1)


def test_repair_preview_binds_actual_bytes_after_catalog_exists(wb_client, wb_subject):
    _legacy(wb_subject)
    page = _listing(wb_client, wb_subject)
    revision = material_catalog.initialize_if_missing(wb_subject.subject_id, expected_revision=page['revision'])
    raw = Path(wb_subject.knowledge_bases) / 'textbook-kb/raw/same.pdf'
    raw.write_bytes(b'wrong raw copy')
    before = material_repair.preview(wb_subject.subject_id, expected_revision=revision)
    original = Path(wb_subject.materials) / 'textbook/same.pdf'
    original.write_bytes(b'authoritative file changed AFTER preview')
    response = wb_client.post(f'/api/v1/subjects/{wb_subject.subject_id}/materials/repair', json={
        'request_id': str(uuid.uuid4()), 'expected_revision': revision,
        'preview_revision': before['preview_revision'], 'action': 'sync_raw_from_materials'})
    assert response.status_code == 409, response.text
    assert raw.read_bytes() == b'wrong raw copy'


def test_rebuild_enqueue_failure_releases_reservation_and_activity(wb_client, wb_subject, no_worker, monkeypatch):
    from deeptutor.subjects import material_mutations, subject_operations
    first = _upload(wb_client, wb_subject, [('same.txt', b'source')])
    uploads.reset_registry_for_tests()
    def broken(*args, **kwargs):
        raise OSError('queue scheduling failed')
    monkeypatch.setattr(material_mutations, '_schedule_worker', broken)
    result = wb_client.post(f'/api/v1/subjects/{wb_subject.subject_id}/knowledge/textbook-kb/index-jobs', json={
        'request_id': str(uuid.uuid4()), 'expected_revision': first['catalog_revision'], 'mode': 'retry'})
    assert result.status_code == 500
    kb = Path(wb_subject.knowledge_bases) / 'textbook-kb'
    assert uploads.reservation_for(kb) is None
    assert not subject_operations.active_lease_kinds(wb_subject.subject_id)


def test_retry_changed_material_requires_new_rebuild(wb_client, wb_subject, no_worker):
    from deeptutor.subjects import workbench_indexing
    first = _upload(wb_client, wb_subject, [('same.txt', b'old')])
    uploads.reset_registry_for_tests()
    job_id = first['job']['job_id']
    workbench_jobs.complete_job(wb_subject.subject_id, job_id, status='failed', phase='failed')
    old = workbench_jobs.read_job(wb_subject.subject_id, job_id)
    row = first['materials'][0]
    rev = _listing(wb_client, wb_subject)['revision']
    replaced = wb_client.post(f'/api/v1/subjects/{wb_subject.subject_id}/materials/upload',
        files=[('files', ('same.txt', b'new', 'text/plain'))], data={
            'kind':'textbook','request_id':str(uuid.uuid4()),'expected_revision':rev,
            'replacements':json.dumps([{'file_index':0,'material_id':row['material_id'],'expected_material_revision':row['revision']}])})
    assert replaced.status_code == 202, replaced.text
    uploads.reset_registry_for_tests()
    result = wb_client.post(f'/api/v1/subjects/{wb_subject.subject_id}/jobs/{job_id}/retry', json={
        'request_id': str(uuid.uuid4()), 'expected_revision': old['revision']})
    assert result.status_code == 409, result.text


def test_live_worker_is_not_interrupted_by_another_startup(wb_client, wb_subject, no_worker):
    uploaded = _upload(wb_client, wb_subject, [('live.txt', b'live')])
    job_id = uploaded['job']['job_id']
    workbench_jobs.claim_job(wb_subject.subject_id, job_id)
    assert workbench_jobs.recover_interrupted_jobs(wb_subject.subject_id) == []
    assert workbench_jobs.read_job(wb_subject.subject_id, job_id)['status'] == 'running'


def test_metadata_only_worker_cannot_publish_ready(wb_client, wb_subject, no_worker, monkeypatch):
    from deeptutor.api.utils.task_id_manager import TaskIDManager
    from deeptutor.subjects import material_manifest, workbench_indexing
    uploaded = _upload(wb_client, wb_subject, [('missing-artifacts.txt', b'data')])
    from tests.subject_workbench.sd06_helpers import queue_retrieval
    uploaded = queue_retrieval(wb_subject.subject_id, uploaded)
    async def lie(subject_id, kb_name, task_id):
        from deeptutor.knowledge.manager import KnowledgeBaseManager
        KnowledgeBaseManager(base_dir=str(uploads.kb_base_path(subject_id))).update_kb_status(name=kb_name, status='ready')
        TaskIDManager.get_instance().update_task_status(task_id, 'completed')
    monkeypatch.setattr(workbench_indexing, '_run_index', lie)
    asyncio.run(workbench_indexing.run_index_job(wb_subject.subject_id, uploaded['job']['job_id']))
    assert workbench_jobs.read_job(wb_subject.subject_id, uploaded['job']['job_id'])['status'] == 'failed'
    kb = Path(wb_subject.knowledge_bases) / 'textbook-kb'
    assert material_manifest.load_index_state(kb, subject_id=wb_subject.subject_id, kb_name='textbook-kb')['status'] == 'error'
    assert uploads.reservation_for(kb) is None


def test_source_gate_failure_releases_lease(wb_client, wb_subject, no_worker):
    from deeptutor.subjects import subject_operations, workbench_indexing
    uploaded = _upload(wb_client, wb_subject, [('changed.txt', b'old')])
    kb = Path(wb_subject.knowledge_bases) / 'textbook-kb'
    (kb / 'raw/changed.txt').write_bytes(b'changed after queue')
    asyncio.run(workbench_indexing.run_index_job(wb_subject.subject_id, uploaded['job']['job_id']))
    assert uploads.reservation_for(kb) is None
    assert not subject_operations.active_lease_kinds(wb_subject.subject_id)


def test_request_cancel_drains_thread_before_releasing_resources(wb_runtime):
    import threading

    from deeptutor.subjects.material_mutations import run_request_operation
    started = threading.Event()
    release = threading.Event()
    finished = threading.Event()
    def commit():
        started.set()
        assert release.wait(5)
        finished.set()
        return {}
    async def scenario():
        task = asyncio.create_task(run_request_operation(asyncio.to_thread(commit)))
        assert await asyncio.to_thread(started.wait, 3)
        task.cancel()
        await asyncio.sleep(0.03)
        assert not task.done()
        assert not finished.is_set()
        release.set()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert finished.is_set()
    asyncio.run(scenario())


def test_storage_preview_uses_matching_embedding_not_newest_directory(wb_client, wb_subject, monkeypatch):
    from deeptutor.services.rag.index_versioning import EmbeddingSignature, write_version_meta
    _legacy(wb_subject)
    kb = Path(wb_subject.knowledge_bases) / 'textbook-kb'
    current = EmbeddingSignature(binding='openai',model='model-a',dimension=8,base_url='http://127.0.0.1:9',api_version='')
    other = EmbeddingSignature(binding='openai',model='model-b',dimension=8,base_url='http://127.0.0.1:9',api_version='')
    for n, sig in [(1, current), (2, other)]:
        p = kb / f'version-{n}'
        p.mkdir()
        (p / 'docstore.json').write_text('{}')
        write_version_meta(kb, sig, p)
    monkeypatch.setattr('deeptutor.services.rag.embedding_signature.signature_from_embedding_config', lambda: current)
    assert material_reader._current_storage(kb) == kb / 'version-1'


def test_receipt_failure_rolls_back_catalog_and_both_sources(wb_client, wb_subject, no_worker, monkeypatch):
    _legacy(wb_subject)
    page = _listing(wb_client, wb_subject)
    material_catalog.initialize_if_missing(wb_subject.subject_id, expected_revision=page['revision'])
    before = material_catalog.catalog_path(wb_subject.subject_id).read_bytes()
    def fail(*args, **kwargs):
        raise OSError('receipt store unavailable')
    monkeypatch.setattr(material_catalog, '_remember_request', fail)
    revision = _listing(wb_client, wb_subject)['revision']
    result = wb_client.post(f'/api/v1/subjects/{wb_subject.subject_id}/materials/upload',
        files=[('files', ('new.txt', b'data', 'text/plain'))],
        data={'kind':'textbook','request_id':str(uuid.uuid4()),'expected_revision':revision})
    assert result.status_code == 500
    assert material_catalog.catalog_path(wb_subject.subject_id).read_bytes() == before
    assert not (Path(wb_subject.materials) / 'textbook/new.txt').exists()
    assert not (Path(wb_subject.knowledge_bases) / 'textbook-kb/raw/new.txt').exists()


def test_cancelled_worker_waits_for_actual_thread_and_blocks_delete(wb_client, wb_subject, no_worker, monkeypatch):
    import threading

    from deeptutor.subjects import subject_operations, workbench_indexing
    started, release = threading.Event(), threading.Event()
    uploaded = _upload(wb_client, wb_subject, [('cancel.txt', b'data')])
    from tests.subject_workbench.sd06_helpers import queue_retrieval
    uploaded = queue_retrieval(wb_subject.subject_id, uploaded)
    async def slow(*args):
        started.set()
        await asyncio.to_thread(release.wait, 5)
    monkeypatch.setattr(workbench_indexing, '_run_index', slow)
    async def scenario():
        task = asyncio.create_task(workbench_indexing.run_index_job(wb_subject.subject_id, uploaded['job']['job_id']))
        assert await asyncio.to_thread(started.wait, 3)
        task.cancel()
        await asyncio.sleep(.03)
        assert not task.done()
        with pytest.raises(Exception):
            subject_operations.acquire_activity(wb_subject.subject_id, mode=subject_operations.EXCLUSIVE, kind='test-delete')
        release.set()
        with pytest.raises(asyncio.CancelledError):
            await task
    asyncio.run(scenario())
    kb = Path(wb_subject.knowledge_bases) / 'textbook-kb'
    assert uploads.reservation_for(kb) is None
    assert not subject_operations.active_lease_kinds(wb_subject.subject_id)
    assert workbench_jobs.read_job(wb_subject.subject_id, uploaded['job']['job_id'])['status'] == 'interrupted'


def test_active_job_sorts_before_newer_completed_history(wb_client, wb_subject, no_worker):
    from deeptutor.subjects.workbench_contracts import new_revision
    first = _upload(wb_client, wb_subject, [('live.txt', b'data')])
    job_id = first['job']['job_id']
    record = workbench_jobs.read_job(wb_subject.subject_id, job_id)
    extra = {**record, 'job_id': 'swj_' + str(uuid.uuid4()), 'revision': new_revision('jrev_'),
             'created_at':'2099-01-01T00:00:00Z','status':'completed'}
    workbench_jobs.job_path(wb_subject.subject_id, extra['job_id']).write_text(json.dumps(extra))
    result = wb_client.get(f'/api/v1/subjects/{wb_subject.subject_id}/jobs?limit=1&active_first=true')
    assert result.status_code == 200
    assert result.json()['items'][0]['job_id'] == job_id


def test_repaired_external_source_updates_material_revision(wb_client, wb_subject):
    _legacy(wb_subject)
    page = _listing(wb_client, wb_subject)
    row = next(item for item in page['items'] if item['filename'] == 'same.pdf')
    revision = material_catalog.initialize_if_missing(wb_subject.subject_id, expected_revision=page['revision'])
    original = Path(wb_subject.materials) / 'textbook/same.pdf'
    original.write_bytes(b'new authoritative source explicitly approved in preview')
    before = material_repair.preview(wb_subject.subject_id, expected_revision=revision)
    material_repair.repair(wb_subject.subject_id, expected_revision=revision,
        preview_revision=before['preview_revision'],action='sync_raw_from_materials',request_id=str(uuid.uuid4()))
    updated = material_catalog.find_material(wb_subject.subject_id, row['material_id'])[0]
    assert updated['sha256'] == hashlib.sha256(original.read_bytes()).hexdigest()
    assert updated['revision'] != row['revision']


def test_index_progress_does_not_conflict_with_material_confirmation(wb_client, wb_subject, no_worker):
    result = _upload(wb_client, wb_subject, [('confirmed.txt', b'data')])
    material_catalog.mark_job_state(wb_subject.subject_id, job_id=result['job']['job_id'], kb_name='textbook-kb', state='indexed')
    assert _listing(wb_client, wb_subject)['revision'] == result['catalog_revision']
    uploads.reset_registry_for_tests()
    deleted = _delete(wb_client, wb_subject, result['materials'][0], result['catalog_revision'])
    assert deleted.status_code == 200, deleted.text
