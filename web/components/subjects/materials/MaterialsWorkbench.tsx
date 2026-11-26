"use client";

import type {VisualReviewSelection} from "@/lib/subject-workbench";
import { useEffect, useMemo, useRef, useState } from "react";
import { ChevronDown, MoreHorizontal, RefreshCw } from "lucide-react";
import { useTranslation } from "react-i18next";

import SubjectDialog from "@/components/subjects/SubjectDialog";
import DocumentBatchRepair from "@/components/subjects/materials/DocumentBatchRepair";
import DocumentPairDialog from "@/components/subjects/materials/DocumentPairDialog";
import IndexBuildDialog from "@/components/subjects/materials/IndexBuildDialog";
import DropdownMenu from "@/components/ui/DropdownMenu";
import { useSubjectUi } from "@/components/subjects/SubjectUiContext";
import { useSubjectDraft } from "@/hooks/useSubjectUiState";
import { useSubjectMaterials } from "@/hooks/useSubjectMaterials";
import type { CourseNode } from "@/lib/subject-learning";
import type { CourseFilter } from "@/lib/subject-course";
import type {DocumentPairView} from "@/lib/subject-document-pairs";
import { SubjectActionError } from "@/lib/subject-results";
import {
  MATERIAL_KINDS,
  MATERIAL_KIND_LABEL_KEYS,
  JobView,
  MaterialItemView,
  MaterialKind,
  MaterialView,
  RepairPreview,
  SUBJECT_MATERIAL_CHANGED_EVENT,
  SUBJECT_META_CHANGED_EVENT,
  SubjectWorkbenchClient,
} from "@/lib/subject-workbench";
import PipelineStatus from "@/components/subjects/learning/PipelineStatus";
import DocumentRecognitionPanel from "./DocumentRecognitionPanel";
import MaterialItemEditor from "./MaterialItemEditor";
import MaterialPresentationEditor from "./MaterialPresentationEditor";
import MaterialProjectRow from "./MaterialProjectRow";
import MaterialRow from "./MaterialRow";
import CoursewareUpgrade from "./CoursewareUpgrade";
import MaterialTaskSummary from "./MaterialTaskSummary";
import MaterialTextPreview from "./MaterialTextPreview";
import MaterialUploadDialog from "./MaterialUploadDialog";

type PreviewState =
  | {mode: "material" | "chunks"; material: MaterialView; page?: number}
  | {mode: "item"; item: MaterialItemView};

