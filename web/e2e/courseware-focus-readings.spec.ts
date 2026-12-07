import {expect, test} from "@playwright/test";
import fs from "node:fs";
import path from "node:path";
import {openMaterialPreview} from "./helpers/subject-ui";

function seed(sid: string) {
  const fixture = process.env.COURSEWARE_FOCUS_REPLAY_HOME;
  test.skip(!fixture, "Requires the frozen public physiology lesson.");
  const home = fs.realpathSync(fixture!);
  expect(home).toMatch(/^\/tmp\/selflearn-(?:figure-(?:compare|atomic)|verified-relations)-[\w-]+\/cross\/deeptutor-home$/);
  const runtime = fs.realpathSync(process.env.S15_SOURCE_ROOT!);
  expect(runtime).toMatch(/^\/tmp\/selflearn-s15-[\w-]+\/src$/);
  const stage = process.env.S15_EVIDENCE_DIR!;
  const run = JSON.parse(fs.readFileSync(path.join(stage, "run_state.json"), "utf8"));
  const subjects = "data/user/workspace/subjects";
  fs.mkdirSync(path.join(runtime, subjects), {recursive: true});
  fs.cpSync(path.join(home, subjects, sid), path.join(runtime, subjects, sid), {recursive: true});
  const index = path.join(subjects, "index.json");
  const subject = JSON.parse(fs.readFileSync(path.join(home, index), "utf8")).find((s:{id:string}) => s.id === sid);
  const destination = path.join(runtime, index);
  const previous = fs.existsSync(destination) ? JSON.parse(fs.readFileSync(destination, "utf8")) : [];
  fs.writeFileSync(destination, JSON.stringify([...previous.filter((s:{id:string}) => s.id !== sid), subject]));
  return {stage,run};
}

test("compare a source-bound reading, change one claim, restore and revoke it", async ({page, request}) => {
  test.setTimeout(180_000);
  const sid = "med-en-cwru-cardio", mid = "mat_7aa5dbbbe56f5644b41a87cab0641c33";
  const {stage, run}=seed(sid);
  const route = "/api/v1/subjects/"+sid+"/materials/"+mid+"/courseware-draft";
  const snapshot = async () => (await (await request.get(route)).json());
  const before = await snapshot();
  const errors: string[] = [], writes: string[] = [];
  const calls = () => fs.readFileSync(run.logs.model, "utf8").split("\n").filter(v=>v && JSON.parse(v).method === "POST").length;
  const modelBefore = calls();
  page.on("pageerror", e => errors.push(e.message));
  page.on("request", r => {
    if (new URL(r.url()).pathname.startsWith(route) && r.method() !== "GET") writes.push(r.postDataJSON().figures?.[0]?.action || r.method());
  });
  await page.goto("/settings/appearance");
  await page.getByRole("button", {name:"中文",exact:true}).first().click();
  await page.goto("/subjects/"+sid+"?tab=materials");
  const open = async () => {
    await openMaterialPreview(page.getByTestId("material-row").filter({hasText:"med-en-cwru-cardio.pdf"}).first());
    const sheet = page.getByTestId("courseware-page-1");
    await sheet.getByRole("button",{name:"核对详情与其他读法"}).click();
    return sheet;
  };
  let sheet = await open();
  const showReadings = async () => {
    const readings = sheet.getByTestId("focus-readings").first();
    await readings.locator(":scope > summary").click();
    await expect(readings).toContainText(/PK/i);
    return readings;
  };
  let readings = await showReadings();
  await expect(readings).toContainText("部分回答");
  await expect(readings).not.toContainText(/rise and fall|rises and falls/i);
  for (const width of [1280,390]) {
    await page.setViewportSize({width,height:850});
    await readings.scrollIntoViewIfNeeded();
    const size = await readings.evaluate(e=>({viewport:e.clientWidth, content:e.scrollWidth}));
    expect(size.content).toBeLessThanOrEqual(size.viewport+1);
    await readings.screenshot({path:path.join(stage,"focused-reading-"+width+".png")});
  }
  await readings.getByRole("button",{name:"对照原图",exact:true}).first().click();
  await expect(sheet.getByRole("img",{name:"整页原图",exact:true})).toBeVisible();
  expect(writes).toEqual([]);
  const change = async (action: () => Promise<void>) => {
    const response = page.waitForResponse(r=>r.request().method()==="PATCH" && new URL(r.url()).pathname.endsWith("/pages/1"));
    await action();
    expect((await response).status()).toBe(200);
  };
  await change(async () => { const b=readings.getByRole("button",{name:/^(?:采用这条结论|已对照原图，采用此读法)$/}).first(); await b.focus(); await b.press("Enter"); });
  await page.reload(); sheet=await open(); readings=await showReadings();
  await expect(readings.getByRole("button",{name:"撤销这条采用"})).toHaveCount(1);
  await readings.getByRole("button",{name:"对照原图",exact:true}).first().click();
  await readings.getByRole("button",{name:"人工更正"}).first().click();
  await sheet.getByRole("textbox",{name:"修改内容"}).fill("图中 PK 的峰在 PCa 之后；精确位置仍需核对。");
  await change(()=>sheet.getByRole("button",{name:"保存核对结果"}).click());
  if (await readings.getAttribute("open") === null) await readings.locator(":scope > summary").click();
  await expect(readings).toContainText("精确位置仍需核对。");
  await change(()=>readings.getByRole("button",{name:"撤销这条采用"}).click());
  await expect.poll(async()=>{const snap=await snapshot();return Object.values(snap.pages[0].figure_edits as Record<string,{claim_reviews?: Record<string,unknown>}>).reduce((sum,x)=>sum+Object.keys(x.claim_reviews||{}).length,0);}).toBe(0);
  const after=await snapshot();
  expect(after.published_revision).toBe(before.published_revision);
  expect(writes).toEqual(["adopt_claim","correct_claim","revoke_claim"]);
  expect(errors).toEqual([]); expect(calls()).toBe(modelBefore);
  fs.writeFileSync(path.join(stage,"focus-browser.json"),JSON.stringify({source_page:10,widths:[1280,390],writes,errors,model_calls:calls()-modelBefore}));
});


