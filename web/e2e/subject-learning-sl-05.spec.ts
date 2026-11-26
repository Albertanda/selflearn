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
  const created = await request.post(`${API}/subjects`, {multipart: {name: `SL05 科目 ${Date.now().toString(36).slice(-5)}`, term: "2026秋"}});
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

async function createNode(request: APIRequestContext, base: string, title: string) {
  const tree = await (await request.get(`${base}/learning/course`)).json();
  const created = await request.post(`${base}/learning/course/commands`, {data: {
    request_id: crypto.randomUUID(), expected_revision: tree.revision,
    commands: [{action: "create", parent_id: null, title, node_kind: "chapter"}],
  }});
  expect(created.status(), await created.text()).toBe(200);
  return (await created.json()).nodes.find((row: any) => row.title === title).id as string;
}

async function bind(request: APIRequestContext, base: string, materialId: string, nodeId: string) {
  const current = await (await request.get(`${base}/learning/material-semantics`)).json();
  const response = await request.post(`${base}/learning/material-semantics/commands`, {data: {
    request_id: crypto.randomUUID(), expected_revision: current.revision,
    commands: [{action: "set_bindings", material_id: materialId, bindings: [{course_node_id: nodeId, source_scope: {kind: "whole"}}]}],
  }});
  expect(response.status(), await response.text()).toBe(200);
}

async function canonical(request: APIRequestContext, base: string, materialId: string, revision: string) {
  const preview = await (await request.get(`${base}/materials/${materialId}/text-preview?limit=100`)).json();
  const blocks = ["知识点：边界条件", "知识点：初始条件", "例1 求方程的解。", "（续）并说明边界条件。", "例2 求另一个方程的解。", "必考", "不考"].map(text => ({id: null, text}));
  const saved = await request.put(`${base}/materials/${materialId}/text-revisions`, {data: {
    request_id: crypto.randomUUID(), expected_text_revision: preview.text_revision,
    expected_material_revision: revision, base_signature: preview.effective_text_signature, blocks,
  }});
  expect(saved.status(), await saved.text()).toBe(200);
  const status = await (await request.get(`${base}/study-index/status`)).json();
  const build = await request.post(`${base}/study-index/jobs`, {data: {
    request_id: crypto.randomUUID(), expected_revision: status.revision, material_ids: [materialId], mode: "build",
    budget: {max_wire_calls: 20, max_input_tokens: 2_000_000, max_output_tokens: 65_536, max_single_output: 4096, max_concurrency: 1},
  }});
  expect(build.status(), await build.text()).toBe(202);
  const job = await waitJob(request, base, (await build.json()).job.job_id);
  expect(job.status, JSON.stringify(job)).toBe("completed");
  await expect.poll(async () => (await (await request.get(`${base}/learning/concepts`)).json()).count, {timeout: 60_000}).toBeGreaterThanOrEqual(2);
}

async function noOverflow(page: Page) {
  return page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth + 1);
}

