"use client";

import type {VisualReviewSelection} from "@/lib/subject-workbench";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { useTranslation } from "react-i18next";

import SubjectTextRenderer from "@/components/subjects/SubjectTextRenderer";
import DocumentVisualReview from "@/components/subjects/materials/DocumentVisualReview";
import AutoRepairStatus from "./AutoRepairStatus";
import {budgetPayload, type BudgetDraft} from "@/components/subjects/learning/BudgetEditor";
import DocumentBudgetEditor from "./DocumentBudgetEditor";
import { useSubjectUi } from "@/components/subjects/SubjectUiContext";
import {
  DocumentCandidate,
  DocumentCandidateSummary,
  DocumentCapabilities,
  DocumentCapabilityOption,
  DocumentIssue,
  DocumentRecognitionBlock,
  DocumentStatus,
  JobView,
  MaterialView,
  SubjectWorkbenchClient,
} from "@/lib/subject-workbench";
import { SubjectActionError } from "@/lib/subject-results";

type Props = {
  initialVisualSelection?: VisualReviewSelection;
  client: SubjectWorkbenchClient;
  material: MaterialView;
  onApplied: () => void;
};

function unitNumber(block: {page: number | null; slide: number | null}): number | null {
  return block.page ?? block.slide ?? null;
}

function issueLabel(issue: DocumentIssue): string {
  const where = issue.page ? `p${issue.page}` : issue.slide ? `s${issue.slide}` : "";
  return `${issue.code}${where ? ` · ${where}` : ""} · ${issue.severity}`;
}

function matchingOption(
  options: DocumentCapabilityOption[],
  desired: DocumentCapabilities["desired_engine_request"],
): DocumentCapabilityOption | null {
  if (desired) {
    const exact = options.find(option =>
      option.request.engine === desired.engine
      && option.request.backend_mode === desired.backend_mode
      && option.request.model_version === desired.model_version
      && option.request.is_ocr === desired.is_ocr);
    if (exact) return exact;
  }
  return options.find(option => option.available) ?? options[0] ?? null;
}

