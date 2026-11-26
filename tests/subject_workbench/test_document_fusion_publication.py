"""DL-04-04/05 one atomic body and one index input."""

from __future__ import annotations

import json
import uuid

import pytest

from deeptutor.subjects import (
    document_fusion, document_fusion_publication as publication, document_pairs,
    index_publications, material_catalog, material_text, study_extract,
)
from deeptutor.subjects.workbench_errors import WorkbenchError
from tests.subject_workbench.test_document_fusion_contracts import _confirm_pair
from tests.subject_workbench.test_document_fusion_rules import _build_with_texts


def _confirmed_and_built(client, subject):
    document, confirmed = _confirm_pair(client, subject)
    result = document_fusion.build_candidates(
        subject.subject_id, document["document_id"], request_id=str(uuid.uuid4()),
        expected_revision=confirmed["document"]["collection_revision"],
        expected_document_revision=confirmed["document"]["revision"],
        expected_alignment_revision=confirmed["alignment"]["revision"],
    )
    return document, confirmed, result


def _publish(client, subject, document, result, **kwargs):
    if kwargs.get("confirm_replace_manual") and "expected_manual_text_revision" not in kwargs:
        kwargs["expected_manual_text_revision"] = document_fusion.read_fusion(subject.subject_id, document["document_id"])["manual_text_revision"]
    return publication.publish(
        subject.subject_id, document["document_id"], request_id=str(uuid.uuid4()),
        expected_fusion_revision=result["fusion_revision"],
        expected_document_revision=result["document_revision"],
        expected_alignment_revision=result["alignment_revision"],
        **kwargs,
    )


def test_publish_is_atomic_one_effective_material_and_one_index_input(wb_client, wb_subject, no_worker):
    document, confirmed, result = _confirmed_and_built(wb_client, wb_subject)
    published = _publish(wb_client, wb_subject, document, result)
    pub = published["publication"]
    effective = pub["effective_material_id"]
    assert effective.startswith("mat_")
    assert pub["derivation_kind"] == "paired_fusion"
    assert publication.pending_transaction(wb_subject.subject_id) is False
    record = material_catalog.find_material(wb_subject.subject_id, effective)[0]
    assert record["representation"] == "document"
    assert record["derivation_kind"] == "paired_fusion"
    assert record["document_id"] == document["document_id"]
    assert record["fusion_publication_id"] == pub["publication_id"]
    assert record["filename"].startswith("pair_")
    assert record["filename"].endswith(".md")
    assert record["storage_path"].startswith("materials/textbook/")
    assert record["raw_path"].startswith("knowledge_bases/textbook-kb/raw/")

    view = document_pairs.get_document(wb_subject.subject_id, document["document_id"])
    assert view["effective_material_id"] == effective
    assert view["fused"] is True
    assert view["index_notice"] == "当前使用已发布的统一正文"
    assert view["fusion_publication_id"] == pub["publication_id"]

    choices = wb_client.get(f"/api/v1/subjects/{wb_subject.subject_id}/index-build-choices").json()["items"]
    choice = next(row for row in choices if row.get("kind") == "document_pair")
    assert choice["build_material_id"] == effective
    assert choice["effective_material_id"] == effective
    assert choice["fused"] is True
    assert set(choice["member_material_ids"]) == {row["material_id"] for row in document["variants"]}

    # Both original physical files are excluded; only the one fused body is
    # present in the study source set.
    records = study_extract.material_records(wb_subject.subject_id, None)
    ids = {row["material_id"] for row in records if isinstance(row, dict)}
    assert effective in ids
    assert not ({row["material_id"] for row in document["variants"]} & ids)

    prepared = material_text.prepare_index_source(
        wb_subject.subject_id, record["kb_name"], material_ids=[effective]
    )
    manifest = json.loads(prepared["manifest"].read_text(encoding="utf-8"))
    fused_file = next(row for row in manifest["files"].values() if row.get("material_id") == effective)
    assert fused_file["excluded"] is False
    assert "Chapter one" in fused_file["text"]
    for variant in document["variants"]:
        original = manifest["files"].get(variant["filename"])
        if original is not None:
            assert original["excluded"] is True

    provenance = publication.provenance(wb_subject.subject_id, document["document_id"])["sidecar"]
    for segment in provenance["segments"]:
        start, end = segment["output_span"]["start"], segment["output_span"]["end"]
        assert segment["output_span"]["unit"] == "codepoint"
        assert end > start
        assert segment["source_regions"]
        assert segment["region_links"] == [] or segment["region_links"]
    body_path = publication.store.subject_dir(wb_subject.subject_id) / "document_fusion_versions" / pub["publication_id"] / "body.md"
    body = body_path.read_text(encoding="utf-8")
    for segment in provenance["segments"]:
        assert body[segment["output_span"]["start"]:segment["output_span"]["end"]]

    row = index_publications.manifest_row(wb_subject.subject_id, record)
    assert row["document_fusion_publication_id"] == pub["publication_id"]
    document_pairs.verify_manifest(wb_subject.subject_id, [row])
    assert document_pairs.publication_current(wb_subject.subject_id, record, row)


