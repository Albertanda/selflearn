"""SL-05-06: UI contract checks that do not require a browser process."""

from __future__ import annotations

import json
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
WEB = REPO / "web"


def _read(relative: str) -> str:
    return (WEB / relative).read_text(encoding="utf-8")


def test_canonical_panel_is_in_the_existing_study_entry_and_keeps_five_tabs():
    page = _read("app/(workspace)/subjects/[id]/page.tsx")
    panel = _read("components/subjects/study-index/StudyIndexPanel.tsx")
    nav = _read("lib/subject-ui-navigation.ts")
    assert '<StudyIndexPanel' in page
    assert '<ConceptReview' in panel
    assert 'courseFilter={courseFilter}' in panel
    assert 'SUBJECT_TABS = ["materials", "study", "wrong", "exam", "summary"]' in nav


def test_canonical_components_show_source_evidence_missing_warnings_and_review_dialog():
    concept = _read("components/subjects/learning/ConceptReview.tsx")
    question = _read("components/subjects/learning/QuestionViewer.tsx")
    relation = _read("components/subjects/learning/RelationReview.tsx")
    for marker in (
        'canonical-study-panel',
        'canonical-source-mention',
        'canonical-merge-open',
        'canonical-split-open',
        'canonical-undo-operation',
        'canonical-tab-${key}',
    ):
        assert marker in concept
    for marker in (
        'canonical-question-viewer',
        'canonical-question-missing',
        'canonical-answer-null',
        'source_links',
        'SubjectTextRenderer',
    ):
        assert marker in question
    for marker in (
        'canonical-review-dialog',
        'canonical-allow-high-risk',
        'canonical-review-confirm',
        'canonical-review-reject',
        'canonical-review-undo',
    ):
        assert marker in relation
    # No raw HTML injection in these rendering surfaces.
    for source in (concept, question, relation):
        assert "dangerouslySetInnerHTML" not in source


def test_canonical_translations_are_present_in_both_languages():
    zh = json.loads(_read("locales/zh/app.json"))
    en = json.loads(_read("locales/en/app.json"))
    keys = {key for key in zh if key.startswith("canonicalStudy.")}
    assert keys
    assert keys == {key for key in en if key.startswith("canonicalStudy.")}
    for key in (
        "canonicalStudy.title",
        "canonicalStudy.merge",
        "canonicalStudy.split",
        "canonicalStudy.batchReview",
        "canonicalStudy.highRisk",
        "canonicalStudy.incompleteTitle",
        "canonicalStudy.noSourceAnswer",
    ):
        assert key in keys
    assert zh["canonicalStudy.highRisk"] != en["canonicalStudy.highRisk"]


def test_wrongbook_resolver_has_chapter_concept_filter_and_source_return():
    source = _read("components/subjects/wrongbook/WrongBookQuestionLink.tsx")
    for marker in (
        'wrong-question-chapter',
        'wrong-question-concept',
        'wrong-question-view-original',
        'wrong-question-back',
        'QuestionViewer',
        'wrongLinkLegacy',
        'unmappedQuestion',
    ):
        assert marker in source
