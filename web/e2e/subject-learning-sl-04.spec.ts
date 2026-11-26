import { expect, test, type APIRequestContext, type Page } from "@playwright/test";
import crypto from "node:crypto";
import fs from "node:fs";
import path from "node:path";

const API = "/api/v1";

function observe(page: Page): {errors: string[]; consoleErrors: string[]; external: string[]} {
  const errors: string[] = [];
  const consoleErrors: string[] = [];
  const external: string[] = [];
  page.on("pageerror", error => errors.push(error.message));
  page.on("console", message => { if (message.type() === "error") consoleErrors.push(message.text()); });
  return {errors, consoleErrors, external};
}

async function guard(page: Page, observations: {external: string[]}): Promise<void> {
  const bootstrap = JSON.parse(fs.readFileSync(process.env.S15_BOOTSTRAP_FILE!, "utf8"));
  const allowed = new Set([bootstrap.web_port, bootstrap.backend_port, bootstrap.model_port].map(port => `127.0.0.1:${port}`));
  await page.route("**/*", async route => {
    const url = new URL(route.request().url());
    if (["data:", "blob:"].includes(url.protocol) || allowed.has(url.host)) await route.continue();
    else { observations.external.push(url.origin); await route.abort(); }
  });
}

async function setLanguage(page: Page, language: "zh" | "en"): Promise<void> {
  await page.addInitScript(value => localStorage.setItem("deeptutor-language", value), language);
  await page.goto("/settings/appearance");
  const label = language === "zh" ? "中文" : "English";
  const button = page.getByRole("button", {name: label, exact: true}).first();
  if (await button.isVisible().catch(() => false)) await button.click();
  await expect(page.locator("html")).toHaveAttribute("lang", language);
}

async function createSubject(request: APIRequestContext): Promise<{id: string; base: string}> {
  const created = await request.post(`${API}/subjects`, {
    multipart: {name: `SL04 课程科目 ${Date.now().toString(36).slice(-5)}`, term: "2026秋", description: "SL-04 browser acceptance"},
  });
  expect(created.ok(), await created.text()).toBeTruthy();
  const id = (await created.json()).subject.id as string;
  return {id, base: `${API}/subjects/${encodeURIComponent(id)}`};
}

async function upload(request: APIRequestContext, base: string, name: string, text: string, kind = "textbook"): Promise<any> {
  const revision = (await (await request.get(base)).json()).revision as string;
  const response = await request.post(`${base}/materials/upload`, {
    multipart: {
      files: {name, mimeType: "text/plain", buffer: Buffer.from(text, "utf8")},
      kind,
      request_id: crypto.randomUUID(),
      expected_revision: revision,
    },
  });
  expect(response.status(), await response.text()).toBe(202);
  return response.json();
}

async function waitJob(request: APIRequestContext, base: string, jobId: string, timeout = 120_000): Promise<any> {
  await expect.poll(async () => {
    const response = await request.get(`${base}/jobs/${encodeURIComponent(jobId)}`);
    return response.ok() ? (await response.json()).job.status : "missing";
  }, {timeout}).toMatch(/^(completed|failed)$/);
  return (await (await request.get(`${base}/jobs/${encodeURIComponent(jobId)}`)).json()).job;
}

async function course(request: APIRequestContext, base: string): Promise<any> {
  return (await request.get(`${base}/learning/course`)).json();
}

async function createNode(request: APIRequestContext, base: string, title: string, parentId: string | null = null): Promise<{id: string; tree: any}> {
  const tree = await course(request, base);
  const created = await request.post(`${base}/learning/course/commands`, {
    data: {
      request_id: crypto.randomUUID(),
      expected_revision: tree.revision,
      commands: [{action: "create", parent_id: parentId, title, node_kind: parentId ? "section" : "chapter"}],
    },
  });
  expect(created.status(), await created.text()).toBe(200);
  const body = await created.json();
  const node = body.nodes.find((row: any) => row.title === title);
  return {id: node.id, tree: body};
}

