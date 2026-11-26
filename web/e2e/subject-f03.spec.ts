import { expect, test } from "@playwright/test";
import { createHash, randomUUID } from "node:crypto";
import fs from "node:fs";
import path from "node:path";
import { openDocumentRecognition, openMaterialPreview } from "./helpers/subject-ui";

const stage = process.env.S15_EVIDENCE_DIR!;
const bootstrap = JSON.parse(fs.readFileSync(process.env.S15_BOOTSTRAP_FILE!, "utf8"));
const sourceRoot = bootstrap.source_root as string;
const fixtureDir = path.join(__dirname, "fixtures");

async function waitKind(request: any, base: string, kind: string, materialId: string): Promise<any> {
  let latest: any = null;
  await expect.poll(async () => {
    const jobs = await (await request.get(`${base}/jobs?kind=${kind}&limit=40`)).json();
    latest = jobs.items.find((job: any) =>
      job.source_set.some((source: any) => source.material_id === materialId));
    return latest?.status ?? "none";
  }, {timeout: 240_000}).toMatch(/completed|failed|cancelled|interrupted/);
  return latest;
}

async function upload(request: any, base: string, revision: string, filename: string, kind = "textbook") {
  const bytes = fs.readFileSync(path.join(fixtureDir, filename));
  const response = await request.post(`${base}/materials/upload`, {
    multipart: {
      files: {name: filename, mimeType: "application/pdf", buffer: bytes},
      kind, request_id: randomUUID(), expected_revision: revision,
    },
  });
  expect(response.ok()).toBeTruthy();
  return (await response.json()).materials[0];
}

function writeTextCache(bytes: Buffer, pages: number) {
  const sourceHash = createHash("sha256").update(bytes).digest("hex").slice(0, 16);
  const parent = path.join(sourceRoot, "data", "parse_cache", sourceHash.slice(0, 2), sourceHash);
  const directory = path.join(parent, "e2e-f03-v1");
  fs.rmSync(directory, {recursive: true, force: true});
  fs.mkdirSync(directory, {recursive: true});
  const blocks = Array.from({length: pages}, (_, index) => ({
    type: "text", text: `F03 PAGE ${index + 1} ORIGINAL`, page_idx: index,
  }));
  fs.writeFileSync(path.join(directory, "f03_content_list.json"), JSON.stringify(blocks));
  fs.writeFileSync(path.join(directory, "f03.md"), blocks.map(row => row.text).join("\n\n"));
  fs.writeFileSync(path.join(directory, "manifest.json"), JSON.stringify({
    engine: "text_only", signature: "e2e-f03-v1", source_hash: sourceHash,
    source_name: "f03.pdf", backend_mode: "builtin",
  }));
  return "e2e-f03-v1";
}

