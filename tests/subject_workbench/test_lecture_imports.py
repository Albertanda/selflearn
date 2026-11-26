"""SUB-R2-05: confirmed cleaned lectures publish into lecture-notes-kb only."""
from __future__ import annotations

import asyncio
import json
from pathlib import Path
import uuid

import pytest

from deeptutor.subjects import (
    lecture_cleaning,
    lectures,
    material_catalog,
    material_reader,
    uploads,
    workbench_indexing,
    workbench_jobs,
)
from deeptutor.subjects.workbench_contracts import coverage_view
from tests.phase1.helpers import FakeEmbeddingClient

NOISE = "SUB-R2-RAW-TRANSCRIPT-NOISE-ONLY-5E7"
MARKER = "SUB-R2-CLEAN-CONDITIONAL-PROBABILITY-9F3"
LECTURE_TEXT = (
    "老师：条件概率定义 P(A|B)=P(A∩B)/P(B)，其中 P(B)>0。这个必考。\n\n"
    "老师：看例 1，这批零件有 3 个次品。\n\n"
    f"（电话闲聊噪音）{NOISE} 我晚点回你。\n\n"
    "学生：老师，这个去年考过但今年不考吗？\n\n"
    "老师：去年考过，但今年明确不考。\n\n"
    f"老师：记住这个结论 {MARKER}。"
)


class ToggleEmbedding(FakeEmbeddingClient):
    def __init__(self, *, dimensions: int = 8) -> None:
        super().__init__(dimensions=dimensions)
        self.fail = False

    async def embed(self, texts, progress_callback=None, *, input_type=None):
        if self.fail:
            self._record(texts=[texts] if isinstance(texts, str) else list(texts), input_type=input_type)
            raise RuntimeError("injected embedding outage")
        return await super().embed(texts, progress_callback, input_type=input_type)


def _patch_embedding(monkeypatch, fake):
    from deeptutor.services.embedding.config import EmbeddingConfig

    cfg = EmbeddingConfig(
        model="stub-embedding",
        api_key="sk-fictitious",
        base_url="http://127.0.0.1:9/v1/embeddings",
        effective_url="http://127.0.0.1:9/v1/embeddings",
        binding="openai",
        provider_name="openai",
        provider_mode="standard",
        dim=8,
        send_dimensions=False,
    )
    monkeypatch.setattr("deeptutor.services.embedding.config.get_embedding_config", lambda: cfg)
    monkeypatch.setattr("deeptutor.services.embedding.get_embedding_config", lambda: cfg)
    monkeypatch.setattr("deeptutor.services.embedding.get_embedding_client", lambda *a, **k: fake)
    monkeypatch.setattr("deeptutor.services.embedding.client.get_embedding_client", lambda *a, **k: fake)
    monkeypatch.setattr(
        "deeptutor.services.rag.pipelines.llamaindex.embedding_adapter.get_embedding_config",
        lambda: cfg,
    )
    monkeypatch.setattr(
        "deeptutor.services.rag.pipelines.llamaindex.embedding_adapter.get_embedding_client",
        lambda *a, **k: fake,
    )
    from llama_index.core import Settings

    monkeypatch.setattr(Settings, "_embed_model", None, raising=False)


def _make_lecture(client, subject):
    page = client.get(f"/api/v1/subjects/{subject.subject_id}/lectures").json()
    response = client.post(
        f"/api/v1/subjects/{subject.subject_id}/lectures",
        json={
            "request_id": str(uuid.uuid4()),
            "origin": "paste",
            "text": LECTURE_TEXT,
            "title": "条件概率课堂",
            "expected_revision": page["revision"],
        },
    )
    assert response.status_code == 201, response.text
    return response.json()


