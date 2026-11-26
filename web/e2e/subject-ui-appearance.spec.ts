import { expect, test, type APIRequestContext, type Page } from "@playwright/test";
import crypto from "node:crypto";
import fs from "node:fs";
import path from "node:path";

const stage = process.env.S15_EVIDENCE_DIR!;
const bootstrap = JSON.parse(fs.readFileSync(process.env.S15_BOOTSTRAP_FILE!, "utf8"));
const allowedHosts = new Set(
  [bootstrap.web_port, bootstrap.backend_port, bootstrap.model_port].map(port => `127.0.0.1:${port}`),
);

const TEXT = [
  "知识点：条件概率",
  "",
  "例1 APPEAR-Q1 计算 $\\int_0^1 \\sum_{n=1}^{50} \\frac{x^n}{n!}\\,dx + \\frac{a_1+b_1+c_1+d_1+e_1+f_1+g_1+h_1}{1+\\alpha^2+\\beta^2+\\gamma^2+\\delta^2}$。",
  "",
  "答案：$\\frac{1}{3}$，并代入条件概率定义。",
  "",
  "解析：先逐项积分，再使用条件概率公式。",
].join("\n\n");

const LECTURE = [
  "知识点：条件概率",
  "老师：这里用长公式说明条件概率的来源。",
  "老师：例2 APPEAR-LECTURE-Q 求 P(A|B)。",
  "老师：这个例子在下一次课继续。",
].join("\n\n");

function observe(page: Page): string[] {
  const errors: string[] = [];
  page.on("pageerror", error => errors.push(error.message));
  return errors;
}

async function guard(page: Page): Promise<void> {
  await page.route("**/*", async route => {
    const url = new URL(route.request().url());
    if (["data:", "blob:"].includes(url.protocol) || allowedHosts.has(url.host)) await route.continue();
    else await route.abort();
  });
}

async function createSubject(request: APIRequestContext, name: string): Promise<string> {
  const created = await request.post("/api/v1/subjects", {
    multipart: {name, term: "2026秋", description: "UI-3 appearance matrix"},
  });
  expect(created.ok()).toBeTruthy();
  return (await created.json()).subject.id as string;
}

async function waitJob(request: APIRequestContext, base: string, jobId: string, timeout = 300_000): Promise<any> {
  const started = Date.now();
  while (Date.now() - started < timeout) {
    const response = await request.get(`${base}/jobs/${encodeURIComponent(jobId)}`);
    expect(response.ok()).toBeTruthy();
    const job = (await response.json()).job;
    if (["completed", "failed", "cancelled", "interrupted"].includes(job.status)) return job;
    await new Promise(resolve => setTimeout(resolve, 700));
  }
  throw new Error(`job ${jobId} did not finish`);
}

async function setLanguage(page: Page, language: "zh" | "en"): Promise<void> {
  await page.goto("/settings/appearance");
  const label = language === "zh" ? "中文" : "English";
  const button = page.getByRole("button", {name: label, exact: true}).first();
  if (await button.isVisible().catch(() => false)) await button.click();
  await expect(page.locator("html")).toHaveAttribute("lang", language);
  await page.waitForTimeout(500);
}

async function applyTheme(page: Page, theme: string): Promise<void> {
  await page.evaluate(value => {
    document.documentElement.classList.remove("dark", "theme-glass", "theme-snow");
    if (value === "dark") document.documentElement.classList.add("dark");
    if (value === "default") document.documentElement.classList.add("theme-snow");
    if (value === "glass") document.documentElement.classList.add("dark", "theme-glass");
  }, theme);
}

async function noPageOverflow(page: Page): Promise<boolean> {
  return page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth + 1);
}

