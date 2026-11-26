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

async function seed(request: any) {
  const created = await request.post("/api/v1/subjects", {multipart: {name: "DL04 统一正文浏览器科目", term: "2026秋"}});
  expect(created.ok()).toBeTruthy();
  const subjectId = (await created.json()).subject.id as string;
  const base = `/api/v1/subjects/${encodeURIComponent(subjectId)}`;
  async function uploadOne(name: string, mimeType: string, file: string) {
    const revision = (await (await request.get(base)).json()).revision;
    const response = await request.post(`${base}/materials/upload`, {multipart: {
      kind: "textbook", request_id: randomUUID(), expected_revision: revision,
      files: {name, mimeType, buffer: fs.readFileSync(path.join(__dirname, file))},
    }});
    expect(response.status(), await response.text()).toBe(202);
    await waitPrepare(request, base, (await response.json()).job.job_id);
  }
  await uploadOne("lecture.pdf", "application/pdf", "fixtures/document-pairs/lecture.pdf");
  await uploadOne("lecture.pptx", "application/vnd.openxmlformats-officedocument.presentationml.presentation", "fixtures/document-pairs/lecture.pptx");
  const materials = (await (await request.get(`${base}/materials?limit=100`)).json()).items as any[];
  return {subjectId, base,
    pdf: materials.find(row => row.filename === "lecture.pdf"),
    pptx: materials.find(row => row.filename === "lecture.pptx")};
}

async function createAndConfirm(request: any, base: string, pdf: any, pptx: any) {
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
  const units = plan.alignment.units.map((unit: any) => ({
    logical_unit_id: unit.logical_unit_id, relation: unit.relation, status: "confirmed",
    sources: unit.sources.map((source: any) => ({variant_id: source.variant_id, unit_id: source.unit_id, bbox: source.bbox})),
  }));
  const saved = await request.put(`${base}/document-pairs/${pair.document_id}/alignment`, {data: {
    request_id: randomUUID(), expected_revision: plan.collection_revision,
    expected_document_revision: plan.document.revision, expected_alignment_revision: plan.alignment.revision,
    source_set_digest: plan.alignment.source_set_digest, units, confirm: true,
  }});
  expect(saved.status(), await saved.text()).toBe(200);
  return saved.json();
}

