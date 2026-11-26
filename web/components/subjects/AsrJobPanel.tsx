"use client";

import { useId, useState } from "react";
import { FileAudio, RotateCcw, Square, Upload } from "lucide-react";
import { useTranslation } from "react-i18next";

import { useSubjectAsrJobs } from "@/hooks/useSubjectAsrJobs";
import {
  ASR_JOB_ACCEPTED,
  ASR_JOB_POLL_WARNING,
  ASR_JOB_RECOVERED,
  isActiveJob,
  progressPercent,
  type AsrJobView,
  type AsrResult,
} from "@/lib/asr-jobs";
import type { SubjectRequest } from "@/lib/subject-results";

const AUDIO_ACCEPT = ".mp3,.m4a,.wav,.flac,.ogg,.oga,.opus,.aac,.amr,.wma";
const AUDIO_EXTENSIONS = new Set(
  AUDIO_ACCEPT.split(",").map((item) => item.toLowerCase()),
);

type Props = {
  request: SubjectRequest;
  subjectId: string;
  isCurrent?: () => boolean;
  onCompleted?: (result: AsrResult, text: string) => void;
  compact?: boolean;
  label?: string;
  title?: string;
};

function jobStatusText(job: AsrJobView, t: (key: string, values?: Record<string, unknown>) => string): string {
  if (job.status === "completed") return t("subjectUi.asrCompleted", {count: job.files.length});
  if (job.status === "failed") return job.error?.message ?? t("subjectUi.asrFailed");
  if (job.status === "cancelled") return t("subjectUi.asrCancelled");
  if (job.status === "interrupted") return t("subjectUi.asrInterrupted");
  if (job.status === "cancelling") return t("subjectUi.asrCancelling");
  if (job.phase === "segmenting") return t("subjectUi.asrSegmenting");
  if (job.phase === "merging") return t("subjectUi.asrMerging");
  if (job.phase === "publishing") return t("subjectUi.asrPublishing");
  if (job.progress.chunks_total > 0) {
    return t("subjectUi.asrProgress", {
      done: job.progress.chunks_completed,
      total: job.progress.chunks_total,
      percent: progressPercent(job),
    });
  }
  return t("subjectUi.asrRunning");
}

function noticeText(notice: string, t: (key: string) => string): string {
  if (notice === ASR_JOB_ACCEPTED) return t("subjectUi.asrAccepted");
  if (notice === ASR_JOB_RECOVERED) return t("subjectUi.asrRecovered");
  // The hook also copies the raw terminal status here. The panel already
  // renders that status through the current locale, so do not duplicate the
  // untranslated helper string.
  return "";
}

