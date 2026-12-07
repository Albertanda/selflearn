import { test, expect } from "@playwright/test";
import fs from "node:fs";
import path from "node:path";
import { openMaterialPreview, closeMaterialPreview } from "./helpers/subject-ui";

test("compare shared image readings and confirm one value in the isolated chapter drafts", async ({ page }) => {
  test.setTimeout(360_000);
  const fixture = process.env.COURSEWARE_REGION_REPLAY_HOME;
  test.skip(!fixture, "Requires an isolated copy of the four courseware drafts.");
  const home = fs.realpathSync(fixture!);
  const runtime = fs.realpathSync(process.env.S15_SOURCE_ROOT!);
  expect(home).toMatch(/^\/tmp\/selflearn-regions-[\w-]+$/);
  expect(runtime).toMatch(/^\/tmp\/selflearn-s15-[\w-]+\/src$/);
  const evidence = process.env.S15_EVIDENCE_DIR!;
  const state = JSON.parse(fs.readFileSync(path.join(evidence, "run_state.json"), "utf8"));
  const subjects = "data/user/workspace/subjects";
  const sid = "测试5";
  for (const relative of [path.join(subjects, sid), "data/parse_cache"]) {
    fs.mkdirSync(path.dirname(path.join(runtime, relative)), {recursive: true});
    fs.cpSync(path.join(home, relative), path.join(runtime, relative), {recursive: true});
  }
  const catalog = path.join(subjects, "index.json");
  const current = fs.existsSync(path.join(runtime, catalog))
    ? JSON.parse(fs.readFileSync(path.join(runtime, catalog), "utf8")) : [];
  const copy = JSON.parse(fs.readFileSync(path.join(home, catalog), "utf8")).find((s:{id:string}) => s.id === sid);
  expect(copy?.id).toBe(sid);
  fs.writeFileSync(path.join(runtime, catalog), JSON.stringify([...current.filter((s:{id:string})=>s.id!==sid), copy]));

  const allowed = new Set(Object.values(state.origins).map(v => new URL(String(v)).origin));
  const errors: string[] = [], external: string[] = [];
  const requests: {method:string; path:string}[] = [];
  const writes: unknown[] = [];
  const calls = () => fs.readFileSync(state.logs.model, "utf8").split("\n").filter(x => x && JSON.parse(x).method === "POST").length;
  const beforeCalls = calls();
  await page.route("**/*", route => {
    const u = new URL(route.request().url());
    if (allowed.has(u.origin) || ["blob:","data:"].includes(u.protocol)) return route.continue();
    external.push(u.origin);
    return route.abort();
  });
  page.on("pageerror", e => errors.push(e.message));
  page.on("request", r => {
    const pathname = new URL(r.url()).pathname;
    if (!pathname.includes("/api/v1/subjects/")) return;
    requests.push({method:r.method(), path:pathname});
    if (r.method()==="PATCH" && pathname.endsWith("/pages/54")) writes.push(r.postDataJSON());
  });
  await page.goto("/settings/appearance");
  await page.getByRole("button", {name:"中文", exact:true}).first().click();
  await page.goto("/subjects/"+encodeURIComponent(sid)+"?tab=materials");
  await page.setViewportSize({width:1280,height:850});

  const open = async (chapter:number, num:number) => {
    await openMaterialPreview(page.getByTestId("material-row").filter({hasText:"1_chapter_"+chapter+".pptx"}).first());
    const draft = page.getByTestId("courseware-draft");
    for (let start=1; start+10<=num; start+=10) {
      await expect(draft.getByTestId("courseware-page-"+start)).toBeAttached();
      await draft.getByRole("button",{name:"下一组",exact:true}).first().click();
    }
    const sheet = draft.getByTestId("courseware-page-"+num);
    await sheet.getByRole("button",{name:"核对详情与其他读法"}).click();
    return sheet;
  };
  const peerLink = "同一张原图在其他位置有不同读法";
  const findings = [];
  for (const [chapter, num, peer, other] of [[3,78,4,54],[4,54,3,78]]) {
    const sheet = await open(chapter,num);
    const disclosure = sheet.locator("details").filter({has:page.locator("summary").filter({hasText:peerLink})})
      .filter({hasText:"1_chapter_"+peer+".pptx"}).last();
    await disclosure.locator(":scope > summary").click();
    await expect(disclosure).toContainText("第 "+other+" 页");
    await expect(disclosure).toContainText("该页读法");
    await expect(disclosure).toContainText("本页读法");
    await page.waitForTimeout(3500);
    const visible = disclosure.locator("section").filter({hasText:"1_chapter_"+peer+".pptx"}).first();
    await expect(visible).toBeVisible();
    expect(await visible.innerText()).toContain("第 "+other+" 页");
    await disclosure.screenshot({path:path.join(evidence,"chapter-"+chapter+"-page-"+num+"-same-source.png")});
    findings.push({chapter,page:num,other_page:other, comparison:await visible.innerText()});
    if (chapter===4) {
      // Only review the chosen physical crop. Nearby similar diagrams must keep their independent state.
      const chart = disclosure.locator("..").getByTestId("courseware-figures");
      const buttons = chart.getByRole("button",{name:"确认此项",exact:true});
      const numBefore = await buttons.count();
      expect(numBefore).toBeGreaterThan(1);
      const response = page.waitForResponse(r=>r.request().method()==="PATCH" && new URL(r.url()).pathname.endsWith("/pages/54"));
      await buttons.first().click();
      expect((await response).status()).toBe(200);
      await expect(buttons).toHaveCount(numBefore-1);
      await expect(chart.getByText("人工核对",{exact:true})).toHaveCount(1);
      await page.waitForTimeout(3500);
      await expect(buttons).toHaveCount(numBefore-1);
      const reviewedRow = chart.getByText("人工核对",{exact:true}).locator("..");
      await reviewedRow.evaluate(el => el.scrollIntoView({block:"center",inline:"nearest"}));
      await page.screenshot({path:path.join(evidence,"chapter-4-page-54-reviewed-value.png")});
      await page.setViewportSize({width:390,height:844});
      await reviewedRow.evaluate(el => el.scrollIntoView({block:"center",inline:"nearest"}));
      await expect(buttons).toHaveCount(numBefore-1);
      await page.screenshot({path:path.join(evidence,"chapter-4-page-54-reviewed-value-390.png")});
      await page.setViewportSize({width:1280,height:850});
    }
    await closeMaterialPreview(page);
  }
  expect(writes).toHaveLength(1);
  expect(errors).toEqual([]);
  expect(external).toEqual([]);
  expect(calls()).toBe(beforeCalls);
  fs.writeFileSync(path.join(evidence,"source-comparison-browser.json"),JSON.stringify({
    findings, requests,writes, model_calls:calls()-beforeCalls, off_origin:external,page_errors:errors, stability_wait_ms:3500
  },null,2));
});
