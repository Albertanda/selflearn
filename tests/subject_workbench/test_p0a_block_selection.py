"""P0-A: page-warning selection is local, evidence-bound and publication-safe."""
from __future__ import annotations

import pymupdf

import pytest

from deeptutor.subjects import document_block_selection as selection
from deeptutor.subjects import material_page_evidence, material_text
from deeptutor.subjects.learning.initial_publication import _eligible


def record() -> dict:
    return {"material_id": "mat_test", "filename": "source.pdf", "sha256": "a" * 64, "revision": "rev"}


def projection(*, reason: str, text: str) -> dict:
    return {
        "status": "available",
        "quality_pages": [{"page": 1, "status": "warning" if reason != "unprocessed_visual" else "needs_review",
                           "reason": reason, "page_idx": 0}],
        "blocks": [{"id": "blk_1", "page": 1, "text": text}],
        "coverage": {"total": 1, "complete": True},
    }


def evidence(kind: str, text: str) -> dict:
    return {"candidate_id": f"{kind}-id", "blocks": [text],
            "provenance": {"kind": kind, "receipt": f"{kind}-receipt", "model": kind}}


@pytest.fixture
def source_pdf(tmp_path, monkeypatch):
    def write(text, *, covered=None):
        file = tmp_path / "verified.pdf"
        with pymupdf.open() as pdf:
            page = pdf.new_page()
            if covered:
                page.draw_rect((30, 105, 450, 140), fill=(.8, .8, .8))
                page.insert_text((50, 124), covered)
            page.insert_text((50, 80), text)
            pdf.save(file)
        monkeypatch.setattr(material_page_evidence, "verify_source", lambda *args: file)
    return write


def test_minor_replacement_selects_only_corroborated_clean_paragraph(monkeypatch, source_pdf):
    clean = "A complete clean paragraph with a condition."
    damaged = "Bad \ufffd paragraph."
    source_pdf(clean)
    monkeypatch.setattr(material_page_evidence, "versions", lambda *args: [
        evidence("layout", clean), evidence("local_layout", clean), evidence("page_image", clean),
        evidence("layout", damaged), evidence("local_layout", damaged),
    ])
    result = selection.select("s", record(), projection(reason="replacement_characters_minor",
                                                        text=f"{clean}\n{damaged}"))
    assert list(result) == [1]
    assert result[1]["mode"] == "corroborated_paragraphs"
    assert [row["text"] for row in result[1]["blocks"]] == [clean]
    assert all(row["mapping"] == "quality_region" for row in result[1]["blocks"])


def test_replacement_without_independent_evidence_remains_candidate(monkeypatch):
    monkeypatch.setattr(material_page_evidence, "versions", lambda *args: [])
    assert selection.select("s", record(), projection(reason="replacement_characters_minor",
                                                      text="A \ufffd damaged page.")) == {}


def test_visual_only_warning_requires_a_matching_native_observation(monkeypatch, source_pdf):
    source_pdf("Body text.")
    monkeypatch.setattr(material_page_evidence, "versions", lambda *args: [])
    assert selection.select("s", record(), projection(reason="unprocessed_visual", text="Body text.")) == {}
    monkeypatch.setattr(material_page_evidence, "versions", lambda *args: [evidence("page_image", "Body text.")])
    result = selection.select("s", record(), projection(reason="unprocessed_visual", text="Body text."))
    assert result[1]["mode"] == "native_prose"
    assert result[1]["blocks"][0]["text"] == "Body text."
    assert result[1]["reason"] == "unprocessed_visual"


def test_selection_is_not_invoked_for_error_pages_or_other_formats(monkeypatch):
    monkeypatch.setattr(material_page_evidence, "versions", lambda *args: [evidence("layout", "Body text.")])
    assert selection.select("s", record(), projection(reason="replacement_characters", text="Body text.")) == {}
    assert selection.select("s", record() | {"filename": "source.docx"},
                            projection(reason="unprocessed_visual", text="Body text.")) == {}


def test_eligible_uses_selection_and_preserves_omission_contract(monkeypatch):
    selected = {"id": "sel_1", "text": "Clean paragraph.", "source_block_id": "blk_1",
                "page": 1, "mapping": "quality_region"}
    monkeypatch.setattr(selection, "select", lambda *args: {
        1: {"revision": "selrev", "mode": "whole_text", "reason": "unprocessed_visual",
            "blocks": [selected], "omitted": [], "candidate": []}
    })
    blocks, units, omitted = _eligible("mat_test", projection(reason="unprocessed_visual", text="Old text."),
                                       subject_id="s", record=record())
    assert [row["id"] for row in blocks] == ["sel_1"]
    assert units == ["mat_test|page:1"]
    assert omitted == []


def test_auto_block_preserves_quality_region_mapping(monkeypatch):
    monkeypatch.setattr(material_text.material_reader, "source_blocks", lambda *args: {})
    block = material_text._auto_block({"id": "sel_1", "text": "x", "page": 1,
                                       "mapping": "quality_region", "source_block_id": "blk_1"})
    assert block["mapping"] == "quality_region"
    assert block["source_block_id"] == "blk_1"



