import {test,expect} from "@playwright/test";
import fs from "node:fs";
import path from "node:path";
import {openMaterialPreview,closeMaterialPreview} from "./helpers/subject-ui";

// Real frozen fixture, real FastAPI, no generation or publication.
test("renders same-page derivations and keeps the original reference accessible",async({page})=>{
  test.setTimeout(280_000);
  const frozen=process.env.COURSEWARE_DERIVATION_BEFORE, corrected=process.env.COURSEWARE_DERIVATION_AFTER;
  test.skip(!frozen || !corrected,"Requires isolated pre/post-upgrade snapshots");
  const input=fs.realpathSync(frozen!), upgrade=fs.realpathSync(corrected!);
  for(const dir of [input,upgrade]) expect(dir).toMatch(/^\/tmp\/selflearn-figure-compare-[^/]+\/pde$/);
  const runtime=fs.realpathSync(process.env.S15_SOURCE_ROOT!);
  expect(runtime).toMatch(/^\/tmp\/selflearn-s15-[^/]+\/src$/);
  const stage=process.env.S15_EVIDENCE_DIR!, sid="测试5", workspace="data/user/workspace", subj=workspace+"/subjects/"+sid;
  for(const relative of [subj,"data/parse_cache","data/user/settings/document_parsing.json"]){
    fs.mkdirSync(path.dirname(path.join(runtime,relative)),{recursive:true});
    fs.cpSync(path.join(input,relative),path.join(runtime,relative),{recursive:true});
  }
  const ix=workspace+"/subjects/index.json";
  const old=fs.existsSync(path.join(runtime,ix))?JSON.parse(fs.readFileSync(path.join(runtime,ix),"utf8")):[];
  const subject=JSON.parse(fs.readFileSync(path.join(input,ix),"utf8")).find((s:{id:string})=>s.id===sid);
  fs.writeFileSync(path.join(runtime,ix),JSON.stringify([...old.filter((s:{id:string})=>s.id!==sid),subject]));
  const errors:string[]=[], writes:string[]=[];
  page.on("pageerror",e=>errors.push(e.message));
  page.on("request",r=>{if(r.method()==="POST"&&r.url().includes("courseware-draft")) writes.push(r.url());});
  await page.goto("/settings/appearance");
  await page.getByRole("button",{name:"中文",exact:true}).first().click();
  await page.goto("/subjects/"+encodeURIComponent(sid)+"?tab=materials");
  const counts:Record<string,number>={};
  for(const phase of ["old","new"]){
    if(phase==="new") fs.cpSync(path.join(upgrade,subj,"formula_objects/pptx-formula-objects-v4"),
      path.join(runtime,subj,"formula_objects/pptx-formula-objects-v4"),{recursive:true});
    const row=page.getByTestId("material-row").filter({hasText:"1_chapter_3.pptx"}).first();
    await openMaterialPreview(row);
    const draft=page.getByTestId("courseware-draft");
    await expect(draft.getByTestId("courseware-page-10")).toBeVisible();
    for(let start=11;start<=61;start+=10){
      await draft.getByRole("button",{name:"下一组",exact:true}).first().click();
      await expect(draft.getByTestId("courseware-page-"+start)).toBeVisible();
      if(start!==51 && start!==61)continue;
      const n=start===51?52:66, entry=draft.getByTestId("courseware-page-"+n);
      if(phase==="old"){
        await entry.getByRole("button",{name:"从同页 PDF 连续阅读",exact:true}).click();
        const series=entry.getByTestId("continuous-page-reading");
        await expect(series.locator(".katex-display")).toHaveCount(n===52?6:9);
        if(n===66) await expect(series).toContainText("Exterior boundary value problem");
        await series.screenshot({path:path.join(stage,phase+"-"+n+".png")});
      }else{
        const formulas=entry.locator(".katex-display");
        await expect(formulas).toHaveCount(n===52?6:9);
        if(n===66)await expect(entry).toContainText("Apply Laplace transform");
        await entry.screenshot({path:path.join(stage,phase+"-"+n+".png")});
      }
      counts[phase+"-"+n]=await entry.locator(".katex-display").count();
    }
    await closeMaterialPreview(page);
  }
  expect(writes).toEqual([]);expect(errors).toEqual([]);
  fs.writeFileSync(path.join(stage,"observations.json"),JSON.stringify({counts,writes,errors},null,2));
});

