import {expect, test, type APIRequestContext, type Page} from "@playwright/test";
import {randomUUID} from "node:crypto";
import fs from "node:fs";
import path from "node:path";

const stage = () => process.env.S15_EVIDENCE_DIR!;
async function usage(request: APIRequestContext) {
  const origin = process.env.S15_MODEL_ORIGIN!;
  return {llm: (await (await request.get(`${origin}/md/requests`)).json()).requests.length,
    embeddings: (await (await request.get(`${origin}/md/embeddings`)).json()).embeddings.length};
}
async function fixture(request: APIRequestContext, name: string, texts: string[]) {
  const created = await request.post("/api/v1/subjects", {multipart: {name}});
  expect(created.ok()).toBeTruthy();
  const sid = (await created.json()).subject.id as string;
  const base = `/api/v1/subjects/${encodeURIComponent(sid)}`;
  const collection = await (await request.get(`${base}/lessons`)).json();
  const lessonResponse = await request.post(`${base}/lessons`, {data: {request_id: randomUUID(), expected_revision: collection.revision, title: name, note: "用户备注，不作为教师原话"}});
  expect(lessonResponse.status(), await lessonResponse.text()).toBe(201);
  const lesson = (await lessonResponse.json()).lesson;
  const recordings: any[] = [];
  for (const [index, text] of texts.entries()) {
    const revision = (await (await request.get(`${base}/lectures`)).json()).revision;
    const result = await request.post(`${base}/lectures`, {data: {request_id: randomUUID(), expected_revision: revision, origin: "paste", title: `录音 ${index + 1}`, text}});
    expect(result.status(), await result.text()).toBe(201); recordings.push(await result.json());
  }
  const detail = await (await request.get(`${base}/lessons/${lesson.lesson_id}`)).json();
  const added = await request.post(`${base}/lessons/${lesson.lesson_id}/members`, {data: {request_id: randomUUID(), expected_revision: detail.lesson.revision, expected_collection_revision: detail.collection_revision, members: recordings.map(row => ({lecture_id: row.lecture_id}))}});
  expect(added.ok(), await added.text()).toBeTruthy();
  return {sid, base, lesson: (await added.json()).lesson, recordings};
}
async function chinese(page: Page) {
  await page.goto("/settings/appearance");
  await page.getByRole("button", {name: "中文", exact: true}).first().click();
  await expect(page.locator("html")).toHaveAttribute("lang", "zh");
}
async function waitResult(page: Page) {
  await expect(page.getByTestId("lesson-emphasis-result")).toHaveAttribute("data-status", "completed", {timeout: 120_000});
  return page.getByTestId("lesson-emphasis-result").getAttribute("data-job-id");
}
async function assertNoIndex(request: APIRequestContext, base: string) {
  const jobs = (await (await request.get(`${base}/jobs?limit=100`)).json()).items;
  expect(jobs.filter((row: any) => ["retrieval_index", "study_index", "manual_index_build"].includes(row.kind))).toHaveLength(0);
  expect(jobs.filter((row: any) => row.kind === "lecture_clean")).toHaveLength(0);
}

