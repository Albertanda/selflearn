"use client";

import type {PageOrderPreview} from "@/lib/subject-workbench";
import {useCallback, useEffect, useMemo, useRef, useState} from "react";
import {useTranslation} from "react-i18next";

import type {MaterialView, SubjectWorkbenchClient} from "@/lib/subject-workbench";
import {
  pairRelationLabelKey,
  pairSourceStatusKey,
  type DocumentPairAlignmentUnit,
  type DocumentPairAlignmentView,
  type DocumentPairSourceUnit,
  type DocumentPairSourcesView,
  type DocumentPairView, type DocumentPairPlanResult,
} from "@/lib/subject-document-pairs";

type Props = {
  client: SubjectWorkbenchClient;
  document: DocumentPairView;
  materials: MaterialView[];
  onChanged: (document: DocumentPairView) => void;
  onDirty: (dirty: boolean) => void;
  onBusy: (busy: boolean) => void;
};

function copyUnits(units: DocumentPairAlignmentUnit[]): DocumentPairAlignmentUnit[] {
  return units.map(unit => ({...unit, sources: unit.sources.map(source => ({...source})),
    region_links: unit.region_links?.map(link => ({...link, pdf_bbox: [...link.pdf_bbox]}))}));
}

function unitLabel(unit: Pick<DocumentPairSourceUnit,"unit_kind"|"physical_number"|"hidden">, t: (key: string, options?: Record<string, unknown>) => string): string {
  if (unit.unit_kind === "slide") {
    return `${t("subjectDocumentPairs.slide", {slide: unit.physical_number})}${unit.hidden ? ` · ${t("subjectDocumentPairs.hidden")}` : ""}`;
  }
  return t("subjectDocumentPairs.page", {page: unit.physical_number});
}

function mapping(unit: DocumentPairAlignmentUnit) {
  return JSON.stringify([unit.relation, unit.sources.map(s => [s.unit_id,s.material_revision,s.source_sha256,s.text_revision,s.parse_signature,s.text_signature,s.bbox]), unit.region_links ?? []]);
}

function protectConfirmed(previous: DocumentPairAlignmentUnit[], proposal: DocumentPairAlignmentUnit[], lock: boolean) {
  const confirmed = previous.filter(u => u.status === "confirmed");
  const unchanged = new Map(confirmed.map(u => [mapping(u), u]));
  const bySource = new Map(proposal.flatMap(u => u.sources.map(s => [s.unit_id,s] as const)));
  const kept = lock ? confirmed.filter(u => u.sources.every(s => {
    const current = bySource.get(s.unit_id);
    return current && current.source_sha256 === s.source_sha256 && current.text_revision === s.text_revision
      && current.material_revision === s.material_revision && current.parse_signature === s.parse_signature && current.text_signature === s.text_signature;
  })) : [];
  if (kept.length === previous.length && kept.reduce((sum,u)=>sum+u.sources.length,0) === bySource.size) return previous;
  const occupied = new Set(kept.flatMap(u => u.sources.map(s => s.unit_id)));
  const result = [...kept];
  for (const proposed of proposal) {
    const free = proposed.sources.filter(s => !occupied.has(s.unit_id));
    if (free.length === proposed.sources.length) result.push(unchanged.get(mapping(proposed)) ?? proposed);
    else for (const source of free) result.push({...proposed, logical_unit_id: "lu_free_"+source.unit_id.replace(/[^a-zA-Z0-9_-]/g,"_"),
      relation:"unmatched", status:"proposed", sources:[{...source,bbox:null}], region_links:[], evidence:[], reasons:[]});
  }
  return result.sort((a,b)=> a.sources[0].physical_number-b.sources[0].physical_number).map((u,i)=>({...u,unit_order:i}));
}

