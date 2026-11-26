import { expect, test, type APIRequestContext, type Page } from "@playwright/test";
import {randomUUID} from "node:crypto";
import fs from "node:fs";
import path from "node:path";

const stage = process.env.S15_EVIDENCE_DIR!;
const bootstrap = JSON.parse(fs.readFileSync(process.env.S15_BOOTSTRAP_FILE!, "utf8"));
const allowedHosts = new Set(
  [bootstrap.web_port, bootstrap.backend_port, bootstrap.model_port].map(port => `127.0.0.1:${port}`),
);

const TEXTBOOK = [
  "知识点：条件概率",
  "",
  "例1 WORK-Q1 设 P(B)>0，计算 $\\int_0^1 x^2\\,dx$ 并求 P(A|B)。",
  "",
  "答案：$\\frac{1}{3}$",
  "",
  "解析：先计算积分，再使用条件概率定义。",
  "",
  "知识点：大数定律",
  "",
  "例2 WORK-Q2 证明样本均值依概率收敛。",
  "",
  "答案：由切比雪夫不等式可得。",
].join("\n\n");

const LECTURE = [
  "知识点：条件概率",
  "老师：条件概率这个知识点必考。",
  "老师：先算积分，再代入条件概率公式。",
  "这个知识点很重要，大家一定要重视起来。",
  "老师：例3 WORK-LECTURE-Q 求 P(A|B)。",
].join("\n\n");

function observe(page: Page): { errors: string[]; consoleErrors: string[]; external: string[] } {
  const errors: string[] = [];
  const consoleErrors: string[] = [];
  const external: string[] = [];
  page.on("pageerror", error => errors.push(error.message));
  page.on("console", message => {
    if (message.type() === "error") consoleErrors.push(message.text());
  });
  return {errors, consoleErrors, external};
}

async function guard(page: Page, external: string[]): Promise<void> {
  await page.route("**/*", async route => {
    const url = new URL(route.request().url());
    if (["data:", "blob:"].includes(url.protocol) || allowedHosts.has(url.host)) await route.continue();
    else {
      external.push(url.origin);
      await route.abort();
    }
  });
  await page.context().routeWebSocket(/.*/, socket => {
    if (allowedHosts.has(new URL(socket.url()).host)) socket.connectToServer();
    else {
      external.push(new URL(socket.url()).origin);
      socket.close();
    }
  });
}

async function createSubject(request: APIRequestContext, name: string): Promise<string> {
  const created = await request.post("/api/v1/subjects", {
    multipart: {name, term: "2026秋", description: "UI-3 isolated synthetic fixture"},
  });
  expect(created.ok()).toBeTruthy();
  return (await created.json()).subject.id as string;
}

async function uploadText(request: APIRequestContext, base: string, name: string, body: string): Promise<any> {
  const catalog = await (await request.get(base)).json();
  const uploaded = await request.post(`${base}/materials/upload`, {
    multipart: {
      files: {name, mimeType: "text/plain", buffer: Buffer.from(body, "utf8")},
      kind: "textbook",
      request_id: crypto.randomUUID(),
      expected_revision: catalog.revision,
    },
  });
  expect(uploaded.ok()).toBeTruthy();
  return (await uploaded.json()).materials[0];
}

async function waitJob(request: APIRequestContext, base: string, jobId: string, timeout = 300_000): Promise<any> {
  const started = Date.now();
  while (Date.now() - started < timeout) {
    const response = await request.get(`${base}/jobs/${encodeURIComponent(jobId)}`);
    expect(response.ok()).toBeTruthy();
    const job = (await response.json()).job;
    if (["completed", "failed", "cancelled", "interrupted"].includes(job.status)) return job;
    await new Promise(resolve => setTimeout(resolve, 700));
  }
  throw new Error(`job ${jobId} did not finish`);
}

async function buildStudy(request: APIRequestContext, base: string, materialIds: string[], allowQualityReview = false): Promise<any> {
  const status = await (await request.get(`${base}/study-index/status`)).json();
  const created = await request.post(`${base}/study-index/jobs`, {
    data: {
      request_id: crypto.randomUUID(),
      expected_revision: status.revision,
      material_ids: materialIds,
      mode: "build",
      allow_quality_review: allowQualityReview,
    },
  });
  expect(created.status()).toBe(202);
  const job = await waitJob(request, base, (await created.json()).job.job_id);
  expect(job.status).toBe("completed");
  return job;
}

async function ensureChinese(page: Page): Promise<void> {
  await page.goto("/settings/appearance");
  const chinese = page.getByRole("button", {name: "中文", exact: true}).first();
  if (await chinese.isVisible().catch(() => false)) await chinese.click();
  await expect(page.locator("html")).toHaveAttribute("lang", "zh");
  await page.waitForTimeout(500);
}

