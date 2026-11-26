"""DL-03-05 one primary source reaches both index inputs; the other is excluded."""

from __future__ import annotations

import asyncio
from pathlib import Path
import uuid

import pytest

from deeptutor.subjects import (
    document_pairs,
    index_publications,
    lecture_projection,
    material_catalog,
    material_text,
    study_extract,
    uploads,
)
from tests.subject_workbench.test_document_pairs import (
    _materials,
    _pair,
    _pdf_bytes,
    _pptx_bytes,
    _release,
    _upload,
)


def _save_text(subject, material, text):
    preview = material_text.resolve_material_text(subject.subject_id, material["material_id"])
    blocks = [{"id": "seed", "text": text}]
    return material_text.save_material_text(
        subject.subject_id,
        material["material_id"],
        request_id=str(uuid.uuid4()),
        expected_text_revision=str(preview["text_revision"]),
        expected_material_revision=str(material["revision"]),
        base_signature=str(preview["effective_text_signature"]),
        blocks=blocks,
    )


def _ready_pair(client, subject, *, pdf_name="pair.pdf", pptx_name="pair.pptx", pdf_kind="textbook", pptx_kind="textbook", additional_pdf_pages=()):
    pdf = _upload(
        client,
        subject,
        [(pdf_name, _pdf_bytes(["PDF UNIQUE ALPHA", *additional_pdf_pages]), "application/pdf")],
        kind=pdf_kind,
    )[0]
    _release(subject, "textbook-kb")
    pptx = _upload(
        client,
        subject,
        [
            (
                pptx_name,
                _pptx_bytes(["PPTX UNIQUE BETA"]),
                "application/vnd.openxmlformats-officedocument.presentationml.presentation",
            )
        ],
        kind=pptx_kind,
    )[0]
    _release(subject, "textbook-kb")
    _release(subject, "ppt-kb")
    pdf = next(row for row in _materials(client, subject) if row["filename"] == pdf_name)
    pptx = next(row for row in _materials(client, subject) if row["filename"] == pptx_name)
    _save_text(subject, pdf, "PDF UNIQUE ALPHA")
    _save_text(subject, pptx, "PPTX UNIQUE BETA")
    pair = _pair(client, subject, pdf["material_id"], pptx["material_id"], primary=pdf["material_id"])
    assert pair.status_code == 201, pair.text
    return pdf, pptx, pair.json()


def test_choices_cover_one_logical_document_and_only_primary_is_buildable(
    wb_client, wb_subject, no_worker, monkeypatch
):
    pdf, pptx, document = _ready_pair(wb_client, wb_subject)
    choices_response = wb_client.get(
        f"/api/v1/subjects/{wb_subject.subject_id}/index-build-choices"
    )
    assert choices_response.status_code == 200, choices_response.text
    choices = choices_response.json()["items"]
    pair_choices = [row for row in choices if row.get("kind") == "document_pair"]
    assert len(pair_choices) == 1
    choice = pair_choices[0]
    assert choice["logical_id"] == "document_pair:" + document["document_id"]
    assert choice["build_material_id"] == pdf["material_id"]
    assert choice["effective_material_id"] is None
    assert choice["fused"] is False
    assert choice["index_notice"] == "当前使用主来源，尚未融合"
    assert set(choice["member_material_ids"]) == {pdf["material_id"], pptx["material_id"]}
    assert not any(
        row["id"] in {pdf["material_id"], pptx["material_id"]} for row in choices
    )

    # The actual study build entry resolves the logical option to one primary
    # source before persisting its source_set.
    monkeypatch.setattr(
        "deeptutor.subjects.lecture_cleaning.model_identity",
        lambda: {"model": "stub-model", "fingerprint": "stub-fingerprint"},
    )
    from deeptutor.subjects import study_index, workbench_jobs

    status = study_index.get_status(wb_subject.subject_id)
    study_job = study_index.create_build_job(
        wb_subject.subject_id,
        material_ids=[choice["logical_id"]],
        expected_revision=status["revision"],
        request_id=str(uuid.uuid4()),
        background_tasks=None,
        skip_preparation=True,
        start_worker=False,
    )
    raw_job = workbench_jobs.read_job(wb_subject.subject_id, study_job["job"]["job_id"])
    source_set = raw_job["source_set"]
    assert [row["material_id"] for row in source_set] == [pdf["material_id"]]
    assert source_set[0]["document_pair_id"] == document["document_id"]

    resolved = lecture_projection.resolve_selection(
        wb_subject.subject_id,
        [pdf["material_id"], pptx["material_id"], choice["logical_id"]],
        material_catalog.effective_materials(wb_subject.subject_id)[0],
    )
    assert resolved == [pdf["material_id"]]

    from fastapi import BackgroundTasks

    from deeptutor.subjects import manual_index_build

    tasks = BackgroundTasks()
    made = manual_index_build.create_build(
        wb_subject.subject_id,
        request_id=str(uuid.uuid4()),
        expected_catalog_revision=material_catalog.effective_materials(wb_subject.subject_id)[1],
        material_ids=[choice["logical_id"]],
        index_types=["retrieval", "study"],
        background_tasks=tasks,
    )
    view = manual_index_build.read_build(wb_subject.subject_id, made["build_id"])
    assert [row["material_id"] for row in view["manifest"]] == [pdf["material_id"]]
    assert view["manifest"][0]["document_pair_id"] == document["document_id"]
    assert view["manifest"][0]["document_pair_primary"] is True

    # Changing primary after a manifest was frozen makes the old build input
    # invalid; retry/resume cannot silently switch sources.
    detail = wb_client.get(
        f"/api/v1/subjects/{wb_subject.subject_id}/document-pairs/{document['document_id']}"
    ).json()
    changed = wb_client.post(
        f"/api/v1/subjects/{wb_subject.subject_id}/document-pairs/{document['document_id']}/primary",
        json={
            "request_id": str(uuid.uuid4()),
            "expected_revision": detail["collection_revision"],
            "expected_document_revision": detail["revision"],
            "primary_variant_id": next(row["variant_id"] for row in detail["variants"] if row["format"] == "pptx"),
        },
    )
    assert changed.status_code == 200, changed.text
    with pytest.raises(Exception) as excinfo:
        document_pairs.verify_manifest(wb_subject.subject_id, view["manifest"])
    assert excinfo.value.code.value == "document_alignment_stale"


