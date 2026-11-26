import {expect, test, type APIRequestContext, type Page} from "@playwright/test";
import {randomUUID} from "node:crypto";
import path from "node:path";
import fs from "node:fs";

function modelPosts() {
  const log = path.join(process.env.S15_EVIDENCE_DIR!, "run-logs", "good-model.jsonl");
  const posts = fs.readFileSync(log, "utf8").trim().split("\n").filter(Boolean).map(line => JSON.parse(line)).filter(row => row.method === "POST");
  return {total: posts.length, chat: posts.filter(row => row.url.includes("chat/completions")).length,
    embedding: posts.filter(row => row.url.includes("embeddings")).length, asr: posts.filter(row => /transcri|speech|audio/.test(row.url)).length};
}

async function assertNoTasks(request: APIRequestContext, base: string, label: string, before: ReturnType<typeof modelPosts>) {
  const jobs = (await (await request.get(`${base}/jobs?limit=100`)).json()).items;
  expect(jobs).toHaveLength(0);
  const after = modelPosts();
  expect(after).toEqual(before);
  fs.writeFileSync(path.join(process.env.S15_EVIDENCE_DIR!, `dl01-${label}-no-tasks.json`), JSON.stringify({before, after, jobs: 0, model_post_delta: after.total - before.total}, null, 2));
}

async function fixture(request: APIRequestContext, titles: string[]) {
  const response = await request.post("/api/v1/subjects", {multipart: {name: "DL-01 隔离课时验收"}});
  expect(response.ok()).toBeTruthy();
  const sid = (await response.json()).subject.id as string;
  const base = `/api/v1/subjects/${encodeURIComponent(sid)}`;
  const recordings: any[] = [];
  for (const title of titles) {
    const page = await (await request.get(`${base}/lectures`)).json();
    const created = await request.post(`${base}/lectures`, {data: {origin: "paste", request_id: randomUUID(), expected_revision: page.revision, title, text: "同样的文本仍属于不同录音。老师：这里只是说明。"}});
    expect(created.status(), await created.text()).toBe(201);
    recordings.push(await created.json());
  }
  return {sid, base, recordings};
}

async function chinese(page: Page) {
  await page.goto("/settings/appearance");
  await page.getByRole("button", {name: "中文", exact: true}).first().click();
  await expect(page.locator("html")).toHaveAttribute("lang", "zh");
}

async function createLesson(page: Page, title: string) {
  await page.getByTestId("create-lesson").click();
  await page.getByTestId("lesson-title-input").fill(title);
  await page.getByTestId("save-lesson").click();
  await expect(page.getByTestId("lesson-editor")).toHaveCount(0);
  const selected = page.getByTestId("lesson-select").filter({hasText: title});
  await expect(selected).toHaveAttribute("aria-pressed", "true");
  return (await selected.getAttribute("data-lesson-id"))!;
}

async function memberIds(page: Page) {
  return page.getByTestId("lesson-member").evaluateAll(rows => rows.map(row => row.getAttribute("data-lecture-id")));
}

