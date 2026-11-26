import { expect, test } from "@playwright/test";
import { chooseMaterialAction } from "./helpers/subject-ui";
import fs from "node:fs";
import path from "node:path";

const stage = process.env.S15_EVIDENCE_DIR!;
const bootstrap = JSON.parse(fs.readFileSync(process.env.S15_BOOTSTRAP_FILE!, "utf8"));
const screenshots = path.join(stage, "screenshots");

async function waitJob(request: any, base: string, materialId: string): Promise<void> {
  await expect.poll(async () => {
    const payload = await (await request.get(`${base}/jobs?kind=retrieval_index&limit=20`)).json();
    const job = payload.items.find((row: any) =>
      row.source_set.some((source: any) => source.material_id === materialId));
    return job?.status ?? "none";
  }, { timeout: 180_000 }).toMatch(/completed|failed|cancelled|interrupted/);
}

test("UI-1 material, upload, metadata, lecture and legacy drafts", async ({ page, request }) => {
  test.setTimeout(900_000);
  const pageErrors: string[] = [];
  const consoleErrors: string[] = [];
  let uploadPosts = 0;
  page.on("request", (event) => {
    if (event.method() !== "GET" && new URL(event.url()).pathname.endsWith("/materials/upload")) {
      uploadPosts += 1;
    }
  });
  const allowed = new Set(
    [bootstrap.web_port, bootstrap.backend_port, bootstrap.model_port].map((port) => `127.0.0.1:${port}`),
  );
  page.on("pageerror", (error) => pageErrors.push(error.message));
  page.on("console", (message) => {
    if (message.type() === "error") consoleErrors.push(message.text());
  });
  await page.route("**/*", async (route) => {
    const url = new URL(route.request().url());
    if (["data:", "blob:"].includes(url.protocol) || allowed.has(url.host)) await route.continue();
    else await route.abort();
  });

  // The isolated source copy intentionally excludes repository tool binaries;
  // expose the existing Typst binary read-only in the disposable tree so the
  // real PDF renderer can be exercised without changing the test config.
  const toolTarget = path.join(bootstrap.source_root, "tools");
  if (!fs.existsSync(toolTarget)) {
    fs.symlinkSync(path.resolve(__dirname, "..", "..", "tools"), toolTarget, "dir");
  }

  const created = await request.post("/api/v1/subjects", {
    multipart: { name: "资料草稿 UI1", term: "2026秋", description: "UI-1 material/lecture draft matrix" },
  });
  expect(created.ok()).toBeTruthy();
  const subjectId = (await created.json()).subject.id as string;
  const encoded = encodeURIComponent(subjectId);
  const base = `/api/v1/subjects/${encoded}`;

  const catalog = await (await request.get(base)).json();
  const body = Buffer.from("# UI1 资料\n\n原始正文 BLOCK-ONE\n\n第二段 BLOCK-TWO\n", "utf8");
  const uploaded = await request.post(`${base}/materials/upload`, {
    multipart: {
      files: { name: "ui1-notes.md", mimeType: "text/markdown", buffer: body },
      kind: "textbook",
      request_id: crypto.randomUUID(),
      expected_revision: catalog.revision,
    },
  });
  expect(uploaded.ok()).toBeTruthy();
  const materialId = (await uploaded.json()).materials[0].material_id as string;
  await waitJob(request, base, materialId);

  await page.goto(`/subjects/${encoded}?tab=materials`);
  await expect(page.getByTestId("subject-tabs")).toBeVisible();
  await expect(page.getByTestId("material-row")).toHaveCount(1);

  // Upload config/file object: opening it is not an upload; closing is explicit.
  await page.getByTestId("material-file-input").setInputFiles({
    name: "ui1-draft.md",
    mimeType: "text/markdown",
    buffer: Buffer.from("# not uploaded\n", "utf8"),
  });
  await expect(page.getByTestId("material-upload-dialog")).toBeVisible();
  expect(uploadPosts).toBe(0);
  await page.getByTestId("material-upload-close").click();
  await expect(page.getByTestId("subject-draft-leave-dialog")).toBeVisible();
  await page.getByTestId("subject-draft-continue").click();
  await expect(page.getByTestId("material-upload-dialog")).toBeVisible();
  expect(uploadPosts).toBe(0);
  await page.getByTestId("material-upload-close").click();
  await expect(page.getByTestId("subject-draft-leave-dialog")).toBeVisible();
  await page.getByTestId("subject-draft-discard").click();
  await expect(page.getByTestId("material-upload-dialog")).toHaveCount(0);
  expect(uploadPosts).toBe(0);

  // Simply opening file metadata is not an edit or a save.
  const materialRow = page.getByTestId("material-row").first();
  await chooseMaterialAction(materialRow, "edit-material-presentation");
  await expect(page.getByTestId("material-presentation-editor")).toBeVisible();
  await page.getByTestId("material-presentation-close").click();
  await expect(page.getByTestId("material-presentation-editor")).toHaveCount(0);
  await expect(page.getByTestId("subject-draft-leave-dialog")).toHaveCount(0);

  // File metadata: closing with unsaved presentation text prompts.
  await chooseMaterialAction(materialRow, "edit-material-presentation");
  await expect(page.getByTestId("material-presentation-editor")).toBeVisible();
  await page.getByTestId("material-display-name").fill("E2E PRESENTATION DRAFT");
  await page.getByTestId("material-presentation-close").click();
  await expect(page.getByTestId("subject-draft-leave-dialog")).toBeVisible();
  await page.getByTestId("subject-draft-continue").click();
  await expect(page.getByTestId("material-presentation-editor")).toBeVisible();
  await page.getByTestId("material-presentation-close").click();
  await page.getByTestId("subject-draft-discard").click();
  await expect(page.getByTestId("material-presentation-editor")).toHaveCount(0);

  // Body editor: unsaved text survives "continue" through the dialog's own
  // close path and is discarded only by an explicit choice. The single
  // business dialog means the tab/close guard is exercised at that boundary.
  await page.getByTestId("preview-material").click();
  await expect(page.getByTestId("material-text-preview")).toBeVisible();
  await page.getByTestId("edit-material-text").click();
  await expect(page.getByTestId("material-text-editor")).toBeVisible();
  await page.getByTestId("text-editor-block").first().fill("E2E BODY DRAFT");
  await page.getByTestId("material-preview-close").click();
  await expect(page.getByTestId("subject-draft-leave-dialog")).toBeVisible();
  await page.getByTestId("subject-draft-continue").click();
  await expect(page.getByTestId("text-editor-block").first()).toHaveValue("E2E BODY DRAFT");
  await page.getByTestId("material-preview-close").click();
  await expect(page.getByTestId("subject-draft-leave-dialog")).toBeVisible();
  await page.getByTestId("subject-draft-discard").click();
  await expect(page.getByTestId("material-preview")).toHaveCount(0);
  await page.getByTestId("subject-tab-study").click();
  await expect(page).toHaveURL(/tab=study$/);
  await expect(page.getByTestId("subject-panel-study")).toBeVisible();

  await page.getByTestId("subject-tab-materials").click();
  await expect(page).toHaveURL(/tab=materials$/);
  const savedRow = page.getByTestId("material-row").first();
  await savedRow.getByTestId("preview-material").click();
  await page.getByTestId("edit-material-text").click();
  await page.getByTestId("text-editor-block").first().fill("E2E SAVED BODY");
  await page.getByTestId("save-material-text").click();
  await expect(page.getByTestId("material-text-editor")).toHaveCount(0);
  await expect(page.getByTestId("material-text-preview")).toContainText("E2E SAVED BODY");
  await page.getByTestId("material-preview-close").click();
  await expect(page.getByTestId("material-preview")).toHaveCount(0);
  await page.getByTestId("subject-tab-study").click();
  await expect(page).toHaveURL(/tab=study$/);
  await expect(page.getByTestId("subject-draft-leave-dialog")).toHaveCount(0);

  // Lecture paste: unsaved text is protected; a successful registration
  // produces a raw transcript whose unsaved edit is also protected.
  await page.getByTestId("subject-tab-exam").click();
  await expect(page).toHaveURL(/tab=exam$/);
  await page.getByTestId("toggle-paste-lecture").click();
  await page.getByTestId("paste-lecture-title").fill("E2E 课堂");
  await page.getByTestId("paste-lecture-text").fill("E2E 课堂原始转写 PASTE-DRAFT");
  await page.getByTestId("subject-tab-materials").click();
  await expect(page.getByTestId("subject-draft-leave-dialog")).toBeVisible();
  await page.getByTestId("subject-draft-continue").click();
  await expect(page.getByTestId("paste-lecture-text")).toHaveValue("E2E 课堂原始转写 PASTE-DRAFT");
  await page.getByTestId("subject-tab-materials").click();
  await page.getByTestId("subject-draft-discard").click();
  await expect(page).toHaveURL(/tab=materials$/);

  await page.getByTestId("subject-tab-exam").click();
  await page.getByTestId("toggle-paste-lecture").click();
  await page.getByTestId("paste-lecture-title").fill("E2E 课堂");
  await page.getByTestId("paste-lecture-text").fill("E2E 课堂原始转写 PASTE-REGISTERED");
  await page.getByTestId("register-paste-lecture").click();
  await expect(page.getByTestId("lecture-title")).toContainText("E2E 课堂");

  await page.getByTestId("toggle-raw-editor").click();
  await expect(page.getByTestId("raw-editor")).toBeVisible();
  await page.getByTestId("raw-editor-text").fill("E2E RAW DRAFT");
  await page.getByTestId("subject-tab-materials").click();
  await expect(page.getByTestId("subject-draft-leave-dialog")).toBeVisible();
  await page.getByTestId("subject-draft-continue").click();
  await expect(page.getByTestId("raw-editor-text")).toHaveValue("E2E RAW DRAFT");
  await page.getByTestId("subject-tab-materials").click();
  await page.getByTestId("subject-draft-discard").click();
  await expect(page).toHaveURL(/tab=materials$/);

  // Clean preview: wait for the real clean job, edit the candidate, then leave.
  await page.getByTestId("subject-tab-exam").click();
  await expect(page.getByTestId("lecture-title")).toBeVisible();
  await page.getByTestId("import-to-kb").click();
  await expect(page.getByTestId("clean-job-status")).toBeVisible({ timeout: 30_000 });
  // Leaving the tab must not cancel the server-side clean job; remounting the
  // lecture workspace observes the same job and eventually its preview.
  await page.getByTestId("subject-tab-materials").click();
  await expect(page).toHaveURL(/tab=materials$/);
  await page.getByTestId("subject-tab-exam").click();
  await expect(page).toHaveURL(/tab=exam$/);
  await expect(page.getByTestId("clean-preview")).toBeVisible({ timeout: 180_000 });
  await page.getByTestId("clean-edited-text").fill("E2E CLEAN DRAFT");
  await page.getByTestId("subject-tab-materials").click();
  await expect(page.getByTestId("subject-draft-leave-dialog")).toBeVisible();
  await page.getByTestId("subject-draft-continue").click();
  await expect(page.getByTestId("clean-edited-text")).toHaveValue("E2E CLEAN DRAFT");
  await page.getByTestId("subject-tab-materials").click();
  await page.getByTestId("subject-draft-discard").click();
  await expect(page).toHaveURL(/tab=materials$/);

  // Legacy paste entry: still present and protected, without changing the
  // business endpoint.
  await page.getByTestId("subject-tab-exam").click();
  await page.getByTestId("legacy-exam-detect").locator("summary").click();
  await page.getByTestId("legacy-exam-text").fill("E2E LEGACY PASTE");
  await page.getByTestId("subject-tab-materials").click();
  await expect(page.getByTestId("subject-draft-leave-dialog")).toBeVisible();
  await page.getByTestId("subject-draft-continue").click();
  await expect(page.getByTestId("legacy-exam-text")).toHaveValue("E2E LEGACY PASTE");
  await page.getByTestId("subject-tab-materials").click();
  await page.getByTestId("subject-draft-discard").click();

  // Generation paths still use the existing business actions and download
  // authenticated bytes; no fake success is accepted.
  await page.getByTestId("subject-tab-summary").click();
  await expect(page).toHaveURL(/tab=summary&section=profile$/);
  await expect(page.getByTestId("subject-summary-profile")).toBeVisible();
  await expect(page.getByTestId("subject-summary-review")).toBeVisible();
  const pdfDownload = page.waitForEvent("download", { timeout: 120_000 });
  await page.getByTestId("subject-review-pdf").click();
  const pdf = await pdfDownload;
  expect(pdf.suggestedFilename()).toMatch(/\.pdf$/i);
  const docxDownload = page.waitForEvent("download", { timeout: 120_000 });
  await page.getByTestId("subject-review-docx").click();
  const docx = await docxDownload;
  expect(docx.suggestedFilename()).toMatch(/\.docx$/i);
  const zipDownload = page.waitForEvent("download", { timeout: 120_000 });
  await page.getByTestId("subject-export").click();
  const zip = await zipDownload;
  expect(zip.suggestedFilename()).toMatch(/\.zip$/i);

  await page.screenshot({ path: path.join(screenshots, "drafts-final.png"), fullPage: false });
  expect(pageErrors).toEqual([]);
  expect(consoleErrors.filter((line) => !/favicon|ResizeObserver|status of 503/i.test(line))).toEqual([]);
});
