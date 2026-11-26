import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import path from "node:path";
import test from "node:test";

const read = (rel: string) => readFileSync(path.join(process.cwd(), rel), "utf8");
const panel = () => read("components/subjects/wrongbook/WrongBookPanel.tsx");
const link = () => read("components/subjects/wrongbook/WrongBookQuestionLink.tsx");
const page = () => read("app/(workspace)/subjects/[id]/page.tsx");
const study = () => read("components/subjects/study-index/StudyResultBrowser.tsx");

test("wrong-answer cards keep the real filter and loaded count without inventing a total", () => {
  const source = panel();
  assert.match(source, /const filters = \["", "repeated", "missed", "basic", "mastered"\]/);
  assert.match(source, /data-testid={`subject-wrong-filter-/);
  assert.match(source, /data-testid="wrong-loaded-count"/);
  assert.match(source, /loadedCount/);
  assert.match(source, /filtered\(entries, status\)/);
});

test("question and answer use the shared math renderer; answer is disclosed on demand", () => {
  const source = panel();
  assert.match(source, /SubjectTextRenderer/);
  assert.match(source, /data-testid="wrong-answer-details"/);
  assert.match(source, /<details/);
  assert.match(source, /entry\.question/);
  assert.match(source, /entry\.answer/);
  assert.doesNotMatch(source, /dangerouslySetInnerHTML/);
});

test("correct and incorrect attempts preserve the two opposite booleans", () => {
  const source = panel();
  assert.match(source, /onClick=\{\(\) => onRecord\(entry\.id, true\)\}/);
  assert.match(source, /onClick=\{\(\) => onRecord\(entry\.id, false\)\}/);
  assert.match(page(), /recordAttempt\(entryId, correct\)/);
  assert.match(page(), /correct,/);
  assert.match(page(), /recordAttemptAction/);
  assert.match(page(), /wrongRecordedCorrect/);
  assert.match(page(), /wrongRecordedIncorrect/);
});

test("unassessed mastery stays unassessed rather than zero", () => {
  const source = panel();
  assert.match(source, /mastery: number \| null/);
  assert.match(source, /const unassessed = total === 0 \|\| entry\.mastery == null/);
  assert.match(source, /wrongUnassessed/);
  assert.doesNotMatch(source, /entry\.mastery \?\? 0/);
});

test("archive lives in a menu while original-question linking stays a separate action", () => {
  const source = panel();
  assert.match(source, /<DropdownMenu/);
  assert.match(source, /testId="wrong-entry-more"/);
  assert.match(source, /testId: "archive-wrong-entry"/);
  assert.match(source, /<WrongBookQuestionLink/);
  const linkSource = link();
  assert.match(linkSource, /data-testid="open-wrong-question-link"/);
  assert.match(linkSource, /data-testid="wrong-question-select"/);
  assert.match(linkSource, /data-testid="wrong-question-search"/);
  assert.match(linkSource, /data-testid="wrong-question-load-more"/);
  assert.match(linkSource, /data-testid="wrong-question-original"/);
  assert.match(linkSource, /getWrongBookLink/);
  assert.match(linkSource, /setWrongBookLink/);
  assert.match(linkSource, /expectedRevision: view\.revision/);
});

test("original-question linking is not collapsed into study-index add-to-wrong", () => {
  const source = study();
  assert.match(source, /add-question-to-wrong/);
  assert.match(source, /studyAddWrongHint/);
  const linkSource = link();
  assert.match(linkSource, /wrongLinkHint/);
  assert.doesNotMatch(linkSource, /addQuestionToWrongBook/);
  const pageSource = page();
  assert.match(pageSource, /<WrongBookPanel/);
  assert.doesNotMatch(pageSource, /<WrongBookQuestionLink/);
});
