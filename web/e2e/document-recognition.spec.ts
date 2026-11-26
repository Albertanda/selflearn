import { expect, test } from "@playwright/test";
import { openDocumentRecognition } from "./helpers/subject-ui";
import { createHash } from "node:crypto";
import fs from "node:fs";
import path from "node:path";

const stage = process.env.S15_EVIDENCE_DIR!;
const bootstrap = JSON.parse(fs.readFileSync(process.env.S15_BOOTSTRAP_FILE!, "utf8"));
const sourceRoot = bootstrap.source_root as string;
const fixtureDir = path.join(__dirname, "fixtures");

const CACHE_TEXT = "E2E DOC TEXT $u_t = a^2 u_{xx}$";
const LIST_A = "E2E LIST ALPHA";
const LIST_B = "E2E LIST BETA";
const TABLE_A = "E2E CELL ALPHA";
const TABLE_B = "E2E CELL BETA";
const IMAGE_CAPTION = "E2E IMAGE CAPTION";

function pdfBytes(): Buffer {
  return fs.readFileSync(path.join(fixtureDir, "document-recognition.pdf"));
}

function writeSyntheticCache(
  signature: string,
  bytes: Buffer,
  asset: Buffer,
): string {
  const sourceHash = createHash("sha256").update(bytes).digest("hex").slice(0, 16);
  const parent = path.join(sourceRoot, "data", "parse_cache", sourceHash.slice(0, 2), sourceHash);
  const directory = path.join(parent, signature);
  fs.rmSync(directory, {recursive: true, force: true});
  fs.mkdirSync(path.join(directory, "images"), {recursive: true});
  fs.writeFileSync(path.join(directory, "images", "e2e-asset.png"), asset);
  const blocks = [
    {type: "text", text: CACHE_TEXT, page_idx: 0},
    {type: "list", list_items: [LIST_A, LIST_B], page_idx: 0},
    {type: "equation", text: "$u_t = a^2 u_{xx}$", page_idx: 0},
    {type: "image", img_path: "images/e2e-asset.png", image_caption: [IMAGE_CAPTION], page_idx: 0},
    {
      type: "table",
      table_body: `<table><tr><td>${TABLE_A}</td><td>${TABLE_B}</td></tr></table>`,
      page_idx: 1,
    },
    {type: "text", text: "E2E SECOND PAGE TEXT", page_idx: 1},
    {
      type: "equation",
      text: String.raw`$u_t + u u_x - \alpha u_{xx} = 0$`,
      page_idx: 2,
    },
  ];
  fs.writeFileSync(
    path.join(directory, "e2e_content_list.json"),
    JSON.stringify(blocks),
    "utf8",
  );
  fs.writeFileSync(
    path.join(directory, "e2e.md"),
    [CACHE_TEXT, `- ${LIST_A}`, `- ${LIST_B}`, IMAGE_CAPTION, "| E2E CELL ALPHA | E2E CELL BETA |", "E2E SECOND PAGE TEXT", String.raw`$u_t + u u_x - \alpha u_{xx} = 0$`].join("\n\n"),
    "utf8",
  );
  fs.writeFileSync(
    path.join(directory, "manifest.json"),
    JSON.stringify({
      engine: "text_only",
      signature,
      source_hash: sourceHash,
      source_name: "document-recognition.pdf",
      backend_mode: "builtin",
    }),
    "utf8",
  );
  return directory;
}

async function waitUploadJob(request: any, base: string, materialId: string): Promise<any> {
  let latest: any = null;
  await expect.poll(async () => {
    const jobs = await (await request.get(`${base}/jobs?kind=retrieval_index&limit=20`)).json();
    latest = jobs.items.find((job: any) =>
      job.source_set.some((source: any) => source.material_id === materialId));
    return latest?.status ?? "none";
  }, {timeout: 180_000}).toMatch(/completed|failed|cancelled|interrupted/);
  return latest;
}

