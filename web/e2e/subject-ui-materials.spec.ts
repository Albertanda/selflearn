import { expect, test } from "@playwright/test";
import fs from "node:fs";
import path from "node:path";

import {
  chooseMaterialAction,
  chooseMemberAction,
  chooseProjectAction,
} from "./helpers/subject-ui";

const stage = process.env.S15_EVIDENCE_DIR!;
const bootstrap = JSON.parse(fs.readFileSync(process.env.S15_BOOTSTRAP_FILE!, "utf8"));
const screenshots = path.join(stage, "screenshots");
fs.mkdirSync(screenshots, {recursive: true});
const fixtureDir = path.join(__dirname, "fixtures");

const NOTES = [
  "# UI2 notes",
  "",
  "UI2 NOTES ORIGINAL",
  "",
  "$$u_t + u u_x - \\alpha u_{xx} = 0$$",
  "",
  "A long line for the wide preview: " + "x".repeat(180),
  "",
].join("\n");

async function setTheme(page: any, theme: "default" | "cream" | "dark" | "glass"): Promise<void> {
  await page.evaluate((value: string) => {
    document.documentElement.classList.remove("dark", "theme-glass", "theme-snow");
    if (value === "dark") document.documentElement.classList.add("dark");
    if (value === "default") document.documentElement.classList.add("theme-snow");
    if (value === "glass") document.documentElement.classList.add("dark", "theme-glass");
  }, theme);
}

async function waitTerminalJobs(request: any, base: string): Promise<void> {
  await expect.poll(async () => {
    const payload = await (await request.get(`${base}/jobs?kind=retrieval_index&limit=100`)).json();
    return payload.items.some((job: any) => ["queued", "running"].includes(job.status)) ? "running" : "idle";
  }, {timeout: 180_000}).toBe("idle");
}

