import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import path from "node:path";
import test from "node:test";

import { SubjectActionError } from "../lib/subject-results";
import { SubjectWorkbenchClient } from "../lib/subject-workbench";

const REQUEST_ID = "11111111-1111-4111-8111-111111111111";

test("material text client sends immutable base versions and raw blocks", async () => {
  const calls: {url: string; method: string; body: Record<string, unknown>}[] = [];
  const client = new SubjectWorkbenchClient(async (input, init) => {
    calls.push({
      url: String(input),
      method: String(init?.method || "GET"),
      body: init?.body ? JSON.parse(String(init.body)) : {},
    });
    return new Response(JSON.stringify({
      material_id: "mat_a", material_revision: "matrev_1",
      text_revision: "txtrev_2", effective_text_signature: "sig2",
      origin: "user_edit", user_edited: true, reindex_required: true,
      study_rebuild_required: true, total_blocks: 1, total_chars: 12,
      state_revision: "txtstate_2", duplicate: false,
    }), {status: 200, headers: {"Content-Type": "application/json"}});
  }, "s1");

  await client.saveMaterialText("mat_a", {
    expectedTextRevision: "auto_1",
    expectedMaterialRevision: "matrev_1",
    baseSignature: "sig1",
    blocks: [{id: "blk_1", text: "新的 $x^2$ 正文", source_block_id: "blk_1"}],
    requestId: REQUEST_ID,
  });
  assert.equal(calls[0].method, "PUT");
  assert.equal(calls[0].url, "/api/v1/subjects/s1/materials/mat_a/text-revisions");
  assert.equal(calls[0].body.expected_text_revision, "auto_1");
  assert.equal(calls[0].body.expected_material_revision, "matrev_1");
  assert.equal(calls[0].body.base_signature, "sig1");
  assert.equal(calls[0].body.request_id, REQUEST_ID);
  assert.deepEqual(calls[0].body.blocks, [{
    id: "blk_1", text: "新的 $x^2$ 正文", source_block_id: "blk_1",
  }]);
});

test("project text save validates every member in one request", async () => {
  const calls: {url: string; method: string; body: Record<string, unknown>}[] = [];
  const client = new SubjectWorkbenchClient(async (input, init) => {
    calls.push({
      url: String(input),
      method: String(init?.method || "GET"),
      body: init?.body ? JSON.parse(String(init.body)) : {},
    });
    return new Response(JSON.stringify({
      item_id: "itm_1", item_revision: "itmrev_1", preview_revision: "prev_2",
      members: [
        {material_id: "mat_a", text_revision: "txtrev_2", effective_text_signature: "sig2"},
        {material_id: "mat_b", text_revision: "txtrev_3", effective_text_signature: "sig3"},
      ],
      reindex_required: true, study_rebuild_required: true,
      state_revision: "txtstate_2", duplicate: false,
    }), {status: 201, headers: {"Content-Type": "application/json"}});
  }, "s1");

  await client.saveItemText("itm_1", {
    expectedItemRevision: "itmrev_1",
    expectedPreviewRevision: "prev_1",
    members: [
      {
        materialId: "mat_a", expectedTextRevision: "auto_a",
        expectedMaterialRevision: "matrev_a", baseSignature: "sig_a",
        blocks: [{id: "a1", text: "A", source_block_id: "a1"}],
      },
      {
        materialId: "mat_b", expectedTextRevision: "auto_b",
        expectedMaterialRevision: "matrev_b", baseSignature: "sig_b",
        blocks: [{id: "b1", text: "B", source_block_id: "b1"}],
      },
    ],
    requestId: REQUEST_ID,
  });
  assert.equal(calls[0].method, "POST");
  assert.equal(calls[0].url, "/api/v1/subjects/s1/material-items/itm_1/text-revisions");
  assert.equal(calls[0].body.expected_item_revision, "itmrev_1");
  assert.equal(calls[0].body.expected_preview_revision, "prev_1");
  const members = calls[0].body.members as Record<string, unknown>[];
  assert.equal(members.length, 2);
  assert.equal(members[0].material_id, "mat_a");
  assert.equal(members[0].expected_text_revision, "auto_a");
  assert.equal(members[0].base_signature, "sig_a");
  assert.deepEqual(members[1].blocks, [{id: "b1", text: "B", source_block_id: "b1"}]);
});

test("restore uses a separate explicit endpoint and preserves the base", async () => {
  const calls: {url: string; method: string; body: Record<string, unknown>}[] = [];
  const client = new SubjectWorkbenchClient(async (input, init) => {
    calls.push({
      url: String(input),
      method: String(init?.method || "GET"),
      body: init?.body ? JSON.parse(String(init.body)) : {},
    });
    return new Response(JSON.stringify({
      material_id: "mat_a", material_revision: "matrev_1",
      text_revision: "txtrev_3", effective_text_signature: "sig3",
      origin: "user_edit", user_edited: true, restored_from_auto: true,
      reindex_required: true, study_rebuild_required: true,
      total_blocks: 1, total_chars: 5, state_revision: "txtstate_3", duplicate: false,
    }), {status: 200, headers: {"Content-Type": "application/json"}});
  }, "s1");

  await client.restoreMaterialText("mat_a", {
    expectedTextRevision: "txtrev_2",
    expectedMaterialRevision: "matrev_1",
    baseSignature: "sig2",
    requestId: REQUEST_ID,
  });
  assert.equal(calls[0].method, "POST");
  assert.equal(calls[0].url, "/api/v1/subjects/s1/materials/mat_a/text-revisions/restore");
  assert.equal(calls[0].body.expected_text_revision, "txtrev_2");
  assert.equal(calls[0].body.base_signature, "sig2");
});

test("409 from text save surfaces as a draft-preserving conflict", async () => {
  const client = new SubjectWorkbenchClient(async () => new Response(JSON.stringify({
    detail: "资料已发生变化，请刷新后重试。",
    error: {code: "workbench_revision_conflict", message: "资料已发生变化，请刷新后重试。", retryable: false},
  }), {status: 409, headers: {"Content-Type": "application/json"}}), "s1");
  await assert.rejects(
    () => client.saveMaterialText("mat_a", {
      expectedTextRevision: "auto_1",
      expectedMaterialRevision: "matrev_1",
      baseSignature: "sig1",
      blocks: [{id: "b1", text: "draft", source_block_id: "b1"}],
    }),
    (error: unknown) => error instanceof SubjectActionError && error.status === 409,
  );
});

test("editor keeps per-file boundaries and renders raw text in textareas", () => {
  const editor = readFileSync(
    path.join(process.cwd(), "components/subjects/materials/MaterialTextEditor.tsx"),
    "utf8",
  );
  const preview = readFileSync(
    path.join(process.cwd(), "components/subjects/materials/MaterialTextPreview.tsx"),
    "utf8",
  );
  assert.match(editor, /<textarea/);
  assert.match(editor, /value=\{block\.text\}/);
  assert.match(editor, /text-editor-section/);
  assert.match(editor, /saveItemText/);
  assert.match(editor, /restoreMaterialText/);
  assert.match(editor, /text-editor-dirty/);
  assert.match(preview, /edit-material-text/);
  assert.match(preview, /stale-user-revision/);
  assert.match(preview, /preview-block-mapping/);
});
