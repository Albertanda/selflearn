"use client";

import {useCallback, useEffect, useMemo, useRef, useState} from "react";
import {useTranslation} from "react-i18next";
import {apiFetch} from "@/lib/api";
import {safeThrownMessage} from "@/lib/subject-results";
import {SubjectWorkbenchClient} from "@/lib/subject-workbench";
import {SubjectLessonsClient, type Lesson, type LessonCoverageCounts, type LessonEmphasisView, type LessonPublicationView, type LessonSignal, type LessonSignalsView, type LessonSource} from "@/lib/subject-lessons";
import BudgetEditor, {budgetPayload, DEFAULT_LEARNING_DRAFT, draftFromBudget, draftFromDefault, type BudgetDraft} from "@/components/subjects/learning/BudgetEditor";
import SubjectTextRenderer from "@/components/subjects/SubjectTextRenderer";

const button = "rounded-md border border-[var(--border)] px-3 py-1.5 text-xs hover:bg-[var(--muted)] disabled:opacity-40 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--ring)]";
const primary = `${button} bg-[var(--primary)] text-[var(--primary-foreground)] hover:opacity-90`;
const activeStatuses = new Set(["queued", "running"]);
function clock(ms: number) {const seconds = Math.max(0, Math.floor(ms / 1000)); return `${Math.floor(seconds / 60)}:${String(seconds % 60).padStart(2, "0")}`;}