async function openLegacyStudyResults(page: Page): Promise<void> {
  // The current result request determines the initial folded legacy view.
  // Wait for it before clicking, otherwise its completion replaces the node.
  await expect(page.getByTestId("canonical-study-panel")).toBeVisible({timeout: 60_000});
  const legacy = page.getByTestId("legacy-study-results");
  await expect(legacy).toBeVisible({timeout: 60_000});
  await expect(async () => {
    if ((await legacy.getAttribute("open")) === null) await legacy.locator("summary").click();
    await expect(legacy).toHaveAttribute("open", "", {timeout: 1000});
  }).toPass({timeout: 10_000, intervals: [100, 250, 500]});
}

test("UI-3 build dialog opens without writes, submits the original request once and resumes the same job", async ({page, request}) => {
  test.setTimeout(600_000);
  const seen = observe(page);
  await guard(page, seen.external);
  const subjectId = await createSubject(request, "UI-3 构建弹层");
  const base = `/api/v1/subjects/${encodeURIComponent(subjectId)}`;
  await uploadText(request, base, "ui3-build.txt", TEXTBOOK);
  await ensureChinese(page);
  await page.goto(`/subjects/${encodeURIComponent(subjectId)}?tab=study`);
  await expect(page.getByTestId("study-index-panel")).toBeVisible({timeout: 60_000});
  await expect(page.getByTestId("study-api-counts")).toContainText("知识点");
  await page.waitForTimeout(600);

  const writes: string[] = [];
  page.on("request", event => {
    if (!["GET", "HEAD", "OPTIONS"].includes(event.method())) writes.push(`${event.method()} ${new URL(event.url()).pathname}`);
  });

  await page.getByTestId("open-study-build").click();
  await expect(page.getByTestId("study-build-dialog")).toBeVisible();
  await expect(page.getByTestId("study-build-form")).toBeVisible();
  await expect(page.getByTestId("study-material-checkbox")).toHaveCount(1);
  await expect(page.getByTestId("study-quality-authorization").getByRole("checkbox")).not.toBeChecked();
  await page.screenshot({path: path.join(stage, "ui3-build-dialog-open.png"), fullPage: true});
  await page.keyboard.press("Escape");
  await expect(page.getByTestId("study-build-dialog")).toHaveCount(0);
  await page.waitForTimeout(600);
  expect(writes).toEqual([]);

  await page.getByTestId("open-study-build").click();
  await expect(page.getByTestId("study-build-dialog")).toBeVisible();
  const requestPromise = page.waitForRequest(event => event.method() === "POST" && event.url().endsWith("/study-index/jobs"));
  await page.getByTestId("build-study-index").click();
  const buildRequest = await requestPromise;
  const body = buildRequest.postDataJSON();
  expect(body.material_ids).toHaveLength(1);
  expect(body.expected_revision).toBe("none");
  expect(body.allow_quality_review).toBe(false);
  expect(body.mode).toBe("build");
  await expect(page.getByTestId("study-build-dialog")).toHaveCount(0);

  await expect.poll(async () => {
    const status = await (await request.get(`${base}/study-index/status`)).json();
    return status.published ? "published" : (status.latest_job?.status ?? "none");
  }, {timeout: 300_000}).toBe("published");
  await expect(page.getByTestId("study-task-summary")).toBeVisible({timeout: 60_000});
  await expect(page.getByTestId("study-latest-status")).toContainText("已完成", {timeout: 60_000});
  await expect(page.getByTestId("study-coverage-scopes")).toContainText("本次任务");
  await expect(page.getByTestId("study-coverage-scopes")).toContainText("当前有效材料覆盖");
  expect(writes.filter(row => row.endsWith("/study-index/jobs"))).toHaveLength(1);
  await page.screenshot({path: path.join(stage, "ui3-build-complete.png"), fullPage: true});

  // UI-only boundary: a mocked terminal status exposes the partial/budget state
  // without pretending a new backend job succeeded. The retry request itself is
  // still sent through the real client method and captured.
  const actual = await (await request.get(`${base}/study-index/status`)).json();
  const mockedJob = {
    ...actual.latest_job,
    status: "failed",
    can_retry: true,
    error: {code: "budget_exhausted", message: "SYNTHETIC BUDGET EXHAUSTED", retryable: true},
    stop_reason: {code: "budget_exhausted", action: "reduce_scope", message: "SYNTHETIC BUDGET EXHAUSTED"},
    coverage: {...actual.latest_job.coverage, state: "partial"},
  };
  await page.route(`**/api/v1/subjects/${encodeURIComponent(subjectId)}/study-index/status`, async route => {
    await route.fulfill({
      status: 200,
      contentType: "application/json",
      body: JSON.stringify({...actual, latest_job: mockedJob}),
    });
  });
  await page.reload();
  await expect(page.getByTestId("study-budget-exhausted")).toBeVisible({timeout: 60_000});
  await expect(page.getByTestId("retry-partial-study")).toBeVisible();
  const retryPromise = page.waitForRequest(event => event.method() === "POST" && event.url().includes(`/jobs/${mockedJob.job_id}/retry`));
  await page.getByTestId("retry-partial-study").click();
  const retryRequest = await retryPromise;
  expect(retryRequest.postDataJSON().expected_revision).toBe(mockedJob.revision);
  fs.writeFileSync(path.join(stage, "ui3-build-result.json"), JSON.stringify({
    open_close_writes: 0,
    build_submissions: 1,
    build_request: body,
    retry_method: "same durable job",
    partial_boundary: "UI-only mocked status; retry request captured",
    external_requests: seen.external,
    page_errors: seen.errors,
    console_errors: seen.consoleErrors,
  }, null, 2));
  expect(seen.external).toEqual([]);
  expect(seen.errors).toEqual([]);
  expect(seen.consoleErrors).toEqual([]);
});

