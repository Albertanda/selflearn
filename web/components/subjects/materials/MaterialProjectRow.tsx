"use client";

import { useState } from "react";
import { MoreHorizontal } from "lucide-react";
import { useTranslation } from "react-i18next";

import DropdownMenu from "@/components/ui/DropdownMenu";
import { MaterialItemView, MaterialView } from "@/lib/subject-workbench";
import type { MaterialRole } from "@/lib/subject-learning";

const ROLE_KEYS: Record<MaterialRole, string> = {
  primary: "materialSemantics.rolePrimary",
  reference: "materialSemantics.roleReference",
  practice: "materialSemantics.rolePractice",
  assessment: "materialSemantics.roleAssessment",
  lecture: "materialSemantics.roleLecture",
  unspecified: "materialSemantics.roleStatusUnspecified",
};

type Props = {
  item: MaterialItemView;
  isOpen: boolean;
  busy: boolean;
  materialById: Map<string, MaterialView>;
  fileUrl: (materialId: string) => string;
  onToggle: () => void;
  onPreview: () => void;
  onEdit: () => void;
  onMove: (direction: -1 | 1) => void;
  onDissolve: () => void;
  canMoveUp: boolean;
  canMoveDown: boolean;
  onPreviewMember: (material: MaterialView) => void;
  onEditMember: (material: MaterialView) => void;
  onMoveMember: (materialId: string, direction: -1 | 1) => void;
  onRemoveMember: (materialId: string) => void;
};