async function contrast(page: Page): Promise<number> {
  return page.evaluate(() => {
    const text = document.querySelector('[data-testid="study-question-detail"] .katex') as HTMLElement | null;
    if (!text) return 0;
    const parse = (value: string): number[] => {
      const hex = value.trim().match(/^#([0-9a-f]{3}|[0-9a-f]{6})$/i);
      if (hex) {
        const expanded = hex[1].length === 3 ? hex[1].split("").map(ch => ch + ch).join("") : hex[1];
        return [0, 2, 4].map(index => parseInt(expanded.slice(index, index + 2), 16)).concat(1);
      }
      const match = value.match(/rgba?\(([^)]+)\)/);
      if (!match) return [0, 0, 0, 0];
      const parts = match[1].split(",").map(Number);
      return [parts[0], parts[1], parts[2], parts[3] ?? 1];
    };
    const mix = (fg: number[], bg: number[]): number[] => {
      const alpha = fg[3];
      return [0, 1, 2].map(index => fg[index] * alpha + bg[index] * (1 - alpha));
    };
    let background = parse(getComputedStyle(document.documentElement).getPropertyValue("--background"));
    if (background[3] === 0) background = parse(getComputedStyle(document.body).backgroundColor);
    if (background[3] === 0) background = [255, 255, 255, 1];
    background = mix(background, [255, 255, 255, 1]);
    const foreground = mix(parse(getComputedStyle(text).color), background);
    const linear = (channel: number) => {
      const value = channel / 255;
      return value <= 0.03928 ? value / 12.92 : ((value + 0.055) / 1.055) ** 2.4;
    };
    const luminance = (rgb: number[]) => 0.2126 * linear(rgb[0]) + 0.7152 * linear(rgb[1]) + 0.0722 * linear(rgb[2]);
    const a = luminance(foreground);
    const b = luminance(background);
    return (Math.max(a, b) + 0.05) / (Math.min(a, b) + 0.05);
  });
}