async function semantics(request: APIRequestContext, base: string, commands: Array<Record<string, unknown>>): Promise<any> {
  const current = await (await request.get(`${base}/learning/material-semantics`)).json();
  const result = await request.post(`${base}/learning/material-semantics/commands`, {
    data: {request_id: crypto.randomUUID(), expected_revision: current.revision, commands},
  });
  expect(result.status(), await result.text()).toBe(200);
  return result.json();
}

async function item(request: APIRequestContext, base: string, title: string, materialId: string, kind = "textbook"): Promise<any> {
  const current = await (await request.get(`${base}/material-items`)).json();
  const created = await request.post(`${base}/material-items`, {
    data: {request_id: crypto.randomUUID(), expected_meta_revision: current.revision, kind, title, note: "", material_ids: [materialId]},
  });
  expect(created.status(), await created.text()).toBe(201);
  return created.json();
}

async function noOverflow(page: Page): Promise<boolean> {
  return page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth + 1);
}

for (const language of ["zh", "en"] as const) {
test(`SL-04 course tree, upload binding, role inheritance and stale rebind (${language})`, async ({page, request}) => {
  test.setTimeout(360_000);
  const stage = path.join(process.env.S15_EVIDENCE_DIR!, "browser", language);
  fs.mkdirSync(stage, {recursive: true});
  const observations = observe(page);
  await guard(page, observations);
  await setLanguage(page, language);
  const subject = await createSubject(request);
  await page.setViewportSize({width: 1440, height: 1000});
  await page.goto(`/subjects/${encodeURIComponent(subject.id)}?tab=materials`);
  await expect(page.getByTestId("subject-shell")).toBeVisible();

  // Start with no directory: the material surface is usable and the outline
  // explicitly says it is empty.
  await expect(page.getByTestId("course-outline-empty")).toBeVisible();
  await expect(page.getByTestId("subject-tabs").getByRole("tab")).toHaveCount(5);

  // Build two roots and a child through the real outline editor.
  await page.getByTestId("course-edit-toggle").click();
  await page.getByTestId("course-add-root").click();
  await page.getByTestId("course-new-root-input").fill("第一章");
  await page.getByTestId("course-new-root-input").press("Enter");
  await expect(page.getByRole("button", {name: "第一章"})).toBeVisible();
  await page.getByTestId("course-add-root").click();
  await page.getByTestId("course-new-root-input").fill("第二章");
  await page.getByTestId("course-new-root-input").press("Enter");
  await expect(page.getByRole("button", {name: "第二章"})).toBeVisible();
  await page.locator('[data-testid^="course-add-child-"]').first().click();
  await page.getByTestId("course-new-input").fill("1.1");
  await page.getByTestId("course-new-input").press("Enter");
  await expect(page.getByRole("button", {name: "1.1"})).toBeVisible();
  await page.getByTestId("course-edit-toggle").click();

  const tree = await course(request, subject.base);
  const first = tree.nodes.find((row: any) => row.title === "第一章");
  const child = tree.nodes.find((row: any) => row.title === "1.1");
  expect(first && child).toBeTruthy();

  // Upload the primary textbook through the advanced upload fields. The file
  // upload and the semantic attach are separate commits; this test waits for
  // both and then checks the projected role/binding.
  const fileName = "主教材-课程.txt";
  await page.getByTestId("open-upload").click();
  await page.getByTestId("material-file-input").setInputFiles({name: fileName, mimeType: "text/plain", buffer: Buffer.from("第一页\n第二章内容\n", "utf8")});
  await expect(page.getByTestId("material-upload-dialog")).toBeVisible();
  await page.getByTestId("upload-advanced").locator("summary").click();
  await page.getByTestId("upload-role").selectOption("primary");
  await page.getByTestId("upload-course-node").selectOption(child.id);
  await page.getByTestId("confirm-upload").click();
  await expect(page.getByTestId("material-upload-dialog")).toBeHidden({timeout: 120_000});
  const listed = await (await request.get(`${subject.base}/materials`)).json();
  const primaryMaterial = listed.items.find((row: any) => row.filename === fileName);
  expect(primaryMaterial).toBeTruthy();
  expect(primaryMaterial.learning.role).toBe("primary");
  expect(primaryMaterial.learning.bindings[0].course_node_id).toBe(child.id);
  await expect(page.locator(`[data-material-id="${primaryMaterial.material_id}"] [data-testid="material-role"]`)).toHaveAttribute("data-role-source", "explicit");

  // Filtering preserves the URL and narrows the material projection.
  await page.getByRole("button", {name: "1.1"}).click();
  await expect(page).toHaveURL(new RegExp(`course=${child.id}`));
  await expect(page.locator(`[data-material-id="${primaryMaterial.material_id}"]`)).toBeVisible();
  await page.reload();
  await expect(page).toHaveURL(new RegExp(`course=${child.id}`));
  await expect(page.locator(`[data-material-id="${primaryMaterial.material_id}"]`)).toBeVisible();

  // Project role inheritance is visible in the material projection; the file
  // then explicitly overrides it, and can be restored to inheritance.
  const inheritedUpload = await upload(request, subject.base, "参考讲义.txt", "参考资料\n");
  await waitJob(request, subject.base, inheritedUpload.job.job_id);
  const inheritedId = inheritedUpload.materials[0].material_id;
  const project = await item(request, subject.base, "参考项目", inheritedId);
  await semantics(request, subject.base, [{action: "set_project_role", item_id: project.item.item_id, role: "reference"}]);
  await page.goto(`/subjects/${encodeURIComponent(subject.id)}?tab=materials`);
  await expect(page).not.toHaveURL(/course=/);
  const projectRow = page.locator('[data-testid="material-item"]').filter({hasText: "参考项目"});
  const inheritedRow = page.locator(`[data-material-id="${inheritedId}"]`);
  await projectRow.getByTestId("toggle-item").click();
  await expect(inheritedRow.locator('[data-testid="material-role"]')).toHaveAttribute("data-role-source", "inherited");
  await semantics(request, subject.base, [{action: "set_role", material_id: inheritedId, role: "primary"}]);
  await page.reload();
  await page.locator('[data-testid="material-item"]').filter({hasText: "参考项目"}).getByTestId("toggle-item").click();
  await expect(inheritedRow.locator('[data-testid="material-role"]')).toHaveAttribute("data-role-source", "explicit");
  await semantics(request, subject.base, [{action: "set_role", material_id: inheritedId, role: null}]);
  await page.reload();
  await page.locator('[data-testid="material-item"]').filter({hasText: "参考项目"}).getByTestId("toggle-item").click();
  await expect(inheritedRow.locator('[data-testid="material-role"]')).toHaveAttribute("data-role-source", "inherited");

  // A range binding becomes stale when the bound text changes; a whole binding
  // remains current. The filter must not show stale content, and an explicit
  // rebind restores it.
  const staleUpload = await upload(request, subject.base, "范围旧材料.txt", "旧页\n");
  await waitJob(request, subject.base, staleUpload.job.job_id);
  const staleId = staleUpload.materials[0].material_id;
  await page.reload();
  const staleRow = page.locator(`[data-material-id="${staleId}"]`);
  await staleRow.getByTestId("material-more").click();
  await page.getByTestId("edit-material-presentation").click();
  await page.getByTestId("material-range-bindings").locator("summary").click();
  await page.getByTestId("material-range-add").click();
  await page.getByTestId("material-range-row").getByRole("combobox").first().selectOption(first.id);
  await page.getByTestId("material-range-type").selectOption("text_range");
  await page.getByTestId("material-range-start").fill("0");
  await page.getByTestId("material-range-end").fill("1");
  await page.getByTestId("save-material-semantics").click();
  await expect(page.getByTestId("material-semantics-message")).toBeVisible();
  await page.getByTestId("material-chapter-select").selectOption(first.id);
  await page.getByTestId("save-material-semantics").click();
  await expect.poll(async () => (await (await request.get(`${subject.base}/learning/material-semantics`)).json()).materials[staleId].bindings.length).toBe(2);
  await page.getByTestId("material-presentation-close").click();
  const preview = await request.get(`${subject.base}/materials/${staleId}/text-preview?limit=100`);
  expect(preview.status(), await preview.text()).toBe(200);
  const previewBody = await preview.json();
  const saved = await request.put(`${subject.base}/materials/${staleId}/text-revisions`, {
    data: {
      request_id: crypto.randomUUID(),
      expected_text_revision: previewBody.text_revision,
      expected_material_revision: staleUpload.materials[0].revision,
      base_signature: previewBody.effective_text_signature,
      blocks: [{id: previewBody.blocks[0].id, text: "已改正文", source_block_id: previewBody.blocks[0].source_block_id ?? null}],
    },
  });
  expect(saved.status(), await saved.text()).toBe(200);
  await page.reload();
  await expect(staleRow.locator('[data-testid="material-binding-stale"]')).toBeVisible();
  await page.getByRole("button", {name: "第一章"}).click();
  await expect(staleRow).toBeVisible();
  // Clear the filter by navigating to the canonical all-materials URL rather
  // than racing a URL update with the outline's initial data fetch.
  await page.goto(`/subjects/${encodeURIComponent(subject.id)}?tab=materials`);
  await expect(staleRow).toBeVisible();
  await staleRow.getByTestId("material-more").click();
  await page.getByTestId("edit-material-presentation").click();
  await page.getByTestId("material-range-bindings").locator("summary").click();
  await page.getByTestId("material-range-rebind").click();
  await page.getByTestId("save-material-semantics").click();
  await expect(page.getByTestId("material-semantics-message")).toBeVisible();
  await page.getByTestId("material-presentation-close").click();
  await page.reload();
  await expect(page.locator(`[data-material-id="${staleId}"] [data-testid="material-binding-stale"]`)).toHaveCount(0);
  await page.getByRole("button", {name: "第一章"}).click();
  await expect(page.locator(`[data-material-id="${staleId}"]`)).toBeVisible();

  // Old deep links still canonicalise to the existing five-tab shell.
  await page.goto(`/subjects/${encodeURIComponent(subject.id)}?tab=knowledge`);
  await expect(page).toHaveURL(/tab=materials/);
  await expect(page.getByTestId("subject-tabs").getByRole("tab")).toHaveCount(5);
  expect(observations.errors, observations.errors.join("\n")).toEqual([]);
  expect(observations.consoleErrors, observations.consoleErrors.join("\n")).toEqual([]);
  expect(observations.external).toEqual([]);
  await page.screenshot({path: path.join(stage, "sl04-course-role-filter.png"), fullPage: false});
});
}

