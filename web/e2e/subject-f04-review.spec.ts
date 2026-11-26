import {expect, test} from "@playwright/test";
import {createHash, randomUUID} from "node:crypto";
import fs from "node:fs";
import path from "node:path";
import {openDocumentRecognition} from "./helpers/subject-ui";

const stage = process.env.S15_EVIDENCE_DIR!;

test("F04 real legacy upload repairs every file before parent completion; off makes no vision calls", async ({page, request}) => {
  test.setTimeout(300_000);
  const created = await (await request.post("/api/v1/subjects", {multipart: {name: "F04 实际上传", term: "2026"}})).json();
  const id = created.subject.id;
  const base = `/api/v1/subjects/${encodeURIComponent(id)}`;
  await page.goto(`/subjects/${encodeURIComponent(id)}?tab=materials`);
  const before = (await (await request.get(`${process.env.S15_MODEL_ORIGIN}/md/requests`)).json()).requests.length;
  const files = [1, 2].map(n => ({name: `f04-unicode-${n}.pdf`, bytes: fs.readFileSync(path.join(__dirname, `fixtures/f04-unicode-${n}.pdf`)).toString("base64")}));
  const revision = (await (await request.get(base)).json()).revision;
  const uploaded = await page.evaluate(async ({base, files, revision, requestId}) => {
    const form = new FormData();
    form.append("kind", "textbook"); form.append("expected_revision", revision); form.append("request_id", requestId);
    for (const file of files) {
      const bytes = Uint8Array.from(atob(file.bytes), ch => ch.charCodeAt(0));
      form.append("files", new Blob([bytes], {type: "application/pdf"}), file.name);
    }
    const response = await fetch(`${base}/materials/upload`, {method: "POST", body: form});
    return {status: response.status, body: await response.json()};
  }, {base, files, revision, requestId: randomUUID()});
  expect(uploaded.status, JSON.stringify(uploaded.body)).toBe(202);
  const jobId = uploaded.body.job.job_id;
  let parent: any;
  await expect.poll(async () => {
    parent = (await (await request.get(`${base}/jobs/${jobId}`)).json()).job;
    return parent.status;
  }, {timeout: 150_000}).toMatch(/^(completed|failed|interrupted|cancelled)$/);
  expect(parent.auto_repair.status, JSON.stringify(parent)).toBe("completed");
  expect(parent.auto_repair.target_count).toBe(2);
  expect(parent.auto_repair.succeeded).toBe(2);
  expect(parent.auto_repair.child_jobs).toHaveLength(2);
  await expect.poll(async () => {
    parent = (await (await request.get(`${base}/jobs/${jobId}`)).json()).job;
    return parent.budget?.status ?? "missing";
  }, {timeout: 15_000}).not.toMatch(/^(missing|active)$/);
  expect(parent.budget.wire_calls).toBe(2);
  const wires = (await (await request.get(`${process.env.S15_MODEL_ORIGIN}/md/requests`)).json()).requests.slice(before);
  const ocr = wires.filter((row: any) => row.image_parts > 0);
  expect(ocr).toHaveLength(2);
  const previews = await Promise.all(uploaded.body.materials.map(async (m: any) => {
    const response = await request.get(`${base}/materials/${m.material_id}/text-preview?limit=100`);
    expect(response.status(), await response.text()).toBe(200);
    const preview = await response.json();
    expect(preview.blocks.some((b: any) => b.text.includes("PDE-FIX-OCR-Q1"))).toBe(true);
    expect(preview.quality).toBe("needs_review");
    return {material_id: m.material_id, quality: preview.quality};
  }));
  const policy = await (await request.get(`${base}/document-policy`)).json();
  expect((await request.put(`${base}/document-policy`, {data: {request_id: randomUUID(), expected_revision: policy.revision, auto_repair_after_parse: false}})).ok()).toBe(true);
  const beforeOff = (await (await request.get(`${process.env.S15_MODEL_ORIGIN}/md/requests`)).json()).requests.length;
  const disabled = await request.post(`${base}/materials/upload`, {multipart: {
    kind: "textbook", expected_revision: (await (await request.get(base)).json()).revision, request_id: randomUUID(),
    files: {name: "disabled.pdf", mimeType: "application/pdf", buffer: Buffer.concat([Buffer.from(files[0].bytes, "base64"), Buffer.from("\n% separate disabled source\n")])},
  }});
  expect(disabled.status(), await disabled.text()).toBe(202);
  const offId = (await disabled.json()).job.job_id;
  let off: any;
  await expect.poll(async () => {
    off = (await (await request.get(`${base}/jobs/${offId}`)).json()).job;
    return off.status;
  }, {timeout: 120_000}).toMatch(/^(completed|failed|interrupted|cancelled)$/);
  expect(off.auto_repair.status).toBe("disabled");
  const offWires = (await (await request.get(`${process.env.S15_MODEL_ORIGIN}/md/requests`)).json()).requests.slice(beforeOff);
  expect(offWires.filter((r: any) => r.image_parts > 0)).toHaveLength(0);
  fs.writeFileSync(path.join(stage, "f04-real-legacy-upload.json"), JSON.stringify({auto_repair: parent.auto_repair, budget: parent.budget, ocr_calls: ocr.length, previews, disabled_status: off.auto_repair.status, disabled_calls: 0}, null, 2));
});

