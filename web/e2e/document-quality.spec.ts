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

async function seed(request: any, name = "DQ03 质量核对浏览器科目") {
  const created = await request.post("/api/v1/subjects", {multipart: {name, term: "2026秋"}});
  expect(created.ok()).toBeTruthy();
  const subjectId = (await created.json()).subject.id as string;
  const base = `/api/v1/subjects/${encodeURIComponent(subjectId)}`;
  async function upload(name: string, mime: string, file: string) {
    const revision = (await (await request.get(base)).json()).revision;
    const response = await request.post(`${base}/materials/upload`, {multipart: {
      kind: "textbook", request_id: randomUUID(), expected_revision: revision,
      files: {name, mimeType: mime, buffer: fs.readFileSync(path.join(__dirname, file))},
    }});
    expect(response.status(), await response.text()).toBe(202);
    await waitPrepare(request, base, (await response.json()).job.job_id);
  }
  await upload("quality-gap.pdf", "application/pdf", "fixtures/document-pairs/quality-gap.pdf");
  await upload("lecture-conflict.pptx", "application/vnd.openxmlformats-officedocument.presentationml.presentation",
    "fixtures/document-pairs/lecture-conflict.pptx");
  const materials = (await (await request.get(`${base}/materials?limit=100`)).json()).items as any[];
  return {subjectId, base, pdf: materials.find(row => row.filename === "quality-gap.pdf"),
    pptx: materials.find(row => row.filename === "lecture-conflict.pptx")};
}

async function confirmPair(request: any, base: string, pdf: any, pptx: any) {
  const collection = await (await request.get(`${base}/document-pairs`)).json();
  const pairResponse = await request.post(`${base}/document-pairs`, {data: {
    request_id: randomUUID(), expected_revision: collection.revision,
    pdf_material_id: pdf.material_id, pptx_material_id: pptx.material_id,
    primary_material_id: pdf.material_id,
  }});
  expect(pairResponse.status(), await pairResponse.text()).toBe(201);
  const pair = await pairResponse.json();
  const planResponse = await request.post(`${base}/document-pairs/${pair.document_id}/alignment/plan`, {data: {
    request_id: randomUUID(), expected_revision: pair.collection_revision,
    expected_document_revision: pair.revision, expected_alignment_revision: null,
  }});
  expect(planResponse.status(), await planResponse.text()).toBe(200);
  const plan = await planResponse.json();
  const sourceViews = await (await request.get(`${base}/document-pairs/${pair.document_id}/sources`)).json();
  const pdfUnits = [...sourceViews.sources.pdf.units].sort((a: any, b: any) => a.physical_number - b.physical_number);
  const pptxUnits = [...sourceViews.sources.pptx.units].sort((a: any, b: any) => a.physical_number - b.physical_number);
  const count = Math.min(pdfUnits.length, pptxUnits.length);
  const units = Array.from({length: count}, (_, index) => ({
    logical_unit_id: `manual_${index + 1}`, relation: "one_to_one", status: "confirmed",
    sources: [
      {variant_id: pdfUnits[index].variant_id, unit_id: pdfUnits[index].unit_id, bbox: pdfUnits[index].bbox},
      {variant_id: pptxUnits[index].variant_id, unit_id: pptxUnits[index].unit_id, bbox: null},
    ],
  }));
  const saved = await request.put(`${base}/document-pairs/${pair.document_id}/alignment`, {data: {
    request_id: randomUUID(), expected_revision: plan.collection_revision,
    expected_document_revision: plan.document.revision, expected_alignment_revision: plan.alignment.revision,
    source_set_digest: plan.alignment.source_set_digest, units, confirm: true,
  }});
  expect(saved.status(), await saved.text()).toBe(200);
  return saved.json();
}

