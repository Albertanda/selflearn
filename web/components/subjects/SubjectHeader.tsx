"use client";

import { ArrowLeft, Download, Info } from "lucide-react";
import { useTranslation } from "react-i18next";

import Button from "@/components/ui/Button";

export default function SubjectHeader({
  subjectId,
  subjectName,
  term,
  busy,
  exportNote,
  onBack,
  onExport,
}: {
  subjectId: string;
  subjectName: string;
  term: string;
  busy: boolean;
  exportNote: string;
  onBack: () => void;
  onExport: () => void;
}) {
  const { t } = useTranslation();
  return (
    <header className="flex flex-col gap-2 sm:flex-row sm:flex-wrap sm:items-start sm:gap-3" data-testid="subject-header">
      <button
        type="button"
        onClick={onBack}
        className="inline-flex self-start items-center gap-1 rounded-lg px-2 py-1 text-sm text-[var(--muted-foreground)] hover:bg-[var(--muted)] hover:text-[var(--foreground)]"
        data-testid="subject-back"
      >
        <ArrowLeft className="h-4 w-4" aria-hidden="true" />
        {t("subjectUi.backToSubjects")}
      </button>
      <div className="min-w-0 w-full sm:flex-1">
        <div className="flex flex-wrap items-baseline gap-x-3 gap-y-1">
          <h1 className="truncate text-xl font-semibold text-[var(--foreground)]" data-testid="subject-title">
            {subjectName || subjectId}
          </h1>
          {term && (
            <span className="rounded-full bg-[var(--secondary)] px-2 py-0.5 text-xs text-[var(--secondary-foreground)]" data-testid="subject-term">
              {term}
            </span>
          )}
        </div>
        <div className="mt-0.5 truncate text-xs text-[var(--muted-foreground)]">{subjectId}</div>
      </div>
      <div className="flex max-w-full flex-col items-start gap-1 sm:ml-auto sm:items-end">
        <Button
          type="button"
          size="sm"
          variant="secondary"
          icon={<Download className="h-4 w-4" aria-hidden="true" />}
          loading={busy}
          onClick={onExport}
          data-testid="subject-export"
        >
          {t("subjectUi.exportSubject")}
        </Button>
        <details className="max-w-[20rem] text-[11px] text-[var(--muted-foreground)]">
          <summary className="inline-flex cursor-pointer items-center gap-1" data-testid="subject-export-note">
            <Info className="h-3 w-3" aria-hidden="true" />
            {t("subjectUi.exportScopeLabel")}
          </summary>
          <p className="mt-1 leading-relaxed">{exportNote}</p>
        </details>
      </div>
    </header>
  );
}
