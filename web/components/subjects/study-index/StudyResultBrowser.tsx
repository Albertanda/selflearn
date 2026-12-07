"use client";

import { useRef, useState } from "react";
import { ArrowLeft, BookOpen, Link2, ListChecks, Search } from "lucide-react";
import { useTranslation } from "react-i18next";

import StudyExamPending from "./StudyExamPending";
import SubjectTextRenderer from "@/components/subjects/SubjectTextRenderer";
import {
  MaterialView,
  SourceAnchor,
  SourceResolution,
  StudyConcept,
  StudyConceptDetail,
  StudyQuestion,
  StudyQuestionDetail,
  StudyRelation,
  StudySignal,
  SubjectWorkbenchClient,
  studyLabel,
  sourceFileUrl,
} from "@/lib/subject-workbench";

export type StudyTab = "concepts" | "questions" | "relations";
export type RelationFilter = "" | "proposed" | "confirmed" | "rejected";
export type ManualPredicate = "exercises" | "similar_to" | "same_question";

type Props = {
  client: SubjectWorkbenchClient;
  materials: MaterialView[];
  tab: StudyTab;
  busy: string;
  query: string;
  relationFilter: RelationFilter;
  concepts: StudyConcept[];
  questions: StudyQuestion[];
  relations: StudyRelation[];
  conceptDetail: StudyConceptDetail | null;
  questionDetail: StudyQuestionDetail | null;
  cursors: Record<StudyTab, string | null>;
  manualOpen: boolean;
  manualPredicate: ManualPredicate;
  manualFrom: string;
  manualTo: string;
  onTab: (tab: StudyTab) => void;
  onQuery: (value: string) => void;
  onSearch: () => void;
  onRelationFilter: (value: RelationFilter) => void;
  onOpenConcept: (conceptId: string) => void;
  onOpenQuestion: (questionId: string) => void;
  onClearDetail: () => void;
  onReviewRelation: (relation: StudyRelation, state: "confirmed" | "rejected") => void;
  onReviewSignal: (signal: StudySignal, state: "confirmed" | "rejected") => void;
  onCorrectSame: (relation: StudyRelation) => void;
  onAddWrong: (detail: StudyQuestionDetail) => void;
  onLoadMore: () => void;
  onToggleManual: () => void;
  onManualPredicate: (value: ManualPredicate) => void;
  onManualFrom: (value: string) => void;
  onManualTo: (value: string) => void;
  onSaveManual: () => void;
};

const PREDICATE_LABEL: Record<string, string> = {
  explains: "subjectWorkbench.studyPredicateExplains",
  exercises: "subjectWorkbench.studyPredicateExercises",
  similar_to: "subjectWorkbench.studyPredicateSimilar",
  same_question: "subjectWorkbench.studyPredicateSame",
  exam_signal: "subjectWorkbench.studyPredicateExam",
  wrong_attempt_of: "subjectWorkbench.studyPredicateWrong",
};
const REVIEW_LABEL: Record<string, string> = {
  proposed: "subjectWorkbench.studyProposed",
  confirmed: "subjectWorkbench.studyConfirmed",
  rejected: "subjectWorkbench.studyRejected",
};
const CLAIM_LABEL: Record<string, string> = {
  required: "subjectWorkbench.studyClaimRequired",
  emphasized: "subjectWorkbench.studyClaimEmphasized",
  excluded: "subjectWorkbench.studyClaimExcluded",
  uncertain: "subjectWorkbench.studyClaimUncertain",
};

function anchorWhere(anchor: SourceAnchor, t: (key: string, values?: Record<string, unknown>) => string): string {
  if (anchor.page) return t("subjectUi.anchorPage", {page: anchor.page});
  if (anchor.slide) return t("subjectUi.anchorSlide", {slide: anchor.slide});
  if (anchor.time_range) return t("subjectUi.anchorSeconds", {seconds: Math.floor(anchor.time_range.start_ms / 1000)});
  return anchor.block_id;
}

function statusTone(current: boolean): string {
  return current
    ? "border-emerald-500/40 bg-emerald-500/10 text-emerald-800 dark:text-emerald-200"
    : "border-red-400/40 bg-red-500/10 text-red-700 dark:text-red-300";
}