test("F03 long parse admission and all-problem repair UI retain physical pages", async ({page, request}) => {
  test.setTimeout(600_000);
  const pageErrors: string[] = [];
  page.on("pageerror", error => pageErrors.push(error.message));
  const created = await request.post("/api/v1/subjects", {
    multipart: {name: "F03 长文档修复", term: "2026秋", description: "F03 browser acceptance"},
  });
  expect(created.ok()).toBeTruthy();
  const subjectId = (await created.json()).subject.id as string;
  const base = `/api/v1/subjects/${encodeURIComponent(subjectId)}`;
  const capabilities = await (await request.get(`${base}/document-capabilities`)).json();
  expect(capabilities.max_pages).toBeNull();
  const textOnly = capabilities.options.find((option: any) => option.option_id === "text_only");
  expect(textOnly.available).toBeTruthy();

  const longBytes = fs.readFileSync(path.join(fixtureDir, "f03-260.pdf"));
  writeTextCache(longBytes, 260);
  const longMaterial = await upload(request, base, (await (await request.get(base)).json()).revision, "f03-260.pdf");
  await waitKind(request, base, "retrieval_index", longMaterial.material_id);
  const longStatus = await (await request.get(`${base}/materials/${longMaterial.material_id}/document-status`)).json();
  const longParse = await request.post(`${base}/materials/${longMaterial.material_id}/document-parse-jobs`, {
    data: {
      request_id: randomUUID(), expected_material_revision: longStatus.material_revision,
      expected_effective_text_signature: longStatus.effective_text_signature,
      engine_request: textOnly.request, scope: "all", pages: [], force: false,
      allow_fallback: false, max_pages: null,
    },
  });
  expect(longParse.status()).toBe(202);
  const longJob = (await longParse.json()).job;
  expect(longJob.progress.total).toBe(260);
  await request.post(`${base}/jobs/${longJob.job_id}/cancel`, {
    data: {request_id: randomUUID(), expected_revision: longJob.revision},
  });

  const bytes = fs.readFileSync(path.join(fixtureDir, "f03-17.pdf"));
  writeTextCache(bytes, 17);
  const material = await upload(request, base, (await (await request.get(base)).json()).revision, "f03-17.pdf");
  await waitKind(request, base, "retrieval_index", material.material_id);
  const status = await (await request.get(`${base}/materials/${material.material_id}/document-status`)).json();
  const parse = await request.post(`${base}/materials/${material.material_id}/document-parse-jobs`, {
    data: {
      request_id: randomUUID(), expected_material_revision: status.material_revision,
      expected_effective_text_signature: status.effective_text_signature,
      engine_request: textOnly.request, scope: "all", pages: [], force: true,
      allow_fallback: false, max_pages: null,
    },
  });
  expect(parse.status()).toBe(202);
  const parseSummary = await waitKind(request, base, "document_parse", material.material_id);
  expect(parseSummary.status).toBe("completed");
  const parseJob = (await (await request.get(`${base}/jobs/${parseSummary.job_id}`)).json()).job;

  await page.goto(`/subjects/${encodeURIComponent(subjectId)}?tab=materials`);
  const row = page.getByTestId("material-row").filter({hasText: "f03-17.pdf"}).first();
  await expect(row).toBeVisible({timeout: 120_000});
  const qualityPages = Array.from({length: 17}, (_, index) => ({
    page: index + 1, page_idx: index, chars: 30, replacement_count: 2,
    replacement_ratio: 0.1, status: "needs_review", reason: "replacement_characters",
  }));
  const previewBlocks = qualityPages.map((rowValue, index) => ({
    id: `f03-block-${index + 1}`, text: `F03 PAGE ${rowValue.page} ORIGINAL`,
    page: rowValue.page, slide: null, section: null, parser_position: null,
    char_range: null, quality_status: "needs_review", quality_reason: "replacement_characters",
    source_block_id: `f03-source-${index + 1}`, source_range: null, mapping: "exact",
  }));
  await page.route(`**/materials/${material.material_id}/text-preview**`, async route => {
    await route.fulfill({status: 200, json: {
      material_id: material.material_id, filename: "f03-17.pdf", display_name: null,
      kind: "textbook", text_revision: "trev_f03e2e", effective_text_signature: "sig_f03e2e",
      origin: "parser", quality: "needs_review", quality_reasons: ["replacement_characters"],
      quality_pages: qualityPages, quality_summary: {page_count: 17, needs_review_pages: qualityPages.map(rowValue => rowValue.page), warning_pages: [], empty_pages: []},
      user_edited: false, edit_available: false, stale_user_revision: false, stale_text_revision: null,
      read_only_reason: null, blocks: previewBlocks, next_cursor: null, total_blocks: 17,
      total_chars: previewBlocks.reduce((sum, rowValue) => sum + rowValue.text.length, 0), status: "available",
    }});
  });
  let reprocessBody: any = null;
  await page.route(`**/materials/${material.material_id}/pages/reprocess`, async route => {
    reprocessBody = route.request().postDataJSON();
    await route.fulfill({status: 202, json: {
      job: {job_id: "swj_00000000-0000-4000-8000-000000000001", status: "queued", revision: "jrev_e2e", metadata: {}}, duplicate: false,
    }});
  });
  const preview = page.getByTestId("material-preview");
  await openMaterialPreview(row);
  await expect(preview.getByTestId("pdf-quality-page-9")).toBeVisible({timeout: 30_000});
  await preview.getByTestId("pdf-quality-page-9").check();
  await preview.getByTestId("pdf-reprocess-force").check();
  await preview.getByTestId("pdf-page-reprocess-all").click();
  await expect.poll(() => reprocessBody?.selection?.mode).toBe("all_problems");
  expect(reprocessBody.force).toBe(true);
  await preview.getByTestId("material-preview-close").click();

  const visualRow = page.getByTestId("material-row").filter({hasText: "f03-17.pdf"}).first();
  await openDocumentRecognition(visualRow);
  const panel = page.getByTestId("document-recognition-panel");
  const candidate = parseJob.document.candidate_parse_revision;
  await expect(panel.getByTestId(`document-candidate-${candidate}`)).toBeVisible({timeout: 60_000});
  await panel.getByTestId(`document-candidate-${candidate}`).click();
  await expect(panel.getByTestId("document-visual-review")).toBeVisible();
  await panel.getByTestId("document-visual-toggle").click();
  await expect(panel.getByTestId("document-visual-selection-mode")).toBeVisible();
  let visualBody: any = null;
  await page.route(`**/materials/${material.material_id}/document-visual-jobs`, async route => {
    visualBody = route.request().postDataJSON();
    await route.fulfill({status: 202, json: {
      job: {job_id: "swj_00000000-0000-4000-8000-000000000002", status: "queued", revision: "jrev_e2e2", metadata: {}}, duplicate: false,
    }});
  });
  await panel.getByTestId("document-visual-selection-mode").selectOption("all_problems");
  await panel.getByTestId("document-visual-force").check();
  await panel.getByTestId("document-visual-start").click();
  await expect.poll(() => visualBody?.selection?.mode).toBe("all_problems");
  expect(visualBody.force).toBe(true);
  expect(visualBody.targets).toBeUndefined();
  expect(visualBody.max_calls).toBeUndefined();
  expect(pageErrors).toEqual([]);
  fs.writeFileSync(path.join(stage, "f03-browser-result.json"), JSON.stringify({
    long_progress_total: longJob.progress.total,
    legacy_selection: reprocessBody.selection,
    legacy_force: reprocessBody.force,
    visual_selection: visualBody.selection,
    visual_force: visualBody.force,
    visual_has_legacy_max_fields: "max_calls" in visualBody,
    page_errors: pageErrors,
  }, null, 2) + "\n");
  await page.screenshot({path: path.join(stage, "f03-repair-ui.png")});
});