export default function LessonEmphasisPanel({subjectId, lesson, collectionRevision, sources, beforeStart, onOpenRecording, onChanged}: {
  subjectId: string; lesson: Lesson; collectionRevision: string; sources: LessonSource[];
  beforeStart: () => Promise<boolean>; onOpenRecording: (id: string) => void; onChanged: () => void;
}) {
  const {t} = useTranslation();
  const client = useMemo(() => new SubjectLessonsClient(apiFetch, subjectId), [subjectId]);
  const workbench = useMemo(() => new SubjectWorkbenchClient(apiFetch, subjectId), [subjectId]);
  const [job, setJob] = useState<LessonEmphasisView | null>(null);
  const [signals, setSignals] = useState<LessonSignalsView | null>(null);
  const [publication, setPublication] = useState<LessonPublicationView | null>(null);
  const [viewGeneration, setViewGeneration] = useState<string | null>(null);
  const [kinds, setKinds] = useState<Record<string, "raw" | "clean">>({});
  const [budget, setBudget] = useState<BudgetDraft>(DEFAULT_LEARNING_DRAFT);
  const defaults = useRef(DEFAULT_LEARNING_DRAFT);
  const [loading, setLoading] = useState(true);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [partialConfirmed, setPartialConfirmed] = useState(false);
  const epoch = useRef(0);
  const pending = useRef(false);
  const notified = useRef("");
  const derivedSequence = useRef(0);
  const active = Boolean(job && activeStatuses.has(job.job.status));
  const sourceMap = useMemo(() => new Map(sources.map(source => [source.lecture_id, source])), [sources]);
  const currentPublication = publication?.active_publication;
  const working = publication?.working_generation;
  const showPartial = working?.state === "partial" && working.current;
  const needsPartialConfirmation = Boolean(showPartial && currentPublication?.generation_id !== working?.generation_id);
  const sourceSignature = lesson.members.map(member => sourceMap.get(member.lecture_id)).filter((row): row is LessonSource => Boolean(row))
    .map(row => [row.lecture_id, row.raw_revision, row.clean_revision, row.raw_available, row.clean_available].join(":")).join("|");

  const loadDerived = useCallback(async (scope: number, generationId?: string | null) => {
    const ticket = ++derivedSequence.current;
    const nextPublication = await client.getPublication(lesson.lesson_id);
    const target = generationId ?? nextPublication.active_publication?.generation_id ?? undefined;
    const nextSignals = await client.getSignals(lesson.lesson_id, target);
    if (scope !== epoch.current || ticket !== derivedSequence.current) return;
    setPublication(nextPublication); setSignals(nextSignals); setViewGeneration(nextSignals.generation_id);
    setPartialConfirmed(false);
  }, [client, lesson.lesson_id]);

  useEffect(() => {
    const scope = ++epoch.current;
    derivedSequence.current++;
    pending.current = false; setBusy(false); setLoading(true); setError("");
    setJob(null); setSignals(null); setPublication(null); setViewGeneration(null); setPartialConfirmed(false);
    setKinds(Object.fromEntries(lesson.members.map(member => [member.lecture_id, "raw"])));
    void Promise.all([client.getEmphasis(lesson.lesson_id), workbench.getBudgetSettings(), loadDerived(scope)]).then(([latest, settings]) => {
      if (scope !== epoch.current) return;
      setJob(latest.result);
      const next = draftFromDefault(settings.learning_index, DEFAULT_LEARNING_DRAFT);
      defaults.current = next; setBudget(draftFromBudget(latest.result?.budget?.budget, next));
    }).catch(failure => {if (scope === epoch.current) setError(safeThrownMessage(failure));})
      .finally(() => {if (scope === epoch.current) setLoading(false);});
    return () => {if (scope === epoch.current) ++epoch.current;};
  }, [client, workbench, lesson.lesson_id, lesson.revision, sourceSignature, loadDerived]);

  useEffect(() => {
    if (!job || !active) return;
    const scope = epoch.current;
    let alive = true;
    let polling = false;
    const timer = window.setInterval(() => {
      if (polling) return;
      polling = true;
      void client.getEmphasisJob(job.job.job_id).then(async next => {
        if (!alive || scope !== epoch.current) return;
        setJob(next);
        if (!activeStatuses.has(next.job.status)) {
          await loadDerived(scope);
          if (scope !== epoch.current) return;
          const key = `${next.job.job_id}:${next.job.revision}`;
          if (notified.current !== key) {notified.current = key; onChanged();}
        }
      }).catch(failure => {if (alive && scope === epoch.current) setError(safeThrownMessage(failure));})
        .finally(() => {polling = false;});
    }, 1000);
    return () => {alive = false; window.clearInterval(timer);};
  }, [active, job?.job.job_id, client, loadDerived, onChanged]);

  async function action(fn: (scope: number) => Promise<void>) {
    if (pending.current) return;
    const scope = epoch.current;
    pending.current = true; setBusy(true); setError("");
    try {await fn(scope);} catch (failure) {if (scope === epoch.current) setError(safeThrownMessage(failure));}
    finally {if (scope === epoch.current) {pending.current = false; setBusy(false);}}
  }
  async function start(resume = false) {
    await action(async scope => {
      if (!(await beforeStart()) || scope !== epoch.current) return;
      const next = resume && job
        ? await client.resumeEmphasisJob(job.job.job_id, {expectedRevision: job.job.revision, budget: budgetPayload(budget)})
        : await client.createEmphasisJob(lesson.lesson_id, {expectedRevision: lesson.revision, expectedCollectionRevision: collectionRevision,
          defaultSourceKind: "raw", selections: lesson.members.map(member => ({lecture_id: member.lecture_id, source_kind: kinds[member.lecture_id] ?? "raw"})), budget: budgetPayload(budget)});
      if (scope !== epoch.current) return;
      setJob(next);
      if (!activeStatuses.has(next.job.status)) {await loadDerived(scope); if (scope === epoch.current) onChanged();}
    });
  }
  async function cancel() {
    if (!job) return;
    await action(async scope => {
      const latest = (await workbench.getJob(job.job.job_id)).job;
      if (scope !== epoch.current) return;
      if (latest.can_cancel) await workbench.cancelJob(latest.job_id, latest.revision);
      const next = await client.getEmphasisJob(latest.job_id);
      if (scope === epoch.current) setJob(next);
    });
  }
  async function review(signal: LessonSignal, state: LessonSignal["review_state"]) {
    if (!signals) return;
    await action(async scope => {
      await client.reviewSignal(lesson.lesson_id, signal, {expectedRevision: signals.revision, state});
      if (scope !== epoch.current) return;
      await loadDerived(scope, viewGeneration);
      if (scope === epoch.current) onChanged();
    });
  }
  async function publish(acceptPartial: boolean) {
    if (!publication) return;
    const target = acceptPartial ? working : publication.retry_target;
    if (!target?.current || (acceptPartial && !partialConfirmed)) return;
    await action(async scope => {
      await client.publishSignals(lesson.lesson_id, {expectedRevision: publication.revision, generationId: target.generation_id,
        expectedReviewSetDigest: acceptPartial ? publication.review_set_digest : publication.retry_target!.review_set_digest, expectedActivePublicationId: currentPublication?.publication_id ?? null,
        acceptPartial, confirmReplaceActive: acceptPartial && partialConfirmed});
      if (scope !== epoch.current) return;
      await loadDerived(scope);
      if (scope === epoch.current) onChanged();
    });
  }
  const countText = (counts: LessonCoverageCounts) => t("subjectLessonSignals.coverage", {
    done: counts.successful, total: counts.total_windows, empty: counts.empty_success, failed: counts.failed, pending: counts.unprocessed,
  });
  const statusText = (state: string) => t(`subjectLessonSignals.state_${state}`, {defaultValue: t("subjectWorkbench.statusUnknown")});

  return <section className="min-w-0 space-y-3 rounded-xl border border-[var(--border)] bg-[var(--card)] p-3 sm:p-4" data-testid="lesson-emphasis-panel" data-lesson-id={lesson.lesson_id} aria-busy={loading || busy}>
    <div className="flex flex-wrap items-start justify-between gap-3">
      <div className="min-w-0"><h3 className="break-words text-sm font-semibold">{t("subjectLessonSignals.title", {title: lesson.title})}</h3><p className="mt-1 text-xs text-[var(--muted-foreground)]">{t("subjectLessonSignals.hint")}</p></div>
      <div className="flex flex-wrap gap-2">
        <button type="button" className={primary} disabled={loading || busy || active || !lesson.members.length} onClick={() => void start()} data-testid="lesson-emphasis-start">{t("subjectLessonSignals.start")}</button>
        {job?.job.can_retry && job.current && !job.restart_required && !active && <button type="button" className={button} disabled={busy || loading} onClick={() => void start(true)} data-testid="lesson-emphasis-resume">{t("subjectWorkbench.emphasisRetry")}</button>}
        {active && <button type="button" className={button} disabled={busy} onClick={() => void cancel()} data-testid="lesson-emphasis-cancel">{t("subjectWorkbench.cancel")}</button>}
        <button type="button" className={button} disabled={loading || busy} onClick={() => void action(async scope => {const latest = await client.getEmphasis(lesson.lesson_id); if (scope !== epoch.current) return; setJob(latest.result); await loadDerived(scope);})} data-testid="lesson-emphasis-refresh">{t("subjectWorkbench.refresh")}</button>
      </div>
    </div>
    <details className="rounded-lg border border-[var(--border)] p-2 text-xs" data-testid="lesson-emphasis-options">
      <summary className="cursor-pointer">{t("subjectLessonSignals.options")}</summary>
      <p className="mt-2 text-[var(--muted-foreground)]">{t("subjectLessonSignals.sourceHint")}</p>
      <div className="mt-2 grid gap-2 sm:grid-cols-2">{lesson.members.map(member => {
        const source = sourceMap.get(member.lecture_id);
        return <label key={member.lecture_id} className="flex min-w-0 flex-wrap items-center justify-between gap-2 rounded border border-[var(--border)] p-2"><span className="min-w-0 break-words">{member.order + 1}. {member.label || source?.title || t("subjectLessons.missingRecording")}</span>
          <select value={kinds[member.lecture_id] ?? "raw"} className="rounded border border-[var(--border)] bg-[var(--background)] p-1" disabled={busy || active || loading} onChange={event => setKinds(previous => ({...previous, [member.lecture_id]: event.target.value as "raw" | "clean"}))} data-testid={`lesson-source-kind-${member.lecture_id}`}>
            <option value="raw">{t("subjectLessonSignals.raw")}</option><option value="clean" disabled={!source?.clean_available}>{t("subjectLessonSignals.clean")}</option>
          </select>{!source?.raw_available && <span className="w-full text-amber-700 dark:text-amber-300">{t("subjectLessons.sourceUnavailable")}</span>}
        </label>;
      })}</div>
      <details className="mt-3" data-testid="lesson-emphasis-budget"><summary className="cursor-pointer">{t("subjectLessonSignals.budget")}</summary><p className="mt-2 text-[var(--muted-foreground)]">{t("subjectLessonSignals.budgetHint")}</p>
        <BudgetEditor value={budget} onChange={setBudget} disabled={busy || active || loading} testIdPrefix="lesson-emphasis" />
        <button type="button" className={`${button} mt-2`} disabled={busy || active || loading} onClick={() => setBudget(defaults.current)}>{t("subjectWorkbench.documentBudgetRestore")}</button>
      </details>
    </details>
    {error && <p role="alert" className="break-words text-xs text-red-700 dark:text-red-300" data-testid="lesson-emphasis-error">{error}</p>}
    {loading && <p className="text-xs text-[var(--muted-foreground)]">{t("subjectLessons.loading")}</p>}
    {job && <div className="space-y-1 text-xs" data-testid="lesson-emphasis-result" data-status={job.job.status} data-job-id={job.job.job_id}>
      <p className="font-medium">{t("subjectLessonSignals.latestAttempt")} · {statusText(active ? job.job.status : job.coverage.state)}</p>
      <p>{countText(job.coverage.aggregate)} · {t("subjectLessonSignals.reused", {count: job.reused_windows})}</p>
      {job.budget ? <p>{t("subjectWorkbench.batchUsage", {calls: job.budget.wire_calls, input: job.budget.actual_input_tokens ?? "—", output: job.budget.actual_output_tokens ?? "—"})}</p> : <p className="text-amber-700 dark:text-amber-300" role="alert">{job.budget_error?.message || t("subjectLessonSignals.budgetUnavailable")}</p>}
      {!job.current && <p className="text-amber-700 dark:text-amber-300">{t("subjectLessonSignals.stale")}</p>}
      {job.restart_required && <p className="text-amber-700 dark:text-amber-300">{t("subjectWorkbench.emphasisRestart")}</p>}
      {job.stop_reason && <p className="break-words text-amber-700 dark:text-amber-300" role="alert">{job.stop_reason.message}</p>}
      <details><summary className="cursor-pointer">{t("subjectLessonSignals.memberCoverage")}</summary><ul className="mt-1 space-y-1">{job.coverage.members.map(member => <li key={member.lecture_id} data-testid="lesson-member-coverage" className="break-words">{member.recording_name || sourceMap.get(member.lecture_id)?.title || t("subjectLessons.missingRecording")} · {countText(member)}{!member.source_available && ` · ${t("subjectLessons.sourceUnavailable")}`}</li>)}</ul></details>
    </div>}
    {publication && <div className="space-y-2 rounded-lg bg-[var(--muted)]/50 p-3 text-xs" data-testid="lesson-publication-status" data-state={currentPublication?.status ?? "none"}>
      <p className="font-medium">{t("subjectLessonSignals.savedMaterial")}</p>
      {currentPublication ? <>
        <p>{currentPublication.current ? t(currentPublication.status === "empty" ? "subjectLessonSignals.empty" : "subjectLessonSignals.saved") : t("subjectLessonSignals.savedStale")}</p>
        {currentPublication.status === "partial" && <p className="text-amber-700 dark:text-amber-300">{t("subjectLessonSignals.partialPublished")}</p>}
        {working && currentPublication.generation_id !== working.generation_id && <p>{t("subjectLessonSignals.previousRetained")}</p>}
      </> : <p>{t("subjectLessonSignals.notPublished")}</p>}
      {publication.publication_error && <div role="alert"><p className="text-red-700 dark:text-red-300">{t("subjectLessonSignals.saveFailed")} {publication.publication_error.message}</p>
        {!publication.retry_target?.current && <p className="mt-1">{t("subjectLessonSignals.retrySaveStale")}</p>}
        <button type="button" className={`${button} mt-2`} disabled={busy || active || !publication.retry_target?.current} onClick={() => void publish(false)} data-testid="lesson-publication-retry">{t("subjectLessonSignals.retrySave")}</button>
      </div>}
      {needsPartialConfirmation && <div className="space-y-2 rounded border border-amber-500/50 p-2" data-testid="lesson-partial-confirmation">
        <p>{t(currentPublication ? "subjectLessonSignals.replacePartialHint" : "subjectLessonSignals.publishPartialHint")}</p>
        <label className="flex items-start gap-2"><input type="checkbox" checked={partialConfirmed} disabled={busy || active} onChange={event => setPartialConfirmed(event.target.checked)} data-testid="lesson-partial-ack" /><span>{t("subjectLessonSignals.partialAck")}</span></label>
        <button type="button" className={button} disabled={busy || active || !partialConfirmed} onClick={() => void publish(true)} data-testid="lesson-publish-partial">{t("subjectLessonSignals.publishPartial")}</button>
      </div>}
      {publication.history.length > 0 && <details data-testid="lesson-publication-history"><summary className="cursor-pointer">{t("subjectLessonSignals.history")}</summary><ul className="mt-1 space-y-1">{publication.history.map(item => <li key={item.publication_id}>{statusText(item.status)} · {item.created_at}<button type="button" className={`${button} ml-2`} disabled={busy} onClick={() => void action(scope => loadDerived(scope, item.generation_id))}>{t("subjectLessonSignals.viewEvidence")}</button></li>)}</ul></details>}
    </div>}
    {signals && <div className="space-y-2" data-testid="lesson-signals" data-generation-id={signals.generation_id ?? ""}>
      <div className="flex flex-wrap items-center gap-2 text-xs"><h4 className="font-medium">{t("subjectLessonSignals.results")}</h4>
        {currentPublication && viewGeneration !== currentPublication.generation_id && <button type="button" className={button} disabled={busy} onClick={() => void action(scope => loadDerived(scope, currentPublication.generation_id))}>{t("subjectLessonSignals.viewActive")}</button>}
        {working && viewGeneration !== working.generation_id && <button type="button" className={button} disabled={busy} onClick={() => void action(scope => loadDerived(scope, working.generation_id))} data-testid="lesson-view-working">{t("subjectLessonSignals.viewWorking")}</button>}
      </div>
      {!signals.current && signals.generation_id && <p className="text-xs text-amber-700 dark:text-amber-300">{t("subjectLessonSignals.stale")}</p>}
      {signals.state === "empty" && <p className="text-xs">{t("subjectLessonSignals.empty")}</p>}
      <p className="text-xs text-[var(--muted-foreground)]">{t("subjectLessonSignals.reviewHint")}</p>
      <div className="max-h-[32rem] space-y-3 overflow-y-auto">{signals.items.map(signal => <article key={signal.signal_id} className="space-y-2 rounded-lg border border-[var(--border)] p-3 text-xs" data-testid="lesson-signal" data-signal-id={signal.signal_id} data-review-state={signal.review_state}>
        <div className="flex flex-wrap items-center justify-between gap-2"><span className="font-medium">{t(`subjectWorkbench.signalKind_${signal.signal_kind}`)} · {signal.topic}</span><span>{t(`subjectLessonSignals.review_${signal.review_state}`)}</span></div>
        {(signal.exam_year !== null || signal.term) && <p>{[signal.term, signal.exam_year].filter(value => value !== null && value !== "").join(" · ")}</p>}
        <p className="text-[var(--muted-foreground)]">{t("subjectLessonSignals.summary")}</p><SubjectTextRenderer content={signal.description} variant="compact" />
        {signal.evidence.map((ref, index) => <blockquote key={`${ref.lecture_id}:${ref.block_id}:${index}`} className="border-l-2 border-[var(--border)] pl-2"><SubjectTextRenderer content={ref.quote} variant="compact" />
          <p className="mt-1 break-words text-[var(--muted-foreground)]" data-testid="lesson-evidence-source">{t("subjectLessonSignals.evidence", {lesson: lesson.title, recording: ref.recording_name_at_extraction})} · {t(ref.source_kind === "clean" ? "subjectLessonSignals.clean" : "subjectLessonSignals.raw")} · {ref.time_range ? `${clock(ref.time_range.start_ms)}–${clock(ref.time_range.end_ms)}` : t("subjectLessonSignals.noTime")}</p>
          {sourceMap.get(ref.lecture_id)?.origin !== "paste" && sourceMap.get(ref.lecture_id)?.audio_available === false && <p className="text-amber-700 dark:text-amber-300">{t("subjectLessons.audioUnavailable")}</p>}
          <button type="button" className={`${button} mt-1`} onClick={() => onOpenRecording(ref.lecture_id)} disabled={!sourceMap.has(ref.lecture_id)}>{t("subjectLessonSignals.openRecording")}</button>
        </blockquote>)}
        {signal.validity !== "current" && <p className="text-amber-700 dark:text-amber-300">{t("subjectLessonSignals.stale")}</p>}
        <div className="flex flex-wrap gap-2"><button type="button" className={button} disabled={busy || !signals.current || signal.review_state === "confirmed"} onClick={() => void review(signal, "confirmed")} data-testid="lesson-signal-confirm">{t("subjectLessonSignals.confirm")}</button><button type="button" className={button} disabled={busy || !signals.current || signal.review_state === "rejected"} onClick={() => void review(signal, "rejected")} data-testid="lesson-signal-reject">{t("subjectLessonSignals.reject")}</button>{signal.review_state !== "proposed" && <button type="button" className={button} disabled={busy || !signals.current} onClick={() => void review(signal, "proposed")} data-testid="lesson-signal-reset">{t("subjectLessonSignals.resetReview")}</button>}</div>
      </article>)}</div>
    </div>}
  </section>;
}
