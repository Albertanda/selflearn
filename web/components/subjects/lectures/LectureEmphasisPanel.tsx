"use client";

import {useCallback, useEffect, useRef, useState} from "react";
import {useTranslation} from "react-i18next";
import BudgetEditor, {type BudgetDraft, DEFAULT_LEARNING_DRAFT, budgetPayload, draftFromBudget, draftFromDefault} from "@/components/subjects/learning/BudgetEditor";
import SubjectTextRenderer from "@/components/subjects/SubjectTextRenderer";
import LectureSourceLabel from "./LectureSourceLabel";
import type {LectureEmphasisView, SubjectWorkbenchClient} from "@/lib/subject-workbench";

export default function LectureEmphasisPanel({client, lectureId, beforeStart, onPointsChanged, readOnly = false}: {
  client: SubjectWorkbenchClient; lectureId: string; beforeStart: () => Promise<string>; onPointsChanged: () => void;
  readOnly?: boolean;
}) {
  const {t} = useTranslation();
  const [value, setValue] = useState<LectureEmphasisView | null>(null);
  const [budget, setBudget] = useState<BudgetDraft>(DEFAULT_LEARNING_DRAFT);
  const defaults = useRef(DEFAULT_LEARNING_DRAFT);
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const pending = useRef(false);
  const last = useRef("");
  const epoch = useRef(0);
  const active = value?.lecture_id === lectureId && (value?.job.status === "queued" || value?.job.status === "running");
  const activeJobId = value?.job.job_id;
  const notify = useCallback((next: LectureEmphasisView) => {
    setValue(next);
    const key = next.job.job_id + next.job.revision;
    if (!["queued", "running"].includes(next.job.status) && last.current !== key) {
      last.current = key; onPointsChanged();
    }
  }, [onPointsChanged]);
  useEffect(() => {
    const scope = ++epoch.current;
    setValue(null); setError(""); setBusy(false); pending.current = false;
    let current = true;
    void Promise.all([client.getLectureEmphasis(lectureId), client.getBudgetSettings()]).then(([stored, settings]) => {
      if (!current) return;
      setValue(stored.result); setError("");
      const next = draftFromDefault(settings.learning_index, DEFAULT_LEARNING_DRAFT);
      defaults.current = next;
      setBudget(draftFromBudget(stored.result?.budget.budget, next));
    }).catch(e => {if (current) setError(e instanceof Error ? e.message : t("subjectWorkbench.actionFailed"));});
    return () => {current = false; if (epoch.current === scope) ++epoch.current;};
  }, [client, lectureId, t]);
  useEffect(() => {
    if (!active || !activeJobId) return;
    let current = true;
    const timer = window.setInterval(() => {void client.getEmphasisJob(activeJobId).then(next => {if (current) notify(next);}).catch(e => {if (current) setError(String(e));});}, 1000);
    return () => {current = false; window.clearInterval(timer);};
  }, [active, activeJobId, client, notify]);
  async function start(resume = false) {
    if (pending.current) return;
    const scope = epoch.current;
    pending.current = true; setBusy(true); setError("");
    try {
      let next: LectureEmphasisView;
      if (resume && value) next = await client.resumeEmphasisJob(value.job.job_id, budgetPayload(budget));
      else {
        const revision = await beforeStart();
        if (scope !== epoch.current) return;
        next = await client.createEmphasisJob(lectureId, {expectedRevision: revision, budget: budgetPayload(budget)});
      }
      if (scope === epoch.current) notify(next);
    } catch (e) {if (scope === epoch.current) setError(e instanceof Error ? e.message : t("subjectWorkbench.actionFailed"));}
    finally {if (scope === epoch.current) {pending.current = false; setBusy(false);}}
  }
  async function cancel() {
    if (!value) return;
    const scope = epoch.current;
    try {
      const latest = (await client.getJob(value.job.job_id)).job;
      if (latest.can_cancel) await client.cancelJob(latest.job_id, latest.revision);
      const next = await client.getEmphasisJob(latest.job_id);
      if (scope === epoch.current) notify(next);
    } catch (e) {if (scope === epoch.current) setError(e instanceof Error ? e.message : t("subjectWorkbench.actionFailed"));}
  }
  return <section className="mt-3 space-y-2 rounded-lg border border-[var(--border)] p-3 text-xs" data-testid="lecture-emphasis-panel">
    <p className="text-[var(--muted-foreground)]">{t(readOnly ? "subjectLessonSignals.legacyHint" : "subjectWorkbench.emphasisHint")}</p>
    {!readOnly && <details data-testid="emphasis-budget"><summary>{t("subjectWorkbench.emphasisBudget")}</summary>
      <BudgetEditor value={budget} onChange={setBudget} disabled={busy || active} testIdPrefix="emphasis" />
      <button type="button" className="mt-1 rounded border px-2 py-1" onClick={() => setBudget(defaults.current)} disabled={busy || active}>{t("subjectWorkbench.documentBudgetRestore")}</button>
    </details>}
    {!readOnly && <div className="flex flex-wrap gap-2">
      <button type="button" className="rounded border px-3 py-1" data-testid="emphasis-start" disabled={busy || active} onClick={() => void start()}>{t("subjectWorkbench.emphasisStart")}</button>
      {value?.job.can_retry && value.current && !active && <button type="button" className="rounded border px-3 py-1" data-testid="emphasis-resume" disabled={busy} onClick={() => void start(true)}>{t("subjectWorkbench.emphasisRetry")}</button>}
      {active && <button type="button" className="rounded border px-3 py-1" data-testid="emphasis-cancel" onClick={() => void cancel()}>{t("subjectWorkbench.cancel")}</button>}
    </div>}
    {error && <p role="alert" className="text-red-700 dark:text-red-300">{error}</p>}
    {readOnly && !value && !error && <p>{t("subjectLessonSignals.noLegacy")}</p>}
    {value && value.lecture_id === lectureId && <div data-testid="emphasis-result" data-job-id={value.job.job_id} data-status={value.job.status}>
      <p>{t("subjectWorkbench.emphasisProgress", {done: value.successful_windows, total: value.total_windows, reused: value.reused_windows, count: value.points.length})}</p>
      <p>{t("subjectWorkbench.batchUsage", {calls: value.budget.wire_calls, input: value.budget.actual_input_tokens ?? "—", output: value.budget.actual_output_tokens ?? "—"})}</p>
      {!value.current && <p className="text-amber-700">{t("subjectWorkbench.emphasisStale")}</p>}
      {value.restart_required && <p className="text-amber-700">{t("subjectWorkbench.emphasisRestart")}</p>}
      {value.stop_reason && <p role="alert" className="text-amber-700">{value.stop_reason.message}</p>}
      {!value.points.length && value.job.phase === "completed" && <p>{t("subjectWorkbench.emphasisEmpty")}</p>}
      <div className="max-h-72 space-y-2 overflow-auto">
        {value.points.map(point => <article key={point.candidate_id} className="rounded border border-[var(--border)] p-2">
          <span className="font-medium">{t(`subjectWorkbench.signalKind_${point.signal_kind}`)} · {point.topic}</span>
          {point.evidence.map((ref, i) => <div key={i}><SubjectTextRenderer content={ref.quote} variant="compact" />
            <LectureSourceLabel source={value.source_display} time={ref.time_range} />
          </div>)}
        </article>)}
      </div>
    </div>}
  </section>;
}
