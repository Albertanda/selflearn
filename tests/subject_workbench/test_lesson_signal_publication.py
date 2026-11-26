"""DL-02 managed material publication, partial choices, and crash recovery."""
from copy import deepcopy
import json
import multiprocessing
import os
import uuid

import pytest

from deeptutor.subjects import json_store, lesson_signals as signals, lesson_signal_publication as publication, material_catalog, material_manifest, lectures, lessons, store, uploads, workbench_jobs
from deeptutor.subjects.workbench_errors import WorkbenchError
from tests.subject_workbench.test_lesson_signals import fixture, generation, signal, review
from tests.subject_workbench.test_lesson_contracts import tree


def published(subject, **kwargs):
    sid, lid, frozen = fixture(subject, **kwargs)
    gen = generation(sid, lid, frozen)
    result = publication.publish_generation(sid, lid, gen["generation_id"])
    assert result["publication_error"] is None, result
    assert result["active_publication"] is not None
    return sid, lid, frozen, gen, result


def record(sid, result):
    return material_catalog.find_material(sid, result["active_publication"]["material_id"])[0]


def test_managed_text_and_sidecar_are_stable_no_jobs_or_model_calls(wb_subject, monkeypatch):
    def forbidden(*a, **kw):
        raise AssertionError("publication must not queue model/index work")
    monkeypatch.setattr(workbench_jobs, "create_job", forbidden)
    sid, lid, frozen, first, result = published(wb_subject, text="老师原话：\n$$x_0^2 + y_1 = 3$$\n下一行条件：$x_0>0$。")
    row = record(sid, result)
    body, provenance = publication.material_text(sid, row)
    assert signal(frozen)["evidence"][0]["quote"] in body
    assert "概括（非逐字原话）" in body and "待核对" in body
    assert row["index_state"] == "not_indexed" and row["managed"]
    assert row["kb_name"] == uploads.LECTURE_NOTES_KB
    assert provenance["signals"][0]["evidence"][0]["lecture_id"] == frozen["members"][0]["lecture_id"]
    assert publication.is_current(sid, row)
    projection = publication.index_projection(sid, row)
    assert projection["managed_signal_publication"] and projection["current"]
    assert projection["quality"] == "complete"
    for block in projection["blocks"]:
        assert body[block["char_start"]:block["char_end"]] == block["text"]
    before = tree(wb_subject.root)
    publication.get_publication(sid, lid)
    publication.index_projection(sid, row)
    assert tree(wb_subject.root) == before
    for _ in range(2):
        gen = generation(sid, lid, frozen)
        result = publication.publish_generation(sid, lid, gen["generation_id"])
        assert result["active_publication"]["material_id"] == row["material_id"]
    assert len([r for r in material_catalog.effective_materials(sid)[0] if r["representation"] == "lecture_signals"]) == 1
    assert len(publication.get_publication(sid, lid)["history"]) == 3
    assert workbench_jobs.list_job_records(sid) == []


def test_empty_and_all_rejected_withdraw_current_text_but_keep_history(wb_subject):
    sid, lid, frozen, gen, result = published(wb_subject)
    old = record(sid, result)
    old_body = publication.material_text(sid, old)[0]
    item = signals.get_signals(sid, lid)["items"][0]
    review(sid, lid, item, state="rejected")
    active = publication.get_publication(sid, lid)
    current = record(sid, active)
    assert active["active_publication"]["status"] == "empty" and current["index_state"] == "empty"
    assert not publication.is_current(sid, old) and not publication.is_current(sid, current)
    assert not (store.subject_dir(sid) / current["storage_path"]).exists()
    assert publication.material_text(sid, old)[0] == old_body
    empty = generation(sid, lid, frozen, [], state="empty")
    publication.publish_generation(sid, lid, empty["generation_id"])
    assert publication.get_publication(sid, lid)["active_publication"]["status"] == "empty"