def _decision(text: str) -> dict:
    if "电话" in text or "噪音" in text or "晚点" in text:
        return {"decision": "drop", "reason": "irrelevant", "speaker_hint": "unknown"}
    if text.startswith("学生"):
        return {"decision": "review", "reason": "speaker_uncertain", "speaker_hint": "unknown"}
    return {"decision": "keep", "reason": "teaching", "speaker_hint": "teacher"}


def _preview(client, subject, lecture, marker_text=LECTURE_TEXT):
    detail = client.get(
        f"/api/v1/subjects/{subject.subject_id}/lectures/{lecture['lecture_id']}"
    ).json()
    raw = client.get(
        f"/api/v1/subjects/{subject.subject_id}/lectures/{lecture['lecture_id']}/text",
        params={"view": "raw"},
    ).json()
    blocks = lecture_cleaning.build_blocks("".join(row["text"] if row["text"].endswith("\n") else row["text"] + "\n" for row in raw["blocks"]), detail["lecture"]["raw_revision"])
    # Use the server's exact raw snapshot and block builder rather than trying
    # to reconstruct whitespace from the paginated display.
    raw_text = lectures.read_raw(subject.subject_id, {"raw_path": next(
        row["raw_path"] for row in lectures._read_state(subject.subject_id)["lectures"]
        if row["lecture_id"] == lecture["lecture_id"]
    ), "raw_sha256": detail["lecture"]["raw_sha256"]})
    blocks = lecture_cleaning.build_blocks(raw_text, detail["lecture"]["raw_revision"])
    decisions = [
        {
            "id": block["id"],
            "text": block["text"],
            **_decision(block["text"]),
            "speaker_verified": False,
        }
        for block in blocks
    ]
    selected = [row["id"] for row in decisions if row["decision"] == "keep"]
    coverage = coverage_view(total=len(decisions), successful=len(decisions), processed=len(decisions), state="complete")
    result = lectures.save_clean_preview(
        subject.subject_id,
        lecture["lecture_id"],
        raw_revision=detail["lecture"]["raw_revision"],
        blocks=decisions,
        selected_block_ids=selected,
        coverage=coverage,
        warnings=["测试预览"],
    )
    return result, decisions, selected


def _import(client, subject, lecture, preview, expected=None):
    detail = client.get(
        f"/api/v1/subjects/{subject.subject_id}/lectures/{lecture['lecture_id']}"
    ).json()
    return client.post(
        f"/api/v1/subjects/{subject.subject_id}/lectures/{lecture['lecture_id']}/imports",
        json={
            "request_id": str(uuid.uuid4()),
            "expected_revision": expected or detail["lecture"]["revision"],
            "raw_revision": detail["lecture"]["raw_revision"],
            "clean_revision": preview["clean_revision"],
            "confirm_teaching_content": True,
        },
    )


def _query(client, subject, text):
    return client.post(
        f"/api/v1/subjects/{subject.subject_id}/knowledge/lecture-notes-kb/query",
        data={"query": text},
    )