test("SL-04 responsive drawer, themes, English and dirty-close protection", async ({page, request}) => {
  test.setTimeout(300_000);
  const stage = path.join(process.env.S15_EVIDENCE_DIR!, "browser", "responsive");
  fs.mkdirSync(stage, {recursive: true});
  const observations = observe(page);
  await guard(page, observations);
  await setLanguage(page, "zh");
  const subject = await createSubject(request);
  const node = await createNode(request, subject.base, "移动章节");
  const uploaded = await upload(request, subject.base, "移动资料.txt", "移动端资料\n");
  await waitJob(request, subject.base, uploaded.job.job_id);
  await page.setViewportSize({width: 390, height: 844});
  await page.goto(`/subjects/${encodeURIComponent(subject.id)}?tab=study&course=${node.id}`);
  await expect(page.getByTestId("subject-shell")).toBeVisible();
  await expect(page.getByTestId("course-outline-open")).toBeVisible();
  await page.getByTestId("course-outline-open").click();
  await expect(page.getByTestId("course-outline-drawer")).toBeVisible();
  await expect(page.getByTestId("course-outline-drawer").getByText("移动章节")).toBeVisible();
  await page.waitForTimeout(500);
  await page.screenshot({path: path.join(stage, "sl04-mobile-drawer-open.png"), fullPage: false});
  await page.getByRole("button", {name: "移动章节"}).click();
  await expect(page.getByTestId("course-outline-drawer")).toBeHidden();
  await expect(page).toHaveURL(new RegExp("course=" + node.id));
  expect(await noOverflow(page)).toBeTruthy();
  await page.screenshot({path: path.join(stage, "sl04-mobile-drawer.png"), fullPage: false});

  for (const theme of ["light", "dark", "glass", "auto"] as const) {
    await page.evaluate(value => {
      document.documentElement.classList.remove("dark", "theme-glass", "theme-snow");
      if (value === "dark") document.documentElement.classList.add("dark");
      if (value === "light") document.documentElement.classList.add("theme-snow");
      if (value === "glass") document.documentElement.classList.add("dark", "theme-glass");
    }, theme);
    if (theme === "auto") await page.emulateMedia({colorScheme: "dark"});
    expect(await noOverflow(page)).toBeTruthy();
  }

  await page.setViewportSize({width: 1440, height: 1000});
  await page.reload();
  await expect(page.getByTestId("course-outline")).toBeVisible();
  await expect(page.getByTestId("subject-tabs").getByRole("tab")).toHaveCount(5);
  await page.getByRole("button", {name: "收起目录"}).click();
  await expect(page.getByTestId("course-outline-expand")).toBeVisible();
  await page.getByTestId("course-outline-expand").click();
  await expect(page.getByTestId("course-outline")).toBeVisible();

  await page.getByTestId("course-outline").getByTestId("course-edit-toggle").click();
  await page.getByTestId("course-outline").getByTestId("course-add-root").click();
  await page.getByTestId("course-new-root-input").fill("归档节点");
  await page.getByTestId("course-new-root-input").press("Enter");
  await expect(page.getByRole("button", {name: "归档节点"})).toBeVisible();
  await page.getByTestId("course-outline").getByTestId("course-edit-toggle").click();

  // Dirty upload draft is protected by the existing subject leave dialog.
  await page.goto(`/subjects/${encodeURIComponent(subject.id)}?tab=materials`);
  await page.getByTestId("open-upload").click();
  await page.getByTestId("material-file-input").setInputFiles({name: "未保存.txt", mimeType: "text/plain", buffer: Buffer.from("draft", "utf8")});
  await expect(page.getByTestId("material-upload-dialog")).toBeVisible();
  await page.getByTestId("material-upload-close").click();
  await expect(page.getByTestId("subject-draft-leave-dialog")).toBeVisible();
  await page.getByTestId("subject-draft-continue").click();
  await expect(page.getByTestId("material-upload-dialog")).toBeVisible();
  await page.getByTestId("material-upload-cancel").click();
  await page.getByTestId("subject-draft-discard").click();
  await expect(page.getByTestId("material-upload-dialog")).toBeHidden();

  await setLanguage(page, "en");
  await page.goto(`/subjects/${encodeURIComponent(subject.id)}?tab=materials&course=${node.id}`);
  await expect(page.getByTestId("subject-tabs")).toContainText("Materials");
  await expect(page.getByTestId("course-outline")).toBeVisible();
  expect(await noOverflow(page)).toBeTruthy();
  expect(observations.errors, observations.errors.join("\n")).toEqual([]);
  expect(observations.consoleErrors, observations.consoleErrors.join("\n")).toEqual([]);
  expect(observations.external).toEqual([]);
  await page.screenshot({path: path.join(stage, "sl04-responsive.png"), fullPage: false});
});

