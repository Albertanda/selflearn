import assert from "node:assert/strict";
import test from "node:test";
import { initI18n, ensureLanguage } from "../i18n/init";
import { reorderLessonMembers, SubjectLessonsClient } from "../lib/subject-lessons";
import { SubjectActionError } from "../lib/subject-results";

test("lesson copy resolves through the application's flat-key i18next setup", async () => {
  const i18n = await initI18n();
  await ensureLanguage("zh");
  await i18n.changeLanguage("zh");
  assert.equal(i18n.t("subjectLessons.create"), "新建课时");
  assert.equal(i18n.t("subjectLessons.draft"), "课时标题、日期或备注");
  assert.equal(i18n.t("subjectLessons.recordingCount", {count: 3}), "3 段录音");
  await ensureLanguage("en");
  await i18n.changeLanguage("en");
  assert.equal(i18n.t("subjectLessons.create"), "New lesson");
  assert.equal(i18n.t("subjectLessons.extractRecording"), "Extract highlights from this recording");
  assert.equal(i18n.t("subjectLessons.recordingCount", {count: 3}), "3 recordings");
});

test("lesson commands preserve collection and per-lesson CAS, request IDs and complete order", async () => {
  const requests: {url: string; method?: string; body: any}[] = [];
  const client = new SubjectLessonsClient(async (url, init) => {
    requests.push({url: String(url), method: init?.method, body: JSON.parse(String(init?.body))});
    return Response.json({collection_revision: "collection-after"});
  }, "subject/one");
  const revisions = {expectedRevision: "lesson-before", expectedCollectionRevision: "collection-before", requestId: "c0888345-4dcc-4f30-a1ce-750cb1e623ae"};
  await client.create({expectedRevision: "collection-before", title: "Title", date: null, note: "My note", requestId: revisions.requestId});
  await client.update("lesson/one", {...revisions, title: "New", date: "2026-11-15", note: ""});
  await client.add("lesson/one", ["recording-a", "recording-b"], revisions);
  await client.reorder("lesson/one", ["recording-b", "recording-a"], revisions);
  await client.remove("lesson/one", ["recording-a"], revisions);
  await client.dissolve("lesson/one", revisions);
  assert.equal(requests[0].body.expected_revision, "collection-before");
  assert.equal(requests[1].url, "/api/v1/subjects/subject%2Fone/lessons/lesson%2Fone");
  assert.equal(requests[1].method, "PATCH");
  for (const request of requests.slice(1)) {
    assert.equal(request.body.expected_revision, "lesson-before");
    assert.equal(request.body.expected_collection_revision, "collection-before");
    assert.equal(request.body.request_id, revisions.requestId);
  }
  assert.deepEqual(requests[2].body.members, [{lecture_id: "recording-a"}, {lecture_id: "recording-b"}]);
  assert.equal(requests[3].method, "PUT");
  assert.deepEqual(requests[3].body.lecture_ids, ["recording-b", "recording-a"]);
  assert.deepEqual(requests[4].body.lecture_ids, ["recording-a"]);
  assert.match(requests[5].url, /\/dissolve$/);
  assert.ok(requests.every(row => !/index|clean|emphasis|delete/.test(row.url)));
});

test("atomic move sends both expected lesson versions and never invents a revision", async () => {
  let sent: any;
  const client = new SubjectLessonsClient(async (_url, init) => {
    sent = JSON.parse(String(init?.body));
    return Response.json({collection_revision: "opaque-result"});
  }, "subject");
  await client.move({fromLessonId: "a", toLessonId: "b", expectedFromRevision: "from-v", expectedToRevision: "to-v", expectedCollectionRevision: "collection-v", lectureId: "same-text-distinct-id", position: 2});
  assert.deepEqual({...sent, request_id: undefined}, {from_lesson_id: "a", to_lesson_id: "b", expected_from_revision: "from-v", expected_to_revision: "to-v", expected_collection_revision: "collection-v", lecture_id: "same-text-distinct-id", position: 2, request_id: undefined});
  assert.match(sent.request_id, /^[\da-f]{8}-[\da-f]{4}-4[\da-f]{3}-[89ab][\da-f]{3}-[\da-f]{12}$/i);
});

