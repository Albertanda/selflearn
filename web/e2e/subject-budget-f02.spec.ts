import { expect, test } from "@playwright/test";
import crypto from "node:crypto";
import fs from "node:fs";
import path from "node:path";
import {buildRetrieval} from "./helpers/manual-index";

const stage = process.env.S15_EVIDENCE_DIR!;
const screenshots = path.join(stage, "screenshots");
fs.mkdirSync(screenshots, { recursive: true });
const bootstrap = JSON.parse(fs.readFileSync(process.env.S15_BOOTSTRAP_FILE!, "utf8"));

async function setLanguage(page: any, language: "zh" | "en" = "zh"): Promise<void> {
  await page.addInitScript((value: string) => localStorage.setItem("deeptutor-language", value), language);
  await page.goto("/settings/appearance");
  const button = page.getByRole("button", { name: language === "zh" ? "中文" : "English", exact: true }).first();
  if (await button.isVisible().catch(() => false)) await button.click();
  await expect(page.locator("html")).toHaveAttribute("lang", language);
}

async function createSubject(request: any, name: string) {
  const created = await request.post("/api/v1/subjects", {
    multipart: { name, term: "2026秋" },
  });
  expect(created.ok(), await created.text()).toBeTruthy();
  const subjectId = (await created.json()).subject.id as string;
  return { subjectId, base: `/api/v1/subjects/${encodeURIComponent(subjectId)}` };
}

async function uploadAndWait(request: any, base: string, name: string, text: string) {
  const revision = (await (await request.get(base)).json()).revision;
  const uploaded = await request.post(`${base}/materials/upload`, { multipart: {
    files: { name, mimeType: "text/plain", buffer: Buffer.from(text, "utf8") },
    kind: "textbook", request_id: crypto.randomUUID(), expected_revision: revision,
  }});
  expect(uploaded.status(), await uploaded.text()).toBe(202);
  const body = await uploaded.json();
  const jobId = body.job.job_id;
  await expect.poll(async () => {
    const response = await request.get(`${base}/jobs/${encodeURIComponent(jobId)}`);
    return response.ok() ? (await response.json()).job.status : "missing";
  }, { timeout: 120_000 }).toMatch(/^(completed|failed)$/);
  return body.materials[0];
}

async function cancelIfActive(request: any, base: string, job: any) {
  if (!job?.job_id) return;
  for (let attempt = 0; attempt < 4; attempt += 1) {
    const current = await (await request.get(`${base}/jobs/${encodeURIComponent(job.job_id)}`)).json();
    if (["completed", "failed", "cancelled", "interrupted"].includes(current.job.status)) return;
    const response = await request.post(`${base}/jobs/${encodeURIComponent(job.job_id)}/cancel`, { data: {
      request_id: crypto.randomUUID(),
      expected_revision: current.job.revision,
    }});
    if ([200, 202].includes(response.status())) {
      await expect.poll(async () => {
        const next = await (await request.get(`${base}/jobs/${encodeURIComponent(job.job_id)}`)).json();
        return next.job.status;
      }, { timeout: 30_000 }).toMatch(/^(cancelled|completed|failed|interrupted)$/);
      return;
    }
    if (response.status() !== 409) {
      expect(response.status(), await response.text()).toBe(202);
    }
  }
}

