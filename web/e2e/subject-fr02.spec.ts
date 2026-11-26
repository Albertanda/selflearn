import {expect, test} from "@playwright/test";
import {randomUUID} from "node:crypto";
import fs from "node:fs";
import path from "node:path";

const stage = process.env.S15_EVIDENCE_DIR!;

test("FR02 normal PPTX upload shows OMML and MTEF v5 formula objects", async ({page, request}) => {
  test.setTimeout(300_000);
  const errors: string[] = [];
  page.on("pageerror", error => errors.push(error.message));
  const created = await (await request.post("/api/v1/subjects", {multipart: {name: "FR02 公式对象", term: "2026"}})).json();
  const id = created.subject.id as string;
  const base = `/api/v1/subjects/${encodeURIComponent(id)}`;
  const file = path.join(__dirname, "fixtures", "fr02-formula.pptx");
  const uploaded = await request.post(`${base}/materials/upload`, {multipart: {
    files: {name: "fr02-formula.pptx", mimeType: "application/vnd.openxmlformats-officedocument.presentationml.presentation", buffer: fs.readFileSync(file)},
    kind: "textbook", request_id: randomUUID(), expected_revision: (await (await request.get(base)).json()).revision,
  }});
  expect(uploaded.status(), await uploaded.text()).toBe(202);
  const material = (await uploaded.json()).materials[0];
  const mid = material.material_id as string;
  await expect.poll(async () => {
    const jobs = (await (await request.get(`${base}/jobs?kind=document_prepare&limit=20`)).json()).items;
    return jobs.find((job: any) => job.source_set.some((source: any) => source.material_id === mid))?.status;
  }, {timeout: 120_000}).toBe("completed");
  const objects = await (await request.get(`${base}/materials/${mid}/formula-objects`)).json();
  expect(objects.available).toBe(true);
  expect(objects.counts.expected).toBe(2);
  expect(objects.objects.some((row: any) => row.kind === "omml" && row.status === "verified")).toBe(true);
  const v5 = objects.objects.find((row: any) => row.kind === "ole_formula");
  expect(v5.mtef_version).toBe(5);
  expect(v5.render_text).toContain("frac");
  await page.goto(`/subjects/${encodeURIComponent(id)}?tab=materials`);
  const row = page.getByTestId("material-row").filter({hasText: "fr02-formula.pptx"}).first();
  await row.getByTestId("preview-material").click();
  const panel = page.getByTestId("material-text-preview");
  await panel.getByTestId("open-document-preview").click();
  await panel.getByTestId("page-formula-summary").first().click();
  const slide = panel.getByTestId("document-page-slide-1");
  await expect(slide.getByTestId("page-formula-objects")).toBeVisible({timeout: 30_000});
  await expect(slide.getByTestId("page-formula-summary")).toContainText(/2|公式/);
  await expect(slide.getByTestId("formula-object-text").first()).toBeVisible();
  const fraction = slide.getByTestId("formula-object-" + v5.occurrence_id).locator(".katex-mathml mfrac");
  await expect(fraction.locator(":scope > *")).toHaveText(["1", "4"]);
  const native = objects.objects.find((o: {kind: string}) => o.kind === "omml");
  // A managed upload without a parser baseline still shows its independently
  // verified native object, once. Explicitly adopting the local parse below
  // exercises the previous matched-block path and suppresses the duplicate.
  expect(native.alignment).toBe("missing");
  await expect(slide.getByTestId("formula-object-" + native.occurrence_id)).toHaveCount(1);
  await expect(slide.locator(".katex-mathml mfrac").filter({hasText: "12"})).toHaveCount(1);
  const mat = base + "/materials/" + mid;
  const initial = await (await request.get(mat + "/document-status")).json();
  const options = (await (await request.get(base + "/document-capabilities")).json()).options;
  const parsed = await request.post(mat + "/document-parse-jobs", {data: {
    request_id: randomUUID(), expected_material_revision: initial.material_revision,
    expected_effective_text_signature: initial.effective_text_signature,
    engine_request: options.find((o: {option_id:string}) => o.option_id === "text_only").request,
    scope:"all", pages:[], max_pages:null, force:true, allow_fallback:false, auto_repair_after_parse:false,
  }});
  expect(parsed.ok(), await parsed.text()).toBe(true);
  const parseJob = (await parsed.json()).job.job_id;
  const getJob = async () => (await (await request.get(base + "/jobs/" + parseJob)).json()).job;
  await expect.poll(async () => (await getJob()).status).toBe("completed");
  const rev = (await getJob()).document.candidate_parse_revision;
  const ready = await (await request.get(mat + "/document-status")).json();
  const adopted = await request.post(mat + "/document-parses/" + rev + "/adopt", {data: {
    request_id:randomUUID(), expected_material_revision:ready.material_revision,
    expected_document_state_revision:ready.document_state_revision, expected_text_revision:ready.effective_text_revision,
    expected_effective_text_signature:ready.effective_text_signature, preserve_manual:false,
    replace_manual:false, confirm_replace_manual:false,
  }});
  expect(adopted.ok(), await adopted.text()).toBe(true);
  const aligned = (await (await request.get(mat + "/formula-objects")).json()).objects.find(
    (o: {kind:string}) => o.kind === "omml"
  );
  expect(aligned.alignment).toBe("matched");
  await page.reload();
  await row.getByTestId("preview-material").click();
  await panel.getByTestId("open-document-preview").click();
  await panel.getByTestId("page-formula-summary").first().click();
  await expect(slide.getByTestId("formula-object-" + native.occurrence_id)).toHaveCount(0);
  await expect(slide.locator(".katex-mathml mfrac").filter({hasText: "12"})).toHaveCount(1);
  await page.screenshot({path: path.join(stage, "fr02-formula-slide.png")});
  expect(errors).toEqual([]);
  fs.writeFileSync(path.join(stage, "fr02-browser-result.json"), JSON.stringify({
    material_id: mid, expected: objects.counts.expected, resolved: objects.counts.resolved,
    v5_version: v5.mtef_version, v5_text: v5.render_text, page_errors: errors,
  }, null, 2) + "\n");
});

