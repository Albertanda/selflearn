"use client";

import { useState } from "react";
import { ChevronDown, MoreHorizontal } from "lucide-react";
import { useTranslation } from "react-i18next";

import SubjectTextRenderer from "@/components/subjects/SubjectTextRenderer";
import DropdownMenu from "@/components/ui/DropdownMenu";
import WrongBookQuestionLink from "@/components/subjects/wrongbook/WrongBookQuestionLink";

export type WrongEntry = {
  id: string;
  kp: string;
  question: string;
  answer: string;
  status: string;
  mastery: number | null;
  attempts: { correct: boolean }[];
  archived: boolean;
};

type Props = {
  subjectId: string;
  entries: WrongEntry[];
  status: string;
  busy: boolean;
  onStatus: (status: string) => void;
  onRecord: (entryId: string, correct: boolean) => void;
  onArchive: (entryId: string) => void;
  onLinkChanged: () => void;
};

const STATUS_KEYS: Record<string, string> = {
  repeated: "subjectUi.wrongStatusRepeated",
  missed: "subjectUi.wrongStatusMissed",
  basic: "subjectUi.wrongStatusBasic",
  mastered: "subjectUi.wrongStatusMastered",
  untracked: "subjectUi.wrongStatusUntracked",
};

function filtered(entries: WrongEntry[], status: string): WrongEntry[] {
  return status ? entries.filter(entry => entry.status === status) : entries;
}

export default function WrongBookPanel({
  subjectId,
  entries,
  status,
  busy,
  onStatus,
  onRecord,
  onArchive,
  onLinkChanged,
}: Props) {
  const {t} = useTranslation();
  const rows = filtered(entries, status);
  const filters = ["", "repeated", "missed", "basic", "mastered"];

  return (
    <section className="space-y-3" data-testid="wrongbook-panel">
      <div className="rounded-xl border border-[var(--border)] bg-[var(--card)] p-3 sm:p-4">
        <div className="flex flex-wrap items-center gap-2">
          <div className="min-w-0 flex-1">
            <h2 className="text-base font-semibold">{t("subjectUi.wrongTitle")}</h2>
            <p className="mt-0.5 text-xs text-[var(--muted-foreground)]">{t("subjectUi.wrongHint")}</p>
          </div>
          <span className="rounded-full bg-[var(--muted)] px-2 py-1 text-[10px] text-[var(--muted-foreground)]" data-testid="wrong-loaded-count">
            {t("subjectUi.loadedCount", {count: rows.length})}
          </span>
        </div>
        <div className="mt-3 flex flex-wrap gap-1.5" role="group" aria-label={t("subjectUi.wrongFilter")}>
          {filters.map(value => (
            <button
              key={value || "all"}
              type="button"
              onClick={() => onStatus(value)}
              aria-pressed={status === value}
              className={`rounded-full px-3 py-1 text-xs focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--ring)] ${
                status === value
                  ? "bg-[var(--primary)] text-[var(--primary-foreground)]"
                  : "border border-[var(--border)] bg-[var(--card)] text-[var(--muted-foreground)] hover:bg-[var(--muted)] hover:text-[var(--foreground)]"
              }`}
              data-testid={`subject-wrong-filter-${value || "all"}`}
            >
              {value ? t(STATUS_KEYS[value]) : t("subjectUi.all")}
            </button>
          ))}
        </div>
      </div>

      <div className="space-y-2">
        {rows.map(entry => (
          <WrongEntryCard
            key={entry.id}
            subjectId={subjectId}
            entry={entry}
            busy={busy}
            onRecord={onRecord}
            onArchive={onArchive}
            onLinkChanged={onLinkChanged}
          />
        ))}
        {rows.length === 0 && (
          <div className="rounded-xl border border-dashed border-[var(--border)] bg-[var(--card)] p-6 text-center text-sm text-[var(--muted-foreground)]" data-testid="wrong-empty">
            {t("subjectUi.wrongEmpty")}
          </div>
        )}
      </div>
    </section>
  );
}

type CardProps = {
  subjectId: string;
  entry: WrongEntry;
  busy: boolean;
  onRecord: (entryId: string, correct: boolean) => void;
  onArchive: (entryId: string) => void;
  onLinkChanged: () => void;
};

