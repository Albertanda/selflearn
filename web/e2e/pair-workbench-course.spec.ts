import {test, expect, chromium, type APIRequestContext} from "@playwright/test";
import fs from "node:fs";
import path from "node:path";

async function prepareCourse(request:APIRequestContext, chapter=3){
  const stage=process.env.S15_EVIDENCE_DIR!, subject="偏微分方程-测试3";
  const dest=path.join(process.env.S15_SOURCE_ROOT!,"data/user/workspace/subjects");
  expect(dest).toContain("selflearn-s15-");
  fs.mkdirSync(dest,{recursive:true});
  fs.cpSync(path.join(process.env.PAIR_COURSE_FIXTURE!,subject),path.join(dest,subject),{recursive:true});
  fs.cpSync(path.join(process.env.PAIR_COURSE_FIXTURE!,"parse_cache"),path.join(process.env.S15_SOURCE_ROOT!,"data/parse_cache"),{recursive:true});
  fs.copyFileSync(path.join(process.env.PAIR_COURSE_FIXTURE!,"parser-settings.json"),path.join(process.env.S15_SOURCE_ROOT!,"data/user/settings/document_parsing.json"));
  const ix=path.join(dest,"index.json"), old=fs.existsSync(ix)?JSON.parse(fs.readFileSync(ix,"utf8")):[];
  if(!fs.existsSync(ix) || !JSON.stringify(old).includes(subject)) fs.writeFileSync(ix,JSON.stringify([...old,...JSON.parse(fs.readFileSync(path.join(process.env.PAIR_COURSE_FIXTURE!,"index.json"),"utf8"))]));
  const base="/api/v1/subjects/"+encodeURIComponent(subject);
  const collection=await (await request.get(base+"/document-pairs")).json();
  const doc=collection.items.find((d:any)=>d.title.includes("chapter_"+chapter+".pdf"));
  const current=await (await request.get(base+"/document-pairs/"+doc.document_id+"/fusion")).json();
  fs.writeFileSync(path.join(stage,"source-status.json"), JSON.stringify({stale:current.stale,stored:doc.alignment.source_set_digest,current:doc.current_source_set_digest}));
  if(current.available)expect(current.stale,"fixture must retain its original cache and versions").toBe(false);
  const id=doc.variants.find((v:any)=>v.format==="pdf").material_id;
  return {stage,subject,id,dest,doc,base};
}

