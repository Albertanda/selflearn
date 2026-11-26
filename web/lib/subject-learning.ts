// Shared multi-subject learning wire contracts (SL-01).
//
// This module is the browser-side mirror of
// `deeptutor/subjects/learning/contracts.py`. It is UI-free so Node tests can
// compare the exact canonical samples emitted by the backend. Unknown fields
// are rejected instead of being silently dropped; optional fields are present
// only when the server emitted them (or are explicitly nullable).
//
// The backend remains authoritative for cross-object checks that need trusted
// storage (for example whether two relation endpoints belong to one subject).
// Everything derivable from one wire object is checked here.

export const SCHEMA_VERSION = 1;
export const MAX_QUERY_LIMIT = 20;
export const DEFAULT_QUERY_LIMIT = 10;

export const CONTENT_KINDS = ["text", "math", "code", "table", "image", "caption", "unknown"] as const;
export const COMPLETENESS = ["complete", "partial", "incomplete", "unknown"] as const;
export const PROCESSING = ["pending", "processed", "failed", "unsupported"] as const;
export const RISK = ["pass", "warning", "error", "unknown"] as const;
export const QUALITY_REVIEW = ["unreviewed", "accepted", "rejected"] as const;
export const RELATION_REVIEW = ["proposed", "confirmed", "rejected"] as const;
export const VALIDITY = ["current", "stale", "deleted", "unavailable"] as const;
export const NODE_KINDS = ["unit", "chapter", "section", "topic", "custom"] as const;
export const MATERIAL_ROLES = ["primary", "reference", "practice", "assessment", "lecture", "unspecified"] as const;
export const ROLE_SOURCES = ["explicit", "inherited", "default"] as const;
export const CONCEPT_KINDS = [
  "concept", "definition", "principle", "theorem", "formula", "method", "procedure", "case", "pattern", "other",
] as const;
export const ORIGINS = ["source_explicit", "user_asserted", "ai_inferred"] as const;
export const PREDICATES = [
  "explains", "exercises", "similar_to", "same_question", "exam_signal", "wrong_attempt_of", "requires", "applies_under",
] as const;
export const ENTITY_KINDS = ["material", "concept", "question", "exam_signal", "wrong_entry", "course_node"] as const;
export const QUERY_MODES = ["factual", "exploratory"] as const;
export const QUERY_INTENTS = ["exact", "concept", "question", "relation", "exam", "exploratory", "unknown"] as const;
export const MATCHED_BY = ["exact", "keyword", "vector", "relation", "exam", "filter"] as const;
export const PIPELINE_STAGES = [
  "document_parse", "document_visual", "quality", "publish", "retrieval_index", "study_index", "review",
] as const;
export const PIPELINE_STEP_STATUS = [
  "queued", "running", "skipped", "blocked_configuration", "awaiting_review", "budget_exhausted", "failed", "completed",
] as const;
export const PIPELINE_STATUS = [
  "queued", "running", "awaiting_review", "budget_exhausted", "partial", "completed", "failed", "cancelled", "blocked_configuration",
] as const;
export const COMMAND_ACTIONS = [
  "upload-followup", "organize", "continue", "adopt-update", "course", "concept", "relation_review",
] as const;

export const API_ROUTES = {
  overview: { method: "GET", path: "/api/v1/subjects/{subject_id}/learning/overview" },
  course: { method: "GET", path: "/api/v1/subjects/{subject_id}/learning/course" },
  concepts: { method: "GET", path: "/api/v1/subjects/{subject_id}/learning/concepts" },
  questions: { method: "GET", path: "/api/v1/subjects/{subject_id}/learning/questions" },
  relations: { method: "GET", path: "/api/v1/subjects/{subject_id}/learning/relations" },
  pipeline_run: { method: "GET", path: "/api/v1/subjects/{subject_id}/learning/pipelines/{run_id}" },
  pipeline_runs: { method: "POST", path: "/api/v1/subjects/{subject_id}/learning/pipeline-runs" },
  query: { method: "POST", path: "/api/v1/subjects/{subject_id}/learning/query" },
  budget_settings: { method: "GET", path: "/api/v1/subjects/{subject_id}/learning/budget-settings" },
  course_commands: { method: "POST", path: "/api/v1/subjects/{subject_id}/learning/course/commands" },
  concept_commands: { method: "POST", path: "/api/v1/subjects/{subject_id}/learning/concepts/commands" },
  relation_review: { method: "POST", path: "/api/v1/subjects/{subject_id}/learning/relations/review" },
} as const;

export type ContentKind = (typeof CONTENT_KINDS)[number];
export type Completeness = (typeof COMPLETENESS)[number];
export type Processing = (typeof PROCESSING)[number];
export type Risk = (typeof RISK)[number];
export type QualityReview = (typeof QUALITY_REVIEW)[number];
export type RelationReview = (typeof RELATION_REVIEW)[number];
export type Validity = (typeof VALIDITY)[number];
export type NodeKind = (typeof NODE_KINDS)[number];
export type MaterialRole = (typeof MATERIAL_ROLES)[number];
export type RoleSource = (typeof ROLE_SOURCES)[number];
export type ConceptKind = (typeof CONCEPT_KINDS)[number];
export type Origin = (typeof ORIGINS)[number];
export type Predicate = (typeof PREDICATES)[number];
export type EntityKind = (typeof ENTITY_KINDS)[number];
export type QueryMode = (typeof QUERY_MODES)[number];
export type QueryIntent = (typeof QUERY_INTENTS)[number];
export type MatchedBy = (typeof MATCHED_BY)[number];
export type PipelineStage = (typeof PIPELINE_STAGES)[number];
export type PipelineStepStatus = (typeof PIPELINE_STEP_STATUS)[number];
export type PipelineStatus = (typeof PIPELINE_STATUS)[number];
export type CommandAction = (typeof COMMAND_ACTIONS)[number];
export type Timestamp = string;

export type Locator =
  | { kind: "page"; page: number }
  | { kind: "slide"; slide: number }
  | { kind: "image_region"; image_id: string; x: number; y: number; width: number; height: number }
  | { kind: "time_range"; start_ms: number; end_ms: number }
  | { kind: "text_range"; start: number; end: number }
  | { kind: "unlocated" };

export type SourceRef = {
  material_id: string;
  material_revision: string;
  source_sha256: string;
  text_revision: string;
  block_id: string;
  locator: Locator;
  quote: string | null;
  content_hash: string;
  asset_hash?: string;
};

export type ContentPart = {
  id: string;
  kind: ContentKind;
  text: string;
  source_refs: SourceRef[];
  completeness: Completeness;
  asset_ref?: string;
};

export type QualityIssue = { code: string; severity: "info" | "warning" | "error"; locator: Locator };
export type Coverage = { numerator: number | null; denominator: number | null };

export type UnitQuality = {
  unit_id: string;
  locator: Locator;
  processing: Processing;
  risk: Risk;
  review_state: QualityReview;
  validity: Validity;
  rule_version: string;
  issues: QualityIssue[];
  coverage: Coverage;
};

export type CourseNode = {
  id: string;
  parent_id: string | null;
  title: string;
  order: number;
  node_kind: NodeKind;
  revision: string;
};

export type MaterialBinding = {
  id: string;
  material_id: string;
  course_node_id: string;
  source_scope: { kind: "whole" } | { kind: "range"; locator: Locator };
  source_revision: string;
  validity: Validity;
};

export type MaterialLearningMeta = {
  material_id: string;
  role: MaterialRole;
  role_source: RoleSource;
  note: string;
  bindings: MaterialBinding[];
  revision: string;
};

export type CourseTreeNode = CourseNode & {
  children: CourseTreeNode[];
};

export type CourseTreeView = {
  schema_version: 1;
  revision: string;
  nodes: CourseNode[];
  roots: CourseTreeNode[];
  count: number;
};

export type MaterialProjectSemantics = {
  item_id: string;
  title: string;
  role: MaterialRole | null;
  member_ids: string[];
};

export type MaterialSemanticsOverview = {
  revision: string;
  materials: Record<string, MaterialLearningMeta>;
  deleted_material_ids: string[];
  binding_locations?: Record<string, {block_id: string}>;
  projects: Record<string, MaterialProjectSemantics>;
  bindings: MaterialBinding[];
};

export type ConceptAlias = {
  language: string;
  literal: string;
  origin: Origin;
  evidence: SourceRef[];
  review_state: RelationReview;
};

export type Concept = {
  id: string;
  display_name: string;
  kind: ConceptKind;
  aliases: ConceptAlias[];
  course_node_ids: string[];
  descriptions: ContentPart[];
  evidence: SourceRef[];
  revision: string;
  redirects: string[];
};

export type Subquestion = { id: string; label: string; statement_parts: ContentPart[] };

export type Question = {
  id: string;
  material_id: string;
  source_number: string | null;
  course_node_ids: string[];
  statement_parts: ContentPart[];
  conditions: ContentPart[];
  subquestions: Subquestion[];
  source_answer: ContentPart[] | null;
  source_analysis: ContentPart[] | null;
  source_refs: SourceRef[];
  extraction_status: "complete" | "incomplete" | "unknown";
  missing_parts: string[];
  revision: string;
};

export type EntityRef = { kind: EntityKind; id: string };

export type ExamSignal = { claim: string; quote: string; term: string | null; exam_year: number | null };

export type Relation = {
  id: string;
  predicate: Predicate;
  from: EntityRef;
  to: EntityRef;
  source_refs: SourceRef[];
  origin: Origin;
  review_state: RelationReview;
  validity: Validity;
  revision: string;
  exam_signal?: ExamSignal;
};

export type ArtifactRef = { name: string; sha256: string; size_bytes?: number };

export type Generation = {
  generation_id: string;
  subject_revision: string;
  effective_text_manifest: Record<string, string>;
  index_signature: string;
  eligible_units: string[];
  omitted_units: string[];
  artifact_refs: ArtifactRef[];
  created_at: Timestamp;
};

