"""P1-A/B/C local evidence, printed stems and page-conflict preservation."""
from __future__ import annotations

import pymupdf
import pytest

from deeptutor.subjects import document_local_reading, exam_print, material_page_evidence, material_pages
from deeptutor.subjects.workbench_errors import WorkbenchCode, WorkbenchError


def _record(**over):
    base = {"material_id": "mat_test", "filename": "source.pdf", "sha256": "a" * 64,
            "revision": "rev", "kind": "textbook"}
    base.update(over)
    return base


def _projection(text, page=1):
    return {"status": "available", "blocks": [{"id": "blk_1", "page": page, "text": text}],
            "quality_pages": [{"page": page, "status": "needs_review", "reason": "private_use_characters"}]}


def _evidence(kind, text):
    return {"blocks": [text], "provenance": {"kind": kind, "model": kind + "-model",
                                             "receipt": kind + "-receipt"}}


def _fraction_pdf(tmp_path):
    path = tmp_path / "fraction.pdf"
    with pymupdf.open() as pdf:
        page = pdf.new_page(width=300, height=300)
        page.insert_text((40, 80), "P(top card is an Ace) =", fontsize=10)
        page.insert_text((180, 80), "1", fontsize=10)
        page.insert_text((180, 95), "13", fontsize=10)
        page.draw_line((176, 83.2), (190, 83.2), width=.5)
        pdf.save(path)
    return path


def test_fraction_is_rebuilt_from_native_glyphs_bars_and_independent_readings(tmp_path, monkeypatch):
    source = _fraction_pdf(tmp_path)
    monkeypatch.setattr(material_page_evidence, "verify_source", lambda *args: source)
    monkeypatch.setattr(material_page_evidence, "versions", lambda *args: [
        _evidence("layout", "P(top card is an Ace) = 1/13"),
        _evidence("page_image", "P(top card is an Ace) = 1/13"),
    ])
    result = document_local_reading.select("s", _record(), _projection("P(top card is an Ace) = 1\n13 = 4/52"))
    page = result[1]
    assert page["mode"] == "local_fraction_repair"
    assert page["blocks"][0]["text"].startswith("P(top card is an Ace) = 1/13")
    repair = page["repairs"][0]
    assert (repair["numerator"], repair["denominator"]) == ("1", "13")
    assert repair["bar_bbox"] and repair["numerator_bbox"] and repair["denominator_bbox"]
    assert len(repair["evidence"]) == 2


def test_fraction_without_independent_readings_or_with_conflict_remains_candidate(tmp_path, monkeypatch):
    source = _fraction_pdf(tmp_path)
    def unexpected_source_open(*args):
        pytest.fail("A page without a receipt should not open or hash the original PDF")

    monkeypatch.setattr(material_page_evidence, "verify_source", unexpected_source_open)
    monkeypatch.setattr(material_page_evidence, "versions", lambda *args: [])
    assert document_local_reading.select("s", _record(), _projection("P(top card is an Ace) = 1\n13")) == {}

    monkeypatch.setattr(material_page_evidence, "verify_source", lambda *args: source)
    monkeypatch.setattr(material_page_evidence, "versions", lambda *args: [
        _evidence("layout", "P(top card is an Ace) = 1/12"),
    ])
    assert document_local_reading.select("s", _record(), _projection("P(top card is an Ace) = 1\n13")) == {}


def test_relation_lines_keep_panels_units_and_material_roles():
    caption = "(ａ)—̇ε ＝０\U001001b0１ｓ－１ꎻ(ｂ)—̇ε ＝０\U001001b0２ｓ－１."
    rows = document_local_reading._line_relations(
        caption.replace("\U001001b0", "."), {"text": caption, "bbox": [1, 2, 3, 4]}
    )
    assert [(row["panel"], row["values"][0]["value"], row["values"][0]["unit"]) for row in rows] == [
        ("a", "0.1", "s-1"), ("b", "0.2", "s-1")
    ]
    body = ("再结晶激活能Ｑｄ为２１１.４３ｋＪ/ ｍｏｌ. 保持其他成分不变，"
            "将实验钢中的Ｔｉ换为相同质量分数的Ｎｂ，其激活能为４３０ｋＪ/ ｍｏｌ")
    assert document_local_reading._value_assignments(document_local_reading._normalize_unit_spacing(body)) == [
        {"value": "211.43", "unit": "kJ/mol", "context": "再结晶激活能Qd为"},
        {"value": "430", "unit": "kJ/mol", "context": "保持其他成分不变,将实验钢中的Ti换为相同质量分数的Nb,其激活能为"},
    ]