def test_import_publishes_only_cleaned_text_and_retrieval_hits_it(wb_client, wb_subject, no_worker, monkeypatch):
    fake = ToggleEmbedding()
    _patch_embedding(monkeypatch, fake)
    lecture = _make_lecture(wb_client, wb_subject)
    preview, decisions, selected = _preview(wb_client, wb_subject, lecture)
    assert preview["selected_block_ids"] == selected
    assert len(selected) < len(decisions)
    response = _import(wb_client, wb_subject, lecture, preview)
    assert response.status_code == 202, response.text
    payload = response.json()
    assert payload["import_state"] == "saved"
    assert payload["retrieval_job"]["status"] == "queued"
    assert payload["material"]["kind"] == "lecture"
    assert payload["material"]["representation"] == "cleaned_transcript"
    assert payload["material"]["kb_name"] == "lecture-notes-kb"
    assert payload["material"]["lecture_id"] == lecture["lecture_id"]
    material_id = payload["material"]["material_id"]
    job_id = payload["retrieval_job"]["job_id"]

    notes = Path(wb_subject.materials) / "lecture_notes"
    files = sorted(path.name for path in notes.iterdir() if path.is_file())
    assert len(files) == 1
    cleaned = (notes / files[0]).read_text(encoding="utf-8")
    assert MARKER in cleaned
    assert NOISE not in cleaned
    assert "P(A|B)=P(A∩B)/P(B)" in cleaned
    assert "今年明确不考" in cleaned
    raw_files = sorted(path.name for path in (Path(wb_subject.materials) / "lecture").iterdir())
    assert files[0] not in raw_files

    # The cleaned text is the only raw source in lecture-notes-kb; the original
    # lecture directory was not copied as a folder.
    raw_source = Path(wb_subject.knowledge_bases) / "lecture-notes-kb/raw" / files[0]
    assert raw_source.is_file()
    assert sorted(path.name for path in raw_source.parent.iterdir()) == [files[0]]

    asyncio.run(workbench_indexing.run_index_job(wb_subject.subject_id, job_id))
    assert not fake.calls, 'Import preparation must not embed'
    from tests.subject_workbench.sd06_helpers import queue_retrieval
    job_id = queue_retrieval(wb_subject.subject_id, {'job':payload['retrieval_job']})['job']['job_id']
    asyncio.run(workbench_indexing.run_index_job(wb_subject.subject_id, job_id))
    final = workbench_jobs.read_job(wb_subject.subject_id, job_id)
    assert final["status"] == "completed", final
    found = _query(wb_client, wb_subject, MARKER)
    assert found.status_code == 200, found.text
    assert MARKER in str(found.json()["result"])
    chunks = wb_client.get(
        f"/api/v1/subjects/{wb_subject.subject_id}/materials/{material_id}/retrieval-chunks"
    )
    assert chunks.status_code == 200
    assert MARKER in str(chunks.json()["items"])
    assert NOISE not in str(chunks.json()["items"])
    detail = wb_client.get(
        f"/api/v1/subjects/{wb_subject.subject_id}/lectures/{lecture['lecture_id']}"
    ).json()
    assert detail["lecture"]["import_state"] == "indexed"
    assert detail["lecture"]["imported_material_id"] == material_id


def test_duplicate_import_creates_no_duplicate_material(wb_client, wb_subject, no_worker, monkeypatch):
    fake = ToggleEmbedding()
    _patch_embedding(monkeypatch, fake)
    lecture = _make_lecture(wb_client, wb_subject)
    preview, _decisions, _selected = _preview(wb_client, wb_subject, lecture)
    detail = wb_client.get(
        f"/api/v1/subjects/{wb_subject.subject_id}/lectures/{lecture['lecture_id']}"
    ).json()
    request_id = str(uuid.uuid4())
    payload = {
        "request_id": request_id,
        "expected_revision": detail["lecture"]["revision"],
        "raw_revision": detail["lecture"]["raw_revision"],
        "clean_revision": preview["clean_revision"],
        "confirm_teaching_content": True,
    }
    url = f"/api/v1/subjects/{wb_subject.subject_id}/lectures/{lecture['lecture_id']}/imports"
    first = wb_client.post(url, json=payload)
    assert first.status_code == 202, first.text
    material_id = first.json()["material"]["material_id"]
    # Exact replay keeps the original receipt before checking the now-advanced
    # lecture revision.
    replay = wb_client.post(url, json=payload)
    assert replay.status_code == 202, replay.text
    assert replay.json()["duplicate"] is True
    assert replay.json()["material"]["material_id"] == material_id
    second = _import(wb_client, wb_subject, lecture, preview)
    assert second.status_code == 202, second.text
    assert second.json()["duplicate"] is True
    assert second.json()["material"]["material_id"] == material_id
    catalog = material_catalog.read_catalog(wb_subject.subject_id)
    cleaned = [row for row in catalog["materials"] if row.get("representation") == "cleaned_transcript" and not row.get("deleted")]
    assert len(cleaned) == 1


