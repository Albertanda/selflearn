"use client";

import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { ChevronDown, ChevronRight, FolderTree, Menu, Pencil, Plus, RefreshCw, Trash2, X } from "lucide-react";
import { useTranslation } from "react-i18next";

import SubjectDialog from "@/components/subjects/SubjectDialog";
import { apiFetch } from "@/lib/api";
import type { CourseNode, CourseTreeView, MaterialSemanticsOverview } from "@/lib/subject-learning";
import {
  SUBJECT_MATERIAL_CHANGED_EVENT,
  SubjectWorkbenchClient,
} from "@/lib/subject-workbench";
import { SubjectActionError } from "@/lib/subject-results";
import {
  buildCourseFilter,
  childNodes,
  unclassifiedMaterialIds,
  type CourseFilter,
} from "@/lib/subject-course";

export type { CourseFilter };

type Props = {
  subjectId: string;
  selected: string | null;
  onChange: (filter: CourseFilter | null) => void;
  onNodes?: (nodes: CourseNode[]) => void;
};

type Structure = {
  course: CourseTreeView;
  semantics: MaterialSemanticsOverview;
};

function errorText(value: unknown, fallback: string): string {
  if (value instanceof SubjectActionError && value.message) return value.message;
  if (value instanceof Error && value.message) return value.message;
  return fallback;
}