test("SL-04 recover semantic failures and edit ranges without duplicate commits", async ({page, request}) => {
  test.setTimeout(360_000);
  const subject = await createSubject(request);
  const first = await createNode(request, subject.base, "Range chapter");
  await page.goto(`/subjects/${encodeURIComponent(subject.id)}?tab=materials`);
  await expect(page.getByTestId("subject-shell")).toBeVisible();
  let fail = true;
  await page.route(`**${subject.base}/learning/material-semantics/commands`, async route => {
    if (fail) { fail = false; await route.fulfill({status: 503, contentType: "application/json", body: JSON.stringify({detail: "synthetic failure"})}); }
    else await route.continue();
  });
  await page.getByTestId("open-upload").click();
  await page.getByTestId("material-file-input").setInputFiles({name: "retry.txt", mimeType: "text/plain", buffer: Buffer.from("synthetic")});
  await page.getByTestId("upload-advanced").locator("summary").click();
  await page.getByTestId("upload-role").selectOption("primary");
  await page.getByTestId("confirm-upload").click();
  await expect(page.getByTestId("upload-semantics-retry")).toBeVisible({timeout: 120_000});
  await page.getByTestId("upload-semantics-retry").click();
  await expect(page.getByTestId("material-upload-dialog")).toBeHidden();
  const materials = (await (await request.get(`${subject.base}/materials`)).json()).items;
  expect(materials.filter((row: any) => row.filename === "retry.txt")).toHaveLength(1);
  const materialId = materials.find((row: any) => row.filename === "retry.txt").material_id;
  await expect.poll(async () => { const r = await request.get(`${subject.base}/materials/${materialId}/text-preview?limit=100`); return r.ok() ? (await r.json()).blocks?.length : 0; }, {timeout: 120_000}).toBeGreaterThan(0);
  await page.locator(`[data-material-id="${materialId}"]`).getByTestId("material-more").click();
  await page.getByTestId("edit-material-presentation").click();
  await page.getByTestId("material-range-bindings").locator("summary").click();
  await page.getByTestId("material-range-add").click();
  await page.getByTestId("material-range-type").selectOption("slide");
  await page.getByTestId("material-range-number").fill("2");
  await page.getByTestId("material-range-type").selectOption("time_range");
  await page.getByTestId("material-range-start").fill("100");
  await page.getByTestId("material-range-end").fill("1000");
  await page.getByTestId("material-range-type").selectOption("text_range");
  await page.getByTestId("material-range-start").fill("0");
  await page.getByTestId("material-range-end").fill("1");
  await page.getByTestId("save-material-semantics").click();
  await expect(page.getByTestId("material-semantics-message")).toBeVisible();
  let current = await (await request.get(`${subject.base}/learning/material-semantics`)).json();
  expect(current.materials[materialId].bindings[0].source_scope.locator).toEqual({kind: "text_range", start: 0, end: 1});
  await page.getByTestId("material-range-remove").click();
  await page.getByTestId("save-material-semantics").click();
  await expect.poll(async () => (await (await request.get(`${subject.base}/learning/material-semantics`)).json()).materials[materialId].bindings.length).toBe(0);
  await page.getByTestId("material-presentation-close").click();
  fail = true;
  await page.getByTestId("new-project").click();
  await page.getByTestId("project-title").fill("Retry project");
  await page.getByTestId("project-role").selectOption("reference");
  await page.getByTestId("save-project").click();
  await expect(page.getByTestId("material-item-editor").getByRole("alert")).toBeVisible();
  await page.getByTestId("save-project").click();
  await expect(page.getByTestId("material-item-editor")).toBeHidden();
  const items = (await (await request.get(`${subject.base}/material-items`)).json()).items;
  expect(items.filter((row: any) => row.title === "Retry project")).toHaveLength(1);
  current = await (await request.get(`${subject.base}/learning/material-semantics`)).json();
  expect(current.projects[items.find((row: any) => row.title === "Retry project").item_id].role).toBe("reference");
  expect(first.id).toBeTruthy();
});

