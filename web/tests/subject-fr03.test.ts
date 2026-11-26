import assert from "node:assert/strict";
import {readFileSync} from "node:fs";
import path from "node:path";
import test from "node:test";

const read = (rel: string) => readFileSync(path.join(process.cwd(), rel), "utf8");

test("FR03 source preview only exposes internal formula bytes", () => {
  const client = read("lib/subject-workbench.ts");
  assert.match(client, /formulaPreviewUrl/);
  assert.match(client, /formula-objects\/.*\/preview/);
  const panel = read("components/subjects/materials/MaterialTextPreview.tsx");
  assert.match(panel, /formulaPreviewUrl/);
  assert.match(panel, /formulaOriginalImage/);
});
