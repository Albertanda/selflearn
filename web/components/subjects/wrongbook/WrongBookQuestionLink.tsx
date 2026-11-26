"use client";

import { useMemo, useRef, useState } from "react";
import { ArrowLeft, BookOpen, Filter, Link2 } from "lucide-react";
import { useTranslation } from "react-i18next";

import { apiFetch } from "@/lib/api";
import QuestionViewer from "@/components/subjects/learning/QuestionViewer";
import { useSubjectUi } from "@/components/subjects/SubjectUiContext";
import { useSubjectDraft } from "@/hooks/useSubjectUiState";
import SubjectTextRenderer from "@/components/subjects/SubjectTextRenderer";
import { buildCourseFilter, filterStudyQuestions, nodeAndDescendantIds } from "@/lib/subject-course";
import type { CourseTreeView, MaterialSemanticsOverview } from "@/lib/subject-learning";
import {
  CanonicalConcept,
  CanonicalQuestion,
  CanonicalQuestionView,
  CanonicalRelation,
  StudyQuestion,
  StudyQuestionDetail,
  MaterialView,
  SubjectWorkbenchClient,
  WrongLinkView,
} from "@/lib/subject-workbench";

type Props = {
  subjectId: string;
  entryId: string;
  onChanged?: () => void;
};

function errorText(error: unknown, fallback: string): string {
  return error instanceof Error && error.message ? error.message : fallback;
}

function questionText(row: CanonicalQuestion): string {
  return row.statement_parts.map(part => part.text).join("\n");
}

function refMatchesBinding(
  ref: CanonicalQuestion["source_refs"][number],
  binding: MaterialSemanticsOverview["materials"][string]["bindings"][number],
  locations: MaterialSemanticsOverview["binding_locations"] | undefined,
): boolean {
  if (ref.material_id !== binding.material_id) return false;
  const scope = binding.source_scope;
  if (scope.kind === "whole") return true;
  const loc = scope.locator;
  if (loc.kind === "page") return ref.locator.kind === "page" && ref.locator.page === loc.page;
  if (loc.kind === "slide") return ref.locator.kind === "slide" && ref.locator.slide === loc.slide;
  if (loc.kind === "time_range") return ref.locator.kind === "time_range" && ref.locator.start_ms < loc.end_ms && loc.start_ms < ref.locator.end_ms;
  if (loc.kind === "text_range") {
    return ref.locator.kind === "text_range"
      && locations?.[binding.id]?.block_id === ref.block_id
      && ref.locator.start < loc.end && loc.start < ref.locator.end;
  }
  return false;
}

