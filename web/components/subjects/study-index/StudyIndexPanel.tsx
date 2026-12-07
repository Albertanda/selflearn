"use client";

import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { Coins, ListPlus, RefreshCw, Sparkles } from "lucide-react";
import { useTranslation } from "react-i18next";

import { apiFetch } from "@/lib/api";
import {
  filterStudyConcepts,
  filterStudyQuestions,
  filterStudyRelations,
  type CourseFilter,
} from "@/lib/subject-course";
import { useSubjectMemory } from "@/hooks/useSubjectUiState";
import {
  JobView,
  MaterialItemView,
  MaterialView,
  StudyConcept,
  StudyConceptDetail,
  StudyQuestion,
  StudyQuestionDetail,
  StudyRelation,
  StudySignal,
  StudyStatus,
  SUBJECT_META_CHANGED_EVENT,
  type BudgetSettings,
  SubjectWorkbenchClient,
  eligibleStudyMaterials,
} from "@/lib/subject-workbench";

import BudgetSettingsDialog from "@/components/subjects/learning/BudgetSettingsDialog";
import ConceptReview from "@/components/subjects/learning/ConceptReview";
import SubjectSearch from "@/components/subjects/learning/SubjectSearch";

import StudyBuildDialog from "./StudyBuildDialog";
import StudyResultBrowser, {
  type ManualPredicate,
  type RelationFilter,
  type StudyTab,
} from "./StudyResultBrowser";
import StudyTaskSummary from "./StudyTaskSummary";
import StudyExamPending from "./StudyExamPending";

type Props = {
  subjectId: string;
  courseFilter?: CourseFilter | null;
  onChanged?: () => void;
};

const ACTIVE_JOB = new Set(["queued", "running"]);

function message(error: unknown, fallback: string): string {
  if (error instanceof Error && error.message) return error.message;
  return fallback;
}

