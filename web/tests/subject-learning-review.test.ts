import assert from "node:assert/strict";
import { readFileSync, writeFileSync } from "node:fs";
import test from "node:test";
import {
  API_ROUTES, LearningContractError, validateLearningContract,
  validateSourceRef, validateBudget, validateUsageRecord,
  validateCourseTree, validateRelation, validateRelationGraph,
  validateUnitQuality,
} from "../lib/subject-learning";

type Case = { name: string; schema: string; payload: unknown; expected: string; python_outcome: string };
const evidenceDir = process.env.SL01_REVIEW_EVIDENCE_DIR;
const manifest = evidenceDir ? JSON.parse(readFileSync(`${evidenceDir}/review-cases.json`, "utf8")) as { cases: Case[]; api_routes: unknown } : undefined;
const source = { material_id: "mat_a", material_revision: "r1", source_sha256: "a".repeat(64), text_revision: "t1", block_id: "b1", locator: { kind: "page", page: 1 }, quote: "source", content_hash: "b".repeat(64) };
const part = { id: "p1", kind: "text", text: "source", source_refs: [source], completeness: "complete" };
const question = { id: "qst_a", material_id: "mat_a", source_number: null, course_node_ids: [], statement_parts: [part], conditions: [], subquestions: [], source_answer: null, source_analysis: null, source_refs: [source], extraction_status: "complete", missing_parts: [], revision: "r1" };
const budget = { max_wire_calls: 1, max_input_tokens: 10, max_output_tokens: 10, max_single_output: 10, max_concurrency: 1, deadline_at: null };
const migration = { schema_version: 1, source_versions: { materials: "legacy_1" }, counts: {}, unmapped_items: [], required_bytes: 0, available_bytes: 0, backup_required: true, rollback_supported: true };
const localCases: Omit<Case, "python_outcome">[] = [
  { name: "whole_scope_unknown_field", schema: "material_binding", payload: { id: "bnd_a", material_id: "mat_a", course_node_id: "nod_a", source_scope: { kind: "whole", surprise: true }, source_revision: "r1", validity: "current" }, expected: "unknown_field" },
  { name: "astral_query_codepoint_boundary", schema: "subject_query", payload: { query: "𠮷".repeat(2000), filters: {} }, expected: "accepted" },
  { name: "explicit_null_limit", schema: "subject_query", payload: { query: "x", filters: {}, limit: null }, expected: "invalid_input" },
  { name: "explicit_null_mode", schema: "subject_query", payload: { query: "x", filters: {}, mode: null }, expected: "invalid_enum" },
  { name: "explicit_null_filter", schema: "subject_query", payload: { query: "x", filters: { roles: null } }, expected: "invalid_input" },
  { name: "one_sided_coverage", schema: "query_result", payload: { generation_id: "gen_a", intent: "unknown", results: [], coverage: { numerator: null, denominator: 1 }, degraded_reasons: [], usage: { wire_calls: 0, input_tokens: null, output_tokens: null, reused_units: 0 } }, expected: "invalid_range" },
  { name: "impossible_deadline", schema: "budget", payload: { ...budget, deadline_at: "2026-02-30T00:00:00Z" }, expected: "invalid_input" },
  { name: "incomplete_condition_complete_question", schema: "question", payload: { ...question, conditions: [{ ...part, completeness: "incomplete" }] }, expected: "incomplete_cannot_be_complete" },
  { name: "unknown_subquestion_complete_question", schema: "question", payload: { ...question, subquestions: [{ id: "sub1", label: "a", statement_parts: [{ ...part, kind: "unknown", completeness: "unknown" }] }] }, expected: "incomplete_cannot_be_complete" },
  { name: "unknown_schema_inherited_name", schema: "toString", payload: {}, expected: "unknown_schema" },
  { name: "unknown_schema_proto", schema: "__proto__", payload: {}, expected: "unknown_schema" },
  { name: "migration_unknown_version", schema: "migration_preview", payload: { ...migration, schema_version: 2 }, expected: "unsupported_schema_version" },
  { name: "unsafe_budget_integer", schema: "budget", payload: { ...budget, max_wire_calls: 2 ** 53 }, expected: "invalid_input" },
];
function outcome(row: Omit<Case, "python_outcome">): string {
  try { validateLearningContract(row.schema, row.payload); }
  catch (error) { return error instanceof LearningContractError ? error.code : (error as Error).name; }
  return "accepted";
}
for (const row of manifest?.cases ?? localCases) {
  test(`review semantic boundary: ${row.name}`, () => assert.equal(outcome(row), row.expected));
}
for (const row of manifest?.cases ?? []) {
  test(`review Python/TypeScript parity: ${row.name}`, () => assert.equal(outcome(row), row.python_outcome));
  if (row.name === "migration_proto_key_preserved") {
    test("review migration preserves arbitrary map keys", () => assert.deepEqual(validateLearningContract(row.schema, row.payload), row.payload));
  }
}
test("review API route table is byte-equivalent", { skip: !manifest }, () => assert.deepEqual(API_ROUTES, manifest?.api_routes));
test("review source range fits the supplied codepoint block", () => {
  assert.throws(() => validateSourceRef({
    material_id: "mat_a", material_revision: "r1", source_sha256: "a".repeat(64), text_revision: "t1",
    block_id: "b1", locator: { kind: "text_range", start: 0, end: 3 }, quote: "😀", content_hash: "b".repeat(64),
  }, "😀a"), LearningContractError);
});
test("review budget rejects nonfinite numbers and bools", () => {
  for (const value of [NaN, Infinity, -Infinity, true, 2 ** 53]) {
    assert.throws(() => validateBudget({ ...budget, max_wire_calls: value }), LearningContractError);
  }
});
test("review unknown usage stays null and cannot claim zero", () => {
  const usage = { attempt_id: "att_a", provider_profile_id: "prof_a", model_id: "fixture", status: "unknown", reserved_input_tokens: 1, reserved_output_tokens: 1, actual_input_tokens: null, actual_output_tokens: null, actual_reasoning_tokens: null, usage_source: "unavailable", units: 1, cache_reused: false, diagnostic_code: null };
  assert.equal(validateUsageRecord(usage).actual_output_tokens, null);
  assert.throws(() => validateUsageRecord({ ...usage, actual_output_tokens: 0 }), LearningContractError);
});
test("review course depth, cycle and cross-subject relation graph constraints", () => {
  const nodes = Array.from({ length: 9 }, (_, i) => ({ id: `nod_${i}`, parent_id: i ? `nod_${i - 1}` : null, title: "节点", order: 0, node_kind: "topic", revision: "r1" }));
  assert.equal(validateCourseTree(nodes.slice(0, 8)).length, 8);
  assert.throws(() => validateCourseTree(nodes), LearningContractError);
  assert.throws(() => validateCourseTree([{ ...nodes[0], parent_id: "nod_1" }, nodes[1]]), LearningContractError);
  const relation = (start = "cpt_a", end = "cpt_b") => ({ id: `rel_${start}`, predicate: "requires", from: { kind: "concept", id: start }, to: { kind: "concept", id: end }, source_refs: [source], origin: "user_asserted", review_state: "confirmed", validity: "current", revision: "r1" });
  assert.throws(() => validateRelation(relation(), { "concept:cpt_a": "science", "concept:cpt_b": "language" }), LearningContractError);
  assert.throws(() => validateRelationGraph([relation(), relation("cpt_b", "cpt_a")]), LearningContractError);
  assert.equal(validateRelationGraph(Array.from({ length: 1500 }, (_, i) => relation(`cpt_${i}`, `cpt_${i + 1}`))).length, 1500);
});
test("review all 192 quality dimension combinations remain independent", () => {
  for (const processing of ["pending", "processed", "failed", "unsupported"])
    for (const risk of ["pass", "warning", "error", "unknown"])
      for (const review_state of ["unreviewed", "accepted", "rejected"])
        for (const validity of ["current", "stale", "deleted", "unavailable"]) {
          const quality = { unit_id: "unit_a", locator: { kind: "page", page: 1 }, processing, risk, review_state, validity, rule_version: "r1", issues: [], coverage: { numerator: null, denominator: null } };
          assert.deepEqual(validateUnitQuality(quality), quality);
        }
});
test("review all 288 relation endpoint combinations", () => {
  const allowed: Record<string, string[]> = { explains: ["material:concept"], exercises: ["question:concept"], similar_to: ["question:question"], same_question: ["question:question"], exam_signal: ["exam_signal:concept", "exam_signal:question"], wrong_attempt_of: ["wrong_entry:question"], requires: ["concept:concept"], applies_under: ["concept:concept"] };
  const kinds = ["material", "concept", "question", "exam_signal", "wrong_entry", "course_node"];
  for (const [predicate, pairs] of Object.entries(allowed)) for (const left of kinds) for (const right of kinds) {
    const edge = { id: "rel_a", predicate, from: { kind: left, id: "ent_a" }, to: { kind: right, id: "ent_b" }, source_refs: [source], origin: "user_asserted", review_state: "confirmed", validity: "current", revision: "r1", ...(predicate === "exam_signal" ? { exam_signal: { claim: "uncertain", quote: "source", term: null, exam_year: null } } : {}) };
    if (pairs.includes(`${left}:${right}`)) assert.equal(validateRelation(edge).predicate, predicate);
    else assert.throws(() => validateRelation(edge), (error: unknown) => error instanceof LearningContractError && error.code === "invalid_relation_pair");
  }
});
if (evidenceDir && manifest) {
  writeFileSync(`${evidenceDir}/typescript-outcomes.json`, JSON.stringify(manifest.cases.map(row => ({ name: row.name, expected: row.expected, python_outcome: row.python_outcome, typescript_outcome: outcome(row) })), null, 2));
}
