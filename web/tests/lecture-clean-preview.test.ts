import assert from "node:assert/strict";
import test from "node:test";

import {
  cleanPreviewCounts,
  defaultSelectedBlockIds,
  SubjectWorkbenchClient,
  toggleSelectedBlock,
  type CleanPreviewBlock,
} from "../lib/subject-workbench";

function block(overrides: Partial<CleanPreviewBlock> = {}): CleanPreviewBlock {
  return {
    id: "lb_a",
    text: "条件概率的定义 P(A|B)。",
    decision: "keep",
    reason: "teaching",
    speaker_hint: "teacher",
    speaker_verified: false,
    ...overrides,
  };
}

test("review and drop blocks are not selected by default and can be toggled explicitly", () => {
  const blocks = [
    block({id: "lb_keep"}),
    block({id: "lb_review", text: "学生：这个考吗？", decision: "review", reason: "speaker_uncertain", speaker_hint: "unknown"}),
    block({id: "lb_drop", text: "我接个电话。", decision: "drop", reason: "irrelevant", speaker_hint: "unknown"}),
  ];
  assert.deepEqual(defaultSelectedBlockIds(blocks), ["lb_keep"]);
  assert.deepEqual(cleanPreviewCounts(blocks), {keep: 1, review: 1, drop: 1});
  const withReview = toggleSelectedBlock(blocks, ["lb_keep"], "lb_review");
  assert.deepEqual(withReview, ["lb_keep", "lb_review"]);
  assert.deepEqual(toggleSelectedBlock(blocks, withReview, "lb_keep"), ["lb_review"]);
  assert.deepEqual(toggleSelectedBlock(blocks, ["lb_keep"], "lb_fake"), ["lb_keep"]);
});

test("clean/preview/import client uses revisions and never a bare KB name", async () => {
  const seen: {url: string; body: unknown}[] = [];
  const responses: Record<string, unknown> = {
    "/lectures": {items: [], available_sources: [], next_cursor: null, sources_next_cursor: null, revision: "lec_coll"},
    "/clean-jobs": {job: {job_id: "swj_1"}, duplicate: false, clean_revision: null, window_count: 1},
    "/clean-preview": {lecture_id: "lec_1", blocks: [], selected_block_ids: [], coverage: {}, warnings: []},
    "/clean-revisions": {clean_revision: "lclean_new"},
    "/imports": {material: {material_id: "mat_1"}, import_state: "saved", retrieval_job: {job_id: "swj_index"}, catalog_revision: "cat_1"},
  };
  const fakeFetch = async (input: RequestInfo | URL, init?: RequestInit) => {
    const url = String(input);
    const key = Object.keys(responses).find((name) => url.includes(`/${name.split("/").pop()}`) || url.includes(name));
    seen.push({url, body: init?.body ? JSON.parse(String(init.body)) : null});
    return new Response(JSON.stringify(key ? responses[key] : {}), {status: 200, headers: {"Content-Type": "application/json"}});
  };
  const client = new SubjectWorkbenchClient(fakeFetch, "科目 A");
  await client.listLectures({cursor: "next", sourcesCursor: "srcnext", limit: 20});
  await client.createCleanJob("lec_1", {expectedRevision: "lecrev_1", rawRevision: "lraw_1", requestId: "11111111-1111-4111-8111-111111111111"});
  await client.getCleanPreview("lec_1");
  await client.saveCleanRevision("lec_1", {
    expectedRevision: "lecrev_1",
    baseCleanRevision: "lclean_1",
    selectedBlockIds: ["lb_keep", "lb_review"],
    editedText: "人工编辑稿",
  });
  await client.importLecture("lec_1", {
    expectedRevision: "lecrev_1",
    rawRevision: "lraw_1",
    cleanRevision: "lclean_2",
    confirmTeachingContent: true,
  });
  assert.ok(seen[0].url.includes("sources_cursor=srcnext"));
  const cleanJobBody = seen[1].body as Record<string, unknown>;
  assert.equal(cleanJobBody.raw_revision, "lraw_1");
  assert.equal(cleanJobBody.expected_revision, "lecrev_1");
  const saveBody = seen[3].body as Record<string, unknown>;
  assert.deepEqual(saveBody.selected_block_ids, ["lb_keep", "lb_review"]);
  assert.equal(saveBody.edited_text, "人工编辑稿");
  const importBody = seen[4].body as Record<string, unknown>;
  assert.equal(importBody.confirm_teaching_content, true);
  assert.equal(importBody.clean_revision, "lclean_2");
  assert.ok(seen.every(({url}) => !url.includes("/knowledge/")));
});

test("lecture registration sends an explicit source identity, not merged text", async () => {
  let captured: Record<string, unknown> = {};
  const client = new SubjectWorkbenchClient(async (_input, init) => {
    captured = JSON.parse(String(init?.body));
    return new Response(JSON.stringify({lecture_id: "lec_1"}), {status: 201, headers: {"Content-Type": "application/json"}});
  }, "s1");
  await client.registerLecture({
    origin: "asr",
    asrJobId: "a".repeat(32),
    fileIndex: 2,
    title: "第三份录音",
    expectedRevision: "lec0_x",
    requestId: "22222222-2222-4222-8222-222222222222",
  });
  assert.equal(captured.origin, "asr");
  assert.equal(captured.asr_job_id, "a".repeat(32));
  assert.equal(captured.file_index, 2);
  assert.equal(captured.expected_revision, "lec0_x");
});

test("explicit reclean differs from an idempotent initial clean", async () => {
  const bodies: Record<string, unknown>[] = [];
  const client = new SubjectWorkbenchClient(async (_input, init) => {
    bodies.push(JSON.parse(String(init?.body)));
    return new Response(JSON.stringify({job: {job_id: "swj_1"}, duplicate: false}), {status: 202});
  }, "s1");
  await client.createCleanJob("lec_1", {expectedRevision: "r1", rawRevision: "raw1"});
  await client.createCleanJob("lec_1", {expectedRevision: "r2", rawRevision: "raw1", force: true});
  assert.equal(bodies[0].force, undefined);
  assert.equal(bodies[1].force, true);
});

test("omitted detection selection differs from an explicit empty selection", async () => {
  const {detectExamPointsAction} = await import("../lib/subject-results");
  const forms: FormData[] = [];
  const request = async (_url: RequestInfo | URL, init?: RequestInit) => {
    forms.push(init?.body as FormData);
    return new Response(JSON.stringify({detected: 0}), {status: 200});
  };
  const common = {request, subjectId: "s1", transcript: "", lectureId: "lec_1", rawRevision: "r1", cleanRevision: "c1", onError: () => {}, onSuccess: () => {}};
  await detectExamPointsAction(common);
  await detectExamPointsAction({...common, selectedBlockIds: []});
  assert.equal(forms[0].has("selected_block_ids"), false);
  assert.equal(forms[1].get("selected_block_ids"), "[]");
});
