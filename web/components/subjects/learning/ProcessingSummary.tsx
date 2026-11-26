"use client";

import { useEffect, useRef, useState } from "react";
import { AlertTriangle, Coins, RotateCcw, Wrench } from "lucide-react";
import { useTranslation } from "react-i18next";

import {
  JobView,
  MaterialView,
  PipelineRunView,
  SubjectWorkbenchClient,
} from "@/lib/subject-workbench";
import BudgetEditor, {
  BudgetDraft,
  DEFAULT_LEARNING_DRAFT,
  budgetPayload,
  draftFromBudget,
} from "@/components/subjects/learning/BudgetEditor";
import AutoRepairStatus from "@/components/subjects/materials/AutoRepairStatus";

type Props = {
  client: SubjectWorkbenchClient;
  material: MaterialView;
  pipeline: PipelineRunView | null;
  job: JobView | null;
  onChanged: () => void;
  onRepair?: () => void;
};

const BUDGET_STATUS_KEYS: Record<string, string> = {
  active: "subjectWorkbench.processingBudgetActive",
  completed: "subjectWorkbench.processingBudgetCompleted",
  closed: "subjectWorkbench.processingBudgetClosed",
  exhausted: "subjectWorkbench.processingBudgetStopped",
};

function number(value: number | null | undefined): string {
  if (value === null || value === undefined) return "—";
  return new Intl.NumberFormat().format(value);
}