test("an archived truncated map reply exposes the unanswered questions and no adoption", async ({page}) => {
  test.setTimeout(120_000);
  const sid = "hum-history-en";
  const {stage} = seed(sid);
  await page.goto("/settings/appearance");
  await page.getByRole("button", {name:"中文",exact:true}).first().click();
  await page.goto("/subjects/"+sid+"?tab=materials");
  await openMaterialPreview(page.getByTestId("material-row").filter({hasText:"hum-history-en.pdf"}).first());
  const sheet = page.getByTestId("courseware-page-1");
  await sheet.getByRole("button",{name:"核对详情与其他读法"}).click();
  const summary=sheet.locator("summary").filter({hasText:"本页补读记录"}).first();
  await summary.click();
  const attempts=summary.locator("..");
  await expect(attempts).toContainText("达到输出上限");
  await expect(attempts).toContainText("4096");
  await expect(attempts.getByText("未回答",{exact:true})).toHaveCount(2);
  await expect(sheet.getByRole("button",{name:/^(?:采用这条结论|已对照原图，采用此读法)$/})).toHaveCount(0);
  await attempts.screenshot({path:path.join(stage,"truncated-receipt.png")});
});

test("change and restore the actual CWRU curves in the upgrade budget", async ({page, request}) => {
  test.setTimeout(240_000);
  const sid = "med-en-cwru-cardio";
  const mid = "mat_7aa5dbbbe56f5644b41a87cab0641c33";
  const {stage, run} = seed(sid);
  const upgrade = `/api/v1/subjects/${sid}/courseware-upgrade`;
  const scope = upgrade + "/focus-scope";
  const calls = () => fs.readFileSync(run.logs.model, "utf8").split("\n")
    .filter(line => line && JSON.parse(line).method === "POST").length;
  const before = calls();
  const writes: string[] = [];
  page.on("request", r => {
    if (new URL(r.url()).pathname.startsWith(upgrade) && r.method() === "POST") {
      writes.push(new URL(r.url()).pathname);
    }
  });

  await page.goto("/settings/appearance");
  await page.getByRole("button", {name:"中文", exact:true}).first().click();
  await page.goto(`/subjects/${sid}?tab=materials`);
  const openBudget = async () => {
    const heading = page.locator("summary").filter({hasText:"课件升级与继续识别"});
    await heading.click();
    return heading.locator("..");
  };
  let panel = await openBudget();
  await panel.getByRole("button", {name:"检查已有结果与待处理页", exact:true}).click();

  type Target = {image_sha256:string; question:string; page:number;
    questions:{id:string; text:string; zh:string; participants?:string[]}[]};
  type Plan = {digest:string; materials:{material_id:string; subject_id:string; focus_targets?:Target[]}[]};
  const read = async (): Promise<Plan> => {
    const response = await request.get(upgrade);
    expect(response.ok()).toBe(true);
    return (await response.json()).plan;
  };
  const peak = (plan:Plan) => plan.materials?.find(m => m.material_id === mid && m.subject_id === sid)
    ?.focus_targets?.find(t => t.question === "series_order" && t.questions.some(q => q.id === "peak_order"));
  const all = ["PCa", "PK", "PNa"];
  const selected = (plan:Plan) => peak(plan)?.questions.find(q => q.id === "peak_order")?.participants;
  await expect.poll(async () => selected(await read()), {timeout:120_000}).toEqual(all);
  const initial = await read();
  const source = peak(initial)!;
  const controls = async () => {
    const material = panel.locator("summary").filter({hasText:"med-en-cwru-cardio.pdf"});
    await material.click();
    const crop = material.locator("..").locator("summary").filter({hasText:"峰值顺序"}).first();
    await crop.click();
    const field = crop.locator("..").getByRole("group", {name:/本次比较对象/});
    await expect(field).toBeVisible();
    const label = field.locator("..").locator(":scope > p");
    return {field, label};
  };
  let {field, label} = await controls();
  const box = (name:string) => field.getByRole("checkbox", {name, exact:true});
  for (const name of all) await expect(box(name)).toBeChecked();

  const change = async (checked:boolean, digest:string) => {
    const reply = page.waitForResponse(r => r.request().method() === "POST" && new URL(r.url()).pathname === scope);
    await box("PNa").setChecked(checked);
    const response = await reply;
    expect(response.status()).toBe(200);
    expect(response.request().postDataJSON()).toMatchObject({digest, material_subject_id:sid, material_id:mid,
      image_sha256:source.image_sha256, page:source.page, question:"series_order", question_id:"peak_order",
      participants:checked ? all : ["PCa","PK"]});
    return (await response.json()).plan as Plan;
  };
  const reduced = await change(false, initial.digest);
  expect(reduced.digest).not.toBe(initial.digest);
  expect(selected(reduced)).toEqual(["PCa","PK"]);
  await expect(label).toContainText("PCa, PK。");
  await expect(label).not.toContainText("PNa");
  await expect(box("PCa")).toBeDisabled();
  await expect(box("PK")).toBeDisabled();
  await expect(box("PNa")).not.toBeChecked();
  await label.locator("..").screenshot({path:path.join(stage,"focus-budget-scope.png")});

  await page.reload();
  panel = await openBudget();
  ({field, label} = await controls());
  await expect(label).toContainText("PCa, PK。");
  await expect(box("PNa")).not.toBeChecked();
  expect((await read()).digest).toBe(reduced.digest);
  const restored = await change(true, reduced.digest);
  expect(restored.digest).not.toBe(reduced.digest);
  expect(restored.digest).not.toBe(initial.digest);
  expect(selected(restored)).toEqual(all);
  await expect(label).toContainText("PCa, PK, PNa。");
  for (const name of all) await expect(box(name)).toBeChecked();
  expect(writes).toEqual([upgrade+"/scan",scope,scope]);
  expect(calls()).toBe(before);
  fs.writeFileSync(path.join(stage,"focus-budget-scope.json"),JSON.stringify({
    source_page:10, uploaded_page:source.page, source_image:source.image_sha256,
    digests:[initial.digest,reduced.digest,restored.digest], selections:[all,selected(reduced),selected(restored)],
    survived_reload:true, model_calls:calls()-before, writes,
  }));
});