export default function MaterialsWorkbench({
  subjectId,
  courseFilter = null,
  courseNodes = [],
}: {
  subjectId: string;
  courseFilter?: CourseFilter | null;
  courseNodes?: CourseNode[];
}) {
  const { t } = useTranslation();
  const state = useSubjectMaterials(subjectId);
  const reloadMaterials = state.reload;
  useEffect(() => {
    const refresh = () => { void reloadMaterials(false); };
    window.addEventListener(SUBJECT_META_CHANGED_EVENT, refresh);
    return () => window.removeEventListener(SUBJECT_META_CHANGED_EVENT, refresh);
  }, [reloadMaterials]);

  const inputRef = useRef<HTMLInputElement | null>(null);
  const [pending, setPending] = useState<File[]>([]);
  const [uploadOpen, setUploadOpen] = useState(false);
  const [busy, setBusy] = useState(false);
  const [notice, setNotice] = useState("");
  const [preview, setPreview] = useState<PreviewState | null>(null);
  const [previewDirty, setPreviewDirty] = useState(false);
  const [recognitionMaterial, setRecognitionMaterial] = useState<MaterialView | null>(null);
  const [pipelineMaterial, setPipelineMaterial] = useState<MaterialView | null>(null);
  const [repair, setRepair] = useState<RepairPreview | null>(null);
  const [batchRepairOpen, setBatchRepairOpen] = useState(false);
  const [indexBuildOpen, setIndexBuildOpen] = useState(false);
  const [pairMaterial, setPairMaterial] = useState<MaterialView | null>(null);
  const [pairs, setPairs] = useState<DocumentPairView[]>([]);
  const [editingMaterial, setEditingMaterial] = useState<MaterialView | null>(null);
  const [editingItem, setEditingItem] = useState<MaterialItemView | null>(null);
  const [projectEditorOpen, setProjectEditorOpen] = useState(false);
  const [expanded, setExpanded] = useState<string[]>([]);
  const [projectMaterials, setProjectMaterials] = useState<{scope: string; values: Record<string, MaterialView>}>({scope: "", values: {}});
  const { requestLeave } = useSubjectUi();
  const projectScope = state.client.subjectId + ":" + state.revision + ":" + state.metaRevision;

  const previewResourceId = preview
    ? preview.mode === "item" ? preview.item.item_id : preview.material.material_id
    : "closed";
  useSubjectDraft(
    { subjectId, kind: "material-text", resourceId: previewResourceId, baseVersion: null },
    previewDirty,
    t("subjectUi.draftMaterialText"),
  );

  useEffect(() => {
    let current = true;
    void state.client.listDocumentPairs().then(result => {
      if (current) setPairs(result.items);
    }).catch(() => {
      // A pair listing failure must not hide the normal materials list.
    });
    return () => { current = false; };
  }, [state.client, state.revision]);

  const pairByMaterial = useMemo(() => {
    const map = new Map<string, DocumentPairView>();
    for (const pair of pairs) for (const variant of pair.variants) map.set(variant.material_id, pair);
    return map;
  }, [pairs]);

  const visibleMaterials = useMemo(() => {
    const selected = courseFilter ? new Set(courseFilter.materialIds) : null;
    return state.materials.filter(
      material => (material.kind !== "lecture"
        || material.representation === "cleaned_transcript"
        || material.representation === "lecture_signals")
        && (!selected || selected.has(material.material_id)),
    );
  }, [state.materials, courseFilter]);

  const materialById = useMemo(
    () => new Map([...Object.values(projectMaterials.scope === projectScope ? projectMaterials.values : {}), ...visibleMaterials].map(material => [material.material_id, material])),
    [projectMaterials, projectScope, visibleMaterials],
  );

  const jobByMaterial = useMemo(() => {
    const rows = new Map<string, JobView>();
    for (const job of state.jobs) {
      const targets = job.target_material_ids && new Set(job.target_material_ids);
      for (const source of job.source_set || []) {
        if (targets && !targets.has(source.material_id)) continue;
        const previous = rows.get(source.material_id);
        if (!previous || String(job.updated_at) >= String(previous.updated_at)) {
          rows.set(source.material_id, job);
        }
      }
    }
    return rows;
  }, [state.jobs]);

  const {items: currentItems, client: projectClient, setError: reportProjectError} = state;
  useEffect(() => {
    const controller = new AbortController();
    let current = true;
    const ids = [...new Set(currentItems.filter(item => expanded.includes(item.item_id))
      .flatMap(item => item.members.map(member => member.material_id)))]
      .filter(id => !materialById.has(id));
    if (!ids.length) return;
    void (async () => {
      const loaded: MaterialView[] = [];
      for (let offset = 0; offset < ids.length; offset += 8) {
        loaded.push(...await Promise.all(ids.slice(offset, offset + 8).map(id => projectClient.getMaterial(id, controller.signal))));
      }
      if (current) setProjectMaterials(previous => ({scope: projectScope, values: {
        ...(previous.scope === projectScope ? previous.values : {}),
        ...Object.fromEntries(loaded.map(row => [row.material_id, row])),
      }}));
    })().catch(failure => {
      if (current) reportProjectError(failure instanceof Error ? failure.message : t("subjectWorkbench.actionFailed"));
    });
    return () => { current = false; controller.abort(); };
  }, [expanded, materialById, projectScope, projectClient, currentItems, reportProjectError, t]);

  const itemByMember = useMemo(() => {
    const map = new Map<string, MaterialItemView>();
    for (const item of state.items) {
      for (const member of item.members) map.set(member.material_id, item);
    }
    return map;
  }, [state.items]);

  const ungrouped = useMemo(
    () => courseFilter
      ? visibleMaterials
      : visibleMaterials.filter(material => !itemByMember.has(material.material_id)),
    [courseFilter, itemByMember, visibleMaterials],
  );

  const grouped = useMemo(() => {
    const map = new Map<MaterialKind, MaterialView[]>();
    for (const kind of MATERIAL_KINDS) map.set(kind, []);
    for (const material of ungrouped) {
      const list = map.get(material.kind) ?? [];
      list.push(material);
      map.set(material.kind, list);
    }
    return map;
  }, [ungrouped]);

  const itemsByKind = useMemo(() => {
    const map = new Map<MaterialKind, MaterialItemView[]>();
    for (const kind of MATERIAL_KINDS) map.set(kind, []);
    // A chapter filter is a material projection. Project rows would otherwise
    // reveal members from other chapters, so keep the filtered materials
    // visible individually and omit the unfiltered project aggregate.
    if (courseFilter) return map;
    for (const item of [...state.items].sort((a, b) => a.position - b.position)) {
      const list = map.get(item.kind) ?? [];
      list.push(item);
      map.set(item.kind, list);
    }
    return map;
  }, [state.items, courseFilter]);

  async function withBusy(action: () => Promise<void>) {
    setBusy(true);
    try {
      await action();
    } catch (failure) {
      const message = failure instanceof SubjectActionError ? failure.message : t("subjectWorkbench.actionFailed");
      setNotice(message);
      state.setError(message);
    } finally {
      setBusy(false);
    }
  }

  async function afterWrite(message: string) {
    setNotice(message);
    state.setError("");
    await state.reload(false);
  }

  async function openPreview(next: PreviewState) {
    if (previewDirty && !(await requestLeave({ kinds: ["material-text"], resourceId: previewResourceId }))) return;
    setPreviewDirty(false);
    setPreview(next);
  }

  async function closePreview() {
    if (previewDirty && !(await requestLeave({ kinds: ["material-text"], resourceId: previewResourceId }))) return;
    setPreviewDirty(false);
    setPreview(null);
  }

  const [recognitionSelection, setRecognitionSelection] = useState<VisualReviewSelection | undefined>(undefined);

  async function openRecognition(material: MaterialView, selection?: VisualReviewSelection) {
    if (previewDirty && !(await requestLeave({ kinds: ["material-text"], resourceId: previewResourceId }))) return;
    setPreviewDirty(false);
    setPreview(null);
    setRecognitionSelection(selection);
    setRecognitionMaterial(material);
  }

  async function closeRecognition() {
    if (!(await requestLeave({ kinds: ["visual-edit"] }))) return;
    setRecognitionMaterial(null);
    setRecognitionSelection(undefined);
  }

  async function openMaterialEditor(material: MaterialView) {
    if (previewDirty && !(await requestLeave({ kinds: ["material-text"], resourceId: previewResourceId }))) return;
    setPreviewDirty(false);
    setPreview(null);
    setEditingMaterial(material);
  }

  async function openProjectEditor(item: MaterialItemView | null) {
    if (previewDirty && !(await requestLeave({ kinds: ["material-text"], resourceId: previewResourceId }))) return;
    setPreviewDirty(false);
    setPreview(null);
    setEditingItem(item);
    setProjectEditorOpen(true);
  }

  async function deleteMaterial(material: MaterialView) {
    if (!window.confirm(t("subjectWorkbench.deleteConfirm", { name: material.presentation?.display_name || material.filename }))) return;
    await withBusy(async () => {
      const result = await state.client.deleteMaterial({
        materialId: material.material_id,
        expectedRevision: state.revision,
        expectedMaterialRevision: material.revision,
      });
      await afterWrite(
        result.rebuild_job
          ? t("subjectWorkbench.deletedRebuilding")
          : result.knowledge_state === "empty"
            ? t("subjectWorkbench.deletedEmpty")
            : t("subjectWorkbench.deletedIndexFailed"),
      );
    });
  }

  async function dissolveItem(item: MaterialItemView) {
    if (!window.confirm(t("subjectWorkbench.dissolveConfirm", {title: item.title}))) return;
    await withBusy(async () => {
      await state.client.deleteMaterialItem(item.item_id, {expectedMetaRevision: state.metaRevision});
      setExpanded(previous => previous.filter(value => value !== item.item_id));
      await afterWrite(t("subjectWorkbench.projectDissolved"));
    });
  }

  async function moveItem(item: MaterialItemView, direction: -1 | 1) {
    const siblings = itemsByKind.get(item.kind) ?? [];
    const index = siblings.findIndex(row => row.item_id === item.item_id);
    const target = siblings[index + direction];
    if (!target) return;
    await withBusy(async () => {
      await state.client.updateMaterialItem(item.item_id, {
        position: target.position,
        expectedMetaRevision: state.metaRevision,
      });
      await afterWrite(t("subjectWorkbench.projectReordered"));
    });
  }

  async function reorderMember(item: MaterialItemView, materialId: string, direction: -1 | 1) {
    const ids = item.members.map(member => member.material_id);
    const index = ids.indexOf(materialId);
    const target = index + direction;
    if (index < 0 || target < 0 || target >= ids.length) return;
    [ids[index], ids[target]] = [ids[target], ids[index]];
    await withBusy(async () => {
      await state.client.updateMaterialItem(item.item_id, {
        materialIds: ids,
        expectedMetaRevision: state.metaRevision,
      });
      await afterWrite(t("subjectWorkbench.memberReordered"));
    });
  }

  async function removeMember(item: MaterialItemView, materialId: string) {
    const ids = item.members.map(member => member.material_id).filter(value => value !== materialId);
    await withBusy(async () => {
      await state.client.updateMaterialItem(item.item_id, {
        materialIds: ids,
        expectedMetaRevision: state.metaRevision,
      });
      await afterWrite(t("subjectWorkbench.memberRemoved"));
    });
  }

  async function retryJob(jobId: string, revision: string) {
    await withBusy(async () => {
      await state.client.retryJob(jobId, revision);
      await afterWrite(t("subjectWorkbench.retryQueued"));
    });
  }

  async function cancelJob(jobId: string, revision: string) {
    await withBusy(async () => {
      await state.client.cancelJob(jobId, revision);
      await afterWrite(t("subjectWorkbench.cancelRequested"));
    });
  }

  async function rebuild(material: MaterialView, mode: "retry" | "rebuild") {
    if (!material.kb_name) return;
    await withBusy(async () => {
      await state.client.createIndexJob(material.kb_name!, state.revision, mode);
      await afterWrite(t("subjectWorkbench.retryQueued"));
    });
  }

  async function openRepair() {
    await withBusy(async () => {
      const result = await state.client.repairPreview(state.revision);
      setRepair(result);
    });
  }

  async function applyRepair() {
    if (!repair) return;
    await withBusy(async () => {
      const result = await state.client.repair({
        expectedRevision: state.revision,
        previewRevision: repair.preview_revision,
      });
      setRepair(null);
      await afterWrite(result.message);
    });
  }

  function onChoose(event: React.ChangeEvent<HTMLInputElement>) {
    const files = Array.from(event.target.files ?? []);
    event.target.value = "";
    if (!files.length) return;
    setPending(files);
    setUploadOpen(true);
  }

  function toggleExpanded(itemId: string) {
    setExpanded(previous => previous.includes(itemId)
      ? previous.filter(value => value !== itemId)
      : [...previous, itemId]);
  }

  function materialLabel(material: MaterialView): string {
    return material.presentation?.display_name || material.display_name || material.filename;
  }

  const selectedKind = state.kind || "";
  const selectedKindLabel = selectedKind
    ? t(MATERIAL_KIND_LABEL_KEYS[selectedKind])
    : t("subjectWorkbench.allKinds");

  return (
    <div className="space-y-4" data-testid="materials-workbench">
      <div className="rounded-xl border border-[var(--border)] bg-[var(--card)] p-3 sm:p-4">
        <div className="flex flex-wrap items-center gap-2">
          <div className="min-w-0 flex-1">
            <div className="text-sm font-medium">{t("subjectWorkbench.materialsTitle")}</div>
            <div className="mt-0.5 text-xs text-[var(--muted-foreground)]">{t("subjectWorkbench.revisionHint")}</div>
          </div>
          <div className="flex flex-wrap items-center gap-2">
            <button
              type="button"
              onClick={() => inputRef.current?.click()}
              disabled={busy || !state.revision}
              className="rounded-md bg-[var(--primary)] px-3 py-1.5 text-sm text-[var(--primary-foreground)] disabled:opacity-50"
              data-testid="open-upload"
            >
              {t("subjectWorkbench.uploadMaterial")}
            </button>
            <button
              type="button"
              onClick={() => void openProjectEditor(null)}
              disabled={busy || !state.metaRevision || visibleMaterials.length === 0}
              className="rounded-md border border-[var(--border)] px-3 py-1.5 text-sm disabled:opacity-50"
              data-testid="new-project"
            >
              {t("subjectWorkbench.newProject")}
            </button>
            <DropdownMenu
              label={t("subjectUi.materialKindFilter")}
              testId="material-kind-filter"
              align="start"
              trigger={(
                <span className="flex items-center gap-1.5">
                  <span className="text-xs text-[var(--muted-foreground)]">{t("subjectUi.kind")}</span>
                  <span className="text-xs font-medium" data-testid="material-kind-filter-value">{selectedKindLabel}</span>
                  <ChevronDown size={14} aria-hidden="true" />
                </span>
              )}
              className="rounded-md border border-[var(--border)] px-2.5 py-1.5 hover:bg-[var(--muted)]"
              items={[
                {
                  id: "all",
                  label: t("subjectWorkbench.allKinds"),
                  onSelect: () => state.setKind(""),
                  testId: "material-kind-all",
                },
                ...MATERIAL_KINDS.filter(kind => kind !== "lecture").map(kind => ({
                  id: kind,
                  label: t(MATERIAL_KIND_LABEL_KEYS[kind]),
                  onSelect: () => state.setKind(kind),
                  testId: `material-kind-${kind}`,
                })),
              ]}
            />
            <button
              type="button"
              onClick={() => void state.reload(false)}
              disabled={state.loading}
              aria-label={t("subjectWorkbench.refresh")}
              title={t("subjectWorkbench.refresh")}
              className="rounded-md border border-[var(--border)] p-1.5 text-[var(--muted-foreground)] hover:bg-[var(--muted)] disabled:opacity-50"
              data-testid="refresh-materials"
            >
              <RefreshCw size={16} aria-hidden="true" />
            </button>
            <DropdownMenu
              label={t("subjectUi.materialTools")}
              testId="materials-tools-more"
              trigger={<MoreHorizontal size={16} aria-hidden="true" />}
              className="rounded-md border border-[var(--border)] p-1.5 text-[var(--muted-foreground)] hover:bg-[var(--muted)]"
              items={[{
                id: "repair",
                label: t("subjectWorkbench.repairPreview"),
                onSelect: () => void openRepair(),
                disabled: busy || !state.revision,
                testId: "open-repair-preview",
              }, {
                id: "batch-repair",
                label: t("subjectWorkbench.batchRepairTitle"),
                onSelect: () => setBatchRepairOpen(true),
                disabled: busy || !state.revision,
                testId: "open-batch-repair",
              }, {
                id: "index-build",
                label: t("subjectWorkbench.indexBuildTitle"),
                onSelect: () => setIndexBuildOpen(true),
                disabled: busy || !state.revision || !state.materials.length,
                testId: "open-index-build",
              }]}
            />
          </div>
          <input
            ref={inputRef}
            type="file"
            multiple
            className="hidden"
            accept=".pdf,.epub,.ppt,.pptx,.doc,.docx,.md,.txt,.png,.jpg,.jpeg,.webp"
            onChange={onChoose}
            data-testid="material-file-input"
          />
        </div>
        <div className="mt-2 text-xs text-[var(--muted-foreground)]" data-testid="materials-loaded-count">
          {courseFilter
            ? t("courseOutline.filteredCount", {label: courseFilter.label, count: visibleMaterials.length})
            : t("subjectUi.loadedMaterials", {count: visibleMaterials.length})}
        </div>
        {(state.error || notice) && (
          <div className="mt-2 text-sm text-amber-700" role="status" data-testid="materials-message">
            {state.error || notice}
          </div>
        )}
      </div>

      {visibleMaterials.length === 0 && courseFilter && !state.loading && (
        <div className="mt-3 rounded-lg border border-dashed p-4 text-sm opacity-70" data-testid="course-filter-empty">
          {t("courseOutline.noMaterials")}
        </div>
      )}
      {visibleMaterials.length === 0 && !courseFilter && state.items.length === 0 && !state.loading && (
        <div className="rounded-xl border border-dashed border-[var(--border)] p-8 text-center text-sm opacity-60">
          {t("subjectWorkbench.emptyMaterials")}
        </div>
      )}

      {MATERIAL_KINDS.map((kind) => {
        const rows = grouped.get(kind) ?? [];
        const projects = itemsByKind.get(kind) ?? [];
        if (!rows.length && !projects.length) return null;
        return (
          <div key={kind} className="rounded-xl border border-[var(--border)] bg-[var(--card)] p-3 sm:p-4" data-testid={`material-group-${kind}`}>
            <div className="text-sm font-medium">{t(MATERIAL_KIND_LABEL_KEYS[kind])}</div>
            <div className="mt-2">
              {projects.map((item, itemIndex) => (
                <MaterialProjectRow
                  key={item.item_id}
                  item={item}
                  isOpen={expanded.includes(item.item_id)}
                  busy={busy}
                  materialById={materialById}
                  fileUrl={materialId => state.client.fileUrl(materialId, true)}
                  onToggle={() => toggleExpanded(item.item_id)}
                  onPreview={() => void openPreview({mode: "item", item})}
                  onEdit={() => void openProjectEditor(item)}
                  onMove={direction => void moveItem(item, direction)}
                  onDissolve={() => void dissolveItem(item)}
                  canMoveUp={itemIndex > 0}
                  canMoveDown={itemIndex < projects.length - 1}
                  onPreviewMember={material => void openPreview({mode: "material", material})}
                  onEditMember={material => void openMaterialEditor(material)}
                  onMoveMember={(materialId, direction) => void reorderMember(item, materialId, direction)}
                  onRemoveMember={materialId => void removeMember(item, materialId)}
                />
              ))}

              {rows.map((material) => (
                <MaterialRow
                  key={material.material_id}
                  material={material}
                  label={materialLabel(material)}
                  busy={busy}
                  fileUrl={state.client.fileUrl(material.material_id, true)}
                  publication={state.publications[material.material_id] ?? null}
                  job={jobByMaterial.get(material.material_id) ?? null}
                  onDetails={() => setPipelineMaterial(material)}
                  onPreview={() => void openPreview({mode: "material", material})}
                  onChunks={() => void openPreview({mode: "chunks", material})}
                  onEdit={() => void openMaterialEditor(material)}
                  onRecognition={() => void openRecognition(material)}
                  onRebuild={() => void rebuild(material, "rebuild")}
                  onDelete={() => void deleteMaterial(material)}
                  onPair={() => setPairMaterial(material)}
                  pair={pairByMaterial.get(material.material_id) ?? null}
                />
              ))}
            </div>
          </div>
        );
      })}

      {state.nextCursor && (
        <button type="button" onClick={() => void state.loadMore()} className="rounded-md border border-[var(--border)] px-3 py-1.5 text-sm">
          {t("subjectWorkbench.loadMore")}
        </button>
      )}

      <CoursewareUpgrade client={state.client}/>
      <MaterialTaskSummary
        jobs={state.jobs}
        materials={state.materials}
        busy={busy}
        loading={state.loading}
        nextCursor={state.jobsNextCursor}
        onRetry={(jobId, revision) => void retryJob(jobId, revision)}
        onCancel={(jobId, revision) => void cancelJob(jobId, revision)}
        onLoadMore={() => void state.loadMoreJobs()}
      />

      {preview && (
        <SubjectDialog
          open
          onClose={() => void closePreview()}
          bare
          width="wide"
          labelledBy="material-preview-title"
          testId="material-preview-dialog"
        >
          <MaterialTextPreview
            key={preview.mode + ":" + (preview.mode === "item" ? preview.item.item_id : preview.material.material_id)}
            client={state.client}
            mode={preview.mode}
            material={preview.mode === "item" ? undefined : preview.material}
            initialPage={preview.mode === "item" ? undefined : preview.page}
            item={preview.mode === "item" ? preview.item : undefined}
            onDirtyChange={setPreviewDirty}
            onOpenSource={(mid, page) => {void state.client.getMaterial(mid).then(material => openPreview({mode: "material", material, page})).catch(failure => state.setError(String(failure)));}}
            onClose={() => void closePreview()}
            onOpenRecognition={(material, selection) => void openRecognition(material, selection)}
          />
        </SubjectDialog>
      )}

      {recognitionMaterial && (
        <SubjectDialog
          open
          onClose={() => void closeRecognition()}
          title={t("subjectWorkbench.documentTitle")}
          subtitle={recognitionMaterial.presentation?.display_name || recognitionMaterial.filename}
          width="wide"
          testId="document-recognition-dialog"
          closeTestId="document-recognition-close"
        >
          <DocumentRecognitionPanel
            key={recognitionMaterial.material_id}
            client={state.client}
            material={recognitionMaterial}
            initialVisualSelection={recognitionSelection}
            onApplied={() => {
              void state.reload(false);
            }}
          />
        </SubjectDialog>
      )}

      <SubjectDialog
        open={Boolean(pipelineMaterial)}
        onClose={() => setPipelineMaterial(null)}
        title={t("subjectWorkbench.pipelineDetails")}
        width="wide"
        testId="pipeline-status-dialog"
      >
        {pipelineMaterial && (
          <PipelineStatus
            key={pipelineMaterial.material_id}
            onRepair={() => {setPipelineMaterial(null); setBatchRepairOpen(true);}}
            client={state.client}
            material={pipelineMaterial}
            onChanged={() => { void state.reload(false); }}
            onClose={() => setPipelineMaterial(null)}
            onReview={() => {
              const material = pipelineMaterial;
              setPipelineMaterial(null);
              void openRecognition(material);
            }}
          />
        )}
      </SubjectDialog>

      <SubjectDialog
        open={Boolean(repair)}
        onClose={() => setRepair(null)}
        title={t("subjectWorkbench.repairTitle")}
        width="md"
        testId="repair-preview-dialog"
      >
        {repair && (
          <div className="p-4" data-testid="repair-preview">
            {repair.differences.length === 0 && <div className="text-sm opacity-60">{t("subjectWorkbench.repairNone")}</div>}
            <div className="space-y-1">
              {repair.differences.map((difference) => (
                <div key={`${difference.material_id}-${difference.kind}`} className="rounded bg-[var(--muted)] p-2 text-xs">
                  <span className="font-medium">{difference.filename}</span> · {difference.message}
                </div>
              ))}
            </div>
            {repair.differences.length > 0 && (
              <button type="button" onClick={() => void applyRepair()} disabled={busy || !repair.can_repair} className="mt-3 rounded-md bg-[var(--primary)] px-3 py-1.5 text-sm text-[var(--primary-foreground)] disabled:opacity-50">
                {t("subjectWorkbench.repairAction")}
              </button>
            )}
          </div>
        )}
      </SubjectDialog>

      <MaterialUploadDialog
        open={uploadOpen}
        files={pending}
        materials={state.materials}
        items={state.items}
        expectedRevision={state.revision}
        client={state.client}
        courseNodes={courseNodes}
        defaultCourseNodeId={courseFilter?.kind === "node" ? courseFilter.key : undefined}
        onClose={() => {
          setUploadOpen(false);
          setPending([]);
        }}
        onDone={() => {
          void state.reload(false).then(() => window.dispatchEvent(new Event(SUBJECT_MATERIAL_CHANGED_EVENT)));
        }}
        onError={(message) => state.setError(message)}
      />

      <MaterialPresentationEditor
        material={editingMaterial}
        client={state.client}
        metaRevision={state.metaRevision}
        onClose={() => setEditingMaterial(null)}
        onSaved={async message => { await afterWrite(message); }}
      />

      <MaterialItemEditor
        open={projectEditorOpen}
        client={state.client}
        materials={state.materials}
        items={state.items}
        metaRevision={state.metaRevision}
        editing={editingItem}
        initialKind={state.kind || undefined}
        onClose={() => { setProjectEditorOpen(false); setEditingItem(null); }}
        onSaved={async message => { await afterWrite(message); }}
      />
      <DocumentBatchRepair client={state.client} open={batchRepairOpen} onClose={() => setBatchRepairOpen(false)}
        onLocate={(mid, page) => { void state.client.getMaterial(mid).then(material => {
          setBatchRepairOpen(false);
          return openPreview({mode: "material", material, page});
        }).catch(failure => state.setError(String(failure))); }} />
      <IndexBuildDialog client={state.client} materials={state.materials} revision={state.revision}
        open={indexBuildOpen} onClose={() => setIndexBuildOpen(false)} />
      <DocumentPairDialog client={state.client} material={pairMaterial} materials={state.materials}
        onPreview={(mid, page) => {void state.client.getMaterial(mid).then(material => {
          setPairMaterial(null); return openPreview({mode: "material", material, page});
        }).catch(failure => state.setError(String(failure)));}}
        pairs={pairs} open={Boolean(pairMaterial)} onClose={() => setPairMaterial(null)}
        onChanged={pair => {
          setPairs(current => pair
            ? [...current.filter(row => row.document_id !== pair.document_id), pair]
            : current.filter(row => !row.variants.some(variant => variant.material_id === pairMaterial?.material_id)));
          void state.reload(false);
        }} />
    </div>
  );
}