function WrongEntryCard({subjectId, entry, busy, onRecord, onArchive, onLinkChanged}: CardProps) {
  const {t} = useTranslation();
  const [fullQuestion, setFullQuestion] = useState(false);
  const total = entry.attempts.length;
  const correct = entry.attempts.filter(attempt => attempt.correct).length;
  const unassessed = total === 0 || entry.mastery == null;
  return (
    <article className="rounded-xl border border-[var(--border)] bg-[var(--card)] p-3" data-testid="wrong-entry">
      <div className="flex flex-wrap items-start gap-2">
        <div className="min-w-0 flex-1">
          <div className="flex flex-wrap items-center gap-1.5 text-xs">
            <span className="rounded-full bg-[var(--muted)] px-2 py-0.5 font-mono text-[10px] text-[var(--muted-foreground)]">
              {entry.kp || t("subjectUi.wrongNoKnowledgePoint")}
            </span>
            <span className={`rounded-full px-2 py-0.5 text-[10px] ${
              entry.status === "repeated"
                ? "bg-red-500/15 text-red-700 dark:text-red-300"
                : entry.status === "mastered"
                  ? "bg-emerald-500/15 text-emerald-700 dark:text-emerald-300"
                  : "bg-amber-500/15 text-amber-800 dark:text-amber-200"
            }`}>
              {STATUS_KEYS[entry.status] ? t(STATUS_KEYS[entry.status]) : entry.status}
            </span>
            {entry.archived && (
              <span className="rounded-full border border-[var(--border)] px-2 py-0.5 text-[10px] text-[var(--muted-foreground)]">
                {t("subjectUi.wrongArchived")}
              </span>
            )}
          </div>
          <div className="mt-1 text-[11px] text-[var(--muted-foreground)]">
            {unassessed
              ? t("subjectUi.wrongUnassessed")
              : t("subjectUi.wrongMastery", {value: entry.mastery, correct, total})}
          </div>
        </div>
        {!entry.archived && <DropdownMenu
          disabled={busy}
          label={t("subjectUi.wrongActions")}
          trigger={<MoreHorizontal size={16} aria-hidden />}
          testId="wrong-entry-more"
          className="rounded-md border border-[var(--border)] p-1.5 text-[var(--muted-foreground)] hover:bg-[var(--muted)] hover:text-[var(--foreground)] focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--ring)]"
          items={[{
            id: "archive",
            label: t("subjectUi.wrongArchive"),
            testId: "archive-wrong-entry",
            onSelect: () => onArchive(entry.id),
          }]}
        />}
      </div>

      <div className="mt-2">
        <div className={`overflow-x-auto text-sm ${fullQuestion ? "" : "max-h-24 overflow-y-hidden"}`} data-testid="wrong-question-full">
          <SubjectTextRenderer content={entry.question} variant="compact" />
        </div>
        <button
          type="button"
          onClick={() => setFullQuestion(value => !value)}
          className="mt-1 text-[10px] text-[var(--muted-foreground)] underline underline-offset-2"
          data-testid="toggle-wrong-question"
        >
          {fullQuestion ? t("subjectUi.hideFullQuestion") : t("subjectUi.showFullQuestion")}
        </button>
      </div>

      {entry.answer && (
        <details className="mt-2 rounded-lg border border-[var(--border)] bg-[var(--background)]/40 p-2 text-xs" data-testid="wrong-answer-details">
          <summary className="inline-flex cursor-pointer items-center gap-1 text-[var(--muted-foreground)]">
            <ChevronDown size={13} aria-hidden />
            {t("subjectUi.wrongAnswer")}
          </summary>
          <div className="mt-1 overflow-x-auto">
            <SubjectTextRenderer content={entry.answer} variant="compact" />
          </div>
        </details>
      )}

      <div className="mt-2 flex flex-wrap items-center gap-1.5">
        <button
          type="button"
          onClick={() => onRecord(entry.id, true)}
          disabled={busy}
          className="rounded-md bg-emerald-600 px-2.5 py-1 text-xs text-white disabled:opacity-50 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--ring)]"
          data-testid="wrong-correct"
        >
          {t("subjectUi.wrongRecordCorrect")}
        </button>
        <button
          type="button"
          onClick={() => onRecord(entry.id, false)}
          disabled={busy}
          className="rounded-md bg-red-600 px-2.5 py-1 text-xs text-white disabled:opacity-50 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--ring)]"
          data-testid="wrong-incorrect"
        >
          {t("subjectUi.wrongRecordIncorrect")}
        </button>
        {entry.archived && (
          <span className="text-[10px] text-[var(--muted-foreground)]">{t("subjectUi.wrongArchivedHint")}</span>
        )}
      </div>

      <WrongBookQuestionLink key={entry.id} subjectId={subjectId} entryId={entry.id} onChanged={onLinkChanged} />
    </article>
  );
}
