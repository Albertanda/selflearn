import { expect, test, type Page } from "@playwright/test";
import fs from "node:fs";
import path from "node:path";

const API = "/api/v1";

function observe(page: Page) {
  const errors: string[] = [];
  const consoleErrors: string[] = [];
  const external: string[] = [];
  page.on("pageerror", error => errors.push(error.message));
  page.on("console", message => { if (message.type() === "error") consoleErrors.push(message.text()); });
  return {errors, consoleErrors, external};
}

async function guard(page: Page, external: string[]) {
  const bootstrap = JSON.parse(fs.readFileSync(process.env.S15_BOOTSTRAP_FILE!, "utf8"));
  const allowed = new Set([bootstrap.web_port, bootstrap.backend_port, bootstrap.model_port].map(port => `127.0.0.1:${port}`));
  await page.route("**/*", async route => {
    const url = new URL(route.request().url());
    if (["data:", "blob:"].includes(url.protocol) || allowed.has(url.host)) await route.continue();
    else { external.push(url.origin); await route.abort(); }
  });
}

async function setLanguage(page: Page, language: "zh" | "en") {
  await page.addInitScript(value => localStorage.setItem("deeptutor-language", value), language);
  await page.goto("/settings/appearance");
  const button = page.getByRole("button", {name: language === "zh" ? "中文" : "English", exact: true}).first();
  if (await button.isVisible().catch(() => false)) await button.click();
  await expect(page.locator("html")).toHaveAttribute("lang", language);
  // Let the provider's initial settings/system-status reads finish before the
  // test navigates again, otherwise the browser reports an aborted fetch.
  await expect(page.getByTestId("save-draft")).toBeVisible({timeout: 30_000});
}

async function noOverflow(page: Page): Promise<boolean> {
  return page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth + 1);
}

