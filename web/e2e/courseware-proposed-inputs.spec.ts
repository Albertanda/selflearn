import { expect, test } from "@playwright/test";
import { execFileSync } from "node:child_process";
import { createHash } from "node:crypto";
import fs from "node:fs";
import path from "node:path";
import { openMaterialPreview, closeMaterialPreview } from "./helpers/subject-ui";

test("preview exact proposed pixels and bind an existing-reading comparison PDF", async ({page,request})=>{
  test.setTimeout(240_000);
  const stage=process.env.S15_EVIDENCE_DIR!;
  const state=JSON.parse(fs.readFileSync(path.join(stage,"run_state.json"),"utf8"));
  const subject=await request.post("/api/v1/subjects",{multipart:{name:"课件核对浏览器样例",term:"2026"}});
  expect(subject.status()).toBeLessThan(300);
  const sid=(await subject.json()).subject.id;
  const base="/api/v1/subjects/"+encodeURIComponent(sid);
  const fixture=path.join(__dirname,"fixtures","courseware-proposed-inputs.py");
  const localCalls=()=>fs.readFileSync(state.logs.model,"utf8").split("\n").filter(Boolean)
    .map((v:string)=>JSON.parse(v)).filter(v=>v.method==="POST").length;
  const initialCalls=localCalls();
  execFileSync(state.python,[fixture,sid,stage],{cwd:state.source_root,
    env:{...process.env, DEEPTUTOR_HOME:state.source_root, AUTH_ENABLED:"false",PYTHONDONTWRITEBYTECODE:"1",
      HOME:path.join(state.run_root,"home"), XDG_CACHE_HOME:path.join(state.run_root,"home",".cache")}});
  const {grid,reference}=JSON.parse(fs.readFileSync(path.join(stage,"materials.json"),"utf8"));
  const hosts=new Set(Object.values(state.origins).map(v=>new URL(String(v)).host));
  const errors:string[]=[],offOrigin:string[]=[],writes:string[]=[];
  page.on("pageerror",e=>errors.push(e.message));
  await page.route("**/*",r=>{
    const u=new URL(r.request().url());
    if (["data:","blob:"].includes(u.protocol)||hosts.has(u.host))return r.continue();
    offOrigin.push(u.host);return r.abort();
  });
  page.on("request",r=>{const u=new URL(r.url());if(r.method()!=="GET" && u.pathname.includes("courseware"))writes.push(r.method()+" "+u.pathname)});
  await page.goto("/settings/appearance");
  await page.getByRole("button",{name:"中文",exact:true}).first().click();
  await page.goto("/subjects/"+encodeURIComponent(sid)+"?tab=materials");
  const workbench=page.getByTestId("materials-workbench");
  const upgrade=workbench.locator("details").filter({has:page.locator("summary").filter({hasText:"课件升级与继续识别"})}).first();
  const upgradeHead=upgrade.locator(":scope > summary");
  await upgradeHead.click();
  await upgrade.getByRole("button",{name:"检查已有结果与待处理页"}).click();
  // A scan is asynchronous and a previous subject can already have a frozen plan.
  await expect.poll(async () => {
    const {plan} = await (await request.get(base+"/courseware-upgrade")).json();
    return plan?.materials?.some((m:{material_id:string}) => m.material_id === grid) ?? false;
  }, {timeout:45_000}).toBe(true);
  const plan=(await (await request.get(base+"/courseware-upgrade")).json()).plan;
  const item=plan.materials.find((m:{material_id:string})=>m.material_id===grid);
  expect(item.focus_targets).toHaveLength(1);
  const target=item.focus_targets[0];expect(target.question).toBe("cell_grid");
  const group=upgrade.locator("summary").filter({hasText:"Cycle.pdf"});await group.click();
  const crop=upgrade.locator("details").filter({has:page.locator(":scope > summary").filter({hasText:"查看待发送裁图"})}).last();
  const cropHead=crop.locator(":scope > summary");
  const dims: {viewport: number; name: string; width: number; scroll: number; pageWidth: number; pageScroll: number}[] = [];
  const bindingHistory: {width:number; referencePages:number}[] = [];
  const takeDimensions=async(width:number,element: typeof crop,name:string)=>{
    const d=await element.evaluate(el=>({width:el.clientWidth,scroll:el.scrollWidth,
      pageWidth:document.documentElement.clientWidth,pageScroll:document.documentElement.scrollWidth}));
    expect(d.scroll).toBeLessThanOrEqual(d.width+1);expect(d.pageScroll).toBeLessThanOrEqual(d.pageWidth+1);
    dims.push({viewport:width,name,...d});
  };
  for (const width of [1280,390]) {
    await page.setViewportSize({width,height:850});
    await cropHead.focus();
    const returned = page.waitForResponse(r=>new URL(r.url()).pathname.endsWith("/planned-image"));
    await cropHead.press("Enter");
    const response=await returned;
    expect(response.status()).toBe(200);
    const q=new URL(response.url()).searchParams;
    expect(q.get("digest")).toBe(plan.digest);expect(q.get("material_id")).toBe(grid);
    expect(q.get("page")).toBe(String(target.page));expect(q.get("image_sha256")).toBe(target.image_sha256);
    expect(createHash("sha256").update(await response.body()).digest("hex")).toBe(target.image_sha256);
    const img=crop.getByRole("img",{name:/色块和时间轴/});await expect(img).toBeVisible();
    await expect.poll(()=>img.evaluate(el=>(el as HTMLImageElement).naturalWidth)).toBeGreaterThan(10);
    await takeDimensions(width,crop,"proposed-crop");
    await crop.screenshot({path:path.join(stage,"crop-"+width+".png")});
    await cropHead.press("Enter");await expect(img).toHaveCount(0);
  }
  expect(writes.filter(v=>!v.endsWith("/courseware-upgrade/scan"))).toEqual([]);
  expect(localCalls()).toBe(initialCalls);
  await upgradeHead.click();
  const row=page.getByTestId("material-row").filter({hasText:"Source.pptx"}).first();
  const url=base+"/materials/"+reference+"/courseware-draft";
  const before=await (await request.get(url)).json();
  for (const width of [1280,390]) {
    await page.setViewportSize({width,height:850});
    await openMaterialPreview(row);
    const draft=page.getByTestId("courseware-draft");
    const choice=draft.locator("details").filter({has:page.locator(":scope > summary").filter({hasText:/原软件导出的 PDF/})}).first();
    await choice.locator(":scope > summary").click();
    const compare=choice.getByRole("button",{name:"用此 PDF 核对已有识别"});
    await expect(compare).toBeDisabled();
    await choice.locator("input[type=file]").setInputFiles(path.join(stage,"comparison.pdf"));
    await expect(compare).toBeDisabled();
    await choice.getByRole("checkbox",{name:/核对页数/}).check();
    await expect(compare).toBeEnabled();
    const sent=page.waitForResponse(r=>r.request().method()==="POST" && new URL(r.url()).pathname.endsWith("/comparison-reference"));
    await compare.focus();await compare.press("Enter");
    const res=await sent;expect(res.status()).toBe(200);
    await expect(choice).toContainText("已绑定对照 PDF，可核实的对应页 1/1");
    await expect(choice.getByRole("button",{name:"解除对照"})).toBeVisible();
    const bound=await (await request.get(url)).json();
    expect(bound.pages[0].text).toBe(before.pages[0].text);expect(bound.published_revision).toBe(before.published_revision);
    await takeDimensions(width,choice,"comparison-binding");
    await choice.screenshot({path:path.join(stage,"binding-"+width+".png")});
    await closeMaterialPreview(page);await openMaterialPreview(row);
    await choice.locator(":scope > summary").click();
    await expect(choice).toContainText("已绑定对照 PDF，可核实的对应页 1/1");
    const del=page.waitForResponse(r=>r.request().method()==="DELETE" && new URL(r.url()).pathname.endsWith("/comparison-reference"));
    await choice.getByRole("button",{name:"解除对照"}).click();expect((await del).status()).toBe(200);
    await expect(choice.getByRole("button",{name:"解除对照"})).toHaveCount(0);
    bindingHistory.push({width,referencePages:bound.comparison_reference.verified_pages});
    await closeMaterialPreview(page);
  }
  expect(writes.filter(v=>v.endsWith("/layout-reference")||v.endsWith("/approve"))).toEqual([]);
  expect(errors).toEqual([]);expect(offOrigin).toEqual([]);
  const status=await (await request.get(base+"/courseware-upgrade")).json();
  expect(status.run?.status).toBeFalsy();expect(localCalls()).toBe(initialCalls);
  fs.writeFileSync(path.join(stage,"interactions.json"),JSON.stringify({model_calls:localCalls()-initialCalls,fixture:"local generated slide and vector grid",crop_sha256:target.image_sha256,errors,offOrigin,writes,dims,bindingHistory},null,2));
});
