import {expect, test} from "@playwright/test";
import {randomUUID} from "node:crypto";
import fs from "node:fs";
import path from "node:path";

const stage = process.env.S15_EVIDENCE_DIR!;

test("FR03 formula object has a verified source preview and no hidden model call", async ({page, request}) => {
  test.setTimeout(300_000);
  const created = await (await request.post("/api/v1/subjects", {multipart: {name: "FR03 原图", term: "2026"}})).json();
  const id = created.subject.id as string;
  const base = `/api/v1/subjects/${encodeURIComponent(id)}`;
  const fixture = path.join(__dirname, "fixtures", "fr02-formula.pptx");
  const uploaded = await request.post(`${base}/materials/upload`, {multipart: {
    files: {name: "fr03-formula.pptx", mimeType: "application/vnd.openxmlformats-officedocument.presentationml.presentation", buffer: fs.readFileSync(fixture)},
    kind: "textbook", request_id: randomUUID(), expected_revision: (await (await request.get(base)).json()).revision,
  }});
  expect(uploaded.status(), await uploaded.text()).toBe(202);
  const mid = (await uploaded.json()).materials[0].material_id as string;
  await expect.poll(async () => {
    const jobs = (await (await request.get(`${base}/jobs?kind=document_prepare&limit=20`)).json()).items;
    return jobs.find((job: any) => job.source_set.some((source: any) => source.material_id === mid))?.status;
  }, {timeout: 120_000}).toMatch(/completed|failed/);
  const requests = async () => (await (await request.get(process.env.S15_MODEL_ORIGIN + "/md/requests")).json()).requests.length;
  const modelBefore = await requests();
  const objects = await (await request.get(base + "/materials/" + mid + "/formula-objects")).json();
  const occurrence = objects.objects.find((o: {preview_ref?: string}) => o.preview_ref).occurrence_id;
  await page.goto("/subjects/" + encodeURIComponent(id) + "?tab=materials");
  await page.getByTestId("material-row").filter({hasText: "fr03-formula.pptx"}).first().getByTestId("preview-material").click();
  const panel = page.getByTestId("material-text-preview");
  await panel.getByTestId("open-document-preview").click();
  await panel.getByTestId("page-formula-summary").first().click();
  const link = panel.getByTestId("formula-object-" + occurrence).getByRole("link");
  const popup = page.waitForEvent("popup");
  await link.click();
  const original = await popup;
  await expect.poll(() => original.locator("img").evaluate((im: HTMLImageElement) => im.naturalWidth)).toBeGreaterThan(0);
  await original.screenshot({path: path.join(stage, "fr03-source.png")});
  await original.close();
  expect(await requests()).toBe(modelBefore);
});

