"""A page draft and a published pair must resolve to one authoritative index input."""

import uuid

import pytest

from deeptutor.subjects import courseware_drafts as drafts, document_fusion_publication as publications
from deeptutor.subjects import document_fusion, document_pairs, material_catalog, material_text, store, study_extract
from deeptutor.subjects.workbench_errors import WorkbenchError
from tests.subject_workbench import test_document_alignment as alignment_fixture
from tests.subject_workbench.test_document_fusion_publication import _confirmed_and_built, _publish


def test_draft_confirmation_changes_only_the_paired_index_source(wb_client, wb_subject, no_worker, monkeypatch):
    sid = wb_subject.subject_id
    upload = alignment_fixture._upload
    # Both formats belong to a single item of courseware.
    monkeypatch.setattr(alignment_fixture, "_upload", lambda c, s, files: upload(c, s, files, kind="ppt"))
    pair, _, built = _confirmed_and_built(wb_client, wb_subject)
    # Choose the actual PPTX reading on a page of the PDF-primary pair.
    did = pair["document_id"]
    current = document_fusion.read_fusion(sid, did)
    seg = current["units"][0]["segments"][0]
    slide = next(c for c in seg["candidates"] if c["source_unit_refs"][0]["unit_kind"] == "slide")
    changed = document_fusion.save_selections(sid, did, request_id=str(uuid.uuid4()),
        expected_fusion_revision=current["fusion_revision"], expected_document_revision=current["document_revision"],
        expected_alignment_revision=current["alignment_revision"], changes=[{
            "action":"select", "candidate_id":slide["candidate_id"], "segment_id":seg["segment_id"],
            "logical_unit_id":seg["logical_unit_id"]}])
    built = {**built, "fusion_revision":changed["fusion_revision"]}
    old = _publish(wb_client, wb_subject, pair, built)["publication"]
    did = pair["document_id"]
    primary_id = pair["primary_material_id"]
    primary = material_catalog.find_material(sid, primary_id)[0]
    secondary = next(v for v in pair["variants"] if v["material_id"] != primary_id)
    original_file = store.subject_dir(sid) / "document_fusion_versions" / old["publication_id"] / "body.md"
    original = original_file.read_bytes()
    unchanged = upload(wb_client, wb_subject, [
        ("independent.pdf", alignment_fixture._pdf_bytes(["Unrelated document"]), "application/pdf"),
    ])[0]["material_id"]

    def choice():
        return next(r for r in document_pairs.index_choices(sid) if r["document_id"] == did)

    def retrieval():
        prepared = material_text.prepare_index_source(sid, primary["kb_name"])
        manifest = material_text.read_index_source(prepared["manifest"].parent, subject_id=sid, kb_name=primary["kb_name"])
        return [r for r in manifest["files"].values() if not r.get("excluded")]

    def learning():
        return {r["material_id"] for r in study_extract.material_records(sid, None)}

    assert choice()["build_material_id"] == old["effective_material_id"]
    assert {r["material_id"] for r in retrieval()} == {old["effective_material_id"]}
    before = learning()
    assert unchanged in before
    for variant in (primary, material_catalog.find_material(sid, secondary["material_id"])[0]):
        drafts.begin(sid, variant, total_pages=2, legacy=True)
        for n in (1, 2):
            drafts.record_page(sid, variant["material_id"], source_revision=variant["revision"],
                               source_sha256=variant["sha256"], physical_page=n,
                               text=f"Replacement page {n}", status="success")
    snap = drafts.view(sid, primary_id)
    assert all(any(c["method"] == "published" for c in page["candidates"].values()) for page in snap["pages"])
    assert choice()["build_material_id"] == old["effective_material_id"]
    assert learning() == before
    other = drafts.view(sid, secondary["material_id"])
    with pytest.raises(WorkbenchError):
        drafts.publish(sid, secondary["material_id"], expected_revision=other["revision"],
                       request_id=str(uuid.uuid4()), accept_partial=True)
    for i in (1, 2):
        snap = drafts.edit_page(sid, primary_id, i, text=f"Confirmed source text page {i}",
                                expected_revision=snap["revision"])
    rid = str(uuid.uuid4())
    new = drafts.publish(sid, primary_id, expected_revision=snap["revision"], request_id=rid, accept_partial=True)
    assert drafts.publish(sid, primary_id, expected_revision=snap["revision"], request_id=rid,
                          accept_partial=True) == new
    assert publications.active_publication(sid, did) is None
    assert choice()["build_material_id"] == primary_id
    included = retrieval()
    assert [r["material_id"] for r in included] == [primary_id]
    assert all(f"Confirmed source text page {i}" in included[0]["text"] for i in (1, 2))
    assert learning() == before - {old["effective_material_id"]} | {primary_id}
    assert old["publication_id"] in {p["publication_id"] for p in publications.read(sid, did)["history"]}
    with pytest.raises(WorkbenchError):
        study_extract.material_records(sid, [old["effective_material_id"]])
    assert original_file.read_bytes() == original
    # Later normal edits descend from the confirmation; they cannot revive the superseded pair.
    from tests.subject_workbench.test_document_pair_index_selection import _save_text
    _save_text(wb_subject, primary, "A later correction to the authoritative material")
    assert choice()["build_material_id"] == primary_id
    assert [r["material_id"] for r in retrieval()] == [primary_id]
    assert old["effective_material_id"] not in learning()
