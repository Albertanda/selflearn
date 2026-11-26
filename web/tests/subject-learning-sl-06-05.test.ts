import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import path from "node:path";
import test from "node:test";
import { LearningContractError, validateLearningContract } from "../lib/subject-learning";

function read(relative: string): string {
  return readFileSync(path.resolve(relative), "utf8");
}

test("query usage preserves unknown network calls and rejects invalid counts", () => {
  const payload = { generation_id: "gen_a", intent: "unknown", results: [], coverage: { numerator: null, denominator: null }, degraded_reasons: [], usage: { wire_calls: null as unknown, input_tokens: null, output_tokens: null, reused_units: 0 } };
  for (const value of [null, 0, 3]) {
    payload.usage.wire_calls = value;
    const result = validateLearningContract("query_result", payload) as { usage: { wire_calls: number | null } };
    assert.equal(result.usage.wire_calls, value);
  }
  for (const value of [-1, true]) {
    payload.usage.wire_calls = value;
    assert.throws(() => validateLearningContract("query_result", payload), LearningContractError);
  }
});

test("subject search reuses the existing study entry and source preview", () => {
  const component = read("components/subjects/learning/SubjectSearch.tsx");
  const panel = read("components/subjects/study-index/StudyIndexPanel.tsx");
  const nav = read("lib/subject-ui-navigation.ts");
  const page = read("app/(workspace)/subjects/[id]/page.tsx");
  assert.match(component, /data-testid="subject-search"/);
  assert.match(component, /data-testid="subject-search-input"/);
  assert.match(component, /data-testid="subject-search-results"/);
  assert.match(component, /data-testid="subject-search-source"/);
  assert.match(component, /testId="subject-search-source-dialog"/);
  assert.match(component, /MaterialTextPreview/);
  assert.match(component, /SubjectTextRenderer/);
  assert.match(component, /searchSubject\(/);
  assert.match(component, /riskMode/);
  assert.match(component, /data-testid="subject-search-risk"/);
  assert.match(component, /courseFilter\?\.materialIds/);
  assert.match(component, /requestLeave/);
  assert.match(component, /flex-wrap/);
  assert.match(component, /min-w-0/);
  assert.match(panel, /<SubjectSearch/);
  assert.match(panel, /<ConceptReview/);
  assert.match(nav, /SUBJECT_TABS = \["materials", "study", "wrong", "exam", "summary"\]/);
  assert.match(page, /<StudyIndexPanel/);
  assert.match(page, /withSummarySection\([^)]*active\.course\)/);
});

test("query page contracts mirror the versioned backend envelope", () => {
  const learning = read("lib/subject-learning.ts");
  assert.match(learning, /ReadQueryEnvelope = \{ schema_version: 1; query: SubjectQuery; risk_mode\?: boolean \}/);
  assert.match(learning, /QueryPage = \{[\s\S]*?schema_version: 1;[\s\S]*?query_result: QueryResult;[\s\S]*?total: number;[\s\S]*?next_cursor: string \| null/);
  assert.match(learning, /validateQueryPage/);
  assert.match(learning, /query_page/);
  assert.match(learning, /risk_mode/);
  const workbench = read("lib/subject-workbench.ts");
  assert.match(workbench, /async searchSubject\(/);
  assert.match(workbench, /\/learning\/query/);
  assert.match(workbench, /schema_version: 1/);
  assert.match(workbench, /validateQueryPage/);
});

test("subject search is honestly scoped and does not widen results", () => {
  const component = read("components/subjects/learning/SubjectSearch.tsx");
  assert.match(component, /reasonNoReadyKb/);
  assert.match(component, /reasonNoEvidence/);
  assert.match(component, /reasonVectorUnavailable/);
  assert.match(component, /reasonFilterNoMatch/);
  assert.match(component, /reasonStale/);
  assert.match(component, /degraded_reasons/);
  assert.match(component, /subjectSearch\.coverage/);
  assert.match(component, /subjectSearch\.wholeQuestion/);
  assert.match(component, /subjectSearch\.excerpt/);
  assert.match(component, /emptyHint/);
  assert.doesNotMatch(component, /window\.location|router\.push|window\.history/);
});
