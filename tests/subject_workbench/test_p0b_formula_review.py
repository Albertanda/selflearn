"""P0-B: formula rows, server digest and the page-review pointer barrier."""
from __future__ import annotations

import pytest

from deeptutor.subjects import formula_review, material_pages, material_text
from deeptutor.subjects.workbench_errors import WorkbenchError, WorkbenchCode


def test_visual_rows_preserve_fraction_jump_and_latex_conditions():
    text = r"""F_n(x)=
\begin{cases}
0 & x<336 \\
\frac{1}{10} & 336\le x<338 \quad (\text{跳跃 } \frac{1}{10}) \\
1 & x\ge 345 \quad (\text{跳跃 } \frac{1}{10})
\end{cases}"""
    rows, prefix = formula_review._visual_rows(text)
    assert prefix == "F_n(x)="
    assert len(rows) == 3
    assert rows[0]["condition"] == {"lower": None, "upper": 336, "left_closed": False, "right_closed": False}
    assert rows[1]["value"] == "1/10" and rows[1]["note"] == {"numerator": "1", "denominator": "10"}
    assert rows[2]["condition"]["lower"] == 345 and rows[2]["condition"]["upper"] is None


def test_condition_keeps_open_and_closed_endpoints():
    assert formula_review._condition("340 ≤x <342") == {
        "lower": 340, "upper": 342, "left_closed": True, "right_closed": False,
    }
    assert formula_review._condition("x<336") == {
        "lower": None, "upper": 336, "left_closed": False, "right_closed": False,
    }
    assert formula_review._condition("x\\ge 345") == {
        "lower": 345, "upper": None, "left_closed": True, "right_closed": False,
    }


def test_unresolved_render_uses_native_text_and_explicit_warning():
    page = {"page": 176, "prefix": "F_n(x)=", "lines": [
        {"decision": "keep", "render_text": "0 & x<336", "native_text": "0 x<336"},
        {"decision": "unresolved", "render_text": "wrong", "native_text": "3/10 340≤x<342"},
    ]}
    rendered = formula_review._render_page(page)
    assert "3/10 340≤x<342" in rendered
    assert "wrong" not in rendered
    assert "待核对" in rendered


def test_formula_revision_changes_with_a_line_decision():
    lines = [{"line_id": "l1", "bbox": [0, 0, 1, 1], "value": "1/10",
              "condition": {"lower": 1, "upper": 2, "left_closed": True, "right_closed": False},
              "note": None, "evidence": [], "decision": "keep"}]
    record = {"material_id": "m", "sha256": "a" * 64, "revision": "r"}
    first = formula_review._revision(record, 1, lines, ["b"])
    lines[0]["decision"] = "unresolved"
    second = formula_review._revision(record, 1, lines, ["b"])
    assert first != second


def test_apply_to_blocks_refuses_unresolved_without_partial(monkeypatch):
    record = {"material_id": "m", "sha256": "a" * 64, "revision": "r"}
    page_state = {"page": 1, "block_ids": ["b1"], "prefix": "F=", "lines": [
        {"decision": "unresolved", "native_text": "x", "render_text": "x"},
    ]}
    block = {"id": "b1", "page": 1, "text": "old"}
    page_state["block_sha256"] = formula_review._digest(block["text"])
    monkeypatch.setattr(formula_review, "_read", lambda *args: {"pages": {"1": page_state}})
    monkeypatch.setattr(formula_review, "_verify_binding", lambda *args: None)
    monkeypatch.setattr(formula_review.material_reader, "source_blocks", lambda *args: {})
    with pytest.raises(ValueError, match="formula_unresolved"):
        formula_review.apply_to_blocks("s", record, [block], accept_partial=False)
    from deeptutor.subjects import courseware_publication

    [pending], warnings = formula_review.apply_to_blocks("s", record, [block], accept_partial=True)
    assert warnings == ["formula_page:1"]
    assert courseware_publication.guarded(pending)
    extracted = courseware_publication.guarded_output(
        {"questions": [{"source_refs": [{"block_id": "b1", "quote": "x"}],
                        "source_answer": "an unverified answer"}]},
        {"blocks": [pending]},
        {"b1": pending},
    )
    assert extracted["questions"][0]["source_answer"] is None


def test_page_review_guard_raises_before_any_pointer_write(wb_client, wb_subject, tmp_path, monkeypatch):
    from tests.subject_workbench.test_sd04_pages import _prepare

    row, _ = _prepare(wb_client, wb_subject, tmp_path, pages=2)
    sid, mid = wb_subject.subject_id, row["material_id"]
    full = material_pages.document_preview(sid, mid, limit=30)
    before = material_text.read_state(sid).get("materials", {}).get(mid)
    monkeypatch.setattr(formula_review, "requires_guard", lambda *args: True)
    with pytest.raises(WorkbenchError) as exc:
        material_pages.review_page(
            sid, mid, request_id=str(__import__("uuid").uuid4()),
            expected_material_revision=full["material_revision"],
            expected_source_sha256=full["source_sha256"],
            expected_parse_revision=full["parse_revision"],
            expected_effective_text_signature=full["effective_text_signature"],
            locator={"page": 1}, action="confirm",
        )
    assert exc.value.code == WorkbenchCode.FORMULA_REVIEW_REQUIRED
    assert material_text.read_state(sid).get("materials", {}).get(mid) == before


