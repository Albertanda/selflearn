import { expect, test } from "@playwright/test";
import { randomUUID } from "node:crypto";
import fs from "node:fs";
import path from "node:path";

const stage = process.env.S15_EVIDENCE_DIR!;
const fixtureDir = path.join(__dirname, "fixtures");

async function waitJob(request: any, base: string, id: string) {
  let job: any = null;
  await expect.poll(async () => {
    job = (await (await request.get(`${base}/jobs/${id}`)).json()).job;
    return job.status;
  }, {timeout: 240_000, intervals: [1000, 2000, 3000]}).toMatch(/^(completed|failed|interrupted|cancelled)$/);
  return job;
}

test("F05 260-page auto repair: frozen 1/9/200/201/260, finite pause and parent retry", async ({request}) => {
  test.setTimeout(600_000);
  const subject = await (await request.post("/api/v1/subjects", {
    multipart: {name: "F05 260自动修复", term: "2026", description: "F05 scale gate"},
  })).json();
  const base = `/api/v1/subjects/${encodeURIComponent(subject.subject.id)}`;
  const bytes = fs.readFileSync(path.join(fixtureDir, "f05-260-auto.pdf"));
  const uploaded = await request.post(`${base}/materials/upload`, {multipart: {
    files: {name: "f05-260-auto.pdf", mimeType: "application/pdf", buffer: bytes},
    kind: "textbook", request_id: randomUUID(),
    expected_revision: (await (await request.get(base)).json()).revision,
  }});
  expect(uploaded.status(), await uploaded.text()).toBe(202);
  const material = (await uploaded.json()).materials[0];
  await expect.poll(async () => {
    const jobs = (await (await request.get(`${base}/jobs?kind=retrieval_index&limit=20`)).json()).items;
    return jobs.find((job: any) => job.source_set.some((s: any) => s.material_id === material.material_id))?.status;
  }, {timeout: 240_000}).toMatch(/^(completed|failed|interrupted|cancelled)$/);
  const status = await (await request.get(`${base}/materials/${material.material_id}/document-status`)).json();
  const engine = (await (await request.get(`${base}/document-capabilities`)).json())
    .options.find((option: any) => option.option_id === "text_only").request;
  const modelStart = (await (await request.get(`${process.env.S15_MODEL_ORIGIN}/md/requests`)).json()).requests.length;
  const finiteBudget = {
    version: 2, mode: "limited", max_wire_calls: 2, max_input_tokens: 10 * 4096,
    max_output_tokens: 2 * 4096, max_single_output: 4096, max_concurrency: 2,
    deadline_seconds: 86_400,
  };
  const parse = await request.post(`${base}/materials/${material.material_id}/document-parse-jobs`, {data: {
    request_id: randomUUID(), expected_material_revision: status.material_revision,
    expected_effective_text_signature: status.effective_text_signature,
    engine_request: engine, scope: "all", pages: [], force: true,
    allow_fallback: false, max_pages: null, auto_repair_after_parse: true,
    auto_repair_budget: finiteBudget,
  }});
  expect(parse.status(), await parse.text()).toBe(202);
  const pausedId = (await parse.json()).job.job_id;
  const paused = await waitJob(request, base, pausedId);
  expect(paused.document.auto_repair.status).toBe("completed_partial");
  expect(paused.document.auto_repair.target_count).toBe(5);
  expect(paused.document.auto_repair.succeeded).toBe(2);
  expect(paused.document.auto_repair.unprocessed).toBe(3);
  const pausedWires = (await (await request.get(`${process.env.S15_MODEL_ORIGIN}/md/requests`)).json()).requests
    .slice(modelStart).filter((row: any) => row.visual_page);
  expect(pausedWires.map((row: any) => row.visual_page)).toEqual([1, 9]);
  const child = (await (await request.get(`${base}/jobs/${paused.document.auto_repair.repair_job_id}`)).json()).job;
  expect(child.document.targets.map((row: any) => row.page)).toEqual([1, 9, 200, 201, 260]);
  const retryBudget = {
    version: 2, mode: "limited", max_wire_calls: 20, max_input_tokens: 20 * 4096,
    max_output_tokens: 20 * 4096, max_single_output: 4096, max_concurrency: 2,
    deadline_seconds: 86_400,
  };
  const retried = await request.post(`${base}/jobs/${pausedId}/retry`, {data: {
    request_id: randomUUID(), expected_revision: paused.revision, budget: retryBudget,
  }});
  expect(retried.status(), await retried.text()).toBe(202);
  const finalId = (await retried.json()).job.job_id;
  const final = await waitJob(request, base, finalId);
  expect(final.document.auto_repair.status).toBe("completed");
  expect(final.document.auto_repair.succeeded).toBe(5);
  expect(final.document.auto_repair.repaired_candidate_parse_revision).toMatch(/^dprev_/);
  const allWires = (await (await request.get(`${process.env.S15_MODEL_ORIGIN}/md/requests`)).json()).requests
    .slice(modelStart).filter((row: any) => row.visual_page);
  expect(allWires.map((row: any) => row.visual_page)).toEqual([1, 9, 200, 201, 260]);
  const candidate = await request.get(`${base}/materials/${material.material_id}/document-parses/${final.document.auto_repair.repaired_candidate_parse_revision}?limit=100`);
  expect(candidate.status(), await candidate.text()).toBe(200);
  const document = await candidate.json();
  expect(document.visual.targets.map((row: any) => row.page)).toEqual([1, 9, 200, 201, 260]);
  const expectedPages = Array.from({length: 260}, (_, i) => i + 1);
  expect(document.source_units.map((row: any) => row.page)).toEqual(expectedPages);
  const blocks = [...document.blocks];
  let cursor = document.next_cursor;
  while (cursor) {
    const next = await request.get(`${base}/materials/${material.material_id}/document-parses/${document.parse_revision}?limit=100&cursor=${encodeURIComponent(cursor)}`);
    expect(next.status(), await next.text()).toBe(200);
    const body = await next.json();
    blocks.push(...body.blocks);
    cursor = body.next_cursor;
  }
  expect([...new Set(blocks.map((b: any) => b.page))].sort((a: any, b: any) => a - b)).toEqual(expectedPages);
  // Repair only the five damaged pages; unchanged classroom text stays intact.
  const primaryBlocks: any[] = [];
  let primaryCursor: string | null = null;
  do {
    const primary = await request.get(`${base}/materials/${material.material_id}/document-parses/${final.document.auto_repair.primary_parse_revision}?limit=100${primaryCursor ? `&cursor=${encodeURIComponent(primaryCursor)}` : ""}`);
    expect(primary.status(), await primary.text()).toBe(200);
    const body = await primary.json();
    primaryBlocks.push(...body.blocks);
    primaryCursor = body.next_cursor;
  } while (primaryCursor);
  const repairedPages = new Set([1, 9, 200, 201, 260]);
  expect(blocks.filter(b => !repairedPages.has(b.page)).map(b => [b.page, b.text]))
    .toEqual(primaryBlocks.filter(b => !repairedPages.has(b.page)).map(b => [b.page, b.text]));
  fs.writeFileSync(path.join(stage, "f05-260-auto.json"), JSON.stringify({
    paused: paused.document.auto_repair, final: final.document.auto_repair,
    paused_wires: pausedWires.map((row: any) => row.visual_page),
    all_wires: allWires.map((row: any) => row.visual_page),
    child_targets: child.document.targets.map((row: any) => row.page),
    candidate_revision: document.parse_revision,
    candidate_pages: [...new Set(blocks.map((b: any) => b.page))],
    unchanged_pages: 255,
  }, null, 2) + "\n");
  await expect.poll(async () => {
    const jobs = (await (await request.get(`${base}/jobs?kind=retrieval_index&limit=20`)).json()).items;
    return jobs.find((job: any) => job.source_set.some((s: any) => s.material_id === material.material_id))?.status;
  }, {timeout: 120_000}).toMatch(/^(completed|failed|interrupted|cancelled)$/);
});
