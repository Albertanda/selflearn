"use client";

import {useEffect, useMemo, useRef, useState} from "react";
import {useTranslation} from "react-i18next";

import SubjectDialog from "@/components/subjects/SubjectDialog";
import type {MaterialView, SubjectWorkbenchClient} from "@/lib/subject-workbench";
import {
  pairMaterialTitle,
  pairStateLabelKey,
  type DocumentPairFormat,
  type DocumentPairView,
} from "@/lib/subject-document-pairs";
import DocumentAlignmentPanel from "./DocumentAlignmentPanel";
import DocumentFusionPanel from "./DocumentFusionPanel";
import {useSubjectDraft} from "@/hooks/useSubjectUiState";

type Props = {
  client: SubjectWorkbenchClient;
  material: MaterialView | null;
  materials: MaterialView[];
  pairs: DocumentPairView[];
  open: boolean;
  onClose: () => void;
  onChanged: (pair: DocumentPairView | null) => void;
  onPreview: (materialId: string, page?: number) => void;
};

function formatOf(filename: string): DocumentPairFormat | null {
  const lower = filename.toLowerCase();
  if (lower.endsWith(".pdf")) return "pdf";
  if (lower.endsWith(".pptx")) return "pptx";
  return null;
}

export default function DocumentPairDialog({client, material, materials, pairs, open, onClose, onChanged, onPreview}: Props) {
  const {t} = useTranslation();
  const [pair, setPair] = useState<DocumentPairView | null>(null);
  const [candidate, setCandidate] = useState("");
  const [primary, setPrimary] = useState("");
  const [relationship, setRelationship] = useState<"same_content" | "different_revision">("same_content");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [alignmentDirty, setDirty] = useState(false);
  const [fusionDirty, setFusionDirty] = useState(false);
  const dirty = alignmentDirty || fusionDirty;
  const [alignmentBusy, setChildBusy] = useState(false);
  const [fusionBusy, setFusionBusy] = useState(false);
  const childBusy = alignmentBusy || fusionBusy;
  const generation = useRef(0);
  useSubjectDraft({subjectId: client.subjectId, kind: "document-pair",
    resourceId: pair?.document_id ?? material?.material_id ?? "closed", baseVersion: pair?.revision ?? null},
    open && dirty, t("subjectDocumentPairs.title"));

  const format = material ? formatOf(material.filename) : null;
  const active = useMemo(() => {
    if (!material) return null;
    return pairs.find(row => row.variants.some(variant => variant.material_id === material.material_id)) ?? null;
  }, [material, pairs]);
  const pairedIds = useMemo(() => new Set(pairs.flatMap(row => row.variants.map(variant => variant.material_id))), [pairs]);
  const candidates = useMemo(() => {
    if (!material || !format) return [];
    return materials.filter(row => {
      const other = formatOf(row.filename);
      return other && other !== format && row.representation === "document" && !pairedIds.has(row.material_id);
    });
  }, [format, material, materials, pairedIds]);

  useEffect(() => {
    generation.current += 1;
    if (!open) return;
    setPair(active);
    setCandidate(candidates[0]?.material_id ?? "");
    setPrimary(material?.material_id ?? "");
    setRelationship("same_content");
    setError(""); setDirty(false); setBusy(false);
    return () => {generation.current += 1;};
  }, [open, material?.material_id, client, active?.document_id]);

  useEffect(() => {
    if (!candidate) return;
    // A new candidate always resets the explicit primary choice to the source
    // the user opened the dialog from.
    setPrimary(current => current || material?.material_id || candidate);
  }, [candidate, material?.material_id]);

  function requestClose() {
    if (busy || childBusy) return;
    if (dirty && !window.confirm(t("subjectDocumentPairs.draftUnsaved"))) return;
    onClose();
  }

  async function create() {
    if (!material || !candidate || busy) return;
    const pdfId = format === "pdf" ? material.material_id : candidate;
    const pptxId = format === "pptx" ? material.material_id : candidate;
    setBusy(true); setError("");
    const ticket = generation.current;
    try {
      const created = await client.createDocumentPair({
        pdfMaterialId: pdfId,
        pptxMaterialId: pptxId,
        primaryMaterialId: primary,
        relationship,
        expectedRevision: (await client.listDocumentPairs()).revision,
      });
      if (ticket !== generation.current) return;
      setPair(created);
      onChanged(created);
    } catch (failure) {
      if (ticket !== generation.current) return;
      setError(failure instanceof Error ? failure.message : t("subjectWorkbench.actionFailed"));
    } finally { if (ticket === generation.current) setBusy(false); }
  }

  async function setAsPrimary(variantId: string) {
    if (!pair || busy || childBusy) return;
    if (dirty && !window.confirm(t("subjectDocumentPairs.draftUnsaved"))) return;
    setBusy(true); setError("");
    const ticket = generation.current;
    try {
      const changed = await client.changeDocumentPairPrimary(pair.document_id, {
        primaryVariantId: variantId,
        expectedRevision: pair.collection_revision ?? "",
        expectedDocumentRevision: pair.revision,
      });
      if (ticket !== generation.current) return;
      setDirty(false);
      setPair(changed);
      onChanged(changed);
    } catch (failure) {
      if (ticket !== generation.current) return;
      setError(failure instanceof Error ? failure.message : t("subjectWorkbench.actionFailed"));
    } finally { if (ticket === generation.current) setBusy(false); }
  }

  async function unpair() {
    if (!pair || busy || childBusy) return;
    if (dirty && !window.confirm(t("subjectDocumentPairs.draftUnsaved"))) return;
    if (!window.confirm(t("subjectDocumentPairs.confirmUnpair"))) return;
    setBusy(true); setError("");
    const ticket = generation.current;
    try {
      await client.dissolveDocumentPair(pair.document_id, {
        expectedRevision: pair.collection_revision ?? "",
        expectedDocumentRevision: pair.revision,
      });
      if (ticket !== generation.current) return;
      setPair(null); setDirty(false);
      onChanged(null);
      onClose();
    } catch (failure) {
      if (ticket !== generation.current) return;
      setError(failure instanceof Error ? failure.message : t("subjectWorkbench.actionFailed"));
    } finally { if (ticket === generation.current) setBusy(false); }
  }

  if (!material) return null;
  const otherFormat: DocumentPairFormat = format === "pdf" ? "pptx" : "pdf";
  return <SubjectDialog open={open} onClose={requestClose} title={t("subjectDocumentPairs.title")}
    subtitle={pairMaterialTitle(material)} width="wide" testId="document-pair-dialog" closeTestId="document-pair-close">
    <div className="min-h-0 flex-1 space-y-3 overflow-y-auto p-3 sm:p-4">
      <p className="text-xs text-[var(--muted-foreground)]">{t("subjectDocumentPairs.intro")}</p>
      {error && <p className="rounded border border-rose-500/40 bg-rose-500/10 p-2 text-xs text-rose-700 dark:text-rose-300" role="alert" data-testid="document-pair-error">{error}</p>}

      {!pair && <section className="space-y-3" data-testid="document-pair-create">
        <div className="grid gap-2 sm:grid-cols-2">
          <label className="space-y-1 text-xs">
            <span className="font-medium">{t("subjectDocumentPairs.primary")}</span>
            <select className="w-full rounded border px-2 py-1" value={primary} onChange={event => setPrimary(event.target.value)} data-testid="document-pair-primary-select">
              <option value={material.material_id}>{pairMaterialTitle(material)}</option>
              {candidate && <option value={candidate}>{materials.find(row => row.material_id === candidate)?.filename ?? candidate}</option>}
            </select>
          </label>
          <label className="space-y-1 text-xs">
            <span className="font-medium">{t("subjectDocumentPairs.chooseOther")} · {otherFormat.toUpperCase()}</span>
            <select className="w-full rounded border px-2 py-1" value={candidate} onChange={event => { setCandidate(event.target.value); setPrimary(material.material_id); }} data-testid="document-pair-candidate">
              {!candidates.length && <option value="">{t("subjectDocumentPairs.noOtherFormat")}</option>}
              {candidates.map(row => <option key={row.material_id} value={row.material_id}>{pairMaterialTitle(row)}</option>)}
            </select>
          </label>
        </div>
        <label className="flex items-start gap-2 text-xs">
          <input type="checkbox" checked={relationship === "different_revision"} onChange={event => setRelationship(event.target.checked ? "different_revision" : "same_content")} data-testid="document-pair-different-revision" />
          <span>{t("subjectDocumentPairs.markDifferentRevision")}</span>
        </label>
        {relationship === "different_revision" && <p className="rounded border border-amber-500/40 bg-amber-500/10 p-2 text-xs text-amber-800 dark:text-amber-200" data-testid="document-pair-different-warning">{t("subjectDocumentPairs.differentRevisionWarning")}</p>}
        <div className="flex flex-wrap gap-2">
          <button type="button" onClick={() => void create()} disabled={busy || !candidate}
            className="rounded bg-[var(--primary)] px-3 py-1.5 text-sm text-[var(--primary-foreground)] disabled:opacity-40" data-testid="document-pair-create-button">
            {busy ? t("subjectDocumentPairs.creating") : t("subjectDocumentPairs.create")}
          </button>
          <button type="button" onClick={requestClose} className="rounded border px-3 py-1.5 text-sm" data-testid="document-pair-cancel">{t("subjectDocumentPairs.close")}</button>
        </div>
      </section>}

      {pair && <section className="space-y-3" data-testid="document-pair-detail" data-state={pair.state}>
        <div className="flex flex-wrap items-center gap-2">
          <span className="rounded-full border px-2 py-0.5 text-xs" data-testid="document-pair-state">{t(pairStateLabelKey(pair.state))}</span>
          <span className="text-xs text-[var(--muted-foreground)]" data-testid="document-pair-primary-notice">{t("subjectDocumentPairs.currentPrimaryNotice")}</span>
          <button type="button" onClick={() => void unpair()} disabled={busy || childBusy}
            className="ml-auto rounded border border-rose-500/50 px-2 py-1 text-xs text-rose-700 disabled:opacity-40 dark:text-rose-300" data-testid="document-pair-unpair">
            {t("subjectDocumentPairs.unpair")}
          </button>
        </div>
        <div className="grid gap-2 sm:grid-cols-2">
          {pair.variants.map(variant => <div key={variant.variant_id} className="rounded border p-2 text-xs" data-testid="document-pair-variant" data-format={variant.format}>
            <div className="flex flex-wrap items-center gap-1">
              <span className="font-medium">{variant.format.toUpperCase()}</span>
              <span className="truncate" title={variant.filename ?? ""}>{variant.display_name || variant.filename}</span>
            </div>
            <p className="mt-1 text-[11px] text-[var(--muted-foreground)]">{variant.material_revision}</p>
            <div className="mt-2 flex flex-wrap gap-2">
              <a className="rounded border px-2 py-0.5" href={client.fileUrl(variant.material_id)} target="_blank" rel="noreferrer" data-testid="document-pair-original">{t("subjectDocumentPairs.originalFile")}</a>
              <button type="button" className="rounded border px-2 py-0.5" disabled={busy || childBusy}
                data-testid="document-pair-preview" onClick={() => {
                  if (dirty && !window.confirm(t("subjectDocumentPairs.draftUnsaved"))) return;
                  onPreview(variant.material_id);
                }}>{t("subjectDocumentPairs.previewSource")}</button>
              {pair.primary_variant_id === variant.variant_id
                ? <span className="rounded-full bg-emerald-500/15 px-2 py-0.5 text-emerald-700 dark:text-emerald-300" data-testid="document-pair-primary-badge">{t("subjectDocumentPairs.primary")}</span>
                : <button type="button" className="rounded border px-2 py-0.5 disabled:opacity-40" disabled={busy || childBusy || !variant.available} onClick={() => void setAsPrimary(variant.variant_id)} data-testid="document-pair-set-primary">{t("subjectDocumentPairs.setPrimary")}</button>}
            </div>
            {!variant.available && <p className="mt-1 text-red-600" data-testid="document-pair-variant-unavailable">{t("subjectDocumentPairs.sourceUnavailable")}</p>}
          </div>)}
        </div>
        <DocumentAlignmentPanel client={client} document={pair} materials={materials}
          onChanged={next => { setPair(next); onChanged(next); }} onDirty={setDirty} onBusy={setChildBusy} />
        <DocumentFusionPanel key={pair.document_id} client={client} document={pair} materials={materials} onDirty={setFusionDirty} onBusy={setFusionBusy}
          onChanged={() => { const ticket = generation.current; void client.getDocumentPair(pair.document_id).then(next => { if (ticket === generation.current) {setPair(next); onChanged(next);} }).catch(() => {}); }}
          onPreview={onPreview} />
      </section>}
    </div>
  </SubjectDialog>;
}
