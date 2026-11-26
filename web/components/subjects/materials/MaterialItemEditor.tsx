"use client";

import { useEffect, useMemo, useRef, useState } from "react";
import { useTranslation } from "react-i18next";

import SubjectDialog from "@/components/subjects/SubjectDialog";
import { SubjectActionError } from "@/lib/subject-results";
import { useSubjectUi } from "@/components/subjects/SubjectUiContext";
import { useSubjectDraft } from "@/hooks/useSubjectUiState";
import {
  MATERIAL_KINDS,
  MATERIAL_KIND_LABEL_KEYS,
  MaterialItemView,
  MaterialKind,
  MaterialView,
  SubjectWorkbenchClient,
  uuid4,
} from "@/lib/subject-workbench";
import { MATERIAL_ROLES, type MaterialRole } from "@/lib/subject-learning";

type Props = {
  open: boolean;
  client: SubjectWorkbenchClient;
  materials: MaterialView[];
  items: MaterialItemView[];
  metaRevision: string;
  editing?: MaterialItemView | null;
  initialKind?: MaterialKind;
  onClose: () => void;
  onSaved: (message: string) => Promise<void> | void;
};

export default function MaterialItemEditor({
  open,
  client,
  materials,
  items,
  metaRevision,
  editing,
  initialKind,
  onClose,
  onSaved,
}: Props) {
  const {t} = useTranslation();
  const itemRequestId = useRef("");
  const [kind, setKind] = useState<MaterialKind>(initialKind ?? "assignment");
  const [title, setTitle] = useState("");
  const [note, setNote] = useState("");
  const [selected, setSelected] = useState<string[]>([]);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [hydratedKey, setHydratedKey] = useState("");
  const [projectRole, setProjectRole] = useState<MaterialRole | "">("");
  const [initialProjectRole, setInitialProjectRole] = useState<MaterialRole | "">("");
  const [savedItemId, setSavedItemId] = useState<string | null>(null);
  const { requestLeave } = useSubjectUi();

  useEffect(() => {
    if (!open) {
      setHydratedKey("");
      return;
    }
    setKind(editing?.kind ?? initialKind ?? "assignment");
    setTitle(editing?.title ?? "");
    setNote(editing?.note ?? "");
    setSelected(editing?.members.map(member => member.material_id) ?? []);
    setError("");
    setBusy(false);
    setHydratedKey(`${editing?.item_id ?? "new"}:${initialKind ?? "assignment"}`);
    setProjectRole("");
    setInitialProjectRole("");
    setSavedItemId(null);
    itemRequestId.current = uuid4();
    let active = true;
    void client.getMaterialSemantics().then(overview => {
      if (!active) return;
      const role = editing ? overview.projects[editing.item_id]?.role ?? "" : "";
      setProjectRole(role);
      setInitialProjectRole(role);
    }).catch(() => { /* role editing remains optional */ });
    return () => { active = false; };
  }, [client, editing, initialKind, open]);

  const assigned = useMemo(() => {
    const set = new Set<string>();
    for (const item of items) {
      if (editing && item.item_id === editing.item_id) continue;
      for (const member of item.members) set.add(member.material_id);
    }
    return set;
  }, [editing, items]);

  const available = useMemo(
    () => materials
      .filter(material => material.kind === kind && !material.deleted && !assigned.has(material.material_id))
      .sort((a, b) => a.filename.localeCompare(b.filename)),
    [assigned, kind, materials],
  );
  const byId = useMemo(() => new Map(materials.map(material => [material.material_id, material])), [materials]);

  const initialSelection = editing?.members.map(member => member.material_id) ?? [];
  const baselineKind = editing?.kind ?? initialKind ?? "assignment";
  const dirty = open && hydratedKey === `${editing?.item_id ?? "new"}:${initialKind ?? "assignment"}` && (
    kind !== baselineKind
    || title !== (editing?.title ?? "")
    || note !== (editing?.note ?? "")
    || projectRole !== initialProjectRole
    || selected.length !== initialSelection.length
    || selected.some((value, index) => value !== initialSelection[index])
  );
  useSubjectDraft(
    {
      subjectId: client.subjectId,
      kind: "material-metadata",
      resourceId: editing?.item_id ?? `new:${baselineKind}`,
      baseVersion: metaRevision || editing?.revision || null,
    },
    dirty,
    t("subjectUi.draftMetadata"),
  );

  if (!open) return null;

  async function requestClose() {
    if (await requestLeave({ kinds: ["material-metadata"], resourceId: editing?.item_id ?? `new:${baselineKind}` })) onClose();
  }

  function toggle(materialId: string) {
    setSelected(previous => previous.includes(materialId)
      ? previous.filter(value => value !== materialId)
      : [...previous, materialId]);
  }

  function move(materialId: string, direction: -1 | 1) {
    setSelected(previous => {
      const index = previous.indexOf(materialId);
      const target = index + direction;
      if (index < 0 || target < 0 || target >= previous.length) return previous;
      const next = [...previous];
      [next[index], next[target]] = [next[target], next[index]];
      return next;
    });
  }

  async function save() {
    if (!title.trim()) {
      setError(t("subjectWorkbench.projectTitleRequired"));
      return;
    }
    setBusy(true);
    setError("");
    try {
      let itemId = savedItemId ?? editing?.item_id;
      if (savedItemId) {
        // The item was already committed; retry only the separate role step.
      } else if (editing) {
        await client.updateMaterialItem(editing.item_id, {
          title: title.trim(),
          note,
          kind,
          materialIds: selected,
          expectedMetaRevision: metaRevision,
          requestId: itemRequestId.current,
        });
      } else {
        const created = await client.createMaterialItem({
          kind,
          title: title.trim(),
          note,
          materialIds: selected,
          expectedMetaRevision: metaRevision,
          requestId: itemRequestId.current,
        });
        itemId = created.item.item_id;
      }
      if (itemId && projectRole !== initialProjectRole) {
        setSavedItemId(itemId);
        const overview = await client.getMaterialSemantics();
        await client.applyMaterialSemantics({
          expectedRevision: overview.revision,
          commands: [{action: "set_project_role", item_id: itemId, role: projectRole || null}],
        });
      }
      await onSaved(editing ? t("subjectWorkbench.projectSaved") : t("subjectWorkbench.projectCreated"));
      onClose();
    } catch (failure) {
      setError(failure instanceof SubjectActionError ? failure.message : t("subjectWorkbench.actionFailed"));
    } finally {
      setBusy(false);
    }
  }

  return (
    <SubjectDialog
      open
      onClose={() => void requestClose()}
      title={editing ? t("subjectWorkbench.editProject") : t("subjectWorkbench.newProject")}
      width="md"
      testId="material-item-editor"
      closeTestId="material-item-editor-close"
    >
      <div className="p-4">
        {savedItemId && <p className="mb-2 text-xs text-amber-700" role="status">{t("materialSemantics.projectPartial")}</p>}
        <div className="grid gap-2 sm:grid-cols-2">
          <label className="text-xs">
            <span className="mb-1 block opacity-60">{t("subjectWorkbench.projectKind")}</span>
            <select
              value={kind}
              onChange={event => { setKind(event.target.value as MaterialKind); setSelected([]); }}
              disabled={busy || !!savedItemId}
              className="w-full rounded border border-[var(--border)] bg-transparent px-2 py-1.5 text-sm"
              data-testid="project-kind"
            >
              {MATERIAL_KINDS.filter(value => value !== "lecture").map(value => (
                <option key={value} value={value}>{t(MATERIAL_KIND_LABEL_KEYS[value])}</option>
              ))}
            </select>
          </label>
          <label className="text-xs">
            <span className="mb-1 block opacity-60">{t("subjectWorkbench.projectTitle")}</span>
            <input
              value={title}
              maxLength={200}
              onChange={event => setTitle(event.target.value)}
              disabled={busy || !!savedItemId}
              className="w-full rounded border border-[var(--border)] bg-transparent px-2 py-1.5 text-sm"
              data-testid="project-title"
            />
          </label>
          <label className="text-xs sm:col-span-2">
            <span className="mb-1 block opacity-60">{t("subjectWorkbench.projectNote")}</span>
            <textarea
              value={note}
              maxLength={4000}
              rows={2}
              onChange={event => setNote(event.target.value)}
              disabled={busy || !!savedItemId}
              className="w-full rounded border border-[var(--border)] bg-transparent px-2 py-1.5 text-sm"
              data-testid="project-note"
            />
          </label>
        </div>

        <div className="mt-4 text-xs">
          <label className="mt-3 block text-xs">
            <span className="mb-1 block opacity-60">{t("materialSemantics.projectRole")}</span>
            <select value={projectRole} onChange={event => setProjectRole(event.target.value as MaterialRole | "")} disabled={busy} className="w-full rounded border border-[var(--border)] bg-transparent px-2 py-1.5 text-sm" data-testid="project-role">
              <option value="">{t("materialSemantics.projectRoleNone")}</option>
              {MATERIAL_ROLES.map(role => <option key={role} value={role}>{t(role === "unspecified" ? "materialSemantics.roleStatusUnspecified" : `materialSemantics.role${role[0].toUpperCase()}${role.slice(1)}`)}</option>)}
            </select>
          </label>
          <div className="font-medium">{t("subjectWorkbench.projectMembers")}</div>
          {selected.length > 0 && (
            <div className="mt-1 space-y-1 rounded border border-[var(--border)] bg-[var(--muted)]/50 p-2" data-testid="project-selected-members">
              {selected.map((materialId, index) => {
                const material = byId.get(materialId);
                return (
                  <div key={materialId} className="flex flex-wrap items-center gap-1">
                    <span className="min-w-0 flex-1 truncate">{material?.presentation?.display_name || material?.filename || materialId}</span>
                    <button type="button" onClick={() => move(materialId, -1)} disabled={busy || !!savedItemId || index === 0} className="rounded border border-[var(--border)] px-1 disabled:opacity-30">{t("subjectWorkbench.moveUp")}</button>
                    <button type="button" onClick={() => move(materialId, 1)} disabled={busy || !!savedItemId || index === selected.length - 1} className="rounded border border-[var(--border)] px-1 disabled:opacity-30">{t("subjectWorkbench.moveDown")}</button>
                    <button type="button" onClick={() => toggle(materialId)} disabled={busy || !!savedItemId} className="rounded border border-[var(--border)] px-1">{t("subjectWorkbench.remove")}</button>
                  </div>
                );
              })}
            </div>
          )}
          <div className="mt-2 max-h-48 space-y-1 overflow-y-auto">
            {available.map(material => (
              <label key={material.material_id} className="flex items-center gap-2 rounded border border-[var(--border)] p-1.5">
                <input
                  type="checkbox"
                  checked={selected.includes(material.material_id)}
                  onChange={() => toggle(material.material_id)}
                  disabled={busy || !!savedItemId}
                />
                <span className="min-w-0 flex-1 truncate">{material.presentation?.display_name || material.filename}</span>
                <span className="text-[10px] opacity-50">{material.filename}</span>
              </label>
            ))}
            {available.length === 0 && <div className="opacity-50">{t("subjectWorkbench.projectNoAvailable")}</div>}
          </div>
        </div>

        {error && <div className="mt-3 text-sm text-red-700" role="alert">{error}</div>}
        <div className="mt-4 flex justify-end gap-2">
          <button type="button" onClick={() => void requestClose()} disabled={busy} className="rounded border border-[var(--border)] px-3 py-1.5 text-sm disabled:opacity-50">{t("subjectWorkbench.cancel")}</button>
          <button type="button" onClick={() => void save()} disabled={busy} className="rounded bg-[var(--primary)] px-4 py-1.5 text-sm text-[var(--primary-foreground)] disabled:opacity-50" data-testid="save-project">{t("subjectWorkbench.save")}</button>
        </div>
      </div>
    </SubjectDialog>
  );
}
