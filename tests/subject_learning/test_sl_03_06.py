"""SL-03-06: final UI/wire contract guard for the concise processing surface."""

from __future__ import annotations

import json
from pathlib import Path

from deeptutor.api.routers import subject_learning

ROOT = Path(__file__).resolve().parents[2]
WEB = ROOT / "web"


def _text(relative: str) -> str:
    return (WEB / relative).read_text(encoding="utf-8")


def test_subject_learning_router_keeps_policy_continue_and_update_routes():
    paths = {route.path for route in subject_learning.router.routes}
    assert "/{subject_id}/learning/processing-policy" in paths
    assert "/{subject_id}/learning/pipeline-runs" in paths
    assert "/{subject_id}/learning/updates/{intent_id}" in paths
    assert "/{subject_id}/learning/updates/{intent_id}/retry" in paths
    assert not any(path.endswith("/learning/pipelines/{run_id}") for path in paths), (
        "the existing workbench pipeline GET must remain the single owner"
    )


def test_ui_keeps_actual_reserved_unknown_reused_and_remaining_visible():
    summary = _text("components/subjects/learning/ProcessingSummary.tsx")
    for token in (
        "processing-actual",
        "processing-estimate",
        "processing-reserved",
        "processing-remaining",
        "processing-reused",
        "processing-budget-exhausted",
        "continue-processing",
        "BudgetEditor",
        "continue-budget",
        "continue-submit",
        "unknown_usage_attempts",
        "actual_usage_complete",
        "cache_reused",
    ):
        assert token in summary
    assert "accuracy" not in summary.lower()
    assert "100%" not in summary


def test_text_save_adopt_continue_and_budget_controls_are_wired_to_real_components():
    editor = _text("components/subjects/materials/MaterialTextEditor.tsx")
    recognition = _text("components/subjects/materials/DocumentRecognitionPanel.tsx")
    dialog = _text("components/subjects/study-index/StudyBuildDialog.tsx")
    pipeline = _text("components/subjects/learning/PipelineStatus.tsx")
    assert "save-material-text" in editor
    assert "save-material-text-update" in editor
    assert "retry-material-text-update" in editor
    assert "followup: mode" in editor
    assert "document-adopt-update" in recognition
    assert "followup: updateAfter" in recognition
    assert "BudgetEditor" in dialog
    assert "study-budget-advanced" in dialog
    assert "ProcessingSummary" in pipeline


def test_new_strings_are_present_in_both_languages():
    zh = json.loads((WEB / "locales/zh/app.json").read_text(encoding="utf-8"))
    en = json.loads((WEB / "locales/en/app.json").read_text(encoding="utf-8"))
    keys = [
        "subjectWorkbench.processingSummaryTitle",
        "subjectWorkbench.processingActual",
        "subjectWorkbench.processingReserved",
        "subjectWorkbench.processingRemaining",
        "subjectWorkbench.processingReused",
        "subjectWorkbench.processingContinue",
        "subjectWorkbench.textEditorSaveOnly",
        "subjectWorkbench.textEditorSaveAndUpdate",
        "subjectWorkbench.documentAdoptAndUpdate",
        "subjectWorkbench.studyAdvancedBudget",
    ]
    for key in keys:
        assert key in zh, f"missing zh {key}"
        assert key in en, f"missing en {key}"
        assert zh[key].strip() and en[key].strip()
