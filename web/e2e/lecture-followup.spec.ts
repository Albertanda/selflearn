import {test, expect} from "@playwright/test";
import {randomUUID} from "node:crypto";

test("lecture source, plain language, and late responses stay scoped to selected class", async ({page, request}) => {
  test.setTimeout(180_000);
  const subject = await (await request.post('/api/v1/subjects', {multipart: {name: '课堂来源验收'}})).json();
  const sid = subject.subject.id;
  const base = `/api/v1/subjects/${encodeURIComponent(sid)}`;
  const lectures = [];
  for (const title of ['第一堂课', '第二堂课']) {
    const collection = await (await request.get(`${base}/lectures`)).json();
    const response = await request.post(`${base}/lectures`, {data: {origin: 'paste', request_id: randomUUID(),
      expected_revision: collection.revision, title, text: '老师：这个结论必考。'}});
    expect(response.status()).toBe(201);
    lectures.push(await response.json());
  }
  const first = lectures[0];
  const made = await request.post(`${base}/lectures/${first.lecture_id}/emphasis-jobs`, {data: {
    request_id: randomUUID(), expected_revision: first.revision,
  }});
  expect(made.status(), await made.text()).toBe(202);
  const job = (await made.json()).job.job_id;
  let result: any;
  await expect.poll(async () => {
    result = await (await request.get(`${base}/emphasis-jobs/${job}`)).json(); return result.job.status;
  }).toBe('completed');
  expect(result.points.length).toBeGreaterThan(0);
  // UI-only source fixture; backend ASR mapping is covered by isolated Python tests.
  result.source_display = {lecture_title: '第一堂课', recording_name: '第一节.m4a'};
  result.points[0].evidence[0].time_range = {start_ms: 60000, end_ms: 120000};
  result.stop_reason = {code: 'evidence_mismatch', message: '第 2/3 个文本片段：引用原话不一致，请重试未完成部分。'};
  result.job.can_retry = true;
  await page.route(`**/lectures/${first.lecture_id}/emphasis`, route => route.fulfill({json: {result}}));
  await page.goto('/settings/appearance');
  await page.getByRole('button', {name: '中文', exact: true}).first().click();
  await expect(page.locator('html')).toHaveAttribute('lang', 'zh');
  await page.goto(`/subjects/${encodeURIComponent(sid)}?tab=exam`);
  await page.getByTestId('lecture-registered-list').getByRole('button', {name: /第一堂课/}).click();
  await expect(page.getByTestId('import-to-kb')).toHaveText('整理授课内容');
  await page.getByTestId('legacy-recording-emphasis').locator('summary').click();
  const panel = page.getByTestId('lecture-emphasis-panel');
  await expect(panel.getByTestId('lecture-source-label').first()).toContainText('课堂：第一堂课');
  await expect(panel.getByTestId('lecture-source-label').first()).toContainText('录音：第一节.m4a');
  await expect(panel.getByTestId('lecture-source-label').first()).toContainText('1:00–2:00');
  await expect(panel.getByTestId('emphasis-resume')).toHaveCount(0);
  await expect(panel.getByTestId('emphasis-start')).toHaveCount(0);
  const lessons = (await (await request.get(`${base}/lessons`)).json()).items;
  const firstLesson = lessons.find((row: any) => row.members[0]?.lecture_id === first.lecture_id);
  const latestCollection = (await (await request.get(`${base}/lessons`)).json()).revision;
  const firstLessonJob = await request.post(`${base}/lessons/${firstLesson.lesson_id}/emphasis-jobs`, {data: {
    request_id: randomUUID(), expected_revision: firstLesson.revision, expected_collection_revision: latestCollection,
  }});
  expect(firstLessonJob.status(), await firstLessonJob.text()).toBe(202);
  const lessonJobId = (await firstLessonJob.json()).job.job_id;
  let lessonResult: any;
  await expect.poll(async () => {lessonResult = await (await request.get(`${base}/lesson-emphasis-jobs/${lessonJobId}`)).json(); return lessonResult.job.status;}).toBe('completed');

  let release!: () => void;
  let entered!: () => void;
  const held = new Promise<void>(resolve => {release = resolve;});
  const arriving = new Promise<void>(resolve => {entered = resolve;});
  await page.route(`**/lessons/${firstLesson.lesson_id}/emphasis-jobs`, async route => {
    entered(); await held; await route.fulfill({json: lessonResult});
  });
  const lessonPanel = page.getByTestId('lesson-emphasis-panel');
  await lessonPanel.getByTestId('lesson-emphasis-start').click();
  await arriving;
  await page.getByTestId('lecture-registered-list').getByRole('button', {name: /第二堂课/}).click();
  release();
  // Switching lessons must discard the late response, even when it reports a
  // successful completed task with a valid old publication.
  await expect(lessonPanel.getByTestId('lesson-emphasis-result')).toHaveCount(0);
  await lessonPanel.getByTestId('lesson-emphasis-start').click();
  await expect(lessonPanel.getByTestId('lesson-emphasis-result')).toHaveAttribute('data-status', 'completed');
  await expect(lessonPanel.getByTestId('lesson-evidence-source').first()).toContainText('第二堂课');
  await expect(lessonPanel).not.toContainText('第一节.m4a');
  const jobs = await (await request.get(`${base}/jobs?limit=100`)).json();
  expect(jobs.items.filter((j: any) => ['retrieval_index', 'study_index'].includes(j.kind))).toHaveLength(0);
});
