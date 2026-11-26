"use client";

import { useMemo, useState } from "react";
import { useTranslation } from "react-i18next";

import { SubjectActionError } from "@/lib/subject-results";
import {
  ItemTextPreview,
  MaterialTextPreview,
  PreviewBlock,
  SubjectWorkbenchClient,
  TextBlockEdit,
  UpdateIntentView,
} from "@/lib/subject-workbench";

type SectionBase = {
  material_id: string;
  display_name: string | null;
  filename: string;
  text_revision: string;
  effective_text_signature: string;
  material_revision: string;
  blocks: PreviewBlock[];
};

type Props = {
  client: SubjectWorkbenchClient;
  materialData?: MaterialTextPreview;
  itemData?: ItemTextPreview;
  onSaved: () => void;
  onCancel: () => void;
  onDirtyChange?: (dirty: boolean) => void;
};

function sectionsFor(materialData?: MaterialTextPreview, itemData?: ItemTextPreview): SectionBase[] {
  if (materialData) {
    return [{
      material_id: materialData.material_id,
      display_name: materialData.display_name,
      filename: materialData.filename,
      text_revision: materialData.text_revision,
      effective_text_signature: materialData.effective_text_signature,
      material_revision: "",
      blocks: materialData.blocks,
    }];
  }
  if (itemData) {
    return itemData.sections
      .filter(section => !section.placeholder && section.edit_available)
      .map(section => ({
        material_id: section.material_id,
        display_name: section.display_name,
        filename: section.filename,
        text_revision: section.text_revision,
        effective_text_signature: section.effective_text_signature,
        material_revision: itemData.members.find(member => member.material_id === section.material_id)?.material_revision ?? "",
        blocks: section.blocks,
      }));
  }
  return [];
}

function initialDrafts(sections: SectionBase[]): Record<string, TextBlockEdit[]> {
  return Object.fromEntries(sections.map(section => [
    section.material_id,
    section.blocks.map(block => ({id: block.id, text: block.text, source_block_id: block.source_block_id})),
  ]));
}

