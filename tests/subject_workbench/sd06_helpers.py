"""Explicit user intent for historical index tests, after prepare-only uploads.

These helpers never run from application code or auto-use fixtures. A test must
call them at the point representing the user's Build index action.
"""
from __future__ import annotations

import asyncio
import uuid


def queue_retrieval(subject_id, payload, *, kb_name=None):
    from deeptutor.subjects import (
        material_catalog,
        material_mutations,
        workbench_indexing,
        workbench_jobs,
    )
    class Deferred:
        def add_task(self,*args,**kwargs): pass
    payload=dict(payload)
    before=payload.get('job')
    if before:
        job=workbench_jobs.read_job(subject_id,before['job_id'])
        kb_name=kb_name or job['kb_name']
        if job['kind']=='document_prepare' and job['status']=='queued':
            asyncio.run(workbench_indexing.run_index_job(subject_id,job['job_id']))
    kb_name=kb_name or (payload.get('materials') or [{}])[0].get('kb_name') or payload.get('kb_name') or 'textbook-kb'
    request_id=str(uuid.uuid4())
    metadata = {k:job['metadata'][k] for k in ('lecture_id','clean_revision','raw_revision') if before and k in job['metadata']} if before else None
    job=material_mutations._queue_rebuild(subject_id,kb_name=kb_name,request_id=request_id,
        request_digest=material_catalog.request_digest('explicit_test_build',{'request':request_id}),background_tasks=Deferred(),metadata=metadata)
    return {**payload,'job':job,'catalog_revision':material_catalog.effective_materials(subject_id)[1]}


def capture_preparations(monkeypatch, recorder):
    """Keep the legacy C07 storage/lease tests' controlled pending worker.

    This intercepts the new preparation scheduler; index workers are never
    scheduled by an upload. Explicit reservation release also ends its captured
    job, as the old tests' fake background task did before durable jobs existed.
    """
    from deeptutor.subjects import uploads, workbench_indexing, workbench_jobs
    real_runner = workbench_indexing.run_index_job
    async def capture(sid, jid):
        job=workbench_jobs.read_job(sid,jid)
        assert job['kind']=='document_prepare'
        await recorder(uploads.kb_paths(sid,job['kb_name'],create=False)[0],job['task_id'],real_runner,sid,jid)
    monkeypatch.setattr(workbench_indexing,'run_index_job',capture)
    original=uploads.clear_reservation
    def release(kb_dir,*args,**kwargs):
        from pathlib import Path
        path=Path(kb_dir)
        result=original(kb_dir,*args,**kwargs)
        task_id=kwargs.get('task_id')
        sid=path.parent.parent.name
        for job in workbench_jobs.list_job_records(sid):
            if job['kb_name']==path.name and job['kind']=='document_prepare' and job['status'] in ('queued','running') and (not task_id or job['task_id']==task_id):
                workbench_jobs.complete_job(sid,job['job_id'],status='cancelled',phase='test_worker_released')
        return result
    monkeypatch.setattr(uploads,'clear_reservation',release)