def test_printed_exam_draft_uses_only_verified_print_stems(tmp_path, monkeypatch):
    source = tmp_path / "exam.pdf"
    source.write_bytes(b"%PDF-1.4\n")
    record = _record(kind="past_exam", filename="exam.pdf")
    print_row = {
        "id": "exam_print", "order": 0, "question": "1.", "role": "stem", "script": "print",
        "text": "(10 points) Find the equation through (1, 1, -1) and the plane y = -2.",
        "bbox": [0.1, 0.1, 0.9, 0.14], "context_bbox": [0.1, 0.1, 0.9, 0.4],
        "evidence": [{"receipt_sha256": "r" * 64, "image_sha256": "i" * 64, "model": "local"}],
    }
    hand = {
        "id": "exam_hand", "order": 1, "question": "", "role": "answer", "script": "handwriting",
        "text": "Paraboloid", "bbox": [0.2, 0.5, 0.4, 0.55], "context_bbox": [0.1, 0.1, 0.9, 0.6],
        "evidence": [{"receipt_sha256": "r" * 64, "image_sha256": "i" * 64, "model": "local"}],
    }
    monkeypatch.setattr(exam_print, "printed_draft", exam_print.printed_draft)
    from deeptutor.subjects import exam_rows

    monkeypatch.setattr(exam_rows, "readings", lambda *args: [print_row, hand])
    monkeypatch.setattr(material_page_evidence, "verify_source", lambda *args: source)
    monkeypatch.setattr(material_page_evidence, "versions", lambda *args: [{
        "blocks": ["Prof. Example", "1. " + print_row["text"], "$$ paraboloid $$"],
        "geometry": [
            {"text": "Prof. Example", "bbox": [.1, .02, .4, .05], "label": "header"},
            {"text": "1. " + print_row["text"], "bbox": [.09, .09, .92, .16], "label": "text"},
            {"text": "$$ paraboloid $$", "bbox": [.2, .5, .6, .58], "label": "display_formula"},
        ],
        "provenance": {"kind": "local_layout", "model": "PaddleOCR", "receipt": "p" * 64},
    }])
    draft = exam_print.printed_draft("s", record, 1)
    assert draft and draft["complete"]
    assert "Paraboloid" not in draft["text"]
    assert [row["row_id"] for row in draft["questions"][0]["rows"]] == ["exam_print"]
    assert draft["blocks"][0]["source_refs"][0]["bbox"] == print_row["bbox"]


def test_whole_page_edit_rebinds_or_refuses_exam_decisions_without_losing_them():
    applied = "【1. · 答案 · 手写】 Paraboloid"
    entry = {"exam_decisions": {"exam_1": {
        "block_id": "old-block", "before": "old", "applied": applied,
        "added": False, "page": 2, "attribution": {"question": "1.", "role": "answer", "script": "handwriting"},
    }}}
    blocks = [{"id": "page_2_new", "text": "printed stem\n" + applied}]
    material_pages._preserve_exam_decisions(entry, blocks, "edit_and_confirm")
    assert entry["exam_decisions"]["exam_1"]["block_id"] == "page_2_new"
    assert entry["exam_decision_history"][-1]["to_block_id"] == "page_2_new"

    unchanged = {"exam_decisions": {"exam_1": {"block_id": "old", "before": "old", "applied": applied,
                                               "added": False, "page": 2}}}
    with pytest.raises(WorkbenchError) as caught:
        material_pages._preserve_exam_decisions(unchanged, [{"id": "candidate", "text": "different page"}],
                                                "adopt_candidate")
    assert caught.value.code == WorkbenchCode.REVISION_CONFLICT
    assert "exam_1" in caught.value.detail
    assert unchanged["exam_decisions"]["exam_1"]["block_id"] == "old"


def test_fraction_conflict_in_separate_receipt_blocks_automatic_rewrite(tmp_path, monkeypatch):
    source = _fraction_pdf(tmp_path)
    monkeypatch.setattr(material_page_evidence, "verify_source", lambda *args: source)
    monkeypatch.setattr(material_page_evidence, "versions", lambda *args: [
        _evidence("layout", "P(top card is an Ace) = 1/13"),
        _evidence("page_image", "P(top card is an Ace) = 1/12"),
    ])
    projection = _projection("P(top card is an Ace) = 1\n13")
    assert document_local_reading.select("s", _record(), projection) == {}


