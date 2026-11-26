import {expect, test} from "@playwright/test";
import {randomUUID} from "node:crypto";
import fs from "node:fs";
import path from "node:path";

const stage = process.env.S15_EVIDENCE_DIR!;

test("SD05 material page batch repair pauses on a shared budget and resumes without resending successes", async ({page, request}) => {
  test.setTimeout(360_000);
  const errors: string[] = [];
  page.on("pageerror", error => errors.push(error.message));
  const created = await (await request.post("/api/v1/subjects", {multipart: {name: "SD05 批量修复", term: "2026"}})).json();
  const id = created.subject.id as string;
  const base = `/api/v1/subjects/${encodeURIComponent(id)}`;
  const policy = await (await request.get(`${base}/document-policy`)).json();
  const disabled = await request.put(`${base}/document-policy`, {data: {
    request_id: randomUUID(), expected_revision: policy.revision, auto_repair_after_parse: false,
  }});
  expect(disabled.ok(), await disabled.text()).toBe(true);
  await page.goto(`/subjects/${encodeURIComponent(id)}?tab=materials`);
  const files = [1, 2].map(n => ({
    name: `sd05-unicode-${n}.pdf`,
    bytes: Buffer.concat([
      fs.readFileSync(path.join(__dirname, `fixtures/f04-unicode-${n}.pdf`)),
      Buffer.from(`\n% SD05 unique ${randomUUID()}\n`),
    ]).toString("base64"),
  }));
  const revision = (await (await request.get(base)).json()).revision;
  const uploaded = await page.evaluate(async ({base, files, revision}) => {
    const form = new FormData();
    form.append("kind", "textbook");
    form.append("expected_revision", revision);
    form.append("request_id", crypto.randomUUID());
    for (const file of files) {
      const bytes = Uint8Array.from(atob(file.bytes), ch => ch.charCodeAt(0));
      form.append("files", new Blob([bytes], {type: "application/pdf"}), file.name);
    }
    const response = await fetch(`${base}/materials/upload`, {method: "POST", body: form});
    return {status: response.status, body: await response.json()};
  }, {base, files, revision});
  expect(uploaded.status, JSON.stringify(uploaded.body)).toBe(202);
  const jobId = uploaded.body.job.job_id;
  await expect.poll(async () => {
    const job = (await (await request.get(`${base}/jobs/${jobId}`)).json()).job;
    return job.status;
  }, {timeout: 150_000}).toMatch(/^(completed|failed|interrupted|cancelled)$/);
  // Explicit user marks make the batch target deterministic even if a prior
  // regression test reused an already-clean parser cache.
  for (const material of uploaded.body.materials) {
    const preview = await (await request.get(`${base}/materials/${material.material_id}/document-preview?limit=1`)).json();
    const unit = preview.units?.[0];
    expect(unit, JSON.stringify(preview)).toBeTruthy();
    const marked = await request.post(`${base}/document-repair/marks`, {data: {
      request_id: randomUUID(), material_id: material.material_id,
      expected_material_revision: material.revision, expected_source_sha256: material.sha256,
      expected_parse_revision: preview.parse_revision, locator: {page: unit.page ?? unit.slide},
      action: "mark",
    }});
    expect(marked.status(), await marked.text()).toBe(200);
  }
  await expect.poll(async () => {
    const value = await (await request.get(`${base}/document-repair/summary`)).json();
    return value.target_count;
  }, {timeout: 30_000}).toBeGreaterThan(0);
  await page.reload();
  await page.getByTestId("materials-tools-more").click();
  await page.getByTestId("open-batch-repair").click();
  const dialog = page.getByTestId("document-batch-repair");
  await expect(dialog.getByTestId("batch-repair-summary")).toBeVisible({timeout: 30_000});
  await expect(dialog.getByTestId("batch-repair-targets")).toContainText(/sd05-unicode|SD05|unicode/i, {timeout: 30_000});
  await dialog.getByTestId("document-batch-budget-summary").click();
  await dialog.getByTestId("batch-calls").fill("1");
  const callsBeforeStart = (await (await request.get(`${process.env.S15_MODEL_ORIGIN}/md/requests`)).json()).requests.length;
  const started = page.waitForResponse(r => r.request().method() === "POST" && r.url().endsWith("/document-repair"));
  await dialog.getByTestId("batch-repair-start").click();
  const startResponse = await started;
  expect(startResponse.status(), await startResponse.text()).toBe(200);
  await expect.poll(async () => {
    const value = (await (await request.get(`${base}/document-repair/${(await startResponse.json()).job.job_id}`)).json());
    return value.job.status;
  }, {timeout: 120_000}).toBe("interrupted");
  await expect(dialog.getByTestId("batch-repair-job-status")).toHaveAttribute("data-status", "interrupted");
  const callsBeforeResume = (await (await request.get(`${process.env.S15_MODEL_ORIGIN}/md/requests`)).json()).requests.length;
  expect(callsBeforeResume - callsBeforeStart).toBe(1);
  // A reload must recover the paused durable parent, including the cumulative budget.
  await page.reload();
  await page.getByTestId("materials-tools-more").click();
  await page.getByTestId("open-batch-repair").click();
  await expect(dialog.getByTestId("batch-repair-job-status")).toHaveAttribute("data-status", "interrupted");
  await expect(dialog.getByTestId("batch-repair-resume")).toBeVisible();
  await dialog.getByTestId("document-batch-budget-summary").click();
  await dialog.getByTestId("batch-calls").fill("4");
  const resumed = page.waitForResponse(r => r.request().method() === "POST" && /\/document-repair\/[^/]+\/resume$/.test(r.url()));
  await dialog.getByTestId("batch-repair-resume").click();
  const resumeResponse = await resumed;
  expect(resumeResponse.status(), await resumeResponse.text()).toBe(200);
  const resumedId = (await resumeResponse.json()).job.job_id;
  await expect.poll(async () => {
    const value = (await (await request.get(`${base}/document-repair/${resumedId}`)).json());
    return value.job.status;
  }, {timeout: 120_000}).toBe("completed");
  await expect(dialog.getByTestId("batch-repair-job-status")).toHaveAttribute("data-status", "completed");
  const final = (await (await request.get(`${base}/document-repair/${resumedId}`)).json());
  const succeeded = final.results.filter((row: any) => row.status === "succeeded").length;
  const callsAfterResume = (await (await request.get(`${process.env.S15_MODEL_ORIGIN}/md/requests`)).json()).requests.length;
  expect(succeeded).toBe(2);
  expect(callsAfterResume - callsBeforeResume).toBe(1);
  expect(final.budget.wire_calls).toBe(2);
  expect(final.job.coverage.total).toBe(2);
  await page.screenshot({path: path.join(stage, "sd05-batch-repair.png")});
  await dialog.getByTestId("batch-repair-targets").getByRole("button").first().click();
  await expect(page.getByTestId("document-page-1")).toBeVisible();
  const mark = page.getByTestId("document-page-1").getByTestId("page-repair-mark");
  const initialMarkText = await mark.innerText();
  await mark.click();
  await expect(mark).not.toHaveText(initialMarkText);
  await mark.click();
  await expect(mark).toHaveText(initialMarkText);
  expect((await (await request.get(`${process.env.S15_MODEL_ORIGIN}/md/requests`)).json()).requests.length).toBe(callsAfterResume);
  await page.getByTestId("material-preview-close").click();
  await page.setViewportSize({width: 390, height: 844});
  await page.getByTestId("materials-tools-more").click();
  await page.getByTestId("open-batch-repair").click();
  await expect(dialog.getByTestId("batch-repair-job-status")).toHaveAttribute("data-status", "completed");
  const rect = await dialog.boundingBox();
  expect(rect!.width).toBeLessThanOrEqual(390);
  await page.screenshot({path: path.join(stage, "sd05-batch-narrow.png")});
  await page.keyboard.press("Escape");
  await expect(dialog).toHaveCount(0);
  expect(errors).toEqual([]);
  fs.writeFileSync(path.join(stage, "sd05-browser-result.json"), JSON.stringify({
    upload_job: jobId, paused_job: (await startResponse.json()).job.job_id, resumed_job: resumedId,
    succeeded, calls_before_start: callsBeforeStart, calls_before_resume: callsBeforeResume, calls_after_resume: callsAfterResume,
    cumulative_wire_calls: final.budget.wire_calls, restored_after_reload: true, located_and_unmarked: true,
    final_status: final.job.status, page_errors: errors,
  }, null, 2) + "\n");
});
