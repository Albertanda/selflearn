"use client";

import { AlertTriangle, CheckCircle2, CircleDashed, ListTree, RotateCcw } from "lucide-react";
import { useTranslation } from "react-i18next";

import {
  JobView,
  StudyCoverageMaterial,
  StudyStatus,
  WindowDiagnostic,
  indexErrorAction,
  studyLabel,
} from "@/lib/subject-workbench";

type Coverage = NonNullable<StudyStatus["coverage"]>["summary"];

type Props = {
  latest: JobView | null;
  status: StudyStatus | null;
  busy: string;
  onRetryPartial: (job: JobView) => void;
};

const ACTIVE_JOB = new Set(["queued", "running"]);
const COVERAGE_LABEL: Record<string, string> = {
  complete: "subjectWorkbench.studyCoverageComplete",
  partial: "subjectWorkbench.studyCoveragePartial",
  failed: "subjectWorkbench.studyCoverageFailed",
  unsupported: "subjectWorkbench.studyCoverageUnsupported",
  unprocessed: "subjectWorkbench.studyCoverageUnprocessed",
  not_started: "subjectWorkbench.studyCoverageNotStarted",
};
const PREP_LABEL: Record<string, string> = {
  ready: "subjectWorkbench.studyPrepReady",
  partial: "subjectWorkbench.studyPrepPartial",
  unsupported: "subjectWorkbench.studyPrepUnsupported",
  unprocessed: "subjectWorkbench.studyPrepUnprocessed",
  failed: "subjectWorkbench.studyPrepFailed",
};
const PREP_REASON: Record<string, string> = {
  ocr_budget_exhausted: "subjectWorkbench.studyReasonOcrBudget",
  recording_without_text: "subjectWorkbench.studyReasonRecording",
  raw_lecture_requires_cleaned_transcript: "subjectWorkbench.studyReasonRawLecture",
  vision_unavailable: "subjectWorkbench.studyReasonVision",
  ocr_needs_review: "subjectWorkbench.studyReasonOcrReview",
  formula_needs_review: "subjectWorkbench.studyReasonFormulaReview",
  image_needs_review: "subjectWorkbench.studyReasonImageReview",
  parser_unavailable: "subjectWorkbench.studyReasonParser",
  parser_unsupported: "subjectWorkbench.studyReasonParser",
  parse_failed: "subjectWorkbench.studyReasonParse",
  invalid_source: "subjectWorkbench.studyReasonInvalidSource",
  parse_timeout: "subjectWorkbench.studyReasonParse",
  source_missing: "subjectWorkbench.studyReasonSourceMissing",
  source_changed: "subjectWorkbench.studyReasonSourceChanged",
  source_unreadable: "subjectWorkbench.studyReasonSourceMissing",
  truncated: "subjectWorkbench.studyReasonOcrTruncated",
  output_truncated: "subjectWorkbench.studyReasonOcrTruncated",
  empty: "subjectWorkbench.studyReasonOcrEmpty",
  no_text: "subjectWorkbench.studyReasonOcrEmpty",
  timeout: "subjectWorkbench.studyReasonTimeout",
  vision_failed: "subjectWorkbench.studyReasonVisionFailed",
  provider_error: "subjectWorkbench.studyReasonVisionFailed",
  reasoning_budget_exhausted: "subjectWorkbench.studyReasonOcrTruncated",
  unsupported_image: "subjectWorkbench.studyReasonImageUnsupported",
};
const DIAGNOSTIC_ACTION: Record<string, string> = {
  retry: "subjectWorkbench.studyDiagActionRetry",
  wait_retry: "subjectWorkbench.studyDiagActionWait",
  split_window: "subjectWorkbench.studyDiagActionSplit",
  reduce_scope: "subjectWorkbench.studyDiagActionScope",
  refresh_source: "subjectWorkbench.studyDiagActionSource",
  reauth: "subjectWorkbench.studyDiagActionAuth",
  fix_config: "subjectWorkbench.studyDiagActionConfig",
  resume: "subjectWorkbench.studyDiagActionResume",
  inspect: "subjectWorkbench.studyDiagActionInspect",
};

function coverageLine(coverage: Coverage | null | undefined, t: (key: string, values?: Record<string, unknown>) => string): string {
  if (!coverage) return t("subjectWorkbench.studyNoCoverage");
  return t("subjectWorkbench.studyCoverageWindows", {
    state: COVERAGE_LABEL[coverage.state] ? t(COVERAGE_LABEL[coverage.state]) : coverage.state,
    succeeded: coverage.windows_succeeded ?? coverage.successful,
    planned: coverage.windows_planned ?? coverage.total,
    failed: coverage.windows_failed ?? coverage.failed,
    unprocessed: coverage.windows_unprocessed ?? coverage.unprocessed,
  });
}

function problems(rows: StudyCoverageMaterial[]): StudyCoverageMaterial[] {
  return rows.filter(row => !["complete"].includes(row.state));
}