test("prose reading preserves separate evidence and permits a human excerpt without adopting siblings", async ({page, request}) => {
  test.skip(!process.env.COURSEWARE_PROSE_REPLAY, "Requires a locally rebound image and prose receipt.");
  test.setTimeout(180_000);
  const sid = "hum-geography-zh", mid = "mat_4f59539ffcc35ce28336b7f8a95c1d47";
  const {stage, run} = seed(sid);
  const route = "/api/v1/subjects/" + sid + "/materials/" + mid + "/courseware-draft";
  const snapshot = async () => (await (await request.get(route)).json());
  const initial = await snapshot();
  const detailsUrl = route + "/pages/1/details";
  const readDetails = async () => {
    const s = await snapshot();
    return (await request.get(detailsUrl, {params:{revision:s.revision}})).json();
  };
  const attempts = () => fs.readFileSync(run.logs.model, "utf8").split("\n").filter(v=>v && JSON.parse(v).method === "POST").length;
  const modelBefore = attempts(), actions:string[] = [];
  page.on("request", r => {
    if (r.method() === "PATCH" && new URL(r.url()).pathname === route + "/pages/1") actions.push(r.postDataJSON().figures[0].action);
  });
  type Option = import("../lib/courseware-preview").FigureAlternative;
  const options = (d: {figure_alternatives:Record<string, Option[]>}) => Object.values(d.figure_alternatives).flat();
  const candidate = options(await readDetails()).find(v => v.applicable && !v.superseded_assessment &&
    v.claims.some(c => c.origin === "receipt_prose" && c.text.includes("右下")));
  expect(candidate).toBeTruthy();
  const machine = candidate!.claims.find(c => c.origin === "receipt_prose" && c.text.includes("右下"))!;
  const manualPanel = candidate!.focus_review!.excerptable!.find(x => x.source_quote.spans[0].text.includes("右下"))!;
  expect(machine.source_quote?.spans.length).toBeGreaterThan(0);
  expect(manualPanel).toBeTruthy();
  await page.goto("/settings/appearance");
  await page.getByRole("button", {name:"中文",exact:true}).first().click();
  await page.goto("/subjects/" + sid + "?tab=materials");
  const open = async () => {
    await openMaterialPreview(page.getByTestId("material-row").filter({hasText:"hum-geography-zh.pdf"}).first());
    const sheet = page.getByTestId("courseware-page-1");
    await sheet.getByRole("button", {name:"核对详情与其他读法"}).click();
    const card = sheet.locator('[data-claim-id="' + machine.claim_id + '"]');
    await card.waitFor({state:"attached"});
    const readings = card.locator('xpath=ancestor::details[@data-testid="focus-readings"]');
    if (await readings.getAttribute("open") === null) await readings.locator(":scope > summary").click();
    return {sheet, card, readings};
  };
  const patch = async (click: () => Promise<void>) => {
    const result = page.waitForResponse(r=>r.request().method()==="PATCH" && new URL(r.url()).pathname===route+"/pages/1");
    await click();
    const r = await result;
    expect(r.status(), await r.text()).toBe(200);
    return r.request().postDataJSON().figures[0];
  };
  let {sheet, card, readings} = await open();
  await expect(card.getByTestId("focus-claim-text")).not.toContainText(/湾口|两支/);
  await card.getByText("查看模型原句及上下文").click();
  await expect(card.locator("blockquote").first()).toBeVisible();
  await card.getByRole("button",{name:"对照原图",exact:true}).click();
  await expect(card.getByRole("button",{name:"已对照原图，采用此读法"})).toBeEnabled();
  await card.screenshot({path:path.join(stage,"prose-source-desktop.png")});
  await patch(()=>card.getByRole("button",{name:"已对照原图，采用此读法"}).click());
  const section = readings.locator("section").filter({has:sheet.page().locator('[data-claim-id="'+ machine.claim_id +'"]')});
  const excerpt = section.locator('[data-excerpt-id="'+manualPanel.excerpt_id+'"]');
  await excerpt.locator(":scope > summary").click();
  const begin = excerpt.getByRole("button",{name:"摘录并填写人工读法"});
  await expect(begin).toBeDisabled();
  await excerpt.getByRole("button",{name:"对照摘录原图"}).click();
  await begin.click();
  const original = manualPanel.source_quote.spans[0];
  const start = original.text.indexOf("右下"), token = "右下";
  expect(start).toBeGreaterThanOrEqual(0);
  await sheet.getByRole("textbox",{name:"也可输入或粘贴原句中的片段"}).fill(token);
  await expect(sheet.getByText("已选引文 · " + token)).toBeVisible();
  const human = "深色线状地物向右下延伸，末段边界模糊，精确位置仍待核实。";
  await sheet.getByRole("textbox",{name:"人工核实的读法"}).fill(human);
  const sent = await patch(()=>sheet.getByRole("button",{name:"保存核对结果"}).click());
  const absolute = original.start + Array.from(original.text.slice(0, start)).length;
  expect(sent).toMatchObject({action:"excerpt_claim",excerpt_id:manualPanel.excerpt_id,start:absolute,end:absolute+2,source_reviewed:true});
  await page.reload();
  ({sheet,card,readings}=await open());
  const actual = options(await readDetails()).find(v=>v.candidate_id===candidate!.candidate_id)!;
  const manual = actual.claims.find(c=>c.origin==="manual_excerpt" && c.text===human)!;
  expect(manual).toBeTruthy();
  const manualCard = readings.locator('[data-claim-id="'+manual.claim_id+'"]');
  await expect(manualCard.getByTestId("focus-claim-status")).toHaveText("已采用人工摘录");
  await page.setViewportSize({width:390,height:844});
  await manualCard.scrollIntoViewIfNeeded();
  expect(await manualCard.evaluate(e=>e.scrollWidth - e.clientWidth)).toBeLessThanOrEqual(1);
  await manualCard.screenshot({path:path.join(stage,"prose-manual-390.png")});
  await patch(()=>manualCard.getByRole("button",{name:"撤销这条采用"}).click());
  await expect(card.getByRole("button",{name:"撤销这条采用"})).toBeVisible();
  await patch(()=>card.getByRole("button",{name:"撤销这条采用"}).click());
  expect((await snapshot()).published_revision).toBe(initial.published_revision);
  expect(actions).toEqual(["adopt_claim","excerpt_claim","revoke_claim","revoke_claim"]);
  expect(attempts()).toBe(modelBefore);
  fs.writeFileSync(path.join(stage,"prose-manual-browser.json"), JSON.stringify({actions,machine:machine.claim_id,manual:manual.claim_id,model_calls:0}));
});

