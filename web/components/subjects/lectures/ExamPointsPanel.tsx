"use client";

import { Check, ChevronDown, Quote } from "lucide-react";
import { useTranslation } from "react-i18next";

import SubjectTextRenderer from "@/components/subjects/SubjectTextRenderer";
import LectureSourceLabel, {type LectureSourceDisplay} from "./LectureSourceLabel";

export type ExamPointSourceRef = {
  anchor_id?: string;
  page?: number | null;
  slide?: number | null;
  time_range?: {start_ms: number; end_ms: number} | null;
  quote?: string;
};

export type ExamPoint = {
  id: string;
  content: string;
  level: string;
  signal_kind?: string;
  source_mapping?: string;
  evidence: string;
  kp: string;
  term: string;
  confirmed: boolean;
  source_status?: string;
  source_refs?: ExamPointSourceRef[];
  historical_source_refs?: ExamPointSourceRef[];
  source_display?: LectureSourceDisplay | null;
};

type Props = {
  points: ExamPoint[];
  busy: boolean;
  onConfirm: (pointId: string) => void;
  readOnly?: boolean;
};

const LEVEL_KEYS: Record<string, string> = {
  explicit: "subjectUi.examLevelExplicit",
  emphasis: "subjectUi.examLevelEmphasis",
  inferred: "subjectUi.examLevelInferred",
};

function sourceLabel(point: ExamPoint, t: (key: string, values?: Record<string, unknown>) => string): string {
  if (point.source_status === "legacy_unlocated") return t("subjectUi.examSourceLegacy");
  if (point.source_status === "verified") return t("subjectUi.examSourceVerified");
  if (point.source_status === "stale") return t("subjectUi.examSourceStale");
  if (point.source_status === "source_deleted") return t("subjectUi.examSourceDeleted");
  return t("subjectUi.examSourceUnknown");
}

function sourceLocation(point: ExamPoint, t: (key: string, values?: Record<string, unknown>) => string): string {
  const first = point.source_refs?.[0];
  if (first?.page) return t("subjectUi.anchorPage", {page: first.page});
  if (first?.slide) return t("subjectUi.anchorSlide", {slide: first.slide});
  return "";
}

export default function ExamPointsPanel({points, busy, onConfirm, readOnly = false}: Props) {
  const {t} = useTranslation();
  return (
    <section className="rounded-xl border border-[var(--border)] bg-[var(--card)] p-3 sm:p-4" data-testid="exam-points-panel">
      <div className="flex flex-wrap items-center gap-2">
        <h2 className="text-sm font-semibold">{t("subjectUi.examPointsTitle")}</h2>
        <span className="text-xs text-[var(--muted-foreground)]">{t("subjectUi.examPointsHint")}</span>
        <span className="ml-auto rounded-full bg-[var(--muted)] px-2 py-0.5 text-[10px] text-[var(--muted-foreground)]">
          {t("subjectUi.loadedCount", {count: points.length})}
        </span>
      </div>
      <div className="mt-3 space-y-2">
        {points.map(point => (
          <article key={point.id} className="rounded-lg border border-[var(--border)] p-2.5 text-sm" data-testid="exam-point">
            <div className="flex flex-wrap items-center gap-1.5">
              <span className="rounded-full bg-amber-500/15 px-2 py-0.5 text-[10px] text-amber-800 dark:text-amber-200">
                {point.signal_kind ? t(`subjectWorkbench.signalKind_${point.signal_kind}`) : LEVEL_KEYS[point.level] ? t(LEVEL_KEYS[point.level]) : point.level}
              </span>
              {point.kp && <span className="rounded-full bg-[var(--muted)] px-2 py-0.5 text-[10px] text-[var(--muted-foreground)]">{point.kp}</span>}
              <span className="text-[10px] text-[var(--muted-foreground)]">
                {sourceLabel(point, t)}{point.source_mapping === "unchanged_block" ? ` · ${t("subjectWorkbench.emphasisUnchangedSource")}` : ""}{sourceLocation(point, t) ? ` · ${sourceLocation(point, t)}` : ""}
                {" "}<LectureSourceLabel source={point.source_display} time={point.source_refs?.[0]?.time_range} />
              </span>
              <span className="ml-auto flex items-center gap-1.5">
                {!readOnly && !point.confirmed && (
                  <button
                    type="button"
                    onClick={() => onConfirm(point.id)}
                    disabled={busy}
                    className="inline-flex items-center gap-1 rounded bg-emerald-600 px-2 py-0.5 text-[10px] text-white disabled:opacity-50"
                    data-testid="confirm-exam-point"
                  >
                    <Check size={11} aria-hidden />
                    {t("subjectUi.examConfirm")}
                  </button>
                )}
                <span className={point.confirmed ? "text-[10px] text-emerald-700 dark:text-emerald-300" : "text-[10px] text-[var(--muted-foreground)]"}>
                  {point.confirmed ? t("subjectUi.examConfirmed") : t("subjectUi.examPending")}
                </span>
              </span>
            </div>
            {point.source_mapping === "partial_evidence" && (
              <p className="mt-1 text-xs text-[var(--muted-foreground)]">{t("subjectWorkbench.emphasisPartialEvidence")}</p>
            )}
            <div className="mt-1 overflow-x-auto">
              <SubjectTextRenderer content={point.content} variant="compact" />
            </div>
            {point.evidence && (
              <details className="mt-1 rounded bg-[var(--muted)] px-2 py-1 text-xs" data-testid="exam-point-evidence">
                <summary className="inline-flex cursor-pointer items-center gap-1 text-[var(--muted-foreground)]">
                  <Quote size={11} aria-hidden />
                  {t("subjectUi.examEvidence")}
                  <ChevronDown size={11} aria-hidden />
                </summary>
                <div className="mt-1 overflow-x-auto">
                  <SubjectTextRenderer content={point.evidence} variant="compact" />
                </div>
              </details>
            )}
            {point.historical_source_refs?.length ? (
              <details className="mt-1 rounded bg-[var(--muted)] px-2 py-1 text-xs">
                <summary className="cursor-pointer text-[var(--muted-foreground)]">{t("subjectWorkbench.emphasisHistoricalEvidence")}</summary>
                {point.historical_source_refs.map((ref, index) => (
                  <div key={index} className="mt-1 overflow-x-auto">
                    <SubjectTextRenderer content={ref.quote || ""} variant="compact" />
                  </div>
                ))}
              </details>
            ) : null}
          </article>
        ))}
        {points.length === 0 && (
          <div className="text-sm text-[var(--muted-foreground)]" data-testid="exam-points-empty">{t("subjectUi.examPointsEmpty")}</div>
        )}
      </div>
    </section>
  );
}