test("all pages and both assigned buckets are read; source revision is separate from collection CAS", async () => {
  const urls: string[] = [];
  const client = new SubjectLessonsClient(async url => {
    const value = new URL(String(url), "http://fixture"); urls.push(value.pathname + value.search);
    if (value.pathname.endsWith("/lessons")) return Response.json({items: [{lesson_id: value.searchParams.has("cursor") ? "last" : "first"}], revision: "lsnc_collection", projection_only: false, next_cursor: value.searchParams.has("cursor") ? null : "second"});
    const assigned = value.searchParams.get("assigned");
    return Response.json({items: [{lecture_id: assigned === "true" ? "assigned" : "ungrouped"}], revision: `lsns_${assigned}`, collection_revision: "lsnc_collection", next_cursor: null});
  }, "subject");
  const result = await client.listAll();
  assert.deepEqual(result.lessons.items.map(row => row.lesson_id), ["first", "last"]);
  assert.deepEqual(result.sources.items.map(row => row.lecture_id), ["assigned", "ungrouped"]);
  assert.equal(urls.length, 4);
  assert.ok(urls.some(url => url.includes("assigned=true")));
  assert.ok(urls.some(url => url.includes("assigned=false")));
});

test("a changing page or assignment cannot publish a mixed snapshot", async () => {
  for (const mode of ["page", "collection"] as const) {
    const client = new SubjectLessonsClient(async url => {
      const value = new URL(String(url), "http://fixture");
      if (value.pathname.endsWith("/lessons")) return Response.json({items: [], revision: value.searchParams.has("cursor") ? "changed" : "base", next_cursor: mode === "page" && !value.searchParams.has("cursor") ? "next" : null});
      return Response.json({items: [], revision: "source", collection_revision: mode === "collection" ? "changed" : "base", next_cursor: null});
    }, "subject");
    await assert.rejects(client.listAll(), error => error instanceof SubjectActionError && error.status === 409);
  }
});

test("repeated cursors and failed writes do not retry automatically", async () => {
  const client = new SubjectLessonsClient(async url => {
    const sources = String(url).includes("lesson-sources");
    return Response.json({items: [], revision: "base", collection_revision: "base", next_cursor: sources ? null : "repeated"});
  }, "subject");
  await assert.rejects(client.listAll(), error => error instanceof SubjectActionError && error.kind === "protocol");
  let calls = 0;
  const failed = new SubjectLessonsClient(async () => {calls++; return Response.json({error: {code: "revision_conflict", message: "课时已变化，请刷新后重试。"}}, {status: 409});}, "subject");
  await assert.rejects(failed.dissolve("lesson", {expectedRevision: "lesson-v", expectedCollectionRevision: "collection-v"}), error => error instanceof SubjectActionError && error.status === 409);
  assert.equal(calls, 1);
});

test("keyboard and drag reorder preserve identities and submit full permutations", () => {
  const ids = ["same-name-a", "same-name-b", "third"];
  assert.deepEqual(reorderLessonMembers(ids, "same-name-a", 2), ["same-name-b", "third", "same-name-a"]);
  assert.deepEqual(reorderLessonMembers(ids, "third", 0), ["third", "same-name-a", "same-name-b"]);
  assert.deepEqual(ids, ["same-name-a", "same-name-b", "third"]);
  assert.throws(() => reorderLessonMembers(ids, "unknown", 1));
  assert.throws(() => reorderLessonMembers(ids, "third", 3));
  assert.throws(() => reorderLessonMembers(["a", "a"], "a", 0));
});

