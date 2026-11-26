import assert from "node:assert/strict";
import test from "node:test";

import {
  canonicalSubjectSearch,
  decodeSubjectId,
  parseSubjectLocation,
  sameSubjectLocation,
  subjectHref,
  subjectSearchNeedsReplace,
  type SubjectLocation,
} from "../lib/subject-ui-navigation";

const cases: Array<{ search: string; location: SubjectLocation; canonical: string }> = [
  { search: "", location: { tab: "materials" }, canonical: "tab=materials" },
  { search: "?tab=materials", location: { tab: "materials" }, canonical: "tab=materials" },
  { search: "?tab=knowledge", location: { tab: "materials" }, canonical: "tab=materials" },
  { search: "?tab=study", location: { tab: "study" }, canonical: "tab=study" },
  { search: "?tab=wrong", location: { tab: "wrong" }, canonical: "tab=wrong" },
  { search: "?tab=exam", location: { tab: "exam" }, canonical: "tab=exam" },
  { search: "?tab=summary", location: { tab: "summary", section: "profile" }, canonical: "tab=summary&section=profile" },
  { search: "?tab=summary&section=review", location: { tab: "summary", section: "review" }, canonical: "tab=summary&section=review" },
  { search: "?tab=summary&section=invalid", location: { tab: "summary", section: "profile" }, canonical: "tab=summary&section=profile" },
  { search: "?tab=profile", location: { tab: "summary", section: "profile" }, canonical: "tab=summary&section=profile" },
  { search: "?tab=review", location: { tab: "summary", section: "review" }, canonical: "tab=summary&section=review" },
  { search: "?tab=unknown", location: { tab: "materials" }, canonical: "tab=materials" },
  { search: "?tab=knowledge&tab=review", location: { tab: "materials" }, canonical: "tab=materials" },
  { search: "?tab=study&section=review", location: { tab: "study" }, canonical: "tab=study" },
  { search: "?tab=profile&section=review", location: { tab: "summary", section: "profile" }, canonical: "tab=summary&section=profile" },
  { search: "?foo=1&tab=knowledge&bar=x", location: { tab: "materials" }, canonical: "foo=1&bar=x&tab=materials" },
  { search: "?foo=a+b&tab=review", location: { tab: "summary", section: "review" }, canonical: "foo=a+b&tab=summary&section=review" },
];

test("five entries and aliases map to one stable canonical location", () => {
  for (const row of cases) {
    assert.deepEqual(parseSubjectLocation(row.search), row.location, row.search);
    assert.equal(canonicalSubjectSearch(row.search), row.canonical, row.search);
    const parsed = parseSubjectLocation(row.search);
    assert.equal(canonicalSubjectSearch("?" + row.canonical), row.canonical, row.search);
    assert.equal(canonicalSubjectSearch("?" + row.canonical), canonicalSubjectSearch(row.search));
    assert.deepEqual(parseSubjectLocation("?" + row.canonical), parsed);
  }
});

test("canonicalisation is idempotent and does not invent a loop", () => {
  for (const row of cases) {
    const canonical = canonicalSubjectSearch(row.search);
    assert.equal(canonicalSubjectSearch("?" + canonical), canonical);
    assert.equal(subjectSearchNeedsReplace("?" + canonical), false);
  }
  assert.equal(subjectSearchNeedsReplace("?tab=knowledge"), true);
  assert.equal(subjectSearchNeedsReplace("?tab=summary"), true);
  assert.equal(subjectSearchNeedsReplace("?tab=materials"), false);
});

test("deferred navigation preserves unrelated query parameters", () => {
  const location = { tab: "study" as const };
  assert.equal(subjectHref("mat_1", location, "?tab=knowledge&foo=1"), "/subjects/mat_1?foo=1&tab=study");
  assert.equal(subjectHref("mat_1", location, "?foo=1&tab=knowledge"), "/subjects/mat_1?foo=1&tab=study");
});

test("Chinese and already-encoded subject ids are encoded once", () => {
  assert.equal(decodeSubjectId("偏微分方程"), "偏微分方程");
  assert.equal(decodeSubjectId(encodeURIComponent("偏微分方程")), "偏微分方程");
  const first = subjectHref("偏微分方程", { tab: "materials" });
  const second = subjectHref(encodeURIComponent("偏微分方程"), { tab: "materials" });
  assert.equal(first, second);
  assert.match(first, /^\/subjects\/%E5%81%8F%E5%BE%AE%E5%88%86%E6%96%B9%E7%A8%8B\?tab=materials$/);
  assert.doesNotMatch(first, /%25E5/);
});

test("location identity includes the summary section only", () => {
  assert.equal(sameSubjectLocation({ tab: "summary", section: "profile" }, { tab: "summary" }), true);
  assert.equal(sameSubjectLocation({ tab: "summary", section: "review" }, { tab: "summary", section: "profile" }), false);
  assert.equal(sameSubjectLocation({ tab: "materials" }, { tab: "materials", section: "review" }), true);
});
