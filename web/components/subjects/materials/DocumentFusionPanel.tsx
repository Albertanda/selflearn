"use client";

import {memo, useCallback, useEffect, useMemo, useRef, useState} from "react";
import {readingParts, suspectSubscript} from "@/lib/subject-typography";
import useFusionDraft, {matchesEntry, alreadyApplied} from "./useFusionDraft";
import SubjectTextRenderer from "@/components/subjects/SubjectTextRenderer";
import DocumentQualityReview from "./DocumentQualityReview";
import DocumentBudgetEditor, {documentDefaultBudget} from "./DocumentBudgetEditor";
import {budgetPayload, type BudgetDraft} from "@/components/subjects/learning/BudgetEditor";
import {useTranslation} from "react-i18next";

import type {SubjectWorkbenchClient} from "@/lib/subject-workbench";
import type {
  DocumentFusionJob,
  DocumentFusionSegment, DocumentFusionUnit, FusionChange,
  DocumentFusionView,
  DocumentPairView,
} from "@/lib/subject-document-pairs";

type Props = {
  client: SubjectWorkbenchClient;
  document: DocumentPairView;
  materials: {material_id: string; filename: string}[];
  onChanged?: () => void;
  onPreview: (materialId: string, page?: number) => void;
  onDirty: (dirty: boolean) => void;
  onBusy: (busy: boolean) => void;
};

function variantLabel(segment: DocumentFusionSegment, variantId: string, materials: Props["materials"]): string {
  const source = segment.sources.find(row => row.variant_id === variantId);
  if (!source) return "来源";
  const material = materials.find(row => row.material_id === source.material_id);
  const name = material?.filename ?? source.material_id;
  return `${source.unit_kind === "page" ? "PDF" : "PPTX"} · 第${source.physical_number}页 · ${name}`;
}

const CandidateText = memo(function CandidateText({text, structuredOCR=false}: {text: string; structuredOCR?: boolean}) {
  return <div data-testid="fusion-candidate-body" className="[&_.katex-display]:w-max [&_.katex-display]:min-w-full min-w-0 max-w-full overflow-x-auto overscroll-x-contain text-left [overflow-wrap:anywhere]" tabIndex={0}>
    {(structuredOCR ? readingParts(text) : [{text}]).map((part,i) =>
      "text" in part ? <SubjectTextRenderer key={i} content={part.text} variant="compact" /> :
        <table key={i} className="my-2 border-collapse text-left"><tbody>
          {part.rows.map((row,r) => <tr key={r}>{row.map((cell,c) => {
            const Cell = cell.header ? "th" : "td";
            return <Cell key={c} className="border p-2 align-top"><SubjectTextRenderer content={cell.text} variant="compact" /></Cell>;
          })}</tr>)}
        </tbody></table>)}

  </div>;
});

type UnitHandlers = {
  pixels:(mid:string,page:number,signal:AbortSignal)=>ReturnType<SubjectWorkbenchClient["getPairPixels"]>;
  choose: (segment:DocumentFusionSegment, candidateId:string)=>void;
  visual: (segment:DocumentFusionSegment)=>Promise<void>;
  openSource: (id:string,page?:number)=>void;
  edit: (segment:DocumentFusionSegment,text:string)=>void;
  revoke: (segment:DocumentFusionSegment)=>void;
  reset: (segment:DocumentFusionSegment)=>void;
};

type UnitProps = {
  unit: DocumentFusionUnit; materials: Props["materials"];
  entries: Record<string,{change:FusionChange}>; disabled:boolean; visualRunning:boolean;
  handlers: {current:UnitHandlers};
};

