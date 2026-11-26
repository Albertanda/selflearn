/**
 * Pure identity helpers for page-local subject state.
 *
 * Drafts never leave the React provider's memory. The owner identity exists so
 * an editor belonging to another subject, resource or base version cannot
 * inherit a confirmation or silently overwrite a newer server revision.
 */

export type DraftKind =
  | "canonical-review"
  | "wrong-question-link"
  | "profile"
  | "material-text"
  | "document-pair"
  | "visual-edit"
  | "lecture-raw"
  | "lecture-clean"
  | "lecture-paste"
  | "lesson-metadata"
  | "legacy-exam"
  | "material-metadata"
  | "material-upload";

export type DraftOwner = {
  subjectId: string;
  kind: DraftKind;
  resourceId: string;
  baseVersion: string | null;
};

export type DraftMeta = DraftOwner & {
  key: string;
  label: string;
};

export type DraftDirtyState = "clean" | "dirty";

export type DraftScope = { kinds: DraftKind[]; resourceId?: string };

export function draftMatchesScope(owner: DraftOwner, scope?: DraftScope): boolean {
  return !scope || (scope.kinds.includes(owner.kind)
    && (scope.resourceId === undefined || scope.resourceId === owner.resourceId));
}

export function draftKey(owner: DraftOwner): string {
  return JSON.stringify([
    owner.subjectId,
    owner.kind,
    owner.resourceId,
    owner.baseVersion,
  ]);
}

export function makeDraftMeta(owner: DraftOwner, label: string): DraftMeta {
  return { ...owner, key: draftKey(owner), label: label.slice(0, 160) };
}

export function draftBelongsToSubject(owner: DraftOwner, subjectId: string): boolean {
  return owner.subjectId === subjectId;
}

/** A draft from an older base version is a conflict, not a restore candidate. */
export function draftAllowsRestore(
  owner: DraftOwner,
  currentBaseVersion: string | null,
): boolean {
  return owner.baseVersion === currentBaseVersion;
}

export function draftIsVisible(
  owner: DraftOwner,
  subjectId: string,
  currentBaseVersion: string | null,
): boolean {
  return draftBelongsToSubject(owner, subjectId)
    && draftAllowsRestore(owner, currentBaseVersion);
}

export function requiresLeavePrompt(dirty: DraftDirtyState): boolean {
  return dirty === "dirty";
}

export function memoryKey(subjectId: string, key: string): string {
  return JSON.stringify([subjectId, key]);
}

export function clampScrollPosition(value: unknown): number {
  return typeof value === "number" && Number.isFinite(value) && value >= 0
    ? Math.floor(value)
    : 0;
}
