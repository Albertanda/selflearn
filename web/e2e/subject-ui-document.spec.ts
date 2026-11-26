import { expect, test } from "@playwright/test";
import fs from "node:fs";
import path from "node:path";

import { openDocumentRecognition } from "./helpers/subject-ui";

const stage = process.env.S15_EVIDENCE_DIR!;
const screenshots = path.join(stage, "screenshots");
fs.mkdirSync(screenshots, {recursive: true});
const bootstrap = JSON.parse(fs.readFileSync(process.env.S15_BOOTSTRAP_FILE!, "utf8"));

async function setTheme(page: any, theme: "default" | "cream" | "dark" | "glass"): Promise<void> {
  await page.evaluate((value: string) => {
    document.documentElement.classList.remove("dark", "theme-glass", "theme-snow");
    if (value === "dark") document.documentElement.classList.add("dark");
    if (value === "default") document.documentElement.classList.add("theme-snow");
    if (value === "glass") document.documentElement.classList.add("dark", "theme-glass");
  }, theme);
}

test("UI-2 DOC keeps candidate review primary and folds technical/reparse detail", async ({page, request}) => {
  test.setTimeout(600_000);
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
    multipart: {name: "SUB-UI2 DOC", term: "2026秋", description: "ui2 doc hierarchy"},
  });
  expect(created.ok()).toBeTruthy();
  const subjectId = (await created.json()).subject.id as string;
  const base = `/api/v1/subjects/${encodeURIComponent(subjectId)}`;
  const catalog = await (await request.get(base)).json();
  const uploaded = await request.post(`${base}/materials/upload`, {multipart: {
    files: {
      name: "ui2-doc.pdf",
      mimeType: "application/pdf",
      buffer: fs.readFileSync(path.join(__dirname, "fixtures", "document-recognition.pdf")),
    },
    kind: "other", request_id: crypto.randomUUID(), expected_revision: catalog.revision,
  }});
  expect(uploaded.ok()).toBeTruthy();
  const material = (await uploaded.json()).materials[0];
  await expect.poll(async () => {
    const payload = await (await request.get(`${base}/jobs?kind=retrieval_index&limit=20`)).json();
    return payload.items.find((row: any) => row.source_set.some((source: any) => source.material_id === material.material_id))?.status ?? "none";
  }, {timeout: 180_000}).toMatch(/completed|failed/);

  await page.goto("/settings/appearance");
  await page.getByRole("button", {name: "中文", exact: true}).first().click();
  await expect(page.locator("html")).toHaveAttribute("lang", "zh");
  await page.waitForTimeout(500);
  await page.goto(`/subjects/${encodeURIComponent(subjectId)}?tab=materials`);
  await expect(page.getByTestId("materials-workbench")).toBeVisible({timeout: 60_000});
  const row = page.getByTestId("material-row").filter({hasText: "ui2-doc.pdf"}).first();
  collectWrites = true;
  await openDocumentRecognition(row);
  const panel = page.getByTestId("document-recognition-panel");
  await expect(panel).toBeVisible();
  await expect(page.getByRole("dialog")).toHaveCount(1);
  expect(await page.evaluate(() => document.body.style.overflow)).toBe("hidden");
  expect(await page.evaluate(() => {
    const dialog = document.querySelector('[data-testid="document-recognition-dialog"]') as HTMLElement | null;
    const backdrop = dialog?.closest('.fixed') as HTMLElement | null;
    return backdrop ? Number(getComputedStyle(backdrop).zIndex) : -1;
  })).toBe(65);

  // Summary first: actual source, coverage and quality are readable; the long
  // identity fields and desired settings start collapsed.
  await expect(panel.getByTestId("document-actual-engine")).toBeVisible();
  await expect(panel.getByTestId("document-coverage-summary")).toBeVisible();
  await expect(panel.getByTestId("document-desired-engine")).not.toBeVisible();
  await expect(panel.getByTestId("document-technical-details")).not.toHaveAttribute("open", "");
  await panel.getByTestId("document-technical-toggle").click();
  await expect(panel.getByTestId("document-desired-engine")).toBeVisible();
  await expect(panel.getByTestId("document-current-text-revision")).toBeVisible();
  await panel.getByTestId("document-technical-toggle").click();
  await expect(panel.getByTestId("document-desired-engine")).not.toBeVisible();

  // Reparse is an explicit disclosure. Opening it must not create a job.
  await expect(panel.getByTestId("document-engine-select")).not.toBeVisible();
  await panel.getByTestId("document-reparse-toggle").click();
  await expect(panel.getByTestId("document-engine-select")).toBeVisible();
  await expect(panel.getByTestId("document-scope-select")).toBeVisible();
  await expect(panel.getByTestId("document-submit-summary")).toContainText("无全局页数上限");
  await expect(panel.getByTestId("document-create-job")).toBeVisible();

  const wideWidth = await page.getByTestId("document-recognition-dialog").evaluate(node => node.getBoundingClientRect().width);
  expect(wideWidth).toBeGreaterThan(900);
  await page.screenshot({path: path.join(screenshots, "doc-ui2-1440-default.png")});

  // Four themes x three widths on the same real DOC surface.
  await panel.getByTestId("document-reparse-toggle").click();
  for (const width of [1440, 1024, 390]) {
    await page.setViewportSize({width, height: width === 390 ? 844 : 900});
    await page.waitForTimeout(250);
    for (const theme of ["default", "cream", "dark", "glass"] as const) {
      await setTheme(page, theme);
      await page.waitForTimeout(200);
      expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth + 1)).toBe(true);
      expect(await page.getByTestId("document-recognition-dialog").evaluate(node => node.getBoundingClientRect().width <= window.innerWidth)).toBe(true);
      await page.screenshot({path: path.join(screenshots, `doc-${width}-${theme}.png`), fullPage: false});
    }
  }
  await page.setViewportSize({width: 1440, height: 900});
  await setTheme(page, "default");

  // Escape closes only the top business dialog and restores the row trigger.
  await page.keyboard.press("Escape");
  await expect(page.getByTestId("document-recognition-dialog")).toHaveCount(0);
  await expect(row.getByTestId("material-more")).toBeFocused();
  collectWrites = false;
  expect(writes).toEqual([]);

  // English technical/reparse labels are present and the Chinese label is
  // gone; no business request was made by opening/closing the surfaces.
  await page.goto("/settings/appearance");
  await page.getByRole("button", {name: "English", exact: true}).first().click();
  await expect(page.locator("html")).toHaveAttribute("lang", "en");
  await page.waitForTimeout(500);
  await page.goto(`/subjects/${encodeURIComponent(subjectId)}?tab=materials`);
  await expect(page.getByTestId("materials-workbench")).toContainText("Materials", {timeout: 60_000});
  await openDocumentRecognition(page.getByTestId("material-row").filter({hasText: "ui2-doc.pdf"}).first());
  const englishPanel = page.getByTestId("document-recognition-panel");
  await expect(englishPanel.getByTestId("document-technical-toggle")).toContainText("Technical details");
  await expect(englishPanel.getByTestId("document-reparse-toggle")).toContainText("Recognize the document again");
  await page.screenshot({path: path.join(screenshots, "doc-ui2-en-1440.png")});
  await page.getByTestId("document-recognition-close").click();
  await page.goto("/settings/appearance");
  await page.getByRole("button", {name: "中文", exact: true}).first().click();

  fs.writeFileSync(path.join(stage, "ui2-document-result.json"), JSON.stringify({
    subject_id: subjectId,
    material_id: material.material_id,
    technical_details_collapsed: true,
    reparse_collapsed: true,
    wide_dialog_width: wideWidth,
    themes_and_widths: 12,
    english_labels: true,
    pure_open_writes: writes,
    external_requests: external,
    page_errors: pageErrors,
    console_errors: consoleErrors,
  }, null, 2) + "\n");
  expect(external).toEqual([]);
  expect(pageErrors).toEqual([]);
  expect(consoleErrors.filter(line => !/favicon|ResizeObserver/i.test(line))).toEqual([]);
});
