import assert from "node:assert/strict";
import test from "node:test";
import fs from "node:fs";
import path from "node:path";

const root = process.cwd();

test("subject list has a details entry and no embedded ASR panel", () => {
  const page = fs.readFileSync(path.join(root, "app/(workspace)/subjects/page.tsx"), "utf8");
  assert.match(page, /subject-detail-link/);
  assert.match(page, /subject-upload-link/);
  assert.match(page, /subjectHref/);
  assert.match(page, /Subject details/);
  assert.doesNotMatch(page, /<AsrJobPanel/);
  assert.doesNotMatch(page, /uploadSubjectMaterialAction/);
  assert.doesNotMatch(page, /tab=knowledge/);
});

test("subject detail uses the five canonical entries and a Suspense query boundary", () => {
  const page = fs.readFileSync(path.join(root, "app/(workspace)/subjects/[id]/page.tsx"), "utf8");
  const header = fs.readFileSync(path.join(root, "components/subjects/SubjectHeader.tsx"), "utf8");
  assert.match(page, /Suspense/);
  assert.match(page, /useSearchParams/);
  assert.match(page, /parseSubjectLocation/);
  assert.match(page, /subject-tab-materials/);
  assert.match(page, /subject-tab-study/);
  assert.match(page, /subject-tab-wrong/);
  assert.match(page, /subject-tab-exam/);
  assert.match(page, /subject-tab-summary/);
  assert.match(page, /subject-panel-materials/);
  assert.match(page, /subject-panel-study/);
  assert.match(page, /MaterialsWorkbench/);
  assert.match(page, /StudyIndexPanel/);
  assert.match(page, /SubjectSummaryPanel/);
  assert.match(page, /LessonWorkspace/);
  assert.match(header, /subject-title/);
  assert.match(header, /subject-back/);
  assert.match(header, /subject-export/);
  assert.match(page, /subject-shell/);
  assert.doesNotMatch(page, /\["knowledge"/);
  assert.doesNotMatch(page, /tab === "knowledge"/);
  assert.doesNotMatch(page, /tab === "profile"/);
  assert.doesNotMatch(page, /tab === "review"/);
  assert.doesNotMatch(page, /期末考点/);
});

test("materials and study are separate branches, not hidden together", () => {
  const page = fs.readFileSync(path.join(root, "app/(workspace)/subjects/[id]/page.tsx"), "utf8");
  assert.match(page, /active\.tab === "materials"[\s\S]*?<MaterialsWorkbench/);
  assert.match(page, /active\.tab === "study"[\s\S]*?<StudyIndexPanel/);
  assert.doesNotMatch(page, /hidden[\s\S]{0,200}<StudyIndexPanel/);
});

test("draft protection is wired into the page and editing surfaces", () => {
  const page = fs.readFileSync(path.join(root, "app/(workspace)/subjects/[id]/page.tsx"), "utf8");
  const workbench = fs.readFileSync(path.join(root, "components/subjects/materials/MaterialsWorkbench.tsx"), "utf8");
  const visual = fs.readFileSync(path.join(root, "components/subjects/materials/DocumentVisualReview.tsx"), "utf8");
  const lecture = fs.readFileSync(path.join(root, "components/subjects/lectures/LectureWorkspace.tsx"), "utf8");
  const upload = fs.readFileSync(path.join(root, "components/subjects/materials/MaterialUploadDialog.tsx"), "utf8");
  assert.match(page, /SubjectUiProvider/);
  assert.match(page, /requestLeave/);
  assert.match(page, /beforeunload|useSubjectDraft/);
  assert.match(workbench, /useSubjectDraft/);
  assert.match(workbench, /requestLeave/);
  assert.match(visual, /useSubjectDraft/);
  assert.match(lecture, /kind: "lecture-raw"/);
  assert.match(lecture, /kind: "lecture-clean"/);
  assert.match(lecture, /kind: "lecture-paste"/);
  assert.match(upload, /kind: "material-upload"/);
});
