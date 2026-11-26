"""Independent SUB-R2 acceptance: versioned export, replay, races and budgets."""
from __future__ import annotations

import asyncio
import json
from pathlib import Path
from types import SimpleNamespace
import uuid

import pytest

from deeptutor.subjects import lecture_cleaning as cleaning, lectures, lecture_imports, workbench_indexing, workbench_jobs
from deeptutor.subjects.workbench_errors import WorkbenchError
from tests.subject_workbench.test_lecture_exam_export import _lecture, _preview, _import, _stub_detector


def _save(client, subject, lecture, preview, text):
    row = client.get(f'/api/v1/subjects/{subject.subject_id}/lectures/{lecture["lecture_id"]}').json()['lecture']
    response = client.post(f'/api/v1/subjects/{subject.subject_id}/lectures/{lecture["lecture_id"]}/clean-revisions', json={
        'request_id': str(uuid.uuid4()), 'expected_revision': row['revision'],
        'base_clean_revision': preview['clean_revision'], 'selected_block_ids': preview['selected_block_ids'], 'edited_text': text})
    assert response.status_code == 201, response.text
    return response.json()


def test_export_does_not_publish_a_later_unimported_draft(wb_client, wb_subject, no_worker):
    lecture = _lecture(wb_client, wb_subject)
    preview = _preview(wb_client, wb_subject, lecture)
    _import(wb_client, wb_subject, lecture, preview)
    saved = _save(wb_client, wb_subject, lecture, preview, '尚未确认导入的新草稿 DRAFT_ONLY_9F。')
    projection, files = lectures.export_projection(wb_subject.subject_id)
    assert projection['lectures'][0]['clean_version']['revision'] == preview['clean_revision']
    assert all(saved['clean_revision'] not in name for _, name in files)


def test_export_keeps_import_source_after_raw_edit(wb_client, wb_subject, no_worker):
    lecture = _lecture(wb_client, wb_subject)
    preview = _preview(wb_client, wb_subject, lecture)
    _import(wb_client, wb_subject, lecture, preview)
    row = lectures.get_lecture_detail(wb_subject.subject_id, lecture['lecture_id'])['lecture']
    lectures.edit_raw(wb_subject.subject_id, lecture['lecture_id'], text='新原文。', expected_revision=row['revision'], request_id=str(uuid.uuid4()))
    projection, files = lectures.export_projection(wb_subject.subject_id)
    assert projection['lectures'][0]['clean_version']['revision'] == preview['clean_revision']
    assert any(lecture['raw_revision'] in name for _, name in files)


def test_import_replay_succeeds_even_after_new_draft(wb_client, wb_subject, no_worker):
    lecture = _lecture(wb_client, wb_subject)
    preview = _preview(wb_client, wb_subject, lecture)
    row = lectures.get_lecture_detail(wb_subject.subject_id, lecture['lecture_id'])['lecture']
    body = dict(request_id=str(uuid.uuid4()), expected_revision=row['revision'], raw_revision=row['raw_revision'], clean_revision=preview['clean_revision'], confirm_teaching_content=True)
    url = f'/api/v1/subjects/{wb_subject.subject_id}/lectures/{lecture["lecture_id"]}/imports'
    first = wb_client.post(url, json=body)
    assert first.status_code == 202, first.text
    _save(wb_client, wb_subject, lecture, preview, '尚未导入的修订。')
    replay = wb_client.post(url, json=body)
    assert replay.status_code == 202, replay.text
    assert replay.json()['duplicate'] is True
    assert replay.json()['material']['material_id'] == first.json()['material']['material_id']
    changed = wb_client.post(url, json={**body, 'clean_revision': 'lclean_' + 'a'*24})
    assert changed.status_code == 409