export default function DocumentRecognitionPanel({client, material, onApplied, initialVisualSelection}: Props) {
  const {t} = useTranslation();
  const { requestLeave, hasDirty } = useSubjectUi();
  const dirtyRef = useRef(hasDirty);
  dirtyRef.current = hasDirty;
  const autoSelected = useRef(new Set<string>());
  const [autoBudget, setAutoBudget] = useState<BudgetDraft | null>(null);
  const [status, setStatus] = useState<DocumentStatus | null>(null);
  const [capabilities, setCapabilities] = useState<DocumentCapabilities | null>(null);
  const [jobs, setJobs] = useState<JobView[]>([]);
  const [selectedOptionId, setSelectedOptionId] = useState("");
  const [scope, setScope] = useState<"all" | "pages">("all");
  const [pagesText, setPagesText] = useState("");
  const [force, setForce] = useState(true);
  const [allowFallback, setAllowFallback] = useState(false);
  const [autoRepair, setAutoRepair] = useState(true);
  const [policyRevision, setPolicyRevision] = useState("");
  const [selectedRevision, setSelectedRevision] = useState("");
  const [candidate, setCandidate] = useState<DocumentCandidate | null>(null);
  const [candidateBlocks, setCandidateBlocks] = useState<DocumentRecognitionBlock[]>([]);
  const [candidateCursor, setCandidateCursor] = useState<string | null>(null);
  const [currentPage, setCurrentPage] = useState<number | null>(null);
  const [adoptMode, setAdoptMode] = useState<"preserve" | "replace" | "adopt">("preserve");
  const [confirmReplace, setConfirmReplace] = useState(false);
  const [reviewAck, setReviewAck] = useState(false);
  const [result, setResult] = useState("");
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const [loading, setLoading] = useState(false);
  const [rejectedRevision, setRejectedRevision] = useState<string | null>(null);
  const generation = useRef(0);

  const selectedJob = useMemo(() => {
    if (!jobs.length) return null;
    const newest = jobs[0];
    // An automatic child belongs to its parent controls. Older paused rounds
    // must not hide a newer completed retry or an independent visual request.
    return jobs.find(job => job.kind === "document_parse"
      && (job.document?.auto_repair?.repair_job_id === newest.job_id
        || job.document?.auto_repair?.child_jobs?.some(child => child.job_id === newest.job_id))) ?? newest;
  }, [jobs]);

  const activeJob = useMemo(
    () => jobs.find(job => job.kind === "document_parse" && ["queued", "running"].includes(job.status))
      ?? jobs.find(job => ["queued", "running"].includes(job.status)) ?? null,
    [jobs],
  );
  const autoRepairJob = useMemo(
    () => jobs.find(job => job.document?.auto_repair) ?? null,
    [jobs],
  );

  const round = selectedJob?.document?.auto_repair;
  const child = round?.repair_job_id ? jobs.find(job => job.job_id === round.repair_job_id) : null;
  const snapshot = child?.budget?.budget ?? child?.document?.budget ?? selectedJob?.budget?.budget;
  const remaining = (round?.budget_ref?.kind === "parent" ? selectedJob?.budget : child?.budget)?.remaining?.wire_calls;

  const selectedOption = useMemo(
    () => capabilities?.options.find(option => option.option_id === selectedOptionId) ?? null,
    [capabilities, selectedOptionId],
  );

  const canSelectPages = material.filename.toLowerCase().endsWith(".pdf")
    && selectedOption?.scope !== "all"
    && selectedOption?.scope !== "single_unit";

  const hasManual = Boolean(status?.has_manual_text);

  const loadStatusAndJobs = useCallback(async (signal?: AbortSignal) => {
    try {
      const [nextStatus, parsePage, visualPage] = await Promise.all([
        client.getDocumentStatus(material.material_id, signal),
        client.listJobs("document_parse", {signal}),
        client.listJobs("document_visual", {signal}),
      ]);
      const mine = [...parsePage.items, ...visualPage.items].filter(job =>
        job.document?.material_id === material.material_id
        || job.source_set.some(source => source.material_id === material.material_id));
      mine.sort((left, right) => String(right.created_at).localeCompare(String(left.created_at)));
      if (signal?.aborted) return;
      setStatus(nextStatus);
      setJobs(mine);
      const autoParent = mine.find(job => job.document?.auto_repair?.repaired_candidate_parse_revision);
      const repaired = autoParent?.document?.auto_repair?.repaired_candidate_parse_revision;
      if (autoParent && repaired && !autoSelected.current.has(autoParent.job_id)) {
        autoSelected.current.add(autoParent.job_id);
        if (!(initialVisualSelection && nextStatus.current_parse_revision) && !dirtyRef.current) setSelectedRevision(previous => !previous || previous === autoParent.document?.candidate_parse_revision ? repaired : previous);
      }
      const currentRevision = nextStatus.current_parse_revision;
      if (currentRevision) {
        setSelectedRevision(previous => previous || currentRevision);
      } else if (nextStatus.recent_candidates.length) {
        setSelectedRevision(previous => previous || nextStatus.recent_candidates[0].parse_revision);
      }
    } catch (failure) {
      if (!(failure instanceof DOMException && failure.name === "AbortError")) {
        setError(failure instanceof Error ? failure.message : t("subjectWorkbench.documentFailed"));
      }
    }
  }, [client, initialVisualSelection, material.material_id, t]);

  useEffect(() => {
    const controller = new AbortController();
    setPolicyRevision("");
    void (async () => {
      try {
        const [caps, policy] = await Promise.all([
          client.getDocumentCapabilities(controller.signal),
          client.getDocumentPolicy(controller.signal),
        ]);
        if (controller.signal.aborted) return;
        setCapabilities(caps);
        setAutoRepair(policy.auto_repair_after_parse);
        setPolicyRevision(policy.revision);
        const option = matchingOption(caps.options, caps.desired_engine_request);
        setSelectedOptionId(option?.option_id ?? "");
      } catch (failure) {
        if (!(failure instanceof DOMException && failure.name === "AbortError")) {
          setError(failure instanceof Error ? failure.message : t("subjectWorkbench.documentFailed"));
        }
      }
    })();
    void loadStatusAndJobs(controller.signal);
    return () => controller.abort();
  }, [client, loadStatusAndJobs, t]);

  useEffect(() => {
    if (!activeJob) return;
    const controller = new AbortController();
    const timer = window.setInterval(() => { void loadStatusAndJobs(controller.signal); }, 1600);
    return () => { controller.abort(); window.clearInterval(timer); };
  }, [activeJob, loadStatusAndJobs]);

  // Confirmation belongs to one artifact and one effective-text snapshot.
  // Carrying a checked box across candidates would acknowledge unseen content.
  useEffect(() => {
    setReviewAck(false);
    setConfirmReplace(false);
    setRejectedRevision(null);
  }, [material.material_id, selectedRevision, candidate?.artifact_sha256,
    status?.document_state_revision, status?.effective_text_signature]);

  useEffect(() => {
    if (!status) return;
    setAdoptMode(status.has_manual_text ? "preserve" : "adopt");
    // Reset only when the effective identity/manual state changes; a 1.6s job
    // poll must not overwrite the user's explicit preserve/replace choice.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [status?.effective_text_revision, status?.has_manual_text]);

  const loadCandidate = useCallback(async (
    revision: string,
    reset: boolean,
    cursor?: string | null,
  ) => {
    if (!revision) return;
    const ticket = ++generation.current;
    setLoading(true);
    if (reset) {
      setCandidate(null);
      setCandidateBlocks([]);
      setCandidateCursor(null);
    }
    setError("");
    try {
      const page = await client.getDocumentCandidate(
        material.material_id,
        revision,
        reset ? null : cursor,
        100,
      );
      if (ticket !== generation.current) return;
      setCandidate(page);
      setCandidateBlocks(previous => reset ? page.blocks : [...previous, ...page.blocks]);
      setCandidateCursor(page.next_cursor);
      if (reset) {
        const first = page.blocks[0];
        setCurrentPage(first ? unitNumber(first) : (page.source_units[0]?.page ?? page.source_units[0]?.slide ?? null));
      }
    } catch (failure) {
      if (ticket !== generation.current) return;
      if (failure instanceof SubjectActionError && failure.status === 409) {
        setError(t("subjectWorkbench.documentCursorConflict"));
      } else {
        setError(failure instanceof Error ? failure.message : t("subjectWorkbench.documentFailed"));
      }
    } finally {
      if (ticket === generation.current) setLoading(false);
    }
  }, [client, material.material_id, t]);

  useEffect(() => {
    if (!selectedRevision) {
      setCandidate(null);
      setCandidateBlocks([]);
      setCandidateCursor(null);
      return;
    }
    void loadCandidate(selectedRevision, true, null);
    return () => { generation.current += 1; };
  }, [loadCandidate, selectedRevision]);

  async function savePolicy() {
    setBusy(true);
    setError("");
    try {
      const saved = await client.updateDocumentPolicy({
        expectedRevision: policyRevision,
        autoRepairAfterParse: autoRepair,
      });
      setPolicyRevision(saved.revision);
      setResult(t("subjectWorkbench.documentPolicySaved"));
    } catch (failure) {
      setError(failure instanceof Error ? failure.message : t("subjectWorkbench.documentFailed"));
    } finally {
      setBusy(false);
    }
  }

  async function createJob() {
    if (!status || !selectedOption) return;
    if (!selectedOption.available) {
      setError(t("subjectWorkbench.documentEngineUnavailable"));
      return;
    }
    let pages: number[] = [];
    if (scope === "pages") {
      pages = [...new Set(pagesText.split(/[\s,，]+/).filter(Boolean).map(Number))];
      if (!pages.length || pages.some(page => !Number.isInteger(page) || page < 1)) {
        setError(t("subjectWorkbench.documentPagesInvalid"));
        return;
      }
    }
    setBusy(true);
    setError("");
    setResult("");
    try {
      const created = await client.createDocumentParseJob(material.material_id, {
        expectedMaterialRevision: status.material_revision,
        expectedEffectiveTextSignature: status.effective_text_signature,
        engineRequest: selectedOption.request,
        scope,
        pages,
        force,
        allowFallback,
        maxPages: null,
        autoRepairAfterParse: autoRepair,
        ...(autoBudget ? {autoRepairBudget: budgetPayload(autoBudget)} : {}),
      });
      setJobs(previous => [
        created.job,
        ...previous.filter(job => job.job_id !== created.job.job_id),
      ]);
      setResult(t("subjectWorkbench.documentJobQueued"));
      await loadStatusAndJobs();
    } catch (failure) {
      setError(failure instanceof Error ? failure.message : t("subjectWorkbench.documentFailed"));
    } finally {
      setBusy(false);
    }
  }

  async function cancelJob() {
    if (!activeJob) return;
    setBusy(true);
    try {
      const response = await client.cancelJob(activeJob.job_id, activeJob.revision);
      setJobs(previous => previous.map(job => job.job_id === response.job.job_id ? response.job : job));
      setResult(t("subjectWorkbench.documentJobCancelled"));
    } catch (failure) {
      setError(failure instanceof Error ? failure.message : t("subjectWorkbench.documentFailed"));
    } finally {
      setBusy(false);
    }
  }

  async function retryJob() {
    if (!selectedJob || !selectedJob.can_retry) return;
    setBusy(true);
    try {
      const response = await client.retryJob(selectedJob.job_id, selectedJob.revision, autoBudget ? budgetPayload(autoBudget) : undefined);
      setJobs(previous => [
        response.job,
        ...previous.filter(job => job.job_id !== response.job.job_id),
      ]);
      setResult(t("subjectWorkbench.documentJobQueued"));
      await loadStatusAndJobs();
    } catch (failure) {
      setError(failure instanceof Error ? failure.message : t("subjectWorkbench.documentFailed"));
    } finally {
      setBusy(false);
    }
  }

  async function adoptCandidate(updateAfter = false) {
    if (!status || !candidate || loading || candidate.parse_revision !== selectedRevision) return;
    if (rejectedRevision === candidate.parse_revision) {
      setError(t("subjectWorkbench.documentVisualRejected"));
      return;
    }
    if (candidate.review_required_codes.length && !reviewAck) {
      setError(t("subjectWorkbench.documentReviewAckRequired"));
      return;
    }
    setBusy(true);
    setError("");
    setResult("");
    try {
      const replace = hasManual && adoptMode === "replace";
      const preserve = hasManual && adoptMode === "preserve";
      const response = await client.adoptDocumentCandidate(
        material.material_id,
        candidate.parse_revision,
        {
          expectedMaterialRevision: status.material_revision,
          expectedDocumentStateRevision: status.document_state_revision,
          expectedTextRevision: status.effective_text_revision,
          expectedEffectiveTextSignature: status.effective_text_signature,
          candidateParseRevision: candidate.parse_revision,
          manualAction: preserve ? "preserve_manual" : replace ? "replace_manual" : "preserve_manual",
          confirmReplaceManual: replace && confirmReplace,
          followup: updateAfter ? "update" : "none",
          reviewAck: candidate.review_required_codes.length
            ? {
                artifact_sha256: candidate.artifact_sha256,
                visual_artifact_sha256: candidate.visual?.visual_artifact_sha256 ?? null,
                accepted_issue_codes: candidate.review_required_codes,
              }
            : undefined,
        },
      );
      if (response.adopted) {
        setResult(
          response.update_status === "failed"
            ? t("subjectWorkbench.documentAdoptedUpdateFailed")
            : updateAfter
              ? t("subjectWorkbench.documentAdoptedUpdateQueued")
              : t("subjectWorkbench.documentAdopted"),
        );
        onApplied();
      } else if (response.reason === "manual_preserved") {
        setResult(t("subjectWorkbench.documentManualPreserved"));
      } else {
        setResult(t("subjectWorkbench.documentAdoptedNotChanged"));
      }
      await loadStatusAndJobs();
      await loadCandidate(candidate.parse_revision, true, null);
    } catch (failure) {
      if (failure instanceof SubjectActionError && failure.status === 409) {
        setError(t("subjectWorkbench.documentConflict"));
      } else {
        setError(failure instanceof Error ? failure.message : t("subjectWorkbench.documentFailed"));
      }
    } finally {
      setBusy(false);
    }
  }

  const candidates: DocumentCandidateSummary[] = status?.recent_candidates ?? [];
  const visibleIssues = (candidate?.issues ?? []).slice(0, 40);
  const currentUnit = candidate?.source_units.find(unit =>
    (unit.page ?? unit.slide ?? null) === currentPage) ?? null;
  const currentAsset = currentUnit?.asset_id
    ? client.documentAssetUrl(material.material_id, candidate!.parse_revision, currentUnit.asset_id)
    : "";
  const reviewCodes = candidate?.review_required_codes ?? [];
  const canAdopt = Boolean(
    candidate
    && status
    && !loading
    && candidate.parse_revision === selectedRevision
    && rejectedRevision !== candidate.parse_revision
    && !busy
    && (!hasManual || adoptMode !== "replace" || confirmReplace)
    && (!reviewCodes.length || reviewAck),
  );

  return (
    <div className="p-3 sm:p-4" data-testid="document-recognition-panel">
        {error && <div className="mt-2 rounded bg-red-50 p-2 text-xs text-red-700" data-testid="document-error">{error}</div>}
        {result && <div className="mt-2 rounded bg-emerald-50 p-2 text-xs text-emerald-800" data-testid="document-adoption-result">{result}</div>}

        {status && (
          <div className="mt-3 rounded border border-[var(--border)] p-3 text-xs" data-testid="document-status">
            <div className="grid gap-2 md:grid-cols-3">
              <div>
                <div className="opacity-50">{t("subjectWorkbench.documentActualSource")}</div>
                <div data-testid="document-actual-engine">
                  {status.actual_engine ?? status.legacy_state ?? "—"}
                  {status.actual_backend_mode ? ` · ${status.actual_backend_mode}` : ""}
                  {status.actual_model_version ? ` · ${status.actual_model_version}` : ""}
                </div>
              </div>
              <div>
                <div className="opacity-50">{t("subjectWorkbench.documentCoverageTitle")}</div>
                <div className="opacity-70" data-testid="document-coverage-summary">
                  {t("subjectWorkbench.documentCoverage", {
                    total: status.coverage.total ?? "?",
                    complete: status.coverage.complete ? t("subjectWorkbench.documentCoverageComplete") : t("subjectWorkbench.documentCoveragePartial"),
                    quality: status.quality.state,
                  })}
                </div>
              </div>
              <div>
                <div className="opacity-50">{t("subjectWorkbench.documentQualityTitle")}</div>
                <div className={status.quality.state === "needs_review" ? "text-amber-700" : ""}>{status.quality.state}</div>
              </div>
            </div>
            {status.format_support && !status.format_support.direct_page_ocr && status.format_support.next_action && (
              <div className="mt-2 rounded border border-amber-300 bg-amber-50 px-2 py-1 text-amber-900" data-testid="document-format-action">
                {t(`subjectWorkbench.formatAction_${status.format_support.next_action}`, {
                  defaultValue: status.format_support.reason || status.format_support.next_action,
                })}
              </div>
            )}
            {status.reuse && (
              <div className="mt-2 rounded bg-[var(--muted)] px-2 py-1" data-testid="document-reuse-status"
                data-action={status.reuse.action} data-reason={status.reuse.reason_code}>
                <span className="font-medium">{t(`subjectWorkbench.reuseAction_${status.reuse.action}`, {
                  defaultValue: t("subjectWorkbench.reuseAction_unknown"),
                })}</span>
                <span className="opacity-70"> · {t(`subjectWorkbench.reuseReason_${status.reuse.reason_code}`, {
                  defaultValue: t("subjectWorkbench.reuseReason_unknown"),
                })}</span>
                {status.reuse.requires_page_repair && <span className="opacity-70"> · {t("subjectWorkbench.reusePages", {pages: status.reuse.problem_pages.join(", ")})}</span>}
              </div>
            )}
            {!status.settings_match && (
              <div className="mt-2 rounded bg-amber-50 p-2 text-amber-800" data-testid="document-settings-mismatch">
                {t("subjectWorkbench.documentSettingsMismatch")}
              </div>
            )}
            {status.selection_error && (
              <div className="mt-2 text-amber-700" data-testid="document-selection-error">{status.selection_error}</div>
            )}
            <details className="mt-2 rounded border border-[var(--border)]" data-testid="document-technical-details">
              <summary className="cursor-pointer px-2 py-1.5 text-[11px] text-[var(--muted-foreground)]" data-testid="document-technical-toggle">
                {t("subjectUi.technicalDetails")}
              </summary>
              <div className="grid gap-2 border-t border-[var(--border)] p-2 md:grid-cols-2">
                <div>
                  <div className="opacity-50">{t("subjectWorkbench.documentDesiredSource")}</div>
                  <div data-testid="document-desired-engine">
                    {status.desired_engine ?? "—"}
                    {status.desired_backend_mode ? ` · ${status.desired_backend_mode}` : ""}
                    {status.desired_model_version ? ` · ${status.desired_model_version}` : ""}
                  </div>
                </div>
                <div>
                  <div className="opacity-50">{t("subjectWorkbench.documentCurrentText")}</div>
                  <div className="break-all" data-testid="document-current-text-revision">{status.effective_text_revision}</div>
                  <div className="opacity-60">{status.effective_text_origin}{hasManual ? ` · ${t("subjectWorkbench.documentManual")}` : ""}</div>
                </div>
              </div>
            </details>
          </div>
        )}

        <details className="mt-3 rounded border border-[var(--border)] p-3" data-testid="document-reparse">
          <summary className="cursor-pointer text-sm font-medium" data-testid="document-reparse-toggle">
            {t("subjectWorkbench.documentReparse")}
            <span className="ml-2 text-xs font-normal text-[var(--muted-foreground)]">
              {selectedOption?.label ?? "—"} · {scope === "all" ? t("subjectWorkbench.documentScopeAll") : pagesText.trim() || t("subjectWorkbench.documentScopePages")}
            </span>
          </summary>
          <div className="mt-2 grid gap-2 text-xs md:grid-cols-2 lg:grid-cols-4">
            <label className="grid gap-1">
              <span className="opacity-60">{t("subjectWorkbench.documentMethod")}</span>
              <select
                value={selectedOptionId}
                onChange={event => setSelectedOptionId(event.target.value)}
                className="rounded border border-[var(--border)] bg-transparent px-2 py-1"
                data-testid="document-engine-select"
              >
                {(capabilities?.options ?? []).map(option => (
                  <option key={option.option_id} value={option.option_id} disabled={!option.available}>
                    {option.label}{option.available ? "" : ` (${option.reason || "unavailable"})`}
                  </option>
                ))}
              </select>
            </label>
            <label className="grid gap-1">
              <span className="opacity-60">{t("subjectWorkbench.documentScope")}</span>
              <select
                value={scope}
                onChange={event => setScope(event.target.value as "all" | "pages")}
                className="rounded border border-[var(--border)] bg-transparent px-2 py-1"
                data-testid="document-scope-select"
              >
                <option value="all">{t("subjectWorkbench.documentScopeAll")}</option>
                <option value="pages" disabled={!canSelectPages}>{t("subjectWorkbench.documentScopePages")}</option>
              </select>
            </label>
            <label className="grid gap-1">
              <span className="opacity-60">{t("subjectWorkbench.documentPages")}</span>
              <input
                value={pagesText}
                onChange={event => setPagesText(event.target.value)}
                disabled={scope !== "pages" || !canSelectPages}
                placeholder="3, 5, 14"
                className="rounded border border-[var(--border)] bg-transparent px-2 py-1 disabled:opacity-50"
                data-testid="document-pages-input"
              />
            </label>
            <div className="grid gap-1">
              <label className="flex items-center gap-2">
                <input type="checkbox" checked={force} onChange={event => setForce(event.target.checked)} data-testid="document-force" />
                {t("subjectWorkbench.documentForce")}
              </label>
              <label className="flex items-center gap-2">
                <input
                  type="checkbox"
                  checked={allowFallback}
                  onChange={event => setAllowFallback(event.target.checked)}
                  disabled={selectedOption?.request.engine !== "mineru" || selectedOption?.request.model_version !== "pipeline"}
                  data-testid="document-allow-fallback"
                />
                {t("subjectWorkbench.documentAllowFallback")}
              </label>
              <label className="flex items-center gap-2">
                <input type="checkbox" checked={autoRepair}
                  onChange={event => setAutoRepair(event.target.checked)}
                  disabled={busy || !policyRevision || Boolean(activeJob)}
                  data-testid="document-auto-repair" />
                {t("subjectWorkbench.documentAutoRepair")}
              </label>
            </div>
          </div>
          {!canSelectPages && material.filename.toLowerCase().endsWith(".pptx") && (
            <div className="mt-2 text-[11px] opacity-60">{t("subjectWorkbench.documentPptxWholeOnly")}</div>
          )}
          <div className="mt-2 rounded bg-[var(--muted)] px-2 py-1 text-[11px] text-[var(--muted-foreground)]" data-testid="document-submit-summary">
            {selectedOption?.label ?? "—"} · {scope === "all" ? t("subjectWorkbench.documentScopeAll") : t("subjectWorkbench.documentPagesValue", {pages: pagesText || "—"})} · {t("subjectWorkbench.documentNoPageLimit")}
          </div>
          <button type="button" onClick={() => void savePolicy()} disabled={busy || !policyRevision || Boolean(activeJob)}
            className="mt-2 mr-2 rounded border px-2 py-1 text-[11px]" data-testid="document-policy-save">
            {t("subjectWorkbench.documentPolicySave")}
          </button>
          {autoRepair && (
            <DocumentBudgetEditor
              testId="document-auto-budget"
              targetCount={null}
              maxSingleOutput={4096}
              value={autoBudget}
              onChange={setAutoBudget}
              onReset={() => setAutoBudget(null)}
              disabled={busy || Boolean(activeJob)}
            />
          )}
          <button
            type="button"
            onClick={() => void createJob()}
            disabled={busy || !policyRevision || !status || !selectedOption?.available || Boolean(activeJob)}
            className="mt-2 rounded bg-[var(--primary)] px-3 py-1 text-xs text-[var(--primary-foreground)] disabled:opacity-50"
            data-testid="document-create-job"
          >
            {t("subjectWorkbench.documentStart")}
          </button>
        </details>

        {selectedJob && (
          <div className="mt-3 rounded border p-3 text-xs" data-testid="document-job-status">
            <div className="flex flex-wrap items-center gap-2">
              <span className="font-medium">{t("subjectWorkbench.documentJob")} · {selectedJob.status}</span>
              <span className="opacity-60">{selectedJob.phase}</span>
              {selectedJob.document?.candidate_parse_revision && (
                <span className="rounded bg-black/5 px-1.5 py-0.5">{selectedJob.document.candidate_parse_revision}</span>
              )}
              {selectedJob.document?.cache_hit && <span className="rounded bg-emerald-100 px-1.5 py-0.5 text-emerald-800">{t("subjectWorkbench.documentCacheHit")}</span>}
              {selectedJob.document?.fallback_used && <span className="rounded bg-amber-100 px-1.5 py-0.5 text-amber-900">{t("subjectWorkbench.documentFallbackUsed")}</span>}
              {selectedJob.coverage && <span className="opacity-60">{selectedJob.coverage.state} · {selectedJob.coverage.successful}/{selectedJob.coverage.total}</span>}
              {activeJob && (
                <button type="button" onClick={() => void cancelJob()} disabled={busy} className="rounded border px-2 py-0.5" data-testid="document-job-cancel">
                  {t("subjectWorkbench.documentCancelJob")}
                </button>
              )}
              {!activeJob && selectedJob.can_retry && (
                <button type="button" onClick={() => void retryJob()} disabled={busy} className="rounded border px-2 py-0.5" data-testid="document-job-retry">
                  {t("subjectWorkbench.documentRetryJob")}
                </button>
              )}
            </div>
            {round?.target_count ? (
              <p className="mt-1 text-[11px] opacity-75" data-testid="document-job-budget">
                {t("subjectWorkbench.documentJobBudget", {targets: round.target_count})}
                {round.budget_ref?.kind === "parent" && ` · ${t("subjectWorkbench.documentBudgetSourceParent")}`}
                {snapshot && ` · ${t("subjectWorkbench.documentBudgetSnapshot", {
                  calls: snapshot.max_wire_calls ?? "∞", single: snapshot.max_single_output,
                })}`}
                {remaining != null && ` · ${t("subjectWorkbench.documentBudgetBalance", {calls: remaining})}`}
                {selectedJob.can_retry && ` · ${t("subjectWorkbench.documentBudgetSourceFrozen")}`}
              </p>
            ) : null}
            {autoRepairJob?.document?.auto_repair && (
              <AutoRepairStatus value={autoRepairJob.document.auto_repair} onSelect={revision => {
                void requestLeave({kinds: ["visual-edit"]}).then(allowed => { if (allowed) setSelectedRevision(revision); });
              }} />
            )}
            {selectedJob.error && <div className="mt-1 text-red-700">{selectedJob.error.code} · {selectedJob.error.message}</div>}
            {selectedJob.status === "completed" && selectedJob.document?.candidate_parse_revision && (
              <div className="mt-1 text-emerald-700">{t("subjectWorkbench.documentCandidateReady")}</div>
            )}
          </div>
        )}

        <div className="mt-3 grid gap-3 lg:grid-cols-[18rem_minmax(0,1fr)]">
          <div className="rounded border p-3" data-testid="document-candidate-list">
            <div className="text-sm font-medium">{t("subjectWorkbench.documentCandidates")}</div>
            <div className="mt-2 space-y-1">
              {candidates.length === 0 && <div className="text-xs opacity-50">{t("subjectWorkbench.documentNoCandidates")}</div>}
              {candidates.map(row => (
                <button
                  type="button"
                  key={row.parse_revision}
                  onClick={() => {
                    if (row.parse_revision === selectedRevision) return;
                    void requestLeave({ kinds: ["visual-edit"] }).then((allowed) => {
                      if (allowed) setSelectedRevision(row.parse_revision);
                    });
                  }}
                  className={`w-full rounded border px-2 py-1 text-left text-xs ${selectedRevision === row.parse_revision ? "border-[var(--primary)] bg-[var(--muted)]" : "border-[var(--border)]"}`}
                  data-testid={`document-candidate-${row.parse_revision}`}
                >
                  <div className="break-all">{row.parse_revision}</div>
                  <div className="opacity-60">
                    {row.visual ? `${t("subjectWorkbench.documentVisualTitle")} · ` : ""}
                    {row.quality} · {row.engine} {row.model_version ?? row.backend_mode}
                    {row.adopted ? ` · ${t("subjectWorkbench.documentAdoptedBadge")}` : ""}
                  </div>
                  <div className="opacity-50">
                    {t("subjectWorkbench.documentCandidateMeta", {
                      scope: row.scope,
                      pages: row.pages.length || row.coverage.total || "?",
                      complete: row.coverage.complete ? t("subjectWorkbench.documentCoverageComplete") : t("subjectWorkbench.documentCoveragePartial"),
                    })}
                  </div>
                </button>
              ))}
            </div>
          </div>

          <div className="min-w-0 rounded border p-3" data-testid="document-candidate-view">
            {status && capabilities && (candidate || material.filename.toLowerCase().endsWith(".pptx")) && (
                <DocumentVisualReview
                  client={client}
                  material={material}
                  status={status!}
                  capabilities={capabilities!}
                  candidate={candidate}
                  initialSelection={!selectedRevision || selectedRevision === status?.current_parse_revision ? initialVisualSelection : undefined}
                  candidateBlocks={candidateBlocks}
                  jobs={jobs}
                  loading={loading}
                  busy={busy}
                  rejectedRevision={rejectedRevision}
                  onSelectRevision={setSelectedRevision}
                  onRefresh={loadStatusAndJobs}
                  onMessage={setResult}
                  onError={setError}
                  onReject={setRejectedRevision}
                />
            )}
            {!candidate && <div className="text-xs opacity-50">{t("subjectWorkbench.documentSelectCandidate")}</div>}
            {candidate && (
              <>
                <div className="flex flex-wrap items-center gap-2 text-xs">
                  <span className="font-medium">{candidate.parse_revision}</span>
                  <span className="rounded bg-black/5 px-1.5 py-0.5">{candidate.quality}</span>
                  <span className="rounded bg-black/5 px-1.5 py-0.5">
                    {candidate.visual ? `${candidate.visual.profile_name} · ${candidate.visual.model}` : `${candidate.engine} · ${candidate.model_version ?? candidate.backend_mode}`}
                  </span>
                  {candidate.adopted && <span className="rounded bg-emerald-100 px-1.5 py-0.5 text-emerald-800">{t("subjectWorkbench.documentAdoptedBadge")}</span>}
                  <span className="opacity-60">{t("subjectWorkbench.documentBlocks", {count: candidate.total_blocks})}</span>
                </div>
                <div className="mt-2 grid gap-3 md:grid-cols-2">
                  <div className="rounded border p-2">
                    <div className="text-xs font-medium">{t("subjectWorkbench.documentOriginalPage")}</div>
                    {candidate.source_units.length > 0 && (
                      <select
                        aria-label={t("subjectWorkbench.documentOriginalPage")}
                        value={currentPage ?? ""}
                        onChange={event => setCurrentPage(Number(event.target.value))}
                        className="mt-1 rounded border px-2 py-1 text-xs"
                        data-testid="document-page-select"
                      >
                        {candidate.source_units.map(unit => {
                          const number = unit.page ?? unit.slide;
                          return <option key={number} value={number ?? ""}>{unit.page
                            ? t("subjectWorkbench.page", {page: number})
                            : t("subjectWorkbench.slide", {slide: number})}</option>;
                        })}
                      </select>
                    )}
                    {currentAsset ? (
                      // A native img is intentional: this is an authenticated,
                      // subject-scoped API resource, never a remote URL.
                      // eslint-disable-next-line @next/next/no-img-element
                      <img
                        src={currentAsset}
                        alt={t("subjectWorkbench.documentOriginalPage")}
                        className="mt-2 max-h-96 w-full object-contain"
                        data-testid="document-source-page"
                      />
                    ) : (
                      <div className="mt-2 text-xs opacity-50" data-testid="document-source-unavailable">
                        {candidate.renderer === "unavailable" ? t("subjectWorkbench.documentRendererUnavailable") : t("subjectWorkbench.documentNoPageImage")}
                      </div>
                    )}
                    <div className="mt-1 text-[11px] opacity-60">
                      {currentPage ? `${t("subjectWorkbench.page", {page: currentPage})} · ` : ""}{candidate.renderer}
                    </div>
                  </div>
                  <div className="rounded border p-2 text-xs">
                    <div className="font-medium">{t("subjectWorkbench.documentQuality")}</div>
                    <div className="mt-1 opacity-70">{candidate.coverage.complete ? t("subjectWorkbench.documentCoverageComplete") : t("subjectWorkbench.documentCoveragePartial")}</div>
                    {reviewCodes.length > 0 && (
                      <div className="mt-1 rounded bg-amber-50 p-1 text-amber-900" data-testid="document-review-codes">
                        {reviewCodes.join(", ")}
                      </div>
                    )}
                    <div className="mt-1 max-h-36 overflow-auto" data-testid="document-quality">
                      {visibleIssues.length === 0 && <div className="opacity-50">{t("subjectWorkbench.documentNoIssues")}</div>}
                      {visibleIssues.map((issue, index) => (
                        <div key={`${issue.code}-${index}`} className="opacity-70">{issueLabel(issue)}</div>
                      ))}
                      {candidate.issues_overflow > 0 && <div className="opacity-50">+{candidate.issues_overflow}</div>}
                    </div>
                  </div>
                </div>

                <div className="mt-3 max-h-[32rem] space-y-2 overflow-auto" data-testid="document-blocks">
                  {candidateBlocks.map(block => {
                    const page = unitNumber(block);
                    return (
                      <div key={block.block_id} className="rounded border border-[var(--border)] bg-[var(--card)] p-2" data-testid="document-block" data-block-kind={block.kind}>
                        <button
                          type="button"
                          onClick={() => page && setCurrentPage(page)}
                          className="mb-1 text-[10px] opacity-50 hover:opacity-100"
                        >
                          {block.kind} · {block.page ? t("subjectWorkbench.page", {page: block.page}) : block.slide ? t("subjectWorkbench.slide", {slide: block.slide}) : ""}
                        </button>
                        {block.text ? (
                          <SubjectTextRenderer content={block.text} variant="compact" />
                        ) : (
                          <div className="text-xs opacity-50">{t("subjectWorkbench.documentNonTextBlock")}</div>
                        )}
                        {block.asset_ids.length > 0 && (
                          // Controlled API asset only; no external image URL.
                          // eslint-disable-next-line @next/next/no-img-element
                          <img
                            src={client.documentAssetUrl(material.material_id, candidate.parse_revision, block.asset_ids[0])}
                            alt={t("subjectWorkbench.documentBlockAsset")}
                            className="mt-1 max-h-48 rounded border object-contain"
                            data-testid="document-block-asset"
                          />
                        )}
                        {block.issues.length > 0 && (
                          <div className="mt-1 text-[10px] text-amber-700">{block.issues.map(issueLabel).join(" · ")}</div>
                        )}
                      </div>
                    );
                  })}
                  {candidateCursor && (
                    <button
                      type="button"
                      onClick={() => void loadCandidate(candidate.parse_revision, false, candidateCursor)}
                      disabled={loading}
                      className="rounded border px-2 py-1 text-xs disabled:opacity-50"
                      data-testid="document-load-more"
                    >
                      {t("subjectWorkbench.documentLoadMore")}
                    </button>
                  )}
                </div>



                <div className="mt-3 rounded bg-black/5 p-3 text-xs" data-testid="document-adopt-section">
                  {hasManual ? (
                    <div className="space-y-2">
                      <div className="font-medium" data-testid="document-manual-exists">{t("subjectWorkbench.documentManualExists")}</div>
                      <label className="flex items-center gap-2">
                        <input
                          type="radio"
                          name="document-adopt-mode"
                          checked={adoptMode === "preserve"}
                          onChange={() => setAdoptMode("preserve")}
                          data-testid="document-preserve-manual"
                        />
                        {t("subjectWorkbench.documentPreserveManual")}
                      </label>
                      <label className="flex items-center gap-2">
                        <input
                          type="radio"
                          name="document-adopt-mode"
                          checked={adoptMode === "replace"}
                          onChange={() => setAdoptMode("replace")}
                          data-testid="document-replace-manual"
                        />
                        {t("subjectWorkbench.documentReplaceManual")}
                      </label>
                      {adoptMode === "replace" && (
                        <label className="flex items-center gap-2 text-amber-800">
                          <input
                            type="checkbox"
                            checked={confirmReplace}
                            onChange={event => setConfirmReplace(event.target.checked)}
                            data-testid="document-confirm-replace"
                          />
                          {t("subjectWorkbench.documentConfirmReplace")}
                        </label>
                      )}
                    </div>
                  ) : (
                    <div>{t("subjectWorkbench.documentNoManual")}</div>
                  )}
                  {rejectedRevision === candidate.parse_revision && (
                    <div className="mt-2 text-red-700" data-testid="document-rejected-hint">
                      {t("subjectWorkbench.documentVisualRejected")}
                    </div>
                  )}
                  {reviewCodes.length > 0 && (
                    <label className="mt-2 flex items-center gap-2 text-amber-800">
                      <input
                        type="checkbox"
                        checked={reviewAck}
                        onChange={event => setReviewAck(event.target.checked)}
                        data-testid="document-review-ack"
                      />
                      {t("subjectWorkbench.documentReviewAck", {codes: reviewCodes.join(", ")})}
                    </label>
                  )}
                  <button
                    type="button"
                    onClick={() => void adoptCandidate(true)}
                    disabled={!canAdopt}
                    className="mt-2 rounded bg-blue-600 px-3 py-1 text-white disabled:opacity-50"
                    data-testid="document-adopt-update"
                  >
                    {t("subjectWorkbench.documentAdoptAndUpdate")}
                  </button>
                  <button
                    type="button"
                    onClick={() => void adoptCandidate(false)}
                    disabled={!canAdopt}
                    className="mt-2 ml-2 rounded border border-[var(--border)] px-3 py-1 disabled:opacity-50"
                    data-testid="document-adopt"
                  >
                    {hasManual && adoptMode === "preserve"
                      ? t("subjectWorkbench.documentPreserveOnly")
                      : hasManual && adoptMode === "replace"
                        ? t("subjectWorkbench.documentAdoptAsNewVersion")
                        : t("subjectWorkbench.documentAdoptCurrent")}
                  </button>
                </div>
              </>
            )}
          </div>
        </div>
    </div>
  );
}
