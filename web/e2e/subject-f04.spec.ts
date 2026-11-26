import { expect, test } from "@playwright/test";
import { createHash, randomUUID } from "node:crypto";
import fs from "node:fs";
import path from "node:path";
import { openDocumentRecognition } from "./helpers/subject-ui";

const stage = process.env.S15_EVIDENCE_DIR!;
const bootstrap = JSON.parse(fs.readFileSync(process.env.S15_BOOTSTRAP_FILE!, "utf8"));
const sourceRoot = bootstrap.source_root as string;
const fixtureDir = path.join(__dirname, "fixtures");

function writeCache(bytes: Buffer, signature: string) {
  const sourceHash = createHash("sha256").update(bytes).digest("hex").slice(0, 16);
  const parent = path.join(sourceRoot, "data", "parse_cache", sourceHash.slice(0, 2), sourceHash);
  const directory = path.join(parent, signature);
  fs.rmSync(directory, {recursive: true, force: true});
  fs.mkdirSync(directory, {recursive: true});
  const blocks = Array.from({length: 17}, (_, index) => ({
    type: "text", text: `F04 PAGE ${index + 1} BROKEN \ufffd`, page_idx: index,
  }));
  fs.writeFileSync(path.join(directory, "f04_content_list.json"), JSON.stringify(blocks));
  fs.writeFileSync(path.join(directory, "f04.md"), blocks.map(row => row.text).join("\n\n"));
  fs.writeFileSync(path.join(directory, "manifest.json"), JSON.stringify({
    engine: "text_only", signature, source_hash: sourceHash,
    source_name: "f03-17.pdf", backend_mode: "builtin",
  }));
}

async function waitJob(request: any, base: string, kind: string, materialId: string) {
  let latest: any = null;
  await expect.poll(async () => {
    const jobs = await (await request.get(`${base}/jobs?kind=${kind}&limit=50`)).json();
    latest = jobs.items.find((job: any) =>
      job.source_set.some((source: any) => source.material_id === materialId));
    return latest?.status ?? "none";
  }, {timeout: 180_000}).toMatch(/completed|failed|cancelled|interrupted/);
  return latest;
}