export default function MaterialProjectRow({
  item,
  isOpen,
  busy,
  materialById,
  fileUrl,
  onToggle,
  onPreview,
  onEdit,
  onMove,
  onDissolve,
  canMoveUp,
  canMoveDown,
  onPreviewMember,
  onEditMember,
  onMoveMember,
  onRemoveMember,
}: Props) {
  const { t } = useTranslation();
  const [noteOpen, setNoteOpen] = useState(false);

  return (
    <div
      className="rounded-lg border border-[var(--border)] bg-[var(--muted)]/35 p-2"
      data-testid="material-item"
      data-item-id={item.item_id}
    >
      <div className="flex flex-wrap items-start gap-2 text-sm">
        <button
          type="button"
          onClick={onToggle}
          aria-expanded={isOpen}
          className="min-w-0 flex-1 text-left"
          data-testid="toggle-item"
        >
          <span className="block truncate font-medium">
            <span aria-hidden="true" className="mr-1 inline-block w-3 text-[var(--muted-foreground)]">{isOpen ? "▾" : "▸"}</span>
            {item.title}
          </span>
          <span className="mt-0.5 block text-xs text-[var(--muted-foreground)]">
            {t("subjectWorkbench.projectMemberCount", {count: item.members.length})}
            {item.missing_count > 0 ? ` · ${t("subjectWorkbench.projectMissingCount", {count: item.missing_count})}` : ""}
          </span>
        </button>
        <button
          type="button"
          onClick={onPreview}
          disabled={busy}
          className="mt-0.5 shrink-0 rounded-md border border-[var(--border)] bg-[var(--card)] px-2 py-1 text-xs disabled:opacity-50"
          data-testid="preview-item"
        >
          {t("subjectWorkbench.previewProject")}
        </button>
        <DropdownMenu
          label={t("subjectUi.projectActions", {name: item.title})}
          testId="project-more"
          trigger={<MoreHorizontal size={15} aria-hidden="true" />}
          disabled={busy}
          className="mt-0.5 shrink-0 rounded-md border border-[var(--border)] bg-[var(--card)] p-1.5 text-[var(--muted-foreground)] hover:bg-[var(--muted)] hover:text-[var(--foreground)] disabled:opacity-40"
          items={[
            {
              id: "edit",
              label: t("subjectWorkbench.editProject"),
              onSelect: onEdit,
              testId: "edit-project",
            },
            {
              id: "move-up",
              label: t("subjectWorkbench.moveUp"),
              onSelect: () => onMove(-1),
              disabled: !canMoveUp || busy,
              testId: "move-project-up",
            },
            {
              id: "move-down",
              label: t("subjectWorkbench.moveDown"),
              onSelect: () => onMove(1),
              disabled: !canMoveDown || busy,
              testId: "move-project-down",
            },
            {
              id: "dissolve",
              label: t("subjectWorkbench.dissolveProject"),
              onSelect: onDissolve,
              danger: true,
              testId: "dissolve-project",
            },
          ]}
        />
      </div>

      {item.note && (
        <div className="mt-1 text-xs text-[var(--muted-foreground)]">
          <span
            className={noteOpen ? "block whitespace-pre-wrap [overflow-wrap:anywhere]" : "block overflow-hidden whitespace-pre-wrap [overflow-wrap:anywhere]"}
            style={noteOpen ? undefined : {display: "-webkit-box", WebkitLineClamp: 2, WebkitBoxOrient: "vertical"}}
            data-testid="project-note-text"
          >
            {item.note}
          </span>
          <button
            type="button"
            onClick={() => setNoteOpen(value => !value)}
            className="mt-0.5 text-[11px] text-[var(--primary)] underline-offset-2 hover:underline"
            aria-expanded={noteOpen}
            data-testid="project-note-toggle"
          >
            {noteOpen ? t("subjectUi.hideNote") : t("subjectUi.showNote")}
          </button>
        </div>
      )}

      {item.missing_count > 0 && (
        <div className="mt-1 text-xs text-amber-700" data-testid="item-missing-warning">
          {t("subjectWorkbench.projectMissingHint", {count: item.missing_count})}
        </div>
      )}

      {isOpen && (
        <div className="mt-2 divide-y divide-[var(--border)] rounded border border-[var(--border)] bg-[var(--card)] px-2" data-testid="project-members">
          {item.members.map((member, index) => {
            const material = materialById.get(member.material_id);
            if (!material) {
              const missing = item.missing_member_ids.includes(member.material_id);
              return (
                <div
                  key={member.material_id}
                  className={`py-1.5 text-xs ${missing ? "text-amber-700" : "text-[var(--muted-foreground)]"}`}
                  data-testid={missing ? "missing-item-member" : "loading-item-member"}
                  data-material-id={member.material_id}
                >
                  {missing
                    ? t("subjectWorkbench.previewMissingMemberRow", {name: member.display_name || member.filename || member.material_id})
                    : t("subjectWorkbench.loading")}
                </div>
              );
            }
            const label = material.presentation?.display_name || material.filename;
            return (
              <div
                key={member.material_id}
                className="flex flex-wrap items-center gap-1 py-1.5 text-xs"
                data-testid="item-member"
                data-material-id={member.material_id}
              >
                <span className="min-w-0 flex-1 truncate">
                  {label} <span className="opacity-50">{material.filename}</span>
                </span>
                {material.learning && (
                  <span className="rounded-full border border-[var(--border)] px-1.5 py-0.5 text-[10px]" data-testid="material-role" data-role-source={material.learning.role_source}>
                    {t(ROLE_KEYS[material.learning.role])}
                  </span>
                )}
                {material.learning?.bindings.some(binding => binding.validity === "stale") && (
                  <span className="text-[10px] text-amber-700 dark:text-amber-300" data-testid="material-binding-stale">{t("materialSemantics.bindingStale")}</span>
                )}
                <DropdownMenu
                  label={t("subjectUi.memberActions", {name: label})}
                  testId="member-more"
                  trigger={<MoreHorizontal size={14} aria-hidden="true" />}
                  disabled={busy}
                  className="rounded border border-[var(--border)] p-1 text-[var(--muted-foreground)] hover:bg-[var(--muted)] hover:text-[var(--foreground)] disabled:opacity-40"
                  items={[
                    {
                      id: "preview",
                      label: t("subjectWorkbench.preview"),
                      onSelect: () => onPreviewMember(material),
                      testId: "preview-item-member",
                    },
                    {
                      id: "download",
                      label: t("subjectWorkbench.downloadOriginal"),
                      href: fileUrl(material.material_id),
                      testId: "download-item-member",
                    },
                    {
                      id: "edit",
                      label: t("subjectWorkbench.editPresentation"),
                      onSelect: () => onEditMember(material),
                      testId: "edit-item-member",
                    },
                    {
                      id: "move-up",
                      label: t("subjectWorkbench.moveUp"),
                      onSelect: () => onMoveMember(material.material_id, -1),
                      disabled: index === 0 || busy,
                      testId: "move-member-up",
                    },
                    {
                      id: "move-down",
                      label: t("subjectWorkbench.moveDown"),
                      onSelect: () => onMoveMember(material.material_id, 1),
                      disabled: index === item.members.length - 1 || busy,
                      testId: "move-member-down",
                    },
                    {
                      id: "remove",
                      label: t("subjectWorkbench.remove"),
                      onSelect: () => onRemoveMember(material.material_id),
                      danger: true,
                      testId: "remove-item-member",
                    },
                  ]}
                />
              </div>
            );
          })}
          {item.missing_member_ids.map(materialId => (
            <div
              key={`missing:${materialId}`}
              className="py-1.5 text-xs text-amber-700"
              data-testid="missing-item-member"
              data-material-id={materialId}
            >
              {t("subjectWorkbench.previewMissingMemberRow", {name: materialId})}
            </div>
          ))}
          {item.members.length === 0 && item.missing_member_ids.length === 0 && (
            <div className="py-2 text-xs text-[var(--muted-foreground)]">{t("subjectWorkbench.projectEmpty")}</div>
          )}
        </div>
      )}
    </div>
  );
}
