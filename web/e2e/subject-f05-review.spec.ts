import {expect, test} from "@playwright/test";
import {randomUUID} from "node:crypto";
import fs from "node:fs";
import path from "node:path";

const stage = process.env.S15_EVIDENCE_DIR!;
const terminal = /^(completed|failed|interrupted|cancelled)$/;

function findLedger(directory: string, id: string): string | undefined {
  for (const entry of fs.readdirSync(directory, {withFileTypes: true})) {
    if (!entry.isDirectory()) continue;
    const child = path.join(directory, entry.name);
    if (entry.name === "budget_ledgers" && fs.existsSync(path.join(child, `${id}.json`))) {
      return path.join(child, `${id}.json`);
    }
    const found = findLedger(child, id);
    if (found) return found;
  }
}

test("F05 unlimited repairs all 260 physical pages, retains durable usage and GET never sends", async ({request}) => {
  test.setTimeout(600_000);
  const created = await request.post("/api/v1/subjects", {multipart: {name: "F05 细胞生物学", term: "2026"}});
  expect(created.ok()).toBe(true);
  const subjectId = (await created.json()).subject.id;
  const base = `/api/v1/subjects/${encodeURIComponent(subjectId)}`;
  const waitJob = async (id: string) => {
    let job: any;
    await expect.poll(async () => {
      job = (await (await request.get(`${base}/jobs/${id}`)).json()).job;
      return job.status;
    }, {timeout: 480_000, intervals: [1000, 2000, 3000]}).toMatch(terminal);
    return job;
  };
  const wireRows = async () => (await (await request.get(`${process.env.S15_MODEL_ORIGIN}/md/requests`)).json()).requests;
  const beforeUpload = (await wireRows()).length;
  const uploaded = await request.post(`${base}/materials/upload`, {multipart: {
    files: {name: "biology-260.pdf", mimeType: "application/pdf", buffer: fs.readFileSync(path.join(__dirname, "fixtures/f05-260-unlimited.pdf"))},
    kind: "ppt", request_id: randomUUID(), auto_repair_after_parse: "false",
    expected_revision: (await (await request.get(base)).json()).revision,
  }});
  expect(uploaded.status(), await uploaded.text()).toBe(202);
  const upload = await uploaded.json();
  const initial = await waitJob(upload.job.job_id);
  expect(initial.auto_repair.status).toBe("disabled");
  expect((await wireRows()).slice(beforeUpload).filter((r: any) => r.image_parts > 0)).toHaveLength(0);
  const mid = upload.materials[0].material_id;
  const status = await (await request.get(`${base}/materials/${mid}/document-status`)).json();
  const engine = (await (await request.get(`${base}/document-capabilities`)).json()).options.find((o: any) => o.option_id === "text_only").request;
  const before = (await wireRows()).length;
  const budget = {version: 2, mode: "unlimited", max_wire_calls: null, max_input_tokens: null,
    max_output_tokens: null, max_single_output: 4096, max_concurrency: 2, deadline_at: null};
  const submitted = await request.post(`${base}/materials/${mid}/document-parse-jobs`, {data: {
    request_id: randomUUID(), expected_material_revision: status.material_revision,
    expected_effective_text_signature: status.effective_text_signature, engine_request: engine,
    scope: "all", pages: [], force: true, allow_fallback: false, max_pages: null,
    auto_repair_after_parse: true, auto_repair_budget: budget,
  }});
  expect(submitted.status(), await submitted.text()).toBe(202);
  const parentId = (await submitted.json()).job.job_id;
  const parent = await waitJob(parentId);
  const auto = parent.document.auto_repair;
  expect(auto.status, JSON.stringify(parent)).toBe("completed");
  expect(auto.target_count).toBe(260);
  expect(auto.succeeded).toBe(260);
  expect(auto.failed).toBe(0);
  expect(auto.unprocessed).toBe(0);
  const child = (await (await request.get(`${base}/jobs/${auto.repair_job_id}`)).json()).job;
  expect(child.document.budget).toEqual(budget);
  expect(child.document.target_summary.succeeded).toBe(260);
  expect(child.document.usage.model_calls).toBe(260);
  const wires = (await wireRows()).slice(before).filter((r: any) => r.visual_page);
  const expectedPages = Array.from({length: 260}, (_, i) => i + 1);
  expect(wires.map((r: any) => r.visual_page)).toEqual(expectedPages);
  const candidateBase = `${base}/materials/${mid}/document-parses/${auto.repaired_candidate_parse_revision}`;
  let cursor: string | null = null;
  const blocks: any[] = [];
  let candidate: any;
  do {
    const response = await request.get(`${candidateBase}?limit=100${cursor ? `&cursor=${encodeURIComponent(cursor)}` : ""}`);
    expect(response.status(), await response.text()).toBe(200);
    candidate = await response.json();
    blocks.push(...candidate.blocks);
    cursor = candidate.next_cursor;
  } while (cursor);
  expect(candidate.source_units.map((r: any) => r.page)).toEqual(expectedPages);
  expect(candidate.visual.targets.map((r: any) => r.page)).toEqual(expectedPages);
  expect([...new Set(blocks.map(b => b.page))].sort((a, b) => a - b)).toEqual(expectedPages);
  expect(candidate.adopted).toBe(false);

  // Audit the real segmented ledger in the isolated source; no real data reads.
  const bootstrap = JSON.parse(fs.readFileSync(process.env.S15_BOOTSTRAP_FILE!, "utf8"));
  expect(bootstrap.source_root).toContain("/tmp/selflearn-s15-");
  const ledgerPath = findLedger(path.join(bootstrap.source_root, "data"), child.job_id);
  expect(ledgerPath).toBeTruthy();
  let ledger: any;
  await expect.poll(() => {
    ledger = JSON.parse(fs.readFileSync(ledgerPath!, "utf8"));
    return ledger.status;
  }, {timeout: 15_000}).toBe("completed");
  expect(ledger.budget).toEqual(budget);
  const attempts = ledger.segment_manifest.flatMap((entry: any) => JSON.parse(fs.readFileSync(path.join(path.dirname(ledgerPath!), child.job_id, "segments", entry.name), "utf8")).attempts);
  expect(attempts).toHaveLength(260);
  expect(attempts.filter((r: any) => r.status === "succeeded")).toHaveLength(260);
  const beforeGets = (await wireRows()).length;
  for (let i = 0; i < 3; i++) {
    await request.get(`${base}/document-policy`);
    await request.get(`${base}/materials/${mid}/document-status`);
    await request.get(`${base}/jobs/${parentId}`);
    await request.get(`${candidateBase}?limit=100`);
  }
  expect((await wireRows()).length).toBe(beforeGets);
  fs.writeFileSync(path.join(stage, "f05-unlimited-260.json"), JSON.stringify({
    auto, pages: wires.map((r: any) => r.visual_page), candidate_pages: candidate.source_units.map((r: any) => r.page),
    budget: ledger.budget, ledger_status: ledger.status, ledger_attempts: attempts.length,
    ledger_segments: ledger.segment_manifest.length, actual_input_tokens: attempts.reduce((n: number, r: any) => n + r.actual_input_tokens, 0),
    actual_output_tokens: attempts.reduce((n: number, r: any) => n + r.actual_output_tokens, 0),
    read_only_gets: 12, extra_get_calls: 0, candidate_adopted: candidate.adopted,
  }, null, 2));
});
