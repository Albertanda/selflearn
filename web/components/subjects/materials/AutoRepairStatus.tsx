"use client";

import {useTranslation} from "react-i18next";
import type {DocumentAutoRepair} from "@/lib/subject-workbench";

const STATES: Record<string, string> = {
  not_started: "subjectWorkbench.autoRepairPending", queued: "subjectWorkbench.autoRepairPending",
  running: "subjectWorkbench.autoRepairRunning", completed: "subjectWorkbench.autoRepairCompleted",
  completed_partial: "subjectWorkbench.autoRepairPartial", skipped: "subjectWorkbench.autoRepairSkipped",
  not_needed: "subjectWorkbench.autoRepairNotNeeded", disabled: "subjectWorkbench.autoRepairDisabled",
  failed: "subjectWorkbench.autoRepairFailed", cancelled: "subjectWorkbench.autoRepairCancelled",
  interrupted: "subjectWorkbench.autoRepairInterrupted",
};

export default function AutoRepairStatus({value, testId = "document-auto-repair-status", onSelect}: {
  value: DocumentAutoRepair; testId?: string; onSelect?: (revision: string) => void;
}) {
  const {t} = useTranslation();
  const revision = value.repaired_candidate_parse_revision;
  let reason = "";
  if (value.reason === "vision_model_unavailable") reason = t("subjectWorkbench.autoRepairNoModel");
  else if (value.reason === "original_page_renderer_unavailable") reason = t("subjectWorkbench.autoRepairNoRenderer");
  else if (/exhausted/.test(value.reason)) reason = t("subjectWorkbench.processingBudgetExhausted");
  else if (["failed", "completed_partial"].includes(value.status) && value.reason) reason = t("subjectWorkbench.autoRepairRetryHint");
  return <div className="mt-1 rounded bg-[var(--muted)] px-2 py-1 text-xs" data-testid={testId} data-state={value.status}>
    {t("subjectWorkbench.documentAutoRepairStatus", {status: t(STATES[value.status] ?? "subjectWorkbench.autoRepairPending"),
      count: value.target_count, succeeded: value.succeeded, failed: value.failed, unprocessed: value.unprocessed})}
    {value.recovery_reason && <p>{t("pairReview.recovery_" + value.recovery_reason, {defaultValue:t("pairReview.continueHint")})}</p>}
    {!!value.diagnostics?.length && <details><summary>{t("pairReview.repairDetails")}</summary>
      {value.diagnostics.map((d,i)=><p key={d.material_id+":"+i}>{d.filename || d.material_id} · {d.detail || d.targets.map(row=>
        t("pairReview.pageIssue",{page:row.page??"?",reason:t("pairReview."+row.reason,{defaultValue:row.reason})})).join(", ")}</p>)}
    </details>}
    {reason && <span> · {reason}</span>}
    {revision && onSelect && <button type="button" className="ml-2 underline" onClick={() => onSelect(revision)} data-testid="auto-repair-open-candidate">
      {t("subjectWorkbench.autoRepairOpenCandidate")}
    </button>}
  </div>;
}
