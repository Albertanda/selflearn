import {expect, test} from "@playwright/test";
import {randomUUID} from "node:crypto";
import fs from "node:fs";
import path from "node:path";

const stage = process.env.S15_EVIDENCE_DIR!;

test("FR01 PDF page candidate: K0 stays until explicit K1 adoption and reload", async ({page, request}) => {
  test.setTimeout(300_000);
  const errors: string[] = [];
  page.on("pageerror", error => errors.push(error.message));
  const created = await (await request.post("/api/v1/subjects", {multipart: {name: "FR01 公式核对", term: "2026"}})).json();
  const id = created.subject.id as string;
  const base = `/api/v1/subjects/${encodeURIComponent(id)}`;
  const pdf = fs.readFileSync(path.join(__dirname, "fixtures", "sd04-73.pdf"));
  const unique = Buffer.concat([pdf, Buffer.from(`\n% FR01 ${randomUUID()}\n`)]);
  const revision = (await (await request.get(base)).json()).revision;
  const uploadResponse = await request.post(`${base}/materials/upload`, {multipart: {
    kind: "textbook", expected_revision: revision, request_id: randomUUID(),
    files: {name: "fr01-73.pdf", mimeType: "application/pdf", buffer: unique},
  }});
  const uploaded = {status: uploadResponse.status(), body: await uploadResponse.json()};
  expect(uploaded.status, JSON.stringify(uploaded.body)).toBe(202);
  const mid = uploaded.body.materials[0].material_id as string;
  await expect.poll(async () => {
    const job = (await (await request.get(`${base}/jobs/${uploaded.body.job.job_id}`)).json()).job;
    return job.status;
  }, {timeout: 150_000}).toMatch(/^(completed|failed|cancelled|interrupted)$/);
  const status = await (await request.get(`${base}/materials/${mid}/document-status`)).json();
  // Explicit page OCR produces a persisted candidate; it is not an adoption.
  const material = uploaded.body.materials[0];
  const reprocess = await request.post(`${base}/materials/${mid}/pages/reprocess`, {data: {
    request_id: randomUUID(), expected_material_revision: material.revision,
    selection: {mode: "selected", targets: [{page: 1}]},
  }});
  expect(reprocess.status(), await reprocess.text()).toBe(202);
  const child = (await reprocess.json()).job.job_id;
  await expect.poll(async () => {
    const job = (await (await request.get(`${base}/jobs/${child}`)).json()).job;
    return job.status;
  }, {timeout: 120_000}).toMatch(/^(completed|failed|cancelled|interrupted)$/);
  const before = await (await request.get(`${base}/materials/${mid}/document-preview?page=1&limit=1&include_candidate=true`)).json();
  await page.goto(`/subjects/${encodeURIComponent(id)}?tab=materials`);
  await page.reload();
  await page.getByTestId("materials-tools-more").click();
  // Open via the normal material preview rather than a hidden test route.
  const row = page.getByTestId("material-row").filter({hasText: "fr01-73.pdf"}).first();
  await row.getByTestId("preview-material").click();
  const panel = page.getByTestId("material-text-preview");
  await panel.getByTestId("open-document-preview").click();
  await expect(panel.getByTestId("document-page-1")).toBeVisible({timeout: 30_000});
  const candidate = before.units?.[0]?.candidate_summary;
  expect(candidate, JSON.stringify(before)).toBeTruthy();
  const k0 = before.units[0].current_version.text;
  const expected = before.units[0].candidate.text;
  expect(k0).not.toBe(expected);
  const requests = async () => (await (await request.get(`${process.env.S15_MODEL_ORIGIN}/md/requests`)).json()).requests.length;
  const jobs = async () => (await (await request.get(`${base}/jobs?limit=100`)).json()).items.map((j: {job_id: string}) => j.job_id);
  const sendsBefore = await requests(), jobsBefore = await jobs();
  await panel.getByTestId("document-page-1").getByTestId("page-original-toggle").click();
  const original = panel.getByTestId("document-page-1").getByTestId("page-original-frame");
  await expect(original).toBeVisible();
  await expect(original).toHaveAttribute("src", /#page=1/);
  await expect(original).toHaveAttribute("src", /expected_source_sha256=/);
  await panel.getByTestId("document-page-1").getByTestId("page-candidate-toggle").click();
  await expect(panel.getByTestId("document-page-1").getByTestId("page-candidate-detail")).toBeVisible();
  await panel.getByTestId("document-page-1").getByTestId("page-candidate-keep-current").click();
  const closed = await (await request.get(`${base}/materials/${mid}/document-preview?page=1&limit=1`)).json();
  expect(closed.units[0].current_version.text).toBe(k0);
  await panel.getByTestId("document-page-1").getByTestId("page-candidate-toggle").click();
  await expect(panel.getByTestId("document-page-1").getByTestId("page-candidate-detail")).toBeVisible();
  const receipt = page.waitForResponse(r => r.url().endsWith("/pages/review") && r.request().method() === "POST");
  await panel.getByTestId("document-page-1").getByTestId("page-candidate-adopt").click();
  expect((await (await receipt).json()).selected_candidate_id).toBe(candidate.candidate_id);
  await expect(panel.getByTestId("page-review-message")).toContainText(/采用|adopt/i, {timeout: 30_000});
  await page.screenshot({path: path.join(stage, "fr01-page-candidate.png")});
  const after = await (await request.get(`${base}/materials/${mid}/document-preview?page=1&limit=1&include_candidate=true`)).json();
  const k1 = after.units[0].current_version.text;
  expect(k1).toBe(expected);
  expect(after.units[0].review_blocks.every((b: {page: number}) => b.page === 1)).toBe(true);
  expect(after.units[0].candidate_summary).toBeNull();
  expect(await requests()).toBe(sendsBefore);
  expect(await jobs()).toEqual(jobsBefore);
  expect(errors).toEqual([]);
  fs.writeFileSync(path.join(stage, "fr01-browser-result.json"), JSON.stringify({
    material_id: mid, status, candidate_summary: candidate ?? null,
    k0, k1, changed: k0 !== k1, after_candidate: after.units[0].candidate_summary ?? null,
    page_errors: errors, url: page.url(),
  }, null, 2) + "\n");
});

test("FR01 project member preview exposes the same candidate identity", async ({page, request}) => {
  test.setTimeout(300_000);
  const created = await (await request.post("/api/v1/subjects", {multipart: {name: "FR01 资料组", term: "2026"}})).json();
  const id = created.subject.id as string;
  const base = `/api/v1/subjects/${encodeURIComponent(id)}`;
  const bytes = Buffer.concat([fs.readFileSync(path.join(__dirname, "fixtures", "sd04-73.pdf")), Buffer.from(`\n% FR01 item ${randomUUID()}\n`)]);
  const uploaded = await request.post(`${base}/materials/upload`, {multipart: {
    files: {name: "fr01-item.pdf", mimeType: "application/pdf", buffer: bytes}, kind: "textbook",
    request_id: randomUUID(), expected_revision: (await (await request.get(base)).json()).revision,
  }});
  expect(uploaded.status(), await uploaded.text()).toBe(202);
  const material = (await uploaded.json()).materials[0];
  const mid = material.material_id as string;
  await expect.poll(async () => {
    const jobs = (await (await request.get(`${base}/jobs?kind=document_prepare&limit=20`)).json()).items;
    return jobs.find((job: any) => job.source_set.some((source: any) => source.material_id === mid))?.status;
  }, {timeout: 120_000}).toMatch(/completed|failed/);
  const reprocess = await request.post(`${base}/materials/${mid}/pages/reprocess`, {data: {
    request_id: randomUUID(), expected_material_revision: material.revision,
    selection: {mode: "selected", targets: [{page: 1}]},
  }});
  expect(reprocess.status(), await reprocess.text()).toBe(202);
  const child = (await reprocess.json()).job.job_id;
  await expect.poll(async () => (await (await request.get(`${base}/jobs/${child}`)).json()).job.status, {timeout: 120_000})
    .toMatch(/completed|failed/);
  const meta = (await (await request.get(`${base}/material-items`)).json()).revision;
  const made = await request.post(`${base}/material-items`, {data: {
    request_id: randomUUID(), expected_meta_revision: meta, title: "FR01 项目", kind: "textbook", material_ids: [mid],
  }});
  expect(made.status(), await made.text()).toBe(201);
  await page.goto(`/subjects/${encodeURIComponent(id)}?tab=materials`);
  const item = page.getByTestId("material-item").filter({hasText: "FR01 项目"}).first();
  await item.getByTestId("preview-item").click();
  const panel = page.getByTestId("document-page-preview");
  await expect(panel.getByTestId("document-page-1").first()).toBeVisible({timeout: 30_000});
  await panel.getByTestId("document-page-1").first().getByTestId("page-candidate-toggle").click();
  await expect(panel.getByTestId("document-page-1").first().getByTestId("page-candidate-detail")).toBeVisible();
  const candidateId = (await (await request.get(`${base}/materials/${mid}/document-preview?page=1&limit=1&include_candidate=true`)).json()).units[0].candidate?.candidate_id;
  expect(candidateId).toMatch(/^cand_/);
  await page.setViewportSize({width: 390, height: 844});
  await page.emulateMedia({colorScheme: "dark"});
  const first = panel.getByTestId("document-page-1").first();
  await first.getByTestId("page-candidate-edit").click();
  const draft = "Corrected physics $F=ma$";
  await first.getByTestId("page-review-textarea").fill(draft);
  const identity = (await (await request.get(`${base}/materials/${mid}/document-preview?page=2&limit=1`)).json());
  const competitor = await request.post(`${base}/materials/${mid}/pages/review`, {data: {
    request_id: randomUUID(), expected_material_revision: identity.material_revision,
    expected_source_sha256: identity.source_sha256, expected_parse_revision: identity.parse_revision,
    expected_effective_text_signature: identity.effective_text_signature, locator: {page: 2},
    action: "edit_and_confirm", blocks: [{text: "Independent human edit"}],
  }});
  expect(competitor.ok(), await competitor.text()).toBe(true);
  const conflict = page.waitForResponse(r => r.url().endsWith("/pages/review"));
  await first.getByTestId("page-review-edit-save").click();
  expect((await conflict).status()).toBe(409);
  await expect(first.getByTestId("page-review-textarea")).toHaveValue(draft);
  await first.getByRole("button", {name: /保留草稿|Keep draft/i}).click();
  await first.getByTestId("page-review-edit-save").click();
  await expect(first.getByTestId("document-page-text").locator(".katex").first()).toBeVisible();
  const saved = await (await request.get(`${base}/materials/${mid}/document-preview?limit=2`)).json();
  expect(saved.units[0].text).toBe(draft);
  expect(saved.units[1].text).toBe("Independent human edit");
  await page.screenshot({path: path.join(stage, "fr01-item-candidate.png")});
  fs.writeFileSync(path.join(stage, "fr01-item-result.json"), JSON.stringify({material_id: mid, candidate_id: candidateId}, null, 2) + "\n");
});

test("FR01 a pinned PDF can adopt a parser result for just one page", async ({page, request}) => {
  test.setTimeout(200_000);
  const subject = (await (await request.post("/api/v1/subjects", {multipart: {name: "FR01 历史", term: "2026"}})).json()).subject;
  const base = `/api/v1/subjects/${encodeURIComponent(subject.id)}`;
  const bytes = Buffer.concat([fs.readFileSync(path.join(__dirname, "fixtures", "sd04-73.pdf")), Buffer.from(randomUUID())]);
  const upload = await request.post(`${base}/materials/upload`, {multipart: {
    kind: "textbook", request_id: randomUUID(), expected_revision: (await (await request.get(base)).json()).revision,
    files: {name: "seminar.pdf", mimeType: "application/pdf", buffer: bytes},
  }});
  expect(upload.ok(), await upload.text()).toBe(true);
  const result = await upload.json();
  const mat = `${base}/materials/${result.materials[0].material_id}`;
  const wait = async (id: string) => {
    const get = async () => (await (await request.get(`${base}/jobs/${id}`)).json()).job;
    await expect.poll(async () => (await get()).status, {timeout: 120_000}).toBe("completed");
    return get();
  };
  await wait(result.job.job_id);
  const status = async () => (await request.get(`${mat}/document-status`)).json();
  const engine = (await (await request.get(`${base}/document-capabilities`)).json()).options.find((o: {option_id:string}) => o.option_id === "text_only").request;
  const before = await status();
  const parsed = await request.post(`${mat}/document-parse-jobs`, {data: {
    request_id: randomUUID(), expected_material_revision: before.material_revision,
    expected_effective_text_signature: before.effective_text_signature, engine_request: engine,
    scope: "all", pages: [], max_pages: null, force: true, allow_fallback: false, auto_repair_after_parse: false,
  }});
  expect(parsed.ok(), await parsed.text()).toBe(true);
  const revision = (await wait((await parsed.json()).job.job_id)).document.candidate_parse_revision;
  const ready = await status();
  const pinned = await request.post(`${mat}/document-parses/${revision}/adopt`, {data: {
    request_id: randomUUID(), expected_material_revision: ready.material_revision,
    expected_document_state_revision: ready.document_state_revision, expected_text_revision: ready.effective_text_revision,
    expected_effective_text_signature: ready.effective_text_signature, preserve_manual: false,
    replace_manual: false, confirm_replace_manual: false,
  }});
  expect(pinned.ok(), await pinned.text()).toBe(true);
  const get = async () => (await (await request.get(`${mat}/document-preview?limit=2&page=1&include_candidate=true`)).json());
  const original = await get();
  const edit = await request.post(`${mat}/pages/review`, {data: {
    request_id: randomUUID(), expected_material_revision: original.material_revision, expected_source_sha256: original.source_sha256,
    expected_parse_revision: revision, expected_effective_text_signature: original.effective_text_signature,
    action: "edit_and_confirm", locator:{page:1}, blocks:[{text:"My historical reading notes"}],
  }});
  expect(edit.ok(), await edit.text()).toBe(true);
  const compared = await get();
  expect(compared.units[0].candidate.source_kind).toBe("document_parse");
  await page.goto(`/subjects/${encodeURIComponent(subject.id)}?tab=materials`);
  await page.getByTestId("material-row").filter({hasText:"seminar.pdf"}).first().getByTestId("preview-material").click();
  const card = page.getByTestId("document-page-1");
  await card.getByTestId("page-candidate-toggle").click();
  const receipt = page.waitForResponse(r => r.url().endsWith("/pages/review"));
  await card.getByTestId("page-candidate-adopt").click();
  expect((await (await receipt).json()).selected_candidate_id).toBe(compared.units[0].candidate.candidate_id);
  const saved = await get();
  expect(saved.units[0].text).toBe(compared.units[0].candidate.text);
  expect(saved.units[0].candidate_summary).toBeNull();
  expect(saved.units[1].text).toBe(original.units[1].text);
  expect(saved.parse_revision).toBe(revision);
});
