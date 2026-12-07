"use client";

import {useState} from "react";
import SubjectTextRenderer from "@/components/subjects/SubjectTextRenderer";
import type {DocumentPageUnit, ExamAttribution, ExamRow, ExamRowAction} from "@/lib/subject-workbench";

type Props = {
  unit: DocumentPageUnit; busy: boolean; zh: boolean;
  imageUrl: (row: ExamRow, context: boolean) => string;
  save: (row: ExamRow, action: ExamRowAction, text?: string, attribution?: ExamAttribution, replaceRowId?: string) => Promise<void>;
};

const roles = {stem: "题干", subquestion: "子问", choice: "选项", working: "推导", answer: "答案", unknown: "归属待核"};
const scripts = {print: "印刷", handwriting: "手写", unknown: "笔迹待核"};
const confidence: Record<string, string> = {verified: "独立布局同区", possible: "可能对应", ambiguous: "近邻/链式歧义"};
const scopeReason: Record<string, readonly [string, string]> = {
  not_adopted: ["尚未采用", "Reading has not been adopted"],
  role_not_answer: ["本行不属于答案", "This row is not an answer"],
  cancelled_or_struck: ["原文有划消", "The original has a cancellation or strikeout"],
  no_same_question: ["无法确认同题", "The question could not be identified"],
  unresolved_conflict: ["关键冲突未决", "Conflict still needs review"],
  scope_not_confirmed: ["范围未确认或已失效", "Review scope needs confirmation"],
  not_in_confirmed_scope: ["不在当前确认范围", "Outside the current review scope"],
};