test("SL-04 2000-node outline stays usable on desktop and mobile", async ({page, request}) => {
  test.setTimeout(240_000);
  const subject = await createSubject(request);
  await page.route(`**${subject.base}/learning/structure`, async route => {
    const response = await route.fetch();
    const body = await response.json();
    body.course.nodes = Array.from({length: 2000}, (_, index) => ({
      id: `cnd_${index.toString(16).padStart(32, "0")}`, parent_id: null,
      title: `Chapter ${index + 1}`, order: index, node_kind: "chapter", revision: "1".repeat(64),
    }));
    await route.fulfill({response, json: body});
  });
  await page.setViewportSize({width: 1440, height: 900});
  await page.goto(`/subjects/${encodeURIComponent(subject.id)}?tab=materials`);
  await expect(page.getByTestId("course-outline")).toBeVisible({timeout: 90_000});
  await expect(page.getByText("Chapter 2000", {exact: true})).toHaveCount(1);
  await page.getByTestId("course-filter-unclassified").click();
  await expect(page).toHaveURL(/course=unclassified/);
  await page.setViewportSize({width: 390, height: 844});
  await page.getByTestId("course-outline-open").click();
  await expect(page.getByTestId("course-outline-drawer").getByTestId("course-filter-all")).toBeVisible();
  await page.getByTestId("course-outline-drawer").getByTestId("course-filter-all").click();
  await expect(page).not.toHaveURL(/course=/);
  expect(await noOverflow(page)).toBeTruthy();
  const stage = path.join(process.env.S15_EVIDENCE_DIR!, "browser", "stress");
  fs.mkdirSync(stage, {recursive: true});
  await page.screenshot({path: path.join(stage, "2000-mobile.png")});
});

