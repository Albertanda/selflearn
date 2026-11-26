import {expect, test, type APIRequestContext, type Page} from "@playwright/test";
import crypto from "node:crypto";
import fs from "node:fs";
import path from "node:path";

const evidence = process.env.S15_EVIDENCE_DIR!;
const boot = JSON.parse(fs.readFileSync(process.env.S15_BOOTSTRAP_FILE!, "utf8"));

async function fixture(request: APIRequestContext) {
  const response = await request.post("/api/v1/subjects", {multipart: {name: `SL02独立复核${crypto.randomUUID().slice(0, 6)}`, term: "2026"}});
  expect(response.ok(), await response.text()).toBeTruthy();
  const id = (await response.json()).subject.id as string;
  const base = `/api/v1/subjects/${encodeURIComponent(id)}`;
  const revision = (await (await request.get(base)).json()).revision;
  const uploaded = await request.post(`${base}/materials/upload`, {multipart: {
    files: {name: "review-current.txt", mimeType: "text/plain", buffer: Buffer.from("SL02 independent synthetic current text.")},
    kind: "textbook", request_id: crypto.randomUUID(), expected_revision: revision,
  }});
  expect(uploaded.status(), await uploaded.text()).toBe(202);
  const body = await uploaded.json();
  await expect.poll(async () => (await (await request.get(`${base}/jobs/${body.job.job_id}`)).json()).job.status, {timeout: 180_000}).toBe("completed");
  const materialResponse = await request.get(`${base}/materials/${body.materials[0].material_id}`);
  expect(materialResponse.ok(), await materialResponse.text()).toBeTruthy();
  const material = await materialResponse.json();
  const pub = (await (await request.get(`${base}/materials/${material.material_id}/publication`)).json()).publication;
  const pipeline = (await (await request.get(`${base}/materials/${material.material_id}/pipeline`)).json()).pipeline;
  return {id, base, material, pub, pipeline};
}

async function open(page: Page, id: string) {
  await page.addInitScript(() => localStorage.setItem("deeptutor-language", "en"));
  await page.goto(`/subjects/${encodeURIComponent(id)}`);
  await page.getByTestId("material-pipeline-details").first().click();
  await expect(page.getByTestId("pipeline-loading")).toBeHidden();
}

test.beforeEach(async ({page}) => {
  const allowed = new Set([boot.web_port, boot.backend_port, boot.model_port].map(port => `127.0.0.1:${port}`));
  await page.route("**/*", route => {
    const url = new URL(route.request().url());
    return ["data:", "blob:"].includes(url.protocol) || allowed.has(url.host) ? route.continue() : route.abort();
  });
});

test("details reflect partial and cancelled terminal states instead of queued", async ({page, request}) => {
  const f = await fixture(request);
  let status = "partial";
  await page.route(`**${f.base}/materials/${f.material.material_id}/pipeline`, route => route.fulfill({json: {pipeline: {...f.pipeline, status}}}));
  await open(page, f.id);
  await expect(page.getByTestId("pipeline-overall-status")).toContainText(/partial/i);
  await page.getByTestId("pipeline-close").click();
  status = "cancelled";
  await page.getByTestId("material-pipeline-details").first().click();
  await expect(page.getByTestId("pipeline-overall-status")).toContainText(/cancelled/i);
  await page.screenshot({path: path.join(evidence, "review-terminal-states.png"), fullPage: true});
});

// Read projections are controlled; upload/index/publish use the isolated real
// API with deterministic local provider boundaries.

test("open details poll until a task completes without reopening", async ({page, request}) => {
  const f = await fixture(request);
  let status = "running";
  let reads = 0;
  await page.route(`**${f.base}/materials/${f.material.material_id}/pipeline`, route => {
    reads += 1;
    return route.fulfill({json: {pipeline: {...f.pipeline, status}}});
  });
  await open(page, f.id);
  await expect(page.getByTestId("pipeline-overall-status")).toContainText(/processing|running/i);
  const before = reads;
  status = "completed";
  await expect(page.getByTestId("pipeline-overall-status")).toHaveText("Complete", {timeout: 10_000});
  expect(reads).toBeGreaterThan(before);
});

