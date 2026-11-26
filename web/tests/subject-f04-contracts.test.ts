import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import path from "node:path";
import test from "node:test";

const evidence = process.env.SL01_EVIDENCE_DIR || "tests/fixtures/subject-contracts";
const sample = JSON.parse(readFileSync(path.join(evidence, "document-policy-samples.json"), "utf8"));

test("F04 cross-language policy and auto-repair samples keep independent defaults", () => {
  assert.equal(sample.schema_version, 1);
  assert.equal(sample.policy_default.auto_repair_after_parse, true);
  assert.equal(sample.policy_default.revision, "dpol_default");
  assert.equal(sample.policy_disabled.auto_repair_after_parse, false);
  assert.equal(sample.parse_request_legacy.auto_repair_after_parse, null);
  assert.equal(sample.parse_request_override_false.auto_repair_after_parse, false);
  assert.equal(sample.auto_repair_dto.status, "completed");
  assert.equal(sample.auto_repair_dto.target_count, 17);
  assert.equal(sample.auto_repair_dto.succeeded, 17);
  assert.equal(sample.derived_budget.max_wire_calls, 34);
  assert.equal(sample.parent_budget.max_single_output, 2048);
});