test("F04 default auto repair runs one real 17-page round and explicit off suppresses it", async ({page, request}) => {
  test.setTimeout(600_000);
  const pageErrors: string[] = [];
  page.on("pageerror", error => pageErrors.push(error.message));
  const created = await request.post("/api/v1/subjects", {
    multipart: {name: "F04 自动修复", term: "2026秋", description: "F04 browser acceptance"},
  });
  expect(created.ok()).toBeTruthy();
  const subjectId = (await created.json()).subject.id as string;
  const base = `/api/v1/subjects/${encodeURIComponent(subjectId)}`;
  const capabilities = await (await request.get(`${base}/document-capabilities`)).json();
  const textOnly = capabilities.options.find((option: any) => option.option_id === "text_only");
  const bytes = fs.readFileSync(path.join(fixtureDir, "f03-17.pdf"));
  writeCache(bytes, textOnly.request.parser_signature);
  const uploaded = await request.post(`${base}/materials/upload`, {
    multipart: {
      files: {name: "f03-17.pdf", mimeType: "application/pdf", buffer: bytes},
      kind: "textbook", request_id: randomUUID(),
      expected_revision: (await (await request.get(base)).json()).revision,
    },
  });
  expect(uploaded.ok()).toBeTruthy();
  const material = (await uploaded.json()).materials[0];
  await waitJob(request, base, "retrieval_index", material.material_id);
  const status = await (await request.get(`${base}/materials/${material.material_id}/document-status`)).json();
  const parse = await request.post(`${base}/materials/${material.material_id}/document-parse-jobs`, {
    data: {
      request_id: randomUUID(),
      expected_material_revision: status.material_revision,
      expected_effective_text_signature: status.effective_text_signature,
      engine_request: textOnly.request, scope: "all", pages: [], force: false,
      allow_fallback: false, max_pages: null,
    },
  });
  expect(parse.status()).toBe(202);
  const parentSummary = await waitJob(request, base, "document_parse", material.material_id);
  expect(parentSummary.status).toBe("completed");
  const parentId = parentSummary.job_id;
  await expect.poll(async () => {
    const parent = (await (await request.get(`${base}/jobs/${parentId}`)).json()).job;
    return parent.document?.auto_repair?.status ?? "none";
  }, {timeout: 240_000, intervals: [1000, 2000, 3000]}).toMatch(
    /completed|completed_partial|skipped|not_needed|failed|interrupted|cancelled/,
  );
  const parent = (await (await request.get(`${base}/jobs/${parentId}`)).json()).job;
  const auto = parent.document.auto_repair;
  expect(auto.enabled).toBe(true);
  expect(auto.target_count).toBe(17);
  expect(auto.repair_job_id).toBeTruthy();
  expect(["completed", "completed_partial"]).toContain(auto.status);
  expect(auto.repaired_candidate_parse_revision).toMatch(/^dprev_/);
  const visualJobs = await (await request.get(`${base}/jobs?kind=document_visual&limit=50`)).json();
  const child = visualJobs.items.find((job: any) => job.job_id === auto.repair_job_id);
  expect(child).toBeTruthy();
  expect(child.document.targets.length).toBe(17);
  expect(child.document.usage.model_calls).toBe(17);

  await page.goto(`/subjects/${encodeURIComponent(subjectId)}?tab=materials`);
  const row = page.getByTestId("material-row").filter({hasText: "f03-17.pdf"}).first();
  await openDocumentRecognition(row);
  const panel = page.getByTestId("document-recognition-panel");
  await expect(panel.getByTestId("document-auto-repair")).toBeChecked();
  await expect(panel.getByTestId("document-auto-repair-status")).toBeVisible({timeout: 60_000});
  await expect(panel.getByTestId("document-auto-repair-status")).toHaveAttribute("data-state", "completed");
  await page.setViewportSize({width: 390, height: 844});
  await page.screenshot({path: path.join(stage, "f04-auto-repair-390.png")});
  await page.setViewportSize({width: 1280, height: 720});

  await panel.getByTestId("document-reparse-toggle").click();
  await panel.getByTestId("document-auto-repair").uncheck();
  await panel.getByTestId("document-policy-save").click();
  await expect.poll(async () => (await (await request.get(`${base}/document-policy`)).json()).auto_repair_after_parse)
    .toBe(false);
  const offPolicy = await (await request.get(`${base}/document-policy`)).json();
  expect(offPolicy.auto_repair_after_parse).toBe(false);
  await page.reload();
  await openDocumentRecognition(row);
  await expect(panel.getByTestId("document-auto-repair")).not.toBeChecked();
  const beforeVisual = (await (await request.get(`${base}/jobs?kind=document_visual&limit=50`)).json()).items.length;
  const status2 = await (await request.get(`${base}/materials/${material.material_id}/document-status`)).json();
  const parse2 = await request.post(`${base}/materials/${material.material_id}/document-parse-jobs`, {
    data: {
      request_id: randomUUID(),
      expected_material_revision: status2.material_revision,
      expected_effective_text_signature: status2.effective_text_signature,
      engine_request: textOnly.request, scope: "all", pages: [], force: false,
      allow_fallback: false, max_pages: null,
    },
  });
  expect(parse2.status()).toBe(202);
  const parent2 = await (await parse2.json()).job;
  await waitJob(request, base, "document_parse", material.material_id);
  const parent2Full = (await (await request.get(`${base}/jobs/${parent2.job_id}`)).json()).job;
  expect(parent2Full.document.auto_repair.enabled).toBe(false);
  expect(parent2Full.document.auto_repair.status).toBe("disabled");
  expect(parent2Full.document.auto_repair.repair_job_id).toBeNull();
  expect((await (await request.get(`${base}/jobs?kind=document_visual&limit=50`)).json()).items.length).toBe(beforeVisual);
  expect(pageErrors).toEqual([]);
  fs.writeFileSync(path.join(stage, "f04-browser-result.json"), JSON.stringify({
    auto_status: auto.status, target_count: auto.target_count,
    repair_job_id: auto.repair_job_id, repaired_candidate: auto.repaired_candidate_parse_revision,
    child_target_count: child.document.targets.length,
    child_model_calls: child.document.usage.model_calls,
    parent_budget_kind: auto.budget_ref?.kind,
    visual_jobs_before_off: beforeVisual,
    visual_jobs_after_off: (await (await request.get(`${base}/jobs?kind=document_visual&limit=50`)).json()).items.length,
    default_policy_after_off: offPolicy, page_errors: pageErrors,
  }, null, 2) + "\n");
  await page.screenshot({path: path.join(stage, "f04-auto-repair.png")});
});