export type BudgetDefault = {
  version: 2;
  mode: "limited" | "unlimited";
  max_wire_calls: number | null;
  max_input_tokens: number | null;
  max_output_tokens: number | null;
  max_single_output: number;
  max_concurrency: number;
  deadline_seconds: number | null;
};

export type BudgetSettings = {
  schema_version: 1;
  revision: string;
  learning_index: BudgetDefault;
  retrieval_index: BudgetDefault;
  updated_at?: string | null;
  revision_basis?: string;
};

export type Budget = {
  /** Absent on historical V1 wire objects; 2 on new snapshots. */
  version?: 2;
  mode?: "limited" | "unlimited";
  max_wire_calls: number | null;
  max_input_tokens: number | null;
  max_output_tokens: number | null;
  max_single_output: number;
  max_concurrency: number;
  deadline_at: Timestamp | null;
};

export type PipelineStep = {
  stage: PipelineStage;
  status: PipelineStepStatus;
  reason: string | null;
  started_at: Timestamp | null;
  finished_at: Timestamp | null;
};

export type PipelineRun = {
  run_id: string;
  /** Present on persisted runs; assigned by the repository for optimistic locking. */
  revision?: string;
  material_ids: string[];
  stages: PipelineStep[];
  snapshot: { text_revisions: Record<string, string>; generation_id: string | null };
  policy: { auto_publish: boolean; auto_extract: boolean; policy_revision: string };
  budget: Budget;
  status: PipelineStatus;
  child_job_refs: { stage: PipelineStage; job_id: string; kind: string }[];
  checkpoint: {
    completed_steps: string[];
    failed_steps: string[];
    last_step: string | null;
    updated_at: Timestamp;
  };
};

export type QueryFilters = {
  course_node_ids: string[];
  material_ids: string[];
  kinds: string[];
  roles: MaterialRole[];
  years: number[];
  terms: string[];
};

export type SubjectQuery = {
  query: string;
  filters: QueryFilters;
  mode: QueryMode;
  limit: number;
  cursor: string | null;
};

export type QueryResultRow = {
  result_id: string;
  entity_ref: EntityRef;
  content_parts: ContentPart[];
  citations: SourceRef[];
  completeness: Completeness;
  source_revision: string;
  quality: {
    risk: Risk;
    review_state: QualityReview;
    validity: Validity;
    coverage?: Coverage | null;
  };
  matched_by: MatchedBy[];
  relation_basis?: Predicate;
};

export type QueryResult = {
  generation_id: string;
  intent: QueryIntent;
  results: QueryResultRow[];
  coverage: Coverage | null;
  degraded_reasons: string[];
  usage: { wire_calls: number | null; input_tokens: number | null; output_tokens: number | null; reused_units: number };
};

export type UsageRecord = {
  attempt_id: string;
  provider_profile_id: string;
  model_id: string;
  status: "reserved" | "sent" | "succeeded" | "failed" | "cancelled" | "unknown";
  reserved_input_tokens: number;
  reserved_output_tokens: number;
  actual_input_tokens: number | null;
  actual_output_tokens: number | null;
  actual_reasoning_tokens: number | null;
  usage_source: "provider_reported" | "local_estimate" | "unavailable";
  units: number;
  cache_reused: boolean;
  diagnostic_code: string | null;
};

export type CommandEnvelope = {
  schema_version: 1;
  request_id: string;
  expected_revision: string;
  action: CommandAction;
  payload: Record<string, unknown>;
};

export type ReadQueryEnvelope = { schema_version: 1; query: SubjectQuery; risk_mode?: boolean };
export type RerankDiagnostics = {
  status: "ok" | "degraded";
  calls: number;
  input_tokens: number | null;
  output_tokens: number | null;
  usage_source: "provider_reported" | "local_estimate" | "unavailable";
  protocol: "jina_v1" | "cohere_v2";
  profile_id: string;
  model_id: string;
  elapsed_ms: number;
  allow_subset: boolean;
};

export type QueryPage = {
  schema_version: 1;
  query_result: QueryResult;
  total: number;
  next_cursor: string | null;
  rerank?: RerankDiagnostics;
};

export type ContractCode =
  | "invalid_input"
  | "unknown_schema"
  | "unsupported_schema_version"
  | "unknown_field"
  | "invalid_range"
  | "invalid_enum"
  | "identity_mismatch"
  | "cross_subject"
  | "invalid_relation_pair"
  | "relation_cycle"
  | "quote_mismatch"
  | "incomplete_cannot_be_complete";

export class LearningContractError extends Error {
  readonly code: ContractCode;
  readonly path: string;

  constructor(code: ContractCode, path: string, detail: string) {
    super(`${code} at ${path}: ${detail}`);
    this.name = "LearningContractError";
    this.code = code;
    this.path = path;
  }
}

function fail(code: ContractCode, path: string, detail: string): never {
  throw new LearningContractError(code, path, detail);
}

function record(value: unknown, path: string): Record<string, unknown> {
  if (typeof value !== "object" || value === null || Array.isArray(value)) {
    fail("invalid_input", path, "expected object");
  }
  return value as Record<string, unknown>;
}

function exact(
  value: unknown,
  path: string,
  required: readonly string[],
  optional: readonly string[] = [],
): Record<string, unknown> {
  const obj = record(value, path);
  const allowed = new Set([...required, ...optional]);
  const missing = required.filter(key => !(key in obj));
  const unknown = Object.keys(obj).filter(key => !allowed.has(key)).sort();
  if (missing.length) fail("invalid_input", path, `missing fields: ${missing.join(",")}`);
  if (unknown.length) fail("unknown_field", path, `unknown fields: ${unknown.join(",")}`);
  return obj;
}

function array(value: unknown, path: string, min = 0, max = 500): unknown[] {
  if (!Array.isArray(value)) fail("invalid_input", path, "expected array");
  if (value.length < min || value.length > max) fail("invalid_range", path, "array length is out of bounds");
  return value;
}

function integer(value: unknown, path: string, min?: number, max?: number): number {
  if (typeof value !== "number" || !Number.isSafeInteger(value)) fail("invalid_input", path, "expected safe integer");
  if (min !== undefined && value < min) fail("invalid_range", path, `must be >= ${min}`);
  if (max !== undefined && value > max) fail("invalid_range", path, `must be <= ${max}`);
  return value;
}

function numeric(value: unknown, path: string, min: number, max: number): number {
  if (typeof value !== "number" || !Number.isFinite(value)) fail("invalid_input", path, "expected finite number");
  if (value < min || value > max) fail("invalid_range", path, `must be in [${min}, ${max}]`);
  return value;
}

function text(value: unknown, path: string, max = 512, allowEmpty = false, allowMultiline = false): string {
  if (typeof value !== "string") fail("invalid_input", path, "expected text");
  if (Array.from(value).length > max) fail("invalid_range", path, `text exceeds ${max} characters`);
  if (!allowEmpty && value.length === 0) fail("invalid_input", path, "text is required");
  if (!allowMultiline && (value.includes("\n") || value.includes("\r"))) fail("invalid_input", path, "line breaks are not allowed here");
  if (/[\u0000-\u0008\u000b\u000c\u000e-\u001f\u007f]/.test(value)) fail("invalid_input", path, "control character");
  return value;
}

function literalText(value: unknown, path: string, max = 20_000): string {
  if (typeof value !== "string") fail("invalid_input", path, "expected text");
  if (Array.from(value).length > max) fail("invalid_range", path, `text exceeds ${max} characters`);
  if (value.includes("\u0000")) fail("invalid_input", path, "NUL is not allowed");
  return value;
}

function boolean(value: unknown, path: string): boolean {
  if (typeof value !== "boolean") fail("invalid_input", path, "expected boolean");
  return value;
}

function oneOf<T extends string>(value: unknown, path: string, values: readonly T[]): T {
  if (typeof value !== "string" || !(values as readonly string[]).includes(value)) {
    fail("invalid_enum", path, "unsupported value");
  }
  return value as T;
}

function sha256(value: unknown, path: string): string {
  if (typeof value !== "string" || !/^[0-9a-f]{64}$/.test(value)) fail("invalid_input", path, "expected lowercase sha256");
  return value;
}

function timestamp(value: unknown, path: string): string {
  if (typeof value !== "string" || !/^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}(?:\.[0-9]{1,6})?Z$/.test(value)) fail("invalid_input", path, "expected UTC timestamp ending in Z");
  const parsed = new Date(value);
  const components = [parsed.getUTCFullYear(), parsed.getUTCMonth() + 1, parsed.getUTCDate(), parsed.getUTCHours(), parsed.getUTCMinutes(), parsed.getUTCSeconds()];
  const expected = [value.slice(0, 4), value.slice(5, 7), value.slice(8, 10), value.slice(11, 13), value.slice(14, 16), value.slice(17, 19)].map(Number);
  if (Number.isNaN(parsed.getTime()) || expected[0] < 1 || components.some((part, index) => part !== expected[index])) fail("invalid_input", path, "invalid timestamp");
  return value;
}

function revision(value: unknown, path: string): string {
  return text(value, path, 256);
}

function materialId(value: unknown, path: string): string {
  if (typeof value !== "string" || !/^mat_[A-Za-z0-9_-]{1,100}$/.test(value)) fail("invalid_input", path, "expected material id");
  return value;
}

function entityId(value: unknown, path: string): string {
  if (typeof value !== "string" || !/^[a-z][a-z0-9_]{1,11}_[A-Za-z0-9_-]{1,100}$/.test(value)) {
    fail("invalid_input", path, "expected prefixed entity id");
  }
  return value;
}

function unique(values: readonly string[], path: string): void {
  if (new Set(values).size !== values.length) fail("invalid_input", path, "duplicate entries are not allowed");
}

