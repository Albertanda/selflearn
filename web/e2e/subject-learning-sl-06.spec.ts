import { expect, test, type APIRequestContext, type Page } from "@playwright/test";
import crypto from "node:crypto";
import fs from "node:fs";
import path from "node:path";

const API = "/api/v1";

function observe(page: Page) {
  const errors: string[] = [];
  const consoleErrors: string[] = [];
  const external: string[] = [];
  page.on("pageerror", error => errors.push(error.message));
  page.on("console", message => { if (message.type() === "error") consoleErrors.push(message.text()); });
  return {errors, consoleErrors, external};
}

async function guard(page: Page, external: string[]) {
  const bootstrap = JSON.parse(fs.readFileSync(process.env.S15_BOOTSTRAP_FILE!, "utf8"));
  const allowed = new Set([bootstrap.web_port, bootstrap.backend_port, bootstrap.model_port].map(port => `127.0.0.1:${port}`));
  await page.route("**/*", async route => {
    const url = new URL(route.request().url());
    if (["data:", "blob:"].includes(url.protocol) || allowed.has(url.host)) await route.continue();
    else { external.push(url.origin); await route.abort(); }
  });
}

async function setLanguage(page: Page, language: "zh" | "en") {
  await page.addInitScript(value => localStorage.setItem("deeptutor-language", value), language);
  await page.goto("/settings/appearance");
  const button = page.getByRole("button", {name: language === "zh" ? "中文" : "English", exact: true}).first();
  if (await button.isVisible().catch(() => false)) await button.click();
  await expect(page.locator("html")).toHaveAttribute("lang", language);
}

async function createSubject(request: APIRequestContext) {
  const created = await request.post(`${API}/subjects`, {multipart: {name: `SL06 检索 ${Date.now().toString(36).slice(-5)}`, term: "2026秋"}});
  expect(created.ok(), await created.text()).toBeTruthy();
  const id = (await created.json()).subject.id as string;
  return {id, base: `${API}/subjects/${encodeURIComponent(id)}`};
}

async function upload(request: APIRequestContext, base: string, name: string, text: string) {
  const revision = (await (await request.get(base)).json()).revision as string;
  const response = await request.post(`${base}/materials/upload`, {multipart: {
    files: {name, mimeType: "text/plain", buffer: Buffer.from(text, "utf8")},
    kind: "textbook", request_id: crypto.randomUUID(), expected_revision: revision,
  }});
  expect(response.status(), await response.text()).toBe(202);
  return response.json();
}

async function waitJob(request: APIRequestContext, base: string, jobId: string, timeout = 180_000) {
  await expect.poll(async () => {
    const response = await request.get(`${base}/jobs/${encodeURIComponent(jobId)}`);
    return response.ok() ? (await response.json()).job.status : "missing";
  }, {timeout}).toMatch(/^(completed|failed)$/);
  return (await (await request.get(`${base}/jobs/${encodeURIComponent(jobId)}`)).json()).job;
}

async function chooseSubject(page: Page, name: string): Promise<void> {
  const trigger = page.locator('button[title="Subject context"], button[title="科目上下文"]');
  await trigger.scrollIntoViewIfNeeded();
  await trigger.click();
  const menu = trigger.locator("xpath=../div[contains(@class,'overflow-y-auto')]");
  await expect(menu).toBeVisible();
  const item = menu.getByRole("button", {name, exact: true});
  await item.scrollIntoViewIfNeeded();
  await item.click();
  await expect(trigger).toContainText(name);
}

async function sendMessage(page: Page, text: string): Promise<void> {
  const input = page.getByRole("textbox", {name: /How can I help you today\?|Type a message|今天想了解|输入消息/}).last();
  await expect(input).toBeVisible();
  await input.fill(text);
  await input.press("Enter");
}

async function noOverflow(page: Page) {
  return page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth + 1);
}

