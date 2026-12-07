import { expect, test } from "@playwright/test";
import type { Page } from "@playwright/test";
import { execFileSync } from "node:child_process";
import { createHash, randomUUID } from "node:crypto";
import fs from "node:fs";
import path from "node:path";

const repo = path.resolve(__dirname, "../..");

function prepare(sample: string) {
  const state = JSON.parse(fs.readFileSync(process.env.S15_RUN_STATE_FILE!, "utf8"));
  const output = execFileSync(state.python, [
    path.join(__dirname, "fixtures/p0-browser-seed.py"),
    state.run_root,
    path.join(repo, ".phase1-evidence"),
    sample,
  ], {
    cwd: state.source_root, encoding: "utf8", timeout: 105_000,
    env: {
      ...process.env,
      AUTH_ENABLED: "false",
      DEEPTUTOR_HOME: state.source_root,
      PYTHONPATH: [path.dirname(state.python_guard.sitecustomize), state.source_root, repo].join(":"),
      S13_ENDPOINT_REGISTRY: state.python_guard.registry,
    },
  });
  const result = output.split("\n").find(line => line.startsWith("P0_BROWSER_RESULT="));
  if (!result) throw new Error("Missing P0 browser fixture result");
  return JSON.parse(result.slice("P0_BROWSER_RESULT=".length)) as {subject: string; material: string; filename: string};
}

async function openPreview(page: Page, sample: ReturnType<typeof prepare>) {
  await page.goto("/subjects/" + encodeURIComponent(sample.subject) + "?tab=materials");
  await page.getByTestId("material-row").filter({hasText: sample.filename})
    .getByTestId("preview-material").click();
  const preview = page.getByTestId("material-text-preview");
  await expect(preview).toBeVisible();
  return preview;
}

const modes = [{name: "desktop", width: 1280, height: 800}, {name: "390", width: 390, height: 850}];
test("P0-A restored paragraphs are in the ordinary PDF preview", async ({page, request}) => {
  test.setTimeout(190_000);
  const errors: string[] = [];
  page.on("pageerror", error => errors.push(error.message));
  for (const [id, pages] of [
    ["en_textbook", [{n: 5, terms: [/two stages/i, /(?:fi|ﬁ)rst stage has\s+m outcomes/i, /second stage has\s+n outcomes/i, /mn outcomes/]}]],
    ["en_report", [{n: 6, terms: [/laminar\s+approximations is 6\.77%/i]}, {n: 7, terms: [/laminar approximations on average by 17\.13%/i, /turbulent values on average by 7\.39%/i]}]],
  ] as const) {
    const sample = prepare(id);
    const base = "/api/v1/subjects/" + encodeURIComponent(sample.subject) + "/materials/" + sample.material;
    for (const {n, terms} of pages) {
      const response = await request.get(base + "/document-preview", {params: {page: n, limit: 1}});
      expect(response.ok()).toBeTruthy();
      const [unit] = (await response.json()).units;
      expect(unit.page).toBe(n);
      for (const term of terms) expect(unit.text).toMatch(term);
      expect(unit.current_blocks.length).toBeGreaterThan(0);
      expect(unit.auto_quality.reason).toBeTruthy();
    }
    for (const mode of modes) {
      await page.setViewportSize(mode);
      const preview = await openPreview(page, sample);
      const entry = preview.getByTestId("open-document-preview");
      if (await entry.isVisible()) await entry.click();
      for (const {n, terms} of pages) {
        const unit = preview.getByTestId("document-page-" + n);
        const paragraph = unit.getByTestId("document-page-text");
        for (const term of terms) await expect(paragraph).toContainText(term);
        const passage = paragraph.getByText(terms[0]).first();
        await passage.scrollIntoViewIfNeeded();
        await expect(passage).toBeInViewport();
        await page.screenshot({path: path.join(process.env.S15_EVIDENCE_DIR!, [id, n, mode.name].join("-") + ".png")});
      }
    }
  }
  expect(errors).toEqual([]);
});

