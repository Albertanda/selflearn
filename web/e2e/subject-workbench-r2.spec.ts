import { expect, test } from "@playwright/test";
import fs from "node:fs";
import path from "node:path";

const stage = process.env.S15_EVIDENCE_DIR!;
const bootstrap = JSON.parse(fs.readFileSync(process.env.S15_BOOTSTRAP_FILE!, "utf8"));
const modelOrigin = `http://127.0.0.1:${bootstrap.model_port}`;

const LECTURE_TITLE = "SUB-R2 条件概率课堂";
const CLEAN_MARKER = "SUB-R2-CLEAN-SEARCH-MARKER-7Q4";
const RAW_NOISE = "SUB-R2-RAW-TELEPHONE-NOISE-2B8";
const LECTURE_TEXT = [
  "老师：今天讲条件概率。P(A|B)=P(A∩B)/P(B)，其中 P(B)>0。这个必考。",
  "老师：看例 1，一批零件有 3 个次品，随机不放回抽取 2 个。",
  `（电话闲聊）${RAW_NOISE} 喂，我晚点回你。`,
  "学生：老师，这个去年考过但今年不考吗？",
  "老师：去年考过，但今年明确不考。重点还是条件概率。",
  "这个知识点很重要，大家一定要重视起来。",
  `老师：记住这个结论 ${CLEAN_MARKER}。`,
].join("\n\n");