export default function DocumentAlignmentPanel({client, document, materials, onChanged, onDirty, onBusy}: Props) {
  const {t} = useTranslation();
  const [sources, setSources] = useState<DocumentPairSourcesView | null>(null);
  const [alignmentView, setAlignmentView] = useState<DocumentPairAlignmentView | null>(null);
  const [units, setUnits] = useState<DocumentPairAlignmentUnit[]>([]);
  const [loading, setLoading] = useState(false);
  const [busy, setBusy] = useState(false);
  const [dirty, setDirty] = useState(false);
  const [error, setError] = useState("");
  const [orderPreview, setOrderPreview] = useState<PageOrderPreview | null>(null);
  const [replaceConfirmed, setReplaceConfirmed] = useState(false);
  const [preview,setPreview] = useState<DocumentPairPlanResult | null>(null);
  const [unlock,setUnlock] = useState(false);
  const [previewDigest,setPreviewDigest] = useState("");
  const sequence = useRef(0);
  const dirtyRef = useRef(false);
  const changeRef = useRef(onChanged);
  changeRef.current = onChanged;
  const [groupTargets, setGroupTargets] = useState<Record<string, string[]>>({});
  useEffect(() => {onBusy(busy); return () => onBusy(false);}, [busy, onBusy]);

  const doc = document;
  const load = useCallback(async () => {
    const ticket = ++sequence.current;
    setLoading(true);
    setError("");
    try {
      const [sourceView, alignment, latest] = await Promise.all([
        client.getDocumentPairSources(doc.document_id),
        client.getDocumentPairAlignment(doc.document_id),
        client.getDocumentPair(doc.document_id),
      ]);
      if (ticket !== sequence.current) return;
      setPreview(null); setPreviewDigest("");
      setOrderPreview(null);
      setSources(sourceView);
      setAlignmentView(alignment);
      setUnits(copyUnits(alignment.alignment?.units ?? []));
      setDirty(false);
      dirtyRef.current = false;
      onDirty(false);
      if (latest.revision !== doc.revision || latest.collection_revision !== doc.collection_revision) changeRef.current(latest);
    } catch (failure) {
      if (ticket === sequence.current) setError(failure instanceof Error ? failure.message : t("subjectWorkbench.actionFailed"));
    } finally {
      if (ticket === sequence.current) setLoading(false);
    }
  }, [client, doc.document_id, onDirty, t]);

  useEffect(() => {
    if (!dirtyRef.current) void load();
    return () => { sequence.current += 1; };
  }, [load, doc.revision]);

  function edit(next: DocumentPairAlignmentUnit[]) {
    sequence.current += 1;
    dirtyRef.current = true;
    setLoading(false);
    setUnits(next);
    setDirty(true);
    onDirty(true);
  }
  const unitBySource = useMemo(() => {
    const map = new Map<string, {unitIndex: number; sourceIndex: number; unit: DocumentPairAlignmentUnit; source: DocumentPairAlignmentUnit["sources"][number]}>();
    units.forEach((unit, unitIndex) => unit.sources.forEach((source, sourceIndex) => {
      map.set(`${source.variant_id}|${source.unit_id}`, {unitIndex, sourceIndex, unit, source});
    }));
    return map;
  }, [units]);

  async function pageOrder(replace: boolean, apply = false) {
    if (busy || (dirty && !window.confirm(t("subjectDocumentPairs.draftUnsaved")))) return;
    setBusy(true); setError("");
    const ticket = ++sequence.current;
    try {
      const result = await client.pairByPageOrder(doc.document_id, {expectedRevision: doc.collection_revision ?? "",
        expectedDocumentRevision: doc.revision, replaceConfirmed: replace, previewId: apply ? orderPreview?.preview_id : undefined});
      if (ticket !== sequence.current) return;
      if (apply && result.saved) {
        setOrderPreview(null); setPreview(null); setPreviewDigest("");
        dirtyRef.current = false; setDirty(false); onDirty(false);
        await load();
      } else {
        setPreview(null); setOrderPreview(result); setReplaceConfirmed(replace);
      }
    } catch (failure) {
      if (ticket === sequence.current) setError(failure instanceof Error ? failure.message : t("subjectWorkbench.actionFailed"));
    } finally { setBusy(false); }
  }

  async function plan() {
    if (busy) return;
    if (dirty && !window.confirm(t("subjectDocumentPairs.draftUnsaved"))) return;
    setBusy(true); setError("");
    const ticket = ++sequence.current;
    try {
      setOrderPreview(null);
      const result = await client.planDocumentPairAlignment(doc.document_id, {
        expectedRevision: doc.collection_revision ?? "",
        expectedDocumentRevision: doc.revision,
        expectedAlignmentRevision: alignmentView?.alignment?.revision ?? null,
      });
      if (result.preview) {
        if (ticket === sequence.current) {setPreview(result); setUnlock(false);}
        return;
      }
      const view = await client.getDocumentPairAlignment(doc.document_id);
      if (ticket !== sequence.current) return;
      setAlignmentView(view);
      setPreview(null); setPreviewDigest("");
      setUnits(copyUnits(result.alignment.units));
      dirtyRef.current = false; setDirty(false); onDirty(false);
      onChanged({...result.document, collection_revision: result.collection_revision});
    } catch (failure) {
      if (ticket !== sequence.current) return;
      setError(failure instanceof Error ? failure.message : t("subjectWorkbench.actionFailed"));
    } finally { if (ticket === sequence.current) setBusy(false); }
  }

  async function save(confirm: boolean) {
    const alignment = alignmentView?.alignment;
    if (!alignment || busy) return;
    setBusy(true); setError("");
    const ticket = ++sequence.current;
    try {
      const result = await client.saveDocumentPairAlignment(doc.document_id, {
        expectedRevision: doc.collection_revision ?? "",
        expectedDocumentRevision: doc.revision,
        expectedAlignmentRevision: alignment.revision,
        sourceSetDigest: previewDigest || alignment.source_set_digest,
        units,
        confirm,
      });
      const view = await client.getDocumentPairAlignment(doc.document_id);
      if (ticket !== sequence.current) return;
      setAlignmentView(view);
      setPreview(null); setPreviewDigest("");
      setUnits(copyUnits(result.alignment.units));
      dirtyRef.current = false; setDirty(false); onDirty(false);
      onChanged({...result.document, collection_revision: result.collection_revision});
    } catch (failure) {
      if (ticket !== sequence.current) return;
      setError(failure instanceof Error ? failure.message : t("subjectWorkbench.actionFailed"));
      // Preserve the draft and the error. Refresh is an explicit discard action.
    } finally { if (ticket === sequence.current) setBusy(false); }
  }

  function toggleConfirm(index: number) {
    edit(units.map((unit, at) => at === index
      ? {...unit, status: unit.status === "confirmed" ? "proposed" : "confirmed"}
      : unit));
  }

  function split(index: number) {
    const unit = units[index];
    const replacement = unit.sources.map(source => ({
      logical_unit_id: `lu_${source.unit_id}`,
      unit_order: 0,
      relation: "unmatched" as const,
      status: "proposed" as const,
      sources: [{...source, bbox: null}],
      region_links: [],
      evidence: [],
      reasons: ["user_mapping"],
    }));
    edit([...units.slice(0, index), ...replacement, ...units.slice(index + 1)]);
  }

  function rePair(index: number, key: string) {
    const unit = units[index];
    if (!key || unit.sources.length !== 1) return;
    const target = unitBySource.get(key);
    if (!target || target.unitIndex === index || target.unit.sources.length !== 1) return;
    const merged: DocumentPairAlignmentUnit = {
      logical_unit_id: unit.logical_unit_id,
      unit_order: unit.unit_order,
      relation: "one_to_one",
      status: "proposed",
      sources: [unit.sources[0], target.unit.sources[0]].map(source => ({...source, bbox: null})),
      evidence: [],
      reasons: ["user_mapping"],
    };
    const next = units
      .filter((_row, at) => at !== index && at !== target.unitIndex)
      .concat(merged)
      .map((row, order) => ({...row, unit_order: order}));
    edit(next);
  }

  function updateRegion(index: number, linkIndex: number, axis: number, value: string) {
    const number = value === "" ? null : Number(value);
    if (number !== null && !Number.isFinite(number)) return;
    edit(units.map((unit, at) => at !== index ? unit : {
      ...unit,
      status: "proposed",
      region_links: (unit.region_links ?? []).map((link, at) => {
        if (at !== linkIndex) return link;
        const bbox = [...link.pdf_bbox] as typeof link.pdf_bbox;
        bbox[axis] = number;
        return {...link, pdf_bbox: bbox};
      }),
    }));
  }

  function group(index: number) {
    const current = units[index];
    const targets = (groupTargets[current.logical_unit_id] ?? []).map(key => unitBySource.get(key));
    if (targets.length < 2 || targets.some(target => !target || target.unit.sources.length !== 1)) return;
    const members = [current.sources[0], ...targets.map(target => target!.source)];
    const pdf = members.filter(source => source.unit_kind === "page");
    const slides = members.filter(source => source.unit_kind === "slide");
    const merged: DocumentPairAlignmentUnit = {...current,
      relation: pdf.length === 1 ? "many_to_one" : "one_to_many", status: "proposed", sources: members,
      region_links: pdf.flatMap(p => slides.map(s => ({order: 0, pdf_unit_id: p.unit_id,
        pptx_unit_id: s.unit_id, pdf_bbox: [null, null, null, null] as [null, null, null, null]}))),
      evidence: [], reasons: ["user_mapping"]};
    const removed = new Set([index, ...targets.map(target => target!.unitIndex)]);
    edit([...units.filter((_u, at) => !removed.has(at)), merged].map((u, order) => ({...u, unit_order: order})));
    setGroupTargets({});
  }

  function moveSource(index: number, sourceIndex: number, delta: number) {
    const unit = units[index];
    const targetIndex = sourceIndex + delta;
    if (targetIndex < 0 || targetIndex >= unit.sources.length) return;
    if (unit.sources[targetIndex].unit_kind !== unit.sources[sourceIndex].unit_kind) return;
    const nextSources = unit.sources.map(source => ({...source}));
    [nextSources[sourceIndex], nextSources[targetIndex]] = [nextSources[targetIndex], nextSources[sourceIndex]];
    const multipleKind = unit.relation === "many_to_one" ? "slide" : "page";
    const orderIds = nextSources.filter(s => s.unit_kind === multipleKind).map(s => s.unit_id);
    const links = [...(unit.region_links ?? [])].sort((a, b) =>
      orderIds.indexOf(multipleKind === "slide" ? a.pptx_unit_id : a.pdf_unit_id)
      - orderIds.indexOf(multipleKind === "slide" ? b.pptx_unit_id : b.pdf_unit_id));
    edit(units.map((row, at) => at === index ? {...row, status: "proposed", sources: nextSources,
      region_links: links.map((link, order) => ({...link, order}))} : row));
  }

  const stale = Boolean(alignmentView?.stale || alignmentView?.state === "stale");
  const unavailable = !doc.primary_available || doc.state === "unavailable";
  const summary = alignmentView?.alignment?.summary;
  const sourceViews = [sources?.sources.pdf, sources?.sources.pptx].filter(Boolean);

  const proposed = useMemo(() => preview ? protectConfirmed(alignmentView?.alignment?.units ?? [], preview.alignment.units, !unlock) : [], [preview, alignmentView, unlock]);
  const mapped = new Set(proposed.map(mapping));
  const replaced = preview ? (alignmentView?.alignment?.units ?? []).filter(u => !mapped.has(mapping(u))) : [];
  return <div className="space-y-3" data-testid="document-alignment-panel">
    <div className="flex flex-wrap items-start justify-between gap-2">
      <div className="min-w-0">
        <p className="text-xs font-medium" data-testid="document-pair-notice">{t("subjectDocumentPairs.currentPrimaryNotice")}</p>
        <p className="text-[11px] text-[var(--muted-foreground)]">{t("subjectDocumentPairs.planHint")}</p>
      </div>
      <div className="flex flex-wrap gap-2">
        <button type="button" className="rounded border px-2 py-1 text-xs" disabled={busy || loading}
          data-testid="document-alignment-reload" onClick={() => {
            if (dirty && !window.confirm(t("subjectDocumentPairs.draftUnsaved"))) return;
            void load();
          }}>{t("subjectDocumentPairs.reload")}</button>
        <button type="button" onClick={() => void pageOrder(false)} disabled={busy || loading || unavailable}
          className="rounded border px-2 py-1 text-xs disabled:opacity-40" data-testid="document-alignment-page-order">
          {t("subjectDocumentPairs.byPageOrder")}
        </button>
        <button type="button" onClick={() => {setOrderPreview(null); void plan();}} disabled={busy || loading || unavailable}
          className="rounded border px-2 py-1 text-xs disabled:opacity-40" data-testid="document-alignment-plan">
          {alignmentView?.available ? t("subjectDocumentPairs.replan") : t("subjectDocumentPairs.plan")}
        </button>
        <button type="button" onClick={() => void save(false)} disabled={busy || !!preview || !dirty || (stale && !previewDigest) || unavailable}
          className="rounded bg-[var(--primary)] px-2 py-1 text-xs text-[var(--primary-foreground)] disabled:opacity-40" data-testid="document-alignment-save">
          {busy ? t("subjectDocumentPairs.saving") : t("subjectDocumentPairs.save")}
        </button>
        <button type="button" onClick={() => void save(true)} disabled={busy || !!preview || (stale && !previewDigest) || unavailable || !alignmentView?.available || units.some(u=>u.status!=="confirmed" && u.reasons.includes("possible_reorder"))}
          className="rounded border border-emerald-500/60 px-2 py-1 text-xs text-emerald-700 disabled:opacity-40 dark:text-emerald-300" data-testid="document-alignment-confirm-all">
          {t("subjectDocumentPairs.confirmAll")}
        </button>
      </div>
    </div>
    {orderPreview && <section className="space-y-2 rounded border p-3 text-xs" data-testid="document-page-order-preview">
      <p>{t("subjectDocumentPairs.pageOrderCounts",orderPreview)}</p>
      {!!orderPreview.hidden.length && <p>{t("subjectDocumentPairs.pageOrderHidden",{pages:orderPreview.hidden.join(", ")})}</p>}
      {orderPreview.different_revision && <p>{t("subjectDocumentPairs.pageOrderRevision")}</p>}
      <label className="flex items-center gap-2"><input type="checkbox" checked={replaceConfirmed} disabled={busy}
        onChange={e=>void pageOrder(e.target.checked)}/>{t("subjectDocumentPairs.pageOrderReplace")}</label>
      <button type="button" className="rounded border px-2 py-1" disabled={busy} onClick={()=>void pageOrder(replaceConfirmed,true)}>
        {t("subjectDocumentPairs.pageOrderApply")}</button>
      <button type="button" className="ml-2 px-2" onClick={()=>setOrderPreview(null)}>{t("subjectDocumentPairs.pageOrderCancel")}</button>
    </section>}
    {unavailable && <p className="rounded border border-red-500/40 bg-red-500/10 p-2 text-xs text-red-700 dark:text-red-300" role="alert" data-testid="document-pair-unavailable">{t("subjectDocumentPairs.sourceUnavailable")}</p>}
    {stale && <p className="rounded border border-amber-500/40 bg-amber-500/10 p-2 text-xs text-amber-800 dark:text-amber-200" role="alert" data-testid="document-alignment-stale">{t("subjectDocumentPairs.staleWarning")}</p>}
    {error && <p className="text-sm text-rose-700" role="alert" data-testid="document-alignment-error">{error}</p>}
    {summary && <p className="text-xs text-[var(--muted-foreground)]" data-testid="document-alignment-summary">
      {t("subjectDocumentPairs.summary", {total: summary.total, confirmed: summary.confirmed, proposed: summary.proposed, ambiguous: summary.ambiguous, unmatched: summary.unmatched})}
    </p>}

    {preview && <div className="rounded border p-2 text-xs" data-testid="alignment-preview">
      <label><input type="checkbox" checked={unlock} onChange={e=>setUnlock(e.target.checked)} /> {t("pairReview.unlock")}</label>
      <p>{t("pairReview.diff",{kept:(alignmentView?.alignment?.units.length ?? 0)-replaced.length,changed:replaced.length,
        affected:replaced.reduce((n,u)=>n+(preview.selected_counts?.[u.logical_unit_id] ?? 0),0)})}</p>
      <details><summary>{t("pairReview.details")}</summary>{replaced.map(u=><p key={"old-"+u.logical_unit_id}>{t("pairReview.previous")} · {u.sources.map(s=>unitLabel(s,t)).join(" ↔ ")}</p>)}{proposed.map(u=><div key={u.logical_unit_id}>{u.sources.map(s=>unitLabel(s,t)).join(" ↔ ")} · {t("pairReview."+((alignmentView?.alignment?.units ?? []).some(old=>mapping(old)===mapping(u))?"kept":"changed"))}</div>)}</details>
      <button type="button" className="rounded border p-1" onClick={()=>{setPreviewDigest(preview.alignment.source_set_digest);edit(proposed);setPreview(null);}}>{t("pairReview.applyDraft")}</button>
      <button type="button" className="ml-2" onClick={()=>setPreview(null)}>{t("pairReview.cancel")}</button>
    </div>}
    {loading && <p className="text-xs opacity-70">{t("subjectDocumentPairs.loading")}</p>}
    {!loading && !units.length && <p className="rounded border p-3 text-xs text-[var(--muted-foreground)]" data-testid="document-alignment-empty">{t("subjectDocumentPairs.emptyAlignment")}</p>}

    <div className="space-y-2" data-testid="document-alignment-units">
      {units.map((unit, index) => {
        const pdfSources = unit.sources.filter(source => source.unit_kind === "page");
        const slideSources = unit.sources.filter(source => source.unit_kind === "slide");
        const otherVariant = unit.sources[0]?.unit_kind === "page" ? "slide" : "page";
        const targetKey = unit.sources.length === 1 ? Array.from(unitBySource.entries()).find(([_key, value]) =>
          value.unit.sources.length === 1 && value.unit.sources[0].unit_kind === otherVariant
        )?.[0] ?? "" : "";
        return <section key={unit.logical_unit_id} className="rounded border p-2 text-xs" data-testid="document-alignment-unit" data-relation={unit.relation} data-status={unit.status}>
          <div className="flex flex-wrap items-center gap-2">
            <span className="rounded-full border px-2 py-0.5 font-medium" data-testid="document-alignment-relation">{t(pairRelationLabelKey(unit.relation))}</span>
            <span className={`rounded-full px-2 py-0.5 ${unit.status === "confirmed" ? "bg-emerald-500/15 text-emerald-700 dark:text-emerald-300" : unit.status === "ambiguous" ? "bg-amber-500/15 text-amber-700 dark:text-amber-300" : "bg-[var(--muted)] text-[var(--muted-foreground)]"}`} data-testid="document-alignment-status">
              {t(`subjectDocumentPairs.status_${unit.status}`)}
            </span>
            <span className="text-[11px] text-[var(--muted-foreground)]">{unit.logical_unit_id}</span>
            <label className="ml-auto flex items-center gap-1">
              <input type="checkbox" checked={unit.status === "confirmed"} disabled={busy || !!preview || (stale && !previewDigest) || unavailable}
                onChange={() => toggleConfirm(index)} data-testid="document-alignment-confirm" />
              {t("subjectDocumentPairs.confirmUnit")}
            </label>
          </div>
          {unit.evidence.filter(e=>["possible_reorder","page_order_only","page_content_support"].includes(e.kind ?? "")).map(e=>
            <div key={e.kind}>{t("pairReview."+e.kind,{slide:e.alternative_slide})}
              {typeof e.alternative_slide === "number" && <details><summary>{t("pairReview.alternative")}</summary>
                <p className="whitespace-pre-wrap">{sources?.sources.pptx?.units.find(s=>s.physical_number===e.alternative_slide)?.text_preview}</p>
              </details>}
            </div>)}
          <div className="mt-2 space-y-1">
            {unit.sources.map((source, sourceIndex) => {
              const sourceView = sourceViews.find(view => view?.variant_id === source.variant_id) as DocumentPairSourcesView["sources"]["pdf"] | undefined;
              const raw = sourceView?.units.find(row => row.unit_id === source.unit_id);
              return <div key={`${source.variant_id}|${source.unit_id}`} className="rounded border border-[var(--border)] p-1.5" data-testid="document-alignment-source">
                <div className="flex flex-wrap items-center gap-2">
                  <span className="font-medium">{source.unit_kind === "page" ? "PDF" : "PPTX"} · {source.unit_kind === "page" ? t("subjectDocumentPairs.page", {page: source.physical_number}) : t("subjectDocumentPairs.slide", {slide: source.physical_number})}</span>
                  {source.hidden && <span className="text-amber-700 dark:text-amber-300">{t("subjectDocumentPairs.hidden")}</span>}
                  {raw && <span className="text-[var(--muted-foreground)]">{t(pairSourceStatusKey(raw.status))}</span>}
                  {unit.sources.length > 1 && <span className="ml-auto flex gap-1">
                    <button type="button" className="rounded border px-1" disabled={busy || !!preview || sourceIndex === 0 || unit.sources[sourceIndex - 1]?.unit_kind !== source.unit_kind} onClick={() => moveSource(index, sourceIndex, -1)} data-testid="document-alignment-order-up" aria-label={t("subjectDocumentPairs.orderUp")}>↑</button>
                    <button type="button" className="rounded border px-1" disabled={busy || !!preview || sourceIndex >= unit.sources.length - 1 || unit.sources[sourceIndex + 1]?.unit_kind !== source.unit_kind} onClick={() => moveSource(index, sourceIndex, 1)} data-testid="document-alignment-order-down" aria-label={t("subjectDocumentPairs.orderDown")}>↓</button>
                  </span>}
                </div>
                {raw && <p className="mt-0.5 line-clamp-2 text-[11px] text-[var(--muted-foreground)]">{raw.text_preview || raw.reason || "—"}</p>}
              </div>;
            })}
            {(unit.region_links ?? []).map((link, linkIndex) => {
              const p = unit.sources.find(s => s.unit_id === link.pdf_unit_id);
              const s = unit.sources.find(s => s.unit_id === link.pptx_unit_id);
              return <div key={`${link.pdf_unit_id}|${link.pptx_unit_id}`} className="mt-1 rounded border p-2" data-testid="document-alignment-bbox">
                <p>{t("subjectDocumentPairs.regionLink", {page: p?.physical_number, slide: s?.physical_number})}</p>
                <div className="mt-1 flex flex-wrap gap-1">
                  {link.pdf_bbox.map((value, axis) => <input key={axis} type="number" min={0} max={1} step={0.01} value={value ?? ""}
                    onChange={event => updateRegion(index, linkIndex, axis, event.target.value)} disabled={busy || !!preview || (stale && !previewDigest) || unavailable}
                    aria-label={`bbox-${axis}`} placeholder={["x0", "y0", "x1", "y1"][axis]} className="w-16 rounded border px-1 py-0.5" />)}
                </div>
              </div>;
            })}
          </div>
          <div className="mt-2 flex flex-wrap items-center gap-2">
            <button type="button" className="rounded border px-2 py-0.5" disabled={busy || !!preview || (stale && !previewDigest) || unavailable}
              onClick={() => split(index)} data-testid="document-alignment-split">{t("subjectDocumentPairs.splitUnmatched")}</button>
            {unit.sources.length === 1 && targetKey && <label className="flex items-center gap-1">
              {t("subjectDocumentPairs.pairWith")}
              <select className="rounded border px-1 py-0.5" defaultValue="" disabled={busy || !!preview || (stale && !previewDigest) || unavailable}
                onChange={event => { rePair(index, event.target.value); event.currentTarget.value = ""; }} data-testid="document-alignment-repair">
                <option value="">{t("subjectDocumentPairs.selectTarget")}</option>
                {Array.from(unitBySource.entries()).filter(([_key, value]) => value.unit.sources.length === 1 && value.unit.sources[0].unit_kind !== unit.sources[0].unit_kind).map(([key, value]) =>
                  <option key={key} value={key}>{value.unit.sources[0].unit_kind === "page" ? t("subjectDocumentPairs.page", {page: value.unit.sources[0].physical_number}) : t("subjectDocumentPairs.slide", {slide: value.unit.sources[0].physical_number})}</option>)}
              </select>
            </label>}
            {unit.sources.length === 1 && <details className="w-full rounded border p-2">
              <summary>{t("subjectDocumentPairs.manualGroup")}</summary>
              <p className="my-1 text-[var(--muted-foreground)]">{t("subjectDocumentPairs.manualRegionHint")}</p>
              <div className="max-h-40 overflow-y-auto">
                {Array.from(unitBySource.entries()).filter(([_key, value]) => value.unit.sources.length === 1 && value.source.unit_kind !== unit.sources[0].unit_kind).map(([key, value]) =>
                  <label key={key} className="flex gap-2 p-1"><input type="checkbox" data-testid="document-alignment-group-target" disabled={busy || !!preview || (stale && !previewDigest) || unavailable}
                    checked={(groupTargets[unit.logical_unit_id] ?? []).includes(key)} onChange={event => setGroupTargets(current => ({...current,
                      [unit.logical_unit_id]: event.target.checked ? [...(current[unit.logical_unit_id] ?? []), key]
                        : (current[unit.logical_unit_id] ?? []).filter(k => k !== key)}))} />
                    {value.source.unit_kind === "page" ? t("subjectDocumentPairs.page", {page: value.source.physical_number}) : t("subjectDocumentPairs.slide", {slide: value.source.physical_number})}</label>)}
              </div>
              <button type="button" data-testid="document-alignment-group" className="mt-1 rounded border px-2 py-1" disabled={busy || stale || unavailable || (groupTargets[unit.logical_unit_id]?.length ?? 0) < 2}
                onClick={() => group(index)}>{t("subjectDocumentPairs.groupSelected")}</button>
            </details>}
          </div>
        </section>;
      })}
    </div>

    <details className="rounded border p-2 text-xs" data-testid="document-pair-source-list">
      <summary className="cursor-pointer font-medium">{t("subjectDocumentPairs.sourcesTitle")}</summary>
      <div className="mt-2 grid gap-3 md:grid-cols-2">
        {sourceViews.map(view => view && <section key={view.variant_id} data-testid={`document-pair-source-${view.format}`}>
          <p className="font-medium">{view.format === "pdf" ? "PDF" : "PPTX"} · {view.filename} · {view.unit_count}{view.total !== null ? ` / ${view.total}` : ""}</p>
          <ul className="mt-1 max-h-48 space-y-0.5 overflow-y-auto">
            {view.units.map(unit => <li key={unit.unit_id} className="flex gap-2" data-testid="document-pair-source-unit">
              <span className="shrink-0">{unitLabel(unit, t)}</span>
              <span className="text-[var(--muted-foreground)]">{t(pairSourceStatusKey(unit.status))}{unit.reason ? ` · ${unit.reason}` : ""}</span>
            </li>)}
          </ul>
        </section>)}
      </div>
    </details>
  </div>;
}
