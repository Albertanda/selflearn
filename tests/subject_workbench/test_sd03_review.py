"""Coordinator SD03 regressions for immutable cache publication and routing."""
from __future__ import annotations

import asyncio
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from deeptutor.services.parsing import cache
from deeptutor.subjects import document_recognition, json_store, material_reader, source_preparation
from tests.subject_workbench.test_sd03_reuse import _facts, _pdf, _projection, _record


def _artifact(root: Path, text: str):
    root.mkdir(parents=True)
    (root / 'lesson.md').write_text(text)
    (root / 'lesson_content_list.json').write_text(json.dumps([{'type':'text','text':text,'page_idx':0}]))
    cache.write_manifest(root, {'signature':'sig', 'source_hash':'abcd', 'engine':'text_only'})
    return SimpleNamespace(workdir=root, source_hash='abcd', parser_signature='sig')


def test_publication_failure_keeps_shared_old_cache(tmp_path, monkeypatch):
    root = tmp_path / 'cache'
    original = cache.signature_dir(root, 'abcd', 'sig')
    _artifact(original, 'OLD')
    fresh = _artifact(tmp_path / 'fresh', 'NEW')
    monkeypatch.setattr(json_store, 'atomic_write_object', lambda *a, **k: (_ for _ in ()).throw(OSError('disk failure')))
    with pytest.raises(OSError):
        cache.publish_generation(root, fresh)
    assert cache.lookup(root, 'abcd', 'sig') == original
    assert cache.load_ir(original)[0] == 'OLD'


def test_successful_replacement_preserves_old_generation_and_selects_new(tmp_path):
    root = tmp_path / 'cache'
    original = cache.signature_dir(root, 'abcd', 'sig')
    _artifact(original, 'OLD')
    selected = cache.publish_generation(root, _artifact(tmp_path / 'fresh', 'NEW'))
    assert selected != original
    assert cache.lookup(root, 'abcd', 'sig') == selected
    assert cache.load_ir(original)[0] == 'OLD'
    assert cache.load_ir(selected)[0] == 'NEW'
    assert material_reader._parse_candidates(root, 'abcd') == [selected]


def test_incomplete_or_unknown_evidence_requires_action(tmp_path):
    path = _pdf(tmp_path / 'unknown.pdf')
    projection = _projection()
    projection['coverage'] = {'total':None, 'complete':False}
    value = material_reader.recognition_reuse_decision('s', _record(path), projection, source_facts=[])
    assert value['action'] == 'reparse' and not value['can_reuse']
    projection['coverage'] = {'total':3, 'complete':False}
    assert material_reader.recognition_reuse_decision('s', _record(path), projection, source_facts=_facts(path))['action'] == 'reparse'


def test_warning_page_is_not_reported_as_healthy(tmp_path):
    path = _pdf(tmp_path / 'warning.pdf')
    projection = _projection()
    projection['quality_pages'][1].update(status='warning', reason='symbol_font_suspected')
    value = material_reader.recognition_reuse_decision('s', _record(path), projection, source_facts=_facts(path))
    assert value['action'] == 'pages_repair' and value['problem_pages'] == [2]


def test_explicit_page_parse_never_uses_full_document_cache(tmp_path, monkeypatch):
    path = _pdf(tmp_path / 'whole.pdf')
    monkeypatch.setattr(document_recognition, '_validate_request_for_source', lambda *a: None)
    monkeypatch.setattr(document_recognition, '_cancel_check', lambda *a: None)
    monkeypatch.setattr(document_recognition, '_cached_ir', lambda *a: pytest.fail('full cache consulted for selected pages'))
    seen = []
    def parse_into(self, source, target, **kwargs):
        import pymupdf
        with pymupdf.open(source) as pdf:
            seen.append(pdf.page_count)
            assert 'visible page 2' in pdf[0].get_text()
        return SimpleNamespace(markdown='PAGE TWO', blocks=[], asset_dir=None, workdir=target)
    monkeypatch.setattr(document_recognition.ParseService, 'parse_into', parse_into)
    value = document_recognition._parse_once('s','j', {'engine_request':{'engine':'text_only'},'scope':'pages','pages':[2]}, {}, path, tmp_path)
    assert seen == [1] and value['local_to_original'] == {1:2}


