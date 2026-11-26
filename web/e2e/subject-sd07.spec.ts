import {test, expect} from "@playwright/test";
import {randomUUID} from "node:crypto";
import fs from "node:fs";
import path from "node:path";

test("SD07 two disciplines retain literal lesson signals, auto-save, then build explicitly", async ({page, request}) => {
  test.setTimeout(360_000);
  const stage = process.env.S15_EVIDENCE_DIR!;
  const model = process.env.S15_MODEL_ORIGIN!;
  const usage = async () => ({llm: (await (await request.get(`${model}/md/requests`)).json()).requests.length,
    embedding: (await (await request.get(`${model}/md/embeddings`)).json()).embeddings.length});
  await page.goto('/settings/appearance');
  await page.getByRole('button', {name: '中文', exact: true}).first().click();
  const results = [];
  for (const [discipline, topic] of [["理科", "条件概率"], ["人文", "史料互证"]]) {
    const sid = (await (await request.post('/api/v1/subjects', {multipart: {name: `SD07 ${discipline}`}})).json()).subject.id;
    const base = `/api/v1/subjects/${encodeURIComponent(sid)}`;
    const collection = await (await request.get(`${base}/lectures`)).json();
    const text = [
      ...Array.from({length: 8}, (_, i) => `普通开场${i}，这是课前交流。`),
      `知识点：${topic}`, `老师：${topic}这个必考。`,
      `老师：另一个方法去年考过，但今年不考。`, `老师：另一个结论可能考。`,
      ...Array.from({length: 8}, (_, i) => `补充阅读${i}，仅供课后自由浏览。`),
    ].join('\n\n');
    const registered = await request.post(`${base}/lectures`, {data: {origin: 'paste', request_id: randomUUID(), expected_revision: collection.revision, title: `${discipline}课堂`, text}});
    expect(registered.status(), await registered.text()).toBe(201);
    const lecture = await registered.json();
    const clean = await request.post(`${base}/lectures/${lecture.lecture_id}/clean-jobs`, {data: {
      request_id: randomUUID(), expected_revision: lecture.revision, raw_revision: lecture.raw_revision,
    }});
    expect(clean.status(), await clean.text()).toBe(202);
    const cleanJob = (await clean.json()).job.job_id;
    await expect.poll(async () => (await (await request.get(`${base}/jobs/${cleanJob}`)).json()).job.status, {timeout: 90_000}).toBe('completed');
    const before = await usage();
    await page.goto(`/subjects/${encodeURIComponent(sid)}?tab=exam`);
    const panel = page.getByTestId('lesson-emphasis-panel');
    await panel.getByTestId('lesson-emphasis-start').click();
    const result = panel.getByTestId('lesson-emphasis-result');
    await expect(result).toHaveAttribute('data-status', 'completed', {timeout: 120_000});
    const detectionId = await result.getAttribute('data-job-id');
    const detected = await (await request.get(`${base}/lesson-emphasis-jobs/${detectionId}`)).json();
    expect(detected.current).toBe(true);
    expect(detected.coverage.aggregate.successful).toBe(detected.coverage.aggregate.total_windows);
    expect(detected.signals.some((p: {signal_kind: string}) => p.signal_kind === 'excluded_exam')).toBe(true);
    expect(detected.signals.some((p: {signal_kind: string}) => p.signal_kind === 'past_exam_recollection')).toBe(true);
    const afterDetection = await usage();
    expect(afterDetection.embedding).toBe(before.embedding);
    expect(afterDetection.llm - before.llm).toBe(detected.budget.wire_calls);
    const beforeJobs = (await (await request.get(`${base}/jobs?limit=100`)).json()).items;
    expect(beforeJobs.filter((j: {kind: string}) => ['retrieval_index', 'study_index'].includes(j.kind))).toHaveLength(0);
    expect(detected.members.every((member: any) => member.source_kind === 'raw')).toBe(true);
    await expect(panel.getByTestId('lesson-publication-status')).toContainText('已保存至资料');
    let materials: any;
    await expect.poll(async () => {
      materials = (await (await request.get(`${base}/materials?limit=100`)).json()).items;
      return materials.filter((m: any) => m.representation === 'lecture_signals').length;
    }).toBe(1);
    const material = materials.find((m: any) => m.representation === 'lecture_signals');
    expect(material.index_state).toBe('not_indexed');
    const preview = await (await request.get(`${base}/materials/${material.material_id}/text-preview?limit=100`)).json();
    const body = preview.blocks.map((b: {text: string}) => b.text).join('\n');
    expect(body).toContain('必考');
    expect(body).not.toContain('普通开场0');
    expect(body).not.toContain('补充阅读7');
    const afterImport = await usage();
    expect(afterImport.embedding).toBe(afterDetection.embedding);
    await page.goto(`/subjects/${encodeURIComponent(sid)}?tab=materials`);
    await page.getByTestId('materials-tools-more').click();
    await page.getByTestId('open-index-build').click();
    await page.getByTestId('index-build-start').click();
    await expect(page.getByTestId('index-build-id')).toHaveAttribute('data-status', 'completed', {timeout: 120_000});
    const buildId = await page.getByTestId('index-build-id').getAttribute('data-build-id');
    const build = await (await request.get(`${base}/index-builds/${buildId}`)).json();
    expect(build.coverage.retrieval.complete).toBe(1);
    expect(build.coverage.study.complete).toBe(1);
    const query = await request.post(`${base}/knowledge/lecture-notes-kb/query`, {form: {query: topic}});
    expect(query.status(), await query.text()).toBe(200);
    expect((await query.json()).result.sources.length).toBeGreaterThan(0);
    await page.screenshot({path: path.join(stage, `sd07-${discipline}.png`)});
    results.push({discipline, lecture_id: lecture.lecture_id, detected, build, calls: {before, afterDetection, afterImport}, original_chars: text.length, indexed_chars: body.length});
  }
  fs.writeFileSync(path.join(stage, 'sd07-results.json'), JSON.stringify(results, null, 2));
});

