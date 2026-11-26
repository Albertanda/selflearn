import {expect, test} from "@playwright/test";
import {randomUUID} from "node:crypto";
import fs from "node:fs";
import path from "node:path";

test("preview follows new published text while protecting drafts; upload never indexes", async ({page, request}) => {
  test.setTimeout(240_000);
  const errors: string[] = [];
  page.on("pageerror", error => errors.push(error.message));
  const created = await (await request.post("/api/v1/subjects", {multipart: {name: "识别版本刷新回归", term: "2026"}})).json();
  const id = created.subject.id;
  const base = `/api/v1/subjects/${encodeURIComponent(id)}`;
  const uploaded = await request.post(`${base}/materials/upload`, {multipart: {
    files: {name: "refresh.pdf", mimeType: "application/pdf", buffer: fs.readFileSync(path.join(__dirname, "fixtures/document-recognition.pdf"))},
    kind: "textbook", request_id: randomUUID(), expected_revision: (await (await request.get(base)).json()).revision,
  }});
  expect(uploaded.status(), await uploaded.text()).toBe(202);
  const mid = (await uploaded.json()).materials[0].material_id;
  const material = `${base}/materials/${mid}`;
  await expect.poll(async () => {
    const jobs = (await (await request.get(`${base}/jobs?kind=document_prepare`)).json()).items;
    return jobs.find((j: any) => j.source_set.some((s: any) => s.material_id === mid))?.status;
  }, {timeout: 90_000}).toBe("completed");
  const beforeJobs = (await (await request.get(`${base}/jobs`)).json()).items;
  expect(beforeJobs.some((j: any) => ["retrieval_index", "study_index"].includes(j.kind))).toBe(false);
  await page.goto(`/subjects/${encodeURIComponent(id)}?tab=materials`);
  await page.getByTestId("material-row").filter({hasText: "refresh.pdf"}).getByTestId("preview-material").click();
  const panel = page.getByTestId("material-text-preview");
  const first = panel.getByTestId("document-page-1");
  await expect(first).toBeVisible();
  async function externalEdit(text: string) {
    const v = await (await request.get(`${material}/document-preview?limit=30`)).json();
    const result = await request.post(`${material}/pages/review`, {data: {
      request_id: randomUUID(), expected_material_revision: v.material_revision,
      expected_source_sha256: v.source_sha256, expected_parse_revision: v.parse_revision,
      expected_effective_text_signature: v.effective_text_signature, locator: {page: 1},
      action: "edit_and_confirm", blocks: [{text}],
    }});
    expect(result.status(), await result.text()).toBe(200);
  }
  // Another tab / backend publication changes content without changing file revision.
  await externalEdit("NEW PUBLISHED PAGE $x_0^2$");
  await expect(first.getByTestId("document-page-text")).toContainText("NEW PUBLISHED PAGE", {timeout: 20_000});
  // Changed whole-text blocks intentionally lose exact page attribution. The
  // current edited body must still be visible beside the reference page view.
  await panel.getByTestId("edit-material-text").click();
  await panel.getByTestId("text-editor-block").first().fill("SAVED THROUGH WHOLE TEXT EDITOR");
  await panel.getByTestId("save-material-text").click();
  await expect(panel.getByTestId("current-edited-text-notice")).toBeVisible();
  await expect(panel.getByTestId("preview-block").first()).toContainText("SAVED THROUGH WHOLE TEXT EDITOR");
  await panel.getByTestId("edit-material-text").click();
  const editor = panel.getByTestId("text-editor-block").first();
  await editor.fill("UNSAVED LOCAL DRAFT");
  await externalEdit("NEWER EXTERNAL PAGE");
  await expect(panel.getByTestId("page-review-message")).toContainText(/已更新|has changed/, {timeout: 20_000});
  await expect(editor).toHaveValue("UNSAVED LOCAL DRAFT");
  // Exercise the stale-write guard; stale drafts must not overwrite publication.
  await panel.getByTestId("save-material-text").click();
  await expect(panel.getByTestId("text-editor-error")).toBeVisible();
  expect(JSON.stringify(await (await request.get(`${material}/text-preview`)).json())).toContain("NEWER EXTERNAL PAGE");
  await page.screenshot({path: path.join(process.env.S15_EVIDENCE_DIR!, "preview-refresh-draft.png")});
  expect(errors).toEqual([]);
});

test("ordinary KB accepts repeated uploads and only explicit indexing creates a task", async ({request}) => {
  const name = `manual-${randomUUID().slice(0, 8)}`;
  const created = await request.post("/api/v1/knowledge/create", {multipart: {
    name, rag_provider: "llamaindex", files: {name: "a.txt", mimeType: "text/plain", buffer: Buffer.from("First document")},
  }});
  expect(created.status(), await created.text()).toBe(200);
  expect((await created.json()).task_id).toBeNull();
  for (const file of ["b.txt", "c.txt"]) {
    const result = await request.post(`/api/v1/knowledge/${name}/upload`, {multipart: {
      files: {name: file, mimeType: "text/plain", buffer: Buffer.from(`Second document ${file}`)},
    }});
    expect(result.status(), await result.text()).toBe(200);
    expect((await result.json()).task_id).toBeNull();
  }
  const build = await request.post(`/api/v1/knowledge/${name}/reindex`);
  expect(build.status(), await build.text()).toBe(200);
  expect((await build.json()).task_id).toBeTruthy();
});

test("DeepSeek engine settings save modes and never echo credentials", async ({page, request}) => {
  await page.goto("/settings/document-parsing");
  await page.getByRole("button", {name: /^DeepSeek/}).click();
  const panel = page.getByTestId("deepseek-parser-settings");
  await expect(panel).toBeVisible();
  await panel.locator('input[type="password"]').fill("synthetic-parser-test-secret");
  await panel.getByRole("button", {name: /^(Save|保存)$/}).click();
  await expect(panel.locator('input[type="password"]')).toHaveValue("");
  await panel.locator("select").selectOption("rich_layout_recognition");
  await expect.poll(async () => {
    const result = await request.get("/api/v1/settings/document-parsing");
    const body = await result.json();
    expect(JSON.stringify(body)).not.toContain("synthetic-parser-test-secret");
    return body.engines.deepseek.purpose;
  }).toBe("rich_layout_recognition");
  await page.reload();
  await expect(panel.locator("select")).toHaveValue("rich_layout_recognition");
  // Return the isolated runner to its prior built-in engine.
  await request.put("/api/v1/settings/document-parsing", {data: {engine: "text_only", engines: {deepseek: {api_token: ""}}}});
});
