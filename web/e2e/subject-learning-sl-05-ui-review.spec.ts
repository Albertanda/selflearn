import {expect, test} from "@playwright/test";
import fs from "node:fs";
import path from "node:path";

const examples = [
  ["数学", "解方程 $x^2-4=0$，并写出推导。"],
  ["物理", "一物体由静止开始运动，求末速度。"],
  ["化学", "写出反应方程式并配平。"],
  ["生物", "分析细胞分裂过程中染色体的变化。"],
  ["历史", "依据材料比较两次改革的背景。"],
  ["计算机", "阅读下面的程序并计算输出。"],
];
const rev = "rev_synthetic";
function part(id: string, text: string, kind = "text") {
  return {id, kind, text, source_refs: [], completeness: "complete"};
}
function question(index: number) {
  const [name, text] = examples[index % examples.length];
  return {id: `que_${index}`, material_id: "mat_fake", source_number: name, course_node_ids: [],
    statement_parts: [part(`p_${index}`, text), ...(index === 2 ? [{...part("diagram", "反应示意图", "image"), asset_ref: "asset_fixture"}] : []), ...(index === 5 ? [part("code", "if x:\n    print(x)", "code")] : [])],
    conditions: [part(`c_${index}`, "条件：请说明依据。")], subquestions: [{id: `s_${index}`, label: "(1)", statement_parts: [part(`sp_${index}`, "写出完整过程。")]}],
    source_answer: null, source_analysis: null, source_refs: [], extraction_status: "complete", missing_parts: [],
    revision: rev, validity: "current", source_units: [], legacy_ids: []};
}
function concept(index: number) {
  return {id: `con_${index}`, display_name: `Concept ${String(index).padStart(4, "0")}`, kind: "concept", aliases: [], course_node_ids: [], descriptions: [], evidence: [], revision: rev, redirects: [], canonical_id: `con_${index}`, status: "active", merged_into: null, split_into: [], legacy_ids: [], source_mentions: [], evidence_validity: [], validity: "current"};
}
async function setup(page: import("@playwright/test").Page, request: import("@playwright/test").APIRequestContext, count: number, questionCount = 6) {
  const created = await request.post("/api/v1/subjects", {multipart: {name: `SL05 UI synthetic ${Date.now().toString(36)}`, term: "2026"}});
  expect(created.ok()).toBeTruthy();
  const id = (await created.json()).subject.id;
  const base = `/api/v1/subjects/${encodeURIComponent(id)}`;
  await page.route(`**${base}/learning/concepts`, route => route.fulfill({json: {revision: rev, concepts: Array.from({length: count}, (_, i) => concept(i)), count}}));
  await page.route(`**${base}/learning/questions*`, route => {
    const offset = Number(new URL(route.request().url()).searchParams.get("offset") || 0);
    const all = Array.from({length: questionCount}, (_, i) => question(i));
    const rows = all.slice(offset, offset + 200);
    return route.fulfill({json: {revision: rev, questions: rows, items: rows, total: all.length, next_offset: offset + 200 < all.length ? offset + 200 : null}});
  });
  await page.route(`**${base}/learning/relations*`, route => route.fulfill({json: {revision: rev, relations: [], signals: [], total: 0, next_offset: null}}));
  await page.route(`**${base}/learning/questions/*/assets/*`, route => route.fulfill({status: 200, contentType: "image/png", body: Buffer.from("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+a2foAAAAASUVORK5CYII=", "base64")}));
  await page.route(`**${base}/learning/question-view/*`, async route => {
    const qid = route.request().url().split("/").pop()!;
    const i = Number(qid.split("_")[1]);
    if (i === 0) await new Promise(resolve => setTimeout(resolve, 700));
    await route.fulfill({json: {kind: "question", requested_id: qid, status: "resolved", canonical_id: qid, reason: "", question: question(i), material_name: `source-${i}`, source_links: [{material_id: "mat_fake", block_id: `block-${i}`, quote: `quote-${i}`, url: null}]}});
  });
  await page.goto(`/subjects/${encodeURIComponent(id)}?tab=study`);
  await expect(page.getByTestId("canonical-study-panel")).toBeVisible({timeout: 60000});
  return id;
}

test("SL-05 synthetic six-discipline question reading and rapid selection", async ({page, request}) => {
  test.setTimeout(180000);
  await page.setViewportSize({width: 1440, height: 1000});
  await setup(page, request, 1);
  await page.getByTestId("canonical-tab-questions").click();
  const stage = path.join(process.env.S15_EVIDENCE_DIR!, "browser", "six-disciplines");
  fs.mkdirSync(stage, {recursive: true});
  for (let i = 0; i < examples.length; i++) {
    await page.getByTestId("canonical-question-row").nth(i).click();
    await expect(page.getByTestId("canonical-question-viewer")).toContainText(examples[i][1].replace(/\$/g, "").split("，")[0].replace("x^2-4=0", ""));
    await expect(page.getByTestId("canonical-question-viewer")).toContainText("写出完整过程");
    if (i === 2) await expect(page.getByTestId("canonical-question-image")).toBeVisible();
    if (i === 5) await expect(page.locator("[data-testid=canonical-part-code] pre")).toHaveText("if x:\n    print(x)");
    await page.screenshot({path: path.join(stage, `${i + 1}.png`)});
  }
  await page.getByTestId("canonical-question-row").nth(0).click();
  await page.getByTestId("canonical-question-row").nth(1).click();
  await expect(page.getByTestId("canonical-question-viewer")).toContainText("quote-1");
  await page.waitForTimeout(900);
  await expect(page.getByTestId("canonical-question-viewer")).not.toContainText("quote-0");
});

test("SL-05 synthetic 2101 concepts paginate and remain usable on mobile", async ({page, request}) => {
  test.setTimeout(180000);
  await page.setViewportSize({width: 1440, height: 1000});
  await setup(page, request, 2101, 205);
  await expect(page.getByTestId("canonical-concept-row")).toHaveCount(100);
  await expect(page.getByTestId("canonical-pagination")).toContainText("1 / 22");
  await page.getByTestId("canonical-pagination").getByRole("button").last().click();
  await expect(page.getByTestId("canonical-concept-row").first()).toContainText("Concept 0100");
  await page.getByTestId("canonical-tab-questions").click();
  await expect(page.getByTestId("canonical-pagination")).toContainText("1 / 3");
  await page.getByTestId("canonical-pagination").getByRole("button").last().click();
  await page.getByTestId("canonical-pagination").getByRole("button").last().click();
  await expect(page.getByTestId("canonical-question-row")).toHaveCount(5);
  await page.getByTestId("canonical-tab-concepts").click();
  await page.getByTestId("canonical-pagination").getByRole("button").last().click();
  await page.setViewportSize({width: 390, height: 844});
  await page.getByTestId("canonical-concept-row").first().click();
  await expect(page.getByTestId("canonical-detail")).toContainText("Concept 0100");
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth + 1)).toBe(true);
  const stage = path.join(process.env.S15_EVIDENCE_DIR!, "browser", "stress"); fs.mkdirSync(stage, {recursive: true});
  await page.screenshot({path: path.join(stage, "2101-mobile.png")});
});
