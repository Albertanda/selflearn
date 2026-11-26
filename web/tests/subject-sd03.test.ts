import assert from "node:assert/strict";
import {readFileSync} from "node:fs";
import path from "node:path";
import test from "node:test";

const read = (rel: string) => readFileSync(path.join(process.cwd(), rel), "utf8");

test("SD03 status UI exposes reuse action/reason and format capability action", () => {
  const panel = read("components/subjects/materials/DocumentRecognitionPanel.tsx");
  assert.match(panel, /document-reuse-status/);
  assert.match(panel, /status\.reuse\.action/);
  assert.match(panel, /document-format-action/);
  assert.match(panel, /format_support\.next_action/);
});

test("SD03 client types the reuse and format decision", () => {
  const client = read("lib/subject-workbench.ts");
  assert.match(client, /DocumentReuseDecision/);
  assert.match(client, /reuse\?: DocumentReuseDecision/);
  assert.match(client, /format_support\?/);
});
