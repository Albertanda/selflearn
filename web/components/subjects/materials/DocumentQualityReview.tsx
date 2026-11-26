"use client";

import {useEffect, useRef, useState} from "react";
import {useTranslation} from "react-i18next";
import SubjectTextRenderer from "@/components/subjects/SubjectTextRenderer";

import type {SubjectWorkbenchClient} from "@/lib/subject-workbench";
import type {
  DocumentFusionSegment,
  DocumentFusionView,
  DocumentPairView,
  DocumentQualityCandidate,
  DocumentQualityJob,
  MaterialQualityView,
} from "@/lib/subject-document-pairs";

type Props = {
  client: SubjectWorkbenchClient;
  document: DocumentPairView;
  fusion: DocumentFusionView;
  onChanged: () => Promise<void> | void;
  onBusy: (busy: boolean) => void;
  onDirty?: (dirty: boolean) => void;
  budget?: Record<string, unknown>;
};

function sleep(ms: number): Promise<void> {
  return new Promise(resolve => window.setTimeout(resolve, ms));
}

function candidateSegment(fusion: DocumentFusionView, candidate: DocumentQualityCandidate): DocumentFusionSegment | null {
  for (const unit of fusion.units) {
    for (const segment of unit.segments) {
      if (segment.segment_id === candidate.segment_id && segment.candidates.some(row => row.candidate_id === candidate.candidate_id)) {
        return segment;
      }
    }
  }
  return null;
}

function CandidateImage({client, jobId, imageId}: {client: SubjectWorkbenchClient; jobId?: string | null; imageId?: string | null}) {
  const {t} = useTranslation();
  const [open, setOpen] = useState(false);
  const [url, setUrl] = useState("");
  const [error, setError] = useState("");
  useEffect(() => {
    if (!open || !jobId || !imageId) return;
    const controller = new AbortController();
    let local = "";
    setUrl(""); setError("");
    void client.getDocumentQualityImage(jobId, imageId, controller.signal).then(blob => {
      if (controller.signal.aborted) return;
      local = URL.createObjectURL(blob);
      setUrl(local);
    }).catch((failure: Error) => { if (!controller.signal.aborted) setError(failure.message); });
    return () => { controller.abort(); if (local) URL.revokeObjectURL(local); };
  }, [client, jobId, imageId, open]);
  if (!jobId || !imageId) return null;
  return <details onToggle={event => setOpen(event.currentTarget.open)}>
    <summary className="cursor-pointer">{t("subjectDocumentPairs.qualityOriginal")}</summary>
    {open && url && <img className="max-h-80 max-w-full object-contain" src={url} alt={t("subjectDocumentPairs.qualityOriginal")} />}
    {error && <p role="alert">{error}</p>}
  </details>;
}

type RegionNote = {required: boolean; reason: string; bbox?: number[]};

function RegionAnnotation({save, busy}: {save: (note: RegionNote) => void; busy: boolean}) {
  const {t} = useTranslation();
  const [required, setRequired] = useState(false);
  const [box, setBox] = useState("");
  const [reason, setReason] = useState("");
  const coords = box.trim() ? box.trim().split(/[\s,，]+/).map(Number) : undefined;
  const valid = !coords || (coords.length === 4 && coords.every(n => Number.isFinite(n) && n >= 0 && n <= 1)
    && coords[0] < coords[2] && coords[1] < coords[3]);
  return <details className="mt-1 text-xs">
    <summary className="cursor-pointer">{t("subjectDocumentPairs.correctRegion")}</summary>
    <label className="block"><input type="checkbox" checked={required} onChange={e => setRequired(e.target.checked)} /> {t("subjectDocumentPairs.requiredRegion")}</label>
    <label className="block">{t("subjectDocumentPairs.correctBox")} <input value={box} onChange={e => setBox(e.target.value)} /></label>
    <label className="block">{t("subjectDocumentPairs.correctReason")} <input value={reason} maxLength={500} onChange={e => setReason(e.target.value)} /></label>
    <button type="button" className="rounded border px-2 py-1" disabled={busy || !valid || !reason.trim()}
      onClick={() => save({required, reason, bbox: coords})}>{t("subjectDocumentPairs.saveCorrection")}</button>
  </details>;
}

