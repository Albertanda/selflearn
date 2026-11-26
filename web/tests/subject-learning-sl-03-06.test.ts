import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import path from "node:path";
import test from "node:test";

import {
  SubjectWorkbenchClient,
  type BudgetSummary,
  type JobView,
  type UpdateIntentView,
} from "../lib/subject-workbench";

function budget(overrides: Partial<BudgetSummary> = {}): BudgetSummary {
  return {
    status: "completed",
    budget: {
      max_wire_calls: 3,
      max_input_tokens: 4_000_000,
      max_output_tokens: 12_288,
      max_single_output: 4096,
      max_concurrency: 1,
      deadline_at: "2026-11-06T04:00:00Z",
    },
    attempt_count: 3,
    wire_calls: 3,
    active_concurrency: 0,
    reserved_input_tokens: 300,
    reserved_output_tokens: 12_288,
    estimated_input_tokens: 300,
    estimated_output_tokens: null,
    estimate_source: "reserved_input_bound",
    actual_input_tokens: 270,
    actual_output_tokens: 900,
    actual_reasoning_tokens: null,
    actual_usage_complete: true,
    unknown_usage_attempts: 0,
    cache_reused: 6,
    remaining: {wire_calls: 0, input_tokens: 3_999_700, output_tokens: 0, concurrency: 1},
    stop_reason: {code: "budget_exhausted", action: "extend_budget", message: "budget stopped"},
    ...overrides,
  };
}

function intent(overrides: Partial<UpdateIntentView> = {}): UpdateIntentView {
  return {
    intent_id: "upd_a",
    material_id: "mat_a",
    text_revision: "txtrev_1",
    kind: "retrieval_index",
    status: "failed",
    job_id: null,
    job_status: null,
    error_code: "update_dispatch_failed",
    retryable: true,
    attempts: 1,
    revision: "urev_1",
    updated_at: "2026-11-06T00:00:00Z",
    ...overrides,
  };
}

test("material list opts into page-scoped publication batching without changing default callers", async () => {
  const calls: URL[] = [];
  const client = new SubjectWorkbenchClient(async input => {
    calls.push(new URL(String(input), "http://fixture.invalid"));
    return new Response(JSON.stringify({items: [], next_cursor: null, revision: "rev", publications: {mat_a: null}}), {
      headers: {"Content-Type": "application/json"},
    });
  }, "s1");
  await client.listMaterials();
  const page = await client.listMaterials({includePublications: true, cursor: "next", limit: 100});
  assert.equal(calls[0].searchParams.has("include_publications"), false);
  assert.equal(calls[1].searchParams.get("include_publications"), "true");
  assert.equal(calls[1].searchParams.get("cursor"), "next");
  assert.deepEqual(page.publications, {mat_a: null});
});