def test_import_revalidates_lecture_inside_commit(wb_client, wb_subject, no_worker, monkeypatch):
    lecture = _lecture(wb_client, wb_subject)
    preview = _preview(wb_client, wb_subject, lecture)
    row = lectures.get_lecture_detail(wb_subject.subject_id, lecture['lecture_id'])['lecture']
    original_queue = workbench_indexing.queue_job
    def queue_then_edit(*args, **kwargs):
        result = original_queue(*args, **kwargs)
        lectures.edit_raw(wb_subject.subject_id, lecture['lecture_id'], text='并发修改后的原文。', expected_revision=row['revision'], request_id=str(uuid.uuid4()))
        return result
    monkeypatch.setattr(workbench_indexing, 'queue_job', queue_then_edit)
    response = wb_client.post(f'/api/v1/subjects/{wb_subject.subject_id}/lectures/{lecture["lecture_id"]}/imports', json={
        'request_id':str(uuid.uuid4()), 'expected_revision':row['revision'], 'raw_revision':row['raw_revision'], 'clean_revision':preview['clean_revision'], 'confirm_teaching_content':True})
    assert response.status_code == 409, response.text
    assert not list((Path(wb_subject.materials)/'lecture_notes').glob('*.txt'))


def test_raw_read_roundtrip_preserves_whitespace_and_formula_layout(wb_client, wb_subject):
    text = '  老师：公式如下。\n\n    x = 1 + 2\n\t条件成立。  \n\n'
    lecture = _lecture(wb_client, wb_subject, text=text)
    result = wb_client.get(f'/api/v1/subjects/{wb_subject.subject_id}/lectures/{lecture["lecture_id"]}/text', params={'view':'raw'}).json()
    assert ''.join(block['text'] for block in result['blocks']) == text


def test_raw_edit_aba_does_not_reuse_an_old_revision(wb_client, wb_subject):
    lecture = _lecture(wb_client, wb_subject, text='原文 A。')
    changed = lectures.edit_raw(wb_subject.subject_id, lecture['lecture_id'], text='原文 B。', expected_revision=lecture['revision'], request_id=str(uuid.uuid4()))
    reverted = lectures.edit_raw(wb_subject.subject_id, lecture['lecture_id'], text='原文 A。', expected_revision=changed['revision'], request_id=str(uuid.uuid4()))
    assert reverted['raw_revision'] != lecture['raw_revision']


def test_edited_clean_exam_detection_uses_edited_body(wb_client, wb_subject, monkeypatch):
    lecture = _lecture(wb_client, wb_subject)
    preview = _preview(wb_client, wb_subject, lecture)
    saved = _save(wb_client, wb_subject, lecture, preview, '人工纠正：考试范围改为贝叶斯定理。')
    captured=[]
    async def detect(text, **kwargs):
        captured.append(text)
        return dict(version='test', points=[dict(content='贝叶斯定理', level='explicit', evidence='考试范围改为贝叶斯定理', kp='')], raw='', warnings=[])
    monkeypatch.setattr('deeptutor.subjects.exam_detection.detect_points',detect)
    result = wb_client.post(f'/api/v1/subjects/{wb_subject.subject_id}/exam-points/detect', data={
        'transcript':'ignored', 'lecture_id':lecture['lecture_id'], 'raw_revision':lecture['raw_revision'],
        'clean_revision':saved['clean_revision']})
    assert result.status_code == 200, result.text
    assert captured == ['人工纠正：考试范围改为贝叶斯定理。']
    assert result.json()['stored'][0]['source_refs'][0]['time_range'] is None


