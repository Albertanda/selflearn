"use client";

import { useEffect, useState } from "react";
import { Coins } from "lucide-react";
import { useTranslation } from "react-i18next";

import SubjectDialog from "@/components/subjects/SubjectDialog";
import {
  SubjectWorkbenchClient,
  type BudgetDefault,
  type BudgetSettings,
} from "@/lib/subject-workbench";

import BudgetEditor, {
  BudgetDraft,
  DEFAULT_LEARNING_DRAFT,
  DEFAULT_RETRIEVAL_DRAFT,
  budgetDefaultPayload,
  draftFromDefault,
} from "./BudgetEditor";

type Props = {
  open: boolean;
  onClose: () => void;
  client: SubjectWorkbenchClient;
  onSaved: (settings: BudgetSettings) => void;
};

export default function BudgetSettingsDialog({ open, onClose, client, onSaved }: Props) {
  const { t } = useTranslation();
  const [settings, setSettings] = useState<BudgetSettings | null>(null);
  const [learning, setLearning] = useState<BudgetDraft>(DEFAULT_LEARNING_DRAFT);
  const [retrieval, setRetrieval] = useState<BudgetDraft>(DEFAULT_RETRIEVAL_DRAFT);
  const [loading, setLoading] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");

  useEffect(() => {
    if (!open) return;
    let cancelled = false;
    setLoading(true);
    setError("");
    setNotice("");
    void client.getBudgetSettings()
      .then(next => {
        if (cancelled) return;
        setSettings(next);
        setLearning(draftFromDefault(next.learning_index, DEFAULT_LEARNING_DRAFT));
        setRetrieval(draftFromDefault(next.retrieval_index, DEFAULT_RETRIEVAL_DRAFT));
      })
      .catch(failure => {
        if (!cancelled) setError(failure instanceof Error ? failure.message : t("subjectWorkbench.budgetLoadFailed"));
      })
      .finally(() => {
        if (!cancelled) setLoading(false);
      });
    return () => { cancelled = true; };
  }, [client, open, t]);

  async function save() {
    if (!settings) return;
    setBusy(true);
    setError("");
    setNotice("");
    try {
      const result = await client.updateBudgetSettings({
        expectedRevision: settings.revision,
        learningIndex: budgetDefaultPayload(learning) as Partial<BudgetDefault>,
        retrievalIndex: budgetDefaultPayload(retrieval) as Partial<BudgetDefault>,
      });
      setSettings(result.settings);
      setLearning(draftFromDefault(result.settings.learning_index, DEFAULT_LEARNING_DRAFT));
      setRetrieval(draftFromDefault(result.settings.retrieval_index, DEFAULT_RETRIEVAL_DRAFT));
      setNotice(t("subjectWorkbench.budgetSaved"));
      onSaved(result.settings);
    } catch (failure) {
      setError(failure instanceof Error ? failure.message : t("subjectWorkbench.budgetSaveFailed"));
    } finally {
      setBusy(false);
    }
  }

  return (
    <SubjectDialog
      open={open}
      onClose={onClose}
      title={t("subjectWorkbench.budgetSettingsTitle")}
      subtitle={t("subjectWorkbench.budgetSettingsHint")}
      width="md"
      testId="budget-settings-dialog"
      closeTestId="budget-settings-close"
      footer={(
        <div className="flex flex-wrap items-center justify-end gap-2">
          <button
            type="button" onClick={onClose}
            className="rounded-md border border-[var(--border)] px-3 py-1.5 text-sm"
            data-testid="budget-settings-cancel"
          >
            {t("subjectWorkbench.cancel")}
          </button>
          <button
            type="button" onClick={() => void save()}
            disabled={busy || loading || !settings}
            className="rounded-md bg-[var(--primary)] px-3 py-1.5 text-sm text-[var(--primary-foreground)] disabled:opacity-50"
            data-testid="budget-settings-save"
          >
            {busy ? t("subjectWorkbench.saving") : t("subjectWorkbench.budgetSave")}
          </button>
        </div>
      )}
    >
      <div className="space-y-4 p-4" data-testid="budget-settings-form">
        <div className="flex items-center gap-2 text-sm font-medium">
          <Coins size={15} aria-hidden />
          {t("subjectWorkbench.budgetSettingsTitle")}
        </div>
        {loading && <div className="text-xs opacity-60">{t("subjectWorkbench.loading")}</div>}
        <section className="rounded-lg border border-[var(--border)] p-3">
          <h3 className="text-xs font-medium">{t("subjectWorkbench.budgetLearningDefault")}</h3>
          <p className="mt-0.5 text-[10px] opacity-60">{t("subjectWorkbench.budgetLearningHint")}</p>
          <div className="mt-2">
            <BudgetEditor value={learning} onChange={setLearning} disabled={busy} testIdPrefix="default-learning" />
          </div>
        </section>
        <section className="rounded-lg border border-[var(--border)] p-3">
          <h3 className="text-xs font-medium">{t("subjectWorkbench.budgetRetrievalDefault")}</h3>
          <p className="mt-0.5 text-[10px] opacity-60">{t("subjectWorkbench.budgetRetrievalHint")}</p>
          <div className="mt-2">
            <BudgetEditor value={retrieval} onChange={setRetrieval} disabled={busy} testIdPrefix="default-retrieval" />
          </div>
        </section>
        {error && <div role="alert" className="text-xs text-red-700 dark:text-red-300" data-testid="budget-settings-error">{error}</div>}
        {notice && <div className="text-xs text-emerald-700 dark:text-emerald-300" data-testid="budget-settings-notice">{notice}</div>}
      </div>
    </SubjectDialog>
  );
}
