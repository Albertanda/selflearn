import {test,expect} from "@playwright/test";
import fs from "node:fs";
import path from "node:path";
import {openMaterialPreview,closeMaterialPreview} from "./helpers/subject-ui";

// Optional real-source acceptance. Copy the coordinator's isolated, migrated
// snapshot into the loopback harness. Never start recognition or a migration.
test("read four restored chapter drafts through the normal preview",async({page,request})=>{
  test.setTimeout(240_000);
  const source=process.env.COURSEWARE_REPLAY_HOME;
  test.skip(!source,"Requires an isolated recovered fixture");
  const input=fs.realpathSync(source!);
  expect(input).toMatch(/^\/tmp\/selflearn-readability-[^/]+$/);
  const runtime=fs.realpathSync(process.env.S15_SOURCE_ROOT!);
  expect(runtime).toMatch(/^\/tmp\/selflearn-s15-[^/]+\/src$/);
  const stage=process.env.S15_EVIDENCE_DIR!;
  const sid="测试5",workspace="data/user/workspace";
  for(const relative of [workspace+"/subjects/"+sid,workspace+"/courseware_readings","data/parse_cache"]){
    fs.cpSync(path.join(input,relative),path.join(runtime,relative),{recursive:true});
  }
  const ix=workspace+"/subjects/index.json";
  const old=fs.existsSync(path.join(runtime,ix))?JSON.parse(fs.readFileSync(path.join(runtime,ix),"utf8")):[];
  const subject=JSON.parse(fs.readFileSync(path.join(input,ix),"utf8")).find((s:{id:string})=>s.id===sid);
  fs.writeFileSync(path.join(runtime,ix),JSON.stringify([...old.filter((s:{id:string})=>s.id!==sid),subject]));
  const reqs:string[]=[],errors:string[]=[];
  page.on("request",r=>{if(r.url().includes("/materials/"))reqs.push(new URL(r.url()).pathname);});
  page.on("pageerror",e=>errors.push(e.message));
  const meta=JSON.parse(fs.readFileSync(path.join(stage,"run_state.json"),"utf8"));
  const modelCalls=()=>fs.readFileSync(meta.logs.model,"utf8").split("\n").filter(line=>line&&JSON.parse(line).method==="POST").length;
  const calls=modelCalls();
  await page.goto("/settings/appearance");
  await page.getByRole("button",{name:"中文",exact:true}).first().click();
  await page.goto("/subjects/"+encodeURIComponent(sid)+"?tab=materials");
  const results=[];
  for(const [chapter,total] of [73,22,82,117].entries()){
    const filename="1_chapter_"+(chapter+1)+".pptx";
    const row=page.getByTestId("material-row").filter({hasText:filename}).first();
    const initial=reqs.length,start=Date.now();
    const response=page.waitForResponse(r=>r.url().includes("/courseware-draft/summary?")&&r.status()===200);
    await openMaterialPreview(row);
    const draft=page.getByTestId("courseware-draft");
    await expect(draft.getByTestId("courseware-page-10")).toBeVisible();
    const latency=Date.now()-start;
    const wire=await (await response).body();
    const summary=JSON.parse(wire.toString());
    expect(summary.total_pages).toBe(total);
    expect(summary.initial_window.pages).toHaveLength(10);
    expect(reqs.slice(initial).filter(u=>/text-preview|document-preview|\/details$|\/receipt$/.test(u))).toEqual([]);
    expect(await draft.getByText("courseware-page-figures-v1",{exact:false}).count()).toBe(0);
    await expect(draft.locator(":scope > article")).toHaveCount(10);
    await page.setViewportSize({width:1280,height:850});
    await draft.scrollIntoViewIfNeeded();
    await page.screenshot({path:path.join(stage,"chapter-"+(chapter+1)+"-desktop.png")});
    await page.setViewportSize({width:390,height:850});
    const sizes=await draft.evaluate(e=>({client:e.clientWidth,scroll:e.scrollWidth}));
    expect(sizes.scroll).toBeLessThanOrEqual(sizes.client+1);
    await page.screenshot({path:path.join(stage,"chapter-"+(chapter+1)+"-390.png")});
    await draft.getByRole("button",{name:"下一组",exact:true}).first().click();
    await expect(draft.getByTestId("courseware-page-11")).toBeVisible();
    const base=(await response).url().split("/summary?")[0];
    const full=await request.get(base);
    expect(full.ok()).toBe(true);
    results.push({filename,initial_preview_ms:latency,initial_bytes:wire.length,full_bytes:(await full.body()).length,
      pages:total,first_batch:10,layout:sizes,requests:reqs.slice(initial).map(u=>u.split("/").pop())});
    await closeMaterialPreview(page);
    await page.setViewportSize({width:1280,height:850});
  }
  expect(modelCalls()).toBe(calls);
  expect(errors).toEqual([]);
  fs.writeFileSync(path.join(stage,"preview-metrics.json"),JSON.stringify({chapters:results,model_calls:0,page_errors:errors},null,2));
});
