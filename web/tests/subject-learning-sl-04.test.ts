import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import path from "node:path";
import test from "node:test";

import {
  canonicalSubjectSearch,
  parseSubjectLocation,
  sameSubjectLocation,
  withSummarySection,
} from "../lib/subject-ui-navigation";
import {
  buildCourseFilter,
  filterStudyConcepts,
  filterStudyQuestions,
  filterStudyRelations,
  unclassifiedMaterialIds,
} from "../lib/subject-course";
import { validateMaterialLearningMeta } from "../lib/subject-learning";
import type { CourseNode, MaterialBinding, MaterialSemanticsOverview } from "../lib/subject-learning";
import type { StudyConcept, StudyQuestion, StudyRelation } from "../lib/subject-workbench";

function binding(id: string, materialId: string, nodeId: string, validity: MaterialBinding["validity"] = "current"): MaterialBinding {
  return {
    id,
    material_id: materialId,
    course_node_id: nodeId,
    source_scope: { kind: "whole" },
    source_revision: "matrev_1",
    validity,
  };
}

function meta(materialId: string, bindings: MaterialBinding[]) {
  return {
    material_id: materialId,
    role: "primary" as const,
    role_source: "explicit" as const,
    note: "",
    bindings,
    revision: `mlmrev_${materialId}`,
  };
}

const nodes: CourseNode[] = [
  { id: "cnd_root", parent_id: null, title: "第一章", order: 0, node_kind: "chapter", revision: "r1" },
  { id: "cnd_child", parent_id: "cnd_root", title: "1.1", order: 0, node_kind: "section", revision: "r2" },
];
const semantics: MaterialSemanticsOverview = {
  revision: "mlmrev_1",
  materials: {
    mat_child: meta("mat_child", [binding("b1", "mat_child", "cnd_child")]),
    mat_stale: meta("mat_stale", [binding("b2", "mat_stale", "cnd_root", "stale")]),
    mat_unmapped: meta("mat_unmapped", []),
    mat_deleted: meta("mat_deleted", [binding("b3", "mat_deleted", "cnd_root", "deleted")]),
  },
  deleted_material_ids: ["mat_deleted"],
  projects: {},
  bindings: [],
};

test("course filter is a URL parameter and survives refresh/back canonicalisation", () => {
  const parsed = parseSubjectLocation("?tab=study&course=cnd_child&foo=1");
  assert.deepEqual(parsed, { tab: "study", course: "cnd_child" });
  assert.equal(canonicalSubjectSearch("?tab=study&course=cnd_child&foo=1"), "foo=1&tab=study&course=cnd_child");
  assert.deepEqual(parseSubjectLocation("?" + canonicalSubjectSearch("?tab=study&course=cnd_child")), parsed);
  assert.equal(sameSubjectLocation(parsed, { tab: "study", course: "cnd_root" }), false);
  assert.equal(sameSubjectLocation(parsed, { tab: "study", course: "cnd_child" }), true);
  assert.equal(withSummarySection("profile", "cnd_child").course, "cnd_child");
  assert.deepEqual(parseSubjectLocation("?tab=materials&course=cnd_bad!"), { tab: "materials" });
  assert.equal(canonicalSubjectSearch("?tab=materials&course=cnd_bad!"), "tab=materials");
});

test("chapter filter uses only current bindings and includes descendant nodes", () => {
  const root = buildCourseFilter(nodes, semantics, "cnd_root", "未归类");
  assert.deepEqual(root?.materialIds, ["mat_child"]);
  const child = buildCourseFilter(nodes, semantics, "cnd_child", "未归类");
  assert.deepEqual(child?.materialIds, ["mat_child"]);
  const unclassified = buildCourseFilter(nodes, semantics, "unclassified", "未归类");
  assert.equal(unclassified?.kind, "unclassified");
  assert.deepEqual(unclassified?.materialIds, ["mat_stale", "mat_unmapped"]);
  assert.deepEqual(unclassifiedMaterialIds(semantics), ["mat_stale", "mat_unmapped"]);
  assert.equal(buildCourseFilter(nodes, semantics, "cnd_missing", "未归类"), null);
});

