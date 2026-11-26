"use client";

import { useState } from "react";
import { MoreHorizontal } from "lucide-react";
import { useTranslation } from "react-i18next";

import DropdownMenu from "@/components/ui/DropdownMenu";
import {
  JobView,
  MaterialPublication,
  MaterialView,
  materialPrimaryState,
  materialJobIsCurrent,
} from "@/lib/subject-workbench";
import type { MaterialRole } from "@/lib/subject-learning";
import type {DocumentPairView} from "@/lib/subject-document-pairs";

const ROLE_KEYS: Record<MaterialRole, string> = {
  primary: "materialSemantics.rolePrimary",
  reference: "materialSemantics.roleReference",
  practice: "materialSemantics.rolePractice",
  assessment: "materialSemantics.roleAssessment",
  lecture: "materialSemantics.roleLecture",
  unspecified: "materialSemantics.roleStatusUnspecified",
};

const STATUS_KEYS: Record<string, string> = {
  not_indexed: "subjectWorkbench.statusNotIndexed",
  queued: "subjectWorkbench.statusQueued",
  indexing: "subjectWorkbench.statusIndexing",
  indexed: "subjectWorkbench.statusIndexed",
  failed: "subjectWorkbench.statusFailed",
  stale: "subjectWorkbench.statusStale",
  empty: "subjectWorkbench.statusEmpty",
};

const PRIMARY_KEYS: Record<string, string> = {
  not_indexed: "subjectWorkbench.materialPrimaryNotIndexed",
  processing: "subjectWorkbench.materialPrimaryProcessing",
  available: "subjectWorkbench.materialPrimaryAvailable",
  partial: "subjectWorkbench.materialPrimaryPartial",
  awaiting_review: "subjectWorkbench.materialPrimaryReview",
  blocked_configuration: "subjectWorkbench.materialPrimaryBlocked",
  failed: "subjectWorkbench.materialPrimaryFailed",
};

function primaryClass(value: string): string {
  if (value === "available") return "border-emerald-500/40 bg-emerald-500/10 text-emerald-700 dark:text-emerald-300";
  if (value === "partial" || value === "awaiting_review") return "border-amber-500/40 bg-amber-500/10 text-amber-700 dark:text-amber-300";
  if (value === "failed" || value === "blocked_configuration") return "border-red-500/40 bg-red-500/10 text-red-700 dark:text-red-300";
  if (value === "processing") return "border-blue-500/40 bg-blue-500/10 text-blue-700 dark:text-blue-300";
  return "border-[var(--border)] bg-[var(--muted)] text-[var(--muted-foreground)]";
}

function statusClass(value: string): string {
  if (value === "indexed") return "text-emerald-600";
  if (value === "failed") return "text-red-600";
  if (value === "queued" || value === "indexing") return "text-blue-600";
  return "text-amber-600";
}

function bytes(value: number): string {
  if (value < 1024) return `${value} B`;
  if (value < 1024 * 1024) return `${(value / 1024).toFixed(1)} KB`;
  return `${(value / 1024 / 1024).toFixed(1)} MB`;
}

type Props = {
  material: MaterialView;
  label: string;
  busy: boolean;
  fileUrl: string;
  publication?: MaterialPublication | null;
  job?: JobView | null;
  onDetails: () => void;
  onPreview: () => void;
  onChunks: () => void;
  onEdit: () => void;
  onRecognition: () => void;
  onRebuild: () => void;
  onDelete: () => void;
  onPair: () => void;
  pair?: DocumentPairView | null;
};