export default function ExamRowReview({unit, busy, zh, imageUrl, save}: Props) {
  const [opened, setOpened] = useState("");
  const [context, setContext] = useState(false);
  const [editing, setEditing] = useState("");
  const [draft, setDraft] = useState("");
  const [labels, setLabels] = useState<ExamAttribution>({question: "", role: "unknown", script: "unknown"});
  const [open, setOpen] = useState(false);
  const rows = unit.exam_rows || [];
  const comparison = unit.exam_comparison;
  const ignoredRows = new Set(unit.exam_ignored_row_ids || []);
  const actionClass = "rounded border border-[var(--border)] px-2 py-1 disabled:opacity-50";
  const groupFor = (rowId: string) => (comparison?.groups || []).filter(group => group.row_ids.includes(rowId));
  const conflictFor = (rowId: string) => (comparison?.conflicts || []).filter(conflict => conflict.row_ids.includes(rowId));
  const layoutFor = (id?: string | null) => (comparison?.layout_blocks || []).find(block => block.id === id);
  return <details className="mt-2 rounded border border-[var(--border)] p-2 text-sm"
    onToggle={event => setOpen(event.currentTarget.open)} data-testid="exam-row-review">
    <summary className="cursor-pointer font-medium">{zh ? "按题核对手写与印刷行" : "Review printed and handwritten rows"} ({rows.length})</summary>
    {open && comparison && (
      <div className="mt-2 rounded border border-dashed border-[var(--border)] p-2 text-xs" data-testid="exam-comparison">
        <p className="font-medium">{zh ? "只读读法对照（不自动归组）" : "Read-only reading comparison (no automatic grouping)"}</p>
        {!!comparison.groups.length && <div className="mt-1 space-y-1">
          {comparison.groups.map(group => <div key={group.group_id} data-testid={`exam-comparison-group-${group.group_id}`}
            className={`rounded px-1.5 py-1 ${group.confidence === "verified" ? "bg-emerald-50" : "bg-amber-50"}`}>
            <span className="font-medium">{confidence[group.confidence] || group.confidence}</span>
            {group.reason ? ` · ${group.reason}` : ""}
            {group.layout_block_id ? ` · ${group.layout_block_id}` : ""}
            <div className="opacity-70">{group.row_ids.join(" · ")}</div>
            {group.confidence === "verified" && group.row_ids.length === 2 && (() => {
              const adopted = group.row_ids.filter(id => !!unit.exam_decisions?.[id]);
              const fresh = group.row_ids.filter(id => !unit.exam_decisions?.[id] && !ignoredRows.has(id));
              const freshRow = rows.find(row => row.id === fresh[0]);
              if (adopted.length !== 1 || fresh.length !== 1 || !freshRow) return null;
              return <button type="button" disabled={busy} className="mt-1 rounded border border-amber-700 px-2 py-1 text-[11px] text-amber-800"
                data-testid={`exam-replace-${freshRow.id}`}
                onClick={() => void save(freshRow, "replace_exam_row", undefined, undefined, adopted[0])}>
                {zh ? "替换已采用读法（明确选择）" : "Replace adopted reading (explicit choice)"}
              </button>;
            })()}
            {group.layout_block_id && <details className="mt-1">
              <summary className="cursor-pointer">{zh ? "查看布局块旧读法" : "Show layout-block reading"}</summary>
              <div className="mt-1"><SubjectTextRenderer content={layoutFor(group.layout_block_id)?.text || ""} variant="compact" /></div>
            </details>}
          </div>)}
        </div>}
        {!!comparison.conflicts.length && <div className="mt-2 space-y-1">
          {comparison.conflicts.map(conflict => <div key={conflict.conflict_id} data-testid={`exam-conflict-${conflict.conflict_id}`}
            className={`rounded px-1.5 py-1 ${conflict.resolved_by_row_id ? "bg-emerald-50" : "bg-rose-50"}`}>
            <span className="font-medium">{conflict.kind === "term_conflict" ? (zh ? "术语冲突" : "Term conflict") : (zh ? "读法冲突" : "Reading conflict")}</span>
            {conflict.row_term ? ` · ${conflict.row_term} / ${conflict.layout_term}` : ""}
            <div>{conflict.resolved_by_row_id ? (zh ? "已由用户采用解除" : "Resolved by explicit adoption") : (zh ? "未决：两读法都不会自动成为正式答案" : "Pending: neither reading is a formal answer")}</div>
            {conflict.reason && <p className="opacity-70">{conflict.reason}</p>}
            <details className="mt-1">
              <summary className="cursor-pointer">{zh ? "对照文字和原图" : "Compare readings and original"}</summary>
              <div className="mt-1 grid grid-cols-1 gap-2 sm:grid-cols-2">
                {conflict.row_ids.map(rowId => {
                  const row = rows.find(candidate => candidate.id === rowId);
                  if (!row) return null;
                  const applied = unit.exam_decisions?.[rowId];
                  return <div key={rowId} className="min-w-0 rounded border border-[var(--border)] p-1.5">
                    <SubjectTextRenderer content={row.text} variant="compact" />
                    {applied && <div><strong>{zh ? "当前采用" : "Current choice"}</strong>
                      <SubjectTextRenderer content={applied} variant="compact" /></div>}
                    <a href={imageUrl(row, true)} target="_blank" rel="noreferrer" className="underline">
                      {zh ? "打开原件整页" : "Open full original page"}
                    </a>
                    <details><summary className="cursor-pointer">{zh ? "查看取证记录" : "Show evidence"}</summary>
                      <pre className="whitespace-pre-wrap break-words">{row.text}</pre>
                      {row.evidence.map(ref => <p key={ref.receipt_sha256} className="break-all opacity-70">
                        {ref.model} · {ref.receipt_sha256}
                      </p>)}
                    </details>
                  </div>;
                })}
                {(() => {
                  const layout = layoutFor(conflict.layout_block_id);
                  if (!layout) return null;
                  return <div className="min-w-0 rounded border border-[var(--border)] p-1.5">
                    <strong>{zh ? "只读布局块" : "Read-only layout block"}</strong>
                    <SubjectTextRenderer content={layout.text} variant="compact" />
                    <p className="break-all opacity-70">{layout.provider} · {layout.receipt_sha256}</p>
                  </div>;
                })()}
              </div>
            </details>
          </div>)}
        </div>}
        {!!comparison.layout_blocks.length && <details className="mt-2" open>
          <summary className="cursor-pointer font-medium">{zh ? "原件布局块证据" : "Original layout-block evidence"} ({comparison.layout_blocks.length})</summary>
          {comparison.layout_blocks.map(block => <details key={block.id} className="mt-1 rounded bg-[var(--muted)] p-1.5" data-testid={`exam-layout-${block.id}`}>
            <summary className="cursor-pointer">{block.label || "layout"} · {block.id} · {zh ? "只读" : "read-only"}</summary>
            <div className="mt-1"><SubjectTextRenderer content={block.text} variant="compact" /></div>
            <div className="opacity-60">{zh ? "布局框" : "layout bbox"} [{block.bbox.map(value => value.toFixed(3)).join(", ")}] · {block.receipt_sha256}</div>
          </details>)}
        </details>}
        {!!comparison.warnings.length && <p className="mt-1 text-amber-700">{zh ? "存在近邻或链式歧义，已保留独立行。" : "Nearby/chain ambiguity retained as independent rows."}</p>}
      </div>
    )}
    {open && rows.map(row => {
      const applied = unit.exam_decisions?.[row.id];
      const ignored = ignoredRows.has(row.id);
      const groups = groupFor(row.id);
      const conflicts = conflictFor(row.id);
      const eligibility = unit.exam_answer_eligibility?.[row.id];
      const history = (unit.exam_decision_history || []).filter(item => item.row_id === row.id);
      return <div key={row.id} data-exam-row-id={row.id} className="mt-2 min-w-0 border-t pt-2">
        <p className="font-medium">{row.question || (zh ? "题号待核" : "Unassigned")} · {zh ? roles[row.role] : row.role} · {zh ? scripts[row.script] : row.script}</p>
        <SubjectTextRenderer content={row.text} variant="compact" />
        {applied && <div data-testid={`exam-row-adopted-${row.id}`}><strong>{zh ? "本行已采用" : "Adopted row"}</strong><SubjectTextRenderer content={applied} variant="compact" /></div>}
        {!ignored && eligibility && !eligibility.answer_eligible && <p className="text-[11px] text-amber-700" data-testid={`exam-answer-ineligible-${row.id}`}>
          {zh ? "不构成唯一答案" : "Not a unique answer"} · {scopeReason[eligibility.reason]?.[zh ? 0 : 1] || (zh ? "请核对原图和行用途" : "Check the original and row role")}
        </p>}
        {!ignored && eligibility?.answer_eligible && <p className="text-[11px] text-emerald-700" data-testid={`exam-answer-eligible-${row.id}`}>{zh ? "同题答案角色与当前范围已确认" : "Same-question answer role and current scope confirmed"}</p>}
        {ignored && <p className="text-[11px] opacity-70" data-testid={`exam-row-ignored-${row.id}`}>
          {zh ? "已排除，本行仍可查看原图。" : "Excluded. Original evidence is still available."}
        </p>}
        {!!groups.length && <p className="text-[11px] opacity-70">{groups.map(group => `${confidence[group.confidence] || group.confidence}${group.layout_block_id ? ` · ${group.layout_block_id}` : ""}`).join("；")}</p>}
        {!!conflicts.length && <p className="text-[11px] text-rose-700">{conflicts.map(conflict => conflict.resolved_by_row_id ? (zh ? "冲突已解除" : "Conflict resolved") : (zh ? "冲突未决" : "Conflict pending")).join("；")}</p>}
        <div className="mt-1 flex flex-wrap gap-2">
          <button type="button" className={actionClass} onClick={() => {setOpened(opened === row.id ? "" : row.id); setContext(false);}}>
            {zh ? "核对原图" : "Inspect source"}</button>
          <button type="button" disabled={busy || !!applied || ignored} className={actionClass} onClick={() => void save(row, "adopt_exam_row")}>
            {zh ? "采用本行" : "Adopt row"}</button>
          <button type="button" disabled={busy || ignored} className={actionClass} onClick={() => {setEditing(row.id); setLabels(unit.exam_attributions?.[row.id] ?? {question:row.question, role:row.role, script:row.script}); setDraft(applied?.replace(/^【[^】]*】 /, "") ?? row.text);}}>
            {zh ? "校正本行" : "Edit row"}</button>
          {applied && <button type="button" disabled={busy} className={actionClass} onClick={() => void save(row, "revoke_exam_row")}>
            {zh ? "撤销本行" : "Undo row"}</button>}
          {!applied && <button type="button" disabled={busy} className={actionClass}
            onClick={() => {
              setEditing("");
              void save(row, ignored ? "restore_exam_row" : "ignore_exam_row");
            }}>
            {ignored ? (zh ? "恢复待核" : "Restore for review") : (zh ? "标记为无关" : "Mark as irrelevant")}
          </button>}
        </div>
        {history.length > 0 && <details className="mt-1 text-[11px] opacity-70"><summary>{zh ? "本行历史" : "Row history"}</summary>
          {history.map((item, index) => <p key={`${item.at}-${index}`}>{item.action} · {item.from_block_id || "—"} → {item.to_block_id || "—"} · {item.applied}</p>)}
        </details>}
        {opened === row.id && <div className="mt-2">
          <label><input type="checkbox" checked={context} onChange={event => setContext(event.target.checked)} /> {zh ? "查看整页上下文" : "Show full page"}</label>
          <p>{row.bbox ? (zh ? "区域由模型估计，请核对题号及相邻行；布局块证据见上方。" : "Estimated region. Check the question label and adjacent lines; see layout evidence above.")
            : (zh ? "没有可定位的行框，显示原始取证范围。" : "No line location. Showing the source area.")}</p>
          <img alt={zh ? "题目原图" : "Source question image"} src={imageUrl(row, context)} className="mt-1 max-h-[60vh] max-w-full object-contain" />
        </div>}
        {!ignored && editing === row.id && <div className="mt-2 flex flex-col gap-2">
          <div className="flex flex-wrap gap-2">
            <label>{zh ? "题号" : "Question label"} <input className="max-w-32 rounded border" maxLength={100} value={labels.question}
              onChange={e => setLabels({...labels, question: e.target.value})} /></label>
            <label>{zh ? "行类型" : "Row role"} <select value={labels.role} onChange={e => setLabels({...labels, role: e.target.value as ExamRow["role"]})}>
              {Object.entries(roles).map(([k,v]) => <option value={k} key={k}>{zh ? v : k}</option>)}</select></label>
            <label>{zh ? "笔迹" : "Script"} <select value={labels.script} onChange={e => setLabels({...labels, script: e.target.value as ExamRow["script"]})}>
              {Object.entries(scripts).map(([k,v]) => <option value={k} key={k}>{zh ? v : k}</option>)}</select></label>
          </div>
          <textarea value={draft} onChange={event => setDraft(event.target.value)} aria-label={zh ? "校正文字" : "Corrected text"}
            className="min-h-20 w-full rounded border p-1" />
          <div className="flex gap-2"><button type="button" className={actionClass} disabled={busy || !draft.trim()}
            onClick={() => void save(row, "edit_exam_row", draft, labels)}>{zh ? "保存本行" : "Save row"}</button>
            <button type="button" className={actionClass} onClick={() => setEditing("")}>{zh ? "关闭编辑" : "Close editor"}</button></div>
        </div>}
      </div>;
    })}
  </details>;
}
