import {expect, test} from "@playwright/test";
import {execFileSync} from "node:child_process";
import {randomUUID} from "node:crypto";
import fs from "node:fs";
import path from "node:path";

test("a material exposes page evidence and preserves unresolved scope after using supported passages", async ({page,request}) => {
  test.setTimeout(240_000);
  const stage=process.env.S15_EVIDENCE_DIR!;
  const manifest=path.join(stage,"page-input.json");
  const input = fs.existsSync(manifest) ? JSON.parse(fs.readFileSync(manifest,"utf8")) : null;
  const pdf=input?.pdf ?? path.join(__dirname,"fixtures","sd04-73.pdf");
  const created=await (await request.post("/api/v1/subjects",{multipart:{name:"Recovered page review",term:"test"}})).json();
  const base="/api/v1/subjects/"+encodeURIComponent(created.subject.id);
  const revision=(await (await request.get(base)).json()).revision;
  const uploaded=await request.post(base+"/materials/upload",{multipart:{
    files:{name:"exam-paper.pdf",mimeType:"application/pdf",buffer:fs.readFileSync(pdf)},
    kind:"past_exam",expected_revision:revision,request_id:randomUUID()}});
  expect(uploaded.status()).toBe(202);
  const mid=(await uploaded.json()).materials[0].material_id;
  await expect.poll(async()=>{
    const jobs=(await (await request.get(base+"/jobs?kind=document_prepare&limit=20")).json()).items;
    return jobs.find((j:any)=>j.source_set.some((s:any)=>s.material_id===mid))?.status;
  },{timeout:120_000}).toMatch(/completed|failed/);
  const state=JSON.parse(fs.readFileSync(process.env.S15_RUN_STATE_FILE!,"utf8"));
  const seed=[
    "from pathlib import Path","import hashlib,json,sys","from deeptutor.subjects import material_page_evidence as ev, material_reader,store",
    "root,sid,mid,spec=Path(sys.argv[1]).resolve(),sys.argv[2],sys.argv[3],Path(sys.argv[4])",
    "assert Path.cwd().resolve()==root/'src' and store.subject_dir(sid).resolve().is_relative_to(root)",
    "rec=material_reader.get_material(sid,mid)[1]",
    "if spec.exists():",
    " m=json.loads(spec.read_text()); ev.import_layout(sid,rec,raw=m['raw'],upload=m['pdf'],upload_sha256=rec['sha256'],first=1,pages=[3])",
    " receipt=Path(m['receipt']);ev.import_visual(sid,rec,receipt,receipt_sha256=hashlib.sha256(receipt.read_bytes()).hexdigest())",
    "else:",
    " ev._store(sid,rec,3,['The document has a labelled source reading.'],{'kind':'layout','model':'local fixture','receipt':'fixture-layout'})",
    " ev._store(sid,rec,3,['The document has a labelled source reading.'],{'kind':'page_image','model':'local fixture','receipt':'fixture-image'})",
  ].join("\n");
  execFileSync(state.python,["-c",seed,state.run_root,created.subject.id,mid,manifest],{cwd:state.source_root,
    env:{...process.env,PYTHONPATH:path.dirname(state.python_guard.sitecustomize)+":"+state.source_root,S13_ENDPOINT_REGISTRY:state.python_guard.registry}});
  const errors:string[]=[];
  page.on("pageerror",e=>errors.push(e.message));
  await page.goto(base.replace("/api/v1","")+"?tab=materials");
  await page.getByTestId("material-row").filter({hasText:"exam-paper.pdf"}).first().getByTestId("preview-material").click();
  const panel=page.getByTestId("material-text-preview");
  const unit=panel.getByTestId("document-page-3");
  if (!(await unit.isVisible())) await panel.getByTestId("open-document-preview").click();
  const evidence=unit.getByTestId("recovered-readings");
  await expect(evidence.locator("summary")).toHaveCount(2);
  await evidence.locator("summary").first().click();
  const adopt=evidence.getByRole("button",{name:/Use these additions only|仅采用这些补全片段/});
  const replacement=evidence.getByRole("button",{name:/Use this version for this page|采用此页正文/}).first();
  const action=input ? adopt : replacement;
  await action.scrollIntoViewIfNeeded();
  const scrollPos=Object.fromEntries(await action.evaluate(el=>[["x",el.getBoundingClientRect().x],["y",el.getBoundingClientRect().y]]));
  await expect.poll(async()=>Math.round((await action.boundingBox())!.x)).toBe(Math.round(scrollPos.x));
  await page.screenshot({path:path.join(stage,"page-recovery-desktop.png")});
  await page.setViewportSize({width:390,height:850});
  await action.scrollIntoViewIfNeeded();
  await expect(action).toBeInViewport();
  await page.screenshot({path:path.join(stage,"page-recovery-390.png")});
  const saved=page.waitForResponse(r=>r.url().includes("/pages/review") && r.request().method()==="POST");
  await action.click();
  expect((await saved).status()).toBe(200);
  const undo=unit.getByRole("button",{name:/Undo page adoption|撤销本页采用/});
  await expect(undo).toBeVisible();
  const undone=page.waitForResponse(r=>r.url().includes("/pages/review") && r.request().method()==="POST");
  await undo.click();
  expect((await undone).status()).toBe(200);
  await expect(undo).toHaveCount(0);
  expect(errors).toEqual([]);
});