export function validateLocator(value: unknown, path = "locator"): Locator {
  const kind = record(value, path).kind;
  if (kind === "page") {
    const obj = exact(value, path, ["kind", "page"]);
    return { kind: "page", page: integer(obj.page, `${path}.page`, 1) };
  }
  if (kind === "slide") {
    const obj = exact(value, path, ["kind", "slide"]);
    return { kind: "slide", slide: integer(obj.slide, `${path}.slide`, 1) };
  }
  if (kind === "image_region") {
    const obj = exact(value, path, ["kind", "image_id", "x", "y", "width", "height"]);
    const x = numeric(obj.x, `${path}.x`, 0, 1);
    const y = numeric(obj.y, `${path}.y`, 0, 1);
    const width = numeric(obj.width, `${path}.width`, 0, 1);
    const height = numeric(obj.height, `${path}.height`, 0, 1);
    if (width <= 0 || height <= 0 || x + width > 1.0000001 || y + height > 1.0000001) {
      fail("invalid_range", path, "image rectangle is outside normalized bounds");
    }
    return {
      kind: "image_region",
      image_id: text(obj.image_id, `${path}.image_id`, 256),
      x, y, width, height,
    };
  }
  if (kind === "time_range") {
    const obj = exact(value, path, ["kind", "start_ms", "end_ms"]);
    const start = integer(obj.start_ms, `${path}.start_ms`, 0);
    const end = integer(obj.end_ms, `${path}.end_ms`, 0);
    if (end <= start) fail("invalid_range", path, "time range must be increasing");
    return { kind: "time_range", start_ms: start, end_ms: end };
  }
  if (kind === "text_range") {
    const obj = exact(value, path, ["kind", "start", "end"]);
    const start = integer(obj.start, `${path}.start`, 0);
    const end = integer(obj.end, `${path}.end`, 0);
    if (end <= start) fail("invalid_range", path, "text range must be increasing");
    return { kind: "text_range", start, end };
  }
  if (kind === "unlocated") {
    exact(value, path, ["kind"]);
    return { kind: "unlocated" };
  }
  return fail("invalid_enum", `${path}.kind`, "unsupported locator kind");
}

export function validateSourceRef(value: unknown, contentText?: string): SourceRef {
  const obj = exact(value, "source_ref", [
    "material_id", "material_revision", "source_sha256", "text_revision", "block_id", "locator", "quote", "content_hash",
  ], ["asset_hash"]);
  const material_id = materialId(obj.material_id, "source_ref.material_id");
  const material_revision = revision(obj.material_revision, "source_ref.material_revision");
  const source_sha256 = sha256(obj.source_sha256, "source_ref.source_sha256");
  const text_revision = revision(obj.text_revision, "source_ref.text_revision");
  const block_id = text(obj.block_id, "source_ref.block_id", 256);
  const locator = validateLocator(obj.locator, "source_ref.locator");
  if (contentText !== undefined && locator.kind === "text_range" && locator.end > Array.from(contentText).length) {
    fail("invalid_range", "source_ref.locator", "text range exceeds current block");
  }
  const content_hash = sha256(obj.content_hash, "source_ref.content_hash");
  const quote = obj.quote;
  let assetHash: string | undefined;
  if ("asset_hash" in obj && obj.asset_hash !== null) assetHash = sha256(obj.asset_hash, "source_ref.asset_hash");
  if (quote !== null) {
    if (typeof quote !== "string" || quote.length === 0) fail("invalid_input", "source_ref.quote", "quote must be non-empty text or null");
    if (quote.includes("\u0000")) fail("invalid_input", "source_ref.quote", "NUL is not allowed");
    if (Array.from(quote).length > 20_000) fail("invalid_range", "source_ref.quote", "quote is too long");
    if (contentText !== undefined && !contentText.includes(quote)) {
      fail("quote_mismatch", "source_ref.quote", "quote is not an exact substring");
    }
  } else {
    if (assetHash === undefined) fail("invalid_input", "source_ref.asset_hash", "asset hash is required without a quote");
    if (locator.kind === "unlocated") fail("invalid_input", "source_ref.locator", "asset evidence needs a real position");
  }
  const result: SourceRef = {
    material_id, material_revision, source_sha256, text_revision, block_id, locator, quote, content_hash,
  };
  if (assetHash !== undefined) result.asset_hash = assetHash;
  return result;
}

export function validateContentPart(value: unknown): ContentPart {
  const obj = exact(value, "content_part", ["id", "kind", "text", "source_refs", "completeness"], ["asset_ref"]);
  const id = text(obj.id, "content_part.id", 128);
  const kind = oneOf(obj.kind, "content_part.kind", CONTENT_KINDS);
  const body = literalText(obj.text, "content_part.text");
  const completeness = oneOf(obj.completeness, "content_part.completeness", COMPLETENESS);
  const source_refs = array(obj.source_refs, "content_part.source_refs", 1, 64).map(item => validateSourceRef(item));
  let assetRef: string | undefined;
  if ("asset_ref" in obj && obj.asset_ref !== null) {
    assetRef = text(obj.asset_ref, "content_part.asset_ref", 128);
    if (!/^asset_[A-Za-z0-9_-]{1,100}$/.test(assetRef)) fail("invalid_input", "content_part.asset_ref", "expected authorized asset reference");
  }
  if (kind === "image" && assetRef === undefined) fail("invalid_input", "content_part.asset_ref", "image content needs an authorized asset");
  if (assetRef === undefined && source_refs.some(ref => ref.quote === null)) fail("invalid_input", "content_part.asset_ref", "asset evidence needs an authorized asset");
  if (kind === "unknown" && completeness === "complete") {
    fail("incomplete_cannot_be_complete", "content_part.completeness", "unknown kind cannot be complete");
  }
  const result: ContentPart = { id, kind, text: body, source_refs, completeness };
  if (assetRef !== undefined) result.asset_ref = assetRef;
  return result;
}

export function validateUnitQuality(value: unknown): UnitQuality {
  const obj = exact(value, "unit_quality", [
    "unit_id", "locator", "processing", "risk", "review_state", "validity", "rule_version", "issues", "coverage",
  ]);
  const issues = array(obj.issues, "unit_quality.issues", 0, 200).map((item, index) => {
    const path = `unit_quality.issues[${index}]`;
    const row = exact(item, path, ["code", "severity", "locator"]);
    return {
      code: text(row.code, `${path}.code`, 128),
      severity: oneOf(row.severity, `${path}.severity`, ["info", "warning", "error"] as const),
      locator: validateLocator(row.locator, `${path}.locator`),
    };
  });
  const cov = exact(obj.coverage, "unit_quality.coverage", ["numerator", "denominator"]);
  let numerator: number | null = null;
  let denominator: number | null = null;
  if (cov.numerator === null) {
    if (cov.denominator !== null) fail("invalid_range", "unit_quality.coverage", "known denominator needs a numerator");
  } else {
    numerator = integer(cov.numerator, "unit_quality.coverage.numerator", 0);
    if (cov.denominator === null) fail("invalid_range", "unit_quality.coverage", "known numerator needs a denominator");
    denominator = integer(cov.denominator, "unit_quality.coverage.denominator", 1);
    if (numerator > denominator) fail("invalid_range", "unit_quality.coverage", "numerator exceeds denominator");
  }
  return {
    unit_id: text(obj.unit_id, "unit_quality.unit_id", 256),
    locator: validateLocator(obj.locator, "unit_quality.locator"),
    processing: oneOf(obj.processing, "unit_quality.processing", PROCESSING),
    risk: oneOf(obj.risk, "unit_quality.risk", RISK),
    review_state: oneOf(obj.review_state, "unit_quality.review_state", QUALITY_REVIEW),
    validity: oneOf(obj.validity, "unit_quality.validity", VALIDITY),
    rule_version: text(obj.rule_version, "unit_quality.rule_version", 128),
    issues,
    coverage: { numerator, denominator },
  };
}

export function isFactEligible(quality: UnitQuality): boolean {
  return quality.validity === "current"
    && quality.processing === "processed"
    && quality.review_state !== "rejected"
    && !quality.issues.some(issue => ["empty_confirmed", "blank_page", "unprocessed_visual", "empty_visual_page"].includes(issue.code))
    && (quality.risk === "pass" || (quality.risk === "warning" && quality.review_state === "accepted"));
}

export function validateCourseNode(value: unknown): CourseNode {
  const obj = exact(value, "course_node", ["id", "parent_id", "title", "order", "node_kind", "revision"]);
  const id = entityId(obj.id, "course_node.id");
  const parent = obj.parent_id === null ? null : entityId(obj.parent_id, "course_node.parent_id");
  if (parent === id) fail("invalid_range", "course_node.parent_id", "node cannot parent itself");
  return {
    id,
    parent_id: parent,
    title: text(obj.title, "course_node.title", 512),
    order: integer(obj.order, "course_node.order", 0),
    node_kind: oneOf(obj.node_kind, "course_node.node_kind", NODE_KINDS),
    revision: revision(obj.revision, "course_node.revision"),
  };
}

export function validateCourseTree(value: unknown): CourseNode[] {
  const nodes = array(value, "course_tree", 0, 2000).map(validateCourseNode);
  unique(nodes.map(node => node.id), "course_tree");
  const byId = new Map(nodes.map(node => [node.id, node]));
  for (const node of nodes) {
    if (node.parent_id !== null && !byId.has(node.parent_id)) fail("invalid_input", `course_tree.${node.id}`, "parent is missing");
  }
  for (const node of nodes) {
    const seen = new Set<string>();
    let current: string | null = node.id;
    while (current !== null) {
      if (seen.has(current)) fail("relation_cycle", "course_tree", "course structure contains a cycle");
      seen.add(current);
      if (seen.size > 8) fail("invalid_range", "course_tree", "maximum depth is 8");
      current = byId.get(current)!.parent_id;
    }
  }
  return nodes;
}

