import { expect, test } from "@playwright/test";
import fs from "node:fs";
import path from "node:path";
import { openDocumentRecognition } from "./helpers/subject-ui";

test.use({hasTouch: true});
const evidence = process.env.S15_EVIDENCE_DIR!;

test.afterEach(async ({request}) => {
  await request.get(`${process.env.S15_MODEL_ORIGIN}/md/visual-delay?ms=0`);
});

async function create(request: any, name: string) {
  const response = await request.post("/api/v1/subjects", {multipart: {name: `UI2 independent ${name}`}});
  expect(response.ok()).toBeTruthy();
  const id = (await response.json()).subject.id;
  return {id, base: `/api/v1/subjects/${encodeURIComponent(id)}`};
}

async function waitJob(request: any, base: string, jobId: string) {
  let job: any;
  await expect.poll(async () => {
    const response = await request.get(`${base}/jobs/${jobId}`);
    job = (await response.json()).job;
    return job.status;
  }, {timeout: 120_000}).toMatch(/completed|failed|cancelled|interrupted/);
  expect(job.status).toBe("completed");
  return job;
}

async function upload(request: any, base: string, name: string, buffer: Buffer, mimeType = "text/markdown") {
  const revision = (await (await request.get(base)).json()).revision;
  const response = await request.post(`${base}/materials/upload`, {multipart: {
    files: {name, mimeType, buffer}, kind: "other", request_id: crypto.randomUUID(), expected_revision: revision,
  }});
  expect(response.ok()).toBeTruthy();
  const material = (await response.json()).materials[0];
  await expect.poll(async () => {
    const jobs = (await (await request.get(`${base}/jobs?kind=retrieval_index&limit=100`)).json()).items;
    return jobs.find((job: any) => job.source_set.some((s: any) => s.material_id === material.material_id))?.status;
  }, {timeout: 120_000}).toMatch(/completed|failed/);
  return material;
}

// Measure rendered foreground against all ancestor backgrounds, including
// alpha layers. Screenshot-only shell coverage missed actual editor text.
async function contrast(locator: any): Promise<number> {
  return locator.evaluate((element: HTMLElement) => {
    const rgba = (s: string) => {
      const values = s.match(/[\d.]+/g)!.map(Number);
      return [values[0], values[1], values[2], values[3] ?? 1];
    };
    const backgrounds: number[][] = [];
    for (let node: HTMLElement | null = element; node; node = node.parentElement) {
      backgrounds.unshift(rgba(getComputedStyle(node).backgroundColor));
    }
    const bg = backgrounds.reduce((previous, row) => row.slice(0, 3).map((v, i) => v * row[3] + previous[i] * (1 - row[3])), [255,255,255]);
    const fg = rgba(getComputedStyle(element).color).slice(0, 3);
    const luminance = (rgb: number[]) => rgb.map(v => {
      const c = v / 255;
      return c <= .04045 ? c / 12.92 : ((c + .055) / 1.055) ** 2.4;
    }).reduce((sum, v, i) => sum + v * [.2126, .7152, .0722][i], 0);
    const l1 = luminance(bg), l2 = luminance(fg);
    return (Math.max(l1,l2) + .05) / (Math.min(l1,l2) + .05);
  });
}

test("upload dialog traps focus and protects Escape/backdrop with balanced scroll", async ({page, request}) => {
  const {id} = await create(request, "upload");
  await page.goto(`/subjects/${encodeURIComponent(id)}?tab=materials`);
  await page.getByTestId("material-file-input").setInputFiles({name: "upload.md", mimeType: "text/markdown", buffer: Buffer.from("# pending")});
  const dialog = page.getByTestId("material-upload-dialog");
  await expect(dialog).toBeVisible();
  expect(await page.evaluate(() => document.body.style.overflow)).toBe("hidden");
  const field = dialog.getByTestId("upload-note");
  await field.fill("KEEP UPLOAD NOTE");
  await page.keyboard.press("Escape");
  await expect(page.getByTestId("subject-draft-leave-dialog")).toBeVisible();
  await page.keyboard.press("Escape");
  await expect(field).toHaveValue("KEEP UPLOAD NOTE");
  await expect(page.getByTestId("subject-draft-leave-dialog")).toHaveCount(0);
  await dialog.getByTestId("confirm-upload").focus();
  await page.keyboard.press("Tab");
  expect(await dialog.evaluate(node => node.contains(document.activeElement))).toBe(true);
  await page.locator('.fixed').filter({has: dialog}).last().click({position: {x: 2, y: 2}});
  await expect(page.getByTestId("subject-draft-leave-dialog")).toBeVisible();
  await page.getByTestId("subject-draft-discard").click();
  await expect(dialog).toHaveCount(0);
  await expect.poll(() => page.evaluate(() => document.body.style.overflow)).toBe("");
});

test("preview and raw editor remain readable in dark and glass themes", async ({page, request}) => {
  const {id, base} = await create(request, "contrast");
  await upload(request, base, "contrast.md", Buffer.from(Array.from({length: 80}, (_, i) => `paragraph ${i} $u_t = a^2 u_{xx}$`).join("\n\n")));
  await page.goto(`/subjects/${encodeURIComponent(id)}?tab=materials`);
  await page.getByTestId("preview-material").click();
  await expect(page.getByTestId("preview-block").first()).toBeVisible();
  const ratios: any[] = [];
  for (const theme of ["dark", "glass"]) {
    await page.evaluate(value => {
      document.documentElement.classList.remove("theme-snow", "theme-glass");
      document.documentElement.classList.add("dark");
      if (value === "glass") document.documentElement.classList.add("theme-glass");
    }, theme);
    const block = page.getByTestId("preview-block").first().locator("p").first();
    const bodyRatio = await contrast(block);
    ratios.push({theme, bodyRatio});
    await page.screenshot({path: path.join(evidence, `review-preview-${theme}.png`)});
    expect(bodyRatio).toBeGreaterThanOrEqual(4.5);
    await page.getByTestId("edit-material-text").click();
    const textarea = page.getByTestId("text-editor-block").first();
    const editRatio = await contrast(textarea);
    ratios[ratios.length - 1].editRatio = editRatio;
    await page.screenshot({path: path.join(evidence, `review-editor-${theme}.png`)});
    expect(editRatio).toBeGreaterThanOrEqual(4.5);
    await page.getByTestId("cancel-material-text").click();
  }
  fs.writeFileSync(path.join(evidence, "text-contrast.json"), JSON.stringify(ratios, null, 2));
});