export default function MaterialRow({
  material,
  label,
  busy,
  fileUrl,
  publication = null,
  job = null,
  onDetails,
  onPreview,
  onChunks,
  onEdit,
  onRecognition,
  onRebuild,
  onDelete,
  onPair,
  pair = null,
}: Props) {
  const { t } = useTranslation();
  const [noteOpen, setNoteOpen] = useState(false);
  const note = material.presentation?.note ?? "";
  const canRebuild = Boolean(material.kb_name) && material.index_state !== "indexed";
  const currentJob = materialJobIsCurrent(material, job) ? job : null;
  const primary = materialPrimaryState(material, currentJob, publication);
  const progress = currentJob?.progress && currentJob.progress.total > 0
    ? `${currentJob.progress.processed}/${currentJob.progress.total}`
    : "";

  return (
    <div
      className="flex flex-wrap items-start gap-2 border-b border-[var(--border)] py-2.5 text-sm last:border-b-0"
      data-testid="material-row"
      data-material-id={material.material_id}
    >
      <span className="min-w-0 basis-full sm:flex-1 sm:basis-0">
        <span className="block truncate font-medium" title={material.filename} data-testid="material-primary-name">
          {label}
        </span>
        {material.presentation?.display_name && (
          <span className="mt-0.5 block truncate text-xs text-[var(--muted-foreground)]">{material.filename}</span>
        )}
        <span className="mt-0.5 flex flex-wrap items-center gap-1 text-xs text-[var(--muted-foreground)]">
          <span>{bytes(material.size_bytes)} · {material.mime_type}</span>
          {material.representation === "cleaned_transcript" && <span>· {t("subjectWorkbench.cleanedTranscript")}</span>}
          {pair && <span className="rounded-full border border-blue-500/40 px-1.5 py-0.5 text-[11px] text-blue-700 dark:text-blue-300" data-testid="material-pair-badge">{t("subjectDocumentPairs.title")} · {t(`subjectDocumentPairs.state_${pair.state}`)}</span>}
          {material.learning && (
            <span className="rounded-full border border-[var(--border)] px-1.5 py-0.5 text-[11px]" data-testid="material-role" data-role-source={material.learning.role_source}>
              {t(ROLE_KEYS[material.learning.role])}
            </span>
          )}
          {material.learning?.bindings.some(binding => binding.validity === "stale") && (
            <span className="text-[11px] text-amber-700 dark:text-amber-300" data-testid="material-binding-stale">{t("materialSemantics.bindingStale")}</span>
          )}
        </span>
        {note && (
          <span className="mt-1 block text-xs text-[var(--muted-foreground)]">
            <span
              className={noteOpen ? "block whitespace-pre-wrap [overflow-wrap:anywhere]" : "block overflow-hidden whitespace-pre-wrap [overflow-wrap:anywhere]"}
              style={noteOpen ? undefined : {display: "-webkit-box", WebkitLineClamp: 2, WebkitBoxOrient: "vertical"}}
              data-testid="material-note-text"
            >
              {note}
            </span>
            <button
              type="button"
              onClick={() => setNoteOpen(value => !value)}
              className="mt-0.5 text-[11px] text-[var(--primary)] underline-offset-2 hover:underline"
              data-testid="material-note-toggle"
              aria-expanded={noteOpen}
            >
              {noteOpen ? t("subjectUi.hideNote") : t("subjectUi.showNote")}
            </button>
          </span>
        )}
      </span>
      <span
        className={`mt-1 shrink-0 rounded-full border px-2 py-0.5 text-xs ${primaryClass(primary)}`}
        data-testid="material-primary-status"
        data-state={primary}
      >
        {t(PRIMARY_KEYS[primary])}{primary === "processing" && progress ? ` ${progress}` : ""}
      </span>
      <span className={`mt-1 shrink-0 text-xs ${statusClass(material.index_state)}`} data-testid="material-index-state">
        {t("subjectUi.retrievalIndex")}：{t(STATUS_KEYS[material.index_state] ?? "subjectWorkbench.statusUnknown")}
      </span>
      <button
        type="button"
        onClick={onDetails}
        disabled={busy}
        className="shrink-0 rounded-md border border-[var(--border)] px-2 py-1 text-xs disabled:opacity-50"
        data-testid="material-pipeline-details"
      >
        {t("subjectWorkbench.pipelineDetails")}
      </button>
      <button
        type="button"
        onClick={onPreview}
        disabled={busy}
        className="shrink-0 rounded-md border border-[var(--border)] px-2 py-1 text-xs disabled:opacity-50"
        data-testid="preview-material"
      >
        {t("subjectWorkbench.preview")}
      </button>
      {canRebuild && (
        <button
          type="button"
          onClick={onRebuild}
          disabled={busy}
          className="shrink-0 rounded-md border border-blue-500/60 px-2 py-1 text-xs text-blue-700 disabled:opacity-50 dark:text-blue-300"
          data-testid="rebuild-material-index"
        >
          {t("subjectWorkbench.rebuildIndex")}
        </button>
      )}
      <DropdownMenu
        label={t("subjectUi.materialActions", {name: label})}
        testId="material-more"
        trigger={<MoreHorizontal size={15} aria-hidden="true" />}
        disabled={busy}
        className="shrink-0 rounded-md border border-[var(--border)] p-1.5 text-[var(--muted-foreground)] hover:bg-[var(--muted)] hover:text-[var(--foreground)] disabled:opacity-40"
        items={[
          {
            id: "download",
            label: t("subjectWorkbench.downloadOriginal"),
            href: fileUrl,
            testId: "download-material",
          },
          {
            id: "edit",
            label: t("subjectWorkbench.editPresentation"),
            onSelect: onEdit,
            testId: "edit-material-presentation",
          },
          ...(material.representation === "lecture_signals" ? [] : [{
            id: "document",
            label: t("subjectWorkbench.documentRecognize"),
            onSelect: onRecognition,
            testId: "open-document-recognition",
          }]),
          ...(/\.(pdf|pptx)$/i.test(material.filename) ? [{
            id: "pair",
            label: t(pair ? "subjectDocumentPairs.managePair" : "subjectDocumentPairs.addOtherFormat"),
            onSelect: onPair,
            testId: "pair-document",
          }] : []),
          {
            id: "chunks",
            label: t("subjectWorkbench.viewChunks"),
            onSelect: onChunks,
            testId: "view-chunks",
          },
          {
            id: "delete",
            label: t("subjectWorkbench.delete"),
            onSelect: onDelete,
            danger: true,
            testId: "delete-material",
          },
        ]}
      />
    </div>
  );
}