def test_visual_warning_does_not_admit_unrelated_or_graphic_text(monkeypatch, source_pdf):
    clean = "A paragraph printed outside the figure."
    figure = "A label in the figure."
    source_pdf(clean, covered=figure)
    monkeypatch.setattr(material_page_evidence, "versions", lambda *args: [
        evidence("layout", clean), evidence("layout", figure),
        evidence("page_image", "Unrelated content"),
    ])
    data = projection(reason="unprocessed_visual", text=f"{figure}\n{clean}")
    derived = selection.select("s", record(), data)[1]
    assert [row["text"] for row in derived["blocks"]] == [clean]
    assert derived["blocks"][0]["source_range"] == {"start": len(figure) + 1, "end": len(figure) + len(clean) + 1, "unit": "codepoint"}
    data["quality_pages"][0]["reasons"] = ["unprocessed_visual", "source_text_unreliable"]
    assert selection.select("s", record(), data) == {}


def test_recovery_keeps_signs_and_anchors_the_actual_block(monkeypatch, source_pdf):
    original = "Use x > 1 for this condition."
    source_pdf(original)
    data = projection(reason="replacement_characters_minor", text="Noise in \ufffd the first source.")
    data["blocks"].append({"page": 1, "id": "blk_2", "text": original})
    monkeypatch.setattr(material_page_evidence, "versions", lambda *args: [
        evidence("layout", "Use x 1 for this condition."), evidence("local_layout", "Use x 1 for this condition."),
    ])
    assert selection.select("s", record(), data) == {}
    duplicate_source = evidence("page_image", original)
    duplicate_source["provenance"].update(model="layout", receipt="layout-receipt")
    monkeypatch.setattr(material_page_evidence, "versions", lambda *args: [
        evidence("layout", original), duplicate_source,
    ])
    assert selection.select("s", record(), data) == {}
    monkeypatch.setattr(material_page_evidence, "versions", lambda *args: [
        evidence("layout", original), evidence("page_image", original),
    ])
    recovered = selection.select("s", record(), data)[1]["blocks"][0]
    assert recovered["source_block_id"] == "blk_2"
    assert recovered["text"] == original
    assert material_text._auto_block(recovered)["source_range"] == {"start": 0, "end": len(original), "unit": "codepoint"}


def test_recovery_does_not_join_two_source_blocks(monkeypatch, source_pdf):
    text = "The first phrase continues with a separate source block."
    source_pdf(text)
    data = projection(reason="replacement_characters_minor", text="The first phrase")
    data["blocks"].append({"page": 1, "id": "blk_2", "text": "continues with a separate source block."})
    monkeypatch.setattr(material_page_evidence, "versions", lambda *args: [
        evidence("layout", text), evidence("page_image", text),
    ])
    assert selection.select("s", record(), data) == {}



def test_selected_passage_reopens_verified_original_span(wb_subject, monkeypatch):
    from deeptutor.subjects import material_reader, source_anchors

    sid = wb_subject.subject_id
    item = record() | {"material_id": "mat_" + "a" * 32}
    revision = "txtrev_" + "b" * 32
    source = {"id": "blk_1", "text": "Print: The selected passage.", "page": 6}
    block = {"id": "selection", "text": "The selected passage.", "page": 6,
             "text_revision": revision, "mapping": "quality_region",
             "source_block_id": source["id"],
             "source_range": {"start": 7, "end": len(source["text"]), "unit": "codepoint"}}
    projection = {"status": "available", "blocks": [block], "text_revision": revision,
                  "source_sha256": item["sha256"]}
    monkeypatch.setattr(source_anchors, "_current_record", lambda *args: item)
    monkeypatch.setattr(material_text, "resolve_material_text", lambda *args, **kwargs: projection)
    monkeypatch.setattr(material_reader, "source_blocks", lambda *args: {"blocks": [source]})
    anchor = source_anchors.build_anchor(sid, item, block, block["text"])

    assert source_anchors.resolve_anchor(sid, anchor)["url"].endswith("/file#page=6")
    source["page"] = 7
    assert source_anchors.resolve_anchor(sid, anchor)["url"].endswith("/text-preview")



def test_citation_quality_allows_formal_selected_prose_only():
    from deeptutor.subjects.learning import concepts

    view = projection(reason="unprocessed_visual", text="Evidence outside the figure.")
    view["formal_published"] = True
    original = view["blocks"][0]
    selected = selection._selected_block(original, 0, len(original["text"]), 1, "unprocessed_visual")

    assert not concepts._block_fact_eligible(view, original)
    assert concepts._block_fact_eligible(view, selected)
    assert not concepts._block_fact_eligible(view, selected | {"source_range": None})
    assert not concepts._block_fact_eligible(view | {"formal_published": False}, selected)