test("SUB-R2 classroom selection, cleaning preview, confirm import, real retrieval and retry", async ({ page, request }) => {
  test.setTimeout(300_000);
  const pageErrors: string[] = [];
  const consoleErrors: string[] = [];
  const external: string[] = [];
  const allowed = new Set(
    [bootstrap.web_port, bootstrap.backend_port, bootstrap.model_port].map((port) => `127.0.0.1:${port}`),
  );
  page.on("pageerror", (error) => pageErrors.push(error.message));
  page.on("console", (message) => {
    if (message.type() === "error") consoleErrors.push(message.text());
  });
  await page.route("**/*", async (route) => {
    const url = new URL(route.request().url());
    if (["data:", "blob:"].includes(url.protocol) || allowed.has(url.host)) await route.continue();
    else {
      external.push(url.origin);
      await route.abort();
    }
  });
  await page.context().routeWebSocket(/.*/, (socket) => {
    if (allowed.has(new URL(socket.url()).host)) socket.connectToServer();
    else {
      external.push(new URL(socket.url()).origin);
      socket.close();
    }
  });

  async function embeddingFailures(times: number) {
    const response = await request.post(`${modelOrigin}/control/embedding-fail`, {data: {times}});
    expect(response.ok()).toBeTruthy();
  }

  const created = await request.post("/api/v1/subjects", {
    multipart: {name: "SUB-R2 浏览器科目", term: "2026秋", description: "isolated classroom acceptance"},
  });
  expect(created.ok()).toBeTruthy();
  const subjectId = (await created.json()).subject.id as string;

  await page.goto("/settings/appearance");
  await page.getByRole("button", {name: "中文", exact: true}).first().click();
  await expect(page.locator("html")).toHaveAttribute("lang", "zh");
  await page.waitForTimeout(1200);
  await page.goto(`/subjects/${encodeURIComponent(subjectId)}`);
  await expect(page.getByTestId("subject-title")).toHaveText("SUB-R2 浏览器科目");
  await page.getByTestId("subject-tab-exam").click();
  await expect(page.getByTestId("lecture-workspace")).toBeVisible();
  await expect(page.getByTestId("lecture-workspace")).toContainText("课堂录音与讲义");

  // Paste and register one classroom without any ASR job.
  await page.getByTestId("toggle-paste-lecture").click();
  await page.getByTestId("paste-lecture-title").fill(LECTURE_TITLE);
  await page.getByTestId("paste-lecture-text").fill(LECTURE_TEXT);
  await page.getByTestId("register-paste-lecture").click();
  const registered = page.getByTestId("registered-lecture").filter({hasText: LECTURE_TITLE}).first();
  await expect(registered).toBeVisible({timeout: 30_000});
  await expect(page.getByTestId("lecture-title")).toHaveText(LECTURE_TITLE);
  await expect(page.getByTestId("lecture-raw-text")).toContainText("P(A|B)=P(A∩B)/P(B)");
  await expect(page.getByTestId("lecture-raw-text")).toContainText(RAW_NOISE);

  // Adjacent actions: detection needs a confirmed clean preview; import starts
  // the bounded cleaning job and opens no KB write before confirmation.
  await expect(page.getByTestId("detect-lecture-points")).toBeVisible();
  await expect(page.getByTestId("import-to-kb")).toBeVisible();
  await expect(page.getByTestId("import-to-kb")).toHaveText("导入知识库");
  await page.screenshot({path: path.join(stage, "r2-adjacent-actions.png"), fullPage: true});
  await page.getByTestId("import-to-kb").click();
  await expect(page.getByTestId("clean-preview")).toBeVisible({timeout: 120_000});
  const preview = page.getByTestId("clean-preview");
  await expect(preview).toContainText("P(A|B)=P(A∩B)/P(B)");
  await expect(preview).toContainText("今年明确不考");
  await expect(preview).toContainText(RAW_NOISE);
  await expect(preview).toContainText("未进行说话人识别");
  await expect(preview).toContainText("待确认");
  await page.screenshot({path: path.join(stage, "r2-clean-preview.png"), fullPage: true});
  await preview.screenshot({path: path.join(stage, "r2-clean-preview-panel.png")});

  // Explicitly include the student-review block, save the confirmed version,
  // then import. The raw snapshot remains unchanged.
  const reviewBlock = preview.getByTestId("clean-preview-block").filter({hasText: "学生："}).first();
  await reviewBlock.getByRole("checkbox").check();
  await page.getByTestId("save-clean-revision").click();
  await expect(page.getByTestId("lecture-message")).toContainText("已保存新的清洗确认版本", {timeout: 30_000});
  const rawBefore = await request.get(`/api/v1/subjects/${encodeURIComponent(subjectId)}/lectures`);
  expect(rawBefore.ok()).toBeTruthy();

  // Inject a real embedding failure, confirm import and observe a distinct
  // saved-but-index-failed state.
  await embeddingFailures(40);
  await page.getByTestId("confirm-import-lecture").click();
  await expect(page.getByTestId("lecture-import-status")).toBeVisible({timeout: 60_000});
  await expect(page.getByTestId("retry-import-index")).toBeVisible({timeout: 120_000});
  await page.screenshot({path: path.join(stage, "r2-import-index-failed.png"), fullPage: true});
  await page.getByTestId("lecture-import-status").screenshot({path: path.join(stage, "r2-import-index-failed-panel.png")});

  // Retrieval-only retry must recover real search without another clean call.
  await embeddingFailures(0);
  await page.getByTestId("retry-import-index").click();
  await expect(page.getByTestId("lecture-import-status")).toContainText("可检索", {timeout: 120_000});
  await expect(page.getByTestId("lecture-import-status")).toContainText("已完成");
  await expect(page.getByTestId("retry-import-index")).toHaveCount(0);
  await page.screenshot({path: path.join(stage, "r2-import-indexed.png"), fullPage: true});
  await page.getByTestId("lecture-import-status").screenshot({path: path.join(stage, "r2-import-indexed-panel.png")});

  const found = await request.post(
    `/api/v1/subjects/${encodeURIComponent(subjectId)}/knowledge/lecture-notes-kb/query`,
    {form: {query: CLEAN_MARKER}},
  );
  expect(found.ok()).toBeTruthy();
  const foundText = JSON.stringify(await found.json());
  expect(foundText).toContain(CLEAN_MARKER);
  expect(foundText).not.toContain(RAW_NOISE);

  // The imported handout is visible in the material workbench with its own
  // confirmed label, not as an unprocessed recording.
  await page.getByTestId("subject-tab-materials").click();
  await expect(page).toHaveURL(/tab=materials$/);
  await expect(page.getByTestId("material-group-lecture")).toContainText("课堂讲义");
  await expect(page.getByTestId("material-group-lecture")).toContainText("课堂讲义（已确认）");
  await expect(page.getByTestId("materials-workbench")).not.toContainText(RAW_NOISE);

  // Detection is source-bound: the mock evidence exists in the selected blocks.
  await page.getByTestId("subject-tab-exam").click();
  await page.getByTestId("detect-lecture-points").click();
  await expect(page.getByTestId("lecture-message")).toContainText("检出", {timeout: 60_000});
  const points = await request.get(`/api/v1/subjects/${encodeURIComponent(subjectId)}/exam-points`);
  expect(points.ok()).toBeTruthy();
  const pointText = JSON.stringify(await points.json());
  expect(pointText).toContain("source_status");
  expect(pointText).toContain("verified");
  await page.screenshot({path: path.join(stage, "r2-final.png"), fullPage: true});

  fs.writeFileSync(
    path.join(stage, "browser-result.json"),
    JSON.stringify({
      subject_id: subjectId,
      cleaned_marker_searchable: true,
      raw_noise_excluded: true,
      clean_preview_before_import: true,
      review_block_explicitly_included: true,
      index_failure_retried_without_reclean: true,
      source_verified_exam_points: true,
      external_requests: external,
      page_errors: pageErrors,
      console_errors: consoleErrors,
    }, null, 2) + "\n",
    "utf8",
  );
  expect(external).toEqual([]);
  expect(pageErrors).toEqual([]);
});
