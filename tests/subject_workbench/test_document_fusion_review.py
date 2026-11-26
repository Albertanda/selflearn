"""Independent coordinator regressions for real DL-04 failure modes."""
import asyncio
import copy
import uuid
import pytest
from deeptutor.subjects import document_fusion as fusion, document_fusion_contracts as contracts
from deeptutor.subjects import document_fusion_jobs as jobs, document_fusion_publication as publication
from deeptutor.subjects.workbench_errors import WorkbenchError
from tests.subject_workbench.test_document_fusion_publication import _confirmed_and_built, _publish
from tests.subject_workbench.test_document_fusion_rules import _build_with_texts
from tests.subject_workbench.test_document_fusion_jobs import _create

@pytest.mark.parametrize('left,right', [('x²','x2'),('H₂O','H2O'),('1 0','10'),('$100','100'),('�=1','�=1')])
def test_unsafe_normalization_never_auto_selects(wb_client,wb_subject,no_worker,monkeypatch,left,right):
    _, result = _build_with_texts(monkeypatch,wb_client,wb_subject,[left,'same'],[right,'same'])
    assert result['units'][0]['segments'][0]['selection'] is None

def test_region_candidate_does_not_label_full_page_as_crop():
    unit={'variant_id':'pdf','material_id':'m','material_revision':'r','source_sha256':'a'*64,'unit_id':'page:1','physical_number':1,'unit_kind':'page','text':'top secret\n\nbottom text'}
    ref=fusion._ref(unit,bbox=[0,0,1,0.4])
    candidates=fusion._candidates([ref],document_id='doc',logical_unit_id='l',segment_id='s',source_by_key={('pdf','page:1'):unit})
    assert not candidates  # No regional text evidence; full-page text is not a crop.

def test_candidate_identity_changes_with_parse_version():
    ref={'variant_id':'v','material_id':'m','material_revision':'r','source_sha256':'a'*64,'unit_id':'p','physical_number':1,'unit_kind':'page'}
    data={'document_id':'d','variant_id':'v','source_unit_refs':[ref],'text':'same','method':'adopted_text','source_signature':'version1','baseline_revision':'rev1'}
    a=contracts.candidate(data,segment_id='s',logical_unit_id='l')
    b=contracts.candidate({**data,'source_signature':'version2','baseline_revision':'rev2'},segment_id='s',logical_unit_id='l')
    assert a['candidate_id'] != b['candidate_id']

def test_new_draft_does_not_revoke_current_publication(wb_client,wb_subject,no_worker):
    doc, confirmed, result=_confirmed_and_built(wb_client,wb_subject)
    published=_publish(wb_client,wb_subject,doc,result)
    state=fusion.read_fusion(wb_subject.subject_id,doc['document_id'])
    seg=state['units'][0]['segments'][0]
    fusion.update_selection(wb_subject.subject_id,doc['document_id'],request_id=str(uuid.uuid4()),expected_fusion_revision=state['fusion_revision'],expected_document_revision=state['document_revision'],expected_alignment_revision=state['alignment_revision'],logical_unit_id=seg['logical_unit_id'],segment_id=seg['segment_id'],text='new unpublished suggestion')
    assert publication.active_publication(wb_subject.subject_id,doc['document_id'])['publication_id']==published['publication']['publication_id']

def test_unconfirmed_alignment_cannot_be_bypassed_by_selection(wb_client,wb_subject,no_worker):
    doc, confirmed, result=_confirmed_and_built(wb_client,wb_subject)
    state=fusion.read_state(wb_subject.subject_id);row=state['documents'][doc['document_id']];unit=row['units'][0];seg=unit['segments'][0]
    unit['eligible']=False;unit['alignment_status']='proposed';seg['status']='proposed'
    fusion.json_store.atomic_write_object(fusion.state_path(wb_subject.subject_id),state)
    with pytest.raises(WorkbenchError):
        fusion.update_selection(wb_subject.subject_id,doc['document_id'],request_id=str(uuid.uuid4()),expected_fusion_revision=result['fusion_revision'],expected_document_revision=result['document_revision'],expected_alignment_revision=result['alignment_revision'],logical_unit_id=unit['logical_unit_id'],segment_id=seg['segment_id'],candidate_id=seg['candidates'][0]['candidate_id'])

