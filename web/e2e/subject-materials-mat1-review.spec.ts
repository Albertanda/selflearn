import {expect, test} from "@playwright/test";
import {chooseMemberAction} from "./helpers/subject-ui";
import fs from "node:fs";
const boot = JSON.parse(fs.readFileSync(process.env.S15_BOOTSTRAP_FILE!, "utf8"));

test("MAT1 review: paged members, preview race, formulas and shortcut images", async ({page, request}) => {
  test.setTimeout(180_000);
  const external: string[] = [];
  const hosts = new Set([boot.web_port, boot.backend_port, boot.model_port].map(p => "127.0.0.1:" + p));
  await page.route("**/*", async route => {
    const u = new URL(route.request().url());
    if (["data:", "blob:"].includes(u.protocol) || hosts.has(u.host)) await route.continue();
    else { external.push(u.href); await route.abort(); }
  });
  const created = await request.post("/api/v1/subjects", {multipart: {name: "MAT1 review", term: "2026", description: "synthetic"}});
  const id = (await created.json()).subject.id;
  const base = "/api/v1/subjects/" + encodeURIComponent(id);
  const rows: any[] = [];
  for (const [name, text] of [
    ["first.md", "$5 + x$ and $10 + y$\n\n[tracker]: https://invalid.example/shortcut.png\n![tracker]\n\n![other](\nhttps://invalid.example/multiline.png\n)\n\nFIRST_PREVIEW_ONLY"],
    ["second.md", "SECOND_PREVIEW_ONLY"],
  ]) {
    const revision = (await (await request.get(base)).json()).revision;
    const up = await request.post(base + "/materials/upload", {multipart: {
      kind: "textbook", expected_revision: revision, request_id: crypto.randomUUID(),
      files: {name, mimeType: "text/markdown", buffer: Buffer.from(text)},
    }});
    expect(up.status()).toBe(202);
    rows.push((await up.json()).materials[0]);
    await expect.poll(async () => (await (await request.get(base + "/jobs")).json()).items
      .filter((j: {status: string}) => ["queued", "running"].includes(j.status)).length, {timeout: 30_000}).toBe(0);
  }
  const meta = await (await request.get(base + "/material-items")).json();
  const group = await request.post(base + "/material-items", {data: {
    kind: "textbook", title: "Review group", note: "", material_ids: rows.map(r => r.material_id),
    expected_meta_revision: meta.revision, request_id: crypto.randomUUID(),
  }});
  expect(group.status()).toBe(201);
  // A project can reference active members beyond the first material page.
  await page.route(/\/materials\?/, async route => {
    const response = await route.fetch(); const body = await response.json();
    if (!new URL(route.request().url()).searchParams.has("cursor")) {
      body.items = Array.from({length: 100}, (_, i) => ({...rows[0], material_id: "mat_review_" + i,
        filename: "filler-" + i + ".txt", presentation: {display_name: null, note: "", item: null, meta_revision: ""}}));
      body.next_cursor = "review-tail";
    } else { body.items = rows; body.next_cursor = null; }
    await route.fulfill({response, json: body});
  });
  await page.goto("/subjects/" + encodeURIComponent(id));
  const item = page.getByTestId("material-item").filter({hasText: "Review group"});
  await item.getByTestId("toggle-item").click();
  await expect(item.getByTestId("item-member")).toHaveCount(2);
  let release!: () => void; let entered!: () => void; let once = false;
  const held = new Promise<void>(r => { release = r; });
  const started = new Promise<void>(r => { entered = r; });
  await page.route("**/materials/" + rows[0].material_id + "/text-preview?*", async route => {
    if (!once) { once = true; entered(); await held; } await route.continue();
  });
  await chooseMemberAction(item.getByTestId("item-member").nth(0), "preview-item-member");
  await started;
  // The preview is now a single business dialog, so the equivalent stale
  // response check closes the in-flight surface before opening the next
  // member. The first request is still held when the second opens.
  await page.getByTestId("material-preview-close").click();
  await expect(page.getByTestId("material-preview")).toHaveCount(0);
  await chooseMemberAction(item.getByTestId("item-member").nth(1), "preview-item-member");
  await expect(page.getByTestId("material-preview")).toContainText("SECOND_PREVIEW_ONLY");
  release(); await page.waitForTimeout(200);
  await expect(page.getByTestId("material-preview")).not.toContainText("FIRST_PREVIEW_ONLY");
  await page.getByTestId("material-preview-close").click();
  await expect(page.getByTestId("material-preview")).toHaveCount(0);
  await chooseMemberAction(item.getByTestId("item-member").nth(0), "preview-item-member");
  const preview = page.getByTestId("material-preview");
  await expect(preview).toContainText("FIRST_PREVIEW_ONLY");
  await expect(preview.locator(".katex")).toHaveCount(2);
  const annotations = await preview.locator("annotation").allTextContents();
  expect(annotations).toContain("5 + x"); expect(annotations).toContain("10 + y");
  await expect(preview.locator("img")).toHaveCount(0);
  expect(external).toEqual([]);
});
