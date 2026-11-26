"""Integration checks for the publication-to-retrieval qualification boundary."""
from __future__ import annotations

import asyncio
import json
import uuid

import pytest

from deeptutor.services.rag.pipelines.llamaindex.document_loader import LlamaIndexDocumentLoader
from deeptutor.subjects import material_catalog, material_reader, material_text, uploads
from deeptutor.subjects.learning import initial_publication
from tests.subject_learning.test_sl_02_04 import (
    _fake_parse_cache,
    _pdf,
    _record,
    _upload,
)
from tests.subject_learning.test_sl_02_04 import (
    _reset_uploads as _reset_uploads,
)
from tests.subject_learning.test_sl_02_04 import (
    client as client,
)
from tests.subject_learning.test_sl_02_04 import (
    no_worker as no_worker,
)
from tests.subject_learning.test_sl_02_04 import (
    runtime as runtime,
)
from tests.subject_learning.test_sl_02_04 import (
    subject as subject,
)


def _batch(client, subject, files):
    response = client.post(
        f"/api/v1/subjects/{subject.subject_id}/materials/upload",
        files=[("files", item) for item in files],
        data={"kind": "textbook", "request_id": str(uuid.uuid4()),
              "expected_revision": client.get(f"/api/v1/subjects/{subject.subject_id}").json()["revision"]},
    )
    assert response.status_code == 202, response.text
    return response.json()


def _load(subject, monkeypatch):
    proof = material_text.prepare_index_source(subject.subject_id, "textbook-kb")
    manifest = json.loads(proof["manifest"].read_text())
    loader = LlamaIndexDocumentLoader()

    def forbidden(*args, **kwargs):
        pytest.fail("qualified/excluded overrides must not invoke parsing or image OCR")

    monkeypatch.setattr(loader, "_parse_document", forbidden)
    monkeypatch.setattr(loader, "_index_images", forbidden)
    raw = uploads.kb_paths(subject.subject_id, "textbook-kb", create=False)[1]
    documents = asyncio.run(loader.load(
        [str(raw / name) for name in manifest["files"]], effective_texts=manifest["files"]
    ))
    return manifest, documents


def _publish(subject, body, ids):
    result = initial_publication.publish_after_preparation(
        subject.subject_id, ids, job_id=body["job"]["job_id"], auto_publish=True,
    )
    assert result["status"] == "published", result


def _edit(subject, mid):
    effective = material_text.resolve_material_text(subject.subject_id, mid)
    material_text.save_material_text(
        subject.subject_id, mid, request_id=str(uuid.uuid4()),
        expected_text_revision=effective["text_revision"],
        expected_material_revision=str(_record(subject.subject_id, mid)["revision"]),
        base_signature=effective["effective_text_signature"],
        blocks=[{"id": row["id"], "text": "MANUAL EDIT", "source_block_id": row.get("source_block_id")}
                for row in effective["blocks"]],
    )


def test_mixed_upload_excludes_unqualified_pdf_from_actual_loader(client, subject, no_worker, tmp_path, monkeypatch):
    pdf = _pdf(tmp_path / "unqualified.pdf")
    _batch(client, subject, [("good.txt", b"ONLY GOOD PLAIN TEXT", "text/plain"),
                             ("unqualified.pdf", pdf.read_bytes(), "application/pdf")])
    raw = uploads.kb_paths(subject.subject_id, "textbook-kb", create=False)[1]
    (raw / "orphan.txt").write_text("ORPHAN MUST NOT LEAK", encoding="utf-8")
    manifest, documents = _load(subject, monkeypatch)
    assert manifest["files"]["orphan.txt"]["excluded"] is True
    assert manifest["files"]["orphan.txt"]["skip_parse"] is True
    assert manifest["files"]["orphan.txt"]["text"] == ""
    excluded = manifest["files"]["unqualified.pdf"]
    assert excluded["excluded"] is True
    assert excluded["skip_parse"] is True
    assert excluded["text"] == ""
    assert len(documents) == 1
    assert documents[0].text == "ONLY GOOD PLAIN TEXT"


