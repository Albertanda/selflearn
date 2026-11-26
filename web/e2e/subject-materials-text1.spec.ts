import { expect, test } from "@playwright/test";
import fs from "node:fs";
import path from "node:path";

const stage = process.env.S15_EVIDENCE_DIR!;
const bootstrap = JSON.parse(fs.readFileSync(process.env.S15_BOOTSTRAP_FILE!, "utf8"));
const modelOrigin = process.env.S15_MODEL_ORIGIN!;

const TEXT_A = [
  "# 第一题",
  "",
  "知识点：条件概率",
  "",
  "例1 TEXT1-Q1 原题 OLD-TEXT1 $x^2$",
].join("\n");

const TEXT_B = [
  "# 第二题",
  "",
  "知识点：条件概率",
  "",
  "例2 TEXT1-Q2 第二题 $y^2$",
].join("\n");

type Job = {job_id: string; status: string; kind: string};

async function waitJob(request: any, base: string, jobId: string, timeout = 180_000): Promise<Job> {
  const started = Date.now();
  while (Date.now() - started < timeout) {
    const response = await request.get(`${base}/jobs/${encodeURIComponent(jobId)}`);
    expect(response.ok()).toBeTruthy();
    const job = (await response.json()).job as Job;
    if (["completed", "failed", "cancelled", "interrupted"].includes(job.status)) return job;
    await new Promise((resolve) => setTimeout(resolve, 750));
  }
  throw new Error(`job ${jobId} timed out`);
}

async function listJobs(request: any, base: string): Promise<Job[]> {
  const response = await request.get(`${base}/jobs?kind=retrieval_index&limit=100`);
  expect(response.ok()).toBeTruthy();
  return (await response.json()).items as Job[];
}

