import { expect, test, type Page, type APIRequestContext } from "@playwright/test";
import fs from "node:fs";
import path from "node:path";

const stage = process.env.S15_EVIDENCE_DIR!;
const shots = path.join(stage, "appearance");
fs.mkdirSync(shots, {recursive: true});

async function createSubject(request: APIRequestContext, name: string) {
  const response = await request.post("/api/v1/subjects", {multipart: {name, term: "2026秋"}});
  expect(response.ok()).toBeTruthy();
  return encodeURIComponent((await response.json()).subject.id as string);
}

async function theme(page: Page, value: string) {
  const previous = page.url();
  const ready = page.waitForResponse(r => r.url().endsWith("/api/v1/system/status") && r.request().method() === "GET");
  await page.goto("/settings/appearance");
  await ready;
  const index = ["default", "cream", "dark", "glass"].indexOf(value);
  const card = page.locator("button.group[aria-pressed]").nth(index);
  const saved = page.waitForResponse(r => r.url().endsWith("/api/v1/settings/ui") && r.request().method() !== "GET");
  await card.click();
  expect((await saved).ok()).toBeTruthy();
  await expect(card).toHaveAttribute("aria-pressed", "true");
  await page.goto(previous);
}

async function internalOverflow(page: Page, selector: string) {
  return page.locator(selector).evaluate(node => ({width: node.clientWidth, scroll: node.scrollWidth}));
}

test("overall: long subject names leave list actions visible on narrow screens", async ({page, request}) => {
  const id = await createSubject(request, "PDE_" + "LongCourseName".repeat(6));
  await page.setViewportSize({width: 390, height: 844});
  await page.goto("/subjects");
  const link = page.locator(`a[data-testid="subject-detail-link"][href^="/subjects/${id}"]`);
  await expect(link).toBeVisible();
  await page.screenshot({path: path.join(shots, "long-subject-list.png")});
  const box = await link.boundingBox();
  expect(box!.x + box!.width).toBeLessThanOrEqual(390);
  // documentElement alone misses horizontal overflow inside AppShell's scroll pane.
  const bounds = await internalOverflow(page, '[data-testid="subjects-list"]');
  expect(bounds.scroll).toBeLessThanOrEqual(bounds.width + 1);
});

test("overall: summary anchors stay below sticky tabs and dirty badge is readable", async ({page, request}) => {
  const id = await createSubject(request, "画像定位检查");
  await page.setViewportSize({width: 390, height: 640});
  await page.goto(`/subjects/${id}?tab=summary&section=review`);
  await expect(page.getByTestId("subject-summary-review")).toBeVisible();
  await expect.poll(async () => {
    const heading = await page.getByTestId("subject-summary-review").locator("h2").boundingBox();
    const tabs = await page.getByTestId("subject-tabs").boundingBox();
    return heading!.y - (tabs!.y + tabs!.height);
  }).toBeGreaterThanOrEqual(0);
  await page.goto(`/subjects/${id}?tab=summary&section=profile`);
  await expect(page.getByTestId("subject-profile-goals")).toBeEnabled();
  await theme(page, "dark");
  await page.getByTestId("subject-profile-goals").fill("尚未保存的学习目标");
  const badge = page.getByTestId("subject-profile-dirty");
  await expect(badge).toBeVisible();
  const ratio = await badge.evaluate(node => {
    const rgb = (s: string) => s.match(/[\d.]+/g)!.map(Number);
    const fg = rgb(getComputedStyle(node).color);
    const base = rgb(getComputedStyle(node.closest("section")!).backgroundColor);
    const overlay = rgb(getComputedStyle(node).backgroundColor);
    const alpha = overlay[3] ?? 1;
    const bg = base.map((c, i) => c * (1 - alpha) + overlay[i] * alpha);
    const lum = (v: number[]) => v.slice(0, 3).map(c => c / 255).map(c => c <= .04045 ? c / 12.92 : ((c + .055) / 1.055) ** 2.4).reduce((s, c, i) => s + c * [.2126, .7152, .0722][i], 0);
    return (Math.max(lum(fg), lum(bg)) + .05) / (Math.min(lum(fg), lum(bg)) + .05);
  });
  await page.screenshot({path: path.join(shots, "summary-dirty-dark.png")});
  expect(ratio).toBeGreaterThanOrEqual(4.5);
});

