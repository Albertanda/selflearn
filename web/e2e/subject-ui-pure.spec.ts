import { expect, test } from "@playwright/test";
import fs from "node:fs";
import path from "node:path";

const stage = process.env.S15_EVIDENCE_DIR!;
const bootstrap = JSON.parse(fs.readFileSync(process.env.S15_BOOTSTRAP_FILE!, "utf8"));

function lineCount(file: string): number {
  if (!fs.existsSync(file)) return 0;
  return fs.readFileSync(file, "utf8").split("\n").filter(Boolean).length;
}

test("UI-1 pure browsing starts no business write, index job or model call", async ({ page, request }) => {
  test.setTimeout(180_000);
  const writes: string[] = [];
  page.on("request", (event) => {
    const url = new URL(event.url());
    if (url.pathname.startsWith("/api/v1/subjects") && event.method() !== "GET") {
      writes.push(`${event.method()} ${url.pathname}`);
    }
  });

  const created = await request.post("/api/v1/subjects", {
    multipart: { name: "纯浏览 UI1", term: "2026秋", description: "zero-side-effect browse" },
  });
  expect(created.ok()).toBeTruthy();
  const subjectId = (await created.json()).subject.id as string;
  const encoded = encodeURIComponent(subjectId);
  const modelLog = path.join(stage, "run-logs", `${bootstrap.run_label}-model.jsonl`);
  const before = lineCount(modelLog);

  await page.goto(`/subjects/${encoded}`);
  await expect(page.getByTestId("subject-title")).toHaveText("纯浏览 UI1");
  await expect(page).toHaveURL(/tab=materials$/);

  const tabs = ["study", "wrong", "exam", "summary", "materials"] as const;
  for (const tab of tabs) {
    await page.getByTestId(`subject-tab-${tab}`).click();
    await expect(page).toHaveURL(tab === "summary"
      ? /tab=summary&section=profile$/
      : new RegExp(`tab=${tab}$`));
  }
  await expect(page.getByTestId("subject-tab-materials")).toHaveAttribute("aria-selected", "true");
  await page.reload();
  await expect(page).toHaveURL(/tab=materials$/);

  await page.goto(`/subjects/${encoded}?tab=knowledge`);
  await expect(page).toHaveURL(/tab=materials$/);
  await page.goto(`/subjects/${encoded}?tab=profile`);
  await expect(page).toHaveURL(/tab=summary&section=profile$/);
  await page.goto(`/subjects/${encoded}?tab=review`);
  await expect(page).toHaveURL(/tab=summary&section=review$/);
  await page.goto(`/subjects/${encoded}?tab=unknown`);
  await expect(page).toHaveURL(/tab=materials$/);
  await page.waitForTimeout(500);

  expect(writes).toEqual([]);
  expect(lineCount(modelLog)).toBe(before);
});