def test_index_failure_retry_does_not_call_cleaning_again(wb_client, wb_subject, no_worker, monkeypatch):
    fake = ToggleEmbedding()
    fake.fail = True
    _patch_embedding(monkeypatch, fake)
    lecture = _make_lecture(wb_client, wb_subject)
    preview, _decisions, _selected = _preview(wb_client, wb_subject, lecture)
    response = _import(wb_client, wb_subject, lecture, preview)
    assert response.status_code == 202, response.text
    from tests.subject_workbench.sd06_helpers import queue_retrieval
    job = queue_retrieval(wb_subject.subject_id, {'job':response.json()['retrieval_job']})['job']
    asyncio.run(workbench_indexing.run_index_job(wb_subject.subject_id, job["job_id"]))
    failed = workbench_jobs.read_job(wb_subject.subject_id, job["job_id"])
    assert failed["status"] == "failed"
    detail = wb_client.get(
        f"/api/v1/subjects/{wb_subject.subject_id}/lectures/{lecture['lecture_id']}"
    ).json()
    assert detail["lecture"]["import_state"] == "failed"

    async def forbidden(*args, **kwargs):
        raise AssertionError("retry must not clean the lecture again")

    monkeypatch.setattr(lecture_cleaning, "_request_window", forbidden)
    fake.fail = False
    retried = wb_client.post(
        f"/api/v1/subjects/{wb_subject.subject_id}/jobs/{job['job_id']}/retry",
        json={"request_id": str(uuid.uuid4()), "expected_revision": failed["revision"]},
    )
    assert retried.status_code == 202, retried.text
    new_job = retried.json()["job"]
    assert new_job["kind"] == "retrieval_index"
    asyncio.run(workbench_indexing.run_index_job(wb_subject.subject_id, new_job["job_id"]))
    assert workbench_jobs.read_job(wb_subject.subject_id, new_job["job_id"])["status"] == "completed"
    assert _query(wb_client, wb_subject, MARKER).status_code == 200
    detail = wb_client.get(
        f"/api/v1/subjects/{wb_subject.subject_id}/lectures/{lecture['lecture_id']}"
    ).json()
    assert detail["lecture"]["import_state"] == "indexed"
    assert detail["import_job"]["job_id"] == new_job["job_id"]
    assert detail["import_job"]["status"] == "completed"


def test_publication_failure_rolls_back_bytes_catalog_and_kb_record(wb_client, wb_subject, no_worker, monkeypatch):
    fake = ToggleEmbedding()
    _patch_embedding(monkeypatch, fake)
    lecture = _make_lecture(wb_client, wb_subject)
    preview, _decisions, _selected = _preview(wb_client, wb_subject, lecture)
    before_knowledge = (Path(wb_subject.root) / "knowledge.json").read_text(encoding="utf-8") if (Path(wb_subject.root) / "knowledge.json").exists() else None

    def fail(*args, **kwargs):
        raise OSError("injected catalog commit failure")

    monkeypatch.setattr(material_catalog, "commit_cleaned_lecture", fail)
    response = _import(wb_client, wb_subject, lecture, preview)
    assert response.status_code == 500, response.text
    notes = Path(wb_subject.materials) / "lecture_notes"
    assert not notes.exists() or not any(path.is_file() for path in notes.iterdir())
    raw = Path(wb_subject.knowledge_bases) / "lecture-notes-kb/raw"
    assert not raw.exists() or not any(path.is_file() for path in raw.iterdir())
    assert not any(
        row.get("representation") == "cleaned_transcript"
        for row in (material_catalog.read_catalog(wb_subject.subject_id) or {"materials": []})["materials"]
    )
    jobs = workbench_jobs.list_job_records(wb_subject.subject_id, kind="document_prepare")
    assert jobs and all(job["status"] in ("failed", "cancelled", "interrupted") for job in jobs)


