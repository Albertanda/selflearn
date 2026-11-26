import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import path from "node:path";
import test from "node:test";

import { SubjectActionError } from "../lib/subject-results";
import { SubjectWorkbenchClient } from "../lib/subject-workbench";

const REQUEST_ID = "11111111-1111-4111-8111-111111111111";
const REVISION = "dprev_0123456789abcdef0123456789abcdef";

const engineRequest = {
  engine: "text_only" as const,
  backend_mode: "builtin" as const,
  model_version: null,
  language: "auto",
  is_ocr: false,
  enable_formula: false,
  enable_table: false,
  parser_signature: "sig_text",
  adapter_version: "doc-adapter-v1",
  normalizer_version: "doc-normalize-v1",
  quality_version: "doc-quality-v1",
};

function capture(payload: unknown, status = 200) {
  const calls: {url: string; method: string; body: Record<string, unknown>}[] = [];
  const client = new SubjectWorkbenchClient(async (input, init) => {
    calls.push({
      url: String(input),
      method: String(init?.method || "GET"),
      body: init?.body ? JSON.parse(String(init.body)) : {},
    });
    return new Response(JSON.stringify(payload), {
      status,
      headers: {"Content-Type": "application/json"},
    });
  }, "s1");
  return {client, calls};
}

test("document parse job freezes material, text and engine request", async () => {
  const {client, calls} = capture({job: {job_id: "swj_1"}, duplicate: false});
  await client.createDocumentParseJob("mat_a", {
    expectedMaterialRevision: "matrev_1",
    expectedEffectiveTextSignature: "sig1",
    engineRequest,
    scope: "pages",
    pages: [3, 5, 14],
    force: true,
    allowFallback: false,
    maxPages: 200,
    requestId: REQUEST_ID,
  });
  assert.equal(calls[0].method, "POST");
  assert.equal(calls[0].url, "/api/v1/subjects/s1/materials/mat_a/document-parse-jobs");
  assert.equal(calls[0].body.request_id, REQUEST_ID);
  assert.equal(calls[0].body.expected_material_revision, "matrev_1");
  assert.equal(calls[0].body.expected_effective_text_signature, "sig1");
  assert.deepEqual(calls[0].body.engine_request, engineRequest);
  assert.equal(calls[0].body.scope, "pages");
  assert.deepEqual(calls[0].body.pages, [3, 5, 14]);
  assert.equal(calls[0].body.force, true);
  assert.equal(calls[0].body.allow_fallback, false);
  assert.equal(calls[0].body.max_pages, 200);
});

test("candidate read is cursor-bound and asset URL is opaque", async () => {
  const {client, calls} = capture({parse_revision: REVISION, blocks: []});
  await client.getDocumentCandidate("mat_a", REVISION, "cursor one", 30);
  assert.equal(calls[0].method, "GET");
  assert.match(calls[0].url, /document-parses\/dprev_0123/);
  assert.match(calls[0].url, /limit=30/);
  assert.match(calls[0].url, /cursor=cursor\+one/);
  assert.equal(
    client.documentAssetUrl("mat_a", REVISION, "asset_abc"),
    `/api/v1/subjects/s1/materials/mat_a/document-parses/${REVISION}/assets/asset_abc`,
  );
});

test("adoption sends current identities plus explicit manual/review decisions", async () => {
  const {client, calls} = capture({adopted: true, reason: null});
  await client.adoptDocumentCandidate("mat_a", REVISION, {
    expectedMaterialRevision: "matrev_1",
    expectedDocumentStateRevision: "dstate_1",
    expectedTextRevision: "txtrev_old",
    expectedEffectiveTextSignature: "sig_old",
    candidateParseRevision: REVISION,
    manualAction: "replace_manual",
    confirmReplaceManual: true,
    reviewAck: {artifact_sha256: "a".repeat(64), accepted_issue_codes: ["formula_symbol_conflict"]},
    requestId: REQUEST_ID,
  });
  assert.equal(calls[0].method, "POST");
  assert.match(calls[0].url, /document-parses\/dprev_.*\/adopt$/);
  assert.equal(calls[0].body.expected_document_state_revision, "dstate_1");
  assert.equal(calls[0].body.expected_text_revision, "txtrev_old");
  assert.equal(calls[0].body.expected_effective_text_signature, "sig_old");
  assert.equal(calls[0].body.candidate_parse_revision, REVISION);
  assert.equal(calls[0].body.manual_action, "replace_manual");
  assert.equal(calls[0].body.confirm_replace_manual, true);
  assert.deepEqual(calls[0].body.review_ack, {
    artifact_sha256: "a".repeat(64),
    visual_artifact_sha256: null,
    accepted_issue_codes: ["formula_symbol_conflict"],
    issue_codes: ["formula_symbol_conflict"],
  });
});

