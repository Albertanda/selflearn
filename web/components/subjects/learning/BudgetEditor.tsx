"use client";

import { useTranslation } from "react-i18next";

import type { Budget, BudgetDefault } from "@/lib/subject-workbench";

export type BudgetDraft = {
  mode: "limited" | "unlimited";
  max_wire_calls: number | null;
  max_input_tokens: number | null;
  max_output_tokens: number | null;
  max_single_output: number;
  max_concurrency: number;
  deadline_seconds: number | null;
};

export const DEFAULT_LEARNING_DRAFT: BudgetDraft = {
  mode: "limited",
  max_wire_calls: 128,
  max_input_tokens: 8_000_000,
  max_output_tokens: 524_288,
  max_single_output: 4096,
  max_concurrency: 2,
  deadline_seconds: 86_400,
};

export const DEFAULT_RETRIEVAL_DRAFT: BudgetDraft = {
  mode: "limited",
  max_wire_calls: 256,
  max_input_tokens: 16_000_000,
  max_output_tokens: 1_048_576,
  max_single_output: 16_384,
  max_concurrency: 1,
  deadline_seconds: 86_400,
};

export function draftFromDefault(value: BudgetDefault | null | undefined, fallback: BudgetDraft): BudgetDraft {
  if (!value) return {...fallback};
  return {
    mode: value.mode,
    max_wire_calls: value.max_wire_calls,
    max_input_tokens: value.max_input_tokens,
    max_output_tokens: value.max_output_tokens,
    max_single_output: value.max_single_output,
    max_concurrency: value.max_concurrency,
    deadline_seconds: value.deadline_seconds,
  };
}

export function draftFromBudget(value: Budget | null | undefined, fallback: BudgetDraft): BudgetDraft {
  if (!value) return {...fallback};
  const unlimited = value.mode === "unlimited";
  let deadlineSeconds = fallback.deadline_seconds;
  if (value.deadline_at) {
    const remaining = Math.floor((new Date(value.deadline_at).getTime() - Date.now()) / 1000);
    if (Number.isFinite(remaining) && remaining > 1) deadlineSeconds = remaining;
  }
  return {
    mode: unlimited ? "unlimited" : "limited",
    max_wire_calls: value.max_wire_calls,
    max_input_tokens: value.max_input_tokens,
    max_output_tokens: value.max_output_tokens,
    max_single_output: value.max_single_output,
    max_concurrency: value.max_concurrency,
    deadline_seconds: unlimited && !value.deadline_at ? null : deadlineSeconds,
  };
}

/** Runtime job snapshot: relative deadline is materialized by the server. */
export function budgetPayload(value: BudgetDraft): Record<string, unknown> {
  if (value.mode === "unlimited") {
    return {
      version: 2,
      mode: "unlimited",
      max_wire_calls: null,
      max_input_tokens: null,
      max_output_tokens: null,
      max_single_output: value.max_single_output,
      max_concurrency: value.max_concurrency,
      ...(value.deadline_seconds === null ? {deadline_at: null} : {deadline_seconds: value.deadline_seconds}),
    };
  }
  return {
    version: 2,
    mode: "limited",
    max_wire_calls: value.max_wire_calls,
    max_input_tokens: value.max_input_tokens,
    max_output_tokens: value.max_output_tokens,
    max_single_output: value.max_single_output,
    max_concurrency: value.max_concurrency,
    deadline_seconds: value.deadline_seconds ?? 86_400,
  };
}

/** Subject default: relative deadline only, never an absolute date. */
export function budgetDefaultPayload(value: BudgetDraft): BudgetDefault {
  if (value.mode === "unlimited") {
    return {
      version: 2,
      mode: "unlimited",
      max_wire_calls: null,
      max_input_tokens: null,
      max_output_tokens: null,
      max_single_output: value.max_single_output,
      max_concurrency: value.max_concurrency,
      deadline_seconds: value.deadline_seconds,
    };
  }
  return {
    version: 2,
    mode: "limited",
    max_wire_calls: value.max_wire_calls,
    max_input_tokens: value.max_input_tokens,
    max_output_tokens: value.max_output_tokens,
    max_single_output: value.max_single_output,
    max_concurrency: value.max_concurrency,
    deadline_seconds: value.deadline_seconds ?? 86_400,
  };
}

