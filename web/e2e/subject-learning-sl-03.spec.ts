import { expect, test, type APIRequestContext, type Page } from "@playwright/test";
import crypto from "node:crypto";
import fs from "node:fs";
import path from "node:path";
import {openDocumentRecognition} from "./helpers/subject-ui";

const stage = process.env.S15_EVIDENCE_DIR!;
const bootstrap = JSON.parse(fs.readFileSync(process.env.S15_BOOTSTRAP_FILE!, "utf8"));
const modelOrigin = `http://127.0.0.1:${bootstrap.model_port}`;
const allowed = new Set(
  [bootstrap.web_port, bootstrap.backend_port, bootstrap.model_port].map(port => `127.0.0.1:${port}`),
);
const API = "/api/v1";

function observe(page: Page): {errors: string[]; consoleErrors: string[]; external: string[]} {
  const errors: string[] = [];
  const consoleErrors: string[] = [];
  const external: string[] = [];
  page.on("pageerror", error => errors.push(error.message));
  page.on("console", message => {
    if (message.type() === "error") consoleErrors.push(message.text());
  });
  return {errors, consoleErrors, external};
}

async function guard(page: Page, observations: {external: string[]}): Promise<void> {
  await page.route("**/*", async route => {
    const url = new URL(route.request().url());
    if (["data:", "blob:"].includes(url.protocol) || allowed.has(url.host)) await route.continue();
    else {
      observations.external.push(url.origin);
      await route.abort();
    }
  });
}

async function createSubject(request: APIRequestContext): Promise<{id: string; base: string}> {
  const created = await request.post(`${API}/subjects`, {
    multipart: {name: `SL03 状态科目 ${Date.now().toString(36).slice(-5)}`, term: "2026秋", description: "SL-03 browser acceptance"},
  });
  expect(created.ok(), await created.text()).toBeTruthy();
  const id = (await created.json()).subject.id as string;
  return {id, base: `${API}/subjects/${encodeURIComponent(id)}`};
}

async function upload(request: APIRequestContext, base: string, name: string, text: string): Promise<any> {
  const revision = (await (await request.get(base)).json()).revision as string;
  const response = await request.post(`${base}/materials/upload`, {
    multipart: {
      files: {name, mimeType: "text/plain", buffer: Buffer.from(text, "utf8")},
      kind: "textbook",
      request_id: crypto.randomUUID(),
      expected_revision: revision,
    },
  });
  expect(response.status(), await response.text()).toBe(202);
  return response.json();
}

async function waitJob(request: APIRequestContext, base: string, jobId: string, statuses: string[], timeout = 180_000): Promise<any> {
  await expect.poll(async () => {
    const response = await request.get(`${base}/jobs/${encodeURIComponent(jobId)}`);
    if (!response.ok()) return "missing";
    return (await response.json()).job.status as string;
  }, {timeout}).toMatch(new RegExp(`^(${statuses.join("|")})$`));
  return (await (await request.get(`${base}/jobs/${encodeURIComponent(jobId)}`)).json()).job;
}

async function latestJob(request: APIRequestContext, base: string, kind: string): Promise<any | null> {
  const response = await request.get(`${base}/jobs?kind=${encodeURIComponent(kind)}&limit=50`);
  if (!response.ok()) return null;
  return (await response.json()).items?.[0] ?? null;
}

async function waitLatestKind(request: APIRequestContext, base: string, kind: string, predicate: (job: any) => boolean, timeout = 180_000): Promise<any> {
  await expect.poll(async () => {
    const job = await latestJob(request, base, kind);
    return job && predicate(job) ? "yes" : "no";
  }, {timeout}).toBe("yes");
  return (await latestJob(request, base, kind))!;
}