test("one failed read is visible and retry reloads current data", async ({page, request}) => {
  const f = await fixture(request);
  let fail = true;
  await page.route(`**${f.base}/materials/${f.material.material_id}/publication`, route => fail
    ? route.fulfill({status: 503, json: {detail: "temporary fixture failure"}})
    : route.fulfill({json: {publication: f.pub}}));
  await open(page, f.id);
  await expect(page.getByTestId("pipeline-load-error")).toBeVisible();
  await expect(page.getByTestId("pipeline-current-text")).toBeHidden();
  fail = false;
  await page.getByTestId("pipeline-refresh").click();
  await expect(page.getByTestId("pipeline-load-error")).toBeHidden();
  await expect(page.getByTestId("pipeline-current-text")).toContainText(f.pub.text_revision);
});

test("old material revision and invalidated generation are never current publication", async ({page, request}) => {
  const f = await fixture(request);
  let value = {...f.pub, material_revision: "mrev_old", text_revision: "OLD-PUBLICATION-MUST-NOT-SHOW"};
  await page.route(`**${f.base}/materials/${f.material.material_id}/publication`, route => route.fulfill({json: {publication: value}}));
  await open(page, f.id);
  await expect(page.getByTestId("pipeline-current-text")).toContainText(/out of date/i);
  await expect(page.getByTestId("pipeline-current-text")).not.toContainText("OLD-PUBLICATION-MUST-NOT-SHOW");
  value = {...f.pub, current: false, text_revision: "INVALID-GENERATION-MUST-NOT-SHOW"};
  await page.getByTestId("pipeline-refresh").click();
  await expect(page.getByTestId("pipeline-current-text")).toContainText(/out of date/i);
  await expect(page.getByTestId("pipeline-current-text")).not.toContainText("INVALID-GENERATION-MUST-NOT-SHOW");
});

function wave(): Buffer {
  const data = Buffer.alloc(16000 * 2);
  const header = Buffer.alloc(44);
  header.write("RIFF"); header.writeUInt32LE(36 + data.length, 4); header.write("WAVE", 8);
  header.write("fmt ", 12); header.writeUInt32LE(16, 16); header.writeUInt16LE(1, 20);
  header.writeUInt16LE(1, 22); header.writeUInt32LE(16000, 24); header.writeUInt32LE(32000, 28);
  header.writeUInt16LE(2, 32); header.writeUInt16LE(16, 34); header.write("data", 36);
  header.writeUInt32LE(data.length, 40);
  return Buffer.concat([header, data]);
}

test("synthetic audio ASR does not bypass explicit lecture import", async ({page, request}) => {
  test.setTimeout(180_000);
  const f = await fixture(request);
  await page.addInitScript(() => localStorage.setItem("deeptutor-language", "zh"));
  await page.goto(`/subjects/${encodeURIComponent(f.id)}?tab=exam`);
  const panel = page.getByTestId("asr-job-panel");
  await panel.getByTestId("asr-file-input").setInputFiles({name: "SL02-synthetic.wav", mimeType: "audio/wav", buffer: wave()});
  await expect(panel.locator("[data-asr-job-id]")).toBeVisible({timeout: 30_000});
  await expect(panel.getByTestId("asr-job-status")).toContainText("转写完成", {timeout: 90_000});
  const id = await panel.locator("[data-asr-job-id]").getAttribute("data-asr-job-id");
  const resultResponse = await request.get(`${f.base}/asr/jobs/${id}/result`);
  expect(resultResponse.ok(), await resultResponse.text()).toBeTruthy();
  const result = await resultResponse.json();
  expect(result.transcripts[0].text).toContain("E2E-TRANSCRIPT-B3");
  const before = await (await request.get(`${f.base}/materials?limit=100`)).json();
  expect(before.items.some((row: {representation: string}) => row.representation === "cleaned_transcript")).toBe(false);
  await page.getByTestId("lecture-source-list").locator("summary").click();
  await page.getByTestId("register-lecture-source").click();
  await expect(page.getByTestId("lecture-title")).toBeVisible({timeout: 30_000});
  await page.getByTestId("import-to-kb").click();
  await expect(page.getByTestId("clean-preview")).toBeVisible({timeout: 90_000});
  await page.getByTestId("confirm-import-lecture").click();
  await expect(page.getByTestId("lecture-import-status")).toContainText("可检索", {timeout: 90_000});
  const after = await (await request.get(`${f.base}/materials?limit=100`)).json();
  expect(after.items.some((row: {representation: string}) => row.representation === "cleaned_transcript")).toBe(true);
  fs.writeFileSync(path.join(evidence, "review-audio-result.json"), JSON.stringify({
    mode: "synthetic WAV, installed ffmpeg/ffprobe, local protocol ASR/LLM/embedding fixtures",
    real_provider_calls: 0, transcript_count: result.transcripts.length,
    automatic_kb_import: false, explicit_kb_import: true,
  }, null, 2));
});
