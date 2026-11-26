import {expect, test} from "@playwright/test";
import {createHash, randomUUID} from "node:crypto";
import fs from "node:fs";
import path from "node:path";

const stage = process.env.S15_EVIDENCE_DIR!;
const bootstrap = JSON.parse(fs.readFileSync(process.env.S15_BOOTSTRAP_FILE!, "utf8"));
const fixture = path.join(__dirname, "fixtures", "pde-fix2-quality.pdf");

function writeQualityCache(sourceRoot: string, bytes: Buffer): void {
  const sourceHash = createHash("sha256").update(bytes).digest("hex").slice(0, 16);
  const parent = path.join(sourceRoot, "data", "parse_cache", sourceHash.slice(0, 2), sourceHash);
  const candidates = fs.readdirSync(parent).filter(name => {
    const manifest = path.join(parent, name, "manifest.json");
    return fs.existsSync(manifest) && JSON.parse(fs.readFileSync(manifest, "utf8")).engine === "text_only";
  });
  expect(candidates).toHaveLength(1);
  const directory = path.join(parent, candidates[0]);
  fs.rmSync(directory, {recursive: true, force: true});
  fs.mkdirSync(directory, {recursive: true});
  const good = "GOOD PAGE ORIGINAL" + " G".repeat(3500);
  const blocks = [
    {type: "text", text: "formula x = \ue010", page_idx: 0},
    {type: "text", text: good, page_idx: 1},
  ];
  const pages = [
    {page: 1, page_idx: 0, chars: 13, replacement_count: 0, replacement_ratio: 0,
      status: "complete", reason: "", strategy: "pdf-page-quality-v1"},
    {page: 2, page_idx: 1, chars: good.length, replacement_count: 0, replacement_ratio: 0,
      status: "complete", reason: "", strategy: "pdf-page-quality-v1"},
  ];
  fs.writeFileSync(path.join(directory, "quality_content_list.json"), JSON.stringify(blocks), "utf8");
  fs.writeFileSync(path.join(directory, "quality.md"), "formula x = \ue010\n\n" + good, "utf8");
  fs.writeFileSync(path.join(directory, "quality_page_quality.json"), JSON.stringify({pages}), "utf8");
  fs.writeFileSync(path.join(directory, "manifest.json"), JSON.stringify({
    engine: "text_only", signature: candidates[0], source_hash: sourceHash,
    source_name: "pde-fix2-quality.pdf",
  }), "utf8");
}

async function waitPageJob(request: any, base: string, jobId: string) {
  let current: any = null;
  await expect.poll(async () => {
    current = (await (await request.get(`${base}/jobs/${jobId}`)).json()).job;
    return current?.status ?? "none";
  }, {timeout: 180_000, intervals: [1000, 2000, 3000]}).toMatch(/^(completed|failed|interrupted|cancelled)$/);
  return current;
}

