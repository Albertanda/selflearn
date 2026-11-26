import { expect, test } from "@playwright/test";
import { chooseMemberAction, chooseMaterialAction, chooseProjectAction } from "./helpers/subject-ui";
import fs from "node:fs";
import path from "node:path";

const stage = process.env.S15_EVIDENCE_DIR!;
const bootstrap = JSON.parse(fs.readFileSync(process.env.S15_BOOTSTRAP_FILE!, "utf8"));

const FILE_A = [
  "# 第一题",
  "",
  "已知 $a^2+b^2=c^2$，矩阵为",
  "",
  "$$\\begin{bmatrix}1&2\\\\3&4\\end{bmatrix}$$",
  "",
  "金额 $5 and $10 不应当作公式。",
  "",
  "<script>window.__mat1Xss = true</script>",
  "",
  "![tracking](https://example.invalid/mat1-pixel.png)",
  "",
  "坏公式：$\\notacommand{1}$",
  "",
  "[受控链接](https://example.com/help)",
  "[危险链接](javascript:window.__mat1Bad = true)",
  "<img src=\"https://example.invalid/raw-mat1.png\">",
].join("\n");

const FILE_B = [
  "# 第二题",
  "",
  "计算 $\\frac{1}{2}$ 与",
  "",
  "$$\\int_0^1 x^2\\,dx=\\frac{1}{3}$$",
  "",
  "```text",
  "$5 与 $10 在代码中保持原文",
  "```",
].join("\n");

