"""Save-only retries keep the original generation and explicit publication intent."""
import uuid

import pytest

from deeptutor.subjects import lesson_signal_publication as publication, lesson_signals as signals, material_catalog, uploads, workbench_jobs
from deeptutor.subjects.workbench_errors import WorkbenchError
from tests.subject_workbench.test_lesson_signals import fixture, generation, signal, review
from tests.subject_workbench.test_lesson_signal_publication import published, record
from tests.subject_workbench.test_lesson_contracts import tree


def fail_catalog_once(monkeypatch):
    install = publication._install
    failed = False

    def install_once(sid, relative, value):
        nonlocal failed
        if relative == "materials_catalog.json" and not failed:
            failed = True
            raise OSError("private test path must not escape")
        return install(sid, relative, value)

    monkeypatch.setattr(publication, "_install", install_once)


def retry(sid, lid, page, request_id=None):
    target = page["retry_target"]
    return publication.retry_publication(sid, lid, request_id=request_id or str(uuid.uuid4()),
        expected_revision=page["revision"], generation_id=target["generation_id"],
        expected_review_set_digest=target["review_set_digest"])


def accept_partial(sid, lid, gen, active=None):
    page = signals.get_signals(sid, lid, gen["generation_id"])
    return publication.publish_generation(sid, lid, gen["generation_id"], request_id=str(uuid.uuid4()),
        expected_revision=page["revision"], expected_review_set_digest=page["review_set_digest"],
        accept_partial=True, expected_active_publication_id=active, confirm_replace_active=True)


@pytest.mark.parametrize("existing", [False, True])
def test_explicit_partial_storage_failure_retries_original_authorization(wb_subject, monkeypatch, existing):
    if existing:
        sid, lid, frozen, _, old = published(wb_subject)
        active = old["active_publication"]["publication_id"]
    else:
        sid, lid, frozen = fixture(wb_subject)
        active = None
    gen = generation(sid, lid, frozen, [signal(frozen, description="明确采用的部分结果")], state="partial")
    fail_catalog_once(monkeypatch)
    bad = accept_partial(sid, lid, gen, active)
    assert bad["publication_error"]["code"] == "publication_failed"
    assert bad["retry_target"]["current"]
    assert bad["retry_target"]["generation_id"] == gen["generation_id"]
    assert (bad["active_publication"] or {}).get("publication_id") == active
    before = tree(wb_subject.root)
    assert publication.get_publication(sid, lid)["retry_target"] == bad["retry_target"]
    assert tree(wb_subject.root) == before
    request_id = str(uuid.uuid4())
    good = retry(sid, lid, bad, request_id)
    assert good["active_publication"]["status"] == "partial"
    assert good["active_publication"]["generation_id"] == gen["generation_id"]
    assert good["publication_error"] is None and good["retry_target"] is None
    assert retry(sid, lid, bad, request_id) == good
    assert workbench_jobs.list_job_records(sid) == []


def test_review_of_adopted_partial_retries_without_changing_generation(wb_subject, monkeypatch):
    sid, lid, frozen, _, old = published(wb_subject)
    gen = generation(sid, lid, frozen, [signal(frozen, description="已采用部分")], state="partial")
    accept_partial(sid, lid, gen, old["active_publication"]["publication_id"])
    item = signals.get_signals(sid, lid, gen["generation_id"])["items"][0]
    fail_catalog_once(monkeypatch)
    bad = review(sid, lid, item, state="confirmed", generation_id=gen["generation_id"])["publication"]
    assert bad["publication_error"] and bad["retry_target"]["current"]
    good = retry(sid, lid, bad)
    assert good["active_publication"]["generation_id"] == gen["generation_id"]
    assert good["active_publication"]["status"] == "partial"
    assert good["publication_error"] is None and good["retry_target"] is None
    assert "已确认" in publication.material_text(sid, record(sid, good))[0]


def test_active_review_retry_uses_original_target_when_working_is_another_generation(wb_subject, monkeypatch):
    sid, lid, frozen, old, result = published(wb_subject)
    working = generation(sid, lid, frozen, [signal(frozen, description="另一轮未采用部分")], state="partial")
    item = signals.get_signals(sid, lid, old["generation_id"])["items"][0]
    fail_catalog_once(monkeypatch)
    bad = review(sid, lid, item, state="confirmed", generation_id=old["generation_id"])["publication"]
    assert bad["working_generation"]["generation_id"] == working["generation_id"]
    assert bad["retry_target"]["generation_id"] == old["generation_id"]
    assert bad["review_set_digest"] != bad["retry_target"]["review_set_digest"]
    with pytest.raises(WorkbenchError):
        publication.retry_publication(sid, lid, request_id=str(uuid.uuid4()), expected_revision=bad["revision"],
            generation_id=working["generation_id"], expected_review_set_digest=bad["review_set_digest"])
    good = retry(sid, lid, bad)
    assert good["active_publication"]["generation_id"] == old["generation_id"]
    assert good["active_publication"]["status"] == "complete" and good["publication_error"] is None


def test_failed_partial_cannot_overwrite_a_later_complete_generation(wb_subject, monkeypatch):
    sid, lid, frozen = fixture(wb_subject)
    partial = generation(sid, lid, frozen, state="partial")
    fail_catalog_once(monkeypatch)
    accept_partial(sid, lid, partial)
    generation(sid, lid, frozen, [signal(frozen, description="新的完整结果")])
    current = publication.get_publication(sid, lid)
    assert current["retry_target"]["current"] is False
    before = tree(wb_subject.root)
    with pytest.raises(WorkbenchError):
        retry(sid, lid, current)
    assert tree(wb_subject.root) == before


def test_busy_knowledge_base_exposes_save_only_retry(wb_subject, monkeypatch):
    sid, lid, frozen = fixture(wb_subject)
    gen = generation(sid, lid, frozen)
    with monkeypatch.context() as patch:
        patch.setattr(uploads, "busy_state", lambda *args, **kw: {"busy": True})
        bad = publication.publish_generation(sid, lid, gen["generation_id"])
    assert bad["publication_error"]["code"] == "publication_busy"
    assert bad["retry_target"]["current"]
    assert bad["publication_error"]["generation_id"] == gen["generation_id"]
    good = retry(sid, lid, bad)
    assert good["publication_error"] is None and good["retry_target"] is None
    assert good["active_publication"]["current"]


def test_deleted_managed_material_is_not_reported_as_current(wb_subject):
    sid, lid, _, _, page = published(wb_subject)
    row = record(sid, page)
    material_catalog.mark_replaced_and_deleted(sid, material_id=row["material_id"],
        expected_material_revision=row["revision"], request_id=str(uuid.uuid4()))
    before = tree(wb_subject.root)
    result = publication.get_publication(sid, lid)
    assert not result["active_publication"]["current"]
    assert not publication.is_current(sid, row)
    assert tree(wb_subject.root) == before
