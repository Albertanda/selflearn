import { expect, test, type APIRequestContext, type Locator, type Page } from "@playwright/test";
import crypto from "node:crypto";
import fs from "node:fs";
import path from "node:path";

import {buildRetrieval} from "./helpers/manual-index";
import { chooseMaterialAction } from "./helpers/subject-ui";

const stage = process.env.S15_EVIDENCE_DIR!;
const phase = process.env.F01_PHASE || "after";
const bootstrap = JSON.parse(fs.readFileSync(process.env.S15_BOOTSTRAP_FILE!, "utf8"));
const screenshots = path.join(stage, "screenshots");
fs.mkdirSync(screenshots, { recursive: true });

const LONG_COUNT = 75;
const SHORT_TEXT = "F01-SHORT-ONLY 这是一段很短的正文，用于确认短内容不会被拉伸出内部滚动。";

type Shared = {
  subjectId: string;
  base: string;
  longId: string;
  shortId: string;
  projectIds: string[];
  itemId: string;
  projectTitle: string;
  citationBlockId: string;
  citationQuote: string;
};

let shared: Shared;

function pad(value: number): string {
  return String(value).padStart(4, "0");
}

function longText(): string {
  const rows: string[] = [];
  for (let index = 1; index <= LONG_COUNT; index += 1) {
    const tag = `F01-LONG-SEG-${pad(index)}`;
    if (index === 5) {
      rows.push([
        `${tag} 公式与正文处于同一材料块。`,
        "$$\\int_0^1 u_t(x,t)\\,dx = \\left. u_x(x,t) \\right|_0^1 - \\alpha \\int_0^1 u_{xx}(x,t)\\,dx$$",
        "该行用于验证预览中的公式仍然正常渲染。",
      ].join("\n"));
    } else if (index === 6) {
      rows.push([
        "```text",
        `${tag} ` + "F01-CODE-HORIZONTAL-" + "x".repeat(360),
        "```",
      ].join("\n"));
    } else if (index === 40) {
      rows.push([
        `F01-CITE-TARGET-0040 第 ${index} 段是引用定位目标。`,
        "这一段同时包含检索标记与可辨认的后段正文，用于确认引用预览从目标块开始，且仍能继续向下加载。",
        "边界条件、初始条件与材料顺序必须在这里保持可读。",
      ].join("\n"));
    } else if (index === LONG_COUNT) {
      rows.push([
        `F01-LONG-TAIL-${pad(index)} 这是长材料的最后一段。`,
        "如果正文容器正确承担滚动，滚轮应能到达这里，而不是被外层弹窗裁切。",
        "F01-LONG-END-MARKER 结束标记。",
      ].join("\n"));
    } else {
      rows.push([
        `${tag} 第 ${index} 段长材料。`,
        "这一段用于制造真实的溢出高度，并保留连续可辨认的段落序号。",
        "材料预览必须允许读者用滚轮、键盘或触摸逐段浏览，而不是把后半段裁掉。",
        "F01-LONG-FILLER " + "内容保持完整。".repeat(8),
      ].join("\n"));
    }
  }
  return rows.join("\n\n");
}

function projectText(label: string, count: number): string {
  const rows: string[] = [];
  for (let index = 1; index <= count; index += 1) {
    rows.push([
      index === count ? `F01-PROJ-${label}-TAIL` : `F01-PROJ-${label}-${pad(index)}`,
      `项目 ${label} 的第 ${index} 段。`,
      `本节属于项目成员 ${label}，顺序为 A → B → C，必须按项目成员顺序合并。`,
      "项目合并预览需要连续滚动才能读到后部成员内容。",
      "F01-PROJ-FILLER " + "合并正文保持顺序与完整性。".repeat(6),
    ].join("\n"));
  }
  return rows.join("\n\n");
}

