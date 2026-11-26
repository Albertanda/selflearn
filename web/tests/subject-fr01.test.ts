import assert from "node:assert/strict";
import {readFileSync} from "node:fs";
import path from "node:path";
import test from "node:test";

const read = (rel: string) => readFileSync(path.join(process.cwd(), rel), "utf8");

test("FR01 client exposes candidate summary, opaque id and explicit adoption", () => {
  const client = read("lib/subject-workbench.ts");
  assert.match(client, /PdfPageCandidateSummary/);
  assert.match(client, /candidate_id/);
  assert.match(client, /expected_page_review_revision/);
  assert.match(client, /adopt_candidate/);
  assert.match(client, /include_candidate/);
});

test("FR01 preview shows compare, current/candidate versions and adoption actions", () => {
  const panel = read("components/subjects/materials/MaterialTextPreview.tsx");
  assert.match(panel, /page-candidate-compare/);
  assert.match(panel, /pageCurrentVersion/);
  assert.match(panel, /pageCandidateVersion/);
  assert.match(panel, /page-candidate-adopt/);
  assert.match(panel, /page-candidate-edit/);
});
