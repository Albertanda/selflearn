import { expect, test, type APIRequestContext, type Page } from "@playwright/test";
import crypto from "node:crypto";
import fs from "node:fs";
import path from "node:path";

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
    multipart: {name: `SL02 状态科目 ${Date.now().toString(36).slice(-5)}`, term: "2026秋", description: "SL-02 browser acceptance"},
  });
  expect(created.ok(), await created.text()).toBeTruthy();
  const id = (await created.json()).subject.id as string;
  return {id, base: `${API}/subjects/${encodeURIComponent(id)}`};
}

async function upload(
  request: APIRequestContext,
  base: string,
  name: string,
  buffer: Buffer,
  mimeType: string,
  kind: string,
): Promise<any> {
  const revision = (await (await request.get(base)).json()).revision as string;
  const response = await request.post(`${base}/materials/upload`, {
    multipart: {
      files: {name, mimeType, buffer},
      kind,
      request_id: crypto.randomUUID(),
      expected_revision: revision,
    },
  });
  expect(response.status(), await response.text()).toBe(202);
  return response.json();
}

async function waitJob(request: APIRequestContext, base: string, jobId: string, status: string, timeout = 180_000): Promise<any> {
  await expect.poll(async () => {
    const response = await request.get(`${base}/jobs/${encodeURIComponent(jobId)}`);
    if (!response.ok()) return "missing";
    return (await response.json()).job.status as string;
  }, {timeout}).toBe(status);
  return (await (await request.get(`${base}/jobs/${encodeURIComponent(jobId)}`)).json()).job;
}