async function createSubject(request: APIRequestContext): Promise<Shared> {
  const created = await request.post("/api/v1/subjects", {
    multipart: { name: `F01 预览滚动 ${Date.now().toString(36).slice(-5)}`, term: "2026秋" },
  });
  expect(created.ok(), await created.text()).toBeTruthy();
  const subjectId = (await created.json()).subject.id as string;
  const base = `/api/v1/subjects/${encodeURIComponent(subjectId)}`;

  async function uploadLong(name: string, text: string, kind: string): Promise<string> {
    const revision = (await (await request.get(base)).json()).revision as string;
    const response = await request.post(`${base}/materials/upload`, { multipart: {
      files: { name, mimeType: "text/plain", buffer: Buffer.from(text, "utf8") },
      kind,
      request_id: crypto.randomUUID(),
      expected_revision: revision,
    }});
    const body = await response.text();
    expect(response.status(), body).toBe(202);
    const payload = JSON.parse(body);
    const materialId = payload.materials[0].material_id as string;
    const jobId = payload.job?.job_id as string;
    expect(jobId, body).toBeTruthy();
    await expect.poll(async () => {
      const jobResponse = await request.get(`${base}/jobs/${encodeURIComponent(jobId)}`);
      return jobResponse.ok() ? (await jobResponse.json()).job.status : "missing";
    }, { timeout: 180_000 }).toMatch(/^(completed|failed)$/);
    const job = (await (await request.get(`${base}/jobs/${encodeURIComponent(jobId)}`)).json()).job;
    expect(job.status, JSON.stringify(job)).toBe("completed");
    return materialId;
  }

  const longId = await uploadLong("f01-long-material.txt", longText(), "textbook");
  const shortId = await uploadLong("f01-short-material.txt", SHORT_TEXT, "textbook");
  const projectIds = [
    await uploadLong("f01-project-a.txt", projectText("A", 9), "assignment"),
    await uploadLong("f01-project-b.txt", projectText("B", 9), "assignment"),
    await uploadLong("f01-project-c.txt", projectText("C", 9), "assignment"),
  ];
  const meta = await (await request.get(`${base}/material-items`)).json();
  const projectTitle = "F01 三成员合并预览";
  const itemResponse = await request.post(`${base}/material-items`, { data: {
    kind: "assignment",
    title: projectTitle,
    note: "F01 项目按 A、B、C 顺序合并",
    material_ids: projectIds,
    expected_meta_revision: meta.revision,
    request_id: crypto.randomUUID(),
  }});
  expect(itemResponse.status(), await itemResponse.text()).toBe(201);
  const itemId = (await itemResponse.json()).item.item_id as string;

  const preview = await (await request.get(
    `${base}/materials/${encodeURIComponent(longId)}/text-preview?limit=100`,
  )).json();
  const citationBlock = preview.blocks.find((block: any) => String(block.text).includes("F01-CITE-TARGET-0040"));
  expect(citationBlock, "citation target block is present").toBeTruthy();
  await buildRetrieval(request, base, [longId, shortId, ...projectIds]);
  const queryResponse = await request.post(`${base}/learning/query`, { data: {
    schema_version: 1,
    query: {
      query: "F01-CITE-TARGET-0040 引用定位目标",
      filters: { course_node_ids: [], material_ids: [longId], kinds: ["textbook"], roles: [], years: [], terms: [] },
      mode: "factual",
      limit: 10,
      cursor: null,
    },
  }});
  expect(queryResponse.status(), await queryResponse.text()).toBe(200);
  const query = await queryResponse.json();
  const rows = query.query_result.results as any[];
  const row = rows.find(candidate => candidate.citations.some((citation: any) => citation.block_id === citationBlock.id))
    ?? rows.find(candidate => JSON.stringify(candidate).includes("F01-CITE-TARGET-0040"));
  expect(row, JSON.stringify(query.query_result)).toBeTruthy();
  const citation = row.citations.find((value: any) => value.block_id === citationBlock.id) ?? row.citations[0];
  return {
    subjectId,
    base,
    longId,
    shortId,
    projectIds,
    itemId,
    projectTitle,
    citationBlockId: citation.block_id,
    citationQuote: citation.quote,
  };
}

async function setLanguage(page: Page): Promise<void> {
  await page.addInitScript(() => localStorage.setItem("deeptutor-language", "zh"));
  await page.goto("/settings/appearance");
  const button = page.getByRole("button", { name: "中文", exact: true }).first();
  if (await button.isVisible().catch(() => false)) await button.click();
  await expect(page.locator("html")).toHaveAttribute("lang", "zh");
}

async function setTheme(page: Page, theme: "default" | "cream" | "dark" | "glass"): Promise<void> {
  await page.evaluate((value: string) => {
    document.documentElement.classList.remove("dark", "theme-glass", "theme-snow");
    if (value === "dark") document.documentElement.classList.add("dark");
    if (value === "default") document.documentElement.classList.add("theme-snow");
    if (value === "glass") document.documentElement.classList.add("dark", "theme-glass");
  }, theme);
  await page.waitForTimeout(180);
}

function previewScroller(page: Page): Locator {
  return page.getByTestId("material-text-preview").locator("div.overflow-y-auto").first();
}

async function scrollMetrics(scroller: Locator): Promise<Record<string, number>> {
  return scroller.evaluate(node => {
    const rect = node.getBoundingClientRect();
    return {
      clientHeight: node.clientHeight,
      scrollHeight: node.scrollHeight,
      scrollTop: node.scrollTop,
      clientWidth: node.clientWidth,
      scrollWidth: node.scrollWidth,
      top: Math.round(rect.top),
      bottom: Math.round(rect.bottom),
    };
  });
}

async function wheelUntil(page: Page, scroller: Locator, target: Locator, maxSteps = 40, direction = 1, stepPx = 1100): Promise<number> {
  for (let step = 0; step < maxSteps; step += 1) {
    if (await target.count()) {
      const inViewport = await target.first().evaluate(node => {
        const rect = node.getBoundingClientRect();
        return rect.top >= 0 && rect.bottom <= window.innerHeight && rect.height > 0;
      }).catch(() => false);
      if (inViewport) return step;
    }
    await scroller.hover({ position: { x: 80, y: Math.min(220, Math.max(40, (await scroller.boundingBox())!.height / 2)) } });
    await page.mouse.wheel(0, direction * stepPx);
    await page.waitForTimeout(70);
  }
  return -1;
}

async function closePreviewAndWait(page: Page, dialogTestId: string): Promise<void> {
  await page.getByTestId("material-preview-close").click();
  await expect(page.getByTestId(dialogTestId)).toHaveCount(0);
  await page.waitForTimeout(300);
}

test.beforeAll(async ({ request }) => {
  shared = await createSubject(request);
});

