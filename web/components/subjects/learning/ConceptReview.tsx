"use client";

import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { BookOpen, GitMerge, ListChecks, Loader2, RotateCcw, Scissors, ShieldAlert } from "lucide-react";
import { useTranslation } from "react-i18next";

import { useSubjectUi } from "@/components/subjects/SubjectUiContext";
import { useSubjectDraft } from "@/hooks/useSubjectUiState";
import SubjectDialog from "@/components/subjects/SubjectDialog";
import SubjectTextRenderer from "@/components/subjects/SubjectTextRenderer";
import type { CourseFilter } from "@/lib/subject-course";
import type {
  CanonicalConcept,
  CanonicalQuestion,
  CanonicalRelation,
  CanonicalSignal,
  SubjectWorkbenchClient,
} from "@/lib/subject-workbench";

import { uuid4 } from "@/lib/subject-workbench";
import QuestionViewer from "./QuestionViewer";
import RelationReview from "./RelationReview";

type Props = {
  client: SubjectWorkbenchClient;
  courseFilter?: CourseFilter | null;
  onChanged?: () => void;
  onAvailabilityChange?: (available: boolean) => void;
};

type Tab = "concepts" | "questions" | "relations";

function refMatches(ref: CanonicalConcept["evidence"][number], filter: CourseFilter): boolean {
  if (!ref.material_id) return false;
  return filter.bindings.some(binding => {
    if (binding.material_id !== ref.material_id) return false;
    const scope = binding.source_scope;
    if (scope.kind === "whole") return true;
    const loc = scope.locator;
    if (loc.kind === "page") return ref.locator.kind === "page" && ref.locator.page === loc.page;
    if (loc.kind === "slide") return ref.locator.kind === "slide" && ref.locator.slide === loc.slide;
    if (loc.kind === "time_range") return ref.locator.kind === "time_range" && ref.locator.start_ms < loc.end_ms && loc.start_ms < ref.locator.end_ms;
    if (loc.kind === "text_range") {
      return ref.locator.kind === "text_range"
        && filter.bindingLocations?.[binding.id]?.block_id === ref.block_id
        && ref.locator.start < loc.end && loc.start < ref.locator.end;
    }
    return false;
  });
}

function refsMatch(refs: CanonicalConcept["evidence"], filter: CourseFilter | null | undefined, current: boolean): boolean {
  if (!filter) return true;
  if (!current) return false;
  if (!refs.length) return filter.kind === "unclassified";
  return refs.some(ref => filter.kind === "node" ? refMatches(ref, filter) : !refMatches(ref, filter));
}

function conceptRefs(concept: CanonicalConcept) {
  return [...concept.evidence, ...concept.source_mentions.filter(mention => mention.validity === "current").flatMap(mention => mention.source_refs)];
}

function sourceHref(client: SubjectWorkbenchClient, ref: CanonicalConcept["evidence"][number]): string {
  const base = client.fileUrl(ref.material_id);
  if (ref.locator.kind === "page") return `${base}#page=${ref.locator.page}`;
  if (ref.locator.kind === "slide") return `${base}#slide=${ref.locator.slide}`;
  return `${base}#block=${encodeURIComponent(ref.block_id)}`;
}