async function waitPipeline(request: APIRequestContext, base: string, runId: string, timeout = 180_000): Promise<any> {
  await expect.poll(async () => {
    const response = await request.get(`${base}/pipelines/${encodeURIComponent(runId)}`);
    if (!response.ok()) return "missing";
    return (await response.json()).pipeline.status as string;
  }, {timeout}).toMatch(/^(completed|partial|awaiting_review|blocked_configuration|failed|cancelled)$/);
  return (await (await request.get(`${base}/pipelines/${encodeURIComponent(runId)}`)).json()).pipeline;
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

async function primaryState(page: Page, filename: string): Promise<string | null> {
  return page.getByTestId("material-row")
    .filter({hasText: filename})
    .first()
    .getByTestId("material-primary-status")
    .getAttribute("data-state");
}

test("SL-02 material states, publication detail, themes, widths, languages, keyboard and dirty edit", async ({page, request}) => {
  test.setTimeout(300_000);
  fs.mkdirSync(path.join(stage, "sl02"), {recursive: true});
  const observations = observe(page);
  await guard(page, observations);
  const subject = await createSubject(request);

  await setLanguage(page, "zh");
  await page.goto(`/subjects/${encodeURIComponent(subject.id)}`);
  await expect(page.getByTestId("materials-workbench")).toBeVisible();

  // Browser upload: the row is processing while the durable background job runs.
  await page.getByTestId("open-upload").click();
  await page.getByTestId("material-file-input").setInputFiles({
    name: "sl02-first.txt",
    mimeType: "text/plain",
    buffer: Buffer.from("SL02 FIRST TEXT: $a^2+b^2=c^2$\n\nNegation: do NOT drop the condition.", "utf8"),
  });
  const uploadDialog = page.getByRole("dialog");
  await expect(uploadDialog).toBeVisible();
  await expect(uploadDialog.getByTestId("classification-row")).toHaveCount(1);
  await uploadDialog.getByTestId("confirm-upload").click();
  await expect(uploadDialog).toBeHidden({timeout: 30_000});

  const firstRow = page.getByTestId("material-row").filter({hasText: "sl02-first.txt"}).first();
  await expect(firstRow).toBeVisible({timeout: 60_000});
  await expect.poll(() => primaryState(page, "sl02-first.txt"), {timeout: 180_000}).toBe("available");
  await expect(firstRow.getByTestId("material-primary-status")).toContainText("可用");

  const details = firstRow.getByTestId("material-pipeline-details");
  await details.focus();
  await page.keyboard.press("Enter");
  await expect(page.getByTestId("pipeline-status-dialog")).toBeVisible();
  await expect(page.getByTestId("pipeline-status-panel")).toBeVisible();
  await expect(page.getByTestId("pipeline-stage-publish")).toHaveAttribute("data-status", "completed");
  await expect(page.getByTestId("pipeline-stage-retrieval_index")).toHaveAttribute("data-status", "completed");
  await expect(page.getByTestId("pipeline-current-text")).toContainText("txtrev_");
  await page.keyboard.press("Escape");
  await expect(page.getByTestId("pipeline-status-dialog")).toBeHidden();

  // Themes and widths do not create functional horizontal overflow.
  for (const theme of ["light", "dark", "glass"] as const) {
    await applyTheme(page, theme);
    await expect.poll(() => noOverflow(page)).toBe(true);
    await page.screenshot({path: path.join(stage, "sl02", `sl02-${theme}-1440.png`), fullPage: true});
  }
  await page.setViewportSize({width: 390, height: 844});
  await expect.poll(() => noOverflow(page)).toBe(true);
  await details.click();
  await expect(page.getByTestId("pipeline-status-dialog")).toBeVisible();
  await expect.poll(() => noOverflow(page)).toBe(true);
  await page.screenshot({path: path.join(stage, "sl02", "sl02-mobile-dialog.png"), fullPage: true});
  await page.getByTestId("pipeline-close").click();
  await page.setViewportSize({width: 1440, height: 1000});

  // Partial publication: page 2 is image-only and must be omitted, not silently complete.
  const pdfBuffer = fs.readFileSync(path.join(__dirname, "fixtures", "sl02-partial-quality.pdf"));
  const partial = await upload(request, subject.base, "sl02-partial.pdf", pdfBuffer, "application/pdf", "textbook");
  const partialId = partial.materials[0].material_id as string;
  await waitPipeline(request, subject.base, partial.pipeline.run_id, 240_000);
  await page.reload();
  await expect.poll(() => primaryState(page, "sl02-partial.pdf"), {timeout: 120_000}).toBe("partial");
  const partialRow = page.getByTestId("material-row").filter({hasText: "sl02-partial.pdf"}).first();
  await partialRow.getByTestId("material-pipeline-details").click();
  await expect(page.getByTestId("pipeline-omitted")).toContainText("page:2", {timeout: 30_000});
  await expect(page.getByTestId("pipeline-current-text")).toContainText("txtrev_");
  await page.screenshot({path: path.join(stage, "sl02", "sl02-partial-detail.png"), fullPage: true});
  await page.getByTestId("pipeline-close").click();

  // Manual edit: dirty close is guarded; saving changes the row to awaiting review.
  await firstRow.getByTestId("preview-material").click();
  await expect(page.getByTestId("material-preview")).toBeVisible();
  await page.getByTestId("edit-material-text").click();
  const editorBlocks = page.getByTestId("text-editor-block");
  await expect(editorBlocks.first()).toBeVisible();
  await editorBlocks.first().fill("DIRTY UNSAVED EDIT");
  await page.getByTestId("material-preview-close").click();
  await expect(page.getByTestId("subject-draft-leave-dialog")).toBeVisible();
  await page.getByTestId("subject-draft-continue").click();
  await expect(page.getByTestId("material-text-editor")).toBeVisible();
  await editorBlocks.first().fill("USER MANUAL SL02 TEXT");
  await page.getByTestId("save-material-text").click();
  await expect(page.getByTestId("material-text-editor")).toBeHidden({timeout: 60_000});
  await page.getByTestId("material-preview-close").click();
  await expect(page.getByTestId("material-preview")).toBeHidden();
  await expect.poll(() => primaryState(page, "sl02-first.txt"), {timeout: 120_000}).toBe("awaiting_review");
  await expect(firstRow.getByTestId("material-primary-status")).toContainText("待复核");
  await firstRow.getByTestId("material-pipeline-details").click();
  // Editing invalidates the old generation; it cannot supply current counts
  // or a candidate badge until the edited text is published again.
  await expect(page.getByTestId("pipeline-current-text")).toContainText("此前的发布结果已失效");
  await expect(page.getByTestId("publication-review-state")).toHaveCount(0);
  await expect(page.getByTestId("pipeline-current-text")).not.toContainText("txtrev_");
  await page.getByTestId("pipeline-close").click();
  await firstRow.getByTestId("preview-material").click();
  await expect(page.getByTestId("material-preview")).toContainText("USER MANUAL SL02 TEXT");
  await page.getByTestId("material-preview-close").click();

  // Failure and retry: publication succeeds, index failure is visible, retry restores availability.
  await request.post(`${modelOrigin}/control/embedding-fail`, {data: {times: 80}});
  const failed = await upload(request, subject.base, "sl02-fail.txt", Buffer.from("FAILURE PATH SL02", "utf8"), "text/plain", "textbook");
  const failedJob = await waitJob(request, subject.base, failed.job.job_id, "failed", 180_000);
  expect(failedJob.error?.code).toBeTruthy();
  await page.reload();
  await expect.poll(() => primaryState(page, "sl02-fail.txt"), {timeout: 120_000}).toBe("failed");
  await request.post(`${modelOrigin}/control/embedding-fail`, {data: {times: 0}});
  const retry = await request.post(`${subject.base}/jobs/${encodeURIComponent(failed.job.job_id)}/retry`, {
    data: {request_id: crypto.randomUUID(), expected_revision: failedJob.revision},
  });
  expect(retry.status(), await retry.text()).toBe(202);
  const retried = (await retry.json()).job;
  await waitJob(request, subject.base, retried.job_id, "completed", 240_000);
  await page.reload();
  await expect.poll(() => primaryState(page, "sl02-fail.txt"), {timeout: 120_000}).toBe("available");

  // Missing OCR/VLM capability is a blocked state, not a fake success.
  const catalogResponse = await request.get(`${API}/settings/catalog`);
  const catalogBody = await catalogResponse.json();
  const savedCatalog = structuredClone(catalogBody.catalog);
  try {
    const vision = catalogBody.catalog.services.vision;
    vision.active_profile_id = null;
    vision.active_model_id = null;
    vision.profiles = [];
    const updated = await request.put(`${API}/settings/catalog`, {
      data: {catalog: catalogBody.catalog, expected_revision: catalogBody.revision},
    });
    expect(updated.ok(), await updated.text()).toBeTruthy();
    const png = Buffer.from(
      "iVBORw0KGgoAAAANSUhEUgAAAAgAAAAICAIAAABLbSncAAAAFUlEQVR4nGO8c+cOAzbAhFV00EoAAAWeAqRQOUbFAAAAAElFTkSuQmCC",
      "base64",
    );
    const blocked = await upload(request, subject.base, "sl02-no-vision.png", png, "image/png", "assignment");
    expect(blocked.job.target_material_ids).toEqual([blocked.materials[0].material_id]);
    await waitPipeline(request, subject.base, blocked.pipeline.run_id, 180_000);
    await page.reload();
    await expect.poll(() => primaryState(page, "sl02-no-vision.png"), {timeout: 120_000}).toBe("blocked_configuration");
    const blockedRow = page.getByTestId("material-row").filter({hasText: "sl02-no-vision.png"}).first();
    await blockedRow.getByTestId("material-pipeline-details").click();
    await expect(page.getByTestId("pipeline-stage-publish")).toHaveAttribute("data-status", "blocked_configuration");
    await page.getByTestId("pipeline-close").click();
  } finally {
    const current = await (await request.get(`${API}/settings/catalog`)).json();
    expect((await request.put(`${API}/settings/catalog`, {
      data: {catalog: savedCatalog, expected_revision: current.revision},
    })).ok()).toBeTruthy();
  }

  // Audio cannot bypass the lecture ASR -> clean -> explicit import workflow.
  const audio = await request.post(`${subject.base}/materials/upload`, {
    multipart: {
      files: {name: "bypass.mp3", mimeType: "audio/mpeg", buffer: Buffer.from("not-a-real-mp3")},
      kind: "textbook",
      request_id: crypto.randomUUID(),
      expected_revision: (await (await request.get(subject.base)).json()).revision,
    },
  });
  expect(audio.status()).not.toBe(202);

  await setLanguage(page, "en");
  await page.goto(`/subjects/${encodeURIComponent(subject.id)}`);
  await expect(page.getByTestId("material-primary-status").first()).toBeVisible();
  await expect(page.getByText("Partially available", {exact: false}).first()).toBeVisible();
  await page.setViewportSize({width: 1440, height: 1000});
  expect(await noOverflow(page)).toBe(true);
  await page.screenshot({path: path.join(stage, "sl02", "sl02-english-1440.png"), fullPage: true});
  await page.setViewportSize({width: 390, height: 844});
  expect(await noOverflow(page)).toBe(true);
  await page.screenshot({path: path.join(stage, "sl02", "sl02-english-390.png"), fullPage: true});
  // A different material triggered the missing vision capability.
  await expect(firstRow.getByTestId("material-primary-status")).not.toHaveAttribute("data-state", "blocked_configuration");

  fs.writeFileSync(path.join(stage, "sl02", "browser-result.json"), JSON.stringify({
    subject_id: subject.id,
    partial_material_id: partialId,
    states: {
      first: await primaryState(page, "sl02-first.txt"),
      partial: await primaryState(page, "sl02-partial.pdf"),
      failed: "failed then retried available",
      blocked: "blocked_configuration",
    },
    external_requests: observations.external,
    page_errors: observations.errors,
    console_errors: observations.consoleErrors,
  }, null, 2));
  expect(observations.external).toEqual([]);
  expect(observations.errors).toEqual([]);
  expect(observations.consoleErrors).toEqual([]);
});

test("lecture text remains an explicit clean/import step, never auto-published", async ({page, request}) => {
  test.setTimeout(240_000);
  fs.mkdirSync(path.join(stage, "sl02"), {recursive: true});
  const observations = observe(page);
  await guard(page, observations);
  const subject = await createSubject(request);
  await setLanguage(page, "zh");
  await page.goto(`/subjects/${encodeURIComponent(subject.id)}?tab=exam`);
  await expect(page.getByTestId("asr-job-panel")).toBeVisible({timeout: 60_000});
  // Exercise the paste source here. The companion review spec uploads a WAV
  // and verifies the recording-to-import path with a local STT service.
  await page.getByTestId("toggle-paste-lecture").click();
  await page.getByTestId("paste-lecture-title").fill("SL02 显式导入合成课堂");
  await page.getByTestId("paste-lecture-text").fill("SL02 LECTURE TEXT\n老师：条件概率必须保留条件。\n老师：这里不能自动导入。");
  await page.getByTestId("register-paste-lecture").click();
  await expect(page.getByTestId("lecture-title")).toHaveText("SL02 显式导入合成课堂", {timeout: 30_000});
  const before = await (await request.get(`${subject.base}/materials?limit=100`)).json();
  expect((before.items || []).some((row: any) => row.representation === "cleaned_transcript")).toBe(false);

  await page.getByTestId("import-to-kb").click();
  await expect(page.getByTestId("clean-preview")).toBeVisible({timeout: 120_000});
  await page.getByTestId("confirm-import-lecture").click();
  await expect(page.getByTestId("lecture-import-status")).toContainText("可检索", {timeout: 180_000});
  await expect.poll(async () => {
    const rows = await (await request.get(`${subject.base}/materials?limit=100`)).json();
    return (rows.items || []).some((row: any) => row.representation === "cleaned_transcript");
  }, {timeout: 120_000}).toBe(true);
  await page.screenshot({path: path.join(stage, "sl02", "sl02-lecture-explicit-import.png"), fullPage: true});
  fs.writeFileSync(path.join(stage, "sl02", "lecture-result.json"), JSON.stringify({
    subject_id: subject.id,
    auto_material_before_import: false,
    explicit_import_material: true,
    recording_asr: "see_subject_learning_sl02_review_audio_result",
    external_requests: observations.external,
    page_errors: observations.errors,
  }, null, 2));
  expect(observations.external).toEqual([]);
  expect(observations.errors).toEqual([]);
});
