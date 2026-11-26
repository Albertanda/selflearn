"use client";

import { CheckSquare, FolderPlus, ShieldAlert, Sparkles } from "lucide-react";
import { useState } from "react";
import { useTranslation } from "react-i18next";

import SubjectDialog from "@/components/subjects/SubjectDialog";
import BudgetEditor, {
  BudgetDraft,
  DEFAULT_LEARNING_DRAFT,
  budgetPayload,
  draftFromDefault,
} from "@/components/subjects/learning/BudgetEditor";
import {
  JobView,
  MATERIAL_KIND_LABEL_KEYS,
  MaterialItemView,
  MaterialView,
  StudyStatus,
  type BudgetDefault,
} from "@/lib/subject-workbench";

type Props = {
  open: boolean;
  onClose: () => void;
  status: StudyStatus | null;
  eligible: MaterialView[];
  items: MaterialItemView[];
  selectedIds: string[];
  allowQualityReview: boolean;
  busy: string;
  latest: JobView | null;
  error: string;
  defaultBudget?: BudgetDefault | null;
  onToggleMaterial: (materialId: string) => void;
  onSelectAll: () => void;
  onClear: () => void;
  onAddProject: (memberIds: string[]) => void;
  onQualityChange: (allowed: boolean) => void;
  onSubmit: (budget?: Record<string, unknown>) => void;
};