function SourceColumn({segment, variant, materials, entry, disabled, handlers}: {
  segment:DocumentFusionSegment; variant:string; materials:Props["materials"]; entry?:{change:FusionChange};
  disabled:boolean; handlers:UnitProps["handlers"];
}) {
  const {t} = useTranslation();
  const options = segment.candidates.filter(c=>c.variant_id===variant);
  const source = segment.sources.find(s=>s.variant_id===variant);
  const [view, setView] = useState("");
  const [showAll, setShowAll] = useState(false);
  const [showRaw, setShowRaw] = useState(false);
  const [showImage, setShowImage] = useState(false);
  const [image, setImage] = useState<{url:string;scope:string|null}|null>(null);
  const [error, setError] = useState("");
  const mid=source?.material_id, page=source?.physical_number;
  useEffect(()=>{
    if (!showImage || !mid || !page) return;
    const controller = new AbortController();
    let url="";
    setImage(null); setError("");
    handlers.current.pixels(mid,page,controller.signal).then(result=>{
      if(controller.signal.aborted) return;
      url=URL.createObjectURL(result.blob); setImage({url,scope:result.scope});
    }).catch(e=>{if(!controller.signal.aborted) setError(String(e.message || e));});
    return ()=>{controller.abort(); if(url) URL.revokeObjectURL(url);};
  },[showImage,mid,page,handlers]);
  const saved = entry ? (entry.change.action==="select" ? entry.change.candidate_id : "") : segment.selection?.source_candidate_ids[0];
  const candidate = options.find(c=>c.candidate_id===view) ?? options.find(c=>c.candidate_id===saved) ?? options[0];
  // Keep the adopted and previewed candidates visible even beyond the first page.
  const visibleOptions = showAll ? options : options.filter((c, i) => i < 16 || c.candidate_id === saved || c === candidate);
  const selected=!!candidate && candidate.candidate_id===saved;
  return <div className={`flex min-w-0 flex-col gap-2 rounded border p-2 text-xs ${selected ? "border-emerald-600 bg-emerald-50" : ""}`}>
    <div className="flex flex-wrap items-start justify-between gap-1">
      <span className="min-w-0 break-all font-medium">{variantLabel(segment,variant,materials)}</span>
      {candidate && <button type="button" aria-pressed={selected} disabled={disabled}
        className="rounded border px-2 py-1 disabled:opacity-40" data-testid="document-fusion-candidate"
        onClick={()=>handlers.current.choose(segment,candidate.candidate_id)}>{t(selected?"pairReview.chosen":"pairReview.choose")}</button>}
    </div>
    {options.length===1 && candidate?.method==="cached_ocr" && <span>{t(candidate.quality_flags.includes("current_ocr")?"pairReview.cached":"pairReview.historical")}</span>}
    {options.length>1 && <select className="max-w-full self-start rounded border" aria-label={t("pairReview.reading")}
      value={candidate?.candidate_id} onChange={e=>setView(e.target.value)}>
      {visibleOptions.map((c,i)=><option key={c.candidate_id} value={c.candidate_id}>{i+1} · {t(c.method==="cached_ocr" ?
        (c.quality_flags.includes("current_ocr")?"pairReview.cached":"pairReview.historical") :
        c.parser_origin?"pairReview.original":["vision_candidate","quality_candidate"].includes(c.method)?"pairReview.supplement":"pairReview.current")}</option>)}
    </select>}
    {options.length > 16 && <button type="button" className="self-start underline" onClick={() => setShowAll(!showAll)}>{t(showAll?"pairReview.less":"pairReview.more", {count:options.length})}</button>}
    {candidate && <p className="break-words text-xs opacity-80">{t(selected?"pairReview.viewAdopted":"pairReview.viewOther")} · {t(candidate.source_unit_refs.some(r=>r.bbox)?"pairReview.region":"pairReview.page")}
      {" · "}{candidate.reading_origin ? [candidate.reading_origin.engine,candidate.reading_origin.model || t("pairReview.configUnknown"),candidate.reading_origin.configuration?.slice(0,12)].filter(Boolean).join(" / ") : candidate.parser_origin ? [candidate.parser_origin.engine,candidate.parser_origin.model_version,candidate.parser_origin.parser_signature].filter(Boolean).join(" / ") :
        candidate.method === "cached_ocr" ? t(candidate.quality_flags.includes("current_ocr")?"pairReview.cached":"pairReview.historical") : t("pairReview.configUnknown")}</p>}
    {candidate ? <><CandidateText text={candidate.text} structuredOCR={candidate.method==="cached_ocr"}/>
      {suspectSubscript(candidate.text) && <p className="text-amber-700">{t("pairReview.suspectSub")}</p>}
      <button type="button" className="self-start underline" aria-expanded={showRaw} onClick={()=>setShowRaw(!showRaw)}>{t("pairReview.raw")}</button>
      {showRaw && <pre className="max-w-full overflow-x-auto whitespace-pre-wrap">{candidate.text}</pre>}</>
      : <p>{t("pairReview."+(segment.source_readiness?.[variant] ?? "noReading"))}</p>}
    {source && <button type="button" className="self-start underline" aria-expanded={showImage} onClick={()=>setShowImage(!showImage)}>{t("pairReview.sourceImage")}</button>}
    {showImage && (image ? <figure><img src={image.url} className="max-w-full" alt={t("pairReview.sourceImage")}/>
      {image.scope==="picture" && <figcaption>{t("pairReview.pictureArea")}</figcaption>}</figure> : <p role="status">{error || t("pairReview.loadingImage")}</p>)}
  </div>;
}

