import assert from "node:assert/strict";
import {readFileSync} from "node:fs";
import path from "node:path";
import test from "node:test";

const read = (rel: string) => readFileSync(path.join(process.cwd(), rel), "utf8");

test("SD01 client sends pages and selection as mutually exclusive shapes", () => {
  const source = read("lib/subject-workbench.ts");
  assert.match(source, /\.\.\.\(options\?\.selection \? \{selection: options\.selection\} : \{pages\}\)/);
  assert.doesNotMatch(source, /body: JSON\.stringify\(\{\s*request_id[\s\S]{0,200}pages,/);
});

test("SD01 preview exposes manual source pages and one document budget component", () => {
  const preview = read("components/subjects/materials/MaterialTextPreview.tsx");
  assert.match(preview, /pdf-manual-page-input/);
  assert.match(preview, /DocumentBudgetEditor/);
  assert.match(preview, /testId="pdf-reprocess-budget-editor"/);
  assert.match(preview, /preview-open-recognition/);
});

test("SD01 all three document entries use the shared budget editor without old enable checkboxes", () => {
  for (const rel of [
    "components/subjects/materials/MaterialTextPreview.tsx",
    "components/subjects/materials/DocumentVisualReview.tsx",
    "components/subjects/materials/DocumentRecognitionPanel.tsx",
  ]) {
    const source = read(rel);
    assert.match(source, /DocumentBudgetEditor/);
    assert.doesNotMatch(source, /budget-enabled/);
  }
});

test("SD01 learning role copy distinguishes following a group from independent unspecified", () => {
  const zh = JSON.parse(read("locales/zh/app.json"));
  assert.equal(zh["materialSemantics.inheritRole"], "跟随所属资料组（默认）");
  assert.equal(zh["materialSemantics.roleUnspecified"], "单独设为未指定");
});
