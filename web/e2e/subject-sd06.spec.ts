import {expect, test} from "@playwright/test";
import {randomUUID} from "node:crypto";
import fs from "node:fs";
import path from "node:path";

const stage = process.env.S15_EVIDENCE_DIR!;

test("SD06 prepare, selected dual build, real query and deletion preserve valid siblings", async ({page, request}) => {
  test.setTimeout(360_000);
  const errors: string[] = [];
  page.on("pageerror", error => errors.push(error.message));
  const created = await (await request.post("/api/v1/subjects", {multipart: {name: "SD06 理科学习", term: "2026"}})).json();
  const id = created.subject.id as string;
  const base = `/api/v1/subjects/${encodeURIComponent(id)}`;
  const model = process.env.S15_MODEL_ORIGIN!;
  const usage = async () => ({
    llm: (await (await request.get(`${model}/md/requests`)).json()).requests.length,
    embedding: (await (await request.get(`${model}/md/embeddings`)).json()).embeddings.length,
  });
  const before = await usage();
  const materials: any[] = [];
  for (let n = 0; n < 4; n++) {
    const revision = (await (await request.get(base)).json()).revision;
    const text = n === 3 ? "FORBIDDEN-UNSELECTED-SD06" : `知识点：条件概率${n}\n\n例1 SD06-SCIENCE-FACT-${n} 求事件的概率。`;
    const response = await request.post(`${base}/materials/upload`, {multipart: {
      kind: "textbook", request_id: randomUUID(), expected_revision: revision,
      files: {name: `sd06-${n}.txt`, mimeType: "text/plain", buffer: Buffer.from(text)},
    }});
    expect(response.status(), await response.text()).toBe(202);
    const payload = await response.json();
    materials.push(payload.materials[0]);
    await expect.poll(async () => (await (await request.get(`${base}/jobs/${payload.job.job_id}`)).json()).job.status,
      {timeout: 90_000}).toBe("completed");
  }
  expect(await usage()).toEqual(before);
  const jobsBefore = (await (await request.get(`${base}/jobs?limit=100`)).json()).items;
  expect(jobsBefore.every((job: any) => job.kind === "document_prepare")).toBe(true);
  await page.goto(`/subjects/${encodeURIComponent(id)}?tab=materials`);
  await page.getByTestId("materials-tools-more").click();
  await page.getByTestId("open-index-build").click();
  const dialog = page.getByTestId("index-build-dialog");
  await expect(dialog.getByTestId(`index-material-${materials[3].material_id}`)).toBeChecked();
  await dialog.getByTestId(`index-material-${materials[3].material_id}`).uncheck();
  await expect(dialog.getByTestId("index-build-retrieval")).toBeChecked();
  await expect(dialog.getByTestId("index-build-study")).toBeChecked();
  const responsePromise = page.waitForResponse(r => r.request().method() === "POST" && r.url().endsWith("/index-builds"));
  await dialog.getByTestId("index-build-start").click();
  const response = await responsePromise;
  expect(response.status(), await response.text()).toBe(200);
  const buildId = (await response.json()).build_id;
  let result: any;
  await expect.poll(async () => {
    result = await (await request.get(`${base}/index-builds/${buildId}`)).json();
    return result.job.status;
  }, {timeout: 150_000}).toMatch(/^(completed|failed|interrupted|cancelled)$/);
  expect(result.job.status, JSON.stringify(result)).toBe("completed");
  expect(result.coverage.retrieval.complete).toBe(3);
  expect(result.coverage.study.complete).toBe(3);
  expect(result.manifest).toHaveLength(3);
  const builtUsage = await usage();
  expect(builtUsage.llm).toBeGreaterThan(before.llm);
  expect(builtUsage.embedding).toBeGreaterThan(before.embedding);
  expect(result.budget.retrieval.wire_calls).toBe(builtUsage.embedding - before.embedding);
  expect(result.budget.study.wire_calls).toBe(builtUsage.llm - before.llm);
  const embeddingLog = (await (await request.get(`${model}/md/embeddings`)).json()).embeddings.slice(before.embedding);
  expect(JSON.stringify(embeddingLog)).not.toContain("FORBIDDEN-UNSELECTED-SD06");
  await expect(dialog.getByTestId("index-build-id")).toHaveAttribute("data-status", "completed");
  await page.screenshot({path: path.join(stage, "sd06-index-build.png")});
  const query = await request.post(`${base}/knowledge/textbook-kb/query`, {form: {query: "SD06-SCIENCE-FACT"}});
  expect(query.status(), await query.text()).toBe(200);
  expect((await query.json()).result.sources.length).toBeGreaterThan(0);
  const beforeDelete = await usage();
  const deleted = await request.delete(`${base}/materials/${materials[0].material_id}`, {data: {
    request_id: randomUUID(), expected_revision: (await (await request.get(base)).json()).revision,
    expected_material_revision: materials[0].revision,
  }});
  expect(deleted.status(), await deleted.text()).toBe(200);
  expect((await deleted.json()).rebuild_job).toBeNull();
  expect(await usage()).toEqual(beforeDelete);
  const afterQuery = await request.post(`${base}/knowledge/textbook-kb/query`, {form: {query: "SD06-SCIENCE-FACT"}});
  expect(afterQuery.status(), await afterQuery.text()).toBe(200);
  const sourceIds = (await afterQuery.json()).result.sources.map((s: any) => s.material_id);
  expect(sourceIds).not.toContain(materials[0].material_id);
  expect(sourceIds.some((mid: string) => materials.slice(1, 3).some(m => m.material_id === mid))).toBe(true);
  const afterJobs = (await (await request.get(`${base}/jobs?limit=100`)).json()).items;
  expect(afterJobs.filter((j: any) => ["study_index", "retrieval_index"].includes(j.kind))).toHaveLength(2);
  expect(errors).toEqual([]);
  fs.writeFileSync(path.join(stage, "sd06-browser-result.json"), JSON.stringify({
    build_id: buildId, upload_jobs: jobsBefore.map((j: any) => ({kind: j.kind, status: j.status})),
    calls_before: before, calls_after_build: builtUsage, budgets: result.budget,
    coverage: result.coverage, remaining_source_ids: sourceIds, page_errors: errors,
  }, null, 2));
});

