import {expect, test} from "@playwright/test";
import {execFileSync} from "node:child_process";
import {randomUUID} from "node:crypto";
import fs from "node:fs";
import path from "node:path";
import {openMaterialPreview} from "./helpers/subject-ui";

test("review an ordinary textbook figure, save and revoke one qualified reading", async ({page,request})=>{
  test.setTimeout(210000);
  const stage=process.env.S15_EVIDENCE_DIR!;
  const runtime=fs.realpathSync(process.env.S15_SOURCE_ROOT!);
  expect(runtime).toMatch(/^\/tmp\/selflearn-s15-[\w-]+\/src$/);
  const run=JSON.parse(fs.readFileSync(path.join(stage,"run_state.json"),"utf8"));
  const python=(source:string,args:string[]=[])=>execFileSync(run.python,["-c",source,...args],
    {cwd:runtime,env:{NODE_ENV:"test",PATH:"/usr/bin:/bin",HOME:runtime,DEEPTUTOR_HOME:runtime,PYTHONPATH:runtime}});
  const file=python("import pymupdf, sys\nd=pymupdf.open();p=d.new_page();p.insert_text((30,32),'Figure 1. A to B');p.draw_rect((40,65,200,155));p.draw_line((50,70),(195,148));sys.stdout.buffer.write(d.tobytes())");
  const create=await request.post("/api/v1/subjects",{multipart:{name:"教材图解核对",term:"2026",description:"Synthetic textbook diagram"}});
  expect(create.ok()).toBeTruthy();
  const sid=(await create.json()).subject.id, base="/api/v1/subjects/"+encodeURIComponent(sid);
  const rev=(await (await request.get(base)).json()).revision;
  const up=await request.post(base+"/materials/upload",{multipart:{files:{name:"textbook-figure.pdf",mimeType:"application/pdf",buffer:file},kind:"textbook",auto_repair_after_parse:"false",expected_revision:rev,request_id:randomUUID()}});
  expect(up.ok()).toBeTruthy();const mid=(await up.json()).materials[0].material_id;
  const endpoint=base+"/materials/"+mid+"/teaching-figures";
  await expect.poll(async()=>(await (await request.get(endpoint)).json()).inventory_complete,{timeout:70000}).toBe(true);
  // Seed only the deterministic model reply. Discovery, pixels, decisions, storage and UI are real.
  python([
    "import sys", "from deeptutor.subjects import teaching_figure_review as r",
    "sid,mid=sys.argv[1:];rec=r.current(sid,mid);fig=r.details(sid,mid)['figures'][0];fid=fig['figure_id']",
    "claim={'claim_id':'browser-test','text':'A connects to B.','status':'needs_review','uncertainty':['Direction is unmarked.'],'evidence':[{'figure_id':fid,'source_sha256':rec['sha256'],'basis':'source region','tool':'fixture'}]}",
    "r._merge(sid,rec,results={fid:{'claims':[claim],'status':'reviewable'}})",
  ].join("\n"),[sid,mid]);
  const errors:string[]=[];page.on("pageerror",err=>errors.push(err.message));
  await page.goto("/settings/appearance");await page.getByRole("button",{name:"中文",exact:true}).first().click();
  await page.goto("/subjects/"+encodeURIComponent(sid)+"?tab=materials");
  await openMaterialPreview(page.getByTestId("material-row").filter({hasText:"textbook-figure.pdf"}).first());
  const panel=page.locator("details").filter({has:page.locator("summary").filter({hasText:/^教学图解/})}).last();
  await panel.locator("summary").first().click();
  await panel.getByRole("combobox").selectOption({index:1});
  for(const width of [1280,390]){
    await page.setViewportSize({width,height:840});
    await expect(panel.getByRole("button",{name:"核图后采用"})).toBeEnabled();
    await panel.getByText("Direction is unmarked.").scrollIntoViewIfNeeded();
    await page.screenshot({path:path.join(stage,"teaching-figure-"+width+".png")});
    expect(await panel.evaluate(el=>el.scrollWidth<=el.clientWidth+1)).toBe(true);
  }
  await panel.getByRole("button",{name:"核图后采用"}).click();
  expect((await (await request.get(endpoint)).json()).accepted).toHaveLength(0);
  await panel.getByRole("button",{name:/保存本次选择/}).click();
  await expect(panel.getByRole("button",{name:"撤销采用"})).toBeVisible();
  expect((await (await request.get(endpoint)).json()).accepted[0].uncertainty).toContain("Direction is unmarked.");
  await panel.getByRole("button",{name:"撤销采用"}).click();
  await panel.getByRole("button",{name:/保存本次选择/}).click();
  await expect.poll(async()=>(await (await request.get(endpoint)).json()).accepted.length).toBe(0);
  expect(errors).toEqual([]);
});
