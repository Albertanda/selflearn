import assert from "node:assert/strict";
import test from "node:test";

import {
  eligibleStudyMaterials,
  MaterialView,
  SubjectWorkbenchClient,
} from "../lib/subject-workbench";

function material(overrides: Partial<MaterialView>): MaterialView {
  return {
    material_id: "mat_1",
    subject_id: "s1",
    revision: "r1",
    filename: "chapter.txt",
    kind: "textbook",
    representation: "document",
    sha256: "a".repeat(64),
    size_bytes: 10,
    mime_type: "text/plain",
    kb_name: "textbook-kb",
    lecture_id: null,
    origin_material_id: null,
    index_state: "indexed",
    active_job_id: null,
    deleted: false,
    exam_year: null,
    term: null,
    created_at: "2026-10-26T00:00:00Z",
    updated_at: "2026-10-26T00:00:00Z",
    ...overrides,
  };
}

test("study material selection excludes recordings, raw transcripts and deleted rows", () => {
  const rows = eligibleStudyMaterials([
    material({material_id: "mat_doc"}),
    material({material_id: "mat_clean", representation: "cleaned_transcript", kind: "lecture"}),
    material({material_id: "mat_audio", representation: "recording"}),
    material({material_id: "mat_raw", representation: "raw_transcript"}),
    material({material_id: "mat_deleted", deleted: true}),
  ]);
  assert.deepEqual(rows.map(row => row.material_id), ["mat_doc", "mat_clean"]);
});

test("study build and review wire bodies carry revisions and user decisions", async () => {
  const calls: {url: string; init?: RequestInit}[] = [];
  const client = new SubjectWorkbenchClient(async (url, init) => {
    calls.push({url: String(url), init});
    return new Response(JSON.stringify({job: {job_id: "swj_study"}, revision: "studyrev_2"}), {status: 202});
  }, "s1");
  await client.createStudyJob({expectedRevision: "studyrev_1", materialIds: ["mat_1", "mat_2"], requestId: "11111111-1111-4111-8111-111111111111"});
  await client.reviewStudyRelation("rel_1", {
    reviewState: "confirmed",
    expectedRevision: "studyrev_2",
    requestId: "22222222-2222-4222-8222-222222222222",
  });
  const buildBody = JSON.parse(String(calls[0].init?.body));
  assert.equal(calls[0].url, "/api/v1/subjects/s1/study-index/jobs");
  assert.equal(buildBody.mode, "build");
  assert.deepEqual(buildBody.material_ids, ["mat_1", "mat_2"]);
  assert.equal(buildBody.expected_revision, "studyrev_1");
  const reviewBody = JSON.parse(String(calls[1].init?.body));
  assert.equal(calls[1].init?.method, "PATCH");
  assert.equal(reviewBody.review_state, "confirmed");
  assert.equal(reviewBody.expected_revision, "studyrev_2");
});

test("classroom import omits the study option for old callers and carries the explicit scope otherwise", async () => {
  const bodies: Record<string, unknown>[] = [];
  const client = new SubjectWorkbenchClient(async (_url, init) => {
    bodies.push(JSON.parse(String(init?.body)));
    return new Response(JSON.stringify({material: {material_id: "mat_1"}, retrieval_job: {job_id: "swj_r"}, study_job: null}), {status: 202});
  }, "s1");
  const base = {
    expectedRevision: "lec1",
    rawRevision: "raw1",
    cleanRevision: "clean1" as const,
    confirmTeachingContent: true as const,
  };
  await client.importLecture("lec_1", base);
  await client.importLecture("lec_1", {...base, studyIndex: {enabled: false, associationMaterialIds: []}});
  await client.importLecture("lec_1", {...base, studyIndex: {enabled: true, associationMaterialIds: ["mat_a", "mat_b"]}});
  assert.equal("study_index" in bodies[0], false);
  assert.deepEqual(bodies[1].study_index, {enabled: false, association_material_ids: []});
  assert.deepEqual(bodies[2].study_index, {enabled: true, association_material_ids: ["mat_a", "mat_b"]});
});

test("wrong-book links use the sidecar revision and never submit attempts", async () => {
  const calls: {url: string; init?: RequestInit}[] = [];
  const client = new SubjectWorkbenchClient(async (url, init) => {
    calls.push({url: String(url), init});
    return new Response(JSON.stringify({revision: "qlinks_2"}), {status: 200});
  }, "s1");
  await client.setWrongBookLink("entry1", {
    questionId: "q_1",
    conceptIds: ["concept1"],
    expectedRevision: "qlinks_1",
    requestId: "33333333-3333-4333-8333-333333333333",
  });
  const body = JSON.parse(String(calls[0].init?.body));
  assert.deepEqual(Object.keys(body).sort(), ["concept_ids", "expected_revision", "question_id", "request_id"]);
  assert.equal(body.question_id, "q_1");
  assert.equal("attempts" in body, false);
  assert.equal("mastery" in body, false);
});

test("source links keep physical page or block location", async () => {
  const {sourceFileUrl} = await import("../lib/subject-workbench");
  const client = new SubjectWorkbenchClient(async () => new Response("{}"), "s1");
  const anchor = {material_id: "mat_doc", page: 3, slide: null, block_id: "blk_1"} as import("../lib/subject-workbench").SourceAnchor;
  assert.equal(sourceFileUrl(client, anchor), `${client.fileUrl("mat_doc")}#page=3`);
  assert.equal(sourceFileUrl(client, {...anchor, page: null}), `${client.fileUrl("mat_doc")}#block=blk_1`);
});