def test_changed_raw_or_clean_revision_is_rejected_before_publication(wb_client, wb_subject, no_worker, monkeypatch):
    fake = ToggleEmbedding()
    _patch_embedding(monkeypatch, fake)
    lecture = _make_lecture(wb_client, wb_subject)
    preview, _decisions, _selected = _preview(wb_client, wb_subject, lecture)
    old_expected = wb_client.get(
        f"/api/v1/subjects/{wb_subject.subject_id}/lectures/{lecture['lecture_id']}"
    ).json()["lecture"]["revision"]
    edited = wb_client.post(
        f"/api/v1/subjects/{wb_subject.subject_id}/lectures/{lecture['lecture_id']}/raw-revisions",
        json={"request_id": str(uuid.uuid4()), "expected_revision": old_expected, "text": "新的原文"},
    )
    assert edited.status_code == 201
    rejected = _import(wb_client, wb_subject, lecture, preview, expected=edited.json()["revision"])
    assert rejected.status_code == 409, rejected.text
    assert not any(
        row.get("representation") == "cleaned_transcript"
        for row in (material_catalog.read_catalog(wb_subject.subject_id) or {"materials": []})["materials"]
    )


def test_recleaning_replaces_the_same_imported_lecture_material(wb_client, wb_subject, no_worker, monkeypatch):
    fake = ToggleEmbedding()
    _patch_embedding(monkeypatch, fake)
    lecture = _make_lecture(wb_client, wb_subject)
    first_preview, _decisions, _selected = _preview(wb_client, wb_subject, lecture)
    first = _import(wb_client, wb_subject, lecture, first_preview)
    assert first.status_code == 202, first.text
    first_material = first.json()["material"]
    asyncio.run(workbench_indexing.run_index_job(wb_subject.subject_id, first.json()["retrieval_job"]["job_id"]))
    detail = wb_client.get(
        f"/api/v1/subjects/{wb_subject.subject_id}/lectures/{lecture['lecture_id']}"
    ).json()
    # A second cleaning revision on the same raw snapshot.
    raw = lectures.read_raw(wb_subject.subject_id, {"raw_path": next(
        row["raw_path"] for row in lectures._read_state(wb_subject.subject_id)["lectures"]
        if row["lecture_id"] == lecture["lecture_id"]
    ), "raw_sha256": detail["lecture"]["raw_sha256"]})
    blocks = lecture_cleaning.build_blocks(raw, detail["lecture"]["raw_revision"])
    decisions = [
        {"id": block["id"], "text": block["text"], "decision": "keep", "reason": "teaching", "speaker_hint": "teacher", "speaker_verified": False}
        for block in blocks
    ]
    second_preview = lectures.save_clean_preview(
        wb_subject.subject_id,
        lecture["lecture_id"],
        raw_revision=detail["lecture"]["raw_revision"],
        blocks=decisions,
        selected_block_ids=[row["id"] for row in decisions],
        coverage=coverage_view(total=len(decisions), successful=len(decisions), processed=len(decisions), state="complete"),
        warnings=[],
    )
    second = _import(wb_client, wb_subject, lecture, second_preview)
    assert second.status_code == 202, second.text
    second_material = second.json()["material"]
    assert second_material["material_id"] == first_material["material_id"]
    assert second_material["revision"] != first_material["revision"]
    rows = [
        row for row in material_catalog.read_catalog(wb_subject.subject_id)["materials"]
        if row.get("representation") == "cleaned_transcript" and not row.get("deleted")
    ]
    assert len(rows) == 1
    assert rows[0]["import_clean_revision"] == second_preview["clean_revision"]