test("F04 UI finite automatic budget pauses and explicit parent retry keeps successful pages", async ({page, request}) => {
  test.setTimeout(360_000);
  const errors: string[] = [];
  page.on("pageerror", e => errors.push(e.message));
  const subject = await (await request.post("/api/v1/subjects", {multipart: {name: "F04 预算继续", term: "2026"}})).json();
  const base = `/api/v1/subjects/${encodeURIComponent(subject.subject.id)}`;
  const waitJob = async (id: string) => {
    let job: any;
    await expect.poll(async () => {
      job = (await (await request.get(`${base}/jobs/${id}`)).json()).job;
      return job.status;
    }, {timeout: 150_000}).toMatch(/^(completed|failed|interrupted|cancelled)$/);
    return job;
  };
  const bytes = fs.readFileSync(path.join(__dirname, "fixtures/f03-17.pdf"));
  const upload = await request.post(`${base}/materials/upload`, {multipart: {
    files: {name: "budget-17.pdf", mimeType: "application/pdf", buffer: bytes}, kind: "ppt",
    request_id: randomUUID(), expected_revision: (await (await request.get(base)).json()).revision,
  }});
  expect(upload.status(), await upload.text()).toBe(202);
  const uploaded = await upload.json();
  await waitJob(uploaded.job.job_id);
  const mid = uploaded.materials[0].material_id;
  const engine = (await (await request.get(`${base}/document-capabilities`)).json()).options.find((o: any) => o.option_id === "text_only").request;
  // Seed only parser IR. Every following UI request, worker and model call is real.
  const bootstrap = JSON.parse(fs.readFileSync(process.env.S15_BOOTSTRAP_FILE!, "utf8"));
  const hash = createHash("sha256").update(bytes).digest("hex").slice(0, 16);
  const cache = path.join(bootstrap.source_root, "data/parse_cache", hash.slice(0, 2), hash, engine.parser_signature);
  fs.mkdirSync(cache, {recursive: true});
  const blocks = Array.from({length: 17}, (_, i) => ({type: "text", page_idx: i, text: `BROKEN PAGE ${i + 1} ${"�".repeat(30)}`}));
  fs.writeFileSync(path.join(cache, "f04_review_content_list.json"), JSON.stringify(blocks));
  fs.writeFileSync(path.join(cache, "f04_review.md"), blocks.map(b => b.text).join("\n"));
  fs.writeFileSync(path.join(cache, "manifest.json"), JSON.stringify({engine: "text_only", signature: engine.parser_signature, source_hash: hash, source_name: "budget-17.pdf", backend_mode: "builtin"}));
  const before = (await (await request.get(`${process.env.S15_MODEL_ORIGIN}/md/requests`)).json()).requests.length;
  await page.goto(`/subjects/${encodeURIComponent(subject.subject.id)}?tab=materials`);
  await openDocumentRecognition(page.getByTestId("material-row").filter({hasText: "budget-17.pdf"}).first());
  const panel = page.getByTestId("document-recognition-panel");
  await panel.getByTestId("document-reparse-toggle").click();
  await expect(panel.getByTestId("document-auto-repair")).toBeChecked();
  await panel.getByTestId("document-force").uncheck();
  await panel.getByTestId("document-auto-budget").locator("summary").click();
  await expect(panel.getByTestId("auto-repair-calls")).toHaveValue("");
  await expect(panel.getByTestId("auto-repair-output")).toBeDisabled();
  await panel.getByTestId("auto-repair-unlimited").check();
  await panel.getByTestId("auto-repair-unlimited").uncheck();
  await expect(panel.getByTestId("auto-repair-calls")).toHaveValue("");
  await expect(panel.getByTestId("document-auto-budget-reset")).toBeDisabled();
  await panel.getByTestId("auto-repair-calls").fill("2");
  const submitted = page.waitForResponse(r => r.request().method() === "POST" && r.url().endsWith("/document-parse-jobs"));
  await panel.getByTestId("document-create-job").click();
  const response = await submitted;
  expect(response.status(), await response.text()).toBe(202);
  expect(response.request().postDataJSON().auto_repair_budget.max_wire_calls).toBe(2);
  const paused = await waitJob((await response.json()).job.job_id);
  expect(paused.document.auto_repair.status).toBe("completed_partial");
  expect(paused.document.auto_repair.succeeded).toBe(2);
  expect(paused.document.auto_repair.unprocessed).toBe(15);
  await expect(panel.getByTestId("document-auto-repair-status")).toHaveAttribute("data-state", "completed_partial", {timeout: 15_000});
  await expect(panel.getByTestId("document-job-budget")).toContainText(/2 calls|Call cap 2|上限 2/i);
  await panel.getByTestId("auto-repair-calls").fill("20");
  const retryResponse = page.waitForResponse(r => r.request().method() === "POST" && r.url().endsWith(`/jobs/${paused.job_id}/retry`));
  await panel.getByTestId("document-job-retry").click();
  const retried = await retryResponse;
  expect(retried.status(), await retried.text()).toBe(202);
  const final = await waitJob((await retried.json()).job.job_id);
  expect(final.document.auto_repair.status).toBe("completed");
  expect(final.document.auto_repair.succeeded).toBe(17);
  const candidate = await request.get(`${base}/materials/${mid}/document-parses/${final.document.auto_repair.repaired_candidate_parse_revision}?limit=100`);
  expect(candidate.status(), await candidate.text()).toBe(200);
  expect((await candidate.json()).visual.targets).toHaveLength(17);
  const wires = (await (await request.get(`${process.env.S15_MODEL_ORIGIN}/md/requests`)).json()).requests.slice(before).filter((r: any) => r.visual_page);
  expect(wires.map((r: any) => r.visual_page)).toEqual(Array.from({length: 17}, (_, i) => i + 1));
  await expect(panel.getByTestId("document-auto-repair-status")).toHaveAttribute("data-state", "completed", {timeout: 15_000});
  await expect(panel.getByTestId("document-job-retry")).toHaveCount(0);
  expect(errors).toEqual([]);
  fs.writeFileSync(path.join(stage, "f04-ui-budget-resume.json"), JSON.stringify({paused: paused.document.auto_repair, final: final.document.auto_repair, pages: wires.map((r: any) => r.visual_page), errors}, null, 2));
});