test("FR03 two targets on one real upload, frozen source pixels, one adopted and zero warm sends", async ({page, request}) => {
  test.setTimeout(300_000);
  const created = await (await request.post("/api/v1/subjects", {multipart:{name:"FR03 区域", term:"2026"}})).json();
  const base = "/api/v1/subjects/" + encodeURIComponent(created.subject.id);
  const policy = await (await request.get(base + "/document-policy")).json();
  expect((await request.put(base + "/document-policy", {data: {request_id:randomUUID(), expected_revision:policy.revision,
    auto_repair_after_parse:false}})).ok()).toBe(true);
  const wires = async () => (await (await request.get(process.env.S15_MODEL_ORIGIN + "/md/requests")).json()).requests;
  const start = (await wires()).length;
  const upload = await request.post(base+"/materials/upload", {multipart:{files: {name:"fr03-regions.pptx",
    mimeType:"application/vnd.openxmlformats-officedocument.presentationml.presentation",buffer:fs.readFileSync(path.join(__dirname,"fixtures/fr03-regions.pptx"))},
    kind:"ppt", request_id:randomUUID(), expected_revision:(await (await request.get(base)).json()).revision}});
  expect(upload.status(), await upload.text()).toBe(202);
  const uploaded = await upload.json();
  const wait = async (id:string) => {
    let job: any;
    await expect.poll(async () => {
      job=(await (await request.get(base+"/jobs/"+id)).json()).job;
      return job.status;
    }, {timeout:120_000}).toMatch(/completed|failed|interrupted|cancelled/);
    expect(job.status, JSON.stringify(job)).toBe("completed");
    return job;
  };
  await wait(uploaded.job.job_id);
  const mid = uploaded.materials[0].material_id, mat = base + "/materials/" + mid;
  const preview = async () => (await (await request.get(mat+"/document-preview")).json());
  const before = await preview();
  const draft = async () => (await (await request.get(mat+"/courseware-draft?compact=true")).json());
  expect((await draft()).published_revision).toBeNull();
  const capabilities = await (await request.get(base+"/document-capabilities")).json();
  const {profile_id, model_id, fingerprint} = capabilities.visual_remediation.models[0];
  const call = async () => {
    const res = await request.post(mat+"/document-visual-jobs", {data:{request_id:randomUUID(), base_parse_revision:"material",
      expected_material_revision:before.material_revision, expected_effective_text_signature:before.effective_text_signature,
      model_ref:{profile_id, model_id, fingerprint}, selection:{mode:"all_problems"}}});
    expect(res.status(), await res.text()).toBe(202);
    return wait((await res.json()).job.job_id);
  };
  expect((await wires()).length).toBe(start);
  const cold = await call();
  expect(cold.document.target_summary.succeeded, JSON.stringify(cold)).toBe(2);
  const warm = await call();
  expect(warm.document.target_summary.cache_reused).toBe(2);
  expect((await draft()).published_revision).toBeNull();
  const regions = (await preview()).units[0].regional_candidates;
  expect(new Set(regions.map((r:any)=>r.input_sha256)).size).toBe(2);
  await page.goto("/subjects/" + encodeURIComponent(created.subject.id) + "?tab=materials");
  await page.getByTestId("material-row").filter({hasText:"fr03-regions.pptx"}).first().getByTestId("preview-material").click();
  const panel = page.getByTestId("material-text-preview");
  await panel.getByTestId("open-document-preview").click();
  await panel.getByTestId("page-formula-summary").first().click();
  await panel.getByTestId("repair-formula-object").first().click();
  const config = page.getByTestId("document-recognition-panel");
  await expect(config.getByTestId("document-visual-pages")).toHaveValue("1");
  const sent = page.waitForResponse(r => r.request().method() === "POST" && r.url().endsWith("/document-visual-jobs"));
  await config.getByTestId("document-visual-start").click();
  const single = await sent;
  expect(single.status(), await single.text()).toBe(202);
  expect(single.request().postDataJSON().selection.targets[0].occurrence_id).toBe(regions[0].occurrence_id);
  expect((await wait((await single.json()).job.job_id)).document.target_summary.cache_reused).toBe(1);
  await page.getByTestId("document-recognition-close").click();
  await page.getByTestId("material-row").filter({hasText:"fr03-regions.pptx"}).first().getByTestId("preview-material").click();
  await panel.getByTestId("open-document-preview").click();
  await panel.getByTestId("page-formula-summary").first().click();
  const first = panel.getByTestId("region-candidate").first();
  await first.locator("summary").click();
  await expect.poll(()=>first.getByTestId("region-pixels").evaluate((im:HTMLImageElement)=>im.naturalWidth)).toBe(220);
  await first.screenshot({path:path.join(stage,"fr03-region-review.png")});
  await first.getByTestId("region-adopt").click();
  await expect.poll(async ()=>(await preview()).units[0].regional_candidates.filter((r:any)=>r.adopted).length).toBe(1);
  const after = await preview();
  expect(after.units[1].text).toBe(before.units[1].text);
  expect(after.units[0].fact_eligible).toBe(false);
  const actual = (await wires()).slice(start);
  expect(actual).toHaveLength(2);
  const jobs = (await (await request.get(base+"/jobs?limit=100")).json()).items;
  expect(jobs.filter((j:any)=>["retrieval_index","study_index"].includes(j.kind))).toHaveLength(0);
  fs.writeFileSync(path.join(stage,"fr03-region-result.json"), JSON.stringify({calls:actual.length,
    cold:cold.document.usage, warm:warm.document.usage, targets:regions.map((r:any)=>[r.target_id,r.input_sha256]),
    after_adoption:after.units[0].regional_candidates.map((r:any)=>r.adopted)},null,2));
});
