import {expect, test} from "@playwright/test";
import {randomUUID} from "node:crypto";
import fs from "node:fs";
import path from "node:path";

const stage = process.env.S15_EVIDENCE_DIR!;

async function waitPrepare(request: any, base: string, jobId: string) {
  await expect.poll(async () => {
    const response = await request.get(`${base}/jobs/${encodeURIComponent(jobId)}`);
    expect(response.ok()).toBeTruthy();
    return (await response.json()).job.status;
  }, {timeout: 180_000}).toMatch(/^(completed|failed|cancelled|interrupted)$/);
}

async function usage(request: any) {
  const origin = process.env.S15_MODEL_ORIGIN!;
  return {
    llm: (await (await request.get(`${origin}/md/requests`)).json()).requests.length,
    embeddings: (await (await request.get(`${origin}/md/embeddings`)).json()).embeddings.length,
  };
}

async function seed(request: any) {
  const created = await request.post("/api/v1/subjects", {multipart: {name: "DL03 双格式配对浏览器科目", term: "2026秋"}});
  expect(created.ok()).toBeTruthy();
  const subjectId = (await created.json()).subject.id as string;
  const base = `/api/v1/subjects/${encodeURIComponent(subjectId)}`;
  async function uploadOne(name: string, mimeType: string, file: string) {
    const revision = (await (await request.get(base)).json()).revision;
    const response = await request.post(`${base}/materials/upload`, {multipart: {
      kind: "textbook",
      request_id: randomUUID(),
      expected_revision: revision,
      files: {name, mimeType, buffer: fs.readFileSync(path.join(__dirname, file))},
    }});
    expect(response.status(), await response.text()).toBe(202);
    await waitPrepare(request, base, (await response.json()).job.job_id);
  }
  await uploadOne("lecture.pdf", "application/pdf", "fixtures/document-pairs/lecture.pdf");
  await uploadOne("lecture.pptx", "application/vnd.openxmlformats-officedocument.presentationml.presentation", "fixtures/document-pairs/lecture.pptx");
  const materials = (await (await request.get(`${base}/materials?limit=100`)).json()).items as any[];
  const pdf = materials.find(row => row.filename === "lecture.pdf");
  const pptx = materials.find(row => row.filename === "lecture.pptx");
  expect(pdf && pptx).toBeTruthy();
  return {subjectId, base, pdf, pptx};
}

async function createPair(request: any, base: string, pdf: any, pptx: any) {
  const collection = await (await request.get(`${base}/document-pairs`)).json();
  const response = await request.post(`${base}/document-pairs`, {data: {
    request_id: randomUUID(),
    expected_revision: collection.revision,
    pdf_material_id: pdf.material_id,
    pptx_material_id: pptx.material_id,
    primary_material_id: pdf.material_id,
  }});
  expect(response.status(), await response.text()).toBe(201);
  return response.json();
}