export default function StudyTaskSummary({latest, status, busy, onRetryPartial}: Props) {
  const {t, i18n} = useTranslation();
  const latestSummary = latest?.coverage ?? status?.latest_job?.coverage ?? null;
  const current = status?.current_coverage;
  const historical = status?.historical_coverage;
  const active = Boolean(latest && ACTIVE_JOB.has(latest.status));
  const needsAttention = Boolean(latest && latest.status !== "completed");
  const budget = [latest?.stop_reason?.code, latest?.error?.code]
    .some(code => Boolean(code && code.includes("budget")));
  const currentProblems = problems(current?.materials ?? []);
  const statusIcon = !latest
    ? <CircleDashed size={16} aria-hidden />
    : latest.status === "completed"
      ? <CheckCircle2 size={16} className="text-emerald-700 dark:text-emerald-300" aria-hidden />
      : <AlertTriangle size={16} className="text-amber-700 dark:text-amber-300" aria-hidden />;

  return (
    <section className="rounded-xl border border-[var(--border)] bg-[var(--card)] p-3 sm:p-4" data-testid="study-task-summary">
      <div className="flex flex-wrap items-start gap-2">
        <span className="mt-0.5 text-[var(--muted-foreground)]">{statusIcon}</span>
        <div className="min-w-0 flex-1">
          <div className="text-sm font-medium">{t("subjectWorkbench.studyTaskSummaryTitle")}</div>
          <div className="mt-0.5 text-xs text-[var(--muted-foreground)]" data-testid="study-latest-status">
            {latest
              ? t("subjectWorkbench.studyJobStatus", {status: studyLabel(latest.status, t)})
              : t("subjectWorkbench.studyNotBuilt")}
            {latest?.coverage ? ` · ${coverageLine(latest.coverage, t)}` : ""}
          </div>
        </div>
        {latest?.can_retry && (
          <button
            type="button"
            onClick={() => onRetryPartial(latest)}
            disabled={busy === "retry"}
            className="inline-flex items-center gap-1.5 rounded-md border border-amber-500/60 px-2.5 py-1 text-xs text-amber-700 hover:bg-amber-500/10 disabled:opacity-50 dark:text-amber-300"
            data-testid="retry-partial-study"
          >
            <RotateCcw size={13} aria-hidden />
            {t("subjectWorkbench.studyRetryPartial")}
          </button>
        )}
      </div>

      {budget && (
        <div className="mt-2 rounded-lg border border-amber-300/60 bg-amber-500/10 px-2.5 py-2 text-xs text-amber-900 dark:text-amber-200" data-testid="study-budget-exhausted">
          {t("subjectWorkbench.studyBudgetExhausted")}
        </div>
      )}
      {latest?.error && (
        <div className="mt-2 rounded-lg border border-red-300/60 bg-red-500/10 px-2.5 py-2 text-xs text-red-700 dark:text-red-300" data-testid="study-job-error">
          {latest.error.message}
          {indexErrorAction(latest.error.code) && (
            indexErrorAction(latest.error.code)!.href ? (
              <a href={indexErrorAction(latest.error.code)!.href} className="ml-1 underline">
                {t(indexErrorAction(latest.error.code)!.key)}
              </a>
            ) : (
              <span className="ml-1">· {t(indexErrorAction(latest.error.code)!.key)}</span>
            )
          )}
        </div>
      )}
      {latest?.stop_reason && (
        <div className="mt-2 rounded-lg border border-amber-300/60 bg-amber-500/10 px-2.5 py-2 text-xs text-amber-900 dark:text-amber-200" data-testid="study-stop-reason">
          {latest.stop_reason.message}
        </div>
      )}

      <div className="mt-3 grid gap-1.5 text-[11px]" data-testid="study-coverage-scopes">
        {latestSummary && (
          <div className="rounded-lg bg-[var(--muted)] px-2.5 py-1.5" data-testid="study-job-coverage">
            <span className="font-medium">{t("subjectWorkbench.studyThisJobCoverage")}: </span>
            {coverageLine(latestSummary, t)}
          </div>
        )}
        {current && (
          <div className="rounded-lg bg-[var(--muted)] px-2.5 py-1.5" data-testid="study-current-coverage">
            <span className="font-medium">{t("subjectWorkbench.studyCurrentCoverage")}: </span>
            {t("subjectWorkbench.studyCoverageMaterials", {
              state: COVERAGE_LABEL[current.summary.state] ? t(COVERAGE_LABEL[current.summary.state]) : current.summary.state,
              successful: current.summary.successful,
              total: current.summary.total,
            })}
            {current.summary.excluded_count ? ` · ${t("subjectWorkbench.studyCoverageExcluded", {count: current.summary.excluded_count})}` : ""}
          </div>
        )}
        {historical && (
          <div className="rounded-lg bg-[var(--muted)] px-2.5 py-1.5" data-testid="study-historical-coverage">
            <span className="font-medium">{t("subjectWorkbench.studyHistoricalCoverage")}: </span>
            {t("subjectWorkbench.studyCoverageMaterials", {
              state: COVERAGE_LABEL[historical.summary.state] ? t(COVERAGE_LABEL[historical.summary.state]) : historical.summary.state,
              successful: historical.summary.successful,
              total: historical.summary.total,
            })}
            {historical.deleted || historical.stale ? ` · ${t("subjectWorkbench.studyHistoricalStale", {deleted: historical.deleted ?? 0, stale: historical.stale ?? 0})}` : ""}
          </div>
        )}
      </div>

      {currentProblems.length > 0 && (
        <div className="mt-2 flex flex-wrap gap-1" data-testid="study-current-problems">
          {currentProblems.map(row => (
            <span
              key={row.material_id}
              title={row.failure_code ?? row.quality_reason ?? ""}
              className="rounded-full border border-amber-400/50 bg-amber-500/10 px-2 py-0.5 text-[10px] text-amber-900 dark:text-amber-200"
            >
              {row.filename}: {COVERAGE_LABEL[row.state] ? t(COVERAGE_LABEL[row.state]) : row.state}
              {row.failure_code ? ` · ${row.failure_code}` : ""}
              {row.quality_reason ? ` · ${row.quality_reason}` : ""}
              {Boolean(row.remaining_page_ranges?.length) && <span> · {i18n.language.startsWith("zh") ? "未完成页" : "Unfinished pages"} {
                row.remaining_page_ranges?.map(([first, last]) => first === last ? first : `${first}–${last}`).join(", ")
              }</span>}
            </span>
          ))}
        </div>
      )}

      {(status?.preparation?.rows?.length || latest?.diagnostics?.length || needsAttention) && (
        <details className="mt-3 rounded-lg border border-[var(--border)] bg-[var(--background)]/40 p-2 text-[11px]" data-testid="study-task-details">
          <summary className="inline-flex cursor-pointer items-center gap-1.5 text-[var(--muted-foreground)]">
            <ListTree size={13} aria-hidden />
            {t("subjectWorkbench.studyBuildDetails")}
          </summary>

          {status?.preparation?.rows?.length ? (
            <div className="mt-2 space-y-1 rounded border border-[var(--border)] p-2" data-testid="study-preparation">
              <div className="font-medium">{t("subjectWorkbench.studyPreparationTitle")}</div>
              <div className="text-[10px] text-[var(--muted-foreground)]">
                {t("subjectWorkbench.studyPreparationBudget", {
                  materials: status.preparation.budget.max_materials,
                  seconds: status.preparation.budget.prepare_timeout_seconds,
                  tokens: status.preparation.budget.max_ocr_tokens_per_image,
                })}
              </div>
              {status.preparation.rows.map(row => (
                <div key={row.material_id} className="flex flex-wrap items-center gap-1">
                  <span className="min-w-0 max-w-[18rem] truncate">{row.filename}</span>
                  <span className="rounded bg-[var(--muted)] px-1 py-0.5">
                    {PREP_LABEL[row.state] ? t(PREP_LABEL[row.state]) : row.state}
                  </span>
                  {row.reason && (
                    <span className="text-amber-700 dark:text-amber-300">
                      {PREP_REASON[row.reason] ? t(PREP_REASON[row.reason]) : row.reason}
                    </span>
                  )}
                  {row.derived && <span className="text-amber-700 dark:text-amber-300">{t("subjectWorkbench.studyDerivedOcr")}</span>}
                </div>
              ))}
            </div>
          ) : null}

          {latest?.diagnostics?.length ? (
            <details className="mt-2 rounded border border-[var(--border)] p-2 text-[10px]" data-testid="study-diagnostics">
              <summary className="cursor-pointer">
                {t("subjectWorkbench.studyDiagnostics", {
                  count: latest.diagnostics.length + (latest.diagnostics_overflow ?? 0),
                })}
              </summary>
              <div className="mt-1 max-h-48 space-y-1 overflow-auto">
                {latest.diagnostics.slice(-16).map((row: WindowDiagnostic) => (
                  <div key={`${row.window_id}-${row.attempt}`} className="flex flex-wrap gap-1">
                    <span className="font-mono">{row.window_id}</span>
                    <span>#{row.attempt}</span>
                    <span className="rounded bg-[var(--muted)] px-1">{row.code}</span>
                    <span className="text-[var(--muted-foreground)]">{row.rule}</span>
                    <span className="ml-auto text-amber-700 dark:text-amber-300">
                      {DIAGNOSTIC_ACTION[row.action] ? t(DIAGNOSTIC_ACTION[row.action]) : row.action}
                    </span>
                  </div>
                ))}
              </div>
            </details>
          ) : null}

          {active && <div className="mt-2 text-[var(--muted-foreground)]">{t("subjectWorkbench.studyTaskStillRunning")}</div>}
        </details>
      )}
    </section>
  );
}