test("SL-05 canonical study, review, old wrongbook link and responsive English", async ({page, request}) => {
  test.setTimeout(420_000);
  const stage = path.join(process.env.S15_EVIDENCE_DIR!, "browser", "sl05");
  fs.mkdirSync(stage, {recursive: true});
  const observations = observe(page);
  await guard(page, observations.external);
  await setLanguage(page, "zh");
  const subject = await createSubject(request);
  const uploaded = await upload(request, subject.base, "规范内容.txt", "seed\n");
  await waitJob(request, subject.base, uploaded.job.job_id);
  const materialId = uploaded.materials[0].material_id as string;
  await canonical(request, subject.base, materialId, uploaded.materials[0].revision);
  const node = await createNode(request, subject.base, "第一章");
  await bind(request, subject.base, materialId, node);
  const qs = await (await request.get(`${subject.base}/learning/questions`)).json();
  const questionId = qs.questions[0].id as string;

  await page.setViewportSize({width: 1440, height: 1000});
  await page.goto(`/subjects/${encodeURIComponent(subject.id)}?tab=study&course=${node}`);
  await expect(page.getByTestId("subject-shell")).toBeVisible();
  await expect(page.getByTestId("canonical-study-panel")).toBeVisible({timeout: 60_000});
  await expect(page.getByTestId("canonical-concept-row")).toHaveCount(2);
  await expect(page.getByTestId("subject-tabs").getByRole("tab")).toHaveCount(5);
  await page.screenshot({path: path.join(stage, "sl05-concepts.png"), fullPage: false});

  // Merge is explicit and undoable.
  await page.getByTestId("canonical-concept-row").filter({hasText: "边界条件"}).click();
  await expect(page.getByTestId("canonical-source-mention").first()).toBeVisible();
  await page.getByTestId("canonical-merge-open").click();
  await page.getByTestId("canonical-merge-dialog").getByText("初始条件").click();
  await page.getByTestId("canonical-merge-confirm").click();
  await expect(page.getByTestId("canonical-notice")).toContainText(/合并/);
  await expect(page.getByTestId("canonical-concept-row")).toHaveCount(1);
  await page.getByTestId("canonical-undo-operation").click();
  await expect(page.getByTestId("canonical-concept-row")).toHaveCount(2);

  // Split and undo.
  await page.getByTestId("canonical-concept-row").filter({hasText: "边界条件"}).click();
  await page.getByTestId("canonical-split-open").click();
  await page.getByTestId("canonical-split-dialog").locator("input").nth(0).fill("边界甲");
  await page.getByTestId("canonical-split-dialog").locator("input").nth(1).fill("边界乙");
  await page.getByTestId("canonical-split-confirm").click();
  await expect(page.getByTestId("canonical-notice")).toContainText(/拆分/);
  await page.getByTestId("canonical-undo-operation").click();

  // Complete question viewer and source link.
  await page.getByTestId("canonical-tab-questions").focus();
  await page.keyboard.press("Enter");
  await page.getByTestId("canonical-tab-questions").click();
  await expect(page.getByTestId("canonical-question-row")).toHaveCount(2);
  await page.getByTestId("canonical-question-row").first().click();
  await expect(page.getByTestId("canonical-question-viewer")).toBeVisible();
  await expect(page.getByTestId("canonical-answer-null")).toBeVisible();
  await expect(page.getByTestId("canonical-question-viewer").getByRole("link").first()).toBeVisible();
  await page.screenshot({path: path.join(stage, "sl05-question.png"), fullPage: false});

  // Batch preview freezes high-risk defaults.
  await page.getByTestId("canonical-tab-relations").click();
  await expect(page.getByTestId("canonical-relation").first()).toBeVisible();
  await page.getByTestId("canonical-review-open").click();
  await expect(page.getByTestId("canonical-review-dialog")).toBeVisible();
  expect(await page.locator('[data-testid="canonical-review-item"] input:disabled').count()).toBeGreaterThan(0);
  await expect(page.getByTestId("canonical-allow-high-risk")).not.toBeChecked();
  await page.screenshot({path: path.join(stage, "sl05-review.png"), fullPage: false});
  await page.getByTestId("canonical-review-confirm").click();
  await expect(page.getByTestId("canonical-review-dialog")).toContainText(/已处理.*项审核/);
  await page.getByTestId("canonical-review-close").click();
  await expect(page.getByTestId("canonical-review-dialog")).toBeHidden();
  await expect(page.getByTestId("canonical-review-undo")).toBeVisible();
  await page.getByTestId("canonical-review-undo").click();

  // Old wrongbook link resolves through the canonical question and keeps filters.
  const added = await request.post(`${subject.base}/study-index/questions/${encodeURIComponent(questionId)}/wrong-entry`, {data: {
    request_id: crypto.randomUUID(), expected_revision: "qlinks_none", note: "", student_answer: "",
  }});
  expect(added.status(), await added.text()).toBe(201);
  await page.goto(`/subjects/${encodeURIComponent(subject.id)}?tab=wrong`);
  await expect(page.getByTestId("open-wrong-question-link").first()).toBeVisible({timeout: 30_000});
  await page.getByTestId("open-wrong-question-link").first().click();
  await expect(page.getByTestId("wrong-question-panel")).toBeVisible();
  await page.getByTestId("wrong-question-chapter").selectOption(node);
  await page.getByTestId("wrong-question-view-original").click();
  await expect(page.getByTestId("canonical-question-viewer")).toBeVisible();
  const popupPromise = page.context().waitForEvent("page");
  await page.getByTestId("canonical-question-viewer").getByRole("link", {name: /打开来源/}).first().click();
  const popup = await popupPromise;
  await popup.waitForURL(/materials/, {timeout: 20_000});
  await popup.close();
  await page.getByTestId("wrong-question-back").click();
  await expect(page.getByTestId("wrong-question-chapter")).toHaveValue(node);
  await expect(page.getByTestId("wrong-question-select")).not.toHaveValue("");
  await page.screenshot({path: path.join(stage, "sl05-wrongbook.png"), fullPage: false});

  await page.setViewportSize({width: 390, height: 844});
  await page.reload();
  await expect(page.getByTestId("subject-shell")).toBeVisible();
  expect(await noOverflow(page)).toBeTruthy();
  await page.screenshot({path: path.join(stage, "sl05-mobile.png"), fullPage: false});
  await page.evaluate(() => document.documentElement.classList.add("dark"));
  await page.screenshot({path: path.join(stage, "sl05-mobile-dark.png"), fullPage: false});

  await setLanguage(page, "en");
  await page.goto(`/subjects/${encodeURIComponent(subject.id)}?tab=study&course=${node}`);
  await expect(page.getByTestId("subject-tabs")).toContainText("Materials");
  await expect(page.getByTestId("canonical-study-panel")).toBeVisible({timeout: 60_000});
  expect(await noOverflow(page)).toBeTruthy();
  await page.screenshot({path: path.join(stage, "sl05-english.png"), fullPage: false});

  expect(observations.errors, observations.errors.join("\n")).toEqual([]);
  expect(observations.consoleErrors, observations.consoleErrors.join("\n")).toEqual([]);
  expect(observations.external).toEqual([]);
});