test("SUB-MAT1 notes, project order, full preview, download and KaTeX", async ({page, request}) => {
  test.setTimeout(420_000);
  const pageErrors: string[] = [];
  const consoleErrors: string[] = [];
  const external: string[] = [];
  const allowed = new Set(
    [bootstrap.web_port, bootstrap.backend_port, bootstrap.model_port].map(port => `127.0.0.1:${port}`),
  );
  page.on("pageerror", error => pageErrors.push(error.message));
  page.on("console", message => {
    if (message.type() === "error") consoleErrors.push(message.text());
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
    multipart: {name: "SUB-MAT1 浏览器科目", term: "2026秋", description: "notes projects preview math"},
  });
  expect(created.ok()).toBeTruthy();
  const subjectId = (await created.json()).subject.id as string;
  const base = `/api/v1/subjects/${encodeURIComponent(subjectId)}`;

  await page.goto("/settings/appearance");
  await page.getByRole("button", {name: "中文", exact: true}).first().click();
  await expect(page.locator("html")).toHaveAttribute("lang", "zh");
  await page.waitForTimeout(500);
  await page.goto(`/subjects/${encodeURIComponent(subjectId)}`);
  await expect(page.getByTestId("materials-workbench")).toBeVisible({timeout: 60_000});

  await page.getByTestId("material-file-input").setInputFiles([
    {name: "mat1-a.md", mimeType: "text/markdown", buffer: Buffer.from(FILE_A, "utf8")},
    {name: "mat1-b.md", mimeType: "text/markdown", buffer: Buffer.from(FILE_B, "utf8")},
  ]);
  const dialog = page.getByRole("dialog");
  await expect(dialog).toBeVisible();
  const rows = dialog.getByTestId("classification-row");
  await expect(rows).toHaveCount(2);
  for (let index = 0; index < 2; index += 1) await rows.nth(index).locator("select").selectOption("assignment");
  await rows.nth(0).getByTestId("upload-display-name").fill("作业1-第一份");
  await rows.nth(0).getByTestId("upload-note").fill("第一份备注");
  await rows.nth(1).getByTestId("upload-display-name").fill("作业1-第二份");
  await rows.nth(1).getByTestId("upload-note").fill("第二份备注");
  await dialog.getByTestId("upload-project-new").check();
  await dialog.getByTestId("upload-project-title").fill("作业1");
  await dialog.getByTestId("upload-project-note").fill("两文件项目");
  await dialog.getByTestId("confirm-upload").click();

  const item = page.getByTestId("material-item").filter({hasText: "作业1"}).first();
  await expect(item).toBeVisible({timeout: 60_000});
  await expect(item).toContainText("2 个文件");
  await expect(item).toContainText("两文件项目");
  await expect(page.getByRole("button", {name: "查看原件"})).toHaveCount(0);
  await item.getByTestId("toggle-item").click();
  await expect(item.getByTestId("item-member")).toHaveCount(2);
  const firstOrder = await item.getByTestId("item-member").allTextContents();
  expect(firstOrder[0]).toContain("作业1-第一份");
  expect(firstOrder[1]).toContain("作业1-第二份");

  // Reorder members, then refresh and prove the authoritative array order stuck.
  await chooseMemberAction(item.getByTestId("item-member").first(), "move-member-down");
  await expect.poll(async () => (await item.getByTestId("item-member").allTextContents())[0]).toContain("作业1-第二份");
  await page.reload();
  const refreshedItem = page.getByTestId("material-item").filter({hasText: "作业1"}).first();
  await refreshedItem.getByTestId("toggle-item").click();
  await expect(refreshedItem.getByTestId("item-member").first()).toContainText("作业1-第二份");

  // Rename the project without touching file names.
  await chooseProjectAction(refreshedItem, "edit-project");
  const editor = page.getByTestId("material-item-editor");
  await editor.getByTestId("project-title").fill("作业1-改");
  await editor.getByTestId("save-project").click();
  const renamed = page.getByTestId("material-item").filter({hasText: "作业1-改"}).first();
  await expect(renamed).toBeVisible({timeout: 30_000});
  await expect(renamed).toContainText("作业1-第二份");

  // Study scope expands the flat project into unique file ids.
  await page.getByTestId("subject-tab-study").click();
  await expect(page.getByTestId("study-index-panel")).toBeVisible({timeout: 60_000});
  await page.getByTestId("open-study-build").click();
  await expect(page.getByTestId("study-build-dialog")).toBeVisible();
  await expect(page.getByText("已选 2/2 份")).toBeVisible({timeout: 60_000});
  await page.getByRole("button", {name: "清空"}).click();
  await expect(page.getByText("已选 0/2 份")).toBeVisible();
  const studyProject = page.getByTestId("study-project-selector").getByTestId("study-project-add").first();
  await expect(studyProject).toContainText("作业1-改");
  await studyProject.click();
  await expect(page.getByText("已选 2/2 份")).toBeVisible();
  await page.getByTestId("study-build-cancel").click();
  await expect(page.getByTestId("study-build-dialog")).toHaveCount(0);
  await page.getByTestId("subject-tab-materials").click();
  await expect(page.getByTestId("materials-workbench")).toBeVisible({timeout: 60_000});

  // Project preview renders every member in stored order with real KaTeX DOM.
  await renamed.getByTestId("preview-item").click();
  const preview = page.getByTestId("material-text-preview");
  await expect(preview).toBeVisible({timeout: 60_000});
  await expect(preview.getByTestId("preview-section")).toHaveCount(2);
  const sections = preview.getByTestId("preview-section");
  await expect(sections.nth(0)).toContainText("作业1-第二份");
  await expect(sections.nth(1)).toContainText("作业1-第一份");
  await expect(sections.nth(0).locator(".katex").first()).toBeVisible({timeout: 30_000});
  await expect(sections.nth(0).locator(".katex-display").first()).toBeVisible();
  await expect(sections.nth(1).locator(".katex").first()).toBeVisible();
  await expect(preview).toContainText("可编辑正文");
  await expect(preview).toContainText("正文版本");
  await expect(preview).toContainText("$5 and $10"); // untouched money text
  await expect(preview).toContainText("\\notacommand") // invalid formula stays visible
  await expect(preview.locator("img")).toHaveCount(0);
  expect(await page.evaluate(() => (window as unknown as {__mat1Xss?: boolean}).__mat1Xss)).toBeUndefined();
  expect(await page.evaluate(() => (window as unknown as {__mat1Bad?: boolean}).__mat1Bad)).toBeUndefined();
  await preview.scrollIntoViewIfNeeded();
  await preview.screenshot({path: path.join(stage, "mat1-project-preview.png")});

  // The original remains a separate attachment download.
  const downloadHref = await sections.nth(0).getByRole("link", {name: "下载原件"}).getAttribute("href");
  expect(downloadHref).toContain("?download=true");
  const disposition = await page.evaluate(async (href) => {
    const response = await fetch(href!);
    return response.headers.get("content-disposition");
  }, downloadHref);
  expect(disposition).toContain("attachment");
  await preview.getByRole("button", {name: "关闭"}).click();

  // Dissolve keeps both files and their presentation.
  page.once("dialog", dialogHandle => void dialogHandle.accept());
  await chooseProjectAction(renamed, "dissolve-project");
  await expect(page.getByTestId("material-item")).toHaveCount(0, {timeout: 30_000});
  await expect(page.getByTestId("material-row")).toHaveCount(2);
  await expect(page.getByTestId("material-row").filter({hasText: "作业1-第一份"})).toBeVisible();
  await page.reload();
  await expect(page.getByTestId("material-row").filter({hasText: "作业1-第二份"})).toBeVisible();
  await expect(page.getByTestId("material-primary-name").filter({hasText: "作业1-第一份"})).toBeVisible();

  // Display name and note remain editable after upload; fields persist on refresh.
  const rowA = page.getByTestId("material-row").filter({hasText: "作业1-第一份"}).first();
  await chooseMaterialAction(rowA, "edit-material-presentation");
  await page.getByTestId("material-display-name").fill("作业1-第一份-改");
  await page.getByTestId("material-note").fill("上传后修改的备注");
  await page.getByTestId("save-material-presentation").click();
  await expect(page.getByTestId("material-primary-name").filter({hasText: "作业1-第一份-改"})).toBeVisible({timeout: 30_000});
  await page.reload();
  await expect(page.getByTestId("material-primary-name").filter({hasText: "作业1-第一份-改"})).toBeVisible();

  // A single material preview is independent of index success and read-only.
  await page.getByTestId("material-row").filter({hasText: "作业1-第一份-改"}).getByTestId("preview-material").click();
  const materialPreview = page.getByTestId("material-text-preview");
  await expect(materialPreview).toBeVisible();
  await expect(materialPreview).toContainText("可编辑正文");
  await expect(materialPreview.locator(".katex").first()).toBeVisible();
  await materialPreview.screenshot({path: path.join(stage, "mat1-material-preview.png")});

  const listed = await (await request.get(`${base}/materials?limit=100`)).json();
  const materialA = listed.items.find((row: any) => row.filename === "mat1-a.md");
  const materialB = listed.items.find((row: any) => row.filename === "mat1-b.md");
  const stored = await (await request.get(`${base}/materials/${materialA.material_id}/text-preview?limit=100`)).json();
  expect(stored.blocks.map((block: any) => block.text).join("\n")).toContain("$5 and $10");
  expect(stored.blocks.map((block: any) => block.text).join("\n")).toContain("<script>window.__mat1Xss = true</script>");
  expect(materialA.presentation.display_name).toBe("作业1-第一份-改");
  expect(materialA.presentation.note).toBe("上传后修改的备注");
  expect(materialB.presentation.display_name).toBe("作业1-第二份");
  const items = await (await request.get(`${base}/material-items`)).json();
  expect(items.items).toEqual([]);

  fs.writeFileSync(path.join(stage, "mat1-browser-result.json"), JSON.stringify({
    subject_id: subjectId,
    material_ids: [materialA.material_id, materialB.material_id],
    member_order_after_refresh: ["作业1-第二份", "作业1-第一份"],
    presentation_edited_after_upload: true,
    project_renamed: true,
    study_project_expanded_unique: true,
    project_dissolved_files_kept: true,
    project_preview_sections: 2,
    katex_visible: true,
    invalid_formula_visible: true,
    download_attachment: disposition,
    external_requests: external,
    page_errors: pageErrors,
    console_errors: consoleErrors,
  }, null, 2) + "\n", "utf8");
  expect(external).toEqual([]);
  expect(pageErrors).toEqual([]);
  expect(consoleErrors).toEqual([]);
});
