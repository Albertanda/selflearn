import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";

import {
  validateBudget,
  validateBudgetSettings,
} from "../lib/subject-learning";

const LEGACY = {
  max_wire_calls: 2,
  max_input_tokens: 1000,
  max_output_tokens: 200,
  max_single_output: 100,
  max_concurrency: 1,
  deadline_at: "2026-11-04T01:00:00Z",
};

const LIMITED = {
  version: 2,
  mode: "limited",
  max_wire_calls: 128,
  max_input_tokens: 8_000_000,
  max_output_tokens: 524_288,
  max_single_output: 4096,
  max_concurrency: 2,
  deadline_at: null,
};

const UNLIMITED = {
  version: 2,
  mode: "unlimited",
  max_wire_calls: null,
  max_input_tokens: null,
  max_output_tokens: null,
  max_single_output: 4096,
  max_concurrency: 2,
  deadline_at: null,
};

test("Budget V2 keeps legacy fields and nulls unlimited cumulative limits", () => {
  const legacy = validateBudget(LEGACY);
  assert.equal(legacy.version, undefined);
  assert.equal(legacy.max_wire_calls, 2);

  const limited = validateBudget(LIMITED);
  assert.equal(limited.version, 2);
  assert.equal(limited.mode, "limited");
  assert.equal(limited.max_wire_calls, 128);

  const unlimited = validateBudget(UNLIMITED);
  assert.equal(unlimited.version, 2);
  assert.equal(unlimited.mode, "unlimited");
  assert.equal(unlimited.max_wire_calls, null);
  assert.equal(unlimited.max_input_tokens, null);
  assert.equal(unlimited.max_output_tokens, null);
  assert.equal(unlimited.deadline_at, null);
});

test("Budget V2 rejects boolean, zero and partially-null unlimited values", () => {
  for (const value of [
    {...LIMITED, max_wire_calls: 0},
    {...LIMITED, max_wire_calls: false},
    {...LIMITED, max_single_output: 0},
    {...LIMITED, max_concurrency: 5},
    {...UNLIMITED, max_wire_calls: 0},
    {...UNLIMITED, max_output_tokens: 1},
  ]) {
    assert.throws(() => validateBudget(value), /invalid|must|requires/);
  }
});

test("cross-language budget samples include V1, V2 modes and unlimited summary nulls", () => {
  const dir = process.env.SL01_EVIDENCE_DIR || "tests/fixtures/subject-contracts";
  const samples = JSON.parse(readFileSync(`${dir}/budget-samples.json`, "utf8")) as Record<string, any>;
  assert.equal(samples.legacy.version, undefined);
  assert.equal(validateBudget(samples.legacy).max_wire_calls, 2);
  assert.equal(validateBudget(samples.limited).mode, "limited");
  assert.equal(validateBudget(samples.unlimited).mode, "unlimited");
  assert.equal(samples.summary.remaining.wire_calls, null);
  assert.equal(samples.summary.remaining.input_tokens, null);
  assert.equal(samples.summary.remaining.output_tokens, null);
  assert.equal(samples.summary.budget.mode, "unlimited");
  const settings = validateBudgetSettings(samples.settings);
  assert.equal(settings.learning_index.max_wire_calls, 128);
  assert.equal(settings.learning_index.deadline_seconds, 86_400);
  assert.equal(settings.retrieval_index.max_wire_calls, 256);
});


test("unlimited defaults preserve an explicitly configured deadline", () => {
  const group = {...UNLIMITED, deadline_seconds: 3600};
  const {deadline_at, ...defaults} = group;
  void deadline_at;
  const settings = validateBudgetSettings({schema_version: 1, revision: "bset_test", learning_index: defaults, retrieval_index: defaults, updated_at: null});
  assert.equal(settings.learning_index.deadline_seconds, 3600);
  const {updated_at, ...withoutOptionalFields} = {schema_version: 1, revision: "bset_test", learning_index: defaults, retrieval_index: defaults, updated_at: null};
  void updated_at;
  assert.equal(validateBudgetSettings(withoutOptionalFields).updated_at, null);
});