test("DL-01 legacy projection, ordered grouping, move, remove and dissolution preserve recordings", async ({page, request}) => {
  test.setTimeout(180_000);
  const before = modelPosts();
  const {sid, base, recordings} = await fixture(request, ["片段一", "片段二", "很长的录音文件名_课堂录音_第三个片段_需要完整区分的来源.m4a", "另一课的录音"]);
  const initial = await (await request.get(`${base}/lessons`)).json();
  expect(initial.projection_only).toBe(true);
  expect(initial.items).toHaveLength(4);
  const protectedVersions = recordings.map(row => [row.lecture_id, row.raw_revision, row.raw_sha256]);
  const taskWrites: string[] = [];
  page.on("request", event => {
    if (event.method() !== "GET" && /\/(?:clean-jobs|emphasis-jobs|index-jobs|study-index\/jobs|retrieval-index\/jobs)/.test(new URL(event.url()).pathname)) taskWrites.push(event.url());
  });
  await chinese(page);
  await page.goto(`/subjects/${sid}?tab=exam`);
  await expect(page.getByTestId("lesson-select")).toHaveCount(4);
  await expect(page.getByTestId("lesson-projection-note")).toBeVisible();
  await expect(page.getByTestId("lecture-title")).toHaveText(initial.items[0].title);
  const target = await createLesson(page, "第一课 · 合并录音");
  await expect(page.getByTestId("lesson-select")).toHaveCount(5);
  await expect(page.getByTestId("lesson-projection-note")).toHaveCount(0);
  // Release three compatibility groups using the same public commands that the
  // UI uses. The first explicit UI write has already materialized all four.
  for (const original of initial.items.filter((row: any) => recordings.slice(0, 3).some(recording => recording.lecture_id === row.members[0].lecture_id))) {
    const current = await (await request.get(`${base}/lessons/${original.lesson_id}`)).json();
    const removed = await request.post(`${base}/lessons/${original.lesson_id}/dissolve`, {data: {request_id: randomUUID(), expected_revision: current.lesson.revision, expected_collection_revision: current.collection_revision}});
    expect(removed.ok(), await removed.text()).toBeTruthy();
  }
  await page.getByTestId("refresh-lectures").click();
  await expect(page.getByTestId("ungrouped-recording")).toHaveCount(3);
  await page.locator(`[data-testid="lesson-select"][data-lesson-id="${target}"]`).click();
  const ids = await page.getByTestId("ungrouped-recording").evaluateAll(rows => rows.map(row => row.getAttribute("data-lecture-id")) as string[]);
  for (const row of await page.getByTestId("ungrouped-recording").all()) await row.getByRole("checkbox").check();
  await page.getByTestId("add-lesson-members").click();
  await expect(page.getByTestId("lesson-member")).toHaveCount(3);
  await expect.poll(() => memberIds(page)).toEqual(ids);
  await page.getByTestId("lesson-member").nth(2).getByTestId("lesson-member-up").focus();
  await page.keyboard.press("Enter");
  await expect.poll(() => memberIds(page)).toEqual([ids[0], ids[2], ids[1]]);
  await page.getByTestId("lesson-member").nth(2).dragTo(page.getByTestId("lesson-member").first());
  await expect.poll(() => memberIds(page)).toEqual([ids[1], ids[0], ids[2]]);
  await page.getByTestId("refresh-lectures").click();
  await expect.poll(() => memberIds(page)).toEqual([ids[1], ids[0], ids[2]]);
  await page.getByTestId("lesson-member").first().getByTestId("remove-lesson-member").click();
  await expect(page.getByTestId("lesson-member")).toHaveCount(2);
  await page.getByTestId("ungrouped-recording").getByRole("checkbox").check();
  await page.getByTestId("add-lesson-members").click();
  await expect.poll(() => memberIds(page)).toEqual([ids[0], ids[2], ids[1]]);
  await page.getByTestId("edit-lesson").click();
  await page.getByTestId("lesson-title-input").fill("第一课 · 已核对");
  await page.getByTestId("lesson-date-input").fill("2026-11-15");
  await page.getByTestId("lesson-note-input").fill("我的备注，不是老师原话。");
  await page.getByTestId("save-lesson").click();
  await expect(page.getByTestId("lesson-note")).toHaveText("我的备注，不是老师原话。");
  await expect(page.getByTestId("asr-job-panel")).toHaveCount(1);
  await page.screenshot({path: path.join(process.env.S15_EVIDENCE_DIR!, "dl01-desktop-order.png"), fullPage: true});
  const destination = await createLesson(page, "第二课 · 移动目标");
  await page.locator(`[data-testid="lesson-select"][data-lesson-id="${target}"]`).click();
  await page.getByTestId("lesson-member").last().getByTestId("move-lesson-member").click();
  await page.getByTestId("lesson-move-target").selectOption(destination);
  await page.getByTestId("confirm-move-lesson-member").click();
  await expect(page.getByTestId("lesson-member")).toHaveCount(2);
  const moved = await (await request.get(`${base}/lessons/${destination}`)).json();
  expect(moved.lesson.members.map((row: any) => row.lecture_id)).toEqual([ids[1]]);
  await page.getByTestId("dissolve-lesson").click();
  await expect(page.getByTestId("dissolve-lesson-confirm")).toContainText("原音频、转写、整理稿和历史任务都会保留");
  await page.getByTestId("confirm-dissolve-lesson").click();
  await expect(page.locator(`[data-testid="lesson-select"][data-lesson-id="${target}"]`)).toHaveCount(0);
  await expect(page.getByTestId("ungrouped-recording")).toHaveCount(2);
  for (const [id, revision, sha] of protectedVersions) {
    const detail = await (await request.get(`${base}/lectures/${id}`)).json();
    expect(detail.lecture.raw_revision).toBe(revision);
    expect(detail.lecture.raw_sha256).toBe(sha);
    expect(detail.raw.available).toBe(true);
  }
  expect(taskWrites).toEqual([]);
  await assertNoTasks(request, base, "grouping", before);
});