test("F02 subject budget defaults persist, finite/unlimited POSTs freeze correctly, subjects stay isolated", async ({ page, request }) => {
  test.setTimeout(300_000);
  const pageErrors: string[] = [];
  const consoleErrors: string[] = [];
  page.on("pageerror", error => pageErrors.push(error.message));
  page.on("console", message => {
    if (message.type() === "error") consoleErrors.push(message.text());
  });
  const allowed = new Set(
    [bootstrap.web_port, bootstrap.backend_port, bootstrap.model_port].map(port => `127.0.0.1:${port}`),
  );
  await page.route("**/*", async route => {
    const url = new URL(route.request().url());
    if (["data:", "blob:"].includes(url.protocol) || allowed.has(url.host)) await route.continue();
    else await route.abort();
  });

  const subject = await createSubject(request, "F02 预算界面");
  await uploadAndWait(request, subject.base, "f02-budget.txt", [
    "知识点：预算测试",
    "例1 保留预算证据。",
    "知识点：批次测试",
    "例2 保留批次证据。",
    "知识点：继续测试",
    "例3 保留继续证据。",
  ].join("\n\n"));
  const other = await createSubject(request, "F02 预算隔离");

  await setLanguage(page);
  await page.setViewportSize({ width: 1440, height: 900 });
  await page.goto(`/subjects/${encodeURIComponent(subject.subjectId)}?tab=study`);
  await expect(page.getByTestId("study-index-panel")).toBeVisible({ timeout: 60_000 });
  await page.getByTestId("open-budget-settings").click();
  const dialog = page.getByTestId("budget-settings-dialog");
  await expect(dialog).toBeVisible({ timeout: 30_000 });
  await page.getByTestId("default-learning-calls").fill("7");
  await page.getByTestId("default-learning-single-output").fill("2048");
  await page.getByTestId("budget-settings-save").click();
  await expect(page.getByTestId("budget-settings-notice")).toContainText("已保存", { timeout: 30_000 });
  await page.getByTestId("budget-settings-close").click();
  await expect(dialog).toHaveCount(0);

  await page.getByTestId("open-budget-settings").click();
  await expect(page.getByTestId("budget-settings-dialog")).toBeVisible();
  await expect(page.getByTestId("default-learning-calls")).toHaveValue("7");
  await expect(page.getByTestId("default-learning-single-output")).toHaveValue("2048");
  await expect(page.getByTestId("default-retrieval-calls")).toHaveValue("256");
  await page.screenshot({ path: path.join(screenshots, "f02-budget-settings-1440.png") });
  await page.getByTestId("budget-settings-close").click();

  await page.getByTestId("open-study-build").click();
  const buildDialog = page.getByTestId("study-build-dialog");
  await expect(buildDialog).toBeVisible({ timeout: 30_000 });
  await page.getByTestId("study-select-all").click();
  await page.getByTestId("study-budget-advanced").locator("summary").click();
  await expect(page.getByTestId("study-max-calls")).toHaveValue("7");
  await page.getByTestId("study-max-calls").fill("9");
  await page.getByTestId("study-single-output").fill("3000");
  const finiteRequest = page.waitForRequest(request => request.method() === "POST" && request.url().includes("/study-index/jobs"));
  const finiteResponse = page.waitForResponse(response => response.request().method() === "POST" && response.url().includes("/study-index/jobs"));
  await page.getByTestId("build-study-index").click();
  const finiteBody = JSON.parse((await finiteRequest).postData() || "{}");
  expect(finiteBody.budget.mode).toBe("limited");
  expect(finiteBody.budget.max_wire_calls).toBe(9);
  expect(finiteBody.budget.max_output_tokens).toBe(524288);
  expect(finiteBody.budget.max_single_output).toBe(3000);
  expect(finiteBody.budget.deadline_seconds).toBe(86400);
  const finiteJob = (await (await finiteResponse).json()).job;
  await cancelIfActive(request, subject.base, finiteJob);
  await expect(buildDialog).toHaveCount(0);

  await page.getByTestId("open-study-build").click();
  await expect(page.getByTestId("study-build-dialog")).toBeVisible();
  await page.getByTestId("study-budget-advanced").locator("summary").click();
  await page.getByTestId("study-unlimited").check();
  await expect(page.getByTestId("study-max-calls")).toHaveCount(0);
  const unlimitedRequest = page.waitForRequest(request => request.method() === "POST" && request.url().includes("/study-index/jobs"));
  const unlimitedResponse = page.waitForResponse(response => response.request().method() === "POST" && response.url().includes("/study-index/jobs"));
  await page.getByTestId("build-study-index").click();
  const unlimitedBody = JSON.parse((await unlimitedRequest).postData() || "{}");
  expect(unlimitedBody.budget.mode).toBe("unlimited");
  expect(unlimitedBody.budget.max_wire_calls).toBeNull();
  expect(unlimitedBody.budget.max_input_tokens).toBeNull();
  expect(unlimitedBody.budget.max_output_tokens).toBeNull();
  expect(unlimitedBody.budget.deadline_at).toBeNull();
  const unlimitedJob = (await (await unlimitedResponse).json()).job;
  await cancelIfActive(request, subject.base, unlimitedJob);

  // Another subject keeps the 128/8M/524288 default and the saved values did
  // not enable automatic extraction.
  await page.goto(`/subjects/${encodeURIComponent(other.subjectId)}?tab=study`);
  await expect(page.getByTestId("study-index-panel")).toBeVisible({ timeout: 60_000 });
  await page.getByTestId("open-budget-settings").click();
  await expect(page.getByTestId("default-learning-calls")).toHaveValue("128");
  await expect(page.getByTestId("default-learning-input")).toHaveValue("8000000");
  await expect(page.getByTestId("default-learning-output")).toHaveValue("524288");
  await expect(page.getByTestId("default-learning-single-output")).toHaveValue("4096");
  await expect(page.getByTestId("default-learning-concurrency")).toHaveValue("2");
  await page.screenshot({ path: path.join(screenshots, "f02-budget-other-subject.png") });
  const policy = await (await request.get(`${other.base}/learning/processing-policy`)).json();
  expect(policy.policy.auto_extract).toBe(false);

  await page.setViewportSize({ width: 390, height: 844 });
  await page.getByTestId("budget-settings-close").click();
  await page.getByTestId("open-budget-settings").click();
  await expect(page.getByTestId("budget-settings-dialog")).toBeVisible();
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth + 1)).toBe(true);
  await page.screenshot({ path: path.join(screenshots, "f02-budget-settings-390.png") });
  await page.getByTestId("budget-settings-close").click();

  fs.writeFileSync(path.join(stage, "f02-defaults-result.json"), JSON.stringify({
    subject_id: subject.subjectId,
    other_subject_id: other.subjectId,
    saved_learning: { calls: 7, single_output: 2048 },
    finite_post: finiteBody.budget,
    unlimited_post: unlimitedBody.budget,
    other_defaults: {
      calls: 128, input: 8_000_000, output: 524_288, single: 4096, concurrency: 2,
    },
    auto_extract_enabled: policy.policy.auto_extract,
    page_errors: pageErrors,
    console_errors: consoleErrors.filter(line => !/favicon|ResizeObserver/i.test(line)),
    screenshots,
  }, null, 2) + "\n");
  expect(pageErrors, pageErrors.join("\n")).toEqual([]);
  expect(consoleErrors.filter(line => !/favicon|ResizeObserver/i.test(line))).toEqual([]);
});