test("SUB-TEXT1 edit, preview, embedding input, study source and rebuild stay on one text revision", async ({page, request}) => {
  test.setTimeout(720_000);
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

  const created = await request.post("/api/v1/subjects", {
    multipart: {name: "SUB-TEXT1 浏览器科目", term: "2026秋", description: "versioned text and source consistency"},
  });
  expect(created.ok()).toBeTruthy();
  const subjectId = (await created.json()).subject.id as string;
  const base = `/api/v1/subjects/${encodeURIComponent(subjectId)}`;

  async function upload(name: string, body: string) {
    const subject = await request.get(base);
    const revision = (await subject.json()).revision;
    const response = await request.post(`${base}/materials/upload`, {
      multipart: {
        files: {name, mimeType: "text/markdown", buffer: Buffer.from(body, "utf8")},
        kind: "textbook",
        request_id: crypto.randomUUID(),
        expected_revision: revision,
      },
    });
    expect(response.ok()).toBeTruthy();
    const payload = await response.json();
    return {material: payload.materials[0] as any, job: payload.job as Job};
  }

  const uploadedA = await upload("text1-a.md", TEXT_A);
  expect((await waitJob(request, base, uploadedA.job.job_id)).status).toBe("completed");
  const uploadedB = await upload("text1-b.md", TEXT_B);
  expect((await waitJob(request, base, uploadedB.job.job_id)).status).toBe("completed");
  const materialA = uploadedA.material;
  const materialB = uploadedB.material;

  let meta = await request.get(`${base}/material-items`);
  const itemResponse = await request.post(`${base}/material-items`, {
    data: {
      request_id: crypto.randomUUID(),
      expected_meta_revision: (await meta.json()).revision,
      kind: "textbook",
      title: "TEXT1 项目",
      note: "同项目独立文件",
      material_ids: [materialA.material_id, materialB.material_id],
    },
  });
  expect(itemResponse.status()).toBe(201);
  const item = (await itemResponse.json()).item as any;

  let status = await (await request.get(`${base}/study-index/status`)).json();
  const study = await request.post(`${base}/study-index/jobs`, {
    data: {
      request_id: crypto.randomUUID(),
      expected_revision: status.revision,
      material_ids: [materialA.material_id, materialB.material_id],
      mode: "build",
      allow_quality_review: false,
    },
  });
  expect(study.status()).toBe(202);
  const studyJob = await waitJob(request, base, (await study.json()).job.job_id);
  expect(studyJob.status).toBe("completed");

  await page.goto("/settings/appearance");
  await page.getByRole("button", {name: "中文", exact: true}).first().click();
  await expect(page.locator("html")).toHaveAttribute("lang", "zh");
  await page.waitForTimeout(700);
  await page.goto(`/subjects/${encodeURIComponent(subjectId)}`);
  await expect(page.getByTestId("materials-workbench")).toBeVisible({timeout: 60_000});

  const project = page.getByTestId("material-item").filter({hasText: "TEXT1 项目"}).first();
  await expect(project).toBeVisible();
  await project.getByTestId("preview-item").click();
  const preview = page.getByTestId("material-text-preview");
  await expect(preview).toBeVisible({timeout: 60_000});
  await expect(preview).toContainText("可编辑正文");
  await preview.getByTestId("edit-material-text").click();
  const editor = page.getByTestId("material-text-editor");
  await expect(editor).toBeVisible();
  await expect(editor.getByTestId("text-editor-section")).toHaveCount(2);

  const firstSection = editor.locator(`[data-testid="text-editor-section"][data-material-id="${materialA.material_id}"]`);
  await expect(firstSection).toBeVisible();
  const boxes = firstSection.getByTestId("text-editor-block");
  let questionIndex = -1;
  for (let index = 0; index < await boxes.count(); index += 1) {
    if ((await boxes.nth(index).inputValue()).includes("OLD-TEXT1")) {
      questionIndex = index;
      break;
    }
  }
  expect(questionIndex).toBeGreaterThanOrEqual(0);
  const questionBox = boxes.nth(questionIndex);
  await questionBox.fill("例1 TEXT1-Q1 修订题 NEW-TEXT1 $x^3$");
  await editor.getByTestId("save-material-text").click();
  await expect(editor).toBeHidden({timeout: 60_000});
  await expect(preview).toContainText("修订题");
  await expect(preview).toContainText("人工校订");
  await expect(preview.getByTestId("preview-block-mapping")).toHaveCount(1);
  await expect(preview.locator(".katex").first()).toBeVisible({timeout: 30_000});
  await preview.screenshot({path: path.join(stage, "text1-edited-preview.png")});
  await page.getByTestId("material-preview-close").click();
  await expect(page.getByTestId("material-preview")).toHaveCount(0);

  const previewResponse = await request.get(
    `${base}/materials/${materialA.material_id}/text-preview?limit=100`,
  );
  const previewBody = await previewResponse.json();
  expect(previewBody.user_edited).toBe(true);
  expect(previewBody.origin).toBe("user_edit");
  expect(previewBody.text_revision).toMatch(/^txtrev_/);
  expect(previewBody.blocks.map((row: any) => row.text).join("\n")).toContain("NEW-TEXT1");
  expect(previewBody.blocks.map((row: any) => row.text).join("\n")).not.toContain("OLD-TEXT1");
  const editedRevision = previewBody.text_revision as string;
  const editedSignature = previewBody.effective_text_signature as string;

  const materialAfterEdit = await (await request.get(`${base}/materials/${materialA.material_id}`)).json();
  // This material has a study index but no retrieval index yet. The material
  // row is the retrieval-index label, so a never-built retrieval index stays
  // not_indexed; the study staleness is asserted immediately below and again
  // through study-needs-rebuild. Do not mislabel it as a failed build.
  expect(["failed", "stale", "not_indexed"]).toContain(materialAfterEdit.index_state);
  status = await (await request.get(`${base}/study-index/status`)).json();
  expect(status.study_needs_rebuild).toBe(true);
  const currentRow = status.current_coverage.materials.find((row: any) => row.material_id === materialA.material_id);
  expect(currentRow.text_revision).toBe(editedRevision);
  expect(currentRow.scope_reason).toBe("text_changed");
  const oldQuestion = (await (await request.get(`${base}/study-index/questions?limit=100`)).json()).items.find(
    (row: any) => String(row.text).includes("TEXT1-Q1"),
  );
  expect(oldQuestion.source_refs[0].validity).toBe("stale");
  // The rebuild banner now lives on the dedicated study entry. Re-open the
  // material preview after checking it, preserving the original edit checks.
  await page.getByTestId("subject-tab-study").click();
  await expect(page).toHaveURL(/tab=study$/);
  await expect(page.getByTestId("study-needs-rebuild")).toBeVisible({timeout: 30_000});
  await page.getByTestId("subject-tab-materials").click();
  await expect(page).toHaveURL(/tab=materials$/);
  await expect(page.getByTestId("materials-workbench")).toBeVisible({timeout: 60_000});
  await page.getByTestId("material-item").filter({hasText: "TEXT1 项目"}).first().getByTestId("preview-item").click();
  await expect(preview).toBeVisible({timeout: 60_000});

  const embeddingBaseline = (await (await request.get(`${modelOrigin}/md/embeddings`)).json()).embeddings.length;
  const beforeIds = new Set((await listJobs(request, base)).map((job) => job.job_id));
  await preview.getByTestId("rebuild-retrieval-index").click();
  await expect(preview.getByTestId("preview-rebuild-notice")).toContainText("已排队", {timeout: 30_000});
  let rebuildJob: Job | null = null;
  for (let index = 0; index < 120 && rebuildJob === null; index += 1) {
    const fresh = (await listJobs(request, base)).find((job) => !beforeIds.has(job.job_id));
    if (fresh) rebuildJob = fresh;
    else await new Promise((resolve) => setTimeout(resolve, 750));
  }
  expect(rebuildJob).not.toBeNull();
  rebuildJob = await waitJob(request, base, rebuildJob!.job_id);

  const embeddingLog = await (await request.get(`${modelOrigin}/md/embeddings`)).json();
  const rebuildInputs: string[] = embeddingLog.embeddings
    .slice(embeddingBaseline)
    .flatMap((row: any) => row.inputs);
  expect(rebuildInputs.some((text) => text.includes("NEW-TEXT1"))).toBe(true);
  expect(rebuildInputs.every((text) => !text.includes("OLD-TEXT1"))).toBe(true);

  const chunks = await (await request.get(
    `${base}/materials/${materialA.material_id}/retrieval-chunks`,
  )).json();
  expect(chunks.status).toBe("available");
  expect(chunks.items.some((row: any) => String(row.text).includes("NEW-TEXT1"))).toBe(true);
  expect(chunks.items.every((row: any) => !String(row.text).includes("OLD-TEXT1"))).toBe(true);
  expect(chunks.items[0].text_revision).toBe(editedRevision);
  const query = await request.post(`${base}/knowledge/textbook-kb/query`, {form: {query: "TEXT1-Q1"}});
  expect(query.status()).toBe(200);
  const queryBody = await query.json();
  expect(JSON.stringify(queryBody.result)).toContain("NEW-TEXT1");
  expect(JSON.stringify(queryBody.result)).not.toContain("OLD-TEXT1");
  const editedSource = queryBody.result.sources.find(
    (row: any) => row.material_id === materialA.material_id,
  );
  expect(editedSource.text_revision).toBe(editedRevision);
  expect(editedSource.effective_text_signature).toBe(editedSignature);

  // The study rebuild is a separate explicit operation. It consumes the same
  // edited revision and creates a new current question/source.
  status = await (await request.get(`${base}/study-index/status`)).json();
  const studyAgain = await request.post(`${base}/study-index/jobs`, {
    data: {
      request_id: crypto.randomUUID(),
      expected_revision: status.revision,
      material_ids: [materialA.material_id, materialB.material_id],
      mode: "build",
      allow_quality_review: false,
    },
  });
  expect(studyAgain.status()).toBe(202);
  expect((await waitJob(request, base, (await studyAgain.json()).job.job_id)).status).toBe("completed");
  const questions = (await (await request.get(`${base}/study-index/questions?limit=100`)).json()).items;
  const newQuestion = questions.find((row: any) => String(row.text).includes("修订题"));
  expect(newQuestion.source_refs[0].validity).toBe("current");
  expect(newQuestion.text_revision).toBe(editedRevision);
  expect(newQuestion.source_refs[0].text_revision).toBe(editedRevision);
  const detail = await (await request.get(
    `${base}/study-index/questions/${newQuestion.question_id}`,
  )).json();
  expect(detail.source_links[0].status).toBe("current");
  expect(detail.source_links[0].block_text).toContain("NEW-TEXT1");
  status = await (await request.get(`${base}/study-index/status`)).json();
  expect(status.study_needs_rebuild).toBe(false);
  expect(status.text_set_digest).toBe(status.published_text_set_digest);

  // Reload the page: the preview and the study source still name the same
  // revision; no old draft is shown as current.
  await page.reload();
  await expect(page.getByTestId("materials-workbench")).toBeVisible({timeout: 60_000});
  await expect(page.getByTestId("study-needs-rebuild")).toHaveCount(0);
  await page.getByTestId("material-item").filter({hasText: "TEXT1 项目"}).first().getByTestId("preview-item").click();
  const reloaded = page.getByTestId("material-text-preview");
  await expect(reloaded).toContainText("修订题");
  await expect(reloaded).toContainText(editedRevision.slice(0, 12));
  await expect(reloaded).toContainText("人工校订");
  await reloaded.screenshot({path: path.join(stage, "text1-reloaded-preview.png")});

  fs.writeFileSync(
    path.join(stage, "text1-browser-result.json"),
    JSON.stringify({
      subject_id: subjectId,
      item_id: item.item_id,
      material_ids: [materialA.material_id, materialB.material_id],
      edited_text_revision: editedRevision,
      edited_text_signature: editedSignature,
      retrieval_job: rebuildJob.job_id,
      embedding_inputs_contain_new: true,
      embedding_inputs_contain_old: false,
      study_needs_rebuild_before: true,
      study_needs_rebuild_after: false,
      old_question_stale: true,
      new_question_current: true,
      source_link_status: detail.source_links[0].status,
      external_requests: external,
      page_errors: pageErrors,
      console_errors: consoleErrors,
    }, null, 2) + "\n",
    "utf8",
  );
  expect(external).toEqual([]);
  expect(pageErrors).toEqual([]);
  // The expected 409 is a handled conflict used to preserve the draft; the
  // browser still logs the failed resource request once.
  expect(consoleErrors.filter((message) => !message.includes("409 (Conflict)"))).toEqual([]);
});