def test_detection_rechecks_versions_after_model_returns(wb_client, wb_subject, monkeypatch):
    lecture = _lecture(wb_client, wb_subject)
    preview = _preview(wb_client, wb_subject, lecture)
    async def detect(text, **kwargs):
        row = lectures.get_lecture_detail(wb_subject.subject_id, lecture['lecture_id'])['lecture']
        lectures.edit_raw(wb_subject.subject_id, lecture['lecture_id'], text='变更后的课堂。', expected_revision=row['revision'], request_id=str(uuid.uuid4()))
        return dict(version='test', points=[dict(content='条件概率', level='explicit', evidence='这个必考', kp='')], raw='', warnings=[])
    monkeypatch.setattr('deeptutor.subjects.exam_detection.detect_points',detect)
    result = wb_client.post(f'/api/v1/subjects/{wb_subject.subject_id}/exam-points/detect', data={
        'transcript':'ignored','lecture_id':lecture['lecture_id'], 'raw_revision':lecture['raw_revision'], 'clean_revision':preview['clean_revision']})
    assert result.status_code == 409, result.text
    from deeptutor.subjects import exam_points
    assert exam_points.load(wb_subject.subject_id) == []


def test_model_context_and_output_caps_are_respected(monkeypatch):
    from deeptutor.services.llm.config import LLMConfig
    cfg = LLMConfig(model='small', api_key='fixture', context_window=8192, max_tokens=2048, max_output_tokens=2048)
    monkeypatch.setattr('deeptutor.services.llm.config.get_llm_config', lambda:cfg)
    captured=[]
    async def complete(**kwargs):
        captured.append(kwargs)
        blocks=json.loads(kwargs['prompt'].split('DECIDE_BLOCKS_JSON:\n')[1])
        return SimpleNamespace(content=json.dumps({'decisions':[dict(block_id=b['id'],decision='keep',reason='teaching',speaker_hint='teacher') for b in blocks]}),finish_reason='stop',usage={})
    monkeypatch.setattr('deeptutor.services.llm.factory.complete_response',complete)
    blocks=cleaning.build_blocks('\n'.join('这是一段课程内容'*50 for _ in range(10)), 'lraw_test')
    # The planner used by jobs must include the actual serialized prompt, model
    # context and provider output limit; counting only source characters fails.
    windows, cap, budget = cleaning.plan_for_model(blocks, cleaning.model_identity())
    for window in windows:
        asyncio.run(cleaning._request_window(window,max_tokens=cap))
    assert len(captured)>1
    assert cap<=2048
    assert budget<=262144
    assert all(len((x['prompt']+x['system_prompt']).encode('utf-8'))+256+x['max_tokens']<=8192 for x in captured)


def test_explicit_reclean_calls_model_and_keeps_prior_preview_immutable(wb_client, wb_subject, monkeypatch):
    from tests.subject_workbench.test_clean_jobs import _fake_worker, _record_schedule
    lecture = _lecture(wb_client, wb_subject)
    _record_schedule(monkeypatch)
    calls = _fake_worker(monkeypatch)
    url = f'/api/v1/subjects/{wb_subject.subject_id}/lectures/{lecture["lecture_id"]}/clean-jobs'
    body = dict(request_id=str(uuid.uuid4()),expected_revision=lecture['revision'],raw_revision=lecture['raw_revision'])
    first = wb_client.post(url,json=body).json()['job']
    asyncio.run(cleaning.run_clean_job(wb_subject.subject_id,first['job_id']))
    old=lectures.get_clean_preview(wb_subject.subject_id,lecture['lecture_id'])
    old_record=lectures.get_clean_record(wb_subject.subject_id,lecture['lecture_id'],old['clean_revision'])
    count=len(calls)
    current=lectures.get_lecture_detail(wb_subject.subject_id,lecture['lecture_id'])['lecture']
    body.update(request_id=str(uuid.uuid4()),expected_revision=current['revision'],force=True)
    response=wb_client.post(url,json=body)
    assert response.status_code==202,response.text
    second=response.json()['job']
    assert second['job_id']!=first['job_id']
    asyncio.run(cleaning.run_clean_job(wb_subject.subject_id,second['job_id']))
    assert len(calls)>count
    assert lectures.get_clean_preview(wb_subject.subject_id,lecture['lecture_id'])['clean_revision']!=old['clean_revision']
    assert lectures.get_clean_record(wb_subject.subject_id,lecture['lecture_id'],old['clean_revision'])==old_record
    replay=wb_client.post(url,json=body)
    assert replay.status_code==202
    assert replay.json()['job']['job_id']==second['job_id']