test("DL-01 narrow screen repeated selection and lesson/recording draft guards", async ({page, request}) => {
  test.setTimeout(180_000);
  const before = modelPosts();
  const {sid, base} = await fixture(request, ["第一段", "第二段"]);
  const initial = await (await request.get(`${base}/lessons`)).json();
  await chinese(page);
  await page.setViewportSize({width: 390, height: 844});
  await page.goto(`/subjects/${sid}?tab=exam`);
  await expect(page.getByTestId("lesson-select")).toHaveCount(2);
  await expect(page.getByTestId("lecture-list-pane")).toBeVisible();
  await page.getByTestId("lesson-member").getByTestId("registered-lecture").click();
  await expect(page.getByTestId("lecture-detail-pane")).toBeVisible();
  await page.getByTestId("toggle-raw-editor").click();
  await page.getByTestId("raw-editor-text").fill("尚未保存的录音草稿");
  await page.getByTestId("lecture-back-to-list").click();
  await page.getByTestId("lesson-member").getByTestId("registered-lecture").click();
  await expect(page.getByTestId("raw-editor-text")).toHaveValue("尚未保存的录音草稿");
  await expect(page.getByTestId("subject-draft-leave-dialog")).toHaveCount(0);
  await page.getByTestId("lecture-back-to-list").click();
  await page.getByTestId("lesson-select").nth(1).click();
  await expect(page.getByTestId("subject-draft-leave-dialog")).toBeVisible();
  await page.getByTestId("subject-draft-continue").click();
  await expect(page.getByTestId("lesson-select").first()).toHaveAttribute("aria-pressed", "true");
  await page.getByTestId("lesson-select").nth(1).click();
  await page.getByTestId("subject-draft-discard").click();
  await page.getByTestId("lesson-member").getByTestId("registered-lecture").click();
  await expect(page.getByTestId("lecture-title")).toHaveText(initial.items[1].title);
  await expect(page.getByTestId("raw-editor")).toHaveCount(0);
  await page.getByTestId("lecture-back-to-list").click();
  await page.getByTestId("edit-lesson").click();
  await page.getByTestId("lesson-note-input").fill("未保存的课时备注");
  await page.getByTestId("lesson-select").first().click();
  await expect(page.getByTestId("subject-draft-leave-dialog")).toContainText("课时标题、日期或备注");
  await page.getByTestId("subject-draft-continue").click();
  await expect(page.getByTestId("lesson-note-input")).toHaveValue("未保存的课时备注");
  await page.screenshot({path: path.join(process.env.S15_EVIDENCE_DIR!, "dl01-mobile-draft.png"), fullPage: true});
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBe(true);
  await page.getByTestId("save-lesson").click();
  await expect(page.getByTestId("lesson-editor")).toHaveCount(0);
  await assertNoTasks(request, base, "mobile", before);
});