def test_explicit_full_parse_rejects_partial_green_cache(tmp_path, monkeypatch):
    path = _pdf(tmp_path / 'partial.pdf', 3)
    root = tmp_path / 'cache'
    signature = 'sig'
    target = cache.signature_dir(root, cache.source_hash_from_path(path), signature)
    _artifact(target, 'visible page 1')
    monkeypatch.setattr(document_recognition, '_cache_root', lambda: root)
    assert document_recognition._cached_ir({'parser_signature':signature}, path) is None


def test_upload_worker_routes_selected_engine_and_executes_one_repair(
    wb_client, wb_subject, wb_runtime, no_worker, tmp_path, monkeypatch, visual_catalog
):
    from deeptutor.subjects import source_ocr, workbench_indexing, workbench_jobs
    from tests.subject_workbench.test_doc_recognition import _text_only_settings
    from tests.subject_workbench.test_sd03_upload import _mineru_local_settings, _upload

    _text_only_settings()
    body = _pdf(tmp_path / 'lesson.pdf', 2).read_bytes()
    first, first_row = _upload(wb_client, wb_subject.subject_id, 'lesson.pdf', body, auto=False)
    asyncio.run(workbench_indexing.run_index_job(wb_subject.subject_id, first['job']['job_id']))
    assert material_reader.source_blocks(wb_subject.subject_id, first_row['material_id'])['actual_engine'] == 'text_only'
    assert wb_client.delete('/api/v1/subjects/' + wb_subject.subject_id).status_code == 200
    made = wb_client.post('/api/v1/subjects', data={'name':'SD03 history','term':'2026'}).json()['subject']
    sid = made['id']
    calls = _mineru_local_settings(tmp_path, monkeypatch)
    monkeypatch.setattr(source_ocr, 'current_ocr_identity', lambda: 'frozen-vision')
    sent = []
    async def ocr(path, page_index, **kwargs):
        sent.append(page_index + 1)
        return {'status':'needs_review','artifact_sha256':'b'*64,
                'usage':{'actual_input_tokens':2,'actual_output_tokens':3,'usage_source':'provider_reported'}}
    monkeypatch.setattr(source_ocr, 'ensure_pdf_page_ocr', ocr)
    uploaded, row = _upload(wb_client, sid, 'lesson.pdf', body, auto=True)
    asyncio.run(workbench_indexing.run_index_job(sid, uploaded['job']['job_id']))
    parent = workbench_jobs.read_job(sid, uploaded['job']['job_id'])
    assert len(calls) == 1
    assert sent == [2]
    assert parent['metadata']['auto_repair']['status'] == 'completed'
    assert parent['metadata']['auto_repair']['succeeded'] == 1
    asyncio.run(workbench_indexing.run_index_job(sid, uploaded['job']['job_id']))
    assert len(calls) == 1 and sent == [2]


@pytest.fixture
def visual_catalog(request):
    return request.getfixturevalue('_visual_catalog_fixture')


from tests.subject_workbench.test_doc_visual import visual_catalog as _visual_catalog_fixture


def test_current_image_only_gap_repairs_page_instead_of_repeating_native_parser(tmp_path):
    import io

    from PIL import Image
    import pymupdf

    path = tmp_path / 'diagram.pdf'
    image = io.BytesIO()
    Image.new('RGB',(40,40),(60,80,120)).save(image,format='PNG')
    with pymupdf.open() as pdf:
        pdf.new_page().insert_text((72,72),'Lesson')
        page = pdf.new_page()
        page.insert_image(page.rect,stream=image.getvalue())
        pdf.save(path)
    projection = _projection(total=2, pages=(1,), complete=False, problem=[2])
    projection['quality_pages'][1].update(status='unreadable',reason='no_text_visual')
    value = material_reader.recognition_reuse_decision('s', _record(path), projection, source_facts=_facts(path))
    assert value['action'] == 'pages_repair' and value['requires_actions']
    assert value['problem_pages'] == [2] and not value['requires_reparse']