test("SUB-TEXT1 conflict keeps the local draft and never overwrites the newer revision", async ({ page, request }) => {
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

  const created = await request.post("/api/v1/subjects", {
    multipart: {name: "SUB-TEXT1 冲突科目", term: "2026秋", description: "concurrent draft"},
  });
  expect(created.ok()).toBeTruthy();
  const subjectId = (await created.json()).subject.id as string;
  const base = `/api/v1/subjects/${encodeURIComponent(subjectId)}`;
  const revision = (await (await request.get(base)).json()).revision;
  const uploaded = await request.post(`${base}/materials/upload`, {
    multipart: {
      files: {name: "conflict.md", mimeType: "text/markdown", buffer: Buffer.from("例1 初始题 $x$", "utf8")},
      kind: "textbook",
      request_id: crypto.randomUUID(),
      expected_revision: revision,
    },
  });
  expect(uploaded.ok()).toBeTruthy();
  const uploadBody = await uploaded.json();
  const material = uploadBody.materials[0];
  expect((await waitJob(request, base, uploadBody.job.job_id)).status).toBe("completed");

  await page.goto("/settings/appearance");
  await page.getByRole("button", {name: "中文", exact: true}).first().click();
  await expect(page.locator("html")).toHaveAttribute("lang", "zh");
  await page.goto(`/subjects/${encodeURIComponent(subjectId)}`);
  await expect(page.getByTestId("materials-workbench")).toBeVisible({timeout: 60_000});
  const row = page.getByTestId("material-row").filter({hasText: "conflict.md"}).first();
  await row.getByTestId("preview-material").click();
  const preview = page.getByTestId("material-text-preview");
  await expect(preview).toBeVisible();
  await preview.getByTestId("edit-material-text").click();
  const editor = page.getByTestId("material-text-editor");
  const box = editor.getByTestId("text-editor-block").first();
  await box.fill("未保存草稿 CONFLICT-DRAFT");

  // The single business dialog protects the unsaved editor at its own close
  // boundary; continue keeps the draft, discard is the only path that drops it.
  await page.getByTestId("material-preview-close").click();
  await expect(page.getByTestId("subject-draft-leave-dialog")).toBeVisible();
  await page.getByTestId("subject-draft-continue").click();
  await expect(box).toHaveValue("未保存草稿 CONFLICT-DRAFT");
  expect(await page.evaluate(() => {
    const event = new Event("beforeunload", {cancelable: true});
    return window.dispatchEvent(event);
  })).toBe(false);

  const local = await (await request.get(`${base}/materials/${material.material_id}/text-preview?limit=100`)).json();
  const externalSave = await request.put(`${base}/materials/${material.material_id}/text-revisions`, {
    data: {
      request_id: crypto.randomUUID(),
      expected_text_revision: local.text_revision,
      expected_material_revision: material.revision,
      base_signature: local.effective_text_signature,
      blocks: local.blocks.map((row: any) => ({
        id: row.id,
        text: String(row.text).includes("初始题") ? "外部修改 EXTERNAL-EDIT $y$" : row.text,
        source_block_id: row.source_block_id,
      })),
    },
  });
  expect(externalSave.status()).toBe(200);

  await editor.getByTestId("save-material-text").click();
  await expect(editor.getByTestId("text-editor-error")).toContainText("正文版本已被其他操作更新", {timeout: 30_000});
  await expect(box).toHaveValue("未保存草稿 CONFLICT-DRAFT");
  await editor.screenshot({path: path.join(stage, "text1-conflict-draft.png")});
  await editor.getByTestId("cancel-material-text").click();
  await expect(page.getByTestId("subject-draft-leave-dialog")).toBeVisible();
  await page.getByTestId("subject-draft-discard").click();
  await expect(page.getByTestId("material-text-editor")).toHaveCount(0);
  await page.getByTestId("material-preview-close").click();
  await expect(page.getByTestId("material-preview")).toHaveCount(0);

  await page.reload();
  await expect(page.getByTestId("materials-workbench")).toBeVisible({timeout: 60_000});
  await page.getByTestId("material-row").filter({hasText: "conflict.md"}).first().getByTestId("preview-material").click();
  const reloaded = page.getByTestId("material-text-preview");
  await expect(reloaded).toContainText("外部修改 EXTERNAL-EDIT");
  await expect(reloaded).not.toContainText("CONFLICT-DRAFT");
  expect(external).toEqual([]);
  expect(pageErrors).toEqual([]);
  // The expected 409 is a handled conflict used to preserve the draft; the
  // browser still logs the failed resource request once.
  expect(consoleErrors.filter((message) => !message.includes("409 (Conflict)"))).toEqual([]);
});
