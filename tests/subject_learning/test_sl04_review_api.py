"""Coordinator regressions for responsive course endpoints and coherent reads."""
import asyncio
import threading
import uuid

import pytest

from deeptutor.api.routers import subject_learning


def test_course_command_does_not_block_other_coroutines(monkeypatch):
    released = threading.Event()
    monkeypatch.setattr(subject_learning, "_subject", lambda _: {})
    monkeypatch.setattr(subject_learning.course_tree, "apply_commands",
                        lambda *_args, **_kwargs: {"ran_with_heartbeat": released.wait(0.5)})
    body = subject_learning.CourseCommandBody(
        request_id=str(uuid.uuid4()), expected_revision="tree_empty",
        commands=[{"action": "create", "title": "章", "parent_id": None, "node_kind": "chapter"}])
    async def run():
        async def heartbeat():
            await asyncio.sleep(0)
            released.set()
        work, _ = await asyncio.gather(subject_learning.post_course_commands("s", body), heartbeat())
        return work
    assert asyncio.run(run())["ran_with_heartbeat"] is True


def test_structure_does_not_mix_tree_revisions(monkeypatch):
    monkeypatch.setattr(subject_learning, "_subject", lambda _: {})
    versions = iter(["one", "two", "two", "two"])
    monkeypatch.setattr(subject_learning.course_tree, "read_tree",
                        lambda _: {"revision": next(versions), "nodes": []})
    reads = []
    def semantics(_):
        reads.append(1)
        return {"revision": "semantics-" + str(len(reads))}
    monkeypatch.setattr(subject_learning.material_semantics, "overview", semantics)
    result = asyncio.run(subject_learning.get_learning_structure("s"))
    assert result["course"]["revision"] == "two"
    assert result["semantics"]["revision"] == "semantics-2"



def test_structure_repeated_changes_reports_revision_conflict(monkeypatch):
    monkeypatch.setattr(subject_learning, "_subject", lambda _: {})
    versions = iter(range(10))
    monkeypatch.setattr(subject_learning.course_tree, "read_tree",
                        lambda _: {"revision": str(next(versions)), "nodes": []})
    monkeypatch.setattr(subject_learning.material_semantics, "overview", lambda _: {})
    with pytest.raises(subject_learning.WorkbenchError) as caught:
        asyncio.run(subject_learning.get_learning_structure("s"))
    assert caught.value.code == subject_learning.WorkbenchCode.REVISION_CONFLICT