export function validateMaterialBinding(value: unknown): MaterialBinding {
  const obj = exact(value, "material_binding", [
    "id", "material_id", "course_node_id", "source_scope", "source_revision", "validity",
  ]);
  const scope = record(obj.source_scope, "material_binding.source_scope");
  let normalizedScope: MaterialBinding["source_scope"];
  if (scope.kind === "whole") {
    exact(scope, "material_binding.source_scope", ["kind"]);
    normalizedScope = { kind: "whole" };
  } else if (scope.kind === "range") {
    const scoped = exact(scope, "material_binding.source_scope", ["kind", "locator"]);
    normalizedScope = { kind: "range", locator: validateLocator(scoped.locator, "material_binding.source_scope.locator") };
  } else {
    return fail("invalid_enum", "material_binding.source_scope.kind", "expected whole or range");
  }
  return {
    id: entityId(obj.id, "material_binding.id"),
    material_id: materialId(obj.material_id, "material_binding.material_id"),
    course_node_id: entityId(obj.course_node_id, "material_binding.course_node_id"),
    source_scope: normalizedScope,
    source_revision: revision(obj.source_revision, "material_binding.source_revision"),
    validity: oneOf(obj.validity, "material_binding.validity", VALIDITY),
  };
}

export function validateMaterialLearningMeta(value: unknown): MaterialLearningMeta {
  const obj = exact(value, "material_learning_meta", [
    "material_id", "role", "role_source", "note", "bindings", "revision",
  ]);
  const role = oneOf(obj.role, "material_learning_meta.role", MATERIAL_ROLES);
  const roleSource = oneOf(obj.role_source, "material_learning_meta.role_source", ROLE_SOURCES);
  if (roleSource === "default" && role !== "unspecified") fail("invalid_input", "material_learning_meta.role", "default role is unspecified");
  return {
    material_id: materialId(obj.material_id, "material_learning_meta.material_id"),
    role,
    role_source: roleSource,
    note: text(obj.note, "material_learning_meta.note", 4000, true, true),
    bindings: array(obj.bindings, "material_learning_meta.bindings", 0, 100).map(validateMaterialBinding),
    revision: revision(obj.revision, "material_learning_meta.revision"),
  };
}

function validateAlias(value: unknown, path: string): ConceptAlias {
  const obj = exact(value, path, ["language", "literal", "origin", "evidence", "review_state"]);
  const language = text(obj.language, `${path}.language`, 35);
  if (!/^[A-Za-z]{2,8}(?:-[A-Za-z0-9]{1,8}){0,4}$/.test(language)) fail("invalid_input", `${path}.language`, "expected language tag");
  return {
    language,
    literal: text(obj.literal, `${path}.literal`, 512),
    origin: oneOf(obj.origin, `${path}.origin`, ORIGINS),
    evidence: array(obj.evidence, `${path}.evidence`, 0, 64).map(item => validateSourceRef(item)),
    review_state: oneOf(obj.review_state, `${path}.review_state`, RELATION_REVIEW),
  };
}

export function validateConcept(value: unknown): Concept {
  const obj = exact(value, "concept", [
    "id", "display_name", "kind", "aliases", "course_node_ids", "descriptions", "evidence", "revision", "redirects",
  ]);
  const id = entityId(obj.id, "concept.id");
  const aliases = array(obj.aliases, "concept.aliases", 0, 100).map((item, index) => validateAlias(item, `concept.aliases[${index}]`));
  const nodeIds = array(obj.course_node_ids, "concept.course_node_ids", 0, 100).map(item => entityId(item, "concept.course_node_ids"));
  unique(nodeIds, "concept.course_node_ids");
  const redirects = array(obj.redirects, "concept.redirects", 0, 8).map(item => entityId(item, "concept.redirects"));
  unique(redirects, "concept.redirects");
  if (redirects.includes(id)) fail("invalid_range", "concept.redirects", "self redirect is not allowed");
  return {
    id,
    display_name: text(obj.display_name, "concept.display_name", 512),
    kind: oneOf(obj.kind, "concept.kind", CONCEPT_KINDS),
    aliases,
    course_node_ids: nodeIds,
    descriptions: array(obj.descriptions, "concept.descriptions", 0, 50).map(validateContentPart),
    evidence: array(obj.evidence, "concept.evidence", 0, 200).map(item => validateSourceRef(item)),
    revision: revision(obj.revision, "concept.revision"),
    redirects,
  };
}

function validateSubquestion(value: unknown, path: string): Subquestion {
  const obj = exact(value, path, ["id", "label", "statement_parts"]);
  return {
    id: text(obj.id, `${path}.id`, 128),
    label: text(obj.label, `${path}.label`, 128),
    statement_parts: array(obj.statement_parts, `${path}.statement_parts`, 1, 100).map(validateContentPart),
  };
}

export function validateQuestion(value: unknown): Question {
  const obj = exact(value, "question", [
    "id", "material_id", "source_number", "course_node_ids", "statement_parts", "conditions", "subquestions",
    "source_answer", "source_analysis", "source_refs", "extraction_status", "missing_parts", "revision",
  ]);
  const sourceNumber = obj.source_number === null ? null : text(obj.source_number, "question.source_number", 128);
  const nodeIds = array(obj.course_node_ids, "question.course_node_ids", 0, 100).map(item => entityId(item, "question.course_node_ids"));
  unique(nodeIds, "question.course_node_ids");
  const answer = obj.source_answer === null
    ? null
    : array(obj.source_answer, "question.source_answer", 1, 100).map(validateContentPart);
  const analysis = obj.source_analysis === null
    ? null
    : array(obj.source_analysis, "question.source_analysis", 1, 100).map(validateContentPart);
  const status = oneOf(obj.extraction_status, "question.extraction_status", ["complete", "incomplete", "unknown"] as const);
  const missing = array(obj.missing_parts, "question.missing_parts", 0, 50).map(item => text(item, "question.missing_parts", 256));
  if (status === "complete" && missing.length) fail("incomplete_cannot_be_complete", "question.missing_parts", "complete question has missing parts");
  if (status !== "complete" && missing.length === 0) fail("incomplete_cannot_be_complete", "question.missing_parts", "incomplete question needs a reason");
  const statement = array(obj.statement_parts, "question.statement_parts", 1, 200).map(validateContentPart);
  const conditions = array(obj.conditions, "question.conditions", 0, 100).map(validateContentPart);
  const subquestions = array(obj.subquestions, "question.subquestions", 0, 50).map((item, index) => validateSubquestion(item, `question.subquestions[${index}]`));
  const requiredParts = [...statement, ...conditions, ...subquestions.flatMap(child => child.statement_parts)];
  if (status === "complete" && requiredParts.some(part => part.completeness !== "complete")) fail("incomplete_cannot_be_complete", "question.extraction_status", "complete question contains incomplete required content");
  return {
    id: entityId(obj.id, "question.id"),
    material_id: materialId(obj.material_id, "question.material_id"),
    source_number: sourceNumber,
    course_node_ids: nodeIds,
    statement_parts: statement,
    conditions,
    subquestions,
    source_answer: answer,
    source_analysis: analysis,
    source_refs: array(obj.source_refs, "question.source_refs", 1, 200).map(item => validateSourceRef(item)),
    extraction_status: status,
    missing_parts: missing,
    revision: revision(obj.revision, "question.revision"),
  };
}

function validateEntityRef(value: unknown, path: string): EntityRef {
  const obj = exact(value, path, ["kind", "id"]);
  return {
    kind: oneOf(obj.kind, `${path}.kind`, ENTITY_KINDS),
    id: entityId(obj.id, `${path}.id`),
  };
}

function pairAllowed(predicate: Predicate, from: EntityRef, to: EntityRef): boolean {
  if (predicate === "explains") return from.kind === "material" && to.kind === "concept";
  if (predicate === "exercises") return from.kind === "question" && to.kind === "concept";
  if (predicate === "similar_to" || predicate === "same_question") return from.kind === "question" && to.kind === "question";
  if (predicate === "exam_signal") return from.kind === "exam_signal" && (to.kind === "concept" || to.kind === "question");
  if (predicate === "wrong_attempt_of") return from.kind === "wrong_entry" && to.kind === "question";
  if (predicate === "requires" || predicate === "applies_under") return from.kind === "concept" && to.kind === "concept";
  return false;
}

export function validateRelation(value: unknown, entitySubjects?: Readonly<Record<string, string>>): Relation {
  const obj = exact(value, "relation", [
    "id", "predicate", "from", "to", "source_refs", "origin", "review_state", "validity", "revision",
  ], ["exam_signal"]);
  const predicate = oneOf(obj.predicate, "relation.predicate", PREDICATES);
  const from = validateEntityRef(obj.from, "relation.from");
  const to = validateEntityRef(obj.to, "relation.to");
  if (from.kind === to.kind && from.id === to.id) fail("invalid_relation_pair", "relation", "self relation is not allowed");
  if (!pairAllowed(predicate, from, to)) fail("invalid_relation_pair", "relation", "predicate endpoints do not match");
  const refs = array(obj.source_refs, "relation.source_refs", 1, 200).map(item => validateSourceRef(item));
  if (entitySubjects !== undefined) {
    const left = entitySubjects[`${from.kind}:${from.id}`];
    const right = entitySubjects[`${to.kind}:${to.id}`];
    if (left !== undefined && right !== undefined && left !== right) fail("cross_subject", "relation", "relation endpoints belong to different subjects");
  }
  let exam: ExamSignal | undefined;
  if ("exam_signal" in obj && obj.exam_signal !== null) {
    const raw = exact(obj.exam_signal, "relation.exam_signal", ["claim", "quote", "term", "exam_year"]);
    const quote = literalText(raw.quote, "relation.exam_signal.quote");
    const term = raw.term === null ? null : text(raw.term, "relation.exam_signal.term", 128);
    const year = raw.exam_year === null ? null : integer(raw.exam_year, "relation.exam_signal.exam_year", 1900, 2200);
    if (!refs.some(ref => ref.quote === quote)) fail("quote_mismatch", "relation.exam_signal.quote", "signal quote is not a source quote");
    exam = { claim: text(raw.claim, "relation.exam_signal.claim", 1000), quote, term, exam_year: year };
  }
  if (predicate === "exam_signal" && exam === undefined) fail("invalid_input", "relation.exam_signal", "exam signal requires its source sentence");
  if (predicate !== "exam_signal" && exam !== undefined) fail("invalid_input", "relation.exam_signal", "only exam signals carry exam metadata");
  const result: Relation = {
    id: entityId(obj.id, "relation.id"),
    predicate, from, to, source_refs: refs,
    origin: oneOf(obj.origin, "relation.origin", ORIGINS),
    review_state: oneOf(obj.review_state, "relation.review_state", RELATION_REVIEW),
    validity: oneOf(obj.validity, "relation.validity", VALIDITY),
    revision: revision(obj.revision, "relation.revision"),
  };
  if (exam !== undefined) result.exam_signal = exam;
  return result;
}