function positive(value: string): number {
  const number = Number(value);
  return Number.isFinite(number) && number > 0 ? Math.floor(number) : 0;
}

export default function BudgetEditor({
  value,
  onChange,
  disabled = false,
  testIdPrefix = "budget",
  pendingPlaceholder,
}: {
  value: BudgetDraft;
  onChange: (next: BudgetDraft) => void;
  disabled?: boolean;
  testIdPrefix?: string;
  pendingPlaceholder?: string;
}) {
  const { t } = useTranslation();
  const update = (patch: Partial<BudgetDraft>) => onChange({...value, ...patch});
  const unlimited = value.mode === "unlimited";
  const finite = value.max_wire_calls !== null && value.max_input_tokens !== null
    && value.max_output_tokens !== null;
  return (
    <div className="space-y-2" data-testid={`${testIdPrefix}-editor`} data-mode={value.mode}>
      <label className="flex items-center gap-2 text-xs">
        <input
          type="checkbox"
          checked={unlimited}
          disabled={disabled}
          onChange={event => update({
            mode: event.target.checked ? "unlimited" : "limited",
            max_wire_calls: event.target.checked ? null : (value.max_wire_calls ?? 128),
            max_input_tokens: event.target.checked ? null : (value.max_input_tokens ?? 8_000_000),
            max_output_tokens: event.target.checked ? null : (value.max_output_tokens ?? 524_288),
            deadline_seconds: event.target.checked ? null : (value.deadline_seconds ?? 86_400),
          })}
          data-testid={`${testIdPrefix}-unlimited`}
        />
        {t("subjectWorkbench.budgetUnlimited")}
      </label>
      {unlimited ? (
        <div className="rounded bg-[var(--muted)] px-2 py-1 text-[11px] text-[var(--muted-foreground)]" data-testid={`${testIdPrefix}-unlimited-note`}>
          {t("subjectWorkbench.budgetUnlimitedHint")}
        </div>
      ) : (
        <div className="grid gap-2 sm:grid-cols-2">
          <label className="flex items-center justify-between gap-2 text-[11px]">
            {t("subjectWorkbench.budgetCalls")}
            <input
              type="number" min={1} disabled={disabled}
              placeholder={pendingPlaceholder}
              value={pendingPlaceholder ? "" : value.max_wire_calls ?? 128}
              onChange={event => update({max_wire_calls: Math.max(1, positive(event.target.value))})}
              className="w-28 rounded border border-[var(--border)] bg-[var(--background)] px-1 py-0.5"
              data-testid={testIdPrefix === "study" ? "study-max-calls" : `${testIdPrefix}-calls`}
            />
          </label>
          <label className="flex items-center justify-between gap-2 text-[11px]">
            {t("subjectWorkbench.budgetConcurrency")}
            <input
              type="number" min={1} max={4} disabled={disabled || Boolean(pendingPlaceholder)}
              value={value.max_concurrency}
              onChange={event => update({max_concurrency: Math.min(4, Math.max(1, positive(event.target.value)))})}
              className="w-20 rounded border border-[var(--border)] bg-[var(--background)] px-1 py-0.5"
              data-testid={`${testIdPrefix}-concurrency`}
            />
          </label>
          <label className="flex items-center justify-between gap-2 text-[11px]">
            {t("subjectWorkbench.budgetInput")}
            <input
              type="number" min={1} disabled={disabled || Boolean(pendingPlaceholder)}
              placeholder={pendingPlaceholder}
              value={pendingPlaceholder ? "" : value.max_input_tokens ?? 8_000_000}
              onChange={event => update({max_input_tokens: Math.max(1, positive(event.target.value))})}
              className="w-32 rounded border border-[var(--border)] bg-[var(--background)] px-1 py-0.5"
              data-testid={`${testIdPrefix}-input`}
            />
          </label>
          <label className="flex items-center justify-between gap-2 text-[11px]">
            {t("subjectWorkbench.budgetOutput")}
            <input
              type="number" min={1} disabled={disabled || Boolean(pendingPlaceholder)}
              placeholder={pendingPlaceholder}
              value={pendingPlaceholder ? "" : value.max_output_tokens ?? 524_288}
              onChange={event => update({max_output_tokens: Math.max(1, positive(event.target.value))})}
              className="w-32 rounded border border-[var(--border)] bg-[var(--background)] px-1 py-0.5"
              data-testid={`${testIdPrefix}-output`}
            />
          </label>
          <label className="flex items-center justify-between gap-2 text-[11px]">
            {t("subjectWorkbench.budgetSingleOutput")}
            <input
              type="number" min={1} disabled={disabled || Boolean(pendingPlaceholder)}
              value={value.max_single_output}
              onChange={event => update({max_single_output: Math.max(1, positive(event.target.value))})}
              className="w-28 rounded border border-[var(--border)] bg-[var(--background)] px-1 py-0.5"
              data-testid={`${testIdPrefix}-single-output`}
            />
          </label>
          <label className="flex items-center justify-between gap-2 text-[11px]">
            {t("subjectWorkbench.budgetDeadlineSeconds")}
            <input
              type="number" min={1} disabled={disabled || Boolean(pendingPlaceholder)}
              value={value.deadline_seconds ?? 86_400}
              onChange={event => update({deadline_seconds: Math.max(1, positive(event.target.value))})}
              className="w-28 rounded border border-[var(--border)] bg-[var(--background)] px-1 py-0.5"
              data-testid={`${testIdPrefix}-deadline`}
            />
          </label>
        </div>
      )}
      {unlimited && (
        <div className="grid gap-2 sm:grid-cols-2">
          <label className="flex items-center justify-between gap-2 text-[11px]">
            {t("subjectWorkbench.budgetSingleOutput")}
            <input type="number" min={1} disabled={disabled}
              value={value.max_single_output}
              onChange={event => update({max_single_output: Math.max(1, positive(event.target.value))})}
              className="w-28 rounded border border-[var(--border)] bg-[var(--background)] px-1 py-0.5"
              data-testid={`${testIdPrefix}-single-output`} />
          </label>
          <label className="flex items-center justify-between gap-2 text-[11px]">
            {t("subjectWorkbench.budgetConcurrency")}
            <input type="number" min={1} max={4} disabled={disabled}
              value={value.max_concurrency}
              onChange={event => update({max_concurrency: Math.min(4, Math.max(1, positive(event.target.value)))})}
              className="w-20 rounded border border-[var(--border)] bg-[var(--background)] px-1 py-0.5"
              data-testid={`${testIdPrefix}-concurrency`} />
          </label>
        <label className="flex items-center justify-between gap-2 text-[11px]">
          {t("subjectWorkbench.budgetOptionalDeadline")}
          <input type="number" min={1} disabled={disabled}
            value={value.deadline_seconds ?? ""}
            onChange={event => update({deadline_seconds: event.target.value === "" ? null : Math.max(1, positive(event.target.value))})}
            className="w-28 rounded border border-[var(--border)] bg-[var(--background)] px-1 py-0.5"
            data-testid={`${testIdPrefix}-deadline`} />
        </label>
        </div>
      )}
      {!unlimited && !finite && (
        <div className="text-[11px] text-red-700 dark:text-red-300" role="alert">
          {t("subjectWorkbench.budgetInvalid")}
        </div>
      )}
    </div>
  );
}
