import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import path from "node:path";
import test from "node:test";

const read = (rel: string) => readFileSync(path.join(process.cwd(), rel), "utf8");

test("parse panel sends the independent auto-repair switch and can save subject policy", () => {
  const source = read("components/subjects/materials/DocumentRecognitionPanel.tsx");
  assert.match(source, /data-testid="document-auto-repair"/);
  assert.match(source, /data-testid="document-policy-save"/);
  assert.match(source, /getDocumentPolicy/);
  assert.match(source, /updateDocumentPolicy/);
  assert.match(source, /autoRepairAfterParse: autoRepair/);
  assert.doesNotMatch(source, /allowFallback[\s\S]{0,200}autoRepairAfterParse: true/);
});

test("upload dialog exposes a per-upload override without opening auto-extract", () => {
  const source = read("components/subjects/materials/MaterialUploadDialog.tsx");
  assert.match(source, /data-testid="upload-auto-repair"/);
  assert.match(source, /autoRepairAfterParse: autoRepair/);
  assert.match(source, /getDocumentPolicy/);
  assert.doesNotMatch(source, /auto_extract/);
});

test("client policy and parse/upload contracts are typed and independent", () => {
  const source = read("lib/subject-workbench.ts");
  assert.match(source, /async getDocumentPolicy/);
  assert.match(source, /async updateDocumentPolicy/);
  assert.match(source, /auto_repair_after_parse/);
  assert.match(source, /autoRepairAfterParse\?: boolean \| null/);
  assert.match(source, /DocumentAutoRepair/);
});