def test_first_empty_result_creates_no_material_or_successful_empty_file(wb_subject):
    sid, lid, frozen = fixture(wb_subject)
    gen = generation(sid, lid, frozen, [], state="empty")
    result = publication.publish_generation(sid, lid, gen["generation_id"])
    assert result["active_publication"]["status"] == "empty"
    assert result["active_publication"]["material_id"] is None
    assert not [r for r in material_catalog.effective_materials(sid)[0] if r["representation"] == "lecture_signals"]
    assert not uploads.materials_path(sid, uploads.LECTURE_NOTES_TYPE).exists()


def test_complete_empty_invalidates_prior_publication_even_before_save_retry(wb_subject):
    sid, lid, frozen, gen, result = published(wb_subject)
    old = record(sid, result)
    generation(sid, lid, frozen, [], state="empty")
    assert not publication.is_current(sid, old)
    assert publication.get_publication(sid, lid)["active_publication"]["validity"] == "stale"


def test_recovery_refuses_intervening_changes_without_overwriting_them(wb_subject):
    sid, lid, frozen, gen, result = published(wb_subject)
    row = record(sid, result)
    target = store.subject_dir(sid) / row["storage_path"]
    before = target.read_text()
    journal = {"schema_version": 1, "subject_id": sid, "committed": False,
        "files": [{"path": row["storage_path"], "before": before, "after": "transaction write"}]}
    json_store.atomic_write_object(publication._journal_path(sid), journal)
    target.write_text("a later independent edit")
    with pytest.raises(WorkbenchError):
        with json_store.json_transaction(store.subject_dir(sid)):
            publication.recover_transaction(sid)
    assert target.read_text() == "a later independent edit"
    assert publication.pending_transaction(sid)


def test_partial_requires_explicit_replace_and_review_does_not_restore_old_complete(wb_subject):
    sid, lid, frozen, gen, result = published(wb_subject)
    active = result["active_publication"]
    partial = generation(sid, lid, frozen, [signal(frozen, description="部分新结果")], state="partial")
    publication.publish_generation(sid, lid, partial["generation_id"])
    assert publication.get_publication(sid, lid)["active_publication"]["publication_id"] == active["publication_id"]
    page = signals.get_signals(sid, lid, partial["generation_id"])
    kwargs = dict(request_id=str(uuid.uuid4()), expected_revision=page["revision"],
        expected_review_set_digest=page["review_set_digest"], accept_partial=True,
        expected_active_publication_id=active["publication_id"])
    with pytest.raises(WorkbenchError):
        publication.publish_generation(sid, lid, partial["generation_id"], **kwargs)
    accepted = publication.publish_generation(sid, lid, partial["generation_id"], **kwargs, confirm_replace_active=True)
    assert accepted["active_publication"]["status"] == "partial"
    assert accepted["active_publication"]["material_id"] == active["material_id"]
    assert publication.publish_generation(sid, lid, partial["generation_id"], **kwargs, confirm_replace_active=True) == accepted
    item = signals.get_signals(sid, lid, partial["generation_id"])["items"][0]
    review(sid, lid, item, state="confirmed", generation_id=partial["generation_id"])
    latest = publication.get_publication(sid, lid)["active_publication"]
    assert latest["generation_id"] == partial["generation_id"] and latest["status"] == "partial"
    assert len(publication.get_publication(sid, lid)["history"]) == 3
    old_item = signals.get_signals(sid, lid, gen["generation_id"])["items"][0]
    review(sid, lid, old_item, state="confirmed", generation_id=gen["generation_id"])
    assert publication.get_publication(sid, lid)["active_publication"]["generation_id"] == partial["generation_id"]


def test_stale_review_digest_and_source_edits_reject_publication(wb_subject):
    sid, lid, frozen, gen, result = published(wb_subject)
    with pytest.raises(WorkbenchError):
        publication.publish_generation(sid, lid, gen["generation_id"], expected_review_set_digest="wrong")
    row = record(sid, result)
    lecture_id = frozen["members"][0]["lecture_id"]
    detail = lectures.get_lecture_detail(sid, lecture_id)
    lectures.edit_raw(sid, lecture_id, text="来源已修改。", expected_revision=detail["lecture"]["revision"], request_id=str(uuid.uuid4()))
    assert not publication.is_current(sid, row)
    assert publication.index_projection(sid, row)["quality"] == "needs_review"
    with pytest.raises(WorkbenchError):
        publication.publish_generation(sid, lid, gen["generation_id"])