export default function AsrJobPanel({
  request,
  subjectId,
  isCurrent,
  onCompleted,
  compact = false,
  label,
  title,
}: Props) {
  const {t} = useTranslation();
  const inputId = useId();
  const [localError, setLocalError] = useState("");
  const { job, uploading, busy, resultLoading, error, notice, pollWarning, resultConsumed, start, cancel, retry, loadResult } =
    useSubjectAsrJobs({ request, subjectId, isCurrent, onCompleted });

  function choose(files: FileList | null) {
    setLocalError("");
    if (!files || files.length === 0) return;
    const rows = Array.from(files);
    if (rows.length > 16) {
      setLocalError(t("subjectUi.asrTooMany"));
      return;
    }
    for (const file of rows) {
      const dot = file.name.lastIndexOf(".");
      const extension = dot >= 0 ? file.name.slice(dot).toLowerCase() : "";
      if (!AUDIO_EXTENSIONS.has(extension)) {
        setLocalError(t("subjectUi.asrUnsupported"));
        return;
      }
    }
    void start(rows);
  }

  const active = job ? isActiveJob(job) : false;
  const percent = job ? progressPercent(job) : 0;
  const status = job ? jobStatusText(job, t) : "";
  const shownError = localError || error;
  const shownNotice = notice ? noticeText(notice, t) : "";
  const shownPollWarning = pollWarning === ASR_JOB_POLL_WARNING ? t("subjectUi.asrPollWarning") : pollWarning;

  return (
    <div className={`rounded-lg border border-[var(--border)] bg-[var(--background)]/40 p-3 ${compact ? "mt-2" : ""}`} data-testid="asr-job-panel">
      <div className="flex flex-wrap items-center gap-2">
        <span className="inline-flex items-center gap-1.5 text-sm font-medium">
          <FileAudio size={15} aria-hidden />
          {title ?? t("subjectUi.asrTitle")}
        </span>
        <label
          htmlFor={inputId}
          className={
            uploading || busy || active
              ? "inline-flex cursor-not-allowed items-center gap-1.5 rounded-md bg-[var(--primary)]/60 px-3 py-1.5 text-xs text-[var(--primary-foreground)]"
              : "inline-flex cursor-pointer items-center gap-1.5 rounded-md bg-[var(--primary)] px-3 py-1.5 text-xs text-[var(--primary-foreground)] hover:opacity-90 focus-within:ring-2 focus-within:ring-[var(--ring)]"
          }
        >
          <Upload size={13} aria-hidden />
          {uploading ? t("subjectUi.asrUploading") : busy ? t("subjectUi.asrProcessing") : label ?? t("subjectUi.asrUpload")}
          <input
            id={inputId}
            type="file"
            multiple
            accept={AUDIO_ACCEPT}
            className="sr-only"
            disabled={uploading || busy || active}
            data-testid="asr-file-input"
            onChange={(event) => {
              choose(event.target.files);
              event.target.value = "";
            }}
          />
        </label>
        <span className="text-xs text-[var(--muted-foreground)]">{t("subjectUi.asrHint")}</span>
      </div>

      {job && (
        <div className="mt-2 space-y-1" data-asr-job-id={job.job_id} data-asr-status={job.status}>
          <div className="flex flex-wrap items-center gap-2 text-xs" data-testid="asr-job-status">
            <span className="font-mono text-[10px] text-[var(--muted-foreground)]">{job.job_id.slice(0, 8)}</span>
            <span className={job.status === "failed" ? "text-red-700 dark:text-red-300" : "text-amber-700 dark:text-amber-300"}>{status}</span>
            {job.progress.chunks_total > 0 && (
              <span className="text-[var(--muted-foreground)]">
                {t("subjectUi.asrChunks", {done: job.progress.chunks_completed, total: job.progress.chunks_total})}
              </span>
            )}
          </div>
          {active && (
            <div className="h-1.5 overflow-hidden rounded bg-[var(--muted)]" role="progressbar" aria-valuemin={0} aria-valuemax={100} aria-valuenow={percent}>
              <div className="h-full bg-[var(--primary)] transition-all" style={{width: `${percent}%`}} />
            </div>
          )}
          <div className="flex flex-wrap gap-2">
            {job.can_cancel && (
              <button
                type="button"
                disabled={busy}
                onClick={() => void cancel()}
                className="inline-flex items-center gap-1 rounded border border-[var(--border)] px-2 py-1 text-xs hover:bg-[var(--muted)] disabled:opacity-50"
                data-testid="asr-cancel"
              >
                <Square size={11} aria-hidden />
                {t("subjectUi.asrCancel")}
              </button>
            )}
            {job.can_retry && (
              <button
                type="button"
                disabled={busy}
                onClick={() => void retry()}
                className="inline-flex items-center gap-1 rounded border border-amber-500/60 px-2 py-1 text-xs text-amber-800 hover:bg-amber-500/10 disabled:opacity-50 dark:text-amber-200"
                data-testid="asr-retry"
              >
                <RotateCcw size={11} aria-hidden />
                {t("subjectUi.asrRetry")}
              </button>
            )}
            {job.status === "completed" && !resultConsumed && (
              <button
                type="button"
                disabled={resultLoading}
                onClick={() => void loadResult()}
                className="rounded border border-emerald-500/60 px-2 py-1 text-xs text-emerald-700 hover:bg-emerald-500/10 disabled:opacity-50 dark:text-emerald-300"
                data-testid="asr-use-result"
              >
                {resultLoading ? t("subjectUi.asrLoadingResult") : t("subjectUi.asrUseResult")}
              </button>
            )}
          </div>
        </div>
      )}

      {shownNotice && !shownError && shownNotice !== status && (
        <div className="mt-1 text-xs text-emerald-700 dark:text-emerald-300" data-testid="asr-notice">{shownNotice}</div>
      )}
      {shownError && <div className="mt-1 text-xs text-red-700 dark:text-red-300" data-testid="asr-error">{shownError}</div>}
      {shownPollWarning && <div className="mt-1 text-xs text-amber-700 dark:text-amber-300">{shownPollWarning}</div>}
    </div>
  );
}
