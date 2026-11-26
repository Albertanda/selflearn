import {expect, type APIRequestContext} from "@playwright/test";
import {randomUUID} from "node:crypto";

// Call only at an explicit build step. Upload helpers must remain prepare-only.
export async function buildRetrieval(request: APIRequestContext, base: string, materialIds: string[]) {
  const revision = (await (await request.get(base)).json()).revision;
  const response = await request.post(`${base}/index-builds`, {data: {
    request_id: randomUUID(), expected_catalog_revision: revision,
    material_ids: materialIds, index_types: ['retrieval'],
  }});
  expect(response.status(), await response.text()).toBe(200);
  const id = (await response.json()).build_id;
  let result: any;
  await expect.poll(async () => {
    result = await (await request.get(`${base}/index-builds/${id}`)).json();
    return result.job.status;
  }, {timeout: 120_000}).toMatch(/^(completed|failed|interrupted|cancelled)$/);
  expect(result.job.status, JSON.stringify(result)).toBe('completed');
  expect(result.coverage.retrieval.complete).toBe(materialIds.length);
  return result;
}