test("SL-04 move nodes and explicitly reparent bindings on deletion", async ({page, request}) => {
  test.setTimeout(240_000);
  const subject = await createSubject(request);
  const parent = await createNode(request, subject.base, "Parent");
  const target = await createNode(request, subject.base, "Target");
  const child = await createNode(request, subject.base, "Child", parent.id);
  const uploaded = await upload(request, subject.base, "tree.txt", "source");
  const materialId = uploaded.materials[0].material_id;
  await semantics(request, subject.base, [{action: "set_bindings", material_id: materialId, bindings: [{course_node_id: parent.id, source_scope: {kind: "whole"}}]}]);
  await page.goto(`/subjects/${encodeURIComponent(subject.id)}?tab=materials`);
  await page.getByTestId("course-edit-toggle").click();
  await page.getByTestId(`course-move-parent-${child.id}`).selectOption(target.id);
  await expect.poll(async () => (await course(request, subject.base)).nodes.find((n: any) => n.id === child.id).parent_id).toBe(target.id);
  await page.getByTestId(`course-delete-${parent.id}`).click();
  await expect(page.getByTestId("course-delete-conflict")).toBeVisible();
  expect((await course(request, subject.base)).nodes.some((n: any) => n.id === parent.id)).toBe(true);
  await page.getByTestId("course-binding-target").selectOption(target.id);
  await page.getByTestId("course-delete-rebind").click();
  await expect.poll(async () => (await course(request, subject.base)).nodes.some((n: any) => n.id === parent.id)).toBe(false);
  const current = await (await request.get(`${subject.base}/learning/material-semantics`)).json();
  expect(current.materials[materialId].bindings[0].course_node_id).toBe(target.id);
});