test("F01 long material scrolls, load-more is reachable, and closing restores page state", async ({ page, request }) => {
  test.setTimeout(360_000);
  const pageErrors: string[] = [];
  const consoleErrors: string[] = [];
  const external: string[] = [];
  const allowed = new Set(
    [bootstrap.web_port, bootstrap.backend_port, bootstrap.model_port].map(port => `127.0.0.1:${port}`),
  );
  page.on("pageerror", error => pageErrors.push(error.message));
  page.on("console", message => { if (message.type() === "error") consoleErrors.push(message.text()); });
  await page.route("**/*", async route => {
    const url = new URL(route.request().url());
    if (["data:", "blob:"].includes(url.protocol) || allowed.has(url.host)) await route.continue();
    else { external.push(url.origin); await route.abort(); }
  });

  await setLanguage(page);
  await page.setViewportSize({ width: 1440, height: 900 });
  await page.goto(`/subjects/${encodeURIComponent(shared.subjectId)}?tab=materials`);
  await expect(page.getByTestId("materials-workbench")).toBeVisible({ timeout: 60_000 });
  const row = page.getByTestId("material-row").filter({ hasText: "f01-long-material.txt" }).first();
  await expect(row).toBeVisible({ timeout: 30_000 });

  const pageScrollBefore = await page.evaluate(() => window.scrollY);
  const trigger = row.getByTestId("preview-material");
  await trigger.click();
  const dialog = page.getByTestId("material-preview-dialog");
  await expect(dialog).toBeVisible({ timeout: 60_000 });
  const scroller = previewScroller(page);
  await expect(scroller).toBeVisible();
  await expect(page.getByTestId("preview-block").first()).toContainText("F01-LONG-SEG-0001", { timeout: 30_000 });
  await expect(page.getByTestId("material-text-preview").locator(".katex").first()).toBeVisible({ timeout: 30_000 });

  const layers = await page.evaluate(() => {
    const dialog = document.querySelector('[data-testid="material-preview-dialog"]') as HTMLElement;
    const bare = dialog?.firstElementChild as HTMLElement | null;
    const root = document.querySelector('[data-testid="material-preview"]') as HTMLElement;
    const inner = document.querySelector('[data-testid="material-text-preview"]') as HTMLElement;
    const body = inner?.querySelector("div.overflow-y-auto") as HTMLElement | null;
    const metrics = (node: HTMLElement | null) => node ? {
      clientHeight: node.clientHeight, scrollHeight: node.scrollHeight,
      top: Math.round(node.getBoundingClientRect().top), bottom: Math.round(node.getBoundingClientRect().bottom),
      display: getComputedStyle(node).display, overflowY: getComputedStyle(node).overflowY,
    } : null;
    return { dialog: metrics(dialog), bare: metrics(bare), root: metrics(root), inner: metrics(inner), body: metrics(body) };
  });
  const before = await scrollMetrics(scroller);
  await scroller.hover({ position: { x: 80, y: 120 } });
  for (let index = 0; index < 4; index += 1) {
    await page.mouse.wheel(0, 1200);
    await page.waitForTimeout(100);
  }
  const afterWheel = await scrollMetrics(scroller);
  fs.writeFileSync(path.join(stage, `f01-long-diagnostic-${phase}.json`), JSON.stringify({
    phase, viewport: { width: 1440, height: 900 }, layers, before, afterWheel,
  }, null, 2) + "\n");
  await page.screenshot({ path: path.join(screenshots, `f01-long-after-wheel-${phase}.png`) });
  expect(afterWheel.scrollTop, JSON.stringify({ layers, before, afterWheel })).toBeGreaterThan(0);
  expect(before.scrollHeight, JSON.stringify({ layers, before, afterWheel })).toBeGreaterThan(before.clientHeight + 100);

  const keyboardBefore = (await scrollMetrics(scroller)).scrollTop;
  await scroller.focus();
  const scrollerFocused = await scroller.evaluate(node => document.activeElement === node);
  await page.keyboard.press("PageUp");
  await page.waitForTimeout(180);
  const keyboardAfter = (await scrollMetrics(scroller)).scrollTop;
  expect(scrollerFocused, "preview body is keyboard-focusable").toBe(true);
  expect(keyboardAfter).toBeLessThan(keyboardBefore);
  await page.keyboard.press("PageDown");
  await page.waitForTimeout(180);
  expect((await scrollMetrics(scroller)).scrollTop).toBeGreaterThan(keyboardAfter);

  const more = page.getByTestId("preview-load-more");
  const reachedMore = await wheelUntil(page, scroller, more, 30);
  expect(reachedMore, "load-more reachable by wheel").toBeGreaterThanOrEqual(0);
  await expect(more).toBeInViewport();
  await more.click();
  await expect(page.getByTestId("preview-block")).toHaveCount(60, { timeout: 30_000 });
  const fortyFive = page.getByTestId("preview-block").filter({ hasText: "F01-LONG-SEG-0045" }).first();
  const reached45 = await wheelUntil(page, scroller, fortyFive, 25);
  expect(reached45, "new page reachable after load more").toBeGreaterThanOrEqual(0);
  await expect(fortyFive).toBeInViewport();

  const moreAgain = page.getByTestId("preview-load-more");
  const reachedMoreAgain = await wheelUntil(page, scroller, moreAgain, 30);
  expect(reachedMoreAgain, "second load-more reachable by wheel").toBeGreaterThanOrEqual(0);
  await moreAgain.click();
  await expect(page.getByTestId("preview-block")).toHaveCount(75, { timeout: 30_000 });
  const tail = page.getByTestId("preview-block").filter({ hasText: "F01-LONG-END-MARKER" }).first();
  const reachedTail = await wheelUntil(page, scroller, tail, 30);
  expect(reachedTail, "tail reachable by wheel").toBeGreaterThanOrEqual(0);
  await expect(tail).toBeInViewport();

  const code = page.getByTestId("preview-block").filter({ hasText: "F01-CODE-HORIZONTAL" }).locator("pre").first();
  const reachedCode = await wheelUntil(page, scroller, code, 40, -1);
  expect(reachedCode, "code block reachable").toBeGreaterThanOrEqual(0);
  const codeBefore = await code.evaluate(node => ({ scrollWidth: node.scrollWidth, clientWidth: node.clientWidth, scrollLeft: node.scrollLeft }));
  expect(codeBefore.scrollWidth).toBeGreaterThan(codeBefore.clientWidth);
  await code.hover();
  await page.mouse.wheel(320, 0);
  await page.waitForTimeout(150);
  const codeAfter = await code.evaluate(node => node.scrollLeft);
  expect(codeAfter).toBeGreaterThan(0);

  // Return to the top for theme/layout screenshots, using user scrolling only.
  for (let index = 0; index < 40; index += 1) {
    await scroller.hover({ position: { x: 80, y: 120 } });
    await page.mouse.wheel(0, -2500);
  }
  await page.waitForTimeout(200);
  expect((await scrollMetrics(scroller)).scrollTop).toBe(0);
  for (const theme of ["default", "cream", "dark", "glass"] as const) {
    await setTheme(page, theme);
    await page.screenshot({ path: path.join(screenshots, `f01-long-1440-${theme}.png`) });
  }
  await setTheme(page, "default");

  await page.setViewportSize({ width: 1280, height: 720 });
  await page.waitForTimeout(250);
  expect(await dialog.evaluate(node => node.getBoundingClientRect().height <= 720)).toBe(true);
  const shortViewport = await scrollMetrics(scroller);
  expect(shortViewport.clientHeight).toBeLessThan(720);
  await page.screenshot({ path: path.join(screenshots, "f01-long-1280x720.png") });
  await scroller.hover({ position: { x: 80, y: 80 } });
  await page.mouse.wheel(0, 900);
  await page.waitForTimeout(120);
  expect((await scrollMetrics(scroller)).scrollTop).toBeGreaterThan(0);

  await page.setViewportSize({ width: 390, height: 844 });
  await page.waitForTimeout(250);
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth + 1)).toBe(true);
  expect(await dialog.evaluate(node => node.getBoundingClientRect().width <= window.innerWidth)).toBe(true);
  await page.screenshot({ path: path.join(screenshots, "f01-long-390x844.png") });

  await page.setViewportSize({ width: 1440, height: 900 });
  await setTheme(page, "default");
  await page.getByTestId("edit-material-text").click();
  await expect(page.getByTestId("material-text-editor")).toBeVisible({ timeout: 30_000 });
  const firstEditor = page.getByTestId("text-editor-block").first();
  const longEdit = "F01-EDIT-SAVED " + "可编辑的长文本。".repeat(80);
  await firstEditor.fill(longEdit);
  expect(await firstEditor.inputValue()).toBe(longEdit);
  await page.getByTestId("save-material-text").click();
  await expect(page.getByTestId("material-text-editor")).toHaveCount(0, { timeout: 30_000 });
  await expect(scroller).toContainText("F01-EDIT-SAVED", { timeout: 30_000 });
  await page.screenshot({ path: path.join(screenshots, "f01-editor-saved.png") });

  // A saved text revision intentionally makes the existing retrieval index
  // stale. Rebuild it before the later citation flow uses real whole-subject
  // search; this also exercises the post-edit rebuild path.
  const catalogAfterEdit = await (await request.get(shared.base)).json();
  const reindexResponse = await request.post(`${shared.base}/knowledge/textbook-kb/index-jobs`, { data: {
    request_id: crypto.randomUUID(),
    expected_revision: catalogAfterEdit.revision,
    mode: "rebuild",
    failed_job_id: null,
  }});
  expect(reindexResponse.status(), await reindexResponse.text()).toBe(202);
  const reindexJob = (await reindexResponse.json()).job;
  expect(reindexJob?.job_id).toBeTruthy();
  await expect.poll(async () => {
    const response = await request.get(`${shared.base}/jobs/${encodeURIComponent(reindexJob.job_id)}`);
    return response.ok() ? (await response.json()).job.status : "missing";
  }, { timeout: 180_000 }).toMatch(/^(completed|failed)$/);
  expect((await (await request.get(`${shared.base}/jobs/${encodeURIComponent(reindexJob.job_id)}`)).json()).job.status).toBe("completed");

  await page.getByTestId("edit-material-text").click();
  await expect(page.getByTestId("material-text-editor")).toBeVisible({ timeout: 30_000 });
  await page.getByTestId("text-editor-block").first().fill("F01-EDIT-DISCARDED");
  await page.getByTestId("cancel-material-text").click();
  const leave = page.getByTestId("subject-draft-leave-dialog");
  await expect(leave).toBeVisible();
  await expect(page.getByTestId("subject-draft-continue")).toBeFocused();
  expect(await page.evaluate(() => document.body.style.overflow)).toBe("hidden");
  await page.getByTestId("subject-draft-continue").click();
  await expect(page.getByTestId("text-editor-block").first()).toHaveValue("F01-EDIT-DISCARDED");
  await page.getByTestId("cancel-material-text").click();
  await expect(leave).toBeVisible();
  await page.getByTestId("subject-draft-discard").click();
  await expect(page.getByTestId("material-text-editor")).toHaveCount(0);
  await expect(scroller).not.toContainText("F01-EDIT-DISCARDED");
  await expect(scroller).toContainText("F01-EDIT-SAVED");

  await closePreviewAndWait(page, "material-preview-dialog");
  expect(await page.evaluate(() => document.body.style.overflow)).toBe("");
  await expect(trigger).toBeFocused();
  expect(await page.evaluate(() => window.scrollY)).toBe(pageScrollBefore);

  fs.writeFileSync(path.join(stage, `f01-long-result-${phase}.json`), JSON.stringify({
    phase,
    layers,
    before,
    afterWheel,
    keyboard: { before: keyboardBefore, after: keyboardAfter },
    load_more: { first_reached_step: reachedMore, second_reached_step: reachedMoreAgain, final_blocks: 75 },
    tail_reached_step: reachedTail,
    code_horizontal: { before: codeBefore, after: codeAfter },
    short_viewport: shortViewport,
    editor_saved: true,
    post_edit_reindex_job: reindexJob.job_id,
    post_edit_reindex_completed: true,
    draft_continue_and_discard: true,
    body_overflow_after_close: await page.evaluate(() => document.body.style.overflow),
    trigger_focused: await trigger.evaluate(node => node === document.activeElement),
    page_scroll_before: pageScrollBefore,
    page_scroll_after: await page.evaluate(() => window.scrollY),
    page_errors: pageErrors,
    console_errors: consoleErrors.filter(line => !/favicon|ResizeObserver/i.test(line)),
    external_requests: external,
    screenshots,
  }, null, 2) + "\n");
  expect(pageErrors, pageErrors.join("\n")).toEqual([]);
  expect(consoleErrors.filter(line => !/favicon|ResizeObserver/i.test(line))).toEqual([]);
  expect(external).toEqual([]);
});

