import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import path from "node:path";
import test from "node:test";

import {
  SubjectWorkbenchClient,
  materialPrimaryState,
  type JobView,
  type MaterialPublication,
  type MaterialView,
} from "../lib/subject-workbench";

function material(index_state: MaterialView["index_state"]): Pick<MaterialView, "index_state" | "revision"> {
  return {index_state, revision: "mrev_1"};
}

function job(overrides: Partial<JobView> = {}): Pick<JobView, "status" | "error"> {
  return {status: "queued", error: null, ...overrides};
}

function publication(overrides: Partial<MaterialPublication> = {}): Pick<
  MaterialPublication,
  "candidate_only" | "auto_published" | "omitted_units" | "material_revision"
> {
  return {candidate_only: false, auto_published: true, omitted_units: [], material_revision: "mrev_1", ...overrides};
}

test("material primary state separates processing, partial, review, blocked and failure", () => {
  assert.equal(materialPrimaryState(material("queued")), "processing");
  assert.equal(materialPrimaryState(material("indexing")), "processing");
  assert.equal(materialPrimaryState(material("indexed"), job({status: "running"})), "processing");
  assert.equal(materialPrimaryState(material("indexed"), null, publication()), "available");
  assert.equal(
    materialPrimaryState(material("indexed"), null, publication({
      omitted_units: [{unit_id: "mat_a|page:2", code: "replacement_character", page: 2, slide: null}],
    })),
    "partial",
  );
  assert.equal(
    materialPrimaryState(material("indexed"), null, publication({candidate_only: true})),
    "awaiting_review",
  );
  assert.equal(
    materialPrimaryState(material("failed"), job({
      status: "failed",
      error: {code: "workbench_document_review_required", message: "review", retryable: true},
    })),
    "awaiting_review",
  );
  assert.equal(
    materialPrimaryState(material("failed"), job({
      status: "failed",
      error: {code: "workbench_document_blocked", message: "blocked", retryable: true},
    })),
    "blocked_configuration",
  );
  assert.equal(materialPrimaryState(material("failed"), job({status: "failed"})), "failed");
});

test("pipeline and publication clients use the registered paths without body owner scope", async () => {
  const calls: {url: string; method: string}[] = [];
  const client = new SubjectWorkbenchClient(async (input, init) => {
    calls.push({url: String(input), method: String(init?.method || "GET")});
    return new Response(JSON.stringify({pipeline: null, publication: null}), {
      status: 200,
      headers: {"Content-Type": "application/json"},
    });
  }, "s1");
  await client.getMaterialPipeline("mat_a");
  await client.getMaterialPublication("mat_a");
  await client.getPipelineRun("run_0123456789abcdef01234567");
  assert.deepEqual(calls.map(row => row.url), [
    "/api/v1/subjects/s1/materials/mat_a/pipeline",
    "/api/v1/subjects/s1/materials/mat_a/publication",
    "/api/v1/subjects/s1/learning/pipelines/run_0123456789abcdef01234567",
  ]);
  assert.ok(calls.every(row => row.method === "GET"));
});

test("row uses concise primary status and detail keeps omitted units separate", () => {
  const root = path.resolve(process.cwd());
  const row = readFileSync(
    path.join(root, "components/subjects/materials/MaterialRow.tsx"),
    "utf8",
  );
  const detail = readFileSync(
    path.join(root, "components/subjects/learning/PipelineStatus.tsx"),
    "utf8",
  );
  assert.match(row, /material-primary-status/);
  assert.match(row, /material-pipeline-details/);
  assert.match(row, /materialPrimaryState/);
  assert.match(detail, /pipeline-current-task/);
  assert.match(detail, /pipeline-current-text/);
  assert.match(detail, /pipeline-omitted/);
  assert.match(detail, /pipeline-history/);
  assert.doesNotMatch(row, /accuracy\s*[:=]\s*100/i);
  assert.doesNotMatch(detail, /accuracy\s*[:=]\s*100/i);

  const zh = JSON.parse(readFileSync(path.join(root, "locales/zh/app.json"), "utf8"));
  const en = JSON.parse(readFileSync(path.join(root, "locales/en/app.json"), "utf8"));
  for (const key of [
    "subjectWorkbench.materialPrimaryPartial",
    "subjectWorkbench.materialPrimaryReview",
    "subjectWorkbench.materialPrimaryBlocked",
    "subjectWorkbench.pipelineOmittedTitle",
    "subjectWorkbench.stagePublish",
  ]) {
    assert.equal(typeof zh[key], "string", `missing zh ${key}`);
    assert.equal(typeof en[key], "string", `missing en ${key}`);
  }
});
