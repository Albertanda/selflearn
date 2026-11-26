import {expect, test} from "@playwright/test";
import {randomUUID} from "node:crypto";
import fs from "node:fs";
import path from "node:path";
import {openDocumentRecognition} from "./helpers/subject-ui";

const stage = process.env.S15_EVIDENCE_DIR!;
const fixture = path.join(__dirname, "fixtures", "pde-fix2-quality.pdf");

test("SD03 document status shows actual/desired engine and the reuse decision without model work", async ({page, request}) => {
  test.setTimeout(180_000);
  const errors: string[] = [];
  page.on("pageerror", error => errors.push(error.message));
  const created = await (await request.post("/api/v1/subjects", {
    multipart: {name: "SD03 状态", term: "2026"},
  })).json();
  const id = created.subject.id as string;
  const base = `/api/v1/subjects/${encodeURIComponent(id)}`;
  const bytes = fs.readFileSync(fixture);
  const uploaded = await request.post(`${base}/materials/upload`, {multipart: {
    files: {name: "sd03-status.pdf", mimeType: "application/pdf", buffer: bytes},
    kind: "textbook", request_id: randomUUID(),
    expected_revision: (await (await request.get(base)).json()).revision,
  }});
  expect(uploaded.status(), await uploaded.text()).toBe(202);
  const mid = (await uploaded.json()).materials[0].material_id as string;
  await expect.poll(async () => {
    const jobs = (await (await request.get(`${base}/jobs?kind=document_prepare&limit=20`)).json()).items;
    return jobs.find((job: any) => job.source_set.some((source: any) => source.material_id === mid))?.status ?? "none";
  }, {timeout: 120_000}).toMatch(/completed|failed/);
  const status = await (await request.get(`${base}/materials/${mid}/document-status`)).json();
  expect(status.actual_engine).toBe("text_only");
  expect(status.desired_engine).toBe("text_only");
  expect(status.reuse).toBeTruthy();
  expect(status.reuse.action).toMatch(/reuse|viewable|re_evaluate|pages_repair|reparse/);
  expect(status.reuse.requires_reparse).toBe(false);
  await page.goto(`/subjects/${encodeURIComponent(id)}?tab=materials`);
  await page.getByTestId("material-row").filter({hasText: "sd03-status.pdf"}).first().waitFor();
  await openDocumentRecognition(page.getByTestId("material-row").filter({hasText: "sd03-status.pdf"}).first());
  const panel = page.getByTestId("document-recognition-panel");
  await expect(panel.getByTestId("document-actual-engine")).toContainText("text_only");
  await expect(panel.getByTestId("document-desired-engine")).toContainText("text_only");
  await expect(panel.getByTestId("document-reuse-status")).toBeVisible();
  await expect(panel.getByTestId("document-reuse-status")).toHaveAttribute("data-action", status.reuse.action);
  await expect(panel.getByTestId("document-reuse-status")).toContainText(/可复用|需本地复评|需修复|可查看|reused|viewable|re-evaluat|repair/i);
  await page.screenshot({path: path.join(stage, "sd03-document-status.png")});
  expect(errors).toEqual([]);
  fs.writeFileSync(path.join(stage, "sd03-browser-result.json"), JSON.stringify({
    material_id: mid, actual_engine: status.actual_engine,
    desired_engine: status.desired_engine, reuse: status.reuse, page_errors: errors,
  }, null, 2) + "\n");
});