test("F02 unlimited remaining and unknown actual usage stay explicit", async ({ page, request }) => {
  test.setTimeout(180_000);
  const subject = await createSubject(request, "F02 无上限摘要");
  const material = await uploadAndWait(request, subject.base, "f02-unlimited-summary.txt", "知识点：无上限摘要\n\n例1 保留未知用量。");
  await buildRetrieval(request, subject.base, [material.material_id]);
  const jobs = await (await request.get(`${subject.base}/jobs?kind=retrieval_index&limit=20`)).json();
  const baseJob = jobs.items.find((row: any) => row.source_set.some((source: any) => source.material_id === material.material_id));
  expect(baseJob).toBeTruthy();
  const budget = {
    status: "completed",
    budget: {
      version: 2, mode: "unlimited", max_wire_calls: null, max_input_tokens: null,
      max_output_tokens: null, max_single_output: 4096, max_concurrency: 2, deadline_at: null,
    },
    attempt_count: 3, wire_calls: 3, active_concurrency: 0,
    reserved_input_tokens: 120, reserved_output_tokens: 60,
    estimated_input_tokens: 120, estimated_output_tokens: null,
    estimate_source: "reserved_input_bound",
    actual_input_tokens: null, actual_output_tokens: null, actual_reasoning_tokens: null,
    actual_usage_complete: false, unknown_usage_attempts: 1, cache_reused: 0,
    remaining: {wire_calls: null, input_tokens: null, output_tokens: null, concurrency: 2},
    stop_reason: null,
  };
  const synthetic = {
    ...baseJob,
    kind: "study_index",
    status: "completed",
    phase: "completed",
    target_material_ids: [material.material_id],
    budget,
  };
  await page.route(`**${subject.base}/jobs?*kind=study_index*`, async route => {
    const response = await route.fetch();
    const body = await response.json();
    body.items = [synthetic];
    await route.fulfill({response, json: body});
  });

  await setLanguage(page);
  await page.setViewportSize({ width: 1280, height: 900 });
  await page.goto(`/subjects/${encodeURIComponent(subject.subjectId)}?tab=materials`);
  const row = page.getByTestId("material-row").filter({ hasText: "f02-unlimited-summary.txt" }).first();
  await expect(row).toBeVisible({ timeout: 60_000 });
  await row.getByTestId("material-pipeline-details").click();
  await expect(page.getByTestId("processing-summary")).toBeVisible({ timeout: 30_000 });
  await expect(page.getByTestId("processing-remaining")).toContainText("无累计限制");
  await expect(page.getByTestId("processing-unknown-usage")).toBeVisible();
  await expect(page.getByTestId("processing-actual")).toContainText("—");
  await page.screenshot({ path: path.join(screenshots, "f02-unlimited-summary.png") });
  fs.writeFileSync(path.join(stage, "f02-unlimited-summary-result.json"), JSON.stringify({
    unlimited_remaining: "无累计限制",
    unknown_usage_visible: true,
    actual_unknown: true,
    screenshot: path.join(screenshots, "f02-unlimited-summary.png"),
  }, null, 2) + "\n");
});