function LessonSourceLinks({sources}: {sources: SourceResolution["lesson_sources"]}) {
  const {t} = useTranslation();
  const clock = (ms: number) => {const seconds = Math.max(0, Math.floor(ms / 1000)); return `${Math.floor(seconds / 60)}:${String(seconds % 60).padStart(2, "0")}`;};
  if (!sources?.length) return null;
  return <ul className="mt-2 space-y-2 border-t border-[var(--border)] pt-2" data-testid="study-lesson-sources">
    {sources.map((source, index) => <li key={`${source.lecture_id}:${source.block_id}:${index}`} className="break-words text-xs">
      <p>{t("subjectLessonSignals.evidence", {lesson: source.lesson_title_at_extraction, recording: source.recording_name_at_extraction})} · {source.time_range ? `${clock(source.time_range.start_ms)}–${clock(source.time_range.end_ms)}` : t("subjectLessonSignals.noTime")}</p>
      {!source.current && <p className="text-amber-700 dark:text-amber-300">{t("subjectLessonSignals.savedStale")}</p>}
      {!source.snapshot_available && <p className="text-amber-700 dark:text-amber-300">{t("subjectLessons.sourceUnavailable")}</p>}
      {!source.audio_available && source.snapshot_available && <p className="text-[var(--muted-foreground)]">{t("subjectLessons.audioUnavailable")}</p>}
      {source.url && <a href={source.url} target="_blank" rel="noreferrer" className="underline">{t("subjectLessonSignals.openRecording")}</a>}
    </li>)}
  </ul>;
}

