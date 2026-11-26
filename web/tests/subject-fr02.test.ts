import assert from "node:assert/strict";
import {readFileSync} from "node:fs";
import path from "node:path";
import test from "node:test";

const read = (rel: string) => readFileSync(path.join(process.cwd(), rel), "utf8");

test("FR02 client types source formula objects and versioned status", () => {
  const client = read("lib/subject-workbench.ts");
  assert.match(client, /formula_objects\?/);
  assert.match(client, /mtef_version/);
  assert.match(client, /decoder_version/);
  assert.match(client, /occurrence_id/);
});

test("FR02 preview renders source objects and count summary", () => {
  const panel = read("components/subjects/materials/MaterialTextPreview.tsx");
  assert.match(panel, /page-formula-objects/);
  assert.match(panel, /formulaObjectsSummary/);
  assert.match(panel, /formula-object-text/);
});
