"use client";

import {useState} from "react";
import {useTranslation} from "react-i18next";
import {uuid4, type FormulaReviewLine, type FormulaReviewPage, type SubjectWorkbenchClient} from "@/lib/subject-workbench";

export default function FormulaReviewPanel({client, materialId, materialRevision, sourceSha256, initial, onReview}: {
  client: SubjectWorkbenchClient;
  materialId: string;
  materialRevision: string;
  sourceSha256?: string;
  initial: FormulaReviewPage;
  onReview: (page: FormulaReviewPage, digest: string | null) => void;
}) {
  const {i18n} = useTranslation();
  const zh = i18n.language.startsWith("zh");
  const [page, setPage] = useState<FormulaReviewPage>(initial);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [editing, setEditing] = useState<string | null>(null);
  const [draft, setDraft] = useState("");

  async function apply(line: FormulaReviewLine, decision: "keep" | "replace" | "exclude" | "unresolved" | "auto", text?: string) {
    if (busy) return;
    setBusy(true); setError("");
    try {
      const result = await client.decideFormulaLine(materialId, page.page, {
        requestId: uuid4(), expectedMaterialRevision: materialRevision,
        expectedFormulaRevision: page.formula_review_revision, lineId: line.line_id,
        decision, ...(text !== undefined ? {text} : {}),
      });
      setPage(result.page);
      onReview(result.page, result.confirmation_digest);
      setEditing(null);
    } catch (err) {
      setError(err instanceof Error ? err.message : "公式行保存失败");
    } finally {
      setBusy(false);
    }
  }

  const originalUrl = sourceSha256
    ? client.fileUrl(materialId) + "?expected_source_sha256=" + encodeURIComponent(sourceSha256) + "#page=" + page.page
    : null;

  return <details className="min-w-0 rounded border border-amber-300 bg-amber-50/60 p-2 text-xs" data-testid={`formula-review-${page.page}`}>
    <summary className="cursor-pointer font-medium">
      {zh ? "公式行 · 第 " + page.page + " 页 · " + page.line_count + " 行 / " + page.jump_count + " 附注"
        : "Formula rows · Page " + page.page + " · " + page.line_count + " rows / " + page.jump_count + " notes"}
      {page.unresolved_count > 0 ? " · " + page.unresolved_count + (zh ? " 待核" : " pending")
        : (zh ? " · 已对齐" : " · Aligned")}
    </summary>
    <div className="mt-2 space-y-1">
      {originalUrl && <a className="mb-1 inline-block underline" data-testid="formula-review-original"
        href={originalUrl} target="_blank" rel="noreferrer">{zh ? "查看原页" : "Open original page"}</a>}
      {page.lines.map(line => <div key={line.line_id} data-testid={`formula-line-${line.line_id}`}
        className="rounded border bg-white/70 p-1.5">
        <div className="flex flex-wrap items-center gap-2">
          <span className="min-w-0 break-all font-mono">
            {line.display_text}
          </span>
          <span className={line.decision === "unresolved" ? "text-amber-700" : "text-emerald-700"}>
            {line.decision === "replace" ? (zh ? "已编辑" : "Edited")
              : line.decision === "exclude" ? (zh ? "已排除" : "Excluded")
              : line.decision === "unresolved" ? (zh ? "待核对" : "Pending")
              : (zh ? "已采用" : "Kept")}
          </span>
          <button type="button" className="underline" disabled={busy} onClick={() => void apply(line, "keep")}>{zh ? "采用" : "Keep"}</button>
          <button type="button" className="underline" disabled={busy} onClick={() => {setEditing(line.line_id); setDraft(line.render_text);}}>{zh ? "编辑" : "Edit"}</button>
          <button type="button" className="underline" disabled={busy} onClick={() => void apply(line, "auto")}>{zh ? "还原" : "Undo edit"}</button>
          <button type="button" className="underline text-rose-700" disabled={busy} onClick={() => void apply(line, "exclude")}>{zh ? "排除" : "Exclude"}</button>
          <button type="button" className="underline" disabled={busy} onClick={() => void apply(line, "unresolved")}>{zh ? "待核" : "Leave pending"}</button>
        </div>
        {(line.decision === "replace" || line.decision === "unresolved") && (
          <details className="mt-1 break-words">
            <summary>{zh ? "对照原有读法" : "Compare source readings"}</summary>
            <p>{zh ? "原生读法" : "Native text"} · {line.native_text}</p>
            {line.visual_text && <p>{zh ? "图像读法" : "Image reading"} · {line.visual_text}</p>}
          </details>
        )}
        {editing === line.line_id && <div className="mt-1 space-y-1">
          <textarea className="min-h-16 w-full rounded border p-1 font-mono" value={draft}
            onChange={event => setDraft(event.target.value)} data-testid={`formula-edit-${line.line_id}`}/>
          <div className="flex gap-2">
            <button type="button" className="rounded border px-2 py-0.5" disabled={busy || !draft.trim()}
              onClick={() => void apply(line, "replace", draft)}>{zh ? "保存行" : "Save row"}</button>
            <button type="button" className="rounded border px-2 py-0.5" onClick={() => setEditing(null)}>{zh ? "取消" : "Cancel"}</button>
          </div>
        </div>}
      </div>)}
    </div>
    {error && <p role="alert" className="mt-1 text-rose-700">{error}</p>}
  </details>;
}