async function guardPage(page: Page, external: string[]): Promise<void> {
  const allowed = new Set(
    [bootstrap.web_port, bootstrap.backend_port, bootstrap.model_port].map(port => `127.0.0.1:${port}`),
  );
  await page.route("**/*", async route => {
    const url = new URL(route.request().url());
    if (["data:", "blob:"].includes(url.protocol) || allowed.has(url.host)) await route.continue();
    else { external.push(url.origin); await route.abort(); }
  });
}

test("F01 project merge preview scrolls through members in order", async ({ page }) => {
  test.setTimeout(240_000);
  const pageErrors: string[] = [];
  const consoleErrors: string[] = [];
  const external: string[] = [];
  page.on("pageerror", error => pageErrors.push(error.message));
  page.on("console", message => { if (message.type() === "error") consoleErrors.push(message.text()); });
  await guardPage(page, external);
  await setLanguage(page);

  await page.setViewportSize({ width: 1440, height: 900 });
  await page.goto(`/subjects/${encodeURIComponent(shared.subjectId)}?tab=materials`);
  await expect(page.getByTestId("materials-workbench")).toBeVisible({ timeout: 60_000 });
  const item = page.getByTestId("material-item").filter({ hasText: shared.projectTitle }).first();
  await expect(item).toBeVisible({ timeout: 30_000 });
  await item.getByTestId("preview-item").click();
  const dialog = page.getByTestId("material-preview-dialog");
  await expect(dialog).toBeVisible({ timeout: 60_000 });
  const scroller = previewScroller(page);
  await expect(page.getByTestId("preview-section")).toHaveCount(3, { timeout: 30_000 });
  await expect(page.getByTestId("preview-block")).toHaveCount(27, { timeout: 30_000 });
  await expect(page.getByTestId("preview-block").filter({ hasText: "F01-PROJ-A-0001" })).toHaveCount(1, { timeout: 30_000 });
  await expect(page.getByTestId("preview-block").filter({ hasText: "F01-PROJ-C-TAIL" })).toHaveCount(1, { timeout: 30_000 });
  const sectionOrder = await page.getByTestId("preview-section").evaluateAll(rows => rows.map(row => row.getAttribute("data-material-id")));
  expect(sectionOrder).toEqual(shared.projectIds);
  const before = await scrollMetrics(scroller);
  expect(before.scrollHeight).toBeGreaterThan(before.clientHeight + 500);

  const reaches: Record<string, { step: number; scrollTop: number }> = {};
  for (const label of ["A", "B", "C"]) {
    const tail = page.getByTestId("preview-block").filter({ hasText: `F01-PROJ-${label}-TAIL` }).first();
    await expect(tail).toHaveCount(1);
    const step = await wheelUntil(page, scroller, tail, 60, 1, 500);
    expect(step, `member ${label} tail reachable by wheel`).toBeGreaterThanOrEqual(0);
    await expect(tail).toBeInViewport();
    reaches[label] = { step, scrollTop: (await scrollMetrics(scroller)).scrollTop };
  }
  expect(reaches.B.scrollTop).toBeGreaterThan(reaches.A.scrollTop);
  expect(reaches.C.scrollTop).toBeGreaterThan(reaches.B.scrollTop);
  const after = await scrollMetrics(scroller);
  expect(after.scrollHeight).toBeGreaterThan(after.clientHeight + 500);
  await expect(page.getByTestId("preview-load-more")).toHaveCount(0);
  await page.screenshot({ path: path.join(screenshots, "f01-project-tail-1440.png") });

  await closePreviewAndWait(page, "material-preview-dialog");
  expect(await page.evaluate(() => document.body.style.overflow)).toBe("");
  fs.writeFileSync(path.join(stage, "f01-project-result.json"), JSON.stringify({
    section_order: sectionOrder,
    expected_order: shared.projectIds,
    before,
    after,
    reaches,
    screenshots: path.join(screenshots, "f01-project-tail-1440.png"),
    page_errors: pageErrors,
    console_errors: consoleErrors.filter(line => !/favicon|ResizeObserver/i.test(line)),
    external_requests: external,
  }, null, 2) + "\n");
  expect(pageErrors, pageErrors.join("\n")).toEqual([]);
  expect(consoleErrors.filter(line => !/favicon|ResizeObserver/i.test(line))).toEqual([]);
  expect(external).toEqual([]);
});