test("SL-07 rerank settings are opt-in, masked, explicit-test and conflict-safe", async ({page}) => {
  test.setTimeout(240_000);
  const stage = path.join(process.env.S15_EVIDENCE_DIR!, "browser", "sl07");
  fs.mkdirSync(stage, {recursive: true});
  const observations = observe(page);
  await guard(page, observations.external);
  await setLanguage(page, "zh");
  await page.setViewportSize({width: 1440, height: 1000});

  let testCalls = 0;
  await page.route("**/api/v1/settings/rerank/test", async route => {
    testCalls += 1;
    const body = JSON.parse(route.request().postData() || "{}") as {catalog?: unknown};
    expect(body.catalog).toBeTruthy();
    await route.fulfill({status: 200, contentType: "application/json", body: JSON.stringify({
      status: "ok", protocol: "jina_v1", profile_id: "p", model_id: "m",
      sent_calls: 1, degraded_reasons: [],
      items: [{candidate_id: "probe-0", score: 0.9}],
      usage: {input_tokens: 12, output_tokens: 0, usage_source: "provider_reported"},
    })});
  });

  await page.goto("/settings/rerank");
  await expect(page.getByTestId("rerank-editor")).toBeVisible({timeout: 30_000});
  await expect(page.getByTestId("rerank-enabled")).not.toBeChecked();
  await expect(page.getByTestId("rerank-editor")).toContainText(/默认关闭|disabled by default/);
  expect(testCalls).toBe(0);
  await page.screenshot({path: path.join(stage, "sl07-disabled.png"), fullPage: false});

  // The Default models page uses the same catalog, without enabling or
  // calling anything. Let its provider load settle before navigating again.
  await page.goto("/settings/default-models");
  await expect(page.getByTestId("default-service-rerank")).toBeVisible();
  await expect(page.getByTestId("default-service-rerank")).toContainText(/保存默认项不会启用重排|saved default does not enable/);
  await page.waitForTimeout(800);
  expect(testCalls).toBe(0);

  await page.goto("/settings/rerank");
  await expect(page.getByTestId("rerank-editor")).toBeVisible({timeout: 30_000});
  await page.getByRole("button", {name: "添加配置", exact: true}).click();
  await page.getByTestId("rerank-profile-name").fill("Local protocol gateway");
  await page.getByTestId("rerank-endpoint").fill("http://127.0.0.1:9/v1/rerank");
  await page.getByTestId("rerank-api-key").fill("sk-browser-synthetic");
  await page.getByTestId("rerank-model").fill("synthetic-reranker");
  await expect(page.getByTestId("rerank-api-key")).toHaveValue("sk-browser-synthetic");
  await page.getByRole("button", {name: "创建自定义网关", exact: true}).click();
  await expect(page.getByTestId("custom-provider-dialog")).toBeVisible();
  await page.getByTestId("custom-provider-name").fill("School rerank gateway");
  await page.getByTestId("custom-provider-icon-school").click();
  await page.getByTestId("custom-provider-save").click();
  await expect(page.getByTestId("rerank-custom-provider")).toContainText("School rerank gateway");

  // Test is explicit only. A failure is rendered safely; a second click can
  // succeed without changing the saved draft.
  await page.getByTestId("rerank-test").click();
  await expect(page.getByTestId("rerank-test-result")).toContainText(/测试通过|Test passed/);
  expect(testCalls).toBe(1);
  await page.unroute("**/api/v1/settings/rerank/test");
  await page.route("**/api/v1/settings/rerank/test", async route => {
    testCalls += 1;
    await route.fulfill({status: 429, contentType: "application/json", body: JSON.stringify({detail: "rerank_rate_limited"})});
  });
  await page.getByTestId("rerank-test").click();
  await expect(page.getByTestId("rerank-test-error")).toBeVisible();
  expect(testCalls).toBe(2);
  await page.unroute("**/api/v1/settings/rerank/test");
  await page.screenshot({path: path.join(stage, "sl07-test-failure.png"), fullPage: false});

  // A pending test belongs to the exact draft that was sent. Editing the
  // endpoint must discard its eventual result and permit a fresh test.
  let releaseProbe!: () => void;
  let probeStarted!: () => void;
  let probeFinished!: () => void;
  const started = new Promise<void>(resolve => { probeStarted = resolve; });
  const release = new Promise<void>(resolve => { releaseProbe = resolve; });
  const finished = new Promise<void>(resolve => { probeFinished = resolve; });
  await page.route("**/api/v1/settings/rerank/test", async route => {
    probeStarted();
    await release;
    await route.fulfill({status: 200, contentType: "application/json", body: JSON.stringify({
      status: "ok", sent_calls: 1, items: [{candidate_id: "probe-0", score: 1}],
    })});
    probeFinished();
  });
  await page.getByTestId("rerank-test").click();
  await started;
  await expect(page.getByTestId("rerank-test")).toBeDisabled();
  await page.getByTestId("rerank-endpoint").fill("http://127.0.0.1:9/v2/rerank");
  await expect(page.getByTestId("rerank-test")).toBeEnabled();
  releaseProbe();
  await finished;
  await page.unroute("**/api/v1/settings/rerank/test");
  await expect(page.getByTestId("rerank-test-result")).toHaveCount(0);
  await expect(page.getByTestId("rerank-test-error")).toHaveCount(0);

  // Exercise the real settings endpoint and local Jina-shaped protocol server
  // end to end, including a provider failure. No browser route mocks apply.
  const bootstrap = JSON.parse(fs.readFileSync(process.env.S15_BOOTSTRAP_FILE!, "utf8"));
  const localModel = `http://127.0.0.1:${bootstrap.model_port}`;
  await page.getByTestId("rerank-endpoint").fill(`${localModel}/sl07/rerank`);
  await page.getByTestId("rerank-test").click();
  await expect(page.getByTestId("rerank-test-result")).toBeVisible({timeout: 20_000});
  await page.getByTestId("rerank-endpoint").fill(`${localModel}/sl07/rerank-fail`);
  await page.getByTestId("rerank-test").click();
  await expect(page.getByTestId("rerank-test-error")).toBeVisible({timeout: 20_000});
  const statsResponse = await page.request.get(`${localModel}/sl07/stats`);
  expect(statsResponse.ok()).toBeTruthy();
  const stats = await statsResponse.json();
  expect(stats.requests.map((item: {pathname: string}) => item.pathname)).toEqual(["/sl07/rerank", "/sl07/rerank-fail"]);
  for (const item of stats.requests) {
    expect(item.query).toBe("Which synthetic sentence describes reranking?");
    expect(item.documents).toHaveLength(3);
    expect(item.documents.every((text: string) => text.length < 100)).toBeTruthy();
  }

  // A saved default reference does not turn the service on.
  await page.getByRole("button", {name: "设为检索默认项", exact: true}).click();
  await page.getByTestId("save-draft").click();
  await expect(page.getByText(/草稿已保存|Draft saved/)).toBeVisible({timeout: 20_000});
  await page.reload();
  await expect(page.getByTestId("rerank-enabled")).not.toBeChecked();
  await expect(page.getByTestId("rerank-api-key")).toHaveValue("***");

  // Explicit enable + save does persist, still without sending a request.
  await page.getByTestId("rerank-enabled").check();
  await page.getByTestId("save-draft").click();
  await expect(page.getByText(/草稿已保存|Draft saved/)).toBeVisible({timeout: 20_000});
  await page.reload();
  await expect(page.getByTestId("rerank-enabled")).toBeChecked();
  expect(testCalls).toBe(2);

  // Concurrent catalog write is a conflict, not a silent overwrite.
  const settings = await page.request.get(`${API}/settings`);
  expect(settings.ok(), await settings.text()).toBeTruthy();
  const settingsBody = await settings.json();
  const current = settingsBody.catalog;
  current.services.rerank.profiles[0].name = "External concurrent edit";
  const external = await page.request.put(`${API}/settings/catalog`, {data: {
    catalog: current, expected_revision: settingsBody.catalog_revision,
  }});
  expect(external.ok(), await external.text()).toBeTruthy();
  await page.getByTestId("rerank-profile-name").fill("Stale browser edit");
  await page.getByTestId("save-draft").click();
  await expect(page.getByText(/catalog changed|重新加载|conflict/i).first()).toBeVisible({timeout: 20_000});
  await page.screenshot({path: path.join(stage, "sl07-conflict.png"), fullPage: false});

  await page.reload();
  await page.setViewportSize({width: 390, height: 844});
  await expect(page.getByTestId("rerank-editor")).toBeVisible({timeout: 30_000});
  expect(await noOverflow(page)).toBeTruthy();
  const mobileBox = await page.getByTestId("rerank-editor").boundingBox();
  expect(mobileBox).not.toBeNull();
  expect((mobileBox?.x ?? 0) + (mobileBox?.width ?? 0)).toBeLessThanOrEqual(391);
  await page.screenshot({path: path.join(stage, "sl07-mobile.png"), fullPage: false});
  await page.evaluate(() => document.documentElement.classList.add("dark"));
  await page.screenshot({path: path.join(stage, "sl07-mobile-dark.png"), fullPage: false});

  await page.setViewportSize({width: 1440, height: 1000});
  await setLanguage(page, "en");
  await page.goto("/settings/rerank");
  await expect(page.getByTestId("rerank-editor")).toBeVisible({timeout: 30_000});
  await expect(page.getByTestId("rerank-enabled")).toBeChecked();
  await expect(page.getByTestId("rerank-editor")).toContainText(/Rerank is enabled|重排已启用/);
  expect(await noOverflow(page)).toBeTruthy();
  await page.screenshot({path: path.join(stage, "sl07-english.png"), fullPage: false});

  expect(observations.errors, observations.errors.join("\n")).toEqual([]);
  // The two deliberate failure probes (429 test, 409 stale save) are the only
  // expected console resource errors. Any other console error remains a fail.
  const unexpectedConsole = observations.consoleErrors.filter(
    text => !/429 \(Too Many Requests\)|409 \(Conflict\)/.test(text),
  );
  expect(unexpectedConsole, unexpectedConsole.join("\n")).toEqual([]);
  expect(observations.external).toEqual([]);
});