export default function ConceptReview({client, courseFilter = null, onChanged, onAvailabilityChange}: Props) {
  const {t} = useTranslation();
  const pendingCommand = useRef<{signature: string; requestId: string} | null>(null);
  const [page, setPage] = useState(0);
  const [tab, setTab] = useState<Tab>("concepts");
  const [revision, setRevision] = useState("");
  const [concepts, setConcepts] = useState<CanonicalConcept[]>([]);
  const [questions, setQuestions] = useState<CanonicalQuestion[]>([]);
  const [relations, setRelations] = useState<CanonicalRelation[]>([]);
  const [signals, setSignals] = useState<CanonicalSignal[]>([]);
  const [selectedConcept, setSelectedConcept] = useState<string | null>(null);
  const [selectedQuestion, setSelectedQuestion] = useState<string | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const [busy, setBusy] = useState("");
  const [mergeOpen, setMergeOpen] = useState(false);
  const [mergeQuery, setMergeQuery] = useState("");
  const [mergeIds, setMergeIds] = useState<string[]>([]);
  const [splitOpen, setSplitOpen] = useState(false);
  const [splitNames, setSplitNames] = useState(["", ""]);
  const [lastOperation, setLastOperation] = useState("");
  const {requestLeave} = useSubjectUi();
  useSubjectDraft({subjectId: client.subjectId, kind: "canonical-review", resourceId: "concept-edit", baseVersion: revision || null},
    (mergeOpen && mergeIds.length > 0) || (splitOpen && splitNames.some(Boolean)), t("canonicalStudy.title"));
  async function closeEditor() {
    if (busy) return;
    if (await requestLeave({kinds: ["canonical-review"], resourceId: "concept-edit"})) { setMergeOpen(false); setSplitOpen(false); }
  }

  const load = useCallback(async () => {
    setError("");
    try {
      const [conceptPage, questionPage, relationPage] = await Promise.all([
        client.listCanonicalConcepts(),
        client.listAllCanonicalQuestions(),
        client.listAllCanonicalRelations(),
      ]);
      if (conceptPage.revision !== questionPage.revision || conceptPage.revision !== relationPage.revision) throw new Error(t("canonicalStudy.snapshotChanged"));
      onAvailabilityChange?.(conceptPage.concepts.length + questionPage.questions.length + relationPage.relations.length > 0);
      setRevision(conceptPage.revision);
      setConcepts(conceptPage.concepts);
      setQuestions(questionPage.questions);
      setRelations(relationPage.relations);
      setSignals(relationPage.signals);
      setSelectedConcept(current => current && conceptPage.concepts.some(row => row.id === current) ? current : (conceptPage.concepts[0]?.id ?? null));
      setSelectedQuestion(current => current && questionPage.questions.some(row => row.id === current) ? current : (questionPage.questions[0]?.id ?? null));
    } catch (failure) {
      setError(failure instanceof Error ? failure.message : t("canonicalStudy.loadFailed"));
    } finally {
      setLoading(false);
    }
  }, [client, t, onAvailabilityChange]);

  useEffect(() => {
    void load();
  }, [load]);

  const filteredConcepts = useMemo(
    () => concepts.filter(concept => refsMatch(conceptRefs(concept), courseFilter, concept.validity === "current")),
    [concepts, courseFilter],
  );
  const filteredQuestions = useMemo(
    () => questions.filter(question => refsMatch(question.source_refs, courseFilter, question.validity === "current")),
    [questions, courseFilter],
  );
  const filteredRelations = useMemo(
    () => relations.filter(relation => refsMatch(relation.source_refs, courseFilter, relation.validity === "current")),
    [relations, courseFilter],
  );

  useEffect(() => { setPage(0); }, [tab, courseFilter]);
  useEffect(() => {
    if (!filteredConcepts.some(row => row.id === selectedConcept)) setSelectedConcept(filteredConcepts[0]?.id ?? null);
  }, [filteredConcepts, selectedConcept]);
  useEffect(() => {
    if (!filteredQuestions.some(row => row.id === selectedQuestion)) setSelectedQuestion(filteredQuestions[0]?.id ?? null);
  }, [filteredQuestions, selectedQuestion]);
  const rows = tab === "concepts" ? filteredConcepts : tab === "questions" ? filteredQuestions : filteredRelations;
  const pageCount = Math.max(1, Math.ceil(rows.length / 100));
  const currentPage = Math.min(page, pageCount - 1);
  const selected = filteredConcepts.find(row => row.id === selectedConcept) ?? null;
  const question = filteredQuestions.find(row => row.id === selectedQuestion) ?? null;
  const mergeCandidates = filteredConcepts.filter(row => row.id !== selected?.id && row.display_name.toLocaleLowerCase().includes(mergeQuery.trim().toLocaleLowerCase()));
  const total = filteredConcepts.length + filteredQuestions.length + filteredRelations.length;

  async function runConceptCommands(commands: Array<Record<string, unknown>>, success: string) {
    setBusy("concept");
    setError("");
    setNotice("");
    try {
      const signature = JSON.stringify({revision, commands});
      if (pendingCommand.current?.signature !== signature) pendingCommand.current = {signature, requestId: uuid4()};
      const result = await client.applyConceptCommands({expectedRevision: revision, commands, requestId: pendingCommand.current.requestId});
      pendingCommand.current = null;
      setRevision(result.revision);
      const operation = result.results.map(row => String(row.operation_id ?? "")).filter(Boolean).at(-1) ?? "";
      setLastOperation(operation);
      setNotice(success);
      setMergeOpen(false);
      setSplitOpen(false);
      await load();
      onChanged?.();
      return true;
    } catch (failure) {
      setError(failure instanceof Error ? failure.message : t("canonicalStudy.actionFailed"));
      return false;
    } finally {
      setBusy("");
    }
  }

  async function mergeSelected() {
    if (!selected || mergeIds.length === 0) {
      setError(t("canonicalStudy.selectAtLeastOne"));
      return;
    }
    await runConceptCommands(
      [{action: "merge", source_ids: mergeIds, target_id: selected.id}],
      t("canonicalStudy.merged"),
    );
  }

  async function splitSelected() {
    if (!selected || splitNames.some(name => !name.trim())) {
      setError(t("canonicalStudy.splitNamesRequired"));
      return;
    }
    await runConceptCommands(
      [{
        action: "split",
        concept_id: selected.id,
        targets: splitNames.map(name => ({display_name: name.trim(), kind: "concept"})),
      }],
      t("canonicalStudy.splitDone"),
    );
  }

  async function undoLast() {
    if (!lastOperation) return;
    if (await runConceptCommands([{action: "undo", operation_id: lastOperation}], t("canonicalStudy.operationUndone"))) setLastOperation("");
  }

  if (loading) {
    return <div className="flex items-center gap-2 rounded-xl border border-[var(--border)] bg-[var(--card)] p-3 text-xs text-[var(--muted-foreground)]"><Loader2 size={14} className="animate-spin" aria-hidden />{t("canonicalStudy.loading")}</div>;
  }
  if (concepts.length === 0 && questions.length === 0 && relations.length === 0) {
    return error ? <div className="rounded-xl border border-red-400/40 bg-red-500/10 p-3 text-xs text-red-700 dark:text-red-300" role="alert">{error}</div> : null;
  }

  return (
    <section className="overflow-hidden rounded-xl border border-[var(--border)] bg-[var(--card)]" data-testid="canonical-study-panel">
      <header className="border-b border-[var(--border)] p-3">
        <div className="flex flex-wrap items-center gap-2">
          <h2 className="text-sm font-semibold">{t("canonicalStudy.title")}</h2>
          <span className="rounded-full bg-[var(--muted)] px-1.5 py-0.5 text-[10px]">{total}</span>
          <span className="text-[10px] text-[var(--muted-foreground)]">{t("canonicalStudy.subtitle")}</span>
          {lastOperation && (
            <button type="button" onClick={() => void undoLast()} disabled={Boolean(busy)} className="ml-auto inline-flex items-center gap-1 rounded-md border border-[var(--border)] px-2 py-1 text-[10px]" data-testid="canonical-undo-operation">
              <RotateCcw size={11} aria-hidden />{t("canonicalStudy.undoOperation")}
            </button>
          )}
        </div>
        <div className="mt-2 flex flex-wrap gap-1.5" role="tablist" aria-label={t("canonicalStudy.title")}>
          {([
            {key: "concepts" as const, label: t("canonicalStudy.concepts"), count: filteredConcepts.length, icon: BookOpen},
            {key: "questions" as const, label: t("canonicalStudy.questions"), count: filteredQuestions.length, icon: ListChecks},
            {key: "relations" as const, label: t("canonicalStudy.relations"), count: filteredRelations.length, icon: ShieldAlert},
          ]).map(({key, label, count, icon: Icon}) => (
            <button key={key} type="button" role="tab" aria-selected={tab === key} onClick={() => setTab(key)} className={`inline-flex items-center gap-1.5 rounded-lg px-2.5 py-1.5 text-xs ${tab === key ? "bg-[var(--primary)] text-[var(--primary-foreground)]" : "text-[var(--muted-foreground)] hover:bg-[var(--muted)]"}`} data-testid={`canonical-tab-${key}`}>
              <Icon size={13} aria-hidden />{label}<span className={`rounded-full px-1 text-[10px] ${tab === key ? "bg-[var(--primary-foreground)]/15" : "bg-[var(--muted)]"}`}>{count}</span>
            </button>
          ))}
        </div>
      </header>

      <div className="grid min-h-0 lg:grid-cols-[minmax(0,0.9fr)_minmax(0,1.3fr)]">
        <div className="min-w-0 max-h-[38rem] overflow-y-auto border-b border-[var(--border)] p-2 lg:border-b-0 lg:border-r" data-testid="canonical-list">
          {tab === "concepts" && filteredConcepts.slice(currentPage * 100, (currentPage + 1) * 100).map(concept => (
            <button key={concept.id} type="button" onClick={() => setSelectedConcept(concept.id)} aria-pressed={selectedConcept === concept.id} className={`mb-1 w-full rounded-lg border px-2.5 py-2 text-left text-xs ${selectedConcept === concept.id ? "border-[var(--primary)]/60 bg-[var(--primary)]/10" : "border-transparent hover:border-[var(--border)] hover:bg-[var(--muted)]"}`} data-testid="canonical-concept-row">
              <span className="flex flex-wrap items-center gap-1.5">
                <span className="min-w-0 flex-1 truncate font-medium">{concept.display_name}</span>
                <span className="rounded-full bg-[var(--muted)] px-1.5 py-0.5 text-[10px]">{t(`canonicalStudy.kind.${concept.kind}`)}</span>
              </span>
              <span className="mt-0.5 block text-[10px] text-[var(--muted-foreground)]">{concept.source_mentions.length} {t("canonicalStudy.sourceMentions")} · {t(`canonicalStudy.validity.${concept.validity}`)}</span>
            </button>
          ))}
          {tab === "concepts" && filteredConcepts.length === 0 && <div className="p-3 text-xs text-[var(--muted-foreground)]">{t("canonicalStudy.noConcepts")}</div>}
          {tab === "questions" && filteredQuestions.slice(currentPage * 100, (currentPage + 1) * 100).map(row => (
            <button key={row.id} type="button" onClick={() => setSelectedQuestion(row.id)} aria-pressed={selectedQuestion === row.id} className={`mb-1 w-full rounded-lg border px-2.5 py-2 text-left text-xs ${selectedQuestion === row.id ? "border-[var(--primary)]/60 bg-[var(--primary)]/10" : "border-transparent hover:border-[var(--border)] hover:bg-[var(--muted)]"}`} data-testid="canonical-question-row">
              <span className="flex flex-wrap items-center gap-1.5">
                <span className="rounded bg-[var(--muted)] px-1 py-0.5 text-[10px]">{row.source_number ?? t("canonicalStudy.numberUnknown")}</span>
                <span className={row.extraction_status === "complete" ? "text-[10px] text-emerald-700 dark:text-emerald-300" : "text-[10px] text-amber-700 dark:text-amber-300"}>{t(`canonicalStudy.status.${row.extraction_status}`)}</span>
                {row.validity !== "current" && <span className="text-[10px] text-red-700 dark:text-red-300">{t(`canonicalStudy.validity.${row.validity}`)}</span>}
              </span>
              <span className="mt-1 block line-clamp-2 overflow-hidden"><SubjectTextRenderer content={row.statement_parts.map(part => part.text).join("\n")} variant="compact" /></span>
            </button>
          ))}
          {tab === "questions" && filteredQuestions.length === 0 && <div className="p-3 text-xs text-[var(--muted-foreground)]">{t("canonicalStudy.noQuestions")}</div>}
          <div hidden={tab !== "relations"}><RelationReview client={client} relations={filteredRelations.slice((tab === "relations" ? currentPage : 0) * 100, ((tab === "relations" ? currentPage : 0) + 1) * 100)} signals={signals} revision={revision} onChanged={() => { void load(); onChanged?.(); }} /></div>
          {pageCount > 1 && <div className="flex items-center justify-between gap-2 p-2 text-xs" data-testid="canonical-pagination">
            <button type="button" disabled={currentPage === 0} onClick={() => setPage(currentPage - 1)} className="rounded border px-2 py-1 disabled:opacity-40">{t("canonicalStudy.previousPage")}</button>
            <span>{currentPage + 1} / {pageCount}</span>
            <button type="button" disabled={currentPage >= pageCount - 1} onClick={() => setPage(currentPage + 1)} className="rounded border px-2 py-1 disabled:opacity-40">{t("canonicalStudy.nextPage")}</button>
          </div>}
        </div>

        <div className="min-w-0 p-3" data-testid="canonical-detail">
          {tab === "concepts" && selected && (
            <div className="space-y-3 text-xs">
              <div className="flex flex-wrap items-start gap-2">
                <div className="min-w-0 flex-1">
                  <h3 className="text-base font-semibold">{selected.display_name}</h3>
                  <div className="mt-0.5 flex flex-wrap gap-1.5 text-[10px] text-[var(--muted-foreground)]">
                    <span>{t(`canonicalStudy.kind.${selected.kind}`)}</span>
                    <span>{selected.id}</span>
                    {selected.status !== "active" && <span>{t(`canonicalStudy.conceptStatus.${selected.status}`)}</span>}
                  </div>
                </div>
                <div className="flex flex-wrap gap-1.5">
                  <button type="button" onClick={() => { setMergeIds([]); setMergeQuery(""); setMergeOpen(true); }} className="inline-flex items-center gap-1 rounded-md border border-[var(--border)] px-2 py-1 text-[10px]" data-testid="canonical-merge-open"><GitMerge size={11} aria-hidden />{t("canonicalStudy.merge")}</button>
                  <button type="button" onClick={() => { setSplitNames(["", ""]); setSplitOpen(true); }} className="inline-flex items-center gap-1 rounded-md border border-[var(--border)] px-2 py-1 text-[10px]" data-testid="canonical-split-open"><Scissors size={11} aria-hidden />{t("canonicalStudy.split")}</button>
                </div>
              </div>

              <section>
                <h4 className="font-medium">{t("canonicalStudy.sourceMentions")}</h4>
                {selected.source_mentions.length === 0 && <div className="text-[var(--muted-foreground)]">{t("canonicalStudy.noSourceMentions")}</div>}
                {selected.source_mentions.map(mention => (
                  <div key={mention.mention_id} className="mt-1.5 rounded-lg border border-[var(--border)] p-2" data-testid="canonical-source-mention">
                    <div className="flex flex-wrap items-center gap-1.5 text-[10px] text-[var(--muted-foreground)]">
                      <span className="font-medium text-[var(--foreground)]">{mention.literal}</span>
                      <span>{mention.language}</span>
                      <span>{t(`canonicalStudy.origin.${mention.origin}`)}</span>
                      <span>{t(`canonicalStudy.validity.${mention.validity}`)}</span>
                      {mention.source_refs[0] && <a href={sourceHref(client, mention.source_refs[0])} target="_blank" rel="noreferrer" className="ml-auto underline">{t("canonicalStudy.openSource")}</a>}
                    </div>
                    {mention.source_refs[0]?.quote && <div className="mt-1 overflow-x-auto"><SubjectTextRenderer content={mention.source_refs[0].quote} variant="compact" /></div>}
                  </div>
                ))}
              </section>

              <section>
                <h4 className="font-medium">{t("canonicalStudy.aliases")}</h4>
                {selected.aliases.length === 0 && <div className="text-[var(--muted-foreground)]">{t("canonicalStudy.noAliases")}</div>}
                <div className="mt-1 flex flex-wrap gap-1.5">
                  {selected.aliases.map((alias, index) => (
                    <span key={`${alias.literal}-${index}`} className="inline-flex items-center gap-1 rounded-full border border-[var(--border)] px-2 py-0.5 text-[10px]" data-testid="canonical-alias">
                      {alias.literal}<span className="text-[var(--muted-foreground)]">{alias.language}</span>
                      <span className={`rounded-full px-1 ${alias.origin === "source_explicit" ? "bg-emerald-500/15" : alias.origin === "ai_inferred" ? "bg-amber-500/15" : "bg-[var(--muted)]"}`}>{t(`canonicalStudy.origin.${alias.origin}`)}</span>
                    </span>
                  ))}
                </div>
              </section>

              <section>
                <h4 className="font-medium">{t("canonicalStudy.evidence")}</h4>
                {selected.evidence.map((ref, index) => (
                  <div key={`${ref.block_id}-${index}`} className="mt-1.5 rounded bg-[var(--muted)] p-2">
                    <div className="flex flex-wrap items-center gap-2 text-[10px] text-[var(--muted-foreground)]">
                      <span>{ref.locator.kind === "page" ? `p.${ref.locator.page}` : ref.block_id}</span>
                      <span>{t(`canonicalStudy.validity.${selected.evidence_validity[index]?.validity ?? "stale"}`)}</span>
                      <a href={sourceHref(client, ref)} target="_blank" rel="noreferrer" className="ml-auto underline">{t("canonicalStudy.openSource")}</a>
                    </div>
                    {ref.quote && <div className="mt-1 overflow-x-auto"><SubjectTextRenderer content={ref.quote} variant="compact" /></div>}
                  </div>
                ))}
              </section>
            </div>
          )}
          {tab === "questions" && question && <QuestionViewer client={client} question={question} />}
          {tab === "questions" && !question && <div className="text-xs text-[var(--muted-foreground)]">{t("canonicalStudy.selectQuestion")}</div>}
        </div>
      </div>

      <SubjectDialog
        open={mergeOpen}
        onClose={() => void closeEditor()}
        title={t("canonicalStudy.mergeTitle")}
        subtitle={selected?.display_name}
        width="md"
        testId="canonical-merge-dialog"
        closeTestId="canonical-merge-close"
        footer={<div className="flex items-center gap-2"><button type="button" onClick={() => void closeEditor()} className="rounded-md border border-[var(--border)] px-3 py-1.5 text-xs">{t("canonicalStudy.cancel")}</button><button type="button" onClick={() => void mergeSelected()} disabled={Boolean(busy) || mergeIds.length === 0} className="ml-auto rounded-md bg-[var(--primary)] px-3 py-1.5 text-xs text-[var(--primary-foreground)] disabled:opacity-40" data-testid="canonical-merge-confirm">{t("canonicalStudy.mergeConfirm")}</button></div>}
      >
        <div className="space-y-2 p-3 text-xs">
          {error && <div role="alert" className="text-red-700">{error}</div>}
          <p className="text-[var(--muted-foreground)]">{t("canonicalStudy.mergeHint")}</p>
          <input value={mergeQuery} onChange={event => setMergeQuery(event.target.value)} placeholder={t("canonicalStudy.searchConcepts")} className="w-full rounded border bg-transparent p-2" data-testid="canonical-merge-search" />
          {mergeCandidates.length > 100 && <p>{t("canonicalStudy.refineCandidates", {count: mergeCandidates.length})}</p>}
          {mergeCandidates.slice(0, 100).map(candidate => (
            <label key={candidate.id} className="flex items-center gap-2 rounded border border-[var(--border)] p-2">
              <input type="checkbox" checked={mergeIds.includes(candidate.id)} onChange={() => setMergeIds(current => current.includes(candidate.id) ? current.filter(id => id !== candidate.id) : [...current, candidate.id])} />
              <span>{candidate.display_name}</span>
              <span className="ml-auto text-[10px] text-[var(--muted-foreground)]">{candidate.id}</span>
            </label>
          ))}
        </div>
      </SubjectDialog>

      <SubjectDialog
        open={splitOpen}
        onClose={() => void closeEditor()}
        title={t("canonicalStudy.splitTitle")}
        subtitle={selected?.display_name}
        width="sm"
        testId="canonical-split-dialog"
        closeTestId="canonical-split-close"
        footer={<div className="flex items-center gap-2"><button type="button" onClick={() => void closeEditor()} className="rounded-md border border-[var(--border)] px-3 py-1.5 text-xs">{t("canonicalStudy.cancel")}</button><button type="button" onClick={() => void splitSelected()} disabled={Boolean(busy)} className="ml-auto rounded-md bg-[var(--primary)] px-3 py-1.5 text-xs text-[var(--primary-foreground)] disabled:opacity-40" data-testid="canonical-split-confirm">{t("canonicalStudy.splitConfirm")}</button></div>}
      >
        <div className="space-y-2 p-3 text-xs">
          {error && <div role="alert" className="text-red-700">{error}</div>}
          <p className="text-[var(--muted-foreground)]">{t("canonicalStudy.splitHint")}</p>
          {splitNames.map((name, index) => (
            <input key={index} value={name} onChange={event => setSplitNames(current => current.map((item, at) => at === index ? event.target.value : item))} placeholder={t("canonicalStudy.splitName", {index: index + 1})} className="w-full rounded border border-[var(--border)] bg-transparent p-2" />
          ))}
        </div>
      </SubjectDialog>

      {notice && <div className="border-t border-[var(--border)] px-3 py-2 text-xs text-emerald-700 dark:text-emerald-300" data-testid="canonical-notice">{notice}</div>}
      {error && <div className="border-t border-[var(--border)] px-3 py-2 text-xs text-red-600 dark:text-red-300" role="alert">{error}</div>}
    </section>
  );
}
