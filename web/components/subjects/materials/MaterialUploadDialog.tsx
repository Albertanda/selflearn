"use client";

import DocumentBudgetEditor from "./DocumentBudgetEditor";
import { budgetPayload, type BudgetDraft } from "@/components/subjects/learning/BudgetEditor";
import { useEffect, useMemo, useState } from "react";
import { useTranslation } from "react-i18next";

import { SubjectActionError } from "@/lib/subject-results";
import { MATERIAL_ROLES, type CourseNode, type MaterialRole } from "@/lib/subject-learning";
import SubjectDialog from "@/components/subjects/SubjectDialog";
import { useSubjectUi } from "@/components/subjects/SubjectUiContext";
import { useSubjectDraft } from "@/hooks/useSubjectUiState";
import {
  FileClassification,
  findConflicts,
  isAudioFile,
  MATERIAL_KINDS,
  MATERIAL_KIND_LABEL_KEYS,
  MaterialItemView,
  MaterialKind,
  MaterialView,
  SUBJECT_MATERIAL_CHANGED_EVENT,
  planBatches,
  suggestedKind,
  SubjectWorkbenchClient,
} from "@/lib/subject-workbench";

type FilePresentation = {display_name: string; note: string};
const EMPTY_PRESENTATION: FilePresentation = {display_name: "", note: ""};
const ROLE_LABEL_KEYS: Record<MaterialRole, string> = {
  primary: "materialSemantics.rolePrimary",
  reference: "materialSemantics.roleReference",
  practice: "materialSemantics.rolePractice",
  assessment: "materialSemantics.roleAssessment",
  lecture: "materialSemantics.roleLecture",
  unspecified: "materialSemantics.roleUnspecified",
};