test("DOC-R2/R3 candidates, controlled pages, visual review and explicit adoption", async ({page, request}) => {
  test.setTimeout(900_000);
  const pageErrors: string[] = [];
  const consoleErrors: string[] = [];
  const external: string[] = [];
  const allowed = new Set(
    [bootstrap.web_port, bootstrap.backend_port, bootstrap.model_port].map((port) => `127.0.0.1:${port}`),
  );
  page.on("pageerror", (error) => pageErrors.push(error.message));
  page.on("console", (message) => {
    if (message.type() === "error") consoleErrors.push(message.text());
  });
  await page.route("**/*", async (route) => {
    const url = new URL(route.request().url());
    if (["data:", "blob:"].includes(url.protocol) || allowed.has(url.host)) await route.continue();
    else {
      external.push(url.origin);
      await route.abort();
    }
  });
  await page.context().routeWebSocket(/.*/, (socket) => {
    if (allowed.has(new URL(socket.url()).host)) socket.connectToServer();
    else {
      external.push(new URL(socket.url()).origin);
      socket.close();
    }
  });

  const created = await request.post("/api/v1/subjects", {
    multipart: {
      name: "DOC-R2 浏览器科目",
      term: "2026秋",
      description: "candidate, controlled page, manual preserve and replace",
    },
  });
  expect(created.ok()).toBeTruthy();
  const subjectId = (await created.json()).subject.id as string;
  const base = `/api/v1/subjects/${encodeURIComponent(subjectId)}`;
  const catalog = await (await request.get(base)).json();
  const bytes = pdfBytes();
  const uploaded = await request.post(`${base}/materials/upload`, {
    multipart: {
      files: {name: "document-recognition.pdf", mimeType: "application/pdf", buffer: bytes},
      // Converted slides remain PDFs and must offer physical-page selection.
      kind: "ppt",
      request_id: crypto.randomUUID(),
      expected_revision: catalog.revision,
    },
  });
  expect(uploaded.ok()).toBeTruthy();
  const material = (await uploaded.json()).materials[0];
  await waitUploadJob(request, base, material.material_id);
  const visualUploaded = await request.post(`${base}/materials/upload`, {
    multipart: {
      files: {name: "document-recognition-visual.pdf", mimeType: "application/pdf", buffer: bytes},
      kind: "other",
      request_id: crypto.randomUUID(),
      expected_revision: (await (await request.get(base)).json()).revision,
    },
  });
  expect(visualUploaded.ok()).toBeTruthy();
  const visualMaterial = (await visualUploaded.json()).materials[0];
  await waitUploadJob(request, base, visualMaterial.material_id);

  const capabilities = await (await request.get(`${base}/document-capabilities`)).json();
  const textOnly = capabilities.options.find((option: any) => option.option_id === "text_only");
  expect(textOnly.available).toBe(true);
  const cacheDir = writeSyntheticCache(
    textOnly.request.parser_signature,
    bytes,
    fs.readFileSync(path.join(fixtureDir, "document-recognition-asset.png")),
  );
  expect(fs.existsSync(path.join(cacheDir, "manifest.json"))).toBe(true);

  const visualStatusBefore = await (await request.get(`${base}/materials/${visualMaterial.material_id}/document-status`)).json();
  const visualParse = await request.post(`${base}/materials/${visualMaterial.material_id}/document-parse-jobs`, {
    data: {
      request_id: crypto.randomUUID(),
      expected_material_revision: visualStatusBefore.material_revision,
      expected_effective_text_signature: visualStatusBefore.effective_text_signature,
      engine_request: textOnly.request,
      scope: "all",
      pages: [],
      force: false,
      allow_fallback: false,
      max_pages: 200,
      auto_repair_after_parse: false,
    },
  });
  expect(visualParse.status()).toBe(202);
  const visualParseJobId = (await visualParse.json()).job.job_id as string;
  let visualParseJob: any = null;
  await expect.poll(async () => {
    visualParseJob = await (await request.get(`${base}/jobs/${visualParseJobId}`)).json();
    return visualParseJob.job.status;
  }, {timeout: 120_000}).toMatch(/completed|failed/);
  expect(visualParseJob.job.status).toBe("completed");
  const visualBaseRevision = visualParseJob.job.document.candidate_parse_revision as string;
  expect(visualBaseRevision).toMatch(/^dprev_/);

  const indexJobsBefore = (await (await request.get(`${base}/jobs?kind=retrieval_index&limit=100`)).json()).items;
  const embeddingBefore = (await (await request.get(`${process.env.S15_MODEL_ORIGIN}/md/embeddings`)).json()).embeddings.length;
  const previewBeforeRecognition = await (await request.get(`${base}/materials/${material.material_id}/text-preview?limit=100`)).json();
  const effectiveBeforeRecognition = previewBeforeRecognition.effective_text_signature as string;

  await page.goto("/settings/appearance");
  await page.getByRole("button", {name: "中文", exact: true}).first().click();
  await expect(page.locator("html")).toHaveAttribute("lang", "zh");
  await page.waitForTimeout(700);
  await page.goto(`/subjects/${encodeURIComponent(subjectId)}`);
  await expect(page.getByTestId("materials-workbench")).toBeVisible({timeout: 60_000});
  const row = page.getByTestId("material-row").filter({hasText: "document-recognition.pdf"}).first();
  await openDocumentRecognition(row);
  const panel = page.getByTestId("document-recognition-panel");
  await expect(panel.getByTestId("document-actual-engine")).toBeVisible();
  await panel.getByTestId("document-technical-toggle").click();
  await expect(panel.getByTestId("document-desired-engine")).toBeVisible();
  await expect(panel.getByTestId("document-current-text-revision")).toContainText(previewBeforeRecognition.text_revision);
  await panel.getByTestId("document-reparse-toggle").click();
  await panel.getByTestId("document-auto-repair").uncheck();
  await expect(panel.getByTestId("document-auto-repair")).not.toBeChecked();
  await expect(panel.getByTestId("document-engine-select")).toHaveValue("text_only");
  await expect(panel.getByTestId("document-scope-select").locator('option[value="pages"]')).toBeEnabled();
  await panel.getByTestId("document-force").uncheck();
  await panel.getByTestId("document-create-job").click();
  await expect(panel.getByTestId("document-job-status")).toBeVisible({timeout: 30_000});
  await expect(panel.getByTestId("document-job-status")).toContainText("completed", {timeout: 120_000});
  await expect(panel.getByTestId("document-candidate-list").getByRole("button").first()).toBeVisible({timeout: 60_000});
  const firstCandidateButton = panel.getByTestId("document-candidate-list").getByRole("button").first();
  const firstCandidateLabel = await firstCandidateButton.innerText();
  const firstRevision = firstCandidateLabel.split(/\s+/)[0];
  expect(firstRevision).toMatch(/^dprev_/);
  await expect(panel.getByTestId("document-candidate-view")).toContainText("E2E DOC TEXT");
  await expect(panel.getByTestId("document-candidate-view")).toContainText(LIST_A);
  await expect(panel.getByTestId("document-candidate-view")).toContainText(TABLE_A);
  await expect(panel.getByTestId("document-candidate-view").locator(".katex").first()).toBeVisible({timeout: 30_000});
  await expect(panel.getByTestId("document-source-page")).toBeVisible();
  await expect(panel.getByTestId("document-block-asset")).toBeVisible();
  await expect(panel.getByTestId("document-quality")).toBeVisible();
  await panel.screenshot({path: path.join(stage, "doc-r2-candidate-review.png")});

  const candidateApi = await (await request.get(`${base}/materials/${material.material_id}/document-parses/${firstRevision}?limit=100`)).json();
  expect(candidateApi.adopted).toBe(false);
  expect(candidateApi.asset_count ?? candidateApi.assets.length).toBeGreaterThan(0);
  expect(candidateApi.source_units.some((unit: any) => unit.asset_id)).toBe(true);
  await panel.getByTestId("document-page-select").selectOption("2");
  await expect(panel.getByTestId("document-page-select")).toHaveValue("2");
  await panel.getByTestId("document-page-select").selectOption("1");

  await panel.getByTestId("document-adopt").click();
  await expect(panel.getByTestId("document-adoption-result")).toContainText("已采用候选", {timeout: 60_000});
  await panel.getByTestId("document-adoption-result").scrollIntoViewIfNeeded();
  await page.screenshot({path: path.join(stage, "doc-r2-first-adopted.png")});
  await page.getByTestId("document-recognition-close").click();
  await expect(panel).toBeHidden();

  await row.getByTestId("preview-material").click();
  const preview = page.getByTestId("material-preview");
  await expect(preview).toContainText("E2E DOC TEXT", {timeout: 60_000});
  await expect(preview).toContainText(LIST_A);
  await expect(preview).toContainText(TABLE_A);
  await expect(preview.locator(".katex").first()).toBeVisible({timeout: 30_000});
  await preview.getByRole("button", {name: "关闭", exact: true}).click();
  await expect(preview).toBeHidden();

  const adoptedPreview = await (await request.get(`${base}/materials/${material.material_id}/text-preview?limit=100`)).json();
  expect(adoptedPreview.origin).toBe("parser");
  expect(adoptedPreview.blocks.map((block: any) => block.text).join("\n")).toContain("E2E DOC TEXT");

  const manual = await request.put(`${base}/materials/${material.material_id}/text-revisions`, {
    data: {
      request_id: crypto.randomUUID(),
      expected_text_revision: adoptedPreview.text_revision,
      expected_material_revision: material.revision,
      base_signature: adoptedPreview.effective_text_signature,
      blocks: adoptedPreview.blocks.map((block: any, index: number) => ({
        id: block.id,
        source_block_id: block.source_block_id,
        text: index === 0 ? "E2E MANUAL KEEP" : block.text,
      })),
    },
  });
  expect(manual.ok()).toBeTruthy();
  const manualResult = await manual.json();
  const manualRevision = manualResult.text_revision as string;
  expect(manualRevision).toMatch(/^txtrev_/);

  await openDocumentRecognition(row);
  await panel.getByTestId("document-technical-toggle").click();
  await expect(panel.getByTestId("document-current-text-revision")).toContainText(manualRevision, {timeout: 60_000});
  await expect(panel.getByTestId("document-manual-exists")).toBeVisible();
  await panel.getByTestId("document-reparse-toggle").click();
  await panel.getByTestId("document-auto-repair").uncheck();
  await expect(panel.getByTestId("document-auto-repair")).not.toBeChecked();
  await panel.getByTestId("document-force").uncheck();
  await panel.getByTestId("document-create-job").click();
  await expect(panel.getByTestId("document-candidate-list").getByRole("button")).toHaveCount(2, {timeout: 120_000});
  const secondCandidateButton = panel.getByTestId("document-candidate-list").getByRole("button").first();
  const secondCandidateLabel = await secondCandidateButton.innerText();
  const secondRevision = secondCandidateLabel.split(/\s+/)[0];
  expect(secondRevision).toMatch(/^dprev_/);
  expect(secondRevision).not.toBe(firstRevision);
  await secondCandidateButton.click();
  await expect(panel.getByTestId("document-candidate-view")).toContainText("E2E DOC TEXT");
  await expect(panel.getByTestId("document-preserve-manual")).toBeChecked();
  const currentBeforePreserve = await (await request.get(`${base}/materials/${material.material_id}/text-preview?limit=100`)).json();
  await panel.getByTestId("document-adopt").click();
  await expect(panel.getByTestId("document-adoption-result")).toContainText("已保留人工正文", {timeout: 60_000});
  const afterPreserve = await (await request.get(`${base}/materials/${material.material_id}/text-preview?limit=100`)).json();
  expect(afterPreserve.text_revision).toBe(currentBeforePreserve.text_revision);
  expect(afterPreserve.text_revision).toBe(manualRevision);
  expect(afterPreserve.blocks.map((block: any) => block.text).join("\n")).toContain("E2E MANUAL KEEP");

  // UI-only quality injection: confirmations must bind to the displayed
  // artifact; it must be impossible to adopt an old candidate while loading.
  const candidatePattern = `**/materials/${material.material_id}/document-parses/*?*`;
  let releaseCandidate: (() => void) | undefined;
  let delaySecond = false;
  await page.route(candidatePattern, async route => {
    const response = await route.fetch();
    const body = await response.json();
    body.review_required_codes = ["formula_symbol_conflict"];
    if (delaySecond && body.parse_revision === secondRevision) {
      await new Promise<void>(resolve => { releaseCandidate = resolve; });
    }
    await route.fulfill({response, json: body});
  });
  await panel.getByTestId(`document-candidate-${firstRevision}`).click();
  await expect(panel.getByTestId("document-review-ack")).toBeVisible();
  await panel.getByTestId("document-review-ack").check();
  await panel.getByTestId("document-replace-manual").check();
  await panel.getByTestId("document-confirm-replace").check();
  await expect(panel.getByTestId("document-adopt")).toBeEnabled();
  delaySecond = true;
  await panel.getByTestId(`document-candidate-${secondRevision}`).click();
  await expect.poll(() => Boolean(releaseCandidate)).toBe(true);
  const adoptWhileLoading = panel.getByTestId("document-adopt");
  expect(await adoptWhileLoading.count() > 0 && await adoptWhileLoading.isEnabled()).toBe(false);
  releaseCandidate!();
  await expect(panel.getByTestId("document-review-ack")).not.toBeChecked();
  await expect(panel.getByTestId("document-confirm-replace")).not.toBeChecked();
  await expect(panel.getByTestId("document-adopt")).toBeDisabled();
  await page.unroute(candidatePattern);
  // Reload the genuine quality response before the real adoption below.
  await panel.getByTestId(`document-candidate-${firstRevision}`).click();
  await expect(panel.getByTestId("document-candidate-view")).toContainText(firstRevision);
  await panel.getByTestId(`document-candidate-${secondRevision}`).click();
  await expect(panel.getByTestId("document-candidate-view")).toContainText(secondRevision);

  await panel.getByTestId("document-replace-manual").check();
  await panel.getByTestId("document-confirm-replace").check();
  await expect(panel.getByTestId("document-adopt")).toContainText("新建正文版本");
  await panel.getByTestId("document-adopt").click();
  await expect(panel.getByTestId("document-adoption-result")).toContainText("已采用候选", {timeout: 60_000});
  await panel.getByTestId("document-adoption-result").scrollIntoViewIfNeeded();
  await panel.screenshot({path: path.join(stage, "doc-r2-manual-replaced.png")});
  await page.getByTestId("document-recognition-close").click();

  const afterReplace = await (await request.get(`${base}/materials/${material.material_id}/text-preview?limit=100`)).json();
  expect(afterReplace.user_edited).toBe(true);
  expect(afterReplace.text_revision).not.toBe(manualRevision);
  expect(afterReplace.blocks.map((block: any) => block.text).join("\n")).toContain("E2E DOC TEXT");
  const oldRevisionFile = path.join(
    sourceRoot,
    "data",
    "user",
    "workspace",
    "subjects",
    subjectId,
    "material_text_revisions",
    material.material_id,
    `${manualRevision}.json`,
  );
  expect(fs.existsSync(oldRevisionFile)).toBe(true);

  // DOC-R3: a separate material exercises the real visual UI without changing
  // the R2 manual-revision assertions above.
  const visualRow = page.getByTestId("material-row").filter({hasText: "document-recognition-visual.pdf"}).first();
  await openDocumentRecognition(visualRow);
  const visualPanel = page.getByTestId("document-recognition-panel");
  await expect(visualPanel.getByTestId(`document-candidate-${visualBaseRevision}`)).toBeVisible({timeout: 60_000});
  await visualPanel.getByTestId(`document-candidate-${visualBaseRevision}`).click();
  await expect(visualPanel.getByTestId("document-visual-review")).toBeVisible();
  await visualPanel.getByTestId("document-visual-toggle").click();
  await expect(visualPanel.getByTestId("document-visual-model")).not.toHaveValue("");
  await visualPanel.getByTestId("document-visual-pages").fill("3");
  await expect(visualPanel.getByTestId("document-visual-target-count")).toContainText("1");
  await expect(visualPanel.getByTestId("document-visual-will-send")).toContainText("3");
  await visualPanel.getByTestId("document-visual-start").click();
  await expect(visualPanel.getByTestId("document-visual-job")).toBeVisible({timeout: 30_000});
  await expect(visualPanel.getByTestId("document-visual-job-status")).toContainText("completed", {timeout: 120_000});
  const visualJobs = await (await request.get(`${base}/jobs?kind=document_visual&limit=20`)).json();
  const machineVisualJob = visualJobs.items.find((job: any) =>
    job.document?.candidate_parse_revision && job.document?.material_id === visualMaterial.material_id);
  expect(machineVisualJob).toBeTruthy();
  const machineVisualRevision = machineVisualJob.document.candidate_parse_revision as string;
  await visualPanel.getByTestId(`document-candidate-${machineVisualRevision}`).click();
  await expect(visualPanel.getByTestId("document-visual-conflicts")).toContainText("alpha_vs_a", {timeout: 30_000});
  await expect(visualPanel.getByTestId("document-visual-input-3")).toBeVisible();
  await expect(visualPanel.getByTestId("document-visual-usage")).toContainText("2 tokens");
  await expect(visualPanel.getByTestId("document-visual-usage-unknown")).toHaveCount(0);
  const wireRequests = await (await request.get(`${process.env.S15_MODEL_ORIGIN}/md/requests`)).json();
  const visualWire = wireRequests.requests.filter((row: any) => row.visual_page === 3);
  expect(visualWire.length).toBe(1);
  expect(visualWire[0].image_parts).toBe(1);
  // gpt-4o has no thinking control, so the provider drops the field rather
  // than inventing one. The deepseek wire test proves thinking disabled.
  expect(visualWire[0].reasoning_effort).toBeNull();
  expect(visualWire[0].thinking).toBeNull();
  await visualPanel.getByTestId("document-visual-review").screenshot({path: path.join(stage, "doc-r3-visual-candidate.png")});

  await visualPanel.getByTestId("document-visual-reject").click();
  await expect(visualPanel.getByTestId("document-rejected-hint")).toBeVisible();
  await expect(visualPanel.getByTestId("document-adopt")).toBeDisabled();
  await visualPanel.screenshot({path: path.join(stage, "doc-r3-visual-rejected.png")});
  await visualPanel.getByTestId("document-visual-reject").click();
  await expect(visualPanel.getByTestId("document-rejected-hint")).toHaveCount(0);
  // A partial block-page refresh must not overwrite the user's unsaved edit.
  const visualCandidatePattern = `**/document-parses/${machineVisualRevision}?*`;
  await page.route(visualCandidatePattern, async route => {
    const url = new URL(route.request().url());
    url.searchParams.set("limit", "1");
    await route.fulfill({response: await route.fetch({url: url.toString()})});
  });
  await visualPanel.getByTestId(`document-candidate-${visualBaseRevision}`).click();
  await expect(visualPanel.getByTestId("document-candidate-view")).toContainText(visualBaseRevision);
  await visualPanel.getByTestId(`document-candidate-${machineVisualRevision}`).click();
  await expect(visualPanel.getByTestId("document-block")).toHaveCount(1);
  await visualPanel.getByTestId("document-visual-edit-text").fill("UNSAVED REGION DRAFT");
  await visualPanel.getByTestId("document-load-more").click();
  await expect(visualPanel.getByTestId("document-block")).toHaveCount(2);
  await expect(visualPanel.getByTestId("document-visual-edit-text")).toHaveValue("UNSAVED REGION DRAFT");
  await page.unroute(visualCandidatePattern);
  await expect(visualPanel.getByTestId("document-review-ack")).toBeVisible();
  await visualPanel.getByTestId("document-review-ack").check();
  await visualPanel.getByTestId("document-visual-edit-text").fill(
    String.raw`E2E VISUAL PAGE 3 $u_t + u u_x - \alpha u_{xx} = 0$`,
  );
  await visualPanel.getByTestId("document-visual-save-edit").click();
  await expect(visualPanel.getByTestId("document-visual-provenance-usage")).toBeVisible({timeout: 60_000});
  await expect(visualPanel.getByTestId("document-visual-provenance").getByText("人工修订候选")).toBeVisible();
  const visualJobsAfterEdit = await (await request.get(`${base}/jobs?kind=document_visual&limit=20`)).json();
  const editedVisualJob = visualJobsAfterEdit.items.find((job: any) =>
    job.document?.edited === true && job.document?.material_id === visualMaterial.material_id);
  expect(editedVisualJob).toBeTruthy();
  const editedVisualRevision = editedVisualJob.document.candidate_parse_revision as string;
  await visualPanel.getByTestId(`document-candidate-${editedVisualRevision}`).click();
  await expect(visualPanel.getByTestId("document-review-ack")).toHaveCount(0);
  const machineVisualApi = await (await request.get(`${base}/materials/${visualMaterial.material_id}/document-parses/${machineVisualRevision}?limit=100`)).json();
  const editedVisualApi = await (await request.get(`${base}/materials/${visualMaterial.material_id}/document-parses/${editedVisualRevision}?limit=100`)).json();
  expect(machineVisualApi.visual.comparisons[0].conflicts[0].kind).toBe("alpha_vs_a");
  expect(editedVisualApi.visual.comparisons[0].conflicts).toEqual([]);
  expect(editedVisualApi.visual.parent_parse_revision).toBe(machineVisualRevision);
  expect(editedVisualApi.visual.edited_pages).toEqual([3]);
  await visualPanel.getByTestId("document-adopt").click();
  await expect(visualPanel.getByTestId("document-adoption-result")).toContainText("已采用候选", {timeout: 60_000});
  await page.screenshot({path: path.join(stage, "doc-r3-visual-adopted.png")});
  await visualPanel.getByTestId("document-adoption-result").screenshot({path: path.join(stage, "doc-r3-visual-adoption-result.png")});
  const visualAdoptedStatus = await (await request.get(`${base}/materials/${visualMaterial.material_id}/document-status`)).json();
  expect(visualAdoptedStatus.current_parse_revision).toBe(editedVisualRevision);

  // Cancellation: one delayed in-flight call is cancelled; no candidate is
  // published and the adopted text is unchanged.
  await request.get(`${process.env.S15_MODEL_ORIGIN}/md/visual-delay?ms=1500`);
  const visualJobsPattern = `**/subjects/${encodeURIComponent(subjectId)}/jobs?*kind=document_visual*`;
  await page.route(visualJobsPattern, async route => {
    const response = await route.fetch();
    const body = await response.json();
    for (const job of body.items) {
      if (job.document?.material_id === visualMaterial.material_id && job.status === "cancelled") {
        // UI-only distinct usage fixture: the job card must not borrow the
        // selected older candidate's 2-token ledger.
        job.document.usage = {...job.document.usage, model_calls: 1,
          actual_input_tokens: 31, actual_output_tokens: 11, actual_total_tokens: 42,
          missing_usage_calls: 0, usage_complete: true};
      }
    }
    await route.fulfill({response, json: body});
  });
  if (!(await visualPanel.getByTestId("document-visual-pages").isVisible())) {
    await visualPanel.getByTestId("document-visual-toggle").click();
  }
  await visualPanel.getByTestId("document-visual-pages").fill("1");
  await visualPanel.getByTestId("document-visual-start").click();
  await expect(visualPanel.getByTestId("document-visual-cancel-job")).toBeVisible({timeout: 30_000});
  await visualPanel.getByTestId("document-visual-cancel-job").click();
  await expect(visualPanel.getByTestId("document-visual-job-status")).toContainText("cancelled", {timeout: 60_000});
  await expect(visualPanel.getByTestId("document-visual-usage")).toContainText("42 tokens");
  await expect(visualPanel.getByTestId("document-visual-provenance-usage")).toContainText("2 tokens");
  await page.unroute(visualJobsPattern);
  await visualPanel.getByTestId("document-visual-job").screenshot({path: path.join(stage, "doc-r3-visual-cancelled.png")});
  await request.get(`${process.env.S15_MODEL_ORIGIN}/md/visual-delay?ms=0`);
  const visualAfterCancel = await (await request.get(`${base}/materials/${visualMaterial.material_id}/document-status`)).json();
  expect(visualAfterCancel.current_parse_revision).toBe(editedVisualRevision);
  // A visual edit is page-local draft state: closing must ask, "continue"
  // keeps the text, and an explicit discard is the only path that drops it.
  await visualPanel.getByTestId("document-visual-edit-text").fill("E2E UNSAVED CLOSE DRAFT");
  await page.getByTestId("document-recognition-close").click();
  await expect(page.getByTestId("subject-draft-leave-dialog")).toBeVisible();
  await page.getByTestId("subject-draft-continue").click();
  await expect(visualPanel.getByTestId("document-visual-edit-text")).toHaveValue("E2E UNSAVED CLOSE DRAFT");
  await page.getByTestId("document-recognition-close").click();
  await page.getByTestId("subject-draft-discard").click();
  expect(await visualPanel.count()).toBe(0);

  fs.writeFileSync(path.join(stage, "doc-r3-browser-result.json"), JSON.stringify({
    subject_id: subjectId,
    material_id: visualMaterial.material_id,
    base_parse_revision: visualBaseRevision,
    machine_visual_revision: machineVisualRevision,
    edited_visual_revision: editedVisualRevision,
    machine_conflicts: machineVisualApi.visual.comparisons[0].conflicts,
    edited_conflicts: editedVisualApi.visual.comparisons[0].conflicts,
    visual_usage: machineVisualApi.visual.usage,
    visual_wire_requests: visualWire.length,
    visual_image_parts: visualWire[0].image_parts,
    visual_reasoning_effort: visualWire[0].reasoning_effort,
    visual_thinking: visualWire[0].thinking,
    adopted_revision: visualAdoptedStatus.current_parse_revision,
    candidate_after_cancel: visualAfterCancel.current_parse_revision,
    external_requests: external,
    page_errors: pageErrors,
    console_errors: consoleErrors,
  }, null, 2) + "\n", "utf8");

  const latestCandidate = await (await request.get(`${base}/materials/${material.material_id}/document-parses/${secondRevision}?limit=100`)).json();
  expect(latestCandidate.adopted).toBe(true);
  const indexJobsAfter = (await (await request.get(`${base}/jobs?kind=retrieval_index&limit=100`)).json()).items;
  expect(indexJobsAfter.map((job: any) => job.job_id)).toEqual(indexJobsBefore.map((job: any) => job.job_id));
  const embeddingAfter = (await (await request.get(`${process.env.S15_MODEL_ORIGIN}/md/embeddings`)).json()).embeddings.length;
  expect(embeddingAfter).toBe(embeddingBefore);

  fs.writeFileSync(path.join(stage, "doc-r2-browser-result.json"), JSON.stringify({
    subject_id: subjectId,
    material_id: material.material_id,
    first_parse_revision: firstRevision,
    second_parse_revision: secondRevision,
    manual_text_revision: manualRevision,
    replaced_text_revision: afterReplace.text_revision,
    effective_before_recognition: effectiveBeforeRecognition,
    candidate_blocks: candidateApi.total_blocks,
    candidate_source_pages: candidateApi.source_units.length,
    candidate_renderer: candidateApi.renderer,
    old_manual_revision_preserved: fs.existsSync(oldRevisionFile),
    index_jobs_before: indexJobsBefore.length,
    index_jobs_after: indexJobsAfter.length,
    embedding_calls_before: embeddingBefore,
    embedding_calls_after: embeddingAfter,
    external_requests: external,
    page_errors: pageErrors,
    console_errors: consoleErrors,
  }, null, 2) + "\n", "utf8");
  expect(external).toEqual([]);
  expect(pageErrors).toEqual([]);
  expect(consoleErrors).toEqual([]);
});
