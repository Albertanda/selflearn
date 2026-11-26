"use client";

import type {VisualReviewSelection} from "@/lib/subject-workbench";
import { useEffect, useMemo, useRef, useState } from "react";
import { useTranslation } from "react-i18next";

import {budgetPayload, type BudgetDraft} from "@/components/subjects/learning/BudgetEditor";
import DocumentBudgetEditor from "./DocumentBudgetEditor";
import SubjectTextRenderer from "@/components/subjects/SubjectTextRenderer";
import { useSubjectUi } from "@/components/subjects/SubjectUiContext";
import { useSubjectDraft } from "@/hooks/useSubjectUiState";
import {
  DocumentCandidate,
  DocumentCapabilities,
  DocumentRecognitionBlock,
  DocumentStatus,
  DocumentVisualAttempt,
  DocumentVisualProvenance,
  DocumentVisualUsage,
  JobView,
  MaterialView,
  SubjectWorkbenchClient,
} from "@/lib/subject-workbench";

type Props = {
  client: SubjectWorkbenchClient;
  material: MaterialView;
  status: DocumentStatus;
  capabilities: DocumentCapabilities;
  candidate: DocumentCandidate | null;
  candidateBlocks: DocumentRecognitionBlock[];
  jobs: JobView[];
  loading: boolean;
  busy: boolean;
  rejectedRevision: string | null;
  initialSelection?: VisualReviewSelection;
  onSelectRevision: (revision: string) => void;
  onRefresh: () => Promise<void> | void;
  onMessage: (message: string) => void;
  onError: (message: string) => void;
  onReject: (revision: string | null) => void;
};

function pageNumbers(value: string): number[] {
  return [...new Set(value.split(/[\s,，]+/).filter(Boolean).map(Number))];
}

function formatToken(value: number | null | undefined, unknown: string): string {
  return value === null || value === undefined ? unknown : String(value);
}

function usageText(
  usage: DocumentVisualUsage | null | undefined,
  t: (key: string, options?: Record<string, unknown>) => string,
): string {
  if (!usage) return t("subjectWorkbench.documentVisualUsageNone");
  if (!usage.model_calls) return t("subjectWorkbench.documentVisualUsageNone");
  const total = usage.actual_total_tokens === null || usage.actual_total_tokens === undefined
    ? t("subjectWorkbench.documentVisualUsageUnknown", {count: usage.missing_usage_calls})
    : t("subjectWorkbench.documentVisualUsageTotal", {total: usage.actual_total_tokens});
  return `${total} · ${t("subjectWorkbench.documentVisualUsageKnown", {
    input: formatToken(usage.actual_input_tokens, "?"),
    output: formatToken(usage.actual_output_tokens, "?"),
  })}`;
}

function attemptLabel(attempt: DocumentVisualAttempt): string {
  const input = formatToken(attempt.actual_input_tokens, "?");
  const output = formatToken(attempt.actual_output_tokens, "?");
  return `p${attempt.page} · ${input}/${output} · ${attempt.target_status ?? (attempt.request_started ? "started" : "prepared")}${attempt.error_code ? ` · ${attempt.error_code}` : ""}`;
}