def test_changed_default_model_does_not_mix_cached_and_new_decisions(wb_client, wb_subject, monkeypatch):
    from tests.subject_workbench.test_clean_jobs import _fake_worker, _record_schedule
    lecture=_lecture(wb_client,wb_subject)
    _record_schedule(monkeypatch)
    calls=_fake_worker(monkeypatch)
    response=wb_client.post(f'/api/v1/subjects/{wb_subject.subject_id}/lectures/{lecture["lecture_id"]}/clean-jobs',json={
        'request_id':str(uuid.uuid4()),'expected_revision':lecture['revision'],'raw_revision':lecture['raw_revision']})
    job=response.json()['job']
    monkeypatch.setattr(cleaning,'model_identity',lambda:dict(model='different',provider='fixture',fingerprint='other'))
    asyncio.run(cleaning.run_clean_job(wb_subject.subject_id,job['job_id']))
    final=workbench_jobs.read_job(wb_subject.subject_id,job['job_id'])
    assert final['status']=='failed'
    assert not calls
    assert lectures.get_lecture_detail(wb_subject.subject_id,lecture['lecture_id'])['clean'] is None


def test_tampered_snapshot_during_model_call_cannot_publish(wb_client, wb_subject, monkeypatch):
    from tests.subject_workbench.test_clean_jobs import _fake_worker, _record_schedule
    lecture=_lecture(wb_client,wb_subject)
    _record_schedule(monkeypatch)
    async def fake(window,*,max_tokens):
        state=lectures._read_state(wb_subject.subject_id)
        row=state['lectures'][0]
        from deeptutor.subjects import store
        (store.subject_dir(wb_subject.subject_id)/row['raw_path']).write_text('损坏的原文。')
        return [dict(block_id=b['id'],decision='keep',reason='teaching',speaker_hint='teacher') for b in window['decisions']]
    monkeypatch.setattr(cleaning,'_request_window',fake)
    response=wb_client.post(f'/api/v1/subjects/{wb_subject.subject_id}/lectures/{lecture["lecture_id"]}/clean-jobs',json={
        'request_id':str(uuid.uuid4()),'expected_revision':lecture['revision'],'raw_revision':lecture['raw_revision']})
    job=response.json()['job']
    asyncio.run(cleaning.run_clean_job(wb_subject.subject_id,job['job_id']))
    assert workbench_jobs.read_job(wb_subject.subject_id,job['job_id'])['status']=='failed'
    assert lectures.get_lecture_detail(wb_subject.subject_id,lecture['lecture_id'])['clean'] is None


def test_failed_window_is_not_reported_as_unattempted(wb_client, wb_subject, monkeypatch):
    from tests.subject_workbench.test_clean_jobs import _record_schedule
    lecture=_lecture(wb_client,wb_subject)
    _record_schedule(monkeypatch)
    async def broken(window,*,max_tokens):
        raise cleaning.CleanDecisionError('malformed response')
    monkeypatch.setattr(cleaning,'_request_window',broken)
    response=wb_client.post(f'/api/v1/subjects/{wb_subject.subject_id}/lectures/{lecture["lecture_id"]}/clean-jobs',json={
        'request_id':str(uuid.uuid4()),'expected_revision':lecture['revision'],'raw_revision':lecture['raw_revision']})
    job=response.json()['job']
    asyncio.run(cleaning.run_clean_job(wb_subject.subject_id,job['job_id']))
    final=workbench_jobs.read_job(wb_subject.subject_id,job['job_id'])
    assert final['status']=='failed'
    assert final['coverage']['failed']>0
    assert final['coverage']['state']=='failed'