async function setLanguage(page: Page, language: "zh" | "en"): Promise<void> {
  await page.addInitScript(value => localStorage.setItem("deeptutor-language", value), language);
  await page.goto("/settings/appearance");
  const label = language === "zh" ? "中文" : "English";
  const button = page.getByRole("button", {name: label, exact: true}).first();
  if (await button.isVisible().catch(() => false)) await button.click();
  await expect(page.locator("html")).toHaveAttribute("lang", language);
  await page.waitForTimeout(300);
}

async function applyTheme(page: Page, theme: "light" | "dark" | "glass"): Promise<void> {
  await page.evaluate(value => {
    document.documentElement.classList.remove("dark", "theme-glass", "theme-snow");
    if (value === "dark") document.documentElement.classList.add("dark");
    if (value === "light") document.documentElement.classList.add("theme-snow");
    if (value === "glass") document.documentElement.classList.add("dark", "theme-glass");
  }, theme);
}

async function noOverflow(page: Page): Promise<boolean> {
  return page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth + 1);
}

function studyCallCount(requests: any[]): number {
  return requests.filter(row => row.pathname?.endsWith("/chat/completions") && Number(row.max_tokens) === 4096).length;
}

async function requestLog(request: APIRequestContext): Promise<any[]> {
  const response = await request.get(`${modelOrigin}/md/requests`);
  expect(response.ok(), await response.text()).toBeTruthy();
  return (await response.json()).requests || [];
}