test("DQ03 desktop: quality candidate adopt/revoke/confirm/partial publish and no index", async ({page, request}) => {
  test.setTimeout(360_000);
  await page.addInitScript(() => localStorage.setItem("deeptutor-language", "zh"));
  const pageErrors: string[] = [];
  page.on("pageerror", error => pageErrors.push(error.message));
  const {subjectId, base, pdf, pptx} = await seed(request);
  expect(pdf && pptx).toBeTruthy();
  const confirmed = await confirmPair(request, base, pdf, pptx);
  const documentId = confirmed.document.document_id;
  const jobsBefore = (await (await request.get(`${base}/jobs?limit=100`)).json()).items;
  const indexKinds = new Set(["retrieval_index", "study_index", "manual_index_build"]);
  const built = await request.post(`${base}/document-pairs/${documentId}/fusion/build`, {data: {
    request_id: randomUUID(), expected_revision: confirmed.collection_revision,
    expected_document_revision: confirmed.document.revision,
    expected_alignment_revision: confirmed.alignment.revision,
  }});
  expect(built.status(), await built.text()).toBe(200);
  const fusion = await built.json();
  const planResponse = await request.post(`${base}/document-pairs/${documentId}/fusion/review-plan`, {data: {
    expected_fusion_revision: fusion.fusion_revision, expected_document_revision: fusion.document_revision,
    expected_alignment_revision: fusion.alignment_revision, mode: "all_problems",
  }});
  expect(planResponse.status(), await planResponse.text()).toBe(200);
  const plan = await planResponse.json();
  expect(plan.targets.length + plan.unresolved.length).toBeGreaterThan(0);
  const models = await (await request.get(`${base}/document-visual/models`)).json();
  const model = models.models.find((row: any) => row.availability?.available);
  expect(model).toBeTruthy();
  const jobResponse = await request.post(`${base}/document-quality-jobs`, {data: {
    request_id: randomUUID(), owner: "pair", owner_id: documentId, plan_id: plan.plan_id,
    plan_request: {expected_fusion_revision: fusion.fusion_revision,
      expected_document_revision: fusion.document_revision,
      expected_alignment_revision: fusion.alignment_revision, mode: "all_problems"},
    target_ids: [...plan.targets, ...plan.unresolved].map((row: any) => row.target_id),
    model_ref: {profile_id: model.profile_id, model_id: model.model_id, fingerprint: model.fingerprint},
  }});
  expect(jobResponse.status(), await jobResponse.text()).toBe(202);
  const job = await jobResponse.json();
  await expect.poll(async () => (await (await request.get(`${base}/document-quality-jobs/${job.job_id}`)).json()).status,
    {timeout: 180_000}).toMatch(/^(completed|failed|cancelled|interrupted)$/);
  const finished = await (await request.get(`${base}/document-quality-jobs/${job.job_id}`)).json();
  expect(finished.quality_review.candidates.length).toBeGreaterThan(0);
  const candidate = finished.quality_review.candidates[0];
  const imported = await request.post(`${base}/document-pairs/${documentId}/fusion/quality-candidates`, {data: {
    request_id: randomUUID(), expected_fusion_revision: finished.quality_review ? fusion.fusion_revision : fusion.fusion_revision,
    expected_document_revision: fusion.document_revision, expected_alignment_revision: fusion.alignment_revision,
    quality_job_id: job.job_id, expected_job_revision: finished.revision,
    candidate_ids: [candidate.candidate_id],
  }});
  expect(imported.status(), await imported.text()).toBe(201);

  await page.goto(`/subjects/${encodeURIComponent(subjectId)}?tab=materials`);
  await expect(page.getByTestId("materials-workbench")).toBeVisible({timeout: 60_000});
  const pdfRow = page.locator(`[data-testid="material-row"][data-material-id="${pdf.material_id}"]`);
  await pdfRow.getByTestId("material-more").click();
  await page.getByTestId("pair-document").click();
  await expect(page.getByTestId("document-fusion-panel")).toBeVisible({timeout: 60_000});
  await expect(page.getByTestId("document-quality-review")).toBeVisible();
  await expect(page.getByTestId("document-quality-pending")).toBeVisible();
  const qualityCandidate = page.getByTestId("document-quality-candidate").first();
  await expect(qualityCandidate).toContainText("整页上下文");
  await qualityCandidate.locator("summary").first().click();
  await expect.poll(() => qualityCandidate.locator("img").evaluate((el: HTMLImageElement) => el.naturalWidth)).toBeGreaterThan(0);
  await page.getByTestId("document-quality-select").first().click();
  await expect(page.getByTestId("document-quality-assessment").first()).toContainText("未经人工确认");
  await page.getByTestId("document-quality-revoke").first().click();
  await expect(page.getByTestId("document-quality-revoke").first()).toBeDisabled();
  await page.getByTestId("document-quality-select").first().click();
  const confirm = page.getByTestId("document-quality-confirm").first();
  await expect(confirm).toBeEnabled();
  {
    await confirm.click();
    await expect(page.getByTestId("document-quality-assessment").first()).toContainText("用户已确认");
  }
  await page.getByTestId("document-fusion-accept-partial").check();
  await page.getByTestId("document-fusion-publish").click();
  await expect(page.getByTestId("document-fusion-published")).toBeVisible({timeout: 60_000});
  await page.screenshot({path: path.join(stage, "dq03-quality-desktop.png"), fullPage: true});
  await page.setViewportSize({width: 390, height: 844});
  await page.getByTestId("document-quality-start").focus();
  await expect(page.getByTestId("document-quality-start")).toBeFocused();
  await page.keyboard.press("Tab");
  await page.screenshot({path: path.join(stage, "dq03-quality-390.png"), fullPage: true});
  await page.setViewportSize({width: 1280, height: 720});
  const jobsAfter = (await (await request.get(`${base}/jobs?limit=100`)).json()).items;
  expect(jobsAfter.filter((row: any) => ["retrieval_index", "study_index", "manual_index_build"].includes(row.kind))).toHaveLength(0);
  expect(pageErrors).toEqual([]);
  fs.writeFileSync(path.join(stage, "dq03-browser-result.json"), JSON.stringify({
    subject_id: subjectId, document_id: documentId, job_id: job.job_id,
    candidate_id: candidate.candidate_id, imported_candidate_ids: (await imported.json()).imported_candidate_ids,
    index_jobs_before: jobsBefore.filter((row: any) => indexKinds.has(row.kind)).length,
    index_jobs_after: jobsAfter.filter((row: any) => indexKinds.has(row.kind)).length,
    page_errors: pageErrors,
  }, null, 2) + "\n");
});