def test_import_receipt_failure_rolls_back_material_and_both_copies(wb_client, wb_subject, no_worker, monkeypatch):
    from deeptutor.subjects import material_catalog
    lecture=_lecture(wb_client,wb_subject)
    preview=_preview(wb_client,wb_subject,lecture)
    row=lectures.get_lecture_detail(wb_subject.subject_id,lecture['lecture_id'])['lecture']
    def broken(*args,**kwargs):
        raise OSError('injected receipt failure')
    monkeypatch.setattr(material_catalog,'remember_request',broken)
    result=wb_client.post(f'/api/v1/subjects/{wb_subject.subject_id}/lectures/{lecture["lecture_id"]}/imports',json={
        'request_id':str(uuid.uuid4()),'expected_revision':row['revision'],'raw_revision':row['raw_revision'],
        'clean_revision':preview['clean_revision'],'confirm_teaching_content':True})
    assert result.status_code==500,result.text
    catalog=material_catalog.read_catalog(wb_subject.subject_id)
    assert not any(m.get('representation')=='cleaned_transcript' for m in (catalog or {}).get('materials',[]))
    assert not list((Path(wb_subject.materials)/'lecture_notes').glob('*.txt'))
    assert not list((Path(wb_subject.knowledge_bases)/'lecture-notes-kb/raw').glob('*.txt'))


def test_reasoning_budget_exhaustion_is_not_a_provider_outage():
    from deeptutor.services.llm.exceptions import LLMReasoningBudgetExhausted
    code,message=cleaning._safe_failure(LLMReasoningBudgetExhausted('fixture reasoning exhausted'))
    assert code=='workbench_output_truncated'
    assert '推理' in message and '预算' in message


def test_duplicate_import_new_request_gets_a_durable_replay_receipt(wb_client, wb_subject, no_worker):
    lecture=_lecture(wb_client,wb_subject)
    preview=_preview(wb_client,wb_subject,lecture)
    _import(wb_client,wb_subject,lecture,preview)
    row=lectures.get_lecture_detail(wb_subject.subject_id,lecture['lecture_id'])['lecture']
    body=dict(request_id=str(uuid.uuid4()),expected_revision=row['revision'],raw_revision=row['raw_revision'],clean_revision=preview['clean_revision'],confirm_teaching_content=True)
    url=f'/api/v1/subjects/{wb_subject.subject_id}/lectures/{lecture["lecture_id"]}/imports'
    response=wb_client.post(url,json=body)
    assert response.status_code==202,response.text
    assert response.json()['duplicate'] is True
    _save(wb_client,wb_subject,lecture,preview,'尚未导入的后续草稿。')
    replay=wb_client.post(url,json=body)
    assert replay.status_code==202,replay.text
    assert replay.json()['duplicate'] is True


def test_clean_retry_does_not_multiply_factory_retries(monkeypatch):
    from deeptutor.services.llm.config import LLMConfig
    from deeptutor.services.llm import factory
    cfg=LLMConfig(model='gpt-4o-mini',api_key='sk-fixture',base_url='http://127.0.0.1:9/v1',binding='openai',provider_name='openai',max_tokens=4096)
    monkeypatch.setattr('deeptutor.services.llm.config.get_llm_config',lambda:cfg)
    monkeypatch.setattr(factory,'get_llm_config',lambda:cfg)
    attempts=[]
    class Provider:
        async def chat_with_retry(self,**kwargs):
            attempts.append(kwargs)
            assert kwargs['retry_delays']==()
            raise RuntimeError('synthetic provider outage')
    monkeypatch.setattr(factory,'get_runtime_provider',lambda _config:Provider())
    blocks=cleaning.build_blocks('老师：条件概率。','lraw_fixture')
    window=cleaning.build_window_plan(blocks)[0]
    with pytest.raises(Exception):
        asyncio.run(cleaning._request_with_retry(window,max_tokens=4096))
    assert len(attempts)==2
    assert all(item['retry_delays']==() for item in attempts)
