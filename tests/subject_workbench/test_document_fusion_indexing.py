"""DL-04-05/07: one frozen fused input through both index paths and old anchors."""

from __future__ import annotations

import json
import uuid

import pytest

from deeptutor.subjects import (
    document_pairs, index_publications, material_catalog, material_text,
    source_anchors, study_extract, study_index,
)
from deeptutor.subjects.workbench_errors import WorkbenchError
from tests.subject_workbench.test_document_fusion_publication import _confirmed_and_built, _publish


def test_retrieval_manifest_study_sources_and_old_anchor_use_the_same_fused_identity(wb_client, wb_subject, no_worker):
    sid = wb_subject.subject_id
    document, confirmed, result = _confirmed_and_built(wb_client, wb_subject)
    published = _publish(wb_client, wb_subject, document, result)
    effective = published["publication"]["effective_material_id"]
    record = material_catalog.find_material(sid, effective)[0]

    prepared = material_text.prepare_index_source(sid, record["kb_name"])
    manifest = material_text.read_index_source(
        prepared["manifest"].parent, subject_id=sid, kb_name=record["kb_name"]
    )
    included = [row for row in manifest["files"].values() if not row.get("excluded")]
    assert [row["material_id"] for row in included] == [effective]
    assert effective in manifest["text_revisions"]
    assert all(row.get("excluded") is True for row in manifest["files"].values()
               if row.get("material_id") in {v["material_id"] for v in document["variants"]})

    rows = study_extract.material_records(sid, None)
    ids = {row["material_id"] for row in rows if not row.get("deleted")}
    assert effective in ids
    assert not ({variant["material_id"] for variant in document["variants"]} & ids)
    source = {
        "material_id": effective, "material_revision": record["revision"],
        "sha256": record["sha256"],
        "text_revision": material_text.current_text_identity(sid, effective, record=record)["text_revision"],
        "effective_text_signature": material_text.current_text_identity(sid, effective, record=record)["effective_text_signature"],
        **document_pairs.pair_fields_for_record(sid, record),
    }
    job = {"source_set": [source], "metadata": {}}
    study_index._validate_preparation_sources(sid, job)

    current = material_text.resolve_material_text(sid, effective, record=record)
    block = next(row for row in current["blocks"] if row.get("text", "").strip())
    anchor = source_anchors.build_anchor(
        sid, record, block, str(block["text"])[:4000],
    )
    allowed = {
        "anchor_id", "subject_id", "material_id", "material_revision", "artifact_sha256",
        "block_id", "quote", "char_range", "page", "slide", "section", "time_range",
        "parser_position", "validity", "user_edited", "text_revision", "mapping",
    }
    assert set(anchor) <= allowed
    resolved = source_anchors.resolve_anchor(sid, anchor)
    assert resolved["block_text"] == anchor["quote"]

    row = index_publications.manifest_row(sid, record)
    assert row["document_fusion_publication_id"] == published["publication"]["publication_id"]
    document_pairs.verify_manifest(sid, [row])
    # Original physical variants are not current index entries once fused.
    for variant in document["variants"]:
        original = material_catalog.find_material(sid, variant["material_id"])[0]
        assert index_publications.current_entry(sid, original, "study") is None


def test_secondary_edit_invalidates_fused_study_input(wb_client, wb_subject, no_worker):
    sid = wb_subject.subject_id
    document, confirmed, result = _confirmed_and_built(wb_client, wb_subject)
    published = _publish(wb_client, wb_subject, document, result)
    effective = published["publication"]["effective_material_id"]
    record = material_catalog.find_material(sid, effective)[0]
    source = {
        "material_id": effective, "material_revision": record["revision"], "sha256": record["sha256"],
        "text_revision": material_text.current_text_identity(sid, effective, record=record)["text_revision"],
        "effective_text_signature": material_text.current_text_identity(sid, effective, record=record)["effective_text_signature"],
        **document_pairs.pair_fields_for_record(sid, record),
    }
    study_index._validate_preparation_sources(sid, {"source_set": [source], "metadata": {}})
    from tests.subject_workbench.test_document_pair_index_selection import _save_text
    pptx = next(row for row in document["variants"] if row["format"] == "pptx")
    _save_text(wb_subject, {"material_id": pptx["material_id"], "revision": pptx["material_revision"]}, "secondary change")
    with pytest.raises(WorkbenchError):
        study_index._validate_preparation_sources(sid, {"source_set": [source], "metadata": {}})