test("set and clear the shared landform in the map question before sending", async ({page}) => {
  test.setTimeout(180_000);
  const sid = "hum-history-en", {run} = seed(sid);
  const calls = () => fs.readFileSync(run.logs.model, "utf8").split("\n").filter(s=>s && JSON.parse(s).method==="POST").length;
  const baseline = calls();
  await page.goto("/settings/appearance");
  await page.getByRole("button",{name:"中文",exact:true}).first().click();
  await page.goto("/subjects/"+sid+"?tab=materials");
  const budget = page.locator("summary").filter({hasText:"课件升级与继续识别"});
  await budget.click();
  const panel = budget.locator("..");
  await panel.getByRole("button",{name:"检查已有结果与待处理页",exact:true}).click();
  const material = panel.locator("summary").filter({hasText:"hum-history-en.pdf"});
  await material.click({timeout:100_000});
  const crop = material.locator("..").locator("summary").filter({hasText:"地图"}).first();
  await crop.click();
  const field = crop.locator("..").getByLabel("共同参照物", {exact:true});
  const initial = await field.inputValue();
  const reference = initial === "Italian peninsula" ? "mainland peninsula" : "Italian peninsula";
  const update = async (value:string) => {
    await field.fill(value);
    const saved = page.waitForResponse(r=>r.request().method()==="POST" &&
      new URL(r.url()).pathname.endsWith("/courseware-upgrade/focus-scope"));
    await crop.locator("..").getByRole("button",{name:"更新参照物",exact:true}).click();
    const response = await saved;
    expect(response.status(),await response.text()).toBe(200);
    expect(response.request().postDataJSON()).toMatchObject({question_id:"land_water",common_reference:value||null});
    await expect(field).toHaveValue(value);
  };
  await update(reference);
  await expect(crop.locator("..").getByText("共同参照物",{exact:true})).toBeVisible();
  await expect(crop.locator("..").locator("li > p").first()).toContainText(reference);
  await update("");
  await expect(crop.locator("..").locator("li > p").first()).not.toContainText(reference);
  if (initial) await update(initial);
  expect(calls()).toBe(baseline);
});