test("SD07 finite detection survives refresh and resumes cumulatively without resending windows", async ({page, request}) => {
  test.setTimeout(240_000);
  await page.goto('/settings/appearance');
  await page.getByRole('button', {name: '中文', exact: true}).first().click();
  const model = process.env.S15_MODEL_ORIGIN!;
  const calls = async () => (await (await request.get(`${model}/md/requests`)).json()).requests.length;
  const sid = (await (await request.post('/api/v1/subjects', {multipart: {name: 'SD07 检测续跑'}})).json()).subject.id;
  const base = `/api/v1/subjects/${encodeURIComponent(sid)}`;
  const collection = await (await request.get(`${base}/lectures`)).json();
  const lecture = await (await request.post(`${base}/lectures`, {data: {
    request_id: randomUUID(), expected_revision: collection.revision, origin: 'paste', title: '预算课堂',
    text: [...Array.from({length: 18}, (_, i) => `普通讲解${i}：${'内容'.repeat(160)}。`),
      ...Array.from({length: 6}, (_, i) => `老师：知识点${i}这个必考。`)].join('\n\n'),
  }})).json();
  await page.goto(`/subjects/${encodeURIComponent(sid)}?tab=exam`);
  const panel = page.getByTestId('lesson-emphasis-panel');
  const lessonId = (await (await request.get(`${base}/lessons`)).json()).items[0].lesson_id;
  await panel.getByTestId('lesson-emphasis-options').locator('summary').first().click();
  await panel.getByTestId('lesson-emphasis-budget').locator('summary').click();
  await panel.getByTestId('lesson-emphasis-calls').fill('1');
  const before = await calls();
  await panel.getByTestId('lesson-emphasis-start').click();
  await expect(panel.getByTestId('lesson-emphasis-result')).toHaveAttribute('data-status', 'completed', {timeout: 90_000});
  const jid = await panel.getByTestId('lesson-emphasis-result').getAttribute('data-job-id');
  const partial = await (await request.get(`${base}/lesson-emphasis-jobs/${jid}`)).json();
  expect(partial.coverage.aggregate.successful).toBe(1);
  expect(partial.job.progress.processed).toBe(1);
  expect(partial.coverage.aggregate.total_windows).toBeGreaterThan(1);
  expect(await calls() - before).toBe(1);
  await page.reload();
  await expect(panel.getByTestId('lesson-emphasis-result')).toHaveAttribute('data-job-id', jid!);
  expect(await calls() - before).toBe(1);
  await panel.getByTestId('lesson-emphasis-options').locator('summary').first().click();
  await panel.getByTestId('lesson-emphasis-budget').locator('summary').click();
  await panel.getByTestId('lesson-emphasis-calls').fill('20');
  await panel.getByTestId('lesson-emphasis-resume').click();
  await expect.poll(async () => {
    const latest = (await (await request.get(`${base}/lessons/${lessonId}/emphasis`)).json()).result;
    return latest.job.phase;
  }, {timeout: 120_000}).toBe('completed');
  const final = (await (await request.get(`${base}/lessons/${lessonId}/emphasis`)).json()).result;
  expect(final.coverage.aggregate.successful).toBe(final.coverage.aggregate.total_windows);
  expect(final.budget.wire_calls).toBe(final.coverage.aggregate.total_windows);
  expect(await calls() - before).toBe(final.coverage.aggregate.total_windows);
  expect(final.reused_windows).toBeGreaterThanOrEqual(1);
  await page.setViewportSize({width: 390, height: 844});
  await page.getByTestId('registered-lecture').filter({hasText: '预算课堂'}).click();
  await page.evaluate(() => {
    document.documentElement.classList.remove('theme-snow', 'theme-glass');
    document.documentElement.classList.add('dark');
  });
  await panel.scrollIntoViewIfNeeded();
  await expect(panel).toBeInViewport();
  const layout = await panel.evaluate(node => ({left: node.getBoundingClientRect().left, right: node.getBoundingClientRect().right, width: window.innerWidth}));
  expect(layout.left).toBeGreaterThanOrEqual(0);
  expect(layout.right).toBeLessThanOrEqual(layout.width);
  await page.screenshot({path: path.join(process.env.S15_EVIDENCE_DIR!, 'sd07-mobile-dark.png')});
  fs.writeFileSync(path.join(process.env.S15_EVIDENCE_DIR!, 'sd07-resume.json'), JSON.stringify({partial, final, model_calls: await calls() - before}, null, 2));
});