function ReviewStatus({job}: {job: DocumentQualityJob | null}) {
  const {t} = useTranslation();
  if (!job) return null;
  const summary = job.quality_review.budget_summary;
  const reasons = [...new Set(job.quality_review.pending.map(item => item.reason))];
  return <p className="text-xs" role="status">
    {t("subjectDocumentPairs.reviewProgress", {done: job.quality_review.steps.filter(step => step.status === "succeeded").length,
      total: job.quality_review.steps.length, calls: summary?.wire_calls ?? "–", max: (summary?.budget as {max_wire_calls?: number})?.max_wire_calls ?? "–"})}
    {!!job.quality_review.batches?.length && <> · {t("pairReview.batchProgress", {current:job.quality_review.active_batch || 1, total:job.quality_review.batches.length})}</>}
    {reasons.length > 0 && <span> · {reasons.join(", ")}</span>}
  </p>;
}

export default function DocumentQualityReview({client, document, fusion, onChanged, onBusy, onDirty, budget}: Props) {
  const {t} = useTranslation();
  const [busy, setBusy] = useState(false);
  const [job, setJob] = useState<DocumentQualityJob | null>(null);
  const [error, setError] = useState("");
  const [manual, setManual] = useState<Record<string, string>>({});
  const [modelRef, setModelRef] = useState<Record<string, string> | null>(null);
  const [selectedCandidate, setSelectedCandidate] = useState<string>("");
  const [regionSource, setRegionSource] = useState("");
  const [regionBox, setRegionBox] = useState({x0: "0.1", y0: "0.1", x1: "0.9", y1: "0.9"});
  const generation = useRef(0);
  const dirty = Object.values(manual).some(value => value.trim());
  const dirtyRef = useRef(dirty); dirtyRef.current = dirty;

  useEffect(() => {onBusy(busy); return () => onBusy(false);}, [busy, onBusy]);
  useEffect(() => {onDirty?.(dirty); return () => onDirty?.(false);}, [dirty, onDirty]);
  useEffect(() => {setJob(null); setError(""); setManual({}); setSelectedCandidate(""); setBusy(false); return () => { generation.current++; };}, [document.document_id, client]);

  const jobKey = "document-quality-job:" + document.document_id;
  useEffect(() => {
    const ctl = new AbortController();
    let id: string | null = null;
    try { id = window.localStorage.getItem(jobKey); } catch { /* Storage is optional. */ }
    if (id) void client.getDocumentQualityJob(id, ctl.signal).then(row => {
      if (!ctl.signal.aborted && row.quality_review.owner_id === document.document_id) setJob(row);
    }).catch(() => { /* An expired job does not block reviewing the document. */ });
    return () => ctl.abort();
  }, [client, document.document_id, jobKey]);

  const running = !!job && ["queued", "running"].includes(job.status);
  useEffect(() => {
    if (!job?.job_id || !running) return;
    const id = job.job_id, ctl = new AbortController();
    let timer: ReturnType<typeof setTimeout>;
    async function poll() {
      try {
        const next = await client.getDocumentQualityJob(id, ctl.signal);
        if (ctl.signal.aborted) return;
        setJob(next);
        if (!["queued", "running"].includes(next.status)) return;
      } catch (failure) {
        if (ctl.signal.aborted) return;
        setError(failure instanceof Error ? failure.message : t("subjectDocumentPairs.qualityFailed"));
      }
      timer = setTimeout(poll, 2000);
    }
    timer = setTimeout(poll, 1000);
    return () => {ctl.abort(); clearTimeout(timer);};
  }, [client, job?.job_id, running, t]);

  async function loadModels() {
    try {
      const models = await client.getDocumentVisualModels();
      const available = (models.models || []).find(row => row.availability?.available);
      return available ? {profile_id: available.profile_id, model_id: available.model_id, fingerprint: available.fingerprint} : null;
    } catch { return null; }
  }

  async function run<T>(action: () => Promise<T>): Promise<T | null> {
    if (busy) return null;
    if (dirtyRef.current && !window.confirm(t("subjectDocumentPairs.qualityDraftUnsaved", {defaultValue: "当前有未保存草稿，继续将丢失。是否继续？"}))) return null;
    const owner = generation.current;
    setBusy(true); setError("");
    try {
      const result = await action();
      if (owner !== generation.current) return null;
      return result;
    } catch (failure) {
      if (owner === generation.current) {
        const message = failure instanceof Error ? failure.message : t("subjectDocumentPairs.qualityFailed", {defaultValue: "核对失败，请稍后重试。"});
        setError(message);
      }
      return null;
    } finally {
      if (owner === generation.current) setBusy(false);
    }
  }

  const sourceOptions = fusion.units.flatMap(unit => unit.segments.flatMap(segment =>
    segment.sources.map(source => ({source, segmentId: segment.segment_id}))));
  async function startReview(useRegion = false, selectedSegments?: string[]) {
    if (!fusion.available || !document.alignment.revision) return;
    const chosenModel = modelRef || await loadModels();
    if (!chosenModel) {
      const message = t("subjectDocumentPairs.qualityNoModel", {defaultValue: "未选择可用的视觉模型，请先在设置中选择。"});
      setError(message); return;
    }
    setModelRef(chosenModel);
    const picked = regionSource ? sourceOptions[Number(regionSource)] : undefined;
    const regions = useRegion && picked ? [{
      source_unit_id: picked.source.unit_id, segment_id: picked.segmentId,
      bbox: [Number(regionBox.x0), Number(regionBox.y0), Number(regionBox.x1), Number(regionBox.y1)],
    }] : undefined;
    if (regions && regions[0].bbox.some(value => !Number.isFinite(value))) {
      setError(t("subjectDocumentPairs.qualityRegionInvalid", {defaultValue: "框选坐标必须是 0 到 1 之间的数字。"}));
      return;
    }
    const plan = await run(() => client.reviewDocumentFusionPlan(document.document_id, {
      expectedFusionRevision: fusion.fusion_revision,
      expectedDocumentRevision: fusion.document_revision,
      expectedAlignmentRevision: fusion.alignment_revision ?? "",
      mode: regions || selectedSegments ? "selected" : "all_problems", segmentIds: regions && picked ? [picked.segmentId] : selectedSegments, regions,
    }));
    if (!plan) return;
    const targets = [...(plan.targets || []), ...(plan.unresolved || [])].filter(row => !useRegion || row.user_region);
    if (!targets.length) {
      setError(t("subjectDocumentPairs.qualityNoGaps", {defaultValue: "当前没有可补读的目标；可继续核对已导入候选。"}));
      return;
    }
    if (targets.length > 256 && !window.confirm(t("pairReview.batchEstimate", {
      count:targets.length, batches:Math.ceil(targets.length/256),
      max:targets.reduce((sum,target)=>sum+target.estimated_wire_calls,0),
      input:plan.estimates.input_tokens_upper, output:plan.estimates.output_tokens_upper,
    }))) return;
    const created = await run(() => client.createDocumentQualityJob({
      owner: "pair", ownerId: document.document_id, planId: plan.plan_id,
      planRequest: {
        expected_fusion_revision: fusion.fusion_revision,
        expected_document_revision: fusion.document_revision,
        expected_alignment_revision: fusion.alignment_revision ?? "",
        mode: regions || selectedSegments ? "selected" : "all_problems", ...(regions && picked ? {regions, segment_ids:[picked.segmentId]} : selectedSegments ? {segment_ids:selectedSegments} : {}),
      },
      targetIds: targets.map(row => row.target_id), modelRef: chosenModel,
      budget,
    }));
    if (!created) return;
    setJob(created);
    try { window.localStorage.setItem(jobKey, created.job_id); } catch { /* Still runs on the server. */ }
  }

  async function changeJob(resume: boolean) {
    if (!job) return;
    const updated = await run(() => resume ? client.resumeDocumentQualityJob(job.job_id, {
      expectedRevision:job.revision, planId:job.quality_review.plan_id,
    }) : client.cancelDocumentQualityJob(job.job_id, job.revision));
    if (updated) setJob(updated);
  }

  async function importCandidates() {
    if (!job) return;
    const rows = job.quality_review.candidates;
    if (!rows.length) {
      setError(t("subjectDocumentPairs.qualityNoCandidates", {defaultValue: "任务没有产生可导入候选。"}));
      return;
    }
    const imported = await run(() => client.importDocumentFusionQualityCandidates(document.document_id, {
      expectedFusionRevision: fusion.fusion_revision, expectedDocumentRevision: fusion.document_revision,
      expectedAlignmentRevision: fusion.alignment_revision ?? "", qualityJobId: job.job_id,
      expectedJobRevision: job.revision, candidateIds: rows.map(row => row.candidate_id),
    }));
    if (imported) await onChanged();
  }

  async function choose(candidate: DocumentQualityCandidate, segment: DocumentFusionSegment) {
    await run(async () => {
      await client.selectDocumentFusion(document.document_id, {
        expectedFusionRevision: fusion.fusion_revision, expectedDocumentRevision: fusion.document_revision,
        expectedAlignmentRevision: fusion.alignment_revision ?? "", logicalUnitId: segment.logical_unit_id,
        segmentId: segment.segment_id, candidateId: candidate.candidate_id, action: "select",
      });
      setSelectedCandidate(candidate.candidate_id);
      await onChanged();
    });
  }

  async function revoke(segment: DocumentFusionSegment) {
    await run(async () => {
      await client.selectDocumentFusion(document.document_id, {
        expectedFusionRevision: fusion.fusion_revision, expectedDocumentRevision: fusion.document_revision,
        expectedAlignmentRevision: fusion.alignment_revision ?? "", logicalUnitId: segment.logical_unit_id,
        segmentId: segment.segment_id, action: "revoke",
      });
      await onChanged();
    });
  }

  async function saveEdit(segment: DocumentFusionSegment) {
    const text = manual[segment.segment_id];
    if (!text?.trim()) return;
    await run(async () => {
      await client.selectDocumentFusion(document.document_id, {
        expectedFusionRevision: fusion.fusion_revision, expectedDocumentRevision: fusion.document_revision,
        expectedAlignmentRevision: fusion.alignment_revision ?? "", logicalUnitId: segment.logical_unit_id,
        segmentId: segment.segment_id, text, action: "edit",
      });
      setManual(prev => ({...prev, [segment.segment_id]: ""}));
      await onChanged();
    });
  }

  async function confirmCandidate(candidate: DocumentQualityCandidate, note?: RegionNote) {
    const assessment = candidate.quality_assessment;
    if (!assessment) return;
    const region = (candidate.regions || []).find(row => row.region_id)?.region_id
      || candidate.region_id || (assessment.reviewed_scope || [])[0];
    const imageHash = candidate.image_crop_hash || candidate.image_full_hash;
    if (!imageHash || !region) {
      setError(t("subjectDocumentPairs.qualityConfirmMissing", {defaultValue: "候选缺少原图或区域证据，不能确认。"}));
      return;
    }
    await run(async () => {
      await client.confirmDocumentFusionQuality(document.document_id, {
        expectedFusionRevision: fusion.fusion_revision, expectedDocumentRevision: fusion.document_revision,
        expectedAlignmentRevision: fusion.alignment_revision ?? "", candidateId: candidate.candidate_id,
        textHash: candidate.raw_text_sha256, assessmentId: assessment.assessment_id,
        imageHash, regionIds: [region], ...(note ? {reason: note.reason, correction: {region_id: region, required: note.required, bbox: note.bbox}} : {}),
      });
      await onChanged();
    });
  }

  const imported = fusion.units.flatMap(unit => unit.segments.flatMap(segment =>
    segment.candidates.filter(candidate => candidate.method === "quality_candidate")
      .map(candidate => ({candidate, segment}))
  ));
  const summary = fusion.quality_summary || fusion.summary.quality_summary;
  const pending = (summary?.definite_gap || 0) + (summary?.suspected_gap || 0) + (summary?.unknown || 0);
  const jobCandidates = job?.quality_review?.candidates || [];
  const allCandidates: DocumentQualityCandidate[] = [
    ...imported.map(({candidate}) => ({
      ...candidate,
      candidate_id: candidate.candidate_id,
      text: candidate.text,
      source_ref: candidate.source_unit_refs[0] as Record<string, unknown>,
      raw_text_sha256: candidate.raw_text_sha256 || "",
      machine_reviewed: candidate.machine_reviewed === true,
      user_confirmed: false,
      adopted: false,
      image_ref: candidate.quality_evidence?.image_ref,
      scope: candidate.quality_scope || "region",
      quality_assessment: candidate.quality_assessment,
      region_id: candidate.region_id,
      regions: candidate.regions,
      image_crop_hash: candidate.image_crop_hash,
      image_full_hash: candidate.image_full_hash,
    })),
    ...jobCandidates,
  ];
  const uniqueCandidates = allCandidates.filter((row, index, rows) =>
    rows.findIndex(item => item.candidate_id === row.candidate_id) === index);

  return <section className="mt-4 rounded border border-sky-200 bg-sky-50/40 p-3" data-testid="document-quality-review">
    <div className="flex flex-wrap items-start justify-between gap-2">
      <div>
        <h3 className="text-sm font-medium">{t("subjectDocumentPairs.qualityTitle", {defaultValue: "正文缺漏与机器核对"})}</h3>
        <p className="mt-1 text-xs opacity-75" data-testid="document-quality-summary">
          {t("subjectDocumentPairs.qualitySummary", {
            defaultValue: "待核对 {{pending}} · 已覆盖 {{covered}} · 缺漏 {{gap}} · 未知 {{unknown}}",
            pending, covered: summary?.covered || 0, gap: summary?.definite_gap || 0, unknown: summary?.unknown || 0,
          })}
        </p>
      </div>
      <div className="flex flex-wrap gap-2">
        {running && <button type="button" disabled={busy} className="rounded border px-2 py-1 text-xs"
          onClick={() => void changeJob(false)}>{t("pairReview.pauseJob")}</button>}
        {job && ["cancelled","interrupted","failed"].includes(job.status) && <button type="button" disabled={busy}
          className="rounded border px-2 py-1 text-xs" onClick={() => void changeJob(true)}>{t("pairReview.resumeJob")}</button>}
        {!!fusion.summary.publication_blockers?.length && <button type="button" className="rounded border px-2 py-1 text-xs"
          disabled={busy || running} onClick={() => void startReview(false, fusion.summary.publication_blockers?.map(b=>b.segment_id))}>
          {t("pairReview.reviewBlockers", {count:fusion.summary.publication_blockers.length})}</button>}
        <button type="button" className="rounded border px-2 py-1 text-xs disabled:opacity-40"
          disabled={busy || running || !fusion.available || !document.alignment.revision}
          onClick={() => void startReview()} data-testid="document-quality-start">
          {t("subjectDocumentPairs.qualityStart", {defaultValue: "补读并核对"})}
        </button>
        <button type="button" className="rounded border px-2 py-1 text-xs disabled:opacity-40"
          disabled={busy || (job && ["queued", "running"].includes(job.status)) === true || !jobCandidates.length}
          onClick={() => void importCandidates()} data-testid="document-quality-import">
          {t("subjectDocumentPairs.qualityImport", {defaultValue: "导入候选"})}
        </button>
      </div>
    </div>
    <details className="mt-2 text-xs">
      <summary>{t("subjectDocumentPairs.qualityRegionPick", {defaultValue: "键盘/数值框选补读区域"})}</summary>
      <div className="mt-2 flex flex-wrap items-end gap-2">
        <label>{t("subjectDocumentPairs.qualityRegionSource", {defaultValue: "来源页"})}
          <select className="ml-1 rounded border p-1" value={regionSource} onChange={event => setRegionSource(event.target.value)}
            data-testid="document-quality-region-source">
            <option value="">--</option>
            {sourceOptions.map(({source, segmentId}, index) =>
              <option key={`${segmentId}:${source.variant_id}:${source.unit_id}`} value={String(index)}>
                {source.unit_kind} {source.physical_number}
              </option>)}
          </select>
        </label>
        {(["x0", "y0", "x1", "y1"] as const).map(key => <label key={key}>{key.toUpperCase()}
          <input className="ml-1 w-16 rounded border p-1" value={regionBox[key]}
            onChange={event => setRegionBox(prev => ({...prev, [key]: event.target.value}))}
            data-testid={`document-quality-region-${key}`} />
        </label>)}
        <button type="button" className="rounded border px-2 py-1 disabled:opacity-40"
          disabled={busy || !regionSource} onClick={() => void startReview(true)}
          data-testid="document-quality-region-start">{t("subjectDocumentPairs.qualityRegionRead", {defaultValue: "按框选补读"})}</button>
      </div>
    </details>
    {error && <p className="mt-2 text-xs text-red-700" role="alert" data-testid="document-quality-error">{error}</p>}
    <ReviewStatus job={job} />
    {job && <p className="mt-2 text-xs" data-testid="document-quality-status">
      {t("subjectDocumentPairs.qualityJob", {defaultValue: "状态：{{status}} · 步骤 {{done}}/{{total}}", status: job.status,
        done: job.quality_review.steps.filter(step => step.status === "succeeded").length, total: job.quality_review.steps.length})}
    </p>}
    {pending > 0 && <p className="mt-2 rounded bg-amber-50 p-2 text-xs text-amber-800" data-testid="document-quality-pending">
      {t("subjectDocumentPairs.qualityPending", {defaultValue: "仍有缺漏或未知内容：采用某段不会清除这些提醒；如确需发布，请勾选“接受部分发布”。"})}
    </p>}
    {job?.quality_review?.pending?.length ? <ul className="mt-2 list-disc pl-5 text-xs" data-testid="document-quality-steps">
      {job.quality_review.pending.map((row, index) => <li key={`${row.target_id}:${index}`}>{row.reason}</li>)}
    </ul> : null}
    <div className="mt-3 space-y-3">
      {uniqueCandidates.map(candidate => {
        const segment = imported.find(row => row.candidate.candidate_id === candidate.candidate_id)?.segment
          || (candidate.segment_id ? fusion.units.flatMap(unit => unit.segments).find(row => row.segment_id === candidate.segment_id) : null);
        const selected = Boolean(segment?.selection?.source_candidate_ids?.includes(candidate.candidate_id));
        const assessment = candidate.quality_assessment;
        return <div key={candidate.candidate_id} className="rounded border bg-white p-2" data-testid="document-quality-candidate">
          <div className="flex flex-wrap justify-between gap-2 text-xs">
            <span className="font-medium">{candidate.scope === "full_page" ? t("subjectDocumentPairs.qualityFullPage", {defaultValue: "整页上下文"}) : t("subjectDocumentPairs.qualityRegion", {defaultValue: "局部区域"})}</span>
            <span className={selected ? "text-emerald-700" : "text-amber-700"}>
              {selected ? t("subjectDocumentPairs.qualitySelected", {defaultValue: "已采用"}) : t("subjectDocumentPairs.qualityNotSelected", {defaultValue: "未采用"})}
            </span>
          </div>
          <CandidateImage client={client} jobId={candidate.quality_job_id || job?.job_id} imageId={candidate.image_ref} />
          <div className="mt-2 max-h-36 overflow-auto text-xs"><SubjectTextRenderer content={candidate.text} variant="compact" /></div>
          {imported.some(row => row.candidate.candidate_id === candidate.candidate_id) &&
            <RegionAnnotation busy={busy} save={note => void confirmCandidate(candidate, note)} />}
          {assessment?.coverage_state && <p className="mt-1 text-[11px] opacity-70" data-testid="document-quality-assessment">
            {t("subjectDocumentPairs.qualityAssessment", {defaultValue: "覆盖：{{coverage}}；确认：{{confirmation}}",
              coverage: t("subjectDocumentPairs.state." + assessment.coverage_state), confirmation: t("subjectDocumentPairs.state." + assessment.confirmation_state)})}
          </p>}
          {segment && imported.some(row => row.candidate.candidate_id === candidate.candidate_id) && <div className="mt-2 flex flex-wrap gap-2">
            <button type="button" className="rounded border px-2 py-1 text-xs disabled:opacity-40"
              disabled={busy || selected} onClick={() => void choose(candidate, segment)}
              data-testid="document-quality-select">{t("subjectDocumentPairs.qualityUse", {defaultValue: "采用此候选"})}</button>
            <button type="button" className="rounded border px-2 py-1 text-xs disabled:opacity-40"
              disabled={busy || !selected} onClick={() => void revoke(segment)}
              data-testid="document-quality-revoke">{t("subjectDocumentPairs.qualityRevoke", {defaultValue: "撤销采用"})}</button>
            <button type="button" className="rounded border px-2 py-1 text-xs disabled:opacity-40"
              disabled={busy || !assessment || assessment.confirmation_state === "user_confirmed"}
              onClick={() => void confirmCandidate(candidate)} data-testid="document-quality-confirm">
              {t("subjectDocumentPairs.qualityConfirm", {defaultValue: "确认核对范围"})}
            </button>
          </div>}
        </div>;
      })}
    </div>
    {job?.quality_review?.reviews?.length ? <details className="mt-3 text-xs">
      <summary>{t("subjectDocumentPairs.qualityMachineDetails", {defaultValue: "机器核对意见（仅意见，不代表正确）"})}</summary>
      {job.quality_review.reviews.map(row => <p key={row.review_id} className="mt-1 opacity-80" data-testid="document-quality-review-row">
        {row.status} · {row.coverage_result || "-"} · {row.fidelity_result || "-"} · {(row.issues || []).map(issue => issue.observed_difference).join("；")}
      </p>)}
    </details> : null}
    {imported.length > 0 && <div className="mt-3 flex flex-wrap gap-2 text-xs">
      {imported.map(({segment}) => <div key={segment.segment_id} className="w-full">
        <textarea className="min-h-[3rem] w-full rounded border p-2 text-xs" value={manual[segment.segment_id] ?? ""}
          placeholder={t("subjectDocumentPairs.qualityEditPlaceholder", {defaultValue: "人工修改原文（保留空白与符号）"})}
          onChange={event => setManual(prev => ({...prev, [segment.segment_id]: event.target.value}))}
          data-testid="document-quality-edit" />
        <button type="button" className="mt-1 rounded border px-2 py-1 text-xs disabled:opacity-40"
          disabled={busy || !manual[segment.segment_id]?.trim()} onClick={() => void saveEdit(segment)}
          data-testid="document-quality-save-edit">{t("subjectDocumentPairs.qualitySaveEdit", {defaultValue: "保存人工修改"})}</button>
      </div>)}
    </div>}
  </section>;
}

