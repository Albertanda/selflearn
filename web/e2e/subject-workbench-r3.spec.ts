import { expect, test } from "@playwright/test";
import fs from "node:fs";
import path from "node:path";

const stage = process.env.S15_EVIDENCE_DIR!;
const bootstrap = JSON.parse(fs.readFileSync(process.env.S15_BOOTSTRAP_FILE!, "utf8"));
const modelOrigin = `http://127.0.0.1:${bootstrap.model_port}`;

const TEXTBOOK = [
  "第一章 条件概率",
  "知识点：条件概率",
  "例1 SUB-R3-Q1 设P(B)>0，求P(A|B)。",
  "例2 SUB-R3-Q3 一批零件有3个次品，求条件概率。",
  "条件概率这个知识点必考。",
].join("\n\n");
const SLIDES = [
  "第二章 大数定律",
  "知识点：大数定律",
  "例1 SUB-R3-Q2 设样本均值，证明依概率收敛。",
].join("\n\n");
const LECTURE = [
  "知识点：条件概率",
  "老师：条件概率这个知识点必考。",
  "老师：去年考过条件概率，但今年不考。",
  "老师：例3 SUB-R3-LECTURE-Q 求P(A|B)。",
].join("\n\n");

test("SUB-R3 learning guide, relations, source jumps and wrong-question links", async ({ page, request }) => {
  test.setTimeout(420_000);
  const pageErrors: string[] = [];
  const consoleErrors: string[] = [];
  const external: string[] = [];
  const allowed = new Set(
    [bootstrap.web_port, bootstrap.backend_port, bootstrap.model_port].map(port => `127.0.0.1:${port}`),
  );
  page.on("pageerror", error => pageErrors.push(error.message));
  page.on("console", message => { if (message.type() === "error") consoleErrors.push(message.text()); });
  await page.route("**/*", async route => {
    const url = new URL(route.request().url());
    if (["data:", "blob:"].includes(url.protocol) || allowed.has(url.host)) await route.continue();
    else { external.push(url.origin); await route.abort(); }
  });
  await page.context().routeWebSocket(/.*/, socket => {
    if (allowed.has(new URL(socket.url()).host)) socket.connectToServer();
    else { external.push(new URL(socket.url()).origin); socket.close(); }
  });

  const created = await request.post("/api/v1/subjects", {
    multipart: {name: "SUB-R3 浏览器科目", term: "2026秋", description: "isolated learning index acceptance"},
  });
  expect(created.ok()).toBeTruthy();
  const subjectId = (await created.json()).subject.id as string;
  const base = `/api/v1/subjects/${encodeURIComponent(subjectId)}`;

  async function upload(name: string, body: string, kind: string) {
    const subject = await request.get(base);
    const revision = (await subject.json()).revision;
    const response = await request.post(`${base}/materials/upload`, {
      multipart: {
        files: {name, mimeType: "text/plain", buffer: Buffer.from(body, "utf8")},
        kind,
        request_id: crypto.randomUUID(),
        expected_revision: revision,
      },
    });
    expect(response.ok()).toBeTruthy();
    return (await response.json()).materials[0];
  }

  const textbook = await upload("r3-textbook.txt", TEXTBOOK, "textbook");
  const slides = await upload("r3-slides.txt", SLIDES, "ppt");
  const manual = await request.post(`${base}/wrong-book`, {
    form: {question: "手工错题 SUB-R3-MANUAL", kp: "条件概率", answer: "未提供"},
  });
  expect(manual.ok()).toBeTruthy();
  const manualEntryId = (await manual.json()).entry.id as string;

  await page.goto("/settings/appearance");
  await page.getByRole("button", {name: "中文", exact: true}).first().click();
  await expect(page.locator("html")).toHaveAttribute("lang", "zh");
  await page.waitForTimeout(1200);
  await page.goto(`/subjects/${encodeURIComponent(subjectId)}`);
  await expect(page.getByTestId("subject-title")).toHaveText("SUB-R3 浏览器科目");
  await page.getByTestId("subject-tab-study").click();
  await expect(page).toHaveURL(/tab=study$/);
  await expect(page.getByTestId("study-index-panel")).toBeVisible({timeout: 60_000});
  await expect(page.getByTestId("study-index-panel")).toContainText("学习指南");

  await page.getByTestId("subject-tab-exam").click();
  await page.getByTestId("toggle-paste-lecture").click();
  await page.getByTestId("paste-lecture-title").fill("SUB-R3 条件概率课堂");
  await page.getByTestId("paste-lecture-text").fill(LECTURE);
  await page.getByTestId("register-paste-lecture").click();
  await expect(page.getByTestId("lecture-title")).toHaveText("SUB-R3 条件概率课堂", {timeout: 30_000});
  await page.getByTestId("import-to-kb").click();
  await expect(page.getByTestId("clean-preview")).toBeVisible({timeout: 120_000});
  const studyBuild = page.getByTestId("lecture-study-build");
  await expect(studyBuild).toBeVisible();
  await expect(studyBuild.getByTestId("lecture-study-enabled")).toBeChecked();
  await expect(studyBuild).toContainText("本次课堂讲义");
  await expect(studyBuild).toContainText("预算上限");
  await expect(studyBuild).toContainText("262144 tokens");
  await page.screenshot({path: path.join(stage, "r3-study-import-scope.png"), fullPage: true});
  await page.getByTestId("confirm-import-lecture").click();
  await expect(page.getByTestId("lecture-study-status")).toBeVisible({timeout: 120_000});
  await expect(page.getByTestId("lecture-study-status")).toContainText("已完成", {timeout: 240_000});
  await expect(page.getByTestId("lecture-import-status")).toContainText("可检索", {timeout: 120_000});
  await page.screenshot({path: path.join(stage, "r3-study-import-completed.png"), fullPage: true});

  await page.getByTestId("subject-tab-study").click();
  const panel = page.getByTestId("study-index-panel");
  await expect(panel).toContainText("条件概率", {timeout: 120_000});
  await expect(panel).toContainText("大数定律");
  await expect(panel).toContainText("完整");
  await panel.getByRole("button", {name: /条件概率/}).first().click();
  const conceptDetail = page.getByTestId("study-concept-detail");
  await expect(conceptDetail).toBeVisible({timeout: 60_000});
  await expect(conceptDetail).toContainText("条件概率这个知识点必考");
  await expect(conceptDetail).toContainText("今年不考");
  const sourceLink = conceptDetail.getByRole("link", {name: "打开实际来源"}).first();
  await expect(sourceLink).toBeVisible();
  const sourceUrl = await sourceLink.getAttribute("href");
  expect(sourceUrl).toBeTruthy();
  const sourceResponse = await request.get(sourceUrl!);
  expect(sourceResponse.ok()).toBeTruthy();
  expect(await sourceResponse.text()).toContain("条件概率");
  const requiredSignal = conceptDetail.getByTestId("study-signal").filter({hasText: "条件概率这个知识点必考"}).first();
  await requiredSignal.getByRole("button", {name: "确认"}).click();
  await expect(conceptDetail.getByTestId("study-signal").filter({hasText: "条件概率这个知识点必考"}).first()).toContainText("已确认");
  await page.screenshot({path: path.join(stage, "r3-concept-sources-signals.png"), fullPage: true});

  await panel.getByRole("tab", {name: "跨资料关系", exact: true}).click();
  const similar = panel.getByTestId("study-relation").filter({hasText: "相似题"}).first();
  await expect(similar).toBeVisible({timeout: 60_000});
  await similar.getByRole("button", {name: "更正为同题"}).click();
  await expect(panel.getByTestId("study-relation").filter({hasText: "同一原题"}).first()).toContainText("已确认", {timeout: 60_000});
  await page.screenshot({path: path.join(stage, "r3-relations-corrected.png"), fullPage: true});

  await panel.getByRole("tab", {name: "原题", exact: true}).click();
  const q1 = panel.getByRole("button").filter({hasText: "SUB-R3-Q1"}).first();
  await expect(q1).toBeVisible({timeout: 60_000});
  await q1.click();
  const questionDetail = page.getByTestId("study-question-detail");
  await expect(questionDetail).toBeVisible();
  await expect(questionDetail).toContainText("源文未给出");
  const questionSource = questionDetail.getByRole("link", {name: "打开实际来源"}).first();
  const questionSourceUrl = await questionSource.getAttribute("href");
  expect(questionSourceUrl).toBeTruthy();
  const questionSourceResponse = await request.get(questionSourceUrl!);
  expect(await questionSourceResponse.text()).toContain("SUB-R3-Q1");
  await questionDetail.getByTestId("add-question-to-wrong").click();
  await expect(panel).toContainText("没有新增作答", {timeout: 60_000});
  await page.screenshot({path: path.join(stage, "r3-question-source-wrong.png"), fullPage: true});

  await page.getByTestId("subject-tab-wrong").click();
  const manualCard = page.getByTestId("wrong-entry").filter({hasText: "手工错题 SUB-R3-MANUAL"}).first();
  await expect(manualCard).toBeVisible({timeout: 60_000});
  await manualCard.getByTestId("open-wrong-question-link").click();
  const select = manualCard.getByTestId("wrong-question-select");
  await expect(select).toBeVisible({timeout: 60_000});
  const optionValue = await select.locator("option").filter({hasText: "SUB-R3-Q1"}).first().getAttribute("value");
  expect(optionValue).toBeTruthy();
  await select.selectOption(optionValue!);
  await manualCard.getByRole("button", {name: "保存关联"}).click();
  await expect(manualCard).toContainText("来源有效", {timeout: 60_000});
  await manualCard.getByRole("button", {name: "查看原题"}).click();
  await expect(manualCard).toContainText("SUB-R3-Q1", {timeout: 60_000});
  await page.screenshot({path: path.join(stage, "r3-wrong-original-link.png"), fullPage: true});

  const status = await request.get(`${base}/study-index/status`);
  expect(status.ok()).toBeTruthy();
  const statusBody = await status.json();
  expect(statusBody.published).toBe(true);
  expect(statusBody.counts.questions).toBeGreaterThanOrEqual(3);
  expect(statusBody.counts.confirmed_relations).toBeGreaterThanOrEqual(1);
  expect(statusBody.coverage.summary.state).toBe("complete");
  const questions = await request.get(`${base}/study-index/questions?limit=100`);
  const questionBody = await questions.json();
  expect(JSON.stringify(questionBody)).toContain("SUB-R3-Q1");
  const anchor = questionBody.items.find((row: any) => String(row.text).includes("SUB-R3-Q1")).source_refs[0];
  const resolved = await request.get(`${base}/sources/${encodeURIComponent(anchor.anchor_id)}`);
  expect(resolved.ok()).toBeTruthy();
  expect((await resolved.json()).status).toBe("current");

  const exported = await request.get(`${base}/export`);
  expect(exported.ok()).toBeTruthy();
  const exportPayload = await exported.json();
  const zip = await request.get(exportPayload.url);
  expect(zip.ok()).toBeTruthy();
  const zipBytes = await zip.body();
  expect(zipBytes.includes(Buffer.from("learning/study_index.json"))).toBeTruthy();
  expect(zipBytes.includes(Buffer.from("learning/question_links.json"))).toBeTruthy();
  expect(zipBytes.includes(Buffer.from("study_index_work"))).toBeFalsy();

  fs.writeFileSync(
    path.join(stage, "browser-result.json"),
    JSON.stringify({
      subject_id: subjectId,
      textbook_material_id: textbook.material_id,
      slides_material_id: slides.material_id,
      manual_wrong_entry_id: manualEntryId,
      classroom_default_study_build: true,
      retrieval_then_study_completed: true,
      source_actual_jump: true,
      confirmed_exam_signal: true,
      manual_same_question_correction: true,
      question_added_without_attempt: true,
      manual_wrong_linked_and_viewed: true,
      export_contains_study_index_and_links: true,
      status: statusBody,
      external_requests: external,
      page_errors: pageErrors,
      console_errors: consoleErrors,
    }, null, 2) + "\n",
    "utf8",
  );
  expect(external).toEqual([]);
  expect(pageErrors).toEqual([]);
  expect(consoleErrors).toEqual([]);
});