test("F01 citation preview starts at the cited block and preserves search state", async ({ page }) => {
  test.setTimeout(240_000);
  const pageErrors: string[] = [];
  const consoleErrors: string[] = [];
  const external: string[] = [];
  page.on("pageerror", error => pageErrors.push(error.message));
  page.on("console", message => { if (message.type() === "error") consoleErrors.push(message.text()); });
  await guardPage(page, external);
  await setLanguage(page);

  await page.setViewportSize({ width: 1440, height: 900 });
  await page.goto(`/subjects/${encodeURIComponent(shared.subjectId)}?tab=study`);
  await expect(page.getByTestId("subject-search")).toBeVisible({ timeout: 30_000 });
  await page.getByTestId("subject-search-kind").selectOption("textbook");
  await page.getByTestId("subject-search-input").fill("F01-CITE-TARGET-0040 引用定位目标");
  await page.getByTestId("subject-search-submit").click();
  const result = page.getByTestId("subject-search-result").filter({ hasText: "F01-CITE-TARGET-0040" }).first();
  await expect(result).toBeVisible({ timeout: 30_000 });
  const resultCount = await page.getByTestId("subject-search-result").count();
  const source = result.getByTestId("subject-search-source").first();
  await source.click();

  const dialog = page.getByTestId("subject-search-source-dialog");
  await expect(dialog).toBeVisible({ timeout: 60_000 });
  const cited = dialog.locator('[data-cited="true"]');
  await expect(cited).toHaveAttribute("data-block-id", shared.citationBlockId, { timeout: 30_000 });
  const citedBlockId = await cited.getAttribute("data-block-id");
  await expect(cited).toContainText("F01-CITE-TARGET-0040");
  const scroller = previewScroller(page);
  const before = await scrollMetrics(scroller);
  expect(before.scrollHeight).toBeGreaterThan(before.clientHeight + 100);
  await page.screenshot({ path: path.join(screenshots, "f01-citation-target-1440.png") });

  const more = page.getByTestId("preview-load-more");
  const reachedMore = await wheelUntil(page, scroller, more, 35);
  expect(reachedMore, "citation preview load-more reachable by wheel").toBeGreaterThanOrEqual(0);
  const countBeforeMore = await page.getByTestId("preview-block").count();
  await more.click();
  await expect.poll(() => page.getByTestId("preview-block").count(), { timeout: 30_000 }).toBeGreaterThan(countBeforeMore);
  const tail = page.getByTestId("preview-block").filter({ hasText: "F01-LONG-END-MARKER" }).first();
  const reachedTail = await wheelUntil(page, scroller, tail, 35);
  expect(reachedTail, "citation preview tail reachable by wheel").toBeGreaterThanOrEqual(0);
  await expect(tail).toBeInViewport();
  await page.screenshot({ path: path.join(screenshots, "f01-citation-tail-1440.png") });

  await closePreviewAndWait(page, "subject-search-source-dialog");
  expect(await page.evaluate(() => document.body.style.overflow)).toBe("");
  await expect(source).toBeFocused();
  await expect(page.getByTestId("subject-search-input")).toHaveValue("F01-CITE-TARGET-0040 引用定位目标");
  await expect(page.getByTestId("subject-search-kind")).toHaveValue("textbook");
  await expect(page.getByTestId("subject-search-result")).toHaveCount(resultCount);

  fs.writeFileSync(path.join(stage, "f01-citation-result.json"), JSON.stringify({
    citation_block_id: shared.citationBlockId,
    cited_block_id: citedBlockId,
    result_count: resultCount,
    before,
    load_more_reached_step: reachedMore,
    count_before_more: countBeforeMore,
    tail_reached_step: reachedTail,
    search_state_preserved: true,
    focus_returned: await source.evaluate(node => node === document.activeElement),
    body_overflow_after_close: await page.evaluate(() => document.body.style.overflow),
    page_errors: pageErrors,
    console_errors: consoleErrors.filter(line => !/favicon|ResizeObserver/i.test(line)),
    external_requests: external,
  }, null, 2) + "\n");
  expect(pageErrors, pageErrors.join("\n")).toEqual([]);
  expect(consoleErrors.filter(line => !/favicon|ResizeObserver/i.test(line))).toEqual([]);
  expect(external).toEqual([]);
});