export default function MaterialTextEditor({client, materialData, itemData, onSaved, onCancel, onDirtyChange}: Props) {
  const {t} = useTranslation();
  const sections = useMemo(() => sectionsFor(materialData, itemData), [itemData, materialData]);
  const [drafts, setDrafts] = useState<Record<string, TextBlockEdit[]>>(() => initialDrafts(sections));
  const [error, setError] = useState("");
  const [busy, setBusy] = useState("");
  const [updateIntent, setUpdateIntent] = useState<UpdateIntentView | null>(null);

  // Once text is saved, a failed follow-up is a retry-only state. Keeping the
  // old editing base writable could discard a new draft when retry closes us.
  const dirty = useMemo(() => !updateIntent && sections.some(section => {
    const draft = drafts[section.material_id] ?? [];
    return draft.length !== section.blocks.length
      || draft.some((row, index) => row.text !== section.blocks[index]?.text || row.source_block_id !== section.blocks[index]?.source_block_id);
  }), [drafts, sections, updateIntent]);

  function updateBlock(materialId: string, index: number, text: string) {
    const next = {...drafts, [materialId]: (drafts[materialId] ?? []).map((row, rowIndex) => rowIndex === index ? {...row, text} : row)};
    setDrafts(next);
    onDirtyChange?.(sections.some(section => {
      const draft = next[section.material_id] ?? [];
      return draft.length !== section.blocks.length
        || draft.some((row, rowIndex) => row.text !== section.blocks[rowIndex]?.text || row.source_block_id !== section.blocks[rowIndex]?.source_block_id);
    }));
  }

  async function save(mode: "none" | "update" = "none") {
    setError("");
    setBusy(mode === "update" ? "save-update" : "save");
    const total = Object.values(drafts).reduce((sum, rows) => sum + rows.reduce((inner, row) => inner + [...row.text].length, 0), 0);
    const bytes = new TextEncoder().encode(JSON.stringify(Object.values(drafts).flat())).length;
    if (total > 200_000 || bytes > 1_048_576) {
      setError(t("subjectWorkbench.textEditorTooLarge"));
      setBusy("");
      return;
    }
    try {
      if (materialData) {
        const saved = await client.saveMaterialText(materialData.material_id, {
          expectedTextRevision: materialData.text_revision,
          expectedMaterialRevision: materialData.status === "available"
            ? (await client.getMaterial(materialData.material_id)).revision
            : "",
          baseSignature: materialData.effective_text_signature,
          blocks: drafts[materialData.material_id] ?? [],
          followup: mode,
        });
        if (mode === "update" && saved.update_status === "failed") {
          setUpdateIntent(saved.update ?? null);
          setError(t("subjectWorkbench.textEditorSavedUpdateFailed"));
          onDirtyChange?.(false);
          return;
        }
        setUpdateIntent(null);
      } else if (itemData) {
        await client.saveItemText(itemData.item_id, {
          expectedItemRevision: itemData.item_revision,
          expectedPreviewRevision: itemData.preview_revision,
          members: sections.map(section => ({
            materialId: section.material_id,
            expectedTextRevision: section.text_revision,
            expectedMaterialRevision: section.material_revision,
            baseSignature: section.effective_text_signature,
            blocks: drafts[section.material_id] ?? [],
          })),
        });
      }
      onSaved();
    } catch (failure) {
      if (failure instanceof SubjectActionError && failure.status === 409) {
        setError(t("subjectWorkbench.textEditorConflict"));
      } else {
        setError(failure instanceof Error ? failure.message : t("subjectWorkbench.actionFailed"));
      }
    } finally {
      setBusy("");
    }
  }

  async function retryUpdate() {
    if (!updateIntent) return;
    setBusy("retry-update");
    setError("");
    try {
      const result = await client.retryUpdate({
        intentId: updateIntent.intent_id,
        expectedRevision: updateIntent.revision,
      });
      if (result.update.status === "failed") {
        setUpdateIntent(result.update);
        setError(t("subjectWorkbench.textEditorUpdateRetryFailed"));
        return;
      }
      setUpdateIntent(null);
      onSaved();
    } catch (failure) {
      setError(failure instanceof Error ? failure.message : t("subjectWorkbench.actionFailed"));
    } finally {
      setBusy("");
    }
  }

  async function restore() {
    if (!materialData) return;
    if (typeof window !== "undefined" && !window.confirm(t("subjectWorkbench.textEditorRestoreConfirm"))) return;
    setError("");
    setBusy("restore");
    try {
      const material = await client.getMaterial(materialData.material_id);
      await client.restoreMaterialText(materialData.material_id, {
        expectedTextRevision: materialData.text_revision,
        expectedMaterialRevision: material.revision,
        baseSignature: materialData.effective_text_signature,
      });
      onSaved();
    } catch (failure) {
      if (failure instanceof SubjectActionError && failure.status === 409) {
        setError(t("subjectWorkbench.textEditorConflict"));
      } else {
        setError(failure instanceof Error ? failure.message : t("subjectWorkbench.actionFailed"));
      }
    } finally {
      setBusy("");
    }
  }

  return (
    <div className="mt-3 rounded-lg border border-[var(--border)] bg-[var(--muted)] p-3" data-testid="material-text-editor">
      <div className="flex flex-wrap items-center gap-2">
        <div className="min-w-0 flex-1 text-sm font-medium">
          {t("subjectWorkbench.textEditorTitle")}
        </div>
        <span className="text-[10px] opacity-60">{t("subjectWorkbench.textEditorRawHint")}</span>
      </div>
      {sections.map(section => (
        <div key={section.material_id} className="mt-3 rounded border border-[var(--border)] bg-[var(--card)] p-2" data-testid="text-editor-section" data-material-id={section.material_id}>
          <div className="mb-1 flex flex-wrap items-center gap-2 text-xs">
            <span className="min-w-0 flex-1 truncate font-medium">{section.display_name || section.filename || section.material_id}</span>
            <span className="font-mono text-[10px] opacity-50">{section.text_revision}</span>
          </div>
          {(drafts[section.material_id] ?? []).map((block, index) => (
            <label key={block.id ?? `${section.material_id}:${index}`} className="mb-2 block">
              <span className="mb-0.5 block text-[10px] opacity-50">
                {t("subjectWorkbench.textEditorBlock", {index: index + 1, mapping: section.blocks[index]?.mapping === "exact" ? t("subjectWorkbench.textEditorExact") : t("subjectWorkbench.textEditorUnlocated")})}
              </span>
              <textarea
                value={block.text}
                onChange={event => updateBlock(section.material_id, index, event.target.value)}
                disabled={Boolean(busy) || Boolean(updateIntent)}
                spellCheck={false}
                className="min-h-24 w-full resize-y rounded border border-[var(--border)] bg-[var(--background)] p-2 font-mono text-xs leading-5 text-[var(--foreground)]"
                data-testid="text-editor-block"
                data-block-id={block.id ?? ""}
              />
            </label>
          ))}
        </div>
      ))}
      {error && (
        <div className="mt-2 rounded border border-red-200 bg-red-50 p-2 text-xs text-red-700" role="alert" data-testid="text-editor-error">
          {error}
        </div>
      )}
      {updateIntent && (
        <div className="mt-2 rounded border border-amber-300 bg-amber-50 p-2 text-xs text-amber-900" data-testid="text-update-failed">
          <span>{t("subjectWorkbench.textEditorTextKept")}</span>
          <button
            type="button"
            onClick={() => void retryUpdate()}
            disabled={Boolean(busy)}
            className="ml-2 rounded border border-amber-600 px-2 py-0.5 disabled:opacity-50"
            data-testid="retry-material-text-update"
          >
            {busy === "retry-update" ? t("subjectWorkbench.saving") : t("subjectWorkbench.textEditorRetryUpdateOnly")}
          </button>
        </div>
      )}
      <div className="mt-3 flex flex-wrap items-center gap-2">
        <button
          type="button"
          onClick={() => void save("none")}
          disabled={Boolean(busy) || !dirty}
          className="rounded border border-[var(--border)] px-3 py-1.5 text-sm disabled:opacity-50"
          data-testid="save-material-text"
        >
          {busy === "save" ? t("subjectWorkbench.saving") : t("subjectWorkbench.textEditorSaveOnly")}
        </button>
        {materialData && (
          <button
            type="button"
            onClick={() => void save("update")}
            disabled={Boolean(busy) || !dirty}
            className="rounded bg-blue-600 px-3 py-1.5 text-sm text-white disabled:opacity-50"
            data-testid="save-material-text-update"
          >
            {busy === "save-update" ? t("subjectWorkbench.saving") : t("subjectWorkbench.textEditorSaveAndUpdate")}
          </button>
        )}
        {materialData && materialData.user_edited && (
          <button
            type="button"
            onClick={() => void restore()}
            disabled={Boolean(busy)}
            className="rounded border px-3 py-1.5 text-sm disabled:opacity-50"
            data-testid="restore-auto-text"
          >
            {busy === "restore" ? t("subjectWorkbench.saving") : t("subjectWorkbench.textEditorRestore")}
          </button>
        )}
        <button
          type="button"
          onClick={onCancel}
          disabled={Boolean(busy)}
          className="rounded border px-3 py-1.5 text-sm disabled:opacity-50"
          data-testid="cancel-material-text"
        >
          {t("subjectWorkbench.textEditorCancel")}
        </button>
        {dirty && <span className="text-xs text-amber-700" data-testid="text-editor-dirty">{t("subjectWorkbench.textEditorDirty")}</span>}
      </div>
      <p className="mt-2 text-[10px] opacity-60">{t("subjectWorkbench.textEditorFooter")}</p>
    </div>
  );
}
