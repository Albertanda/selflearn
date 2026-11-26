import { expect, test } from "@playwright/test";
import { chooseMaterialAction } from "./helpers/subject-ui";

async function subject(request: any, suffix: string): Promise<string> {
  const response = await request.post("/api/v1/subjects", {
    multipart: { name: `协调验收 ${suffix}`, term: "2026秋" },
  });
  expect(response.ok()).toBeTruthy();
  return (await response.json()).subject.id;
}

async function summary(page: any, id: string) {
  await page.goto(`/subjects/${encodeURIComponent(id)}?tab=summary`);
  await expect(page.getByTestId("subject-summary-panel")).toBeVisible();
  await expect(page.getByTestId("subject-term")).toHaveText("2026秋");
}

test("sidebar navigation protects unsaved profile", async ({ page, request }) => {
  const id = await subject(request, "侧栏");
  await summary(page, id);
  await page.getByTestId("subject-profile-goals").fill("UNSAVED SIDEBAR");
  await page.locator('a[href="/subjects"]').first().click();
  await expect(page.getByTestId("subject-draft-leave-dialog")).toBeVisible();
  await page.getByTestId("subject-draft-continue").click();
  await expect(page.getByTestId("subject-profile-goals")).toHaveValue("UNSAVED SIDEBAR");
});

for (const legacy of [false, true]) test(`browser back leaving subject protects unsaved profile (legacy=${legacy})`, async ({ page, request }) => {
  let nativePrompts = 0;
  let allowNative = false;
  page.on("dialog", async dialog => {
    nativePrompts += 1;
    if (allowNative) await dialog.accept();
    else await dialog.dismiss();
  });
  if (legacy) await page.addInitScript(() => {
    Object.defineProperty(window, "navigation", {value: undefined, configurable: true});
  });
  const id = await subject(request, `返回-${legacy}`);
  await page.goto("/subjects");
  await page.locator(`a[data-testid="subject-detail-link"][href^="/subjects/${encodeURIComponent(id)}"]`).first().click();
  await expect(page.getByTestId("subject-panel-materials")).toBeVisible();
  await page.getByTestId("subject-tab-summary").click();
  await expect(page).toHaveURL(/tab=summary/);
  await expect(page.getByTestId("subject-term")).toHaveText("2026秋");
  await page.getByTestId("subject-profile-goals").fill("UNSAVED BACK");
  await expect.poll(() => page.evaluate(() => {
    const event = new Event("beforeunload", {cancelable: true});
    window.dispatchEvent(event);
    return event.defaultPrevented;
  })).toBe(true);
  await page.evaluate(() => window.history.go(-2));
  await expect.poll(async () => nativePrompts > 0 || await page.getByTestId("subject-draft-leave-dialog").isVisible()).toBe(true);
  if (await page.getByTestId("subject-draft-leave-dialog").isVisible()) {
    await page.getByTestId("subject-draft-continue").click();
  }
  await expect(page.getByTestId("subject-profile-goals")).toHaveValue("UNSAVED BACK");
  allowNative = true;
  await page.evaluate((distance) => window.history.go(distance), legacy ? -1 : -2);
  if (await page.getByTestId("subject-draft-leave-dialog").isVisible()) {
    await page.getByTestId("subject-draft-discard").click();
  }
  await expect(page).toHaveURL(/\/subjects$/);
});

