"""Legacy/batch continuation and side-effect-free intent status projections."""
import copy
import uuid

import pytest

from deeptutor.api.routers import subject_learning
from deeptutor.subjects.learning import adoption_updates
from deeptutor.subjects.workbench_errors import WorkbenchError


@pytest.mark.parametrize("upload_run", [False, True])
def test_continue_validates_entire_study_snapshot_across_upload_batches(monkeypatch, upload_run):
    rows = [
        {"material_id": name, "material_revision": "source-r", "sha256": "hash"}
        for name in ["first-upload", "second-upload"]
    ]
    job = {"job_id": "job-fixture", "kind": "study_index", "revision": "job-r",
           "source_set": rows,
           "metadata": {"text_snapshot": {row["material_id"]: "text-r" for row in rows}}}
    monkeypatch.setattr(subject_learning.workbench_jobs, "read_job", lambda *_: job)
    monkeypatch.setattr(subject_learning.pipeline_runs, "get_run", lambda *_: {
        "material_ids": ["first-upload"], "revision": "run-r", "snapshot": {}})
    monkeypatch.setattr(subject_learning.material_catalog, "find_material", lambda *args: (
        {"material_id": args[-1], "revision": "source-r", "sha256": "hash"}, None, False))
    reads = []
    def resolve(_sid, material_id, **_kwargs):
        reads.append(material_id)
        return {"text_revision": "text-r"}
    monkeypatch.setattr(subject_learning.material_text, "resolve_material_text", resolve)
    body = subject_learning.ContinueBody(
        action="continue", request_id=str(uuid.uuid4()), job_id="job-fixture",
        expected_job_revision="job-r",
        **({"run_id": "run-fixture", "expected_run_revision": "run-r"} if upload_run else {}),
        budget={"max_wire_calls": 3})
    run, checked = subject_learning._validate_continue("s", body)
    assert set(reads) == {"first-upload", "second-upload"}
    assert checked["job"] == job
    assert bool(run) == upload_run
    job["metadata"]["text_snapshot"].pop("second-upload")
    with pytest.raises(WorkbenchError):
        subject_learning._validate_continue("s", body)


def test_read_update_status_does_not_persist_or_mutate_stored_receipt(monkeypatch):
    stored = {"intents": {"intent-fixture": {
        "intent_id": "intent-fixture", "subject_id": "s", "job_id": "job-fixture",
        "status": "queued", "revision": "old-r"}}}
    original = copy.deepcopy(stored)
    monkeypatch.setattr(adoption_updates, "_load", lambda _: stored)
    monkeypatch.setattr(adoption_updates.workbench_jobs, "read_job", lambda *_: {"status": "completed"})
    monkeypatch.setattr(adoption_updates, "_save", lambda *_: pytest.fail("GET must be read-only"))
    result = adoption_updates.read_intent("s", "intent-fixture")
    assert result["status"] == "succeeded"
    assert result["revision"] != "old-r"
    assert stored == original