test("DL-02 three recordings publish one reviewed material, then explicitly build both indexes", async ({page, request}) => {
  test.setTimeout(360_000);
  const {sid, base, lesson, recordings} = await fixture(request, "DL02 数理课堂", [
    "知识点：条件概率。\n\n老师：条件概率这个必考。",
    "老师：这里仅说明符号的含义。",
    "老师：知识点：全概率公式很重要。\n\n老师：这种题去年考过，但今年不考。\n\n老师：另一个结论可能考。",
  ]);
  const errors: string[] = []; page.on("pageerror", error => errors.push(error.message));
  await chinese(page); const before = await usage(request);
  await page.goto(`/subjects/${encodeURIComponent(sid)}?tab=exam`);
  const panel = page.getByTestId("lesson-emphasis-panel");
  await expect(panel).toHaveAttribute("data-lesson-id", lesson.lesson_id);
  await expect(page.getByTestId("detect-lecture-points")).toHaveCount(0);
  await expect(panel.getByTestId("lesson-emphasis-start")).toBeEnabled();
  await panel.getByTestId("lesson-emphasis-start").focus(); await page.keyboard.press("Enter");
  const jid = await waitResult(page);
  await expect(page.getByTestId("lesson-publication-status")).toContainText("已保存至资料", {timeout: 30_000});
  const extracted = await (await request.get(`${base}/lesson-emphasis-jobs/${jid}`)).json();
  expect(extracted.coverage.aggregate.successful).toBe(extracted.coverage.aggregate.total_windows);
  expect(extracted.coverage.aggregate.empty_success).toBeGreaterThanOrEqual(1);
  expect(extracted.members.every((member: any) => member.source_kind === "raw")).toBe(true);
  const after = await usage(request);
  expect(after.embeddings).toBe(before.embeddings);
  expect(after.llm - before.llm).toBe(extracted.budget.wire_calls);
  await assertNoIndex(request, base);
  const materials = (await (await request.get(`${base}/materials?limit=100`)).json()).items;
  const material = materials.find((row: any) => row.representation === "lecture_signals");
  expect(material).toBeTruthy(); expect(material.index_state).toBe("not_indexed");
  expect(materials.filter((row: any) => row.representation === "lecture_signals")).toHaveLength(1);
  for (const recording of recordings) {
    const detail = await (await request.get(`${base}/lectures/${recording.lecture_id}`)).json();
    expect(detail.lecture.raw_revision).toBe(recording.raw_revision);
    expect(detail.lecture.clean_revision).toBeFalsy();
  }
  await expect(panel.getByTestId("lesson-evidence-source").first()).toContainText("录音：录音");
  await expect(panel.getByTestId("lesson-evidence-source").first()).toContainText("未定位音频时间");
  const first = panel.getByTestId("lesson-signal").first();
  await first.getByTestId("lesson-signal-confirm").click();
  await expect(first).toHaveAttribute("data-review-state", "confirmed");
  await first.getByTestId("lesson-signal-reject").click();
  await expect(first).toHaveAttribute("data-review-state", "rejected");
  expect(await usage(request)).toEqual(after);
  await page.reload();
  await expect(page.getByTestId("lesson-signal").first()).toHaveAttribute("data-review-state", "rejected");
  expect(await usage(request)).toEqual(after);
  await page.screenshot({path: path.join(stage(), "dl02-extracted-reviewed.png"), fullPage: true});
  await page.goto(`/subjects/${encodeURIComponent(sid)}?tab=materials`);
  const materialRow = page.locator(`[data-testid="material-row"][data-material-id="${material.material_id}"]`);
  await expect(materialRow.getByTestId("material-primary-name")).toContainText("课堂重点与考试提醒");
  await materialRow.getByTestId("material-more").click();
  await expect(page.getByTestId("edit-material-presentation")).toBeVisible();
  await expect(page.getByTestId("open-document-recognition")).toHaveCount(0);
  await page.keyboard.press("Escape");
  await materialRow.getByTestId("preview-material").click();
  await expect(page.getByTestId("preview-text-version")).toBeVisible();
  await expect(page.getByTestId("edit-material-text")).toHaveCount(0);
  await page.getByTestId("material-preview-close").click();
  await page.getByTestId("materials-tools-more").click(); await page.getByTestId("open-index-build").click();
  await expect(page.getByTestId(`index-material-${material.material_id}`)).toBeChecked();
  await page.getByTestId("index-build-start").click();
  await expect(page.getByTestId("index-build-id")).toHaveAttribute("data-status", "completed", {timeout: 120_000});
  const buildId = await page.getByTestId("index-build-id").getAttribute("data-build-id");
  const build = await (await request.get(`${base}/index-builds/${buildId}`)).json();
  expect(build.coverage.retrieval.complete).toBe(1); expect(build.coverage.study.complete).toBe(1);
  expect(build.manifest.filter((entry: any) => entry.material_id === material.material_id)).toHaveLength(1);
  await page.screenshot({path: path.join(stage(), "dl02-manual-index.png"), fullPage: true});
  await page.goto(`/subjects/${encodeURIComponent(sid)}?tab=study`);
  // Published source references remain browsable even when the deterministic
  // model's synthetic concept name has not been promoted to a canonical node.
  const legacyStudy = page.getByTestId("legacy-study-results");
  await expect(legacyStudy).toBeVisible();
  await expect(async () => {
    if (await legacyStudy.getAttribute("open") === null) await legacyStudy.locator(":scope > summary").click();
    await expect(legacyStudy).toHaveAttribute("open", "", {timeout: 1000});
  }).toPass({timeout: 10_000});
  await page.getByTestId("study-tab-concepts").click();
  await page.getByTestId("study-concept-row").first().click();
  const evidence = page.getByTestId("study-lesson-sources").first();
  await expect(evidence).toContainText(lesson.title);
  await expect(evidence).toContainText("未定位音频时间");
  const recordingLink = evidence.getByRole("link").first();
  const recordingUrl = new URL((await recordingLink.getAttribute("href"))!, "http://localhost");
  expect(recordingUrl.searchParams.get("lesson")).toBe(lesson.lesson_id);
  expect(recordings.map(row => row.lecture_id)).toContain(recordingUrl.searchParams.get("lecture"));
  await page.screenshot({path: path.join(stage(), "dl02-index-lesson-source.png"), fullPage: true});
  expect(errors).toEqual([]);
  fs.writeFileSync(path.join(stage(), "dl02-flow.json"), JSON.stringify({lesson_id: lesson.lesson_id, recordings: recordings.map(row => row.lecture_id), material_id: material.material_id, before, after_extraction: after, extracted, build, browser_errors: errors}, null, 2));
});

