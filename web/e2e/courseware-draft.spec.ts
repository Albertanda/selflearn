import { test, expect } from "@playwright/test";
import { randomUUID } from "node:crypto";
import { execFileSync } from "node:child_process";
import fs from "node:fs";
import path from "node:path";
import { openMaterialPreview, closeMaterialPreview } from "./helpers/subject-ui";

// The phase1 harness runs the real frontend and backend against a disposable
// source tree and loopback-only model. Use a synthetic vector figure as input.
test("inspect a courseware draft and upgrade plan without implicitly authorizing them", async ({page,request}) => {
  test.setTimeout(240_000);
  const stage = process.env.S15_EVIDENCE_DIR!;
  const state = JSON.parse(fs.readFileSync(path.join(stage,"run_state.json"), "utf8"));
  const fixture = execFileSync(state.python, ["-c", [
    "import pymupdf,sys", "doc=pymupdf.open()", "p=doc.new_page(width=400,height=315)",
    "p.insert_text((30,32),'Observation, source A. Boundary x=0, t>0.')",
    "p.draw_line((60,200),(260,200))", "p.draw_line((60,200),(60,80))",
    "p.draw_line((60,200),(220,80))", "p.insert_text((210,73),'A')",
    "sys.stdout.buffer.write(doc.tobytes())",
  ].join("\n")]);
  const outbound: string[] = [], errors:string[] = [];
  const allowed = new Set(Object.values(state.origins).map(o=>new URL(String(o)).host));
  await page.route("**/*", route=>{
    const u=new URL(route.request().url());
    if (u.protocol==="blob:"||u.protocol==="data:"||allowed.has(u.host)) return route.continue();
    outbound.push(u.origin);
    return route.abort();
  });
  page.on("pageerror",e=>errors.push(e.message));
  const created=await request.post("/api/v1/subjects",{multipart:{name:"课件草稿综合浏览器验收",term:"2026",description:"synthetic chart"}});
  expect(created.ok()).toBeTruthy();
  const sid=(await created.json()).subject.id;
  const base="/api/v1/subjects/"+encodeURIComponent(sid);
  const catalog=await (await request.get(base)).json();
  const upload=await request.post(base+"/materials/upload",{multipart:{files:{name:"review-chart.pdf",mimeType:"application/pdf",buffer:fixture},kind:"ppt",request_id:randomUUID(),expected_revision:catalog.revision}});
  expect(upload.ok()).toBeTruthy();
  const mat=(await upload.json()).materials[0];
  const draftUrl=base+"/materials/"+mat.material_id+"/courseware-draft";
  await expect.poll(async()=>{
    const res=await request.get(draftUrl); if(!res.ok())return false;
    const j=await res.json();return j.available&&j.pages?.[0]?.figures?.length>0;
  },{timeout:90_000}).toBe(true);
  await page.goto("/settings/appearance");
  await page.getByRole("button",{name:"中文",exact:true}).first().click();
  await page.goto("/subjects/"+encodeURIComponent(sid));
  const workbench=page.getByTestId("materials-workbench");
  await expect(workbench).toBeVisible({timeout:60_000});
  const row=page.getByTestId("material-row").filter({hasText:"review-chart.pdf"}).first();
  const previewRequests:string[] = [];
  page.on("request",req=>{if(req.url().includes("/materials/"+mat.material_id+"/"))previewRequests.push(req.url())});
  let releaseSummary!:()=>void;
  const held=new Promise<void>(r=>{releaseSummary=r;});
  await page.route("**/courseware-draft/summary**",async route=>{await held;await route.continue().catch(()=>{});});
  await openMaterialPreview(row);
  await expect(page.getByText("正在读取草稿摘要…")).toBeVisible();
  expect(previewRequests.some(u=>/document-preview|text-preview/.test(u))).toBe(false);
  const modal=page.getByTestId("material-text-preview");
  const originals=modal.getByRole("button",{name:"完整原件页",exact:true});
  await originals.click();
  await expect(modal.getByTestId("document-page-preview")).toBeVisible();
  releaseSummary();
  await expect(modal.getByTestId("courseware-draft")).toHaveCount(0);
  await modal.getByRole("button",{name:"课件草稿",exact:true}).click();
  await expect(modal.getByTestId("courseware-page-1")).toBeVisible();
  expect(previewRequests.filter(u=>new URL(u).pathname.endsWith("courseware-draft"))).toHaveLength(0);
  expect(previewRequests.filter(u=>u.includes("/details?"))).toHaveLength(0);
  await modal.getByRole("button",{name:"核对详情与其他读法"}).first().click();
  await expect.poll(()=>previewRequests.filter(u=>u.includes("/details?")).length).toBe(1);
  const draft=page.getByTestId("courseware-draft");
  await expect(draft).toBeVisible();
  await expect(draft).not.toContainText("figure_needs_review");
  await expect(draft).not.toContainText("figure_review");
  const orig=draft.getByRole("button",{name:"放大原页",exact:true});
  await orig.click();
  await expect(draft.getByRole("img",{name:"整页原图"})).toBeVisible();
  const metrics=[];
  for(const width of [1280,390]){
    await page.setViewportSize({width,height:850});
    await draft.locator("article").first().scrollIntoViewIfNeeded();
    await page.screenshot({path:path.join(stage,"draft-"+width+".png")});
    const dims=await draft.evaluate(el=>({inner:el.clientWidth,scroll:el.scrollWidth,screen:document.documentElement.clientWidth,body:document.documentElement.scrollWidth}));
    expect(dims.scroll).toBeLessThanOrEqual(dims.inner+1);
    expect(dims.body).toBeLessThanOrEqual(dims.screen+1);
    metrics.push({width,...dims});
  }
  const manual = "Observation, source A. Boundary x=0, t>0.";
  await draft.getByRole("button",{name:"修改本页正文",exact:true}).click();
  await draft.getByRole("textbox",{name:"修改内容",exact:true}).fill(manual);
  await draft.getByRole("button",{name:"保存核对结果",exact:true}).click();
  await expect.poll(async()=> (await (await request.get(draftUrl)).json()).pages[0].text).toBe(manual);
  const uncertain=draft.getByRole("checkbox",{name:"这页仍不确定"});
  await uncertain.click();
  await expect(uncertain).toBeChecked();
  await expect.poll(async()=> (await (await request.get(draftUrl)).json()).pages[0].issues).toContain("human_uncertain");
  const confirm=draft.getByRole("button",{name:"确认整份正文",exact:true});
  await expect(confirm).toBeDisabled();
  await draft.getByRole("checkbox",{name:"部分确认并保留以上疑点"}).check();
  await confirm.click();
  await expect(draft.getByRole("status").filter({hasText:"部分确认"})).toContainText("部分确认",{timeout:20_000});
  await closeMaterialPreview(page);
  const upgrade=workbench.locator("details").filter({has:page.locator("summary").filter({hasText:"课件升级与继续识别"})}).first();
  await upgrade.locator("summary").first().click();
  await expect(upgrade.getByRole("button",{name:/检查|扫描|重新/}).first()).toBeVisible();
  const localCalls=()=>fs.readFileSync(state.logs.model,"utf8").trim().split("\n")
    .map(line=>JSON.parse(line)).filter(line=>line.method==="POST").length;
  const beforeScan=localCalls();
  await upgrade.getByRole("button",{name:/检查已有结果/}).click();
  await expect.poll(async()=>Boolean((await (await request.get(base+"/courseware-upgrade")).json()).plan?.digest),{timeout:60_000}).toBe(true);
  expect(localCalls()).toBe(beforeScan);
  await page.screenshot({path:path.join(stage,"upgrade-390.png")});
  const st=await (await request.get(base+"/courseware-upgrade")).json();
  expect(st.run?.status).toBeFalsy();
  // Exercise a multi-window document, a late original-page response, and more than
  // forty differences without launching another recognition job.
  const revision="a".repeat(64);
  const all=Array.from({length:13},(_,i)=>({page:i+1,text:"Test passage "+(i+1),selected:"ocr",issues:i%2?["symbol_conflict"]:[],notices:[],reading_regions:[]}));
  function windowData(offset:number,pending:boolean) {
    return {revision,offset,pages:(pending?all.filter(p=>p.issues.length):all).slice(offset,offset+10)};
  }
  await page.route("**/courseware-draft/summary**",route=>route.fulfill({json:{
    available:true,revision,total_pages:13,pending_count:6,pages:all.map(p=>({page:p.page,pending:Boolean(p.issues.length)})),
    gap_pages:[],critical_pages:[2,4,6,8,10,12],layout_pages:[1],initial_window:windowData(0,false),
  }}));
  await page.route("**/courseware-draft/window?**",route=>{
    const q=new URL(route.request().url()).searchParams;
    return route.fulfill({json:windowData(Number(q.get("offset")),q.get("pending_only")==="true")});
  });
  await page.route("**/pages/12/details?**",route=>route.fulfill({json:{
    page:12,revision,selected:"ocr",coverage_regions:[],candidates:{ocr:{text:"Test passage 12",method:"page_ocr"}},figures:[],figure_edits:{},
    differences:Array.from({length:47},(_,i)=>({code:"native_formula_conflict",quoted_text:"quote-"+(i+1),transcript_text:"alternate-"+(i+1),bbox:[0.1,0.2,0.8,0.6]})),
  }}));
  await openMaterialPreview(row);
  await expect(draft.locator("article")).toHaveCount(10);
  await draft.getByRole("button",{name:"下一组",exact:true}).first().click();
  await expect(draft.locator("article")).toHaveCount(3);
  await draft.getByTestId("courseware-page-12").getByRole("button",{name:"核对详情与其他读法"}).click();
  await draft.getByText("原始候选的关键差异 · 47",{exact:true}).click();
  await expect(draft.getByText("quote-47",{exact:true})).toBeVisible();
  await draft.getByRole("checkbox",{name:"只看待核对页"}).check();
  await expect(draft.locator("article")).toHaveCount(6);
  await expect(draft.getByTestId("courseware-page-1")).toHaveCount(0);
  await closeMaterialPreview(page);
  expect(errors).toEqual([]);expect(outbound).toEqual([]);
  fs.writeFileSync(path.join(stage,"courseware-browser.json"),JSON.stringify({metrics,errors,outbound,confirmed:mat.material_id,upgrade_authorizations:0},null,2));
});