test("DL03 pair, alignment confirmation, primary change and unpair stay viewable", async ({page, request}) => {
  test.setTimeout(360_000);
  const pageErrors: string[] = [];
  page.on("pageerror", error => pageErrors.push(error.message));
  const {subjectId, base, pdf, pptx} = await seed(request);
  const before = await usage(request);
  const jobsBefore = (await (await request.get(`${base}/jobs?limit=100`)).json()).items;

  await page.goto("/settings/appearance");
  await page.getByRole("button", {name: "中文", exact: true}).first().click();
  await expect(page.locator("html")).toHaveAttribute("lang", "zh");
  await page.goto(`/subjects/${encodeURIComponent(subjectId)}?tab=materials`);
  await expect(page.getByTestId("materials-workbench")).toBeVisible({timeout: 60_000});

  const pdfRow = page.locator(`[data-testid="material-row"][data-material-id="${pdf.material_id}"]`);
  await expect(pdfRow).toBeVisible();
  await pdfRow.getByTestId("material-more").click();
  await page.getByTestId("pair-document").click();
  await expect(page.getByTestId("document-pair-dialog")).toBeVisible();
  await expect(page.getByTestId("document-pair-candidate")).toHaveValue(pptx.material_id);
  await page.getByTestId("document-pair-create-button").click();
  await expect(page.getByTestId("document-pair-detail")).toBeVisible({timeout: 30_000});
  await expect(page.getByTestId("document-pair-primary-notice")).toContainText("当前使用主来源，尚未融合");
  await expect(page.getByTestId("document-pair-state")).toContainText("待对齐");
  await expect(page.getByTestId("document-pair-source-list")).toBeVisible();
  await page.screenshot({path: path.join(stage, "dl03-paired-desktop.png"), fullPage: true});

  // Planning is an explicit action; it must not create an index or call a model.
  await page.getByTestId("document-alignment-plan").click();
  await expect(page.getByTestId("document-alignment-unit").first()).toBeVisible({timeout: 60_000});
  const firstConfirm = page.getByTestId("document-alignment-confirm").first();
  await firstConfirm.focus();
  await page.keyboard.press("Space");
  await expect(firstConfirm).toBeChecked();
  await expect(page.getByTestId("document-alignment-summary")).toContainText("3");
  const afterPlan = await usage(request);
  expect(afterPlan).toEqual(before);
  const jobsAfterPlan = (await (await request.get(`${base}/jobs?limit=100`)).json()).items;
  expect(jobsAfterPlan.filter((row: any) => ["retrieval_index", "study_index", "manual_index_build"].includes(row.kind))).toHaveLength(0);

  await page.getByTestId("document-alignment-confirm-all").click();
  await expect(page.getByTestId("document-pair-state")).toContainText("已对齐", {timeout: 30_000});
  await expect(page.getByTestId("document-alignment-summary")).toContainText("已确认 3");
  await page.screenshot({path: path.join(stage, "dl03-aligned-desktop.png"), fullPage: true});

  // Reload proves persistence and that both original source links still exist.
  await page.reload();
  await expect(page.getByTestId("materials-workbench")).toBeVisible({timeout: 60_000});
  await pdfRow.getByTestId("material-more").click();
  await page.getByTestId("pair-document").click();
  await expect(page.getByTestId("document-pair-detail")).toContainText("已对齐");
  await expect(page.getByTestId("document-pair-original")).toHaveCount(2);

  // Change primary to PPTX; the logical option and notice remain explicit.
  const pptxVariant = page.getByTestId("document-pair-variant").filter({hasText: "PPTX"});
  await pptxVariant.getByTestId("document-pair-set-primary").click();
  await expect(pptxVariant.getByTestId("document-pair-primary-badge")).toBeVisible();
  const pairResponse = await request.get(`${base}/document-pairs`);
  const activePair = (await pairResponse.json()).items[0];
  expect(activePair.primary_material_id).toBe(pptx.material_id);
  expect(activePair.effective_material_id).toBeNull();
  const choices = (await (await request.get(`${base}/index-build-choices`)).json()).items;
  const pairChoice = choices.find((row: any) => row.kind === "document_pair");
  expect(pairChoice.build_material_id).toBe(pptx.material_id);

  await page.setViewportSize({width: 390, height: 844});
  await expect(page.getByTestId("document-alignment-plan")).toBeVisible();
  await page.screenshot({path: path.join(stage, "dl03-pair-390.png"), fullPage: true});

  page.once("dialog", dialog => dialog.accept());
  await page.getByTestId("document-pair-unpair").click();
  await expect(page.getByTestId("document-pair-dialog")).toHaveCount(0);
  expect((await (await request.get(`${base}/document-pairs`)).json()).items).toEqual([]);
  expect((await usage(request)).llm).toBe(before.llm);
  expect(pageErrors).toEqual([]);
  fs.writeFileSync(path.join(stage, "dl03-browser-result.json"), JSON.stringify({
    subject_id: subjectId, pair_id: activePair.document_id, primary: activePair.primary_material_id,
    aligned_units: 3, model_calls: (await usage(request)).llm, page_errors: pageErrors,
  }, null, 2) + "\n");
});

