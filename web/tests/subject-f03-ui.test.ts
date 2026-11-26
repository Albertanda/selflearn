import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import path from "node:path";
import test from "node:test";

const read = (rel: string) => readFileSync(path.join(process.cwd(), rel), "utf8");

test("legacy problem-page UI selects all pages, failed pages and force", () => {
  const source = read("components/subjects/materials/MaterialTextPreview.tsx");
  assert.doesNotMatch(source, /slice\(0, 8\)/);
  assert.match(source, /data-testid="pdf-page-reprocess-all"/);
  assert.match(source, /data-testid="pdf-page-reprocess-failed"/);
  assert.match(source, /data-testid="pdf-reprocess-force"/);
  assert.match(source, /all_problems/);
  assert.match(source, /prior_job_id/);
});

test("visual repair UI sends selection and force, and exposes budget override", () => {
  const source = read("components/subjects/materials/DocumentVisualReview.tsx");
  assert.match(source, /data-testid="document-visual-selection-mode"/);
  assert.match(source, /data-testid="document-visual-force"/);
  assert.match(source, /data-testid="document-visual-continue"/);
  assert.match(source, /DocumentBudgetEditor/);
  assert.match(source, /testId="document-visual-budget-editor"/);
  assert.match(source, /selection:/);
  assert.match(source, /mode,/);
  assert.doesNotMatch(source, /maxCalls: pages.length/);
});

test("parse UI no longer advertises or sends a global 200-page limit", () => {
  const source = read("components/subjects/materials/DocumentRecognitionPanel.tsx");
  assert.match(source, /maxPages: null/);
  assert.doesNotMatch(source, /maxPages: 200/);
  assert.doesNotMatch(source, /documentMaxPages/);
  assert.match(source, /documentNoPageLimit/);
});

test("visual client sends V2 selection and accepts legacy max fields only when supplied", () => {
  const source = read("lib/subject-workbench.ts");
  assert.match(source, /selection\?:/);
  assert.match(source, /force: Boolean\(input\.force\)/);
  assert.match(source, /input\.maxCalls !== undefined/);
  assert.match(source, /max_pages: input\.maxPages \?\? null/);
});
