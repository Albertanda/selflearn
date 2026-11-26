"""Independent SL-01 storage regression checks using temporary roots only."""
import json
import multiprocessing
from pathlib import Path
import runpy

import pytest

from deeptutor.subjects.errors import StorageCorruptError
from deeptutor.subjects.learning.repository import NEW_REVISION, RepositoryRevisionConflict

helpers = runpy.run_path(str(Path(__file__).with_name('test_sl_01_02.py')))
REQ, REQ_B, REQ_C = (helpers[key] for key in ('REQ', 'REQ_B', 'REQ_C'))
generation, publisher, question, repo = (helpers[key] for key in ('generation', 'publisher', 'question', 'repo'))


def test_corrupt_other_record_refuses_write(tmp_path):
    repository = repo(tmp_path)
    repository.put('questions', 'qst_a', question(), expected_revision=NEW_REVISION, request_id=REQ)
    path = repository.root / 'learning' / 'questions.json'
    data = json.loads(path.read_text())
    data['documents']['qst_a']['payload']['id'] = 'qst_wrong'
    path.write_text(json.dumps(data))
    before = path.read_bytes()
    with pytest.raises(StorageCorruptError):
        repository.put('questions', 'qst_b', question('B', qid='qst_b'), expected_revision=NEW_REVISION, request_id=REQ_B)
    assert path.read_bytes() == before


def test_recover_preserves_complete_staged_generation(tmp_path):
    p = publisher(tmp_path)
    body = b'complete'
    p.stage(generation('gen_one', body), {'note.txt': body})
    p.recover()
    assert (p.staged_dir / 'gen_one' / 'generation.json').exists()
    p.publish('gen_one', expected_revision='new', request_id=REQ)


def test_reserved_manifest_name_rejected_before_staging(tmp_path):
    p = publisher(tmp_path)
    body = b'artifact'
    with pytest.raises(Exception):
        p.stage(generation('gen_one', body, name='generation.json'), {'generation.json': body})
    assert not p.generations_dir.exists()


def _compete(root, revision, request_id, gate, queue):
    r = repo(root)
    gate.wait()
    try:
        result = r.put('questions', 'qst_a', question(request_id), expected_revision=revision, request_id=request_id)
        queue.put(('ok', result['revision']))
    except RepositoryRevisionConflict as exc:
        queue.put(('conflict', exc.current_revision))


def test_cross_process_repository_competing_updates(tmp_path):
    r = repo(tmp_path)
    first = r.put('questions', 'qst_a', question(), expected_revision=NEW_REVISION, request_id=REQ)
    ctx = multiprocessing.get_context('fork')
    gate, queue = ctx.Event(), ctx.Queue()
    processes = [ctx.Process(target=_compete, args=(tmp_path, first['revision'], request, gate, queue)) for request in (REQ_B, REQ_C)]
    for p in processes:
        p.start()
    gate.set()
    for p in processes:
        p.join(15)
        assert p.exitcode == 0
    outcomes = [queue.get(timeout=2) for _ in processes]
    assert sorted(status for status, _ in outcomes) == ['conflict', 'ok']
    assert outcomes[0][1] == outcomes[1][1] == r.get('questions', 'qst_a')['revision']


def test_publish_replay_ignores_later_same_id_restage(tmp_path):
    p = publisher(tmp_path)
    original, changed = b'original', b'changed'
    p.stage(generation('gen_one', original), {'note.txt': original})
    first = p.publish('gen_one', expected_revision='new', request_id=REQ)
    with pytest.raises(Exception):
        p.stage(generation('gen_one', changed), {'note.txt': changed})
    replay = p.publish('gen_one', expected_revision='new', request_id=REQ)
    assert replay['duplicate'] is True
    assert replay['pointer_revision'] == first['pointer_revision']


def test_stage_id_immutable_and_input_checked_before_writes(tmp_path):
    p = publisher(tmp_path)
    body = b'original'
    first = p.stage(generation('gen_one', body), {'note.txt': body})
    assert p.stage(generation('gen_one', body), {'note.txt': body}) == first
    with pytest.raises(Exception):
        p.stage(generation('gen_one', b'changed'), {'note.txt': b'changed'})
    with pytest.raises(Exception):
        p.stage(generation('gen_one', body), {'note.txt': b'invalid'})
    assert (p.staged_dir / 'gen_one' / 'note.txt').read_bytes() == body
    assert p.publish('gen_one', expected_revision='new', request_id=REQ)['generation_id'] == 'gen_one'


def test_recover_checks_current_before_deleting_partial(tmp_path):
    p = publisher(tmp_path)
    body = b'one'
    p.stage(generation('gen_one', body), {'note.txt': body})
    p.publish('gen_one', expected_revision='new', request_id=REQ)
    partial = p.staged_dir / 'gen_partial'
    partial.mkdir()
    (p.published_dir / 'gen_one' / 'note.txt').write_bytes(b'corrupt')
    with pytest.raises(StorageCorruptError):
        p.recover()
    assert partial.exists()


def test_recover_does_not_delete_staging_on_io_error(tmp_path, monkeypatch):
    p = publisher(tmp_path)
    body = b'one'
    p.stage(generation('gen_one', body), {'note.txt': body})
    def fail(*args, **kwargs):
        raise PermissionError('injected')
    monkeypatch.setattr(p, '_read_generation_dir', fail)
    with pytest.raises(PermissionError):
        p.recover()
    assert (p.staged_dir / 'gen_one').exists()