test("DL-02 partial coverage requires explicit publication and indexing consent; resume reuses empty windows", async ({page, request}) => {
  test.setTimeout(360_000);
  const {sid, base, lesson} = await fixture(request, "DL02 人文课堂", [
    "老师：史料互证这个结论很重要。", "老师：这里介绍文本的出处。", "老师：另一段史料可能考。",
  ]);
  await chinese(page); await page.goto(`/subjects/${encodeURIComponent(sid)}?tab=exam`);
  const panel = page.getByTestId("lesson-emphasis-panel");
  await panel.getByTestId("lesson-emphasis-options").locator("summary").first().click();
  await panel.getByTestId("lesson-emphasis-budget").locator("summary").click();
  await panel.getByTestId("lesson-emphasis-calls").fill("2");
  const before = await usage(request);
  await panel.getByTestId("lesson-emphasis-start").click(); const jid = await waitResult(page);
  const partial = await (await request.get(`${base}/lesson-emphasis-jobs/${jid}`)).json();
  expect(partial.coverage.aggregate.successful).toBe(2); expect(partial.coverage.aggregate.empty_success).toBe(1);
  expect(partial.coverage.state).toBe("partial");
  expect((await usage(request)).llm - before.llm).toBe(2);
  await expect(panel.getByTestId("lesson-publish-partial")).toBeDisabled();
  await panel.getByTestId("lesson-partial-ack").check(); await panel.getByTestId("lesson-publish-partial").click();
  await expect(panel.getByTestId("lesson-publication-status")).toHaveAttribute("data-state", "partial");
  const publication = await (await request.get(`${base}/lessons/${lesson.lesson_id}/signal-publication`)).json();
  const mid = publication.active_publication.material_id;
  expect((await usage(request)).llm - before.llm).toBe(2); await assertNoIndex(request, base);
  await page.goto(`/subjects/${encodeURIComponent(sid)}?tab=materials`);
  await page.getByTestId("materials-tools-more").click(); await page.getByTestId("open-index-build").click();
  await expect(page.getByTestId(`index-material-${mid}`)).not.toBeChecked();
  await page.getByTestId(`index-material-${mid}`).check(); await expect(page.getByTestId("index-build-start")).toBeDisabled();
  await page.getByTestId(`index-partial-ack-${mid}`).check(); await expect(page.getByTestId("index-build-start")).toBeEnabled();
  // Consent is independently required, but merely opening/choosing never starts a build.
  await assertNoIndex(request, base);
  await page.goto(`/subjects/${encodeURIComponent(sid)}?tab=exam`);
  await expect(panel.getByTestId("lesson-emphasis-result")).toHaveAttribute("data-job-id", jid!);
  await panel.getByTestId("lesson-emphasis-options").locator("summary").first().click();
  await panel.getByTestId("lesson-emphasis-budget").locator("summary").click();
  await panel.getByTestId("lesson-emphasis-calls").fill("3"); await panel.getByTestId("lesson-emphasis-resume").click();
  await expect.poll(async () => (await (await request.get(`${base}/lessons/${lesson.lesson_id}/emphasis`)).json()).result.coverage.state, {timeout: 120_000}).toBe("complete");
  await expect(panel.getByTestId("lesson-publication-status")).toHaveAttribute("data-state", "complete");
  const final = (await (await request.get(`${base}/lessons/${lesson.lesson_id}/emphasis`)).json()).result;
  expect(final.reused_windows).toBe(2); expect(final.budget.wire_calls).toBe(3);
  expect((await usage(request)).llm - before.llm).toBe(3);
  const saved = await (await request.get(`${base}/lessons/${lesson.lesson_id}/signal-publication`)).json();
  expect(saved.active_publication.material_id).toBe(mid);
  await page.setViewportSize({width: 390, height: 844});
  await expect.poll(() => page.locator("aside").first().evaluate(node => node.getBoundingClientRect().right)).toBeLessThanOrEqual(0);
  await panel.getByTestId("lesson-emphasis-options").locator("summary").first().click();
  await panel.evaluate(node => node.scrollIntoView({block: "start"}));
  const layout = await panel.evaluate(node => ({left: node.getBoundingClientRect().left, right: node.getBoundingClientRect().right, width: window.innerWidth}));
  expect(layout.left).toBeGreaterThanOrEqual(0); expect(layout.right).toBeLessThanOrEqual(layout.width);
  await page.screenshot({path: path.join(stage(), "dl02-partial-resume-mobile.png"), fullPage: true, animations: "disabled"});
  fs.writeFileSync(path.join(stage(), "dl02-partial-resume.json"), JSON.stringify({partial, final, material_id: mid, calls: (await usage(request)).llm - before.llm, automatic_indexes: 0}, null, 2));
});

