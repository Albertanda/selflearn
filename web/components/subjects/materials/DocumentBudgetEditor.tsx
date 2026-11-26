"use client";

import { useTranslation } from "react-i18next";

import BudgetEditor, {type BudgetDraft} from "@/components/subjects/learning/BudgetEditor";

export type DocumentBudgetDefault = {
  targetCount: number | null;
  maxSingleOutput: number;
  inputTokensPerCall?: number;
};

export function documentDefaultBudget(
  targetCount: number | null,
  maxSingleOutput: number,
  inputTokensPerCall = 4096,
): BudgetDraft {
  const count = targetCount && targetCount > 0 ? targetCount : 1;
  const perCall = Math.max(1, Math.floor(maxSingleOutput));
  return {
    mode: "limited",
    max_wire_calls: count * 2,
    max_input_tokens: count * 2 * Math.max(1, Math.floor(inputTokensPerCall)),
    max_output_tokens: count * 2 * perCall,
    max_single_output: perCall,
    max_concurrency: 2,
    deadline_seconds: 86_400,
  };
}

export default function DocumentBudgetEditor({
  testId,
  targetCount,
  maxSingleOutput,
  inputTokensPerCall = 4096,
  value,
  onChange,
  onReset,
  disabled = false,
}: {
  testId: string;
  targetCount: number | null;
  maxSingleOutput: number;
  inputTokensPerCall?: number;
  value: BudgetDraft | null;
  onChange: (next: BudgetDraft) => void;
  onReset: () => void;
  disabled?: boolean;
}) {
  const {t} = useTranslation();
  const fallback = documentDefaultBudget(targetCount, maxSingleOutput, inputTokensPerCall);
  const effective = value ?? fallback;
  const handleChange = (next: BudgetDraft) => {
    if (next.mode === "unlimited" && effective.mode === "limited") {
      onChange({...next, deadline_seconds: effective.deadline_seconds});
      return;
    }
    if (next.mode === "limited" && effective.mode === "unlimited") {
      if (!targetCount) {
        onReset();
        return;
      }
      onChange({...next, max_wire_calls: fallback.max_wire_calls, max_input_tokens: fallback.max_input_tokens,
        max_output_tokens: (fallback.max_wire_calls ?? 2) * next.max_single_output});
      return;
    }
    if (next.max_wire_calls && effective.max_wire_calls && next.max_wire_calls !== effective.max_wire_calls) {
      onChange({...next,
        max_input_tokens: effective.max_input_tokens === effective.max_wire_calls * inputTokensPerCall
          ? next.max_wire_calls * inputTokensPerCall : next.max_input_tokens,
        max_output_tokens: effective.max_output_tokens === effective.max_wire_calls * effective.max_single_output
          ? next.max_wire_calls * effective.max_single_output : next.max_output_tokens,
      });
      return;
    }
    onChange(next);
  };
  const summary = value || (targetCount && targetCount > 0)
    ? t("subjectWorkbench.documentBudgetSummaryKnown", {
      calls: effective.max_wire_calls ?? "∞",
      targets: targetCount ?? "?",
      single: effective.max_single_output,
    })
    : t("subjectWorkbench.documentBudgetSummaryPending", {
      single: effective.max_single_output,
    });
  return (
    <details className="mt-2 rounded border p-2" data-testid={testId}>
      <summary className="cursor-pointer text-xs font-medium" data-testid={`${testId}-summary`}>
        {t("subjectWorkbench.documentBudgetTitle")} · {summary}
      </summary>
      <p className="mt-2 text-[11px] opacity-75" data-testid={`${testId}-source`}>{t("subjectWorkbench.documentBudgetSourceIndependent")}</p>
      <p className="mt-1 text-[11px] opacity-75" data-testid={`${testId}-default`}>
        {t(!value && !targetCount ? "subjectWorkbench.documentBudgetPendingHint" : "subjectWorkbench.documentBudgetDefault")}
      </p>
      <div className="mt-2" data-testid={`${testId}-fields`}>
        <BudgetEditor testIdPrefix={testId === "document-auto-budget" ? "auto-repair" : testId === "document-visual-budget-editor" ? "visual" : testId === "document-batch-budget" ? "batch" : "page-ocr"} pendingPlaceholder={!value && !targetCount ? t("subjectWorkbench.documentBudgetPendingValue") : undefined}
          value={effective} onChange={handleChange} disabled={disabled} />
      </div>
      <button type="button" onClick={onReset} disabled={disabled || value === null}
        className="mt-2 rounded border px-2 py-1 text-[11px] disabled:opacity-50" data-testid={`${testId}-reset`}>
        {t("subjectWorkbench.documentBudgetRestore")}
      </button>
      <p className="mt-1 text-[10px] opacity-60">{t("subjectWorkbench.documentBudgetHint")}</p>
    </details>
  );
}