test("F02 unlimited single output, concurrency and optional deadline remain editable and persist", async ({ page, request }) => {
  test.setTimeout(240_000);
  const subject = await createSubject(request, "F02 无上限可选参数");
  await uploadAndWait(request, subject.base, "f02-unlimited-options.txt", "知识点：预算设置\n\n例1 保留参数。");
  await setLanguage(page);
  await page.goto(`/subjects/${encodeURIComponent(subject.subjectId)}?tab=study`);
  await page.getByTestId("open-budget-settings").click();
  await page.getByTestId("default-learning-unlimited").check();
  await page.getByTestId("default-learning-single-output").fill("1536");
  await page.getByTestId("default-learning-concurrency").fill("3");
  await page.getByTestId("default-learning-deadline").fill("3600");
  await page.getByTestId("budget-settings-save").click();
  await expect(page.getByTestId("budget-settings-notice")).toContainText("已保存");
  await page.getByTestId("budget-settings-close").click();
  await page.getByTestId("open-budget-settings").click();
  await expect(page.getByTestId("default-learning-unlimited")).toBeChecked();
  await expect(page.getByTestId("default-learning-single-output")).toHaveValue("1536");
  await expect(page.getByTestId("default-learning-concurrency")).toHaveValue("3");
  await expect(page.getByTestId("default-learning-deadline")).toHaveValue("3600");
  await page.getByTestId("budget-settings-close").click();
  await page.getByTestId("open-study-build").click();
  await page.getByTestId("study-budget-advanced").locator("summary").click();
  await expect(page.getByTestId("study-unlimited")).toBeChecked();
  await expect(page.getByTestId("study-single-output")).toHaveValue("1536");
  await expect(page.getByTestId("study-concurrency")).toHaveValue("3");
  await expect(page.getByTestId("study-deadline")).toHaveValue("3600");
  await page.getByTestId("study-select-all").click();
  const submitted = page.waitForRequest(req => req.method() === "POST" && req.url().includes("/study-index/jobs"));
  const response = page.waitForResponse(res => res.request().method() === "POST" && res.url().includes("/study-index/jobs"));
  await page.getByTestId("build-study-index").click();
  const budget = JSON.parse((await submitted).postData() || "{}").budget;
  expect(budget).toEqual({version: 2, mode: "unlimited", max_wire_calls: null, max_input_tokens: null, max_output_tokens: null,
    max_single_output: 1536, max_concurrency: 3, deadline_seconds: 3600});
  const created = await response;
  expect(created.status(), await created.text()).toBe(202);
  await cancelIfActive(request, subject.base, (await created.json()).job);
  fs.writeFileSync(path.join(stage, "f02-unlimited-options-result.json"), JSON.stringify({budget, verified: true}, null, 2));
});
