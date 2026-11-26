import {expect, test} from "@playwright/test";
import {chooseMaterialAction} from "./helpers/subject-ui";
import fs from "node:fs";
import path from "node:path";

const stage = process.env.S15_EVIDENCE_DIR!;
const bootstrap = JSON.parse(fs.readFileSync(process.env.S15_BOOTSTRAP_FILE!, "utf8"));

test("independent acceptance: legacy retry/delete, complete preview, partial upload and re-upload", async ({page, request}) => {
  test.setTimeout(240_000);
  const external: string[] = [];
  const errors: string[] = [];
  const allowed = new Set([bootstrap.web_port, bootstrap.backend_port, bootstrap.model_port].map(port => `127.0.0.1:${port}`));
  page.on("pageerror", error => errors.push(error.message));
  await page.route("**/*", async route => {
    const url = new URL(route.request().url());
    if (["data:", "blob:"].includes(url.protocol) || allowed.has(url.host)) await route.continue();
    else { external.push(url.origin); await route.abort(); }
  });
  await page.context().routeWebSocket(/.*/, socket => {
    if (allowed.has(new URL(socket.url()).host)) socket.connectToServer();
    else { external.push(new URL(socket.url()).origin); socket.close(); }
  });
  const control = async (times: number) => {
    expect((await request.post(`http://127.0.0.1:${bootstrap.model_port}/control/embedding-fail`, {data:{times}})).ok()).toBeTruthy();
  };
  const create = async (name: string) => {
    const response = await request.post("/api/v1/subjects", {multipart:{name,term:"synthetic"}});
    expect(response.ok()).toBeTruthy();
    return (await response.json()).subject.id as string;
  };
  await page.goto("/settings/appearance");
  await page.getByRole("button", {name:"中文",exact:true}).first().click();
  await expect(page.locator("html")).toHaveAttribute("lang", "zh");
  await page.waitForTimeout(1500);

  const sid = await create("独立验收旧科目");
  const root = `/api/v1/subjects/${encodeURIComponent(sid)}`;
  const content = Array.from({length:45}, (_, n) => `PARAGRAPH-${String(n).padStart(3,"0")}: 条件概率课堂资料的第${n}段。`).join("\n\n");
  await control(40);
  const uploaded = await request.post(`${root}/knowledge/upload`, {multipart:{type:"textbook",files:{name:"legacy.txt",mimeType:"text/plain",buffer:Buffer.from(content)}}});
  expect(uploaded.ok()).toBeTruthy();
  const before = await (await request.get(`${root}/materials`)).json();
  expect(before.revision).toMatch(/^legacy:/);
  await page.goto(`/subjects/${encodeURIComponent(sid)}`);
  const legacy = page.getByTestId("material-row").filter({hasText:"legacy.txt"});
  await expect(legacy.getByTestId("material-index-state")).toContainText("索引失败", {timeout:90_000});
  await legacy.getByTestId("preview-material").click();
  const preview = page.getByTestId("material-preview");
  await expect(preview).toContainText("PARAGRAPH-029");
  await expect(preview).not.toContainText("PARAGRAPH-044");
  await preview.getByTestId("preview-load-more").click();
  await expect(preview).toContainText("PARAGRAPH-044");
  await preview.getByRole("button", {name: "关闭"}).click();
  await expect(preview).toBeHidden();
  await control(0);
  await legacy.getByRole("button", {name:"重建索引",exact:true}).click();
  await expect(legacy.getByTestId("material-index-state")).toContainText("可检索", {timeout:90_000});
  const queried = await request.post(`${root}/knowledge/textbook-kb/query`, {form:{query:"PARAGRAPH-044"}});
  expect(queried.ok()).toBeTruthy();
  expect(JSON.stringify(await queried.json())).toContain("PARAGRAPH-");

  let goodCalls = 0, badCalls = 0;
  await page.route(`**${root}/materials/upload`, async route => {
    const body = route.request().postData() ?? "";
    if (body.includes("partial-good.txt")) goodCalls++;
    if (body.includes("partial-bad.txt")) {
      badCalls++;
      if (badCalls === 1) {
        await route.fulfill({status:503,contentType:"application/json",body:JSON.stringify({detail:"临时故障",error:{code:"workbench_provider_unavailable",message:"临时故障",retryable:true}})});
        return;
      }
    }
    await route.continue();
  });
  await page.getByTestId("material-file-input").setInputFiles([
    {name:"partial-good.txt",mimeType:"text/plain",buffer:Buffer.from("UNIQUE-GOOD-SOURCE")},
    {name:"partial-bad.txt",mimeType:"text/plain",buffer:Buffer.from("UNIQUE-RETRIED-SOURCE")},
  ]);
  const dialog = page.getByRole("dialog");
  await dialog.getByTestId("classification-row").filter({hasText:"partial-good.txt"}).locator("select").selectOption("textbook");
  await dialog.getByTestId("classification-row").filter({hasText:"partial-bad.txt"}).locator("select").selectOption("assignment");
  await dialog.getByTestId("confirm-upload").click();
  await expect(dialog.getByTestId("classification-row")).toHaveCount(1);
  await expect(dialog.getByTestId("classification-row")).toContainText("partial-bad.txt");
  await dialog.getByTestId("confirm-upload").click();
  await expect(dialog).toBeHidden({timeout:30_000});
  expect(goodCalls).toBe(1);
  expect(badCalls).toBe(2);

  const good = page.getByTestId("material-row").filter({hasText:"partial-good.txt"});
  await expect(good.getByTestId("material-index-state")).toContainText("可检索", {timeout:90_000});
  const oldId = await good.getAttribute("data-material-id");
  page.once("dialog", d => void d.accept());
  await chooseMaterialAction(good, "delete-material");
  await expect(good).toHaveCount(0);
  // Wait for the remaining material's rebuild before reusing that KB.
  await expect(legacy.getByTestId("material-index-state")).toContainText("可检索", {timeout:90_000});
  await page.getByTestId("material-file-input").setInputFiles({name:"partial-good.txt",mimeType:"text/plain",buffer:Buffer.from("NEW-IDENTITY-SOURCE")});
  await dialog.locator("select").selectOption("textbook");
  await dialog.getByTestId("confirm-upload").click();
  await expect(dialog).toBeHidden({timeout:30_000});
  await expect(good).toBeVisible();
  expect(await good.getAttribute("data-material-id")).not.toBe(oldId);
  expect((await request.get(`${root}/materials/${oldId}/file`)).status()).toBe(409);

  const deleteSid = await create("独立验收旧科目删除");
  const deleteRoot = `/api/v1/subjects/${encodeURIComponent(deleteSid)}`;
  await control(40);
  expect((await request.post(`${deleteRoot}/knowledge/upload`, {multipart:{type:"textbook",files:{name:"remove-legacy.txt",mimeType:"text/plain",buffer:Buffer.from("LEGACY-REMOVE")}}})).ok()).toBeTruthy();
  expect((await (await request.get(`${deleteRoot}/materials`)).json()).revision).toMatch(/^legacy:/);
  await page.goto(`/subjects/${encodeURIComponent(deleteSid)}`);
  const toDelete = page.getByTestId("material-row").filter({hasText:"remove-legacy.txt"});
  await expect(toDelete.getByTestId("material-index-state")).toContainText("索引失败", {timeout:90_000});
  page.once("dialog", d => void d.accept());
  await chooseMaterialAction(toDelete, "delete-material");
  await expect(toDelete).toHaveCount(0);
  await control(0);
  await page.screenshot({path:path.join(stage,"review-finished.png"),fullPage:true});
  const result = {legacy_retry:true,legacy_delete:true,preview_full_pagination:true,partial_upload_no_duplicate:true,
    reupload_new_identity:true,old_reference_unavailable:true,external_requests:external,page_errors:errors};
  fs.writeFileSync(path.join(stage,"review-browser-result.json"),JSON.stringify(result,null,2));
  expect(external).toEqual([]);
  expect(errors).toEqual([]);
});