test("FR02 MTEF v3 source object is recovered and rendered", async ({page, request}) => {
  test.setTimeout(300_000);
  const created = await (await request.post("/api/v1/subjects", {multipart: {name: "FR02 v3", term: "2026"}})).json();
  const id = created.subject.id as string;
  const base = `/api/v1/subjects/${encodeURIComponent(id)}`;
  const file = path.join(__dirname, "fixtures", "fr02-formula-v3.pptx");
  const uploaded = await request.post(`${base}/materials/upload`, {multipart: {
    files: {name: "fr02-formula-v3.pptx", mimeType: "application/vnd.openxmlformats-officedocument.presentationml.presentation", buffer: fs.readFileSync(file)},
    kind: "textbook", request_id: randomUUID(), expected_revision: (await (await request.get(base)).json()).revision,
  }});
  expect(uploaded.status(), await uploaded.text()).toBe(202);
  const mid = (await uploaded.json()).materials[0].material_id as string;
  await expect.poll(async () => {
    const jobs = (await (await request.get(`${base}/jobs?kind=document_prepare&limit=20`)).json()).items;
    return jobs.find((job: any) => job.source_set.some((source: any) => source.material_id === mid))?.status;
  }, {timeout: 120_000}).toBe("completed");
  const objects = await (await request.get(`${base}/materials/${mid}/formula-objects`)).json();
  const v3 = objects.objects.find((row: any) => row.kind === "ole_formula");
  expect(v3.mtef_version).toBe(3);
  expect(v3.render_text).toBeTruthy();
  await page.goto(`/subjects/${encodeURIComponent(id)}?tab=materials`);
  await page.getByTestId("material-row").filter({hasText: "fr02-formula-v3.pptx"}).first().getByTestId("preview-material").click();
  const panel = page.getByTestId("material-text-preview");
  await panel.getByTestId("open-document-preview").click();
  await panel.getByTestId("page-formula-summary").first().click();
  const slide = panel.getByTestId("document-page-slide-1");
  await expect(slide.getByTestId("formula-object-text").first()).toBeVisible({timeout: 30_000});
  await expect(slide.getByTestId("formula-object-" + v3.occurrence_id).locator(".katex-mathml msub")).toHaveText(["bk", "ak"]);
  fs.writeFileSync(path.join(stage, "fr02-v3-result.json"), JSON.stringify({v3: v3.render_text, mtef_version: v3.mtef_version}, null, 2) + "\n");
});
