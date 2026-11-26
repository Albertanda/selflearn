import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";

import {
  API_ROUTES,
  LearningContractError,
  SCHEMA_VALIDATORS,
  validateCommandEnvelope,
  validateLearningContract,
  validateLocator,
  validateQuestion,
  validateRelation,
  validateSourceRef,
  validateSubjectQuery,
  type Question,
  type SourceRef,
} from "../lib/subject-learning";

const SHA_A = "a".repeat(64);
const SHA_B = "b".repeat(64);

function source(): SourceRef {
  return {
    material_id: "mat_a",
    material_revision: "matrev_1",
    source_sha256: SHA_A,
    text_revision: "txt_1",
    block_id: "blk_1",
    locator: { kind: "page", page: 1 },
    quote: "A block starts from rest.",
    content_hash: SHA_B,
  };
}

function question(): Question {
  return {
    id: "qst_science",
    material_id: "mat_a",
    source_number: "1",
    course_node_ids: ["nod_science"],
    statement_parts: [{
      id: "part_statement",
      kind: "math",
      text: "v=\\sqrt{2gh}",
      source_refs: [source()],
      completeness: "complete",
    }],
    conditions: [],
    subquestions: [],
    source_answer: null,
    source_analysis: null,
    source_refs: [source()],
    extraction_status: "complete",
    missing_parts: [],
    revision: "qrev_1",
  };
}

function expectCode(fn: () => unknown, code: string): void {
  assert.throws(fn, (error: unknown) => error instanceof LearningContractError && error.code === code);
}

test("frontend mirrors the frozen route table and accepts a no-answer question", () => {
  assert.equal(API_ROUTES.query.method, "POST");
  assert.match(API_ROUTES.pipeline_run.path, /pipelines\/\{run_id\}$/);
  assert.equal(validateQuestion(question()).source_answer, null);
});

test("source locators enforce ranges and quote/asset rules", () => {
  expectCode(() => validateLocator({ kind: "page", page: 0 }), "invalid_range");
  expectCode(
    () => validateLocator({ kind: "image_region", image_id: "img", x: 0.9, y: 0, width: 0.2, height: 0.2 }),
    "invalid_range",
  );
  assert.equal(validateSourceRef(source(), "xxA block starts from rest.xx").quote, "A block starts from rest.");
  expectCode(() => validateSourceRef(source(), "not there"), "quote_mismatch");
  const image = { ...source(), quote: null };
  expectCode(() => validateSourceRef(image), "invalid_input");
});

test("unknown fields and forged identity are rejected, query limits are bounded", () => {
  const broken = { ...question(), unexpected: true };
  expectCode(() => validateQuestion(broken), "unknown_field");
  expectCode(
    () => validateCommandEnvelope({
      schema_version: 1,
      request_id: "11111111-1111-4111-8111-111111111111",
      expected_revision: "r1",
      action: "organize",
      payload: { subject_id: "subject-b" },
    }),
    "identity_mismatch",
  );
  assert.equal(validateSubjectQuery({ query: "x", filters: {} }).limit, 10);
  expectCode(() => validateSubjectQuery({ query: "x", filters: {}, limit: 21 }), "invalid_range");
});

test("relation endpoint pairs are checked in the browser too", () => {
  const relation = {
    id: "rel_1",
    predicate: "requires",
    from: { kind: "question", id: "qst_a" },
    to: { kind: "concept", id: "cpt_a" },
    source_refs: [source()],
    origin: "user_asserted",
    review_state: "proposed",
    validity: "current",
    revision: "r1",
  };
  expectCode(() => validateRelation(relation), "invalid_relation_pair");
});

test("backend canonical samples validate without losing a field", () => {
  const dir = process.env.SL01_EVIDENCE_DIR || "tests/fixtures/subject-contracts";
  const samples = JSON.parse(readFileSync(`${dir}/contract-samples.json`, "utf8")) as Record<string, unknown>;
  assert.deepEqual(Object.keys(samples).sort(), Object.keys(SCHEMA_VALIDATORS).sort());
  for (const [name, payload] of Object.entries(samples)) {
    const normalized = validateLearningContract(name, payload);
    assert.deepEqual(normalized, payload, `${name} differs between backend and frontend`);
  }
});
