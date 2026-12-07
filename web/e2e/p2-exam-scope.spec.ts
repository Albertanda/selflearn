import {expect, test} from "@playwright/test";
import {execFileSync} from "node:child_process";
import {randomUUID} from "node:crypto";
import fs from "node:fs";
import path from "node:path";

test("P2 exam comparison stays read-only, partial confirmation is explicit, and scope persists", async ({page, request}) => {
  test.setTimeout(300_000);
  const stage = process.env.S15_EVIDENCE_DIR!;
  const state = JSON.parse(fs.readFileSync(process.env.S15_RUN_STATE_FILE!, "utf8"));
  const pdf = path.join(stage, "p2-exam.pdf");
  if (!fs.existsSync(pdf)) {
    execFileSync(state.python, ["-c", "import pymupdf, sys; doc=pymupdf.open(); [doc.new_page() for _ in range(2)]; page=doc.new_page(); page.insert_text((72,72), 'P2 exam page'); doc.save(sys.argv[1])", pdf]);
  }
  const created = await (await request.post("/api/v1/subjects", {multipart:{name:"P2 exam scope",term:"test"}})).json();
  const sid = created.subject.id;
  const base = "/api/v1/subjects/" + encodeURIComponent(sid);
  const uploaded = await request.post(base+"/materials/upload",{multipart:{
    files:{name:"p2-exam.pdf",mimeType:"application/pdf",buffer:fs.readFileSync(pdf)},kind:"past_exam",
    request_id:randomUUID(),expected_revision:(await (await request.get(base)).json()).revision,
  }});
  expect(uploaded.status(), await uploaded.text()).toBe(202);
  const mid = (await uploaded.json()).materials[0].material_id;
  await expect.poll(async () => {
    const jobs = (await (await request.get(base+"/jobs?kind=document_prepare&limit=20")).json()).items;
    return jobs.find((job: any) => job.source_set.some((s: any) => s.material_id === mid))?.status;
  }, {timeout:120_000}).toMatch(/completed|failed/);
  execFileSync(state.python, ["-c", [
    "from pathlib import Path", "import hashlib, json, sys",
    "from deeptutor.subjects import document_recognition, document_visual, exam_rows, material_page_evidence, material_reader, store",
    "root, sid, mid = Path(sys.argv[1]).resolve(), sys.argv[2], sys.argv[3]",
    "assert Path.cwd().resolve() == root / 'src' and store.subject_dir(sid).resolve().is_relative_to(root)",
    "_, record, _ = material_reader.get_material(sid, mid)",
    "source = document_recognition._verify_source(sid, record)",
    "pixels, _, _ = document_visual._pdf_page_png(source, page=3, bbox=None)",
    "raw=json.dumps({'rows':[{'question':'4','role':'working','script':'handwriting','text':'centered at origin','bbox':[.55,.72,.82,.78]},{'question':'','role':'answer','script':'handwriting','text':'Paraboloid','bbox':[.35,.40,.55,.46]}]})",
    "exam_rows.record_reply(sid,source_sha256=record['sha256'],page=3,raw=raw,image_sha256=hashlib.sha256(pixels).hexdigest(),model_identity='local-test')",
    "material_page_evidence._store(sid, record, 3, ['Parabola'], {'kind':'local_layout','model':'local-test','receipt':'test-layout','scope':'page'}, geometry=[{'block_index':0,'text':'Parabola','bbox':[.30,.35,.60,.50],'label':'display_formula'}])",
  ].join("\n"),state.run_root,sid,mid],{cwd:state.source_root,env:{...process.env,PYTHONPATH:path.dirname(state.python_guard.sitecustomize)+":"+state.source_root,S13_ENDPOINT_REGISTRY:state.python_guard.registry}});

  const errors: string[] = [];
  page.on("pageerror", e => errors.push(e.message));
  await page.goto("/subjects/"+encodeURIComponent(sid)+"?tab=materials");
  await page.getByTestId("material-row").filter({hasText:"p2-exam.pdf"}).first().getByTestId("preview-material").click();
  const panel=page.getByTestId("material-text-preview");
  if (!(await panel.getByTestId("document-page-3").isVisible())) await panel.getByTestId("open-document-preview").click();
  const unit=panel.getByTestId("document-page-3");
  const toggle=unit.locator("summary").filter({hasText:/review printed|按题核对/i});
  await toggle.click();
  await expect(unit.getByTestId("exam-comparison")).toBeVisible();
  const conflict = unit.locator('[data-testid^="exam-conflict-"]').first();
  await expect(conflict).toContainText(/parabola/i);
  const beforeComparison = (await (await request.get(base + "/materials/" + mid + "/document-preview",
    {params: {page: 3, limit: 1}})).json()).units[0];
  await conflict.getByText(/Compare readings and original|对照文字和原图/).click();
  await expect(conflict.getByRole("paragraph").filter({hasText: /^Paraboloid$/})).toBeVisible();
  await expect(conflict.getByRole("paragraph").filter({hasText: /^Parabola$/})).toBeVisible();
  const originalUrl = await conflict.getByRole("link", {name: /Open full original page|打开原件整页/}).getAttribute("href");
  expect(originalUrl).toMatch(/pages\/3\/exam-rows\/.+context=true/);
  expect((await request.get(originalUrl!)).status()).toBe(200);
  await conflict.screenshot({path: path.join(stage, "p2-exam-comparison.png")});
  const afterComparison = (await (await request.get(base + "/materials/" + mid + "/document-preview",
    {params: {page: 3, limit: 1}})).json()).units[0];
  expect(afterComparison.exam_decisions).toEqual(beforeComparison.exam_decisions);
  expect(afterComparison.review_revision).toEqual(beforeComparison.review_revision);
  await expect(unit.locator('[data-testid^="exam-layout-"]')).toBeVisible();
  // Opening/expanding readings is read-only.
  await unit.locator('[data-testid^="exam-layout-"] summary').first().click();
  await expect(unit.locator('[data-testid^="exam-layout-"]')).toBeVisible();

  const answerRow = unit.locator('[data-exam-row-id]').filter({hasText:"Paraboloid"});
  await answerRow.getByRole("button",{name:/Adopt row|采用本行/}).click();
  await expect(unit.getByText(/本行已采用|Adopted row/)).toBeVisible();
  const workingRow = unit.locator('[data-exam-row-id]').filter({hasText:"centered at origin"});
  await workingRow.getByRole("button", {name:/Mark as irrelevant|标记为无关/}).click();
  await expect(workingRow.getByText(/Excluded|已排除/)).toBeVisible();
  await expect(workingRow.getByRole("button", {name:/Adopt row|采用本行/})).toBeDisabled();
  await workingRow.getByRole("button", {name:/Restore for review|恢复待核/}).click();
  await expect(workingRow.getByRole("button", {name:/Adopt row|采用本行/})).toBeEnabled();
  const normal = page.waitForResponse(r=>r.url().includes("/pages/review") && r.request().method()==="POST");
  await unit.getByTestId("page-review-confirm").click();
  expect((await normal).status()).toBe(409);
  await expect(unit.getByTestId("page-review-partial-confirm")).toBeVisible();
  await unit.getByTestId("page-review-partial-confirm").focus();
  expect(await page.evaluate(() => document.activeElement?.tagName)).toBe("BUTTON");
  const partial = page.waitForResponse(r=>r.url().includes("/pages/review") && r.request().method()==="POST");
  await unit.getByTestId("page-review-partial-confirm").click();
  expect((await partial).status()).toBe(200);
  await expect(unit.getByTestId("page-review-scope")).toContainText(/Partial|部分/);
  await expect(unit.getByTestId("page-review-pending")).toContainText(/手写行待核对|Handwritten row needs review/);
  await page.screenshot({path:path.join(stage,"p2-exam-desktop.png"), fullPage:false});
  await page.setViewportSize({width:390,height:850});
  await unit.screenshot({path:path.join(stage,"p2-exam-390.png")});
  await page.reload();
  await page.getByTestId("material-row").filter({hasText:"p2-exam.pdf"}).first().getByTestId("preview-material").click();
  if (!(await unit.isVisible())) await panel.getByTestId("open-document-preview").click();
  await expect(unit.getByTestId("page-review-scope")).toContainText(/Partial|部分/);
  await page.goto("/subjects/" + encodeURIComponent(sid) + "?tab=study");
  const pending = page.getByTestId("study-exam-pending");
  await expect(pending).toBeVisible();
  await pending.locator("summary").click();
  await expect(pending).toContainText(/暂不能作为标准答案|before relying on them as answers/);
  const originalPendingPage = pending.getByRole("link").first();
  await expect(originalPendingPage).toHaveAttribute("href", /[?]expected_source_sha256=[a-f0-9]{64}#page=3$/);
  expect(errors).toEqual([]);
});
