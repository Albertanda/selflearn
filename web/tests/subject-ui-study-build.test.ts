import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import path from "node:path";
import test from "node:test";

const read = (rel: string) => readFileSync(path.join(process.cwd(), rel), "utf8");

const panel = () => read("components/subjects/study-index/StudyIndexPanel.tsx");
const dialog = () => read("components/subjects/study-index/StudyBuildDialog.tsx");
const summary = () => read("components/subjects/study-index/StudyTaskSummary.tsx");

test("opening the build surface never creates a study job", () => {
  const source = panel();
  const open = source.indexOf('data-testid="open-study-build"');
  assert.ok(open > 0);
  const before = source.slice(Math.max(0, open - 600), open + 500);
  assert.match(before, /setBuildOpen\(true\)/);
  assert.doesNotMatch(before, /build\(\)/);

  const stale = source.slice(source.indexOf('data-testid="study-needs-rebuild"'), source.indexOf('data-testid="study-needs-rebuild"') + 800);
  assert.match(stale, /setBuildOpen\(true\)/);
  assert.doesNotMatch(stale, /build\(\)/);
  assert.match(source, /onClose=\{\(\) => setBuildOpen\(false\)\}/);
});

test("the dialog contains all original scope, budget and quality controls", () => {
  const source = dialog();
  assert.match(source, /<SubjectDialog/);
  assert.match(source, /testId="study-build-dialog"/);
  assert.match(source, /data-testid="study-material-checkbox"/);
  assert.match(source, /data-testid="study-project-selector"/);
  assert.match(source, /data-testid="study-project-add"/);
  assert.match(source, /data-testid="study-select-all"/);
  assert.match(source, /data-testid="study-clear-selection"/);
  assert.match(source, /data-testid="study-quality-authorization"/);
  assert.match(source, /data-testid="study-source-budget"/);
  assert.match(source, /data-testid="study-budget-hint"/);
  assert.match(source, /data-testid="build-study-index"/);
  assert.match(source, /onClick=\{\(\) => onSubmit\(/);
  assert.match(source, /BudgetEditor/);
  assert.match(source, /closeTestId="study-build-close"/);
  assert.match(source, /data-testid="study-build-cancel"/);
  assert.match(source, /data-testid="study-build-error"/);
});

test("one submit keeps the original build request fields", () => {
  const source = panel();
  const build = source.slice(source.indexOf("async function build"), source.indexOf("async function retryPartial"));
  assert.equal((build.match(/createStudyJob\(/g) ?? []).length, 1);
  assert.match(build, /expectedRevision: status\.revision/);
  assert.match(build, /materialIds: selectedIds/);
  assert.match(build, /allowQualityReview/);
  assert.doesNotMatch(build, /max_materials|max_windows|output_budget/);
});

test("partial continuation retries the same durable job instead of rebuilding", () => {
  const source = panel();
  const retry = source.slice(source.indexOf("async function retryPartial"), source.indexOf("async function reviewRelation"));
  assert.match(retry, /client\.retryJob\(job\.job_id, job\.revision\)/);
  assert.doesNotMatch(retry, /createStudyJob|createMaterial|rebuild/i);
  assert.match(summary(), /onRetryPartial\(latest\)/);
  assert.match(summary(), /latest\?\.can_retry/);
});

test("coverage scopes, budget exhaustion and per-task failures remain visible", () => {
  const source = summary();
  assert.match(source, /data-testid="study-coverage-scopes"/);
  assert.match(source, /data-testid="study-current-coverage"/);
  assert.match(source, /data-testid="study-historical-coverage"/);
  assert.match(source, /studyThisJobCoverage/);
  assert.match(source, /studyCurrentCoverage/);
  assert.match(source, /studyHistoricalCoverage/);
  assert.match(source, /data-testid="study-budget-exhausted"/);
  assert.match(source, /data-testid="study-job-error"/);
  assert.match(source, /data-testid="study-stop-reason"/);
  assert.match(source, /data-testid="study-preparation"/);
  assert.match(source, /data-testid="study-diagnostics"/);
  assert.match(source, /data-testid="study-task-details"/);
});

test("quality authorization is scoped in memory and not persisted", () => {
  const source = panel();
  assert.match(source, /useState\(false\)/);
  assert.doesNotMatch(source, /localStorage|sessionStorage/);
  assert.match(source, /onQualityChange=\{setAllowQualityReview\}/);
  assert.match(read("app/(workspace)/subjects/[id]/page.tsx"), /key=\{subjectId\}/);
});