export default function CourseOutline({ subjectId, selected, onChange, onNodes }: Props) {
  const { t } = useTranslation();
  const clientRef = useRef(new SubjectWorkbenchClient(apiFetch, subjectId));
  if (clientRef.current.subjectId !== subjectId) {
    clientRef.current = new SubjectWorkbenchClient(apiFetch, subjectId);
  }
  const client = clientRef.current;
  const [data, setData] = useState<Structure | null>(null);
  const [loading, setLoading] = useState(true);
  const [busy, setBusy] = useState("");
  const [error, setError] = useState("");
  const [collapsed, setCollapsed] = useState(false);
  const [mobileOpen, setMobileOpen] = useState(false);
  const [editing, setEditing] = useState(false);
  const [addParent, setAddParent] = useState<string | null | undefined>(undefined);
  const [newTitle, setNewTitle] = useState("");
  const [renaming, setRenaming] = useState<string | null>(null);
  const [renameTitle, setRenameTitle] = useState("");
  const [bindingTarget, setBindingTarget] = useState("");
  const [conflict, setConflict] = useState<CourseNode | null>(null);
  const mounted = useRef(true);
  const syncedSelection = useRef<string | null | undefined>(undefined);
  const lastUserSelection = useRef<string | null>(selected);
  const onChangeRef = useRef(onChange);
  const onNodesRef = useRef(onNodes);
  onChangeRef.current = onChange;
  onNodesRef.current = onNodes;

  const load = useCallback(async () => {
    setLoading(true);
    try {
      const next = await client.getLearningStructure();
      if (!mounted.current) return;
      setData(next);
      onNodesRef.current?.(next.course.nodes);
      setError("");
    } catch (failure) {
      if (mounted.current) setError(errorText(failure, t("courseOutline.actionFailed")));
    } finally {
      if (mounted.current) setLoading(false);
    }
  }, [client, t]);

  useEffect(() => {
    mounted.current = true;
    void load();
    return () => { mounted.current = false; };
  }, [load]);

  useEffect(() => {
    const refresh = () => { void load(); };
    window.addEventListener(SUBJECT_MATERIAL_CHANGED_EVENT, refresh);
    return () => window.removeEventListener(SUBJECT_MATERIAL_CHANGED_EVENT, refresh);
  }, [load]);

  const nodes = useMemo(() => data?.course.nodes ?? [], [data]);
  const children = useMemo(() => childNodes(nodes), [nodes]);
  const unclassifiedIds = useMemo(
    () => data ? unclassifiedMaterialIds(data.semantics) : [],
    [data],
  );

  useEffect(() => {
    if (!data) return;
    // Refresh a selected chapter's material IDs when metadata changes, but
    // never pull a user who chose "all" back to an old chapter while the URL
    // is still settling. lastUserSelection is null only for the "all" choice.
    const changed = syncedSelection.current !== selected;
    if (changed) {
      syncedSelection.current = selected;
      lastUserSelection.current = selected;
    } else if (lastUserSelection.current === null) {
      return;
    }
    if (!selected) {
      onChangeRef.current(null);
      return;
    }
    if (selected === "unclassified") {
      onChangeRef.current(buildCourseFilter(nodes, data.semantics, "unclassified", t("courseOutline.unclassified")));
      return;
    }
    const filter = buildCourseFilter(nodes, data.semantics, selected, t("courseOutline.unclassified"));
    onChangeRef.current(filter);
  }, [data, selected, nodes, unclassifiedIds, t]);

  async function command(commands: Array<Record<string, unknown>>): Promise<boolean> {
    if (!data || busy) return false;
    setBusy("course");
    setError("");
    try {
      const result = await client.applyCourseCommands({
        expectedRevision: data.course.revision,
        commands,
      });
      setData(previous => previous ? {...previous, course: result} : previous);
      onNodesRef.current?.(result.nodes);
      window.dispatchEvent(new Event(SUBJECT_MATERIAL_CHANGED_EVENT));
      return true;
    } catch (failure) {
      setError(errorText(failure, t("courseOutline.actionFailed")));
      return false;
    } finally {
      setBusy("");
    }
  }

  function beginAdd(parentId: string | null) {
    setAddParent(parentId);
    setNewTitle("");
    setRenaming(null);
  }

  async function submitAdd() {
    const title = newTitle.trim();
    if (!title) return;
    const parent = addParent === undefined ? null : addParent;
    const ok = await command([{action: "create", parent_id: parent, title, node_kind: parent ? "section" : "chapter"}]);
    if (ok) {
      setAddParent(undefined);
      setNewTitle("");
    }
  }

  function beginRename(node: CourseNode) {
    setRenaming(node.id);
    setRenameTitle(node.title);
    setAddParent(undefined);
  }

  async function submitRename(node: CourseNode) {
    const title = renameTitle.trim();
    if (!title || title === node.title) {
      setRenaming(null);
      return;
    }
    if (await command([{action: "update", node_id: node.id, title}])) setRenaming(null);
  }

  async function move(node: CourseNode, delta: -1 | 1) {
    const siblings = children.get(node.parent_id) ?? [];
    const index = siblings.findIndex(row => row.id === node.id);
    const target = index + delta;
    if (target < 0 || target >= siblings.length) return;
    await command([{action: "move", node_id: node.id, parent_id: node.parent_id, order: target}]);
  }

  async function remove(node: CourseNode, options: {unbind?: boolean; reparent?: boolean; bindingTarget?: string} = {}) {
    const commandRow: Record<string, unknown> = {
      action: "delete",
      node_id: node.id,
      child_action: options.reparent ? "reparent" : "reject",
      reparent_to: null,
      binding_action: options.bindingTarget ? "reparent" : options.unbind ? "unbind" : "reject",
      ...(options.bindingTarget ? {binding_reparent_to: options.bindingTarget} : {}),
    };
    const ok = await command([commandRow]);
    if (ok) {
      setConflict(null);
    } else if (data) {
      // The server rejected because children or bindings still exist. Keep the
      // explicit recovery choices visible instead of silently cascading.
      setConflict(node);
    }
  }

  function renderTree(parentId: string | null, depth: number): React.ReactNode {
    const rows = children.get(parentId) ?? [];
    return rows.map(node => (
      <li key={node.id}>
        <div
          className={`group flex items-center gap-1 rounded-md ${selected === node.id ? "bg-[var(--secondary)]" : "hover:bg-[var(--muted)]"}`}
          style={{paddingLeft: `${Math.min(depth, 10) * 12 + 4}px`}}
        >
          <button
            type="button"
            aria-current={selected === node.id ? "true" : undefined}
            aria-label={t("courseOutline.filterNode", {title: node.title})}
            onClick={() => {
              lastUserSelection.current = node.id;
              onChange(buildCourseFilter(nodes, data?.semantics ?? {revision: "", materials: {}, deleted_material_ids: [], projects: {}, bindings: []}, node.id, t("courseOutline.unclassified")));
              setMobileOpen(false);
            }}
            onKeyDown={event => {
              if (!editing) return;
              if (event.key === "F2" || event.key === "Enter") {
                event.preventDefault();
                beginRename(node);
              } else if (event.altKey && event.key === "ArrowUp") {
                event.preventDefault();
                void move(node, -1);
              } else if (event.altKey && event.key === "ArrowDown") {
                event.preventDefault();
                void move(node, 1);
              } else if (event.key === "Delete") {
                event.preventDefault();
                void remove(node);
              }
            }}
            className="min-w-0 flex-1 truncate px-1 py-1 text-left text-sm"
            data-testid={`course-node-${node.id}`}
          >
            {node.title}
          </button>
          {editing && (
            <span className="flex shrink-0 items-center gap-0.5 opacity-70 group-hover:opacity-100">
              <button type="button" aria-label={t("courseOutline.addChild")} title={t("courseOutline.addChild")} onClick={() => beginAdd(node.id)} className="rounded p-0.5 hover:bg-[var(--background)]" data-testid={`course-add-child-${node.id}`}><Plus size={13} /></button>
              <button type="button" aria-label={t("courseOutline.rename")} title={t("courseOutline.rename")} onClick={() => beginRename(node)} className="rounded p-0.5 hover:bg-[var(--background)]"><Pencil size={13} /></button>
              <button type="button" aria-label={t("courseOutline.moveUp")} title={t("courseOutline.moveUp")} onClick={() => void move(node, -1)} className="rounded p-0.5 hover:bg-[var(--background)]"><ChevronDown size={13} className="rotate-180" /></button>
              <button type="button" aria-label={t("courseOutline.moveDown")} title={t("courseOutline.moveDown")} onClick={() => void move(node, 1)} className="rounded p-0.5 hover:bg-[var(--background)]"><ChevronDown size={13} /></button>
              <select aria-label={t("courseOutline.moveTo")} title={t("courseOutline.moveTo")} value={node.parent_id ?? ""} onChange={event => void command([{action: "move", node_id: node.id, parent_id: event.target.value || null}])} className="w-16 rounded border bg-transparent text-xs" data-testid={`course-move-parent-${node.id}`}>
                <option value="">{t("courseOutline.root")}</option>
                {nodes.filter(target => target.id !== node.id).map(target => <option key={target.id} value={target.id}>{target.title}</option>)}
              </select>
              <button type="button" aria-label={t("courseOutline.delete")} title={t("courseOutline.delete")} onClick={() => void remove(node)} className="rounded p-0.5 text-red-700 hover:bg-[var(--background)] dark:text-red-300" data-testid={`course-delete-${node.id}`}><Trash2 size={13} /></button>
            </span>
          )}
        </div>
        {renaming === node.id && (
          <div className="ml-3 mt-1 flex gap-1" style={{paddingLeft: `${Math.min(depth, 10) * 12}px`}}>
            <input autoFocus value={renameTitle} onChange={event => setRenameTitle(event.target.value)} onKeyDown={event => { if (event.key === "Enter") void submitRename(node); if (event.key === "Escape") setRenaming(null); }} maxLength={200} className="min-w-0 flex-1 rounded border bg-transparent px-2 py-1 text-sm" aria-label={t("courseOutline.nodeTitle")} data-testid="course-rename-input" />
            <button type="button" onClick={() => void submitRename(node)} className="rounded border px-2 text-xs">{t("courseOutline.save")}</button>
          </div>
        )}
        {addParent === node.id && (
          <div className="ml-3 mt-1 flex gap-1" style={{paddingLeft: `${Math.min(depth, 10) * 12}px`}}>
            <input autoFocus value={newTitle} onChange={event => setNewTitle(event.target.value)} onKeyDown={event => { if (event.key === "Enter") void submitAdd(); if (event.key === "Escape") setAddParent(undefined); }} maxLength={200} placeholder={t("courseOutline.newTitle")} className="min-w-0 flex-1 rounded border bg-transparent px-2 py-1 text-sm" data-testid="course-new-input" />
            <button type="button" onClick={() => void submitAdd()} className="rounded border px-2 text-xs">{t("courseOutline.add")}</button>
          </div>
        )}
        {children.get(node.id)?.length ? <ul>{renderTree(node.id, depth + 1)}</ul> : null}
      </li>
    ));
  }

  const body = (
    <div className="space-y-2">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div className="flex min-w-0 flex-1 items-center gap-1.5 text-sm font-medium"><FolderTree size={15} className="shrink-0" /><span className="truncate">{t("courseOutline.title")}</span></div>
        <div className="flex shrink-0 flex-wrap items-center gap-1">
          <button type="button" onClick={() => void load()} disabled={loading || Boolean(busy)} aria-label={t("courseOutline.retry")} title={t("courseOutline.retry")} className="rounded p-1 hover:bg-[var(--muted)] disabled:opacity-50"><RefreshCw size={14} className={loading ? "animate-spin" : ""} /></button>
          <button type="button" onClick={() => setEditing(value => !value)} aria-pressed={editing} className="rounded border px-2 py-0.5 text-xs" data-testid="course-edit-toggle">{editing ? t("courseOutline.done") : t("courseOutline.edit")}</button>
          <button type="button" aria-label={t("courseOutline.collapse")} title={t("courseOutline.collapse")} onClick={() => setCollapsed(true)} className="hidden rounded p-1 hover:bg-[var(--muted)] lg:block"><X size={14} /></button>
        </div>
      </div>
      <div className="flex flex-wrap gap-1 text-xs">
        <button type="button" onClick={() => { lastUserSelection.current = null; onChange(null); setMobileOpen(false); }} disabled={loading} className={`rounded-full border px-2 py-0.5 disabled:opacity-50 ${selected === null ? "bg-[var(--secondary)]" : ""}`} data-testid="course-filter-all">{t("courseOutline.all")}</button>
        <button type="button" onClick={() => { lastUserSelection.current = "unclassified"; onChange(data ? buildCourseFilter(nodes, data.semantics, "unclassified", t("courseOutline.unclassified")) : null); setMobileOpen(false); }} disabled={loading} className={`rounded-full border px-2 py-0.5 disabled:opacity-50 ${selected === "unclassified" ? "bg-[var(--secondary)]" : ""}`} data-testid="course-filter-unclassified">{t("courseOutline.unclassified")} <span className="opacity-60">{unclassifiedIds.length}</span></button>
      </div>
      {error && <div className="rounded bg-red-500/10 px-2 py-1 text-xs text-red-700 dark:text-red-300" role="alert" data-testid="course-outline-error">{error}</div>}
      {loading && !data ? <div className="text-xs opacity-60">{t("courseOutline.loading")}</div> : null}
      {!loading && data && nodes.length === 0 ? <p className="rounded border border-dashed p-2 text-xs opacity-70" data-testid="course-outline-empty">{t("courseOutline.emptyHint")}</p> : null}
      {nodes.length > 0 && <ul className="max-h-[50vh] overflow-y-auto">{renderTree(null, 0)}</ul>}
      {editing && (
        <div className="space-y-1 border-t pt-2">
          <button type="button" onClick={() => beginAdd(null)} className="flex items-center gap-1 rounded border px-2 py-1 text-xs" data-testid="course-add-root"><Plus size={13} />{t("courseOutline.addRoot")}</button>
          {addParent === null && (
            <div className="flex gap-1">
              <input autoFocus value={newTitle} onChange={event => setNewTitle(event.target.value)} onKeyDown={event => { if (event.key === "Enter") void submitAdd(); if (event.key === "Escape") setAddParent(undefined); }} maxLength={200} placeholder={t("courseOutline.newTitle")} className="min-w-0 flex-1 rounded border bg-transparent px-2 py-1 text-sm" data-testid="course-new-root-input" />
              <button type="button" onClick={() => void submitAdd()} className="rounded border px-2 text-xs">{t("courseOutline.add")}</button>
            </div>
          )}
          {conflict && (
            <div className="rounded bg-amber-500/10 p-2 text-xs text-amber-800 dark:text-amber-200" data-testid="course-delete-conflict">
              <div>{t("courseOutline.deleteConflict")}</div>
              <div className="mt-1 flex flex-wrap gap-1">
                <button type="button" onClick={() => void remove(conflict, {unbind: true, reparent: false})} className="rounded border px-2 py-0.5">{t("courseOutline.unbindDelete")}</button>
                <button type="button" onClick={() => void remove(conflict, {unbind: false, reparent: true})} className="rounded border px-2 py-0.5">{t("courseOutline.reparentDelete")}</button>
                <button type="button" onClick={() => void remove(conflict, {unbind: true, reparent: true})} className="rounded border px-2 py-0.5">{t("courseOutline.reparentUnbindDelete")}</button>
                <select aria-label={t("courseOutline.bindingTarget")} value={bindingTarget} onChange={event => setBindingTarget(event.target.value)} className="rounded border bg-transparent" data-testid="course-binding-target">
                  <option value="">{t("courseOutline.bindingTarget")}</option>
                  {nodes.filter(node => node.id !== conflict.id).map(node => <option key={node.id} value={node.id}>{node.title}</option>)}
                </select>
                <button type="button" disabled={!bindingTarget} onClick={() => void remove(conflict, {reparent: true, bindingTarget})} className="rounded border px-2 py-0.5" data-testid="course-delete-rebind">{t("courseOutline.rebindDelete")}</button>
                <button type="button" onClick={() => setConflict(null)} className="rounded border px-2 py-0.5">{t("courseOutline.cancel")}</button>
              </div>
            </div>
          )}
        </div>
      )}
    </div>
  );

  if (collapsed) {
    return (
      <aside className="hidden lg:block">
        <button type="button" onClick={() => setCollapsed(false)} className="flex items-center gap-1 rounded-md border px-2 py-1 text-xs" data-testid="course-outline-expand"><Menu size={14} />{t("courseOutline.expand")}</button>
      </aside>
    );
  }

  return (
    <>
      <button type="button" onClick={() => setMobileOpen(true)} className="mb-2 flex items-center gap-2 rounded-md border px-3 py-1.5 text-sm lg:hidden" data-testid="course-outline-open" aria-expanded={mobileOpen}>
        <Menu size={15} />{t("courseOutline.open")}
      </button>
      <aside className="hidden rounded-xl border border-[var(--border)] bg-[var(--card)] p-2 lg:block lg:w-[240px]" data-testid="course-outline" aria-label={t("courseOutline.title")}>
        {body}
      </aside>
      <SubjectDialog open={mobileOpen} onClose={() => setMobileOpen(false)} ariaLabel={t("courseOutline.title")} width="sm" testId="course-outline-drawer" closeTestId="course-outline-drawer-close">
        <div className="p-3">{body}</div>
      </SubjectDialog>
    </>
  );
}
