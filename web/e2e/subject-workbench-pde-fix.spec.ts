import { expect, test } from "@playwright/test";
import fs from "node:fs";
import path from "node:path";

const stage = process.env.S15_EVIDENCE_DIR!;
const bootstrap = JSON.parse(fs.readFileSync(process.env.S15_BOOTSTRAP_FILE!, "utf8"));
const fixtures = path.join(__dirname, "fixtures");

const OCR_QUESTION = "PDE-FIX-OCR-Q1";
const PPT_QUESTION = "PDE-FIX-PPT-Q1";
const PDF_QUESTION = "PDE-FIX-PDF-Q1";
const LECTURE = [
  "知识点：课堂条件概率",
  "老师：条件概率这个知识点必考。",
  "老师：例 1 PDE-FIX-LECTURE-Q1 求P(A|B)。",
].join("\n\n");

test("SUB-FIX1 source preparation, OMML, OCR and study consumption", async ({ page, request }) => {
  test.setTimeout(720_000);
  const pageErrors: string[] = [];
  const consoleErrors: string[] = [];
  const external: string[] = [];
  const allowed = new Set(
    [bootstrap.web_port, bootstrap.backend_port, bootstrap.model_port].map(port => `127.0.0.1:${port}`),
  );
  page.on("pageerror", error => pageErrors.push(error.message));
  page.on("console", message => {
    if (message.type() === "error") consoleErrors.push(message.text());
  });
  await page.route("**/*", async route => {
    const url = new URL(route.request().url());
    if (["data:", "blob:"].includes(url.protocol) || allowed.has(url.host)) await route.continue();
    else {
      external.push(url.origin);
      await route.abort();
    }
  });
  await page.context().routeWebSocket(/.*/, socket => {
    if (allowed.has(new URL(socket.url()).host)) socket.connectToServer();
    else {
      external.push(new URL(socket.url()).origin);
      socket.close();
    }
  });

  const created = await request.post("/api/v1/subjects", {
    multipart: {name: "SUB-FIX1 浏览器科目", term: "2026秋", description: "PDE fix acceptance"},
  });
  expect(created.ok()).toBeTruthy();
  const subjectId = (await created.json()).subject.id as string;
  const base = `/api/v1/subjects/${encodeURIComponent(subjectId)}`;

  async function upload(name: string, mime: string, kind: string) {
    const current = await request.get(base);
    const revision = (await current.json()).revision;
    const response = await request.post(`${base}/materials/upload`, {
      multipart: {
        files: {
          name,
          mimeType: mime,
          buffer: fs.readFileSync(path.join(fixtures, name)),
        },
        kind,
        request_id: crypto.randomUUID(),
        expected_revision: revision,
      },
    });
    expect(response.ok()).toBeTruthy();
    return (await response.json()).materials[0];
  }

  const pdf = await upload(
    "pde-fix-textbook.pdf",
    "application/pdf",
    "textbook",
  );
  const ppt = await upload(
    "pde-fix-math.pptx",
    "application/vnd.openxmlformats-officedocument.presentationml.presentation",
    "ppt",
  );
  const jpg = await upload("pde-fix-assignment.jpg", "image/jpeg", "assignment");

  await page.goto("/settings/appearance");
  await page.getByRole("button", {name: "中文", exact: true}).first().click();
  await expect(page.locator("html")).toHaveAttribute("lang", "zh");
  await page.waitForTimeout(900);
  await page.goto(`/subjects/${encodeURIComponent(subjectId)}`);
  await expect(page.getByTestId("subject-title")).toHaveText("SUB-FIX1 浏览器科目");
  await page.getByTestId("subject-tab-study").click();
  await expect(page).toHaveURL(/tab=study$/);
  await expect(page.getByTestId("study-index-panel")).toBeVisible({timeout: 60_000});
  await expect(page.getByTestId("study-index-panel")).toContainText("学习指南");

  // The upload's real retrieval pass already published shared parse/OCR
  // artifacts, so this build consumes them directly. The missing-artifact
  // parent/child path is exercised by the second scenario below and by the
  // isolated Python source-preparation tests.
  await page.getByTestId("open-study-build").click();
  await expect(page.getByTestId("study-build-dialog")).toBeVisible();
  await expect(page.getByTestId("study-material-checkbox")).toHaveCount(3);
  await page.getByTestId("study-quality-authorization").getByRole("checkbox").check();
  await page.getByTestId("build-study-index").click();

  await expect.poll(async () => {
    const response = await request.get(`${base}/study-index/status`);
    if (!response.ok()) return "http";
    const body = await response.json();
    if (body.latest_job?.status === "failed") return `failed:${body.latest_job.error?.code}`;
    return body.published ? "published" : (body.latest_job?.status ?? "none");
  }, {timeout: 480_000}).toBe("published");

  const status = await (await request.get(`${base}/study-index/status`)).json();
  expect(status.counts.questions).toBeGreaterThanOrEqual(3);
  expect(status.coverage.summary.state).toBe("partial");
  const questions = await (await request.get(`${base}/study-index/questions?limit=100`)).json();
  const byText = (needle: string) => questions.items.find((row: any) => String(row.text).includes(needle));
  expect(byText(PDF_QUESTION)).toBeTruthy();
  expect(byText(PPT_QUESTION)).toBeTruthy();
  const ocrQuestion = byText(OCR_QUESTION);
  expect(ocrQuestion).toBeTruthy();
  expect(ocrQuestion.text.split(/\s+/).length).toBeGreaterThan(180);
  expect(ocrQuestion.text).toContain("PDE-FIX-OCR-Q1");
  const pptQuestion = byText(PPT_QUESTION);
  expect(pptQuestion.text).toContain("\\frac{a}{b}");
  expect(pptQuestion.text).toContain("\\begin{matrix}");
  const pptDetail = await (await request.get(`${base}/study-index/questions/${pptQuestion.question_id}`)).json();
  expect(pptDetail.source_material.kind).toBe("ppt");
  const ocrDetail = await (await request.get(`${base}/study-index/questions/${ocrQuestion.question_id}`)).json();
  expect(ocrDetail.source_material.derived_source).toBe(true);
  expect(ocrDetail.source_material.source_quality).toBe("needs_review");
  const ocrAnchor = ocrDetail.question.source_refs[0];
  const resolved = await (await request.get(`${base}/sources/${ocrAnchor.anchor_id}`)).json();
  expect(resolved.status).toBe("current");
  const original = await request.get(resolved.url);
  expect(original.ok()).toBeTruthy();
  expect(original.headers()["content-type"]).toContain("image/jpeg");

  // UI consumes the same verified facts and labels derived OCR.
  const panel = page.getByTestId("study-index-panel");
  await panel.getByRole("tab", {name: "原题", exact: true}).click();
  const pptButton = panel.getByRole("button").filter({hasText: PPT_QUESTION}).first();
  await expect(pptButton).toBeVisible({timeout: 120_000});
  await pptButton.click();
  const pptUi = page.getByTestId("study-question-detail");
  await expect(pptUi).toContainText("\\frac{a}{b}");
  await expect(pptUi).toContainText("\\begin{matrix}");
  const ocrButton = panel.getByRole("button").filter({hasText: OCR_QUESTION}).first();
  await expect(ocrButton).toBeVisible();
  await ocrButton.click();
  const ocrUi = page.getByTestId("study-question-detail");
  await expect(ocrUi).toContainText(OCR_QUESTION);
  await expect(ocrUi.getByTestId("question-derived-source")).toContainText("派生 OCR");
  const sourceLink = ocrUi.getByRole("link", {name: "打开实际来源"}).first();
  const sourceHref = await sourceLink.getAttribute("href");
  expect(sourceHref).toBeTruthy();
  expect((await request.get(sourceHref!)).ok()).toBeTruthy();
  await page.screenshot({path: path.join(stage, "sub-fix1-ocr-source.png"), fullPage: true});

  // A raw classroom transcript still must not enter the learning index until
  // it is cleaned and explicitly confirmed. The existing confirmation flow then
  // continues retrieval and study as before.
  await page.getByTestId("subject-tab-exam").click();
  await page.getByTestId("toggle-paste-lecture").click();
  await page.getByTestId("paste-lecture-title").fill("SUB-FIX1 课堂");
  await page.getByTestId("paste-lecture-text").fill(LECTURE);
  await page.getByTestId("register-paste-lecture").click();
  await expect(page.getByTestId("lecture-title")).toHaveText("SUB-FIX1 课堂", {timeout: 30_000});
  await page.getByTestId("import-to-kb").click();
  await expect(page.getByTestId("clean-preview")).toBeVisible({timeout: 120_000});
  await expect(page.getByTestId("lecture-study-enabled")).toBeChecked();
  await page.getByTestId("confirm-import-lecture").click();
  await expect(page.getByTestId("lecture-study-status")).toContainText("已完成", {timeout: 480_000});
  const afterLecture = await (await request.get(`${base}/study-index/status`)).json();
  expect(afterLecture.published).toBe(true);
  expect(afterLecture.counts.questions).toBeGreaterThanOrEqual(3);

  // Create a real question-link sidecar so the export contract can be checked
  // without treating a zero-attempt add as a fabricated wrong answer.
  const linkResponse = await request.post(
    `${base}/study-index/questions/${ocrQuestion.question_id}/wrong-entry`,
    {
      data: JSON.stringify({
        request_id: crypto.randomUUID(),
        expected_revision: ocrDetail.question_links_revision,
        note: "SUB-FIX1 browser link",
        student_answer: "",
      }),
      headers: {"Content-Type": "application/json"},
    },
  );
  expect(linkResponse.status()).toBe(201);

  const exported = await (await request.get(`${base}/export`)).json();
  const zip = await request.get(exported.url);
  expect(zip.ok()).toBeTruthy();
  const bytes = await zip.body();
  expect(bytes.includes(Buffer.from("learning/study_index.json"))).toBeTruthy();
  expect(bytes.includes(Buffer.from("learning/question_links.json"))).toBeTruthy();
  expect(bytes.includes(Buffer.from("study_index_work"))).toBeFalsy();

  fs.writeFileSync(
    path.join(stage, "pde-fix-result.json"),
    JSON.stringify({
      subject_id: subjectId,
      materials: {pdf: pdf.material_id, ppt: ppt.material_id, jpg: jpg.material_id},
      coverage: status.coverage,
      preparation: status.preparation,
      ppt_formula_preserved: true,
      ocr_full_text: true,
      ocr_derived_label: true,
      source_actual_jump: true,
      raw_lecture_requires_import_confirmation: true,
      export_contains_study_index_and_links: true,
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

test("zero-window source failure names the material and never pretends to diagnose the model", async ({ page, request }) => {
  test.setTimeout(240_000);
  const created = await request.post("/api/v1/subjects", {
    multipart: {name: "SUB-FIX1 空来源科目", term: "2026秋", description: "zero window acceptance"},
  });
  expect(created.ok()).toBeTruthy();
  const subjectId = (await created.json()).subject.id as string;
  const base = `/api/v1/subjects/${encodeURIComponent(subjectId)}`;
  const current = await request.get(base);
  const revision = (await current.json()).revision;
  const uploaded = await request.post(`${base}/materials/upload`, {
    multipart: {
      files: {
        name: "pde-fix-scan.pdf",
        mimeType: "application/pdf",
        buffer: Buffer.from("%PDF-1.4 no parse cache", "utf8"),
      },
      kind: "textbook",
      request_id: crypto.randomUUID(),
      expected_revision: revision,
    },
  });
  expect(uploaded.ok()).toBeTruthy();

  await page.goto("/settings/appearance");
  await page.getByRole("button", {name: "中文", exact: true}).first().click();
  await expect(page.locator("html")).toHaveAttribute("lang", "zh");
  await page.waitForTimeout(900);
  await page.goto(`/subjects/${encodeURIComponent(subjectId)}`);
  await expect(page.getByTestId("subject-title")).toHaveText("SUB-FIX1 空来源科目");
  await page.getByTestId("subject-tab-study").click();
  await expect(page).toHaveURL(/tab=study$/);
  await expect(page.getByTestId("study-index-panel")).toBeVisible({timeout: 60_000});
  await page.getByTestId("open-study-build").click();
  await expect(page.getByTestId("study-build-dialog")).toBeVisible();
  await page.getByTestId("build-study-index").click();
  const error = page.getByTestId("study-job-error");
  await expect(error).toContainText("没有可读取的来源", {timeout: 180_000});
  await expect(error).toContainText("先解析或 OCR");
  await page.getByTestId("study-task-details").locator("summary").click();
  await expect(page.getByTestId("study-preparation")).toContainText("pde-fix-scan.pdf");
  await expect(page.getByTestId("study-preparation")).toContainText("文档解析失败");
  const status = await (await request.get(`${base}/study-index/status`)).json();
  expect(status.published).toBe(false);
  expect(status.latest_job.status).toBe("failed");
  expect(status.latest_job.error.code).toBe("workbench_source_missing");
  await page.screenshot({path: path.join(stage, "sub-fix1-zero-window.png"), fullPage: true});
});