export default function DocumentVisualReview({
  client, material, status, capabilities, candidate, candidateBlocks, jobs, loading, busy,
  rejectedRevision, initialSelection, onSelectRevision, onRefresh, onMessage, onError, onReject,
}: Props) {
  const {t} = useTranslation();
  const { requestLeave } = useSubjectUi();
  const visual = capabilities.visual_remediation;
  const models = useMemo(
    () => visual.models.filter(model => model.availability.available),
    [visual.models],
  );
  const [modelId, setModelId] = useState("");
  const [pagesText, setPagesText] = useState(() => (initialSelection?.pages ?? []).join(","));
  const [bboxText, setBboxText] = useState("");
  const [extraRegions, setExtraRegions] = useState("");
  const selectedOccurrence = initialSelection?.occurrenceId && pagesText === initialSelection.pages.join(",")
    ? initialSelection.occurrenceId : undefined;
  const [selectionMode, setSelectionMode] = useState<"selected" | "all_problems" | "failed">(initialSelection?.mode ?? "selected");
  const [forceNew, setForceNew] = useState(false);
  const [budgetDraft, setBudgetDraft] = useState<BudgetDraft | null>(null);
  const [creating, setCreating] = useState(false);
  const [cancelling, setCancelling] = useState(false);
  const [editPage, setEditPage] = useState<number | null>(null);
  const [editText, setEditText] = useState("");
  const [editBaseline, setEditBaseline] = useState("");
  const [savingEdit, setSavingEdit] = useState(false);
  const seededRevision = useRef("");
  const editSeed = useRef("");
  const visualJobs = useMemo(
    () => jobs.filter(job => job.kind === "document_visual"),
    [jobs],
  );
  const latestJob = visualJobs[0] ?? null;
  // Historical completions on mount must not override a user-selected draft.
  // This panel remounts while the parent loads another candidate.
  const latestCompleted = useRef(latestJob?.status === "completed"
    ? latestJob.document?.candidate_parse_revision ?? "" : "");
  const activeJob = visualJobs.find(job => ["queued", "running"].includes(job.status)) ?? null;
  const provenance: DocumentVisualProvenance | null = candidate?.visual ?? null;
  const targetPages = useMemo(
    () => (provenance?.targets ?? []).map(row => row.page),
    [provenance],
  );
  const comparisons = (provenance?.comparisons ?? []).filter(row => row.conflicts.length > 0);
  const suggestions = candidate?.visual_suggestions ?? [];

  useEffect(() => {
    if (!modelId && models.length) setModelId(models[0].profile_id + ":" + models[0].model_id);
  }, [modelId, models]);

  useEffect(() => {
    if (!provenance || !candidate) return;
    if (seededRevision.current === candidate.parse_revision) return;
    seededRevision.current = candidate.parse_revision;
    setPagesText((initialSelection?.pages ?? targetPages).join(","));
  }, [candidate, initialSelection, provenance, targetPages]);

  // The job card reports that job, even while an older candidate is selected.
  const usage = (
    latestJob?.document?.usage
      ? {
          model_calls: Number(latestJob.document.usage.model_calls ?? 0),
          cache_hits: Number(latestJob.document.usage.cache_hits ?? 0),
          actual_input_tokens: latestJob.document.usage.actual_input_tokens ?? null,
          actual_output_tokens: latestJob.document.usage.actual_output_tokens ?? null,
          actual_total_tokens: latestJob.document.usage.actual_total_tokens ?? null,
          actual_reasoning_tokens: latestJob.document.usage.actual_reasoning_tokens ?? null,
          actual_cached_input_tokens: latestJob.document.usage.actual_cached_input_tokens ?? null,
          known_input_tokens: Number(latestJob.document.usage.known_input_tokens ?? 0),
          known_output_tokens: Number(latestJob.document.usage.known_output_tokens ?? 0),
          missing_usage_calls: Number(latestJob.document.usage.missing_usage_calls ?? 0),
          usage_complete: Boolean(latestJob.document.usage.usage_complete),
          reserved_output_tokens: Number(latestJob.document.usage.reserved_output_tokens ?? 0),
        }
      : null
  );

  useEffect(() => {
    if (!targetPages.length) {
      editSeed.current = "";
      setEditPage(null);
      setEditText("");
      setEditBaseline("");
      return;
    }
    const next = targetPages.includes(editPage ?? -1) ? editPage! : targetPages[0];
    const key = `${candidate?.parse_revision}:${candidate?.artifact_sha256}:${next}`;
    if (editSeed.current === key) return;
    editSeed.current = key;
    setEditPage(next);
    const comparison = provenance?.comparisons.find(row => row.page === next);
    const blocks = candidateBlocks.filter(block => block.page === next).map(block => block.text).filter(Boolean);
    const seeded = comparison ? comparison.candidate : blocks.join("\n\n");
    setEditText(seeded);
    setEditBaseline(seeded);
  }, [candidate?.parse_revision, candidate?.artifact_sha256, candidateBlocks, editPage, provenance, targetPages]);

  const editDirty = Boolean(
    provenance
    && editPage !== null
    && editText !== editBaseline,
  );
  const editDirtyRef = useRef(editDirty);
  editDirtyRef.current = editDirty;
  const visualDraftScope = {
    kinds: ["visual-edit"] as const,
    resourceId: `${candidate?.parse_revision ?? "none"}:${editPage ?? "none"}`,
  };
  useSubjectDraft(
    {
      subjectId: client.subjectId,
      kind: "visual-edit",
      resourceId: `${candidate?.parse_revision ?? "none"}:${editPage ?? "none"}`,
      baseVersion: provenance?.visual_artifact_sha256 ?? candidate?.artifact_sha256 ?? null,
    },
    editDirty,
    t("subjectUi.draftVisual"),
  );

  useEffect(() => {
    const revision = latestJob?.document?.candidate_parse_revision;
    if (latestJob?.status !== "completed" || !revision) return;
    if (revision === candidate?.parse_revision || latestCompleted.current === revision) return;
    latestCompleted.current = revision;
    // The new candidate is already in the guarded list. Completing a job must
    // not replace a draft typed after that job started, nor do so later when
    // the user saves or discards it. Select that result explicitly instead.
    if (editDirty) return;
    onSelectRevision(revision);
    void onRefresh();
  }, [candidate?.parse_revision, editDirty, latestJob?.document?.candidate_parse_revision, latestJob?.status, onRefresh, onSelectRevision]);

  function chooseModel(value: string) {
    setModelId(value);
    setBudgetDraft(null);
  }

  function fillSuggestions() {
    const pages = [...new Set(suggestions.map(row => row.page))];
    if (pages.length) setPagesText(pages.join(","));
  }

  const isPptx = material.filename.toLowerCase().endsWith(".pptx");
  async function startVisualJob(mode: "selected" | "all_problems" | "failed" = selectionMode) {
    if ((!candidate && !isPptx) || !status) {
      onError(t("subjectWorkbench.documentVisualNeedBase"));
      return;
    }
    const pages = mode === "selected" ? pageNumbers(pagesText) : [];
    if (mode === "selected" && (!pages.length || pages.some(page => !Number.isInteger(page) || page < 1))) {
      onError(t("subjectWorkbench.documentNoTarget"));
      return;
    }
    const prior = mode === "failed"
      ? visualJobs.find(job => ["failed", "interrupted", "cancelled"].includes(job.status)
          || job.document?.stop_reason || job.phase === "completed_partial")
      : null;
    if (mode === "failed" && !prior) {
      onError(t("subjectWorkbench.documentVisualNeedPrior"));
      return;
    }
    const regions: number[][] = [];
    const entries = [bboxText, ...extraRegions.split("\n")].filter(raw => raw.trim());
    for (const raw of mode === "selected" && !isPptx ? entries : []) {
      const parsed = raw.split(/[\s,，]+/).filter(Boolean).map(Number);
      if (pages.length !== 1 || parsed.length !== 4
          || parsed.some(value => !Number.isFinite(value) || value < 0 || value > 1)
          || !(parsed[0] < parsed[2] && parsed[1] < parsed[3])) {
        onError(t("subjectWorkbench.documentVisualBboxInvalid"));
        return;
      }
      regions.push(parsed);
    }
    const selected = models.find(row => `${row.profile_id}:${row.model_id}` === modelId);
    if (!selected) {
      onError(t("subjectWorkbench.documentVisualNoModels"));
      return;
    }
    // Invalid settings never require sacrificing an unrelated edit. A real
    // discard restores the candidate text; it cannot make an unsaved string
    // look like the persisted baseline.
    if (editDirty && !(await requestLeave({
      kinds: ["visual-edit"],
      resourceId: visualDraftScope.resourceId,
    }))) return;
    if (editDirty) setEditText(editBaseline);
    setCreating(true);
    onError("");
    onMessage("");
    try {
      const response = await client.createDocumentVisualJob(material.material_id, {
        expectedMaterialRevision: status.material_revision,
        expectedEffectiveTextSignature: status.effective_text_signature,
        baseParseRevision: candidate?.parse_revision ?? "material",
        modelRef: {
          profile_id: selected.profile_id,
          model_id: selected.model_id,
          fingerprint: selected.fingerprint,
        },
        selection: mode === "selected"
          ? {mode: "selected", targets: regions.length
            ? regions.map(bbox => ({page: pages[0], asset_id: null, bbox, ...(material.filename.toLowerCase().endsWith(".pdf") ? {region_only:true} : {})}))
            : pages.map(page => ({page, asset_id: null, bbox:null, ...(selectedOccurrence ? {occurrence_id:selectedOccurrence} : {})}))}
          : {mode, prior_job_id: prior?.job_id ?? null, targets: []},
        force: forceNew,
        ...(budgetDraft ? {budget: budgetPayload(budgetDraft) as any} : {}),
      });
      onMessage(t("subjectWorkbench.documentJobQueued"));
      await onRefresh();
      if (!editDirtyRef.current && response.job.status === "completed" && response.job.document?.candidate_parse_revision) {
        onSelectRevision(response.job.document.candidate_parse_revision);
      }
    } catch (failure) {
      onError(failure instanceof Error ? failure.message : t("subjectWorkbench.documentFailed"));
    } finally {
      setCreating(false);
    }
  }

  async function cancelVisualJob() {
    if (!activeJob) return;
    setCancelling(true);
    try {
      await client.cancelJob(activeJob.job_id, activeJob.revision);
      onMessage(t("subjectWorkbench.documentJobCancelled"));
      await onRefresh();
    } catch (failure) {
      onError(failure instanceof Error ? failure.message : t("subjectWorkbench.documentFailed"));
    } finally {
      setCancelling(false);
    }
  }

  async function saveVisualEdit() {
    if (!candidate?.visual || editPage === null) {
      onError(t("subjectWorkbench.documentVisualEditOnly"));
      return;
    }
    if (!editText.trim()) {
      onError(t("subjectWorkbench.documentVisualNoTarget"));
      return;
    }
    setSavingEdit(true);
    onError("");
    try {
      const response = await client.createDocumentVisualEdit(
        material.material_id,
        candidate.parse_revision,
        {
          expectedMaterialRevision: status.material_revision,
          expectedEffectiveTextSignature: status.effective_text_signature,
          edits: [{page: editPage, text: editText}],
        },
      );
      onMessage(t("subjectWorkbench.documentVisualSaved"));
      setEditBaseline(editText);
      await onRefresh();
      const revision = response.job.document?.candidate_parse_revision;
      if (revision) onSelectRevision(revision);
    } catch (failure) {
      onError(failure instanceof Error ? failure.message : t("subjectWorkbench.documentFailed"));
    } finally {
      setSavingEdit(false);
    }
  }

  const modelLimit = models.find(row => `${row.profile_id}:${row.model_id}` === modelId)?.output_limit;
  const perCall = Math.min(visual.limits.max_output_tokens_per_call ?? 4096,
    modelLimit && modelLimit > 0 ? modelLimit : 4096);
  const targetCount = selectionMode === "selected" ? pageNumbers(pagesText).length : 0;
  const rejected = Boolean(provenance && rejectedRevision === candidate?.parse_revision);

  return (
    <div className="mt-3 rounded border p-3 text-xs" data-testid="document-visual-review">
      <div className="text-sm font-medium">{t("subjectWorkbench.documentVisualTitle")}</div>
      <div className="mt-1 opacity-70">{t("subjectWorkbench.documentVisualHint")}</div>

      {(isPptx || latestJob?.document?.targets?.some(target => target.mode === "region")) && <p className="mt-1">{t("subjectWorkbench.regionWhere")}</p>}
      <details open={initialSelection ? true : undefined} className="mt-3 rounded border border-[var(--border)]" data-testid="document-visual-config">
        <summary className="cursor-pointer px-2 py-1.5 text-xs text-[var(--muted-foreground)]" data-testid="document-visual-toggle">
          {t("subjectUi.visualSettings")} · {selectionMode === "selected" ? `${targetCount} ${t("subjectUi.pagesShort")}` : t("subjectWorkbench.documentVisualAutoScope")}
        </summary>
      <div className="mt-2 grid gap-2 p-2 md:grid-cols-2 lg:grid-cols-4">
        <label className="grid gap-1">
          <span className="opacity-60">{t("subjectWorkbench.documentVisualModel")}</span>
          <select
            value={modelId}
            onChange={event => chooseModel(event.target.value)}
            className="rounded border px-2 py-1"
            data-testid="document-visual-model"
            disabled={!models.length || Boolean(activeJob) || creating}
          >
            {models.length === 0 && <option value="">{t("subjectWorkbench.documentVisualNoModels")}</option>}
            {models.map(model => (
              <option key={`${model.profile_id}:${model.model_id}`} value={`${model.profile_id}:${model.model_id}`}>
                {t("subjectWorkbench.documentVisualModelLabel", {profile: model.profile_name, model: model.model_name})}
              </option>
            ))}
          </select>
        </label>
        <label className="grid gap-1">
          <span className="opacity-60">{t("subjectWorkbench.documentVisualProvider")}</span>
          <div className="rounded border bg-black/5 px-2 py-1" data-testid="document-visual-provider">
            {models.find(row => `${row.profile_id}:${row.model_id}` === modelId)?.binding ?? "—"}
          </div>
        </label>
        <label className="grid gap-1">
          <span className="opacity-60">{t("subjectWorkbench.documentVisualSelection")}</span>
          <select value={selectionMode} onChange={event => setSelectionMode(event.target.value as typeof selectionMode)}
            className="rounded border px-2 py-1" data-testid="document-visual-selection-mode"
            disabled={Boolean(activeJob) || creating}>
            <option value="selected">{t("subjectWorkbench.documentVisualSelected")}</option>
            <option value="all_problems">{t("subjectWorkbench.documentVisualAllProblems")}</option>
            <option value="failed">{t("subjectWorkbench.documentVisualFailed")}</option>
          </select>
        </label>
        <label className="grid gap-1">
          <span className="opacity-60">{t("subjectWorkbench.documentVisualTargets")}</span>
          <input
            value={pagesText}
            onChange={event => setPagesText(event.target.value)}
            placeholder={t("subjectWorkbench.documentVisualTargetsPlaceholder")}
            className="rounded border px-2 py-1"
            data-testid="document-visual-pages"
            disabled={Boolean(activeJob) || creating || selectionMode !== "selected"}
          />
        </label>
        {!isPptx && <label className="grid gap-1">
          <span className="opacity-60">{t("subjectWorkbench.documentVisualBbox")}</span>
          <input
            value={bboxText}
            onChange={event => setBboxText(event.target.value)}
            placeholder="0,0,1,1"
            className="rounded border px-2 py-1"
            data-testid="document-visual-bbox"
            disabled={Boolean(activeJob) || creating || selectionMode !== "selected"}
          />
          {material.filename.toLowerCase().endsWith(".pdf") && <details>
            <summary>{t("subjectWorkbench.regionMore")}</summary>
            <textarea aria-label={t("subjectWorkbench.regionMore")} value={extraRegions}
              onChange={e => setExtraRegions(e.target.value)} disabled={Boolean(activeJob) || creating || selectionMode !== "selected"}
              className="mt-1 w-full rounded border px-2 py-1" />
          </details>}
        </label>}
      </div>

      <DocumentBudgetEditor
        testId="document-visual-budget-editor"
        targetCount={targetCount > 0 ? targetCount : null}
        maxSingleOutput={perCall}
        value={budgetDraft}
        onChange={setBudgetDraft}
        onReset={() => setBudgetDraft(null)}
        disabled={Boolean(activeJob) || creating}
      />

      <div className="mt-2 flex flex-wrap items-center gap-2">
        <button
          type="button"
          onClick={fillSuggestions}
          disabled={!suggestions.length || Boolean(activeJob) || creating}
          className="rounded border px-2 py-1 disabled:opacity-50"
          data-testid="document-visual-suggest"
        >
          {t("subjectWorkbench.documentVisualSuggest")}
        </button>
        <span className="opacity-60" data-testid="document-visual-target-count">
          {selectionMode === "selected"
            ? t("subjectWorkbench.documentVisualTargetCount", {count: targetCount})
            : t("subjectWorkbench.documentVisualTargetCountAuto")}
        </span>
        <label className="flex items-center gap-1 opacity-80">
          <input type="checkbox" checked={forceNew} onChange={event => setForceNew(event.target.checked)}
            data-testid="document-visual-force" disabled={Boolean(activeJob) || creating} />
          {t("subjectWorkbench.documentForce")}
        </label>
        <span className="opacity-60">
          {t("subjectWorkbench.documentVisualTimeout", {
            seconds: visual.limits.max_timeout_seconds || 120,
          })}
        </span>
        <button
          type="button"
          onClick={() => void startVisualJob()}
          disabled={(!candidate && !isPptx) || !models.length || Boolean(activeJob) || creating || busy}
          className="rounded bg-violet-700 px-3 py-1 text-white disabled:opacity-50"
          data-testid="document-visual-start"
        >
          {t("subjectWorkbench.documentVisualStart")}
        </button>
        {latestJob?.document?.stop_reason && (
          <button
            type="button"
            onClick={() => void startVisualJob("failed")}
            disabled={(!candidate && !isPptx) || !models.length || Boolean(activeJob) || creating || busy}
            className="rounded border border-amber-700 px-2 py-1 text-amber-800 disabled:opacity-50"
            data-testid="document-visual-continue"
          >
            {t("subjectWorkbench.documentVisualFailed")}
          </button>
        )}
      </div>

      {!candidate && !isPptx && <div className="mt-2 opacity-60">{t("subjectWorkbench.documentVisualNeedBase")}</div>}
      {candidate && (selectionMode !== "selected" || targetCount > 0) && (
        <div className="mt-2 rounded bg-violet-50 p-2 text-violet-900" data-testid="document-visual-will-send">
          <div>
            {t("subjectWorkbench.documentVisualAcceptHint", {
              pages: selectionMode === "selected" ? pageNumbers(pagesText).join(", ") : t("subjectWorkbench.documentVisualAutoScope"),
            })}
          </div>
          <div className="opacity-70">{t("subjectWorkbench.documentVisualReviewNote")}</div>
        </div>
      )}

      </details>

      {latestJob && latestJob.document && (
        <div className="mt-3 rounded border p-2" data-testid="document-visual-job">
          <div className="flex flex-wrap items-center gap-2">
            <span className="font-medium">{t("subjectWorkbench.documentVisualJob")}</span>
            <span data-testid="document-visual-job-status">
              {t("subjectWorkbench.documentVisualStatus", {
                status: latestJob.status,
                processed: latestJob.progress.processed,
                total: latestJob.progress.total,
              })}
            </span>
            {latestJob.document.visual_partial && (
              <span className="rounded bg-amber-100 px-1.5 py-0.5 text-amber-900">
                {t("subjectWorkbench.documentVisualPartial")}
              </span>
            )}
            {latestJob.error && (
              <span className="text-red-700">{latestJob.error.code} · {latestJob.error.message}</span>
            )}
            {activeJob && (
              <button
                type="button"
                onClick={() => void cancelVisualJob()}
                disabled={cancelling}
                className="rounded border px-2 py-0.5 disabled:opacity-50"
                data-testid="document-visual-cancel-job"
              >
                {t("subjectWorkbench.documentVisualCancel")}
              </button>
            )}
          </div>
          <div className="mt-1 opacity-70" data-testid="document-visual-will-send-model">
            {latestJob.document.model ? t("subjectWorkbench.documentVisualModelLabel", {
              profile: latestJob.document.model.profile_name,
              model: latestJob.document.model.model,
            }) : "—"}
            {" · "}{latestJob.document.pages.join(", ")}
          </div>
          <div className="mt-1" data-testid="document-visual-usage">
            {usageText(usage, t)}
          </div>
          {usage && usage.model_calls > 0 && (
            <div className="mt-1 max-h-28 overflow-auto opacity-70" data-testid="document-visual-attempts">
              {latestJob.document.attempts?.map(attempt => (
                <div key={attempt.attempt_id}>{attemptLabel(attempt)}</div>
              ))}
            </div>
          )}
        </div>
      )}

      {provenance && (
        <div className="mt-3 rounded border p-2" data-testid="document-visual-provenance">
          <div className="flex flex-wrap items-center gap-2">
            <span className="font-medium">
              {provenance.edited_pages.length
                ? t("subjectWorkbench.documentVisualEdited")
                : t("subjectWorkbench.documentVisualParent")}
            </span>
            <span className="opacity-60">
              {t("subjectWorkbench.documentVisualModelLabel", {
                profile: provenance.profile_name,
                model: provenance.model,
              })}
            </span>
            {provenance.partial && (
              <span className="rounded bg-amber-100 px-1.5 py-0.5 text-amber-900">
                {t("subjectWorkbench.documentVisualPartial")}
              </span>
            )}
            {rejected && (
              <span className="rounded bg-red-100 px-1.5 py-0.5 text-red-800" data-testid="document-visual-rejected">
                {t("subjectWorkbench.documentVisualRejected")}
              </span>
            )}
          </div>
          <details className="mt-1 rounded border border-[var(--border)]" data-testid="document-visual-technical">
            <summary className="cursor-pointer px-2 py-1 text-[11px] text-[var(--muted-foreground)]">
              {t("subjectUi.technicalDetails")}
            </summary>
            <div className="break-all border-t border-[var(--border)] p-2 font-mono text-[10px] opacity-60">
              {provenance.visual_artifact_sha256}
            </div>
          </details>
          <div className="mt-1" data-testid="document-visual-provenance-usage">
            {usageText(provenance.usage, t)}
          </div>
          {provenance.usage.missing_usage_calls > 0 && (
            <div className="mt-1 text-amber-700" data-testid="document-visual-usage-unknown">
              {t("subjectWorkbench.documentVisualUsageUnknown", {
                count: provenance.usage.missing_usage_calls,
              })}
            </div>
          )}

          <div className="mt-2 grid gap-2 md:grid-cols-2">
            <div>
              <div className="font-medium">{t("subjectWorkbench.documentVisualInputs")}</div>
              <div className="mt-1 space-y-2">
                {provenance.targets.map(target => (
                  <div key={target.page} className="rounded border p-1" data-testid={`document-visual-target-${target.page}`}>
                    <div className="opacity-60">
                      p{target.page}{target.bbox ? ` · bbox ${target.bbox.join(",")}` : ""}
                      {" · "}{target.width}×{target.height}
                      {" · "}{target.status}
                    </div>
                    {/* Controlled API asset only; no external image URL. */}
                    {/* eslint-disable-next-line @next/next/no-img-element */}
                    <img
                      src={client.documentAssetUrl(
                        material.material_id, candidate!.parse_revision, target.input_asset_id,
                      )}
                      alt={t("subjectWorkbench.documentVisualInputs")}
                      className="mt-1 max-h-56 w-full object-contain"
                      data-testid={`document-visual-input-${target.page}`}
                    />
                  </div>
                ))}
              </div>
            </div>
            <div>
              <div className="font-medium">{t("subjectWorkbench.documentVisualConflict")}</div>
              <div className="mt-1 max-h-56 space-y-2 overflow-auto" data-testid="document-visual-conflicts">
                {comparisons.length === 0 && (
                  <div className="opacity-60">{t("subjectWorkbench.documentVisualNoConflict")}</div>
                )}
                {comparisons.map(row => (
                  <div key={row.page} className="rounded border border-amber-500/40 bg-[var(--muted)] p-1 text-[var(--foreground)]">
                    <div>p{row.page} · {row.conflicts.map(item => item.kind).join(", ")}</div>
                    <div className="mt-1 grid gap-1 md:grid-cols-2">
                      <div>
                        <div className="text-[10px] opacity-60">{t("subjectWorkbench.documentVisualParent")}</div>
                        <SubjectTextRenderer content={row.base} variant="compact" />
                      </div>
                      <div>
                        <div className="text-[10px] opacity-60">{t("subjectWorkbench.documentVisualEdited")}</div>
                        <SubjectTextRenderer content={row.candidate} variant="compact" />
                      </div>
                    </div>
                  </div>
                ))}
              </div>
            </div>
          </div>

          <div className="mt-3 rounded bg-black/5 p-2" data-testid="document-visual-edit">
            <div className="font-medium">{t("subjectWorkbench.documentVisualEditTitle")}</div>
            <div className="mt-1 grid gap-2 md:grid-cols-[8rem_minmax(0,1fr)]">
              <label className="grid gap-1">
                <span className="opacity-60">{t("subjectWorkbench.documentVisualEditPage")}</span>
                <select
                  value={editPage ?? ""}
                  disabled={savingEdit || creating || busy || loading}
                  onChange={async event => {
                    const next = Number(event.target.value);
                    if (editDirty && !(await requestLeave({
                      kinds: ["visual-edit"],
                      resourceId: visualDraftScope.resourceId,
                    }))) return;
                    if (editDirty) setEditText(editBaseline);
                    setEditPage(next);
                  }}
                  className="rounded border border-[var(--border)] bg-[var(--background)] px-2 py-1 text-[var(--foreground)]"
                  data-testid="document-visual-edit-page"
                >
                  {targetPages.map(page => <option key={page} value={page}>{page}</option>)}
                </select>
              </label>
              <label className="grid gap-1">
                <span className="opacity-60">{t("subjectWorkbench.documentVisualEditText")}</span>
                <textarea
                  value={editText}
                  disabled={savingEdit || creating || busy || loading}
                  onChange={event => setEditText(event.target.value)}
                  rows={5}
                  className="rounded border border-[var(--border)] bg-[var(--background)] px-2 py-1 font-mono text-[var(--foreground)]"
                  data-testid="document-visual-edit-text"
                />
              </label>
            </div>
            <div className="mt-2 flex flex-wrap gap-2">
              <button
                type="button"
                onClick={() => void saveVisualEdit()}
                disabled={savingEdit || busy || loading || rejected}
                className="rounded bg-blue-600 px-3 py-1 text-white disabled:opacity-50"
                data-testid="document-visual-save-edit"
              >
                {t("subjectWorkbench.documentVisualSaveEdit")}
              </button>
              <button
                type="button"
                onClick={() => {
                  onReject(rejected ? null : candidate!.parse_revision);
                  onMessage(rejected ? "" : t("subjectWorkbench.documentVisualRejected"));
                }}
                disabled={busy || loading}
                className="rounded border border-red-300 px-3 py-1 text-red-700 disabled:opacity-50"
                data-testid="document-visual-reject"
              >
                {t("subjectWorkbench.documentVisualReject")}
              </button>
            </div>
          </div>
        </div>
      )}
    </div>
  );
}
