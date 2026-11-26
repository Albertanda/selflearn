"use client";

import { useEffect, useState } from "react";
import { AlertTriangle, ArrowUpRight } from "lucide-react";
import { useTranslation } from "react-i18next";

import SubjectTextRenderer from "@/components/subjects/SubjectTextRenderer";
import type { CanonicalQuestion, CanonicalQuestionView, ContentPart, SubjectWorkbenchClient } from "@/lib/subject-workbench";

type Props = {
  client: SubjectWorkbenchClient;
  question: CanonicalQuestion;
};

function ImagePart({client, questionId, assetRef}: {client: SubjectWorkbenchClient; questionId: string; assetRef: string}) {
  const {t} = useTranslation();
  const [url, setUrl] = useState("");
  const [failed, setFailed] = useState(false);
  useEffect(() => {
    const controller = new AbortController();
    let objectUrl = "";
    void client.getCanonicalQuestionAsset(questionId, assetRef, controller.signal).then(blob => {
      if (controller.signal.aborted) return;
      objectUrl = URL.createObjectURL(blob);
      setUrl(objectUrl);
    }).catch(() => { if (!controller.signal.aborted) setFailed(true); });
    return () => { controller.abort(); if (objectUrl) URL.revokeObjectURL(objectUrl); };
  }, [client, questionId, assetRef]);
  if (failed) return <div role="status" className="text-amber-700">{t("canonicalStudy.imageUnavailable")}</div>;
  if (!url) return <div>{t("canonicalStudy.loading")}</div>;
  // The blob is fetched through the authenticated subject-scoped API.
  // eslint-disable-next-line @next/next/no-img-element
  return <img src={url} alt={t("canonicalStudy.questionImage")} onError={() => setFailed(true)} className="max-h-96 max-w-full object-contain" data-testid="canonical-question-image" />;
}

