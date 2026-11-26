"use client";

import { useEffect, useState } from "react";
import { AlertTriangle, CheckCircle2, Loader2 } from "lucide-react";
import { useTranslation } from "react-i18next";

import ProcessingSummary from "@/components/subjects/learning/ProcessingSummary";
import type {
  JobView,
  MaterialPublication,
  MaterialView,
  PipelineRunView,
  PipelineStageView,
  SubjectWorkbenchClient,
} from "@/lib/subject-workbench";
import { materialPublicationIsCurrent } from "@/lib/subject-workbench";

const STATUS_KEYS: Record<string, string> = {
  queued: "subjectWorkbench.pipelineQueued",
  running: "subjectWorkbench.pipelineRunning",
  skipped: "subjectWorkbench.pipelineSkipped",
  blocked_configuration: "subjectWorkbench.pipelineBlocked",
  awaiting_review: "subjectWorkbench.pipelineAwaitingReview",
  budget_exhausted: "subjectWorkbench.pipelineBudget",
  failed: "subjectWorkbench.pipelineFailed",
  completed: "subjectWorkbench.pipelineCompleted",
  partial: "subjectWorkbench.pipelinePartial",
  cancelled: "subjectWorkbench.pipelineCancelled",
};

const STAGE_KEYS: Record<string, string> = {
  document_parse: "subjectWorkbench.stageParse",
  quality: "subjectWorkbench.stageQuality",
  publish: "subjectWorkbench.stagePublish",
  retrieval_index: "subjectWorkbench.stageIndex",
  document_visual: "subjectWorkbench.stageVisual",
  study_index: "subjectWorkbench.stageStudy",
  review: "subjectWorkbench.stageReview",
};

function stageClass(status: string): string {
  if (status === "completed") return "text-emerald-600 dark:text-emerald-300";
  if (status === "failed" || status === "blocked_configuration") return "text-red-600 dark:text-red-300";
  if (status === "awaiting_review" || status === "budget_exhausted" || status === "partial") return "text-amber-600 dark:text-amber-300";
  if (status === "running") return "text-blue-600 dark:text-blue-300";
  return "text-[var(--muted-foreground)]";
}

function StageIcon({ status }: { status: PipelineStageView["status"] }) {
  if (status === "completed") return <CheckCircle2 size={14} aria-hidden="true" />;
  if (status === "running") return <Loader2 size={14} className="animate-spin" aria-hidden="true" />;
  if (status === "failed" || status === "blocked_configuration") {
    return <AlertTriangle size={14} aria-hidden="true" />;
  }
  return <span className="inline-block h-2 w-2 rounded-full bg-current" aria-hidden="true" />;
}

type Props = {
  client: SubjectWorkbenchClient;
  material: MaterialView;
  onRepair?: () => void;
  onReview: () => void;
  onClose: () => void;
  onChanged?: () => void;
};

