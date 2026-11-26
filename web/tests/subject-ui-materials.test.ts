import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import test from "node:test";

const root = process.cwd();
const read = (rel: string) => fs.readFileSync(path.join(root, rel), "utf8");

test("material rows keep preview and more while actions stay reachable", () => {
  const row = read("components/subjects/materials/MaterialRow.tsx");
  assert.match(row, /data-testid="preview-material"/);
  assert.match(row, /testId="material-more"/);
  assert.match(row, /testId: "download-material"/);
  assert.match(row, /testId: "edit-material-presentation"/);
  assert.match(row, /testId: "open-document-recognition"/);
  assert.match(row, /testId: "view-chunks"/);
  assert.match(row, /testId: "delete-material"/);
  assert.match(row, /danger: true/);
  assert.doesNotMatch(row, /viewParsed/);
});

test("type filtering is one dropdown with all existing material kinds", () => {
  const workbench = read("components/subjects/materials/MaterialsWorkbench.tsx");
  assert.match(workbench, /testId="material-kind-filter"/);
  assert.match(workbench, /MATERIAL_KINDS\.filter\(kind => kind !== "lecture"\)/);
  assert.match(workbench, /state\.setKind\(kind\)/);
  assert.match(workbench, /state\.setKind\(""\)/);
  assert.doesNotMatch(workbench, /<button[^>]*onClick=\{\(\) => state\.setKind\(kind\)\}/);
});

test("row status names retrieval index and does not invent recognition readiness", () => {
  const row = read("components/subjects/materials/MaterialRow.tsx");
  assert.match(row, /subjectUi\.retrievalIndex/);
  assert.match(row, /subjectWorkbench\.statusFailed/);
  assert.match(row, /subjectWorkbench\.statusStale/);
  assert.match(row, /rebuild-material-index/);
  assert.doesNotMatch(row, /识别已就绪|解析已就绪|向量已就绪/);
});

test("a busy row disables its trigger and passes the original file URL", () => {
  const row = read("components/subjects/materials/MaterialRow.tsx");
  assert.match(row, /busy: boolean/);
  assert.match(row, /disabled=\{busy\}/);
  assert.match(row, /href: fileUrl/);
  assert.match(row, /fileUrl: string/);
});

test("material menu actions call existing workbench handlers, not duplicate request code", () => {
  const workbench = read("components/subjects/materials/MaterialsWorkbench.tsx");
  assert.match(workbench, /onDelete=\{\(\) => void deleteMaterial\(material\)\}/);
  assert.match(workbench, /onRecognition=\{\(\) => void openRecognition\(material\)\}/);
  assert.match(workbench, /onChunks=\{\(\) => void openPreview\(\{mode: "chunks", material\}\)\}/);
  assert.match(workbench, /onRebuild=\{\(\) => void rebuild\(material, "rebuild"\)\}/);
  assert.doesNotMatch(workbench, /fetch\(/);
});