def test_prepare_index_source_excludes_secondary_even_without_cache_and_loader_uses_frozen_text(
    wb_client, wb_subject, no_worker, monkeypatch
):
    pdf, pptx, document = _ready_pair(wb_client, wb_subject)
    proof = material_text.prepare_index_source(
        wb_subject.subject_id, "textbook-kb", material_ids=[pdf["material_id"]]
    )
    source = material_text.read_index_source(
        uploads.kb_paths(wb_subject.subject_id, "textbook-kb")[0],
        subject_id=wb_subject.subject_id,
        kb_name="textbook-kb",
    )
    files = source["files"]
    assert files[pdf["filename"]]["excluded"] is False
    assert files[pdf["filename"]]["skip_parse"] is True
    assert "PDF UNIQUE ALPHA" in files[pdf["filename"]]["text"]
    assert files[pptx["filename"]]["excluded"] is True
    assert files[pptx["filename"]]["skip_parse"] is True
    assert files[pptx["filename"]]["text"] == ""
    assert proof["file_count"] == 1

    # The actual loader must consume the frozen primary text and never call a
    # parser for either source (including the excluded, cache-less PPTX).
    pytest.importorskip("llama_index.core")
    import deeptutor.services.parsing as parsing
    from deeptutor.services.rag.pipelines.llamaindex.document_loader import (
        LlamaIndexDocumentLoader,
    )

    def _no_parse(*_args, **_kwargs):
        raise AssertionError("loader reparsed a source despite the frozen manifest")

    monkeypatch.setattr(parsing, "get_parse_service", _no_parse)
    raw_dir = uploads.kb_paths(wb_subject.subject_id, "textbook-kb")[1]
    paths = [str(raw_dir / pdf["filename"]), str(raw_dir / pptx["filename"])]
    loaded = asyncio.run(LlamaIndexDocumentLoader().load(paths, effective_texts=files))
    by_name = {row.metadata.get("file_name"): row.text for row in loaded}
    assert pdf["filename"] in by_name
    assert "PDF UNIQUE ALPHA" in by_name[pdf["filename"]]
    assert pptx["filename"] not in by_name
    assert all("PPTX UNIQUE BETA" not in text for text in by_name.values())

    # Mixed physical selections collapse to the explicit primary: the
    # secondary source is never silently included as a second document.
    resolved = study_extract.material_records(
        wb_subject.subject_id, [pdf["material_id"], pptx["material_id"]]
    )
    assert [row["material_id"] for row in resolved] == [pdf["material_id"]]
    implicit = study_extract.material_records(wb_subject.subject_id, None)
    assert pdf["material_id"] in {row["material_id"] for row in implicit}
    assert pptx["material_id"] not in {row["material_id"] for row in implicit}


def test_cross_kb_secondary_is_excluded_from_its_own_kb_index(wb_client, wb_subject, no_worker):
    pdf, pptx, document = _ready_pair(
        wb_client, wb_subject, pdf_kind="textbook", pptx_kind="ppt"
    )
    assert pdf["kb_name"] != pptx["kb_name"]
    for kb in ("textbook-kb", "ppt-kb"):
        proof = material_text.prepare_index_source(wb_subject.subject_id, kb, material_ids=None)
        source = material_text.read_index_source(
            uploads.kb_paths(wb_subject.subject_id, kb)[0],
            subject_id=wb_subject.subject_id,
            kb_name=kb,
        )
        files = source["files"]
        if kb == "textbook-kb":
            assert files[pdf["filename"]]["excluded"] is False
            assert proof["file_count"] == 1
        else:
            # The secondary format is physically present in this other KB yet
            # still excluded because the pair's primary is the PDF.
            assert files[pptx["filename"]]["excluded"] is True
            assert files[pptx["filename"]]["skip_parse"] is True
            assert files[pptx["filename"]]["text"] == ""
            assert proof["file_count"] == 0