test("DL-02 rejected-only results become empty; source changes become stale and deep links retain recording identity", async ({page, request}) => {
  test.setTimeout(240_000);
  const {sid, base, lesson, recordings} = await fixture(request, "DL02 核对与过期", ["老师：定义甲很重要。", "老师：定义乙可能考。"]);
  await chinese(page); await page.goto(`/subjects/${encodeURIComponent(sid)}?tab=exam`);
  const panel = page.getByTestId("lesson-emphasis-panel");
  await panel.getByTestId("lesson-emphasis-start").click(); await waitResult(page);
  await expect(panel.getByTestId("lesson-publication-status")).toContainText("已保存至资料");
  const afterExtract = await usage(request);
  const ids = await panel.getByTestId("lesson-signal").evaluateAll(nodes => nodes.map(node => node.getAttribute("data-signal-id")));
  expect(ids.length).toBeGreaterThan(0);
  for (const id of ids) {
    const row = panel.locator(`[data-testid="lesson-signal"][data-signal-id="${id}"]`);
    await row.getByTestId("lesson-signal-reject").click(); await expect(row).toHaveAttribute("data-review-state", "rejected");
  }
  await expect(panel.getByTestId("lesson-publication-status")).toHaveAttribute("data-state", "empty");
  expect(await usage(request)).toEqual(afterExtract);
  const choices = (await (await request.get(`${base}/index-build-choices`)).json()).items;
  expect(choices.filter((row: any) => row.kind === "lesson_signals").every((row: any) => !row.ready)).toBe(true);
  const current = (await (await request.get(`${base}/lectures/${recordings[0].lecture_id}`)).json()).lecture;
  const edited = await request.post(`${base}/lectures/${recordings[0].lecture_id}/raw-revisions`, {data: {request_id: randomUUID(), expected_revision: current.revision, text: "这是新的原文，和旧证据不同。"}});
  expect(edited.ok(), await edited.text()).toBeTruthy();
  await page.reload(); await expect(panel).toContainText("课时成员或来源内容已变化");
  await page.setViewportSize({width: 390, height: 844});
  await page.goto(`/subjects/${encodeURIComponent(sid)}?tab=exam&lesson=${lesson.lesson_id}&lecture=${recordings[1].lecture_id}`);
  await expect(page.getByTestId("lecture-detail-pane")).toBeVisible();
  await expect(page.getByTestId("lecture-title")).toHaveText("录音 2");
  await assertNoIndex(request, base); expect(await usage(request)).toEqual(afterExtract);
  await page.screenshot({path: path.join(stage(), "dl02-empty-stale-source.png"), fullPage: true});
  const second = (await (await request.get(`${base}/lectures/${recordings[1].lecture_id}`)).json()).lecture;
  const secondEdit = await request.post(`${base}/lectures/${recordings[1].lecture_id}/raw-revisions`, {data: {request_id: randomUUID(), expected_revision: second.revision, text: "这里只介绍一般背景。"}});
  expect(secondEdit.ok()).toBeTruthy();
  await page.reload(); await panel.getByTestId("lesson-emphasis-start").click(); await waitResult(page);
  await expect(panel.getByTestId("lesson-publication-status")).toHaveAttribute("data-state", "empty");
  await expect(panel.getByTestId("lesson-signal")).toHaveCount(0);
  const empty = (await (await request.get(`${base}/lessons/${lesson.lesson_id}/emphasis`)).json()).result;
  expect(empty.coverage.state).toBe("empty"); expect(empty.coverage.aggregate.empty_success).toBe(2);
  expect((await (await request.get(`${base}/lessons/${lesson.lesson_id}/signal-publication`)).json()).history.length).toBeGreaterThan(0);
  await assertNoIndex(request, base);
});