const recoveredReadings = [
  {pageNumber: 2, sid: "med-cn-circulation-original", file: "med-cn-circulation.pdf", mid: "mat_0bf55f83d6c85808a742787324d70ad9",
    raw: "4dae2ebc2d8e4450af239a6d6abc56ffbd8b0ddfc7a48631108dfed6f51c25d4", question: "row_interval",
    matches: (s: string) => /心室/.test(s) && /收缩/.test(s) && /0\.1.*0\.4/.test(s)},
  {pageNumber: 1, sid: "hum-history-en", file: "hum-history-en.pdf", mid: "mat_68ea810ac09b5ac69b805aa672fd9127",
    raw: "136d12a73c78413e526b7a8418123778dc5c035b9ff3e97206c4d9511a09de59", question: "land_land",
    matches: (s: string) => /CORSICA/i.test(s) && /SARDINIA/i.test(s) && /north|北/i.test(s)},
  {pageNumber: 1, sid: "med-en-cwru-cardio", file: "med-en-cwru-cardio.pdf", mid: "mat_7aa5dbbbe56f5644b41a87cab0641c33",
    raw: "08417bd5e5197a4badcf7d370f4a3799a2020849495f568f9f260bbe8fcb66e5", question: "peak_order",
    matches: (s: string) => /PNa.*PCa.*PK/i.test(s)},
];

type Assessed = {
  claim_source: {raw_sha256?: string};
  claims: {question_id: string; claim_id: string; text: string; adoptable: boolean; adoption_mode: string}[];
};