const FusionUnit = memo(function FusionUnit({unit,materials,entries,disabled,visualRunning,handlers}:UnitProps) {
  const {t} = useTranslation();
  return <div key={unit.logical_unit_id} className="rounded border p-2" data-testid="document-fusion-unit">
        <div className="flex items-center justify-between text-xs">
          <span className="font-medium">{t("subjectDocumentPairs.fusionUnit", {number: unit.unit_order + 1})} · {unit.relation} · {t("subjectDocumentPairs." + unit.alignment_status, {defaultValue: unit.alignment_status})}</span>
          <span className={unit.segments.every(seg => entries[seg.segment_id] ? entries[seg.segment_id].change.action !== "revoke" : !!seg.selection) ? "text-emerald-700" : "text-amber-700"}>
            {unit.segments.every(seg => entries[seg.segment_id] ? entries[seg.segment_id].change.action !== "revoke" : !!seg.selection) ? t("subjectDocumentPairs.fusionAdopted") : t("subjectDocumentPairs.fusionNeedsReview")}
          </span>
        </div>
        {unit.segments.map(segment => <div key={segment.segment_id} id={`fusion-segment-${segment.segment_id}`} tabIndex={-1} className="mt-2 border-t pt-2" data-testid="document-fusion-segment">
          <div className="flex flex-wrap gap-2 text-[11px] opacity-70">
            {segment.sources.map(source => <button type="button" className="underline" onClick={() => handlers.current.openSource(source.material_id, source.physical_number)} key={`${source.variant_id}:${source.unit_id}`}>
              {source.unit_kind === "page" ? "PDF" : "PPTX"} #{source.physical_number}
            </button>)}
            {segment.region_links.length > 1 && <span>{t("subjectDocumentPairs.fusionRegions", {count: segment.region_links.length})}</span>}
          </div>
          {segment.conflicts.filter(row => row.state === "unresolved").map(row => {
            const previouslyMissing = row.category === "missing" && segment.sources.length > 1
              && segment.sources.every(ref => segment.candidates.some(c => c.variant_id === ref.variant_id));
            return <p key={row.conflict_id}
            className={row.critical ? "mt-1 text-xs text-red-600" : "mt-1 text-xs text-amber-700"}
            data-testid="document-fusion-conflict">
            {t("subjectDocumentPairs.fusionConflict_" + (previouslyMissing ? "coverage_gap" : row.category), {defaultValue: t("subjectDocumentPairs.fusionNeedsReview")})} · {previouslyMissing ? t("pairReview.checkBothSources") : row.reason}
          </p>;})}
          <div className="mt-2 grid gap-2 md:grid-cols-2">
            {Array.from(new Set([...segment.sources.map(s=>s.variant_id), ...segment.candidates.map(c=>c.variant_id)])).map(variant=>
              <SourceColumn key={variant} segment={segment} variant={variant} materials={materials}
                entry={entries[segment.segment_id]} disabled={disabled || !unit.eligible} handlers={handlers}/>)}
          </div>
          {segment.selection?.decision === "user_edited" && <p className="mt-1 text-xs text-emerald-700">{t("subjectDocumentPairs.fusionHumanEdited")}</p>}
          <div className="mt-2 flex flex-wrap items-center gap-2">
            <textarea className="min-h-[4rem] flex-1 rounded border p-2 text-xs" disabled={disabled || !unit.eligible}
              value={entries[segment.segment_id]?.change.action==="edit" ? (entries[segment.segment_id].change as {text:string}).text : ""}
              placeholder={t("subjectDocumentPairs.fusionManualPlaceholder")}
              onChange={e=>handlers.current.edit(segment,e.target.value)} data-testid="document-fusion-manual"/>
            {entries[segment.segment_id] && <button type="button" className="underline text-xs" disabled={disabled}
              onClick={()=>handlers.current.reset(segment)}>{t("pairReview.resetChoice")}</button>}
            <button type="button" className="rounded border px-2 py-1 text-xs" disabled={disabled || !unit.eligible || !(segment.selection || entries[segment.segment_id])}
              onClick={()=>handlers.current.revoke(segment)}>{t("pairReview.revoke")}</button>
            <button type="button" className="rounded border px-2 py-1 text-xs disabled:opacity-40"
              disabled={disabled || visualRunning} onClick={() => void handlers.current.visual(segment)}
              data-testid="document-fusion-visual">{t("subjectDocumentPairs.fusionVisual")}</button>
          </div>
        </div>)}
      </div>;
}, (a,b)=>a.unit===b.unit && a.materials===b.materials && a.disabled===b.disabled &&
    a.visualRunning===b.visualRunning && a.handlers===b.handlers &&
    a.unit.segments.every(s=>a.entries[s.segment_id]===b.entries[s.segment_id]));