export function validateRelationGraph(value: unknown): Relation[] {
  const rows = array(value, "relations", 0, 2000).map(item => validateRelation(item));
  const graph = new Map<string, string[]>();
  for (const row of rows) {
    if (row.review_state !== "confirmed" || row.validity !== "current" || !["requires", "applies_under"].includes(row.predicate)) continue;
    const edges = graph.get(row.from.id) ?? [];
    edges.push(row.to.id);
    graph.set(row.from.id, edges);
  }
  const done = new Set<string>();
  const visiting = new Set<string>();
  for (const start of graph.keys()) {
    const stack: [string, boolean][] = [[start, false]];
    while (stack.length) {
      const [node, exiting] = stack.pop()!;
      if (exiting) { visiting.delete(node); done.add(node); continue; }
      if (done.has(node)) continue;
      if (visiting.has(node)) fail("relation_cycle", "relations", "confirmed concept graph contains a cycle");
      visiting.add(node);
      stack.push([node, true]);
      for (const target of graph.get(node) ?? []) stack.push([target, false]);
    }
  }
  return rows;
}

export function validateGeneration(value: unknown): Generation {
  const obj = exact(value, "generation", [
    "generation_id", "subject_revision", "effective_text_manifest", "index_signature",
    "eligible_units", "omitted_units", "artifact_refs", "created_at",
  ]);
  const rawManifest = record(obj.effective_text_manifest, "generation.effective_text_manifest");
  if (Object.keys(rawManifest).length === 0) fail("invalid_input", "generation.effective_text_manifest", "expected non-empty object");
  const manifest: Record<string, string> = {};
  for (const [key, item] of Object.entries(rawManifest)) {
    manifest[materialId(key, "generation.effective_text_manifest")] = revision(item, `generation.effective_text_manifest.${key}`);
  }
  const eligible = array(obj.eligible_units, "generation.eligible_units", 0, 20_000).map(item => text(item, "generation.eligible_units", 256));
  const omitted = array(obj.omitted_units, "generation.omitted_units", 0, 20_000).map(item => text(item, "generation.omitted_units", 256));
  unique(eligible, "generation.eligible_units");
  unique(omitted, "generation.omitted_units");
  if (eligible.some(item => omitted.includes(item))) fail("invalid_input", "generation", "a unit cannot be eligible and omitted");
  const artifacts = array(obj.artifact_refs, "generation.artifact_refs", 0, 500).map((item, index) => {
    const path = `generation.artifact_refs[${index}]`;
    const row = exact(item, path, ["name", "sha256"], ["size_bytes"]);
    const artifact: ArtifactRef = { name: text(row.name, `${path}.name`, 256), sha256: sha256(row.sha256, `${path}.sha256`) };
    if ("size_bytes" in row && row.size_bytes !== null) artifact.size_bytes = integer(row.size_bytes, `${path}.size_bytes`, 0);
    return artifact;
  });
  return {
    generation_id: entityId(obj.generation_id, "generation.generation_id"),
    subject_revision: revision(obj.subject_revision, "generation.subject_revision"),
    effective_text_manifest: manifest,
    index_signature: text(obj.index_signature, "generation.index_signature", 512),
    eligible_units: eligible,
    omitted_units: omitted,
    artifact_refs: artifacts,
    created_at: timestamp(obj.created_at, "generation.created_at"),
  };
}

export function validateBudget(value: unknown): Budget {
  const raw = record(value, "budget");
  if (raw.version === undefined || raw.version === 1) {
    const obj = exact(raw, "budget", [
      "max_wire_calls", "max_input_tokens", "max_output_tokens", "max_single_output", "max_concurrency", "deadline_at",
    ], ["version"]);
    return {
      max_wire_calls: integer(obj.max_wire_calls, "budget.max_wire_calls", 0),
      max_input_tokens: integer(obj.max_input_tokens, "budget.max_input_tokens", 0),
      max_output_tokens: integer(obj.max_output_tokens, "budget.max_output_tokens", 0),
      max_single_output: integer(obj.max_single_output, "budget.max_single_output", 0),
      max_concurrency: integer(obj.max_concurrency, "budget.max_concurrency", 1),
      deadline_at: obj.deadline_at === null ? null : timestamp(obj.deadline_at, "budget.deadline_at"),
    };
  }
  if (raw.version !== 2) fail("invalid_range", "budget.version", "only budget version 2 is supported");
  const obj = exact(raw, "budget", [
    "version", "mode", "max_wire_calls", "max_input_tokens", "max_output_tokens", "max_single_output", "max_concurrency", "deadline_at",
  ]);
  const mode = oneOf(obj.mode, "budget.mode", ["limited", "unlimited"] as const);
  const single = integer(obj.max_single_output, "budget.max_single_output", 1);
  const concurrency = integer(obj.max_concurrency, "budget.max_concurrency", 1, 4);
  const deadline = obj.deadline_at === null ? null : timestamp(obj.deadline_at, "budget.deadline_at");
  if (mode === "unlimited") {
    for (const key of ["max_wire_calls", "max_input_tokens", "max_output_tokens"] as const) {
      if (obj[key] !== null) fail("invalid_input", `budget.${key}`, "unlimited budget requires null");
    }
    return {
      version: 2, mode, max_wire_calls: null, max_input_tokens: null, max_output_tokens: null,
      max_single_output: single, max_concurrency: concurrency, deadline_at: deadline,
    };
  }
  const calls = integer(obj.max_wire_calls, "budget.max_wire_calls", 1);
  const input = integer(obj.max_input_tokens, "budget.max_input_tokens", 1);
  const output = integer(obj.max_output_tokens, "budget.max_output_tokens", 1);
  if (single > output) fail("invalid_range", "budget.max_single_output", "single output must not exceed max_output_tokens");
  return {
    version: 2, mode, max_wire_calls: calls, max_input_tokens: input, max_output_tokens: output,
    max_single_output: single, max_concurrency: concurrency, deadline_at: deadline,
  };
}

function validateBudgetDefault(value: unknown, path: string): BudgetDefault {
  const obj = exact(value, path, [
    "version", "mode", "max_wire_calls", "max_input_tokens", "max_output_tokens",
    "max_single_output", "max_concurrency", "deadline_seconds",
  ]);
  if (obj.version !== 2) fail("invalid_range", `${path}.version`, "budget default version must be 2");
  const mode = oneOf(obj.mode, `${path}.mode`, ["limited", "unlimited"] as const);
  const single = integer(obj.max_single_output, `${path}.max_single_output`, 1);
  const concurrency = integer(obj.max_concurrency, `${path}.max_concurrency`, 1, 4);
  if (mode === "unlimited") {
    for (const key of ["max_wire_calls", "max_input_tokens", "max_output_tokens"] as const) {
      if (obj[key] !== null) fail("invalid_input", `${path}.${key}`, "unlimited default requires null");
    }
    return {
      version: 2, mode, max_wire_calls: null, max_input_tokens: null, max_output_tokens: null,
      max_single_output: single, max_concurrency: concurrency, deadline_seconds: obj.deadline_seconds === null ? null : integer(obj.deadline_seconds, `${path}.deadline_seconds`, 1),
    };
  }
  const deadlineSeconds = integer(obj.deadline_seconds, `${path}.deadline_seconds`, 1);
  const calls = integer(obj.max_wire_calls, `${path}.max_wire_calls`, 1);
  const input = integer(obj.max_input_tokens, `${path}.max_input_tokens`, 1);
  const output = integer(obj.max_output_tokens, `${path}.max_output_tokens`, 1);
  if (single > output) fail("invalid_range", `${path}.max_single_output`, "single output must not exceed max_output_tokens");
  return {
    version: 2, mode, max_wire_calls: calls, max_input_tokens: input, max_output_tokens: output,
    max_single_output: single, max_concurrency: concurrency, deadline_seconds: deadlineSeconds,
  };
}

export function validateBudgetSettings(value: unknown): BudgetSettings {
  const obj = exact(value, "budget_settings", ["schema_version", "revision", "learning_index", "retrieval_index"], ["updated_at", "revision_basis"]);
  const version = integer(obj.schema_version, "budget_settings.schema_version", 1);
  if (version !== 1) fail("unsupported_schema_version", "budget_settings.schema_version", "unsupported schema version");
  return {
    schema_version: 1,
    revision: revision(obj.revision, "budget_settings.revision"),
    learning_index: validateBudgetDefault(obj.learning_index, "budget_settings.learning_index"),
    retrieval_index: validateBudgetDefault(obj.retrieval_index, "budget_settings.retrieval_index"),
    updated_at: obj.updated_at === null || obj.updated_at === undefined ? null : timestamp(obj.updated_at, "budget_settings.updated_at"),
    ...(obj.revision_basis === undefined ? {} : { revision_basis: text(obj.revision_basis, "budget_settings.revision_basis", 128) }),
  };
}

