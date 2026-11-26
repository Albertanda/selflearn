"""SUB-R2-07: legacy classroom → clean → confirm → import → retrieve → export."""
from __future__ import annotations

import asyncio
import json
from pathlib import Path
import uuid
import zipfile

from deeptutor.subjects import (
    lecture_cleaning,
    lectures,
    material_catalog,
    uploads,
    workbench_indexing,
    workbench_jobs,
)
from tests.phase1.helpers import FakeEmbeddingClient

TEXT = (
    "老师：今天讲条件概率。P(A|B)=P(A∩B)/P(B)，其中 P(B)>0。这个必考。\n\n"
    "老师：看例 1，一批零件有 3 个次品。\n\n"
    "（电话铃声）SUB-R2-INTEGRATION-NOISE-4C2 喂，我晚点回你。\n\n"
    "学生：老师，这个去年考过但今年不考吗？\n\n"
    "老师：去年考过，但今年明确不考。重点还是条件概率。\n\n"
    "这个知识点很重要，大家一定要重视起来。\n\n"
    "老师：记住结论 SUB-R2-INTEGRATION-MARKER-8D1。"
)


def _patch_embedding(monkeypatch, fake):
    from deeptutor.services.embedding.config import EmbeddingConfig

    cfg = EmbeddingConfig(
        model="stub-embedding", api_key="sk-fictitious",
        base_url="http://127.0.0.1:9/v1/embeddings",
        effective_url="http://127.0.0.1:9/v1/embeddings",
        binding="openai", provider_name="openai", provider_mode="standard",
        dim=8, send_dimensions=False,
    )
    monkeypatch.setattr("deeptutor.services.embedding.config.get_embedding_config", lambda: cfg)
    monkeypatch.setattr("deeptutor.services.embedding.get_embedding_config", lambda: cfg)
    monkeypatch.setattr("deeptutor.services.embedding.get_embedding_client", lambda *a, **k: fake)
    monkeypatch.setattr("deeptutor.services.embedding.client.get_embedding_client", lambda *a, **k: fake)
    monkeypatch.setattr("deeptutor.services.rag.pipelines.llamaindex.embedding_adapter.get_embedding_config", lambda: cfg)
    monkeypatch.setattr("deeptutor.services.rag.pipelines.llamaindex.embedding_adapter.get_embedding_client", lambda *a, **k: fake)
    from llama_index.core import Settings

    monkeypatch.setattr(Settings, "_embed_model", None, raising=False)