def test_manual_text_edit_is_preserved_and_requires_explicit_republish(wb_client, wb_subject, no_worker):
    document, confirmed, result = _confirmed_and_built(wb_client, wb_subject)
    published = _publish(wb_client, wb_subject, document, result)
    effective = published["publication"]["effective_material_id"]
    preview = material_text.resolve_material_text(wb_subject.subject_id, effective)
    material_text.save_material_text(
        wb_subject.subject_id, effective, request_id=str(uuid.uuid4()),
        expected_text_revision=preview["text_revision"],
        expected_material_revision=preview["material_revision"] if "material_revision" in preview else material_catalog.find_material(wb_subject.subject_id, effective)[0]["revision"],
        base_signature=preview["effective_text_signature"],
        blocks=[{"id": "human", "text": "用户人工核对后的正文"}],
    )
    assert publication.active_publication(wb_subject.subject_id, document["document_id"]) is None
    with pytest.raises(WorkbenchError):
        _publish(wb_client, wb_subject, document, result)
    # The human text remains in the effective revision, not silently replaced.
    human = material_text.resolve_material_text(wb_subject.subject_id, effective)
    assert "用户人工核对后的正文" in "\n".join(block["text"] for block in human["blocks"])


def test_partial_publication_requires_explicit_ack_and_keeps_pending_regions(wb_client, wb_subject, no_worker, monkeypatch):
    document, result = _build_with_texts(
        monkeypatch, wb_client, wb_subject,
        ["x_0 = 1", "same second page"], ["x = 1", "same second page"],
    )
    with pytest.raises(WorkbenchError):
        _publish(wb_client, wb_subject, document, result)
    partial = _publish(wb_client, wb_subject, document, result, accept_partial=True)
    assert partial["publication"]["status"] == "partial"
    assert partial["publication"]["coverage"]["pending_segments"] == 1
    sidecar = publication.provenance(wb_subject.subject_id, document["document_id"])["sidecar"]
    assert sidecar["coverage"]["state"] == "partial"
    assert len(sidecar["pending"]) == 1
    assert sidecar["pending"][0]["sources"]


def test_publish_retry_is_idempotent_and_journal_failure_leaves_no_partial_pointer(wb_client, wb_subject, no_worker, monkeypatch):
    document, confirmed, result = _confirmed_and_built(wb_client, wb_subject)
    rid = str(uuid.uuid4())
    first = publication.publish(
        wb_subject.subject_id, document["document_id"], request_id=rid,
        expected_fusion_revision=result["fusion_revision"],
        expected_document_revision=result["document_revision"],
        expected_alignment_revision=result["alignment_revision"],
    )
    second = publication.publish(
        wb_subject.subject_id, document["document_id"], request_id=rid,
        expected_fusion_revision=result["fusion_revision"],
        expected_document_revision=result["document_revision"],
        expected_alignment_revision=result["alignment_revision"],
    )
    assert first["publication"]["publication_id"] == second["publication"]["publication_id"]
    assert second["duplicate"] is False

    # A crash while installing the next publication must restore the previous
    # committed state and leave no pending journal/pointer behind.
    fusion = document_fusion.read_state(wb_subject.subject_id)["documents"][document["document_id"]]
    original_write = publication.atomic_write_text
    calls = {"count": 0}
    def fail_once(path, text):
        calls["count"] += 1
        if calls["count"] == 1:
            raise OSError("simulated disk failure")
        return original_write(path, text)
    monkeypatch.setattr(publication, "atomic_write_text", fail_once)
    with pytest.raises(OSError):
        publication.publish(
            wb_subject.subject_id, document["document_id"], request_id=str(uuid.uuid4()),
            expected_fusion_revision=fusion["revision"],
            expected_document_revision=result["document_revision"],
            expected_alignment_revision=result["alignment_revision"],
            expected_active_publication_id=first["publication"]["publication_id"],
        )
    assert publication.pending_transaction(wb_subject.subject_id) is False
    current = publication.active_publication(wb_subject.subject_id, document["document_id"])
    assert current is not None
    assert current["publication_id"] == first["publication"]["publication_id"]