export default function PipelineStatus({ client, material, onReview, onClose, onChanged, onRepair }: Props) {
  const { t } = useTranslation();
  const [pipeline, setPipeline] = useState<PipelineRunView | null>(null);
  const [publication, setPublication] = useState<MaterialPublication | null>(null);
  const [studyJob, setStudyJob] = useState<JobView | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  const [refresh, setRefresh] = useState(0);
  const [stalePublication, setStalePublication] = useState(false);

  useEffect(() => {
    const controller = new AbortController();
    let mounted = true;
    let timer: ReturnType<typeof setTimeout> | undefined;
    const load = async () => {
      const [pipelineResult, publicationResult, jobsResult] = await Promise.allSettled([
        client.getMaterialPipeline(material.material_id, controller.signal),
        client.getMaterialPublication(material.material_id, controller.signal),
        client.listJobs("study_index", {signal: controller.signal}),
      ]);
      if (!mounted) return;
      setPipeline(pipelineResult.status === "fulfilled" ? pipelineResult.value.pipeline : null);
      if (jobsResult.status === "fulfilled") {
        const matching = jobsResult.value.items.filter(job =>
          job.kind === "study_index"
          && (!job.target_material_ids || job.target_material_ids.includes(material.material_id))
          && job.source_set.some(source => source.material_id === material.material_id),
        );
        setStudyJob(matching[0] ?? null);
      } else {
        setStudyJob(null);
      }
      if (publicationResult.status === "fulfilled") {
        const value = publicationResult.value.publication;
        const current = materialPublicationIsCurrent({material_id: material.material_id, revision: material.revision}, value);
        setPublication(current ? value : null);
        setStalePublication(Boolean(value && !current));
      } else {
        setPublication(null);
        setStalePublication(false);
      }
      setError(pipelineResult.status === "rejected" || publicationResult.status === "rejected" || jobsResult.status === "rejected"
        ? t("subjectWorkbench.pipelineLoadError") : "");
      setLoading(false);
      // Wait until both reads settle before scheduling again: slow responses
      // cannot accumulate overlapping polls or overwrite a newer refresh.
      timer = setTimeout(() => { void load(); }, 2500);
    };
    queueMicrotask(() => {
      if (!mounted) return;
      setLoading(true);
      setPipeline(null);
      setPublication(null);
      setStudyJob(null);
      setStalePublication(false);
      setError("");
      void load();
    });
    return () => {
      mounted = false;
      clearTimeout(timer);
      controller.abort();
    };
  }, [client, material.material_id, material.revision, refresh, t]);

  const stages = pipeline?.stages ?? [];
  const completed = stages.filter(stage => ["completed", "skipped"].includes(stage.status)).length;
  const progress = pipeline?.progress ?? {completed, total: stages.length};
  const omitted = publication?.omitted_units ?? [];
  const status = pipeline?.status ?? "queued";

  return (
    <div className="space-y-4 p-4" data-testid="pipeline-status-panel">
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div className="min-w-0">
          <h2 id="pipeline-status-title" className="truncate text-base font-semibold">
            {t("subjectWorkbench.pipelineTitle", {
              name: material.presentation?.display_name || material.filename,
            })}
          </h2>
          <p className="mt-1 text-xs text-[var(--muted-foreground)]">
            {t("subjectWorkbench.pipelineHint")}
          </p>
        </div>
        <span
          className={`shrink-0 rounded-full border border-[var(--border)] px-2 py-0.5 text-xs ${stageClass(status)}`}
          data-testid="pipeline-overall-status"
        >
          {pipeline ? t(STATUS_KEYS[status] ?? "subjectWorkbench.pipelineQueued")
            : t(loading ? "subjectWorkbench.pipelineLoading" : error
              ? "subjectWorkbench.pipelineUnavailable" : "subjectWorkbench.pipelineNoTask")}
        </span>
      </div>

      {loading ? (
        <div className="flex items-center gap-2 text-sm" role="status" data-testid="pipeline-loading">
          <Loader2 size={15} className="animate-spin" aria-hidden="true" />
          {t("subjectWorkbench.pipelineLoading")}
        </div>
      ) : error ? (
        <div className="text-sm text-red-600" role="alert" data-testid="pipeline-load-error">
          {error}
        </div>
      ) : (
        <>
          <section aria-labelledby="pipeline-task-heading" data-testid="pipeline-current-task">
            <div className="flex items-center justify-between gap-2">
              <h3 id="pipeline-task-heading" className="text-sm font-medium">
                {t("subjectWorkbench.pipelineThisTask")}
              </h3>
              <span className="text-xs text-[var(--muted-foreground)]">
                {progress.completed}/{progress.total || stages.length}
              </span>
            </div>
            <div
              className="mt-2 h-1.5 overflow-hidden rounded-full bg-[var(--muted)]"
              role="progressbar"
              aria-valuemin={0}
              aria-valuemax={Math.max(progress.total, 1)}
              aria-valuenow={progress.completed}
              aria-label={t("subjectWorkbench.pipelineProgress")}
            >
              <div
                className="h-full bg-[var(--primary)] transition-[width]"
                style={{width: `${Math.min(100, (progress.completed / Math.max(progress.total, 1)) * 100)}%`}}
              />
            </div>
            <ol className="mt-3 space-y-1.5">
              {stages.map(stage => (
                <li
                  key={stage.stage}
                  className={`flex flex-wrap items-center gap-1.5 text-xs ${stageClass(stage.status)}`}
                  data-testid={`pipeline-stage-${stage.stage}`}
                  data-status={stage.status}
                >
                  <StageIcon status={stage.status} />
                  <span className="font-medium">{t(STAGE_KEYS[stage.stage] ?? stage.stage)}</span>
                  <span>{t(STATUS_KEYS[stage.status] ?? stage.status)}</span>
                  {stage.reason && (
                    <span className="min-w-0 basis-full break-words text-[var(--muted-foreground)] [overflow-wrap:anywhere]">
                      {t("subjectWorkbench.pipelineReason")}: {stage.reason}
                    </span>
                  )}
                </li>
              ))}
              {stages.length === 0 && (
                <li className="text-xs text-[var(--muted-foreground)]">
                  {t("subjectWorkbench.pipelineNoTask")}
                </li>
              )}
            </ol>
          </section>

          <section aria-labelledby="pipeline-current-heading" data-testid="pipeline-current-text">
            <div className="flex flex-wrap items-center gap-2">
              <h3 id="pipeline-current-heading" className="text-sm font-medium">
                {t("subjectWorkbench.pipelineCurrent")}
              </h3>
              {publication?.candidate_only && (
                <span
                  className="rounded-full border border-amber-500/40 bg-amber-500/10 px-2 py-0.5 text-xs text-amber-700 dark:text-amber-300"
                  data-testid="publication-review-state"
                >
                  {t("subjectWorkbench.materialPrimaryReview")}
                </span>
              )}
            </div>
            {publication ? (
              <dl className="mt-2 grid grid-cols-2 gap-x-3 gap-y-1 text-xs">
                <dt className="text-[var(--muted-foreground)]">{t("subjectWorkbench.pipelineTextRevision")}</dt>
                <dd className="break-all font-mono">{publication.text_revision}</dd>
                <dt className="text-[var(--muted-foreground)]">{t("subjectWorkbench.pipelineEligible")}</dt>
                <dd>{publication.eligible_units.length}</dd>
                <dt className="text-[var(--muted-foreground)]">{t("subjectWorkbench.pipelineOmitted")}</dt>
                <dd>{publication.omitted_units.length}</dd>
                <dt className="text-[var(--muted-foreground)]">{t("subjectWorkbench.pipelineGeneration")}</dt>
                <dd className="break-all font-mono">{publication.generation_id}</dd>
              </dl>
            ) : (
              <p className="mt-2 text-xs text-[var(--muted-foreground)]">
                {t(stalePublication ? "subjectWorkbench.pipelinePublicationStale" : "subjectWorkbench.pipelineNoPublication")}
              </p>
            )}
            <p className="mt-2 text-xs text-[var(--muted-foreground)]" data-testid="pipeline-history">
              {t("subjectWorkbench.pipelineHistorySeparate")}
            </p>
          </section>

          <ProcessingSummary onRepair={onRepair}
            client={client}
            material={material}
            pipeline={pipeline}
            job={studyJob}
            onChanged={() => {
              setRefresh(value => value + 1);
              onChanged?.();
            }}
          />

          {omitted.length > 0 && (
            <section aria-labelledby="pipeline-omitted-heading" data-testid="pipeline-omitted">
              <h3 id="pipeline-omitted-heading" className="text-sm font-medium">
                {t("subjectWorkbench.pipelineOmittedTitle")}
              </h3>
              <p className="mt-1 text-xs text-[var(--muted-foreground)]">
                {t("subjectWorkbench.pipelineOmittedHint")}
              </p>
              <ul className="mt-2 max-h-48 space-y-1 overflow-auto">
                {omitted.map(unit => (
                  <li key={`${unit.unit_id}:${unit.code}`} className="break-all text-xs" data-testid="pipeline-omitted-unit">
                    {unit.unit_id} · {unit.code}
                  </li>
                ))}
              </ul>
            </section>
          )}
        </>
      )}

      <div className="flex flex-wrap justify-end gap-2 pt-1">
        <button
          type="button"
          onClick={() => setRefresh(value => value + 1)}
          disabled={loading}
          className="rounded-md border border-[var(--border)] px-3 py-1.5 text-sm disabled:opacity-50"
          data-testid="pipeline-refresh"
        >
          {t(error ? "subjectWorkbench.pipelineRetryLoad" : "subjectWorkbench.pipelineRefresh")}
        </button>
        <button
          type="button"
          onClick={onReview}
          className="rounded-md border border-[var(--border)] px-3 py-1.5 text-sm"
          data-testid="pipeline-open-recognition"
        >
          {t("subjectWorkbench.pipelineOpenRecognition")}
        </button>
        <button
          type="button"
          onClick={onClose}
          className="rounded-md bg-[var(--primary)] px-3 py-1.5 text-sm text-[var(--primary-foreground)]"
          data-testid="pipeline-close"
        >
          {t("subjectWorkbench.close")}
        </button>
      </div>
    </div>
  );
}
