import test from "node:test";
import assert from "node:assert/strict";
import { buildCourseFilter, filterStudyQuestions } from "../lib/subject-course";
import type { CourseNode, MaterialSemanticsOverview } from "../lib/subject-learning";
import type { StudyQuestion } from "../lib/subject-workbench";

test("chapter range accepts only current references on the bound page", () => {
  const nodes = [{id:"n", parent_id:null, title:"N", order:0, node_kind:"chapter", revision:"r"}] as CourseNode[];
  const binding = {id:"b", material_id:"m", course_node_id:"n", source_scope:{kind:"range",locator:{kind:"page",page:2}}, source_revision:"r", validity:"current"};
  const semantics = {materials:{m:{bindings:[binding]}}, deleted_material_ids:[]} as unknown as MaterialSemanticsOverview;
  const filter = buildCourseFilter(nodes, semantics, "n", "unclassified")!;
  const row = (id:string, page:number, validity:string) => ({question_id:id, material_id:"m", source_refs:[{material_id:"m",page,validity}]}) as unknown as StudyQuestion;
  assert.deepEqual(filterStudyQuestions([row("yes",2,"current"),row("other",3,"current"),row("stale",2,"stale")], filter).map(x=>x.question_id), ["yes"]);
});

test("character ranges match only current references in the proven block", () => {
  const nodes = [{id:"n", parent_id:null, title:"N", order:0, node_kind:"chapter", revision:"r"}] as CourseNode[];
  const binding = {id:"b", material_id:"m", course_node_id:"n", source_scope:{kind:"range",locator:{kind:"text_range",start:2,end:5}}, source_revision:"r", validity:"current"};
  const semantics = {materials:{m:{bindings:[binding]}}, deleted_material_ids:[], binding_locations:{b:{block_id:"block-1"}}} as unknown as MaterialSemanticsOverview;
  const filter = buildCourseFilter(nodes, semantics, "n", "unclassified")!;
  const row = (id:string, block_id:string, start:number, end:number) => ({question_id:id, material_id:"m", source_refs:[{material_id:"m",block_id,char_range:{start,end},validity:"current"}]}) as unknown as StudyQuestion;
  assert.deepEqual(filterStudyQuestions([row("yes","block-1",3,4),row("other-block","block-2",3,4),row("outside","block-1",5,7)], filter).map(x=>x.question_id), ["yes"]);
});