def test_corrupt_ready_cache_is_repaired_without_deleting_old_bytes(wb_client, wb_subject, no_worker, tmp_path):
    from deeptutor.services.parsing.engines.text_only.engine import TextOnlyParser
    from tests.subject_workbench.test_doc_recognition import _text_only_settings
    from tests.subject_workbench.test_sd03_upload import _upload

    _text_only_settings()
    source = _pdf(tmp_path / 'lesson.pdf', 2)
    _, row = _upload(wb_client, wb_subject.subject_id, 'lesson.pdf', source.read_bytes(), auto=False)
    sid, mid = wb_subject.subject_id, row['material_id']
    assert asyncio.run(source_preparation.prepare_materials(sid,[mid],operation='upload'))['prepared'] == 1
    root = source_preparation.ParseService()._cache_root()
    sig = TextOnlyParser().signature({}).hash()
    original = cache.lookup(root,cache.source_hash_from_path(source),sig)
    md = next(original.rglob('*.md'))
    md.write_bytes(b'\xff\xfe broken')
    assert document_recognition._cached_ir({'parser_signature':sig},source) is None
    prepared = asyncio.run(source_preparation.prepare_materials(sid,[mid],operation='upload'))
    assert prepared['prepared'] == 1
    assert md.read_bytes() == b'\xff\xfe broken'
    assert cache.lookup(root,cache.source_hash_from_path(source),sig) != original
    assert material_reader.source_blocks(sid,mid)['status'] == 'available'


def test_same_source_in_two_subjects_parses_once(wb_client, wb_subject, no_worker, tmp_path, monkeypatch):
    import time

    from deeptutor.services.parsing.engines.text_only.engine import TextOnlyParser
    from tests.subject_workbench.test_doc_recognition import _text_only_settings
    from tests.subject_workbench.test_sd03_upload import _upload

    _text_only_settings()
    body = _pdf(tmp_path / 'concurrent.pdf',2).read_bytes()
    _, first = _upload(wb_client, wb_subject.subject_id, 'same.pdf', body, auto=False)
    sid2 = wb_client.post('/api/v1/subjects',data={'name':'SD03 other','term':'2026'}).json()['subject']['id']
    _, second = _upload(wb_client, sid2, 'same.pdf', body, auto=False)
    original = TextOnlyParser.parse
    calls = []
    def parse(self, *args, **kwargs):
        calls.append(1)
        time.sleep(.05)
        return original(self,*args,**kwargs)
    monkeypatch.setattr(TextOnlyParser,'parse',parse)
    async def both():
        return await asyncio.gather(
            source_preparation.prepare_materials(wb_subject.subject_id,[first['material_id']],operation='upload'),
            source_preparation.prepare_materials(sid2,[second['material_id']],operation='upload'))
    results = asyncio.run(both())
    assert all(row['prepared'] == 1 for row in results)
    assert len(calls) == 1


def test_saved_manual_text_prevents_preparation_after_engine_switch(wb_client, wb_subject, no_worker, tmp_path, monkeypatch):
    import uuid

    from deeptutor.subjects import material_text, store, uploads, workbench_jobs
    from tests.subject_workbench.test_doc_recognition import _text_only_settings
    from tests.subject_workbench.test_doc_state import _material_record
    from tests.subject_workbench.test_sd03_upload import _mineru_local_settings, _upload

    _text_only_settings()
    _, row = _upload(wb_client, wb_subject.subject_id, 'manual.pdf', _pdf(tmp_path / 'manual.pdf',2).read_bytes(), auto=False)
    sid, mid = wb_subject.subject_id, row['material_id']
    asyncio.run(source_preparation.prepare_materials(sid,[mid],operation='upload'))
    # End the queued parent to permit an explicit user edit through its API.
    for job in workbench_jobs.list_job_records(sid):
        if job['status'] == 'queued':
            workbench_jobs.complete_job(sid,job['job_id'],status='cancelled',phase='cancelled')
    uploads.clear_reservation(store.subject_kb_base_dir(sid) / 'textbook-kb')
    before = material_text.resolve_material_text(sid,mid)
    record = _material_record(wb_subject,mid)
    saved = wb_client.put(f'/api/v1/subjects/{sid}/materials/{mid}/text-revisions',json={
        'request_id':str(uuid.uuid4()),'expected_material_revision':record['revision'],
        'base_signature':before['effective_text_signature'], 'expected_text_revision':before['text_revision'],
        'blocks':[{'source_block_id':block['source_block_id'],'text':block['text'] + ' EDITED'} for block in before['blocks']]})
    assert saved.status_code == 200, saved.text
    pointer_before = material_text.read_state(sid)
    calls = _mineru_local_settings(tmp_path,monkeypatch)
    prepared = asyncio.run(source_preparation.prepare_materials(sid,[mid],operation='upload'))
    assert prepared['prepared'] == 1 and not calls
    assert material_text.read_state(sid) == pointer_before
    assert material_reader.recognition_reuse_decision(sid, record)['reason_code'] == 'manual_text_protected'