test("visual job freezes profile, original targets and bounded budget", async () => {
  const {client, calls} = capture({job: {job_id: "swj_visual"}, duplicate: false});
  await client.createDocumentVisualJob("mat_a", {
    expectedMaterialRevision: "matrev_1",
    expectedEffectiveTextSignature: "sig1",
    baseParseRevision: REVISION,
    modelRef: {profile_id: "vision-main", model_id: "vision-model", fingerprint: "b".repeat(64)},
    targets: [
      {page: 5, asset_id: null, bbox: null},
      {page: 14, asset_id: "asset_" + "c".repeat(16), bbox: [0, 0, 1, 0.5]},
    ],
    maxCalls: 2,
    maxOutputTokensPerCall: 3072,
    maxReservedOutputTokens: 6144,
    requestId: REQUEST_ID,
  });
  assert.equal(calls[0].method, "POST");
  assert.equal(calls[0].url, "/api/v1/subjects/s1/materials/mat_a/document-visual-jobs");
  assert.equal(calls[0].body.request_id, REQUEST_ID);
  assert.equal(calls[0].body.base_parse_revision, REVISION);
  assert.deepEqual(calls[0].body.model_ref, {
    profile_id: "vision-main",
    model_id: "vision-model",
    fingerprint: "b".repeat(64),
  });
  assert.deepEqual(calls[0].body.targets, [
    {page: 5, asset_id: null, bbox: null},
    {page: 14, asset_id: "asset_" + "c".repeat(16), bbox: [0, 0, 1, 0.5]},
  ]);
  assert.equal(calls[0].body.max_calls, 2);
  assert.equal(calls[0].body.max_output_tokens_per_call, 3072);
  assert.equal(calls[0].body.max_reserved_output_tokens, 6144);
});

test("visual edit saves a new candidate instead of mutating adopted text", async () => {
  const {client, calls} = capture({job: {job_id: "swj_edit"}, duplicate: false});
  await client.createDocumentVisualEdit("mat_a", REVISION, {
    expectedMaterialRevision: "matrev_1",
    expectedEffectiveTextSignature: "sig1",
    edits: [{page: 5, text: String.raw`u_t - \alpha u_{xx} = 0`}],
    requestId: REQUEST_ID,
  });
  assert.equal(calls[0].method, "POST");
  assert.equal(
    calls[0].url,
    `/api/v1/subjects/s1/materials/mat_a/document-parses/${REVISION}/visual-edits`,
  );
  assert.deepEqual(calls[0].body.edits, [{page: 5, text: String.raw`u_t - \alpha u_{xx} = 0`}]);
  assert.equal("adopted" in calls[0].body, false);
});

test("conflict remains a typed 409 without clearing caller state", async () => {
  const {client} = capture({
    detail: "资料已发生变化，请刷新后重试。",
    error: {code: "workbench_doc_revision_conflict", message: "资料已发生变化，请刷新后重试。", retryable: false},
  }, 409);
  await assert.rejects(
    () => client.getDocumentCandidate("mat_a", REVISION),
    (error: unknown) => error instanceof SubjectActionError
      && error.status === 409
      && error.code === "workbench_doc_revision_conflict",
  );
});

test("recognition UI exposes controlled original page, quality and explicit adoption", () => {
  const panel = readFileSync(
    path.join(process.cwd(), "components/subjects/materials/DocumentRecognitionPanel.tsx"),
    "utf8",
  );
  const workbench = readFileSync(
    path.join(process.cwd(), "components/subjects/materials/MaterialsWorkbench.tsx"),
    "utf8",
  );
  assert.match(panel, /document-source-page/);
  assert.match(panel, /documentAssetUrl/);
  assert.match(panel, /document-quality/);
  assert.match(panel, /document-preserve-manual/);
  assert.match(panel, /document-replace-manual/);
  assert.match(panel, /document-confirm-replace/);
  assert.match(panel, /document-review-ack/);
  assert.match(panel, /document-adopt/);
  assert.match(panel, /adoptDocumentCandidate/);
  assert.match(panel, /manual_preserved/);
  assert.match(panel, /DocumentVisualReview/);
  const row = readFileSync(
    path.join(process.cwd(), "components/subjects/materials/MaterialRow.tsx"),
    "utf8",
  );
  assert.match(workbench, /<MaterialRow/);
  assert.match(row, /open-document-recognition/);
  const visualPanel = readFileSync(
    path.join(process.cwd(), "components/subjects/materials/DocumentVisualReview.tsx"),
    "utf8",
  );
  assert.match(visualPanel, /document-visual-start/);
  assert.match(visualPanel, /document-visual-usage/);
  assert.match(visualPanel, /document-visual-usage-unknown/);
  assert.match(visualPanel, /document-visual-conflicts/);
  assert.match(visualPanel, /document-visual-input-/);
  assert.match(visualPanel, /document-visual-save-edit/);
  assert.match(visualPanel, /document-visual-reject/);
  assert.match(visualPanel, /createDocumentVisualEdit/);
  assert.match(visualPanel, /SubjectTextRenderer/);
  assert.doesNotMatch(panel, /createIndexJob|rebuildIndex/);
  assert.doesNotMatch(visualPanel, /https?:\/\//);
});