test("UI-3 results browse concepts/questions, render math, expose stale sources and return from narrow detail", async ({page, request}) => {
  test.setTimeout(600_000);
  const seen = observe(page);
  await guard(page, seen.external);
  const subjectId = await createSubject(request, "UI-3 结果浏览");
  const base = `/api/v1/subjects/${encodeURIComponent(subjectId)}`;
  const material = await uploadText(request, base, "ui3-results.txt", TEXTBOOK);
  await buildStudy(request, base, [material.material_id]);
  const questions = await (await request.get(`${base}/study-index/questions?limit=100`)).json();
  expect(questions.items.length).toBeGreaterThan(0);
  const question = questions.items.find((row: any) => String(row.text).includes("WORK-Q1")) ?? questions.items[0];

  await ensureChinese(page);
  await page.goto(`/subjects/${encodeURIComponent(subjectId)}?tab=study`);
  await openLegacyStudyResults(page);
  await expect(page.getByTestId("study-result-browser")).toBeVisible({timeout: 60_000});
  await expect(page.getByTestId("study-api-counts")).toContainText("原题");
  await page.getByTestId("study-search").fill("WORK-Q1");
  await page.getByTestId("study-search-button").click();
  await page.getByTestId("study-tab-questions").click();
  await expect(page.getByTestId("study-question-row")).toHaveCount(1, {timeout: 60_000});
  await page.getByTestId("study-search").fill("");
  await page.getByTestId("study-search-button").click();
  const questionRow = page.getByTestId("study-question-row").filter({hasText: "WORK-Q1"}).first();
  await expect(questionRow).toBeVisible({timeout: 60_000});
  await questionRow.click();
  const detail = page.getByTestId("study-question-detail");
  await expect(detail).toBeVisible();
  await expect(detail).toContainText("实际来源");
  await expect(detail.locator(".katex").first()).toBeVisible({timeout: 60_000});
  await expect(detail.getByTestId("add-question-to-wrong")).toBeVisible();
  await page.screenshot({path: path.join(stage, "ui3-results-question.png"), fullPage: true});

  await page.getByTestId("study-tab-concepts").click();
  const conceptRow = page.getByTestId("study-concept-row").first();
  await expect(conceptRow).toBeVisible({timeout: 60_000});
  const conceptName = (await conceptRow.innerText()).split("\n")[0];
  await conceptRow.click();
  const conceptDetail = page.getByTestId("study-concept-detail");
  await expect(conceptDetail).toBeVisible();
  await expect(conceptDetail).toContainText("实际来源");
  await expect(conceptDetail).toContainText("未评估");
  await page.screenshot({path: path.join(stage, "ui3-results-concept.png"), fullPage: true});

  // Narrow layout: selecting an item replaces the list; Back restores the list
  // and its remembered scroll container without leaking the other item.
  await page.setViewportSize({width: 390, height: 844});
  await page.getByTestId("study-back-to-results").click();
  await expect(page.getByTestId("study-result-list")).toBeVisible();
  const list = page.getByTestId("study-result-list");
  await list.evaluate(node => { node.scrollTop = 24; });
  const saved = await list.evaluate(node => node.scrollTop);
  const narrowRow = page.getByTestId("study-concept-row").first();
  await narrowRow.click();
  await expect(page.getByTestId("study-concept-detail")).toBeVisible();
  await expect(page.getByTestId("study-back-to-results")).toBeVisible();
  await page.getByTestId("study-back-to-results").click();
  await expect(page.getByTestId("study-result-list")).toBeVisible();
  expect(await list.evaluate(node => node.scrollTop)).toBe(saved);
  await expect(page.getByTestId("study-concept-detail")).toHaveCount(0);
  await expect.poll(() => page.evaluate(() => document.activeElement?.getAttribute("data-testid"))).toBe("study-concept-row");
  await page.setViewportSize({width: 1440, height: 1000});

  // A real text edit invalidates the old study source. The UI must show the
  // stale state rather than presenting the old quote as current.
  const materialRow = (await (await request.get(`${base}/materials`)).json()).items.find((row: any) => row.material_id === material.material_id);
  const preview = await (await request.get(`${base}/materials/${material.material_id}/text-preview?limit=100`)).json();
  const edited = await request.put(`${base}/materials/${material.material_id}/text-revisions`, {
    data: {
      request_id: crypto.randomUUID(),
      expected_text_revision: preview.text_revision,
      expected_material_revision: materialRow.revision,
      base_signature: preview.effective_text_signature,
      blocks: preview.blocks.map((block: any, index: number) => ({
        id: block.id,
        text: index === 0 ? `${block.text}\n\nWORK-EDIT-NEW SOURCE` : block.text,
        source_block_id: block.source_block_id,
      })),
    },
  });
  expect(edited.ok()).toBeTruthy();
  await page.reload();
  await expect(page.getByTestId("study-needs-rebuild")).toBeVisible({timeout: 60_000});
  await openLegacyStudyResults(page);
  await page.getByTestId("study-tab-questions").click();
  const staleRow = page.getByTestId("study-question-row").filter({hasText: "WORK-Q1"}).first();
  await staleRow.click();
  await expect(page.getByTestId("study-question-detail")).toContainText("来源已变化", {timeout: 60_000});
  const staleWrites: string[] = [];
  page.on("request", event => {
    if (!["GET", "HEAD", "OPTIONS"].includes(event.method())) staleWrites.push(`${event.method()} ${new URL(event.url()).pathname}`);
  });
  await page.getByTestId("rebuild-study-now").click();
  await expect(page.getByTestId("study-build-dialog")).toBeVisible();
  await page.getByTestId("study-build-cancel").click();
  await expect(page.getByTestId("study-build-dialog")).toHaveCount(0);
  expect(staleWrites).toEqual([]);
  await page.screenshot({path: path.join(stage, "ui3-results-stale.png"), fullPage: true});

  fs.writeFileSync(path.join(stage, "ui3-results-result.json"), JSON.stringify({
    concept_name: conceptName,
    question_id: question.question_id,
    math_rendered: true,
    stale_source: true,
    narrow_back_restored_scroll: saved,
    external_requests: seen.external,
    page_errors: seen.errors,
    console_errors: seen.consoleErrors,
  }, null, 2));
  expect(seen.external).toEqual([]);
  expect(seen.errors).toEqual([]);
  expect(seen.consoleErrors).toEqual([]);
});