test("DL-01 stale recording responses stay scoped; audio and unregistered sources remain distinct", async ({page, request}) => {
  test.setTimeout(180_000);
  const before = modelPosts();
  const {sid, base, recordings} = await fixture(request, ["旧录音", "当前录音"]);
  await chinese(page);
  // Availability/source rows are UI fixtures only; grouping and raw text still
  // use the isolated real API. No ASR, model or index task is started.
  await page.route(`**/subjects/${encodeURIComponent(sid)}/lesson-sources?*`, async route => {
    const result = await route.fetch(); const body = await result.json();
    body.items = body.items.map((row: any) => ({...row, origin: "asr", audio_available: false, raw_available: true, source_file_name: "原音频已缺失.m4a"}));
    await route.fulfill({json: body});
  });
  await page.route(`**/subjects/${encodeURIComponent(sid)}/lectures?*`, async route => {
    const result = await route.fetch(); const body = await result.json();
    const source = {source_id: "ui-fixture-asr", origin: "asr", title: "未登记的转写", file_name: "未登记.m4a", asr_job_id: null, file_index: 0, raw_sha256: "", available: true, reason: null, registered_lecture_id: null};
    body.available_sources = [source, {...source, source_id: "already-registered", registered_lecture_id: recordings[0].lecture_id}];
    await route.fulfill({json: body});
  });
  await page.goto(`/subjects/${sid}?tab=exam`);
  await expect(page.getByTestId("lesson-detail")).toContainText("原音频不可用，转写仍可查看");
  await page.getByTestId("lecture-source-list").locator("summary").click();
  await expect(page.getByTestId("lecture-source")).toHaveCount(1);
  await expect(page.getByTestId("lecture-source-list")).toContainText("未登记的转写");
  await page.getByTestId("lesson-select").filter({hasText: "当前录音"}).click();
  await expect(page.getByTestId("lecture-title")).toHaveText("当前录音");
  let release!: () => void;
  let arrived!: () => void;
  const held = new Promise<void>(resolve => {release = resolve;});
  const entered = new Promise<void>(resolve => {arrived = resolve;});
  await page.route(`**/lectures/${recordings[0].lecture_id}`, async route => {const response = await route.fetch(); arrived(); await held; await route.fulfill({response});});
  await page.getByTestId("lesson-select").filter({hasText: "旧录音"}).click();
  await entered;
  await page.getByTestId("lesson-select").filter({hasText: "当前录音"}).click();
  await expect(page.getByTestId("lecture-title")).toHaveText("当前录音");
  release();
  await page.waitForTimeout(300);
  await expect(page.getByTestId("lecture-title")).toHaveText("当前录音");
  await expect(page.getByTestId("detect-lecture-points")).toHaveCount(0);
  await expect(page.getByTestId("lesson-emphasis-start")).toHaveText("提取本课时重点");
  await page.goto("/settings/appearance");
  await page.getByRole("button", {name: "English", exact: true}).first().click();
  await page.goto(`/subjects/${sid}?tab=exam`);
  await expect(page.getByTestId("lesson-select")).toHaveCount(2);
  await expect(page.getByTestId("lecture-title")).toBeVisible();
  await expect(page.getByTestId("create-lesson")).toHaveText("New lesson");
  await expect(page.getByTestId("lesson-ungrouped")).toContainText("Ungrouped · registered recordings");
  await expect(page.getByTestId("lesson-detail")).toContainText("Original audio is unavailable; the transcript can still be viewed");
  await page.screenshot({path: path.join(process.env.S15_EVIDENCE_DIR!, "dl01-english-sources.png"), fullPage: true});
  await assertNoTasks(request, base, "sources", before);
});