def test_partial_pdf_loader_uses_only_published_qualified_pages(client, subject, no_worker, tmp_path, monkeypatch):
    pdf = _pdf(tmp_path / "partial.pdf")
    body = _batch(client, subject, [("partial.pdf", pdf.read_bytes(), "application/pdf")])
    mid = body["materials"][0]["material_id"]
    _fake_parse_cache(subject.subject_id, mid)
    _publish(subject, body, [mid])
    manifest, documents = _load(subject, monkeypatch)
    assert manifest["files"]["partial.pdf"]["excluded"] is False
    assert len(documents) == 1
    assert "GOOD PAGE ONE" in documents[0].text
    assert "GOOD PAGE THREE" in documents[0].text
    assert "BAD" not in documents[0].text
    assert "source page" not in documents[0].text


@pytest.mark.parametrize("mutation", ["edit", "delete"])
def test_new_generation_drops_changed_prior_member_without_rebasing(client, subject, no_worker, mutation):
    body = _batch(client, subject, [("first.txt", b"FIRST ORIGINAL", "text/plain"),
                                  ("stable.txt", b"STABLE ORIGINAL", "text/plain"),
                                  ("next.txt", b"NEXT ORIGINAL", "text/plain")])
    ids = {row["filename"]: row["material_id"] for row in body["materials"]}
    first, stable, next_mid = [ids[name] for name in ("first.txt", "stable.txt", "next.txt")]
    _publish(subject, body, [first, stable])
    old = initial_publication.read_publication(subject.subject_id, first)
    stable_old = initial_publication.read_publication(subject.subject_id, stable)
    assert old["current"] is True
    canceled = client.post(
        f"/api/v1/subjects/{subject.subject_id}/jobs/{body['job']['job_id']}/cancel",
        json={"request_id": str(uuid.uuid4()), "expected_revision": body["job"]["revision"]},
    )
    assert canceled.status_code == 202, canceled.text
    if mutation == "edit":
        _edit(subject, first)
        historical = initial_publication.read_publication(subject.subject_id, first)
        assert historical["text_revision"] == old["text_revision"]
        assert historical["current"] is False
    else:
        # Exercise the catalog tombstone used by deletion, without starting a new worker.
        record = _record(subject.subject_id, first)
        material_catalog.mark_replaced_and_deleted(subject.subject_id, material_id=first,
            expected_material_revision=str(record["revision"]), request_id=str(uuid.uuid4()))
    _publish(subject, body, [next_mid])
    artifact = initial_publication.read_generation_artifact(subject.subject_id)
    assert set(artifact["generation"]["effective_text_manifest"]) == {stable, next_mid}
    assert set(artifact["publication"]["materials"]) == {stable, next_mid}
    assert artifact["publication"]["materials"][stable]["text_revision"] == stable_old["text_revision"]
    assert all(not unit.startswith(first + "|") for unit in artifact["generation"]["eligible_units"])
    assert all(not unit.startswith(first + "|") for unit in artifact["generation"]["omitted_units"])


def test_changed_parse_is_candidate_and_does_not_change_pinned_auto_text(client, subject, no_worker, monkeypatch):
    import copy

    body = _upload(client, subject, body=b"PINNED ORIGINAL TEXT")
    mid = body["materials"][0]["material_id"]
    _publish(subject, body, [mid])
    before = material_text.resolve_material_text(subject.subject_id, mid)
    old = initial_publication.read_publication(subject.subject_id, mid)
    projection = copy.deepcopy(material_reader.source_blocks(subject.subject_id, mid))
    projection["blocks"][0]["text"] = "NEW PARSER CANDIDATE TEXT"
    monkeypatch.setattr(material_reader, "source_blocks", lambda *_args, **_kwargs: copy.deepcopy(projection))
    result = initial_publication.publish_after_preparation(
        subject.subject_id, [mid], job_id=body["job"]["job_id"], auto_publish=True,
    )
    assert result["adopted"] is False, result
    after = material_text.resolve_material_text(subject.subject_id, mid)
    assert after["text_revision"] == before["text_revision"]
    assert after["blocks"] == before["blocks"]
    publication = initial_publication.read_publication(subject.subject_id, mid)
    assert publication["candidate_only"] is True
    assert publication["text_revision"] == old["text_revision"]
    assert publication["eligible_units"] == old["eligible_units"]
    manifest, documents = _load(subject, monkeypatch)
    assert len(documents) == 1
    assert documents[0].text == "PINNED ORIGINAL TEXT"