test("course pair baseline and saved choices in an isolated subject", async ({page,request})=>{
  test.skip(!process.env.PAIR_COURSE_FIXTURE);
  test.setTimeout(900_000);
  const {stage,subject,id,dest}=await prepareCourse(request);
  await page.goto("/subjects/"+encodeURIComponent(subject)+"?tab=materials&course=unclassified");
  async function open(){
    await page.locator('[data-testid="material-row"][data-material-id="'+id+'"]').getByTestId("material-more").click({timeout:60000});
    await page.getByTestId("pair-document").click();
    await expect(page.getByTestId("document-fusion-candidate").first()).toBeVisible({timeout:120000});
  }
  await open();
  const state=path.join(dest,subject,"document_fusion.json"), initial=fs.statSync(state).size;
  const list=page.getByTestId("document-fusion-unit"), target=list.filter({has:page.getByRole("button",{name:"PDF #4",exact:true})}).first();
  for(const [name,width,zoom] of [["desktop",1512,1],["mobile",390,1],["zoom150",1512,1.5]] as const){
    await page.setViewportSize({width,height:940});await page.evaluate(z=>{document.documentElement.style.zoom=String(z)},zoom);
    await target.scrollIntoViewIfNeeded();
    const bodies=target.getByTestId("fusion-candidate-body");
    if(await bodies.count()){
      const boxes=await bodies.evaluateAll(els=>els.map(el=>{
        const box=el.getBoundingClientRect();el.scrollLeft=el.scrollWidth;
        const atEnd=Math.abs(el.scrollLeft+el.clientWidth-el.scrollWidth)<=2;el.scrollLeft=0;
        return {left:box.left,right:box.right,top:box.top,bottom:box.bottom,atEnd};
      }));
      expect(boxes.every(b=>b.atEnd)).toBe(true);
      expect(boxes[0].right<=boxes[1].left+2 || boxes[0].bottom<=boxes[1].top+2).toBe(true);
      const wide=await page.getByTestId("document-pair-dialog").evaluate(el=>el.scrollWidth-el.clientWidth);
      expect(wide).toBeLessThanOrEqual(2);
    }
    await page.screenshot({path:path.join(stage,name+".png")});
  }
  await page.setViewportSize({width:1512,height:940});await page.evaluate(()=>{document.documentElement.style.zoom="1"});
  const modern=await page.getByTestId("fusion-save-batch").count()>0;
  const reqs:string[]=[],times:number[]=[],domTimes:number[]=[], selected:string[]=[];let bytes=0;
  page.on("request",r=>{if(r.url().includes("/document-pairs"))reqs.push(r.method()+" "+r.url().split("document-pairs").pop())});
  page.on("requestfinished",async r=>{if(r.url().includes("/document-pairs"))bytes+=(await r.sizes().catch(()=>({responseBodySize:0}))).responseBodySize});
  for(let i=0;i<await list.count() && selected.length<20;i++){
    const c=list.nth(i).getByTestId("document-fusion-candidate");
    const n=await c.count();if(n<2)continue;
    const idx=await c.first().evaluate(el=>el.getAttribute("aria-pressed")==="true"||el.className.includes("bg-emerald-50")) && n>1?1:0;
    const b=c.nth(idx);await b.scrollIntoViewIfNeeded();
    await expect(b).toBeEnabled({timeout:60000});
    const t=await page.evaluate(()=>performance.now());
    if(modern){
      const elapsed=await b.evaluate(el=>new Promise<number>((resolve,reject)=>{
        const start=performance.now();
        const observer=new MutationObserver(()=>{
          if(el.getAttribute("aria-pressed")==="true"){observer.disconnect();clearTimeout(timer);requestAnimationFrame(()=>resolve(performance.now()-start));}
        });
        const timer=setTimeout(()=>{observer.disconnect();reject(new Error("Selection did not highlight"));},5000);
        observer.observe(el,{attributes:true,attributeFilter:["aria-pressed"]});(el as HTMLElement).click();
      }));
      domTimes.push(elapsed);
    } else await b.evaluate(el=>(el as HTMLElement).click());
    if(modern)await expect(b).toHaveAttribute("aria-pressed","true");
    else {await expect(b).toHaveClass(/bg-emerald-50/,{timeout:90000});await expect(b).toBeEnabled({timeout:60000})}
    times.push(await page.evaluate(()=>performance.now())-t);selected.push(i+":"+idx);
  }
  expect(selected).toHaveLength(20);
  const clicks=[...reqs], clickBytes=bytes;
  fs.writeFileSync(path.join(stage,"clicks.json"),JSON.stringify({modern,domTimes,times,clicks,clickBytes},null,2));
  let saveBytes=0;
  if(modern){
    expect(clicks).toHaveLength(0);
    expect([...domTimes].sort((a,b)=>a-b)[18]).toBeLessThanOrEqual(100);
    await page.reload();await open();
    await expect.poll(()=>list.evaluateAll((units,keys)=>keys.every(key=>{
      const [i,j]=key.split(":").map(Number);
      return units[i]?.querySelectorAll("[data-testid=document-fusion-candidate]")[j]?.getAttribute("aria-pressed")==="true";
    }),selected),{timeout:60000}).toBe(true);
    const receipt=page.waitForResponse(r=>r.url().endsWith("/fusion/selections") && r.request().method()==="PATCH",{timeout:90000});
    await page.getByTestId("fusion-save-batch").click();const response=await receipt;expect(response.status(),await response.text()).toBe(200);expect((await response.json()).patches.length).toBe(20);saveBytes=(await response.body()).length;
    expect((await response.json()).summary).not.toHaveProperty("quality_summary");
    expect(reqs.filter(r=>r.startsWith("PATCH") && r.endsWith("/fusion/selections"))).toHaveLength(1);
    await expect(page.getByTestId("fusion-save-batch")).toContainText(/[(（]0[)）]/,{timeout:60000});
    await page.reload();await open();
    await expect.poll(()=>list.evaluateAll((units,keys)=>keys.every(key=>{
      const [i,j]=key.split(":").map(Number);
      return units[i]?.querySelectorAll("[data-testid=document-fusion-candidate]")[j]?.getAttribute("aria-pressed")==="true";
    }),selected),{timeout:60000}).toBe(true);
  }
  fs.writeFileSync(path.join(stage,"measure.json"),JSON.stringify({modern,times,domTimes,selected,clicks,clickBytes,saveBytes,requests:reqs,bytes,growth:fs.statSync(state).size-initial},null,2));
});