for (const item of recoveredReadings) {
  test("recovered source reading " + item.sid, async ({page, request}) => {
    test.skip(!process.env.COURSEWARE_RECOVERED_REPLAY, "Requires the four locally reassessed source replies.");
    test.setTimeout(150_000);
    const {stage, run} = seed(item.sid);
    const calls = () => fs.readFileSync(run.logs.model, "utf8").split("\n").filter(s => s && JSON.parse(s).method === "POST").length;
    const beforeCalls = calls();
    const route = "/api/v1/subjects/" + item.sid + "/materials/" + item.mid + "/courseware-draft";
    const pageRoute = route + "/pages/" + item.pageNumber;
    const initial = await (await request.get(route)).json();
    const detail = await (await request.get(pageRoute + "/details", {params:{revision: initial.revision}})).json();
    const matches = Object.values(detail.figure_alternatives as Record<string, Assessed[]>).flat()
      .filter(option => option.claim_source.raw_sha256 === item.raw)
      .flatMap(option => option.claims).filter(c => c.adoptable && c.question_id === item.question && item.matches(c.text));
    expect(matches).toHaveLength(1);
    const c = matches[0];
    const events: Record<string, unknown>[] = [];
    const errors: string[] = [];
    page.on("pageerror", e => errors.push(e.message));
    page.on("request", r => {
      if (r.method() === "PATCH" && new URL(r.url()).pathname === pageRoute) events.push(r.postDataJSON().figures[0]);
    });
    await page.goto("/settings/appearance");
    await page.getByRole("button", {name:"中文", exact:true}).first().click();
    await page.goto("/subjects/" + item.sid + "?tab=materials");

    const open = async () => {
      await openMaterialPreview(page.getByTestId("material-row").filter({hasText:item.file}).first());
      const sheet = page.getByTestId("courseware-page-" + item.pageNumber);
      await sheet.getByRole("button", {name:"核对详情与其他读法"}).click();
      const card = sheet.locator('[data-claim-id="' + c.claim_id + '"]');
      await card.waitFor({state:"attached"});
      const details = card.locator('xpath=ancestor::details[@data-testid="focus-readings"]');
      if (await details.getAttribute("open") === null) await details.locator(":scope > summary").click();
      return card;
    };
    let card = await open();
    const receipt = detail.focus_reviews.find((r: {receipt_sha256?:string}) => r.receipt_sha256 === item.raw);
    expect(receipt).toBeTruthy();
    const sheet = page.getByTestId("courseware-page-" + item.pageNumber);
    const record = sheet.locator('[data-receipt-key="' + receipt.cache_key + '"]');
    const attempts = record.locator("..");
    await attempts.locator(":scope > summary").click();
    const rawReply = page.waitForResponse(r => r.request().method() === "GET" &&
      new URL(r.url()).searchParams.get("focus_key") === receipt.cache_key);
    await record.getByText("查看模型原始回复", {exact: true}).click();
    const raw = await (await rawReply).json();
    expect(raw.status).toBe("received");
    expect(raw.raw_sha256).toBe(item.raw);
    await expect(record.locator("pre")).toHaveText(raw.raw, {useInnerText:false});
    await attempts.locator(":scope > summary").click();
    const adopt = card.getByRole("button", {name:/^(?:已对照原图，采用此读法|采用这条结论)$/});
    if (c.adoption_mode === "review_source") await expect(adopt).toBeDisabled();
    await card.getByRole("button", {name:"对照原图", exact:true}).click();
    const preview = card.getByRole("img", {name:"核对这条读法的原图"});
    await expect(preview).toBeVisible();
    await expect(card.getByRole("link", {name:"打开原页大图"})).toHaveAttribute("href", /^blob:/);
    await expect.poll(() => preview.evaluate(el => (el as HTMLImageElement).naturalWidth)).toBeGreaterThan(0);
    await expect(adopt).toBeEnabled();
    for (const width of [1280, 390]) {
      await page.setViewportSize({width, height:860});
      await card.scrollIntoViewIfNeeded();
      expect(await card.evaluate(e => e.scrollWidth - e.clientWidth)).toBeLessThanOrEqual(1);
      await card.screenshot({path: path.join(stage, item.sid + "-" + width + ".png")});
    }
    expect(events).toHaveLength(0);
    const change = async (click: () => Promise<void>) => {
      const saved = page.waitForResponse(r => r.request().method() === "PATCH" && new URL(r.url()).pathname === pageRoute);
      await click();
      expect((await saved).status()).toBe(200);
    };
    await change(async () => { await adopt.focus(); await adopt.press("Enter"); });
    if (c.adoption_mode === "review_source") expect(events[0].source_reviewed).toBe(true);
    await page.reload();
    card = await open();
    await expect(card.getByTestId("focus-claim-status")).toHaveText(c.adoption_mode === "review_source" ? "已核图采用" : "已采用");
    await card.screenshot({path: path.join(stage, item.sid + "-saved-390.png")});
    await change(() => card.getByRole("button", {name:"撤销这条采用"}).click());
    const final = await (await request.get(route)).json();
    const decisions = Object.values(final.pages[item.pageNumber - 1].figure_edits as Record<string, {claim_reviews?: Record<string,unknown>}>);
    expect(decisions.some(d => d.claim_reviews?.[c.claim_id])).toBe(false);
    expect(final.published_revision).toBe(initial.published_revision);
    expect(events.map(e => e.action)).toEqual(["adopt_claim", "revoke_claim"]);
    expect(errors).toEqual([]);
    expect(calls()).toBe(beforeCalls);
    fs.writeFileSync(path.join(stage, item.sid + "-browser.json"), JSON.stringify({
      claim_id:c.claim_id, reading:c.text, adoption_mode:c.adoption_mode, widths:[1280,390], events, errors, model_calls:0,
    }));
  });
}

