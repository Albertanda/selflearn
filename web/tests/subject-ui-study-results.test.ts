import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import path from "node:path";
import test from "node:test";

const read = (rel: string) => readFileSync(path.join(process.cwd(), rel), "utf8");
const browser = () => read("components/subjects/study-index/StudyResultBrowser.tsx");
const panel = () => read("components/subjects/study-index/StudyIndexPanel.tsx");

test("three study views keep their real concepts, questions and relations", () => {
  const source = browser();
  assert.match(source, /type StudyTab = "concepts" \| "questions" \| "relations"/);
  assert.match(source, /subjectWorkbench\.studyConcepts/);
  assert.match(source, /subjectWorkbench\.studyQuestions/);
  assert.match(source, /subjectWorkbench\.studyRelations/);
  assert.match(source, /data-testid=\{`study-tab-\$\{key\}`\}/);
  assert.match(source, /key: "concepts" as const/);
  assert.match(source, /key: "questions" as const/);
  assert.match(source, /key: "relations" as const/);
  assert.match(source, /data-testid="study-concept-row"/);
  assert.match(source, /data-testid="study-question-row"/);
  assert.match(source, /data-testid="study-load-more"/);
  assert.match(source, /onLoadMore/);
});

test("search remains concepts/questions only while relation review keeps its filter", () => {
  const source = browser();
  assert.match(source, /tab !== "relations"/);
  assert.match(source, /data-testid="study-search"/);
  assert.match(source, /onKeyDown=\{event =>/);
  assert.match(source, /data-testid="study-relation-filter"/);
  assert.match(panel(), /reviewState/);
  assert.match(panel(), /changeRelationFilter/);
  assert.match(panel(), /client\.listStudyRelations/);
});

test("concept detail preserves sources, signals, questions, relations and wrong entries", () => {
  const source = browser();
  const detail = source.slice(source.indexOf('data-testid="study-concept-detail"'), source.indexOf('data-testid="study-question-detail"'));
  assert.match(detail, /source_links/);
  assert.match(detail, /study-signal/);
  assert.match(detail, /exam_signals/);
  assert.match(detail, /questions\.confirmed/);
  assert.match(detail, /wrong_entries/);
  assert.match(detail, /relations/);
  assert.match(detail, /statusTone\(source\.status === "current"\)/);
  assert.match(detail, /studyUnassessed/);
  assert.match(detail, /onReviewSignal/);
});

test("question detail keeps answer, analysis, past/derived source, links and original-question actions", () => {
  const source = browser();
  const detail = source.slice(source.indexOf('data-testid="study-question-detail"'));
  assert.match(detail, /question\.source_answer/);
  assert.match(detail, /question\.source_analysis/);
  assert.match(detail, /source_material\.kind === "past_exam"/);
  assert.match(detail, /source_material\.derived_source/);
  assert.match(detail, /source_links/);
  assert.match(detail, /related_questions/);
  assert.match(detail, /exam_signals/);
  assert.match(detail, /wrong_entries/);
  assert.match(detail, /add-question-to-wrong/);
  assert.match(detail, /SubjectTextRenderer/);
  assert.doesNotMatch(detail, /dangerouslySetInnerHTML/);
});

test("relation review keeps confirm, reject, same-question correction and manual relation", () => {
  const source = browser();
  assert.match(source, /onReviewRelation\(relation, "confirmed"\)/);
  assert.match(source, /onReviewRelation\(relation, "rejected"\)/);
  assert.match(source, /onCorrectSame\(relation\)/);
  assert.match(source, /predicate === "similar_to"/);
  assert.match(source, /data-testid="study-manual-relation"/);
  assert.match(source, /data-testid="study-manual-save"/);
  assert.match(source, /tab === "relations"/);
  assert.match(source, /data-testid="study-manual-relation"/);
});

test("narrow detail has a real back path with list scroll and focus restoration", () => {
  const source = browser();
  assert.match(source, /listRef/);
  assert.match(source, /savedScroll/);
  assert.match(source, /lastFocus/);
  assert.match(source, /setMobileDetail\(true\)/);
  assert.match(source, /listRef\.current\.scrollTop = savedScroll\.current/);
  assert.match(source, /lastFocus\.current\?\.focus\(\)/);
  assert.match(source, /data-testid="study-back-to-results"/);
  assert.match(source, /lg:hidden/);
  assert.match(source, /hidden lg:block/);
});

test("no invented concept/question creation API is introduced", () => {
  const source = panel() + browser();
  assert.doesNotMatch(source, /createStudyConcept|createStudyQuestion|updateStudyConcept|deleteStudyConcept/);
  assert.match(source, /client\.createStudyRelation/);
  assert.match(source, /client\.reviewStudyRelation/);
  assert.match(source, /client\.reviewStudySignal/);
  assert.match(source, /client\.addQuestionToWrongBook/);
});
