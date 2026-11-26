import assert from "node:assert/strict";
import {readFileSync} from "node:fs";
import path from "node:path";
import test from "node:test";

const read = (rel: string) => readFileSync(path.join(process.cwd(), rel), "utf8");

test("quality review uses new quality jobs instead of the old visual worker", () => {
  const component = read("components/subjects/materials/DocumentQualityReview.tsx");
  assert.match(component, /createDocumentQualityJob/);
  assert.match(component, /importDocumentFusionQualityCandidates/);
  assert.match(component, /confirmDocumentFusionQuality/);
  assert.match(component, /action: "select"/);
  assert.match(component, /action: "revoke"/);
  assert.match(component, /document-quality-pending/);
  assert.match(component, /390|flex-wrap/);
  assert.doesNotMatch(component, /createDocumentFusionVisualJob/);
});

test("quality panel distinguishes machine review from user confirmation and protects drafts", () => {
  const component = read("components/subjects/materials/DocumentQualityReview.tsx");
  assert.match(component, /machine_reviewed|user_confirmed|qualityMachineDetails/);
  assert.match(component, /qualityDraftUnsaved/);
  assert.match(component, /generation/);
  assert.match(component, /AbortController|owner !== generation\.current/);
});

test("fusion panel mounts the quality review and keeps manual/index boundaries", () => {
  const panel = read("components/subjects/materials/DocumentFusionPanel.tsx");
  assert.match(panel, /DocumentQualityReview/);
  assert.match(panel, /onDirty/);
  assert.match(panel, /accept-partial/);
});