test("DL04 builds, explicitly adopts and publishes one merged text without an index build", async ({page, request}) => {
  test.setTimeout(300_000);
  const pageErrors: string[] = [];
  page.on("pageerror", error => pageErrors.push(error.message));
  const {subjectId, base, pdf, pptx} = await seed(request);
  expect(pdf && pptx).toBeTruthy();
  const confirmed = await createAndConfirm(request, base, pdf, pptx);
  const documentId = confirmed.document.document_id;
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
  await expect(page.getByTestId("document-pair-detail")).toContainText("已对齐", {timeout: 30_000});
  await expect(page.getByTestId("document-fusion-panel")).toBeVisible();
  await page.getByTestId("document-fusion-build").click();
  await expect(page.getByTestId("document-fusion-unit").first()).toBeVisible({timeout: 60_000});
  await expect(page.getByTestId("document-fusion-summary")).toContainText("已采用");
  const budgetEditor = page.getByTestId("document-fusion-budget");
  await budgetEditor.locator("summary").click();
  const singleOutput = budgetEditor.getByTestId("page-ocr-single-output");
  await expect(singleOutput).toHaveValue("4096");
  await singleOutput.fill("2048");
  await page.getByTestId("document-fusion-budget-reset").click();
  await expect(singleOutput).toHaveValue("4096");
  let visualRequest: any;
  const budgetMessage = "本次补读预算已用尽，剩余来源未处理。";
  await page.route("**/document-pairs/*/fusion/visual-jobs", async route => {
    visualRequest = route.request().postDataJSON();
    await route.fulfill({status: 202, contentType: "application/json", body: JSON.stringify({
      job_id: "dfj_browser_budget", document_id: documentId, status: "completed", phase: "budget_exhausted",
      coverage: {state: "partial", total: 2, succeeded: 1, pending: 1}, targets: [], error: budgetMessage,
    })});
  });
  await page.getByTestId("document-fusion-visual").first().click();
  await expect(page.getByText(budgetMessage, {exact: true})).toBeVisible();
  await expect(page.getByTestId("document-fusion-job")).toContainText("部分完成");
  expect(visualRequest.budget.max_single_output).toBe(4096);
  expect(visualRequest.budget.max_wire_calls).toBe(2);
  await page.unroute("**/document-pairs/*/fusion/visual-jobs");
  const firstCandidate = page.getByTestId("document-fusion-candidate").first();
  await firstCandidate.click();
  await page.getByTestId("document-fusion-publish").click();
  await expect(page.getByTestId("document-fusion-published")).toBeVisible({timeout: 60_000});
  await page.screenshot({path: path.join(stage, "dl04-fusion-published.png"), fullPage: true});
  await page.getByTestId("document-fusion-published").getByRole("button", {name: "查看正文"}).click();
  await expect(page.getByTestId("material-fusion-provenance").first()).toBeVisible({timeout: 30_000});
  await page.screenshot({path: path.join(stage, "dl04-fusion-provenance.png"), fullPage: true});
  await page.setViewportSize({width: 390, height: 844});
  await page.screenshot({path: path.join(stage, "dl04-fusion-390.png"), fullPage: true});
  await page.setViewportSize({width: 1280, height: 720});

  const detail = await (await request.get(`${base}/document-pairs/${documentId}`)).json();
  expect(detail.effective_material_id).toBeTruthy();
  const effective = detail.effective_material_id;
  const choices = (await (await request.get(`${base}/index-build-choices`)).json()).items;
  const pairChoice = choices.find((row: any) => row.kind === "document_pair");
  expect(pairChoice.build_material_id).toBe(effective);
  expect(pairChoice.fused).toBe(true);
  expect(pairChoice.index_notice).toBe("当前使用已发布的统一正文");
  const jobsAfter = (await (await request.get(`${base}/jobs?limit=100`)).json()).items;
  expect(jobsAfter.filter((row: any) => ["retrieval_index", "study_index", "manual_index_build"].includes(row.kind))).toHaveLength(0);
  expect(pageErrors).toEqual([]);
  fs.writeFileSync(path.join(stage, "dl04-browser-result.json"), JSON.stringify({
    subject_id: subjectId, document_id: documentId, effective_material_id: effective,
    index_jobs_before: jobsBefore.filter((row: any) => ["retrieval_index", "study_index", "manual_index_build"].includes(row.kind)).length,
    index_jobs_after: jobsAfter.filter((row: any) => ["retrieval_index", "study_index", "manual_index_build"].includes(row.kind)).length,
    page_errors: pageErrors,
  }, null, 2) + "\n");
  await page.goto(`/subjects/${encodeURIComponent(subjectId)}?tab=materials`);
  await page.getByTestId("materials-tools-more").click();
  await page.getByTestId("open-index-build").click();
  await page.getByTestId(`index-material-${effective}`).check();
  await expect(page.getByTestId(`index-material-${pdf.material_id}`)).toHaveCount(0);
  await expect(page.getByTestId(`index-material-${pptx.material_id}`)).toHaveCount(0);
  await page.getByTestId("index-build-start").click();
  await expect(page.getByTestId("index-build-id")).toHaveAttribute("data-status", "completed", {timeout: 120_000});
  const buildId = await page.getByTestId("index-build-id").getAttribute("data-build-id");
  const build = await (await request.get(`${base}/index-builds/${buildId}`)).json();
  fs.writeFileSync(path.join(stage,"dl04-manual-index.json"),JSON.stringify(build,null,2));
  fs.writeFileSync(path.join(stage,"dl04-manual-index-jobs.json"),JSON.stringify(await (await request.get(`${base}/jobs?limit=100`)).json(),null,2));
  expect(build.coverage.retrieval.complete).toBe(1);
  expect(build.coverage.study.complete).toBe(1);
  expect(build.manifest.map((row: any) => row.material_id)).toEqual([effective]);
  await page.screenshot({path:path.join(stage,"dl04-manual-index.png"),fullPage:true});
});

