"""A changed reading needs two independent, local witnesses and an isolated decision."""

from deeptutor.subjects import courseware_semantics as semantics


SOURCE = "a" * 64
NATIVE = r"$U=e^{ia\xi} d\xi+b$"
OCR = NATIVE.replace("ia", r"i\alpha")


def check(text=OCR, *, objects=None, parser=None, decisions=None, automatic=True):
    i = text.index(r"\alpha")
    j = NATIVE.index("a")
    row = dict(
        source_sha256=SOURCE,
        render_text=NATIVE,
        status="verified",
        slide=1,
        occurrence_id="native1",
        payload_digest="b" * 64,
    )
    return semantics.assess(
        source=SOURCE,
        page=1,
        slide="slide1",
        text=text,
        parser=parser
        if parser is not None
        else dict(
            source_sha256=SOURCE,
            physical_number=1,
            text=NATIVE,
            artifact_sha256="c" * 64,
            engine="mineru",
        ),
        differences=[
            dict(
                code="critical_symbol_difference",
                quoted_text="a",
                transcript_text=r"\alpha",
                candidate_span=dict(start=j, end=j + 1),
                transcript_span=dict(start=i, end=i + 6),
            )
        ],
        objects=[row] if objects is None else objects,
        previews=None,
        evidence={"image_sha256": "d" * 64},
        decisions=decisions or {},
        automatic=automatic,
    )


def test_unique_edit_preserves_original_and_supports_individual_undo():
    corrected, (item,) = check()
    assert corrected == NATIVE and item["status"] == "auto_corrected"
    assert OCR[slice(*item["source_span"])] == item["reading"]
    assert corrected[item["start"] : item["end"]] == item["alternative"]
    for action, expected in (("reopen", "pending"), ("keep", "resolved"), ("adopt", "resolved")):
        text, (after,) = check(decisions={item["issue_id"]: action})
        assert text == (NATIVE if action == "adopt" else OCR)
        assert after["issue_id"] == item["issue_id"] and after["status"] == expected


def test_duplicate_or_unproven_evidence_and_a_manual_choice_do_not_vote():
    row = dict(
        source_sha256=SOURCE,
        render_text=NATIVE,
        status="verified",
        slide=1,
        occurrence_id="native1",
        payload_digest="b" * 64,
    )
    for kw in [
        dict(objects=[]),
        dict(objects=[row, row]),
        dict(objects=[dict(row, slide=2)]),
        dict(objects=[dict(row, source_sha256="0" * 64)]),
        dict(automatic=False),
        dict(
            parser=dict(
                engine="source_ocr",
                source_sha256=SOURCE,
                physical_number=1,
                text=NATIVE,
                artifact_sha256="e" * 64,
            )
        ),
    ]:
        text, (item,) = check(**kw)
        assert text == OCR and item["status"] == "pending"
    # A different local sentence cannot borrow support from a similar formula.
    changed = OCR.replace(r"d\xi+b", r"d\mu+c")
    assert check(changed)[0] == changed


def test_private_use_text_guard_accepts_rare_glyph_and_rejects_broken_stream():
    assert not semantics.damaged_text("Chemical notation: Fe³⁺; ΔH = −72 kJ/mol. \uf040")
    assert not semantics.damaged_text(" ".join(["Ωβ"] * 80))
    assert semantics.damaged_text("\n".join(["\uf03d", "u", "0", "r"] * 10))
    assert not semantics.wmf_lhs(b"not a metafile")


def test_bound_pdf_checks_physical_identity_and_ignores_invisible_ocr(tmp_path, monkeypatch):
    import pymupdf
    from deeptutor.subjects import courseware_reference

    asset = tmp_path / "reference.pdf"
    with pymupdf.open() as doc:
        doc.new_page().insert_text((20, 50), "Legible reference")
        doc.new_page().insert_text((20, 50), "Hidden OCR copy", render_mode=3)
        doc.save(asset)
    ref = {"source_sha256": SOURCE, "pdf_sha256": "e" * 64, "slide_ids": ["s1", "s2"]}
    monkeypatch.setattr(courseware_reference, "bound", lambda *args: (asset, ref))
    records = {
        str(n): {"slide_id": s, "evidence": {"pdf_sha256": "e" * 64, "physical_page": n}}
        for n, s in enumerate(ref["slide_ids"], 1)
    }
    state = {"pages": records, "layout_reference": ref}
    pages = semantics.reference_glyphs("s", {"sha256": SOURCE}, state)
    assert list(pages) == [1] and "Legible" in pages[1]["text"]
    records["1"]["slide_id"] = "other"
    assert not semantics.reference_glyphs("s", {"sha256": SOURCE}, state)


def test_formal_readings_cannot_double_count_one_provenance_hash():
    parser = dict(
        engine="mineru",
        source_sha256=SOURCE,
        physical_number=1,
        text=NATIVE,
        artifact_sha256="b" * 64,
    )
    assert check(parser=parser)[0] == OCR


def test_prose_inside_a_formula_object_does_not_become_an_alternative_equation():
    from deeptutor.subjects import courseware_comparison

    mixed = "Our strategy is to show that the tension is independent of time. T=T(x)"
    rows = [dict(status="verified", render_text=mixed, occurrence_id="object-1")]
    result = courseware_comparison.formula_checks(rows, r"The tension is $T=T(x)$.")
    assert all(i["code"] != "native_formula_conflict" for i in result)
