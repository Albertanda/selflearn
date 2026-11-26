"use client";

import { useMemo, useState } from "react";
import { useTranslation } from "react-i18next";

import {
  JobView,
  MaterialView,
  indexErrorAction,
} from "@/lib/subject-workbench";

const JOB_STATUS_KEYS: Record<string, string> = {
  queued: "subjectWorkbench.jobQueued",
  running: "subjectWorkbench.jobRunning",
  completed: "subjectWorkbench.jobCompleted",
  failed: "subjectWorkbench.jobFailed",
  cancelled: "subjectWorkbench.jobCancelled",
  interrupted: "subjectWorkbench.jobInterrupted",
};

function statusClass(value: string): string {
  if (value === "completed") return "text-emerald-600";
  if (value === "failed" || value === "interrupted") return "text-red-600";
  if (value === "queued" || value === "running") return "text-blue-600";
  return "text-amber-600";
}

type Props = {
  jobs: JobView[];
  materials: MaterialView[];
  busy: boolean;
  loading: boolean;
  nextCursor: string | null;
  onRetry: (jobId: string, revision: string) => void;
  onCancel: (jobId: string, revision: string) => void;
  onLoadMore: () => void;
};

export default function MaterialTaskSummary({
  jobs,
  materials,
  busy,
  loading,
  nextCursor,
  onRetry,
  onCancel,
  onLoadMore,
}: Props) {
  const { t } = useTranslation();
  const [detailsOpen, setDetailsOpen] = useState(false);
  const materialById = useMemo(
    () => new Map(materials.map(material => [material.material_id, material])),
    [materials],
  );
  const attention = jobs.filter(job =>
    job.status !== "completed" || Boolean(job.error));
  const history = jobs.filter(job => job.status === "completed" && !job.error);
  const active = jobs.filter(job => ["queued", "running"].includes(job.status)).length;
  const blocked = jobs.filter(job => ["failed", "interrupted", "cancelled"].includes(job.status)).length;
  const completed = history.length;

  if (jobs.length === 0) return null;

  function sourceLabel(job: JobView): string {
    return job.source_set.map(source => {
      const material = materialById.get(source.material_id);
      return material ? material.presentation?.display_name || material.filename : source.material_id;
    }).filter(Boolean).join("、");
  }

  function jobActions(job: JobView) {
    return (
      <>
        {job.can_cancel && (
          <button
            type="button"
            onClick={() => onCancel(job.job_id, job.revision)}
            disabled={busy}
            className="rounded-md border border-[var(--border)] px-2 py-0.5 text-xs disabled:opacity-50"
            data-testid="cancel-job"
          >
            {t("subjectWorkbench.cancelJob")}
          </button>
        )}
        {job.can_retry && (
          <button
            type="button"
            onClick={() => onRetry(job.job_id, job.revision)}
            disabled={busy}
            className="rounded-md bg-[var(--primary)] px-2 py-0.5 text-xs text-[var(--primary-foreground)] disabled:opacity-50"
            data-testid="retry-job"
          >
            {t("subjectWorkbench.retryJob")}
          </button>
        )}
      </>
    );
  }

  return (
    <div className="rounded-xl border border-[var(--border)] bg-[var(--card)] p-3" data-testid="material-jobs">
      <div className="flex flex-wrap items-center gap-2" data-testid="material-task-summary">
        <div className="min-w-0 flex-1">
          <div className="text-sm font-medium">{t("subjectWorkbench.indexJobs")}</div>
          <div className="mt-0.5 text-xs text-[var(--muted-foreground)]" data-testid="material-task-counts">
            {t("subjectUi.taskCounts", {active, blocked, completed})}
          </div>
        </div>
        <button
          type="button"
          onClick={() => setDetailsOpen(value => !value)}
          className="rounded-md border border-[var(--border)] px-2.5 py-1 text-xs"
          aria-expanded={detailsOpen}
          aria-controls="material-task-history"
          data-testid="material-tasks-toggle"
        >
          {detailsOpen ? t("subjectUi.hideTasks") : t("subjectUi.showTasks")}
        </button>
      </div>

      {attention.length > 0 && (
        <div className="mt-2 space-y-1.5" data-testid="material-task-attention">
          {attention.map(job => (
            <div key={job.job_id} className="flex flex-wrap items-center gap-2 rounded-lg bg-[var(--muted)]/50 px-2 py-1.5 text-xs">
              <span className="font-medium">{t("subjectWorkbench.indexJobLabel")}</span>
              <span className="max-w-[18rem] truncate opacity-60">{sourceLabel(job)}</span>
              <span className={`${statusClass(job.status)} font-medium`} data-testid="index-job-status">
                {t(JOB_STATUS_KEYS[job.status] ?? "subjectWorkbench.statusUnknown")}
              </span>
              {job.error && (
                <span className="text-red-600" data-testid="index-job-error">
                  {job.error.message}
                  {indexErrorAction(job.error.code) && (
                    indexErrorAction(job.error.code)!.href ? (
                      <a href={indexErrorAction(job.error.code)!.href} className="ml-1 underline">
                        {t(indexErrorAction(job.error.code)!.key)}
                      </a>
                    ) : (
                      <span className="ml-1">· {t(indexErrorAction(job.error.code)!.key)}</span>
                    )
                  )}
                </span>
              )}
              {job.stop_reason && (
                <span className="text-amber-700" data-testid="index-job-stop-reason">
                  {job.stop_reason.code} · {job.stop_reason.message}
                </span>
              )}
              <span className="ml-auto flex gap-1">{jobActions(job)}</span>
            </div>
          ))}
        </div>
      )}

      {detailsOpen && (
        <div className="mt-2 border-t border-[var(--border)] pt-2" id="material-task-history" data-testid="material-task-history">
          <div className="mb-1 text-[11px] uppercase tracking-wide text-[var(--muted-foreground)]">
            {t("subjectUi.taskHistory")}
          </div>
          {history.length === 0 && (
            <div className="py-1 text-xs text-[var(--muted-foreground)]">{t("subjectUi.taskHistoryEmpty")}</div>
          )}
          {history.map(job => (
            <div key={job.job_id} className="flex flex-wrap items-center gap-2 border-b border-[var(--border)] py-1.5 text-xs last:border-b-0">
              <span className="font-medium">{t("subjectWorkbench.indexJobLabel")}</span>
              <span className="max-w-[22rem] truncate opacity-60">{sourceLabel(job)}</span>
              <span className={statusClass(job.status)}>{t(JOB_STATUS_KEYS[job.status] ?? "subjectWorkbench.statusUnknown")}</span>
              {job.error && <span className="text-red-600">{job.error.message}</span>}
            </div>
          ))}
          {nextCursor && (
            <button
              type="button"
              disabled={loading}
              onClick={onLoadMore}
              className="mt-2 rounded-md border border-[var(--border)] px-3 py-1.5 text-sm disabled:opacity-50"
              data-testid="load-more-jobs"
            >
              {t("subjectWorkbench.loadMore")}
            </button>
          )}
        </div>
      )}
    </div>
  );
}
