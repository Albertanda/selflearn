import { expect, test } from "@playwright/test";
import { createHash } from "node:crypto";
import fs from "node:fs";
import path from "node:path";

const stage = process.env.S15_EVIDENCE_DIR!;
const bootstrap = JSON.parse(fs.readFileSync(process.env.S15_BOOTSTRAP_FILE!, "utf8"));
const fixture = path.join(__dirname, "fixtures", "pde-fix2-quality.pdf");

function writeQualityCache(sourceRoot: string, bytes: Buffer): void {
  const sourceHash = createHash("sha256").update(bytes).digest("hex").slice(0, 16);
  // Use the current parser identity in the disposable copy. DOC-R1 correctly
  // prefers exact signatures; changing directory mtime is no longer selection.
  expect(fs.realpathSync(sourceRoot)).toBe(path.join(fs.realpathSync(bootstrap.run_root), "src"));
  expect(path.basename(bootstrap.run_root)).toMatch(/^selflearn-s15-/);
  const parent = path.join(sourceRoot, "data", "parse_cache", sourceHash.slice(0, 2), sourceHash);
  const candidates = fs.readdirSync(parent).filter(name => {
    const manifest = path.join(parent, name, "manifest.json");
    return fs.existsSync(manifest) && JSON.parse(fs.readFileSync(manifest, "utf8")).engine === "text_only";
  });
  expect(candidates).toHaveLength(1);
  const signature = candidates[0];
  const directory = path.join(parent, signature);
  fs.rmSync(directory, {recursive: true, force: true});
  fs.mkdirSync(directory, {recursive: true});
  const longGood = "GOOD PAGE ORIGINAL" + " G".repeat(3500);
  const blocks = [
    {type: "text", text: "BAD PAGE ORIGINAL", page_idx: 0},
    {type: "text", text: longGood, page_idx: 1},
  ];
  const pages = [
    {page: 1, page_idx: 0, chars: 16, replacement_count: 4, replacement_ratio: 0.25,
      status: "needs_review", reason: "replacement_characters", strategy: "pdf-page-quality-v1"},
    {page: 2, page_idx: 1, chars: longGood.length, replacement_count: 0, replacement_ratio: 0,
      status: "complete", reason: "", strategy: "pdf-page-quality-v1"},
  ];
  fs.writeFileSync(path.join(directory, "quality_content_list.json"), JSON.stringify(blocks), "utf8");
  fs.writeFileSync(path.join(directory, "quality.md"), "BAD PAGE ORIGINAL\n\n" + longGood, "utf8");
  fs.writeFileSync(path.join(directory, "quality_page_quality.json"), JSON.stringify({pages}), "utf8");
  fs.writeFileSync(path.join(directory, "manifest.json"), JSON.stringify({
    engine: "text_only", signature, source_hash: sourceHash,
    source_name: "pde-fix2-quality.pdf",
  }), "utf8");
}