test("overall: Office MIME and unbroken file notes do not spill across actions", async ({page, request}) => {
  const id = await createSubject(request, "文件行布局检查");
  const base = `/api/v1/subjects/${id}`;
  const catalog = await (await request.get(base)).json();
  const upload = await request.post(`${base}/materials/upload`, {multipart: {
    files: {name: "lecture.txt", mimeType: "text/plain", buffer: Buffer.from("课堂材料")},
    kind: "ppt", expected_revision: catalog.revision, request_id: crypto.randomUUID(),
  }});
  expect(upload.ok()).toBeTruthy();
  // Display-only fixture: use common PPTX MIME and a URL-like unbroken note.
  // Real upload/index operations are covered in the workflow suite.
  await page.route(`**${base}/materials?*`, async route => {
    const response = await route.fetch();
    const body = await response.json();
    for (const material of body.items ?? []) {
      material.mime_type = "application/vnd.openxmlformats-officedocument.presentationml.presentation";
      material.presentation = {...material.presentation, note: "https://example.test/" + "segment".repeat(30)};
    }
    await route.fulfill({response, json: body});
  });
  await page.setViewportSize({width: 390, height: 844});
  await page.goto(`/subjects/${id}?tab=materials`);
  const row = page.getByTestId("material-row").first();
  await expect(row).toContainText("presentationml");
  await page.screenshot({path: path.join(shots, "office-mime.png")});
  const bounds = await row.evaluate(node => ({width: node.clientWidth, scroll: node.scrollWidth}));
  expect(bounds.scroll).toBeLessThanOrEqual(bounds.width + 1);
  const name = await row.getByTestId("material-primary-name").boundingBox();
  expect(name!.width).toBeGreaterThanOrEqual(bounds.width / 2);
  await row.getByTestId("material-note-toggle").click();
  const expanded = await row.evaluate(node => ({width: node.clientWidth, scroll: node.scrollWidth}));
  expect(expanded.scroll).toBeLessThanOrEqual(expanded.width + 1);
});

test("overall: complementary visual matrix covers home, list, materials and summary", async ({page, request}) => {
  test.setTimeout(360_000);
  const id = await createSubject(request, "界面整体复核");
  const errors: string[] = [];
  const writes: string[] = [];
  page.on("pageerror", e => errors.push(e.message));
  page.on("request", r => {
    if (new URL(r.url()).pathname.startsWith("/api/v1/subjects") && r.method() !== "GET") writes.push(r.method() + " " + new URL(r.url()).pathname);
  });
  await page.goto("/settings/appearance");
  await page.getByRole("button", {name: "中文", exact: true}).first().click();
  await expect(page.locator("html")).toHaveAttribute("lang", "zh");
  for (const width of [1440, 390]) {
    await page.setViewportSize({width, height: width === 390 ? 844 : 1000});
    for (const view of ["home", "subjects", "materials", "summary"]) {
      await page.goto(view === "home" || view === "subjects" ? `/${view}` : `/subjects/${id}?tab=${view}`);
      if (view === "materials" || view === "summary") await expect(page.getByTestId(`subject-panel-${view}`)).toBeVisible();
      else if (view === "subjects") await expect(page.getByTestId("subject-detail-link").first()).toBeVisible();
      for (const skin of ["default", "cream", "dark", "glass"]) {
        await theme(page, skin);
        if (view === "materials" || view === "summary") await expect(page.getByTestId(`subject-panel-${view}`)).toBeVisible();
        else if (view === "subjects") await expect(page.getByTestId("subject-detail-link").first()).toBeVisible();
        else await expect(page.locator("main")).toBeVisible();
        if (view === "summary") {
          const colors = await page.getByTestId("subject-summary-profile").evaluate(node => {
            const style = getComputedStyle(node);
            const probe = document.createElement("span");
            probe.style.color = style.getPropertyValue("--tw-ring-color");
            node.appendChild(probe);
            const ring = getComputedStyle(probe).color;
            probe.remove();
            return {ring, border: style.borderTopColor};
          });
          expect(colors.ring).toBe(colors.border);
        }
        await page.screenshot({path: path.join(shots, `${skin}-${width}-${view}.png`)});
        // Both viewport and the subject-owned scroll container matter.
        expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth + 1)).toBe(true);
        if (view === "materials" || view === "summary") {
          const bounds = await internalOverflow(page, '[data-testid="subject-shell"]');
          expect(bounds.scroll).toBeLessThanOrEqual(bounds.width + 1);
        }
      }
    }
  }
  expect(errors).toEqual([]);
  expect(writes).toEqual([]);
});
