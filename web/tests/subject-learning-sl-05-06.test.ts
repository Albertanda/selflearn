import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import path from "node:path";
import test from "node:test";

test("canonical study panel exposes concepts, complete questions and reviewed relations", () => {
  const panel = readFileSync(path.resolve("components/subjects/learning/ConceptReview.tsx"), "utf8");
  assert.match(panel, /data-testid="canonical-study-panel"/);
  assert.match(panel, /canonical-tab-\$\{key\}/);
  assert.match(panel, /key: "concepts"/);
  assert.match(panel, /key: "questions"/);
  assert.match(panel, /key: "relations"/);
  assert.match(panel, /canonical-merge-open/);
  assert.match(panel, /canonical-split-open/);
  assert.match(panel, /canonical-undo-operation/);
  assert.match(panel, /canonical-source-mention/);
  assert.match(panel, /canonical-alias/);
  const viewer = readFileSync(path.resolve("components/subjects/learning/QuestionViewer.tsx"), "utf8");
  assert.match(viewer, /canonical-question-viewer/);
  assert.match(viewer, /canonical-question-missing/);
  assert.match(viewer, /canonical-answer-null/);
  assert.match(viewer, /SubjectTextRenderer/);
  const review = readFileSync(path.resolve("components/subjects/learning/RelationReview.tsx"), "utf8");
  assert.match(review, /canonical-review-dialog/);
  assert.match(review, /canonical-allow-high-risk/);
  assert.match(review, /canonical-review-confirm/);
  assert.match(review, /canonical-review-reject/);
  assert.match(review, /canonical-review-undo/);
});

test("canonical client uses authenticated learning endpoints and never confirms a candidate by default", () => {
  const client = readFileSync(path.resolve("lib/subject-workbench.ts"), "utf8");
  for (const route of [
    "/learning/concepts",
    "/learning/concepts/commands",
    "/learning/questions",
    "/learning/question-view/",
    "/learning/relations",
    "/learning/review/preview",
    "/learning/review/",
    "/learning/references/",
  ]) assert.ok(client.includes(route), route);
  assert.match(client, /default_selected_ids/);
  assert.match(client, /allow_high_risk/);
  assert.match(client, /source_refs/);
});

test("study page keeps the five subject tabs and hosts the canonical panel inside the existing entry", () => {
  const navigation = readFileSync(path.resolve("lib/subject-ui-navigation.ts"), "utf8");
  assert.match(navigation, /SUBJECT_TABS = \["materials", "study", "wrong", "exam", "summary"\]/);
  const panel = readFileSync(path.resolve("components/subjects/study-index/StudyIndexPanel.tsx"), "utf8");
  assert.match(panel, /<ConceptReview/);
  assert.match(panel, /courseFilter=\{courseFilter\}/);
  const page = readFileSync(path.resolve("app/(workspace)/subjects/[id]/page.tsx"), "utf8");
  assert.match(page, /<StudyIndexPanel/);
  assert.match(page, /withSummarySection\([^)]*active\.course\)/);
});

test("wrongbook resolver offers chapter/concept filters, source return and explicit legacy reasons", () => {
  const wrong = readFileSync(path.resolve("components/subjects/wrongbook/WrongBookQuestionLink.tsx"), "utf8");
  assert.match(wrong, /wrong-question-chapter/);
  assert.match(wrong, /wrong-question-concept/);
  assert.match(wrong, /wrong-question-view-original/);
  assert.match(wrong, /QuestionViewer/);
  assert.match(wrong, /wrong-question-back/);
  assert.match(wrong, /wrongLinkLegacy/);
  assert.match(wrong, /unmappedQuestion/);
});