test("DL03 alignment confirmed after primary change is rejected as stale", async ({page, request}) => {
  test.setTimeout(240_000);
  const {base, pdf, pptx} = await seed(request);
  const pair = await createPair(request, base, pdf, pptx);
  const planned = await request.post(`${base}/document-pairs/${pair.document_id}/alignment/plan`, {data: {
    request_id: randomUUID(), expected_revision: pair.collection_revision,
    expected_document_revision: pair.revision, expected_alignment_revision: null,
  }});
  expect(planned.status(), await planned.text()).toBe(200);
  const plan = await planned.json();
  const latest = await (await request.get(`${base}/document-pairs/${pair.document_id}`)).json();
  const changed = await request.post(`${base}/document-pairs/${pair.document_id}/primary`, {data: {
    request_id: randomUUID(), expected_revision: latest.collection_revision,
    expected_document_revision: latest.revision,
    primary_variant_id: latest.variants.find((row: any) => row.format === "pptx").variant_id,
  }});
  expect(changed.status(), await changed.text()).toBe(200);
  const units = plan.alignment.units.map((unit: any) => ({
    logical_unit_id: unit.logical_unit_id, relation: unit.relation, status: "confirmed",
    sources: unit.sources.map((source: any) => ({variant_id: source.variant_id, unit_id: source.unit_id, bbox: source.bbox})),
  }));
  const stale = await request.put(`${base}/document-pairs/${pair.document_id}/alignment`, {data: {
    request_id: randomUUID(), expected_revision: plan.collection_revision,
    expected_document_revision: plan.document.revision,
    expected_alignment_revision: plan.alignment.revision,
    source_set_digest: plan.alignment.source_set_digest, units, confirm: true,
  }});
  expect(stale.status()).toBe(409);
  expect((await stale.json()).error.code).toMatch(/document_alignment_stale|revision_conflict/);
});

test("DL03 manual regions persist, failed save keeps draft, and close can be cancelled", async ({page, request}) => {
  test.setTimeout(240_000);
  const {subjectId, base, pdf, pptx} = await seed(request);
  const pair = await createPair(request, base, pdf, pptx);
  await page.goto(`/subjects/${subjectId}?tab=materials`);
  const row = page.locator(`[data-testid="material-row"][data-material-id="${pdf.material_id}"]`);
  await row.getByTestId("material-more").click();
  await page.getByTestId("pair-document").click();
  await page.getByTestId("document-alignment-plan").click();
  await expect(page.getByTestId("document-alignment-unit")).toHaveCount(3);
  for (let i = 0; i < 3; i++) {
    await page.locator('[data-testid="document-alignment-unit"][data-relation="one_to_one"]').first().getByTestId("document-alignment-split").click();
  }
  const first = page.getByTestId("document-alignment-unit").first();
  await first.locator("details summary").click();
  await first.getByTestId("document-alignment-group-target").nth(0).check();
  await first.getByTestId("document-alignment-group-target").nth(1).check();
  await first.getByTestId("document-alignment-group").click();
  const group = page.locator('[data-testid="document-alignment-unit"][data-relation="many_to_one"]');
  await expect(group.getByTestId("document-alignment-bbox")).toHaveCount(2);
  for (const [i, box] of [[0.05,0.05,0.95,0.4], [0.05,0.55,0.95,0.95]].entries()) {
    for (const [axis, value] of box.entries()) {
      await group.getByTestId("document-alignment-bbox").nth(i).getByRole("spinbutton").nth(axis).fill(String(value));
    }
  }
  await page.route(`**/document-pairs/${pair.document_id}/alignment`, async route => {
    if (route.request().method() === "PUT") {
      await route.fulfill({status: 500, contentType: "application/json", body: JSON.stringify({error: {code: "workbench_storage_error", message: "模拟保存失败，请重试。"}})});
    } else await route.continue();
  });
  await page.getByTestId("document-alignment-save").click();
  await expect(page.getByTestId("document-alignment-error")).toBeVisible();
  await expect(group.getByTestId("document-alignment-bbox").nth(1).getByRole("spinbutton").nth(1)).toHaveValue("0.55");
  page.once("dialog", dialog => dialog.dismiss());
  await page.getByTestId("document-pair-close").click();
  await expect(page.getByTestId("document-pair-dialog")).toBeVisible();
  await expect(page.getByTestId("document-alignment-error")).toBeVisible();
  await page.unroute(`**/document-pairs/${pair.document_id}/alignment`);
  const committed = page.waitForResponse(r=>r.url().endsWith("/alignment") && r.request().method()==="PUT");
  await page.getByTestId("document-alignment-save").click();
  const response=await committed;
  expect(response.status(),await response.text()).toBe(200);
  await expect(page.getByTestId("document-alignment-save")).toBeDisabled();
  await expect(page.getByTestId("document-alignment-error")).toHaveCount(0);
  const saved = await (await request.get(`${base}/document-pairs/${pair.document_id}/alignment`)).json();
  expect(saved.alignment.units.find((u: any) => u.relation === "many_to_one").region_links.map((l: any) => l.pdf_bbox)).toEqual([[0.05,0.05,0.95,0.4],[0.05,0.55,0.95,0.95]]);
  await page.setViewportSize({width: 390, height: 844});
  await group.scrollIntoViewIfNeeded();
  await page.screenshot({path: path.join(stage, "dl03-review-regions-390.png"), fullPage: true});
});