export default function ProcessingSummary({client, material, pipeline, job, onChanged, onRepair}: Props) {
  const {t} = useTranslation();
  const [open, setOpen] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const budget = job?.budget ?? null;
  const canContinue = Boolean(
    job
      && budget
      && ["completed", "failed", "cancelled", "interrupted"].includes(job.status)
      && job.stop_reason?.code === "budget_exhausted",
  );
  const [continueBudget, setContinueBudget] = useState<BudgetDraft>(DEFAULT_LEARNING_DRAFT);
  const lastBudgetKey = useRef("");
  useEffect(() => {
    if (!budget) return;
    const key = JSON.stringify([
      budget.budget.version, budget.budget.mode, budget.budget.max_wire_calls,
      budget.budget.max_input_tokens, budget.budget.max_output_tokens,
      budget.budget.max_single_output, budget.budget.max_concurrency,
      budget.budget.deadline_at, budget.wire_calls,
    ]);
    if (key === lastBudgetKey.current) return;
    lastBudgetKey.current = key;
    setContinueBudget(draftFromBudget(budget.budget, {
      ...DEFAULT_LEARNING_DRAFT,
      max_wire_calls: Math.max(1, Number(budget.wire_calls ?? 0) + 4),
    }));
  }, [budget]);


  if (!job) return null;

  async function continueProcessing() {
    if (!job) return;
    setBusy(true);
    setError("");
    setNotice("");
    try {
      const result = await client.continueProcessing({
        runId: pipeline?.run_id,
        runRevision: pipeline?.revision,
        jobId: job.job_id,
        jobRevision: job.revision,
        budget: budgetPayload(continueBudget),
      });
      setNotice(t("subjectWorkbench.processingContinueQueued", {job: result.job.job_id}));
      onChanged();
    } catch (failure) {
      setError(failure instanceof Error ? failure.message : t("subjectWorkbench.processingContinueFailed"));
    } finally {
      setBusy(false);
    }
  }

  const budgetStopped = job.stop_reason?.code === "budget_exhausted";
  return (
    <section className="mt-3 rounded-lg border border-[var(--border)] bg-[var(--background)]/60 p-3 text-xs" data-testid="processing-summary">
      <div className="flex flex-wrap items-start gap-2">
        <Coins size={15} className="mt-0.5 text-[var(--muted-foreground)]" aria-hidden />
        <div className="min-w-0 flex-1">
          <div className="font-medium">{t("subjectWorkbench.processingSummaryTitle")}</div>
          <div className="mt-0.5 text-[var(--muted-foreground)]" data-testid="processing-status">
            {t("subjectWorkbench.processingJobState", {status: t(`subjectWorkbench.studyValue.${job.status}`, {defaultValue: job.status})})}
            {budget
              ? ` · ${BUDGET_STATUS_KEYS[budget.status] ? t(BUDGET_STATUS_KEYS[budget.status]) : budget.status}`
              : ` · ${t("subjectWorkbench.processingNoBudget")}`}
          </div>
        </div>
        {budgetStopped && (
          <span className="rounded bg-amber-100 px-2 py-0.5 text-amber-900 dark:bg-amber-500/15 dark:text-amber-200" data-testid="processing-budget-exhausted">
            {t("subjectWorkbench.processingBudgetExhausted")}
          </span>
        )}
      </div>

      {budget && (
        <div className="mt-2 grid gap-1 sm:grid-cols-2">
          <div className="rounded bg-[var(--muted)] px-2 py-1" data-testid="processing-actual">
            <span className="font-medium">{t("subjectWorkbench.processingActual")}: </span>
            {t("subjectWorkbench.processingActualLine", {
              input: number(budget.actual_input_tokens),
              output: number(budget.actual_output_tokens),
              unknown: budget.unknown_usage_attempts,
            })}
            {!budget.actual_usage_complete && (
              <span className="ml-1 rounded bg-amber-100 px-1 text-[10px] text-amber-900 dark:bg-amber-500/15 dark:text-amber-200" data-testid="processing-unknown-usage">
                {t("subjectWorkbench.processingUnknownUsage")}
              </span>
            )}
          </div>
          <div className="rounded bg-[var(--muted)] px-2 py-1" data-testid="processing-estimate">
            <span className="font-medium">{t("subjectWorkbench.processingEstimate")}: </span>
            {t("subjectWorkbench.processingEstimateLine", {
              input: number(budget.estimated_input_tokens),
            })}
          </div>
          <div className="rounded bg-[var(--muted)] px-2 py-1" data-testid="processing-reserved">
            <span className="font-medium">{t("subjectWorkbench.processingReserved")}: </span>
            {t("subjectWorkbench.processingReservedLine", {
              input: number(budget.reserved_input_tokens),
              output: number(budget.reserved_output_tokens),
            })}
          </div>
          <div className="rounded bg-[var(--muted)] px-2 py-1" data-testid="processing-remaining">
            <span className="font-medium">{t("subjectWorkbench.processingRemaining")}: </span>
            {budget.budget.mode === "unlimited" || budget.remaining.wire_calls === null
              ? t("subjectWorkbench.processingRemainingUnlimitedLine")
              : t("subjectWorkbench.processingRemainingLine", {
                calls: number(budget.remaining.wire_calls),
                tokens: number(budget.remaining.output_tokens),
              })}
          </div>
          <div className="rounded bg-[var(--muted)] px-2 py-1" data-testid="processing-reused">
            <span className="font-medium">{t("subjectWorkbench.processingReused")}: </span>
            {t("subjectWorkbench.processingReusedLine", {count: budget.cache_reused})}
          </div>
        </div>
      )}

      {job.base_parse_summary && <p data-testid="processing-base-parse">{t(
        job.base_parse_summary.finished ? "pairReview.parseFinished" : "pairReview.parseInProgress",
        {...job.base_parse_summary},
      )}</p>}
      {job.auto_repair && <AutoRepairStatus value={job.auto_repair} testId="processing-auto-repair-status" />}
      {job.auto_repair && onRepair && ["failed","completed_partial","interrupted"].includes(job.auto_repair.status) &&
        <button type="button" onClick={onRepair} className="mt-2 rounded border px-2 py-1 text-xs">{t("pairReview.continueRepair")}</button>}
      {job.stop_reason && (
        <div className="mt-2 rounded border border-amber-300/60 bg-amber-500/10 px-2 py-1 text-amber-900 dark:text-amber-200" data-testid="processing-stop-reason">
          <AlertTriangle size={12} className="mr-1 inline" aria-hidden />
          {job.stop_reason.message}
        </div>
      )}

      {canContinue && (
        <div className="mt-2">
          <button
            type="button"
            onClick={() => setOpen(value => !value)}
            className="inline-flex items-center gap-1 rounded border border-[var(--border)] px-2 py-1 hover:bg-[var(--muted)]"
            aria-expanded={open}
            data-testid="continue-processing"
          >
            <RotateCcw size={12} aria-hidden />
            {t("subjectWorkbench.processingContinue")}
          </button>
          {open && (
            <div className="mt-2 rounded border border-[var(--border)] p-2" data-testid="continue-budget-advanced">
              <div className="mb-1 flex items-center gap-1 text-[11px] text-[var(--muted-foreground)]">
                <Wrench size={12} aria-hidden />
                {t("subjectWorkbench.processingAdvancedBudget")}
              </div>
              <BudgetEditor
                value={continueBudget}
                onChange={setContinueBudget}
                disabled={busy}
                testIdPrefix="continue-budget"
              />
              <p className="mt-1 text-[10px] text-[var(--muted-foreground)]">{t("subjectWorkbench.processingContinueHint")}</p>
              <button
                type="button"
                onClick={() => void continueProcessing()}
                disabled={busy}
                className="mt-2 rounded bg-[var(--primary)] px-2.5 py-1 text-xs text-[var(--primary-foreground)] disabled:opacity-50"
                data-testid="continue-submit"
              >
                {busy ? t("subjectWorkbench.processingContinuing") : t("subjectWorkbench.processingContinueSubmit")}
              </button>
            </div>
          )}
        </div>
      )}

      {notice && <div className="mt-2 text-emerald-700 dark:text-emerald-300" data-testid="continue-result">{notice}</div>}
      {error && <div className="mt-2 text-red-700 dark:text-red-300" role="alert" data-testid="continue-error">{error}</div>}
      <div className="mt-1 text-[10px] text-[var(--muted-foreground)]">
        {t("subjectWorkbench.processingMaterial", {name: material.filename})}
        {pipeline ? ` · ${pipeline.run_id}` : ""}
      </div>
    </section>
  );
}