test("lesson extraction keeps per-recording source choices, a shared budget, and expected versions", async () => {
  const requests: {url: string; body: any}[] = [];
  const client = new SubjectLessonsClient(async (url, init) => {
    requests.push({url: String(url), body: JSON.parse(String(init?.body))});
    return Response.json({job: {job_id: "job", revision: "job-v"}});
  }, "subject/one");
  const budget = {version: 2, mode: "limited", max_wire_calls: 2};
  const requestId = "fe998506-3a09-4c0e-88c2-d44edaa84678";
  await client.createEmphasisJob("lesson/one", {expectedRevision: "lesson-v", expectedCollectionRevision: "collection-v", requestId,
    selections: [{lecture_id: "recording-a", source_kind: "raw"}, {lecture_id: "recording-b", source_kind: "clean", selected_block_ids: ["same-block-id"]}], budget});
  assert.equal(requests[0].url, "/api/v1/subjects/subject%2Fone/lessons/lesson%2Fone/emphasis-jobs");
  assert.deepEqual(requests[0].body, {request_id: requestId, expected_revision: "lesson-v", expected_collection_revision: "collection-v",
    default_source_kind: "raw", selections: [{lecture_id: "recording-a", source_kind: "raw"}, {lecture_id: "recording-b", source_kind: "clean", selected_block_ids: ["same-block-id"]}], budget});
  await client.resumeEmphasisJob("job/one", {expectedRevision: "job-v", budget: {...budget, max_wire_calls: 3}, requestId});
  assert.equal(requests[1].url, "/api/v1/subjects/subject%2Fone/lesson-emphasis-jobs/job%2Fone/resume");
  assert.equal(requests[1].body.expected_revision, "job-v");
  assert.equal(requests[1].body.budget.max_wire_calls, 3);
  assert.ok(requests.every(row => !row.url.includes("index") && !row.url.includes("clean-jobs")));
});

test("signal review and explicit partial publishing bind evidence and current publication identities", async () => {
  const writes: {url: string; method: string; body: any}[] = [];
  const client = new SubjectLessonsClient(async (url, init) => {
    writes.push({url: String(url), method: String(init?.method), body: JSON.parse(String(init?.body))});
    return Response.json({});
  }, "subject");
  const signal = {signal_id: "signal/one", generation_id: "generation-a", statement_digest: "statement-digest", evidence_digest: "evidence-digest"} as Parameters<SubjectLessonsClient["reviewSignal"]>[1];
  await client.reviewSignal("lesson", signal, {expectedRevision: "state-v", state: "rejected", requestId: "b18f0f8d-58c6-4dc2-bda2-1650c232d4ea"});
  assert.equal(writes[0].method, "PATCH");
  assert.equal(writes[0].body.generation_id, "generation-a");
  assert.equal(writes[0].body.expected_statement_digest, "statement-digest");
  assert.equal(writes[0].body.expected_evidence_digest, "evidence-digest");
  assert.equal(writes[0].body.state, "rejected");
  await client.publishSignals("lesson", {expectedRevision: "state-new", generationId: "generation-b", expectedReviewSetDigest: "reviews-b", expectedActivePublicationId: "published-a", acceptPartial: true, confirmReplaceActive: true});
  assert.match(writes[1].url, /\/signal-publication\/accept-partial$/);
  assert.equal(writes[1].body.confirm_replace_active, true);
  assert.equal(writes[1].body.expected_active_publication_id, "published-a");
  assert.equal(writes[1].body.expected_review_set_digest, "reviews-b");
  await client.publishSignals("lesson", {expectedRevision: "state-new", generationId: "generation-b", expectedReviewSetDigest: "reviews-b", expectedActivePublicationId: null});
  assert.match(writes[2].url, /\/signal-publication\/retry$/);
  assert.equal(writes[2].body.confirm_replace_active, undefined);
});

test("lesson result reads remain GET-only and keep history scoped to the chosen generation", async () => {
  const reads: {url: string; init: RequestInit | undefined}[] = [];
  const client = new SubjectLessonsClient(async (url, init) => {
    reads.push({url: String(url), init}); return Response.json({});
  }, "subject");
  await client.getEmphasis("lesson"); await client.getEmphasisJob("job");
  await client.getPublication("lesson"); await client.getSignals("lesson", "old/generation");
  assert.ok(reads.every(row => !row.init?.body && !row.init?.method));
  assert.match(reads[3].url, /generation_id=old%2Fgeneration$/);
});

test("new lesson extraction copy resolves in both languages", async () => {
  const i18n = await initI18n();
  for (const [lang, label] of [["zh", "提取本课时重点"], ["en", "Extract lesson highlights"]] as const) {
    await ensureLanguage(lang); await i18n.changeLanguage(lang);
    assert.equal(i18n.t("subjectLessonSignals.start"), label);
    for (const key of ["legacyResults", "sourceHint", "budgetHint", "replacePartialHint", "indexPartialAck", "savedStale", "noTime", "review_rejected"])
      assert.notEqual(i18n.t(`subjectLessonSignals.${key}`), `subjectLessonSignals.${key}`);
  }
});