def test_visual_command_replay_returns_same_job(wb_client,wb_subject,no_worker):
    doc,_,result=_confirmed_and_built(wb_client,wb_subject)
    kw=dict(request_id=str(uuid.uuid4()),expected_fusion_revision=result['fusion_revision'],expected_document_revision=result['document_revision'],segment_ids=[result['units'][0]['segments'][0]['segment_id']],model_ref={'profile_id':'p','model_id':'m','fingerprint':'a'*64})
    first=jobs.create_job(wb_subject.subject_id,doc['document_id'],**kw)
    assert jobs.create_job(wb_subject.subject_id,doc['document_id'],**kw)['job_id']==first['job_id']

def test_cancel_during_render_never_sends(wb_client,wb_subject,no_worker,monkeypatch):
    doc,_,result=_confirmed_and_built(wb_client,wb_subject);job=_create(wb_client,wb_subject,doc,result)
    monkeypatch.setattr(jobs,'_model_runtime',lambda _: {})
    def render(*args):
        jobs.cancel_job(wb_subject.subject_id,job['job_id']);return b'local-image','a'*64
    monkeypatch.setattr(jobs,'_render_pdf',render);monkeypatch.setattr(jobs,'_render_pptx',render)
    sent=[]
    async def vision(*args):sent.append(1);return {'text':'output'}
    asyncio.run(jobs.run_job(wb_subject.subject_id,job['job_id'],vision=vision))
    assert sent==[]

def test_changed_draft_job_never_sends(wb_client,wb_subject,no_worker,monkeypatch):
    doc,_,result=_confirmed_and_built(wb_client,wb_subject);job=_create(wb_client,wb_subject,doc,result)
    state=fusion.read_state(wb_subject.subject_id);state['documents'][doc['document_id']]['revision']='dfrev_changed'
    fusion.json_store.atomic_write_object(fusion.state_path(wb_subject.subject_id),state)
    monkeypatch.setattr(jobs,'_model_runtime',lambda _: {})
    monkeypatch.setattr(jobs,'_render_pdf',lambda *a:(b'local-image','a'*64));monkeypatch.setattr(jobs,'_render_pptx',lambda *a:(b'local-image','a'*64))
    sent=[]
    async def vision(*args):sent.append(1);return {'text':'output'}
    asyncio.run(jobs.run_job(wb_subject.subject_id,job['job_id'],vision=vision))
    assert sent==[]

def test_visual_cache_identity_includes_output_limit_and_both_source_versions():
    base={'document_id':'d','alignment_revision':'ar','source_set_digest':'s1','model_ref':{'fingerprint':'f'},'budget':{'max_single_output':1024}}
    target={'segment_id':'s','variant_id':'v','unit_id':'u','source_ref':{'source_sha256':'sha'}}
    first=jobs._cache_identity('sid',base,target,'image')
    assert first!=jobs._cache_identity('sid',{**base,'budget':{'max_single_output':4096}},target,'image')
    assert first!=jobs._cache_identity('sid',{**base,'source_set_digest':'s2'},target,'image')


def test_changed_source_during_call_is_not_attached(wb_client,wb_subject,no_worker,monkeypatch):
    doc,_,result=_confirmed_and_built(wb_client,wb_subject); job=_create(wb_client,wb_subject,doc,result)
    monkeypatch.setattr(jobs,'_model_runtime',lambda _: {})
    monkeypatch.setattr(jobs,'_render_pdf',lambda *a:(b'local-image','a'*64))
    async def vision(*args):
        state=fusion.read_state(wb_subject.subject_id)
        state['documents'][doc['document_id']]['revision']='dfrev_changed_during_call'
        fusion.json_store.atomic_write_object(fusion.state_path(wb_subject.subject_id),state)
        return {'text':'MUST NOT ATTACH','actual_input_tokens':1,'actual_output_tokens':3}
    completed=asyncio.run(jobs.run_job(wb_subject.subject_id,job['job_id'],vision=vision))
    assert completed['result']['candidates_added']==0
    current=fusion.read_fusion(wb_subject.subject_id,doc['document_id'])
    assert all(c['text']!='MUST NOT ATTACH' for u in current['units'] for s in u['segments'] for c in s['candidates'])