test("touch menu fits a short landscape viewport and retains its last action", async ({page, request}) => {
  const {id} = await create(request, "menu");
  await page.setViewportSize({width: 568, height: 180});
  await page.goto(`/subjects/${encodeURIComponent(id)}?tab=materials`);
  await page.getByTestId("material-kind-filter").tap();
  const menu = page.getByTestId("material-kind-filter-menu");
  await expect(menu).toBeVisible();
  const bounds = await menu.boundingBox();
  expect(bounds!.y).toBeGreaterThanOrEqual(0);
  expect(bounds!.y + bounds!.height).toBeLessThanOrEqual(180);
  const last = menu.getByRole("menuitem").last();
  await last.scrollIntoViewIfNeeded();
  await last.tap();
  await expect(menu).toHaveCount(0);
});

test("invalid visual configuration preserves the draft; new job completion never replaces it", async ({page, request}) => {
  test.setTimeout(240_000);
  const {id, base} = await create(request, "visual");
  const material = await upload(request, base, "visual.pdf", fs.readFileSync(path.join(__dirname, "fixtures/document-recognition.pdf")), "application/pdf");
  const materialBase = `${base}/materials/${material.material_id}`;
  const caps = (await (await request.get(`${base}/document-capabilities`)).json());
  const status = await (await request.get(`${materialBase}/document-status`)).json();
  const parse = await request.post(`${materialBase}/document-parse-jobs`, {data: {
    request_id: crypto.randomUUID(), expected_material_revision: status.material_revision,
    expected_effective_text_signature: status.effective_text_signature,
    engine_request: caps.options.find((option: any) => option.option_id === "text_only").request,
    scope: "all", pages: [], force: false, allow_fallback: false, max_pages: 200,
  }});
  expect(parse.ok()).toBeTruthy();
  await waitJob(request, base, (await parse.json()).job.job_id);
  await page.goto(`/subjects/${encodeURIComponent(id)}?tab=materials`);
  await openDocumentRecognition(page.getByTestId("material-row").first());
  await page.getByTestId("document-visual-toggle").click();
  await page.getByTestId("document-visual-pages").fill("3");
  await page.getByTestId("document-visual-start").click();
  const editor = page.getByTestId("document-visual-edit-text");
  await expect(editor).toBeVisible({timeout: 60_000});
  await page.evaluate(() => {
    document.documentElement.classList.remove("theme-snow");
    document.documentElement.classList.add("dark");
  });
  expect(await contrast(editor)).toBeGreaterThanOrEqual(4.5);
  const candidateText = page.getByTestId("document-block").filter({has: page.locator("p")}).first().locator("p").first();
  expect(await contrast(candidateText)).toBeGreaterThanOrEqual(4.5);
  await editor.fill("VISUAL DRAFT MUST STAY DIRTY");
  await page.getByTestId("document-visual-toggle").click();
  await page.getByTestId("document-visual-pages").fill("");
  await page.getByTestId("document-visual-start").click();
  await expect(page.getByTestId("subject-draft-leave-dialog")).toHaveCount(0);
  await expect(page.getByTestId("document-error")).toBeVisible();
  await page.getByTestId("document-recognition-close").click();
  await expect(page.getByTestId("subject-draft-leave-dialog")).toBeVisible();
  await page.getByTestId("subject-draft-continue").click();
  await expect(editor).toHaveValue("VISUAL DRAFT MUST STAY DIRTY");
  // Explicit discard before a valid new call restores the actual candidate,
  // rather than treating an unsaved string as the saved baseline.
  await page.getByTestId("document-visual-pages").fill("1");
  await request.get(`${process.env.S15_MODEL_ORIGIN}/md/visual-delay?ms=1500`);
  await page.getByTestId("document-visual-start").click();
  await page.getByTestId("subject-draft-discard").click();
  await expect(editor).not.toHaveValue("VISUAL DRAFT MUST STAY DIRTY");
  await editor.fill("DRAFT CREATED DURING BACKGROUND JOB");
  let newest: any;
  await expect.poll(async () => {
    const jobs = (await (await request.get(`${base}/jobs?kind=document_visual&limit=20`)).json()).items;
    newest = jobs.find((job: any) => job.document?.material_id === material.material_id);
    return newest?.document?.pages?.[0] === 1 ? newest.status : "previous";
  }, {timeout: 60_000}).toBe("completed");
  await expect(page.getByTestId("document-visual-job-status")).toContainText("completed", {timeout: 60_000});
  await expect(editor).toHaveValue("DRAFT CREATED DURING BACKGROUND JOB");
  // The completed candidate remains available through its explicit guarded
  // list entry, even when auto-selection was deferred for an active draft.
  await page.getByTestId(`document-candidate-${newest.document.candidate_parse_revision}`).click();
  await expect(page.getByTestId("subject-draft-leave-dialog")).toBeVisible();
  await page.getByTestId("subject-draft-continue").click();
  await expect(editor).toHaveValue("DRAFT CREATED DURING BACKGROUND JOB");
});