test("F01 short, loading, empty, error and non-bare states keep their layout", async ({ page, request }) => {
  test.setTimeout(240_000);
  const pageErrors: string[] = [];
  const consoleErrors: string[] = [];
  const external: string[] = [];
  page.on("pageerror", error => pageErrors.push(error.message));
  page.on("console", message => { if (message.type() === "error") consoleErrors.push(message.text()); });
  await guardPage(page, external);
  await setLanguage(page);

  await page.setViewportSize({ width: 1440, height: 900 });
  await page.goto(`/subjects/${encodeURIComponent(shared.subjectId)}?tab=materials`);
  await expect(page.getByTestId("materials-workbench")).toBeVisible({ timeout: 60_000 });
  const row = page.getByTestId("material-row").filter({ hasText: "f01-short-material.txt" }).first();
  await expect(row).toBeVisible({ timeout: 30_000 });

  await row.getByTestId("preview-material").click();
  await expect(page.getByTestId("material-preview-dialog")).toBeVisible({ timeout: 60_000 });
  const scroller = previewScroller(page);
  await expect(scroller).toContainText("F01-SHORT-ONLY", { timeout: 30_000 });
  const shortMetrics = await scrollMetrics(scroller);
  expect(shortMetrics.scrollHeight).toBeLessThanOrEqual(shortMetrics.clientHeight + 2);
  await page.screenshot({ path: path.join(screenshots, "f01-short-material.png") });
  await closePreviewAndWait(page, "material-preview-dialog");

  // A conventional non-bare dialog keeps its own scroll body and must not be
  // changed into the bare flex chain.
  await chooseMaterialAction(row, "edit-material-presentation");
  const editor = page.getByTestId("material-presentation-editor");
  await expect(editor).toBeVisible();
  const nonBare = await editor.evaluate(node => {
    const children = Array.from(node.children) as HTMLElement[];
    const body = children.find(child => getComputedStyle(child).overflowY === "auto") ?? null;
    return body ? { overflowY: getComputedStyle(body).overflowY, display: getComputedStyle(body).display } : null;
  });
  expect(nonBare?.overflowY).toBe("auto");
  await page.getByTestId("material-presentation-close").click();
  await expect(editor).toHaveCount(0);

  const previewPattern = new RegExp(`/materials/${shared.shortId}/text-preview`);
  await page.route(previewPattern, async route => {
    await new Promise(resolve => setTimeout(resolve, 900));
    await route.continue();
  });
  await row.getByTestId("preview-material").click();
  await expect(page.getByTestId("material-preview-dialog")).toBeVisible({ timeout: 60_000 });
  await expect(page.getByTestId("material-text-preview")).toContainText("加载中…");
  await expect(previewScroller(page)).toContainText("F01-SHORT-ONLY", { timeout: 30_000 });
  await page.screenshot({ path: path.join(screenshots, "f01-loading-state.png") });
  await closePreviewAndWait(page, "material-preview-dialog");
  await page.unroute(previewPattern);

  const template = await (await request.get(
    `${shared.base}/materials/${encodeURIComponent(shared.shortId)}/text-preview?limit=100`,
  )).json();
  await page.route(previewPattern, async route => {
    await route.fulfill({
      status: 200,
      contentType: "application/json",
      body: JSON.stringify({ ...template, blocks: [], total_blocks: 0, total_chars: 0, next_cursor: null, status: "available", edit_available: false }),
    });
  });
  await row.getByTestId("preview-material").click();
  await expect(page.getByTestId("material-preview-dialog")).toBeVisible({ timeout: 60_000 });
  await expect(page.getByTestId("material-text-preview")).toContainText("没有可显示的正文块。", { timeout: 30_000 });
  await page.screenshot({ path: path.join(screenshots, "f01-empty-state.png") });
  await closePreviewAndWait(page, "material-preview-dialog");
  await page.unroute(previewPattern);

  await page.route(previewPattern, async route => {
    await route.fulfill({
      status: 500,
      contentType: "application/json",
      body: JSON.stringify({ detail: "F01 synthetic preview failure" }),
    });
  });
  await row.getByTestId("preview-material").click();
  await expect(page.getByTestId("material-preview-dialog")).toBeVisible({ timeout: 60_000 });
  await expect(page.getByTestId("material-text-preview").getByRole("alert")).toContainText("F01 synthetic preview failure", { timeout: 30_000 });
  await page.screenshot({ path: path.join(screenshots, "f01-error-state.png") });
  await closePreviewAndWait(page, "material-preview-dialog");
  await page.unroute(previewPattern);

  expect(await page.evaluate(() => document.body.style.overflow)).toBe("");
  const expectedSynthetic500 = consoleErrors.filter(line => /Failed to load resource: the server responded with a status of 500/.test(line));
  const unexpectedConsoleErrors = consoleErrors.filter(line => !/favicon|ResizeObserver/i.test(line) && !expectedSynthetic500.includes(line));
  fs.writeFileSync(path.join(stage, "f01-state-result.json"), JSON.stringify({
    short_metrics: shortMetrics,
    non_bare_body: nonBare,
    loading_state: true,
    empty_state: true,
    error_state: true,
    expected_synthetic_500_console_errors: expectedSynthetic500.length,
    body_overflow_after_close: await page.evaluate(() => document.body.style.overflow),
    page_errors: pageErrors,
    console_errors: unexpectedConsoleErrors,
    external_requests: external,
  }, null, 2) + "\n");
  expect(pageErrors, pageErrors.join("\n")).toEqual([]);
  expect(unexpectedConsoleErrors, unexpectedConsoleErrors.join("\n")).toEqual([]);
  expect(external).toEqual([]);
});

