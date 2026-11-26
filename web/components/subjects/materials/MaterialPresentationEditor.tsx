"use client";

import { useEffect, useRef, useState } from "react";
import { useTranslation } from "react-i18next";

import SubjectDialog from "@/components/subjects/SubjectDialog";
import { SubjectActionError } from "@/lib/subject-results";
import { useSubjectUi } from "@/components/subjects/SubjectUiContext";
import { useSubjectDraft } from "@/hooks/useSubjectUiState";
import {
  MaterialView,
  SUBJECT_MATERIAL_CHANGED_EVENT,
  SubjectWorkbenchClient,
} from "@/lib/subject-workbench";
import { MATERIAL_ROLES, validateLocator, type CourseNode, type MaterialLearningMeta, type MaterialRole } from "@/lib/subject-learning";

type RangeDraft = { id: string; nodeId: string; locator: string; changed: boolean };

const ROLE_LABEL_KEYS: Record<MaterialRole, string> = {
  primary: "materialSemantics.rolePrimary",
  reference: "materialSemantics.roleReference",
  practice: "materialSemantics.rolePractice",
  assessment: "materialSemantics.roleAssessment",
  lecture: "materialSemantics.roleLecture",
  unspecified: "materialSemantics.roleUnspecified",
};

export default function MaterialPresentationEditor({
  material,
  client,
  metaRevision,
  onClose,
  onSaved,
}: {
  material: MaterialView | null;
  client: SubjectWorkbenchClient;
  metaRevision: string;
  onClose: () => void;
  onSaved: (message: string) => Promise<void> | void;
}) {
  const {t} = useTranslation();
  const loadedMaterialId = useRef<string | null>(null);
  const [displayName, setDisplayName] = useState("");
  const [note, setNote] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [hydratedId, setHydratedId] = useState<string | null>(null);
  const [semantics, setSemantics] = useState<MaterialLearningMeta | null>(null);
  const [courseNodes, setCourseNodes] = useState<CourseNode[]>([]);
  const [semanticsRevision, setSemanticsRevision] = useState("");
  const [roleChoice, setRoleChoice] = useState<MaterialRole | "inherit">("inherit");
  const [chapterIds, setChapterIds] = useState<string[]>([]);
  const [initialRole, setInitialRole] = useState<MaterialRole | "inherit">("inherit");
  const [initialChapters, setInitialChapters] = useState<string[]>([]);
  const [ranges, setRanges] = useState<RangeDraft[]>([]);
  const [initialRanges, setInitialRanges] = useState("[]");
  const [semanticsBusy, setSemanticsBusy] = useState(false);
  const [semanticsMessage, setSemanticsMessage] = useState("");
  const [semanticsError, setSemanticsError] = useState("");
  const { requestLeave } = useSubjectUi();

  useEffect(() => {
    if (!material) {
      loadedMaterialId.current = null;
      setHydratedId(null);
      return;
    }
    if (loadedMaterialId.current === material.material_id) return;
    loadedMaterialId.current = material.material_id;
    setDisplayName(material.presentation?.display_name ?? "");
    setNote(material.presentation?.note ?? "");
    setError("");
    setBusy(false);
    setSemanticsMessage("");
    setSemanticsError("");
    setHydratedId(material.material_id);
    let active = true;
    setSemantics(null);
    setCourseNodes([]);
    setSemanticsRevision("");
    void client.getLearningStructure().then(structure => {
      if (!active) return;
      const meta = structure.semantics.materials[material.material_id] ?? null;
      setSemantics(meta);
      setCourseNodes(structure.course.nodes);
      setSemanticsRevision(structure.semantics.revision);
      const nextRole: MaterialRole | "inherit" = meta?.role_source === "explicit" ? meta.role : "inherit";
      const nextChapters = (meta?.bindings ?? []).filter(binding => binding.source_scope.kind === "whole").map(binding => binding.course_node_id);
      setRoleChoice(nextRole);
      setInitialRole(nextRole);
      setChapterIds(nextChapters);
      setInitialChapters(nextChapters);
      const nextRanges = (meta?.bindings ?? []).filter(binding => binding.source_scope.kind === "range").map(binding => ({id: binding.id, nodeId: binding.course_node_id, locator: JSON.stringify(binding.source_scope.kind === "range" ? binding.source_scope.locator : {}), changed: false}));
      setRanges(nextRanges);
      setInitialRanges(JSON.stringify(nextRanges));
    }).catch(failure => {
      if (active) setSemanticsError(failure instanceof Error ? failure.message : t("subjectWorkbench.actionFailed"));
    });
    return () => { active = false; };
  }, [material, client, t]);

  const presentationDirty = Boolean(material && hydratedId === material.material_id) && (
    displayName !== (material?.presentation?.display_name ?? "")
    || note !== (material?.presentation?.note ?? "")
  );
  const semanticDirty = Boolean(material && hydratedId === material.material_id) && (
    [...chapterIds].sort().join("|") !== [...initialChapters].sort().join("|")
    || roleChoice !== initialRole || JSON.stringify(ranges) !== initialRanges
  );
  const dirty = presentationDirty || semanticDirty;
  useSubjectDraft(
    {
      subjectId: client.subjectId,
      kind: "material-metadata",
      resourceId: material?.material_id ?? "closed",
      baseVersion: metaRevision || material?.revision || null,
    },
    dirty,
    t("subjectUi.draftMetadata"),
  );

  if (!material) return null;
  const current = material;

  async function requestClose() {
    if (await requestLeave({ kinds: ["material-metadata"], resourceId: current.material_id })) onClose();
  }

  async function save() {
    setBusy(true);
    setError("");
    try {
      await client.updateMaterialPresentation(current.material_id, {
        displayName: displayName.trim() ? displayName.trim() : null,
        note,
        expectedMetaRevision: metaRevision,
      });
      await onSaved(t("subjectWorkbench.presentationSaved"));
      onClose();
    } catch (failure) {
      setError(failure instanceof SubjectActionError ? failure.message : t("subjectWorkbench.actionFailed"));
    } finally {
      setBusy(false);
    }
  }

  async function saveSemantics() {
    setSemanticsBusy(true);
    setSemanticsError("");
    setSemanticsMessage("");
    try {
      const commands: Array<Record<string, unknown>> = [];
      const explicitRole = semantics?.role_source === "explicit" ? semantics.role : null;
      if (roleChoice === "inherit") {
        if (explicitRole !== null) commands.push({action: "set_role", material_id: current.material_id, role: null});
      } else if (explicitRole !== roleChoice) {
        commands.push({action: "set_role", material_id: current.material_id, role: roleChoice});
      }
      if ([...chapterIds].sort().join("|") !== [...initialChapters].sort().join("|") || JSON.stringify(ranges) !== initialRanges) {
        const changedRanges = ranges.filter(range => range.changed).map(range => {
          const locator = validateLocator(JSON.parse(range.locator));
          if (locator.kind === "unlocated") throw new Error(t("materialSemantics.rangeInvalid"));
          return {course_node_id: range.nodeId, source_scope: {kind: "range", locator}};
        });
        commands.push({
          action: "set_bindings",
          preserve_range_ids: ranges.filter(range => !range.changed).map(range => range.id),
          material_id: current.material_id,
          bindings: [...chapterIds.map(nodeId => ({course_node_id: nodeId, source_scope: {kind: "whole"}})), ...changedRanges],
        });
      }
      if (!commands.length) {
        setSemanticsMessage(t("materialSemantics.semanticsSaved"));
        return;
      }
      const result = await client.applyMaterialSemantics({
        expectedRevision: semanticsRevision,
        commands,
      });
      const next = result.materials[current.material_id] ?? null;
      setSemantics(next);
      setSemanticsRevision(result.revision);
      const nextRole: MaterialRole | "inherit" = next?.role_source === "explicit" ? next.role : "inherit";
      const nextChapters = (next?.bindings ?? []).filter(binding => binding.source_scope.kind === "whole").map(binding => binding.course_node_id);
      setRoleChoice(nextRole);
      setInitialRole(nextRole);
      setChapterIds(nextChapters);
      setInitialChapters(nextChapters);
      const nextRanges = (next?.bindings ?? []).filter(binding => binding.source_scope.kind === "range").map(binding => ({id: binding.id, nodeId: binding.course_node_id, locator: JSON.stringify(binding.source_scope.kind === "range" ? binding.source_scope.locator : {}), changed: false}));
      setRanges(nextRanges);
      setInitialRanges(JSON.stringify(nextRanges));
      window.dispatchEvent(new Event(SUBJECT_MATERIAL_CHANGED_EVENT));
      setSemanticsMessage(t("materialSemantics.semanticsSaved"));
      await onSaved(t("materialSemantics.semanticsSaved"));
    } catch (failure) {
      setSemanticsError(failure instanceof Error ? failure.message : t("subjectWorkbench.actionFailed"));
    } finally {
      setSemanticsBusy(false);
    }
  }

  return (
    <SubjectDialog
      open
      onClose={() => void requestClose()}
      title={t("subjectWorkbench.editPresentation")}
      subtitle={current.filename}
      width="sm"
      testId="material-presentation-editor"
      closeTestId="material-presentation-close"
    >
      <div className="p-4">
        <label className="block text-xs">
          <span className="mb-1 block opacity-60">{t("subjectWorkbench.displayName")}</span>
          <input
            value={displayName}
            maxLength={200}
            onChange={event => setDisplayName(event.target.value)}
            disabled={busy}
            className="w-full rounded border border-[var(--border)] bg-transparent px-2 py-1.5 text-sm"
            data-testid="material-display-name"
          />
        </label>
        <label className="mt-3 block text-xs">
          <span className="mb-1 block opacity-60">{t("subjectWorkbench.note")}</span>
          <textarea
            value={note}
            maxLength={4000}
            rows={4}
            onChange={event => setNote(event.target.value)}
            disabled={busy}
            className="w-full rounded border border-[var(--border)] bg-transparent px-2 py-1.5 text-sm"
            data-testid="material-note"
          />
        </label>
        <p className="mt-2 text-[11px] opacity-60">{t("subjectWorkbench.presentationHint")}</p>

        <div className="mt-4 border-t border-[var(--border)] pt-3" data-testid="material-semantics-section">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <div className="text-sm font-medium">{t("materialSemantics.effectiveRole")}</div>
            <span className="rounded-full border px-2 py-0.5 text-[11px] opacity-70" data-testid="material-effective-role">
              {semantics ? t(semantics.role === "unspecified" ? "materialSemantics.roleStatusUnspecified" : ROLE_LABEL_KEYS[semantics.role]) : "—"}
              {semantics?.role_source === "inherited" ? ` · ${t("materialSemantics.roleSourceInherited")}` : semantics?.role_source === "explicit" ? ` · ${t("materialSemantics.roleSourceExplicit")}` : semantics?.role_source === "default" ? ` · ${t("materialSemantics.roleSourceDefault")}` : ""}
            </span>
          </div>
          {semantics?.role_source === "inherited" && material.presentation?.item?.title && (
            <p className="mt-1 text-[11px] opacity-60">{t("materialSemantics.inheritedFromProject", {title: material.presentation.item.title})}</p>
          )}
          {semantics?.role_source === "explicit" && <p className="mt-1 text-[11px] opacity-60">{t("materialSemantics.explicitOverride")}</p>}
          <label className="mt-2 block text-xs">
            <span className="mb-1 block opacity-60">{t("materialSemantics.role")}</span>
            <select value={roleChoice} onChange={event => setRoleChoice(event.target.value as MaterialRole | "inherit")} disabled={semanticsBusy || busy} className="w-full rounded border border-[var(--border)] bg-transparent px-2 py-1.5 text-sm" data-testid="material-role-select">
              <option value="inherit">{t("materialSemantics.inheritRole")}</option>
              {MATERIAL_ROLES.map(item => <option key={item} value={item}>{t(ROLE_LABEL_KEYS[item])}</option>)}
            </select>
            {roleChoice === "inherit" && !material.presentation?.item && <span className="text-[11px] opacity-70">{t("materialSemantics.roleNoGroup")}</span>}
          </label>
          <label className="mt-2 block text-xs">
            <span className="mb-1 block opacity-60">{t("materialSemantics.chapter")}</span>
            <select multiple size={Math.min(4, Math.max(2, courseNodes.length))} value={chapterIds} onChange={event => setChapterIds(Array.from(event.target.selectedOptions).map(option => option.value))} disabled={semanticsBusy || busy || courseNodes.length === 0} className="w-full rounded border border-[var(--border)] bg-transparent px-2 py-1.5 text-sm" data-testid="material-chapter-select">
              {courseNodes.map(node => <option key={node.id} value={node.id}>{node.title}</option>)}
            </select>
          </label>
          <div className="mt-1 text-[11px] opacity-60">{t("materialSemantics.noChapter")} · {t("materialSemantics.wholeMaterial")}</div>
          <details className="mt-2 text-xs" data-testid="material-range-bindings">
            <summary>{t("materialSemantics.rangeSettings")}</summary>
            <p className="my-1 opacity-70">{t("materialSemantics.rangeHint")}</p>
            {ranges.map((range, index) => {
              const binding = semantics?.bindings.find(item => item.id === range.id);
              let simple: {kind?: string; page?: number; slide?: number; start?: number; end?: number; start_ms?: number; end_ms?: number} = {};
              try { simple = JSON.parse(range.locator); } catch { /* allow editing invalid JSON */ }
              const update = (patch: Partial<RangeDraft>) => setRanges(previous => previous.map((item, i) => i === index ? {...item, ...patch, changed: true} : item));
              return <div key={range.id} className="my-2 rounded border border-[var(--border)] p-2" data-testid="material-range-row">
                <select aria-label={t("materialSemantics.chapter")} value={range.nodeId} onChange={event => update({nodeId: event.target.value})} className="w-full rounded border bg-transparent p-1">
                  {courseNodes.map(node => <option key={node.id} value={node.id}>{node.title}</option>)}
                </select>
                <label className="block mt-1">{t("materialSemantics.rangeType")}
                  <select value={["page", "slide", "text_range", "time_range"].includes(simple.kind ?? "") ? simple.kind : "legacy"} onChange={event => {
                    const kind = event.target.value;
                    const locator = kind === "page" || kind === "slide" ? {kind, [kind]: 1} : kind === "text_range" ? {kind, start: 0, end: 1} : {kind, start_ms: 0, end_ms: 1000};
                    update({locator: JSON.stringify(locator)});
                  }} className="w-full rounded border bg-transparent p-1" data-testid="material-range-type">
                    <option value="page">{t("materialSemantics.rangePage")}</option>
                    <option value="slide">{t("materialSemantics.rangeSlide")}</option>
                    <option value="text_range">{t("materialSemantics.rangeText")}</option>
                    <option value="time_range">{t("materialSemantics.rangeTime")}</option>
                    {!['page', 'slide', 'text_range', 'time_range'].includes(simple.kind ?? '') && <option value="legacy">{t("materialSemantics.rangeLegacy")}</option>}
                  </select>
                </label>
                {(simple.kind === "page" || simple.kind === "slide") && <label className="block mt-1">{simple.kind === "page" ? t("materialSemantics.rangePage") : t("materialSemantics.rangeSlide")}
                  <input type="number" min="1" value={simple.kind === "page" ? simple.page : simple.slide} onChange={event => update({locator: JSON.stringify({kind: simple.kind, [simple.kind!]: Number(event.target.value)})})} className="w-full rounded border bg-transparent p-1" data-testid="material-range-number" />
                </label>}
                {(simple.kind === "text_range" || simple.kind === "time_range") && <div className="mt-1 grid grid-cols-2 gap-2">
                  {([simple.kind === "text_range" ? "start" : "start_ms", simple.kind === "text_range" ? "end" : "end_ms"] as const).map((field, fieldIndex) => <label key={field}>{t(fieldIndex === 0 ? "materialSemantics.rangeStart" : "materialSemantics.rangeEnd")}{simple.kind === "time_range" ? ` (${t("materialSemantics.rangeMilliseconds")})` : ""}
                    <input type="number" min="0" value={simple[field]} onChange={event => update({locator: JSON.stringify({...simple, [field]: Number(event.target.value)})})} className="w-full rounded border bg-transparent p-1" data-testid={fieldIndex === 0 ? "material-range-start" : "material-range-end"} />
                  </label>)}
                </div>}
                {!['page', 'slide', 'text_range', 'time_range'].includes(simple.kind ?? '') && <details className="mt-1"><summary>{t("materialSemantics.rangeLegacy")}</summary><code className="break-all">{range.locator}</code></details>}
                <div className="mt-1 flex gap-2 items-center">
                  <span>{binding?.validity === "current" ? t("materialSemantics.bindingCurrent") : binding?.validity === "deleted" ? t("materialSemantics.bindingDeleted") : binding ? t("materialSemantics.bindingStale") : ""}</span>
                  {binding && simple.kind !== "image_region" && <button type="button" onClick={() => update({})} data-testid="material-range-rebind">{t("materialSemantics.rangeRebind")}</button>}
                  <button type="button" onClick={() => setRanges(previous => previous.filter((_, i) => i !== index))} data-testid="material-range-remove">{t("materialSemantics.rangeRemove")}</button>
                </div>
              </div>;
            })}
            <button type="button" disabled={!courseNodes.length} onClick={() => setRanges(previous => [...previous, {id: `new-${Date.now()}-${previous.length}`, nodeId: courseNodes[0].id, locator: '{"kind":"page","page":1}', changed: true}])} data-testid="material-range-add">{t("materialSemantics.rangeAdd")}</button>
          </details>
          <div className="mt-2 flex flex-wrap items-center gap-2">
            <button type="button" onClick={() => void saveSemantics()} disabled={semanticsBusy || busy || !semanticDirty} className="rounded border border-[var(--border)] px-3 py-1 text-xs disabled:opacity-50" data-testid="save-material-semantics">{semanticsBusy ? t("materialSemantics.saving") : t("materialSemantics.saveBindings")}</button>
            {semanticsMessage && <span className="text-[11px] text-emerald-700 dark:text-emerald-300" role="status" data-testid="material-semantics-message">{semanticsMessage}</span>}
          </div>
          {semanticsError && <div className="mt-1 text-xs text-red-700 dark:text-red-300" role="alert" data-testid="material-semantics-error">{semanticsError}</div>}
        </div>
        {error && <div className="mt-2 text-sm text-red-700" role="alert">{error}</div>}
        <div className="mt-4 flex justify-end gap-2">
          <button type="button" onClick={() => void requestClose()} disabled={busy} className="rounded border border-[var(--border)] px-3 py-1.5 text-sm disabled:opacity-50" data-testid="material-presentation-cancel">{t("subjectWorkbench.cancel")}</button>
          <button type="button" onClick={() => void save()} disabled={busy || semanticDirty} className="rounded bg-[var(--primary)] px-4 py-1.5 text-sm text-[var(--primary-foreground)] disabled:opacity-50" data-testid="save-material-presentation">{t("subjectWorkbench.save")}</button>
        </div>
      </div>
    </SubjectDialog>
  );
}