function PartBlock({client, questionId, part, label}: {client: SubjectWorkbenchClient; questionId: string; part: ContentPart; label?: string}) {
  const {t} = useTranslation();
  const text = part.kind === "math" && part.text && !/^(?:\$|\\\(|\\\[)/.test(part.text.trim()) ? `$$\n${part.text}\n$$` : part.text;
  return (
    <div className="rounded-lg border border-[var(--border)] bg-[var(--muted)]/40 p-2.5" data-testid={`canonical-part-${part.kind}`}>
      {label && <div className="mb-1 text-[10px] font-medium uppercase tracking-wide text-[var(--muted-foreground)]">{label}</div>}
      {part.kind === "image" && (
        part.asset_ref ? <ImagePart key={`${questionId}:${part.asset_ref}`} client={client} questionId={questionId} assetRef={part.asset_ref} /> : <div>{t("canonicalStudy.imageUnavailable")}</div>
      )}
      {part.kind === "code" ? <pre className="overflow-x-auto whitespace-pre"><code>{part.text}</code></pre> : <SubjectTextRenderer content={text} />}
      {part.completeness !== "complete" && (
        <div className="mt-1 text-[10px] text-amber-700 dark:text-amber-300">{part.completeness}</div>
      )}
    </div>
  );
}

function sourceTime(link: NonNullable<CanonicalQuestionView["source_links"]>[number]): string {
  if (link.page != null) return `p.${link.page}`;
  if (link.slide != null) return `slide ${link.slide}`;
  return link.block_id;
}

export default function QuestionViewer({client, question}: Props) {
  const {t} = useTranslation();
  const [view, setView] = useState<CanonicalQuestionView | null>(null);
  const [error, setError] = useState<{questionId: string; message: string} | null>(null);

  useEffect(() => {
    const controller = new AbortController();
    void client.getCanonicalQuestionView(question.id, controller.signal).then(next => {
      if (!controller.signal.aborted) { setView(next); setError(null); }
    }).catch(failure => {
      if (!controller.signal.aborted) setError({questionId: question.id, message: failure instanceof Error ? failure.message : t("canonicalStudy.loadFailed")});
    });
    return () => controller.abort();
  }, [client, question.id, t]);

  const currentView = view?.requested_id === question.id ? view : null;
  const sourceLinks = currentView?.source_links ?? [];
  const currentError = error?.questionId === question.id ? error.message : "";
  return (
    <article className="space-y-3 text-xs" data-testid="canonical-question-viewer">
      <header className="flex flex-wrap items-start gap-2">
        <div className="min-w-0 flex-1">
          <div className="flex flex-wrap items-center gap-1.5">
            <span className="rounded bg-[var(--muted)] px-1.5 py-0.5 text-[10px]">{question.source_number ?? t("canonicalStudy.numberUnknown")}</span>
            <span className={`rounded-full border px-1.5 py-0.5 text-[10px] ${
              question.extraction_status === "complete"
                ? "border-emerald-500/40 text-emerald-700 dark:text-emerald-300"
                : "border-amber-500/50 text-amber-800 dark:text-amber-200"
            }`} data-testid="canonical-question-status">
              {t(`canonicalStudy.status.${question.extraction_status}`)}
            </span>
            {currentView?.material_name && <span className="text-[10px] text-[var(--muted-foreground)]">{currentView.material_name}</span>}
          </div>
        </div>
      </header>

      {question.extraction_status !== "complete" && (
        <section className="rounded-lg border border-amber-500/40 bg-amber-500/10 p-2.5 text-amber-900 dark:text-amber-100" data-testid="canonical-question-missing">
          <div className="flex items-center gap-1.5 font-medium">
            <AlertTriangle size={13} aria-hidden />
            {t("canonicalStudy.incompleteTitle")}
          </div>
          <ul className="mt-1 list-disc space-y-0.5 pl-4">
            {question.missing_parts.map((item, index) => <li key={`${item}-${index}`}>{item}</li>)}
          </ul>
        </section>
      )}

      <section className="space-y-2">
        {question.statement_parts.map(part => <PartBlock client={client} questionId={question.id} key={part.id} part={part} />)}
      </section>

      {question.conditions.length > 0 && (
        <section>
          <h3 className="mb-1 font-medium">{t("canonicalStudy.conditions")}</h3>
          <div className="space-y-2">{question.conditions.map(part => <PartBlock client={client} questionId={question.id} key={part.id} part={part} />)}</div>
        </section>
      )}

      {question.subquestions.length > 0 && (
        <section>
          <h3 className="mb-1 font-medium">{t("canonicalStudy.subquestions")}</h3>
          <div className="space-y-2">
            {question.subquestions.map(child => (
              <div key={child.id} className="rounded-lg border border-[var(--border)] p-2" data-testid="canonical-subquestion">
                <div className="mb-1 text-[10px] text-[var(--muted-foreground)]">{child.label}</div>
                <div className="space-y-2">{child.statement_parts.map(part => <PartBlock client={client} questionId={question.id} key={`${child.id}-${part.id}`} part={part} />)}</div>
              </div>
            ))}
          </div>
        </section>
      )}

      <section className="grid gap-2 sm:grid-cols-2">
        <div>
          <h3 className="mb-1 font-medium">{t("canonicalStudy.sourceAnswer")}</h3>
          {question.source_answer?.length
            ? <div className="space-y-2">{question.source_answer.map(part => <PartBlock client={client} questionId={question.id} key={`a-${part.id}`} part={part} />)}</div>
            : <div className="rounded border border-dashed border-[var(--border)] p-2 text-[var(--muted-foreground)]" data-testid="canonical-answer-null">{t("canonicalStudy.noSourceAnswer")}</div>}
        </div>
        <div>
          <h3 className="mb-1 font-medium">{t("canonicalStudy.sourceAnalysis")}</h3>
          {question.source_analysis?.length
            ? <div className="space-y-2">{question.source_analysis.map(part => <PartBlock client={client} questionId={question.id} key={`n-${part.id}`} part={part} />)}</div>
            : <div className="rounded border border-dashed border-[var(--border)] p-2 text-[var(--muted-foreground)]">{t("canonicalStudy.noSourceAnalysis")}</div>}
        </div>
      </section>

      <section>
        <h3 className="mb-1 font-medium">{t("canonicalStudy.source")}</h3>
        {sourceLinks.map((link, index) => (
          <div key={`${link.block_id}-${index}`} className="mt-1.5 rounded-lg bg-[var(--muted)] p-2">
            <div className="flex flex-wrap items-center gap-2 text-[10px] text-[var(--muted-foreground)]">
              <span>{sourceTime(link)}</span>
              {link.status && <span>{link.status}</span>}
              {link.url && (
                <a href={link.url} target="_blank" rel="noreferrer" className="ml-auto inline-flex items-center gap-0.5 underline">
                  {t("canonicalStudy.openSource")} <ArrowUpRight size={11} aria-hidden />
                </a>
              )}
            </div>
            {link.quote && <div className="mt-1 overflow-x-auto"><SubjectTextRenderer content={link.quote} variant="compact" /></div>}
          </div>
        ))}
        {sourceLinks.length === 0 && <div className="text-[var(--muted-foreground)]">{t("canonicalStudy.noSource")}</div>}
      </section>
      {currentError && <div className="text-red-600 dark:text-red-300" role="alert">{currentError}</div>}
    </article>
  );
}