def test_confirmed_republish_replaces_human_override_and_preserves_old_revision(wb_client, wb_subject, no_worker):
    document, confirmed, result = _confirmed_and_built(wb_client, wb_subject)
    first = _publish(wb_client, wb_subject, document, result)
    effective = first["publication"]["effective_material_id"]
    preview = material_text.resolve_material_text(wb_subject.subject_id, effective)
    human = material_text.save_material_text(
        wb_subject.subject_id, effective, request_id=str(uuid.uuid4()),
        expected_text_revision=preview["text_revision"],
        expected_material_revision=material_catalog.find_material(wb_subject.subject_id, effective)[0]["revision"],
        base_signature=preview["effective_text_signature"],
        blocks=[{"id": "human", "text": "保留但将被确认替换的人工正文"}],
    )
    fusion = document_fusion.read_state(wb_subject.subject_id)["documents"][document["document_id"]]
    with pytest.raises(WorkbenchError):
        publication.publish(
            wb_subject.subject_id, document["document_id"], request_id=str(uuid.uuid4()),
            expected_fusion_revision=fusion["revision"],
            expected_document_revision=result["document_revision"],
            expected_alignment_revision=result["alignment_revision"],
            expected_active_publication_id=first["publication"]["publication_id"],
        )
    replaced = publication.publish(
        wb_subject.subject_id, document["document_id"], request_id=str(uuid.uuid4()),
        expected_fusion_revision=fusion["revision"],
        expected_document_revision=result["document_revision"],
        expected_alignment_revision=result["alignment_revision"],
        expected_active_publication_id=first["publication"]["publication_id"],
        confirm_replace_manual=True,
        expected_manual_text_revision=material_text.current_text_identity(wb_subject.subject_id, effective)["text_revision"],
    )
    assert replaced["publication"]["publication_id"] != first["publication"]["publication_id"]
    current = publication.active_publication(wb_subject.subject_id, document["document_id"])
    assert current is not None
    resolved = material_text.resolve_material_text(wb_subject.subject_id, effective)
    assert resolved["user_edited"] is False
    assert "保留但将被确认替换的人工正文" not in "\n".join(row["text"] for row in resolved["blocks"])
    # The old immutable user revision remains readable.
    old = material_text.read_revision(wb_subject.subject_id, effective, human["text_revision"])
    assert "保留但将被确认替换的人工正文" in "\n".join(row["text"] for row in old["blocks"])


def test_primary_change_does_not_drift_published_material_or_kb(wb_client, wb_subject, no_worker):
    document, confirmed, result = _confirmed_and_built(wb_client, wb_subject)
    published = _publish(wb_client, wb_subject, document, result)
    effective = published["publication"]["effective_material_id"]
    before = material_catalog.find_material(wb_subject.subject_id, effective)[0]
    current = wb_client.get(
        f"/api/v1/subjects/{wb_subject.subject_id}/document-pairs/{document['document_id']}"
    ).json()
    target = next(row for row in current["variants"] if row["format"] == "pptx")
    changed = wb_client.post(
        f"/api/v1/subjects/{wb_subject.subject_id}/document-pairs/{document['document_id']}/primary",
        json={"request_id": str(uuid.uuid4()), "expected_revision": current["collection_revision"],
              "expected_document_revision": current["revision"], "primary_variant_id": target["variant_id"]},
    )
    assert changed.status_code == 200, changed.text
    after = material_catalog.find_material(wb_subject.subject_id, effective)[0]
    assert after["material_id"] == effective
    assert after["filename"] == before["filename"]
    assert after["kb_name"] == before["kb_name"]
    assert after["kind"] == before["kind"]
    rows = material_catalog.effective_materials(wb_subject.subject_id, include_deleted=True)[0]
    fusion_rows = [row for row in rows if row.get("derivation_kind") == "paired_fusion"
                   and row.get("document_id") == document["document_id"]]
    assert len(fusion_rows) == 1
    assert fusion_rows[0]["material_id"] == effective