export function validateUsageRecord(value: unknown): UsageRecord {
  const obj = exact(value, "usage_record", [
    "attempt_id", "provider_profile_id", "model_id", "status", "reserved_input_tokens", "reserved_output_tokens",
    "actual_input_tokens", "actual_output_tokens", "actual_reasoning_tokens", "usage_source", "units",
    "cache_reused", "diagnostic_code",
  ]);
  const actual = {
    input: obj.actual_input_tokens === null ? null : integer(obj.actual_input_tokens, "usage_record.actual_input_tokens", 0),
    output: obj.actual_output_tokens === null ? null : integer(obj.actual_output_tokens, "usage_record.actual_output_tokens", 0),
    reasoning: obj.actual_reasoning_tokens === null ? null : integer(obj.actual_reasoning_tokens, "usage_record.actual_reasoning_tokens", 0),
  };
  const source = oneOf(obj.usage_source, "usage_record.usage_source", ["provider_reported", "local_estimate", "unavailable"] as const);
  if (source === "unavailable" && Object.values(actual).some(item => item !== null)) {
    fail("invalid_input", "usage_record.usage_source", "unavailable source cannot claim actual usage");
  }
  return {
    attempt_id: entityId(obj.attempt_id, "usage_record.attempt_id"),
    provider_profile_id: text(obj.provider_profile_id, "usage_record.provider_profile_id", 128),
    model_id: text(obj.model_id, "usage_record.model_id", 256),
    status: oneOf(obj.status, "usage_record.status", ["reserved", "sent", "succeeded", "failed", "cancelled", "unknown"] as const),
    reserved_input_tokens: integer(obj.reserved_input_tokens, "usage_record.reserved_input_tokens", 0),
    reserved_output_tokens: integer(obj.reserved_output_tokens, "usage_record.reserved_output_tokens", 0),
    actual_input_tokens: actual.input,
    actual_output_tokens: actual.output,
    actual_reasoning_tokens: actual.reasoning,
    usage_source: source,
    units: integer(obj.units, "usage_record.units", 0),
    cache_reused: boolean(obj.cache_reused, "usage_record.cache_reused"),
    diagnostic_code: obj.diagnostic_code === null ? null : text(obj.diagnostic_code, "usage_record.diagnostic_code", 128),
  };
}

export function validatePipelineRun(value: unknown): PipelineRun {
  const obj = exact(value, "pipeline_run", [
    "run_id", "material_ids", "stages", "snapshot", "policy", "budget", "status", "child_job_refs", "checkpoint",
  ], ["revision"]);
  const materialIds = array(obj.material_ids, "pipeline_run.material_ids", 1, 500).map(item => materialId(item, "pipeline_run.material_ids"));
  unique(materialIds, "pipeline_run.material_ids");
  const stages = array(obj.stages, "pipeline_run.stages", 1, PIPELINE_STAGES.length).map((item, index) => {
    const path = `pipeline_run.stages[${index}]`;
    const row = exact(item, path, ["stage", "status"], ["reason", "started_at", "finished_at"]);
    const status = oneOf(row.status, `${path}.status`, PIPELINE_STEP_STATUS);
    const reason = "reason" in row && row.reason !== null ? text(row.reason, `${path}.reason`, 512) : null;
    if (["failed", "blocked_configuration", "budget_exhausted"].includes(status) && !reason) {
      fail("invalid_input", `${path}.reason`, "non-success step needs a safe reason");
    }
    return {
      stage: oneOf(row.stage, `${path}.stage`, PIPELINE_STAGES),
      status,
      reason,
      started_at: "started_at" in row && row.started_at !== null ? timestamp(row.started_at, `${path}.started_at`) : null,
      finished_at: "finished_at" in row && row.finished_at !== null ? timestamp(row.finished_at, `${path}.finished_at`) : null,
    };
  });
  unique(stages.map(row => row.stage), "pipeline_run.stages");
  const snapshot = exact(obj.snapshot, "pipeline_run.snapshot", ["text_revisions", "generation_id"]);
  const rawRevisions = record(snapshot.text_revisions, "pipeline_run.snapshot.text_revisions");
  const revisions: Record<string, string> = {};
  for (const [key, item] of Object.entries(rawRevisions)) {
    revisions[materialId(key, "pipeline_run.snapshot.text_revisions")] = revision(item, `pipeline_run.snapshot.text_revisions.${key}`);
  }
  const generationId = snapshot.generation_id === null ? null : entityId(snapshot.generation_id, "pipeline_run.snapshot.generation_id");
  const policy = exact(obj.policy, "pipeline_run.policy", ["auto_publish", "auto_extract", "policy_revision"]);
  const jobs = array(obj.child_job_refs, "pipeline_run.child_job_refs", 0, 100).map((item, index) => {
    const path = `pipeline_run.child_job_refs[${index}]`;
    const row = exact(item, path, ["stage", "job_id", "kind"]);
    return {
      stage: oneOf(row.stage, `${path}.stage`, PIPELINE_STAGES),
      job_id: text(row.job_id, `${path}.job_id`, 256),
      kind: text(row.kind, `${path}.kind`, 128),
    };
  });
  const checkpoint = exact(obj.checkpoint, "pipeline_run.checkpoint", ["completed_steps", "failed_steps", "last_step", "updated_at"]);
  return {
    ...("revision" in obj ? { revision: revision(obj.revision, "pipeline_run.revision") } : {}),
    run_id: entityId(obj.run_id, "pipeline_run.run_id"),
    material_ids: materialIds,
    stages,
    snapshot: { text_revisions: revisions, generation_id: generationId },
    policy: {
      auto_publish: boolean(policy.auto_publish, "pipeline_run.policy.auto_publish"),
      auto_extract: boolean(policy.auto_extract, "pipeline_run.policy.auto_extract"),
      policy_revision: revision(policy.policy_revision, "pipeline_run.policy.policy_revision"),
    },
    budget: validateBudget(obj.budget),
    status: oneOf(obj.status, "pipeline_run.status", PIPELINE_STATUS),
    child_job_refs: jobs,
    checkpoint: {
      completed_steps: array(checkpoint.completed_steps, "pipeline_run.checkpoint.completed_steps", 0, 100).map(item => text(item, "pipeline_run.checkpoint.completed_steps", 128)),
      failed_steps: array(checkpoint.failed_steps, "pipeline_run.checkpoint.failed_steps", 0, 100).map(item => text(item, "pipeline_run.checkpoint.failed_steps", 128)),
      last_step: checkpoint.last_step === null ? null : text(checkpoint.last_step, "pipeline_run.checkpoint.last_step", 128),
      updated_at: timestamp(checkpoint.updated_at, "pipeline_run.checkpoint.updated_at"),
    },
  };
}

export function validateQueryFilters(value: unknown): QueryFilters {
  const obj = exact(value, "subject_query.filters", [], ["course_node_ids", "material_ids", "kinds", "roles", "years", "terms"]);
  const nodes = array("course_node_ids" in obj ? obj.course_node_ids : [], "subject_query.filters.course_node_ids", 0, 100).map(item => entityId(item, "subject_query.filters.course_node_ids"));
  const materials = array("material_ids" in obj ? obj.material_ids : [], "subject_query.filters.material_ids", 0, 100).map(item => materialId(item, "subject_query.filters.material_ids"));
  const kinds = array("kinds" in obj ? obj.kinds : [], "subject_query.filters.kinds", 0, 20).map(item => text(item, "subject_query.filters.kinds", 64));
  const roles = array("roles" in obj ? obj.roles : [], "subject_query.filters.roles", 0, 20).map(item => oneOf(item, "subject_query.filters.roles", MATERIAL_ROLES));
  const years = array("years" in obj ? obj.years : [], "subject_query.filters.years", 0, 50).map(item => integer(item, "subject_query.filters.years", 1900, 2200));
  const terms = array("terms" in obj ? obj.terms : [], "subject_query.filters.terms", 0, 50).map(item => text(item, "subject_query.filters.terms", 64));
  for (const [items, path] of [
    [nodes, "course_node_ids"], [materials, "material_ids"], [kinds, "kinds"], [roles, "roles"], [years, "years"], [terms, "terms"],
  ] as [string[], string][]) unique(items, `subject_query.filters.${path}`);
  return { course_node_ids: nodes, material_ids: materials, kinds, roles, years, terms };
}

export function validateSubjectQuery(value: unknown): SubjectQuery {
  const obj = exact(value, "subject_query", ["query", "filters"], ["mode", "limit", "cursor"]);
  const cursor = "cursor" in obj && obj.cursor !== null ? text(obj.cursor, "subject_query.cursor", 1024) : null;
  return {
    query: text(obj.query, "subject_query.query", 2000),
    filters: validateQueryFilters(obj.filters),
    mode: oneOf("mode" in obj ? obj.mode : "factual", "subject_query.mode", QUERY_MODES),
    limit: integer("limit" in obj ? obj.limit : DEFAULT_QUERY_LIMIT, "subject_query.limit", 1, MAX_QUERY_LIMIT),
    cursor,
  };
}