for (const legacy of [false, true]) {
test(`SL-03 budget stop, explicit continuation and remaining-only calls (${legacy ? "legacy" : "upload"})`, async ({page, request}) => {
  test.setTimeout(360_000);
  const stage = path.join(process.env.S15_EVIDENCE_DIR!, legacy ? "legacy" : "upload");
  fs.mkdirSync(path.join(stage, "sl03"), {recursive: true});
  const observations = observe(page);
  await guard(page, observations);
  const initialStudyCalls = studyCallCount(await requestLog(request));
  const publicationReads: string[] = [];
  const materialListReads: string[] = [];
  page.on("request", request => {
    const url = new URL(request.url());
    if (request.method() === "GET" && /\/materials\/[^/]+\/publication$/.test(url.pathname)) publicationReads.push(url.pathname);
    if (request.method() === "GET" && url.pathname.endsWith("/materials")) materialListReads.push(url.search);
  });
  const subject = await createSubject(request);
  const uploaded = await upload(request, subject.base, "sl03-budget.txt", "seed\n");
  const materialId = uploaded.materials[0].material_id as string;
  await waitJob(request, subject.base, uploaded.job.job_id, ["completed"]);
  if (legacy) {
    // Exercise the real continue API with a missing upload-run projection.
    await page.route(`**/materials/${materialId}/pipeline`, route => route.fulfill({
      json: {material_id: materialId, pipeline: null},
    }));
  }
  const preview = await (await request.get(`${subject.base}/materials/${materialId}/text-preview?limit=100`)).json();
  const blocks = Array.from({length: 9}, (_, index) => ({
    id: null,
    text: `BUDGET UNIT ${index} ` + "bounded material ".repeat(280),
  }));
  const saved = await request.put(`${subject.base}/materials/${materialId}/text-revisions`, {
    data: {
      request_id: crypto.randomUUID(),
      expected_text_revision: preview.text_revision,
      expected_material_revision: uploaded.materials[0].revision,
      base_signature: preview.effective_text_signature,
      blocks,
    },
  });
  expect(saved.status(), await saved.text()).toBe(200);
  const status = await (await request.get(`${subject.base}/study-index/status`)).json();
  const build = await request.post(`${subject.base}/study-index/jobs`, {
    data: {
      request_id: crypto.randomUUID(),
      expected_revision: status.revision,
      material_ids: [materialId],
      mode: "build",
      budget: {
        max_wire_calls: 3,
        max_input_tokens: 4_000_000,
        max_output_tokens: 32_768,
        max_single_output: 4096,
        max_concurrency: 1,
      },
    },
  });
  expect(build.status(), await build.text()).toBe(202);
  const first = await waitJob(request, subject.base, (await build.json()).job.job_id, ["completed"]);
  expect(first.stop_reason?.code).toBe("budget_exhausted");
  expect(first.budget?.wire_calls).toBe(3);
  expect(studyCallCount(await requestLog(request)) - initialStudyCalls).toBe(3);

  await setLanguage(page, "zh");
  await page.setViewportSize({width: 1440, height: 1000});
  await page.goto(`/subjects/${encodeURIComponent(subject.id)}`);
  await expect(page.getByTestId("materials-workbench")).toBeVisible();
  await expect(page.getByRole("tab")).toHaveCount(5);
  const row = page.getByTestId("material-row").filter({hasText: "sl03-budget.txt"}).first();
  await expect(row).toBeVisible({timeout: 60_000});
  expect(publicationReads).toEqual([]);
  expect(materialListReads.some(query => new URLSearchParams(query).get("include_publications") === "true")).toBe(true);
  await row.getByTestId("material-pipeline-details").click();
  await expect(page.getByTestId("pipeline-status-dialog")).toBeVisible();
  await expect(page.getByTestId("processing-summary")).toBeVisible({timeout: 60_000});
  expect(publicationReads.length).toBeGreaterThan(0);
  await expect(page.getByTestId("processing-budget-exhausted")).toBeVisible();
  await expect(page.getByTestId("continue-processing")).toBeVisible();
  await page.screenshot({path: path.join(stage, "sl03", "sl03-budget-stopped.png"), fullPage: true});
  await page.getByTestId("continue-processing").click();
  await expect(page.getByTestId("continue-budget-advanced")).toBeVisible();
  await page.getByTestId("continue-budget-calls").fill("6");
  await page.getByTestId("continue-budget-output").fill("32768");
  await page.screenshot({path: path.join(stage, "sl03", "sl03-budget-continue-form.png"), fullPage: true});
  await page.getByTestId("continue-submit").click();

  const continued = await waitLatestKind(request, subject.base, "study_index", job => job.job_id !== first.job_id && job.status === "completed");
  expect(continued.coverage?.state).toBe("complete");
  expect(continued.budget?.wire_calls).toBe(6);
  expect(studyCallCount(await requestLog(request)) - initialStudyCalls).toBe(9);
  await page.waitForTimeout(3000);
  await expect(page.getByTestId("processing-actual")).toContainText(/已知实际/);
  await expect(page.getByTestId("processing-estimate")).toContainText(/输入 [0-9]/);
  await expect(page.getByTestId("processing-reserved")).toContainText(/已预留/);
  await expect(page.getByTestId("processing-reused")).toContainText(/已复用/);

  // Read-only fault injection: an upstream attempt without usage must remain
  // unknown rather than becoming a fabricated zero or a complete total.
  const jobsPattern = `**${subject.base}/jobs?*kind=study_index*`;
  await page.route(jobsPattern, async route => {
    const response = await route.fetch();
    const body = await response.json();
    body.items = body.items.map((job: any) => job.job_id === continued.job_id ? {
      ...job,
      budget: {...job.budget, actual_input_tokens: null, actual_output_tokens: null,
        actual_usage_complete: false, unknown_usage_attempts: 1},
    } : job);
    await route.fulfill({response, json: body});
  });
  await page.getByTestId("pipeline-refresh").click();
  await expect(page.getByTestId("processing-unknown-usage")).toBeVisible();
  await expect(page.getByTestId("processing-actual")).toContainText("—");
  await page.screenshot({path: path.join(stage, "sl03", "sl03-unknown-usage.png"), fullPage: true});
  await page.unroute(jobsPattern);

  for (const theme of ["light", "dark", "glass"] as const) {
    await applyTheme(page, theme);
    await expect.poll(() => noOverflow(page)).toBe(true);
    await page.screenshot({path: path.join(stage, "sl03", `sl03-budget-${theme}-1440.png`), fullPage: true});
  }
  await page.setViewportSize({width: 390, height: 844});
  await expect.poll(() => noOverflow(page)).toBe(true);
  await page.screenshot({path: path.join(stage, "sl03", "sl03-budget-mobile.png"), fullPage: true});

  await setLanguage(page, "en");
  await page.setViewportSize({width: 1440, height: 1000});
  await page.goto(`/subjects/${encodeURIComponent(subject.id)}`);
  const englishRow = page.getByTestId("material-row").filter({hasText: "sl03-budget.txt"}).first();
  await expect(englishRow).toBeVisible({timeout: 60_000});
  await englishRow.getByTestId("material-pipeline-details").click();
  await expect(page.getByTestId("processing-summary")).toContainText("Processing and budget");
  await expect(page.getByTestId("processing-estimate")).toContainText("Estimate");
  await page.screenshot({path: path.join(stage, "sl03", "sl03-budget-en.png"), fullPage: true});
  await page.getByTestId("pipeline-close").click();

  expect(observations.errors).toEqual([]);
  expect(observations.consoleErrors).toEqual([]);
  expect(observations.external).toEqual([]);
});
}

