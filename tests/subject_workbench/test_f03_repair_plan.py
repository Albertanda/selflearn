"""F03-01: selection normalization, long-page admission and derived budgets."""
from __future__ import annotations

import pytest

from deeptutor.subjects import document_recognition, repair_plan
from deeptutor.subjects.workbench_errors import WorkbenchCode, WorkbenchError


def _rows(count: int):
    return [
        {"page": page, "status": "needs_review" if page <= count else "complete", "reason": "quality"}
        for page in range(1, count + 1)
    ]


def test_selection_modes_are_strict_and_legacy_targets_remain_compatible():
    assert repair_plan.normalize_selection(None, legacy_targets=[{"page": 3}])["mode"] == "selected"
    selected = repair_plan.normalize_selection(
        {"mode": "selected", "targets": [{"page": 7}], "prior_job_id": None}
    )
    assert selected["targets"] == [{"page": 7}]
    with pytest.raises(WorkbenchError) as exc:
        repair_plan.normalize_selection({"mode": "all_problems", "targets": [{"page": 1}]})
    assert exc.value.code == WorkbenchCode.INVALID_INPUT
    with pytest.raises(WorkbenchError):
        repair_plan.normalize_selection({"mode": "failed"})
    with pytest.raises(WorkbenchError):
        repair_plan.normalize_selection({"mode": "selected", "targets": []})
    with pytest.raises(WorkbenchError):
        repair_plan.force_value("true")


def test_all_problem_targets_enumerates_more_than_eight_in_physical_order():
    document = {"coverage": {"units": [{"page": page, "state": "needs_review"} for page in range(1, 18)]}}
    targets = repair_plan.all_problem_targets(document, source_suffix=".pdf")
    assert [row["page"] for row in targets] == list(range(1, 18))
    assert len(targets) == 17


def test_default_budget_scales_with_real_target_count_not_old_caps():
    budget = repair_plan.default_budget(17, model_output_limit=None)
    assert budget["version"] == 2
    assert budget["max_wire_calls"] == 34
    assert budget["max_single_output"] == 4096
    assert budget["max_output_tokens"] == 34 * 4096
    assert budget["max_output_tokens"] > 24_576
    unlimited = repair_plan.default_budget(
        17,
        model_output_limit=None,
        explicit={"version": 2, "mode": "unlimited", "max_wire_calls": None,
                  "max_input_tokens": None, "max_output_tokens": None,
                  "max_single_output": 4096, "max_concurrency": 2, "deadline_at": None},
    )
    assert unlimited["mode"] == "unlimited"


def test_failed_targets_exclude_successes_and_keep_target_identity():
    prior = {
        "targets": [
            {"page": 4, "asset_id": None, "bbox": None},
            {"page": 9, "asset_id": None, "bbox": [0.1, 0.1, 0.9, 0.9]},
            {"page": 12, "asset_id": None, "bbox": None},
        ]
    }
    results = [
        {"page": 4, "status": "success"},
        {"page": 9, "status": "failed"},
        {"page": 12, "status": "unprocessed"},
    ]
    failed = repair_plan.failed_targets(prior, results)
    assert [row["page"] for row in failed] == [9, 12]
    assert failed[0]["bbox"] == [0.1, 0.1, 0.9, 0.9]


def test_long_source_pages_are_not_rejected_by_a_global_200_cap():
    assert document_recognition._page_numbers([1, 199, 200, 260]) == [1, 199, 200, 260]
    with pytest.raises(WorkbenchError):
        document_recognition._page_numbers([0])


def test_long_text_pdf_parse_is_split_into_physical_page_batches(tmp_path, monkeypatch):
    import pymupdf

    from deeptutor.subjects import document_recognition

    document = pymupdf.open()
    for index in range(260):
        page = document.new_page()
        page.insert_text((72, 72), f"PAGE {index + 1}")
    source = tmp_path / "long.pdf"
    source.write_bytes(document.tobytes())
    document.close()
    calls: list[list[int]] = []

    def fake_parse(subject_id, job_id, meta, record, path, work_dir, *, request, phase):
        pages = list(meta.get("pages") or [])
        calls.append(pages)
        return {
            "markdown": "x", "blocks": [{"page_idx": 0, "text": "x"}], "asset_dir": None,
            "workdir": None, "cache_hit": False, "local_to_original": None,
            "usage": {"parse_calls": 1, "cache_hits": 0, "fallback_calls": 0},
        }

    monkeypatch.setattr(document_recognition, "_parse_once", fake_parse)
    parsed = document_recognition._parse_text_batches(
        "subject", "job", {"scope": "all"}, {}, source, tmp_path,
        request={"engine": "text_only"},
    )
    assert [len(row) for row in calls] == [32] * 8 + [4]
    assert [row["page_idx"] for row in parsed["blocks"]] == [0, 32, 64, 96, 128, 160, 192, 224, 256]
    assert parsed["batch_count"] == 9
    assert parsed["usage"]["parse_calls"] == 9
