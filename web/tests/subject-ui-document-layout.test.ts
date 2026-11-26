import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import test from "node:test";

const root = process.cwd();
const read = (rel: string) => fs.readFileSync(path.join(root, rel), "utf8");

test("DOC technical identity is collapsed but still reachable", () => {
  const panel = read("components/subjects/materials/DocumentRecognitionPanel.tsx");
  assert.match(panel, /document-technical-details/);
  assert.match(panel, /document-technical-toggle/);
  assert.match(panel, /document-desired-engine/);
  assert.match(panel, /document-current-text-revision/);
  assert.match(panel, /document-actual-engine/);
  assert.match(panel, /document-coverage-summary/);
});

test("reparse and visual remediation are on-demand with visible submit scope", () => {
  const panel = read("components/subjects/materials/DocumentRecognitionPanel.tsx");
  const visual = read("components/subjects/materials/DocumentVisualReview.tsx");
  assert.match(panel, /data-testid="document-reparse"/);
  assert.match(panel, /document-reparse-toggle/);
  assert.match(panel, /document-submit-summary/);
  assert.match(visual, /data-testid="document-visual-config"/);
  assert.match(visual, /document-visual-toggle/);
  assert.match(visual, /DocumentBudgetEditor/);
  assert.match(visual, /document-visual-budget-editor/);
  assert.match(visual, /document-visual-model/);
  assert.match(visual, /document-visual-pages/);
  assert.match(visual, /document-visual-bbox/);
});

test("active, failed, conflict and usage evidence stays outside the collapsed config", () => {
  const visual = read("components/subjects/materials/DocumentVisualReview.tsx");
  const detailsAt = visual.indexOf("document-visual-config");
  const jobAt = visual.indexOf("data-testid=\"document-visual-job\"");
  const provenanceAt = visual.indexOf("data-testid=\"document-visual-provenance\"");
  assert.ok(jobAt > detailsAt);
  assert.ok(provenanceAt > jobAt);
  assert.match(visual, /document-visual-conflicts/);
  assert.match(visual, /document-visual-usage-unknown/);
  assert.match(visual, /document-visual-cancel-job/);
  assert.match(visual, /document-visual-technical/);
  assert.match(visual, /requestLeave\(\{/);
});

test("adoption and manual safety controls remain next to the adoption action", () => {
  const panel = read("components/subjects/materials/DocumentRecognitionPanel.tsx");
  const adoptAt = panel.indexOf("document-adopt-section");
  assert.ok(adoptAt > 0);
  const section = panel.slice(adoptAt);
  assert.match(section, /document-preserve-manual/);
  assert.match(section, /document-replace-manual/);
  assert.match(section, /document-confirm-replace/);
  assert.match(section, /document-review-ack/);
  assert.match(panel, /adoptDocumentCandidate/);
  assert.match(panel, /manualAction: preserve \? "preserve_manual"/);
});

test("DOC no longer owns a competing fixed backdrop and uses the shared dialog", () => {
  const panel = read("components/subjects/materials/DocumentRecognitionPanel.tsx");
  const workbench = read("components/subjects/materials/MaterialsWorkbench.tsx");
  assert.doesNotMatch(panel, /fixed inset-0 z-50/);
  assert.match(workbench, /document-recognition-dialog/);
  assert.match(workbench, /closeTestId="document-recognition-close"/);
  assert.match(workbench, /requestLeave\(\{ kinds: \["visual-edit"\] \}\)/);
});