def test_visual_acceptance_does_not_infer_last_row_literals_or_drop_conditions():
    rows, _ = formula_review._visual_rows(r"""f(x)=
\begin{cases}
3 & x>2 \\
? & x\ge 3 \\
2 & x <= -0.5 \\
6 & x<4 \quad (\pmod{11})
\end{cases}""")
    assert rows[0]["value"] == "3" and not rows[0]["condition"]["left_closed"]
    assert rows[1]["value"] is None and not rows[1]["supported"]
    assert rows[2]["condition"]["upper"] == "-0.5" and rows[2]["condition"]["right_closed"]
    assert not rows[3]["supported"]
    assert formula_review._condition("0<x<10 outside this case") is None


def test_unique_formula_block_binding():
    formula = {"id": "main", "page": 1, "kind": "formula",
               "text": r"$$f(x)=\begin{cases}1 & x<0\end{cases}$$"}
    prose = {"id": "prose", "page": 1, "text": formula["text"]}
    duplicate = dict(formula, id="second")
    assert formula_review._formula_target({"blocks": [formula, prose]}, 1, "f(x)=") == formula
    assert formula_review._formula_target({"blocks": [formula, duplicate]}, 1, "f(x)=") is None


def test_row_edit_revision_undo_and_retry_preserve_source(wb_subject, monkeypatch):
    from copy import deepcopy

    sid = wb_subject.subject_id
    record = {"material_id": "test", "sha256": "a" * 64, "revision": "r", "kind": "textbook",
              "filename": "test.pdf"}
    original = "2 & x>3"
    row = {"line_id": "line", "native_render": original, "render_text": original, "decision": "unresolved",
           "agreement": "missing", "default_decision": "unresolved", "evidence": []}
    page = {"page": 1, "block_ids": ["block"], "block_sha256": "b", "parse_identity": "p",
            "material_revision": record["revision"], "lines": [row]}
    formula_review._refresh(page, record)
    state = {"schema_version": 1, "pages": {"1": page}}
    monkeypatch.setattr(formula_review, "_context", lambda *args: (state, page))
    monkeypatch.setattr(formula_review, "_read", lambda *args: state)
    monkeypatch.setattr(formula_review, "_write", lambda *args: None)
    monkeypatch.setattr(formula_review, "_build_page", lambda *args: deepcopy(
        {**page, "lines": [{**row, "decision": "unresolved", "render_text": original}]}))
    monkeypatch.setattr("deeptutor.subjects.material_catalog.find_material", lambda *args: (record, None, None))

    def decide(decision, text=None, revision=None):
        return formula_review.decide(sid, record, 1, line_id="line", decision=decision, text=text,
                                     expected_revision=revision or page["formula_review_revision"])

    first = decide("replace", "3 & x>3")["page"]["formula_review_revision"]
    second = decide("replace", "4 & x>3")["page"]["formula_review_revision"]
    assert first != second
    with pytest.raises(ValueError, match="stale_formula_review"):
        decide("auto", revision=first)
    with pytest.raises(ValueError, match="replacement_must_be_single_row"):
        decide("replace", "3 & x>3\n4 & x>4")
    replayed = formula_review.register_visual(sid, record, 1, "", {})["lines"][0]
    assert replayed["decision"] == "replace" and replayed["render_text"] == "4 & x>3"
    # The newly imported snapshot has replaced the in-memory page.
    page = state["pages"]["1"]
    row = page["lines"][0]
    result = decide("auto")["page"]
    assert result["unresolved_count"] == 1 and result["lines"][0]["render_text"] == original


def test_confirmed_formula_anchor_resolves_source_page(wb_subject, monkeypatch):
    from deeptutor.subjects import source_anchors

    sid = wb_subject.subject_id
    record = {"material_id": "mat_" + "d" * 32, "sha256": "a" * 64, "revision": "r"}
    revision = "txtrev_" + "b" * 32
    block = {"id": "equation", "text": "3 & x>2", "page": 6, "text_revision": revision,
             "mapping": "quality_region", "source_block_id": "equation"}
    projection = {"status": "available", "blocks": [block], "text_revision": revision,
                  "source_sha256": record["sha256"], "formula_review_revision": "f"}
    monkeypatch.setattr(source_anchors, "_current_record", lambda *args: record)
    monkeypatch.setattr(material_text, "resolve_material_text", lambda *args, **kwargs: projection)
    anchor = source_anchors.build_anchor(sid, record, block, "3 & x>2")

    assert source_anchors.resolve_anchor(sid, anchor)["url"].endswith("/file#page=6")
    projection["formula_review_revision"] = None
    assert source_anchors.resolve_anchor(sid, anchor)["url"].endswith("/text-preview")
    projection["text_revision"] = "txtrev_" + "c" * 32
    assert source_anchors.resolve_anchor(sid, anchor)["status"] == "stale"
