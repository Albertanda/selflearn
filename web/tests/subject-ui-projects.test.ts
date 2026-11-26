import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import test from "node:test";

const root = process.cwd();
const read = (rel: string) => fs.readFileSync(path.join(root, rel), "utf8");
const workbenchSource = () => read("components/subjects/materials/MaterialsWorkbench.tsx");

test("projects default closed and expose title, member count, preview and more", () => {
  const workbench = read("components/subjects/materials/MaterialsWorkbench.tsx");
  const project = read("components/subjects/materials/MaterialProjectRow.tsx");
  assert.match(workbench, /isOpen=\{expanded\.includes\(item\.item_id\)\}/);
  assert.match(project, /data-testid="toggle-item"/);
  assert.match(project, /projectMemberCount/);
  assert.match(project, /data-testid="preview-item"/);
  assert.match(project, /testId="project-more"/);
  assert.match(project, /data-testid="project-members"/);
});

test("project and member order follows the authoritative arrays", () => {
  const workbench = read("components/subjects/materials/MaterialsWorkbench.tsx");
  const project = read("components/subjects/materials/MaterialProjectRow.tsx");
  assert.match(workbench, /\.sort\(\(a, b\) => a\.position - b\.position\)/);
  assert.match(project, /item\.members\.map\(\(member, index\)/);
  assert.match(workbench, /const ids = item\.members\.map\(member => member\.material_id\)/);
  assert.match(workbench, /\[ids\[index\], ids\[target\]\] = \[ids\[target\], ids\[index\]\]/);
});

test("notes collapse to two lines and missing members are explicit", () => {
  const project = read("components/subjects/materials/MaterialProjectRow.tsx");
  assert.match(project, /WebkitLineClamp: 2/);
  assert.match(project, /project-note-toggle/);
  assert.match(project, /missing-item-member/);
  assert.match(project, /previewMissingMemberRow/);
});

test("project menu keeps disabled movement boundaries and dissolve distinct from delete", () => {
  const project = read("components/subjects/materials/MaterialProjectRow.tsx");
  assert.match(project, /disabled: !canMoveUp \|\| busy/);
  assert.match(project, /disabled: !canMoveDown \|\| busy/);
  assert.match(project, /dissolve-project/);
  assert.match(project, /remove-item-member/);
  assert.match(workbenchSource(), /deleteMaterialItem/);
});

test("task summary keeps active or failed jobs visible and folds completed history", () => {
  const summary = read("components/subjects/materials/MaterialTaskSummary.tsx");
  assert.match(summary, /job\.status !== "completed" \|\| Boolean\(job\.error\)/);
  assert.match(summary, /material-task-attention/);
  assert.match(summary, /index-job-error/);
  assert.match(summary, /data-testid="retry-job"/);
  assert.match(summary, /data-testid="cancel-job"/);
  assert.match(summary, /detailsOpen &&/);
  assert.match(summary, /taskHistory/);
});