test("UI-3 lecture paste, clean drafts, legacy results and import preserve the manual index boundary", async ({page, request}) => {
  test.setTimeout(700_000);
  const seen = observe(page);
  await guard(page, seen.external);
  const subjectId = await createSubject(request, "UI-3 课堂录音");
  const base = `/api/v1/subjects/${encodeURIComponent(subjectId)}`;
  const material = await uploadText(request, base, "ui3-lecture-source.txt", TEXTBOOK);
  await ensureChinese(page);
  let releaseInitialList!: () => void;
  let initialListStarted!: () => void;
  const initialListGate = new Promise<void>(resolve => {releaseInitialList = resolve;});
  const initialListRequest = new Promise<void>(resolve => {initialListStarted = resolve;});
  let holdInitialList = true;
  await page.route(`**${base}/lectures?limit=30`, async route => {
    if (holdInitialList) {initialListStarted(); await initialListGate;}
    await route.continue();
  });
  await page.goto(`/subjects/${encodeURIComponent(subjectId)}?tab=exam`);
  await expect(page.getByTestId("lecture-workspace")).toBeVisible({timeout: 60_000});
  await expect(page.getByTestId("asr-job-panel")).toBeVisible();
  await initialListRequest;
  await expect(page.getByTestId("toggle-paste-lecture")).toBeDisabled();
  holdInitialList = false; releaseInitialList();
  await expect(page.getByTestId("toggle-paste-lecture")).toBeEnabled();
  await page.getByTestId("toggle-paste-lecture").click();
  await expect(page.getByTestId("toggle-paste-lecture")).toHaveAttribute("aria-expanded", "true");
  await page.getByTestId("paste-lecture-title").fill("UI-3 合成课堂");
  await page.getByTestId("paste-lecture-text").fill(LECTURE);
  await page.getByTestId("register-paste-lecture").click();
  await expect(page.getByTestId("lecture-title")).toHaveText("UI-3 合成课堂", {timeout: 30_000});
  await expect(page.getByTestId("lecture-raw-text")).toContainText("条件概率");
  await page.screenshot({path: path.join(stage, "ui3-lecture-detail.png"), fullPage: true});

  await page.getByTestId("import-to-kb").click();
  await expect(page.getByTestId("clean-preview")).toBeVisible({timeout: 180_000});
  await expect(page.getByTestId("lecture-manual-index-hint")).toBeVisible();
  await expect(page.getByTestId("confirm-import-lecture")).toHaveText("确认保存课堂讲义");
  await expect(page.getByTestId("lecture-study-enabled")).toHaveCount(0);
  // Keep the old single-recording API compatible; the new main UI extracts by
  // lesson. This fixture verifies historical read-only results and old import.
  const legacyLecture = (await (await request.get(`${base}/lectures`)).json()).items.find((row: any) => row.title === "UI-3 合成课堂");
  const legacyResult = await request.post(`${base}/lectures/${legacyLecture.lecture_id}/emphasis-jobs`, {data: {
    request_id: randomUUID(), expected_revision: legacyLecture.revision,
  }});
  expect(legacyResult.status(), await legacyResult.text()).toBe(202);
  const legacyJob = (await legacyResult.json()).job;
  expect((await waitJob(request, base, legacyJob.job_id)).status).toBe("completed");
  await page.getByTestId("legacy-recording-emphasis").locator("summary").click();
  const emphasis = page.getByTestId("lecture-emphasis-panel");
  await expect(emphasis).toBeVisible();
  await expect(emphasis.getByTestId("emphasis-start")).toHaveCount(0);
  await expect(emphasis.getByTestId("emphasis-result")).toHaveAttribute("data-status", "completed", {timeout: 120_000});
  await expect(emphasis.locator("article").first()).toBeVisible();
  await expect(emphasis.getByTestId("lecture-source-label").first()).toContainText("UI-3 合成课堂");
  const blocks = page.getByTestId("clean-preview-block");
  const blockCount = await blocks.count();
  expect(blockCount).toBeGreaterThan(0);
  for (const checkbox of await blocks.getByRole("checkbox").all()) await checkbox.check();
  if (blockCount > 1) await blocks.last().getByRole("checkbox").uncheck();
  const expectedSelected = blockCount > 1 ? blockCount - 1 : blockCount;
  await page.getByTestId("lecture-index-mode").selectOption("selected_blocks");
  const cleanDraft = `${LECTURE}\n\nUI-3 MANUAL CLEAN TEXT`;
  await page.getByTestId("clean-edited-text").fill(cleanDraft);
  await page.getByTestId("refresh-lectures").click();
  await expect(page.getByTestId("subject-draft-leave-dialog")).toBeVisible();
  await page.getByTestId("subject-draft-continue").click();
  await expect(page.getByTestId("clean-edited-text")).toHaveValue(cleanDraft);
  const rejectedScopeWrites: string[] = [];
  let watchingRejectedScope = false;
  page.on("request", event => {
    if (watchingRejectedScope && event.method() === "POST" && /\/(?:clean-revisions|imports)$/.test(new URL(event.url()).pathname)) rejectedScopeWrites.push(event.url());
  });
  async function assertEditedSelectionBlocked() {
    watchingRejectedScope = true;
    await page.getByTestId("confirm-import-lecture").click();
    await expect(page.getByTestId("lecture-message")).toContainText("整理正文已经手工修改");
    await expect(page.getByTestId("lecture-index-mode")).toHaveValue("selected_blocks");
    expect(rejectedScopeWrites).toEqual([]);
    watchingRejectedScope = false;
  }
  await assertEditedSelectionBlocked();
  await page.screenshot({path: path.join(stage, "ui3-lecture-clean.png"), fullPage: true});
  const cleanRequestPromise = page.waitForRequest(event => event.method() === "POST" && event.url().endsWith("/clean-revisions"));
  const cleanResponsePromise = page.waitForResponse(response => response.request().method() === "POST" && response.url().endsWith("/clean-revisions"));
  await page.getByTestId("save-clean-revision").click();
  const cleanBody = (await cleanRequestPromise).postDataJSON();
  expect(cleanBody.selected_block_ids).toHaveLength(expectedSelected);
  expect(cleanBody.edited_text).toBe(cleanDraft);
  const cleanResponse = await cleanResponsePromise;
  expect(cleanResponse.ok(), await cleanResponse.text()).toBeTruthy();
  expect((await cleanResponse.json()).user_edited).toBe(true);
  await expect(page.getByTestId("save-clean-revision")).toBeEnabled();
  await page.reload();
  await expect(page.getByTestId("clean-edited-text")).toHaveValue(cleanDraft);
  await page.getByTestId("lecture-index-mode").selectOption("selected_blocks");
  await assertEditedSelectionBlocked();
  // The user explicitly authorizes the whole edited text after both the draft
  // and the reloaded saved version correctly reject stale block identities.
  await page.getByTestId("lecture-index-mode").selectOption("full_clean");
  const importRequestPromise = page.waitForRequest(event => event.method() === "POST" && event.url().endsWith("/imports"));
  const importResponsePromise = page.waitForResponse(response => response.request().method() === "POST" && response.url().endsWith("/imports"));
  await page.getByTestId("confirm-import-lecture").click();
  const body = (await importRequestPromise).postDataJSON();
  expect(body.confirm_teaching_content).toBe(true);
  expect(body.raw_revision).toBeTruthy();
  expect(body.clean_revision).toBeTruthy();
  expect(body.study_index).toBeUndefined();
  expect(body.index_mode).toBe("full_clean");
  expect(body.index_block_ids).toBeUndefined();
  const importResponse = await importResponsePromise;
  expect(importResponse.ok(), await importResponse.text()).toBeTruthy();
  const importResult = await importResponse.json();
  await expect(page.getByTestId("lecture-message")).toContainText(/已保存|已准备好/, {timeout: 60_000});
  expect(importResult.retrieval_job.kind).toBe("document_prepare");
  expect((await waitJob(request, base, importResult.retrieval_job.job_id)).status).toBe("completed");
  await expect(page.getByTestId("lecture-import-status")).toContainText("已完成", {timeout: 15_000});
  await expect(page.getByTestId("lecture-message")).toContainText("手动建立索引");
  await expect(page.getByTestId("lecture-import-status")).not.toContainText("已可检索");
  await expect(page.getByTestId("lecture-study-status")).toHaveCount(0);
  const jobs = (await (await request.get(`${base}/jobs?limit=100`)).json()).items;
  expect(jobs.filter((job: any) => ["retrieval_index", "study_index"].includes(job.kind))).toHaveLength(0);
  expect(jobs.some((job: any) => job.kind === "lecture_clean")).toBe(true);
  expect(jobs.some((job: any) => job.kind === "lecture_emphasis")).toBe(true);
  const materials = (await (await request.get(`${base}/materials`)).json()).items;
  const imported = materials.find((row: any) => row.representation === "cleaned_transcript");
  expect(imported).toBeTruthy();
  expect(imported.index_state).toBe("not_indexed");
  expect(materials.find((row: any) => row.material_id === material.material_id).index_state).toBe("not_indexed");
  await expect(page.getByTestId("lecture-task-summary")).toBeVisible();
  await page.screenshot({path: path.join(stage, "ui3-lecture-imported.png"), fullPage: true});
  await page.setViewportSize({width: 390, height: 844});
  // Reload restored the desktop's default preview, not a mobile navigation
  // action. Enter the recording explicitly before exercising Back and reopen.
  await expect(page.getByTestId("lecture-list-pane")).toBeVisible();
  await page.getByTestId("registered-lecture").first().click();
  await expect(page.getByTestId("lecture-detail-pane")).toBeVisible();
  await expect(page.getByTestId("lecture-title")).toHaveText("UI-3 合成课堂");
  await page.getByTestId("lecture-back-to-list").click();
  await expect(page.getByTestId("lecture-list-pane")).toBeVisible();
  await page.getByTestId("registered-lecture").first().click();
  await expect(page.getByTestId("lecture-title")).toBeVisible();
  await expect(page.getByTestId("lecture-back-to-list")).toBeVisible();
  await page.screenshot({path: path.join(stage, "ui3-lecture-mobile-detail.png"), fullPage: true});
  await page.setViewportSize({width: 1440, height: 1000});

  const legacy = page.getByTestId("legacy-exam-results");
  await expect(legacy).not.toHaveAttribute("open", "");
  await legacy.locator(":scope > summary").click();
  await expect(page.getByTestId("exam-points-panel")).toBeVisible();
  await expect(page.getByTestId("confirm-exam-point")).toHaveCount(0);
  await expect(page.getByTestId("legacy-exam-detect")).toHaveCount(0);

  fs.writeFileSync(path.join(stage, "ui3-lecture-result.json"), JSON.stringify({
    import_request: body,
    clean_request: cleanBody,
    selected_blocks: cleanBody.selected_block_ids.length,
    total_blocks: blockCount,
    index_mode: body.index_mode,
    automatic_index_jobs: 0,
    edited_selection_rejected_writes: rejectedScopeWrites,
    edited_selection_guarded_states: ["unsaved-draft", "saved-and-reloaded"],
    imported_material_id: imported.material_id,
    independent_statuses: ["asr", "clean", "recording-emphasis", "saved-import"],
    legacy_folded: true,
    external_requests: seen.external,
    page_errors: seen.errors,
    console_errors: seen.consoleErrors,
  }, null, 2));
  expect(seen.external).toEqual([]);
  expect(seen.errors).toEqual([]);
  expect(seen.consoleErrors).toEqual([]);
});