test("native browser zoom and keyboard selection",async({request,baseURL})=>{
  test.skip(!process.env.PAIR_COURSE_FIXTURE);
  test.setTimeout(180000);
  const {stage,subject,id}=await prepareCourse(request);
  const profile=path.join(path.dirname(process.env.S15_SOURCE_ROOT!),"native-zoom-profile");
  fs.mkdirSync(path.join(profile,"Default"),{recursive:true});
  const level=Math.log(1.5)/Math.log(1.2);
  fs.writeFileSync(path.join(profile,"Default/Preferences"),JSON.stringify({
    partition:{default_zoom_level:{x:level}},default_zoom_level:level}));
  const ctx=await chromium.launchPersistentContext(profile,{baseURL,viewport:{width:1512,height:940},
    executablePath:process.env.S15_CHROMIUM || "/home/albert/.cache/ms-playwright/chromium-1248/chrome-linux64/chrome"});
  try{
    const page=await ctx.newPage();
    await page.goto("/subjects/"+encodeURIComponent(subject)+"?tab=materials&course=unclassified");
    await page.locator('[data-testid="material-row"][data-material-id="'+id+'"]').getByTestId("material-more").click();
    await page.getByTestId("pair-document").click();
    const group=page.getByTestId("document-fusion-unit").filter({has:page.getByRole("button",{name:"PDF #4",exact:true})}).first();
    const body=group.getByTestId("fusion-candidate-body");
    await body.first().waitFor({timeout:90000});await group.scrollIntoViewIfNeeded();
    expect(await page.evaluate(()=>devicePixelRatio)).toBeCloseTo(1.5);
    expect(await page.evaluate(()=>innerWidth)).toBe(1008);
    const layout=await body.evaluateAll(nodes=>nodes.map(el=>{
      const r=el.getBoundingClientRect();
      el.scrollLeft=el.scrollWidth;
      const atEnd=Math.abs(el.scrollWidth-el.scrollLeft-el.clientWidth)<=2;
      el.scrollLeft=0;
      return {left:r.left,right:r.right,atEnd};
    }));
    expect(layout.length).toBe(2);expect(layout[0].right).toBeLessThanOrEqual(layout[1].left);
    expect(layout.every(row=>row.atEnd)).toBe(true);
    expect(await page.getByTestId("document-pair-dialog").evaluate(el=>el.scrollWidth-el.clientWidth)).toBeLessThanOrEqual(2);
    await page.screenshot({path:path.join(stage,"native-zoom150.png")});
    await body.first().evaluate(el=>{const r=document.createRange();r.selectNodeContents(el);
      const selection=window.getSelection()!;selection.removeAllRanges();selection.addRange(r);el.scrollLeft=el.scrollWidth;});
    await expect(page.getByTestId("fusion-save-batch")).toBeDisabled();
    const buttons=group.getByTestId("document-fusion-candidate");
    for(const n of [0,1]){
      await buttons.nth(n).focus();await expect(buttons.nth(n)).toBeFocused();await page.keyboard.press("Enter");
      await expect(buttons.nth(n)).toHaveAttribute("aria-pressed","true");
      await expect(buttons.nth(1-n)).toHaveAttribute("aria-pressed","false");
    }
    fs.writeFileSync(path.join(stage,"native-layout.json"),JSON.stringify({zoom:1.5,layout,keyboard:true}));
  }finally{await ctx.close();}
});

test("chapter one alignment preview protects the original until explicitly replaced",async({request,page})=>{
  test.skip(!process.env.PAIR_COURSE_FIXTURE);test.setTimeout(240000);
  const {stage,subject,id,doc,base,dest}=await prepareCourse(request,1);
  await page.goto("/subjects/"+encodeURIComponent(subject)+"?tab=materials&course=unclassified");
  await page.locator('[data-testid="material-row"][data-material-id="'+id+'"]').getByTestId("material-more").click();
  await page.getByTestId("pair-document").click();
  const snapshot=()=>fs.readFileSync(path.join(dest,subject,"document_pairs.json"));
  const before=snapshot(), preview=page.getByTestId("alignment-preview"), plan=page.getByTestId("document-alignment-plan");
  await expect(plan).toBeEnabled({timeout:90000});await plan.click();await expect(preview).toContainText(/85 unchanged|保留 85/,{timeout:60000});
  await preview.getByRole("checkbox").check();await expect(preview).toContainText(/27 unchanged|保留 27/);
  await preview.getByRole("button",{name:/Cancel preview|取消预览/}).click();
  expect(snapshot().equals(before)).toBe(true);
  await expect(plan).toBeEnabled({timeout:90000});await plan.click();await expect(preview).toBeVisible({timeout:60000});await preview.getByRole("checkbox").check();
  await preview.getByRole("button",{name:/Use this proposal|使用这份建议/}).click();
  expect(snapshot().equals(before)).toBe(true);
  const put=page.waitForResponse(r=>r.url().endsWith("/alignment") && r.request().method()==="PUT",{timeout:90000});
  await page.getByTestId("document-alignment-save").click();const result=await put;expect(result.status(),await result.text()).toBe(200);
  const current=await (await request.get(base+"/document-pairs/"+doc.document_id+"/alignment")).json();
  const units=current.alignment.units;
  expect(units.length).toBe(73);expect(units.filter((u:any)=>u.status==="confirmed").length).toBe(27);
  expect(units.every((u:any)=>u.sources.length===2 && u.sources[0].physical_number===u.sources[1].physical_number)).toBe(true);
  fs.writeFileSync(path.join(stage,"preview.json"),JSON.stringify({locked:85,unchanged:27,confirmed:27,total:73,
    cancelUnchanged:true,localApplyUnchanged:true,stale:current.stale}));
});