export default function StudyResultBrowser({
  client,
  materials,
  tab,
  busy,
  query,
  relationFilter,
  concepts,
  questions,
  relations,
  conceptDetail,
  questionDetail,
  cursors,
  manualOpen,
  manualPredicate,
  manualFrom,
  manualTo,
  onTab,
  onQuery,
  onSearch,
  onRelationFilter,
  onOpenConcept,
  onOpenQuestion,
  onClearDetail,
  onReviewRelation,
  onReviewSignal,
  onCorrectSame,
  onAddWrong,
  onLoadMore,
  onToggleManual,
  onManualPredicate,
  onManualFrom,
  onManualTo,
  onSaveManual,
}: Props) {
  const {t} = useTranslation();
  const listRef = useRef<HTMLDivElement | null>(null);
  const lastFocus = useRef<HTMLElement | null>(null);
  const savedScroll = useRef(0);
  const [mobileDetail, setMobileDetail] = useState(false);
  const detail = tab === "concepts" ? conceptDetail : tab === "questions" ? questionDetail : null;

  function rememberList() {
    savedScroll.current = listRef.current?.scrollTop ?? 0;
    lastFocus.current = document.activeElement instanceof HTMLElement ? document.activeElement : null;
    setMobileDetail(true);
  }

  function backToResults() {
    onClearDetail();
    setMobileDetail(false);
    window.requestAnimationFrame(() => {
      if (listRef.current) listRef.current.scrollTop = savedScroll.current;
      lastFocus.current?.focus();
    });
  }

  function openConcept(conceptId: string) {
    rememberList();
    onOpenConcept(conceptId);
  }

  function openQuestion(questionId: string) {
    rememberList();
    onOpenQuestion(questionId);
  }

  function entityLabel(entity: {kind: string; id: string}): string {
    if (entity.kind === "question") {
      const row = questions.find(item => item.question_id === entity.id);
      return row ? `${row.number ?? ""} ${row.text.slice(0, 60)}` : `${t("subjectWorkbench.studyQuestions")} ${entity.id.slice(0, 12)}`;
    }
    if (entity.kind === "concept") return concepts.find(row => row.concept_id === entity.id)?.name ?? t("subjectWorkbench.studyConcepts");
    if (entity.kind === "material") return materials.find(row => row.material_id === entity.id)?.filename ?? t("subjectWorkbench.source");
    return t(entity.kind === "exam_signal" ? "subjectWorkbench.studyExamSignals" : "subjectWorkbench.studyWrongEntries");
  }

  function openEntity(entity: {kind: string; id: string}) {
    if (entity.kind === "question") {
      onTab("questions");
      openQuestion(entity.id);
    }
    if (entity.kind === "concept") {
      onTab("concepts");
      openConcept(entity.id);
    }
  }

  const total = tab === "concepts" ? concepts.length : tab === "questions" ? questions.length : relations.length;
  const tabs = [
    {key: "concepts" as const, label: t("subjectWorkbench.studyConcepts"), count: concepts.length, icon: BookOpen},
    {key: "questions" as const, label: t("subjectWorkbench.studyQuestions"), count: questions.length, icon: ListChecks},
    {key: "relations" as const, label: t("subjectWorkbench.studyRelations"), count: relations.length, icon: Link2},
  ];
  const selectedId = tab === "concepts" ? conceptDetail?.concept.concept_id : tab === "questions" ? questionDetail?.question.question_id : null;

  return (
    <section className="overflow-hidden rounded-xl border border-[var(--border)] bg-[var(--card)]" data-testid="study-result-browser">
      <div className="border-b border-[var(--border)] p-3">
        <div className="flex flex-wrap items-center gap-1.5" role="tablist" aria-label={t("subjectWorkbench.studyResults")}>
          {tabs.map(({key, label, count, icon: Icon}) => (
            <button
              key={key}
              type="button"
              role="tab"
              id={`study-tab-${key}`}
              aria-selected={tab === key}
              aria-controls="study-result-list-panel"
              tabIndex={tab === key ? 0 : -1}
              onKeyDown={event => {
                const keys = ["concepts", "questions", "relations"] as const;
                const at = keys.indexOf(key);
                const next = event.key === "ArrowRight" ? keys[(at + 1) % keys.length]
                  : event.key === "ArrowLeft" ? keys[(at + keys.length - 1) % keys.length]
                  : event.key === "Home" ? keys[0]
                  : event.key === "End" ? keys[keys.length - 1] : null;
                if (next) {
                  event.preventDefault();
                  document.getElementById(`study-tab-${next}`)?.focus();
                }
              }}
              onClick={() => {
                setMobileDetail(false);
                onTab(key);
                onClearDetail();
              }}
              className={`inline-flex items-center gap-1.5 rounded-lg px-3 py-1.5 text-xs focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--ring)] ${
                tab === key
                  ? "bg-[var(--primary)] text-[var(--primary-foreground)]"
                  : "text-[var(--muted-foreground)] hover:bg-[var(--muted)] hover:text-[var(--foreground)]"
              }`}
              data-testid={`study-tab-${key}`}
            >
              <Icon size={14} aria-hidden />
              <span>{label}</span>
              <span aria-hidden className={`rounded-full px-1 text-[10px] ${tab === key ? "bg-[var(--primary-foreground)]/15" : "bg-[var(--muted)]"}`}>
                {count}
              </span>
            </button>
          ))}
          <span className="ml-auto text-[10px] text-[var(--muted-foreground)]">
            {t("subjectWorkbench.studyLoadedCount", {count: total})}
          </span>
        </div>

        <div className="mt-2 flex flex-wrap items-center gap-2">
          {tab !== "relations" ? (
            <>
              <label className="relative min-w-0 flex-1 sm:max-w-sm">
                <span className="sr-only">{t("subjectWorkbench.studySearch")}</span>
                <Search size={14} className="pointer-events-none absolute left-2.5 top-1/2 -translate-y-1/2 text-[var(--muted-foreground)]" aria-hidden />
                <input
                  value={query}
                  onChange={event => onQuery(event.target.value)}
                  onKeyDown={event => {
                    if (event.key === "Enter") onSearch();
                  }}
                  placeholder={t("subjectWorkbench.studySearch")}
                  className="w-full rounded-md border border-[var(--border)] bg-transparent py-1.5 pl-8 pr-2 text-xs focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--ring)]"
                  data-testid="study-search"
                />
              </label>
              <button
                type="button"
                onClick={onSearch}
                disabled={busy === "search"}
                className="rounded-md border border-[var(--border)] px-2.5 py-1.5 text-xs hover:bg-[var(--muted)] disabled:opacity-50"
                data-testid="study-search-button"
              >
                {t("subjectWorkbench.studySearchButton")}
              </button>
            </>
          ) : (
            <select
              value={relationFilter}
              onChange={event => onRelationFilter(event.target.value as RelationFilter)}
              aria-label={t("subjectWorkbench.studyRelationFilter")}
              className="rounded-md border border-[var(--border)] bg-[var(--card)] px-2 py-1.5 text-xs"
              data-testid="study-relation-filter"
            >
              <option value="">{t("subjectWorkbench.studyAllStates")}</option>
              <option value="proposed">{t("subjectWorkbench.studyProposed")}</option>
              <option value="confirmed">{t("subjectWorkbench.studyConfirmed")}</option>
              <option value="rejected">{t("subjectWorkbench.studyRejected")}</option>
            </select>
          )}
        </div>
      </div>

      <div id="study-result-list-panel" role="tabpanel" aria-labelledby={`study-tab-${tab}`} className="grid min-h-0 lg:grid-cols-[minmax(0,0.9fr)_minmax(0,1.25fr)]">
        <div
          ref={listRef}
          className={`min-w-0 max-h-[65dvh] overflow-y-auto border-b border-[var(--border)] p-2 lg:max-h-[36rem] lg:border-b-0 lg:border-r ${mobileDetail ? "hidden lg:block" : "block"}`}
          data-testid="study-result-list"
        >
          {tab === "concepts" && (
            <div className="space-y-1">
              {concepts.map(concept => (
                <button
                  key={concept.concept_id}
                  type="button"
                  onClick={() => openConcept(concept.concept_id)}
                  aria-pressed={selectedId === concept.concept_id}
                  className={`w-full rounded-lg border px-2.5 py-2 text-left text-xs focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--ring)] ${
                    selectedId === concept.concept_id
                      ? "border-[var(--primary)]/60 bg-[var(--primary)]/10"
                      : "border-transparent hover:border-[var(--border)] hover:bg-[var(--muted)]"
                  }`}
                  data-testid="study-concept-row"
                >
                  <span className="flex min-w-0 items-center gap-1.5">
                    <span className="min-w-0 flex-1 truncate font-medium">{concept.name}</span>
                    <span className="rounded-full bg-[var(--muted)] px-1.5 py-0.5 text-[10px]">{t("subjectWorkbench.studyQuestionCount", {count: concept.question_count})}</span>
                    <span className="rounded-full bg-[var(--muted)] px-1.5 py-0.5 text-[10px]">{t("subjectWorkbench.studyWrongCount", {count: concept.wrong_count})}</span>
                  </span>
                  <span className="mt-1 block text-[10px] text-[var(--muted-foreground)]">
                    {concept.mastery == null ? t("subjectWorkbench.studyUnassessed") : t("subjectWorkbench.studyMastery", {value: concept.mastery})}
                    {" · "}{t("subjectWorkbench.studyExamCount", {count: concept.exam_signal_count})}
                  </span>
                </button>
              ))}
              {concepts.length === 0 && <div className="p-3 text-xs text-[var(--muted-foreground)]">{t("subjectWorkbench.studyNoConcepts")}</div>}
            </div>
          )}

          {tab === "questions" && (
            <div className="space-y-1">
              {questions.map(question => (
                <button
                  key={question.question_id}
                  type="button"
                  onClick={() => openQuestion(question.question_id)}
                  aria-pressed={selectedId === question.question_id}
                  className={`w-full rounded-lg border px-2.5 py-2 text-left text-xs focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--ring)] ${
                    selectedId === question.question_id
                      ? "border-[var(--primary)]/60 bg-[var(--primary)]/10"
                      : "border-transparent hover:border-[var(--border)] hover:bg-[var(--muted)]"
                  }`}
                  data-testid="study-question-row"
                >
                  <span className="flex flex-wrap items-center gap-1">
                    <span className="rounded bg-[var(--muted)] px-1 py-0.5 text-[10px]">{question.number ?? t("subjectWorkbench.studyNumberUnknown")}</span>
                    <span className={question.extraction_status === "complete" ? "text-[10px] text-emerald-700 dark:text-emerald-300" : "text-[10px] text-amber-700 dark:text-amber-300"}>
                      {studyLabel(question.extraction_status, t)}
                    </span>
                  </span>
                  <span className="mt-1 block line-clamp-2 overflow-hidden">
                    <SubjectTextRenderer content={question.text} variant="compact" />
                  </span>
                </button>
              ))}
              {questions.length === 0 && <div className="p-3 text-xs text-[var(--muted-foreground)]">{t("subjectWorkbench.studyNoQuestions")}</div>}
            </div>
          )}

          {tab === "relations" && (
            <div className="space-y-1">
              <button
                type="button"
                onClick={onToggleManual}
                className="mb-1 rounded-md border border-[var(--border)] px-2.5 py-1.5 text-xs hover:bg-[var(--muted)]"
                data-testid="study-manual-toggle"
              >
                {t("subjectWorkbench.studyManualRelation")}
              </button>
              {manualOpen && (
                <div className="space-y-2 rounded-lg border border-[var(--border)] bg-[var(--background)]/50 p-2.5 text-xs" data-testid="study-manual-relation">
                  <div className="text-[var(--muted-foreground)]">{t("subjectWorkbench.studyManualHint")}</div>
                  <select
                    value={manualPredicate}
                    onChange={event => onManualPredicate(event.target.value as ManualPredicate)}
                    className="w-full rounded border border-[var(--border)] bg-[var(--card)] p-1"
                    aria-label={t("subjectWorkbench.studyManualKind")}
                  >
                    {(["exercises", "similar_to", "same_question"] as const).map(kind => (
                      <option key={kind} value={kind}>{t(PREDICATE_LABEL[kind])}</option>
                    ))}
                  </select>
                  <select
                    value={manualFrom}
                    onChange={event => onManualFrom(event.target.value)}
                    className="w-full max-w-full rounded border border-[var(--border)] bg-[var(--card)] p-1"
                    data-testid="study-manual-from"
                    aria-label={t("subjectWorkbench.studyManualFrom")}
                  >
                    <option value="">{t("subjectWorkbench.studySelectQuestion")}</option>
                    {questions.map(row => <option key={row.question_id} value={row.question_id}>{row.text.slice(0, 90)}</option>)}
                  </select>
                  <select
                    value={manualTo}
                    onChange={event => onManualTo(event.target.value)}
                    className="w-full max-w-full rounded border border-[var(--border)] bg-[var(--card)] p-1"
                    data-testid="study-manual-to"
                    aria-label={t("subjectWorkbench.studyManualTo")}
                  >
                    <option value="">{t(manualPredicate === "exercises" ? "subjectWorkbench.studySelectConcept" : "subjectWorkbench.studySelectQuestion")}</option>
                    {manualPredicate === "exercises"
                      ? concepts.map(row => <option key={row.concept_id} value={row.concept_id}>{row.name}</option>)
                      : questions.filter(row => row.question_id !== manualFrom).map(row => <option key={row.question_id} value={row.question_id}>{row.text.slice(0, 90)}</option>)}
                  </select>
                  <button
                    type="button"
                    onClick={onSaveManual}
                    disabled={Boolean(busy) || !manualFrom || !manualTo}
                    className="rounded-md bg-[var(--primary)] px-3 py-1.5 text-[var(--primary-foreground)] disabled:opacity-50"
                    data-testid="study-manual-save"
                  >
                    {t("subjectWorkbench.studyManualSave")}
                  </button>
                </div>
              )}

              {relations.map(relation => (
                <div key={relation.relation_id} className="rounded-lg border border-[var(--border)] p-2.5 text-xs" data-testid="study-relation">
                  <div className="flex flex-wrap items-center gap-1.5">
                    <span className="rounded-full border border-[var(--border)] bg-[var(--secondary)] px-1.5 py-0.5 text-[10px]">
                      {PREDICATE_LABEL[relation.predicate] ? t(PREDICATE_LABEL[relation.predicate]) : relation.predicate}
                    </span>
                    <button type="button" onClick={() => openEntity(relation.from)} className="max-w-52 truncate text-left underline decoration-[var(--border)] underline-offset-2">
                      {entityLabel(relation.from)}
                    </button>
                    <span className="text-[var(--muted-foreground)]">→</span>
                    <button type="button" onClick={() => openEntity(relation.to)} className="max-w-52 truncate text-left underline decoration-[var(--border)] underline-offset-2">
                      {entityLabel(relation.to)}
                    </button>
                    <span className={`rounded-full border px-1.5 py-0.5 text-[10px] ${statusTone(relation.validity === "current")}`}>{studyLabel(relation.validity, t)}</span>
                    <span className="ml-auto text-[10px] text-[var(--muted-foreground)]">{REVIEW_LABEL[relation.review_state] ? t(REVIEW_LABEL[relation.review_state]) : relation.review_state}</span>
                  </div>
                  {relation.source_refs[0] && (
                    <div className="mt-1.5 rounded bg-[var(--muted)] p-2">
                      <div className="flex flex-wrap items-center gap-2">
                        <span className="text-[var(--muted-foreground)]">{anchorWhere(relation.source_refs[0], t)}</span>
                        {relation.validity === "current" && (
                          <a href={sourceFileUrl(client, relation.source_refs[0])} target="_blank" rel="noreferrer" className="ml-auto underline">
                            {t("subjectWorkbench.studyOpenSource")}
                          </a>
                        )}
                      </div>
                      <div className="mt-1 overflow-x-auto">
                        <SubjectTextRenderer content={relation.source_refs[0].quote} variant="compact" />
                      </div>
                    </div>
                  )}
                  {relation.validity === "current" && (
                    <div className="mt-1.5 flex flex-wrap gap-1">
                      <button type="button" onClick={() => onReviewRelation(relation, "confirmed")} disabled={Boolean(busy)} className="rounded bg-emerald-600 px-2 py-0.5 text-[10px] text-white disabled:opacity-40">
                        {t("subjectWorkbench.studyConfirm")}
                      </button>
                      <button type="button" onClick={() => onReviewRelation(relation, "rejected")} disabled={Boolean(busy)} className="rounded border border-red-400/50 px-2 py-0.5 text-[10px] text-red-700 disabled:opacity-40 dark:text-red-300">
                        {t("subjectWorkbench.studyReject")}
                      </button>
                      {relation.predicate === "similar_to" && relation.from.kind === "question" && relation.to.kind === "question" && (
                        <button type="button" onClick={() => onCorrectSame(relation)} disabled={Boolean(busy)} className="rounded border border-[var(--primary)]/50 px-2 py-0.5 text-[10px] disabled:opacity-40">
                          {t("subjectWorkbench.studyCorrectSame")}
                        </button>
                      )}
                    </div>
                  )}
                </div>
              ))}
              {relations.length === 0 && <div className="p-3 text-xs text-[var(--muted-foreground)]">{t("subjectWorkbench.studyNoRelations")}</div>}
            </div>
          )}

          {cursors[tab] && (
            <button
              type="button"
              onClick={onLoadMore}
              disabled={Boolean(busy)}
              className="mt-2 w-full rounded-md border border-[var(--border)] px-2 py-1.5 text-xs hover:bg-[var(--muted)] disabled:opacity-50"
              data-testid="study-load-more"
            >
              {t("subjectWorkbench.loadMore")}
            </button>
          )}
        </div>

        <div
          className={`min-w-0 p-3 ${detail ? "block" : mobileDetail ? "block" : "hidden lg:block"}`}
          data-testid="study-result-detail-pane"
        >
          {(detail || mobileDetail) && (
            <button
              type="button"
              onClick={backToResults}
              className="mb-2 inline-flex items-center gap-1 rounded-md border border-[var(--border)] px-2 py-1 text-xs hover:bg-[var(--muted)] lg:hidden"
              data-testid="study-back-to-results"
            >
              <ArrowLeft size={13} aria-hidden />
              {t("subjectWorkbench.studyBackToList")}
            </button>
          )}

          {tab === "concepts" && (
            conceptDetail ? (
              <div className="space-y-3 text-xs" data-testid="study-concept-detail">
                <div>
                  <div className="text-base font-semibold">{conceptDetail.concept.name}</div>
                  <div className="mt-0.5 text-[var(--muted-foreground)]">
                    {conceptDetail.concept.assessment_status === "unassessed"
                      ? t("subjectWorkbench.studyUnassessed")
                      : (conceptDetail.concept.mastery == null ? t("subjectWorkbench.studyUnassessed") : t("subjectWorkbench.studyMastery", {value: conceptDetail.concept.mastery}))}
                  </div>
                </div>

                <section>
                  <h3 className="font-medium">{t("subjectWorkbench.studySources")}</h3>
                  {conceptDetail.source_links.map((source, index) => (
                    <div key={`${source.anchor.anchor_id}-${index}`} className="mt-1.5 rounded-lg bg-[var(--muted)] p-2">
                      <div className="flex flex-wrap items-center gap-1.5">
                        <span className="text-[var(--muted-foreground)]">{anchorWhere(source.anchor, t)}</span>
                        <span className={`rounded-full border px-1.5 py-0.5 text-[10px] ${statusTone(source.status === "current")}`}>{studyLabel(source.status, t)}</span>
                        {source.url && <a href={source.url} target="_blank" rel="noreferrer" className="ml-auto underline">{t("subjectWorkbench.studyOpenSource")}</a>}
                      </div>
                      <div className="mt-1 overflow-x-auto"><SubjectTextRenderer content={source.anchor.quote} variant="compact" /></div>
                      <LessonSourceLinks sources={source.lesson_sources} />
                    </div>
                  ))}
                  {conceptDetail.source_links.length === 0 && <div className="mt-1 text-[var(--muted-foreground)]">{t("subjectWorkbench.studyNoSource")}</div>}
                </section>

                <section>
                  <h3 className="font-medium">{t("subjectWorkbench.studyExamSignals")}</h3>
                  {conceptDetail.exam_signals.map(signal => (
                    <div key={signal.signal_id} className="mt-1.5 rounded-lg border border-amber-400/40 bg-amber-500/10 p-2 text-amber-900 dark:text-amber-100" data-testid="study-signal">
                      <div className="flex flex-wrap items-center gap-1.5">
                        <span className="rounded-full bg-amber-500/20 px-1.5 py-0.5 text-[10px]">{signal.signal_kind ? t(`subjectWorkbench.signalKind_${signal.signal_kind}`) : CLAIM_LABEL[signal.claim] ? t(CLAIM_LABEL[signal.claim]) : signal.claim}</span>
                        <span className="text-[10px]">{signal.term ?? t("subjectWorkbench.studyTermUnknown")} · {studyLabel(signal.source_status, t)}</span>
                        <span className="ml-auto text-[10px]">{REVIEW_LABEL[signal.review_state] ? t(REVIEW_LABEL[signal.review_state]) : signal.review_state}</span>
                      </div>
                      <div className="mt-1 overflow-x-auto"><SubjectTextRenderer content={signal.quote} variant="compact" /></div>
                      {signal.validity === "current" && signal.source_refs[0] && (
                        <a href={sourceFileUrl(client, signal.source_refs[0])} target="_blank" rel="noreferrer" className="text-[10px] underline">{t("subjectWorkbench.studyOpenSource")}</a>
                      )}
                      {signal.validity === "current" && signal.source_status === "located" && (
                        <div className="mt-1 flex gap-1">
                          <button type="button" onClick={() => onReviewSignal(signal, "confirmed")} disabled={Boolean(busy)} className="rounded bg-emerald-600 px-2 py-0.5 text-[10px] text-white disabled:opacity-40">{t("subjectWorkbench.studyConfirm")}</button>
                          <button type="button" onClick={() => onReviewSignal(signal, "rejected")} disabled={Boolean(busy)} className="rounded border border-red-400/50 px-2 py-0.5 text-[10px] text-red-700 disabled:opacity-40 dark:text-red-300">{t("subjectWorkbench.studyReject")}</button>
                        </div>
                      )}
                    </div>
                  ))}
                  {conceptDetail.exam_signals.length === 0 && <div className="mt-1 text-[var(--muted-foreground)]">{t("subjectWorkbench.studyNoSignals")}</div>}
                </section>

                <section>
                  <h3 className="font-medium">{t("subjectWorkbench.studyQuestions")}</h3>
                  {[...conceptDetail.questions.confirmed, ...conceptDetail.questions.proposed].map(question => (
                    <button
                      key={question.question_id}
                      type="button"
                      onClick={() => { onTab("questions"); openQuestion(question.question_id); }}
                      className="mt-1 block w-full rounded-lg border border-[var(--border)] p-2 text-left hover:bg-[var(--muted)]"
                    >
                      <span className="mr-1 text-[var(--muted-foreground)]">{question.number ?? t("subjectWorkbench.studyNumberUnknown")}</span>
                      <span className="line-clamp-2">{question.text.slice(0, 160)}</span>
                    </button>
                  ))}
                </section>

                {conceptDetail.relations.length > 0 && (
                  <section>
                    <h3 className="font-medium">{t("subjectWorkbench.studyRelations")}</h3>
                    {conceptDetail.relations.map(relation => (
                      <div key={relation.relation_id} className="mt-1 rounded-lg bg-[var(--muted)] p-2">
                        {PREDICATE_LABEL[relation.predicate] ? t(PREDICATE_LABEL[relation.predicate]) : relation.predicate}
                        {" · "}{studyLabel(relation.validity, t)}
                      </div>
                    ))}
                  </section>
                )}

                <section>
                  <h3 className="font-medium">{t("subjectWorkbench.studyWrongEntries")}</h3>
                  {conceptDetail.wrong_entries.map(entry => (
                    <div key={entry.entry_id} className="mt-1 rounded-lg bg-[var(--muted)] p-2">
                      <SubjectTextRenderer content={entry.question.slice(0, 120)} variant="compact" />
                      <span className="text-[var(--muted-foreground)]"> · {studyLabel(entry.status, t)} · {entry.attempt_count}</span>
                    </div>
                  ))}
                  {conceptDetail.wrong_entries.length === 0 && <div className="text-[var(--muted-foreground)]">{t("subjectWorkbench.studyNoWrong")}</div>}
                </section>
              </div>
            ) : (
              <div className="text-xs text-[var(--muted-foreground)]">{t("subjectWorkbench.studySelectConcept")}</div>
            )
          )}

          {tab === "questions" && (
            questionDetail ? (
              <div className="space-y-3 text-xs" data-testid="study-question-detail">
                <div className="flex flex-wrap items-center gap-2">
                  <span className="text-base font-semibold">{questionDetail.question.number ?? t("subjectWorkbench.studyNumberUnknown")}</span>
                  <span className="text-[var(--muted-foreground)]">{studyLabel(questionDetail.question.extraction_status, t)}</span>
                </div>
                <div className="overflow-x-auto"><SubjectTextRenderer content={questionDetail.question.text} variant="compact" /></div>
                <StudyExamPending client={client} hints={questionDetail.exam_pending?.filter(hint =>
                  questionDetail.source_links.some(source => source.status === "current"
                    && source.anchor.material_id === hint.material_id && source.anchor.page === hint.page)
                )} />
                <div className="text-[var(--muted-foreground)]">
                  {questionDetail.source_material.kind === "past_exam"
                    ? `${t("subjectWorkbench.studyPastExam")} · ${questionDetail.source_material.exam_year ?? t("subjectWorkbench.studyYearUnknown")}`
                    : `${questionDetail.source_material.kind ? t(`subjectMaterial.${questionDetail.source_material.kind}`) : t("subjectWorkbench.source")} · ${questionDetail.source_material.filename ?? ""}`}
                  {questionDetail.source_material.derived_source && (
                    <span className="ml-1 rounded-full bg-amber-500/15 px-1.5 py-0.5 text-[10px] text-amber-800 dark:text-amber-200" data-testid="question-derived-source">
                      {t("subjectWorkbench.studyDerivedOcr")} · {t("subjectWorkbench.studyPrepPartial")}
                    </span>
                  )}
                </div>

                <section>
                  <h3 className="font-medium">{t("subjectWorkbench.studyAnswer")}</h3>
                  <div className="mt-1 overflow-x-auto"><SubjectTextRenderer content={questionDetail.question.source_answer ?? t("subjectWorkbench.studyAnswerUnknown")} variant="compact" /></div>
                </section>
                <section>
                  <h3 className="font-medium">{t("subjectWorkbench.studyAnalysis")}</h3>
                  <div className="mt-1 overflow-x-auto"><SubjectTextRenderer content={questionDetail.question.source_analysis ?? t("subjectWorkbench.studyAnalysisUnknown")} variant="compact" /></div>
                </section>

                <section>
                  <h3 className="font-medium">{t("subjectWorkbench.studyConceptCandidates")}</h3>
                  <div className="mt-1 flex flex-wrap gap-1">
                    {questionDetail.concepts.map(concept => (
                      <span key={concept.concept_id} className="rounded-full bg-[var(--muted)] px-2 py-0.5">
                        {concept.name} · {concept.confirmed ? t("subjectWorkbench.studyConfirmed") : t("subjectWorkbench.studyProposed")}
                      </span>
                    ))}
                  </div>
                </section>

                {questionDetail.related_questions.length > 0 && (
                  <section data-testid="study-question-related">
                    <h3 className="font-medium">{t("subjectWorkbench.studyRelations")}</h3>
                    {questionDetail.related_questions.map(relation => (
                      <div key={relation.relation_id} className="mt-1 rounded-lg bg-[var(--muted)] p-2">
                        <span className="mr-1">{PREDICATE_LABEL[relation.predicate] ? t(PREDICATE_LABEL[relation.predicate]) : relation.predicate}</span>
                        <span className={`rounded-full border px-1.5 py-0.5 text-[10px] ${statusTone(relation.validity === "current")}`}>{studyLabel(relation.validity, t)}</span>
                      </div>
                    ))}
                  </section>
                )}

                {questionDetail.exam_signals.length > 0 && (
                  <section data-testid="study-question-signals">
                    <h3 className="font-medium">{t("subjectWorkbench.studyExamSignals")}</h3>
                    {questionDetail.exam_signals.map(signal => (
                      <div key={signal.signal_id} className="mt-1 rounded-lg border border-amber-400/40 bg-amber-500/10 p-2 text-amber-900 dark:text-amber-100">
                        <div className="flex flex-wrap items-center gap-1.5">
                          <span className="rounded-full bg-amber-500/20 px-1.5 py-0.5 text-[10px]">{signal.signal_kind ? t(`subjectWorkbench.signalKind_${signal.signal_kind}`) : CLAIM_LABEL[signal.claim] ? t(CLAIM_LABEL[signal.claim]) : signal.claim}</span>
                          <span className="text-[10px]">{signal.term ?? t("subjectWorkbench.studyTermUnknown")} · {studyLabel(signal.source_status, t)}</span>
                          <span className="ml-auto text-[10px]">{REVIEW_LABEL[signal.review_state] ? t(REVIEW_LABEL[signal.review_state]) : signal.review_state}</span>
                        </div>
                        <div className="mt-1 overflow-x-auto"><SubjectTextRenderer content={signal.quote} variant="compact" /></div>
                      </div>
                    ))}
                  </section>
                )}

                <section>
                  <h3 className="font-medium">{t("subjectWorkbench.studySources")}</h3>
                  {questionDetail.source_links.map((source, index) => (
                    <div key={`${source.anchor.anchor_id}-${index}`} className="mt-1 rounded-lg bg-[var(--muted)] p-2">
                      <div className="flex flex-wrap items-center gap-1.5">
                        <span>{anchorWhere(source.anchor, t)}</span>
                        <span className={`rounded-full border px-1.5 py-0.5 text-[10px] ${statusTone(source.status === "current")}`}>{studyLabel(source.status, t)}</span>
                        {source.url && <a href={source.url} target="_blank" rel="noreferrer" className="ml-auto underline">{t("subjectWorkbench.studyOpenSource")}</a>}
                      </div>
                      <div className="mt-1 overflow-x-auto"><SubjectTextRenderer content={source.anchor.quote} variant="compact" /></div>
                      <LessonSourceLinks sources={source.lesson_sources} />
                    </div>
                  ))}
                </section>

                <button
                  type="button"
                  onClick={() => onAddWrong(questionDetail)}
                  disabled={Boolean(busy)}
                  className="rounded-md bg-amber-600 px-3 py-1.5 text-xs text-white disabled:opacity-50"
                  data-testid="add-question-to-wrong"
                >
                  {t("subjectWorkbench.studyAddWrong")}
                </button>
                <span className="ml-2 text-[10px] text-[var(--muted-foreground)]">{t("subjectWorkbench.studyAddWrongHint")}</span>

                {questionDetail.wrong_entries.length > 0 && (
                  <section>
                    <h3 className="font-medium">{t("subjectWorkbench.studyWrongEntries")}</h3>
                    {questionDetail.wrong_entries.map(entry => (
                      <div key={entry.entry_id} className="mt-1 rounded-lg bg-[var(--muted)] p-2">
                        <SubjectTextRenderer content={entry.question.slice(0, 120)} variant="compact" />
                        <span className="text-[var(--muted-foreground)]"> · {studyLabel(entry.status, t)} · {t("subjectWorkbench.studyAttempts", {count: entry.attempt_count})}</span>
                      </div>
                    ))}
                  </section>
                )}
              </div>
            ) : (
              <div className="text-xs text-[var(--muted-foreground)]">{t("subjectWorkbench.studySelectQuestion")}</div>
            )
          )}

          {tab === "relations" && !detail && (
            <div className="text-xs text-[var(--muted-foreground)]">{t("subjectWorkbench.studyRelationsHint")}</div>
          )}
        </div>
      </div>
    </section>
  );
}
