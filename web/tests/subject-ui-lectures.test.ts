import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import path from "node:path";
import test from "node:test";

const read = (rel: string) => readFileSync(path.join(process.cwd(), rel), "utf8");
const lecture = () => read("components/subjects/lectures/LectureWorkspace.tsx");
const asr = () => read("components/subjects/AsrJobPanel.tsx");
const page = () => read("app/(workspace)/subjects/[id]/page.tsx");

test("records the lecture workflow name and keeps upload as the primary surface", () => {
  const source = lecture();
  assert.match(source, /<AsrJobPanel/);
  assert.match(source, /subjectWorkbench\.recordingUploadTitle/);
  assert.match(source, /data-testid="toggle-paste-lecture"/);
  assert.match(source, /data-testid="refresh-lectures"/);
  assert.match(asr(), /data-testid="asr-job-panel"/);
  assert.match(asr(), /JOB_STATUS|jobStatusText/);
  assert.match(asr(), /data-testid="asr-file-input"/);
});

test("raw and clean requests keep their original versions and selected blocks", () => {
  const source = lecture();
  assert.match(source, /saveRawRevision\(detail\.lecture\.lecture_id, \{\s*text: editorText,\s*expectedRevision: detail\.lecture\.revision,/);
  assert.match(source, /saveCleanRevision\(detail\.lecture\.lecture_id, \{/);
  assert.match(source, /baseCleanRevision: preview\.clean_revision/);
  assert.match(source, /selectedBlockIds: selectedBlocks/);
  assert.match(source, /editedText: editedDirty \|\| detail\.clean\?\.user_edited \? editedText : null/);
  assert.match(source, /expectedRevision: detail\.lecture\.revision/);
});

test("lecture import only saves text and points to the explicit index command", () => {
  const source = lecture();
  assert.doesNotMatch(source, /enabled: studyEnabled/);
  assert.match(source, /lecture-manual-index-hint/);
  assert.match(source, /confirmTeachingContent: true/);
  assert.match(source, /rawRevision: detail\.lecture\.raw_revision/);
  assert.match(source, /cleanRevision: saved\.cleanRevision/);
  assert.doesNotMatch(source, /data-testid="lecture-study-enabled"/);
  assert.match(source, /data-testid="lecture-manual-index-hint"/);
});

test("explicit import, cleaning and point detection stay separate actions", () => {
  const source = lecture();
  assert.match(source, /async function startClean\(/);
  assert.match(source, /async function confirmImport\(/);
  assert.match(source, /<LectureEmphasisPanel/);
  assert.match(source, /prepareEmphasis/);
  assert.match(source, /indexMode/);
  assert.match(source, /data-testid="import-to-kb"/);
  assert.match(source, /data-testid="confirm-import-lecture"/);
  assert.match(source, /data-testid="detect-lecture-points"/);
  assert.match(source, /setImportJob\(response\.retrieval_job\)/);
  assert.match(source, /setStudyJob\(response\.study_job\)/);
  assert.match(source, /setStudyError/);
  assert.match(source, /data-testid="retry-import-index"/);
  assert.match(source, /data-testid="retry-lecture-study"/);
});

test("raw, clean and paste drafts share the scoped leave guard", () => {
  const source = lecture();
  assert.match(source, /kinds: \["lecture-raw", "lecture-clean"\]/);
  assert.match(source, /kinds: \["lecture-clean"\], resourceId/);
  assert.match(source, /kinds: \["lecture-paste"\], resourceId: "paste"/);
  assert.match(source, /kinds: \["lecture-raw"\], resourceId/);
  assert.match(source, /async function closeRawEditor/);
  assert.match(source, /async function togglePaste/);
  assert.match(source, /async function refreshLectures/);
  assert.doesNotMatch(source, /window\.confirm/);
});

test("mobile list/detail and per-task status remain explicit", () => {
  const source = lecture();
  assert.match(source, /data-testid="lecture-list-pane"/);
  assert.match(source, /data-testid="lecture-detail-pane"/);
  assert.match(source, /data-testid="lecture-back-to-list"/);
  assert.match(source, /listScroll\.current/);
  assert.match(source, /setMobileDetail\(true\)/);
  assert.match(source, /data-testid="clean-job-status"/);
  assert.match(source, /data-testid="import-job-status"/);
  assert.match(source, /data-testid="lecture-study-task-status"/);
  assert.match(source, /data-testid="lecture-task-summary"/);
});

test("legacy point detection is folded separately and is not the new paste path", () => {
  const source = page();
  assert.match(source, /<details[^>]+data-testid="legacy-exam-detect"/);
  assert.match(source, /legacyExamHint/);
  assert.match(source, /detectExamPointsAction/);
  assert.match(source, /<LessonWorkspace/);
  assert.match(source, /<ExamPointsPanel/);
  const lectureSource = lecture();
  assert.match(lectureSource, /registerLecture\(\{/);
  assert.match(lectureSource, /origin: "paste"/);
});