test("continue, save/update, adopt/update and retry-update use the frozen learning routes and explicit bodies", async () => {
  const calls: {url: string; method: string; body: any}[] = [];
  const client = new SubjectWorkbenchClient(async (input, init) => {
    const body = init?.body ? JSON.parse(String(init.body)) : null;
    calls.push({url: String(input), method: String(init?.method || "GET"), body});
    if (String(input).endsWith("/learning/pipeline-runs")) {
      return new Response(JSON.stringify({job: {job_id: "swj_new"}, duplicate: false, continuation: {}}), {
        status: 202, headers: {"Content-Type": "application/json"},
      });
    }
    if (String(input).includes("/learning/updates/upd_a/retry")) {
      return new Response(JSON.stringify({update: intent({status: "queued", job_id: "swj_index"}), duplicate: false}), {
        status: 202, headers: {"Content-Type": "application/json"},
      });
    }
    return new Response(JSON.stringify({update_status: "failed", update: intent()}), {
      status: 200, headers: {"Content-Type": "application/json"},
    });
  }, "s1");

  await client.continueProcessing({
    runId: "lrun_a",
    runRevision: "lrev_old",
    jobId: "swj_old",
    jobRevision: "jrev_old",
    budget: {max_wire_calls: 2, max_output_tokens: 8192},
    requestId: "11111111-1111-4111-8111-111111111111",
  });
  assert.deepEqual(calls[0], {
    url: "/api/v1/subjects/s1/learning/pipeline-runs",
    method: "POST",
    body: {
      action: "continue",
      request_id: "11111111-1111-4111-8111-111111111111",
      job_id: "swj_old",
      expected_job_revision: "jrev_old",
      run_id: "lrun_a",
      expected_run_revision: "lrev_old",
      budget: {max_wire_calls: 2, max_output_tokens: 8192},
    },
  });

  await client.saveMaterialText("mat_a", {
    expectedTextRevision: "txtrev_1",
    expectedMaterialRevision: "mrev_1",
    baseSignature: "sig_1",
    blocks: [{id: "b1", text: "saved text"}],
    followup: "update",
    requestId: "22222222-2222-4222-8222-222222222222",
  });
  assert.equal(calls[1].body.followup, "update");

  await client.adoptDocumentCandidate("mat_a", "dprev_1", {
    expectedMaterialRevision: "mrev_1",
    expectedDocumentStateRevision: "dsrev_1",
    expectedTextRevision: "txtrev_1",
    expectedEffectiveTextSignature: "sig_1",
    manualAction: "preserve_manual",
    confirmReplaceManual: false,
    followup: "update",
    requestId: "33333333-3333-4333-8333-333333333333",
  });
  assert.equal(calls[2].body.followup, "update");

  await client.retryUpdate({
    intentId: "upd_a",
    expectedRevision: "urev_1",
    requestId: "44444444-4444-4444-8444-444444444444",
  });
  assert.equal(calls[3].url, "/api/v1/subjects/s1/learning/updates/upd_a/retry");
  assert.deepEqual(calls[3].body, {
    request_id: "44444444-4444-4444-8444-444444444444",
    expected_revision: "urev_1",
  });
});

test("processing summary shows actual, reserved, unknown, reused and never claims success from partial", () => {
  const root = path.resolve(process.cwd());
  const summary = readFileSync(
    path.join(root, "components/subjects/learning/ProcessingSummary.tsx"),
    "utf8",
  );
  const pipeline = readFileSync(
    path.join(root, "components/subjects/learning/PipelineStatus.tsx"),
    "utf8",
  );
  const editor = readFileSync(
    path.join(root, "components/subjects/materials/MaterialTextEditor.tsx"),
    "utf8",
  );
  const adoption = readFileSync(
    path.join(root, "components/subjects/materials/DocumentRecognitionPanel.tsx"),
    "utf8",
  );
  const build = readFileSync(
    path.join(root, "components/subjects/study-index/StudyBuildDialog.tsx"),
    "utf8",
  );
  for (const id of [
    "processing-summary",
    "processing-actual",
    "processing-estimate",
    "processing-reserved",
    "processing-remaining",
    "processing-reused",
    "continue-processing",
    "BudgetEditor",
    "continue-budget",
    "continue-submit",
    "processing-budget-exhausted",
  ]) assert.match(summary, new RegExp(id));
  assert.match(summary, /actual_usage_complete/);
  assert.match(summary, /unknown_usage_attempts/);
  assert.match(summary, /cache_reused/);
  assert.match(pipeline, /ProcessingSummary/);
  assert.match(editor, /save-material-text-update/);
  assert.match(editor, /retry-material-text-update/);
  assert.match(editor, /textEditorSavedUpdateFailed/);
  assert.match(adoption, /document-adopt-update/);
  assert.match(build, /BudgetEditor/);
  assert.doesNotMatch(summary, /accuracy\s*[:=]\s*100/i);
});

test("job budget and update result wire types keep unknown actual values nullable", () => {
  const job: Pick<JobView, "budget"> = {budget: budget()};
  assert.equal(job.budget?.actual_input_tokens, 270);
  assert.equal(job.budget?.remaining.wire_calls, 0);
  const unknown = budget({
    actual_input_tokens: null,
    actual_output_tokens: null,
    actual_usage_complete: false,
    unknown_usage_attempts: 1,
  });
  assert.equal(unknown.actual_output_tokens, null);
  assert.equal(intent().status, "failed");
});