export default function StudyBuildDialog({
  open,
  onClose,
  status,
  eligible,
  items,
  selectedIds,
  allowQualityReview,
  busy,
  latest,
  error,
  defaultBudget = null,
  onToggleMaterial,
  onSelectAll,
  onClear,
  onAddProject,
  onQualityChange,
  onSubmit,
}: Props) {
  const { t } = useTranslation();
  const [budget, setBudget] = useState<BudgetDraft>(() => draftFromDefault(defaultBudget, DEFAULT_LEARNING_DRAFT));
  const active = Boolean(latest && ["queued", "running"].includes(latest.status));
  const selectableItems = items
    .map(item => ({
      ...item,
      usable: item.members
        .map(member => member.material_id)
        .filter(id => eligible.some(material => material.material_id === id)),
    }))
    .filter(item => item.usable.length > 0);

  return (
    <SubjectDialog
      open={open}
      onClose={onClose}
      title={t("subjectWorkbench.studyBuildDialogTitle")}
      subtitle={t("subjectWorkbench.studyBuildDialogHint")}
      width="wide"
      testId="study-build-dialog"
      closeTestId="study-build-close"
      footer={(
        <div className="flex flex-wrap items-center justify-end gap-2">
          <button
            type="button"
            onClick={onClose}
            className="rounded-md border border-[var(--border)] px-3 py-1.5 text-sm hover:bg-[var(--muted)] focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--ring)]"
            data-testid="study-build-cancel"
          >
            {t("subjectWorkbench.cancel")}
          </button>
          <button
            type="button"
            onClick={() => onSubmit(budgetPayload(budget))}
            disabled={Boolean(busy) || selectedIds.length === 0 || active}
            className="inline-flex items-center gap-2 rounded-md bg-[var(--primary)] px-4 py-1.5 text-sm text-[var(--primary-foreground)] disabled:opacity-50 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--ring)]"
            data-testid="build-study-index"
          >
            <Sparkles size={15} aria-hidden />
            {busy === "build" ? t("subjectWorkbench.studyBuilding") : t("subjectWorkbench.studyBuild")}
          </button>
        </div>
      )}
    >
      <div className="space-y-4 p-4" data-testid="study-build-form">
        <section>
          <div className="flex flex-wrap items-center gap-2 text-xs">
            <span className="font-medium">{t("subjectWorkbench.studyBuildScope")}</span>
            <span className="text-[var(--muted-foreground)]">
              {t("subjectWorkbench.studySelected", { selected: selectedIds.length, total: eligible.length })}
            </span>
            <button
              type="button"
              onClick={onSelectAll}
              className="inline-flex items-center gap-1 rounded border border-[var(--border)] px-2 py-0.5 hover:bg-[var(--muted)]"
              data-testid="study-select-all"
            >
              <CheckSquare size={12} aria-hidden />
              {t("subjectWorkbench.studySelectAll")}
            </button>
            <button
              type="button"
              onClick={onClear}
              className="rounded border border-[var(--border)] px-2 py-0.5 hover:bg-[var(--muted)]"
              data-testid="study-clear-selection"
            >
              {t("subjectWorkbench.studyClear")}
            </button>
          </div>

          {selectableItems.length > 0 && (
            <div className="mt-3 flex flex-wrap items-center gap-1.5 text-[11px]" data-testid="study-project-selector">
              <span className="mr-1 inline-flex items-center gap-1 text-[var(--muted-foreground)]">
                <FolderPlus size={12} aria-hidden />
                {t("subjectWorkbench.studyProjectScope")}
              </span>
              {selectableItems.map(item => (
                <button
                  key={item.item_id}
                  type="button"
                  onClick={() => onAddProject(item.usable)}
                  className="rounded-full border border-[var(--border)] bg-[var(--secondary)] px-2.5 py-1 text-[var(--secondary-foreground)] hover:bg-[var(--muted)] focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--ring)]"
                  data-testid="study-project-add"
                  data-item-id={item.item_id}
                >
                  {item.title} · {t("subjectWorkbench.projectMemberCount", {count: item.usable.length})}
                </button>
              ))}
            </div>
          )}

          <div className="mt-3 grid gap-1.5 md:grid-cols-2">
            {eligible.map(material => (
              <label
                key={material.material_id}
                className="flex min-w-0 items-center gap-2 rounded-lg border border-[var(--border)] bg-[var(--card)] px-2.5 py-2 text-xs"
              >
                <input
                  type="checkbox"
                  checked={selectedIds.includes(material.material_id)}
                  onChange={() => onToggleMaterial(material.material_id)}
                  data-testid="study-material-checkbox"
                />
                <span className="min-w-0 flex-1 truncate" title={material.filename}>{material.filename}</span>
                <span className="text-[10px] text-[var(--muted-foreground)]">{t(MATERIAL_KIND_LABEL_KEYS[material.kind])}</span>
              </label>
            ))}
            {eligible.length === 0 && (
              <div className="text-xs text-[var(--muted-foreground)]" data-testid="study-no-materials">
                {t("subjectWorkbench.studyNoMaterials")}
              </div>
            )}
          </div>
        </section>

        {status?.preparation_limits && (
          <p className="rounded-lg bg-[var(--muted)] px-3 py-2 text-[11px] text-[var(--muted-foreground)]" data-testid="study-source-budget">
            {t("subjectWorkbench.studyPreparationBeforeBudget", {
              materials: selectedIds.length,
              maxMaterials: status.preparation_limits.max_materials,
              tokens: status.preparation_limits.max_ocr_tokens_per_image,
              budget: status.preparation_limits.max_ocr_output_budget,
            })}
          </p>
        )}

        <section className="space-y-1 text-[11px] text-[var(--muted-foreground)]" data-testid="study-budget-hint">
          <div>{t("subjectWorkbench.studyBudgetHint", {
            calls: defaultBudget?.max_wire_calls ?? 128,
            tokens: defaultBudget?.max_output_tokens ?? 524288,
            perWindow: defaultBudget?.max_single_output ?? 4096,
          })}</div>
          {status?.build_estimate && (
            <div>
              {t("subjectWorkbench.studyLastEstimate", {
                materials: status.build_estimate.material_count,
                windows: status.build_estimate.window_count,
                budget: status.build_estimate.output_budget,
              })}
            </div>
          )}
          <details className="mt-2 rounded border border-[var(--border)] bg-[var(--background)]/40 p-2" data-testid="study-budget-advanced">
            <summary className="cursor-pointer text-[11px]">{t("subjectWorkbench.studyAdvancedBudget")}</summary>
            <div className="mt-2">
              <BudgetEditor value={budget} onChange={setBudget} disabled={Boolean(busy)} testIdPrefix="study" />
            </div>
            <p className="mt-1 text-[10px]">{t("subjectWorkbench.studyAdvancedBudgetHint")}</p>
          </details>
        </section>

        <label
          className="flex items-start gap-2 rounded-lg border border-amber-300/60 bg-amber-500/10 p-3 text-[11px] text-amber-900 dark:text-amber-200"
          data-testid="study-quality-authorization"
        >
          <ShieldAlert size={15} className="mt-0.5 shrink-0" aria-hidden />
          <span className="flex items-center gap-2">
            <input
              type="checkbox"
              checked={allowQualityReview}
              onChange={event => onQualityChange(event.target.checked)}
            />
            {t("subjectWorkbench.studyQualityAuthorization")}
          </span>
        </label>

        {error && <div className="rounded-lg border border-red-300/60 bg-red-500/10 px-2.5 py-2 text-xs text-red-700 dark:text-red-300" role="alert" data-testid="study-build-error">{error}</div>}

        {latest && (
          <div className="text-xs text-[var(--muted-foreground)]" data-testid="study-build-latest">
            {t("subjectWorkbench.studyJobStatus", {status: t(`subjectWorkbench.studyValue.${latest.status}`)})}
          </div>
        )}
      </div>
    </SubjectDialog>
  );
}