test("DL04 shows a critical formula conflict, keeps it unresolved until an explicit choice", async ({page, request}) => {
  test.setTimeout(300_000);
  const created = await request.post("/api/v1/subjects", {multipart: {name: "DL04 冲突核对浏览器科目", term: "2026秋"}});
  expect(created.ok()).toBeTruthy();
  const subjectId = (await created.json()).subject.id as string;
  const base = `/api/v1/subjects/${encodeURIComponent(subjectId)}`;
  async function upload(name: string, mimeType: string, file: string) {
    const revision = (await (await request.get(base)).json()).revision;
    const response = await request.post(`${base}/materials/upload`, {multipart: {
      kind: "textbook", request_id: randomUUID(), expected_revision: revision,
      files: {name, mimeType, buffer: fs.readFileSync(path.join(__dirname, file))},
    }});
    expect(response.status(), await response.text()).toBe(202);
    await waitPrepare(request, base, (await response.json()).job.job_id);
  }
  await upload("lecture.pdf", "application/pdf", "fixtures/document-pairs/lecture.pdf");
  await upload("lecture-conflict.pptx", "application/vnd.openxmlformats-officedocument.presentationml.presentation",
    "fixtures/document-pairs/lecture-conflict.pptx");
  const materials = (await (await request.get(`${base}/materials?limit=100`)).json()).items as any[];
  const pdf = materials.find(row => row.filename === "lecture.pdf");
  const pptx = materials.find(row => row.filename === "lecture-conflict.pptx");
  expect(pdf && pptx).toBeTruthy();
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
  const units = pdfUnits.map((unit: any, index: number) => ({
    logical_unit_id: `manual_${index + 1}`, relation: "one_to_one", status: "confirmed",
    sources: [
      {variant_id: unit.variant_id, unit_id: unit.unit_id, bbox: unit.bbox},
      {variant_id: pptxUnits[index].variant_id, unit_id: pptxUnits[index].unit_id, bbox: null},
    ],
  }));
  const saved = await request.put(`${base}/document-pairs/${pair.document_id}/alignment`, {data: {
    request_id: randomUUID(), expected_revision: plan.collection_revision,
    expected_document_revision: plan.document.revision, expected_alignment_revision: plan.alignment.revision,
    source_set_digest: plan.alignment.source_set_digest, units, confirm: true,
  }});
  expect(saved.status(), await saved.text()).toBe(200);

  await page.goto(`/subjects/${encodeURIComponent(subjectId)}?tab=materials`);
  await expect(page.getByTestId("materials-workbench")).toBeVisible({timeout: 60_000});
  const pdfRow = page.locator(`[data-testid="material-row"][data-material-id="${pdf.material_id}"]`);
  await pdfRow.getByTestId("material-more").click();
  await page.getByTestId("pair-document").click();
  await expect(page.getByTestId("document-fusion-panel")).toBeVisible({timeout: 30_000});
  await page.getByTestId("document-fusion-build").click();
  await expect(page.getByTestId("document-fusion-conflict").first()).toBeVisible({timeout: 60_000});
  await expect(page.getByTestId("document-fusion-conflict").first()).toContainText("公式");
  await expect(page.getByTestId("document-fusion-publish")).toBeDisabled();
  await page.getByTestId("document-fusion-panel").scrollIntoViewIfNeeded();
  await page.screenshot({path: path.join(stage, "dl04-fusion-conflict.png"), fullPage: true});
  await page.getByTestId("document-fusion-candidate").nth(2).click();
  await expect(page.getByTestId("document-fusion-publish")).toBeEnabled({timeout: 30_000});
  await page.getByTestId("document-fusion-publish").click();
  await expect(page.getByTestId("document-fusion-published")).toBeVisible({timeout: 60_000});
  await page.getByTestId("document-fusion-panel").scrollIntoViewIfNeeded();
  await page.screenshot({path: path.join(stage, "dl04-fusion-conflict-resolved.png"), fullPage: true});
});


test("DL04 fusion draft survives failed save, closing and reopening", async ({page, request}) => {
  test.setTimeout(180_000);
  const {subjectId,base,pdf,pptx}=await seed(request);
  await createAndConfirm(request,base,pdf,pptx);
  await page.goto("/settings/appearance");
  await page.getByRole("button", {name:"中文",exact:true}).first().click();
  await page.goto(`/subjects/${encodeURIComponent(subjectId)}?tab=materials`);
  const row=page.locator(`[data-testid="material-row"][data-material-id="${pdf.material_id}"]`);
  await row.getByTestId("material-more").click();await page.getByTestId("pair-document").click();
  await page.getByTestId("document-fusion-build").click();
  const edit=page.getByTestId("document-fusion-manual").first();
  await expect(edit).toBeVisible(); await edit.fill("必须保留的未保存人工公式 $x_0^2$");
  await page.route("**/fusion/selections",route=>route.fulfill({status:500,contentType:"application/json",body:JSON.stringify({detail:"故障注入：暂不能保存"})}));
  await page.getByTestId("fusion-save-batch").click();
  await expect(page.getByTestId("document-fusion-error")).toBeVisible();
  await expect(edit).toHaveValue("必须保留的未保存人工公式 $x_0^2$");
  await expect(page.getByRole("status").filter({hasText:"可在此浏览器"})).toBeVisible();
  await page.getByTestId("document-pair-dialog").getByRole("button",{name:/关闭|Close/}).first().click();
  await expect(edit).toHaveCount(0);
  await row.getByTestId("material-more").click(); await page.getByTestId("pair-document").click();
  await expect(edit).toHaveValue("必须保留的未保存人工公式 $x_0^2$");
  await page.unroute("**/fusion/selections");
  await page.context().setOffline(true);
  try {
    const failed=page.waitForEvent("requestfailed",r=>r.url().endsWith("/fusion/selections"));
    await page.getByTestId("fusion-save-batch").click();await failed;
    await expect(page.getByTestId("document-fusion-error")).toBeVisible();
    await expect(edit).toHaveValue("必须保留的未保存人工公式 $x_0^2$");
  } finally {await page.context().setOffline(false);}
  await page.getByTestId("fusion-save-batch").click();
  await expect(edit).toHaveValue("");
  await expect(page.getByTestId("document-fusion-segment").first()).toContainText("人工");
});


