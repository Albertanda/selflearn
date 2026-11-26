import assert from "node:assert/strict";
import {readFileSync} from "node:fs";
import path from "node:path";
import test from "node:test";

const read = (rel: string) => readFileSync(path.join(process.cwd(), rel), "utf8");

test("DQ-01 quality DTO keeps coverage, fidelity and confirmation independent", () => {
  const dto = read("lib/subject-document-pairs.ts");
  for (const field of ["coverage_state", "fidelity_state", "confirmation_state",
    "assessed_by", "quality_assessment", "quality_summary", "quality_pending",
    "reviewed_scope", "inventory_digest", "candidate_span"]) {
    assert.match(dto, new RegExp(field));
  }
  assert.match(dto, /definite_gap/);
  assert.match(dto, /suspected_gap/);
  assert.match(dto, /legacy_unknown/);
});

test("DQ-01 client exposes a read-only review-plan call and no auto index", () => {
  const client = read("lib/subject-workbench.ts");
  assert.match(client, /reviewDocumentFusionPlan/);
  assert.match(client, /fusion\/review-plan/);
  assert.match(client, /all_problems/);
  assert.match(client, /segment_ids/);
  assert.doesNotMatch(client, /reviewDocumentFusionPlan[\s\S]{0,800}createIndexBuild/);
});