def test_truncated_output_is_not_cached_or_added(wb_client,wb_subject,no_worker,monkeypatch):
    doc,_,result=_confirmed_and_built(wb_client,wb_subject);job=_create(wb_client,wb_subject,doc,result)
    monkeypatch.setattr(jobs,'_model_runtime',lambda _: {})
    monkeypatch.setattr(jobs,'_render_pdf',lambda *a:(b'local-image','a'*64))
    monkeypatch.setattr(jobs,'_render_pptx',lambda *a:None)
    async def vision(*args):return {'text':'unfinished equation','truncated':True,'actual_input_tokens':1,'actual_output_tokens':2}
    completed=asyncio.run(jobs.run_job(wb_subject.subject_id,job['job_id'],vision=vision))
    assert completed['result']['candidates_added']==0
    assert completed['targets'][0]['diagnostic_code']=='output_truncated'


def test_rebuild_with_stale_draft_version_does_not_erase_human_choice(wb_client,wb_subject,no_worker):
    doc,confirmed,result=_confirmed_and_built(wb_client,wb_subject)
    seg=result['units'][0]['segments'][0]
    fusion.update_selection(wb_subject.subject_id,doc['document_id'],request_id=str(uuid.uuid4()),expected_fusion_revision=result['fusion_revision'],expected_document_revision=result['document_revision'],expected_alignment_revision=result['alignment_revision'],logical_unit_id=seg['logical_unit_id'],segment_id=seg['segment_id'],text='HUMAN MUST STAY')
    with pytest.raises(WorkbenchError):
        fusion.build_candidates(wb_subject.subject_id,doc['document_id'],request_id=str(uuid.uuid4()),expected_revision=confirmed['document']['collection_revision'],expected_document_revision=result['document_revision'],expected_alignment_revision=result['alignment_revision'],expected_fusion_revision=result['fusion_revision'])
    assert fusion.read_fusion(wb_subject.subject_id,doc['document_id'])['units'][0]['segments'][0]['selection']['text']=='HUMAN MUST STAY'


def test_visual_source_images_can_be_read_without_reinvoking_model(wb_client,wb_subject,no_worker,monkeypatch):
    import hashlib
    doc,_,result=_confirmed_and_built(wb_client,wb_subject);job=_create(wb_client,wb_subject,doc,result)
    pixels=b'known-original-pixels';sha=hashlib.sha256(pixels).hexdigest()
    monkeypatch.setattr(jobs,'_model_runtime',lambda _: {})
    monkeypatch.setattr(jobs,'_render_pdf',lambda *a:(pixels,sha));monkeypatch.setattr(jobs,'_render_pptx',lambda *a:None)
    async def vision(*args):return {'text':'read only original','actual_input_tokens':1,'actual_output_tokens':3}
    completed=asyncio.run(jobs.run_job(wb_subject.subject_id,job['job_id'],vision=vision))
    target=completed['targets'][0]
    response=wb_client.get(f'/api/v1/subjects/{wb_subject.subject_id}/document-fusion-jobs/{job["job_id"]}/targets/{target["target_id"]}/image')
    assert response.status_code==200 and response.content==pixels
    assert wb_client.get(f'/api/v1/subjects/{wb_subject.subject_id}/document-fusion-jobs/{job["job_id"]}/targets/unknown/image').status_code in (400,404,409)


def test_effective_document_has_one_index_choice(wb_client,wb_subject,no_worker):
    doc,_,result=_confirmed_and_built(wb_client,wb_subject)
    published=_publish(wb_client,wb_subject,doc,result);mid=published['publication']['effective_material_id']
    choices=wb_client.get(f'/api/v1/subjects/{wb_subject.subject_id}/index-build-choices').json()['items']
    assert len([row for row in choices if row.get('build_material_id')==mid])==1


def test_partial_fusion_requires_separate_index_consent(wb_client,wb_subject,no_worker,monkeypatch):
    from deeptutor.subjects import lecture_projection, material_catalog
    doc,result=_build_with_texts(monkeypatch,wb_client,wb_subject,['same','PDF only'],['same',''])
    published=_publish(wb_client,wb_subject,doc,result,accept_partial=True)
    mid=published['publication']['effective_material_id']
    choices=lecture_projection.choices(wb_subject.subject_id)
    choice=next(row for row in choices if row.get('build_material_id')==mid)
    assert choice['requires_partial_ack'] is True
    records=material_catalog.effective_materials(wb_subject.subject_id)[0]
    with pytest.raises(WorkbenchError):
        lecture_projection.require_signal_indexable(wb_subject.subject_id,records,material_ids=[mid])
    lecture_projection.require_signal_indexable(wb_subject.subject_id,records,material_ids=[mid],allow_partial_material_ids=[mid])