test("study lists are filtered by current material/source refs, never fabricated", () => {
  const refs = (materialId: string) => [{ material_id: materialId }] as StudyConcept["source_refs"];
  const concepts = [
    { concept_id: "c1", name: "A", path: "A", aliases: [], source_refs: refs("mat_child"), question_count: 0, confirmed_question_count: 0, exam_signal_count: 0, wrong_count: 0, mastery: null, assessment_status: "unassessed" },
    { concept_id: "c2", name: "B", path: "B", aliases: [], source_refs: refs("mat_unmapped"), question_count: 0, confirmed_question_count: 0, exam_signal_count: 0, wrong_count: 0, mastery: null, assessment_status: "unassessed" },
  ] as StudyConcept[];
  const question = (id: string, materialId: string) => ({
    question_id: id, subject_id: "s", material_id: materialId, material_revision: "r", text: "q", number: null,
    question_type: null, concept_ids: [], source_refs: [], extraction_status: "complete", source_answer: null, source_analysis: null,
  }) as StudyQuestion;
  const relation = (id: string, materialId: string) => ({
    relation_id: id, subject_id: "s", from: {kind: "concept", id: "c1"}, to: {kind: "question", id: "q1"},
    predicate: "explains", source_refs: refs(materialId), review_state: "proposed", validity: "current",
    created_by: "model", source_revision: "r",
  }) as StudyRelation;
  assert.deepEqual(filterStudyConcepts(concepts, ["mat_child"]).map(row => row.concept_id), ["c1"]);
  assert.deepEqual(filterStudyQuestions([question("q1", "mat_child"), question("q2", "mat_unmapped")], ["mat_child"]).map(row => row.question_id), ["q1"]);
  assert.deepEqual(filterStudyRelations([relation("r1", "mat_child"), relation("r2", "mat_unmapped")], ["mat_child"]).map(row => row.relation_id), ["r1"]);
});

test("course UI and material detail expose the verified SL-04 controls", () => {
  const outline = readFileSync(path.resolve("components/subjects/learning/CourseOutline.tsx"), "utf8");
  assert.match(outline, /data-testid="course-outline"/);
  assert.match(outline, /course-filter-unclassified/);
  assert.match(outline, /course-edit-toggle/);
  assert.match(outline, /course-outline-drawer/);
  assert.match(outline, /event\.altKey/);
  const workbench = readFileSync(path.resolve("components/subjects/materials/MaterialsWorkbench.tsx"), "utf8");
  assert.match(workbench, /courseFilter/);
  assert.match(workbench, /course-filter-empty/);
  const upload = readFileSync(path.resolve("components/subjects/materials/MaterialUploadDialog.tsx"), "utf8");
  assert.match(upload, /upload-role/);
  assert.match(upload, /upload-course-node/);
  assert.match(upload, /applyMaterialSemantics/);
  const editor = readFileSync(path.resolve("components/subjects/materials/MaterialPresentationEditor.tsx"), "utf8");
  assert.match(editor, /material-effective-role/);
  assert.match(editor, /material-role-select/);
  assert.match(editor, /material-chapter-select/);
  assert.match(editor, /set_bindings/);
  const client = readFileSync(path.resolve("lib/subject-workbench.ts"), "utf8");
  assert.match(client, /getLearningStructure/);
  assert.match(client, /applyCourseCommands/);
  assert.match(client, /applyMaterialSemantics/);
});

test("course navigation does not add a sixth tab or replace old deep links", () => {
  const source = readFileSync(path.resolve("lib/subject-ui-navigation.ts"), "utf8");
  assert.match(source, /SUBJECT_TABS = \["materials", "study", "wrong", "exam", "summary"\]/);
  const page = readFileSync(path.resolve("app/(workspace)/subjects/[id]/page.tsx"), "utf8");
  assert.match(page, /<CourseOutline/);
  assert.match(page, /selected=\{active\.course \?\? null\}/);
  assert.match(page, /withSummarySection\([^)]*active\.course\)/);
});


test("learning metadata preserves valid presentation notes", () => {
  const metadata = {material_id: "mat_notes", role: "unspecified", role_source: "default", note: "", bindings: [], revision: "meta_notes"};
  for (const note of ["", "第一行\n\t第二行", "文".repeat(4000)]) {
    assert.equal(validateMaterialLearningMeta({...metadata, note}).note, note);
  }
  for (const note of ["x".repeat(4001), "unsafe\u0000text"]) {
    assert.throws(() => validateMaterialLearningMeta({...metadata, note}));
  }
});
