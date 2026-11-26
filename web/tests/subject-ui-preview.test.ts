import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import test from "node:test";

import { activeBodyScrollLocks, lockBodyScroll } from "../lib/body-scroll-lock";

const root = process.cwd();
const read = (rel: string) => fs.readFileSync(path.join(root, rel), "utf8");

test("preview is mounted once in a wide, low-z business dialog", () => {
  const workbench = read("components/subjects/materials/MaterialsWorkbench.tsx");
  const dialog = read("components/subjects/SubjectDialog.tsx");
  assert.match(workbench, /<SubjectDialog[\s\S]*?bare[\s\S]*?width="wide"/);
  assert.equal((workbench.match(/<MaterialTextPreview/g) ?? []).length, 1);
  assert.match(dialog, /zIndex=\{65\}/);
  assert.match(dialog, /72rem/);
  assert.match(dialog, /max-h-\[calc\(100dvh-1rem\)\]/);
});

test("editing switches views inside the same preview and reuses the original client", () => {
  const preview = read("components/subjects/materials/MaterialTextPreview.tsx");
  const editor = read("components/subjects/materials/MaterialTextEditor.tsx");
  assert.match(preview, /editorOpen \? \(/);
  assert.match(preview, /<MaterialTextEditor/);
  assert.match(preview, /getMaterialTextPreview/);
  assert.match(preview, /getItemTextPreview/);
  assert.match(preview, /getChunks/);
  assert.match(preview, /mode === "chunks"/);
  assert.match(editor, /client\.saveMaterialText/);
  assert.match(editor, /client\.saveItemText/);
  assert.match(editor, /client\.restoreMaterialText/);
  assert.doesNotMatch(preview, /fetch\(/);
});

test("draft close uses the scoped material-text owner", () => {
  const preview = read("components/subjects/materials/MaterialTextPreview.tsx");
  const workbench = read("components/subjects/materials/MaterialsWorkbench.tsx");
  assert.match(preview, /requestLeave\(\{ kinds: \["material-text"\], resourceId \}\)/);
  assert.match(workbench, /requestLeave\(\{ kinds: \["material-text"\], resourceId: previewResourceId \}\)/);
  assert.match(workbench, /useSubjectDraft\(/);
  assert.match(workbench, /material-text/);
});

test("preview keeps item order, missing placeholders, pagination and math renderer", () => {
  const preview = read("components/subjects/materials/MaterialTextPreview.tsx");
  assert.match(preview, /itemData\.sections\.map/);
  assert.match(preview, /preview-placeholder/);
  assert.match(preview, /preview-load-more/);
  assert.match(preview, /SubjectTextRenderer/);
  assert.match(preview, /pdf-quality-panel/);
});

test("bare preview passes a bounded flex height to the focusable scroll body", () => {
  const dialog = read("components/subjects/SubjectDialog.tsx");
  const preview = read("components/subjects/materials/MaterialTextPreview.tsx");
  assert.match(dialog, /bare \? "flex flex-col overflow-hidden" : "overflow-y-auto"/);
  assert.match(preview, /<section className="flex min-h-0 w-full flex-1 flex-col"/);
  assert.match(preview, /className="flex min-h-0 flex-1 flex-col"/);
  assert.match(preview, /data-testid="material-text-preview"/);
  assert.match(preview, /className="min-h-0 flex-1 overflow-y-auto[^"]*"/);
  assert.match(preview, /role="region"/);
  assert.match(preview, /tabIndex=\{0\}/);
  assert.match(preview, /min-w-0 overflow-x-auto/);
});

test("nested business and confirmation locks release body scroll exactly once", () => {
  const previousDocument = (globalThis as { document?: unknown }).document;
  const styles = { overflow: "" };
  (globalThis as { document?: unknown }).document = { body: { style: styles } };
  const releaseBusiness = lockBodyScroll();
  const releaseConfirmation = lockBodyScroll();
  assert.equal(styles.overflow, "hidden");
  assert.equal(activeBodyScrollLocks(), 2);
  releaseConfirmation();
  assert.equal(styles.overflow, "hidden");
  releaseConfirmation();
  assert.equal(activeBodyScrollLocks(), 1);
  releaseBusiness();
  assert.equal(styles.overflow, "");
  assert.equal(activeBodyScrollLocks(), 0);
  if (previousDocument === undefined) delete (globalThis as { document?: unknown }).document;
  else (globalThis as { document?: unknown }).document = previousDocument;
});