test("single business dialog keeps body draft through download and close choices", async ({ page, request }) => {
  const id = await subject(request, "草稿范围");
  const base = `/api/v1/subjects/${encodeURIComponent(id)}`;
  const catalog = await (await request.get(base)).json();
  const upload = await request.post(`${base}/materials/upload`, { multipart: {
    files: {name: "draft.md", mimeType: "text/markdown", buffer: Buffer.from("# ORIGINAL\n\nbody\n")},
    kind: "textbook", request_id: crypto.randomUUID(), expected_revision: catalog.revision,
  }});
  expect(upload.ok()).toBeTruthy();
  await page.goto(`/subjects/${encodeURIComponent(id)}?tab=materials`);
  const row = page.getByTestId("material-row").first();
  await expect(row).toBeVisible({timeout: 60_000});
  await row.getByTestId("preview-material").click();
  await page.getByTestId("edit-material-text").click();
  await page.getByTestId("text-editor-block").first().fill("UNSAVED BODY");

  // A download anchor is not SPA navigation and must leave the body draft
  // armed. The contextual original link stays reachable inside the editor.
  const downloading = page.waitForEvent("download");
  await page.getByTestId("preview-download-material").click();
  expect((await downloading).suggestedFilename()).toBe("draft.md");
  await expect(page.getByTestId("subject-draft-leave-dialog")).toHaveCount(0);
  await expect(page.getByTestId("text-editor-block").first()).toHaveValue("UNSAVED BODY");

  // Continue keeps the editor and its draft; only an explicit discard closes
  // the business dialog.
  await page.getByTestId("material-preview-close").click();
  await expect(page.getByTestId("subject-draft-leave-dialog")).toBeVisible();
  await page.getByTestId("subject-draft-continue").click();
  await expect(page.getByTestId("text-editor-block").first()).toHaveValue("UNSAVED BODY");
  await page.getByTestId("material-preview-close").click();
  await expect(page.getByTestId("subject-draft-leave-dialog")).toBeVisible();
  await page.getByTestId("subject-draft-discard").click();
  await expect(page.getByTestId("material-preview")).toHaveCount(0);

  // Metadata is independently scoped: its close confirmation only owns the
  // metadata draft, and the original row menu remains the single entry.
  await chooseMaterialAction(row, "edit-material-presentation");
  await page.getByTestId("material-display-name").fill("UNSAVED NAME");
  await page.getByTestId("material-presentation-close").click();
  await expect(page.getByTestId("subject-draft-leave-dialog")).toBeVisible();
  await page.getByTestId("subject-draft-discard").click();
  await expect(page.getByTestId("material-presentation-editor")).toHaveCount(0);
  await expect(page.getByTestId("subject-draft-leave-dialog")).toHaveCount(0);
});

test("review-pack request retains the pre-UI unfiltered term", async ({ page, request }) => {
  const id = await subject(request, "复习范围");
  await summary(page, id);
  let submitted: string | null = null;
  await page.route("**/review-pack", async route => {
    submitted = route.request().postData() ?? "";
    await route.fulfill({status: 503, contentType: "application/json", body: JSON.stringify({detail: "synthetic"})});
  });
  const captured = page.waitForRequest(req => req.method() === "POST" && /review-guide|review-pack/.test(req.url()));
  await page.getByTestId("subject-review-pdf").click();
  const req = await captured;
  const body = req.postData() ?? submitted ?? "";
  expect(body).toMatch(/name="term"\r\n\r\n\r\n/);
});

test("tabs support roving keyboard focus and activation", async ({ page, request }) => {
  const id = await subject(request, "键盘");
  await page.goto(`/subjects/${encodeURIComponent(id)}?tab=materials`);
  await expect(page.getByTestId("subject-tab-materials")).toHaveAttribute("aria-selected", "true");
  await page.getByTestId("subject-tab-materials").focus();
  await page.keyboard.press("ArrowRight");
  await expect(page.getByTestId("subject-tab-study")).toBeFocused();
  await page.keyboard.press("Enter");
  await expect(page.getByTestId("subject-tab-study")).toHaveAttribute("aria-selected", "true");
  await page.setViewportSize({width: 390, height: 844});
  await page.keyboard.press("End");
  await expect(page.getByTestId("subject-tab-summary")).toBeFocused();
  await expect(page.getByTestId("subject-tab-summary")).toBeInViewport();
  await page.keyboard.press("Enter");
  await expect(page.getByTestId("subject-tab-summary")).toHaveAttribute("aria-selected", "true");
});