test("UI-2 materials menus, project order, wide preview and draft boundaries", async ({page, request}) => {
  test.setTimeout(900_000);
  const pageErrors: string[] = [];
  const consoleErrors: string[] = [];
  const external: string[] = [];
  const writes: string[] = [];
  let collectWrites = false;
  const allowed = new Set(
    [bootstrap.web_port, bootstrap.backend_port, bootstrap.model_port].map(port => `127.0.0.1:${port}`),
  );
  page.on("pageerror", error => pageErrors.push(error.message));
  page.on("console", message => {
    if (message.type() === "error") consoleErrors.push(message.text());
  });
  page.on("request", event => {
    const url = new URL(event.url());
    if (collectWrites && event.method() !== "GET" && url.pathname.startsWith("/api/v1/subjects")) {
      writes.push(`${event.method()} ${url.pathname}`);
    }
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
    multipart: {name: "SUB-UI2 资料工作台", term: "2026秋", description: "ui2 materials flow"},
  });
  expect(created.ok()).toBeTruthy();
  const subjectId = (await created.json()).subject.id as string;
  const base = `/api/v1/subjects/${encodeURIComponent(subjectId)}`;
  let revision = (await (await request.get(base)).json()).revision as string;

  const notes = Buffer.from(NOTES, "utf8");
  const notesUpload = await request.post(`${base}/materials/upload`, {multipart: {
    files: {name: "ui2-notes.md", mimeType: "text/markdown", buffer: notes},
    kind: "textbook", request_id: crypto.randomUUID(), expected_revision: revision,
  }});
  expect(notesUpload.ok()).toBeTruthy();
  revision = (await (await request.get(base)).json()).revision as string;

  const assignmentFiles = [
    {name: "ui2-homework-a.jpg", mimeType: "image/jpeg", buffer: fs.readFileSync(path.join(fixtureDir, "pde-fix-assignment.jpg"))},
    {name: "ui2-homework-b.png", mimeType: "image/png", buffer: fs.readFileSync(path.join(fixtureDir, "document-recognition-asset.png"))},
    {name: "ui2-homework-c.png", mimeType: "image/png", buffer: Buffer.from(
      "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII=",
      "base64",
    )},
  ];
  const assignmentIds: string[] = [];
  for (const file of assignmentFiles) {
    revision = (await (await request.get(base)).json()).revision as string;
    const uploaded = await request.post(`${base}/materials/upload`, {multipart: {
      files: file as any,
      kind: "assignment", request_id: crypto.randomUUID(), expected_revision: revision,
    }});
    const uploadBody = await uploaded.text();
    expect(uploaded.ok(), uploadBody).toBeTruthy();
    assignmentIds.push((JSON.parse(uploadBody).materials[0].material_id as string));
    await waitTerminalJobs(request, base);
  }
  expect(assignmentIds).toHaveLength(3);

  const meta = await (await request.get(`${base}/material-items`)).json();
  const itemResponse = await request.post(`${base}/material-items`, {data: {
    kind: "assignment",
    title: "作业1 三图",
    note: "第一行项目备注\n第二行项目备注\n第三行默认折叠",
    material_ids: assignmentIds,
    expected_meta_revision: meta.revision,
    request_id: crypto.randomUUID(),
  }});
  expect(itemResponse.status()).toBe(201);
  const project = (await itemResponse.json()).item;

  await page.goto("/settings/appearance");
  await page.getByRole("button", {name: "中文", exact: true}).first().click();
  await expect(page.locator("html")).toHaveAttribute("lang", "zh");
  await page.waitForTimeout(600);
  await page.goto(`/subjects/${encodeURIComponent(subjectId)}?tab=materials`);
  await expect(page.getByTestId("materials-workbench")).toBeVisible({timeout: 60_000});
  await expect(page.getByTestId("material-row")).toHaveCount(1, {timeout: 60_000});
  await expect(page.getByTestId("material-item")).toHaveCount(1);

  // The type filter is one dropdown, and the project stays collapsed until
  // its own toggle is used.
  const item = page.getByTestId("material-item").filter({hasText: "作业1 三图"}).first();
  await expect(item.getByTestId("item-member")).toHaveCount(0);
  await page.getByTestId("material-kind-filter").click();
  await expect(page.getByTestId("material-kind-filter-menu")).toBeVisible();
  await page.getByTestId("material-kind-textbook").click();
  await expect(page.getByTestId("material-row")).toHaveCount(1, {timeout: 30_000});
  await expect(page.getByTestId("material-kind-filter-value")).toHaveText("教材");
  await page.getByTestId("material-kind-filter").click();
  await page.getByTestId("material-kind-all").click();
  await expect(page.getByTestId("material-row")).toHaveCount(1, {timeout: 30_000});

  // Menu keyboard: disabled project movement is skipped; Escape restores the
  // trigger and the portal is not clipped by a row/overflow parent.
  const projectTrigger = item.getByTestId("project-more");
  await projectTrigger.focus();
  await page.keyboard.press("Enter");
  const projectMenu = page.getByTestId("project-more-menu");
  await expect(projectMenu).toBeVisible();
  await expect(projectTrigger).toHaveAttribute("aria-expanded", "true");
  await expect(projectMenu).toHaveAttribute("role", "menu");
  await expect(projectMenu.getByTestId("edit-project")).toBeFocused();
  await page.keyboard.press("ArrowDown");
  await expect(projectMenu.getByTestId("dissolve-project")).toBeFocused();
  await page.keyboard.press("Home");
  await expect(projectMenu.getByTestId("edit-project")).toBeFocused();
  await page.keyboard.press("End");
  await expect(projectMenu.getByTestId("dissolve-project")).toBeFocused();
  await expect(projectMenu.getByTestId("move-project-up")).toHaveAttribute("aria-disabled", "true");
  expect(await page.evaluate(() => {
    const menu = document.querySelector('[data-testid="project-more-menu"]') as HTMLElement | null;
    if (!menu) return false;
    const rect = menu.getBoundingClientRect();
    const style = getComputedStyle(menu);
    return style.position === "fixed"
      && style.backgroundColor !== "rgba(0, 0, 0, 0)"
      && Number(style.zIndex) === 69
      && rect.left >= 0 && rect.top >= 0
      && rect.right <= window.innerWidth && rect.bottom <= window.innerHeight;
  })).toBe(true);
  await page.screenshot({path: path.join(screenshots, "ui2-project-menu-1440.png")});
  await page.keyboard.press("Escape");
  await expect(projectMenu).toHaveCount(0);
  await expect(projectTrigger).toBeFocused();

  // Outside pointer closes the menu without activating an action.
  await projectTrigger.click();
  await expect(projectMenu).toBeVisible();
  await page.getByTestId("materials-workbench").click({position: {x: 4, y: 4}});
  await expect(projectMenu).toHaveCount(0);

  // Notes are collapsed to a summary with an explicit expander.
  await expect(item.getByTestId("project-note-text")).toContainText("第三行默认折叠");
  await item.getByTestId("project-note-toggle").click();
  await expect(item.getByTestId("project-note-toggle")).toHaveAttribute("aria-expanded", "true");

  // Members respect the stored array order and can be reordered by the menu.
  await item.getByTestId("toggle-item").click();
  await expect(item.getByTestId("item-member")).toHaveCount(3);
  const beforeOrder = await item.getByTestId("item-member").evaluateAll(rows => rows.map(row => row.getAttribute("data-material-id")));
  expect(beforeOrder).toEqual(assignmentIds);
  await chooseMemberAction(item.getByTestId("item-member").first(), "move-member-down");
  await expect.poll(async () => item.getByTestId("item-member").first().getAttribute("data-material-id")).toBe(assignmentIds[1]);
  const afterOrder = await item.getByTestId("item-member").evaluateAll(rows => rows.map(row => row.getAttribute("data-material-id")));
  expect(afterOrder).toEqual([assignmentIds[1], assignmentIds[0], assignmentIds[2]]);

  // The group preview concatenates sections in the same member order.
  await item.getByTestId("preview-item").click();
  const preview = page.getByTestId("material-preview");
  await expect(preview).toBeVisible({timeout: 60_000});
  await expect(preview.getByTestId("preview-section")).toHaveCount(3, {timeout: 60_000});
  const sectionOrder = await preview.getByTestId("preview-section").evaluateAll(rows => rows.map(row => row.getAttribute("data-material-id")));
  expect(sectionOrder).toEqual(afterOrder);
  await page.screenshot({path: path.join(screenshots, "ui2-project-preview-1440.png")});
  await page.getByTestId("material-preview-close").click();
  await expect(preview).toHaveCount(0);

  // Delete one project member outside the UI. The project row must keep the
  // missing member explicit, and the group preview must show a placeholder
  // rather than silently presenting a complete group.
  const missingId = assignmentIds[2];
  const catalogBeforeDelete = await (await request.get(base)).json();
  const materialRows = await (await request.get(`${base}/materials?limit=100`)).json();
  const missingRecord = materialRows.items.find((row: any) => row.material_id === missingId);
  expect(missingRecord).toBeTruthy();
  const deleted = await request.delete(`${base}/materials/${missingId}`, {data: {
    request_id: crypto.randomUUID(),
    expected_revision: catalogBeforeDelete.revision,
    expected_material_revision: missingRecord.revision,
  }});
  expect(deleted.ok()).toBeTruthy();
  await waitTerminalJobs(request, base);
  await page.reload();
  await expect(page.getByTestId("materials-workbench")).toBeVisible({timeout: 60_000});
  const missingItem = page.getByTestId("material-item").filter({hasText: "作业1 三图"}).first();
  await expect(missingItem.getByTestId("item-missing-warning")).toBeVisible({timeout: 30_000});
  await expect(missingItem.getByTestId("toggle-item")).toHaveAttribute("aria-expanded", "false");
  await missingItem.getByTestId("toggle-item").click();
  await expect(missingItem.getByTestId("missing-item-member")).toHaveCount(1);
  await missingItem.getByTestId("preview-item").click();
  const missingPreview = page.getByTestId("material-preview");
  await expect(missingPreview.getByTestId("preview-missing-members")).toContainText("1", {timeout: 60_000});
  await expect(missingPreview.getByTestId("preview-placeholder").filter({hasText: "该文件已删除"})).toBeVisible();
  await expect(missingPreview.getByTestId("preview-section")).toHaveCount(3);
  await expect(missingPreview.locator(`[data-testid="preview-section"][data-material-id="${missingId}"]`).getByRole("link", {name: "下载原件"})).toHaveCount(0);
  await page.screenshot({path: path.join(screenshots, "ui2-project-missing-member.png")});
  await page.getByTestId("material-preview-close").click();
  await expect(missingPreview).toHaveCount(0);

  // A member removal only ungroups the original; it does not delete it.
  await chooseMemberAction(missingItem.getByTestId("item-member").last(), "remove-item-member");
  await expect(missingItem.getByTestId("item-member")).toHaveCount(1, {timeout: 30_000});
  await expect(page.getByTestId("material-row")).toHaveCount(2, {timeout: 30_000});

  // File row: preview and more are the only persistent actions (plus the
  // state-specific retrieval recovery entry when present).
  const notesRow = page.getByTestId("material-row").filter({hasText: "ui2-notes.md"}).first();
  await expect(notesRow.getByTestId("preview-material")).toBeVisible();
  await expect(notesRow.getByTestId("material-more")).toBeVisible();
  await expect(notesRow.getByTestId("material-index-state")).toContainText("检索索引");
  await expect(notesRow.getByRole("button", {name: "已有解析"})).toHaveCount(0);

  // Downloads remain authenticated attachments and do not trigger draft
  // confirmation. The menu is the file-row entry for the original.
  const downloading = page.waitForEvent("download");
  await chooseMaterialAction(notesRow, "download-material");
  expect((await downloading).suggestedFilename()).toBe("ui2-notes.md");
  await expect(page.getByTestId("subject-draft-leave-dialog")).toHaveCount(0);

  // Metadata menu action keeps both fields and writes only on save.
  await chooseMaterialAction(notesRow, "edit-material-presentation");
  await expect(page.getByTestId("material-presentation-editor")).toBeVisible();
  await page.getByTestId("material-display-name").fill("UI2 笔记");
  await page.getByTestId("material-note").fill("两行备注\n第二行");
  await page.getByTestId("save-material-presentation").click();
  await expect(page.getByTestId("material-primary-name").filter({hasText: "UI2 笔记"})).toBeVisible({timeout: 30_000});
  const editedRow = page.getByTestId("material-row").filter({hasText: "UI2 笔记"}).first();
  await expect(editedRow.getByTestId("material-note-text")).toContainText("两行备注");

  // Wide preview: a single dialog, local scroll body, body scroll lock and
  // scoped draft confirmation above the business layer.
  collectWrites = true;
  await editedRow.getByTestId("preview-material").click();
  const previewDialog = page.getByTestId("material-preview-dialog");
  await expect(previewDialog).toBeVisible({timeout: 60_000});
  await expect(page.getByRole("dialog")).toHaveCount(1);
  expect(await page.evaluate(() => document.body.style.overflow)).toBe("hidden");
  expect(await page.evaluate(() => {
    const dialog = document.querySelector('[data-testid="material-preview-dialog"]') as HTMLElement | null;
    const backdrop = dialog?.closest('.fixed') as HTMLElement | null;
    return backdrop ? Number(getComputedStyle(backdrop).zIndex) : -1;
  })).toBe(65);
  await expect(page.getByTestId("material-text-preview")).toContainText("UI2 NOTES ORIGINAL");
  await expect(page.getByTestId("material-text-preview").locator(".katex").first()).toBeVisible({timeout: 30_000});
  const previewWidth = await previewDialog.evaluate(node => node.getBoundingClientRect().width);
  expect(previewWidth).toBeGreaterThan(900);
  await page.setViewportSize({width: 390, height: 844});
  await page.waitForTimeout(200);
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth + 1)).toBe(true);
  expect(await previewDialog.evaluate(node => node.getBoundingClientRect().width <= window.innerWidth)).toBe(true);
  await page.screenshot({path: path.join(screenshots, "ui2-preview-390.png")});
  await page.setViewportSize({width: 1440, height: 900});

  // Editing switches view inside the same dialog. Close -> Continue preserves
  // the draft; Close -> Discard is the only path that closes it.
  await page.getByTestId("edit-material-text").click();
  await expect(page.getByTestId("material-text-editor")).toBeVisible();
  await expect(page.getByTestId("material-text-preview")).toBeVisible();
  await page.getByTestId("text-editor-block").first().fill("UI2 UNSAVED BODY");
  await page.getByTestId("material-preview-close").click();
  const leave = page.getByTestId("subject-draft-leave-dialog");
  await expect(leave).toBeVisible();
  expect(await page.evaluate(() => {
    const dialog = document.querySelector('[data-testid="subject-draft-leave-dialog"]') as HTMLElement | null;
    return dialog ? Number(getComputedStyle(dialog.parentElement as HTMLElement).zIndex) : -1;
  })).toBe(70);
  await expect(page.getByTestId("subject-draft-continue")).toBeFocused();
  expect(await page.evaluate(() => document.body.style.overflow)).toBe("hidden");
  await page.keyboard.press("Escape");
  await expect(leave).toHaveCount(0);
  await expect(page.getByTestId("text-editor-block").first()).toHaveValue("UI2 UNSAVED BODY");
  await page.getByTestId("material-preview-close").click();
  await expect(leave).toBeVisible();
  await page.getByTestId("subject-draft-discard").click();
  await expect(previewDialog).toHaveCount(0);
  await expect(page.getByTestId("subject-draft-leave-dialog")).toHaveCount(0);
  await page.waitForTimeout(250);
  expect(await page.evaluate(() => document.body.style.overflow)).toBe("");
  await expect(editedRow.getByTestId("preview-material")).toBeFocused();
  collectWrites = false;
  expect(writes).toEqual([]);

  // Reopening reads the unchanged effective body; discarding a draft never
  // adopts or writes it.
  await editedRow.getByTestId("preview-material").click();
  await expect(page.getByTestId("material-text-preview")).toContainText("UI2 NOTES ORIGINAL");
  await expect(page.getByTestId("material-text-preview")).not.toContainText("UI2 UNSAVED BODY");
  await page.getByTestId("material-preview-close").click();

  // The same preview shell exposes retrieval chunks through the more menu,
  // without a second request implementation or an index rebuild.
  await chooseMaterialAction(editedRow, "view-chunks");
  await expect(page.getByTestId("material-text-preview")).toHaveAttribute("data-preview-mode", "chunks");
  await expect(page.getByTestId("material-preview").getByTestId("preview-chunk").first()).toBeVisible({timeout: 30_000});
  await page.getByTestId("material-preview-close").click();
  await expect(page.getByTestId("material-preview")).toHaveCount(0);

  // The task summary is a compact count with a separate history surface.
  await expect(page.getByTestId("material-task-summary")).toBeVisible();
  await expect(page.getByTestId("material-task-counts")).toContainText("已完成");
  await page.getByTestId("material-tasks-toggle").click();
  await expect(page.getByTestId("material-task-history")).toBeVisible();
  await page.getByTestId("material-tasks-toggle").click();
  await expect(page.getByTestId("material-task-history")).toHaveCount(0);

  // Four themes x three widths on the affected workbench. The menu remains
  // portaled and each view is free of page-level horizontal overflow.
  for (const width of [1440, 1024, 390]) {
    await page.setViewportSize({width, height: width === 390 ? 844 : 900});
    await page.waitForTimeout(250);
    for (const theme of ["default", "cream", "dark", "glass"] as const) {
      await setTheme(page, theme);
      await page.waitForTimeout(250);
      expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth + 1)).toBe(true);
      await page.screenshot({path: path.join(screenshots, `materials-${width}-${theme}.png`), fullPage: false});
    }
  }
  await page.setViewportSize({width: 1440, height: 900});
  await setTheme(page, "default");

  // Project edit and dissolve retain the original semantics: dissolve only
  // ungroups, while all three originals remain as ordinary material rows.
  await chooseProjectAction(item, "edit-project");
  await expect(page.getByTestId("material-item-editor")).toBeVisible();
  await page.getByTestId("project-title").fill("作业1 三图改");
  await page.getByTestId("project-note").fill("更新后的项目备注");
  await page.getByTestId("save-project").click();
  const renamed = page.getByTestId("material-item").filter({hasText: "作业1 三图改"}).first();
  await expect(renamed).toBeVisible({timeout: 30_000});
  page.once("dialog", dialog => void dialog.accept());
  await chooseProjectAction(renamed, "dissolve-project");
  await expect(page.getByTestId("material-item")).toHaveCount(0, {timeout: 30_000});
  await expect(page.getByTestId("material-row")).toHaveCount(3, {timeout: 30_000});

  // Delete still requires the existing explicit confirmation and applies the
  // existing revision checks; cancel is a no-op.
  const deleteTarget = page.getByTestId("material-row").filter({hasText: "ui2-notes.md"}).first();
  const deletedMaterialId = await deleteTarget.getAttribute("data-material-id");
  page.once("dialog", dialog => void dialog.dismiss());
  await chooseMaterialAction(deleteTarget, "delete-material");
  await expect(page.getByTestId("material-row")).toHaveCount(3);
  page.once("dialog", dialog => void dialog.accept());
  await chooseMaterialAction(deleteTarget, "delete-material");
  await expect(page.getByTestId("material-row")).toHaveCount(2, {timeout: 30_000});
  expect((await request.get(`${base}/materials/${deletedMaterialId}/file`)).status()).toBe(409);

  // UI-only route mock for the full task-status vocabulary. The main flow
  // above used real jobs; this isolated surface proves queued/running/failed/
  // interrupted/completed are not collapsed into one status and that history
  // still pages without replacing the live-attention rows.
  const job = (jobId: string, status: string, extra: Record<string, unknown> = {}) => ({
    job_id: jobId,
    subject_id: subjectId,
    revision: `jobrev-${jobId}`,
    kind: "retrieval_index",
    status,
    phase: status,
    progress: {processed: 0, total: 1, unit: "files"},
    source_revision: "src-1",
    source_set: [{material_id: assignmentIds[0], material_revision: "r1", sha256: "a".repeat(64)}],
    error: null,
    retryable: false,
    can_retry: false,
    can_cancel: false,
    cancel_requested: false,
    attempt: 1,
    created_at: "2026-11-02T00:00:00Z",
    updated_at: "2026-11-02T00:00:01Z",
    coverage: null,
    diagnostics: [],
    diagnostics_overflow: 0,
    stop_reason: null,
    ...extra,
  });
  const firstPage = {
    items: [
      job("job-queued", "queued", {can_cancel: true}),
      job("job-running", "running", {can_cancel: true}),
      job("job-failed", "failed", {
        error: {code: "workbench_embedding_unavailable", message: "嵌入服务暂不可用", retryable: true},
        can_retry: true,
      }),
      job("job-interrupted", "interrupted", {
        can_retry: true,
        stop_reason: {code: "worker_interrupted", action: "retry", message: "工作线程中断，可重试"},
      }),
      ...Array.from({length: 96}, (_, index) => job(`job-completed-${index}`, "completed")),
    ],
    next_cursor: "jobs-page-2",
    revision: "jobs-r1",
    meta_revision: "meta-1",
  };
  const secondPage = {
    items: [job("job-completed", "completed")],
    next_cursor: null,
    revision: "jobs-r1",
    meta_revision: "meta-1",
  };
  await page.route("**/jobs**", async route => {
    const url = new URL(route.request().url());
    if (url.searchParams.get("kind") !== "retrieval_index") {
      await route.fallback();
      return;
    }
    const cursor = url.searchParams.get("cursor");
    await route.fulfill({status: 200, contentType: "application/json", body: JSON.stringify(cursor === "jobs-page-2" ? secondPage : firstPage)});
  });
  await page.reload();
  await expect(page.getByTestId("materials-workbench")).toBeVisible({timeout: 60_000});
  await expect(page.getByTestId("material-task-counts")).toContainText("进行中 2");
  await expect(page.getByTestId("material-task-counts")).toContainText("需处理 2");
  await expect(page.getByTestId("material-task-counts")).toContainText("已完成 96");
  await expect(page.getByTestId("material-task-attention").getByTestId("index-job-status")).toHaveCount(4);
  await expect(page.getByTestId("index-job-error")).toContainText("嵌入服务暂不可用");
  await expect(page.getByTestId("index-job-stop-reason")).toContainText("工作线程中断");
  await expect(page.getByTestId("cancel-job")).toHaveCount(2);
  await expect(page.getByTestId("retry-job")).toHaveCount(2);
  await page.getByTestId("material-tasks-toggle").click();
  await expect(page.getByTestId("material-task-history")).toContainText("已完成");
  await page.getByTestId("load-more-jobs").click();
  await expect(page.getByTestId("material-task-counts")).toContainText("已完成 97");
  await expect(page.getByTestId("load-more-jobs")).toHaveCount(0);
  await page.unroute("**/jobs**");
  await page.reload();
  await expect(page.getByTestId("materials-workbench")).toBeVisible({timeout: 60_000});

  // English copy of the affected materials surface.
  await page.goto("/settings/appearance");
  await page.getByRole("button", {name: "English", exact: true}).first().click();
  await expect(page.locator("html")).toHaveAttribute("lang", "en");
  await page.waitForTimeout(500);
  await page.goto(`/subjects/${encodeURIComponent(subjectId)}?tab=materials`);
  await expect(page.getByTestId("materials-workbench")).toContainText("Materials", {timeout: 60_000});
  await expect(page.getByTestId("material-task-summary")).toContainText("completed");
  await page.screenshot({path: path.join(screenshots, "materials-en-1440.png")});
  await page.goto("/settings/appearance");
  await page.getByRole("button", {name: "中文", exact: true}).first().click();

  const consoleNoisePattern = /favicon|ResizeObserver|Failed to load sessions TypeError: Failed to fetch/i;
  const expectedReloadNoise = consoleErrors.filter(line => consoleNoisePattern.test(line));
  const unexpectedConsoleErrors = consoleErrors.filter(line => !consoleNoisePattern.test(line));
  fs.writeFileSync(path.join(stage, "ui2-materials-result.json"), JSON.stringify({
    subject_id: subjectId,
    item_id: project.item_id,
    assignment_ids: assignmentIds,
    member_order_after_move: afterOrder,
    preview_section_order: sectionOrder,
    member_removed_without_delete: true,
    project_dissolved_originals_kept: true,
    delete_cancel_noop: true,
    delete_confirmed: true,
    menu_keyboard_focus: true,
    outside_close: true,
    wide_preview: previewWidth,
    mobile_preview_fits: true,
    draft_continue_and_discard: true,
    pure_open_writes: writes,
    external_requests: external,
    page_errors: pageErrors,
    console_errors: unexpectedConsoleErrors,
    known_reload_aborted_session_fetches: expectedReloadNoise.length,
  }, null, 2) + "\n");
  expect(external).toEqual([]);
  expect(pageErrors).toEqual([]);
  // Full page reloads intentionally abort the in-flight sidebar session
  // listing in this fixture; keep every other console error.
  expect(unexpectedConsoleErrors).toEqual([]);
});
