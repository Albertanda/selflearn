import { expect, test } from "@playwright/test";
import fs from "node:fs";
import path from "node:path";

const stage = process.env.S15_EVIDENCE_DIR!;
const bootstrap = JSON.parse(fs.readFileSync(process.env.S15_BOOTSTRAP_FILE!, "utf8"));
const screenshots = path.join(stage, "screenshots");
fs.mkdirSync(screenshots, { recursive: true });

async function createSubject(request: any, name: string, term: string): Promise<string> {
  const response = await request.post("/api/v1/subjects", {
    multipart: {
      name,
      term,
      description: "UI-1 navigation, draft and theme acceptance",
    },
  });
  expect(response.ok()).toBeTruthy();
  return (await response.json()).subject.id as string;
}

async function gotoSubject(page: any, subjectId: string, query = ""): Promise<void> {
  await page.goto(`/subjects/${encodeURIComponent(subjectId)}${query}`);
  await expect(page.getByTestId("subject-tabs")).toBeVisible();
}

async function setTheme(page: any, theme: "default" | "cream" | "dark" | "glass"): Promise<void> {
  await page.evaluate((value: string) => {
    document.documentElement.classList.remove("dark", "theme-glass", "theme-snow");
    if (value === "dark") document.documentElement.classList.add("dark");
    if (value === "default") document.documentElement.classList.add("theme-snow");
    if (value === "glass") document.documentElement.classList.add("dark", "theme-glass");
  }, theme);
}

