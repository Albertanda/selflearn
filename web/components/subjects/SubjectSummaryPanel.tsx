"use client";

import { useEffect, useRef } from "react";
import { useTranslation } from "react-i18next";

import Button from "@/components/ui/Button";
import type { SummarySection } from "@/lib/subject-ui-navigation";

export type SubjectProfile = {
  explanation_style: string;
  goals: string;
};

export default function SubjectSummaryPanel({
  profile,
  term,
  section,
  busy,
  dirty,
  onChange,
  onSave,
  onReview,
}: {
  profile: SubjectProfile;
  term: string;
  section: SummarySection;
  busy: boolean;
  dirty: boolean;
  onChange: (profile: SubjectProfile) => void;
  onSave: () => void;
  onReview: (format: "pdf" | "docx") => void;
}) {
  const { t } = useTranslation();
  const profileRef = useRef<HTMLElement | null>(null);
  const reviewRef = useRef<HTMLElement | null>(null);

  useEffect(() => {
    const target = section === "review" ? reviewRef.current : profileRef.current;
    target?.scrollIntoView({ block: "start" });
  }, [section]);

  return (
    <div className="mt-4 grid gap-4 lg:grid-cols-2" data-testid="subject-summary-panel">
      <section
        ref={profileRef}
        className={`rounded-xl border bg-[var(--card)] p-4 text-[var(--card-foreground)] ${section === "profile" ? "border-[var(--primary)] ring-1 ring-[var(--primary)]" : "border-[var(--border)]"}`}
        data-testid="subject-summary-profile"
      >
        <div className="flex flex-wrap items-center gap-2">
          <h2 className="text-sm font-semibold">{t("subjectUi.profileTitle")}</h2>
          {dirty && (
            <span className="rounded-full bg-amber-500/15 px-2 py-0.5 text-[11px] text-amber-700 dark:text-amber-300" data-testid="subject-profile-dirty">
              {t("subjectUi.unsaved")}
            </span>
          )}
        </div>
        <p className="mt-1 text-xs text-[var(--muted-foreground)]">{t("subjectUi.profileHint")}</p>
        <label className="mt-3 block text-xs">
          <span className="mb-1 block text-[var(--muted-foreground)]">{t("subjectUi.profileStyle")}</span>
          <select
            value={profile.explanation_style}
            onChange={event => onChange({ ...profile, explanation_style: event.target.value })}
            className="w-full rounded-lg border border-[var(--border)] bg-transparent px-3 py-1.5 text-sm"
            data-testid="subject-profile-style"
          >
            <option value="examples">{t("subjectUi.profileStyleExamples")}</option>
            <option value="theory">{t("subjectUi.profileStyleTheory")}</option>
            <option value="balanced">{t("subjectUi.profileStyleBalanced")}</option>
          </select>
        </label>
        <label className="mt-3 block text-xs">
          <span className="mb-1 block text-[var(--muted-foreground)]">{t("subjectUi.profileGoals")}</span>
          <textarea
            value={profile.goals}
            onChange={event => onChange({ ...profile, goals: event.target.value })}
            className="w-full rounded-lg border border-[var(--border)] bg-transparent px-3 py-1.5 text-sm"
            rows={4}
            data-testid="subject-profile-goals"
          />
        </label>
        <Button
          type="button"
          size="sm"
          className="mt-3"
          loading={busy}
          onClick={onSave}
          data-testid="subject-save-profile"
        >
          {t("subjectUi.saveProfile")}
        </Button>
      </section>

      <section
        ref={reviewRef}
        className={`rounded-xl border bg-[var(--card)] p-4 text-[var(--card-foreground)] ${section === "review" ? "border-[var(--primary)] ring-1 ring-[var(--primary)]" : "border-[var(--border)]"}`}
        data-testid="subject-summary-review"
      >
        <h2 className="text-sm font-semibold">{t("subjectUi.reviewTitle")}</h2>
        <p className="mt-1 text-xs text-[var(--muted-foreground)]">
          {t("subjectUi.reviewHint", { term: term || t("subjectUi.termUnspecified") })}
        </p>
        <div className="mt-3 flex flex-wrap gap-2">
          <Button
            type="button"
            size="sm"
            loading={busy}
            onClick={() => onReview("pdf")}
            data-testid="subject-review-pdf"
          >
            {t("subjectUi.reviewPdf")}
          </Button>
          <Button
            type="button"
            size="sm"
            variant="secondary"
            loading={busy}
            onClick={() => onReview("docx")}
            data-testid="subject-review-docx"
          >
            {t("subjectUi.reviewDocx")}
          </Button>
        </div>
      </section>
    </div>
  );
}