export default function StudyIndexPanel({ subjectId, courseFilter = null, onChanged }: Props) {
  const {t} = useTranslation();
  const clientRef = useRef(new SubjectWorkbenchClient(apiFetch, subjectId));
  if (clientRef.current.subjectId !== subjectId) {
    clientRef.current = new SubjectWorkbenchClient(apiFetch, subjectId);
  }
  const client = clientRef.current;
  const mounted = useRef(true);
  const detailGeneration = useRef(0);
  const listGeneration = useRef(0);
  const catalogScope = useRef<string | null>(null);
  const [canonicalAvailable, setCanonicalAvailable] = useState(false);
  const [status, setStatus] = useState<StudyStatus | null>(null);
  const [materials, setMaterials] = useState<MaterialView[]>([]);
  const [items, setItems] = useState<MaterialItemView[]>([]);
  // null means never initialized; [] is an explicit user choice and must not
  // silently become "all materials" on a refresh or tab remount.
  const [selectedMemory, setSelectedMemory] = useSubjectMemory<string[] | null>("study-material-selection", null);
  const selectedIds = selectedMemory ?? [];
  const setSelectedIds = useCallback((next: string[] | ((previous: string[]) => string[])) => {
    setSelectedMemory(previous => typeof next === "function" ? next(previous ?? []) : next);
  }, [setSelectedMemory]);
  const [tab, setTab] = useSubjectMemory<StudyTab>("study-results-tab", "concepts");
  const [concepts, setConcepts] = useState<StudyConcept[]>([]);
  const [questions, setQuestions] = useState<StudyQuestion[]>([]);
  const [relations, setRelations] = useState<StudyRelation[]>([]);
  const [relationFilter, setRelationFilter] = useSubjectMemory<RelationFilter>("study-relation-filter", "");
  const [conceptDetail, setConceptDetail] = useState<StudyConceptDetail | null>(null);
  const [questionDetail, setQuestionDetail] = useState<StudyQuestionDetail | null>(null);
  const [query, setQuery] = useSubjectMemory<string>("study-search", "");
  const [activeJob, setActiveJob] = useState<JobView | null>(null);
  const [busy, setBusy] = useState("");
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const [cursors, setCursors] = useState<Record<StudyTab, string | null>>({concepts: null, questions: null, relations: null});
  const [manualOpen, setManualOpen] = useState(false);
  const [manualPredicate, setManualPredicate] = useState<ManualPredicate>("exercises");
  const [manualFrom, setManualFrom] = useState("");
  const [manualTo, setManualTo] = useState("");
  const [allowQualityReview, setAllowQualityReview] = useState(false);
  const [buildOpen, setBuildOpen] = useState(false);
  const [budgetSettings, setBudgetSettings] = useState<BudgetSettings | null>(null);
  const [budgetSettingsOpen, setBudgetSettingsOpen] = useState(false);

  const eligible = useMemo(() => eligibleStudyMaterials(materials), [materials]);

  const filtered = useMemo(() => {
    if (!courseFilter) return {concepts, questions, relations};
    return {
      concepts: filterStudyConcepts(concepts, courseFilter),
      questions: filterStudyQuestions(questions, courseFilter),
      relations: filterStudyRelations(relations, courseFilter),
    };
  }, [concepts, questions, relations, courseFilter]);

  const loadStatus = useCallback(async (): Promise<StudyStatus | null> => {
    try {
      const next = await client.getStudyStatus();
      if (!mounted.current) return null;
      setStatus(next);
      return next;
    } catch (failure) {
      if (mounted.current) setError(message(failure, t("subjectUi.actionFailed")));
      return null;
    }
  }, [client, t]);

  const loadCatalog = useCallback(async () => {
    try {
      const [page, itemPage] = await Promise.all([
        client.listAllMaterials(),
        client.listMaterialItems(),
      ]);
      if (!mounted.current) return;
      setMaterials(page.items);
      setItems(itemPage.items);
      const rows = eligibleStudyMaterials(page.items);
      const scope = JSON.stringify(rows.map(row => [row.material_id, row.revision]).sort((a,b) => a[0].localeCompare(b[0])));
      if (catalogScope.current !== scope) setAllowQualityReview(false);
      catalogScope.current = scope;
      setSelectedMemory(previous => previous === null
        ? rows.map(row => row.material_id)
        : previous.filter(id => rows.some(row => row.material_id === id)));
    } catch (failure) {
      if (mounted.current) setError(message(failure, t("subjectUi.actionFailed")));
    }
  }, [client, setSelectedMemory, t]);

  const loadLists = useCallback(async (nextStatus: StudyStatus | null = status) => {
    const ticket = ++listGeneration.current;
    if (!nextStatus?.published) {
      setConcepts([]);
      setQuestions([]);
      setRelations([]);
      return;
    }
    try {
      const [conceptPage, questionPage, relationPage] = await Promise.all([
        client.listStudyConcepts({q: query || undefined, limit: 100}),
        client.listStudyQuestions({q: query || undefined, limit: 100}),
        client.listStudyRelations({
          ...(relationFilter ? {reviewState: relationFilter} : {}),
          limit: 100,
        }),
      ]);
      if (!mounted.current || ticket !== listGeneration.current) return;
      setConcepts(conceptPage.items);
      setQuestions(questionPage.items);
      setRelations(relationPage.items);
      setCursors({concepts: conceptPage.next_cursor, questions: questionPage.next_cursor, relations: relationPage.next_cursor});
    } catch (failure) {
      if (mounted.current && ticket === listGeneration.current) setError(message(failure, t("subjectUi.actionFailed")));
    }
  }, [client, query, relationFilter, status, t]);

  const loadListsRef = useRef(loadLists);
  loadListsRef.current = loadLists;
  const loadBudgetSettings = useCallback(async () => {
    try {
      const next = await client.getBudgetSettings();
      if (mounted.current) setBudgetSettings(next);
    } catch {
      // An older server may not have the settings route yet. The build dialog
      // still starts from the local defaults and the actual POST is authoritative.
    }
  }, [client]);

  const loadAll = useCallback(async () => {
    const next = await loadStatus();
    await loadCatalog();
    await loadListsRef.current(next);
    await loadBudgetSettings();
  }, [loadStatus, loadCatalog, loadBudgetSettings]);

  useEffect(() => {
    mounted.current = true;
    void loadAll();
    return () => { mounted.current = false; detailGeneration.current += 1; listGeneration.current += 1; };
    // The client identity is replaced when subjectId changes.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [subjectId]);

  useEffect(() => {
    const refreshItems = () => {
      void loadCatalog();
      void loadStatus();
    };
    window.addEventListener(SUBJECT_META_CHANGED_EVENT, refreshItems);
    return () => window.removeEventListener(SUBJECT_META_CHANGED_EVENT, refreshItems);
  }, [loadCatalog, loadStatus]);

  const latestJob = status?.latest_job ?? null;
  useEffect(() => {
    if (!latestJob || !ACTIVE_JOB.has(latestJob.status)) {
      setActiveJob(null);
      return;
    }
    setActiveJob(latestJob);
  }, [latestJob]);

  const activeJobId = activeJob?.job_id ?? null;
  useEffect(() => {
    if (!activeJobId) return;
    let cancelled = false;
    const timer = window.setInterval(() => {
      void (async () => {
        try {
          const next = await client.getJob(activeJobId);
          if (cancelled || !mounted.current) return;
          setActiveJob(next.job);
          if (!ACTIVE_JOB.has(next.job.status)) {
            window.clearInterval(timer);
            const statusPage = await loadStatus();
            await loadLists(statusPage);
            await loadCatalog();
            onChanged?.();
          }
        } catch {
          // A transient polling failure leaves the durable job untouched.
        }
      })();
    }, 1500);
    return () => { cancelled = true; window.clearInterval(timer); };
  }, [activeJobId, client, loadStatus, loadLists, loadCatalog, onChanged]);

  const latest = activeJob ?? status?.latest_job ?? null;

  async function build(budget?: Record<string, unknown>): Promise<boolean> {
    if (!status || selectedIds.length === 0) {
      setError(t("subjectWorkbench.studySelectAtLeastOne"));
      return false;
    }
    setBusy("build");
    setError("");
    try {
      const result = await client.createStudyJob({
        expectedRevision: status.revision,
        materialIds: selectedIds,
        allowQualityReview,
        budget,
      });
      if (!mounted.current) return false;
      setActiveJob(result.job);
      setBuildOpen(false);
      await loadStatus();
      setNotice(t("subjectWorkbench.studyBuildQueued"));
      return true;
    } catch (failure) {
      setError(message(failure, t("subjectUi.actionFailed")));
      return false;
    } finally {
      if (mounted.current) setBusy("");
    }
  }

  async function retryPartial(job: JobView) {
    setBusy("retry");
    setError("");
    try {
      const result = await client.retryJob(job.job_id, job.revision);
      if (!mounted.current) return;
      setActiveJob(result.job);
      await loadStatus();
      setNotice(t("subjectWorkbench.studyPartialRetryQueued"));
    } catch (failure) {
      setError(message(failure, t("subjectUi.actionFailed")));
    } finally {
      if (mounted.current) setBusy("");
    }
  }

  async function reviewRelation(relation: StudyRelation, state: "confirmed" | "rejected") {
    if (!status) return;
    setBusy(relation.relation_id);
    try {
      const result = await client.reviewStudyRelation(relation.relation_id, {
        reviewState: state,
        expectedRevision: status.revision,
      });
      if (!mounted.current) return;
      setStatus(previous => previous ? {...previous, revision: result.revision} : previous);
      await loadLists({...status, revision: result.revision});
      setNotice(t("subjectWorkbench.studyRelationReviewed"));
    } catch (failure) {
      setError(message(failure, t("subjectUi.actionFailed")));
    } finally {
      if (mounted.current) setBusy("");
    }
  }

  async function correctToSameQuestion(relation: StudyRelation) {
    if (!status) return;
    setBusy(`correct-${relation.relation_id}`);
    try {
      const refs = [...relation.source_refs.slice(0, 4)];
      const created = await client.createStudyRelation({
        from: relation.from,
        to: relation.to,
        predicate: "same_question",
        sourceRefs: refs,
        expectedRevision: status.revision,
      });
      const rejected = await client.reviewStudyRelation(relation.relation_id, {
        reviewState: "rejected",
        expectedRevision: created.revision,
      });
      if (!mounted.current) return;
      setStatus(previous => previous ? {...previous, revision: rejected.revision} : previous);
      await loadLists({...status, revision: rejected.revision});
      setNotice(t("subjectWorkbench.studyCorrectedSame"));
    } catch (failure) {
      setError(message(failure, t("subjectUi.actionFailed")));
    } finally {
      if (mounted.current) setBusy("");
    }
  }

  async function reviewSignal(signal: StudySignal, state: "confirmed" | "rejected") {
    if (!status) return;
    const ticket = detailGeneration.current;
    setBusy(signal.signal_id);
    try {
      const result = await client.reviewStudySignal(signal.signal_id, {
        reviewState: state,
        expectedRevision: status.revision,
      });
      if (!mounted.current) return;
      setStatus(previous => previous ? {...previous, revision: result.revision} : previous);
      if (conceptDetail) {
        const nextDetail = await client.getStudyConcept(conceptDetail.concept.concept_id);
        if (mounted.current && ticket === detailGeneration.current) setConceptDetail(nextDetail);
      }
      setNotice(t("subjectWorkbench.studyRelationReviewed"));
    } catch (failure) {
      setError(message(failure, t("subjectUi.actionFailed")));
    } finally {
      if (mounted.current) setBusy("");
    }
  }

  async function openConcept(conceptId: string) {
    const ticket = ++detailGeneration.current;
    setBusy(`concept-${conceptId}`);
    setQuestionDetail(null);
    try {
      const detail = await client.getStudyConcept(conceptId);
      if (mounted.current && ticket === detailGeneration.current) setConceptDetail(detail);
    } catch (failure) {
      if (mounted.current && ticket === detailGeneration.current) setError(message(failure, t("subjectUi.actionFailed")));
    } finally {
      if (mounted.current && ticket === detailGeneration.current) setBusy("");
    }
  }

  async function openQuestion(questionId: string) {
    const ticket = ++detailGeneration.current;
    setBusy(`question-${questionId}`);
    setConceptDetail(null);
    try {
      const detail = await client.getStudyQuestion(questionId);
      if (mounted.current && ticket === detailGeneration.current) setQuestionDetail(detail);
    } catch (failure) {
      if (mounted.current && ticket === detailGeneration.current) setError(message(failure, t("subjectUi.actionFailed")));
    } finally {
      if (mounted.current && ticket === detailGeneration.current) setBusy("");
    }
  }

  async function addQuestionToWrongBook(detail: StudyQuestionDetail) {
    const ticket = detailGeneration.current;
    setBusy(`wrong-${detail.question.question_id}`);
    try {
      const result = await client.addQuestionToWrongBook(detail.question.question_id, {
        expectedRevision: detail.question_links_revision,
      });
      if (!mounted.current) return;
      setNotice(t("subjectWorkbench.studyAddedWrong", {count: result.attempts_added}));
      const refreshed = await client.getStudyQuestion(detail.question.question_id);
      if (mounted.current && ticket === detailGeneration.current) setQuestionDetail(refreshed);
      await loadStatus();
      onChanged?.();
    } catch (failure) {
      setError(message(failure, t("subjectUi.actionFailed")));
    } finally {
      if (mounted.current) setBusy("");
    }
  }

  async function search() {
    setBusy("search");
    try {
      await loadLists(status);
    } finally {
      if (mounted.current) setBusy("");
    }
  }

  async function changeRelationFilter(value: RelationFilter) {
    const ticket = ++listGeneration.current;
    setRelationFilter(value);
    setBusy("search");
    try {
      const page = await client.listStudyRelations({
        ...(value ? {reviewState: value} : {}),
        limit: 100,
      });
      if (!mounted.current || ticket !== listGeneration.current) return;
      setRelations(page.items);
      setCursors(previous => ({...previous, relations: page.next_cursor}));
    } catch (failure) {
      if (mounted.current && ticket === listGeneration.current) setError(message(failure, t("subjectUi.actionFailed")));
    } finally {
      if (mounted.current && ticket === listGeneration.current) setBusy("");
    }
  }

  async function loadMore() {
    const cursor = cursors[tab];
    if (!cursor) return;
    const ticket = ++listGeneration.current;
    setBusy("more");
    try {
      if (tab === "concepts") {
        const next = await client.listStudyConcepts({q: query || undefined, cursor, limit: 100});
        if (!mounted.current || ticket !== listGeneration.current) return;
        setConcepts(previous => Array.from(new Map([...previous, ...next.items].map(row => [row.concept_id, row])).values()));
        setCursors(previous => ({...previous, concepts: next.next_cursor}));
      } else if (tab === "questions") {
        const next = await client.listStudyQuestions({q: query || undefined, cursor, limit: 100});
        if (!mounted.current || ticket !== listGeneration.current) return;
        setQuestions(previous => Array.from(new Map([...previous, ...next.items].map(row => [row.question_id, row])).values()));
        setCursors(previous => ({...previous, questions: next.next_cursor}));
      } else {
        const next = await client.listStudyRelations({reviewState: relationFilter || undefined, cursor, limit: 100});
        if (!mounted.current || ticket !== listGeneration.current) return;
        setRelations(previous => Array.from(new Map([...previous, ...next.items].map(row => [row.relation_id, row])).values()));
        setCursors(previous => ({...previous, relations: next.next_cursor}));
      }
    } catch (failure) {
      if (mounted.current && ticket === listGeneration.current) setError(message(failure, t("subjectUi.actionFailed")));
    } finally {
      if (mounted.current && ticket === listGeneration.current) setBusy("");
    }
  }

  async function saveManualRelation() {
    if (!status || !manualFrom || !manualTo) return;
    setBusy("manual");
    try {
      const first = await client.getStudyQuestion(manualFrom);
      const refs = [...first.question.source_refs.slice(0, 3)];
      if (manualPredicate !== "exercises") {
        const second = await client.getStudyQuestion(manualTo);
        refs.push(...second.question.source_refs.slice(0, 3));
      }
      await client.createStudyRelation({
        from: {kind: "question", id: manualFrom},
        to: {kind: manualPredicate === "exercises" ? "concept" : "question", id: manualTo},
        predicate: manualPredicate,
        sourceRefs: refs,
        expectedRevision: status.revision,
      });
      const next = await loadStatus();
      await loadLists(next);
      setManualOpen(false);
      setNotice(t("subjectWorkbench.studyManualSaved"));
    } catch (failure) {
      setError(message(failure, t("subjectUi.actionFailed")));
    } finally {
      if (mounted.current) setBusy("");
    }
  }

  function toggleMaterial(materialId: string) {
    setSelectedIds(previous => previous.includes(materialId)
      ? previous.filter(id => id !== materialId)
      : [...previous, materialId]);
  }

  function addProject(memberIds: string[]) {
    setSelectedIds(previous => Array.from(new Set([...previous, ...memberIds])));
    setNotice(t("subjectWorkbench.studyProjectAdded"));
  }

  return (
    <div className="space-y-4" data-testid="study-index-panel">
      <section className="rounded-xl border border-[var(--border)] bg-[var(--card)] p-3 sm:p-4">
        <div className="flex flex-wrap items-start gap-2">
          <div className="min-w-0 flex-1">
            <h2 className="text-base font-semibold">{t("subjectWorkbench.studyTitle")}</h2>
            <p className="mt-0.5 text-xs text-[var(--muted-foreground)]">{t("subjectWorkbench.studySubtitle")}</p>
            <div className="mt-2 flex flex-wrap items-center gap-x-3 gap-y-1 text-[11px] text-[var(--muted-foreground)]" data-testid="study-api-counts">
              <span>{t("subjectWorkbench.studyConcepts")}: {status?.counts.concepts ?? "—"}</span>
              <span>{t("subjectWorkbench.studyQuestions")}: {status?.counts.questions ?? "—"}</span>
              <span>{t("subjectWorkbench.studyRelations")}: {status?.counts.relations ?? "—"}</span>
              <span className="rounded-full bg-[var(--muted)] px-1.5 py-0.5 font-mono">
                {status?.revision && status.revision !== "none" ? status.revision : t("subjectWorkbench.studyNotBuilt")}
              </span>
            </div>
          </div>
          <button
            type="button"
            onClick={() => {
              setError("");
              setBuildOpen(true);
            }}
            className="inline-flex items-center gap-2 rounded-md bg-[var(--primary)] px-3 py-2 text-sm text-[var(--primary-foreground)] hover:opacity-90 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--ring)]"
            data-testid="open-study-build"
          >
            <Sparkles size={15} aria-hidden />
            {status?.published ? t("subjectWorkbench.studyBuildUpdate") : t("subjectWorkbench.studyBuildStart")}
          </button>
          <button
            type="button"
            onClick={() => setBudgetSettingsOpen(true)}
            className="inline-flex items-center gap-1 rounded-md border border-[var(--border)] px-2.5 py-2 text-xs hover:bg-[var(--muted)]"
            data-testid="open-budget-settings"
          >
            <Coins size={13} aria-hidden />
            {t("subjectWorkbench.budgetSettingsOpen")}
          </button>
        </div>

        {status?.study_needs_rebuild && (
          <div className="mt-3 rounded-lg border border-amber-400/60 bg-amber-500/10 p-2.5 text-xs text-amber-900 dark:text-amber-200" data-testid="study-needs-rebuild">
            <div>{t("subjectWorkbench.studyNeedsRebuild")}</div>
            <button
              type="button"
              onClick={() => setBuildOpen(true)}
              className="mt-1.5 inline-flex items-center gap-1.5 rounded-md border border-amber-500/60 px-2 py-1 text-[11px] hover:bg-amber-500/10 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--ring)]"
              data-testid="rebuild-study-now"
            >
              <RefreshCw size={12} aria-hidden />
              {t("subjectWorkbench.rebuildStudyNow")}
            </button>
          </div>
        )}

        <div className="mt-3">
          <StudyTaskSummary latest={latest} status={status} busy={busy} onRetryPartial={job => void retryPartial(job)} />
          <StudyExamPending client={client} hints={status?.exam_pending} />
        </div>

        {(error || notice) && (
          <div className={`mt-2 text-sm ${error ? "text-red-700 dark:text-red-300" : "text-emerald-700 dark:text-emerald-300"}`} role="status" data-testid="study-message">
            {error || notice}
          </div>
        )}
      </section>

      {courseFilter && status?.published && (
        <div className="mt-3 flex flex-wrap items-center gap-2 rounded-lg border border-[var(--border)] bg-[var(--muted)] px-3 py-2 text-xs" data-testid="study-course-filter">
          <span>{t("courseOutline.filteredCount", {label: courseFilter.label, count: filtered.concepts.length + filtered.questions.length + filtered.relations.length})}</span>
          <span className="opacity-60">{t("courseOutline.filterCurrentOnly")}</span>
        </div>
      )}

      <SubjectSearch subjectId={subjectId} client={client} materials={materials} courseFilter={courseFilter} />

      <ConceptReview client={client} courseFilter={courseFilter} onAvailabilityChange={setCanonicalAvailable} onChanged={() => { void loadAll(); onChanged?.(); }} />
      {status?.published ? (
        <details key={String(canonicalAvailable)} open={!canonicalAvailable} data-testid="legacy-study-results">
        <summary className="cursor-pointer py-2 text-xs">{t("canonicalStudy.legacyResults")}</summary>
        <StudyResultBrowser
          client={client}
          materials={materials}
          tab={tab}
          busy={busy}
          query={query}
          relationFilter={relationFilter}
          concepts={filtered.concepts}
          questions={filtered.questions}
          relations={filtered.relations}
          conceptDetail={conceptDetail}
          questionDetail={questionDetail}
          cursors={cursors}
          manualOpen={manualOpen}
          manualPredicate={manualPredicate}
          manualFrom={manualFrom}
          manualTo={manualTo}
          onTab={next => {
            detailGeneration.current += 1;
            setTab(next);
            setConceptDetail(null);
            setQuestionDetail(null);
          }}
          onQuery={setQuery}
          onSearch={() => void search()}
          onRelationFilter={value => void changeRelationFilter(value)}
          onOpenConcept={id => void openConcept(id)}
          onOpenQuestion={id => void openQuestion(id)}
          onClearDetail={() => {
            detailGeneration.current += 1;
            setBusy("");
            setConceptDetail(null);
            setQuestionDetail(null);
          }}
          onReviewRelation={(relation, state) => void reviewRelation(relation, state)}
          onReviewSignal={(signal, state) => void reviewSignal(signal, state)}
          onCorrectSame={relation => void correctToSameQuestion(relation)}
          onAddWrong={detail => void addQuestionToWrongBook(detail)}
          onLoadMore={() => void loadMore()}
          onToggleManual={() => setManualOpen(value => !value)}
          onManualPredicate={value => {
            setManualPredicate(value);
            setManualTo("");
          }}
          onManualFrom={setManualFrom}
          onManualTo={setManualTo}
          onSaveManual={() => void saveManualRelation()}
        />
        </details>
      ) : (
        <section className="rounded-xl border border-dashed border-[var(--border)] bg-[var(--card)] p-6 text-center" data-testid="study-empty">
          <ListPlus size={24} className="mx-auto text-[var(--muted-foreground)]" aria-hidden />
          <div className="mt-2 text-sm font-medium">{t("subjectWorkbench.studyEmptyTitle")}</div>
          <p className="mx-auto mt-1 max-w-lg text-xs text-[var(--muted-foreground)]">{t("subjectWorkbench.studyEmptyHint")}</p>
          <button
            type="button"
            onClick={() => setBuildOpen(true)}
            className="mt-3 rounded-md bg-[var(--primary)] px-3 py-1.5 text-sm text-[var(--primary-foreground)]"
            data-testid="study-empty-build"
          >
            {t("subjectWorkbench.studyBuildStart")}
          </button>
        </section>
      )}

      <StudyBuildDialog
        key={budgetSettings?.revision ?? "budget-default"}
        open={buildOpen}
        onClose={() => setBuildOpen(false)}
        status={status}
        eligible={eligible}
        items={items}
        selectedIds={selectedIds}
        allowQualityReview={allowQualityReview}
        busy={busy}
        latest={latest}
        error={error}
        defaultBudget={budgetSettings?.learning_index ?? null}
        onToggleMaterial={toggleMaterial}
        onSelectAll={() => setSelectedIds(eligible.map(row => row.material_id))}
        onClear={() => setSelectedIds([])}
        onAddProject={addProject}
        onQualityChange={setAllowQualityReview}
        onSubmit={budget => void build(budget)}
      />
      <BudgetSettingsDialog
        open={budgetSettingsOpen}
        onClose={() => setBudgetSettingsOpen(false)}
        client={client}
        onSaved={next => setBudgetSettings(next)}
      />
    </div>
  );
}