def test_normal_upload_cannot_select_internal_lecture_notes(wb_client, wb_subject, no_worker):
    page = wb_client.get(f"/api/v1/subjects/{wb_subject.subject_id}/materials").json()
    response = wb_client.post(
        f"/api/v1/subjects/{wb_subject.subject_id}/materials/upload",
        files=[("files", ("fake.txt", b"must not bypass cleaning", "text/plain"))],
        data={
            "kind": "lecture_notes",
            "request_id": str(uuid.uuid4()),
            "expected_revision": page["revision"],
        },
    )
    assert response.status_code == 400, response.text
    assert not (Path(wb_subject.materials) / "lecture_notes").exists()


def test_prepared_upload_and_edited_lecture_stay_unindexed_until_explicit_build(
    wb_client, wb_subject, no_worker, monkeypatch,
):
    """Completed prepare jobs must beat a leftover KB ``initializing`` label."""
    fake = ToggleEmbedding()
    _patch_embedding(monkeypatch, fake)
    subject_id = wb_subject.subject_id
    base = f"/api/v1/subjects/{subject_id}"
    upload = wb_client.post(
        base + "/materials/upload",
        files=[("files", ("source.txt", "合成课本正文".encode(), "text/plain"))],
        data={"kind": "textbook", "request_id": str(uuid.uuid4()),
              "expected_revision": wb_client.get(base + "/materials").json()["revision"]},
    )
    assert upload.status_code == 202, upload.text
    uploaded = upload.json()["materials"][0]
    upload_job = upload.json()["job"]
    asyncio.run(workbench_indexing.run_index_job(subject_id, upload_job["job_id"]))

    lecture = _make_lecture(wb_client, wb_subject)
    preview, _decisions, selected = _preview(wb_client, wb_subject, lecture)
    detail = wb_client.get(base + f"/lectures/{lecture['lecture_id']}").json()
    edited = lectures.save_selected_clean_revision(
        subject_id, lecture["lecture_id"], expected_revision=detail["lecture"]["revision"],
        base_clean_revision=preview["clean_revision"], selected_block_ids=selected,
        edited_text=LECTURE_TEXT + "\n\n人工修改后的整理稿。", request_id=str(uuid.uuid4()),
    )
    detail = wb_client.get(base + f"/lectures/{lecture['lecture_id']}").json()
    imported = wb_client.post(base + f"/lectures/{lecture['lecture_id']}/imports", json={
        "request_id": str(uuid.uuid4()), "expected_revision": detail["lecture"]["revision"],
        "raw_revision": detail["lecture"]["raw_revision"], "clean_revision": edited["clean_revision"],
        "confirm_teaching_content": True, "index_mode": "full_clean",
    })
    assert imported.status_code == 202, imported.text
    payload = imported.json()
    prepare = payload["retrieval_job"]
    assert prepare["kind"] == "document_prepare"
    asyncio.run(workbench_indexing.run_index_job(subject_id, prepare["job_id"]))
    for job in (prepare, upload_job):
        assert workbench_jobs.read_job(subject_id, job["job_id"])["status"] == "completed"
    assert not fake.calls
    assert not any(job["kind"] in {"retrieval_index", "study_index"}
                   for job in workbench_jobs.list_job_records(subject_id))
    ids = {uploaded["material_id"], payload["material"]["material_id"]}
    for material_id in ids:
        record = material_catalog.find_material(subject_id, material_id)[0]
        assert record["index_state"] == "not_indexed" and record["active_job_id"] is None
    views = {row["material_id"]: row for row in wb_client.get(base + "/materials").json()["items"]}
    assert {views[material_id]["index_state"] for material_id in ids} == {"not_indexed"}

    # An explicit later build still wins over the completed preparation and
    # then publishes a genuinely usable index; the textbook remains untouched.
    from tests.subject_workbench.sd06_helpers import queue_retrieval

    retrieval = queue_retrieval(subject_id, {"job": prepare})["job"]
    views = {row["material_id"]: row for row in wb_client.get(base + "/materials").json()["items"]}
    assert views[payload["material"]["material_id"]]["index_state"] == "queued"
    assert views[uploaded["material_id"]]["index_state"] == "not_indexed"
    asyncio.run(workbench_indexing.run_index_job(subject_id, retrieval["job_id"]))
    assert workbench_jobs.read_job(subject_id, retrieval["job_id"])["status"] == "completed"
    views = {row["material_id"]: row for row in wb_client.get(base + "/materials").json()["items"]}
    assert views[payload["material"]["material_id"]]["index_state"] == "indexed"
    assert views[uploaded["material_id"]]["index_state"] == "not_indexed"


