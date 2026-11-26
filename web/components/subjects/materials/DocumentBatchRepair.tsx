"use client";

import {useCallback, useEffect, useMemo, useState} from "react";
import {useTranslation} from "react-i18next";

import SubjectDialog from "@/components/subjects/SubjectDialog";
import type {BudgetDraft} from "@/components/subjects/learning/BudgetEditor";
import DocumentBudgetEditor, {documentDefaultBudget} from "./DocumentBudgetEditor";
import type {DocumentRepairBatch, DocumentRepairSummary, JobView, SubjectWorkbenchClient} from "@/lib/subject-workbench";

export default function DocumentBatchRepair({client, open, onClose, onLocate}: {
  client: SubjectWorkbenchClient; open: boolean; onClose: () => void;
  onLocate: (materialId: string, page?: number) => void;
}) {
  const {t} = useTranslation();
  const [summary, setSummary] = useState<DocumentRepairSummary | null>(null);
  const [job, setJob] = useState<JobView | null>(null);
  const [result, setResult] = useState<DocumentRepairBatch | null>(null);
  const [budget, setBudget] = useState<BudgetDraft | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const [visible, setVisible] = useState(100);
  const targetCount = summary?.target_count ?? 0;
  const defaultBudget = useMemo(() => documentDefaultBudget(targetCount,
    Number(summary?.budget_estimate?.max_single_output || 512)), [summary, targetCount]);
  const label = (value: string) => t(`subjectWorkbench.batchStatus_${value}`, {
    defaultValue: t("subjectWorkbench.batchStatus_unknown"),
  });
  const reasonLabel = (value: string) => t(`subjectWorkbench.previewReason_${value}`, {
    defaultValue: t(`subjectWorkbench.batchReason_${value}`, {defaultValue: t("subjectWorkbench.batchReason_other")}),
  });

  const loadSummary = useCallback(async () => {
    const value = await client.getDocumentRepairSummary();
    setSummary(value);
  }, [client]);

  const loadJob = useCallback(async (jobId: string) => {
    const value = await client.getDocumentRepair(jobId);
    setJob(value.job);
    setResult(value);
    if (!["queued", "running"].includes(value.job.status)) setBusy(false);
    const stored = value.budget.budget as Partial<BudgetDraft> | undefined;
    if (stored) setBudget(previous => previous ?? {
      mode: stored.mode ?? "limited", max_wire_calls: stored.max_wire_calls ?? null,
      max_input_tokens: stored.max_input_tokens ?? null, max_output_tokens: stored.max_output_tokens ?? null,
      max_single_output: stored.max_single_output ?? 512, max_concurrency: stored.max_concurrency ?? 1,
      deadline_seconds: 86400,
    });
  }, [client]);

  useEffect(() => {
    if (!open) return;
    let current = true;
    void Promise.resolve().then(async () => {
      if (!current) return;
      setBusy(true); setError(""); setNotice(""); setBudget(null); setVisible(100);
      setJob(null); setResult(null);
      await loadSummary();
      const page = await client.listJobs("document_batch_repair");
      if (current && page.items.length) await loadJob(page.items[0].job_id);
    }).catch(failure => { if (current) setError(failure instanceof Error ? failure.message : t("subjectWorkbench.actionFailed")); })
      .finally(() => { if (current) setBusy(false); });
    return () => { current = false; };
  }, [open, client, loadSummary, loadJob, t]);

  useEffect(() => {
    if (!open || !job || !["queued", "running"].includes(job.status)) return;
    const timer = window.setInterval(() => {
      void loadJob(job.job_id).catch(failure => setError(failure instanceof Error ? failure.message : t("subjectWorkbench.actionFailed")));
    }, 1200);
    return () => window.clearInterval(timer);
  }, [open, job, loadJob, t]);

  async function submit(resume = false) {
    if (!summary || (resume && !job)) return;
    setBusy(true); setError("");
    try {
      const input = {budget: {...(budget ?? defaultBudget), version: 2} as unknown as Record<string, unknown>};
      const made = resume ? await client.resumeDocumentRepair(job!.job_id, input)
        : await client.startDocumentRepair({...input, expectedSummaryVersion: summary.version});
      setJob(made.job);
      setNotice(t(resume ? "subjectWorkbench.batchRepairResumed" : "subjectWorkbench.batchRepairStarted"));
      await loadJob(made.job.job_id);
    } catch (failure) {
      setError(failure instanceof Error ? failure.message : t("subjectWorkbench.actionFailed"));
      setBusy(false);
    }
  }

  async function cancel() {
    if (!job) return;
    try {
      const current = (await client.getJob(job.job_id)).job;
      if (current.can_cancel) await client.cancelJob(current.job_id, current.revision);
      await loadJob(current.job_id);
    } catch (failure) { setError(failure instanceof Error ? failure.message : t("subjectWorkbench.actionFailed")); }
  }

  if (!open) return null;
  const active = Boolean(job && ["queued", "running"].includes(job.status));
  return <SubjectDialog open={open} onClose={onClose} title={t("subjectWorkbench.batchRepairTitle")}
    width="md" testId="document-batch-repair" closeTestId="batch-repair-close">
    <div className="p-4">
      <p className="text-xs opacity-65" data-testid="batch-repair-summary">{t("subjectWorkbench.batchRepairSummary", {targets: targetCount, pages: summary?.total_pages ?? 0, files: summary?.files.length ?? 0})}</p>
      {error && <p className="mt-2 text-sm text-rose-700" role="alert" data-testid="batch-repair-error">{error}</p>}
      {notice && <p className="mt-2 text-xs text-emerald-700" data-testid="batch-repair-notice">{notice}</p>}
      <div className="mt-2 flex flex-wrap gap-2 text-xs" data-testid="batch-repair-counts">
        {Object.entries(summary?.counts ?? {}).map(([key, value]) => <span key={key} className="rounded bg-[var(--muted)] px-2 py-1">{label(key)} · {value}</span>)}
      </div>
      <div className="mt-2 space-y-1 text-xs">
        {summary?.files.map(file => <div key={file.material_id} className="flex flex-wrap justify-between gap-2">
          <button type="button" className="underline" onClick={() => onLocate(file.material_id)}>{file.filename}</button>
          <span>{Object.entries(file.counts).map(([key, count]) => `${label(key)} ${count}`).join(" · ")}{file.blockers.length ? ` · ${file.blockers.map(reasonLabel).join(" · ")}` : ""}</span>
        </div>)}
      </div>
      <div className="mt-3 max-h-64 overflow-y-auto rounded border" data-testid="batch-repair-targets">
        {(summary?.targets ?? []).slice(0, visible).map(row => <div key={row.target_id} className="flex flex-wrap items-center justify-between gap-1 border-b px-2 py-1 text-xs last:border-0">
          <button type="button" className="underline" onClick={() => onLocate(row.material_id, row.page ?? undefined)}>{row.filename} · {t("subjectWorkbench.pdfPageLabel", {page: row.page ?? row.slide ?? "?"})}</button>
          <span className="opacity-65">{row.reasons.map(reasonLabel).join(" · ")}</span>
        </div>)}
        {summary && !summary.targets.length && <p className="p-2 text-xs opacity-60">{t("subjectWorkbench.batchRepairNone")}</p>}
      </div>
      <DocumentBudgetEditor testId="document-batch-budget" targetCount={targetCount || null}
        maxSingleOutput={Number(summary?.budget_estimate?.max_single_output || 512)} value={budget}
        onChange={setBudget} onReset={() => setBudget(null)} disabled={active || busy} />
      <div className="mt-3 flex flex-wrap gap-2">
        <button type="button" onClick={() => void submit()} disabled={busy || active || !targetCount}
          className="rounded bg-[var(--primary)] px-3 py-1.5 text-sm text-[var(--primary-foreground)] disabled:opacity-50" data-testid="batch-repair-start">{t("subjectWorkbench.batchRepairStart")}</button>
        {job?.can_retry && <button type="button" onClick={() => void submit(true)} disabled={busy || active}
          className="rounded border px-3 py-1.5 text-sm" data-testid="batch-repair-resume">{t("subjectWorkbench.batchRepairResume")}</button>}
        {active && <button type="button" onClick={() => void cancel()} className="rounded border px-3 py-1.5 text-sm" data-testid="batch-repair-cancel">{t("subjectWorkbench.cancel")}</button>}
        <button type="button" onClick={() => void loadSummary().catch(failure => setError(String(failure)))} disabled={busy}
          className="rounded border px-3 py-1.5 text-sm" data-testid="batch-repair-refresh">{t("subjectWorkbench.refresh")}</button>
      </div>
      {job && <div className="mt-3 rounded border p-2 text-xs" data-testid="batch-repair-job">
        <div data-testid="batch-repair-job-status" data-status={job.status}>{label(job.status)} · {label(job.phase)}</div>
        {(result?.results ?? []).slice(0, visible).map(row => <div key={row.target_id} className="mt-1 flex justify-between gap-2">
          <button type="button" className="underline" onClick={() => onLocate(row.material_id, row.page ?? undefined)}>{row.filename ?? summary?.files.find(file => file.material_id === row.material_id)?.filename} · {row.page ?? row.slide}</button>
          <span>{label(row.status)}{row.reason ? ` · ${reasonLabel(row.reason)}` : ""}</span>
        </div>)}
        {result?.budget && <div className="mt-2 opacity-70" data-testid="batch-repair-usage">{t("subjectWorkbench.batchUsage", {
          calls: result.budget.wire_calls ?? 0, input: result.budget.actual_input_tokens ?? "—", output: result.budget.actual_output_tokens ?? "—",
        })}</div>}
      </div>}
      {Math.max(summary?.target_count ?? 0, result?.results.length ?? 0) > visible && <button type="button" className="mt-2 text-xs underline" onClick={() => setVisible(value => value + 100)} data-testid="batch-repair-more">{t("subjectWorkbench.loadMore")}</button>}
    </div>
  </SubjectDialog>;
}
