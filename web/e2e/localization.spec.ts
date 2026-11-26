import { expect, test } from "@playwright/test";
import fs from "node:fs";
import path from "node:path";

const stage = process.env.S15_EVIDENCE_DIR!;
const bootstrap = JSON.parse(fs.readFileSync(process.env.S15_BOOTSTRAP_FILE!, "utf8"));

test("Chinese descriptions, unchanged brands and live language switching", async ({ page }) => {
  test.setTimeout(240_000);
  const errors: string[] = [];
  const external: string[] = [];
  const allowed = new Set([bootstrap.web_port, bootstrap.backend_port, bootstrap.model_port].map((port) => `127.0.0.1:${port}`));
  page.on("pageerror", (error) => errors.push(error.message));
  await page.route("**/*", async (route) => {
    const url = new URL(route.request().url());
    if (url.pathname === "/api/v1/settings/ui" && route.request().method() === "GET") {
      const response = await route.fetch();
      // Reproduce the initial stale-language response arriving after a click.
      await new Promise((resolve) => setTimeout(resolve, 1500));
      await route.fulfill({ response });
    } else if (["data:", "blob:"].includes(url.protocol) || allowed.has(url.host)) await route.continue();
    else { external.push(url.origin); await route.abort(); }
  });
  await page.context().routeWebSocket(/.*/, (socket) => {
    if (allowed.has(new URL(socket.url()).host)) socket.connectToServer();
    else { external.push(new URL(socket.url()).origin); socket.close(); }
  });

  await page.goto("/settings/appearance");
  await page.getByRole("button", { name: "中文", exact: true }).first().click();
  await expect(page.locator("html")).toHaveAttribute("lang", "zh");
  await page.goto("/settings/document-parsing");
  await expect(page.locator("html")).toHaveAttribute("lang", "zh");
  await expect(page.locator('a[href="/subjects"]').first()).toContainText("科目");
  await expect(page.getByRole("button", { name: /纯文本解析（内置）/ })).toBeVisible();
  for (const text of ["内置纯文本提取", "解析 PDF 的版面、表格和公式", "提取文档的版面和表格结构", "轻量文档转换", "将 PDF 和电子书转换为 Markdown", "LlamaIndex 开发的轻量 PDF 解析器"])
    await expect(page.getByText(text, { exact: false }).first()).toBeVisible();
  for (const brand of ["MinerU", "Docling", "markitdown", "PyMuPDF4LLM", "LiteParse"])
    await expect(page.getByRole("button", { name: new RegExp("^" + brand + "\\b") })).toBeVisible();
  await expect(page.getByText("Built-in plain text extraction", { exact: false })).toHaveCount(0);
  await page.screenshot({ path: path.join(stage, "parsers-zh.png"), fullPage: true });

  await page.goto("/knowledge");
  await expect(page.getByText("本地向量检索，支持融合 BM25 关键词检索，安装后即可使用。", { exact: true })).toBeVisible();
  await page.screenshot({ path: path.join(stage, "knowledge-zh.png"), fullPage: true });

  await page.goto("/settings/appearance");
  await expect(page.getByText("代码块", { exact: true })).toBeVisible();
  await expect(page.getByText("语法高亮主题", { exact: true })).toBeVisible();
  await page.getByRole("button", { name: "English", exact: true }).first().click();
  await expect(page.locator("html")).toHaveAttribute("lang", "en");
  await expect(page.getByText("Code blocks", { exact: true })).toBeVisible();
  await page.goto("/settings/document-parsing");
  await expect(page.getByRole("button", { name: /^Text-only/ })).toBeVisible();
  await expect(page.getByText("Built-in plain text extraction for PDF/Office/text files.", { exact: false }).first()).toBeVisible();
  await expect(page.locator('a[href="/subjects"]').first()).toContainText("Subjects");

  await page.goto("/settings/appearance");
  await page.getByRole("button", { name: "中文", exact: true }).first().click();
  await expect(page.locator("html")).toHaveAttribute("lang", "zh");
  await expect(page.getByText("代码块", { exact: true })).toBeVisible();
  expect(external).toEqual([]);
  expect(errors).toEqual([]);
  fs.writeFileSync(path.join(stage, "localization-result.json"), JSON.stringify({ external, page_errors: errors, language_roundtrip: true, parser_descriptions: 6, brands_preserved: true }, null, 2));
});