const atomicCases = [
  {sid:"hum-geography-zh", mid:"mat_4f59539ffcc35ce28336b7f8a95c1d47",
    raw:"009f43fe237d9b5f1d18e434f8dca3a3a3e30481188340f8add731d6579b14c5",
    question:"trace_path", first:/upper-left/i, second:/near the blurred/i},
  {sid:"hum-history-en", mid:"mat_68ea810ac09b5ac69b805aa672fd9127",
    raw:"7ca7246afda2166bed0ac72994587c3e729dd416cb7aa38bdf8917c658344d4b",
    question:"land_water", first:/ADRIATIC SEA/i, second:/TYRRHENIAN SEA/i},
];

for (const item of atomicCases) {
  test("source review adopts and revokes each live relation separately " + item.sid, async ({page, request}) => {
    test.skip(!process.env.COURSEWARE_ATOMIC_RELATIONS_REPLAY, "Requires both reassessed archived receipts.");
    test.setTimeout(150_000);
    const {stage,run} = seed(item.sid);
    const route = "/api/v1/subjects/"+item.sid+"/materials/"+item.mid+"/courseware-draft";
    const pageRoute = route + "/pages/1";
    const snapshot = async () => (await request.get(route)).json();
    const before = await snapshot();
    const initial = await (await request.get(pageRoute+"/details", {params:{revision:before.revision}})).json();
    type Option = import("../lib/courseware-preview").FigureAlternative & {claim_source:{raw_sha256?:string}};
    const candidates = Object.values(initial.figure_alternatives as Record<string,Option[]>).flat()
      .filter(o=>o.applicable && !o.superseded_assessment && o.claim_source.raw_sha256 === item.raw);
    expect(candidates).toHaveLength(1);
    const rows = candidates[0].claims.filter(c=>c.question_id===item.question && c.adoptable);
    expect(rows).toHaveLength(2);
    const first = rows.find(c=>item.first.test(c.text))!, second = rows.find(c=>item.second.test(c.text))!;
    expect(first && second && first.claim_id !== second.claim_id).toBeTruthy();
    for (const c of [first,second]) {
      expect(c.adoption_mode).toBe("review_source");
      expect(c.bbox).toBeNull();
      expect(c.review_bbox).toHaveLength(4);
      expect(c.source_quote?.receipt_sha256).toBe(item.raw);
    }
    if (item.question === "trace_path") {
      expect(first.text).not.toMatch(/near the blurred|bay|fork|protrusion/i);
      expect(second.text).not.toMatch(/extends into|reaches into|fork|bay|protrusion/i);
      expect(second.uncertainty?.join(" ")).toMatch(/endpoint|末端/i);
    }
    const calls = () => fs.readFileSync(run.logs.model, "utf8").split("\n").filter(s=>s && JSON.parse(s).method==="POST").length;
    const initialCalls = calls();
    const writes:{action:string;claim_id:string;source_reviewed?:boolean}[] = [], errors:string[] = [];
    page.on("pageerror",e=>errors.push(e.message));
    page.on("request",r=>{
      if (r.method()==="PATCH" && new URL(r.url()).pathname === pageRoute) writes.push(r.postDataJSON().figures[0]);
    });
    await page.goto("/settings/appearance");
    await page.getByRole("button", {name:"中文",exact:true}).first().click();
    await page.goto("/subjects/"+item.sid+"?tab=materials");
    const open = async () => {
      await openMaterialPreview(page.getByTestId("material-row").filter({hasText:item.sid+".pdf"}).first());
      const sheet = page.getByTestId("courseware-page-1");
      await sheet.getByRole("button",{name:"核对详情与其他读法"}).click();
      const a=sheet.locator('[data-claim-id="'+first.claim_id+'"]'), b=sheet.locator('[data-claim-id="'+second.claim_id+'"]');
      await a.waitFor({state:"attached"});
      const box=a.locator('xpath=ancestor::details[@data-testid="focus-readings"]');
      if (await box.getAttribute("open")===null) await box.locator(":scope > summary").click();
      return [a,b];
    };
    const act=async(click:()=>Promise<void>)=>{
      const pending=page.waitForResponse(r=>r.request().method()==="PATCH" && new URL(r.url()).pathname===pageRoute);
      await click();
      const response=await pending;
      expect(response.status(),await response.text()).toBe(200);
    };
    let [a,b]=await open();
    const adopt={name:"已对照原图，采用此读法",exact:true}, view={name:"对照原图",exact:true}, undo={name:"撤销这条采用",exact:true};
    await expect(a.getByRole("button",adopt)).toBeDisabled();
    await expect(b.getByRole("button",adopt)).toBeDisabled();
    await expect(a.getByTestId("focus-claim-status")).toHaveText("模型读法，待核图");
    await a.getByRole("button",view).click();
    await expect(a.getByRole("button",adopt)).toBeEnabled();
    await expect(b.getByRole("button",adopt)).toBeDisabled();
    if (item.question==="land_water") await expect(a).toContainText("Italian peninsula」的海岸");
    const image=a.getByRole("img",{name:"核对这条读法的原图"});
    await expect(image).toBeVisible();
    const renderedCrop = image.locator("..");
    expect(await renderedCrop.evaluate(el=>el.getBoundingClientRect().height)).toBeLessThanOrEqual((page.viewportSize()?.height ?? 0) / 2 + 1);
    await a.screenshot({path:path.join(stage,item.sid+"-source-1280.png")});
    expect(writes).toHaveLength(0);
    await act(async()=>{const btn=a.getByRole("button",adopt);await btn.focus();await btn.press("Enter");});
    await expect(a.getByTestId("focus-claim-status")).toHaveText("已核图采用");
    await expect(b.getByTestId("focus-claim-status")).toHaveText("模型读法，待核图");
    await page.setViewportSize({width:390,height:844});
    await page.reload();[a,b]=await open();
    await expect(a.getByRole("button",undo)).toBeVisible();
    await expect(b.getByRole("button",adopt)).toBeDisabled();
    await b.getByRole("button",view).click();
    await expect(b.getByRole("button",adopt)).toBeEnabled();
    expect(await b.evaluate(e=>e.scrollWidth-e.clientWidth)).toBeLessThanOrEqual(1);
    await b.screenshot({path:path.join(stage,item.sid+"-source-390.png")});
    await act(()=>b.getByRole("button",adopt).click());
    await act(()=>a.getByRole("button",undo).click());
    await expect(b.getByTestId("focus-claim-status")).toHaveText("已核图采用");
    await expect(a.getByTestId("focus-claim-status")).toHaveText("模型读法，待核图");
    await act(()=>b.getByRole("button",undo).click());
    const after=await snapshot();
    expect(after.published_revision).toBe(before.published_revision);
    const decisions = (edits: Record<string,{claim_reviews?:Record<string,unknown>}>) =>
      Object.assign({}, ...Object.values(edits).map(edit => edit.claim_reviews || {}));
    expect(decisions(after.pages[0].figure_edits)).toEqual(decisions(before.pages[0].figure_edits));
    expect(writes.map(x=>[x.action,x.claim_id])).toEqual([
      ["adopt_claim",first.claim_id],["adopt_claim",second.claim_id],["revoke_claim",first.claim_id],["revoke_claim",second.claim_id]
    ]);
    expect(writes.filter(x=>x.action==="adopt_claim").every(x=>x.source_reviewed===true)).toBe(true);
    expect(errors).toEqual([]);expect(calls()).toBe(initialCalls);
    fs.writeFileSync(path.join(stage,item.sid+"-source-browser.json"),JSON.stringify({
      source:item.sid+".pdf",receipt:item.raw,selected:[first.text,second.text],widths:[1280,390],writes,errors,model_calls:0
    },null,2));
  });
}