test("SL-04 partial upload applies semantics to successful batches once", async ({page, request}) => {
  test.setTimeout(240_000);
  const subject = await createSubject(request);
  await page.goto(`/subjects/${encodeURIComponent(subject.id)}?tab=materials`);
  let count = 0;
  await page.route(`**${subject.base}/materials/upload`, async route => {
    count += 1;
    if (count === 2) await route.fulfill({status: 503, contentType: "application/json", body: JSON.stringify({detail: "synthetic batch failure"})});
    else await route.continue();
  });
  await page.getByTestId("open-upload").click();
  await page.getByTestId("material-file-input").setInputFiles([
    {name: "batch-a.txt", mimeType: "text/plain", buffer: Buffer.from("A")},
    {name: "batch-b.txt", mimeType: "text/plain", buffer: Buffer.from("B")},
  ]);
  await page.getByTestId("classification-row").nth(0).getByRole("combobox").selectOption("textbook");
  await page.getByTestId("classification-row").nth(1).getByRole("combobox").selectOption("assignment");
  await page.getByTestId("upload-advanced").locator("summary").click();
  await page.getByTestId("upload-role").selectOption("reference");
  await page.getByTestId("confirm-upload").click();
  await expect(page.getByTestId("classification-row")).toHaveCount(1, {timeout: 120_000});
  let rows = (await (await request.get(`${subject.base}/materials`)).json()).items;
  expect(rows).toHaveLength(1);
  expect(rows[0].learning.role).toBe("reference");
  await page.getByTestId("confirm-upload").click();
  await expect(page.getByTestId("material-upload-dialog")).toBeHidden({timeout: 120_000});
  rows = (await (await request.get(`${subject.base}/materials`)).json()).items;
  expect(rows.map((row: any) => row.filename).sort()).toEqual(["batch-a.txt", "batch-b.txt"]);
  expect(rows.every((row: any) => row.learning.role === "reference")).toBe(true);
});