test("DL03 a late read from a closed dialog cannot erase a reopened alignment", async ({page, request}) => {
  test.setTimeout(240_000);
  const {subjectId, base, pdf, pptx} = await seed(request);
  const pair = await createPair(request, base, pdf, pptx);
  await request.post(`${base}/document-pairs/${pair.document_id}/alignment/plan`, {data: {
    request_id: randomUUID(), expected_revision: pair.collection_revision,
    expected_document_revision: pair.revision, expected_alignment_revision: null,
  }});
  let release!: () => void;
  const gate = new Promise<void>(resolve => {release = resolve;});
  let held = false;
  await page.route(`**/document-pairs/${pair.document_id}/alignment`, async route => {
    if (held || route.request().method() !== "GET") return route.continue();
    held = true;
    const response = await route.fetch();
    const old = await response.json();
    await gate;
    await route.fulfill({json: {...old, alignment: {...old.alignment, units: []}}});
  });
  await page.goto(`/subjects/${subjectId}?tab=materials`);
  const row = page.locator(`[data-testid="material-row"][data-material-id="${pdf.material_id}"]`);
  const open = async () => {await row.getByTestId("material-more").click(); await page.getByTestId("pair-document").click();};
  try {
    await open();
    await expect.poll(() => held).toBe(true);
    await page.getByTestId("document-pair-close").click();
    await expect(page.getByTestId("document-pair-dialog")).toHaveCount(0);
    await open();
    await expect(page.getByTestId("document-alignment-unit")).toHaveCount(3);
    release();
    await expect(page.getByTestId("document-alignment-unit")).toHaveCount(3);
    await page.getByTestId("document-alignment-confirm").first().check();
    page.once("dialog", dialog => dialog.accept());
    await page.getByTestId("document-pair-close").click();
    await expect(page.getByTestId("document-pair-dialog")).toHaveCount(0);
  } finally {release();}
});

test("explicit page-order preview, cancel and save use original physical order", async ({page, request}) => {
  test.setTimeout(240_000);
  const {subjectId, base, pdf} = await seed(request);
  await page.goto("/settings/appearance");
  await page.getByRole("button", {name:"中文", exact:true}).first().click();
  await page.goto(`/subjects/${encodeURIComponent(subjectId)}?tab=materials`);
  const pdfRow=page.locator(`[data-testid="material-row"][data-material-id="${pdf.material_id}"]`);
  await pdfRow.getByTestId("material-more").click();
  await page.getByTestId("pair-document").click();
  await page.getByTestId("document-pair-create-button").click();
  const button=page.getByTestId("document-alignment-page-order");
  const preview=page.getByTestId("document-page-order-preview");
  await button.click();
  await expect(preview).toContainText("PDF 3 页");
  await preview.getByRole("button",{name:"取消",exact:true}).click();
  await expect(preview).toBeHidden();
  const original=await (await request.get(base+"/document-pairs")).json();
  await button.click();
  await preview.getByRole("button",{name:"确认并保存页码配对"}).click();
  await expect(preview).toBeHidden();
  const result=await (await request.get(base+"/document-pairs/"+original.items[0].document_id+"/alignment")).json();
  expect(result.stale).toBeFalsy();
  expect(result.alignment.units.map((r:any)=>r.sources.map((s:any)=>s.physical_number))).toEqual([[1,1],[2,2],[3,3]]);
});
