import { expect, test } from "@playwright/test";
import { chooseMaterialAction } from "./helpers/subject-ui";
import fs from "node:fs";
import path from "node:path";

const stage = process.env.S15_EVIDENCE_DIR!;
const bootstrap = JSON.parse(fs.readFileSync(process.env.S15_BOOTSTRAP_FILE!, "utf8"));
const modelOrigin = `http://127.0.0.1:${bootstrap.model_port}`;

test("SUB-R1 materials: classification, failure, view, delete, retry, search, bilingual UI", async ({ page, request }) => {
  test.setTimeout(240_000);
  const errors: string[] = [];
  const consoleErrors: string[] = [];
  const external: string[] = [];
  const allowed = new Set(
    [bootstrap.web_port, bootstrap.backend_port, bootstrap.model_port].map((port) => `127.0.0.1:${port}`),
  );
  page.on("pageerror", (error) => errors.push(error.message));
  page.on("console", (message) => {
    if (message.type() === "error") consoleErrors.push(message.text());
  });
  await page.route("**/*", async (route) => {
    const url = new URL(route.request().url());
    if (["data:", "blob:"].includes(url.protocol) || allowed.has(url.host)) {
      await route.continue();
    } else {
      external.push(url.origin);
      await route.abort();
    }
  });
  await page.context().routeWebSocket(/.*/, (socket) => {
    if (allowed.has(new URL(socket.url()).host)) socket.connectToServer();
    else {
      external.push(new URL(socket.url()).origin);
      socket.close();
    }
  });

  async function setEmbeddingFailures(times: number) {
    const response = await request.post(`${modelOrigin}/control/embedding-fail`, {
      data: { times },
    });
    expect(response.ok()).toBeTruthy();
  }

  async function uploadFile(name: string, body: string, kind?: string) {
    await page.getByTestId("material-file-input").setInputFiles({
      name,
      mimeType: "text/plain",
      buffer: Buffer.from(body, "utf8"),
    });
    const dialog = page.getByRole("dialog");
    await expect(dialog).toBeVisible();
    await expect(dialog.getByTestId("classification-row")).toHaveCount(1);
    if (kind) {
      await dialog.locator("select").selectOption(kind);
    }
    await dialog.getByTestId("confirm-upload").click();
    await expect(dialog).toBeHidden({ timeout: 30_000 });
  }

  const created = await request.post("/api/v1/subjects", {
    multipart: { name: "SUB-R1 浏览器科目", term: "2026秋", description: "isolated fixture" },
  });
  expect(created.ok()).toBeTruthy();
  const subjectId = (await created.json()).subject.id as string;

  // Start in the product's Chinese UI; the run later proves an English
  // round-trip as well.
  await page.goto("/settings/appearance");
  await page.getByRole("button", { name: "中文", exact: true }).first().click();
  await expect(page.locator("html")).toHaveAttribute("lang", "zh");
  // Let the settings save/route refresh settle before navigating away; a late
  // router refresh must not replace the list screenshot.
  await page.waitForTimeout(1500);

  // The list has a detail entry, no embedded recording block.
  await page.goto("/subjects");
  await expect(page).toHaveURL(/\/subjects$/);
  await expect(page.getByRole("heading", { name: /科目/ }).first()).toBeVisible();
  const card = page.locator("div.rounded-xl.border").filter({ hasText: "SUB-R1 浏览器科目" }).first();
  await expect(card.getByTestId("subject-detail-link")).toBeVisible();
  await expect(card).not.toContainText("课堂录音转写");

  await page.screenshot({ path: path.join(stage, "subject-list-r1.png"), fullPage: true });
  await page.goto(`/subjects/${encodeURIComponent(subjectId)}`);
  await expect(page.getByTestId("subject-title")).toHaveText("SUB-R1 浏览器科目");
  await expect(page.getByText("课堂录音", { exact: true }).first()).toBeVisible();
  await expect(page.getByTestId("materials-workbench")).toBeVisible();

  // An index failure must still allow the source to be previewed/downloaded and deleted.
  await setEmbeddingFailures(40);
  const failedMarker = "SUB-R1-FAILED-ORIGINAL-MARKER-4A1";
  await uploadFile("错误材料.txt", failedMarker, "textbook");
  const failedRow = page.getByTestId("material-row").filter({ hasText: "错误材料.txt" }).first();
  await expect(failedRow.getByTestId("material-index-state")).toContainText("索引失败", { timeout: 90_000 });
  await page.screenshot({ path: path.join(stage, "materials-failed-r1.png"), fullPage: true });
  await failedRow.getByTestId("material-more").click();
  const downloadHref = await page.getByTestId("material-more-menu").getByTestId("download-material").getAttribute("href");
  await page.keyboard.press("Escape");
  expect(downloadHref).toContain("?download=true");
  const original = await request.get(downloadHref!);
  expect(original.ok()).toBeTruthy();
  expect(await original.text()).toContain(failedMarker);
  // The user-facing preview itself is exercised, not only the download URL.
  await failedRow.getByTestId("preview-material").click();
  const failedPreview = page.getByTestId("material-preview");
  await expect(failedPreview).toContainText(failedMarker, {timeout: 30_000});
  await failedPreview.getByRole("button", {name: "关闭"}).click();

  page.once("dialog", (dialog) => void dialog.accept());
  await chooseMaterialAction(failedRow, "delete-material");
  await expect(failedRow).toHaveCount(0, { timeout: 30_000 });
  await expect(page.getByTestId("materials-message")).toContainText("知识库已为空");
  const deletedSearch = await request.post(
    `/api/v1/subjects/${encodeURIComponent(subjectId)}/knowledge/textbook-kb/query`,
    { form: { query: failedMarker } },
  );
  expect(deletedSearch.status()).not.toBe(200);

  // A real failed task is retryable; the retry must recover actual retrieval
  // without uploading the file again.
  await setEmbeddingFailures(40);
  const marker = "SUB-R1-RETRY-SEARCH-MARKER-9C7";
  await uploadFile("重试材料.txt", `${marker}：这是可检索的条件概率定义。`, "textbook");
  const retryRow = page.getByTestId("material-row").filter({ hasText: "重试材料.txt" }).first();
  await expect(retryRow.getByTestId("material-index-state")).toContainText("索引失败", { timeout: 90_000 });
  await setEmbeddingFailures(0);
  await page.getByTestId("material-jobs").getByTestId("retry-job").first().click();
  await expect(retryRow.getByTestId("material-index-state")).toContainText("可检索", { timeout: 120_000 });
  await page.screenshot({ path: path.join(stage, "materials-recovered-r1.png"), fullPage: true });

  await expect
    .poll(async () => {
      const response = await request.post(
        `/api/v1/subjects/${encodeURIComponent(subjectId)}/knowledge/textbook-kb/query`,
        { form: { query: marker } },
      );
      if (!response.ok()) return `status:${response.status()}`;
      return JSON.stringify(await response.json());
    }, { timeout: 60_000 })
    .toContain(marker);

  // The same extension can be explicitly classified as a past exam.
  await uploadFile("分类材料.txt", "分类材料：用于确认 PDF/文本类别由用户决定。", "past_exam");
  await expect(page.getByTestId("material-group-past_exam")).toContainText("分类材料.txt");
  await expect(page.getByTestId("material-group-past_exam")).toContainText("历年试题");

  // Bilingual labels: switch to English and back, preserving the real name.
  await page.goto("/settings/appearance");
  await page.getByRole("button", { name: "English", exact: true }).first().click();
  await expect(page.locator("html")).toHaveAttribute("lang", "en");
  await page.goto(`/subjects/${encodeURIComponent(subjectId)}`);
  await expect(page.getByTestId("materials-workbench")).toContainText("Materials");
  await expect(page.getByTestId("materials-workbench")).toContainText("Upload material");
  await page.goto("/settings/appearance");
  await page.getByRole("button", { name: "中文", exact: true }).first().click();
  await expect(page.locator("html")).toHaveAttribute("lang", "zh");
  await page.goto(`/subjects/${encodeURIComponent(subjectId)}`);
  await expect(page.getByTestId("subject-title")).toHaveText("SUB-R1 浏览器科目");
  await expect(page.getByTestId("materials-workbench")).toContainText("上传材料");
  await expect(page.getByTestId("materials-workbench")).toContainText("历年试题");

  await page.screenshot({ path: path.join(stage, "subject-workbench-r1.png"), fullPage: true });
  fs.writeFileSync(
    path.join(stage, "browser-result.json"),
    JSON.stringify(
      {
        subject_id: subjectId,
        external_requests: external,
        page_errors: errors,
        console_errors: consoleErrors,
        failed_task_retry_search: true,
        deleted_original_removed: true,
        explicit_classification: true,
        language_roundtrip: true,
      },
      null,
      2,
    ) + "\n",
    "utf8",
  );
  expect(external).toEqual([]);
  expect(errors).toEqual([]);
});