export function validateQueryResult(value: unknown): QueryResult {
  const obj = exact(value, "query_result", [
    "generation_id", "intent", "results", "coverage", "degraded_reasons", "usage",
  ]);
  const results = array(obj.results, "query_result.results", 0, MAX_QUERY_LIMIT).map((item, index) => {
    const path = `query_result.results[${index}]`;
    const row = exact(item, path, [
      "result_id", "entity_ref", "content_parts", "citations", "completeness", "source_revision", "quality", "matched_by",
    ], ["relation_basis"]);
    const quality = exact(row.quality, `${path}.quality`, ["risk", "review_state", "validity"], ["coverage"]);
    const normalizedQuality: QueryResultRow["quality"] = {
      risk: oneOf(quality.risk, `${path}.quality.risk`, RISK),
      review_state: oneOf(quality.review_state, `${path}.quality.review_state`, QUALITY_REVIEW),
      validity: oneOf(quality.validity, `${path}.quality.validity`, VALIDITY),
    };
    if ("coverage" in quality) {
      if (quality.coverage === null) {
        normalizedQuality.coverage = null;
      } else {
        const cov = exact(quality.coverage, `${path}.quality.coverage`, ["numerator", "denominator"]);
        const numerator = cov.numerator === null ? null : integer(cov.numerator, `${path}.quality.coverage.numerator`, 0);
        const denominator = cov.denominator === null ? null : integer(cov.denominator, `${path}.quality.coverage.denominator`, 1);
        if ((numerator === null) !== (denominator === null)) fail("invalid_range", `${path}.quality.coverage`, "coverage must be both known or both null");
        if (numerator !== null && denominator !== null && numerator > denominator) fail("invalid_range", `${path}.quality.coverage`, "numerator exceeds denominator");
        normalizedQuality.coverage = { numerator, denominator };
      }
    }
    const matched = array(row.matched_by, `${path}.matched_by`, 0, 8).map(item => oneOf(item, `${path}.matched_by`, MATCHED_BY));
    unique(matched, `${path}.matched_by`);
    const result: QueryResultRow = {
      result_id: text(row.result_id, `${path}.result_id`, 256),
      entity_ref: validateEntityRef(row.entity_ref, `${path}.entity_ref`),
      content_parts: array(row.content_parts, `${path}.content_parts`, 1, 100).map(validateContentPart),
      citations: array(row.citations, `${path}.citations`, 1, 100).map(item => validateSourceRef(item)),
      completeness: oneOf(row.completeness, `${path}.completeness`, COMPLETENESS),
      source_revision: revision(row.source_revision, `${path}.source_revision`),
      quality: normalizedQuality,
      matched_by: matched,
    };
    if ("relation_basis" in row && row.relation_basis !== null) {
      result.relation_basis = oneOf(row.relation_basis, `${path}.relation_basis`, PREDICATES);
    }
    return result;
  });
  let coverage: Coverage | null = null;
  if (obj.coverage !== null) {
    const cov = exact(obj.coverage, "query_result.coverage", ["numerator", "denominator"]);
    const numerator = cov.numerator === null ? null : integer(cov.numerator, "query_result.coverage.numerator", 0);
    const denominator = cov.denominator === null ? null : integer(cov.denominator, "query_result.coverage.denominator", 1);
    if ((numerator === null) !== (denominator === null)) fail("invalid_range", "query_result.coverage", "coverage must be both known or both null");
    if (numerator !== null && denominator !== null && numerator > denominator) fail("invalid_range", "query_result.coverage", "numerator exceeds denominator");
    coverage = { numerator, denominator };
  }
  const usage = exact(obj.usage, "query_result.usage", ["wire_calls", "input_tokens", "output_tokens", "reused_units"]);
  return {
    generation_id: entityId(obj.generation_id, "query_result.generation_id"),
    intent: oneOf(obj.intent, "query_result.intent", QUERY_INTENTS),
    results,
    coverage,
    degraded_reasons: array(obj.degraded_reasons, "query_result.degraded_reasons", 0, 20).map(item => text(item, "query_result.degraded_reasons", 256)),
    usage: {
      wire_calls: usage.wire_calls === null ? null : integer(usage.wire_calls, "query_result.usage.wire_calls", 0),
      input_tokens: usage.input_tokens === null ? null : integer(usage.input_tokens, "query_result.usage.input_tokens", 0),
      output_tokens: usage.output_tokens === null ? null : integer(usage.output_tokens, "query_result.usage.output_tokens", 0),
      reused_units: integer(usage.reused_units, "query_result.usage.reused_units", 0),
    },
  };
}

export function validateCommandEnvelope(value: unknown): CommandEnvelope {
  const obj = exact(value, "command", ["schema_version", "request_id", "expected_revision", "action", "payload"]);
  const version = integer(obj.schema_version, "command.schema_version", 1);
  if (version !== SCHEMA_VERSION) fail("unsupported_schema_version", "command.schema_version", "unsupported schema version");
  if (typeof obj.request_id !== "string" || !/^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/.test(obj.request_id)) {
    fail("invalid_input", "command.request_id", "expected lowercase UUID4");
  }
  const payload = record(obj.payload, "command.payload");
  for (const forbidden of ["subject_id", "owner_scope", "tenant_id"]) {
    if (forbidden in payload) fail("identity_mismatch", `command.payload.${forbidden}`, "identity comes from the route");
  }
  return {
    schema_version: 1,
    request_id: obj.request_id,
    expected_revision: revision(obj.expected_revision, "command.expected_revision"),
    action: oneOf(obj.action, "command.action", COMMAND_ACTIONS),
    payload,
  };
}

export function validateReadQueryEnvelope(value: unknown): ReadQueryEnvelope {
  const obj = exact(value, "read_query", ["schema_version", "query"], ["risk_mode"]);
  const version = integer(obj.schema_version, "read_query.schema_version", 1);
  if (version !== SCHEMA_VERSION) fail("unsupported_schema_version", "read_query.schema_version", "unsupported schema version");
  const query = record(obj.query, "read_query.query");
  if ("subject_id" in query) fail("identity_mismatch", "read_query.query.subject_id", "subject comes from the route");
  const riskMode = "risk_mode" in obj ? boolean(obj.risk_mode, "read_query.risk_mode") : false;
  return { schema_version: 1, query: validateSubjectQuery(obj.query), risk_mode: riskMode };
}

export function validateRerankDiagnostics(value: unknown): RerankDiagnostics {
  const obj = exact(value, "query_page.rerank", [
    "status", "calls", "input_tokens", "output_tokens", "usage_source",
    "protocol", "profile_id", "model_id", "elapsed_ms", "allow_subset",
  ]);
  const tokens = (field: "input_tokens" | "output_tokens"): number | null =>
    obj[field] === null ? null : integer(obj[field], `query_page.rerank.${field}`, 0);
  return {
    status: oneOf(obj.status, "query_page.rerank.status", ["ok", "degraded"] as const),
    calls: integer(obj.calls, "query_page.rerank.calls", 0, 1),
    input_tokens: tokens("input_tokens"),
    output_tokens: tokens("output_tokens"),
    usage_source: oneOf(obj.usage_source, "query_page.rerank.usage_source", ["provider_reported", "local_estimate", "unavailable"] as const),
    protocol: oneOf(obj.protocol, "query_page.rerank.protocol", ["jina_v1", "cohere_v2"] as const),
    profile_id: text(obj.profile_id, "query_page.rerank.profile_id", 128),
    model_id: text(obj.model_id, "query_page.rerank.model_id", 128),
    elapsed_ms: integer(obj.elapsed_ms, "query_page.rerank.elapsed_ms", 0),
    allow_subset: boolean(obj.allow_subset, "query_page.rerank.allow_subset"),
  };
}

export function validateQueryPage(value: unknown): QueryPage {
  const obj = exact(value, "query_page", ["schema_version", "query_result", "total", "next_cursor"], ["rerank"]);
  const version = integer(obj.schema_version, "query_page.schema_version", 1);
  if (version !== SCHEMA_VERSION) fail("unsupported_schema_version", "query_page.schema_version", "unsupported schema version");
  const total = integer(obj.total, "query_page.total", 0);
  const nextCursor = obj.next_cursor === null ? null : text(obj.next_cursor, "query_page.next_cursor", 1024);
  const result: QueryPage = {
    schema_version: 1,
    query_result: validateQueryResult(obj.query_result),
    total,
    next_cursor: nextCursor,
  };
  if (obj.rerank !== undefined) result.rerank = validateRerankDiagnostics(obj.rerank);
  return result;
}


export type ParsePlan = {
  source_signature: { sha256: string; size_bytes: number; mime_type: string; suffix: string };
  content_probe: {
    text_layer: "none" | "present" | "mixed";
    image_units: number | null;
    sampled_units: number;
    ocr_needed: boolean;
  };
  selected_engine: string;
  capability_snapshot: { parser: string; ocr: string | null; vlm: string | null; policy_revision: string };
  fallback_policy: "none" | "local_only" | "blocked_configuration";
  estimated_units: number | null;
  policy_revision: string;
};

export type WorkSignature = {
  algorithm_version: string;
  owner_scope: string;
  subject_id: string;
  source_sha256: string;
  text_revision: string;
  block_hashes: string[];
  parser_version: string;
  chunker_version: string;
  embedding_signature: string | null;
  model_signature: string | null;
};

export type RerankCandidate = { candidate_id: string; text: string; estimated_tokens: number };
export type RerankRequest = {
  protocol: "jina_v1" | "cohere_v2";
  profile_id: string;
  model_id: string;
  query: string;
  candidates: RerankCandidate[];
  top_n: number | null;
  timeout_ms: number;
  max_retries: number;
};
export type RerankResult = {
  status: "ok" | "degraded";
  items: { candidate_id: string; score: number }[];
  degraded_reasons: string[];
  allow_subset: boolean;
};

export type MigrationPreview = {
  schema_version: number;
  source_versions: Record<string, string>;
  counts: Record<string, number>;
  unmapped_items: string[];
  required_bytes: number;
  available_bytes: number;
  backup_required: boolean;
  rollback_supported: boolean;
};