test("UI-1 five entries, URL compatibility, drafts and four themes", async ({ page, request, browser }) => {
  test.setTimeout(600_000);
  const pageErrors: string[] = [];
  const consoleErrors: string[] = [];
  const allHosts = new Set(
    [bootstrap.web_port, bootstrap.backend_port, bootstrap.model_port].map((port) => `127.0.0.1:${port}`),
  );
  page.on("pageerror", (error) => pageErrors.push(error.message));
  page.on("console", (message) => {
    if (message.type() === "error") consoleErrors.push(message.text());
  });
  await page.route("**/*", async (route) => {
    const url = new URL(route.request().url());
    if (["data:", "blob:"].includes(url.protocol) || allHosts.has(url.host)) await route.continue();
    else await route.abort();
  });

  const subjectId = await createSubject(request, "偏微分方程 UI1", "2026秋");
  const encoded = encodeURIComponent(subjectId);
  const secondSubjectId = await createSubject(request, "线性代数 UI1", "2026春");
  expect(subjectId).toMatch(/[\u4e00-\u9fff]/);

  await page.goto("/settings/appearance");
  const chinese = page.getByRole("button", {name: "中文", exact: true}).first();
  if (await chinese.isVisible().catch(() => false)) await chinese.click();
  await expect(page.locator("html")).toHaveAttribute("lang", "zh");
  await page.waitForTimeout(600);

  const writes: string[] = [];
  page.on("request", (requestEvent) => {
    if (!["GET", "HEAD", "OPTIONS"].includes(requestEvent.method())) {
      writes.push(`${requestEvent.method()} ${new URL(requestEvent.url()).pathname}`);
    }
  });

  await gotoSubject(page, subjectId);
  await expect(page).toHaveURL(new RegExp(`/subjects/${encoded.replace(/[.*+?^${}()|[\]\\]/g, "\\$&")}\\?tab=materials$`));
  await expect(page.getByTestId("subject-tab-materials")).toHaveAttribute("aria-selected", "true");
  await expect(page.getByTestId("subject-tab-study")).toBeVisible();
  await expect(page.getByTestId("subject-tab-wrong")).toBeVisible();
  await expect(page.getByTestId("subject-tab-exam")).toBeVisible();
  await expect(page.getByTestId("subject-tab-summary")).toBeVisible();
  await expect(page.getByTestId("subject-panel-materials")).toBeVisible();
  await expect(page.getByTestId("subject-panel-study")).toHaveCount(0);
  await expect(page.getByTestId("subject-title")).toContainText("偏微分方程");
  await expect(page.getByTestId("subject-term")).toContainText("2026秋");

  writes.length = 0;
  await page.getByTestId("subject-tab-study").click();
  await expect(page).toHaveURL(/tab=study$/);
  await expect(page.getByTestId("subject-panel-study")).toBeVisible();
  await expect(page.getByTestId("subject-panel-materials")).toHaveCount(0);
  await page.goBack();
  await expect(page).toHaveURL(/tab=materials$/);
  await expect(page.getByTestId("subject-panel-materials")).toBeVisible();
  await page.goForward();
  await expect(page).toHaveURL(/tab=study$/);
  await page.reload();
  await expect(page).toHaveURL(/tab=study$/);
  await expect(page.getByTestId("subject-panel-study")).toBeVisible();
  expect(writes).toEqual([]);

  await page.goto(`/subjects/${encoded}?tab=knowledge`);
  await expect(page).toHaveURL(/tab=materials$/);
  await expect(page.getByTestId("subject-panel-materials")).toBeVisible();

  await page.goto(`/subjects/${encoded}?tab=not-a-tab`);
  await expect(page).toHaveURL(/tab=materials$/);
  await expect(page.getByTestId("subject-panel-materials")).toBeVisible();

  await page.goto(`/subjects/${encoded}?tab=profile`);
  await expect(page).toHaveURL(/tab=summary&section=profile$/);
  await expect(page.getByTestId("subject-panel-summary")).toBeVisible();
  await expect(page.getByTestId("subject-summary-profile")).toBeVisible();
  await expect(page.getByTestId("subject-summary-review")).toBeVisible();
  await expect(page.getByTestId("subject-summary-profile")).toHaveClass(/ring-1/);

  await page.goto(`/subjects/${encoded}?tab=review`);
  await expect(page).toHaveURL(/tab=summary&section=review$/);
  await expect(page.getByTestId("subject-summary-review")).toHaveClass(/ring-1/);
  await page.reload();
  await expect(page).toHaveURL(/tab=summary&section=review$/);
  await expect(page.getByTestId("subject-summary-profile")).toBeVisible();
  await expect(page.getByTestId("subject-summary-review")).toBeVisible();

  // Screenshot the shell only after the URL aliases have settled.
  await page.getByTestId("subject-tab-materials").click();
  await expect(page).toHaveURL(/tab=materials$/);
  for (const width of [1440, 1024, 390]) {
    await page.setViewportSize({ width, height: width === 390 ? 844 : 900 });
    await page.waitForTimeout(350);
    for (const theme of ["default", "cream", "dark", "glass"] as const) {
      await setTheme(page, theme);
      await page.waitForTimeout(350);
      expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth + 1)).toBe(true);
      await page.screenshot({
        path: path.join(screenshots, `shell-${width}-${theme}.png`),
        fullPage: false,
      });
    }
  }
  await page.setViewportSize({ width: 1280, height: 900 });
  await setTheme(page, "default");

  // The interface language is a page-local stored preference. Use a separate
  // context so this never mutates the backend fixture or the remaining test.
  const zhContext = await browser.newContext({
    viewport: { width: 1440, height: 900 },
    locale: "zh-CN",
  });
  await zhContext.addInitScript(() => {
    window.localStorage.setItem("deeptutor-language", "zh");
  });
  const zhPage = await zhContext.newPage();
  await zhPage.route("**/*", async (route) => {
    const url = new URL(route.request().url());
    if (["data:", "blob:"].includes(url.protocol) || allHosts.has(url.host)) await route.continue();
    else await route.abort();
  });
  await gotoSubject(zhPage, subjectId);
  await expect(zhPage.getByTestId("subject-tab-materials")).toHaveText("资料");
  await expect(zhPage.getByTestId("subject-tab-study")).toHaveText("学习索引");
  await expect(zhPage.getByTestId("subject-tab-wrong")).toHaveText("错题集");
  await expect(zhPage.getByTestId("subject-tab-exam")).toHaveText("课堂录音");
  await expect(zhPage.getByTestId("subject-tab-summary")).toHaveText("画像与复习");
  for (const width of [1440, 1024, 390]) {
    await zhPage.setViewportSize({ width, height: width === 390 ? 844 : 900 });
    await zhPage.waitForTimeout(350);
    for (const theme of ["default", "cream", "dark", "glass"] as const) {
      await setTheme(zhPage, theme);
      await zhPage.waitForTimeout(350);
      expect(await zhPage.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth + 1)).toBe(true);
      await zhPage.screenshot({
        path: path.join(screenshots, `shell-zh-${width}-${theme}.png`),
        fullPage: false,
      });
    }
  }
  await zhContext.close();

  // Profile draft: continue keeps it; explicit discard removes it; save failure
  // stays dirty and keeps the beforeunload/leave guard active.
  await page.getByTestId("subject-tab-summary").click();
  await expect(page).toHaveURL(/tab=summary&section=profile$/);
  await page.getByTestId("subject-profile-goals").fill("PRIVATE-UI1-GOAL");
  await page.getByTestId("subject-tab-materials").click();
  await expect(page.getByTestId("subject-draft-leave-dialog")).toBeVisible();
  await page.getByTestId("subject-draft-continue").click();
  await expect(page).toHaveURL(/tab=summary&section=profile$/);
  await expect(page.getByTestId("subject-profile-goals")).toHaveValue("PRIVATE-UI1-GOAL");
  expect(await page.evaluate(() => {
    const event = new Event("beforeunload", { cancelable: true });
    window.dispatchEvent(event);
    return event.defaultPrevented;
  })).toBe(true);

  // Browser back has already moved the address when the guard appears; a
  // cancelled back must restore the committed tab and keep the draft.
  await page.goBack();
  await expect(page.getByTestId("subject-draft-leave-dialog")).toBeVisible();
  await page.getByTestId("subject-draft-continue").click();
  await expect(page).toHaveURL(/tab=summary&section=profile$/);
  await expect(page.getByTestId("subject-profile-goals")).toHaveValue("PRIVATE-UI1-GOAL");

  await page.getByTestId("subject-tab-materials").click();
  await expect(page.getByTestId("subject-draft-leave-dialog")).toBeVisible();
  await page.getByTestId("subject-draft-discard").click();
  await expect(page).toHaveURL(/tab=materials$/);
  await page.getByTestId("subject-tab-summary").click();
  await expect(page.getByTestId("subject-profile-goals")).toHaveValue("");

  await page.getByTestId("subject-profile-goals").fill("SAVED-UI1-GOAL");
  await page.getByTestId("subject-save-profile").click();
  await expect(page.getByTestId("subject-message")).toContainText("画像已保存");
  await page.getByTestId("subject-tab-materials").click();
  await expect(page).toHaveURL(/tab=materials$/);
  await page.getByTestId("subject-tab-summary").click();
  await expect(page).toHaveURL(/tab=summary&section=profile$/);
  await expect(page.getByTestId("subject-profile-goals")).toHaveValue("SAVED-UI1-GOAL");

  await page.route("**/api/v1/subjects/*/profile", async (route) => {
    if (route.request().method() === "POST") {
      await route.fulfill({
        status: 503,
        contentType: "application/json",
        body: JSON.stringify({ detail: { code: "e2e_profile_failure", message: "E2E profile failure" } }),
      });
    } else {
      await route.continue();
    }
  });
  await page.getByTestId("subject-profile-goals").fill("FAILED-UI1-GOAL");
  await page.getByTestId("subject-save-profile").click();
  await expect(page.getByTestId("subject-profile-dirty")).toBeVisible();
  await page.getByTestId("subject-tab-materials").click();
  await expect(page.getByTestId("subject-draft-leave-dialog")).toBeVisible();
  await page.getByTestId("subject-draft-continue").click();
  await expect(page.getByTestId("subject-profile-goals")).toHaveValue("FAILED-UI1-GOAL");

  await page.getByTestId("subject-back").click();
  await expect(page.getByTestId("subject-draft-leave-dialog")).toBeVisible();
  await page.getByTestId("subject-draft-continue").click();
  await expect(page).toHaveURL(/tab=summary&section=profile$/);
  await page.getByTestId("subject-back").click();
  await expect(page.getByTestId("subject-draft-leave-dialog")).toBeVisible();
  await page.getByTestId("subject-draft-discard").click();
  await expect(page).toHaveURL(/\/subjects$/);

  await gotoSubject(page, secondSubjectId, "?tab=summary");
  await expect(page.getByTestId("subject-profile-goals")).toHaveValue("");
  await expect(page.getByTestId("subject-title")).toContainText("线性代数");

  expect(pageErrors).toEqual([]);
  expect(consoleErrors.filter((line) => !/favicon|ResizeObserver|status of 503/i.test(line))).toEqual([]);
});
