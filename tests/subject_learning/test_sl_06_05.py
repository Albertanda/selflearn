"""SL-06-05: static cross-language wiring for the subject-wide search surface."""

from __future__ import annotations

import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def _read(relative: str) -> str:
    return (ROOT / relative).read_text(encoding="utf-8")


def test_search_is_hosted_in_the_existing_study_entry_and_reuses_source_preview():
    component = _read("web/components/subjects/learning/SubjectSearch.tsx")
    panel = _read("web/components/subjects/study-index/StudyIndexPanel.tsx")
    navigation = _read("web/lib/subject-ui-navigation.ts")
    assert 'data-testid="subject-search"' in component
    assert "client.searchSubject(" in component
    assert "MaterialTextPreview" in component
    assert "SubjectTextRenderer" in component
    assert "riskMode" in component
    assert "requestLeave" in component
    assert "<SubjectSearch" in panel
    assert "<ConceptReview" in panel
    assert 'SUBJECT_TABS = ["materials", "study", "wrong", "exam", "summary"]' in navigation
    assert "window.location" not in component


def test_query_page_contract_and_bilingual_labels_stay_in_step():
    learning = _read("web/lib/subject-learning.ts")
    workbench = _read("web/lib/subject-workbench.ts")
    router = _read("deeptutor/api/routers/subject_learning.py")
    assert "validateQueryPage" in learning
    assert "risk_mode?: boolean" in learning
    assert "async searchSubject(" in workbench
    assert "/learning/query" in workbench
    assert '"/{subject_id}/learning/query"' in router
    for language in ("zh", "en"):
        payload = json.loads((ROOT / "web/locales" / language / "app.json").read_text(encoding="utf-8"))
        for key in (
            "subjectSearch.title",
            "subjectSearch.emptyHint",
            "subjectSearch.reasonNoEvidence",
            "subjectSearch.riskNotice",
        ):
            assert key in payload, (language, key)
