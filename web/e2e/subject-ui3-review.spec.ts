import {expect, test} from "@playwright/test";

// These boundary states are explicitly UI-only route fixtures. The standard
// workflow specs separately exercise the real isolated build/import APIs.
async function subject(request: any, name: string) {
  const response = await request.post("/api/v1/subjects", {multipart: {name: `UI3 review ${name}`}});
  expect(response.ok()).toBeTruthy();
  const id = (await response.json()).subject.id;
  return {id, base: `/api/v1/subjects/${encodeURIComponent(id)}`};
}

async function language(page: any) {
  await page.addInitScript(() => localStorage.setItem("deeptutor-language", "zh"));
}

async function material(request: any, base: string, name: string) {
  const revision = (await (await request.get(base)).json()).revision;
  const response = await request.post(`${base}/materials/upload`, {multipart: {
    files: {name, mimeType: "text/plain", buffer: Buffer.from("知识点：条件概率\n\n例1 求概率。")},
    kind: "textbook", expected_revision: revision, request_id: crypto.randomUUID(),
  }});
  expect(response.ok()).toBeTruthy();
  return (await response.json()).materials[0];
}

test("non-budget source failure is not labelled budget exhaustion", async ({page, request}) => {
  const {id, base} = await subject(request, "failure cause");
  const status = await (await request.get(`${base}/study-index/status`)).json();
  await page.route(`**${base}/study-index/status`, route => route.fulfill({json: {...status, latest_job: {
    job_id: "failed-source", status: "failed", source_set: [], can_retry: false,
    error: {code: "source_missing", message: "SOURCE FILE IS MISSING"}, stop_reason: null,
    coverage: {state: "failed", successful: 0, total: 1, failed: 1, unprocessed: 0}, diagnostics: [],
  }}}));
  await page.goto(`/subjects/${encodeURIComponent(id)}?tab=study`);
  await expect(page.getByTestId("study-job-error")).toContainText("SOURCE FILE IS MISSING");
  await expect(page.getByTestId("study-budget-exhausted")).toHaveCount(0);
});

test("build selection survives tab navigation and clear stays empty after catalog refresh", async ({page, request}) => {
  const {id, base} = await subject(request, "build scope");
  await material(request, base, "scope.txt");
  await page.goto(`/subjects/${encodeURIComponent(id)}?tab=study`);
  await page.getByTestId("open-study-build").click();
  await expect(page.getByTestId("study-material-checkbox")).toHaveCount(1);
  await page.getByTestId("study-clear-selection").click();
  await page.getByTestId("study-build-close").click();
  await page.getByTestId("subject-tab-materials").click();
  await expect(page).toHaveURL(/tab=materials$/);
  await expect(page.getByTestId("materials-workbench")).toBeVisible();
  await page.getByTestId("subject-tab-study").click();
  await expect(page).toHaveURL(/tab=study$/);
  await expect(page.getByTestId("study-index-panel")).toBeVisible();
  await page.getByTestId("open-study-build").click();
  await expect(page.getByTestId("study-material-checkbox")).not.toBeChecked();
  await page.evaluate(() => window.dispatchEvent(new Event("subject-materials-meta-changed")));
  await expect(page.getByTestId("study-material-checkbox")).not.toBeChecked();
});

test("quality consent is reset when the material revision scope changes", async ({page, request}) => {
  const {id, base} = await subject(request, "quality consent");
  await language(page);
  await material(request, base, "consent.txt");
  const catalog = await (await request.get(`${base}/materials?limit=100`)).json();
  let revised = false;
  await page.route(`**${base}/materials?*`, route => route.fulfill({json: revised ? {
    ...catalog, revision: "changed-catalog", items: catalog.items.map((row: any) => ({...row, revision: "changed-material"})),
  } : catalog}));
  await page.goto(`/subjects/${encodeURIComponent(id)}?tab=study`);
  await page.getByTestId("open-study-build").click();
  await expect(page.getByTestId("study-build-form")).toContainText("教材");
  await expect(page.getByTestId("study-build-form")).not.toContainText("textbook");
  const consent = page.getByTestId("study-quality-authorization").getByRole("checkbox");
  await consent.check();
  revised = true;
  const response = page.waitForResponse(reply => reply.url().includes(`${base}/materials?`));
  await page.evaluate(() => window.dispatchEvent(new Event("subject-materials-meta-changed")));
  await response;
  await expect(consent).not.toBeChecked();
});

test("exam points show stale/deleted source status alongside a page location", async ({page, request}) => {
  const {id, base} = await subject(request, "exam source");
  await language(page);
  await page.route(`**${base}/exam-points`, route => route.fulfill({json: {points: [
    {id: "stale", content: "STALE POINT", level: "explicit", evidence: "quote", kp: "", term: "", confirmed: false, source_status: "stale", source_refs: [{page: 7}]},
    {id: "deleted", content: "DELETED POINT", level: "explicit", evidence: "quote", kp: "", term: "", confirmed: false, source_status: "source_deleted", source_refs: [{page: 8}]},
  ]}}));
  await page.goto(`/subjects/${encodeURIComponent(id)}?tab=exam`);
  const stale = page.getByTestId("exam-point").filter({hasText: "STALE POINT"});
  const deleted = page.getByTestId("exam-point").filter({hasText: "DELETED POINT"});
  await expect(stale).toContainText("7");
  await expect(stale).toContainText("变更");
  await expect(deleted).toContainText("8");
  await expect(deleted).toContainText("删除");
});