test("UI-3 wrong answers keep opposite attempt booleans, folded math answers, archive menu and unassessed mastery", async ({page, request}) => {
  test.setTimeout(300_000);
  const seen = observe(page);
  await guard(page, seen.external);
  const subjectId = await createSubject(request, "UI-3 错题集");
  const base = `/api/v1/subjects/${encodeURIComponent(subjectId)}`;
  const question = "题干：已知 $a^2+b^2=c^2$，求积分 $\\int_0^1 x\\,dx$。";
  const answer = "答案：$\\frac{1}{2}$";
  for (const marker of ["UI3-WRONG-A", "UI3-WRONG-B"]) {
    const created = await request.post(`${base}/wrong-book`, {
      form: {question: `${question} ${marker}`, kp: "条件概率", answer},
    });
    expect(created.ok()).toBeTruthy();
  }
  await ensureChinese(page);
  await page.goto(`/subjects/${encodeURIComponent(subjectId)}?tab=wrong`);
  await expect(page.getByTestId("wrongbook-panel")).toBeVisible({timeout: 60_000});
  const card = page.getByTestId("wrong-entry").filter({hasText: "UI3-WRONG-A"}).first();
  await expect(card).toBeVisible();
  await expect(card).toContainText("未评估");
  await expect(card.locator(".katex").first()).toBeVisible({timeout: 60_000});
  await expect(card.getByTestId("toggle-wrong-question")).toHaveText("查看完整题目");
  await card.getByTestId("toggle-wrong-question").click();
  await expect(card.getByTestId("toggle-wrong-question")).toHaveText("收起完整题目");
  await card.getByTestId("wrong-answer-details").locator("summary").click();
  await expect(card.getByTestId("wrong-answer-details")).toContainText("答案");
  await expect(card.getByTestId("wrong-answer-details").locator(".katex").first()).toBeVisible();
  await expect(page.getByTestId("wrong-loaded-count")).toContainText("已加载");

  const correctPromise = page.waitForRequest(event => event.method() === "POST" && event.url().endsWith("/attempt"));
  await card.getByTestId("wrong-correct").click();
  const correctData = (await correctPromise).postData() ?? "";
  expect(correctData).toMatch(/name="correct"\r?\n\r?\ntrue/);
  await expect(page.getByTestId("subject-message")).toContainText("已记录答对", {timeout: 30_000});

  const incorrectPromise = page.waitForRequest(event => event.method() === "POST" && event.url().endsWith("/attempt"));
  await card.getByTestId("wrong-incorrect").click();
  const incorrectData = (await incorrectPromise).postData() ?? "";
  expect(incorrectData).toMatch(/name="correct"\r?\n\r?\nfalse/);
  await expect(page.getByTestId("subject-message")).toContainText("已记录答错", {timeout: 30_000});

  await page.setViewportSize({width: 390, height: 844});
  await card.getByTestId("wrong-entry-more").click();
  const menu = page.getByTestId("wrong-entry-more-menu");
  await expect(menu).toBeVisible();
  await menu.getByTestId("archive-wrong-entry").focus();
  await page.keyboard.press("Enter");
  await expect(page.getByTestId("subject-message")).toContainText("已归档", {timeout: 30_000});
  await expect(page.getByTestId("wrong-entry").filter({hasText: "UI3-WRONG-A"})).toHaveCount(0);
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBe(true);
  await page.screenshot({path: path.join(stage, "ui3-wrongbook-mobile.png"), fullPage: true});

  fs.writeFileSync(path.join(stage, "ui3-wrongbook-result.json"), JSON.stringify({
    correct_boolean: true,
    incorrect_boolean: false,
    math_question_and_answer: true,
    unassessed_before_attempts: true,
    archive_in_menu: true,
    mobile_page_overflow: false,
    external_requests: seen.external,
    page_errors: seen.errors,
    console_errors: seen.consoleErrors,
  }, null, 2));
  expect(seen.external).toEqual([]);
  expect(seen.errors).toEqual([]);
  expect(seen.consoleErrors).toEqual([]);
});