test("SL-06 whole-subject search, filters, source return and responsive English", async ({page, request}) => {
  test.setTimeout(420_000);
  const stage = path.join(process.env.S15_EVIDENCE_DIR!, "browser", "sl06");
  fs.mkdirSync(stage, {recursive: true});
  const observations = observe(page);
  await guard(page, observations.external);
  await setLanguage(page, "zh");
  const subject = await createSubject(request);
  const subjectRecord = await (await request.get(subject.base)).json();
  const actualSubjectName = String(subjectRecord.subject.name);
  const marker = `E2E-A-ONLY-sl06${Date.now().toString(36)}`;
  const uploaded = await upload(request, subject.base, "全科检索样例.txt", [
    `${marker} 边界条件与初始条件必须分开说明。`,
    "Example 1 (Chapter 1): 求解一维热方程并保留边界条件。",
    "Example 1 (Chapter 2): 同一个题号在另一章表示不同题目。",
    "代码示例：def solve(x): return x <= 10。",
    "2026 考试范围：边界条件必考；2025 考过熵，2026 不再考。",
  ].join("\n"));
  const job = await waitJob(request, subject.base, uploaded.job.job_id);
  expect(job.status, JSON.stringify(job)).toBe("completed");

  const queryResponse = await request.post(`${subject.base}/learning/query`, {data: {
    schema_version: 1,
    query: {
      query: marker,
      filters: {course_node_ids: [], material_ids: [], kinds: [], roles: [], years: [], terms: []},
      mode: "factual", limit: 10, cursor: null,
    },
  }});
  expect(queryResponse.status(), await queryResponse.text()).toBe(200);
  const queryPayload = await queryResponse.json();
  expect(queryPayload.query_result.results.length).toBeGreaterThan(0);

  await page.setViewportSize({width: 1440, height: 1000});
  await page.goto(`/subjects/${encodeURIComponent(subject.id)}?tab=study`);
  await expect(page.getByTestId("subject-shell")).toBeVisible();
  await expect(page.getByTestId("subject-tabs").getByRole("tab")).toHaveCount(5);
  await expect(page.getByTestId("subject-search")).toBeVisible({timeout: 30_000});
  await process.stdout.write(`SL06_SEARCH_URL=${page.url()}\n`);

  await page.getByTestId("subject-search-input").fill(marker);
  await page.getByTestId("subject-search-submit").click();
  await expect(page.getByTestId("subject-search-result").first()).toBeVisible({timeout: 30_000});
  await expect(page.getByTestId("subject-search-result").first()).toContainText(marker);
  await expect(page.getByTestId("subject-search-summary")).toContainText(/条结果|results/);
  await expect(page.getByTestId("subject-search-scope")).toBeVisible();
  if (queryPayload.query_result.degraded_reasons.includes("vector_unavailable")) {
    await expect(page.getByTestId("subject-search-degraded")).toContainText(/语义|Semantic/);
  }
  await page.screenshot({path: path.join(stage, "sl06-search.png"), fullPage: false});

  // Source returns to the same query/filter state through the existing preview.
  const citation = queryPayload.query_result.results[0].citations[0];
  await page.getByTestId("subject-search-source").first().click();
  const cited = page.getByTestId("subject-search-source-dialog").locator('[data-cited="true"]');
  await expect(cited).toHaveAttribute("data-block-id", citation.block_id);
  await expect(cited).toContainText(citation.quote);
  await expect(page.getByTestId("subject-search-source-dialog")).toBeVisible({timeout: 20_000});
  await expect(page.getByTestId("subject-search-source-dialog")).toContainText(/全科检索样例|边界条件/);
  await page.screenshot({path: path.join(stage, "sl06-source.png"), fullPage: false});
  await page.getByTestId("material-preview-close").click();
  await expect(page.getByTestId("subject-search-source-dialog")).toBeHidden();
  await expect(page.getByTestId("subject-search-input")).toHaveValue(marker);
  await expect(page.getByTestId("subject-search-result").first()).toBeVisible();

  // An older response must not repopulate results after the filter changes.
  const queryRoute = `**/subjects/${encodeURIComponent(subject.id)}/learning/query`;
  await page.route(queryRoute, async route => {
    await new Promise(resolve => setTimeout(resolve, 1000));
    await route.continue();
  });
  const pendingQuery = page.waitForResponse(response => response.url().includes("/learning/query"));
  const issuedQuery = page.waitForRequest(request => request.url().includes("/learning/query"));
  await page.getByTestId("subject-search-submit").click();
  await issuedQuery;
  await page.getByTestId("subject-search-risk").check();
  expect((await pendingQuery).ok()).toBeTruthy();
  await page.waitForTimeout(200);
  await expect(page.getByTestId("subject-search-result")).toHaveCount(0);
  await page.unroute(queryRoute);
  await page.getByTestId("subject-search-risk").uncheck();

  // An explicit filter clears stale results until a new search is run.
  await page.getByTestId("subject-search-kind").selectOption("textbook");
  await expect(page.getByTestId("subject-search")).toContainText(/范围或筛选已更改/);
  await page.getByTestId("subject-search-submit").click();
  await expect(page.getByTestId("subject-search-result").first()).toBeVisible({timeout: 30_000});
  await expect(page.getByTestId("subject-search-summary")).toContainText(/已应用范围筛选/);
  await page.screenshot({path: path.join(stage, "sl06-filtered.png"), fullPage: false});

  // Concept, exact and exam queries all use the same subject service.
  const bootstrap = JSON.parse(fs.readFileSync(process.env.S15_BOOTSTRAP_FILE!, "utf8"));
  const modelOrigin = `http://127.0.0.1:${bootstrap.model_port}`;
  expect((await request.post(`${modelOrigin}/control/embedding-fail`, {data: {times: 80}})).ok()).toBeTruthy();
  await page.getByTestId("subject-search-input").fill("边界条件 初始条件 区别");
  const conceptResponse = page.waitForResponse(response => response.url().includes("/learning/query"));
  await page.getByTestId("subject-search-submit").click();
  const conceptPage = await (await conceptResponse).json();
  expect((await request.post(`${modelOrigin}/control/embedding-fail`, {data: {times: 0}})).ok()).toBeTruthy();
  expect(conceptPage.query_result.degraded_reasons).toContain("vector_unavailable");
  await expect(page.getByTestId("subject-search-result").first()).toBeVisible({timeout: 30_000});
  await expect(page.getByTestId("subject-search-degraded")).toContainText(/语义|Semantic/);
  await page.getByTestId("subject-search-input").fill("Example 1 Chapter 1");
  await page.getByTestId("subject-search-submit").click();
  await expect(page.getByTestId("subject-search-result").first()).toBeVisible({timeout: 30_000});
  await page.getByTestId("subject-search-input").fill("2026 考试范围 边界条件 必考");
  await page.getByTestId("subject-search-submit").click();
  await expect(page.getByTestId("subject-search-result").first()).toBeVisible({timeout: 30_000});
  await expect(page.getByTestId("subject-search-summary")).toContainText(/考试证据|Exam evidence/);
  await page.screenshot({path: path.join(stage, "sl06-exam.png"), fullPage: false});

  // Risk browsing is explicit and is not silently mixed into the default mode.
  await page.getByTestId("subject-search-risk").check();
  await expect(page.getByTestId("subject-search-risk-notice")).toBeVisible();
  await expect(page.getByTestId("subject-search")).toContainText(/范围或筛选已更改/);
  await page.getByTestId("subject-search-submit").click();
  await expect(page.getByTestId("subject-search-result").first()).toBeVisible({timeout: 30_000});
  await page.getByTestId("subject-search-risk").uncheck();

  // Empty result remains an explicit insufficiency, not a wider fallback.
  await page.getByTestId("subject-search-kind").selectOption("ppt");
  await page.getByTestId("subject-search-input").fill("zzzzzz-sl06-no-such-evidence");
  await page.getByTestId("subject-search-submit").click();
  await expect(page.getByTestId("subject-search-empty")).toBeVisible({timeout: 30_000});
  await expect(page.getByTestId("subject-search-empty")).toContainText(/没有找到|No current source/);
  await page.screenshot({path: path.join(stage, "sl06-empty.png"), fullPage: false});
  await page.getByTestId("subject-search-kind").selectOption("");

  await page.setViewportSize({width: 390, height: 844});
  await page.reload();
  await expect(page.getByTestId("subject-search")).toBeVisible({timeout: 30_000});
  await page.getByTestId("subject-search").scrollIntoViewIfNeeded();
  expect(await noOverflow(page)).toBeTruthy();
  await page.screenshot({path: path.join(stage, "sl06-mobile.png"), fullPage: false});
  await page.evaluate(() => document.documentElement.classList.add("dark"));
  await page.screenshot({path: path.join(stage, "sl06-mobile-dark.png"), fullPage: false});

  await page.setViewportSize({width: 1440, height: 1000});
  await setLanguage(page, "en");
  await page.goto(`/subjects/${encodeURIComponent(subject.id)}?tab=study`);
  await expect(page.getByTestId("subject-tabs")).toContainText("Materials");
  await expect(page.getByTestId("subject-search")).toBeVisible({timeout: 30_000});
  await page.getByTestId("subject-search-input").fill(marker);
  await page.getByTestId("subject-search-submit").click();
  await expect(page.getByTestId("subject-search-result").first()).toContainText(marker, {timeout: 30_000});
  expect(await noOverflow(page)).toBeTruthy();
  await page.getByTestId("subject-search").scrollIntoViewIfNeeded();
  await page.screenshot({path: path.join(stage, "sl06-english.png"), fullPage: false});

  // The same subject query feeds chat; the synthetic model grounds its answer
  // in the shared fixture without a separate per-library lookup.
  await page.goto("/home");
  await chooseSubject(page, actualSubjectName);
  await sendMessage(page, `What does ${marker} 边界条件 say in this subject?`);
  await expect(page.getByText(`GROUNDED:${marker}`, {exact: false}).last()).toBeVisible({timeout: 90_000});
  await page.screenshot({path: path.join(stage, "sl06-chat.png"), fullPage: false});

  expect(observations.errors, observations.errors.join("\n")).toEqual([]);
  expect(observations.consoleErrors, observations.consoleErrors.join("\n")).toEqual([]);
  expect(observations.external).toEqual([]);
});