test("SL-03 save success, index update failure and retry update without re-adopting text", async ({page, request}) => {
  test.setTimeout(360_000);
  fs.mkdirSync(path.join(stage, "sl03"), {recursive: true});
  const observations = observe(page);
  await guard(page, observations);
  const subject = await createSubject(request);
  const uploaded = await upload(request, subject.base, "sl03-update.txt", "ORIGINAL UPDATE TEXT\n\nSECOND LINE\n");
  const materialId = uploaded.materials[0].material_id as string;
  await waitJob(request, subject.base, uploaded.job.job_id, ["completed"]);
  const previewBefore = await (await request.get(`${subject.base}/materials/${materialId}/text-preview?limit=100`)).json();

  await setLanguage(page, "zh");
  await page.goto(`/subjects/${encodeURIComponent(subject.id)}`);
  const row = page.getByTestId("material-row").filter({hasText: "sl03-update.txt"}).first();
  await expect(row).toBeVisible({timeout: 60_000});
  await row.getByTestId("preview-material").click();
  await expect(page.getByTestId("material-preview")).toBeVisible();
  await page.getByTestId("edit-material-text").click();
  const editor = page.getByTestId("material-text-editor");
  await expect(editor).toBeVisible();
  const block = page.getByTestId("text-editor-block").first();
  await block.fill("SAVED UPDATE TEXT: index must fail but text stays current");

  await request.post(`${modelOrigin}/control/embedding-fail`, {data: {times: 80}});
  await page.getByTestId("save-material-text-update").click();
  await expect(editor).toBeHidden({timeout: 60_000});
  const afterSave = await (await request.get(`${subject.base}/materials/${materialId}/text-preview?limit=100`)).json();
  expect(afterSave.text_revision).not.toBe(previewBefore.text_revision);
  expect(afterSave.blocks[0].text).toContain("SAVED UPDATE TEXT");

  const failed = await waitLatestKind(request, subject.base, "retrieval_index", job => job.status === "failed");
  expect(failed.error?.code).toBeTruthy();
  await request.post(`${modelOrigin}/control/embedding-fail`, {data: {times: 0}});
  await page.reload();
  await expect(page.getByTestId("materials-workbench")).toBeVisible();
  await expect(page.getByTestId("material-task-summary")).toBeVisible({timeout: 60_000});
  await expect(page.getByTestId("index-job-status").filter({hasText: "失败"}).first()).toBeVisible();
  await page.screenshot({path: path.join(stage, "sl03", "sl03-update-failed.png"), fullPage: true});
  await page.getByTestId("retry-job").first().click();
  const retried = await waitLatestKind(
    request,
    subject.base,
    "retrieval_index",
    job => job.job_id !== failed.job_id && job.job_id !== uploaded.job.job_id && job.status === "completed",
  );
  expect(retried.budget.wire_calls).toBeGreaterThan(0);
  expect(retried.budget.actual_output_tokens).toBeNull();
  const afterRetry = await (await request.get(`${subject.base}/materials/${materialId}/text-preview?limit=100`)).json();
  expect(afterRetry.text_revision).toBe(afterSave.text_revision);
  expect(afterRetry.blocks[0].text).toContain("SAVED UPDATE TEXT");

  await page.reload();
  await row.getByTestId("preview-material").click();
  await expect(page.getByTestId("material-preview")).toContainText("SAVED UPDATE TEXT");
  await page.screenshot({path: path.join(stage, "sl03", "sl03-save-update-retry.png"), fullPage: true});
  expect(observations.errors).toEqual([]);
  expect(observations.consoleErrors).toEqual([]);
  expect(observations.external).toEqual([]);
});