const QualityPanel = memo(DocumentQualityReview);

export default function DocumentFusionPanel({client, document, materials, onChanged, onPreview, onDirty, onBusy}: Props) {
  const {t} = useTranslation();
  const [fusion, setFusion] = useState<DocumentFusionView | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const local = useFusionDraft(client.subjectId, document.document_id);
  const entries=local.draft.entries;
  const count=Object.keys(entries).length;
  const segments=useMemo(()=>new Map(fusion?.units.flatMap(u=>u.segments.map(s=>[s.segment_id,s] as const)) ?? []),[fusion]);
  const conflicts=useMemo(()=>Object.entries(entries).filter(([id,e])=>{
    const s=segments.get(id);
    return !!fusion && !matchesEntry(e,s);
  }),[entries,segments,fusion]);
  const [acceptPartial, setAcceptPartial] = useState(false);
  const [confirmReplace, setConfirmReplace] = useState(false);
  const [job, setJob] = useState<DocumentFusionJob | null>(null);
  const [visualBudget, setVisualBudget] = useState<BudgetDraft | null>(null);
  const [qualityDirty, setQualityDirty] = useState(false);

  const generation = useRef(0);
  const readTicket = useRef(0);
  const dirty = count > 0 || qualityDirty;
  const flight = useRef(false);
  const changed = useRef(onChanged); changed.current = onChanged;
  useEffect(() => {onDirty(local.unsafe || qualityDirty); return () => onDirty(false);}, [local.unsafe, qualityDirty, onDirty]);
  useEffect(() => {onBusy(busy); return () => onBusy(false);}, [busy, onBusy]);

  async function load(signal?: AbortSignal, reconcile = false) {
    const ticket = ++readTicket.current, owner = generation.current;
    try {
      const next = reconcile && client.reconcileDocumentFusionReadings ? await client.reconcileDocumentFusionReadings(document.document_id, signal) : await client.getDocumentFusion(document.document_id, signal);
      if (signal?.aborted || owner !== generation.current || ticket !== readTicket.current) return;
      setFusion(next);
      if (next.latest_visual_job) setJob(next.latest_visual_job);
    } catch (failure) {
      if (!signal?.aborted && owner === generation.current && ticket === readTicket.current)
        setError(failure instanceof Error ? failure.message : t("subjectDocumentPairs.fusionLoadFailed"));
    }
  }

  useEffect(() => {
    ++generation.current;
    setFusion(null); setJob(null); setError("");
    const controller = new AbortController();
    void load(controller.signal, true);
    return () => {++generation.current; ++readTicket.current; controller.abort();};
  }, [client, document.document_id]);
  const lastDocument = useRef([document.document_id,document.revision]);
  useEffect(()=>{
    const [id,revision]=lastDocument.current;
    lastDocument.current=[document.document_id,document.revision];
    if(id===document.document_id && revision!==document.revision)void load();
  },[document.document_id,document.revision]);

  async function run(action: () => Promise<unknown>, after?: (result: unknown) => void) {
    if (flight.current) return;
    const owner = generation.current;
    flight.current = true; setBusy(true); setError("");
    try {
      const result = await action();
      if (owner !== generation.current) return;
      after?.(result);
      await load();
      if (owner === generation.current) changed.current?.();
    } catch (failure) {
      if (owner === generation.current) setError(failure instanceof Error ? failure.message : t("subjectDocumentPairs.fusionActionFailed"));
    } finally {flight.current = false; if (owner === generation.current) setBusy(false);}
  }

  async function build() {
    if (!document.alignment.revision) return;
    if (dirty && !window.confirm(t("subjectDocumentPairs.draftUnsaved"))) return;
    await run(() => client.buildDocumentFusion(document.document_id, {
      expectedRevision: document.collection_revision ?? "", expectedDocumentRevision: document.revision,
      expectedAlignmentRevision: document.alignment.revision!, expectedFusionRevision: fusion?.fusion_revision,
    }));
  }
  function choose(segment:DocumentFusionSegment,candidateId:string) {
    if(fusion)local.stage({action:"select",candidate_id:candidateId,logical_unit_id:segment.logical_unit_id,segment_id:segment.segment_id},segment,fusion);
  }
  async function saveBatch(publishAfter=false) {
    if(!fusion || flight.current || conflicts.length || !local.ready)return;
    const owner=generation.current;
    flight.current=true; setBusy(true);setError("");
    let saved=false;
    try {
      let view=fusion;
      const changes=Object.values(entries).map(e=>e.change).filter(c=>!alreadyApplied(c,segments.get(c.segment_id)!));
      if(changes.length){
        const receipt=await client.saveFusionSelections(document.document_id,fusion,local.draft.version,changes);
        if(owner!==generation.current)return;
        const patches=new Map(receipt.patches.map(p=>[p.segment_id,p]));
        view={...fusion, fusion_revision:receipt.fusion_revision, summary:{...fusion.summary,...receipt.summary},
          units:fusion.units.map(u=>({...u,segments:u.segments.map(s=>{
            const p=patches.get(s.segment_id);
            return p?{...s,selection:p.selection,conflicts:p.conflicts,candidates:s.candidates.map(c=>p.stale_reviews.includes(c.candidate_id)?{...c,machine_reviewed:false,review_id:null}:c)}:s;
          })}))};
        setFusion(view);
      }
      if(count){local.drop(Object.keys(entries),view.fusion_revision);saved=true;}
      if(publishAfter){
        await client.publishDocumentFusion(document.document_id,{
          expectedFusionRevision:view.fusion_revision,expectedDocumentRevision:view.document_revision,
          expectedAlignmentRevision:view.alignment_revision ?? "",expectedActivePublicationId:view.publication?.publication_id ?? null,
          expectedManualTextRevision:view.manual_text_revision,acceptPartial,confirmReplaceManual:confirmReplace});
        if(owner===generation.current){await load();changed.current?.();}
      }
    } catch(failure){
      if(owner===generation.current){
        setError((saved?t("pairReview.savedPublishFailed")+" ":"")+(failure instanceof Error?failure.message:t("subjectDocumentPairs.fusionActionFailed")));
        if((failure as {status?:number})?.status===409){await load();if(owner===generation.current)changed.current?.();}
      }
    } finally{flight.current=false;if(owner===generation.current)setBusy(false);}
  }
  async function visual(segment: DocumentFusionSegment) {
    if (!fusion) return;
    await run(() => client.createDocumentFusionVisualJob(document.document_id, {
      expectedFusionRevision: fusion.fusion_revision, expectedDocumentRevision: fusion.document_revision,
      segmentIds: [segment.segment_id], budget: budgetPayload(visualBudget ?? documentDefaultBudget(Math.ceil(segment.sources.length / 2), 4096)),
    }), result => setJob(result as DocumentFusionJob));
  }
  useEffect(() => {
    if (!job || !["queued", "running"].includes(job.status)) return;
    const controller = new AbortController(); let pending = false;
    const timer = window.setInterval(async () => {
      if (pending) return; pending = true;
      try {
        const next = await client.getDocumentFusionJob(job.job_id, controller.signal);
        if (controller.signal.aborted) return;
        setJob(next);
        if (!["queued", "running"].includes(next.status)) await load(controller.signal);
      } catch (failure) {if (!controller.signal.aborted) setError(String(failure));}
      finally {pending = false;}
    }, 1000);
    return () => {controller.abort(); window.clearInterval(timer);};
  }, [client, job?.job_id, job?.status]);

  function openSource(id: string, page?: number) {
    if (dirty && !window.confirm(t("subjectDocumentPairs.draftUnsaved"))) return;
    onPreview(id, page);
  }
  const actions:UnitHandlers = {choose,visual,openSource,
    pixels:(mid,page,signal)=>client.getPairPixels(document.document_id,mid,page,signal),
    edit(segment,text) {
      if(!fusion)return;
      if(text)local.stage({action:"edit",text,logical_unit_id:segment.logical_unit_id,segment_id:segment.segment_id},segment,fusion);
      else local.drop([segment.segment_id],fusion.fusion_revision);
    },
    reset(segment){if(fusion)local.drop([segment.segment_id],fusion.fusion_revision);},
    revoke(segment) {
      if(fusion)local.stage({action:"revoke",logical_unit_id:segment.logical_unit_id,segment_id:segment.segment_id},segment,fusion);
    }};
  const handlers = useRef(actions); handlers.current = actions;
  const refreshQuality = useRef(load); refreshQuality.current=load;
  const afterQuality = useCallback(async()=>{await refreshQuality.current();changed.current?.();},[]);
  const published = fusion?.publication_current && fusion.publication;

  return <section className="mt-4 rounded border p-3" data-testid="document-fusion-panel">
    <div className="flex flex-wrap items-center justify-between gap-2">
      <div>
        <h3 className="font-medium">{t("subjectDocumentPairs.fusionTitle")}</h3>
        <p className="mt-1 text-xs opacity-70">{t("subjectDocumentPairs.fusionIntro")}</p>
      </div>
      <div className="flex flex-wrap gap-2">
        <button type="button" className="rounded border px-2 py-1 text-xs" data-testid="fusion-save-batch"
          disabled={!count || !local.ready || !!conflicts.length || busy || fusion?.stale} onClick={()=>void saveBatch()}>{t("pairReview.save",{count})}</button>
        <button type="button" className="rounded border px-2 py-1 text-xs disabled:opacity-40"
          disabled={busy || !document.alignment.revision} onClick={() => void build()}
          data-testid="document-fusion-build">{fusion?.available ? t("subjectDocumentPairs.fusionRebuild") : t("subjectDocumentPairs.fusionBuild")}</button>
        <button type="button" className="rounded border px-2 py-1 text-xs disabled:opacity-40"
          disabled={busy || !local.ready || qualityDirty || !!conflicts.length || fusion?.stale || !fusion?.available || (!count && (!fusion.summary.selected_segments
            || fusion.summary.unresolved_critical_conflicts > 0 || (!acceptPartial && (fusion.summary.pending_segments > 0 || !!fusion.summary.publication_blockers?.length))))}
          onClick={() => void saveBatch(true)} data-testid="document-fusion-publish">{t("subjectDocumentPairs.fusionPublish")}</button>
      </div>
    </div>
    {fusion?.available && <div className="mt-3 flex flex-wrap items-center gap-2 text-xs">
      <label><input type="checkbox" checked={acceptPartial} onChange={event => setAcceptPartial(event.target.checked)}
        data-testid="document-fusion-accept-partial" /> {t("pairReview.publishPartial")}</label>
      <label><input type="checkbox" checked={confirmReplace} onChange={event => setConfirmReplace(event.target.checked)}
        data-testid="document-fusion-confirm-replace" /> {t("subjectDocumentPairs.fusionConfirmReplace")}</label>
    </div>}
    {!!fusion?.summary.publication_blockers?.length && <p role="status" className="text-xs text-amber-700">
      {t("pairReview.publicationBlockers")}
      {fusion.summary.publication_blockers.map(b => <button key={b.segment_id} type="button" className="ml-2 underline"
        onClick={() => globalThis.document.getElementById(`fusion-segment-${b.segment_id}`)?.focus()}>
        {b.pages.map(p=>p.format+" "+p.page).join(" / ")}</button>)}
    </p>}
    {count>0 && <p role="status" className="text-xs">{t(local.storageError?"pairReview.storageError":local.unsafe?"pairReview.pendingLocal":"pairReview.local",{count})}</p>}
    {local.forked && <p className="text-xs">{t("pairReview.forked")}</p>}
    {local.alternatives.map(row=><button type="button" className="mr-2 underline text-xs" key={row.key}
      disabled={busy || local.unsafe || !local.ready} onClick={()=>void local.switchDraft(row.key)}>
      {t("pairReview.otherDraft",{count:row.count,time:new Date(row.time).toLocaleString()})}</button>)}
    {conflicts.map(([id,e])=><details key={id} open><summary>{t("pairReview.conflict")} · {id}</summary>
      <pre className="whitespace-pre-wrap">{e.original}</pre>
      <button type="button" onClick={()=>local.drop([id],fusion!.fusion_revision)}>{t("pairReview.discard")}</button></details>)}
    {!!fusion?.previous_choices?.length && <details><summary>{t("pairReview.history")} ({fusion.previous_choices.length})</summary>
      {fusion.previous_choices.map((r,i)=><div key={i}>{r.segment_id}<CandidateText text={r.selection.text}/></div>)}</details>}
    {error && <p className="mt-2 text-sm text-red-600" data-testid="document-fusion-error">{error}</p>}
    {fusion?.stale && <p className="mt-2 text-sm text-amber-700" data-testid="document-fusion-stale">{t("subjectDocumentPairs.fusionStale")}</p>}
    {fusion?.available && <DocumentBudgetEditor testId="document-fusion-budget" targetCount={fusion.summary.quality_summary?.total ?? 1}
      maxSingleOutput={4096} value={visualBudget} onChange={setVisualBudget} onReset={() => setVisualBudget(null)} disabled={busy} />}
    {fusion?.available && <QualityPanel client={client} document={document} fusion={fusion}
      onChanged={afterQuality} onBusy={setBusy}
      onDirty={setQualityDirty} budget={visualBudget ? budgetPayload(visualBudget) : undefined} />}
    {fusion && <div className="mt-2 text-xs" data-testid="document-fusion-summary">
      {t("subjectDocumentPairs.fusionSummary", {
        selected: fusion.summary.selected_segments, total: fusion.summary.segments,
        pending: fusion.summary.pending_segments, conflicts: fusion.summary.unresolved_critical_conflicts,
      })}
    </div>}
    {published && <div className="mt-2 rounded bg-emerald-50 p-2 text-xs text-emerald-800" data-testid="document-fusion-published">
      {t("subjectDocumentPairs.fusionPublished", {name: fusion!.publication!.display_name})}
      <button type="button" className="ml-2 underline" onClick={() => onPreview(fusion!.publication!.effective_material_id)}>{t("subjectDocumentPairs.fusionOpen")}</button>
    </div>}
    {fusion?.available && <div className="mt-3 space-y-3">
      {fusion.units.map(unit=><FusionUnit key={unit.logical_unit_id} unit={unit} materials={materials}
        entries={entries} handlers={handlers} disabled={busy || !local.ready || fusion.stale}
        visualRunning={!!job && ["queued","running"].includes(job.status)} />)}
    </div>}

    {job?.error && <p className="mt-2 text-xs text-amber-700" role="status">{job.error}</p>}
    {job && ["queued", "running"].includes(job.status) && <button type="button" className="mt-2 rounded border px-2 py-1 text-xs"
      onClick={() => void run(() => client.cancelDocumentFusionJob(job.job_id), value => setJob(value as DocumentFusionJob))}>{t("subjectDocumentPairs.fusionCancel")}</button>}
    {job && <details className="mt-2"><summary>{t("subjectDocumentPairs.fusionImages")}</summary>
      {job.targets.map(target => <div key={target.target_id} className="my-2 text-xs">
        {target.format.toUpperCase()} · {target.physical_number} · {target.diagnostic_code ? t("subjectDocumentPairs.fusionDiagnostic_" + target.diagnostic_code, {defaultValue: t("subjectDocumentPairs.fusionNeedsReview")}) : ""}
        {target.has_image && <FusionImage client={client} jobId={job.job_id} targetId={target.target_id} />}
      </div>)}
    </details>}
    {job && <p className="mt-2 text-xs" data-testid="document-fusion-job">
      {t("subjectDocumentPairs.fusionJobStatus", {status: t("subjectDocumentPairs.fusionTask_" + (job.coverage.state === "partial" ? "partial" : job.status)), done: job.coverage.succeeded ?? 0, total: job.coverage.total ?? 0})}
    </p>}
  </section>;
}

function FusionImage({client, jobId, targetId}: {client: SubjectWorkbenchClient; jobId: string; targetId: string}) {
  const [url, setUrl] = useState("");
  const {t} = useTranslation();
  useEffect(() => {
    const controller = new AbortController(); let local = "";
    void client.getDocumentFusionImage(jobId, targetId, controller.signal).then(blob => {
      if (!controller.signal.aborted) {local = URL.createObjectURL(blob); setUrl(local);}
    }).catch(() => setUrl(""));
    return () => {controller.abort(); if (local) URL.revokeObjectURL(local);};
  }, [client, jobId, targetId]);
  return url ? <img src={url} alt={t("subjectDocumentPairs.fusionImages")} className="max-h-[32rem] max-w-full object-contain" data-testid="fusion-source-image" /> : <span>{t("subjectDocumentPairs.fusionImageUnavailable")}</span>;
}