def test_tampered_body_or_sidecar_never_uses_catalog_digest_as_proof(wb_subject):
    sid, lid, frozen, gen, result = published(wb_subject)
    row = record(sid, result)
    state = signals._read_state(sid)
    active = state["lessons"][lid]["publications"][result["active_publication"]["publication_id"]]
    sidecar = store.subject_dir(sid) / active["provenance_path"]
    original = sidecar.read_text()
    data = json.loads(original)
    data["signals"][0]["description"] = "tampered"
    json_store.atomic_write_object(sidecar, data)
    with pytest.raises(WorkbenchError):
        publication.material_text(sid, row)
    sidecar.write_text(original)
    (store.subject_dir(sid) / active["body_path"]).write_text("tampered")
    with pytest.raises(WorkbenchError):
        publication.material_text(sid, row)


def test_write_failure_restores_catalog_sources_and_retries_without_model(wb_subject, monkeypatch):
    sid, lid, frozen, first, result = published(wb_subject)
    row = record(sid, result)
    old_bytes = (store.subject_dir(sid) / row["storage_path"]).read_bytes()
    new = generation(sid, lid, frozen, [signal(frozen, description="应在重试后才发布")])
    install = publication._install
    failed = False
    def fail_once(sid, relative, value):
        nonlocal failed
        if relative == "materials_catalog.json" and not failed:
            failed = True
            raise OSError("injected before pointer")
        return install(sid, relative, value)
    monkeypatch.setattr(publication, "_install", fail_once)
    bad = publication.publish_generation(sid, lid, new["generation_id"])
    assert bad["publication_error"]["code"] == "publication_failed"
    assert bad["active_publication"]["publication_id"] == result["active_publication"]["publication_id"]
    assert (store.subject_dir(sid) / row["storage_path"]).read_bytes() == old_bytes
    assert not publication.pending_transaction(sid)
    good = publication.retry_publication(sid, lid, request_id=str(uuid.uuid4()), expected_revision=bad["revision"],
        generation_id=new["generation_id"], expected_review_set_digest=bad["review_set_digest"])
    assert good["publication_error"] is None
    assert good["active_publication"]["generation_id"] == new["generation_id"]
    assert workbench_jobs.list_job_records(sid) == []


def test_process_death_journal_is_read_only_until_explicit_recovery(wb_subject):
    sid, lid, frozen, gen, result = published(wb_subject)
    row = record(sid, result)
    old_body = (store.subject_dir(sid) / row["storage_path"]).read_text()
    new = generation(sid, lid, frozen, [signal(frozen, description="中断发布")])
    def crash():
        original = publication._install
        def install(s, relative, text):
            original(s, relative, text)
            if relative.startswith("materials/"):
                os._exit(37)
        publication._install = install
        publication.publish_generation(sid, lid, new["generation_id"])
    child = multiprocessing.get_context("fork").Process(target=crash)
    child.start(); child.join(10)
    assert child.exitcode == 37
    before = tree(wb_subject.root)
    interrupted = publication.get_publication(sid, lid)
    assert interrupted["publication_error"]["code"] == "publication_interrupted"
    assert not publication.is_current(sid, row)
    assert tree(wb_subject.root) == before
    with json_store.json_transaction(store.subject_dir(sid)):
        assert publication.recover_transaction(sid)
    assert (store.subject_dir(sid) / row["storage_path"]).read_text() == old_body
    result = publication.publish_generation(sid, lid, new["generation_id"])
    assert result["active_publication"]["generation_id"] == new["generation_id"]


def test_export_contains_reviews_history_and_exact_provenance_without_private_receipts(wb_subject):
    sid, lid, frozen, gen, result = published(wb_subject)
    item = signals.get_signals(sid, lid)["items"][0]
    review(sid, lid, item, state="confirmed")
    export = signals.export_projection(sid)
    assert export["reviews"][0]["state"] == "confirmed"
    assert "requests" not in export and str(wb_subject.root) not in json.dumps(export)
    assert all("body_path" not in row for row in export["lessons"][0]["publications"])
    assert len(publication.export_artifacts(sid)) == 4
