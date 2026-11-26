import {expect, test} from "@playwright/test";
import {createHash, randomUUID} from "node:crypto";
import fs from "node:fs";
import path from "node:path";
import {openDocumentRecognition} from "./helpers/subject-ui";

const stage = process.env.S15_EVIDENCE_DIR!;
const bootstrap = JSON.parse(fs.readFileSync(process.env.S15_BOOTSTRAP_FILE!, "utf8"));

test("F03 real API and local model: all 17 pages, finite resume and readable merged candidate", async ({page, request}) => {
  test.setTimeout(360_000);
  const errors: string[] = [];
  page.on("pageerror", e => errors.push(e.message));
  const subject = await (await request.post("/api/v1/subjects", {multipart: {name: "F03 实际链路", term: "2026"}})).json();
  const base = `/api/v1/subjects/${encodeURIComponent(subject.subject.id)}`;
  const bytes = fs.readFileSync(path.join(__dirname, "fixtures/f03-17.pdf"));
  const uploaded = await request.post(`${base}/materials/upload`, {multipart: {
    files: {name: "f03-review.pdf", mimeType: "application/pdf", buffer: bytes}, kind: "ppt",
    request_id: randomUUID(), expected_revision: (await (await request.get(base)).json()).revision,
  }});
  expect(uploaded.status()).toBe(202);
  const mid = (await uploaded.json()).materials[0].material_id;
  const waitJob = async (id: string) => {
    let job: any;
    await expect.poll(async () => {
      job = (await (await request.get(`${base}/jobs/${id}`)).json()).job;
      return job.status;
    }, {timeout: 150_000}).toMatch(/^(completed|failed|cancelled|interrupted)$/);
    return job;
  };
  await expect.poll(async () => {
    const jobs = (await (await request.get(`${base}/jobs?kind=document_prepare&limit=20`)).json()).items;
    return jobs.find((j: any) => j.source_set.some((s: any) => s.material_id === mid))?.status;
  }, {timeout: 120_000}).toMatch(/^(completed|failed)$/);
  const caps = await (await request.get(`${base}/document-capabilities`)).json();
  const engine = caps.options.find((o: any) => o.option_id === "text_only").request;
  // Seed only the parser's synthetic input IR, then use the real job/candidate
  // pipeline. No job, repair POST, candidate GET or model response is fulfilled.
  const hash = createHash("sha256").update(bytes).digest("hex").slice(0, 16);
  const cache = path.join(bootstrap.source_root, "data/parse_cache", hash.slice(0, 2), hash, engine.parser_signature);
  fs.mkdirSync(cache, {recursive: true});
  const blocks = Array.from({length: 17}, (_, i) => ({type: "text", page_idx: i, text: `BROKEN PAGE ${i + 1} ${"�".repeat(30)}`}));
  fs.writeFileSync(path.join(cache, "review_content_list.json"), JSON.stringify(blocks));
  fs.writeFileSync(path.join(cache, "review.md"), blocks.map(b => b.text).join("\n"));
  fs.writeFileSync(path.join(cache, "manifest.json"), JSON.stringify({engine: "text_only", signature: engine.parser_signature, source_hash: hash, source_name: "f03-review.pdf", backend_mode: "builtin"}));
  const status = await (await request.get(`${base}/materials/${mid}/document-status`)).json();
  const parse = await request.post(`${base}/materials/${mid}/document-parse-jobs`, {data: {
    request_id: randomUUID(), expected_material_revision: status.material_revision,
    expected_effective_text_signature: status.effective_text_signature, engine_request: engine,
    scope: "all", pages: [], max_pages: null, force: false, allow_fallback: false,
    auto_repair_after_parse: false,
  }});
  expect(parse.status(), await parse.text()).toBe(202);
  const parsed = await waitJob((await parse.json()).job.job_id);
  expect(parsed.status).toBe("completed");
  const revision = parsed.document.candidate_parse_revision;
  const wireStart = (await (await request.get(`${process.env.S15_MODEL_ORIGIN}/md/requests`)).json()).requests.length;
  await page.goto(`/subjects/${encodeURIComponent(subject.subject.id)}?tab=materials`);
  const row = page.getByTestId("material-row").filter({hasText: "f03-review.pdf"}).first();
  await openDocumentRecognition(row);
  const panel = page.getByTestId("document-recognition-panel");
  await panel.getByTestId(`document-candidate-${revision}`).click();
  await panel.getByTestId("document-visual-toggle").click();
  await panel.getByTestId("document-visual-selection-mode").selectOption("all_problems");
  await panel.getByTestId("document-visual-force").check();
  await panel.getByTestId("document-visual-budget-editor").locator("summary").click();
  await panel.getByTestId("visual-calls").fill("2");
  const submitted = page.waitForResponse(r => r.request().method() === "POST" && r.url().endsWith("/document-visual-jobs"));
  await panel.getByTestId("document-visual-start").click();
  const response = await submitted;
  expect(response.status(), await response.text()).toBe(202);
  const paused = await waitJob((await response.json()).job.job_id);
  expect(paused.phase).toBe("completed_partial");
  expect(paused.document.target_summary.succeeded).toBe(2);
  expect(paused.document.target_summary.unprocessed).toBe(15);
  expect(paused.document.usage.model_calls).toBe(2);
  await panel.getByTestId("document-visual-budget-editor-reset").click();
  await panel.getByTestId("document-visual-selection-mode").selectOption("failed");
  const resumedResponse = page.waitForResponse(r => r.request().method() === "POST" && r.url().endsWith("/document-visual-jobs"));
  await panel.getByTestId("document-visual-start").click();
  const resumed = await resumedResponse;
  expect(resumed.status(), await resumed.text()).toBe(202);
  const final = await waitJob((await resumed.json()).job.job_id);
  expect(final.status).toBe("completed");
  expect(final.document.target_summary.succeeded).toBe(15);
  const candidate = await request.get(`${base}/materials/${mid}/document-parses/${final.document.candidate_parse_revision}?limit=100`);
  expect(candidate.status(), await candidate.text()).toBe(200);
  const body = await candidate.json();
  expect(body.visual.targets).toHaveLength(17);
  expect(body.visual.usage.model_calls).toBe(17);
  expect(new Set(body.blocks.map((b: any) => b.page)).size).toBe(17);
  await panel.getByTestId(`document-candidate-${final.document.candidate_parse_revision}`).click();
  await expect(panel.getByTestId("document-visual-review")).toBeVisible();
  if (await panel.getByTestId("document-review-ack").count()) {
    await panel.getByTestId("document-review-ack").check();
  }
  await panel.getByTestId("document-adopt").click();
  await expect(panel.getByTestId("document-adoption-result")).toContainText(/adopted|已采用候选/i, {timeout: 60_000});
  await page.getByTestId("document-recognition-close").click();
  await row.getByTestId("preview-material").click();
  let legacyPosts = 0;
  page.on("request", r => { if (r.method() === "POST" && r.url().endsWith("/pages/reprocess")) legacyPosts++; });
  const marked = page.locator('[data-testid^="pdf-quality-page-"]');
  await expect(marked).toHaveCount(17);
  for (const checkbox of await marked.all()) await checkbox.uncheck();
  await page.getByTestId("pdf-manual-page-input").fill("12");
  await page.getByTestId("pdf-manual-page-add").click();
  await page.getByTestId("pdf-page-ocr-submit").click();

  const reopened = page.getByTestId("document-recognition-panel");
  await expect(reopened).toBeVisible();
  await expect(reopened.getByTestId("document-visual-pages")).toHaveValue("12");
  await expect(reopened.getByTestId(`document-candidate-${final.document.candidate_parse_revision}`)).toBeVisible();
  const wires = (await (await request.get(`${process.env.S15_MODEL_ORIGIN}/md/requests`)).json()).requests.slice(wireStart).filter((r: any) => r.visual_page);
  expect(wires.map((r: any) => r.visual_page)).toEqual(Array.from({length: 17}, (_, i) => i + 1));
  expect(errors).toEqual([]);
  await page.screenshot({path: path.join(stage, "f03-real-resume.png")});
  expect(legacyPosts).toBe(0);
  const reopenedPages = await reopened.getByTestId("document-visual-pages").inputValue();
  fs.writeFileSync(path.join(stage, "f03-real-resume.json"), JSON.stringify({paused: paused.job_id, final: final.job_id, pages: wires.map((r: any) => r.visual_page), candidate: final.document.candidate_parse_revision, adopted: final.document.candidate_parse_revision, reopened_pages: reopenedPages, errors}, null, 2));
});