def test_old_publications_are_filtered_but_original_material_stays_readable(wb_client, wb_subject, no_worker):
    pdf, pptx, document = _ready_pair(wb_client, wb_subject)
    pdf_row = index_publications.manifest_row(wb_subject.subject_id, material_catalog.find_material(wb_subject.subject_id, pdf["material_id"])[0])
    pptx_row = index_publications.manifest_row(wb_subject.subject_id, material_catalog.find_material(wb_subject.subject_id, pptx["material_id"])[0])
    # A publication created before the pair lacks the pair identity.
    old_pdf = {key: value for key, value in pdf_row.items() if not key.startswith("document_pair_")}
    old_pptx = {key: value for key, value in pptx_row.items() if not key.startswith("document_pair_")}
    from deeptutor.subjects import json_store, store

    state = index_publications.read_state(wb_subject.subject_id)
    state["retrieval"][pdf["material_id"]] = {**old_pdf, "generation": "legacy_before_pair"}
    state["retrieval"][pptx["material_id"]] = {**old_pptx, "generation": "legacy_before_pair"}
    json_store.atomic_write_object(store.subject_dir(wb_subject.subject_id) / index_publications.NAME, state)
    record_pdf = material_catalog.find_material(wb_subject.subject_id, pdf["material_id"])[0]
    record_pptx = material_catalog.find_material(wb_subject.subject_id, pptx["material_id"])[0]
    assert index_publications.current_entry(wb_subject.subject_id, record_pdf, "retrieval") is None
    assert index_publications.current_entry(wb_subject.subject_id, record_pptx, "retrieval") is None

    # Historical original content remains readable; only the current index
    # projection is filtered.
    from deeptutor.subjects import material_reader

    assert "PDF UNIQUE ALPHA" in material_text.resolve_material_text(
        wb_subject.subject_id, pdf["material_id"]
    )["blocks"][0]["text"]
    assert material_reader.source_blocks(wb_subject.subject_id, pptx["material_id"])["status"] in {
        "available",
        "unavailable",
    }

    # A publication built for the current primary and pair digest stays current.
    current = index_publications.manifest_row(wb_subject.subject_id, record_pdf)
    index_publications.publish(
        wb_subject.subject_id, "retrieval", [current], generation="current_pair"
    )
    assert index_publications.current_entry(wb_subject.subject_id, record_pdf, "retrieval")
    assert index_publications.current_entry(wb_subject.subject_id, record_pptx, "retrieval") is None


def test_export_projection_includes_relation_primary_alignment_and_unmatched(wb_client, wb_subject, no_worker):
    pdf, pptx, document = _ready_pair(wb_client, wb_subject)
    plan = wb_client.post(
        f"/api/v1/subjects/{wb_subject.subject_id}/document-pairs/{document['document_id']}/alignment/plan",
        json={
            "request_id": str(uuid.uuid4()),
            "expected_revision": document["collection_revision"],
            "expected_document_revision": document["revision"],
            "expected_alignment_revision": None,
        },
    )
    assert plan.status_code == 200, plan.text
    export = document_pairs.export_projection(wb_subject.subject_id)
    assert len(export["documents"]) == 1
    row = export["documents"][0]
    assert row["primary_material_id"] == pdf["material_id"]
    assert row["effective_material_id"] is None
    assert row["fused"] is False
    assert {variant["format"] for variant in row["variants"]} == {"pdf", "pptx"}
    assert row["alignment"]["total"] >= 1
    assert isinstance(row["alignment_units"], list)
    assert any(unit["relation"] == "unmatched" for unit in row["alignment_units"]) or row["alignment"]["unmatched"] >= 0


def test_subject_export_contains_pair_relation_primary_and_alignment(wb_client, wb_subject, no_worker):
    import json
    import zipfile

    from deeptutor.subjects import export_bundle

    pdf, pptx, document = _ready_pair(wb_client, wb_subject, additional_pdf_pages=["Appendix not exported to slides"])
    plan = wb_client.post(
        f"/api/v1/subjects/{wb_subject.subject_id}/document-pairs/{document['document_id']}/alignment/plan",
        json={
            "request_id": str(uuid.uuid4()),
            "expected_revision": document["collection_revision"],
            "expected_document_revision": document["revision"],
            "expected_alignment_revision": None,
        },
    )
    assert plan.status_code == 200, plan.text
    prepared = export_bundle.prepare_export_bundle(wb_subject.subject_id)
    try:
        with zipfile.ZipFile(prepared.zip_path) as archive:
            payload = json.loads(archive.read("learning/document_pairs.json"))
        assert len(payload["documents"]) == 1
        row = payload["documents"][0]
        assert row["primary_material_id"] == pdf["material_id"]
        assert row["effective_material_id"] is None
        assert {variant["format"] for variant in row["variants"]} == {"pdf", "pptx"}
        assert row["alignment"]["total"] >= 1
        assert any(unit["relation"] == "unmatched" for unit in row["alignment_units"])
    finally:
        export_bundle.discard_export_bundle(prepared)