test("SL-03 failed budget job read is visible and retry recovers", async ({page, request}) => {
  test.setTimeout(180_000);
  const subject = await createSubject(request);
  const uploaded = await upload(request, subject.base, "sl03-read-failure.txt", "Synthetic budget read failure fixture.");
  await waitJob(request, subject.base, uploaded.job.job_id, ["completed"]);
  const pattern = `**${subject.base}/jobs?*kind=study_index*`;
  let fail = true;
  await page.route(pattern, route => fail
    ? route.fulfill({status: 503, json: {detail: "injected budget read failure"}})
    : route.continue());
  await setLanguage(page, "en");
  await page.goto(`/subjects/${encodeURIComponent(subject.id)}`);
  await page.getByTestId("material-pipeline-details").first().click();
  await expect(page.getByTestId("pipeline-load-error")).toBeVisible();
  await expect(page.getByTestId("pipeline-current-task")).toBeHidden();
  fail = false;
  await page.getByTestId("pipeline-refresh").click();
  await expect(page.getByTestId("pipeline-load-error")).toBeHidden();
  await expect(page.getByTestId("pipeline-current-task")).toBeVisible();
  await page.screenshot({path: path.join(stage, "sl03-budget-read-recovered.png"), fullPage: true});
});

test("SL-03 saved text with failed update dispatch becomes retry-only without a dirty draft", async ({page, request}) => {
  test.setTimeout(180_000);
  const subject = await createSubject(request);
  const uploaded = await upload(request, subject.base, "sl03-dispatch-failure.txt", "Original synthetic dispatch failure text.");
  const materialId = uploaded.materials[0].material_id;
  await waitJob(request, subject.base, uploaded.job.job_id, ["completed"]);
  // Preserve the real text save; project only its failed dispatch result, so
  // this specifically exercises the synchronous follow-up failure UI branch.
  await page.route(`**${subject.base}/materials/${materialId}/text-revisions`, async route => {
    if (route.request().method() !== "PUT") return route.continue();
    const response = await route.fetch();
    expect(response.ok()).toBeTruthy();
    const body = await response.json();
    await route.fulfill({response, json: {...body, update_status: "failed", update: {
      intent_id: "upd_browser_projection", material_id: materialId, text_revision: body.text_revision,
      kind: "retrieval_index", status: "failed", job_id: null, job_status: null,
      error_code: "update_dispatch_failed", retryable: true, attempts: 1,
      revision: "urev_browser_projection", updated_at: new Date().toISOString(),
    }}});
  });
  await setLanguage(page, "en");
  await page.goto(`/subjects/${encodeURIComponent(subject.id)}`);
  await page.getByTestId("preview-material").first().click();
  await page.getByTestId("edit-material-text").click();
  await page.getByTestId("text-editor-block").first().fill("SAVED SYNCHRONOUS DISPATCH FAILURE TEXT");
  await page.getByTestId("save-material-text-update").click();
  await expect(page.getByTestId("text-update-failed")).toBeVisible();
  await expect(page.getByTestId("retry-material-text-update")).toBeEnabled();
  await expect(page.getByTestId("text-editor-block").first()).toBeDisabled();
  await expect(page.getByTestId("text-editor-dirty")).toBeHidden();
  await expect(page.getByTestId("save-material-text-update")).toBeDisabled();
  const saved = await (await request.get(`${subject.base}/materials/${materialId}/text-preview?limit=100`)).json();
  expect(saved.blocks[0].text).toBe("SAVED SYNCHRONOUS DISPATCH FAILURE TEXT");
  await page.screenshot({path: path.join(stage, "sl03-saved-dispatch-failed-readonly.png"), fullPage: true});
});