test("single PDF preview reads a gap, displays its pixels and reverses an adoption", async ({page, request}) => {
  test.setTimeout(240_000);
  await page.addInitScript(() => localStorage.setItem("deeptutor-language", "en"));
  const {subjectId, base, pdf} = await seed(request, "DQ03 单文件核对");
  await page.goto(`/subjects/${encodeURIComponent(subjectId)}?tab=materials`);
  await page.locator(`[data-testid="material-row"][data-material-id="${pdf.material_id}"]`).getByTestId("preview-material").click();
  const panel = page.getByTestId("material-quality-review");
  await expect(panel).toBeVisible();
  await panel.getByTestId("material-quality-start").click();
  const select = panel.getByTestId("material-quality-select").first();
  await expect(select).toBeVisible({timeout: 60_000});
  await panel.locator("summary").first().click();
  await expect.poll(() => panel.locator("img").first().evaluate((el: HTMLImageElement) => el.naturalWidth)).toBeGreaterThan(0);
  await select.click();
  const revoke = panel.getByTestId("material-quality-revoke").first();
  await expect(revoke).toBeEnabled();
  await revoke.click();
  await expect(revoke).toBeDisabled();
  // The control is disabled immediately while the revoke request is in flight.
  await expect.poll(async()=>{
    const view=await (await request.get(`${base}/materials/${pdf.material_id}/quality/candidates`)).json();
    return {candidatesPresent:view.candidates.length>0,selected:view.selected_candidate_id};
  }).toEqual({candidatesPresent:true,selected:null});
});