@pytest.mark.parametrize("status,catalog_state,active,busy,published,expected", [
    ("initializing", "not_indexed", None, False, None, "not_indexed"),
    ("rebuilding", "not_indexed", None, False, None, "not_indexed"),
    ("processing", "not_indexed", None, False, None, "not_indexed"),
    ("processing", "queued", None, False, None, "queued"),
    ("processing", "not_indexed", None, True, None, "queued"),
    ("processing", "not_indexed", "active-job", False, None, "queued"),
    ("ready", "not_indexed", None, False, None, "indexed"),
    ("error", "not_indexed", None, False, None, "failed"),
    ("processing", "not_indexed", "active-job", True, None, "indexing"),
    ("ready", "not_indexed", None, False, {"status": "ready", "fingerprint": "current"}, "indexed"),
    ("processing", "not_indexed", None, False, {"status": "error"}, "failed"),
])
def test_prepare_catalog_state_does_not_hide_live_or_published_indexes(
    tmp_path, monkeypatch, status, catalog_state, active, busy, published, expected,
):
    from deeptutor.subjects import material_manifest, material_text

    monkeypatch.setattr(material_reader, "_kb_paths", lambda *_args: (tmp_path, tmp_path))
    monkeypatch.setattr(uploads, "busy_state", lambda *_args: {"busy": busy, "worker_alive": busy})
    monkeypatch.setattr(uploads, "read_kb_status", lambda *_args: {"status": status})
    monkeypatch.setattr(material_manifest, "load_index_state", lambda *_args, **_kwargs: published)
    monkeypatch.setattr(material_manifest, "source_files", lambda *_args: [])
    monkeypatch.setattr(material_manifest, "fingerprint", lambda *_args: "current")
    monkeypatch.setattr(material_text, "kb_has_user_edits", lambda *_args: False)
    record = {"subject_id": "synthetic", "kb_name": "test-kb", "index_state": catalog_state, "active_job_id": active}
    assert material_reader._index_state(record) == expected


def test_material_list_does_not_share_prepare_state_with_different_catalog_state(
    wb_client, wb_subject, no_worker,
):
    from deeptutor.subjects import json_store

    subject_id = wb_subject.subject_id
    base = f"/api/v1/subjects/{subject_id}"
    response = wb_client.post(
        base + "/materials/upload",
        files=[("files", (name, b"synthetic course text", "text/plain"))
               for name in ("a-prepared.txt", "b-legacy-pending.txt")],
        data={"kind": "textbook", "request_id": str(uuid.uuid4()),
              "expected_revision": wb_client.get(base + "/materials").json()["revision"]},
    )
    assert response.status_code == 202, response.text
    asyncio.run(workbench_indexing.run_index_job(subject_id, response.json()["job"]["job_id"]))
    # A legacy pending row may have no active job identifier. It must keep the
    # existing fallback instead of inheriting the adjacent prepare-only row.
    catalog = material_catalog.read_catalog(subject_id)
    next(row for row in catalog["materials"] if row["filename"] == "b-legacy-pending.txt")["index_state"] = "queued"
    json_store.atomic_write_object(material_catalog.catalog_path(subject_id), catalog)
    views = {row["filename"]: row for row in wb_client.get(base + "/materials").json()["items"]}
    assert views["a-prepared.txt"]["index_state"] == "not_indexed"
    assert views["b-legacy-pending.txt"]["index_state"] == "queued"
