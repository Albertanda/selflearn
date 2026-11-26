import assert from "node:assert/strict";
import test from "node:test";
import {SubjectWorkbenchClient} from "../lib/subject-workbench";

test("classroom detection uses explicit scoped commands and separate cumulative resume", async () => {
  const calls: {url: string; body: Record<string, unknown> | null; method: string}[] = [];
  const client = new SubjectWorkbenchClient(async (url, init) => {
    calls.push({url: String(url), body: init?.body ? JSON.parse(String(init.body)) : null, method: init?.method ?? "GET"});
    return new Response(JSON.stringify({job: {job_id: "swj_fixture"}}), {status: 200});
  }, "subject-a");
  const budget = {version: 2, mode: "limited", max_wire_calls: 2, max_input_tokens: 10000, max_output_tokens: 10000,
    max_single_output: 4096, max_concurrency: 1, deadline_seconds: 3600};
  await client.createEmphasisJob("lec_a", {expectedRevision: "lecrev_a", budget});
  assert.equal(calls[0].method, "POST");
  assert.equal(calls[0].url, "/api/v1/subjects/subject-a/lectures/lec_a/emphasis-jobs");
  assert.deepEqual(calls[0].body?.budget, budget);
  assert.equal(calls[0].body?.expected_revision, "lecrev_a");
  await client.getEmphasisJob("swj_fixture");
  assert.equal(calls[1].method, "GET");
  await client.resumeEmphasisJob("swj_fixture", {...budget, max_wire_calls: 4});
  assert.match(calls[2].url, /emphasis-jobs\/swj_fixture\/resume$/);
  assert.notEqual(calls[2].body?.request_id, calls[0].body?.request_id);
});

test("classroom import transmits chosen scope while old clients keep their explicit legacy contract", async () => {
  const bodies: Record<string, unknown>[] = [];
  const client = new SubjectWorkbenchClient(async (_url, init) => {
    bodies.push(JSON.parse(String(init?.body)));
    return new Response('{}', {status: 200});
  }, "subject-b");
  const input = {expectedRevision: "r1", rawRevision: "raw1", cleanRevision: "clean1", confirmTeachingContent: true as const};
  await client.importLecture("lec_a", {...input, indexMode: "highlights"});
  assert.equal(bodies[0].index_mode, "highlights");
  assert.equal(bodies[0].study_index, undefined);
  await client.importLecture("lec_a", {...input, indexMode: "selected_blocks", indexBlockIds: ["b2", "b1"]});
  assert.deepEqual(bodies[1].index_block_ids, ["b2", "b1"]);
  await client.importLecture("lec_a", input);
  assert.equal(bodies[2].index_mode, undefined);
});