export function validateParsePlan(value: unknown): ParsePlan {
  const obj = exact(value, "parse_plan", [
    "source_signature", "content_probe", "selected_engine", "capability_snapshot", "fallback_policy",
    "estimated_units", "policy_revision",
  ]);
  const signature = exact(obj.source_signature, "parse_plan.source_signature", ["sha256", "size_bytes", "mime_type", "suffix"]);
  const probe = exact(obj.content_probe, "parse_plan.content_probe", ["text_layer", "image_units", "sampled_units", "ocr_needed"]);
  const snapshot = exact(obj.capability_snapshot, "parse_plan.capability_snapshot", ["parser", "ocr", "vlm", "policy_revision"]);
  const estimated = obj.estimated_units === null ? null : integer(obj.estimated_units, "parse_plan.estimated_units", 0);
  return {
    source_signature: {
      sha256: sha256(signature.sha256, "parse_plan.source_signature.sha256"),
      size_bytes: integer(signature.size_bytes, "parse_plan.source_signature.size_bytes", 0),
      mime_type: text(signature.mime_type, "parse_plan.source_signature.mime_type", 256),
      suffix: text(signature.suffix, "parse_plan.source_signature.suffix", 32),
    },
    content_probe: {
      text_layer: oneOf(probe.text_layer, "parse_plan.content_probe.text_layer", ["none", "present", "mixed"] as const),
      image_units: probe.image_units === null ? null : integer(probe.image_units, "parse_plan.content_probe.image_units", 0),
      sampled_units: integer(probe.sampled_units, "parse_plan.content_probe.sampled_units", 0),
      ocr_needed: boolean(probe.ocr_needed, "parse_plan.content_probe.ocr_needed"),
    },
    selected_engine: text(obj.selected_engine, "parse_plan.selected_engine", 128),
    capability_snapshot: {
      parser: text(snapshot.parser, "parse_plan.capability_snapshot.parser", 128),
      ocr: snapshot.ocr === null ? null : text(snapshot.ocr, "parse_plan.capability_snapshot.ocr", 128),
      vlm: snapshot.vlm === null ? null : text(snapshot.vlm, "parse_plan.capability_snapshot.vlm", 128),
      policy_revision: revision(snapshot.policy_revision, "parse_plan.capability_snapshot.policy_revision"),
    },
    fallback_policy: oneOf(obj.fallback_policy, "parse_plan.fallback_policy", ["none", "local_only", "blocked_configuration"] as const),
    estimated_units: estimated,
    policy_revision: revision(obj.policy_revision, "parse_plan.policy_revision"),
  };
}

export function validateWorkSignature(value: unknown): WorkSignature {
  const obj = exact(value, "work_signature", [
    "algorithm_version", "owner_scope", "subject_id", "source_sha256", "text_revision",
    "block_hashes", "parser_version", "chunker_version", "embedding_signature", "model_signature",
  ]);
  const subject = text(obj.subject_id, "work_signature.subject_id", 64);
  if (!/^[a-z0-9\u4e00-\u9fff][a-z0-9\u4e00-\u9fff-]{0,63}$/.test(subject)) fail("invalid_input", "work_signature.subject_id", "invalid subject id");
  const blocks = array(obj.block_hashes, "work_signature.block_hashes", 1, 20_000).map(item => sha256(item, "work_signature.block_hashes"));
  unique(blocks, "work_signature.block_hashes");
  return {
    algorithm_version: text(obj.algorithm_version, "work_signature.algorithm_version", 128),
    owner_scope: text(obj.owner_scope, "work_signature.owner_scope", 256),
    subject_id: subject,
    source_sha256: sha256(obj.source_sha256, "work_signature.source_sha256"),
    text_revision: revision(obj.text_revision, "work_signature.text_revision"),
    block_hashes: blocks,
    parser_version: text(obj.parser_version, "work_signature.parser_version", 128),
    chunker_version: text(obj.chunker_version, "work_signature.chunker_version", 128),
    embedding_signature: obj.embedding_signature === null ? null : text(obj.embedding_signature, "work_signature.embedding_signature", 512),
    model_signature: obj.model_signature === null ? null : text(obj.model_signature, "work_signature.model_signature", 512),
  };
}

export function validateRerankRequest(value: unknown): RerankRequest {
  const obj = exact(value, "rerank_request", [
    "protocol", "profile_id", "model_id", "query", "candidates", "top_n", "timeout_ms", "max_retries",
  ]);
  const seen: string[] = [];
  let totalTokens = 0;
  const candidates = array(obj.candidates, "rerank_request.candidates", 1, 30).map((item, index) => {
    const path = `rerank_request.candidates[${index}]`;
    const row = exact(item, path, ["candidate_id", "text", "estimated_tokens"]);
    const candidateId = text(row.candidate_id, `${path}.candidate_id`, 128);
    const estimated = integer(row.estimated_tokens, `${path}.estimated_tokens`, 1, 2048);
    totalTokens += estimated;
    seen.push(candidateId);
    return { candidate_id: candidateId, text: text(row.text, `${path}.text`, 20_000), estimated_tokens: estimated };
  });
  unique(seen, "rerank_request.candidates");
  if (totalTokens > 12_000) fail("invalid_range", "rerank_request.candidates", "estimated tokens exceed 12000");
  const topN = obj.top_n === null ? null : integer(obj.top_n, "rerank_request.top_n", 1, candidates.length);
  return {
    protocol: oneOf(obj.protocol, "rerank_request.protocol", ["jina_v1", "cohere_v2"] as const),
    profile_id: text(obj.profile_id, "rerank_request.profile_id", 128),
    model_id: text(obj.model_id, "rerank_request.model_id", 256),
    query: text(obj.query, "rerank_request.query", 2000),
    candidates,
    top_n: topN,
    timeout_ms: integer(obj.timeout_ms, "rerank_request.timeout_ms", 1, 10_000),
    max_retries: integer(obj.max_retries, "rerank_request.max_retries", 0, 2),
  };
}

export function validateRerankResult(value: unknown, request?: RerankRequest): RerankResult {
  const obj = exact(value, "rerank_result", ["status", "items", "degraded_reasons", "allow_subset"]);
  const status = oneOf(obj.status, "rerank_result.status", ["ok", "degraded"] as const);
  const allowSubset = boolean(obj.allow_subset, "rerank_result.allow_subset");
  const validIds = request === undefined ? undefined : new Set(request.candidates.map(row => row.candidate_id));
  const seen: string[] = [];
  const items = array(obj.items, "rerank_result.items", 0, 30).map((item, index) => {
    const path = `rerank_result.items[${index}]`;
    const row = exact(item, path, ["candidate_id", "score"]);
    const candidateId = text(row.candidate_id, `${path}.candidate_id`, 128);
    if (validIds !== undefined && !validIds.has(candidateId)) fail("invalid_input", `${path}.candidate_id`, "unknown candidate");
    if (typeof row.score !== "number" || !Number.isFinite(row.score)) fail("invalid_input", `${path}.score`, "score must be finite");
    seen.push(candidateId);
    return { candidate_id: candidateId, score: row.score };
  });
  unique(seen, "rerank_result.items");
  const reasons = array(obj.degraded_reasons, "rerank_result.degraded_reasons", 0, 20).map(item => text(item, "rerank_result.degraded_reasons", 256));
  if (status === "degraded" && !reasons.length) fail("invalid_input", "rerank_result.degraded_reasons", "degraded result needs a reason");
  if (status === "ok" && !items.length) fail("invalid_input", "rerank_result.items", "successful rerank cannot be empty");
  if (validIds !== undefined && !allowSubset && seen.length !== validIds.size) fail("invalid_input", "rerank_result.items", "protocol requires all candidates");
  return { status, items, degraded_reasons: reasons, allow_subset: allowSubset };
}

export function validateMigrationPreview(value: unknown): MigrationPreview {
  const obj = exact(value, "migration_preview", [
    "schema_version", "source_versions", "counts", "unmapped_items", "required_bytes", "available_bytes",
    "backup_required", "rollback_supported",
  ]);
  const version = integer(obj.schema_version, "migration_preview.schema_version", 1);
  if (version !== SCHEMA_VERSION) fail("unsupported_schema_version", "migration_preview.schema_version", "unsupported schema version");
  const versions = record(obj.source_versions, "migration_preview.source_versions");
  if (!Object.keys(versions).length) fail("invalid_input", "migration_preview.source_versions", "expected non-empty object");
  const normalizedVersions = Object.fromEntries(Object.entries(versions).map(([key, version]) => [
    text(key, "migration_preview.source_versions", 128), text(version, `migration_preview.source_versions.${key}`, 128),
  ]));
  const counts = record(obj.counts, "migration_preview.counts");
  const normalizedCounts = Object.fromEntries(Object.entries(counts).map(([key, count]) => [
    text(key, "migration_preview.counts", 128), integer(count, `migration_preview.counts.${key}`, 0),
  ]));
  const requiredBytes = integer(obj.required_bytes, "migration_preview.required_bytes", 0);
  const availableBytes = integer(obj.available_bytes, "migration_preview.available_bytes", 0);
  if (requiredBytes > availableBytes) fail("invalid_range", "migration_preview.required_bytes", "not enough target space");
  return {
    schema_version: version,
    source_versions: normalizedVersions,
    counts: normalizedCounts,
    unmapped_items: array(obj.unmapped_items, "migration_preview.unmapped_items", 0, 20_000).map(item => text(item, "migration_preview.unmapped_items", 256)),
    required_bytes: requiredBytes,
    available_bytes: availableBytes,
    backup_required: boolean(obj.backup_required, "migration_preview.backup_required"),
    rollback_supported: boolean(obj.rollback_supported, "migration_preview.rollback_supported"),
  };
}

type Validator = (value: unknown) => unknown;

export const SCHEMA_VALIDATORS: Record<string, Validator> = {
  source_ref: value => validateSourceRef(value),
  content_part: validateContentPart,
  unit_quality: validateUnitQuality,
  course_node: validateCourseNode,
  material_binding: validateMaterialBinding,
  material_learning_meta: validateMaterialLearningMeta,
  concept: validateConcept,
  question: validateQuestion,
  relation: value => validateRelation(value),
  generation: validateGeneration,
  pipeline_run: validatePipelineRun,
  subject_query: validateSubjectQuery,
  query_result: validateQueryResult,
  query_page: validateQueryPage,
  command: validateCommandEnvelope,
  read_query: validateReadQueryEnvelope,
  usage_record: validateUsageRecord,
  budget: validateBudget,
  budget_settings: validateBudgetSettings,
  parse_plan: validateParsePlan,
  work_signature: validateWorkSignature,
  rerank_request: validateRerankRequest,
  rerank_result: value => validateRerankResult(value),
  rerank_diagnostics: validateRerankDiagnostics,
  migration_preview: validateMigrationPreview,
};

export function validateLearningContract(name: string, value: unknown): unknown {
  if (!Object.hasOwn(SCHEMA_VALIDATORS, name)) return fail("unknown_schema", "$", "unknown schema name");
  const validator = SCHEMA_VALIDATORS[name];
  return validator(value);
}