test("SUB-FIX2 PDF quality gate, explicit page OCR, coverage scopes and authorization", async ({page, request}) => {
  test.setTimeout(600_000);
  const pageErrors: string[] = [];
  const consoleErrors: string[] = [];
  const external: string[] = [];
  const allowed = new Set(
    [bootstrap.web_port, bootstrap.backend_port, bootstrap.model_port].map(port => `127.0.0.1:${port}`),
  );
  page.on("pageerror", error => pageErrors.push(error.message));
  page.on("console", message => {
    if (message.type() === "error") consoleErrors.push(message.text());
  });
  await page.route("**/*", async route => {
    const url = new URL(route.request().url());
    if (["data:", "blob:"].includes(url.protocol) || allowed.has(url.host)) await route.continue();
    else {
      external.push(url.origin);
      await route.abort();
    }
  });
  await page.context().routeWebSocket(/.*/, socket => {
    if (allowed.has(new URL(socket.url()).host)) socket.connectToServer();
    else {
      external.push(new URL(socket.url()).origin);
      socket.close();
    }
  });

  const created = await request.post("/api/v1/subjects", {
    multipart: {name: "SUB-FIX2 浏览器科目", term: "2026秋", description: "pdf quality and coverage"},
  });
  expect(created.ok()).toBeTruthy();
  const subjectId = (await created.json()).subject.id as string;
  const base = `/api/v1/subjects/${encodeURIComponent(subjectId)}`;
  const catalog = await (await request.get(base)).json();
  const bytes = fs.readFileSync(fixture);
  const uploaded = await request.post(`${base}/materials/upload`, {
    multipart: {
      files: {name: "pde-fix2-quality.pdf", mimeType: "application/pdf", buffer: bytes},
      kind: "textbook",
      request_id: crypto.randomUUID(),
      expected_revision: catalog.revision,
    },
  });
  expect(uploaded.ok()).toBeTruthy();
  const material = (await uploaded.json()).materials[0];
  // Let the upload's retrieval pass finish before replacing its temporary
  // exact-signature cache with the synthetic quality artifact.
  await expect.poll(async () => {
    const jobs = await (await request.get(`${base}/jobs?kind=retrieval_index&limit=20`)).json();
    const item = jobs.items.find((job: any) => job.source_set.some((source: any) => source.material_id === material.material_id));
    return item?.status ?? "none";
  }, {timeout: 120_000}).toMatch(/completed|failed/);
  writeQualityCache(bootstrap.source_root, bytes);
  await page.waitForTimeout(300);

  await page.goto("/settings/appearance");
  await page.getByRole("button", {name: "中文", exact: true}).first().click();
  await expect(page.locator("html")).toHaveAttribute("lang", "zh");
  await page.waitForTimeout(800);
  await page.goto(`/subjects/${encodeURIComponent(subjectId)}`);
  await expect(page.getByTestId("materials-workbench")).toBeVisible({timeout: 60_000});
  const row = page.getByTestId("material-row").filter({hasText: "pde-fix2-quality.pdf"}).first();
  await row.getByTestId("preview-material").click();
  const quality = page.getByTestId("pdf-quality-panel");
  await expect(quality).toBeVisible({timeout: 60_000});
  await expect(quality).toContainText("PDF 页面质量");
  await expect(page.getByTestId("pdf-quality-page-1")).toBeChecked();
  await page.screenshot({path: path.join(stage, "fix2-pdf-quality.png"), fullPage: true});

  await page.getByTestId("pdf-page-ocr-submit").click();
  await expect(page.getByTestId("pdf-page-ocr-status")).toBeVisible({timeout: 30_000});
  let pageJob: any = null;
  await expect.poll(async () => {
    const jobs = await (await request.get(`${base}/jobs?kind=page_reprocess&limit=10`)).json();
    pageJob = jobs.items.find((item: any) => item.source_set.some((source: any) => source.material_id === material.material_id));
    return pageJob?.status ?? "none";
  }, {timeout: 180_000}).toBe("completed");
  await page.getByRole("button", {name: "刷新任务/预览"}).click();
  await expect(page.getByTestId("material-preview")).toContainText("PDE-FIX-OCR-Q1", {timeout: 60_000});
  await expect(page.getByTestId("material-preview")).toContainText("需核对");
  await page.getByTestId("material-preview-close").click();
  await expect(page.getByTestId("material-preview")).toHaveCount(0);

  async function buildAndWait(previousId?: string, alreadyOpen = false): Promise<any> {
    const statusBefore = await (await request.get(`${base}/study-index/status`)).json();
    if (!alreadyOpen) await page.getByTestId("open-study-build").click();
    await expect(page.getByTestId("study-build-dialog")).toBeVisible();
    await page.getByTestId("build-study-index").click();
    let latest: any = null;
    await expect.poll(async () => {
      const status = await (await request.get(`${base}/study-index/status`)).json();
      latest = status.latest_job;
      if (!latest) return "none";
      if (latest.job_id === previousId) return "old";
      return latest.status;
    }, {timeout: 300_000}).toMatch(/completed|failed/);
    expect(statusBefore).toBeTruthy();
    return latest;
  }

  await page.getByTestId("subject-tab-study").click();
  await expect(page).toHaveURL(/tab=study$/);
  await expect(page.getByTestId("study-index-panel")).toBeVisible({timeout: 60_000});
  const first = await buildAndWait();
  expect(first.status).toBe("completed");
  expect(first.coverage.state).toBe("partial");
  expect(first.coverage.windows_planned).toBe(1);
  const firstStatus = await (await request.get(`${base}/study-index/status`)).json();
  expect(firstStatus.current_coverage.summary.total).toBeGreaterThanOrEqual(1);
  expect(firstStatus.historical_coverage.summary.total).toBe(0);
  await expect(page.getByTestId("study-coverage-scopes")).toContainText("本次任务");
  await expect(page.getByTestId("study-coverage-scopes")).toContainText("当前有效材料覆盖");
  await expect(page.getByTestId("study-coverage-scopes")).toContainText("历史记录");
  await page.screenshot({path: path.join(stage, "fix2-coverage-scopes.png"), fullPage: true});

  await page.getByTestId("open-study-build").click();
  await page.getByTestId("study-build-dialog").getByTestId("study-quality-authorization").getByRole("checkbox").check();
  const second = await buildAndWait(first.job_id, true);
  expect(second.status).toBe("completed");
  expect(second.coverage.state).toBe("partial");
  expect(second.coverage.windows_planned).toBeGreaterThanOrEqual(2);

  fs.writeFileSync(path.join(stage, "fix2-browser-result.json"), JSON.stringify({
    subject_id: subjectId,
    material_id: material.material_id,
    first_job: first.job_id,
    second_job: second.job_id,
    first_windows: first.coverage.windows_planned,
    second_windows: second.coverage.windows_planned,
    quality_gate_visible: true,
    page_ocr_completed: pageJob?.status,
    quality_reauthorized: true,
    current_coverage_total: firstStatus.current_coverage.summary.total,
    historical_coverage_total: firstStatus.historical_coverage.summary.total,
    external_requests: external,
    page_errors: pageErrors,
    console_errors: consoleErrors,
  }, null, 2) + "\n", "utf8");
  expect(external).toEqual([]);
  expect(pageErrors).toEqual([]);
  expect(consoleErrors).toEqual([]);
});