test("SL-03 explicit adopt and update queues indexing for the adopted revision", async ({page, request}) => {
  test.setTimeout(240_000);
  const observations = observe(page);
  await guard(page, observations);
  const subject = await createSubject(request);
  const revision = (await (await request.get(subject.base)).json()).revision;
  const uploaded = await request.post(`${subject.base}/materials/upload`, {multipart: {
    files: {name: "sl03-adopt.pdf", mimeType: "application/pdf", buffer: fs.readFileSync(path.join(__dirname, "fixtures/document-recognition.pdf"))},
    kind: "textbook", request_id: crypto.randomUUID(), expected_revision: revision,
  }});
  expect(uploaded.status(), await uploaded.text()).toBe(202);
  const uploadBody = await uploaded.json();
  const materialId = uploadBody.materials[0].material_id;
  await waitJob(request, subject.base, uploadBody.job.job_id, ["completed"]);
  const capabilities = await (await request.get(`${subject.base}/document-capabilities`)).json();
  const engine = capabilities.options.find((option: any) => option.option_id === "text_only");
  expect(engine.available).toBe(true);
  const before = await (await request.get(`${subject.base}/materials/${materialId}/document-status`)).json();
  const parsed = await request.post(`${subject.base}/materials/${materialId}/document-parse-jobs`, {data: {
    request_id: crypto.randomUUID(), expected_material_revision: before.material_revision,
    expected_effective_text_signature: before.effective_text_signature, engine_request: engine.request,
    scope: "all", pages: [], force: false, allow_fallback: false, max_pages: 200,
  }});
  expect(parsed.status(), await parsed.text()).toBe(202);
  await waitJob(request, subject.base, (await parsed.json()).job.job_id, ["completed"]);
  await setLanguage(page, "en");
  await page.goto(`/subjects/${encodeURIComponent(subject.id)}`);
  await openDocumentRecognition(page.getByTestId("material-row").filter({hasText: "sl03-adopt.pdf"}).first());
  const panel = page.getByTestId("document-recognition-panel");
  await panel.getByTestId("document-candidate-list").getByRole("button").first().click();
  const ack = panel.getByTestId("document-review-ack");
  if (await ack.isVisible()) await ack.check();
  const adoptedResponse = page.waitForResponse(response => response.request().method() === "POST" && response.url().endsWith("/adopt"));
  await panel.getByTestId("document-adopt-update").click();
  const response = await adoptedResponse;
  expect(response.ok(), await response.text()).toBeTruthy();
  const adopted = await response.json();
  expect(adopted.adopted).toBe(true);
  expect(adopted.update_status).toBe("queued");
  expect(adopted.update.job_id).toBeTruthy();
  await expect(panel.getByTestId("document-adoption-result")).toContainText(/scheduled/i);
  const indexed = await waitJob(request, subject.base, adopted.update.job_id, ["completed"]);
  expect(indexed.source_set.some((source: any) => source.material_id === materialId)).toBe(true);
  const current = await (await request.get(`${subject.base}/materials/${materialId}/text-preview?limit=100`)).json();
  expect(current.text_revision).toBe(adopted.update.text_revision);
  await page.screenshot({path: path.join(stage, "sl03-adopt-update.png"), fullPage: true});
  expect(observations.errors).toEqual([]);
  expect(observations.consoleErrors).toEqual([]);
  expect(observations.external).toEqual([]);
});