test("P0-B formula rows can be edited and undone before textbook confirmation", async ({page, request}) => {
  test.setTimeout(190_000);
  const errors: string[] = [];
  page.on("pageerror", error => errors.push(error.message));
  const sample = prepare("cn_textbook");
  const base = "/api/v1/subjects/" + encodeURIComponent(sample.subject) + "/materials/" + sample.material;
  const pre = await (await request.get(base + "/text-preview")).json();
  expect(pre.formal_published).toBe(false);
  const formula = pre.textbook_confirmation.formula_reviews.find((row: any) => row.page === 176);
  expect(formula.line_count).toBe(8);
  expect(formula.jump_count).toBe(7);
  for (const mode of modes) {
    await page.setViewportSize(mode);
    const preview = await openPreview(page, sample);
    const review = preview.getByTestId("formula-review-176");
    await expect(review).toBeVisible();
    await expect(preview.getByTestId("edit-material-text")).toHaveCount(0);
    await review.locator("summary").click();
    const original = review.getByTestId("formula-review-original");
    await expect(original).toHaveAttribute("href", /expected_source_sha256=[a-f0-9]{64}#page=176$/);
    const originalResponse = await request.get((await original.getAttribute("href"))!.split("#")[0], {
      headers: {Range: "bytes=0-7"},
    });
    expect([200, 206]).toContain(originalResponse.status());
    expect((await originalResponse.body()).subarray(0, 5).toString()).toBe("%PDF-");
    const rows = review.locator('[data-testid^="formula-line-"]');
    await expect(rows).toHaveCount(8);
    const target = rows.filter({hasText: /3\/10\s+340≤x<342/});
    await expect(target).toBeVisible();
    const targetId = (await target.getAttribute("data-testid"))!.replace(/^formula-line-/, "");
    await target.scrollIntoViewIfNeeded();
    await expect(target).toBeInViewport();
    await page.screenshot({path: path.join(process.env.S15_EVIDENCE_DIR!, "formula-176-" + mode.name + ".png")});
    const waitForDecision = () => page.waitForResponse(response =>
      response.url().includes("/formula-review") && response.request().method() === "POST");
    await target.getByRole("button", {name: /^(编辑|Edit)$/}).click();
    const editor = target.locator("textarea");
    await expect(editor).toBeVisible();
    const edited = formula.lines.find((row: any) => row.line_id === targetId).render_text + " \\quad";
    await editor.fill(edited);
    let saved = waitForDecision();
    await target.getByRole("button", {name: /^(保存行|Save row)$/}).click();
    let response = await saved;
    expect(response.ok()).toBeTruthy();
    expect((await response.json()).page.lines.some((row: any) =>
      row.line_id === targetId && row.decision === "replace")).toBeTruthy();
    const element = review.getByTestId("formula-line-" + targetId);
    await expect(element).toContainText(edited);
    await expect(element).toContainText(/已编辑|Edited/);
    saved = waitForDecision();
    await element.getByRole("button", {name: /^(还原|Undo edit)$/}).click();
    response = await saved;
    expect(response.ok()).toBeTruthy();
    await expect(element).not.toContainText(/已编辑|Edited/);
    expect((await (await request.get(base + "/text-preview")).json()).formal_published).toBe(false);
  }
  const panel = page.getByTestId("material-text-preview");
  const partial = panel.getByLabel(/Confirm available pages with source warnings|部分确认，保留原文差异提示/);
  if (await partial.isVisible()) await partial.check();
  const confirmed = page.waitForResponse(response =>
    response.url().includes("/confirm-textbook") && response.request().method() === "POST");
  await panel.getByRole("button", {name: /Confirm textbook text|确认教材正文/}).click();
  const publication = await confirmed;
  expect(publication.ok(), await publication.text()).toBeTruthy();
  const after = await (await request.get(base + "/text-preview")).json();
  expect(after.formal_published).toBe(true);
  const jobs = await (await request.get("/api/v1/subjects/" + encodeURIComponent(sample.subject) + "/jobs?limit=100")).json();
  expect(jobs.items.filter((job: any) => ["retrieval_index", "study_index"].includes(job.kind))).toEqual([]);
  expect(errors).toEqual([]);
});

test("P1 local PDF repairs and printed exam drafts are readable in ordinary preview", async ({page, request}) => {
  test.setTimeout(240_000);
  const errors: string[] = [];
  page.on("pageerror", error => errors.push(error.message));
  function compact(value: string) {
    return value.normalize("NFKC").replace(/\s+/g, "").replace(/[−–]/g, "-");
  }
  const samples = [
    {id: "p1_fractions", pages: [
      {n: 6, terms: [/Ace/i, /1\/13/, /1\/60/]},
      {n: 7, terms: [/rowofchairs/i, /1\/5/, /3\/10/, /1\/10/]},
    ]},
    {id: "p1_steel", pages: [
      {n: 2, terms: [/\(a\).{0,12}0\.1s-1/i, /\(b\).{0,12}0\.2s-1/i]},
      {n: 3, terms: [/1050°C.{0,20}0\.1s-1/i]},
      {n: 4, terms: [/211\.43kJ\/mol/i, /430kJ\/mol/i]},
    ]},
    {id: "p1_exam", pages: [
      {n: 2, terms: [/\(1,1,-1\)/, /y=-2/]},
      {n: 3, terms: [/\(2,ln2,-1\)/i, /linetangent/i, /2x\+4y\+z=5/]},
    ]},
  ];
  for (const {id, pages} of samples) {
    const sample = prepare(id);
    const exam = id === "p1_exam";
    for (const mode of modes) {
      await page.setViewportSize(mode);
      const preview = await openPreview(page, sample);
      for (const {n, terms} of pages) {
        const unit = preview.getByTestId("document-page-" + n);
        const text = unit.getByTestId(exam ? "document-printed-draft" : "document-page-text");
        const normal = async () => compact(await text.innerText());
        for (const term of terms) await expect.poll(normal).toMatch(term);
        if (exam) {
          if (n === 2) expect(await normal()).not.toMatch(/Paraboloid|Parabola/i);
          await expect(unit.getByTestId("document-page-text")).toHaveCount(0);
        }
        await text.scrollIntoViewIfNeeded();
        await expect(text).toBeInViewport();
        await page.screenshot({path: path.join(process.env.S15_EVIDENCE_DIR!, [id, n, mode.name].join("-") + ".png")});
      }
    }
    const base = "/api/v1/subjects/" + encodeURIComponent(sample.subject);
    const jobs = await (await request.get(base + "/jobs?limit=100")).json();
    expect(jobs.items.filter((job: any) => ["retrieval_index", "study_index"].includes(job.kind))).toEqual([]);
  }
  expect(errors).toEqual([]);
});

test("a current exam citation highlights its row and opens its original page", async ({page, request}) => {
  test.setTimeout(180_000);
  const sample = prepare("p1_exam");
  const subject = "/api/v1/subjects/" + encodeURIComponent(sample.subject);
  const base = subject + "/materials/" + sample.material;
  const doc = await (await request.get(base + "/document-preview", {params: {page: 3, limit: 1}})).json();
  const unit = doc.units[0];
  const approved = unit.printed_draft.questions.flatMap((item: any) => item.rows);
  const candidate = unit.exam_rows.find((row: any) => approved.some((item: any) => item.row_id === row.id)
    && /Find parametric equations for the line tangent/.test(row.text));
  expect(candidate).toBeTruthy();
  const adopted = await request.post(base + "/pages/review", {data: {
    action: "adopt_exam_row", candidate_id: candidate.id, request_id: randomUUID(),
    locator: {page: 3}, expected_material_revision: doc.material_revision,
    expected_source_sha256: doc.source_sha256, expected_parse_revision: doc.parse_revision,
    expected_effective_text_signature: doc.effective_text_signature,
    expected_page_review_revision: unit.review_revision,
  }});
  expect(adopted.ok(), await adopted.text()).toBeTruthy();
  const preview = await (await request.get(base + "/text-preview")).json();
  expect(preview.formal_published).toBe(true);
  const block = preview.blocks.find((item: any) => /Find parametric equations for the line tangent/.test(item.text));
  expect(block).toBeTruthy();
  const source = {
    material_id: sample.material, material_revision: preview.material_revision, text_revision: preview.text_revision,
    source_sha256: doc.source_sha256, block_id: block.id, locator: {kind: "page", page: 3}, quote: block.text,
    content_hash: createHash("sha256").update(block.text).digest("hex"),
  };
  // The backend search/index replay covers exact current exam locators. Substitute
  // the search result here so the UI test focuses on real preview and original-page endpoints.
  await page.route("**" + subject + "/learning/query", route => route.fulfill({
    json: {schema_version: 1, total: 1, next_cursor: null, query_result: {
      generation_id: "studyrev_browser_fixture", degraded_reasons: [], coverage: null, intent: "unknown",
      usage: {wire_calls: 0, input_tokens: 0, output_tokens: 0, reused_units: 0},
      results: [{result_id: "citation", entity_ref: {kind: "material", id: sample.material}, matched_by: ["keyword"],
        quality: {risk: "pass", review_state: "accepted", validity: "current"}, completeness: "complete",
        content_parts: [{id: block.id, kind: "code", text: block.text, source_refs: [source], completeness: "complete"}],
        citations: [source], source_revision: preview.text_revision}]}},
  }));
  await page.goto("/subjects/" + encodeURIComponent(sample.subject) + "?tab=study");
  await page.getByTestId("subject-search-input").fill("Find parametric equations for the line tangent");
  await page.getByTestId("subject-search-submit").click();
  await page.getByTestId("subject-search-source").first().click();
  const dialog = page.getByTestId("subject-search-source-dialog");
  const highlighted = dialog.locator('[data-cited="true"]');
  await expect(highlighted).toHaveAttribute("data-block-id", block.id);
  await expect(highlighted).toContainText("Find parametric equations for the line tangent");
  const openedPage = page.waitForResponse(response => {
    const target = new URL(response.url());
    return target.pathname.endsWith(base + "/document-preview") && target.searchParams.get("page") === "3";
  });
  await dialog.getByTestId("open-document-preview").click();
  const response = await openedPage;
  expect(response.ok()).toBeTruthy();
  const reviewed = (await response.json()).units[0];
  expect(reviewed.page).toBe(3);
  const rendered = dialog.getByTestId("document-page-3");
  await expect(rendered).toBeVisible();
  await expect(dialog.getByTestId("document-page-1")).toHaveCount(0);
  await rendered.getByTestId("page-original-toggle").click();
  await expect(rendered.getByTestId("page-original-frame")).toHaveAttribute("src", /#page=3$/);
  await page.screenshot({path: path.join(process.env.S15_EVIDENCE_DIR!, "exam-citation-page3.png")});
});
