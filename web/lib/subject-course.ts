// Pure course-filter projections for SL-04. No React, DOM or model calls.
import type {
  CourseNode,
  MaterialSemanticsOverview,
  MaterialBinding,
} from "@/lib/subject-learning";
import type { StudyConcept, StudyQuestion, StudyRelation } from "@/lib/subject-workbench";

export type CourseFilter = {
  key: string;
  label: string;
  materialIds: string[];
  kind: "node" | "unclassified";
  bindings: MaterialBinding[];
  bindingLocations?: Record<string, {block_id: string}>;
};

export function childNodes(nodes: CourseNode[]): Map<string | null, CourseNode[]> {
  const map = new Map<string | null, CourseNode[]>();
  for (const node of nodes) {
    const rows = map.get(node.parent_id) ?? [];
    rows.push(node);
    map.set(node.parent_id, rows);
  }
  for (const rows of map.values()) rows.sort((a, b) => a.order - b.order || a.id.localeCompare(b.id));
  return map;
}

export function nodeAndDescendantIds(nodes: CourseNode[], nodeId: string): string[] {
  const children = childNodes(nodes);
  const out: string[] = [];
  const walk = (id: string) => {
    for (const child of children.get(id) ?? []) {
      out.push(child.id);
      walk(child.id);
    }
  };
  walk(nodeId);
  return [nodeId, ...out];
}

export function boundMaterialIds(
  semantics: MaterialSemanticsOverview,
  nodeIds: string[],
): string[] {
  const accepted = new Set(nodeIds);
  const deleted = new Set(semantics.deleted_material_ids ?? []);
  const out = new Set<string>();
  for (const [materialId, meta] of Object.entries(semantics.materials ?? {})) {
    if (deleted.has(materialId)) continue;
    if (meta.bindings.some(binding => binding.validity === "current" && accepted.has(binding.course_node_id))) {
      out.add(materialId);
    }
  }
  return [...out].sort();
}

export function unclassifiedMaterialIds(semantics: MaterialSemanticsOverview): string[] {
  const deleted = new Set(semantics.deleted_material_ids ?? []);
  return Object.keys(semantics.materials ?? {}).filter(materialId => {
    if (deleted.has(materialId)) return false;
    const meta = semantics.materials[materialId];
    return !meta.bindings.some(binding => binding.validity === "current");
  }).sort();
}

export function buildCourseFilter(
  nodes: CourseNode[],
  semantics: MaterialSemanticsOverview,
  selected: string,
  unclassifiedLabel: string,
): CourseFilter | null {
  if (selected === "unclassified") {
    return {
      key: "unclassified",
      label: unclassifiedLabel,
      materialIds: unclassifiedMaterialIds(semantics),
      kind: "unclassified",
      bindings: Object.values(semantics.materials ?? {}).flatMap(meta => meta.bindings.filter(b => b.validity === "current")),
      bindingLocations: semantics.binding_locations,
    };
  }
  const node = nodes.find(row => row.id === selected);
  if (!node) return null;
  return {
    key: node.id,
    label: node.title,
    materialIds: boundMaterialIds(semantics, nodeAndDescendantIds(nodes, node.id)),
    kind: "node",
    bindingLocations: semantics.binding_locations,
    bindings: Object.values(semantics.materials ?? {}).flatMap(meta => meta.bindings.filter(b => b.validity === "current" && nodeAndDescendantIds(nodes, node.id).includes(b.course_node_id) && !(semantics.deleted_material_ids ?? []).includes(b.material_id))),
  };
}

type Ref = { block_id?: string; material_id?: string | null; validity?: string; page?: number | null; slide?: number | null; char_range?: {start: number; end: number} | null; time_range?: {start_ms: number; end_ms: number} | null };

function matchesBinding(ref: Ref, binding: MaterialBinding, locations: CourseFilter["bindingLocations"]): boolean {
  if (ref.material_id !== binding.material_id) return false;
  const scope = binding.source_scope;
  if (scope.kind === "whole") return true;
  const loc = scope.locator;
  if (loc.kind === "page") return ref.page === loc.page;
  if (loc.kind === "slide") return ref.slide === loc.slide;
  if (loc.kind === "time_range") return !!ref.time_range && ref.time_range.start_ms < loc.end_ms && loc.start_ms < ref.time_range.end_ms;
  if (loc.kind === "text_range") return !!locations?.[binding.id]?.block_id && ref.block_id === locations[binding.id].block_id && !!ref.char_range && ref.char_range.start < loc.end && loc.start < ref.char_range.end;
  return false;
}

function matches(refs: Ref[] | undefined, filter: CourseFilter): boolean {
  if (!refs?.length) return filter.kind === "unclassified";
  return Boolean(refs?.some(ref => {
    if (ref.validity !== "current" || !ref.material_id) return false;
    const matched = filter.bindings.some(binding => matchesBinding(ref, binding, filter.bindingLocations));
    return filter.kind === "node" ? matched : !matched;
  }));
}

export function filterStudyConcepts(rows: StudyConcept[], filter: CourseFilter | string[]): StudyConcept[] {
  if (Array.isArray(filter)) return rows.filter(row => row.source_refs?.some(ref => !!ref.material_id && filter.includes(ref.material_id)));
  return rows.filter(row => matches(row.source_refs, filter));
}

export function filterStudyQuestions(rows: StudyQuestion[], filter: CourseFilter | string[]): StudyQuestion[] {
  if (Array.isArray(filter)) return rows.filter(row => !!row.material_id && filter.includes(row.material_id));
  return rows.filter(row => matches(row.source_refs, filter));
}

export function filterStudyRelations(rows: StudyRelation[], filter: CourseFilter | string[]): StudyRelation[] {
  if (Array.isArray(filter)) return rows.filter(row => row.source_refs?.some(ref => !!ref.material_id && filter.includes(ref.material_id)));
  return rows.filter(row => matches(row.source_refs, filter));
}
