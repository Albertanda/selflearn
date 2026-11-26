import assert from "node:assert/strict";
import test from "node:test";

import {
  clampScrollPosition,
  draftAllowsRestore,
  draftBelongsToSubject,
  draftIsVisible,
  draftKey,
  draftMatchesScope,
  makeDraftMeta,
  memoryKey,
  requiresLeavePrompt,
} from "../lib/subject-ui-state";

const base = {
  subjectId: "科目A",
  kind: "material-text" as const,
  resourceId: "mat_1",
  baseVersion: "txtrev_1",
};

test("draft identity includes subject, kind, resource and base version", () => {
  assert.notEqual(draftKey(base), draftKey({ ...base, subjectId: "科目B" }));
  assert.notEqual(draftKey(base), draftKey({ ...base, kind: "visual-edit" }));
  assert.notEqual(draftKey(base), draftKey({ ...base, resourceId: "mat_2" }));
  assert.notEqual(draftKey(base), draftKey({ ...base, baseVersion: "txtrev_2" }));
  assert.equal(draftKey(base), draftKey({ ...base }));
  assert.match(draftKey(base), /^\[/);
});

test("drafts are visible only in the same subject and base version", () => {
  assert.equal(draftBelongsToSubject(base, "科目A"), true);
  assert.equal(draftBelongsToSubject(base, "科目B"), false);
  assert.equal(draftAllowsRestore(base, "txtrev_1"), true);
  assert.equal(draftAllowsRestore(base, "txtrev_2"), false);
  assert.equal(draftIsVisible(base, "科目A", "txtrev_1"), true);
  assert.equal(draftIsVisible(base, "科目B", "txtrev_1"), false);
  assert.equal(draftIsVisible(base, "科目A", "txtrev_2"), false);
});

test("draft metadata is bounded and scope is explicit", () => {
  const meta = makeDraftMeta(base, "x".repeat(400));
  assert.equal(meta.key, draftKey(base));
  assert.equal(meta.label.length, 160);
  assert.equal(requiresLeavePrompt("dirty"), true);
  assert.equal(requiresLeavePrompt("clean"), false);
});

test("memory keys do not collide across subjects or logical keys", () => {
  assert.notEqual(memoryKey("科目A", "tab"), memoryKey("科目B", "tab"));
  assert.notEqual(memoryKey("科目A", "tab"), memoryKey("科目A", "scroll"));
  assert.equal(memoryKey("科目A", "tab"), memoryKey("科目A", "tab"));
});

test("closing one editor only matches that draft kind and resource", () => {
  assert.equal(draftMatchesScope(base), true);
  assert.equal(draftMatchesScope(base, {kinds: ["material-metadata"]}), false);
  assert.equal(draftMatchesScope(base, {kinds: ["material-text"], resourceId: "mat_2"}), false);
  assert.equal(draftMatchesScope(base, {kinds: ["material-text"], resourceId: "mat_1"}), true);
});

test("changing lecture preserves a separately edited paste form", () => {
  const scope = {kinds: ["lecture-raw", "lecture-clean"] as Array<"lecture-raw" | "lecture-clean">};
  assert.equal(draftMatchesScope({...base, kind: "lecture-raw"}, scope), true);
  assert.equal(draftMatchesScope({...base, kind: "lecture-clean"}, scope), true);
  assert.equal(draftMatchesScope({...base, kind: "lecture-paste"}, scope), false);
});

test("scroll memory rejects invalid values", () => {
  assert.equal(clampScrollPosition(12.9), 12);
  assert.equal(clampScrollPosition(-1), 0);
  assert.equal(clampScrollPosition(Number.NaN), 0);
  assert.equal(clampScrollPosition("12"), 0);
});
