"use client";

import {useRef, useState} from "react";
import {useTranslation} from "react-i18next";
import {uuid4, type FormulaReviewPage, type MaterialTextPreview, type SubjectWorkbenchClient} from "@/lib/subject-workbench";
import FormulaReviewPanel from "./FormulaReviewPanel";

export default function TextbookConfirmation({client, preview, sourceSha256, onConfirmed}: {
  client: SubjectWorkbenchClient;
  preview: MaterialTextPreview;
  sourceSha256?: string;
  onConfirmed: () => Promise<void>;
}) {
  const {i18n} = useTranslation();
  const zh = i18n.language.startsWith("zh");
  const [partial, setPartial] = useState(false);
  const [full, setFull] = useState(false);
  const [formulaDigest, setFormulaDigest] = useState<string | null>(preview.textbook_confirmation?.formula_review_digest ?? null);
  const [unresolvedByPage, setUnresolvedByPage] = useState<Record<number, number>>(() =>
    Object.fromEntries((preview.textbook_confirmation?.formula_reviews ?? []).map(page => [page.page, page.unresolved_count])));
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const request = useRef<string | null>(null);
  const review = preview.textbook_confirmation;
  if (!review) return null;
  const conflicts = Object.values(review.source_conflicts);
  const gaps = review.omitted.length > 0 || conflicts.length > 0
    || Object.values(unresolvedByPage).some(count => count > 0);

  function onReview(page: FormulaReviewPage, digest: string | null) {
    request.current = null;
    setFormulaDigest(digest);
    setUnresolvedByPage(previous => ({...previous, [page.page]: page.unresolved_count}));
  }

  async function confirm() {
    if (busy) return;
    setBusy(true);
    setError("");
    try {
      request.current ??= uuid4();
      await client.confirmTextbook(preview, partial || full, full ? (review?.available_pages ?? []) : [], request.current, formulaDigest);
      await onConfirmed();
    } catch (err) {
      setError(err instanceof Error ? err.message : (zh ? "保存失败，请重试" : "Save failed. Please retry."));
    } finally {
      setBusy(false);
    }
  }

  return <div className="mb-3 flex min-w-0 flex-wrap items-center gap-2 text-xs">
    <span>{zh ? `有 ${review.eligible_pages} 页可确认` : `${review.eligible_pages} pages ready`}</span>
    {review.sections.length > 0 && <details><summary>{zh ? "章节与可读页" : "Sections and coverage"}</summary>
      <ul className="max-h-40 overflow-y-auto px-2">{review.sections.map(section => <li key={section.start}>
        {section.title} · {section.start}–{section.end} · {
          review.available_pages.filter(p => p >= section.start && p <= section.end).length
        }/{section.end - section.start + 1}
      </li>)}</ul>
    </details>}
    {gaps && <>
      <details><summary>{zh ? "查看待核对页" : "See pending pages"}</summary>
        {conflicts.map((row, i) => <p key={i}>{zh ? `第 ${row.page} 页：识别为 ${row.read}，原件文字层为 ${row.native}` : `Page ${row.page}: parsed ${row.read}, source text ${row.native}`}</p>)}
        <span>{review.omitted.map(row => row.page ?? (zh ? "未定位" : "Unlocated")).join(", ")}</span>
      </details>
      <label><input type="checkbox" checked={partial} disabled={busy} onChange={event => {
        request.current = null; setPartial(event.target.checked); setFull(false);
      }}/>{zh ? "部分确认，保留原文差异提示" : "Confirm available pages with source warnings"}</label>
      <label><input type="checkbox" checked={full} disabled={busy} onChange={event => {
        request.current = null; setFull(event.target.checked); setPartial(false);
      }}/>{zh ? "收录已核对的可读页，并保留待核对标记" : "Include reviewed readable pages with warnings"}</label>
    </>}
    {Boolean(review.formula_reviews?.length) && <p className="basis-full text-[var(--muted-foreground)]">
      {zh ? "先核对公式行，再确认教材正文。" : "Review the formula rows, then confirm the textbook text."}
    </p>}
    {(review.formula_reviews ?? []).map(item => <div key={item.page} className="min-w-0 basis-full">
      <FormulaReviewPanel client={client} materialId={preview.material_id}
        materialRevision={preview.material_revision ?? ""} sourceSha256={sourceSha256} initial={item} onReview={onReview}/>
    </div>)}
    <button type="button" disabled={busy || (!review.eligible_blocks && !full) || (gaps && !partial && !full)}
      className="rounded-md border px-2.5 py-1 disabled:opacity-50" onClick={() => void confirm()}>
      {zh ? "确认教材正文" : "Confirm textbook text"}
    </button>
    {error && <span role="alert">{error}</span>}
  </div>;
}