test("SD06 humanities study-only explicit build produces no corpus embedding", async ({request}) => {
  test.setTimeout(180_000);
  const model = process.env.S15_MODEL_ORIGIN!;
  const before = (await (await request.get(`${model}/md/embeddings`)).json()).embeddings.length;
  const subject = (await (await request.post("/api/v1/subjects", {multipart: {name: "SD06 人文学习"}})).json()).subject;
  const base = `/api/v1/subjects/${encodeURIComponent(subject.id)}`;
  const uploaded = await request.post(`${base}/materials/upload`, {multipart: {
    files: {name: "history.txt", mimeType: "text/plain", buffer: Buffer.from("知识点：历史材料的来源核对\n\n例1 比较两份文献的论点。")},
    kind: "textbook", request_id: randomUUID(), expected_revision: (await (await request.get(base)).json()).revision,
  }});
  expect(uploaded.status(), await uploaded.text()).toBe(202);
  const payload = await uploaded.json();
  await expect.poll(async () => (await (await request.get(`${base}/jobs/${payload.job.job_id}`)).json()).job.status).toBe("completed");
  const made = await request.post(`${base}/index-builds`, {data: {
    request_id: randomUUID(), expected_catalog_revision: (await (await request.get(base)).json()).revision,
    material_ids: [payload.materials[0].material_id], index_types: ["study"],
  }});
  expect(made.status(), await made.text()).toBe(200);
  const bid = (await made.json()).build_id;
  let result: any;
  await expect.poll(async () => {
    result = await (await request.get(`${base}/index-builds/${bid}`)).json();
    return result.job.status;
  }, {timeout: 120_000}).toMatch(/^(completed|failed)$/);
  expect(result.coverage.study.complete, JSON.stringify(result)).toBe(1);
  expect(Object.keys(result.children)).toEqual(["study"]);
  expect((await (await request.get(`${model}/md/embeddings`)).json()).embeddings.length).toBe(before);
  fs.writeFileSync(path.join(stage, "sd06-humanities.json"), JSON.stringify(result, null, 2));
});