def test_actual_learning_worker_publishes_the_frozen_fused_source(wb_client, wb_subject, no_worker, monkeypatch):
    from deeptutor.subjects import study_index
    from tests.subject_workbench.test_text1_study import _build
    from tests.subject_workbench.test_document_fusion_publication import _publish
    doc, _, result = _confirmed_and_built(wb_client, wb_subject)
    unit = result['units'][0]
    result = fusion.update_selection(wb_subject.subject_id, doc['document_id'],
        request_id=str(uuid.uuid4()), expected_fusion_revision=result['fusion_revision'],
        expected_document_revision=result['document_revision'], expected_alignment_revision=result['alignment_revision'],
        logical_unit_id=unit['logical_unit_id'], segment_id=unit['segments'][0]['segment_id'],
        text='知识点：条件概率\n\n例1 已知 P(A)=0.5，P(A∩B)=0.2，求 P(B|A)。')
    published = _publish(wb_client, wb_subject, doc, result)
    effective = published['publication']['effective_material_id']
    _, job = _build(wb_subject, monkeypatch, [effective])
    assert job['status'] == 'completed', job.get('error')
    index = study_index.read_index(wb_subject.subject_id)
    assert [row['material_id'] for row in index['source_set']] == [effective]
    assert index['source_set'][0]['document_fusion_publication_id'] == published['publication']['publication_id']
    assert any(row['name'] == '条件概率' for row in index['concepts'])
    assert len(index['questions']) == 1
    assert index['anchors'] and all(row['material_id'] == effective for row in index['anchors'])

def test_learning_worker_rejects_changed_fusion_before_model_call(wb_client, wb_subject, no_worker, monkeypatch):
    from deeptutor.subjects import material_catalog, study_extract, study_index, workbench_jobs
    from tests.subject_workbench.test_text1_study import _fake_model
    from tests.subject_workbench.test_document_pair_index_selection import _save_text
    from tests.subject_workbench.test_document_fusion_publication import _publish
    doc, _, result = _confirmed_and_built(wb_client, wb_subject)
    published = _publish(wb_client, wb_subject, doc, result)
    effective = published['publication']['effective_material_id']
    _fake_model(monkeypatch)
    job = study_index.create_build_job(wb_subject.subject_id, material_ids=[effective],
        expected_revision=study_index.get_status(wb_subject.subject_id)['revision'],
        request_id=str(uuid.uuid4()), background_tasks=None)['job']
    variant = next(row for row in doc['variants'] if row['format'] == 'pptx')
    record = material_catalog.find_material(wb_subject.subject_id, variant['material_id'])[0]
    _save_text(wb_subject, record, 'changed source after queueing')
    calls = []
    async def no_send(*args, **kwargs):
        calls.append(1)
        raise AssertionError('must validate the frozen source before inference')
    monkeypatch.setattr(study_extract, '_request_window', no_send)
    asyncio.run(study_index.run_study_job(wb_subject.subject_id, job['job_id']))
    stored = workbench_jobs.read_job(wb_subject.subject_id, job['job_id'])
    assert stored['status'] == 'failed'
    assert stored['error']['code'] == 'workbench_source_changed'
    assert calls == []

def test_large_fusion_receipts_compact_and_replay_exactly():
    import json
    doc = {'requests': {}}
    payload = {'units': [{'text': '原始公式 $u_{tt}=u_{xx}$ 与初值条件。' * 100} for _ in range(80)], 'revision': 'r1'}
    fusion._remember(doc, 'request-one', 'digest-one', payload)
    state = {'documents': {'doc': doc}}
    assert len(json.dumps(doc)) < len(json.dumps(payload)) // 8
    assert fusion._prior(state, 'doc', 'request-one', 'digest-one') == payload
    doc['requests']['legacy'] = {'digest': 'old', 'result': {'revision': 'old'}, 'at': ''}
    assert fusion._prior(state, 'doc', 'legacy', 'old') == {'revision': 'old'}
    fusion._remember(doc, 'request-two', 'digest-two', {'revision': 'r2'})
    assert 'result' not in doc['requests']['legacy']
    assert fusion._prior(state, 'doc', 'legacy', 'old') == {'revision': 'old'}
    assert fusion._prior(state, 'doc', 'request-one', 'digest-one') == payload
    doc['requests']['request-one']['result_zlib'] = 'corrupt'
    with pytest.raises(WorkbenchError):
        fusion._prior(state, 'doc', 'request-one', 'digest-one')
