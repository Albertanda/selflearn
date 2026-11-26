/**
 * Pure URL helpers for the subject detail shell.
 *
 * This module deliberately has no React, router, DOM, storage or API access:
 * callers decide whether a canonicalisation is a `replace` (aliases/unknowns)
 * or a user navigation `push`. Keeping it pure also prevents an effect loop
 * from being hidden inside the URL parser.
 */

export const SUBJECT_TABS = ["materials", "study", "wrong", "exam", "summary"] as const;
export type SubjectTab = (typeof SUBJECT_TABS)[number];
export type SummarySection = "profile" | "review";

export type SubjectLocation = {
  tab: SubjectTab;
  section?: SummarySection;
  /** C09 course filter; absent means no chapter filter. */
  course?: string;
};

export const DEFAULT_SUBJECT_LOCATION: SubjectLocation = { tab: "materials" };

export const SUBJECT_TAB_KEYS: Record<SubjectTab, string> = {
  materials: "subjectUi.tabMaterials",
  study: "subjectUi.tabStudy",
  wrong: "subjectUi.tabWrong",
  exam: "subjectUi.tabExam",
  summary: "subjectUi.tabSummary",
};

export const SUMMARY_SECTION_KEYS: Record<SummarySection, string> = {
  profile: "subjectUi.summaryProfile",
  review: "subjectUi.summaryReview",
};

function rawSearch(value: string): string {
  return value.startsWith("?") ? value.slice(1) : value;
}

function sectionOrProfile(value: string | null | undefined): SummarySection {
  return value === "review" ? "review" : value === "profile" ? "profile" : "profile";
}

function courseFilter(value: string | null | undefined): string | undefined {
  const raw = String(value ?? "").trim();
  if (raw === "unclassified") return raw;
  if (/^cnd_[A-Za-z0-9_-]{1,100}$/.test(raw)) return raw;
  return undefined;
}

/** Decode a dynamic route id once; already-decoded Chinese ids stay unchanged. */
export function decodeSubjectId(value: string | null | undefined): string {
  const raw = String(value ?? "");
  if (!raw.includes("%")) return raw;
  try {
    return decodeURIComponent(raw);
  } catch {
    return raw;
  }
}

/**
 * Map the old and current query surface to one logical location.
 *
 * - no tab / unknown / knowledge -> materials
 * - study / wrong / exam -> same tab
 * - summary -> summary with profile default
 * - profile / review -> summary with that section
 * - a section on any non-summary tab is ignored
 */
export function parseSubjectLocation(search: string): SubjectLocation {
  const params = new URLSearchParams(rawSearch(search));
  const tab = params.get("tab");
  const course = courseFilter(params.get("course"));
  let location: SubjectLocation;
  switch (tab) {
    case "study":
      location = { tab: "study" };
      break;
    case "wrong":
      location = { tab: "wrong" };
      break;
    case "exam":
      location = { tab: "exam" };
      break;
    case "summary":
      location = { tab: "summary", section: sectionOrProfile(params.get("section")) };
      break;
    case "profile":
      location = { tab: "summary", section: "profile" };
      break;
    case "review":
      location = { tab: "summary", section: "review" };
      break;
    case "materials":
    case "knowledge":
    case null:
    case "":
      location = { tab: "materials" };
      break;
    default:
      location = { tab: "materials" };
  }
  if (course) location.course = course;
  return location;
}

/** Build a canonical query string, preserving unrelated parameters. */
export function canonicalSubjectSearch(
  search: string,
  location?: SubjectLocation,
): string {
  const selected = location ?? parseSubjectLocation(search);
  const source = new URLSearchParams(rawSearch(search));
  const output = new URLSearchParams();
  for (const [key, value] of source.entries()) {
    if (key !== "tab" && key !== "section" && key !== "course") output.append(key, value);
  }
  output.set("tab", selected.tab);
  if (selected.tab === "summary") {
    output.set("section", selected.section ?? "profile");
  }
  if (selected.course) output.set("course", selected.course);
  return output.toString();
}

/** Whether the current address should be normalised with history.replace. */
export function subjectSearchNeedsReplace(search: string): boolean {
  return canonicalSubjectSearch(search) !== rawSearch(search);
}

export function subjectSearchFor(location: SubjectLocation): string {
  return canonicalSubjectSearch("", location);
}

/** Build a subject link using the existing single-encode rule. */
export function subjectHref(
  subjectId: string,
  location: SubjectLocation,
  currentSearch = "",
): string {
  const id = decodeSubjectId(subjectId);
  const query = canonicalSubjectSearch(currentSearch, location);
  return `/subjects/${encodeURIComponent(id)}?${query}`;
}

export function sameSubjectLocation(
  left: SubjectLocation,
  right: SubjectLocation,
): boolean {
  return left.tab === right.tab
    && (left.tab !== "summary" || (left.section ?? "profile") === (right.section ?? "profile"))
    && (left.course ?? "") === (right.course ?? "");
}

export function withSummarySection(
  section: SummarySection | undefined,
  course?: string,
): SubjectLocation {
  return { tab: "summary", section: section ?? "profile", ...(course ? {course} : {}) };
}

export function isSubjectTab(value: string): value is SubjectTab {
  return (SUBJECT_TABS as readonly string[]).includes(value);
}