def test_full_r2_legacy_classroom_flow_and_export(wb_client, wb_subject, no_worker, monkeypatch):
    fake = FakeEmbeddingClient(dimensions=8)
    _patch_embedding(monkeypatch, fake)
    lecture_dir = Path(wb_subject.materials) / "lecture"
    lecture_dir.mkdir(parents=True, exist_ok=True)
    transcript = lecture_dir / "旧课堂.m4a.transcript.txt"
    transcript.write_text(TEXT, encoding="utf-8")
    before = transcript.read_bytes()
    page = wb_client.get(f"/api/v1/subjects/{wb_subject.subject_id}/lectures").json()
    source = next(row for row in page["available_sources"] if row["origin"] == "legacy" and row["available"])
    registered = wb_client.post(
        f"/api/v1/subjects/{wb_subject.subject_id}/lectures",
        json={
            "request_id": str(uuid.uuid4()), "origin": "legacy",
            "legacy_source_id": source["source_id"], "title": "旧课堂",
            "expected_revision": page["revision"],
        },
    )
    assert registered.status_code == 201, registered.text
    lecture = registered.json()

    schedules: list[str] = []
    monkeypatch.setattr(
        "deeptutor.subjects.lecture_cleaning._schedule",
        lambda _tasks, _subject, job_id: schedules.append(job_id),
    )
    monkeypatch.setattr(
        lecture_cleaning, "model_identity",
        lambda: {"model": "fixture-model", "provider": "fixture", "fingerprint": "model_fp"},
    )

    async def decisions(window, *, max_tokens):
        rows = []
        for block in window["decisions"]:
            text = block["text"]
            if "电话" in text or "晚点" in text:
                rows.append({"block_id": block["id"], "decision": "drop", "reason": "irrelevant", "speaker_hint": "unknown"})
            elif text.startswith("学生"):
                rows.append({"block_id": block["id"], "decision": "review", "reason": "speaker_uncertain", "speaker_hint": "unknown"})
            else:
                rows.append({"block_id": block["id"], "decision": "keep", "reason": "teaching", "speaker_hint": "teacher"})
        return rows

    monkeypatch.setattr(lecture_cleaning, "_request_window", decisions)
    clean = wb_client.post(
        f"/api/v1/subjects/{wb_subject.subject_id}/lectures/{lecture['lecture_id']}/clean-jobs",
        json={"request_id": str(uuid.uuid4()), "expected_revision": lecture["revision"], "raw_revision": lecture["raw_revision"]},
    )
    assert clean.status_code == 202, clean.text
    clean_job = clean.json()["job"]
    asyncio.run(lecture_cleaning.run_clean_job(wb_subject.subject_id, clean_job["job_id"]))
    assert workbench_jobs.read_job(wb_subject.subject_id, clean_job["job_id"])["status"] == "completed"
    preview = wb_client.get(
        f"/api/v1/subjects/{wb_subject.subject_id}/lectures/{lecture['lecture_id']}/clean-preview"
    )
    assert preview.status_code == 200, preview.text
    preview_data = preview.json()
    assert any(row["decision"] == "drop" for row in preview_data["blocks"])
    assert any(row["decision"] == "review" for row in preview_data["blocks"])

    # Save the review block explicitly, then import that confirmed revision.
    detail = wb_client.get(f"/api/v1/subjects/{wb_subject.subject_id}/lectures/{lecture['lecture_id']}").json()
    review = next(row["id"] for row in preview_data["blocks"] if row["decision"] == "review")
    selected = list(dict.fromkeys([*preview_data["selected_block_ids"], review]))
    saved = wb_client.post(
        f"/api/v1/subjects/{wb_subject.subject_id}/lectures/{lecture['lecture_id']}/clean-revisions",
        json={
            "request_id": str(uuid.uuid4()), "expected_revision": detail["lecture"]["revision"],
            "base_clean_revision": preview_data["clean_revision"], "selected_block_ids": selected,
        },
    )
    assert saved.status_code == 201, saved.text
    assert review in saved.json()["lecture"]["clean_revision"] or saved.json()["clean_revision"]
    detail = wb_client.get(f"/api/v1/subjects/{wb_subject.subject_id}/lectures/{lecture['lecture_id']}").json()
    imported = wb_client.post(
        f"/api/v1/subjects/{wb_subject.subject_id}/lectures/{lecture['lecture_id']}/imports",
        json={
            "request_id": str(uuid.uuid4()), "expected_revision": detail["lecture"]["revision"],
            "raw_revision": detail["lecture"]["raw_revision"],
            "clean_revision": saved.json()["clean_revision"],
            "confirm_teaching_content": True,
        },
    )
    assert imported.status_code == 202, imported.text
    material = imported.json()["material"]
    assert material["representation"] == "cleaned_transcript"
    assert material["kb_name"] == "lecture-notes-kb"
    job = imported.json()["retrieval_job"]
    asyncio.run(workbench_indexing.run_index_job(wb_subject.subject_id, job["job_id"]))
    assert workbench_jobs.read_job(wb_subject.subject_id, job["job_id"])["status"] == "completed"
    assert transcript.read_bytes() == before
    notes = Path(wb_subject.materials) / "lecture_notes"
    cleaned = "".join(path.read_text(encoding="utf-8") for path in notes.iterdir() if path.is_file())
    assert "SUB-R2-INTEGRATION-MARKER-8D1" in cleaned
    assert "SUB-R2-INTEGRATION-NOISE-4C2" not in cleaned
    assert "今年明确不考" in cleaned
    from tests.subject_workbench.sd06_helpers import queue_retrieval
    explicit = queue_retrieval(wb_subject.subject_id, {}, kb_name='lecture-notes-kb')
    asyncio.run(__import__('deeptutor.subjects.workbench_indexing',fromlist=['run_index_job']).run_index_job(wb_subject.subject_id, explicit['job']['job_id']))
    query = wb_client.post(
        f"/api/v1/subjects/{wb_subject.subject_id}/knowledge/lecture-notes-kb/query",
        data={"query": "SUB-R2-INTEGRATION-MARKER-8D1"},
    )
    assert query.status_code == 200, query.text
    assert "SUB-R2-INTEGRATION-MARKER-8D1" in str(query.json()["result"])
    assert "SUB-R2-INTEGRATION-NOISE-4C2" not in str(query.json()["result"])

    # Export only the imported clean version, with source and decision versions.
    result = __import__("deeptutor.subjects.export_bundle", fromlist=["export_subject_bundle"]).export_subject_bundle(wb_subject.subject_id)
    with zipfile.ZipFile(result["zip_path"]) as archive:
        names = set(archive.namelist())
        assert "learning/lectures.json" in names
        assert any(name.startswith("learning/lecture_versions/raw/") for name in names)
        assert any(name.startswith("learning/lecture_versions/clean/") for name in names)
        assert any(name.startswith("learning/lecture_versions/decisions/") for name in names)
        assert not any("workbench_jobs" in name or "lecture-clean-work" in name for name in names)
        projection = json.loads(archive.read("learning/lectures.json"))
        row = next(item for item in projection["lectures"] if item["lecture_id"] == lecture["lecture_id"])
        assert row["clean_version"]["revision"] == saved.json()["clean_revision"]
        assert "student" not in row.keys()
    assert material_catalog.find_material(wb_subject.subject_id, material["material_id"])[0]["index_state"] == "indexed"
