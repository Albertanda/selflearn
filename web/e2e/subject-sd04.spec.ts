import {expect, test} from "@playwright/test";
import {randomUUID} from "node:crypto";
import fs from "node:fs";
import path from "node:path";
import {openDocumentRecognition} from "./helpers/subject-ui";

const stage = process.env.S15_EVIDENCE_DIR!;
const fixture = path.join(__dirname, "fixtures", "sd04-73.pdf");

test("SD04 full preview reaches page 73 and confirms/edits only one page", async ({page, request}) => {
  test.setTimeout(300_000);
  const errors: string[] = [];
  page.on("pageerror", error => errors.push(error.message));
  const created = await (await request.post("/api/v1/subjects", {
    multipart: {name: "SD04 预览", term: "2026"},
  })).json();
  const id = created.subject.id as string;
  const base = `/api/v1/subjects/${encodeURIComponent(id)}`;
  const bytes = fs.readFileSync(fixture);
  const uploaded = await request.post(`${base}/materials/upload`, {multipart: {
    files: {name: "sd04-73.pdf", mimeType: "application/pdf", buffer: bytes},
    kind: "textbook", request_id: randomUUID(),
    expected_revision: (await (await request.get(base)).json()).revision,
  }});
  expect(uploaded.status(), await uploaded.text()).toBe(202);
  const mid = (await uploaded.json()).materials[0].material_id as string;
  await expect.poll(async () => {
    const status = await request.get(`${base}/materials/${mid}/document-status`);
    return (await status.json()).status;
  }, {timeout: 120_000}).toMatch(/available|error|absent/);
  await expect.poll(async () => {
    const jobs = (await (await request.get(`${base}/jobs?kind=document_prepare&limit=20`)).json()).items;
    return jobs.find((job: any) => job.source_set.some((source: any) => source.material_id === mid))?.status;
  }, {timeout: 120_000}).toMatch(/completed|failed/);
  const modelBefore = (await (await request.get(`${process.env.S15_MODEL_ORIGIN}/md/requests`)).json()).requests.length;
  await page.goto(`/subjects/${encodeURIComponent(id)}?tab=materials`);
  await page.getByTestId("material-row").filter({hasText: "sd04-73.pdf"}).first().getByTestId("preview-material").click();
  const panel = page.getByTestId("material-text-preview");
  await expect(panel.getByTestId("document-page-preview")).toBeVisible({timeout: 30_000});
  await expect(panel.getByTestId("document-page-1")).toBeVisible();
  async function loadToEnd() {
    for (const target of [60, 73]) {
      if (await panel.getByTestId(`document-page-${target}`).count()) continue;
      await panel.getByTestId("document-page-load-more").click();
      await expect(panel.getByTestId(`document-page-${target}`)).toBeVisible({timeout: 30_000});
    }
  }
  await loadToEnd();
  await expect(panel.getByTestId("document-page-73")).toBeVisible({timeout: 30_000});
  await expect(panel.getByTestId("document-page-58")).toBeVisible();
  const sourceResponse = page.waitForResponse(response => response.url().includes("/file?expected_source_sha256="));
  await panel.getByTestId("document-page-1").getByTestId("page-original-toggle").click();
  await expect(panel.getByTestId("page-original-frame")).toHaveAttribute("src", /#page=1$/);
  const source = await sourceResponse;
  expect(source.status()).toBe(200);
  expect(source.headers()["content-disposition"]).toMatch(/^inline/);
  await panel.getByTestId("document-page-1").getByTestId("page-review-confirm").click();
  await expect(panel.getByTestId("page-review-message")).toContainText(/已保存|saved/i, {timeout: 30_000});
  await expect(panel.getByTestId("document-page-1").getByTestId("document-page-status")).toContainText(/已确认|Confirmed/);
  await panel.getByTestId("document-page-2").getByTestId("page-review-edit").click();
  await panel.getByTestId("document-page-2").getByTestId("page-review-textarea").fill("SD04 EDITED PAGE 2 ONLY");
  await panel.getByTestId("document-page-2").getByTestId("page-review-edit-save").click();
  await expect(panel.getByTestId("document-page-2").getByTestId("document-page-text")).toContainText("SD04 EDITED PAGE 2 ONLY", {timeout: 30_000});
  // Confirming an edited page again must preserve the edited text.
  await panel.getByTestId("document-page-2").getByTestId("page-review-confirm").click();
  await expect(panel.getByTestId("document-page-2").getByTestId("document-page-text")).toContainText("SD04 EDITED PAGE 2 ONLY");
  // Re-open the full view explicitly after the edit response, then paginate to
  // the end. This avoids relying on a transient reload button state.
  const refreshed = page.waitForResponse(response => response.url().includes("/document-preview?limit=30") && !response.url().includes("cursor="));
  await panel.getByTestId("open-document-preview").click();
  await refreshed;
  await expect(panel.getByTestId("document-page-73")).toHaveCount(0);
  await loadToEnd();
  await expect(panel.getByTestId("document-page-73")).toBeVisible();
  await page.screenshot({path: path.join(stage, "sd04-full-preview.png")});
  expect(errors).toEqual([]);
  expect((await (await request.get(`${process.env.S15_MODEL_ORIGIN}/md/requests`)).json()).requests.length).toBe(modelBefore);
  fs.writeFileSync(path.join(stage, "sd04-browser-result.json"), JSON.stringify({
    material_id: mid, pages_visible: 73, page_1: "confirmed", page_2: "edited", page_73: "visible", page_errors: errors,
  }, null, 2) + "\n");
});

test("SD04 group preview uses member order and reviews the selected member", async ({page, request}) => {
  test.setTimeout(300_000);
  const created = await (await request.post("/api/v1/subjects", {multipart: {name: "SD04 资料组", term: "2026"}})).json();
  const id = created.subject.id as string;
  const base = `/api/v1/subjects/${encodeURIComponent(id)}`;
  const mids: string[] = [];
  for (const [index, name] of ["history.pdf", "physics.pdf"].entries()) {
    const bytes = Buffer.concat([fs.readFileSync(fixture), Buffer.from(`\n% member ${index}\n`)]);
    const uploaded = await request.post(`${base}/materials/upload`, {multipart: {
      files: {name, mimeType: "application/pdf", buffer: bytes}, kind: "textbook", request_id: randomUUID(),
      expected_revision: (await (await request.get(base)).json()).revision,
    }});
    expect(uploaded.status(), await uploaded.text()).toBe(202);
    mids.push((await uploaded.json()).materials[0].material_id);
    await expect.poll(async () => {
      const jobs = (await (await request.get(`${base}/jobs?kind=document_prepare&limit=20`)).json()).items;
      return jobs.find((job: any) => job.source_set.some((source: any) => source.material_id === mids[index]))?.status;
    }, {timeout: 120_000}).toMatch(/completed|failed/);
  }
  const meta = (await (await request.get(`${base}/material-items`)).json()).revision;
  const made = await request.post(`${base}/material-items`, {data: {
    request_id: randomUUID(), expected_meta_revision: meta, title: "课堂资料组", kind: "textbook", material_ids: [mids[1], mids[0]],
  }});
  expect(made.status(), await made.text()).toBe(201);
  await page.goto(`/subjects/${encodeURIComponent(id)}?tab=materials`);
  const item = page.getByTestId("material-item").filter({hasText: "课堂资料组"}).first();
  await item.getByTestId("preview-item").click();
  const panel = page.getByTestId("document-page-preview");
  await expect(panel).toBeVisible();
  await expect(panel.getByTestId("document-page-1").first()).toContainText("physics.pdf");
  await panel.getByTestId("document-page-1").first().getByTestId("page-review-exclude").click();
  await expect(panel.getByTestId("document-page-1").first().getByTestId("document-page-status")).toContainText(/已排除|Excluded/);
  const first = await (await request.get(`${base}/materials/${mids[0]}/document-preview`)).json();
  const second = await (await request.get(`${base}/materials/${mids[1]}/document-preview`)).json();
  expect(first.units[0].review_state).toBe("unreviewed");
  expect(second.units[0].review_state).toBe("excluded");
  fs.writeFileSync(path.join(stage,"sd04-group-result.json"), JSON.stringify({member_order:[mids[1],mids[0]],first_review:first.units[0].review_state,second_review:second.units[0].review_state},null,2));
});