def test_fraction_repair_preserves_original_untouched_blocks(tmp_path, monkeypatch):
    source = _fraction_pdf(tmp_path)
    monkeypatch.setattr(material_page_evidence, "verify_source", lambda *args: source)
    monkeypatch.setattr(material_page_evidence, "versions", lambda *args: [
        _evidence("page_image", "P(top card is an Ace) = 1/13"),
    ])
    projection = _projection("P(top card is an Ace) = 1\n13")
    other = {"id": "next", "page": 1, "text": "A separate question on the same page."}
    projection["blocks"].append(other)
    result = document_local_reading.select("s", _record(), projection)[1]
    assert result["blocks"][1] == other
    assert result["omitted"][0]["source_block_ids"] == ["blk_1"]


def test_figure_quantity_receipt_has_to_bind_figure_panel_value_and_unit():
    panel = {"role": "figure_panel", "figure": "2", "panel": "a", "values": [{
        "value": "0.1", "unit": "s-1",
    }]}
    matches = document_local_reading._receipt_relations
    assert list(matches("Fig. 3\n(a) 0.1 s⁻¹ (b) 0.2 s⁻¹", panel)) == []
    assert list(matches("Fig. 2\n(a) 0.2 s⁻¹ (b) 0.1 s⁻¹", panel)) == [[("0.2", "s-1")]]
    assert list(matches("Fig. 2\n(a) 0.1 % (b) 0.2 s⁻¹", panel)) == [[("0.1", "%")]]
    assert list(matches("Fig. 2\n(a) 0.1 (b) 0.2 s⁻¹", panel)) == []
    assert list(matches("Fig. 2\n(a) 0.1 s⁻¹ (b) 0.2 s⁻¹", panel)) == [[("0.1", "s-1")]]


def test_figure_quantity_does_not_join_arbitrarily_spaced_digits():
    figure = {
        "role": "figure_body", "figure": "4", "context": "图4 变形温度1050 °C，应变速率0.1 s-1",
        "values": [{"value": "1050", "unit": "°C"}, {"value": "0.1", "unit": "s-1"}],
    }
    matches = document_local_reading._receipt_relations
    expected = [("1050", "°c"), ("0.1", "s-1")]
    assert expected in list(matches("图 4 变形温度 1 050 °C，应变速率 0.1 s⁻¹", figure))
    assert expected not in list(matches("图 4 变形温度 1 0 5 0 °C，应变速率 0.1 s⁻¹", figure))


def test_figure_repair_leaves_unverified_decimal_on_the_same_line(monkeypatch):
    reading = document_local_reading
    raw = "图4给出了1050 ℃下以0\U001001b01s−1的应变速率,其它0\U001001b09"
    receipt = "图4给出了1050 ℃下以0.1s−1的应变速率"
    native_line = {"text": raw, "bbox": [1, 2, 120, 20]}
    monkeypatch.setattr(reading, "_native_lines", lambda _page: [native_line])
    monkeypatch.setattr(reading, "_native_decimal_boxes", lambda *_: [[5, 7, 6, 8], [7, 7, 8, 8]])
    monkeypatch.setattr(reading, "_figure_region", lambda *_: {"number": "4"})
    with pymupdf.open() as document:
        page = document.new_page()
        blocks = [{"id": "source", "text": raw, "page": 1}]
        result = reading._relation_page_body(page, _record(), 1, blocks, [_evidence("page_image", receipt)])
    assert result["blocks"][0]["text"].endswith("0\U001001b09")
    assert "0.1s−1" in result["blocks"][0]["text"]
    assert len(result["repairs"]) == 1


@pytest.mark.parametrize("negative", [r"-\frac{1}{13}", r"\frac{−1}{13}", "−1/13"])
def test_fraction_signed_competitor_stays_in_review(tmp_path, monkeypatch, negative):
    source = _fraction_pdf(tmp_path)
    monkeypatch.setattr(material_page_evidence, "verify_source", lambda *args: source)
    monkeypatch.setattr(material_page_evidence, "versions", lambda *args: [
        _evidence("layout", "P(top card is an Ace) = 1/13"),
        _evidence("page_image", "P(top card is an Ace) = " + negative),
    ])
    projection = _projection("P(top card is an Ace) = 1\n13")
    assert document_local_reading.select("s", _record(), projection) == {}