test("F01 mobile touch scrolls the real preview body", async ({ browser }) => {
  test.setTimeout(240_000);
  const external: string[] = [];
  const origin = `http://127.0.0.1:${bootstrap.web_port}`;
  const context = await browser.newContext({
    viewport: { width: 390, height: 844 },
    hasTouch: true,
    isMobile: true,
    locale: "zh-CN",
    baseURL: origin,
    acceptDownloads: true,
  });
  const page = await context.newPage();
  const pageErrors: string[] = [];
  page.on("pageerror", error => pageErrors.push(error.message));
  await context.route("**/*", async route => {
    const url = new URL(route.request().url());
    const allowed = new Set([bootstrap.web_port, bootstrap.backend_port, bootstrap.model_port].map(port => `127.0.0.1:${port}`));
    if (["data:", "blob:"].includes(url.protocol) || allowed.has(url.host)) await route.continue();
    else { external.push(url.origin); await route.abort(); }
  });
  await context.addInitScript(() => localStorage.setItem("deeptutor-language", "zh"));
  try {
    await page.goto(`${origin}/subjects/${encodeURIComponent(shared.subjectId)}?tab=materials`);
    await expect(page.getByTestId("materials-workbench")).toBeVisible({ timeout: 60_000 });
    const row = page.getByTestId("material-row").filter({ hasText: "f01-long-material.txt" }).first();
    await expect(row).toBeVisible({ timeout: 30_000 });
    await row.getByTestId("preview-material").tap();
    await expect(page.getByTestId("material-preview-dialog")).toBeVisible({ timeout: 60_000 });
    const scroller = previewScroller(page);
    await expect(scroller).toContainText("F01-LONG-SEG-0002", { timeout: 30_000 });
    expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth + 1)).toBe(true);
    expect(await page.getByTestId("material-preview-dialog").evaluate(node => node.getBoundingClientRect().width <= window.innerWidth)).toBe(true);
    const before = await scrollMetrics(scroller);

    const cdp = await context.newCDPSession(page);
    await cdp.send("Emulation.setTouchEmulationEnabled", { enabled: true, maxTouchPoints: 1 });
    await cdp.send("Input.dispatchTouchEvent", {
      type: "touchStart",
      touchPoints: [{ x: 195, y: 700, id: 1, radiusX: 8, radiusY: 8, force: 1 }],
    });
    for (let y = 660; y >= 280; y -= 38) {
      await cdp.send("Input.dispatchTouchEvent", {
        type: "touchMove",
        touchPoints: [{ x: 195, y, id: 1, radiusX: 8, radiusY: 8, force: 1 }],
      });
      await page.waitForTimeout(38);
    }
    await cdp.send("Input.dispatchTouchEvent", { type: "touchEnd", touchPoints: [] });
    await page.waitForTimeout(500);
    const after = await scrollMetrics(scroller);
    expect(after.scrollTop, JSON.stringify({ before, after })).toBeGreaterThan(0);
    expect(after.scrollWidth, "vertical body does not gain horizontal overflow").toBeLessThanOrEqual(after.clientWidth + 1);
    await page.screenshot({ path: path.join(screenshots, "f01-touch-390-default.png") });
    await page.evaluate(() => document.documentElement.classList.add("dark"));
    await page.waitForTimeout(180);
    await page.screenshot({ path: path.join(screenshots, "f01-touch-390-dark.png") });
    await page.getByTestId("material-preview-close").tap();
    await expect(page.getByTestId("material-preview-dialog")).toHaveCount(0);
    expect(await page.evaluate(() => document.body.style.overflow)).toBe("");

    fs.writeFileSync(path.join(stage, "f01-touch-result.json"), JSON.stringify({
      viewport: { width: 390, height: 844 },
      has_touch: true,
      method: "Chromium CDP Input.dispatchTouchEvent; trusted touchStart/touchMove/touchEnd",
      before,
      after,
      body_overflow_after_close: await page.evaluate(() => document.body.style.overflow),
      page_errors: pageErrors,
      external_requests: external,
      screenshots: [
        path.join(screenshots, "f01-touch-390-default.png"),
        path.join(screenshots, "f01-touch-390-dark.png"),
      ],
    }, null, 2) + "\n");
    expect(pageErrors, pageErrors.join("\n")).toEqual([]);
    expect(external).toEqual([]);
  } finally {
    await context.close();
  }
});
