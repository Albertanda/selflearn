import {expect, test} from "@playwright/test";
import {execFileSync} from "node:child_process";
import {randomUUID} from "node:crypto";
import fs from "node:fs";
import path from "node:path";

test("a handwritten row can be viewed with context, reassigned, edited, refreshed and undone", async ({page, request}) => {
  test.setTimeout(240_000);
  const stage = process.env.S15_EVIDENCE_DIR!;
  const state = JSON.parse(fs.readFileSync(process.env.S15_RUN_STATE_FILE!, "utf8"));
  const files = path.join(stage, "exam-source.pdf");
  if (!fs.existsSync(files)) {
    execFileSync(state.python, ["-c", "import pymupdf, sys; doc=pymupdf.open(); doc.new_page(); doc.new_page(); page=doc.new_page(); page.insert_text((142,625), '4. x^2 + y^2 = 5/4'); doc.save(sys.argv[1])", files]);
  }
  const created = await (await request.post("/api/v1/subjects", {multipart:{name:"Exam row review",term:"test"}})).json();
  const sid = created.subject.id;
  const base = "/api/v1/subjects/" + encodeURIComponent(sid);
  const uploaded = await request.post(base+"/materials/upload",{multipart:{
    files:{name:"worksheet.pdf",mimeType:"application/pdf",buffer:fs.readFileSync(files)},kind:"past_exam",
    request_id:randomUUID(),expected_revision:(await (await request.get(base)).json()).revision,
  }});
  expect(uploaded.status(), await uploaded.text()).toBe(202);
  const mid = (await uploaded.json()).materials[0].material_id;
  await expect.poll(async () => {
    const jobs = (await (await request.get(base+"/jobs?kind=document_prepare&limit=20")).json()).items;
    return jobs.find((job: any) => job.source_set.some((s: any) => s.material_id === mid))?.status;
  }, {timeout:120_000}).toMatch(/completed|failed/);
  // Test-only worker receipt. This enters via the same storage function as an actual successful vision call.
  execFileSync(state.python, ["-c", [
    "from pathlib import Path", "import hashlib, json, sys",
    "from deeptutor.subjects import document_recognition, document_visual, exam_rows, material_reader, store",
    "root, sid, mid = Path(sys.argv[1]).resolve(), sys.argv[2], sys.argv[3]",
    "assert Path.cwd().resolve() == root / 'src' and store.subject_dir(sid).resolve().is_relative_to(root)",
    "_, record, _ = material_reader.get_material(sid, mid)",
    "source = document_recognition._verify_source(sid, record)",
    "pixels, _, _ = document_visual._pdf_page_png(source, page=3, bbox=None)",
    "raw=json.dumps({'rows':[{'question':'4','role':'working','script':'handwriting','text':'x² + y² = 5/2','bbox':[.24,.77,.54,.83]}]})",
    "exam_rows.record_reply(sid,source_sha256=record['sha256'],page=3,raw=raw,image_sha256=hashlib.sha256(pixels).hexdigest(),model_identity='local-test')",
  ].join("\n"),state.run_root,sid,mid],{cwd:state.source_root,env:{...process.env,PYTHONPATH:path.dirname(state.python_guard.sitecustomize)+":"+state.source_root,S13_ENDPOINT_REGISTRY:state.python_guard.registry}});
  const errors: string[] = [];
  page.on("pageerror", e => errors.push(e.message));
  await page.goto("/subjects/"+encodeURIComponent(sid)+"?tab=materials");
  await page.getByTestId("material-row").filter({hasText:"worksheet.pdf"}).first().getByTestId("preview-material").click();
  const panel=page.getByTestId("material-text-preview");
  if (!(await panel.getByTestId("document-page-3").isVisible())) {
    await panel.getByTestId("open-document-preview").click();
  }
  const unit=panel.getByTestId("document-page-3");
  const toggle=unit.locator("summary").filter({hasText:/review printed|按题核对/i});
  await toggle.click();
  await unit.getByRole("button",{name:/Inspect source|核对原图/}).click();
  const original=unit.getByRole("img",{name:/source question|题目原图/i});
  await expect.poll(()=>original.evaluate(e=>(e as HTMLImageElement).naturalWidth)).toBeGreaterThan(0);
  await unit.getByLabel(/Show full page|查看整页上下文/).check();
  await expect(original).toHaveAttribute("src",/context=true/);
  await unit.getByRole("button",{name:/Edit row|校正本行/}).click();
  await unit.getByLabel(/Corrected text|校正文字/).fill("x² + y² = 5/4");
  await unit.getByLabel(/Row role|行类型/).selectOption("answer");
  const saved=page.waitForResponse(r=>r.url().includes("/pages/review") && r.request().method()==="POST");
  await unit.getByRole("button",{name:/Save row|保存本行/}).click();
  expect((await saved).status()).toBe(200);
  const rowPanel = toggle.locator("..");
  await expect(rowPanel).toContainText("5/4");
  await expect(rowPanel.getByText(/本行已采用|Adopted row/)).toBeVisible();
  await page.setViewportSize({width:390,height:850});
  await unit.screenshot({path:path.join(stage,"exam-row-390.png")});
  await page.reload();
  await page.getByTestId("material-row").filter({hasText:"worksheet.pdf"}).first().getByTestId("preview-material").click();
  if (!(await unit.isVisible())) await panel.getByTestId("open-document-preview").click();
  await toggle.click();
  const undone=page.waitForResponse(r=>r.url().includes("/pages/review") && r.request().method()==="POST");
  await unit.getByRole("button",{name:/Undo row|撤销本行/}).click();
  expect((await undone).status()).toBe(200);
  await expect(unit.getByRole("button",{name:/Undo row|撤销本行/})).toHaveCount(0);
  expect(errors).toEqual([]);
});