test("DL-02 save failure has a dedicated retry with no new extraction", async ({page, request}) => {
  test.setTimeout(180_000);
  const {sid, base, lesson} = await fixture(request, "DL02 保存反馈", ["老师：这个方法很重要。"]);
  await chinese(page); await page.goto(`/subjects/${encodeURIComponent(sid)}?tab=exam`);
  const panel = page.getByTestId("lesson-emphasis-panel");
  await panel.getByTestId("lesson-emphasis-start").click(); await waitResult(page);
  await expect(panel.getByTestId("lesson-publication-status")).toContainText("已保存至资料");
  const before = await usage(request);
  // UI-only failure message fixture; publication write rollback/retry is tested
  // against injected filesystem failures by the isolated Python suite.
  let failedRead = true;
  let expectedGeneration = "";
  await page.route(`**/lessons/${lesson.lesson_id}/signal-publication`, async route => {
    const response = await route.fetch(); const value = await response.json();
    if (failedRead) {
      expectedGeneration = value.active_publication.generation_id;
      value.publication_error = {code: "publication_failed", message: "合成保存故障，请重试保存。", retryable: true, generation_id: expectedGeneration};
      value.retry_target = {generation_id: expectedGeneration, review_set_digest: value.review_set_digest, current: true};
      // A newer attempt must not steal the target of a failed save.
      value.working_generation = {...value.working_generation, generation_id: "fixture_other_working_generation"};
    }
    await route.fulfill({response, json: value});
  });
  await page.reload(); await expect(panel.getByTestId("lesson-publication-retry")).toBeVisible();
  const sent = page.waitForRequest(event => event.method() === "POST" && event.url().endsWith("/signal-publication/retry"));
  failedRead = false;
  await panel.getByTestId("lesson-publication-retry").click();
  expect((await sent).postDataJSON().generation_id).toBe(expectedGeneration);
  await expect(panel.getByTestId("lesson-publication-retry")).toHaveCount(0);
  expect(await usage(request)).toEqual(before); await assertNoIndex(request, base);
  fs.writeFileSync(path.join(stage(), "dl02-save-retry-ui.json"), JSON.stringify({fixture: "publication-error GET response only", calls_before: before, calls_after: await usage(request)}, null, 2));
});
