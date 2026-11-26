"use client";

import {useCallback, useEffect, useRef, useState} from "react";
import {useTranslation} from "react-i18next";
import SubjectDialog from "@/components/subjects/SubjectDialog";
import BudgetEditor, {type BudgetDraft, DEFAULT_LEARNING_DRAFT, DEFAULT_RETRIEVAL_DRAFT, budgetPayload, draftFromBudget, draftFromDefault} from "@/components/subjects/learning/BudgetEditor";
import type {IndexBuildChoice, IndexBuildView, MaterialView, SubjectWorkbenchClient} from "@/lib/subject-workbench";

type Kind = "retrieval" | "study";
export default function IndexBuildDialog({client, materials, revision, open, onClose}: {
  client: SubjectWorkbenchClient; materials: MaterialView[]; revision: string;
  open: boolean; onClose: () => void;
}) {
  const {t} = useTranslation();
  const [types, setTypes] = useState<Kind[]>(["retrieval", "study"]);
  const [available, setAvailable] = useState(materials);
  const [choices, setChoices] = useState<IndexBuildChoice[]>([]);
  const [selected, setSelected] = useState<string[]>([]);
  const [partialAllowed, setPartialAllowed] = useState<string[]>([]);
  const [budgets, setBudgets] = useState<Record<Kind, BudgetDraft>>({retrieval: DEFAULT_RETRIEVAL_DRAFT, study: DEFAULT_LEARNING_DRAFT});
  const defaults = useRef(budgets);
  const pending = useRef(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [build, setBuild] = useState<IndexBuildView | null>(null);
  const [catalogRevision, setCatalogRevision] = useState(revision);
  const load = useCallback(async (id: string) => setBuild(await client.getIndexBuild(id)), [client]);
  useEffect(() => {
    if (!open) return;
    let current = true;
    void Promise.resolve().then(async () => {
      if (!current) return;
      setBusy(true); setError(""); setBuild(null);
      const [page, settings, jobs, grouped] = await Promise.all([client.listMaterials({limit: 100}), client.getBudgetSettings(), client.listJobs("manual_index_build"), client.getIndexBuildChoices()]);
      const rows = [...page.items];
      let cursor = page.next_cursor;
      while (cursor) {
        const more = await client.listMaterials({limit: 100, cursor});
        rows.push(...more.items); cursor = more.next_cursor;
      }
      if (!current) return;
      setAvailable(rows); setChoices(grouped.items);
      setSelected(Array.from(new Set(grouped.items.filter(c => c.ready && c.build_material_id && !c.requires_partial_ack).map(c => c.build_material_id!))));
      setPartialAllowed([]);
      setCatalogRevision(page.revision);
      const next = {retrieval: draftFromDefault(settings.retrieval_index, DEFAULT_RETRIEVAL_DRAFT), study: draftFromDefault(settings.learning_index, DEFAULT_LEARNING_DRAFT)};
      defaults.current = next; setBudgets(next);
      if (jobs.items.length) {
        const previous = await client.getIndexBuild(jobs.items[0].job_id);
        if (!current) return;
        setBuild(previous);
        setBudgets({retrieval: draftFromBudget(previous.budget.retrieval?.budget, next.retrieval), study: draftFromBudget(previous.budget.study?.budget, next.study)});
      }
    }).catch(failure => {if (current) setError(failure instanceof Error ? failure.message : t("subjectWorkbench.actionFailed"));})
      .finally(() => {if (current) setBusy(false);});
    return () => {current = false;};
  }, [open, client, load, t]);
  useEffect(() => {
    if (!open || !build || !["queued", "running"].includes(build.job.status)) return;
    const timer = window.setInterval(() => {void load(build.build_id).catch(f => setError(String(f)));}, 1000);
    return () => window.clearInterval(timer);
  }, [open, build, load]);
  const active = Boolean(build && ["queued", "running"].includes(build.job.status));
  const needsPartialAck = choices.some(choice => choice.requires_partial_ack && choice.build_material_id && selected.includes(choice.build_material_id) && !partialAllowed.includes(choice.build_material_id));
  const label = (value: string) => t(`subjectWorkbench.batchStatus_${value}`, {defaultValue: t("subjectWorkbench.batchReason_other")});
  const kindName = (kind: string) => t(kind === "study" ? "subjectWorkbench.indexBuildStudy" : "subjectWorkbench.indexBuildRetrieval");
  async function start(resume = false) {
    if (pending.current || (!resume && needsPartialAck)) return;
    pending.current = true; setBusy(true); setError("");
    try {
      const input = {retrievalBudget: budgetPayload(budgets.retrieval), studyBudget: budgetPayload(budgets.study)};
      const value = resume && build ? await client.resumeIndexBuild(build.build_id, input) : await client.createIndexBuild({
        expectedCatalogRevision: catalogRevision, materialIds: selected, indexTypes: types,
        allowPartialMaterialIds: partialAllowed.filter(id => selected.includes(id)), ...input,
      });
      setBuild(value);
      await load(value.build_id);
    } catch (failure) {setError(failure instanceof Error ? failure.message : t("subjectWorkbench.actionFailed"));}
    finally {pending.current = false; setBusy(false);}
  }
  async function cancel() {
    if (!build) return;
    try {
      const latest = (await client.getJob(build.build_id)).job;
      if (latest.can_cancel) await client.cancelJob(latest.job_id, latest.revision);
      await load(build.build_id);
    } catch (failure) {setError(failure instanceof Error ? failure.message : t("subjectWorkbench.actionFailed"));}
  }
  return <SubjectDialog open={open} onClose={onClose} title={t("subjectWorkbench.indexBuildTitle")} width="md" testId="index-build-dialog">
    <div className="space-y-3 p-4">
      <p className="text-xs opacity-70" data-testid="index-build-scope">{t("subjectWorkbench.indexBuildScope", {count: selected.length})}</p>
      <div className="max-h-48 space-y-1 overflow-y-auto rounded border p-2">
        {choices.map(choice => {
          const mid = choice.build_material_id;
          const material = available.find(m => m.material_id === mid);
          return <div key={choice.id} className="space-y-1 text-xs"><label className="flex items-start gap-2">
            <input type="checkbox" checked={Boolean(mid && selected.includes(mid))} disabled={busy || active || !choice.ready}
              onChange={() => mid && setSelected(ids => ids.includes(mid) ? ids.filter(id => id !== mid) : [...ids, mid])}
              data-testid={mid ? `index-material-${mid}` : `index-choice-${choice.id}`} />
            <span>{choice.kind === "lesson_signals" || choice.id.startsWith("lecture:") || choice.kind === "document_pair" ? choice.title : material?.presentation?.display_name || choice.title}
              {choice.kind === "document_pair" && <span className="block text-[var(--muted-foreground)]" data-testid="index-document-pair-notice">{choice.index_notice ?? t("subjectDocumentPairs.currentPrimaryNotice")}</span>}
              {choice.kind === "lesson_signals" && <span className="block text-[var(--muted-foreground)]">{t("subjectLessonSignals.indexChoice")}{choice.publication_status ? ` · ${t(`subjectLessonSignals.state_${choice.publication_status}`, {defaultValue: choice.publication_status})}` : ""}</span>}
              {!choice.ready && <span className="block text-[var(--muted-foreground)]">{choice.kind === "lesson_signals" ? t(`subjectLessonSignals.indexReason_${choice.reason}`, {defaultValue: t("subjectLessonSignals.indexUnavailable")}) : t("subjectWorkbench.lectureProjectionRequired")}</span>}
              {choice.warning && <span className="block text-amber-700 dark:text-amber-300">{t(`subjectLessonSignals.indexWarning_${choice.warning}`, {defaultValue: choice.warning})}</span>}
            </span>
          </label>{choice.requires_partial_ack && mid && selected.includes(mid) && <label className="ml-5 flex items-start gap-2 rounded border border-amber-500/50 p-2"><input type="checkbox" checked={partialAllowed.includes(mid)} disabled={busy || active} onChange={event => setPartialAllowed(ids => event.target.checked ? [...ids.filter(id => id !== mid), mid] : ids.filter(id => id !== mid))} data-testid={`index-partial-ack-${mid}`} /><span>{t("subjectLessonSignals.indexPartialAck")}</span></label>}</div>;
        })}
      </div>
      {(["retrieval", "study"] as Kind[]).map(kind => <section key={kind}>
        <label className="flex items-center gap-2 text-sm"><input type="checkbox" checked={types.includes(kind)} disabled={busy || active}
          onChange={() => setTypes(current => current.includes(kind) ? current.filter(v => v !== kind) : [...current, kind])}
          data-testid={`index-build-${kind}`} />{kindName(kind)}</label>
        {types.includes(kind) && <details className="mt-1 rounded border p-2 text-xs" data-testid={`index-budget-${kind}`}>
          <summary>{t("subjectWorkbench.indexBuildBudget", {kind: kindName(kind)})}</summary>
          <BudgetEditor testIdPrefix={`index-${kind}`} value={budgets[kind]} disabled={busy || active}
            onChange={next => setBudgets(old => ({...old, [kind]: next}))} />
          <button type="button" className="mt-2 rounded border px-2 py-1" disabled={busy || active}
            onClick={() => setBudgets(old => ({...old, [kind]: defaults.current[kind]}))}>{t("subjectWorkbench.documentBudgetRestore")}</button>
        </details>}
      </section>)}
      {error && <p className="text-sm text-rose-700" role="alert" data-testid="index-build-error">{error}</p>}
      <div className="flex flex-wrap gap-2">
        <button type="button" onClick={() => void start()} disabled={busy || active || !types.length || !selected.length || needsPartialAck}
          className="rounded bg-[var(--primary)] px-3 py-1.5 text-sm text-[var(--primary-foreground)] disabled:opacity-50" data-testid="index-build-start">{t("subjectWorkbench.indexBuildStart")}</button>
        {build?.job.can_retry && !active && <button type="button" onClick={() => void start(true)} disabled={busy}
          className="rounded border px-3 py-1.5 text-sm" data-testid="index-build-resume">{t("subjectWorkbench.batchRepairResume")}</button>}
        {active && <button type="button" onClick={() => void cancel()} className="rounded border px-3 py-1.5 text-sm" data-testid="index-build-cancel">{t("subjectWorkbench.cancel")}</button>}
      </div>
      {build && <div className="space-y-2 rounded border p-2 text-xs" data-testid="index-build-result">
        <div data-testid="index-build-id" data-build-id={build.build_id} data-status={build.job.status}>{label(build.job.phase)}</div>
        {build.job.error?.message && <p className="text-amber-700" role="alert">{build.job.error.message}</p>}
        {Object.entries(build.coverage ?? {}).map(([kind, coverage]) => <div key={kind} data-testid={`index-coverage-${kind}`}>
          <p className="font-medium">{kindName(kind)} · {t("subjectWorkbench.indexBuildCoverage", coverage)}</p>
          {coverage.materials.map(row => <p key={row.material_id}>{row.filename} · {t(`subjectWorkbench.indexSource_${row.state}`, {defaultValue: label(row.state)})}
            {" · "}{row.physical_total > 0 ? t("subjectWorkbench.indexBuildPages", {indexed: row.indexed_pages, eligible: row.eligible_pages, total: row.physical_total}) : t("subjectWorkbench.indexBuildBlocks", {count: row.indexed_blocks})}</p>)}
        </div>)}
        {Object.entries(build.errors ?? {}).map(([key, reason]) => <p key={key} className="text-amber-700">{kindName(key.split(":")[0])} · {t(`subjectWorkbench.batchReason_${reason}`, {defaultValue: t("subjectWorkbench.actionFailed")})}</p>)}
        {Object.entries(build.budget ?? {}).map(([kind, usage]) => <p key={kind}>{kindName(kind)} · {t("subjectWorkbench.batchUsage", {
          calls: usage.wire_calls, input: usage.actual_input_tokens ?? "—", output: usage.actual_output_tokens ?? "—",
        })}</p>)}
      </div>}
    </div>
  </SubjectDialog>;
}
