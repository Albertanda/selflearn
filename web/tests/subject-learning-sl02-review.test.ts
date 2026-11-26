import assert from "node:assert/strict";
import test from "node:test";

import {
  materialJobIsCurrent,
  materialPrimaryState,
  materialPublicationIsCurrent,
} from "../lib/subject-workbench";

const material = {material_id: "mat_a", revision: "r2", index_state: "indexed" as const};
const publication = {
  material_id: "mat_a", material_revision: "r2", current: true,
  auto_published: true, candidate_only: false, omitted_units: [],
};

test("obsolete job identities cannot mark a current material failed or processing", () => {
  const oldJob = {
    status: "running" as const, error: null,
    source_set: [{material_id: "mat_a", material_revision: "r1", sha256: "a".repeat(64)}],
  };
  assert.equal(materialJobIsCurrent(material, oldJob), false);
  assert.equal(materialPrimaryState(material, oldJob, publication), "available");
  assert.equal(materialPrimaryState(material, {...oldJob, status: "failed",
    error: {code: "workbench_document_blocked", message: "old", retryable: true}}, publication), "available");
  assert.equal(materialJobIsCurrent(material, {source_set: [{...oldJob.source_set[0], material_revision: "r2"}]}), true);
});

test("published generations must match current material and source validity", () => {
  assert.equal(materialPublicationIsCurrent(material, publication), true);
  for (const invalid of [
    {...publication, current: false},
    {...publication, material_revision: "r1"},
    {...publication, material_id: "mat_other"},
  ]) assert.equal(materialPublicationIsCurrent(material, invalid), false);
  assert.equal(materialPrimaryState(material, null, {...publication, current: false}), "awaiting_review");
});

test("an unrelated upload in the same KB cannot assign its VLM failure to a text file", () => {
  const job = {status: "failed" as const, error: {code: "workbench_document_blocked", message: "vision", retryable: true},
    source_set: [{material_id: material.material_id, material_revision: material.revision, sha256: "a".repeat(64)}],
    target_material_ids: ["mat_image"],
  };
  assert.equal(materialJobIsCurrent(material, job), false);
  assert.equal(materialPrimaryState(material, job, publication), "available");
});
