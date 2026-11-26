import assert from "node:assert/strict";
import test from "node:test";
import {
  fileNameKey,
  findConflicts,
  indexErrorAction,
  isAudioFile,
  planBatches,
  suggestedKind,
  SubjectWorkbenchClient,
  uuid4,
  type MaterialView,
} from "../lib/subject-workbench";

function material(overrides: Partial<MaterialView> = {}): MaterialView {
  return {
    material_id: "mat_a",
    subject_id: "subject-a",
    revision: "matrev_a",
    filename: "same.pdf",
    kind: "textbook",
    representation: "document",
    sha256: "a".repeat(64),
    size_bytes: 10,
    mime_type: "application/pdf",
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

test("extension is only a suggestion and PDFs can be any category", () => {
  assert.equal(suggestedKind("chapter.pdf"), "textbook");
  assert.equal(suggestedKind("slides.PPTX"), "ppt");
  assert.equal(suggestedKind("unknown.bin"), "other");
  assert.equal(isAudioFile("lecture.M4A"), true);
  assert.equal(isAudioFile("notes.pdf"), false);
});

test("mixed categories split into visible batches and conflicts are per kind", () => {
  const files = [new File(["a"], "same.pdf"), new File(["b"], "week.pptx")];
  const batches = planBatches([
    { file: files[0], kind: "past_exam" },
    { file: files[1], kind: "ppt" },
  ]);
  assert.deepEqual(batches.map((batch) => batch.kind), ["past_exam", "ppt"]);
  const conflicts = findConflicts(
    [{ file: files[0], kind: "textbook" }],
    [material({ filename: "same.pdf" })],
  );
  assert.equal(conflicts.length, 1);
  assert.equal(fileNameKey("same.PDF"), "same.pdf");
  assert.equal(fileNameKey("SAFE.pdf"), "SAFE.pdf");
  assert.equal(
    findConflicts(
      [{ file: new File(["a"], "A.PDF"), kind: "textbook" }],
      [material({ filename: "a.pdf" })],
    ).length,
    0,
  );
});

test("upload client sends category, revision, request id and explicit replacement", async () => {
  const seen: { url: string; init: RequestInit }[] = [];
  const fakeFetch = async (input: RequestInfo | URL, init?: RequestInit) => {
    seen.push({ url: String(input), init: init ?? {} });
    return new Response(
      JSON.stringify({ materials: [], job: null, catalog_revision: "cat_new" }),
      { status: 202, headers: { "Content-Type": "application/json" } },
    );
  };
  const client = new SubjectWorkbenchClient(fakeFetch, "科目 A");
  const file = new File(["pdf"], "same.pdf", { type: "application/pdf" });
  await client.upload({
    kind: "past_exam",
    files: [file],
    expectedRevision: "cat_old",
    replacements: [{ file_index: 0, material_id: "mat_a", expected_material_revision: "matrev_a" }],
    requestId: "11111111-1111-4111-8111-111111111111",
  });
  assert.equal(seen.length, 1);
  assert.equal(seen[0].url, "/api/v1/subjects/%E7%A7%91%E7%9B%AE%20A/materials/upload");
  const form = seen[0].init.body as FormData;
  assert.equal(form.get("kind"), "past_exam");
  assert.equal(form.get("expected_revision"), "cat_old");
  assert.equal(form.get("request_id"), "11111111-1111-4111-8111-111111111111");
  assert.match(String(form.get("replacements")), /mat_a/);
});

test("delete client never accepts a bare kb name", async () => {
  let called = "";
  const fakeFetch = async (input: RequestInfo | URL) => {
    called = String(input);
    return new Response(
      JSON.stringify({
        material_id: "mat_a",
        deleted: true,
        catalog_revision: "cat_new",
        rebuild_job: null,
        knowledge_state: "empty",
      }),
      { status: 200, headers: { "Content-Type": "application/json" } },
    );
  };
  const client = new SubjectWorkbenchClient(fakeFetch, "s1");
  await client.deleteMaterial({
    materialId: "mat_a",
    expectedRevision: "cat_old",
    expectedMaterialRevision: "matrev_a",
  });
  assert.match(called, /\/subjects\/s1\/materials\/mat_a$/);
  assert.doesNotMatch(called, /knowledge/);
});

test("uuid4 has the RFC 4122 version and variant nibbles", () => {
  const value = uuid4();
  assert.match(value, /^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/);
});

test("upload conflict inventory includes materials beyond the visible page/filter", async () => {
  const urls: string[] = [];
  const client = new SubjectWorkbenchClient(async input => {
    const url = String(input);
    urls.push(url);
    const second = url.includes("cursor=next-page");
    return new Response(JSON.stringify({items: second ? [material({kind:"past_exam"})] : [],
      next_cursor: second ? null : "next-page", revision:"cat_current"}));
  }, "subject-a");
  const inventory = await client.listAllMaterials();
  assert.equal(urls.length, 2);
  assert.ok(urls.every(url => !url.includes("kind=")));
  assert.equal(findConflicts([{file:new File(["x"], "same.pdf"),kind:"past_exam"}],inventory.items).length,1);
});

test("malformed repeated pagination fails rather than silently hiding a conflict", async () => {
  const client = new SubjectWorkbenchClient(async () => new Response(JSON.stringify({
    items:[],next_cursor:"repeated",revision:"cat_a",
  })), "subject-a");
  await assert.rejects(client.listAllMaterials());
});

test("index errors map to concrete recovery actions", () => {
  assert.deepEqual(indexErrorAction("workbench_embedding_config"), {
    key: "subjectWorkbench.indexActionEmbeddingConfig",
    href: "/settings/embedding",
  });
  assert.deepEqual(indexErrorAction("workbench_embedding_auth"), {
    key: "subjectWorkbench.indexActionEmbeddingAuth",
    href: "/settings/embedding",
  });
  assert.equal(indexErrorAction("workbench_rate_limited")?.key, "subjectWorkbench.indexActionRetryLater");
  assert.deepEqual(indexErrorAction("workbench_parser_unavailable"), {
    key: "subjectWorkbench.indexActionParser",
    href: "/settings/document-parsing",
  });
  assert.equal(indexErrorAction("workbench_source_missing")?.key, "subjectWorkbench.indexActionPrepareSource");
  assert.equal(indexErrorAction("workbench_artifact_invalid")?.key, "subjectWorkbench.indexActionRetryIndex");
  assert.deepEqual(indexErrorAction("workbench_vision_unavailable"), {
    key: "subjectWorkbench.indexActionVision",
    href: "/settings/vision",
  });
  assert.equal(indexErrorAction("workbench_quality_review_required")?.key, "subjectWorkbench.indexActionQualityReview");
  assert.equal(indexErrorAction("workbench_budget_exhausted")?.key, "subjectWorkbench.indexActionReselectSource");
  assert.equal(indexErrorAction("workbench_provider_auth")?.href, "/settings/models");
  assert.equal(indexErrorAction("unknown"), null);
});

test("study build forwards explicit quality authorization", async () => {
  let body: Record<string, unknown> = {};
  const client = new SubjectWorkbenchClient(async (_input, init) => {
    body = JSON.parse(String(init?.body ?? "{}"));
    return new Response(JSON.stringify({job: {job_id: "swj_a"}, duplicate: false, estimate: null}), {
      status: 202,
      headers: {"Content-Type": "application/json"},
    });
  }, "subject-a");
  await client.createStudyJob({
    expectedRevision: "none",
    materialIds: ["mat_a"],
    allowQualityReview: true,
    requestId: "11111111-1111-4111-8111-111111111111",
  });
  assert.equal(body.allow_quality_review, true);
  assert.deepEqual(body.material_ids, ["mat_a"]);
});

test("page reprocess client sends explicit pages and material revision", async () => {
  let seenUrl = "";
  let seenBody: Record<string, unknown> = {};
  const client = new SubjectWorkbenchClient(async (input, init) => {
    seenUrl = String(input);
    seenBody = JSON.parse(String(init?.body ?? "{}"));
    return new Response(JSON.stringify({job: {job_id: "swj_page"}, duplicate: false}), {
      status: 202,
      headers: {"Content-Type": "application/json"},
    });
  }, "subject-a");
  const result = await client.reprocessPages("mat_a", [1, 3], "matrev_a");
  assert.equal(result.job.job_id, "swj_page");
  assert.match(seenUrl, /\/materials\/mat_a\/pages\/reprocess$/);
  assert.deepEqual(seenBody.pages, [1, 3]);
  assert.equal(seenBody.expected_material_revision, "matrev_a");
  assert.equal(seenBody.mode, "ocr");
});

test("page reprocess client sends selection without legacy pages", async () => {
  let seenBody: Record<string, unknown> = {};
  const client = new SubjectWorkbenchClient(async (_input, init) => {
    seenBody = JSON.parse(String(init?.body ?? "{}"));
    return new Response(JSON.stringify({job: {job_id: "swj_selected"}, duplicate: false}), {
      status: 202,
      headers: {"Content-Type": "application/json"},
    });
  }, "subject-a");
  await client.reprocessPages("mat_a", [1, 2], "matrev_a", {
    selection: {mode: "selected", targets: [{page: 2}]},
  });
  assert.equal("pages" in seenBody, false);
  assert.deepEqual(seenBody.selection, {mode: "selected", targets: [{page: 2}]});
});