export function MaterialQualityReview({client, materialId, materialRevision, parseRevision, textRevision, userEdited, onChanged}: {
  client: SubjectWorkbenchClient; materialId: string; materialRevision: string; parseRevision: string;
  textRevision: string; userEdited: boolean; onChanged: () => Promise<void> | void;
}) {
  const {t} = useTranslation();
  const [view, setView] = useState<MaterialQualityView | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const alive = useRef(false);
  const [refresh, setRefresh] = useState(0);
  useEffect(() => { alive.current = true; return () => { alive.current = false; }; }, []);
  const [job, setJob] = useState<DocumentQualityJob | null>(null);
  const [starting, setStarting] = useState(false);
  useEffect(() => {
    const controller = new AbortController();
    void client.getMaterialQuality(materialId, controller.signal).then(next => { if (!controller.signal.aborted) setView(next); }).catch((failure: Error) => { if (!controller.signal.aborted) setError(failure.message); });
    return () => controller.abort();
  }, [client, materialId, textRevision, refresh]);
  const candidates = view?.candidates || [];
  async function start() {
    if (starting) return;
    setStarting(true); setError("");
    try {
      const models = await client.getDocumentVisualModels();
      const available = (models.models || []).find(row => row.availability?.available);
      if (!available) throw new Error(t("subjectDocumentPairs.qualityNoModel", {defaultValue: "未选择可用的视觉模型。"}));
      const plan = await client.reviewMaterialQualityPlan(materialId, {
        expectedMaterialRevision: materialRevision, expectedParseRevision: parseRevision,
        expectedTextRevision: textRevision,
      });
      const targets = [...plan.targets, ...plan.unresolved];
      if (!targets.length) {
        setError(t("subjectDocumentPairs.qualityNoGaps", {defaultValue: "当前没有可补读的目标。"}));
        return;
      }
      if (!alive.current) return;
      const created = await client.createDocumentQualityJob({
        owner: "material", ownerId: materialId, planId: plan.plan_id,
        planRequest: {expected_material_revision: materialRevision,
          expected_parse_revision: parseRevision, expected_text_revision: textRevision},
        targetIds: targets.map(row => row.target_id),
        modelRef: {profile_id: available.profile_id, model_id: available.model_id,
          fingerprint: available.fingerprint},
      });
      let current = created;
      if (alive.current) setJob(current);
      while (alive.current && ["queued", "running"].includes(current.status)) {
        await sleep(1000);
        if (!alive.current) return;
        current = await client.getDocumentQualityJob(created.job_id);
        if (alive.current) setJob(current);
      }
      if (!alive.current) return;
      if (current.quality_review.candidates.length) {
        await client.importMaterialQualityCandidates(materialId, {
          expectedMaterialRevision: materialRevision, expectedTextRevision: textRevision,
          qualityJobId: current.job_id, expectedJobRevision: current.revision,
          candidateIds: current.quality_review.candidates.map(row => row.candidate_id),
        });
        if (alive.current) { setRefresh(value => value + 1); await onChanged(); }
      } else {
        setError(t("subjectDocumentPairs.qualityNoCandidates", {defaultValue: "任务没有产生可导入候选。"}));
      }
    } catch (failure) {
      setError(failure instanceof Error ? failure.message : "材料补读失败");
    } finally { setStarting(false); }
  }
  async function act(action: "select" | "revoke", candidateId?: string) {
    if (busy) return;
    if (action === "select" && userEdited && !window.confirm(t("subjectDocumentPairs.replaceManual"))) return;
    setBusy(true); setError("");
    try {
      await client.selectMaterialQualityCandidate(materialId, {
        expectedMaterialRevision: materialRevision, expectedTextRevision: textRevision,
        candidateId, action, replaceManual: action === "select" && userEdited,
      });
      if (alive.current) { setRefresh(value => value + 1); await onChanged(); }
    } catch (failure) {
      setError(failure instanceof Error ? failure.message : "材料质量操作失败");
    } finally { setBusy(false); }
  }
  async function confirm(candidate: DocumentQualityCandidate, note?: RegionNote) {
    const assessment = candidate.quality_assessment;
    if (!assessment) return;
    setBusy(true); setError("");
    try {
      await client.confirmMaterialQuality(materialId, {
        expectedMaterialRevision: materialRevision, expectedTextRevision: textRevision,
        candidateId: candidate.candidate_id, textHash: candidate.raw_text_sha256,
        assessmentId: assessment.assessment_id,
        imageHash: candidate.image_crop_hash || candidate.image_full_hash || "",
        regionIds: [candidate.region_id || (candidate.regions || [])[0]?.region_id || ""],
        ...(note ? {reason: note.reason, correction: {region_id: candidate.region_id || (candidate.regions || [])[0]?.region_id || "", required: note.required, bbox: note.bbox}} : {}),
      });
      if (alive.current) { setRefresh(value => value + 1); await onChanged(); }
    } catch (failure) {
      setError(failure instanceof Error ? failure.message : "材料质量确认失败");
    } finally { setBusy(false); }
  }
  return <section className="mt-3 rounded border border-sky-200 bg-sky-50/40 p-2 text-xs" data-testid="material-quality-review">
    <div className="flex flex-wrap items-center justify-between gap-2">
      <p className="font-medium">{t("subjectDocumentPairs.qualityMaterialTitle", {defaultValue: "单文件质量候选"})}</p>
      <button type="button" className="rounded border px-2 py-1 disabled:opacity-40"
        disabled={!parseRevision || starting || busy} onClick={() => void start()} data-testid="material-quality-start">
        {t("subjectDocumentPairs.qualityStart", {defaultValue: "补读并核对"})}
      </button>
    </div>
    <ReviewStatus job={job} />
    {!parseRevision && <p>{t("subjectDocumentPairs.qualityNoGeometry")}</p>}
    {error && <p className="mt-1 text-red-700" data-testid="material-quality-error">{error}</p>}
    {candidates.map(candidate => {
      const assessment = candidate.quality_assessment;
      return <div key={candidate.candidate_id} className="mt-2 rounded border bg-white p-2" data-testid="material-quality-candidate">
        <CandidateImage client={client} jobId={candidate.quality_job_id} imageId={candidate.image_ref} />
        <RegionAnnotation busy={busy} save={note => void confirm(candidate, note)} />
        <div className="max-h-24 overflow-auto"><SubjectTextRenderer content={candidate.text} variant="compact" /></div>
        <p className="mt-1 opacity-70">{t("subjectDocumentPairs.qualityAssessment", {defaultValue: "覆盖：{{coverage}}；确认：{{confirmation}}",
          coverage: t("subjectDocumentPairs.state." + (assessment?.coverage_state || "unknown")), confirmation: t("subjectDocumentPairs.state." + (assessment?.confirmation_state || "unconfirmed"))})}</p>
        <div className="mt-2 flex flex-wrap gap-2">
          <button type="button" className="rounded border px-2 py-1 disabled:opacity-40" disabled={busy}
            onClick={() => void act("select", candidate.candidate_id)} data-testid="material-quality-select">
            {t("subjectDocumentPairs.qualityUse", {defaultValue: "采用此候选"})}
          </button>
          <button type="button" className="rounded border px-2 py-1 disabled:opacity-40" disabled={busy || candidate.candidate_id !== view?.selected_candidate_id}
            onClick={() => void act("revoke", candidate.candidate_id)} data-testid="material-quality-revoke">
            {t("subjectDocumentPairs.qualityRevoke", {defaultValue: "撤销采用"})}
          </button>
          <button type="button" className="rounded border px-2 py-1 disabled:opacity-40"
            disabled={busy || !assessment || assessment.confirmation_state === "user_confirmed"}
            onClick={() => void confirm(candidate)} data-testid="material-quality-confirm">
            {t("subjectDocumentPairs.qualityConfirm", {defaultValue: "确认核对范围"})}
          </button>
        </div>
      </div>;
    })}
  </section>;
}
