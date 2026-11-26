import {expect,test} from "@playwright/test";
import fs from "node:fs";
import path from "node:path";
import {createHash} from "node:crypto";
const stage=process.env.S15_EVIDENCE_DIR!;
const boot=JSON.parse(fs.readFileSync(process.env.S15_BOOTSTRAP_FILE!,"utf8"));

test("independent FIX1: study prepares faithful math after retrieval configuration failure",async({page,request})=>{
  test.setTimeout(360_000);
  const external:string[]=[],errors:string[]=[],consoleErrors:string[]=[];
  const allowed=new Set([boot.web_port,boot.backend_port,boot.model_port].map(port=>`127.0.0.1:${port}`));
  page.on("pageerror",e=>errors.push(e.message));
  page.on("console",m=>{if(m.type()==="error")consoleErrors.push(m.text());});
  await page.route("**/*",async route=>{const url=new URL(route.request().url());if(["data:","blob:"].includes(url.protocol)||allowed.has(url.host))await route.continue();else{external.push(url.origin);await route.abort();}});
  await page.context().routeWebSocket(/.*/,socket=>{if(allowed.has(new URL(socket.url()).host))socket.connectToServer();else{external.push(new URL(socket.url()).origin);socket.close();}});
  const saved=(await(await request.get("/api/v1/settings/catalog")).json()).catalog;
  try {
    const current=await(await request.get("/api/v1/settings/catalog")).json();
    const embedding=current.catalog.services.embedding;
    embedding.profiles.find((p:{id:string})=>p.id===embedding.active_profile_id).base_url=`http://127.0.0.1:${boot.model_port}/invalid-embedding-endpoint`;
    expect((await request.put("/api/v1/settings/catalog",{data:{catalog:current.catalog,expected_revision:current.revision}})).ok()).toBeTruthy();
    const created=await request.post("/api/v1/subjects",{multipart:{name:"独立数学来源验收",term:"2026秋"}});
    expect(created.ok()).toBeTruthy();const sid=(await created.json()).subject.id;
    const base=`/api/v1/subjects/${encodeURIComponent(sid)}`;
    const revision=(await(await request.get(base)).json()).revision;
    const uploaded=await request.post(`${base}/materials/upload`,{multipart:{files:{name:"review-math-properties.pptx",mimeType:"application/vnd.openxmlformats-officedocument.presentationml.presentation",buffer:fs.readFileSync(path.join(__dirname,"fixtures/review-math-properties.pptx"))},kind:"ppt",request_id:crypto.randomUUID(),expected_revision:revision}});
    expect(uploaded.ok()).toBeTruthy();const material=(await uploaded.json()).materials[0];
    await expect.poll(async()=>{const jobs=await(await request.get(`${base}/jobs?limit=100`)).json();return jobs.items.find((j:{kind:string})=>j.kind==="retrieval_index")?.status;},{timeout:90_000}).toBe("failed");
    // TEXT1 prepares text before freezing retrieval. Restore the missing-cache
    // precondition only in the disposable source copy; preserve all assertions.
    const runRoot=fs.realpathSync(boot.run_root);
    const sourceRoot=fs.realpathSync(boot.source_root);
    expect(sourceRoot).toBe(path.join(runRoot,"src"));
    expect(path.basename(runRoot)).toMatch(/^selflearn-s15-/);
    const sourceHash=createHash("sha256").update(fs.readFileSync(path.join(__dirname,"fixtures/review-math-properties.pptx"))).digest("hex").slice(0,16);
    const cache=path.join(sourceRoot,"data","parse_cache",sourceHash.slice(0,2),sourceHash);
    fs.rmSync(cache,{recursive:true,force:true});
    const before=await(await request.get(`${base}/materials/${material.material_id}/parsed?limit=30`)).json();
    expect(before.status).toBe("unavailable");
    await page.goto("/settings/appearance");await page.getByRole("button",{name:"中文",exact:true}).first().click();await expect(page.locator("html")).toHaveAttribute("lang","zh");
    await page.goto(`/subjects/${encodeURIComponent(sid)}`);
    await expect(page.getByTestId("subject-title")).toHaveText("独立数学来源验收");
    await expect(page.getByTestId("material-row")).toHaveCount(1, {timeout: 60_000});
    await page.getByTestId("subject-tab-study").click();
    await expect(page).toHaveURL(/tab=study$/);
    await page.getByTestId("open-study-build").click();
    await expect(page.getByTestId("study-build-dialog")).toBeVisible();
    await page.getByTestId("build-study-index").click();
    await expect.poll(async()=>{const status=await(await request.get(`${base}/study-index/status`)).json();return status.published?"published":status.latest_job?.status;},{timeout:180_000}).toBe("published");
    const status=await(await request.get(`${base}/study-index/status`)).json();
    expect(status.preparation.prepared).toBe(true);expect(status.preparation.child_job_id).toBeTruthy();
    const questions=await(await request.get(`${base}/study-index/questions?limit=100`)).json();
    const q=questions.items.find((q:{text:string})=>q.text.includes("PDE-FIX-PPT-Q1"));expect(q).toBeTruthy();
    expect(q.text).toContain("∫");expect(q.text).toContain("x=1");expect(q.text).toContain("y=2");expect(q.text).not.toContain("∑");
    const panel=page.getByTestId("study-index-panel");await panel.getByRole("tab",{name:"原题",exact:true}).click();await panel.getByRole("button").filter({hasText:"PDE-FIX-PPT-Q1"}).first().click();
    const detail=page.getByTestId("study-question-detail");await expect(detail).toContainText("∫");await expect(detail).toContainText("y=2");
    const source=await(await request.get(`${base}/sources/${q.source_refs[0].anchor_id}`)).json();expect(source.status).toBe("current");expect(source.anchor.slide).toBe(1);expect((await request.get(source.url)).ok()).toBeTruthy();
    await page.screenshot({path:path.join(stage,"independent-fix1-math.png"),fullPage:true});
    fs.writeFileSync(path.join(stage,"fix1-review-result.json"),JSON.stringify({retrieval_failed_separately:true,preparation:status.preparation,integral_and_equations_retained:true,source_slide:source.anchor.slide,external_requests:external,page_errors:errors,console_errors:consoleErrors},null,2));
    expect(external).toEqual([]);expect(errors).toEqual([]);expect(consoleErrors).toEqual([]);
  } finally {
    const current=await(await request.get("/api/v1/settings/catalog")).json();
    expect((await request.put("/api/v1/settings/catalog",{data:{catalog:saved,expected_revision:current.revision}})).ok()).toBeTruthy();
  }
});