test("Two tabs keep competing local drafts and preserve a successful save if publishing fails",async({page,context,request})=>{
  test.setTimeout(180000);
  const {subjectId,base,pdf,pptx}=await seed(request);
  await createAndConfirm(request,base,pdf,pptx);
  async function open(tab:typeof page){
    await tab.goto("/subjects/"+encodeURIComponent(subjectId)+"?tab=materials");
    await tab.locator('[data-testid="material-row"][data-material-id="'+pdf.material_id+'"]').getByTestId("material-more").click();
    await tab.getByTestId("pair-document").click();
  }
  await open(page);await page.getByTestId("document-fusion-build").click();
  const input=(tab:typeof page)=>tab.getByTestId("document-fusion-manual").first();
  await input(page).fill("First tab edit");
  await expect(page.getByRole("status").filter({hasText:/saved in this browser|可在此浏览器/})).toBeVisible();
  // Opening later reads the existing draft version. Its first edit must
  // still branch even though a plain version comparison would succeed.
  const second=await context.newPage();await open(second);
  await expect(input(second)).toHaveValue("First tab edit");
  await input(second).fill("Second tab edit");
  await expect(second.getByText(/kept separately|本页草稿已单独保留/)).toBeVisible();
  await page.route("**/fusion/publish",r=>r.fulfill({status:409,json:{error:{code:"revision_conflict",message:"Publication changed"}}}));
  await page.getByTestId("document-fusion-publish").click();
  await expect(page.getByTestId("document-fusion-error")).toContainText(/Choices saved|选择已保存/);
  await second.getByTestId("fusion-save-batch").click();
  await expect(second.locator("details").filter({has:second.locator("pre").filter({hasText:"Second tab edit"})}).first()).toBeVisible();
  await expect(second.getByTestId("fusion-save-batch")).toBeDisabled();
  await second.close();
  await page.getByTestId("document-alignment-plan").click();
  await expect(page.getByTestId("alignment-preview")).toBeVisible();
  await page.getByTestId("alignment-preview").getByRole("button",{name:/Cancel preview|取消预览/}).click();
  await expect(page.getByTestId("alignment-preview")).toHaveCount(0);
  await expect(page.getByTestId("document-fusion-segment").first()).toContainText(/人工|human/i);
});

test("unavailable IndexedDB warns before closing and still permits a server save",async({page,request})=>{
  test.setTimeout(150000);
  const {subjectId,base,pdf,pptx}=await seed(request);await createAndConfirm(request,base,pdf,pptx);
  await page.addInitScript(()=>Object.defineProperty(window,"indexedDB",{get(){throw new DOMException("Unavailable","SecurityError");}}));
  await page.goto("/subjects/"+encodeURIComponent(subjectId)+"?tab=materials");
  await page.locator('[data-testid="material-row"][data-material-id="'+pdf.material_id+'"]').getByTestId("material-more").click();
  await page.getByTestId("pair-document").click();await page.getByTestId("document-fusion-build").click();
  const edit=page.getByTestId("document-fusion-manual").first();await edit.fill("Keep this edit");
  await expect(page.getByRole("status").filter({hasText:/could not store|未能保存/})).toBeVisible();
  const prompt=page.waitForEvent("dialog").then(d=>d.dismiss());
  await page.getByTestId("document-pair-dialog").getByRole("button",{name:/关闭|Close/}).first().click();await prompt;
  await expect(edit).toHaveValue("Keep this edit");
  const saved=page.waitForResponse(r=>r.url().endsWith("/fusion/selections") && r.request().method()==="PATCH");
  await page.getByTestId("fusion-save-batch").click();expect((await saved).status()).toBe(200);
});