test("chapter one repair readings preserve both sources and batch saves", async ({page,request})=>{
  test.skip(!process.env.PAIR_READING_FIXTURE);
  test.setTimeout(360_000);
  const {stage,subject,id}=await prepareCourse(request,1);
  await page.goto("/subjects/"+encodeURIComponent(subject)+"?tab=materials");
  await page.locator('[data-testid="material-row"][data-material-id="'+id+'"]').getByTestId("material-more").click();
  await page.getByTestId("pair-document").click();
  const units=page.getByTestId("document-fusion-unit");
  await expect(units).toHaveCount(73,{timeout:120000});
  const p2=units.nth(1), p8=units.nth(7), p15=units.nth(14);
  const readButtons=p2.getByRole("button",{name:/对照原图|View source image/i});
  await expect(readButtons).toHaveCount(2);
  await readButtons.last().click();
  await expect(p2.locator("figure img")).toBeVisible({timeout:60000});
  await expect.poll(()=>p2.locator("figure img").evaluate(el=>(el as HTMLImageElement).naturalWidth)).toBeGreaterThan(100);
  const rhs=p8.getByTestId("fusion-candidate-body").last();
  await expect(rhs).toContainText("A model describing string vibration");
  await expect.poll(()=>rhs.locator(".katex").count()).toBe(0);
  const source=p8.getByRole("combobox").first();
  await source.selectOption({index:1});
  await expect(p8.getByTestId("fusion-candidate-body").first()).toContainText("string vibration");
  const table=p8.getByTestId("fusion-candidate-body").first().getByRole("table");
  await expect(table.getByRole("row")).toHaveCount(4);
  await expect(table.getByRole("cell")).toHaveCount(8);
  await expect(table).toContainText("真解");
  await expect(units.nth(8).getByTestId("fusion-candidate-body").last()).toContainText("A model describing string vibration");
  const p15right=p15.getByTestId("fusion-candidate-body").last();
  await expect(p15right.locator("em, strong").first()).toBeVisible();
  await expect(p15right).not.toContainText("<em>");
  await expect(p15.getByTestId("fusion-candidate-body").first().locator("sub").first()).toBeVisible();
  for(const width of [1512,390]){
    await page.setViewportSize({width,height:900});
    await p8.scrollIntoViewIfNeeded();
    await page.screenshot({path:path.join(stage,"readings-"+width+".png")});
    expect(await page.getByTestId("document-pair-dialog").evaluate(el=>el.scrollWidth-el.clientWidth)).toBeLessThan(3);
  }
  const network:string[]=[];
  page.on("request",r=>{if(r.url().includes("/document-pairs/"))network.push(r.method()+" "+r.url())});
  for(let i=0;i<20;i++){
    const button=units.nth(i).getByTestId("document-fusion-candidate").first();
    await button.click();
    await expect(button).toHaveAttribute("aria-pressed","true");
  }
  expect(network).toEqual([]);
  await page.getByTestId("fusion-save-batch").click();
  await expect(page.getByTestId("fusion-save-batch")).toBeDisabled();
  await expect.poll(()=>network.filter(v=>v.startsWith("PATCH ") && v.endsWith("/fusion/selections")).length).toBe(1);
  const stored=await request.get("/api/v1/subjects/"+encodeURIComponent(subject)+"/document-pairs/"+network[0].split("/document-pairs/")[1].split("/")[0]+"/fusion");
  expect((await stored.json()).units.slice(0,20).every((u:any)=>u.segments[0].selection?.user_confirmed)).toBe(true);
  fs.writeFileSync(path.join(stage,"readings-network.json"),JSON.stringify(network));
});
