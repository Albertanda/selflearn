"use client";

import { useEffect, useMemo, useRef, useState } from "react";
import { AlertTriangle, Check, RotateCcw, ShieldAlert, X } from "lucide-react";
import { useTranslation } from "react-i18next";

import { useSubjectUi } from "@/components/subjects/SubjectUiContext";
import { useSubjectDraft } from "@/hooks/useSubjectUiState";
import SubjectDialog from "@/components/subjects/SubjectDialog";
import SubjectTextRenderer from "@/components/subjects/SubjectTextRenderer";
import { uuid4 } from "@/lib/subject-workbench";
import type { CanonicalRelation, CanonicalSignal, ReviewBatch, SubjectWorkbenchClient } from "@/lib/subject-workbench";

type Props = {
  client: SubjectWorkbenchClient;
  relations: CanonicalRelation[];
  signals: CanonicalSignal[];
  revision: string;
  onChanged: () => void;
};

function predicateLabel(predicate: string, t: (key: string) => string): string {
  return t(`canonicalStudy.predicate.${predicate}`);
}

export default function RelationReview({client, relations, signals, revision, onChanged}: Props) {
  const {t} = useTranslation();
  const pending = useRef<{signature: string; requestId: string} | null>(null);
  const [open, setOpen] = useState(false);
  const [batch, setBatch] = useState<ReviewBatch | null>(null);
  const [selected, setSelected] = useState<string[]>([]);
  const [allowHighRisk, setAllowHighRisk] = useState(false);
  const [busy, setBusy] = useState("");
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const [currentRevision, setCurrentRevision] = useState(revision);
  const {requestLeave} = useSubjectUi();
  const edited = open && batch?.status === "preview" && (allowHighRisk || [...selected].sort().join("|") !== [...batch.default_selected_ids].sort().join("|"));
  useSubjectDraft({subjectId: client.subjectId, kind: "canonical-review", resourceId: "relation-review", baseVersion: batch?.batch_id ?? null}, Boolean(edited), t("canonicalStudy.reviewTitle"));
  async function closeReview() {
    if (busy) return;
    if (await requestLeave({kinds: ["canonical-review"], resourceId: "relation-review"})) setOpen(false);
  }

  useEffect(() => {
    setCurrentRevision(revision);
  }, [revision]);

  const signalsById = useMemo(() => new Map(signals.map(signal => [signal.signal_id, signal])), [signals]);
  const highRisk = new Set(batch?.high_risk_ids ?? []);

  async function preview() {
    setBusy("preview");
    setError("");
    setNotice("");
    try {
      const entityIds = relations.filter(row => row.review_state === "proposed" && row.validity === "current").map(row => row.id);
      const signature = JSON.stringify(["preview", currentRevision, entityIds]);
      if (pending.current?.signature !== signature) pending.current = {signature, requestId: uuid4()};
      const result = await client.previewReview({expectedRevision: currentRevision, kind: "relation", entityIds, requestId: pending.current.requestId});
      pending.current = null;
      setBatch(result.batch);
      setCurrentRevision(result.revision);
      setSelected(result.batch.default_selected_ids);
      setAllowHighRisk(false);
      setOpen(true);
    } catch (failure) {
      setError(failure instanceof Error ? failure.message : t("canonicalStudy.actionFailed"));
    } finally {
      setBusy("");
    }
  }

  async function saveReview(state: "confirmed" | "rejected") {
    if (!batch || selected.length === 0) {
      setError(t("canonicalStudy.selectAtLeastOne"));
      return;
    }
    setBusy(state);
    setError("");
    try {
      const signature = JSON.stringify(["confirm", batch.batch_id, currentRevision, selected, state, allowHighRisk]);
      if (pending.current?.signature !== signature) pending.current = {signature, requestId: uuid4()};
      const result = await client.confirmReview(batch.batch_id, {
        requestId: pending.current.requestId,
        expectedRevision: currentRevision,
        selectedIds: selected,
        reviewState: state,
        allowHighRisk,
      });
      pending.current = null;
      setBatch(result.batch);
      setCurrentRevision(result.revision);
      setNotice(t("canonicalStudy.reviewSaved", {count: result.updated.length}));
      onChanged();
    } catch (failure) {
      setError(failure instanceof Error ? failure.message : t("canonicalStudy.actionFailed"));
    } finally {
      setBusy("");
    }
  }

  async function undo() {
    if (!batch?.operation_id) return;
    setBusy("undo");
    setError("");
    try {
      const signature = JSON.stringify(["undo", batch.batch_id, currentRevision]);
      if (pending.current?.signature !== signature) pending.current = {signature, requestId: uuid4()};
      const result = await client.undoReview(batch.batch_id, {expectedRevision: currentRevision, requestId: pending.current.requestId});
      pending.current = null;
      setCurrentRevision(result.revision);
      setNotice(t("canonicalStudy.reviewUndone"));
      setOpen(false);
      setBatch(null);
      onChanged();
    } catch (failure) {
      setError(failure instanceof Error ? failure.message : t("canonicalStudy.actionFailed"));
    } finally {
      setBusy("");
    }
  }

  function toggle(id: string) {
    if (highRisk.has(id) && !allowHighRisk) return;
    setSelected(current => current.includes(id) ? current.filter(item => item !== id) : [...current, id]);
  }

  return (
    <section className="space-y-3" data-testid="canonical-relations">
      <div className="flex flex-wrap items-center gap-2">
        <button
          type="button"
          onClick={() => void preview()}
          disabled={Boolean(busy) || relations.length === 0}
          className="inline-flex items-center gap-1.5 rounded-md bg-[var(--primary)] px-2.5 py-1.5 text-xs text-[var(--primary-foreground)] disabled:opacity-50"
          data-testid="canonical-review-open"
        >
          <ShieldAlert size={13} aria-hidden />
          {t("canonicalStudy.batchReview")}
        </button>
        {batch?.operation_id && (batch.status === "confirmed" || batch.status === "rejected") && (
          <button type="button" onClick={() => void undo()} disabled={Boolean(busy)} className="inline-flex items-center gap-1 rounded-md border border-[var(--border)] px-2.5 py-1.5 text-xs" data-testid="canonical-review-undo">
            <RotateCcw size={13} aria-hidden /> {t("canonicalStudy.undoReview")}
          </button>
        )}
        <span className="text-[10px] text-[var(--muted-foreground)]">{t("canonicalStudy.candidateHint")}</span>
      </div>

      {relations.map(relation => {
        const signal = relation.from.kind === "exam_signal" ? signalsById.get(relation.from.id) : undefined;
        return (
          <article key={relation.id} className="rounded-lg border border-[var(--border)] p-2.5 text-xs" data-testid="canonical-relation">
            <div className="flex flex-wrap items-center gap-1.5">
              <span className="rounded-full border border-[var(--border)] bg-[var(--secondary)] px-1.5 py-0.5 text-[10px]">{predicateLabel(relation.predicate, t)}</span>
              <span className="max-w-52 truncate">{relation.from.kind}:{relation.from.id}</span>
              <span className="text-[var(--muted-foreground)]">→</span>
              <span className="max-w-52 truncate">{relation.to.kind}:{relation.to.id}</span>
              <span className="rounded-full border border-[var(--border)] px-1.5 py-0.5 text-[10px]">{t(`canonicalStudy.origin.${relation.origin}`)}</span>
              <span className={`rounded-full border px-1.5 py-0.5 text-[10px] ${relation.review_state === "confirmed" ? "border-emerald-500/40 text-emerald-700 dark:text-emerald-300" : relation.review_state === "rejected" ? "border-red-400/40 text-red-700 dark:text-red-300" : "border-amber-500/40 text-amber-800 dark:text-amber-200"}`}>
                {t(`canonicalStudy.review.${relation.review_state}`)}
              </span>
              {(relation.high_risk || relation.risk) && <span className="inline-flex items-center gap-0.5 rounded-full border border-amber-500/50 px-1.5 py-0.5 text-[10px] text-amber-800 dark:text-amber-200"><AlertTriangle size={10} aria-hidden />{t("canonicalStudy.highRisk")}</span>}
              <span className="ml-auto text-[10px] text-[var(--muted-foreground)]">{t(`canonicalStudy.validity.${relation.validity}`)}</span>
            </div>
            {signal && (
              <div className="mt-1.5 rounded bg-amber-500/10 p-2 text-amber-900 dark:text-amber-100" data-testid="canonical-signal">
                <div className="flex flex-wrap gap-2 text-[10px]">
                  <span>{t(`canonicalStudy.claim.${signal.claim}`)}</span>
                  <span>{signal.term ?? t("canonicalStudy.termUnknown")}</span>
                  <span>{signal.exam_year ?? t("canonicalStudy.yearUnknown")}</span>
                </div>
                <SubjectTextRenderer content={signal.quote} variant="compact" />
              </div>
            )}
            {relation.source_refs[0]?.quote && (
              <div className="mt-1.5 overflow-x-auto rounded bg-[var(--muted)] p-2">
                <SubjectTextRenderer content={relation.source_refs[0].quote} variant="compact" />
              </div>
            )}
          </article>
        );
      })}
      {relations.length === 0 && <div className="text-xs text-[var(--muted-foreground)]">{t("canonicalStudy.noRelations")}</div>}

      <SubjectDialog
        open={open}
        onClose={() => void closeReview()}
        title={t("canonicalStudy.reviewTitle")}
        subtitle={batch ? t("canonicalStudy.reviewSnapshot", {count: batch.items.length}) : undefined}
        width="wide"
        testId="canonical-review-dialog"
        closeTestId="canonical-review-close"
        footer={
          <div className="flex flex-wrap items-center gap-2">
            {error && <span className="min-w-0 flex-1 text-xs text-red-600 dark:text-red-300" role="alert">{error}</span>}
            {notice && <span className="min-w-0 flex-1 text-xs text-emerald-700 dark:text-emerald-300">{notice}</span>}
            <button type="button" onClick={() => void closeReview()} className="rounded-md border border-[var(--border)] px-3 py-1.5 text-xs">{t("canonicalStudy.cancel")}</button>
            <button type="button" onClick={() => void saveReview("rejected")} disabled={Boolean(busy) || selected.length === 0} className="inline-flex items-center gap-1 rounded-md border border-red-400/50 px-3 py-1.5 text-xs text-red-700 disabled:opacity-40 dark:text-red-300" data-testid="canonical-review-reject"><X size={12} aria-hidden />{t("canonicalStudy.rejectSelected")}</button>
            <button type="button" onClick={() => void saveReview("confirmed")} disabled={Boolean(busy) || selected.length === 0} className="inline-flex items-center gap-1 rounded-md bg-emerald-600 px-3 py-1.5 text-xs text-white disabled:opacity-40" data-testid="canonical-review-confirm"><Check size={12} aria-hidden />{t("canonicalStudy.confirmSelected")}</button>
          </div>
        }
      >
        {batch && (
          <div className="space-y-2 p-3 text-xs">
            <label className="flex items-center gap-2 rounded border border-amber-500/40 bg-amber-500/10 p-2">
              <input type="checkbox" checked={allowHighRisk} onChange={event => setAllowHighRisk(event.target.checked)} data-testid="canonical-allow-high-risk" />
              <span>{t("canonicalStudy.allowHighRisk")}</span>
            </label>
            {batch.items.map(item => (
              <label key={item.id} className={`flex items-start gap-2 rounded border p-2 ${highRisk.has(item.id) ? "border-amber-500/50 bg-amber-500/5" : "border-[var(--border)]"}`} data-testid="canonical-review-item">
                <input
                  type="checkbox"
                  checked={selected.includes(item.id)}
                  disabled={highRisk.has(item.id) && !allowHighRisk}
                  onChange={() => toggle(item.id)}
                  className="mt-0.5"
                />
                <span className="min-w-0 flex-1">
                  <span className="flex flex-wrap items-center gap-1.5">
                    <span className="font-medium">{item.summary}</span>
                    {item.high_risk && <span className="rounded-full border border-amber-500/50 px-1.5 py-0.5 text-[10px]">{t("canonicalStudy.highRisk")}</span>}
                  </span>
                  <span className="mt-0.5 block text-[10px] text-[var(--muted-foreground)]">{item.id} · {t(`canonicalStudy.validity.${item.validity ?? "current"}`)}</span>
                </span>
              </label>
            ))}
          </div>
        )}
      </SubjectDialog>
      {error && !open && <div className="text-xs text-red-600 dark:text-red-300" role="alert">{error}</div>}
    </section>
  );
}