test("UI-3 classroom upload surfaces a provider failure and its terminal status without faking transcription", async ({page, request}) => {
  test.setTimeout(300_000);
  const seen = observe(page);
  await guard(page, seen.external);
  const subjectId = await createSubject(request, "UI-3 录音上传");
  const base = `/api/v1/subjects/${encodeURIComponent(subjectId)}`;
  await ensureChinese(page);
  await page.goto(`/subjects/${encodeURIComponent(subjectId)}?tab=exam`);
  await expect(page.getByTestId("asr-job-panel")).toBeVisible({timeout: 60_000});

  let failOnce = true;
  const jobId = "0123456789abcdef0123456789abcdef";
  const fakeJob = {
    job_id: jobId,
    subject_id: subjectId,
    status: "completed",
    phase: "finished",
    revision: 3,
    created_at: "2026-11-02T00:00:00Z",
    updated_at: "2026-11-02T00:00:01Z",
    files: [{file_index: 0, name: "ui3-upload.wav", size_bytes: 4044}],
    progress: {files_total: 1, chunks_total: 1, chunks_completed: 1, audio_total_ms: 250, audio_completed_ms: 250},
    error: null,
    can_retry: false,
    can_cancel: false,
    result_available: true,
  };
  await page.route("**/api/v1/subjects/*/asr/jobs", async route => {
    const url = new URL(route.request().url());
    if (route.request().method() !== "POST" || !url.pathname.endsWith("/asr/jobs")) {
      await route.continue();
      return;
    }
    if (failOnce) {
      failOnce = false;
      await route.fulfill({
        status: 500,
        contentType: "application/json",
        body: JSON.stringify({
          detail: "E2E-FORCED-ASR-FAILURE",
          error: {code: "provider_unavailable", message: "E2E-FORCED-ASR-FAILURE", retryable: true},
        }),
      });
      return;
    }
    await route.fulfill({
      status: 202,
      contentType: "application/json",
      body: JSON.stringify({job: fakeJob, duplicate: false}),
    });
  });
  await page.route(`**/api/v1/subjects/*/asr/jobs/${jobId}`, async route => {
    await route.fulfill({status: 200, contentType: "application/json", body: JSON.stringify({job: fakeJob})});
  });
  await page.route(`**/api/v1/subjects/*/asr/jobs/${jobId}/result`, async route => {
    await route.fulfill({
      status: 200,
      contentType: "application/json",
      body: JSON.stringify({
        operation: "transcribe",
        job_id: jobId,
        files: ["ui3-upload.wav"],
        transcripts: [{file: "ui3-upload.wav", text: "E2E-TRANSCRIPT-B3 UI-3 synth", model: "local-fixture"}],
        message: "转写完成。",
      }),
    });
  });

  const rate = 8000;
  const samples = rate / 4;
  const data = Buffer.alloc(samples * 2);
  for (let i = 0; i < samples; i += 1) data.writeInt16LE(Math.round(Math.sin((2 * Math.PI * 440 * i) / rate) * 1200), i * 2);
  const header = Buffer.alloc(44);
  header.write("RIFF", 0);
  header.writeUInt32LE(36 + data.length, 4);
  header.write("WAVE", 8);
  header.write("fmt ", 12);
  header.writeUInt32LE(16, 16);
  header.writeUInt16LE(1, 20);
  header.writeUInt16LE(1, 22);
  header.writeUInt32LE(rate, 24);
  header.writeUInt32LE(rate * 2, 28);
  header.writeUInt16LE(2, 32);
  header.writeUInt16LE(16, 34);
  header.write("data", 36);
  header.writeUInt32LE(data.length, 40);
  const wav = Buffer.concat([header, data]);

  await page.getByTestId("asr-file-input").setInputFiles({name: "ui3-upload.wav", mimeType: "audio/wav", buffer: wav});
  await expect(page.getByTestId("asr-error")).toContainText("E2E-FORCED-ASR-FAILURE", {timeout: 30_000});
  await page.screenshot({path: path.join(stage, "ui3-asr-failure.png"), fullPage: true});
  const resultResponse = page.waitForResponse(response => response.url().includes(`/asr/jobs/${jobId}/result`));
  await page.getByTestId("asr-file-input").setInputFiles({name: "ui3-upload.wav", mimeType: "audio/wav", buffer: wav});
  await expect(page.getByTestId("asr-job-status")).toContainText("转写完成", {timeout: 60_000});
  expect((await resultResponse).ok()).toBe(true);
  await page.screenshot({path: path.join(stage, "ui3-asr-completed.png"), fullPage: true});

  fs.writeFileSync(path.join(stage, "ui3-asr-result.json"), JSON.stringify({
    provider_failure_visible: true,
    terminal_status_and_result: "UI-only mocked ASR job/result; no backend ASR success is claimed",
    real_media_transcription_environment: "local Chromium fixture has no configured ffmpeg/ffprobe; real ASR upload is not claimed",
    source_registration_via_paste: "covered by the lecture workflow test",
    external_requests: seen.external,
    page_errors: seen.errors,
    console_errors: seen.consoleErrors,
  }, null, 2));
  expect(seen.external).toEqual([]);
  expect(seen.errors).toEqual([]);
  expect(seen.consoleErrors.filter(message => !message.includes("status of 500"))).toEqual([]);
});