test("UI-3 four themes, three widths and both languages with real study, lecture and wrong-answer content", async ({page, request}) => {
  test.setTimeout(1_500_000);
  const pageErrors = observe(page);
  await guard(page);
  const subjectId = await createSubject(request, "UI-3 外观矩阵");
  const base = `/api/v1/subjects/${encodeURIComponent(subjectId)}`;
  const catalog = await (await request.get(base)).json();
  const uploaded = await request.post(`${base}/materials/upload`, {
    multipart: {
      files: {name: "ui3-appearance.txt", mimeType: "text/plain", buffer: Buffer.from(TEXT, "utf8")},
      kind: "textbook",
      request_id: crypto.randomUUID(),
      expected_revision: catalog.revision,
    },
  });
  expect(uploaded.ok()).toBeTruthy();
  const material = (await uploaded.json()).materials[0];
  const studyStatus = await (await request.get(`${base}/study-index/status`)).json();
  const study = await request.post(`${base}/study-index/jobs`, {
    data: {
      request_id: crypto.randomUUID(),
      expected_revision: studyStatus.revision,
      material_ids: [material.material_id],
      mode: "build",
      allow_quality_review: false,
    },
  });
  expect(study.status()).toBe(202);
  expect((await waitJob(request, base, (await study.json()).job.job_id)).status).toBe("completed");

  const lectures = await (await request.get(`${base}/lectures`)).json();
  const registered = await request.post(`${base}/lectures`, {
    data: {
      request_id: crypto.randomUUID(),
      expected_revision: lectures.revision,
      origin: "paste",
      text: LECTURE,
      title: "UI-3 外观课堂",
    },
  });
  expect(registered.status()).toBe(201);

  const wrong = await request.post(`${base}/wrong-book`, {
    form: {
      question: "UI3-APPEAR-WRONG 题干 $a^2+b^2=c^2$，求积分 $\\int_0^1 x\\,dx$。",
      kp: "条件概率",
      answer: "答案：$\\frac{1}{2}$",
    },
  });
  expect(wrong.ok()).toBeTruthy();

  const themes = ["default", "cream", "dark", "glass"] as const;
  const widths = [1440, 1024, 390] as const;
  const languages = ["zh", "en"] as const;
  const matrix: Array<{theme: string; width: number; language: string; view: string; contrast: number}> = [];
  const screenshots = path.join(stage, "appearance");
  fs.mkdirSync(screenshots, {recursive: true});

  for (const language of languages) {
    await setLanguage(page, language);
    for (const theme of themes) {
      for (const width of widths) {
        await page.setViewportSize({width, height: width === 390 ? 844 : 1000});
        await page.goto(`/subjects/${encodeURIComponent(subjectId)}?tab=study`);
        await expect(page.getByTestId("study-index-panel")).toBeVisible({timeout: 60_000});
        await page.getByTestId("subject-shell").evaluate(node => { node.scrollTop = 0; });
        await applyTheme(page, theme);
        await page.getByTestId("study-tab-questions").click();
        const question = page.getByTestId("study-question-row").filter({hasText: "APPEAR-Q1"}).first();
        await expect(question).toBeVisible({timeout: 60_000});
        await question.click();
        const detail = page.getByTestId("study-question-detail");
        await expect(detail).toContainText("APPEAR-Q1");
        await expect(detail.locator(".katex").first()).toBeVisible({timeout: 60_000});
        await expect(detail.locator("div.overflow-x-auto").first()).toHaveCSS("overflow-x", "auto");
        expect(await noPageOverflow(page)).toBe(true);
        const ratio = await contrast(page);
        expect(ratio).toBeGreaterThanOrEqual(4.5);
        await page.screenshot({path: path.join(screenshots, `${theme}-${language}-${width}-study.png`), fullPage: true});
        matrix.push({theme, width, language, view: "study", contrast: Number(ratio.toFixed(2))});

        await page.goto(`/subjects/${encodeURIComponent(subjectId)}?tab=exam`);
        await expect(page.getByTestId("lecture-workspace")).toBeVisible({timeout: 60_000});
        await page.getByTestId("subject-shell").evaluate(node => { node.scrollTop = 0; });
        if (width === 390) {
          await page.getByTestId("registered-lecture").first().click();
        }
        await expect(page.getByTestId("lecture-title")).toBeVisible({timeout: 60_000});
        await expect(page.getByTestId("lecture-title")).toHaveText("UI-3 外观课堂", {timeout: 60_000});
        await page.getByTestId("lecture-detail").scrollIntoViewIfNeeded();
        await applyTheme(page, theme);
        await expect(page.getByTestId("lecture-raw-text")).toContainText("条件概率");
        const lectureText = page.getByTestId("lecture-raw-text");
        const color = await lectureText.evaluate(node => getComputedStyle(node).color);
        expect(color).not.toBe("rgba(0, 0, 0, 0)");
        expect(await noPageOverflow(page)).toBe(true);
        await page.screenshot({path: path.join(screenshots, `${theme}-${language}-${width}-lecture.png`), fullPage: true});
        matrix.push({theme, width, language, view: "lecture", contrast: 0});

        await page.goto(`/subjects/${encodeURIComponent(subjectId)}?tab=wrong`);
        await expect(page.getByTestId("wrongbook-panel")).toBeVisible({timeout: 60_000});
        await page.getByTestId("subject-shell").evaluate(node => { node.scrollTop = 0; });
        await applyTheme(page, theme);
        await expect(page.getByTestId("wrong-entry")).toContainText("APPEAR-WRONG");
        await expect(page.getByTestId("wrong-entry").locator(".katex").first()).toBeVisible({timeout: 60_000});
        expect(await noPageOverflow(page)).toBe(true);
        await page.screenshot({path: path.join(screenshots, `${theme}-${language}-${width}-wrong.png`), fullPage: true});
        matrix.push({theme, width, language, view: "wrong", contrast: 0});
      }
    }
  }

  const labels = {
    zh: {exam: "课堂录音", study: "学习索引", wrong: "错题集"},
    en: {exam: "Lecture recordings", study: "Study index", wrong: "Wrong answers"},
  };
  for (const language of languages) {
    await setLanguage(page, language);
    await page.goto(`/subjects/${encodeURIComponent(subjectId)}?tab=study`);
    await expect(page.getByTestId("subject-tab-study")).toHaveText(labels[language].study);
    await expect(page.getByTestId("subject-tab-exam")).toHaveText(labels[language].exam);
    await expect(page.getByTestId("subject-tab-wrong")).toHaveText(labels[language].wrong);
  }

  fs.writeFileSync(path.join(stage, "ui3-appearance-result.json"), JSON.stringify({
    subject_id: subjectId,
    matrix,
    screenshots: matrix.length,
    themes,
    widths,
    languages,
    page_overflow: false,
    page_errors: pageErrors,
  }, null, 2));
  expect(pageErrors).toEqual([]);
});