export default function MaterialUploadDialog({
  open,
  files,
  materials,
  items,
  expectedRevision,
  client,
  courseNodes,
  defaultCourseNodeId,
  onClose,
  onDone,
  onError,
}: {
  open: boolean;
  files: File[];
  materials: MaterialView[];
  items: MaterialItemView[];
  expectedRevision: string;
  client: SubjectWorkbenchClient;
  courseNodes: CourseNode[];
  defaultCourseNodeId?: string;
  onClose: () => void;
  onDone: () => void;
  onError: (message: string) => void;
}) {
  const { t } = useTranslation();
  const [classifications, setClassifications] = useState<FileClassification[]>([]);
  const [presentations, setPresentations] = useState<FilePresentation[]>([]);
  const [replace, setReplace] = useState(false);
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState("");
  const [knownMaterials, setKnownMaterials] = useState(materials);
  const [knownItems, setKnownItems] = useState(items);
  const [loadingMaterials, setLoadingMaterials] = useState(false);
  const [projectMode, setProjectMode] = useState<"none" | "new" | "existing">("none");
  const [projectItemId, setProjectItemId] = useState("");
  const [projectTitle, setProjectTitle] = useState("");
  const [projectNote, setProjectNote] = useState("");
  const [submitted, setSubmitted] = useState(false);
  const [advancedOpen, setAdvancedOpen] = useState(false);
  const [strategy, setStrategy] = useState<"all_pages" | "problem_pages">("all_pages");
  const [coursewareBudget, setCoursewareBudget] = useState<BudgetDraft | null>(null);
  const [autoRepair, setAutoRepair] = useState<boolean | null>(null);
  const [role, setRole] = useState<MaterialRole | "">("");
  const [courseNodeId, setCourseNodeId] = useState(defaultCourseNodeId ?? "");
  const [semanticsIds, setSemanticsIds] = useState<string[]>([]);
  useEffect(() => {
    if (!open) return;
    setAutoRepair(null);
    setStrategy("all_pages");
    setCoursewareBudget(null);
    const controller = new AbortController();
    void client.getDocumentPolicy(controller.signal).then(policy => {
      if (!controller.signal.aborted) setAutoRepair(policy.auto_repair_after_parse);
    }).catch(() => {
      if (!controller.signal.aborted) setMessage(t("subjectWorkbench.documentPolicyLoadFailed"));
    });
    return () => controller.abort();
  }, [client, open, t]);
  const [semanticsBusy, setSemanticsBusy] = useState(false);
  const { requestLeave } = useSubjectUi();
  useSubjectDraft(
    {
      subjectId: client.subjectId,
      kind: "material-upload",
      resourceId: files.map(file => file.name).join("|") || "empty",
      baseVersion: expectedRevision || null,
    },
    open && ((files.length > 0 && !submitted) || semanticsIds.length > 0),
    t("subjectUi.draftUpload"),
  );

  useEffect(() => {
    if (!open) return;
    setClassifications(files.map((file) => ({ file, kind: suggestedKind(file.name) })));
    setPresentations(files.map(() => ({...EMPTY_PRESENTATION})));
    setReplace(false);
    setMessage("");
    setProjectMode("none");
    setProjectItemId("");
    setProjectTitle("");
    setProjectNote("");
    setSubmitted(false);
    setAdvancedOpen(false);
    setRole("");
    setCourseNodeId(defaultCourseNodeId ?? "");
    setSemanticsIds([]);
    setSemanticsBusy(false);
  }, [files, open, defaultCourseNodeId]);

  useEffect(() => {
    if (!open) return;
    const controller = new AbortController();
    let current = true;
    setLoadingMaterials(true);
    void Promise.all([
      client.listAllMaterials(controller.signal),
      client.listMaterialItems(controller.signal),
    ]).then(([page, itemPage]) => {
      if (current) {
        setKnownMaterials(page.items);
        setKnownItems(itemPage.items);
      }
    }).catch(() => {
      if (current) setMessage(t("subjectWorkbench.actionFailed"));
    }).finally(() => {
      if (current) setLoadingMaterials(false);
    });
    return () => { current = false; controller.abort(); };
  }, [files, open, client, t]);

  const conflicts = useMemo(
    () => findConflicts(classifications, knownMaterials),
    [classifications, knownMaterials],
  );
  const audio = classifications.filter((item) => isAudioFile(item.file.name));
  const batches = planBatches(classifications);
  const isCourseware = (name: string, kind: string) => /\.pptx?$/i.test(name) || (kind === "ppt" && /\.pdf$/i.test(name));
  const hasCourseware = classifications.some(item => isCourseware(item.file.name, item.kind));
  const commonKind = classifications.length > 0 && classifications.every(item => item.kind === classifications[0].kind)
    ? classifications[0].kind
    : null;
  const projectOptions = useMemo(
    () => commonKind ? knownItems.filter(item => item.kind === commonKind) : [],
    [commonKind, knownItems],
  );

  if (!open) return null;

  async function requestClose() {
    if (busy || semanticsBusy) return;
    if (await requestLeave({ kinds: ["material-upload"], resourceId: files.map(file => file.name).join("|") || "empty" })) onClose();
  }

  function updateKind(index: number, kind: MaterialKind) {
    setClassifications((previous) =>
      previous.map((item, itemIndex) => (itemIndex === index ? { ...item, kind } : item)),
    );
    setProjectMode("none");
    setProjectItemId("");
  }

  function updatePresentation(index: number, patch: Partial<FilePresentation>) {
    setPresentations(previous => previous.map((row, rowIndex) => rowIndex === index ? {...row, ...patch} : row));
  }

  async function applySemantics(materialIds: string[]): Promise<boolean> {
    if (!materialIds.length || (!role && !courseNodeId)) return true;
    setSemanticsBusy(true);
    setMessage("");
    try {
      const overview = await client.getMaterialSemantics();
      const commands: Array<Record<string, unknown>> = [];
      if (role) {
        for (const materialId of materialIds) {
          commands.push({action: "set_role", material_id: materialId, role});
        }
      }
      if (courseNodeId) {
        for (const materialId of materialIds) {
          commands.push({
            action: "set_bindings",
            material_id: materialId,
            bindings: [{course_node_id: courseNodeId, source_scope: {kind: "whole"}}],
          });
        }
      }
      await client.applyMaterialSemantics({expectedRevision: overview.revision, commands});
      setSemanticsIds([]);
      window.dispatchEvent(new Event(SUBJECT_MATERIAL_CHANGED_EVENT));
      return true;
    } catch (failure) {
      const text = failure instanceof SubjectActionError ? failure.message : t("subjectWorkbench.actionFailed");
      setSemanticsIds(materialIds);
      setMessage(t("materialSemantics.uploadedSemanticsFailed", {message: text}));
      return false;
    } finally {
      setSemanticsBusy(false);
    }
  }

  async function submit() {
    if (autoRepair === null) return;
    if (!classifications.length) return;
    if (audio.length) {
      setMessage(t("subjectWorkbench.audioRejected"));
      return;
    }
    if (conflicts.length && !replace) {
      setMessage(t("subjectWorkbench.replaceNeeded"));
      return;
    }
    if (projectMode !== "none" && !commonKind) {
      setMessage(t("subjectWorkbench.projectMixedKinds"));
      return;
    }
    if (projectMode === "new" && !projectTitle.trim()) {
      setMessage(t("subjectWorkbench.projectTitleRequired"));
      return;
    }
    if (projectMode === "existing" && !projectItemId) {
      setMessage(t("subjectWorkbench.projectSelectRequired"));
      return;
    }
    setBusy(true);
    setMessage("");
    let revision = expectedRevision;
    const failures: string[] = [];
    const completed = new Set<File>();
    const uploadedIds: string[] = [];
    let uploaded = 0;
    try {
      // Categories are visibly separate sub-batches; a failure in one does not
      // pretend the others were rolled back atomically.
      for (const batch of batches) {
        const batchFiles = batch.files;
        const replacements = conflicts
          .filter((item) => item.kind === batch.kind && batchFiles.some((file) => file.name === item.file.name))
          .map((item) => ({
            file_index: batchFiles.findIndex((file) => file.name === item.file.name),
            material_id: item.existing.material_id,
            expected_material_revision: item.existing.revision,
          }));
        const fileMetadata = batchFiles.flatMap((file, fileIndex) => {
          const globalIndex = classifications.findIndex(item => item.file === file);
          const row = presentations[globalIndex] ?? EMPTY_PRESENTATION;
          const update: {file_index: number; display_name?: string; note?: string} = {file_index: fileIndex};
          if (row.display_name.trim()) update.display_name = row.display_name.trim();
          if (row.note.trim()) update.note = row.note;
          return Object.keys(update).length > 1 ? [update] : [];
        });
        const selectedItem = projectMode === "existing"
          ? projectOptions.find(item => item.item_id === projectItemId)
          : null;
        try {
          // An earlier background index may advance catalog state between
          // category batches. Refresh that revision, but retain the explicit
          // replacement target revision the user actually confirmed.
          revision = (await client.listMaterials({limit: 1})).revision;
          const result = await client.upload({
            kind: batch.kind,
            files: batchFiles,
            expectedRevision: revision,
            replacements,
            fileMetadata,
            itemId: selectedItem?.item_id,
            itemExpectedRevision: selectedItem?.revision,
            newItem: projectMode === "new" ? {title: projectTitle.trim(), note: projectNote} : null,
            autoRepairAfterParse: autoRepair,
            ...(batchFiles.some(file => isCourseware(file.name, batch.kind)) ? {
              coursewareStrategy: strategy, coursewareBudget: coursewareBudget ? budgetPayload(coursewareBudget) : null,
            } : {}),
          });
          revision = result.catalog_revision;
          uploaded += result.materials.length;
          uploadedIds.push(...result.materials.map(material => material.material_id));
          batchFiles.forEach(file => completed.add(file));
        } catch (failure) {
          const text =
            failure instanceof SubjectActionError
              ? failure.message
              : t("subjectWorkbench.uploadBatchFailed", { kind: t(MATERIAL_KIND_LABEL_KEYS[batch.kind]) });
          failures.push(`${t(MATERIAL_KIND_LABEL_KEYS[batch.kind])}: ${text}`);
        }
      }
      const semanticsOk = advancedOpen && uploadedIds.length && (role || courseNodeId)
        ? await applySemantics([...semanticsIds, ...uploadedIds]) : semanticsIds.length === 0;
      if (failures.length) {
        const keepIndexes = classifications.map((item, index) => completed.has(item.file) ? -1 : index).filter(index => index >= 0);
        setClassifications(previous => keepIndexes.map(index => previous[index]));
        setPresentations(previous => keepIndexes.map(index => previous[index]));
        onDone();
        const current = await client.listAllMaterials();
        const currentItems = await client.listMaterialItems();
        setKnownMaterials(current.items);
        setKnownItems(currentItems.items);
        setMessage(previous => [failures.join("；"), !semanticsOk ? previous : ""].filter(Boolean).join("；"));
        onError(failures.join("；"));
      } else {
        setMessage(t("subjectWorkbench.uploadQueued", { count: uploaded }));
        setSubmitted(true);
        setClassifications([]);
        onDone();
        if (semanticsOk) onClose();
      }
    } finally {
      setBusy(false);
    }
  }

  return (
    <SubjectDialog
      open
      onClose={() => void requestClose()}
      title={t("subjectWorkbench.confirmClassification")}
      width="md"
      testId="material-upload-dialog"
      closeTestId="material-upload-close"
    >
      <div className="p-4">
        <p className="mt-1 text-xs opacity-60">{t("subjectWorkbench.classificationHint")}</p>
        {classifications.some(item => /\.jpe?g$/i.test(item.file.name)) && (
          <p className="mt-2 text-xs opacity-70" data-testid="upload-ocr-notice">
            {t("subjectWorkbench.uploadOcrNotice", {count: classifications.filter(item => /\.jpe?g$/i.test(item.file.name)).length})}
          </p>
        )}
        <div className="mt-3 space-y-2">
          {classifications.map((item, index) => (
            <div key={`${item.file.name}-${index}`} className="rounded-lg border p-2 text-sm" data-testid="classification-row">
              <div className="flex flex-wrap items-center gap-2">
                <span className="min-w-0 flex-1 truncate" title={item.file.name}>
                  {item.file.name}
                </span>
                <select
                  aria-label={`${t("subjectWorkbench.categoryFor")} ${item.file.name}`}
                  value={item.kind}
                  onChange={(event) => updateKind(index, event.target.value as MaterialKind)}
                  disabled={busy}
                  className="rounded-md border bg-transparent px-2 py-1 text-sm"
                >
                  {MATERIAL_KINDS.filter((kind) => kind !== "lecture").map((kind) => (
                    <option key={kind} value={kind}>
                      {t(MATERIAL_KIND_LABEL_KEYS[kind])}
                    </option>
                  ))}
                </select>
              </div>
              <div className="mt-2 grid gap-2 sm:grid-cols-2">
                <input
                  value={presentations[index]?.display_name ?? ""}
                  maxLength={200}
                  placeholder={t("subjectWorkbench.displayName")}
                  onChange={event => updatePresentation(index, {display_name: event.target.value})}
                  disabled={busy}
                  className="rounded border bg-transparent px-2 py-1 text-xs"
                  data-testid="upload-display-name"
                />
                <input
                  value={presentations[index]?.note ?? ""}
                  maxLength={4000}
                  placeholder={t("subjectWorkbench.note")}
                  onChange={event => updatePresentation(index, {note: event.target.value})}
                  disabled={busy}
                  className="rounded border bg-transparent px-2 py-1 text-xs"
                  data-testid="upload-note"
                />
              </div>
            </div>
          ))}
        </div>

        {batches.length === 1 && commonKind && (
          <div className="mt-3 rounded-lg border p-2" data-testid="upload-project-options">
            <div className="text-xs font-medium">{t("subjectWorkbench.uploadProjectTitle")}</div>
            <p className="mt-0.5 text-[11px] opacity-60">{t("subjectWorkbench.uploadProjectHint")}</p>
            <div className="mt-2 flex flex-wrap gap-2 text-xs">
              <label className="flex items-center gap-1"><input type="radio" name="upload-project" checked={projectMode === "none"} onChange={() => setProjectMode("none")} />{t("subjectWorkbench.projectNone")}</label>
              <label className="flex items-center gap-1"><input type="radio" name="upload-project" checked={projectMode === "new"} onChange={() => setProjectMode("new")} data-testid="upload-project-new" />{t("subjectWorkbench.projectNew")}</label>
              {projectOptions.length > 0 && <label className="flex items-center gap-1"><input type="radio" name="upload-project" checked={projectMode === "existing"} onChange={() => setProjectMode("existing")} data-testid="upload-project-existing" />{t("subjectWorkbench.projectExisting")}</label>}
            </div>
            {projectMode === "existing" && (
              <select value={projectItemId} onChange={event => setProjectItemId(event.target.value)} disabled={busy} className="mt-2 w-full rounded border bg-transparent px-2 py-1 text-xs" data-testid="upload-project-select">
                <option value="">{t("subjectWorkbench.projectChoose")}</option>
                {projectOptions.map(item => <option key={item.item_id} value={item.item_id}>{item.title} · {t("subjectWorkbench.projectMemberCount", {count: item.members.length})}</option>)}
              </select>
            )}
            {projectMode === "new" && (
              <div className="mt-2 grid gap-2 sm:grid-cols-2">
                <input value={projectTitle} maxLength={200} placeholder={t("subjectWorkbench.projectTitle")} onChange={event => setProjectTitle(event.target.value)} disabled={busy} className="rounded border bg-transparent px-2 py-1 text-xs" data-testid="upload-project-title" />
                <input value={projectNote} maxLength={4000} placeholder={t("subjectWorkbench.projectNote")} onChange={event => setProjectNote(event.target.value)} disabled={busy} className="rounded border bg-transparent px-2 py-1 text-xs" data-testid="upload-project-note" />
              </div>
            )}
          </div>
        )}
        {batches.length > 1 && (
          <div className="mt-3 text-xs opacity-60" data-testid="upload-mixed-batches">
            {t("subjectWorkbench.mixedBatches", { count: batches.length })} {t("subjectWorkbench.projectMixedKinds")}
          </div>
        )}
        <label className="mt-3 flex items-center gap-2 rounded-lg border p-2 text-xs" data-testid="upload-auto-repair-row">
          <input type="checkbox" checked={autoRepair ?? false} onChange={event => setAutoRepair(event.target.checked)} disabled={busy || autoRepair === null} data-testid="upload-auto-repair" />
          {t(hasCourseware ? "subjectWorkbench.coursewareAutoRead" : "subjectWorkbench.documentAutoRepair")}
        </label>
        {hasCourseware && <div className="mt-2 space-y-2">
          <label className="flex items-center justify-between gap-2 text-xs">
            {t("subjectWorkbench.coursewareStrategy")}
            <select className="rounded border bg-transparent p-1" value={strategy}
              onChange={e => setStrategy(e.target.value as typeof strategy)} disabled={busy || !autoRepair}>
              <option value="all_pages">{t("subjectWorkbench.coursewareAllPages")}</option>
              <option value="problem_pages">{t("subjectWorkbench.coursewareProblemPages")}</option>
            </select>
          </label>
          <p className="text-xs opacity-70">{t("subjectWorkbench.coursewareUploadHint")}</p>
          <DocumentBudgetEditor testId="courseware-upload-budget" targetCount={null} maxSingleOutput={4096}
            value={coursewareBudget} onChange={setCoursewareBudget} onReset={() => setCoursewareBudget(null)}
            disabled={busy || !autoRepair} />
        </div>}
        <details className="mt-3 rounded-lg border p-2" open={advancedOpen} onToggle={event => setAdvancedOpen((event.currentTarget as HTMLDetailsElement).open)} data-testid="upload-advanced">
          <summary className="cursor-pointer text-xs font-medium">{t("materialSemantics.uploadAdvanced")}</summary>
          <p className="mt-1 text-[11px] opacity-60">{t("materialSemantics.uploadAdvancedHint")}</p>
          <div className="mt-2 grid gap-2 sm:grid-cols-2">
            <label className="text-xs">
              <span className="opacity-70">{t("materialSemantics.role")}</span>
              <select value={role} onChange={event => setRole(event.target.value as MaterialRole | "")} disabled={busy || semanticsBusy || semanticsIds.length > 0} className="mt-1 w-full rounded border bg-transparent px-2 py-1 text-sm" data-testid="upload-role">
                <option value="">{t("materialSemantics.inheritRole")}</option>
                {MATERIAL_ROLES.map(item => <option key={item} value={item}>{t(ROLE_LABEL_KEYS[item])}</option>)}
              </select>
              {!role && projectMode === "none" && <span className="text-[11px] opacity-70">{t("materialSemantics.roleNoGroup")}</span>}
            </label>
            <label className="text-xs">
              <span className="opacity-70">{t("materialSemantics.chapter")}</span>
              <select value={courseNodeId} onChange={event => setCourseNodeId(event.target.value)} disabled={busy || semanticsBusy || semanticsIds.length > 0} className="mt-1 w-full rounded border bg-transparent px-2 py-1 text-sm" data-testid="upload-course-node">
                <option value="">{t("materialSemantics.noChapter")}</option>
                {courseNodes.map(node => <option key={node.id} value={node.id}>{node.title}</option>)}
              </select>
            </label>
          </div>
          {semanticsIds.length > 0 && (
            <button type="button" onClick={() => void applySemantics(semanticsIds).then(ok => { if (ok && classifications.length === 0) onClose(); })} disabled={semanticsBusy} className="mt-2 rounded-md border border-amber-500/60 px-3 py-1 text-xs text-amber-800 disabled:opacity-50 dark:text-amber-200" data-testid="upload-semantics-retry">
              {semanticsBusy ? t("materialSemantics.saving") : t("materialSemantics.retrySemantics")}
            </button>
          )}
        </details>
        {audio.length > 0 && (
          <div className="mt-3 rounded-md bg-amber-500/10 p-2 text-sm text-amber-700">{t("subjectWorkbench.audioRejected")}</div>
        )}
        {conflicts.length > 0 && (
          <label className="mt-3 flex items-start gap-2 rounded-md bg-amber-500/10 p-2 text-sm text-amber-700">
            <input type="checkbox" checked={replace} onChange={(event) => setReplace(event.target.checked)} disabled={busy} className="mt-0.5" />
            <span>
              {t("subjectWorkbench.replaceConfirm", { count: conflicts.length })}
              <span className="mt-1 block text-xs opacity-70">
                {conflicts.map((item) => item.existing.filename).join("、")}
              </span>
            </span>
          </label>
        )}
        {message && <div className="mt-3 text-sm text-amber-700">{message}</div>}
        <div className="mt-4 flex justify-end gap-2">
          <button type="button" onClick={() => void requestClose()} disabled={busy} className="rounded-md border px-3 py-1.5 text-sm disabled:opacity-50" data-testid="material-upload-cancel">
            {t("subjectWorkbench.cancel")}
          </button>
          <button
            type="button"
            onClick={() => void submit()}
            disabled={busy || autoRepair === null || semanticsBusy || semanticsIds.length > 0 || loadingMaterials || audio.length > 0 || classifications.length === 0}
            className="rounded-md bg-blue-600 px-4 py-1.5 text-sm text-white disabled:opacity-50"
            data-testid="confirm-upload"
          >
            {busy ? t("subjectWorkbench.uploading") : t("subjectWorkbench.uploadAndIndex")}
          </button>
        </div>
      </div>
    </SubjectDialog>
  );
}
