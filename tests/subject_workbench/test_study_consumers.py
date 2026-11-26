"""SUB-R3-07: bounded chat/review consumption and published export whitelist."""

from __future__ import annotations

import json
from pathlib import Path
import uuid
import zipfile

from deeptutor.services.pdf import review_guide
from deeptutor.subjects import (
    export_bundle,
    json_store,
    question_links,
    study_index,
    uploads,
)
from tests.subject_workbench.test_study_jobs import (
    _fake_window_factory,
    _run_build,
    _upload,
)


def _confirmed_index(wb_client, wb_subject, monkeypatch):
    row = _upload(
        wb_client,
        wb_subject,
        "two.txt",
        "知识点：条件概率\n\n例1 求P(A|B)。\n\n例2 求P(B|A)。",
    )
    _job, job = _run_build(
        wb_subject,
        [row["material_id"]],
        monkeypatch,
        _fake_window_factory(question_relations=True),
    )
    assert job["status"] == "completed", job
    index = study_index.read_index(wb_subject.subject_id)
    relation = next(item for item in index["relations"] if item["predicate"] == "similar_to")
    study_index.review_relation(
        wb_subject.subject_id,
        relation["relation_id"],
        review_state="confirmed",
        expected_revision=index["revision"],
        request_id=str(uuid.uuid4()),
    )
    return row, study_index.read_index(wb_subject.subject_id)


def test_context_summary_is_bounded_to_twenty_relations_and_8000_codepoints(
    wb_client, wb_subject, no_worker, monkeypatch
):
    _row, index = _confirmed_index(wb_client, wb_subject, monkeypatch)
    relation = next(item for item in index["relations"] if item["predicate"] == "similar_to")
    index["relations"] = []
    for i in range(25):
        item = dict(relation)
        item["relation_id"] = f"rel_manual_{i:03d}"
        item["review_state"] = "confirmed"
        index["relations"].append(item)
    index["revision"] = "studyrev_many"
    json_store.atomic_write_object(study_index.index_path(wb_subject.subject_id), index)
    summary = study_index.context_summary(wb_subject.subject_id)
    lines = [line for line in summary.splitlines() if line.startswith("- ")]
    assert len(lines) == 20
    assert len(summary) <= 8000

    # A single long concept name may not exceed the character budget either.
    index["concepts"][0]["name"] = "长" * 7000
    index["relations"] = index["relations"][:2]
    json_store.atomic_write_object(study_index.index_path(wb_subject.subject_id), index)
    bounded = study_index.context_summary(wb_subject.subject_id)
    assert len(bounded) <= 8000


def test_review_guide_uses_only_confirmed_valid_relations(
    wb_client, wb_subject, no_worker, monkeypatch
):
    _row, index = _confirmed_index(wb_client, wb_subject, monkeypatch)
    data = review_guide._aggregate(wb_subject.subject_id, "2026秋")
    assert data["study_relations"]
    assert "similar_to" in data["study_relations"]
    formatted = review_guide._format_input(data)
    assert "已确认跨资料关系" in formatted
    assert "/sources/src_" in formatted

    candidate = dict(index["relations"][0])
    index["relations"] = [dict(candidate, review_state="proposed")]
    json_store.atomic_write_object(study_index.index_path(wb_subject.subject_id), index)
    data2 = review_guide._aggregate(wb_subject.subject_id, "2026秋")
    assert data2["study_relations"] == ""


def test_export_contains_published_index_and_links_but_no_private_work(
    wb_client, wb_subject, no_worker, monkeypatch
):
    row, index = _confirmed_index(wb_client, wb_subject, monkeypatch)
    entry = question_links.add_question_as_wrong(
        wb_subject.subject_id,
        index["questions"][0]["question_id"],
        expected_revision=question_links.read_links(wb_subject.subject_id)["revision"],
        request_id=str(uuid.uuid4()),
    )
    uploads.reset_registry_for_tests()
    result = export_bundle.export_subject_bundle(wb_subject.subject_id)
    with zipfile.ZipFile(result["zip_path"]) as archive:
        assert archive.testzip() is None
        names = set(archive.namelist())
        assert "learning/study_index.json" in names
        assert "learning/question_links.json" in names
        assert not any("study_index_work" in name for name in names)
        assert not any("study_index_requests" in name for name in names)
        exported = json.loads(archive.read("learning/study_index.json"))
        assert exported["questions"]
        assert any(relation["review_state"] == "confirmed" for relation in exported["relations"])
        links = json.loads(archive.read("learning/question_links.json"))
        assert links["links"][0]["wrong_entry_id"] == entry["entry_id"]
        assert links["links"][0]["validity"] == "current"
        manifest = result["manifest"]
        assert any(item["path"] == "learning/study_index.json" for item in manifest["files"])