export default function WrongBookQuestionLink({ subjectId, entryId, onChanged }: Props) {
  const { t } = useTranslation();
  const clientRef = useRef(new SubjectWorkbenchClient(apiFetch, subjectId));
  if (clientRef.current.subjectId !== subjectId) clientRef.current = new SubjectWorkbenchClient(apiFetch, subjectId);
  const client = clientRef.current;
  const [open, setOpen] = useState(false);
  const [view, setView] = useState<WrongLinkView | null>(null);
  const [questions, setQuestions] = useState<CanonicalQuestion[]>([]);
  const [legacyCursor, setLegacyCursor] = useState<string | null>(null);
  const [mode, setMode] = useState<"canonical" | "legacy">("canonical");
  const [legacyQuestions, setLegacyQuestions] = useState<StudyQuestion[]>([]);
  const [concepts, setConcepts] = useState<CanonicalConcept[]>([]);
  const [relations, setRelations] = useState<CanonicalRelation[]>([]);
  const [course, setCourse] = useState<CourseTreeView | null>(null);
  const [semantics, setSemantics] = useState<MaterialSemanticsOverview | null>(null);
  const [selected, setSelected] = useState("");
  const [initialSelected, setInitialSelected] = useState("");
  const [detail, setDetail] = useState<CanonicalQuestionView | null>(null);
  const [legacyDetail, setLegacyDetail] = useState<StudyQuestionDetail | null>(null);
  const [viewing, setViewing] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const [query, setQuery] = useState("");
  const [chapter, setChapter] = useState("");
  const [concept, setConcept] = useState("");
  const [material, setMaterial] = useState("");
  const [materials, setMaterials] = useState<MaterialView[]>([]);

  const canonical = mode === "canonical";
  const {requestLeave} = useSubjectUi();
  useSubjectDraft({subjectId, kind: "wrong-question-link", resourceId: entryId, baseVersion: view?.revision ?? null},
    open && !!view && selected !== initialSelected, t("subjectWorkbench.wrongLinkPanel"));
  const conceptByQuestion = useMemo(() => {
    const map = new Map<string, string[]>();
    for (const relation of relations) {
      if (relation.predicate !== "exercises" || relation.review_state !== "confirmed" || relation.validity !== "current" || relation.from.kind !== "question" || relation.to.kind !== "concept") continue;
      map.set(relation.from.id, [...(map.get(relation.from.id) ?? []), relation.to.id]);
    }
    return map;
  }, [relations]);

  const chapterIds = useMemo(() => {
    if (!chapter || !course) return null;
    return new Set(nodeAndDescendantIds(course.nodes, chapter));
  }, [chapter, course]);

  const filteredQuestions = useMemo(() => {
    const needle = query.trim().toLocaleLowerCase();
    return questions.filter(row => {
      if (needle && !String(row.source_number ?? "").toLocaleLowerCase().includes(needle) && !questionText(row).toLocaleLowerCase().includes(needle)) return false;
      if (concept && !(conceptByQuestion.get(row.id) ?? []).includes(concept)) return false;
      if (material && (!row.source_refs.some(ref => ref.material_id === material) || row.validity !== "current")) return false;
      if (chapterIds && semantics) {
        if (row.validity !== "current") return false;
        const bindings = Object.values(semantics.materials ?? {}).flatMap(meta => meta.bindings).filter(binding => binding.validity === "current" && chapterIds.has(binding.course_node_id));
        if (!row.source_refs.some(ref => bindings.some(binding => refMatchesBinding(ref, binding, semantics.binding_locations)))) return false;
      }
      return true;
    });
  }, [questions, query, concept, material, chapterIds, semantics, conceptByQuestion]);

  const filteredLegacy = useMemo(() => {
    let rows = legacyQuestions;
    if (chapter && course && semantics) {
      const filter = buildCourseFilter(course.nodes, semantics, chapter, "");
      rows = filter ? filterStudyQuestions(rows, filter) : [];
    }
    if (concept) rows = rows.filter(row => row.concept_ids.includes(concept));
    if (material) rows = rows.filter(row => row.material_id === material && row.source_refs.some(ref => ref.validity === "current"));
    const needle = query.trim().toLocaleLowerCase();
    if (needle) rows = rows.filter(row => `${row.number ?? ""} ${row.text}`.toLocaleLowerCase().includes(needle));
    return rows;
  }, [legacyQuestions, chapter, course, semantics, concept, material, query]);
  const selectedVisible = !selected || (canonical ? filteredQuestions.some(row => row.id === selected) : filteredLegacy.some(row => row.question_id === selected));

  async function openPanel() {
    setOpen(true);
    setBusy(true);
    setError("");
    try {
      const [current, page, conceptPage, relationPage, structure, materialPage] = await Promise.all([
        client.getWrongBookLink(entryId),
        client.listAllCanonicalQuestions(),
        client.listCanonicalConcepts(),
        client.listAllCanonicalRelations({predicate: "exercises", reviewState: "confirmed"}),
        client.getLearningStructure(),
        client.listAllMaterials(),
      ]);
      setView(current);
      setQuestions(page.questions);
      setConcepts(conceptPage.concepts);
      setRelations(relationPage.relations);
      setCourse(structure.course);
      setSemantics(structure.semantics);
      setMaterials(materialPage.items);
      const legacy = await client.listStudyQuestions({limit: 100});
      setLegacyQuestions(legacy.items);
      setLegacyCursor(legacy.next_cursor);
      let currentId = current.link?.question_id ?? "";
      if (currentId && page.questions.length > 0 && !page.questions.some(row => row.id === currentId)) {
        try {
          const resolved = await client.getCanonicalQuestionView(currentId);
          if (resolved.canonical_id && page.questions.some(row => row.id === resolved.canonical_id)) currentId = resolved.canonical_id;
        } catch {
          // An old stale link remains visible with its reason; it is not
          // silently reconnected to a same-named question.
        }
      }
      let isLegacy = legacy.items.some(row => row.question_id === currentId);
      if (currentId && !page.questions.some(row => row.id === currentId) && !isLegacy) {
        try {
          const existing = await client.getStudyQuestion(currentId);
          setLegacyQuestions(previous => [existing.question, ...previous]);
          isLegacy = true;
        } catch { /* keep unresolved link visible without guessing its identity */ }
      }
      setMode(isLegacy ? "legacy" : "canonical");
      setInitialSelected(currentId);
      setSelected(currentId);
    } catch (failure) {
      setError(errorText(failure, t("subjectUi.actionFailed")));
    } finally {
      setBusy(false);
    }
  }

  async function save(questionId: string = selected) {
    if (!view || (questionId && !selectedVisible)) return;
    setBusy(true);
    setError("");
    try {
      const question = questions.find(row => row.id === questionId);
      let conceptIds = question ? (conceptByQuestion.get(question.id) ?? []) : [];
      if (question && conceptIds.length === 0) {
        const resolved = await client.getCanonicalQuestionView(question.id);
        conceptIds = (resolved.concepts ?? []).map(row => row.concept_id);
      }
      const next = await client.setWrongBookLink(entryId, {
        questionId: questionId || null,
        conceptIds,
        expectedRevision: view.revision,
      });
      setView(next);
      setInitialSelected(questionId);
      setSelected(questionId);
      setDetail(null);
      setLegacyDetail(null);
      setViewing(false);
      setNotice(t("subjectWorkbench.wrongLinkSaved"));
      onChanged?.();
    } catch (failure) {
      setError(errorText(failure, t("subjectUi.actionFailed")));
    } finally {
      setBusy(false);
    }
  }

  async function showOriginal() {
    if (!selected) return;
    setBusy(true);
    setError("");
    try {
      if (canonical) {
        setDetail(await client.getCanonicalQuestionView(selected));
        setViewing(true);
      } else {
        setLegacyDetail(await client.getStudyQuestion(selected));
        setViewing(true);
      }
    } catch (failure) {
      setError(errorText(failure, t("subjectUi.actionFailed")));
    } finally {
      setBusy(false);
    }
  }

  async function loadMoreLegacy() {
    setBusy(true);
    try {
      const next = await client.listStudyQuestions({cursor: legacyCursor, limit: 100});
      setLegacyQuestions(previous => [...previous, ...next.items]);
      setLegacyCursor(next.next_cursor);
    } catch (failure) {
      setError(errorText(failure, t("subjectUi.actionFailed")));
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="mt-2 text-xs" data-testid="wrong-book-question-link">
      <button type="button" onClick={() => void openPanel()} disabled={busy} className="mt-1 inline-flex items-center gap-1 rounded border border-[var(--border)] px-2 py-0.5 hover:bg-[var(--muted)] disabled:opacity-50" data-testid="open-wrong-question-link">
        <Link2 size={11} aria-hidden />{t("subjectWorkbench.wrongLinkOpen")}
      </button>
      {open && (
        <div className="mt-2 rounded-lg border border-[var(--border)] bg-[var(--background)]/50 p-2" data-testid="wrong-question-panel">
          <div className="mb-2 flex flex-wrap items-center gap-2">
            <span className="font-medium">{t("subjectWorkbench.wrongLinkPanel")}</span>
            <button type="button" onClick={() => void requestLeave({kinds: ["wrong-question-link"], resourceId: entryId}).then(ok => { if (ok) { setOpen(false); setViewing(false); setDetail(null); setLegacyDetail(null); } })} className="ml-auto inline-flex items-center gap-1 rounded border border-[var(--border)] px-2 py-0.5" data-testid="close-wrong-question-link"><ArrowLeft size={11} aria-hidden />{t("Close")}</button>
          </div>
          {error && <div className="mb-2 text-red-700 dark:text-red-300" role="alert">{error}</div>}
          {notice && <div className="mb-2 text-emerald-700 dark:text-emerald-300">{notice}</div>}
          {busy && !view && <div className="text-[var(--muted-foreground)]">{t("subjectWorkbench.loading")}</div>}
          {view && (
            <>
              <div className="flex flex-wrap items-center gap-2">
                <span className="text-[var(--muted-foreground)]">{t("subjectWorkbench.wrongLinkCurrent")}</span>
                <span className={view.link?.validity === "current" ? "text-emerald-700 dark:text-emerald-300" : "text-red-700 dark:text-red-300"} data-testid="wrong-link-validity">
                  {view.link ? (view.link.validity === "current" ? t("subjectWorkbench.wrongLinkValid") : t("subjectWorkbench.wrongLinkStale")) : t("subjectWorkbench.wrongLinkNone")}
                </span>
                <span className="text-[var(--muted-foreground)]">{t("subjectWorkbench.studyAttempts", {count: view.attempts})}</span>
                {!canonical && <span className="rounded-full border border-[var(--border)] px-1.5 py-0.5 text-[10px]">{t("subjectWorkbench.wrongLinkLegacy")}</span>}
              </div>

              {!viewing && (
                <>
                  {questions.length > 0 && legacyQuestions.length > 0 && <div className="mt-2 flex gap-2" data-testid="wrong-question-mode">
                    <button type="button" aria-pressed={canonical} onClick={() => {setMode("canonical"); setSelected("");}}>{t("canonicalStudy.questions")}</button>
                    <button type="button" aria-pressed={!canonical} onClick={() => {setMode("legacy"); setSelected("");}}>{t("subjectWorkbench.wrongLinkLegacy")}</button>
                  </div>}
                  <div className="mt-2 grid gap-1.5 sm:grid-cols-[minmax(0,1fr)_repeat(3,minmax(0,10rem))]">
                    <input value={query} onChange={event => setQuery(event.target.value)} placeholder={canonical ? t("canonicalStudy.searchQuestions") : t("subjectWorkbench.studySearch")} className="min-w-0 rounded border border-[var(--border)] bg-transparent px-2 py-1 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--ring)]" data-testid="wrong-question-search" />
                    <select value={chapter} onChange={event => setChapter(event.target.value)} className="min-w-0 rounded border border-[var(--border)] bg-[var(--card)] px-2 py-1" aria-label={t("canonicalStudy.filterChapter")} data-testid="wrong-question-chapter">
                      <option value="">{t("canonicalStudy.allChapters")}</option>
                      {course?.nodes.map(node => <option key={node.id} value={node.id}>{node.title}</option>)}
                    </select>
                    <select value={material} onChange={event => setMaterial(event.target.value)} className="min-w-0 rounded border border-[var(--border)] bg-[var(--card)] px-2 py-1" aria-label={t("canonicalStudy.filterMaterial")} data-testid="wrong-question-material">
                      <option value="">{t("canonicalStudy.allMaterials")}</option>
                      {materials.filter(row => !row.deleted).map(row => <option key={row.material_id} value={row.material_id}>{row.presentation?.display_name || row.filename}</option>)}
                    </select>
                    <select value={concept} onChange={event => setConcept(event.target.value)} className="min-w-0 rounded border border-[var(--border)] bg-[var(--card)] px-2 py-1" aria-label={t("canonicalStudy.filterConcept")} data-testid="wrong-question-concept">
                      <option value="">{t("canonicalStudy.allConcepts")}</option>
                      {concepts.map(row => <option key={row.id} value={row.id}>{row.display_name}</option>)}
                    </select>
                  </div>
                  <div className="mt-1 flex flex-wrap items-center gap-2 text-[10px] text-[var(--muted-foreground)]">
                    <Filter size={10} aria-hidden />
                    {t("canonicalStudy.filteredCount", {count: canonical ? filteredQuestions.length : filteredLegacy.length})}

                  </div>
                  {!canonical && legacyCursor && <button type="button" onClick={() => void loadMoreLegacy()} disabled={busy} className="mt-2 rounded border px-2 py-1" data-testid="wrong-question-load-more">{t("subjectWorkbench.loadMore")}</button>}
                  {!selectedVisible && <p className="mt-1 text-amber-700" role="status">{t("canonicalStudy.selectionFiltered")}</p>}
                  <div className="mt-2 flex flex-wrap items-center gap-2">
                    <select value={selectedVisible ? selected : ""} onChange={event => setSelected(event.target.value)} disabled={busy} className="max-w-full flex-1 rounded border border-[var(--border)] bg-[var(--card)] px-2 py-1" data-testid="wrong-question-select">
                      <option value="">{t("subjectWorkbench.wrongLinkChoose")}</option>
                      {canonical
                        ? filteredQuestions.map(question => <option key={question.id} value={question.id}>{(question.source_number ?? "—") + " · " + questionText(question).slice(0, 100)}</option>)
                        : filteredLegacy.map(question => <option key={question.question_id} value={question.question_id}>{(question.number ?? "—") + " · " + question.text.slice(0, 100)}</option>)}
                    </select>
                    <button type="button" onClick={() => void save()} disabled={busy || !selected || !selectedVisible} className="rounded bg-[var(--primary)] px-2 py-1 text-[var(--primary-foreground)] disabled:opacity-50" data-testid="wrong-question-save">{t("subjectWorkbench.wrongLinkSave")}</button>
                    <button type="button" onClick={() => void showOriginal()} disabled={busy || !selected || !selectedVisible} className="inline-flex items-center gap-1 rounded border px-2 py-1 disabled:opacity-50" data-testid="wrong-question-view-original"><BookOpen size={11} aria-hidden />{t("subjectWorkbench.wrongLinkViewOriginal")}</button>
                    {view.link && <button type="button" onClick={() => void save("")} disabled={busy} className="rounded border border-red-300 px-2 py-1 text-red-700 disabled:opacity-50">{t("subjectWorkbench.wrongLinkRemove")}</button>}
                  </div>
                </>
              )}

              {viewing && detail && (
                <div className="mt-2" data-testid="wrong-question-original">
                  <div className="mb-2 flex items-center gap-2">
                    <button type="button" onClick={() => { setViewing(false); }} className="inline-flex items-center gap-1 rounded border px-2 py-1 text-[10px]" data-testid="wrong-question-back"><ArrowLeft size={10} aria-hidden />{t("canonicalStudy.backToResults")}</button>
                    <span className={`text-[10px] ${detail.status === "resolved" ? "text-emerald-700 dark:text-emerald-300" : "text-red-700 dark:text-red-300"}`}>{t(`canonicalStudy.validity.${detail.status === "resolved" ? "current" : detail.status === "source_deleted" ? "source_deleted" : "stale"}`)}</span>
                    {detail.reason && <span className="text-[10px] text-[var(--muted-foreground)]">{detail.reason}</span>}
                  </div>
                  {detail.question
                    ? <QuestionViewer client={client} question={detail.question} />
                    : <div className="rounded border border-amber-500/40 bg-amber-500/10 p-2 text-amber-900 dark:text-amber-100">{t("canonicalStudy.unmappedQuestion")}</div>}
                  {detail.concepts && detail.concepts.length > 0 && <div className="mt-2 flex flex-wrap gap-1.5">{detail.concepts.map(row => <span key={row.concept_id} className="rounded-full border border-[var(--border)] px-2 py-0.5 text-[10px]">{row.display_name}</span>)}</div>}
                </div>
              )}

              {viewing && legacyDetail && (
                <div className="mt-2 rounded bg-[var(--muted)] p-2" data-testid="wrong-question-original">
                  <div className="font-medium">{legacyDetail.question.number ?? t("subjectWorkbench.studyNumberUnknown")}</div>
                  <SubjectTextRenderer content={legacyDetail.question.text} variant="compact" />
                  {legacyDetail.source_links.map((source, index) => (
                    <div key={`${source.anchor.anchor_id}-${index}`} className="mt-1">
                      <span className={source.status === "current" ? "text-emerald-700 dark:text-emerald-300" : "text-red-700 dark:text-red-300"}>{source.status}</span>
                      {source.url && <a href={source.url} target="_blank" rel="noreferrer" className="ml-2 underline">{t("subjectWorkbench.studyOpenSource")}</a>}
                      <div className="overflow-x-auto text-[var(--muted-foreground)]"><SubjectTextRenderer content={source.anchor.quote} variant="compact" /></div>
                    </div>
                  ))}
                </div>
              )}

              <div className="mt-1 text-[10px] text-[var(--muted-foreground)]">{t("subjectWorkbench.wrongLinkHint")}</div>
            </>
          )}
        </div>
      )}
    </div>
  );
}