test("late result details never override a newer selection or reopen after Back", async ({page, request}) => {
  const {id, base} = await subject(request, "detail race");
  const status = await (await request.get(`${base}/study-index/status`)).json();
  await page.route(`**${base}/study-index/status`, route => route.fulfill({json: {...status, published: true}}));
  const rows = ["A", "B"].map(key => ({concept_id: key, name: `CONCEPT ${key}`, question_count: 0, wrong_count: 0, exam_signal_count: 0, mastery: null}));
  await page.route(`**${base}/study-index/concepts?*`, route => route.fulfill({json: {items: rows, next_cursor: null}}));
  let release: () => void = () => {};
  let gate = new Promise<void>(resolve => {release = resolve;});
  await page.route(`**${base}/study-index/concepts/*`, async route => {
    const key = new URL(route.request().url()).pathname.split("/").pop();
    if (key === "A") await gate;
    await route.fulfill({json: {concept: rows.find(row => row.concept_id === key), source_links: [], exam_signals: [], questions: {confirmed: [], proposed: []}, relations: [], wrong_entries: []}});
  });
  await page.goto(`/subjects/${encodeURIComponent(id)}?tab=study`);
  await page.getByTestId("study-concept-row").filter({hasText: "CONCEPT A"}).click();
  await page.getByTestId("study-concept-row").filter({hasText: "CONCEPT B"}).click();
  await expect(page.getByTestId("study-concept-detail")).toContainText("CONCEPT B");
  const firstReply = page.waitForResponse(reply => reply.url().endsWith("/concepts/A"));
  release(); await firstReply;
  await expect(page.getByTestId("study-concept-detail")).toContainText("CONCEPT B");
  await page.getByTestId("study-tab-concepts").click();
  await page.setViewportSize({width: 390, height: 844});
  gate = new Promise<void>(resolve => {release = resolve;});
  await page.getByTestId("study-concept-row").filter({hasText: "CONCEPT A"}).click();
  await page.getByTestId("study-back-to-results").click();
  const secondReply = page.waitForResponse(reply => reply.url().endsWith("/concepts/A"));
  release(); await secondReply;
  await expect(page.getByTestId("study-concept-detail")).toHaveCount(0);
  await expect(page.getByTestId("study-result-list")).toBeVisible();
});

test("a late lecture study-status read stays with its own lecture and restored failures stay visible", async ({page, request}) => {
  const {id, base} = await subject(request, "lecture race");
  await language(page);
  for (const title of ["LECTURE A", "LECTURE B"]) {
    const revision = (await (await request.get(`${base}/lectures`)).json()).revision;
    const response = await request.post(`${base}/lectures`, {data: {origin: "paste", title, text: title, expected_revision: revision, request_id: crypto.randomUUID()}});
    expect(response.ok()).toBeTruthy();
  }
  const list = await (await request.get(`${base}/lectures`)).json();
  const [a, b] = list.items;
  for (const row of [a,b]) {
    const detail = await (await request.get(`${base}/lectures/${row.lecture_id}`)).json();
    await page.route(`**${base}/lectures/${row.lecture_id}`, route => route.fulfill({json: {
      ...detail, lecture: {...detail.lecture, imported_material_id: row.lecture_id},
    }}));
  }
  let release: () => void = () => {};
  const gate = new Promise<void>(resolve => {release = resolve;});
  let calls = 0;
  await page.route(`**${base}/study-index/status`, async route => {
    const order = ++calls;
    if (order === 1) await gate;
    const row = order === 1 ? a : b;
    await route.fulfill({json: {latest_job: {
      job_id: row.lecture_id, revision: "j1", status: order === 2 ? "completed" : "failed",
      source_set: [{material_id: row.lecture_id}], can_retry: order !== 2,
      error: order > 2 ? {code: "source_missing", message: "RESTORED FAILURE REASON"} : null,
    }}});
  });
  await page.goto(`/subjects/${encodeURIComponent(id)}?tab=exam`);
  await expect.poll(() => calls).toBe(1);
  await page.getByTestId("lecture-registered-list").getByRole("button").filter({hasText: b.title}).click();
  await expect(page.getByTestId("lecture-study-task-status")).toContainText("已完成");
  const late = page.waitForResponse(reply => reply.url().endsWith("/study-index/status"));
  release(); await late;
  await expect(page.getByTestId("lecture-title")).toHaveText(b.title);
  await expect(page.getByTestId("lecture-study-task-status")).toContainText("已完成");
  await page.getByTestId("refresh-lectures").click();
  await expect(page.getByTestId("lecture-study-task-status")).toContainText("RESTORED FAILURE REASON");
});

test("ASR upload is reachable by keyboard and cancelling the file chooser creates no job", async ({page, request}) => {
  const {id} = await subject(request, "keyboard upload");
  await page.goto(`/subjects/${encodeURIComponent(id)}?tab=exam`);
  await expect(page.getByTestId("refresh-lectures")).toBeEnabled();
  await expect(page.getByTestId("asr-file-input")).toBeEnabled();
  await page.getByTestId("refresh-lectures").focus();
  await page.keyboard.press("Tab");
  await expect(page.getByTestId("asr-file-input")).toBeFocused();
  const writes: string[] = [];
  page.on("request", req => {if (req.method() === "POST" && req.url().endsWith("/asr/jobs")) writes.push(req.url());});
  const chooser = page.waitForEvent("filechooser");
  await page.keyboard.press("Enter");
  await (await chooser).setFiles([]);
  expect(writes).toEqual([]);
});