test("SD01 real preview POST uses one selection shape, manual healthy page, readable errors and one budget panel", async ({page, request}) => {
  test.setTimeout(600_000);
  const pageErrors: string[] = [];
  page.on("pageerror", error => pageErrors.push(error.message));
  const created = await (await request.post("/api/v1/subjects", {
    multipart: {name: "SD01 真实预览", term: "2026", description: "preview selection and budget"},
  })).json();
  const id = created.subject.id as string;
  const base = `/api/v1/subjects/${encodeURIComponent(id)}`;
  const bytes = fs.readFileSync(fixture);
  const uploaded = await request.post(`${base}/materials/upload`, {multipart: {
    files: {name: "pde-fix2-quality.pdf", mimeType: "application/pdf", buffer: bytes},
    kind: "textbook", request_id: randomUUID(),
    expected_revision: (await (await request.get(base)).json()).revision,
  }});
  expect(uploaded.status(), await uploaded.text()).toBe(202);
  const mid = (await uploaded.json()).materials[0].material_id as string;
  await expect.poll(async () => {
    const jobs = (await (await request.get(`${base}/jobs?kind=document_prepare&limit=20`)).json()).items;
    return jobs.find((job: any) => job.source_set.some((source: any) => source.material_id === mid))?.status ?? "none";
  }, {timeout: 120_000}).toMatch(/completed|failed/);
  writeQualityCache(bootstrap.source_root, bytes);

  const modelStart = (await (await request.get(`${process.env.S15_MODEL_ORIGIN}/md/requests`)).json()).requests.length;
  const posts: any[] = [];
  page.on("request", requestEvent => {
    if (requestEvent.method() !== "POST" || !requestEvent.url().includes("/pages/reprocess")) return;
    try { posts.push({url: requestEvent.url(), body: requestEvent.postDataJSON()}); } catch { /* non-JSON */ }
  });

  await page.goto("/settings/appearance");
  await page.getByRole("button", {name: "中文", exact: true}).first().click();
  await expect(page.locator("html")).toHaveAttribute("lang", "zh");
  await page.goto(`/subjects/${encodeURIComponent(id)}?tab=materials`);
  await expect(page.getByTestId("materials-workbench")).toBeVisible({timeout: 60_000});
  await page.getByTestId("material-row").filter({hasText: "pde-fix2-quality.pdf"}).first().getByTestId("preview-material").click();
  const panel = page.getByTestId("pdf-quality-panel");
  await expect(panel).toBeVisible({timeout: 60_000});
  await expect(page.getByTestId("pdf-quality-page-1")).toBeChecked();

  await expect(panel).toContainText("私用码位");

  async function startJob(button = "pdf-page-ocr-submit") {
    const pending = page.waitForResponse(r => r.request().method() === "POST" && r.url().endsWith("/pages/reprocess"));
    await page.getByTestId(button).click();
    const response = await pending;
    expect(response.status(), await response.text()).toBe(202);
    return waitPageJob(request, base, (await response.json()).job.job_id);
  }

  expect((await startJob()).phase).toBe("completed");
  await expect.poll(() => posts.length).toBe(1);
  expect(posts[0].body.pages).toBeUndefined();
  expect(posts[0].body.selection).toEqual({mode: "selected", targets: [{page: 1}]});
  await expect(page.getByTestId("pdf-page-ocr-status")).toBeVisible();
  await page.getByTestId("pdf-page-ocr-refresh").click();

  // A healthy page (or a page missing from an older quality table) can be
  // named explicitly even though the quality row says complete.
  await page.getByTestId("pdf-quality-page-1").uncheck();
  await page.getByTestId("pdf-manual-page-input").fill("2");
  await page.getByTestId("pdf-manual-page-add").click();
  await expect(page.getByTestId("pdf-selected-page-2")).toBeVisible();
  const healthyJob = await startJob();
  await expect.poll(() => posts.length).toBe(2);
  expect(posts[1].body.pages).toBeUndefined();
  expect(posts[1].body.selection).toEqual({mode: "selected", targets: [{page: 2}]});
  expect(healthyJob.status).toBe("completed");
  await page.getByTestId("pdf-page-ocr-refresh").click();

  // A real out-of-range button click reaches FastAPI; the readable projection
  // includes the file name and the source's actual page count.
  await page.getByTestId("pdf-quality-page-1").uncheck();
  await page.getByTestId("pdf-manual-page-input").fill("99");
  await page.getByTestId("pdf-manual-page-add").click();
  await page.getByTestId("pdf-page-ocr-submit").click();
  const error = page.getByRole("alert").filter({hasText: "pde-fix2-quality.pdf"});
  await expect(error).toContainText("2 页", {timeout: 30_000});
  expect(posts).toHaveLength(3);
  expect(posts[2].body.selection.targets).toEqual([{page: 2}, {page: 99}]);
  await page.getByTestId("pdf-selected-page-remove-99").click();

  // Exactly one budget disclosure in this entry. Editing enables an explicit
  // snapshot; restore default returns to no budget field.
  const budget = page.getByTestId("pdf-reprocess-budget-editor");
  await expect(budget).toHaveCount(1);
  await budget.locator("summary").click();
  await page.getByTestId("page-ocr-calls").focus();
  await expect(budget.getByTestId("pdf-reprocess-budget-editor-reset")).toBeDisabled();
  await page.getByTestId("page-ocr-unlimited").check();
  await expect(page.getByTestId("page-ocr-deadline")).toHaveValue("86400");
  await page.getByTestId("page-ocr-unlimited").uncheck();
  await expect(page.getByTestId("page-ocr-calls")).toHaveValue("2");
  await page.getByTestId("page-ocr-calls").fill("3");
  await page.getByTestId("pdf-quality-page-1").uncheck();
  await page.getByTestId("pdf-quality-page-2").check();
  expect((await startJob()).phase).toBe("completed");
  await expect.poll(() => posts.length).toBe(4);
  expect(posts[3].body.budget.max_wire_calls).toBe(3);
  await page.getByTestId("pdf-page-ocr-refresh").click();
  await budget.locator("summary").click();
  await budget.getByTestId("pdf-reprocess-budget-editor-reset").click();
  await expect(budget.getByTestId("pdf-reprocess-budget-editor-reset")).toBeDisabled();
  expect((await startJob()).phase).toBe("completed");
  await expect.poll(() => posts.length).toBe(5);
  expect(posts[4].body.budget).toBeUndefined();

  await page.getByTestId("pdf-page-ocr-refresh").click();
  await budget.locator("summary").click();
  await page.getByTestId("page-ocr-calls").fill("1");
  await page.getByTestId("pdf-reprocess-force").check();
  const paused = await startJob("pdf-page-reprocess-all");
  expect(paused.phase).toBe("completed_partial");
  expect(paused.coverage.successful).toBe(1);
  expect(paused.coverage.total).toBe(2);
  expect(posts[5].body.selection.mode).toBe("all_problems");
  await page.getByTestId("pdf-page-ocr-refresh").click();
  const resumed = await startJob("pdf-page-reprocess-failed");
  expect(posts[6].body.selection.prior_job_id).toBe(paused.job_id);
  expect(posts[6].body.selection.mode).toBe("failed");
  expect(resumed.phase).toBe("completed");
  expect(resumed.coverage.total).toBe(1);
  expect(resumed.coverage.successful).toBe(1);
  expect(posts.every(p => !("pages" in p.body))).toBe(true);
  await page.getByTestId("material-preview-close").click();
  await page.getByTestId("material-file-input").setInputFiles(fixture);
  await expect(page.getByTestId("upload-advanced")).toBeVisible({timeout: 30_000});
  await page.getByTestId("upload-advanced").locator("summary").click();
  await expect(page.getByTestId("upload-role").locator('option[value=""]')).toHaveText(/跟随所属资料组/);
  await expect(page.getByTestId("upload-role").locator('option[value="unspecified"]')).toHaveText(/单独设为未指定/);
  await expect(page.getByText("当前未加入资料组，学习用途为未指定。")).toBeVisible();
  await page.screenshot({path: path.join(stage, "sd01-preview-ocr.png")});
  expect(pageErrors).toEqual([]);
  const wires = (await (await request.get(`${process.env.S15_MODEL_ORIGIN}/md/requests`)).json()).requests
    .slice(modelStart).filter((row: any) => row.image_parts > 0);
  expect(wires).toHaveLength(4);
  fs.writeFileSync(path.join(stage, "sd01-preview-result.json"), JSON.stringify({
    posts: posts.map(row => ({selection: row.body.selection, pages: row.body.pages, budget: row.body.budget ?? null})),
    model_image_calls: wires.length,
    model_pages: wires.map((row: any) => row.visual_page ?? row.page ?? null),
    page_errors: pageErrors,
  }, null, 2) + "\n");
});
